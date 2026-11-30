"""Session log -> model context, plus compaction and artifact spill.

The session log is the durable record; the model context window is a *view* over
it. Compaction only changes the view (``compacted_until`` + a summary), never the
log, which mirrors Anthropic's separation between the session and the context
window.
"""

from __future__ import annotations

from typing import Any

from .config import Settings
from .llm import LLM
from .prompts import COMPACT_SYSTEM
from .store import Store
from .util import clip, j, token_estimate, uj

SPILL_THRESHOLD = 1800


class SessionContext:
    def __init__(self, store: Store, settings: Settings, llm: LLM) -> None:
        self.store = store
        self.settings = settings
        self.llm = llm

    # ------------------------------------------------------------- log helpers
    @staticmethod
    def message(text: str) -> dict[str, Any]:
        return {"role": "user", "kind": "message", "text": text}

    @staticmethod
    def tool_call(call_id: str, name: str, arguments: dict) -> dict[str, Any]:
        return {"role": "assistant", "kind": "tool_call", "call_id": call_id, "name": name, "arguments": arguments}

    @staticmethod
    def tool_result(call_id: str, name: str, output: str) -> dict[str, Any]:
        return {"role": "tool", "kind": "tool_result", "call_id": call_id, "name": name, "output": output}

    @staticmethod
    def notice(text: str) -> dict[str, Any]:
        return {"role": "system", "kind": "notice", "text": text}

    # ------------------------------------------------------------ log -> model
    def _row_to_message(self, row: dict) -> dict[str, Any] | None:
        content = uj(row["content"], {})
        kind = row["kind"]
        if kind == "message":
            return {"role": row["role"], "content": content.get("text", "")}
        if kind == "notice":
            return {"role": "user", "content": f"[系统通知] {content.get('text', '')}"}
        if kind == "tool_call":
            calls = content.get("tool_calls") or [
                {
                    "id": content.get("call_id"),
                    "name": content.get("name"),
                    "arguments": content.get("arguments") or {},
                }
            ]
            return {
                "role": "assistant",
                "content": content.get("text", ""),
                "tool_calls": calls,
            }
        if kind == "tool_result":
            return {
                "role": "tool",
                "tool_call_id": content.get("call_id"),
                "name": content.get("name"),
                "content": content.get("output", ""),
            }
        if kind == "summary":
            return None
        return None

    def build(self, session: dict) -> list[dict[str, Any]]:
        rows = self.store.log_slice(session["id"], after_seq=int(session.get("compacted_until") or 0))
        messages: list[dict[str, Any]] = []
        if session.get("summary"):
            messages.append(
                {"role": "user", "content": f"[此前运行摘要，仅作背景，不要原样复述]\n{session['summary']}"}
            )
        for row in rows:
            message = self._row_to_message(row)
            if message is not None:
                messages.append(message)
        return messages

    def estimate_tokens(self, system: str, messages: list[dict[str, Any]]) -> int:
        size = token_estimate(system)
        for message in messages:
            size += token_estimate(message.get("content") or "")
            for call in message.get("tool_calls") or []:
                size += token_estimate(j(call))
        return size

    def repair_dangling_tool_calls(self, session_id: str) -> int:
        """After a crash, every assistant tool_call needs a matching tool result.

        A run can die between recording the call and recording its result. The
        log stays append-only: we add an explicit "unknown" result so the next
        model turn sees a consistent transcript.
        """
        rows = self.store.log_slice(session_id, 0, 100_000)
        open_calls: dict[str, dict] = {}
        for row in rows:
            content = uj(row["content"], {})
            if row["kind"] == "tool_call":
                calls = content.get("tool_calls") or [
                    {"id": content.get("call_id"), "name": content.get("name")}
                ]
                for call in calls:
                    if call.get("id"):
                        open_calls[call["id"]] = call
            elif row["kind"] == "tool_result":
                open_calls.pop(content.get("call_id") or "", None)
        for call_id, call in open_calls.items():
            self.store.append_log(
                session_id,
                "tool",
                "tool_result",
                self.tool_result(
                    call_id,
                    call.get("name", "unknown"),
                    "运行在工具返回前中断；结果未知。请在必要时重新执行，外部写操作请先确认幂等性。",
                ),
            )
        return len(open_calls)

    # -------------------------------------------------------------- compaction
    def maybe_compact(self, session: dict, system: str, force: bool = False) -> bool:
        messages = self.build(session)
        tokens = self.estimate_tokens(system, messages)
        budget = self.settings.token_budget
        if tokens < budget * 0.75 and not force:
            return False
        rows = self.store.log_slice(session["id"], after_seq=int(session.get("compacted_until") or 0))
        if len(rows) < 6:
            return False

        target = int(len(rows) * 0.65)
        split = target
        # Never separate a tool_result from the assistant call before it.
        while split < len(rows) - 1 and rows[split]["kind"] == "tool_result":
            split += 1
        prefix, suffix = rows[:split], rows[split:]
        if not prefix:
            return False

        transcript_lines = []
        if session.get("summary"):
            transcript_lines.append(f"已有摘要：{session['summary']}")
        for row in prefix:
            content = uj(row["content"], {})
            if row["kind"] == "tool_call":
                calls = content.get("tool_calls") or [
                    {"name": content.get("name"), "arguments": content.get("arguments")}
                ]
                transcript_lines.append("调用：" + ", ".join(f"{c.get('name')}({clip(j(c.get('arguments') or {}), 120)})" for c in calls))
            elif row["kind"] == "tool_result":
                transcript_lines.append(f"结果：{clip(content.get('output', ''), 240)}")
            elif row["kind"] == "notice":
                continue
            else:
                transcript_lines.append(f"{row['role']}：{clip(content.get('text', ''), 240)}")
        try:
            response = self.llm.chat(
                system=COMPACT_SYSTEM,
                messages=[{"role": "user", "content": "\n".join(transcript_lines)[:12000]}],
                purpose="compact",
            )
            summary = clip(response.text, 1200)
        except Exception:
            summary = clip("；".join(transcript_lines), 900)
        if not summary:
            return False

        last_seq = int(prefix[-1]["seq"])
        self.store.set_summary(session["id"], summary, last_seq)
        self.store.append_log(
            session["id"],
            "system",
            "summary",
            {"text": summary, "until_seq": last_seq, "discarded_messages": len(prefix), "kept": len(suffix)},
        )
        self.store.metric("context_compactions")
        return True

    # ------------------------------------------------------------------ spill
    def spill(self, *, session: dict, task: dict | None, name: str, output: str) -> tuple[str, str | None]:
        if len(output) <= SPILL_THRESHOLD:
            return output, None
        artifact_id = self.store.save_artifact(
            kind="tool_output",
            title=f"{name} output",
            body=output,
            thread_key=(task or {}).get("thread_key"),
            task_id=(task or {}).get("id"),
            session_id=session["id"],
        )
        self.store.metric("context_spills")
        head = output[:700]
        return (
            f"{head}\n… [输出共 {len(output)} 字符，已溢出到上下文窗口之外；"
            f"完整内容见 artifact {artifact_id}，用 read_artifact(artifact_id=\"{artifact_id}\") 分段读取]",
            artifact_id,
        )
