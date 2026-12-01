"""Durable memory, Inline & Spill context, and chain-of-recall.

Four kinds of long-lived information follow Anthropic's always-on design:
user instructions (loaded every run), user notes (loaded as an index), messages
already sent (so the agent does not repeat itself), and task progress.

DeepSeek's *Inline & Spill* idea is applied at two levels: short, always-relevant
items are inlined into the system prompt; long or low-frequency content is kept
outside the context window in ``artifacts`` and addressed by id. *Chain of
Recall* lets a session walk trigger -> thread -> task -> session -> artifact
references after it has been asleep.
"""

from __future__ import annotations

from .config import Settings
from .store import Store
from .util import clip, token_estimate


class Memory:
    def __init__(self, store: Store, settings: Settings) -> None:
        self.store = store
        self.settings = settings

    # ------------------------------------------------------------- write paths
    def seed_instruction(self, text: str, key: str = "always") -> None:
        self.store.memory_set("instruction", key, text, pinned=True)

    def remember(self, key: str, value: str) -> None:
        self.store.memory_set("note", key, value)

    def seed_profile(self, profile_id: str, persona: str) -> None:
        scope = f"profile:{profile_id}"
        if self.store.memory_get(scope, "persona") is None:
            self.store.memory_set(scope, "persona", persona, pinned=True)

    def profile_context(self, profile_id: str | None) -> list[dict]:
        if not profile_id:
            return []
        return self.store.memory_list(f"profile:{profile_id}")

    def record_sent(self, task_id: str, text: str) -> None:
        self.store.memory_set("sent", task_id, clip(text, 240), pinned=False)

    # -------------------------------------------------------------- read paths
    def inline_context(
        self,
        task: dict | None = None,
        session: dict | None = None,
        profile_id: str | None = None,
    ) -> str:
        """The small, high-value block loaded at the start of every Run."""
        parts: list[str] = []
        profile_rows = self.profile_context(profile_id)
        if profile_rows:
            parts.append(f"#### Worker 画像（{profile_id}）")
            for row in profile_rows[:8]:
                parts.append(f"- {row['key']}: {clip(row['value'], 240)}")

        instructions = self.store.memory_list("instruction")
        if instructions:
            parts.append("#### 用户长期指令")
            for row in instructions[:6]:
                parts.append(f"- {row['value']}")

        notes = self.store.memory_list("note")
        if notes:
            parts.append("#### 笔记索引")
            for row in notes[:8]:
                parts.append(f"- {row['key']}: {clip(row['value'], 220)}")

        if task:
            parts.append("#### 当前任务进度")
            parts.append(f"- [{task.get('status')}] {task.get('title')}: {clip(task.get('progress') or '尚未开始', 260)}")
            sent = self.store.sent_messages_for_task(task["id"], limit=3)
            if sent:
                parts.append("#### 已发送给用户的消息（避免重复）")
                for row in reversed(sent):
                    parts.append(f"- {clip(row['text'], 160)}")

        if session:
            threads = self.store.threads_for_session(session["id"]) or []
            if threads:
                parts.append("#### 可回复渠道")
                parts.extend(f"- {t['key']}" for t in threads)
            parts.append("#### 可按需检索")
            parts.append(
                f"- recall(\"task:{task['id'] if task else '-'}\") 可沿引用找回历史；"
                "大段工具输出在 artifacts 中，用 read_artifact(id) 读取"
            )
        return "\n".join(parts)


class ChainOfRecall:
    """Resolve a reference into a compact, readable chain of related records."""

    def __init__(self, store: Store) -> None:
        self.store = store

    def trace(self, ref: str, max_chars: int = 1800) -> str:
        kind, _, ident = (ref or "").partition(":")
        if not ident:
            return (
                "用法：recall(\"task:<id>\") / recall(\"thread:<key>\") / recall(\"session:<id>\") / "
                "recall(\"event:<id>\")"
            )
        lines: list[str] = [f"chain-of-recall {ref}"]
        task = None
        thread = None
        session = None

        if kind == "task":
            task = self.store.get_task(ident)
            if task:
                thread = self.store.get_thread(task.get("thread_key") or "")
                session = self.store.session_for_task(task["id"])
        elif kind == "thread":
            thread = self.store.get_thread(ident)
            if thread and thread.get("task_id"):
                task = self.store.get_task(thread["task_id"])
            if thread and thread.get("subscribed_session"):
                session = self.store.get_session(thread["subscribed_session"])
        elif kind == "session":
            session = self.store.get_session(ident)
            if session and session.get("task_id"):
                task = self.store.get_task(session["task_id"])
            if session and session.get("thread_key"):
                thread = self.store.get_thread(session["thread_key"])
        elif kind == "event":
            event = self.store.get_event(ident)
            if event:
                lines.append(f"event: {clip(event['text'], 120)}")
                if event.get("thread_key"):
                    return self.trace(f"thread:{event['thread_key']}", max_chars)
        else:
            return f"unknown reference kind: {kind}"

        if thread:
            lines.append(f"thread: {thread['key']} · {thread.get('title')} · subject={thread.get('subject') or '-'}")
        elif task and task.get("thread_key"):
            lines.append(f"thread: {task['thread_key']}（尚未建立索引，事件日志仍可追溯）")
        if task:
            lines.append(
                f"task: {task['id']} [{task['status']}] {task['title']} · mode={task['mode']}\n"
                f"  progress: {clip(task.get('progress') or '-', 200)}"
            )
        if session:
            lines.append(f"session: {session['id']} [{session['status']}] summary={clip(session.get('summary') or '-', 200)}")
            for row in self.store.log_tail(session["id"], 6):
                if row["kind"] == "tool_call":
                    lines.append(f"  log#{row['seq']} tool_call {clip(row['content'], 120)}")
                else:
                    lines.append(f"  log#{row['seq']} {row['role']} {clip(row['content'], 120)}")

        if task:
            artifacts = self.store.artifacts_for(task_id=task["id"])
            for art in artifacts[:4]:
                lines.append(f"artifact: {art['id']} ({art['kind']}, {len(art['body'])} chars) {art['title']}")
            timers = self.store.pending_timers(task["id"])
            for timer in timers[:4]:
                lines.append(f"timer: {timer['id']} at {timer['fire_at']} — {clip(timer['prompt'], 100)}")
            approvals = self.store.pending_approval_for_session(session["id"]) if session else None
            if approvals:
                lines.append(f"approval: {approvals['id']} pending · {approvals['tool']}")

        text = "\n".join(lines)
        return clip(text, max_chars)

    def recall_tokens(self, ref: str) -> int:
        return token_estimate(self.trace(ref))
