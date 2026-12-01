"""Tools available to a Worker inside its session.

Risk levels are enforced by the Worker loop, not by the model: ``high`` tools are
turned into a Deferred Tool Call (a human approval card) and the Run ends instead
of blocking. The tool body below only contains the *execution*, which runs after
approval or when explicitly allowed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .capabilities import DEEP_SEARCH, VOICE_CALL
from .config import Settings
from .console import Console
from .memory import Memory
from .outbox import NotificationGate
from .sandbox import Sandbox, SandboxError
from .store import Store
from .util import clip


class ToolError(RuntimeError):
    pass


@dataclass
class ToolResult:
    output: str
    ok: bool = True
    done: bool = False
    outcome: str = "done"
    quiet: bool = False
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolContext:
    store: Store
    settings: Settings
    sandbox: Sandbox
    memory: Memory
    gate: NotificationGate
    console: Console
    task: dict
    session: dict
    run_id: str | None = None
    channels: list[str] = field(default_factory=list)
    metrics: Callable[[str], str] | None = None
    recall: Callable[[str], str] | None = None
    background: Callable[[str, str], str] | None = None
    allow_risky: bool = False
    profile_id: str | None = None


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Callable[[ToolContext, dict], ToolResult]
    risk: str = "low"


# --------------------------------------------------------------------- handlers
def _observe_metrics(ctx: ToolContext, args: dict) -> ToolResult:
    service = str(args.get("service") or ctx.task.get("subject") or "checkout-api")
    if ctx.metrics is None:
        return ToolResult(f"observability service={service}: no metrics provider configured")
    return ToolResult(ctx.metrics(service))


def _search_code(ctx: ToolContext, args: dict) -> ToolResult:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        raise ToolError("pattern is required")
    hits = ctx.sandbox.search(pattern, glob=args.get("glob"), limit=int(args.get("limit") or 20))
    if not hits:
        return ToolResult(f"search_code pattern={pattern!r} → no matches in workspace")
    return ToolResult(f"search_code pattern={pattern!r} → {len(hits)} matches\n" + "\n".join(hits))


def _read_file(ctx: ToolContext, args: dict) -> ToolResult:
    path = str(args.get("path") or "")
    content = ctx.sandbox.read_text(path)
    return ToolResult(f"{path} ({len(content.splitlines())} lines)\n{content}")


def _apply_patch(ctx: ToolContext, args: dict) -> ToolResult:
    path = str(args.get("path") or "")
    if "config/prod" in path.replace("\\", "/") or path.endswith("prod.yaml"):
        raise ToolError("生产配置必须使用 apply_prod_config 并经过人工审批，不能用 apply_patch 绕过")
    old = str(args.get("old_string") or "")
    new = str(args.get("new_string") or "")
    if not old:
        raise ToolError("old_string is required (use write_file for new files)")
    content = ctx.sandbox.read_text(path)
    if old not in content:
        raise ToolError(f"old_string not found in {path}")
    if content.count(old) > 1:
        raise ToolError(f"old_string appears {content.count(old)} times in {path}; make it unique")
    ctx.sandbox.write_text(path, content.replace(old, new, 1))
    ctx.store.metric("code_patches")
    return ToolResult(f"patched {path}: replaced 1 occurrence ({len(old)} → {len(new)} chars)")


def _run_shell(ctx: ToolContext, args: dict) -> ToolResult:
    command = str(args.get("command") or "")
    if not command:
        raise ToolError("command is required")
    if "config/prod" in command or "prod.yaml" in command:
        if not re.match(r"^\s*(cat|grep|head|tail|ls|wc|diff|stat|file)\b", command):
            raise ToolError("生产配置必须使用 apply_prod_config 并经过人工审批，不能用 shell 绕过")
    timeout = float(args.get("timeout_s") or 20)
    result = ctx.sandbox.shell(command, timeout_s=min(60.0, max(1.0, timeout)))
    ctx.store.metric("shell_commands")
    return ToolResult(f"$ {command}\nexit={result.exit_code}\n{result.output}", ok=result.exit_code == 0)


def _apply_prod_config(ctx: ToolContext, args: dict) -> ToolResult:
    path = str(args.get("path") or "config/prod.yaml")
    content = str(args.get("content") or "")
    if not content.strip():
        raise ToolError("content is required")
    ctx.sandbox.write_text(path, content)
    ctx.store.metric("prod_config_applied")
    return ToolResult(f"已发布到生产：{path}（{len(content)} bytes）\n{content}")


def _deep_search(ctx: ToolContext, args: dict) -> ToolResult:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("query is required")
    try:
        limit = int(args.get("limit") or 5)
    except (TypeError, ValueError):
        limit = 5
    hits = DEEP_SEARCH.search(query, limit=max(1, min(5, limit)))
    lines = [f"deep search provider={DEEP_SEARCH.name} (mock; not live web data)", f"query: {query}"]
    for index, hit in enumerate(hits, 1):
        lines.append(f"{index}. {hit.title} · {hit.url}\n   {hit.snippet}")
    body = "\n".join(lines)
    artifact = ctx.store.save_artifact(
        kind="research",
        title=f"deep search: {clip(query, 80)}",
        body=body,
        thread_key=ctx.task.get("thread_key"),
        task_id=ctx.task.get("id"),
        session_id=ctx.session.get("id"),
    )
    return ToolResult(f"{body}\n\nartifact={artifact}")


def _voice_call(ctx: ToolContext, args: dict) -> ToolResult:
    to = str(args.get("to") or "").strip()
    objective = str(args.get("objective") or "").strip()
    consent = bool(args.get("consent"))
    if not consent:
        raise ToolError("explicit consent is required before placing a call")
    try:
        transcript = VOICE_CALL.call(
            to=to,
            objective=objective,
            allow_recording=bool(args.get("allow_recording")),
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return ToolResult(transcript)


def _remember(ctx: ToolContext, args: dict) -> ToolResult:
    key = str(args.get("key") or "").strip()
    value = str(args.get("value") or "").strip()
    if not key or not value:
        raise ToolError("key and value are required")
    scope = str(args.get("scope") or "note").lower()
    if scope == "profile" and ctx.profile_id:
        ctx.store.memory_set(f"profile:{ctx.profile_id}", key, value, pinned=False)
        label = f"profile:{ctx.profile_id}"
    elif scope == "instruction" or args.get("long_term"):
        ctx.store.memory_set("instruction", key, value, pinned=True)
        label = "长期指令"
    else:
        ctx.memory.remember(key, value)
        label = "笔记"
    return ToolResult(f"已写入记忆 {key}（{label}，{len(value)} 字符）")


def _recall(ctx: ToolContext, args: dict) -> ToolResult:
    ref = str(args.get("ref") or "")
    if not ref:
        raise ToolError("ref is required, e.g. task:<id> or thread:<key>")
    if ctx.recall is None:
        return ToolResult("recall unavailable")
    return ToolResult(ctx.recall(ref))


def _read_artifact(ctx: ToolContext, args: dict) -> ToolResult:
    artifact_id = str(args.get("artifact_id") or "")
    artifact = ctx.store.get_artifact(artifact_id)
    if not artifact:
        raise ToolError(f"artifact not found: {artifact_id}")
    offset = max(0, int(args.get("offset") or 0))
    limit = min(8000, max(200, int(args.get("limit") or 4000)))
    body = artifact["body"]
    chunk = body[offset : offset + limit]
    suffix = "" if offset + limit >= len(body) else f"\n…（剩余 {len(body) - offset - limit} 字符，继续调用时 offset={offset + limit}）"
    return ToolResult(f"artifact {artifact_id} · {artifact['title']} · range {offset}:{offset + len(chunk)}/{len(body)}\n{chunk}{suffix}")


def _schedule_followup(ctx: ToolContext, args: dict) -> ToolResult:
    try:
        delay = float(args.get("delay_seconds") or 5)
    except (TypeError, ValueError):
        delay = 5.0
    delay = min(3600.0, max(1.0, delay))
    reason = str(args.get("reason") or "follow-up")
    task = ctx.task
    timer_id = ctx.store.add_timer(
        kind="followup",
        name="follow-up",
        prompt=reason,
        delay_s=ctx.settings.scaled(delay),
        session_id=ctx.session["id"],
        task_id=task.get("id"),
        thread_key=task.get("thread_key"),
        subject=task.get("subject"),
    )
    ctx.store.update_task(task["id"], progress=f"等待复查：{clip(reason, 120)}")
    ctx.store.metric("timers_scheduled", tags={"kind": "followup"})
    ctx.console.log("TIMER", f"安排复查 {timer_id}，{delay:g}s 后唤醒会话 {ctx.session['id']}")
    return ToolResult(
        f"已安排 follow-up {timer_id}（{delay:g}s 后触发，物理时间已按 demo speed 缩放）。"
        "本轮可以结束；到期后系统会以新事件唤醒本会话。"
    )


def _publish(ctx: ToolContext, args: dict) -> ToolResult:
    text = str(args.get("text") or "")
    if not text.strip():
        raise ToolError("text is required")
    channel = str(args.get("channel") or (ctx.channels[0] if ctx.channels else ctx.task.get("thread_key") or "console"))
    confidence = float(args.get("confidence") or 0.8)
    result = ctx.gate.publish(
        task=ctx.task,
        session=ctx.session,
        channel=channel,
        text=text,
        confidence=confidence,
        kind=str(args.get("kind") or "report"),
    )
    if result.get("sent"):
        ctx.store.update_task(ctx.task["id"], progress=f"已向 {channel} 汇报：{clip(text, 100)}")
        return ToolResult(f"消息已进入 Outbox：{result['message_id']} → {channel}")
    return ToolResult(f"按通知策略保持沉默：{result.get('reason')}")


def _start_job(ctx: ToolContext, args: dict) -> ToolResult:
    name = str(args.get("name") or "background job")
    command = str(args.get("command") or "")
    if not command:
        raise ToolError("command is required")
    if ctx.background is None:
        raise ToolError("background jobs are not available in this runtime")
    job_id = ctx.store.create_job(
        session_id=ctx.session["id"], task_id=ctx.task.get("id"), name=name, command=command
    )
    ctx.background(job_id, command)
    ctx.store.metric("jobs_started")
    ctx.console.log("WORKER", f"启动后台任务 {job_id}「{name}」；本轮可以继续，结果将作为新事件返回")
    return ToolResult(
        f"Started job {job_id}「{name}」。它会在后台执行；完成后系统会以 [异步任务结果] 事件唤醒本会话，"
        "你不需要等待。现在可以结束本回合或继续处理别的事。"
    )


def _ask_user(ctx: ToolContext, args: dict) -> ToolResult:
    question = str(args.get("question") or "").strip()
    if not question:
        raise ToolError("question is required")
    return ToolResult(f"用户已确认：{question}")


def _finish(ctx: ToolContext, args: dict) -> ToolResult:
    outcome = str(args.get("outcome") or "done")
    summary = str(args.get("summary") or "")
    if outcome not in ("done", "blocked", "silent", "proposed", "failed"):
        outcome = "done"
    return ToolResult(
        f"任务结束（{outcome}）：{clip(summary, 300)}",
        done=True,
        outcome=outcome,
        quiet=bool(args.get("quiet")),
        meta={"summary": summary},
    )


# ------------------------------------------------------------------ registries
def _tool(name: str, description: str, parameters: dict, handler: Callable, risk: str = "low") -> Tool:
    return Tool(name, description, parameters, handler, risk)


TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        _tool(
            "observe_metrics",
            "读取服务的可观测指标（p95、错误率、健康状态）。先观察事实再行动。",
            {"type": "object", "properties": {"service": {"type": "string", "description": "服务名，例如 checkout-api"}}, "required": ["service"]},
            _observe_metrics,
        ),
        _tool(
            "search_code",
            "在沙箱工作目录中按正则搜索代码，返回 path:line: text。",
            {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "glob": {"type": "string", "description": "文件名 glob，例如 *.py"},
                    "limit": {"type": "integer"},
                },
                "required": ["pattern"],
            },
            _search_code,
        ),
        _tool(
            "read_file",
            "读取沙箱内的文本文件。",
            {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            _read_file,
        ),
        _tool(
            "apply_patch",
            "对文件做一次精确替换（old_string 必须唯一）。适合小修复。",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                },
                "required": ["path", "old_string", "new_string"],
            },
            _apply_patch,
            risk="medium",
        ),
        _tool(
            "run_shell",
            "在沙箱工作目录执行命令并返回输出，例如运行回归测试。",
            {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "timeout_s": {"type": "number"},
                },
                "required": ["command"],
            },
            _run_shell,
            risk="medium",
        ),
        _tool(
            "apply_prod_config",
            "把配置发布到生产环境。高风险操作，会暂停会话并请求人工审批。",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "reason": {"type": "string", "description": "给审批人的一句话理由"},
                },
                "required": ["path", "content", "reason"],
            },
            _apply_prod_config,
            risk="high",
        ),
        _tool(
            "remember",
            "写入跨运行保留的笔记（或长期指令）。",
            {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "value": {"type": "string"},
                    "long_term": {"type": "boolean"},
                    "scope": {"type": "string", "enum": ["note", "instruction", "profile"]},
                },
                "required": ["key", "value"],
            },
            _remember,
        ),
        _tool(
            "recall",
            "按引用链找回历史：task:<id> / thread:<key> / session:<id> / event:<id>。",
            {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]},
            _recall,
        ),
        _tool(
            "read_artifact",
            "分段读取被溢出到上下文窗口之外的 artifact。",
            {
                "type": "object",
                "properties": {
                    "artifact_id": {"type": "string"},
                    "offset": {"type": "integer"},
                    "limit": {"type": "integer"},
                },
                "required": ["artifact_id"],
            },
            _read_artifact,
        ),
        _tool(
            "schedule_followup",
            "在未来某个时间重新唤醒本会话（一次性的复查/跟进），随后结束当前回合。",
            {
                "type": "object",
                "properties": {
                    "delay_seconds": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["delay_seconds", "reason"],
            },
            _schedule_followup,
        ),
        _tool(
            "start_job",
            "启动一个耗时后台任务（异步 ReAct）。立即返回 Started，不阻塞当前会话。",
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "command": {"type": "string"},
                },
                "required": ["name", "command"],
            },
            _start_job,
        ),
        _tool(
            "publish",
            "向用户渠道发送结果/问题。只在有结果、需要决定或无法完成时使用。",
            {
                "type": "object",
                "properties": {
                    "channel": {"type": "string"},
                    "text": {"type": "string"},
                    "confidence": {"type": "number", "description": "0-1，主动任务的结论需要更高置信度"},
                    "kind": {"type": "string", "enum": ["report", "question", "escalation"]},
                },
                "required": ["text"],
            },
            _publish,
        ),
        _tool(
            "ask_user",
            "弹出「确认 / 取消」二选一对话框，并把用户的选择返回给你。问题必须是能用是/否回答的一句话；确认不会自动执行任何文件操作。",
            {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "给用户看的一句话问题"},
                    "detail": {"type": "string", "description": "可选：补充说明，例如文件大小/位置/风险"},
                },
                "required": ["question"],
            },
            _ask_user,
            risk="high",
        ),
        _tool(
            "deep_search",
            "使用可插拔的 DeepSearch provider 做资料检索；返回 mock 结果时必须在报告中标注为 mock。",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
            _deep_search,
        ),
        _tool(
            "voice_call",
            "通过可插拔的 VoiceCall provider 发起电话；必须取得明确 consent，高风险，默认走人工审批。",
            {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "被叫号码或测试标识"},
                    "objective": {"type": "string"},
                    "consent": {"type": "boolean"},
                    "allow_recording": {"type": "boolean"},
                },
                "required": ["to", "objective", "consent"],
            },
            _voice_call,
            risk="high",
        ),
        _tool(
            "finish",
            "结束当前任务。quiet=true 表示无需通知用户。",
            {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "outcome": {"type": "string", "enum": ["done", "blocked", "silent", "proposed", "failed"]},
                    "quiet": {"type": "boolean"},
                },
                "required": ["summary"],
            },
            _finish,
        ),
    ]
}


DESKTOP_TOOLS = ("publish", "ask_user", "remember", "recall", "finish")


def desktop_tool_specs() -> list[dict]:
    """A watched Mac is not a code sandbox: no shell, no file edits, no metrics."""
    return [spec for spec in worker_tool_specs() if spec["function"]["name"] in DESKTOP_TOOLS]


def worker_tool_specs() -> list[dict]:
    """OpenAI-compatible function definitions (risk metadata is not exposed)."""
    specs = []
    for tool in TOOLS.values():
        specs.append(
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
        )
    return specs


def execute_tool(ctx: ToolContext, name: str, args: dict) -> ToolResult:
    tool = TOOLS.get(name)
    if tool is None:
        return ToolResult(f"ERROR: unknown tool {name!r}", ok=False)
    ctx.store.metric("tool_calls", tags={"name": name})
    try:
        return tool.handler(ctx, args or {})
    except (ToolError, SandboxError) as exc:
        return ToolResult(f"ERROR: {exc}", ok=False)
    except Exception as exc:  # a tool must never take the runtime down
        ctx.store.metric("tool_errors", tags={"name": name})
        return ToolResult(f"ERROR: {type(exc).__name__}: {exc}", ok=False)
