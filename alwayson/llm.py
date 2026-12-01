"""LLM back ends.

``MockLLM`` is a deterministic, rule-based simulator used by the offline demo and
the test suite. It reads the same prompt blocks a real model reads, follows a
small ReAct policy, and never invents tool results. ``OpenAICompatLLM`` talks to
any OpenAI-compatible chat-completions endpoint (DeepSeek, OpenAI, vLLM, ...).

Both return the same internal message shape:

    {"role": "assistant", "content": "...", "tool_calls": [
        {"id": "call_x", "name": "read_file", "arguments": {...}}]}
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import Settings
from .prompts import BATCH_CLOSE, BATCH_OPEN, TASK_CLOSE, TASK_OPEN
from .util import clip, new_id, parse_json_loose, token_estimate


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


class LLMError(RuntimeError):
    pass


class LLM(Protocol):
    name: str

    def chat(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        purpose: str = "chat",
        temperature: float = 0.2,
    ) -> LLMResponse: ...


def _marker(text: str, opening: str, closing: str) -> Any:
    start = text.find(opening)
    end = text.find(closing, start + len(opening))
    if start < 0 or end < 0:
        return None
    return parse_json_loose(text[start + len(opening) : end])


@dataclass
class _Step:
    name: str
    call_id: str
    arguments: dict[str, Any]
    result: str | None = None


def _tool_sequence(messages: list[dict[str, Any]]) -> list[_Step]:
    steps: list[_Step] = []
    by_id: dict[str, _Step] = {}
    for msg in messages:
        if msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or []:
                step = _Step(call["name"], call["id"], call.get("arguments") or {})
                steps.append(step)
                by_id[call["id"]] = step
        elif msg.get("role") == "tool":
            step = by_id.get(msg.get("tool_call_id", ""))
            if step is not None:
                step.result = msg.get("content", "")
    return steps


def _last_user(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") == "user":
            return msg.get("content", "")
    return ""


def _tool_call(tool: str, **arguments: Any) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(new_id("call"), tool, arguments)])


class MockLLM:
    """A deterministic agent policy, good enough to exercise the harness.

    It is not a language model. It parses the task block and the transcript and
    emits the next sensible tool call. This keeps the demo offline, fast and
    reproducible while the surrounding runtime stays exactly the same as with a
    real model.
    """

    name = "mock"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def chat(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        purpose: str = "chat",
        temperature: float = 0.2,
    ) -> LLMResponse:
        time.sleep(self.settings.mock_latency)
        if purpose == "router":
            response = self._router(messages)
        elif purpose == "worker":
            response = self._worker(system, messages)
        elif purpose == "compact":
            response = LLMResponse(text=self._compact(messages))
        else:
            response = LLMResponse(text="（mock）收到。")
        prompt = system + "".join(m.get("content", "") for m in messages)
        response.usage = {
            "prompt_tokens": token_estimate(prompt),
            "completion_tokens": token_estimate(
                response.text + json.dumps([c.as_dict() for c in response.tool_calls], ensure_ascii=False)
            ),
        }
        return response

    # ------------------------------------------------------------------ router
    def _router(self, messages: list[dict[str, Any]]) -> LLMResponse:
        cards = _marker(messages[-1].get("content", "") if messages else "", BATCH_OPEN, BATCH_CLOSE)
        if not isinstance(cards, list):
            return LLMResponse(text="[]")
        decisions = []
        for card in cards:
            text = (card.get("text") or "").strip()
            kind = (card.get("kind") or "").lower()
            source = (card.get("source") or "").lower()
            subject = card.get("subject")
            related = card.get("related_task")
            low = text.lower()
            decision: dict[str, Any] = {"event_id": card.get("event_id")}

            if related:
                decision.update(
                    action="attach",
                    task_id=related.get("id"),
                    reason="同一主题已有活跃任务，交给原 Worker 保持连续",
                    channel=card.get("thread"),
                )
            elif source == "timer":
                decision.update(
                    action="act",
                    reason="周期性计划到期",
                    title=f"定时巡检：{subject or '系统'}",
                    assignment=text,
                    channel=card.get("thread"),
                )
            elif source == "mac":
                decision.update(
                    action="act",
                    reason="本机监控事件，交给桌面 Worker 判断是否需要人处理",
                    title=f"本机事件：{clip(text, 30)}",
                    assignment=text,
                    channel=card.get("thread"),
                )
            elif re.search(r"(告警|alert|p95|错误率|error rate|宕机|不可用|down|5xx|重复扣款|暴增)", low) or kind in (
                "alert",
                "ci_failed",
            ):
                decision.update(
                    action="act",
                    reason="生产告警，需要立即排查",
                    title=f"排查 {subject or '服务'} 生产异常",
                    assignment=(
                        f"{text}\n\n目标：定位根因、在沙箱内修复、验证并给出可交付结论。"
                        "生产配置变更必须先申请人工审批。修复后安排复查。"
                    ),
                    channel=card.get("thread"),
                )
            elif re.search(
                r"(请|麻烦|帮着|帮个忙|帮我|修复|改成|补充|提交|处理一下|跑一遍|完整回归|could you|please|fix|add)",
                low,
            ) and (card.get("addressed_to_agent") or "agent" in low or re.search(r"(帮我|麻烦|请|跑一遍)", low)):
                decision.update(
                    action="act",
                    reason="有人明确向 Agent 提出请求",
                    title=f"处理请求：{clip(text, 24)}",
                    assignment=text,
                    channel=card.get("thread"),
                )
            elif re.search(r"(慢|卡|超时|timeout|bug|问题|报错|失败|error|转圈|挂了|异常)", low) and re.search(
                r"(是不是|好像|听说|有人说|感觉|可能|吐槽|讨论|怀疑|有没有)", low
            ):
                decision.update(
                    action="speculate",
                    reason="未被点名，但包含可验证的工程信号；先静默调查",
                    title=f"主动巡查：{subject or '可疑服务'}",
                    assignment=(
                        f"{text}\n\n这是无人点名的环境信号。只做调查与验证："
                        "可以读代码、跑回归，但不得修改生产配置，也不得向外发消息，"
                        "除非找到可信、简单且可交付的结论。"
                    ),
                    channel=card.get("thread"),
                )
            elif re.search(r"(joined|left the channel|已加入|退出了|午饭|团建|排期|季度|节假日|投票|表情)", low):
                decision.update(action="ignore", reason="社交/流程噪音，不需要 Agent 参与")
            elif re.search(r"(报告|总结|摘要|日报|周报|digest)", low) and source in ("timer", "manual"):
                decision.update(
                    action="act",
                    reason="例行汇报请求",
                    title=f"生成摘要：{subject or '运行状态'}",
                    assignment=text,
                    channel=card.get("thread"),
                )
            else:
                decision.update(action="ignore", reason="没有明确请求，也没有可验证的工程信号")
            decisions.append(decision)
        return LLMResponse(text=json.dumps(decisions, ensure_ascii=False))

    # ------------------------------------------------------------------ worker
    def _worker(self, system: str, messages: list[dict[str, Any]]) -> LLMResponse:
        task = _marker(system, TASK_OPEN, TASK_CLOSE) or {}
        steps = _tool_sequence(messages)
        names = [s.name for s in steps]
        last_step = steps[-1] if steps else None
        last_result = last_step.result if last_step and last_step.result is not None else ""
        last_user = _last_user(messages)

        def count(name: str) -> int:
            return names.count(name)

        def has(name: str) -> bool:
            return name in names

        subject = task.get("subject") or self._guess_subject(system, messages) or "checkout-api"
        channel = (task.get("thread") or "").split(",")[0] or f"im:{subject}"
        goal = task.get("goal") or ""
        title = task.get("title") or ""
        mode = task.get("mode") or "normal"
        channels = task.get("channels") or [channel]
        channel = channels[0] if channels else channel

        # ---- scheduled digest ------------------------------------------------
        if "摘要" in title or "巡检" in title:
            if not has("observe_metrics"):
                return _tool_call("observe_metrics", service=subject)
            if not has("publish"):
                return _tool_call(
                    "publish",
                    channel=channel,
                    text=f"{subject} 巡检摘要：{clip(last_result or '指标正常', 220)}",
                    confidence=0.85,
                )
            return _tool_call("finish", summary="巡检摘要已发送", outcome="done")

        # ---- desktop watch ---------------------------------------------------
        desktop_task = (task.get("subject") or "") in ("local-files", "local-system") or (
            task.get("thread") or ""
        ).startswith("mac:")
        if desktop_task:
            event_text = re.sub(r"^\[[^\]]+\]\s+\S+\s+@\s+\S+：", "", last_user).strip()
            if last_step and last_step.name == "ask_user":
                if re.search(r"(DENIED|拒绝|canceled|取消)", last_result or "", re.IGNORECASE):
                    return _tool_call(
                        "finish",
                        summary="用户取消了本机文件处理；不做任何操作。",
                        outcome="silent",
                        quiet=True,
                    )
                return _tool_call(
                    "finish", summary="用户已确认知晓该本机文件。", outcome="done", quiet=True
                )
            needs_decision = (
                "需要确认" in event_text
                or "安装包" in event_text
                or "可执行" in event_text
                or re.search(r"\.(pkg|dmg|app|command|sh|bash|zsh|terminal)\b", event_text, re.IGNORECASE)
            )
            if needs_decision:
                if not has("ask_user"):
                    return _tool_call(
                        "ask_user",
                        question="这个安装包/可执行文件是你预期下载的吗？",
                        detail=clip(event_text, 300),
                    )
                if re.search(r"(DENIED|拒绝|canceled|取消)", last_result or "", re.IGNORECASE):
                    return _tool_call(
                        "finish", summary="用户取消了本机文件处理；不做任何操作。", outcome="silent", quiet=True
                    )
                return _tool_call("finish", summary="用户已确认知晓该本机文件。", outcome="done", quiet=True)
            if "磁盘" in event_text or "电量" in event_text or "空间" in event_text:
                if not has("publish"):
                    return _tool_call("publish", channel=channel, text=clip(event_text, 300), confidence=0.9)
                return _tool_call("finish", summary="本机系统提醒已发送", outcome="done")
            return _tool_call("finish", summary="本机事件无需提醒。", outcome="silent", quiet=True)

        # ---- timer recheck ---------------------------------------------------
        if "[定时器]" in last_user and "[定时计划]" not in last_user:
            schedule_at = max(
                (i for i, step in enumerate(steps) if step.name == "schedule_followup"), default=-1
            )
            since_schedule = steps[schedule_at + 1 :]
            if not any(step.name == "recall" for step in since_schedule):
                return _tool_call("recall", ref=f"task:{task.get('id')}")
            if not any(step.name == "observe_metrics" for step in since_schedule):
                return _tool_call("observe_metrics", service=subject)
            if last_step and last_step.name == "observe_metrics":
                if self._healthy(last_result):
                    return _tool_call(
                        "finish",
                        summary="复查确认指标恢复；按长期指令保持沉默，不重复通知。",
                        outcome="silent",
                        quiet=True,
                    )
                return _tool_call(
                    "publish",
                    channel=channel,
                    text=f"复查仍未恢复：{clip(last_result, 160)}。需要继续处理。",
                    confidence=0.9,
                )
            return _tool_call("finish", summary="复查结束", outcome="silent", quiet=True)

        # ---- async ReAct: long job returns Started, result arrives as an event ---
        if re.search(r"(完整回归|后台跑|异步回归|总结失败)", goal + title):
            if "[异步任务结果]" in last_user:
                if not has("publish"):
                    detail = re.sub(r"^\[异步任务结果\][^：]*：", "", last_user)
                    return _tool_call(
                        "publish",
                        channel=channel,
                        text=f"完整回归已结束（后台任务）：{clip(detail, 500)}",
                        confidence=0.9,
                    )
                return _tool_call("finish", summary="后台回归结果已汇总并发送", outcome="done")
            if not has("start_job"):
                return _tool_call(
                    "start_job",
                    name="checkout 完整回归",
                    command="python3 tests/check.py && python3 -c 'import time; time.sleep(1.5)'",
                )
            return LLMResponse(text="回归已在后台启动；本轮结束后，结果会作为新事件唤醒我。")

        # ---- proactive investigation ----------------------------------------
        if mode == "speculative":
            if not has("observe_metrics"):
                return _tool_call("observe_metrics", service=subject)
            if last_step and last_step.name == "observe_metrics" and "unknown" in last_result.lower():
                return _tool_call(
                    "finish",
                    summary="没有这个服务或没有可用指标，主动巡查到此为止，保持沉默。",
                    outcome="silent",
                    quiet=True,
                )
            if not has("search_code"):
                return _tool_call("search_code", pattern="RETRY_TIMEOUT_MS")
            if last_step and last_step.name == "search_code" and re.search(
                r"(no matches|未找到|no files)", last_result, re.IGNORECASE
            ):
                return _tool_call(
                    "finish",
                    summary="没有找到相关代码线索，主动巡查到此为止，保持沉默。",
                    outcome="silent",
                    quiet=True,
                )
            if not has("read_file"):
                path = self._path_from(last_result) or "src/checkout/payment.py"
                return _tool_call("read_file", path=path)
            if not has("run_shell"):
                return _tool_call("run_shell", command="python3 tests/check.py")
            if last_step and last_step.name == "run_shell" and "PASS" in last_result:
                return _tool_call(
                    "finish",
                    summary="回归测试通过，未复现问题；不打扰人。",
                    outcome="silent",
                    quiet=True,
                )
            if not has("remember"):
                return _tool_call(
                    "remember",
                    key=f"draft_patch:{subject}",
                    value="将 RETRY_TIMEOUT_MS 从 800 提高到 2500，并补充重试上限。等待人工确认后再落地。",
                )
            if not has("publish"):
                observed = next(
                    (step.result for step in steps if step.name == "observe_metrics" and step.result),
                    last_result,
                )
                proposal = self._proposal(subject, observed)
                return _tool_call("publish", channel=channel, text=proposal, confidence=0.86)
            return _tool_call(
                "finish",
                summary="已把可信的主动发现作为建议交付；未修改生产配置。",
                outcome="proposed",
            )

        # ---- incident / normal engineering work ------------------------------
        if not has("observe_metrics"):
            return _tool_call("observe_metrics", service=subject)
        if not has("search_code"):
            return _tool_call("search_code", pattern="RETRY_TIMEOUT_MS")
        if not has("read_file"):
            path = self._path_from(last_result) or "src/checkout/payment.py"
            return _tool_call("read_file", path=path)
        if not has("apply_patch"):
            return _tool_call(
                "apply_patch",
                path="src/checkout/payment.py",
                old_string="RETRY_TIMEOUT_MS = 800",
                new_string="RETRY_TIMEOUT_MS = 2500  # 800ms caused retry storms and duplicate charges",
            )
        if not has("run_shell"):
            return _tool_call("run_shell", command="python3 tests/check.py")
        if last_step and last_step.name == "run_shell" and "FAIL" in last_result:
            return _tool_call(
                "publish",
                channel=channel,
                text=f"修复后回归仍失败，需要人工介入：{clip(last_result, 180)}",
                confidence=0.9,
            )
        denied = any(
            re.search(r"(DENIED|拒绝|denied)", step.result or "", re.IGNORECASE)
            for step in steps
            if step.name == "apply_prod_config"
        )
        failed_test = any(
            "FAIL" in (step.result or "") for step in steps if step.name == "run_shell"
        )
        if (denied or failed_test) and has("publish"):
            return _tool_call(
                "finish",
                summary="修复已停在需要人工决定的位置，结束本轮并保持任务阻塞。",
                outcome="blocked",
            )
        if not has("apply_prod_config"):
            return _tool_call(
                "apply_prod_config",
                path="config/prod.yaml",
                content="retry_timeout_ms: 2500\nretry_max_attempts: 3\n",
                reason="生产 retry 超时仍是 800ms，需要随修复一起发布",
            )
        if last_step and last_step.name == "apply_prod_config" and re.search(
            r"(DENIED|拒绝|denied)", last_result, re.IGNORECASE
        ):
            return _tool_call(
                "publish",
                channel=channel,
                text="生产配置变更被审批拒绝。代码修复与回归验证已完成，等待人工决定下一步。",
                confidence=0.9,
            )
        if has("publish") and has("schedule_followup"):
            # A follow-up event arrived while waiting: acknowledge quietly.
            return LLMResponse(text="已记录该事件，不需要额外动作；继续等待已安排的复查。")
        if not has("publish"):
            return _tool_call(
                "publish",
                channel=channel,
                text=self._incident_report(subject, steps),
                confidence=0.92,
            )
        if not has("schedule_followup"):
            return _tool_call(
                "schedule_followup",
                delay_seconds=6,
                reason="部署后复查 checkout-api 的 p95 与错误率是否稳定恢复",
            )
        return LLMResponse(text="本轮工作已交付；等待复查触发下一次运行。")

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _healthy(result: str) -> bool:
        low = result.lower()
        return "healthy" in low or "状态=健康" in result or "degraded=false" in low

    @staticmethod
    def _path_from(result: str) -> str | None:
        # Prefer the definition line over the first .py path in the result.
        for line in (result or "").splitlines():
            if re.match(r"\s*RETRY_TIMEOUT_MS\s*=", line):
                match = re.search(r"([\w./-]+\.py)", line)
                if match:
                    return match.group(1)
        match = re.search(r"([\w./-]+\.py)(?::\d+)?", result or "")
        return match.group(1) if match else None

    @staticmethod
    def _guess_subject(system: str, messages: list[dict[str, Any]]) -> str | None:
        haystack = system + " " + " ".join(m.get("content", "") for m in messages[-3:])
        match = re.search(r"\b([a-z][a-z0-9]*(?:-[a-z0-9]+)+)\b", haystack)
        return match.group(1) if match else None

    @staticmethod
    def _incident_report(subject: str, steps: list[_Step]) -> str:
        observed = next((s.result for s in steps if s.name == "observe_metrics" and s.result), "")
        return (
            f"已定位 {subject} 异常：重试超时仅 800ms，高峰期形成重试风暴，"
            f"造成 p95 升高与重复扣款（观测：{clip(observed, 90)}）。"
            "已把重试超时提高到 2500ms 并补充重试上限，回归测试通过，生产配置已发布。"
            "已安排复查。"
        )

    @staticmethod
    def _proposal(subject: str, observed: str) -> str:
        return (
            f"主动巡查：{subject} 的 retry 超时常年只有 800ms，"
            f"和近期 p95 异常吻合，回归测试可稳定复现（观测：{clip(observed, 80)}）。"
            "建议提高到 2500ms，并限制最大重试次数。"
            "我只做了调查和验证，没有修改生产配置；补丁要点已记录，等你确认后再落地。"
        )

    @staticmethod
    def _compact(messages: list[dict[str, Any]]) -> str:
        lines = []
        for msg in messages:
            content = (msg.get("content") or "").strip()
            if not content:
                continue
            if msg.get("tool_calls"):
                content = "调用工具 " + ", ".join(c["name"] for c in msg["tool_calls"])
            lines.append(f"- {clip(content, 90)}")
        return "；".join(lines)[:400]


class DeepSeekMessagesLLM:
    """DeepSeek's official Messages API (Anthropic-compatible wire format).

    Endpoint: ``https://api.deepseek.com/anthropic/v1/messages`` by default.
    Authentication accepts either ``x-dsh-auth-token`` (the local DSH account
    grant, used by ``alwayson connect``) or an explicit header such as
    ``x-api-key``/``authorization``.
    """

    name = "deepseek-messages"

    def __init__(self, settings: Settings) -> None:
        if not settings.api_key:
            raise LLMError(
                "No credential. Run `alwayson connect --from-dsh`, or set AOA_API_KEY. "
                "Use AOA_LLM=mock for the offline demo."
            )
        self.settings = settings
        base = settings.base_url.rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        self.url = base + "/messages"
        headers = {
            "content-type": "application/json",
            "anthropic-version": "2023-06-01",
            "user-agent": settings.user_agent,
        }
        if settings.auth_header:
            headers[settings.auth_header.lower()] = settings.api_key
        elif settings.api_key.startswith("sk-"):
            # DeepSeek platform API key on the Messages endpoint.
            headers["x-api-key"] = settings.api_key
        else:
            # DSH account grant imported by `alwayson connect`.
            headers["x-dsh-auth-token"] = settings.api_key
        if settings.user_id:
            headers["x-deepseek-harness-user-id"] = settings.user_id
        self.headers = headers

    # ------------------------------------------------------------------ wire
    def _wire_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        wire: list[dict[str, Any]] = []
        pending_results: list[dict[str, Any]] = []

        def flush_results() -> None:
            if pending_results:
                wire.append({"role": "user", "content": list(pending_results)})
                pending_results.clear()

        for message in messages:
            role = message.get("role")
            content = message.get("content") or ""
            if role == "tool":
                pending_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": message.get("tool_call_id"),
                        "content": str(content),
                    }
                )
                continue
            flush_results()
            if role == "assistant":
                blocks: list[dict[str, Any]] = []
                if content.strip():
                    blocks.append({"type": "text", "text": content})
                for call in message.get("tool_calls") or []:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call["id"],
                            "name": call["name"],
                            "input": call.get("arguments") or {},
                        }
                    )
                if blocks:
                    wire.append({"role": "assistant", "content": blocks})
            elif role == "user":
                if not content.strip():
                    continue
                block = {"type": "text", "text": content}
                if (
                    wire
                    and wire[-1]["role"] == "user"
                    and all(part.get("type") == "text" for part in wire[-1]["content"])
                ):
                    wire[-1]["content"].append(block)
                else:
                    wire.append({"role": "user", "content": [block]})
        flush_results()
        if wire and wire[0]["role"] == "assistant":
            wire.insert(0, {"role": "user", "content": [{"type": "text", "text": "[会话开始]"}]})
        return wire

    @staticmethod
    def _wire_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        mapped = []
        for tool in tools:
            if "function" in tool:
                function = tool["function"]
                mapped.append(
                    {
                        "name": function["name"],
                        "description": function.get("description", ""),
                        "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
                    }
                )
            else:
                mapped.append(tool)
        return mapped

    # ------------------------------------------------------------------ call
    def chat(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        purpose: str = "chat",
        temperature: float = 0.2,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.settings.model,
            "max_tokens": self.settings.max_tokens,
            "stream": False,
            "thinking": {"type": "disabled"},
            "messages": self._wire_messages(messages),
            "temperature": temperature,
        }
        if system.strip():
            body["system"] = system
        if tools:
            body["tools"] = self._wire_tools(tools)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        error: Exception | None = None
        for attempt in range(3):
            try:
                request = urllib.request.Request(
                    self.url, data=payload, headers=self.headers, method="POST"
                )
                with urllib.request.urlopen(request, timeout=180) as response:
                    raw = json.loads(response.read().decode("utf-8"))
                if raw.get("type") == "error":
                    raise LLMError(f"DeepSeek Messages error: {raw.get('error')}")
                text_parts: list[str] = []
                calls: list[ToolCall] = []
                for block in raw.get("content") or []:
                    if block.get("type") == "text":
                        text_parts.append(block.get("text") or "")
                    elif block.get("type") == "tool_use":
                        args = block.get("input")
                        calls.append(
                            ToolCall(
                                block.get("id") or new_id("call"),
                                block.get("name", ""),
                                args if isinstance(args, dict) else {},
                            )
                        )
                usage = raw.get("usage") or {}
                return LLMResponse(
                    text="".join(text_parts),
                    tool_calls=calls,
                    usage={
                        "prompt_tokens": int(usage.get("input_tokens", 0)),
                        "completion_tokens": int(usage.get("output_tokens", 0)),
                    },
                )
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:600]
                error = LLMError(f"HTTP {exc.code} from {self.url}: {detail}")
                if exc.code in (400, 401, 403, 404):
                    break
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
                error = LLMError(f"DeepSeek Messages request failed: {exc}")
            time.sleep(min(8.0, 0.8 * (2**attempt)))
        raise error or LLMError("DeepSeek Messages request failed")


class OpenAICompatLLM:
    """Minimal OpenAI-compatible chat-completions client with tool calling."""

    name = "openai-compat"

    def __init__(self, settings: Settings) -> None:
        if not settings.api_key:
            raise LLMError(
                "AOA_API_KEY / DEEPSEEK_API_KEY is not set. "
                "Use AOA_LLM=mock for the offline demo, or provide a key for a real model."
            )
        self.settings = settings
        self.url = settings.base_url.rstrip("/") + "/chat/completions"

    def _wire_messages(self, system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        wire: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for msg in messages:
            role = msg.get("role")
            if role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
                calls = msg.get("tool_calls") or []
                if calls:
                    entry["tool_calls"] = [
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {
                                "name": call["name"],
                                "arguments": json.dumps(call.get("arguments") or {}, ensure_ascii=False),
                            },
                        }
                        for call in calls
                    ]
                wire.append(entry)
            elif role == "tool":
                wire.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg.get("tool_call_id"),
                        "content": msg.get("content") or "",
                    }
                )
            else:
                wire.append({"role": role, "content": msg.get("content") or ""})
        return wire

    def chat(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        purpose: str = "chat",
        temperature: float = 0.2,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.settings.model,
            "messages": self._wire_messages(system, messages),
            "temperature": temperature,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.settings.api_key}",
        }
        error: Exception | None = None
        for attempt in range(3):
            try:
                request = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
                with urllib.request.urlopen(request, timeout=120) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                message = payload["choices"][0]["message"]
                calls = []
                for call in message.get("tool_calls") or []:
                    function = call.get("function") or {}
                    args = parse_json_loose(function.get("arguments") or "{}") or {}
                    calls.append(ToolCall(call.get("id") or new_id("call"), function.get("name", ""), args))
                usage = payload.get("usage") or {}
                return LLMResponse(
                    text=message.get("content") or "",
                    tool_calls=calls,
                    usage={
                        "prompt_tokens": int(usage.get("prompt_tokens", 0)),
                        "completion_tokens": int(usage.get("completion_tokens", 0)),
                    },
                )
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:400]
                error = LLMError(f"HTTP {exc.code} from {self.url}: {detail}")
                if exc.code in (400, 401, 403, 404):
                    break
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
                error = LLMError(f"LLM request failed: {exc}")
            time.sleep(min(8.0, 0.8 * (2**attempt)))
        raise error or LLMError("LLM request failed")


def build_llm(settings: Settings) -> LLM:
    kind = (settings.llm or "mock").lower()
    if kind in ("mock", "offline", "sim"):
        return MockLLM(settings)
    if kind in ("deepseek-messages", "deepseek-account", "messages", "dsh"):
        return DeepSeekMessagesLLM(settings)
    if kind in ("deepseek", "openai", "compat", "openai-compat"):
        return OpenAICompatLLM(settings)
    raise LLMError(f"Unknown AOA_LLM={settings.llm!r}")
