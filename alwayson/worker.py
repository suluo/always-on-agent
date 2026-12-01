"""Worker: one isolated Session per Task, executed in short Runs.

A Run wakes a session, replays its durable log into a model context, executes a
bounded ReAct loop, and goes back to sleep. High-risk tool calls are turned into
deferred approvals; long work can be started as a background job whose result
arrives later as a new event.
"""

from __future__ import annotations

from collections.abc import Callable

from .approvals import Approvals
from .config import Settings
from .console import Console
from .context import SessionContext
from .llm import LLM
from .memory import ChainOfRecall, Memory
from .outbox import NotificationGate
from .profiles import WorkerProfile, get_profile, profile_tool_specs
from .prompts import desktop_system_prompt, worker_system_prompt
from .sandbox import Sandbox
from .store import FINAL_TASK_STATUSES, Store
from .tools import TOOLS, ToolContext, ToolResult, execute_tool
from .util import clip, uj

TERMINAL_STATUSES = set(FINAL_TASK_STATUSES) | {"blocked"}
STATUS_FOR_OUTCOME = {
    "done": "done",
    "silent": "silent",
    "proposed": "proposed",
    "blocked": "blocked",
    "failed": "failed",
    "idle": "active",
    "max_steps": "active",
}


class SimulatedCrash(RuntimeError):
    """Injected failure used by the chaos demo/test to exercise the Watchdog."""


class Worker:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        llm: LLM,
        console: Console,
        context: SessionContext,
        memory: Memory,
        recall: ChainOfRecall,
        sandbox: Sandbox,
        gate: NotificationGate,
        approvals: Approvals | None = None,
        metrics_provider: Callable[[str], str] | None = None,
        background: Callable[[str, str], str] | None = None,
        workspaces=None,
        metrics_for: Callable | None = None,
    ) -> None:
        self.store = store
        self.settings = settings
        self.llm = llm
        self.console = console
        self.context = context
        self.memory = memory
        self.recall = recall
        self.sandbox = sandbox
        self.gate = gate
        self.approvals = approvals
        self.metrics_provider = metrics_provider
        self.background = background
        self.workspaces = workspaces
        self.metrics_for = metrics_for

    # ------------------------------------------------------------------ public
    def run(self, session_id: str, events: list[dict]) -> str:
        session = self.store.get_session(session_id)
        if not session:
            for event in events:
                self.store.finish_event(event["id"], "dead", "session missing")
            return "missing"
        task = self.store.get_task(session.get("task_id") or "") if session.get("task_id") else None
        if task is None:
            self.console.log("WORKER", f"会话 {session_id} 没有任务，跳过")
            for event in events:
                self.store.finish_event(event["id"], "dead", "task missing")
            return "missing"
        if task["status"] in TERMINAL_STATUSES:
            for event in events:
                self.store.finish_event(event["id"], "ignored", f"task already {task['status']}")
            self.console.log(
                "WORKER", f"任务 {task['id']} 已结束（{task['status']}），事件不再唤醒会话"
            )
            return "skipped"

        profile = get_profile(task.get("profile_id") or session.get("profile_id"))
        sandbox = (
            self.workspaces.for_task(task["id"])
            if self.workspaces is not None and profile.isolated_workspace
            else self.sandbox
        )
        metrics = self.metrics_for(sandbox.root) if self.metrics_for else self.metrics_provider

        self.context.repair_dangling_tool_calls(session_id)
        run_id = self.store.start_run(session_id, "worker", events[0]["id"] if events else None)
        self.store.set_session_status(session_id, "running")
        self.store.touch_session(session_id)

        for event in events:
            if not self._event_logged(session_id, event["id"]):
                self.store.append_log(
                    session_id,
                    "user",
                    "message",
                    {"text": self._format_event(event), "event_id": event["id"]},
                    run_id=run_id,
                )
            self.store.metric("runs_woken")

        channels = [row["key"] for row in self.store.threads_for_session(session_id)]
        if not channels and task.get("thread_key"):
            channels = [task["thread_key"]]
        specs = profile_tool_specs(profile)
        self.console.log(
            "WORKER",
            f"唤醒 {session_id}（{run_id}）· 任务 {task['id']}「{clip(task['title'], 30)}」"
            f" · profile {profile.name} · 事件 {len(events)}",
        )

        steps = 0
        tokens_in = 0
        tokens_out = 0
        outcome = "idle"
        try:
            system = self._system(task, session, channels, profile, sandbox)
            self.context.maybe_compact(session, system)
            session = self.store.get_session(session_id)  # summary may have changed
            messages = self.context.build(session)  # type: ignore[arg-type]
            self._preview_context(run_id, system, messages)

            while steps < self.settings.max_steps:
                steps += 1
                self.store.touch_session(session_id)
                task = self.store.get_task(task["id"]) or task
                system = self._system(task, session, channels, profile, sandbox)
                response = self.llm.chat(
                    system=system,
                    messages=messages,
                    tools=specs,
                    purpose="worker",
                )
                usage = response.usage or {}
                tokens_in += int(usage.get("prompt_tokens", 0))
                tokens_out += int(usage.get("completion_tokens", 0))
                self.store.update_run(
                    run_id, steps=steps, tokens_in=tokens_in, tokens_out=tokens_out
                )
                self.store.touch_session(session_id)

                if not response.tool_calls:
                    if response.text:
                        self.store.append_log(
                            session_id, "assistant", "message", {"text": response.text}, run_id=run_id
                        )
                    self.console.log("WORKER", f"回合结束（会话休眠）：{clip(response.text or '无输出', 100)}")
                    break

                calls = [call.as_dict() for call in response.tool_calls]
                self.store.append_log(
                    session_id,
                    "assistant",
                    "tool_call",
                    {"text": response.text, "tool_calls": calls},
                    run_id=run_id,
                )
                messages.append({"role": "assistant", "content": response.text, "tool_calls": calls})

                for call in response.tool_calls:
                    tool = TOOLS.get(call.name)
                    if tool is None:
                        output = f"ERROR: unknown tool {call.name}"
                        self._record_tool_result(session_id, task, run_id, messages, call.id, call.name, output)
                        continue

                    if (
                        task.get("mode") == "speculative"
                        and call.name == "schedule_followup"
                    ):
                        output = (
                            "ERROR: 主动巡查任务不安排 follow-up；"
                            "请用 finish(outcome='proposed' 或 'silent') 结束，并保留已交付的建议。"
                        )
                        self._record_tool_result(
                            session_id, task, run_id, messages, call.id, call.name, output
                        )
                        continue

                    if (
                        tool.risk == "high"
                        and task.get("mode") == "speculative"
                        and call.name != "ask_user"
                    ):
                        output = (
                            "ERROR: 主动巡查任务不允许执行高风险操作；"
                            "请只给出建议，把变更留给用户确认。"
                        )
                        self._record_tool_result(session_id, task, run_id, messages, call.id, call.name, output)
                        continue

                    if tool.risk == "high":
                        reason = str(
                            call.arguments.get("reason")
                            or call.arguments.get("question")
                            or f"{tool.name} 需要人工确认"
                        )
                        if self.approvals is None:
                            output = "ERROR: approval service unavailable"
                            self._record_tool_result(
                                session_id, task, run_id, messages, call.id, call.name, output
                            )
                            continue
                        approval = self.approvals.request(
                            session=session,
                            task=task,
                            tool=call.name,
                            args=call.arguments,
                            reason=reason,
                            call_id=call.id,
                            run_id=run_id,
                            risk=tool.risk,
                        )
                        self.store.update_run(run_id, status="waiting_approval", steps=steps)
                        for event in events:
                            self.store.finish_event(event["id"], "done")
                        self.store.metric("runs_waiting_approval")
                        self.console.log(
                            "WORKER",
                            f"本轮结束（等待审批 {approval['id']}）；Worker 已释放，审批后自动恢复",
                        )
                        return "waiting_approval"

                    ctx = self.tool_context(
                        task, session, run_id, allow_risky=False,
                        sandbox=sandbox, profile=profile, metrics=metrics,
                    )
                    result = execute_tool(ctx, call.name, call.arguments)
                    output, _artifact = self.context.spill(
                        session=session,
                        task=task,
                        name=call.name,
                        output=result.output,
                    )
                    self._record_tool_result(
                        session_id, task, run_id, messages, call.id, call.name, output
                    )
                    self.console.log(
                        "TOOL",
                        f"{call.name} {self._args_preview(call.arguments)} → {clip(result.output, 130)}",
                    )

                    if result.done:
                        self._complete(session_id, task, run_id, result, steps, tokens_in, tokens_out)
                        for event in events:
                            self.store.finish_event(event["id"], "done")
                        return result.outcome

                    if call.name == "apply_patch" and self._consume_chaos():
                        self.store.metric("simulated_crashes")
                        self.console.log(
                            "WATCHDOG",
                            "💥 注入故障：Worker 在记录工具结果后突然崩溃；run 停留在 running，心跳停止",
                        )
                        raise SimulatedCrash("chaos: crash after apply_patch")

            if steps >= self.settings.max_steps:
                outcome = "max_steps"
                self.store.add_intervention(
                    "max_steps",
                    task["id"],
                    f"会话 {session_id} 达到 {steps} 步上限仍未结束",
                    "标记任务进度，交由 Watchdog 继续观察",
                )
                self.store.update_task(task["id"], progress=f"达到步数上限（{steps}），等待看门狗介入")
                self.store.metric("runs_max_steps")
                self.console.log("WATCHDOG", f"会话 {session_id} 达到步数上限，任务保持活跃等待介入")
        except SimulatedCrash:
            raise
        except Exception as exc:
            self.store.metric("runs_failed")
            self.store.finish_run(run_id, "failed", error=f"{type(exc).__name__}: {exc}")
            self.store.set_session_status(session_id, "idle")
            for event in events:
                self.store.fail_event(event["id"], f"worker error: {exc}")
            self.store.update_task(task["id"], progress=f"运行失败：{clip(str(exc), 120)}")
            self.console.log("WORKER", f"运行失败：{type(exc).__name__}: {exc}；事件将重试")
            return "error"

        self.store.set_session_status(session_id, "idle")
        self.store.finish_run(run_id, "done", outcome=outcome)
        self.store.update_task(task["id"], progress=task.get("progress") or "本轮结束，会话休眠")
        self.store.metric("runs_completed", tags={"outcome": outcome})
        self.console.log(
            "WORKER",
            f"会话休眠 {session_id} · 步数 {steps} · tokens≈{tokens_in + tokens_out} · 结果 {outcome}",
        )
        for event in events:
            self.store.finish_event(event["id"], "done")
        return outcome

    # -------------------------------------------------------------- tool context
    def tool_context(
        self,
        task: dict,
        session: dict,
        run_id: str | None,
        *,
        allow_risky: bool = False,
        sandbox: Sandbox | None = None,
        profile: WorkerProfile | None = None,
        metrics: Callable[[str], str] | None = None,
    ) -> ToolContext:
        channels = [row["key"] for row in self.store.threads_for_session(session["id"])]
        if not channels and task.get("thread_key"):
            channels = [task["thread_key"]]
        profile = profile or get_profile(task.get("profile_id") or session.get("profile_id"))
        sandbox = sandbox or self.sandbox
        return ToolContext(
            store=self.store,
            settings=self.settings,
            sandbox=sandbox,
            memory=self.memory,
            gate=self.gate,
            console=self.console,
            task=task,
            session=session,
            run_id=run_id,
            channels=channels,
            metrics=metrics if metrics is not None else self.metrics_provider,
            recall=self.recall.trace,
            background=self.background,
            allow_risky=allow_risky,
            profile_id=profile.name,
        )

    # ------------------------------------------------------------------ helpers
    def _system(
        self,
        task: dict,
        session: dict,
        channels: list[str],
        profile: WorkerProfile,
        sandbox: Sandbox,
    ) -> str:
        memory = self.memory.inline_context(task, session, profile_id=profile.name)
        if profile.name == "desktop":
            base = desktop_system_prompt(task, memory)
        else:
            base = worker_system_prompt(
                task=task,
                memory_inline=memory,
                channels=channels,
                workspace=str(sandbox.root),
            )
        strategy_note = (
            "先写出简短计划，再逐步执行和验证。"
            if profile.strategy == "plan_execute"
            else "用 ReAct 方式：观察 → 行动 → 观察 → 继续。"
        )
        return (
            f"{base}\n\n"
            f"### Worker profile：{profile.name}（{profile.label}）\n"
            f"- {profile.instructions}\n"
            f"- 执行策略：{profile.strategy}。{strategy_note}\n"
            f"- 能力：{', '.join(profile.capabilities)}\n"
            f"- 风险策略：{profile.risk_policy}\n"
        )

    @staticmethod
    def _is_desktop(task: dict) -> bool:
        return (task.get("subject") or "") in ("local-files", "local-system") or (
            task.get("thread_key") or ""
        ).startswith("mac:")

    def _format_event(self, event: dict) -> str:
        if event["source"] == "timer":
            prefix = "[定时器]" if event["kind"] == "followup" else "[定时计划]"
        else:
            prefix = {
                "approval": "[审批结果]",
                "job": "[异步任务结果]",
                "watchdog": "[看门狗通知]",
            }.get(event["source"], "[事件]")
        return f"{prefix} {event['source']} @ {event.get('thread_key') or '-'}：{event['text']}"

    def _event_logged(self, session_id: str, event_id: str) -> bool:
        for row in self.store.log_tail(session_id, 400):
            if row["kind"] != "message":
                continue
            content = uj(row["content"], {})
            if content.get("event_id") == event_id:
                return True
        return False

    def _record_tool_result(
        self,
        session_id: str,
        task: dict,
        run_id: str,
        messages: list[dict],
        call_id: str,
        name: str,
        output: str,
    ) -> None:
        self.store.append_log(
            session_id,
            "tool",
            "tool_result",
            {"call_id": call_id, "name": name, "output": output},
            run_id=run_id,
        )
        messages.append(
            {"role": "tool", "tool_call_id": call_id, "name": name, "content": output}
        )
        self.store.update_task(task["id"], progress=f"执行 {name}：{clip(output, 120)}")

    def _complete(
        self,
        session_id: str,
        task: dict,
        run_id: str,
        result: ToolResult,
        steps: int,
        tokens_in: int,
        tokens_out: int,
    ) -> None:
        status = STATUS_FOR_OUTCOME.get(result.outcome, "done")
        summary = str(result.meta.get("summary") or result.output)
        self.store.update_task(
            task["id"],
            status=status,
            result=summary,
            progress=f"结束：{clip(summary, 160)}",
        )
        self.store.cancel_timers(task_id=task["id"], kind="followup")
        for thread in self.store.threads_for_session(session_id):
            self.store.unbind_thread(thread["key"])
        self.store.set_session_status(session_id, "idle")
        self.store.finish_run(run_id, "done", outcome=result.outcome)
        self.store.update_run(run_id, steps=steps, tokens_in=tokens_in, tokens_out=tokens_out)
        self.store.metric("tasks_finished", tags={"outcome": result.outcome})
        if result.quiet or result.outcome == "silent":
            self.store.metric("runs_silent")
            self.console.log("NOTE", f"任务 {task['id']} 结束，按通知策略保持沉默（不打扰人）")
        self.console.log(
            "WORKER",
            f"任务 {task['id']} 结束（{result.outcome}）：{clip(summary, 120)}",
        )

    def _preview_context(self, run_id: str, system: str, messages: list[dict]) -> None:
        tokens = self.context.estimate_tokens(system, messages)
        if tokens > self.settings.token_budget * 0.6:
            self.console.log("NOTE", f"{run_id} 上下文约 {tokens} tokens，接近预算，将触发压缩")

    def _args_preview(self, args: dict) -> str:
        parts = [f"{key}={clip(str(value), 46)}" for key, value in (args or {}).items() if key != "reason"]
        return clip(", ".join(parts), 90)

    def _consume_chaos(self) -> bool:
        return self.store.kv_pop("chaos:crash_once") == "1"
