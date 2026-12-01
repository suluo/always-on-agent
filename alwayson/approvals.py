"""Deferred Tool Calls: suspend a Run for human approval, resume later.

When a Worker wants to run a ``high`` risk tool, the harness does not block a
thread waiting for a human. It records the pending call, ends the Run, delivers an
approval card through the Outbox, and later injects the approval result as a new
event that wakes the same Session.
"""

from __future__ import annotations

from collections.abc import Callable

from .config import Settings
from .console import Console
from .outbox import NotificationGate
from .store import Store
from .util import clip


class Approvals:
    def __init__(self, store: Store, settings: Settings, console: Console, gate: NotificationGate) -> None:
        self.store = store
        self.settings = settings
        self.console = console
        self.gate = gate

    def request(
        self,
        *,
        session: dict,
        task: dict | None,
        tool: str,
        args: dict,
        reason: str,
        call_id: str,
        run_id: str | None,
        risk: str = "high",
    ) -> dict:
        approval_id = self.store.create_approval(
            session_id=session["id"],
            tool=tool,
            args=args,
            reason=reason,
            call_id=call_id,
            task_id=(task or {}).get("id"),
            thread_key=(task or {}).get("thread_key") or session.get("thread_key"),
            risk=risk,
            run_id=run_id,
        )
        approval = self.store.get_approval(approval_id)  # type: ignore[assignment]
        self.gate.approval_card(approval, task, session)
        self.store.set_session_status(session["id"], "waiting_approval")
        if task:
            self.store.update_task(task["id"], status="waiting_approval", progress=f"等待审批：{clip(reason, 120)}")
        self.store.metric("approvals_requested", tags={"tool": tool})
        self.console.log(
            "APPROVAL",
            f"挂起工具调用 {tool} → 审批单 {approval_id}（会话 {session['id']} 已休眠，不占用 Worker）",
        )
        self.console.log("APPROVAL", f"理由：{reason}", detail=f"参数：{clip(str(args), 300)}")
        return approval

    def resolve(
        self,
        approval_id: str,
        *,
        approved: bool,
        note: str,
        executor: Callable[[dict], str],
        by: str = "human",
    ) -> dict | None:
        approval = self.store.get_approval(approval_id)
        if not approval or approval["status"] != "pending":
            return None
        status = "approved" if approved else "denied"
        if not self.store.resolve_approval(approval_id, status, note or by):
            return None

        session = self.store.get_session(approval["session_id"])
        task = self.store.get_task(approval["task_id"]) if approval.get("task_id") else None
        if approved:
            try:
                output = executor(approval)
            except Exception as exc:  # an execution failure still resumes the session
                output = f"ERROR: 审批已通过，但执行失败：{type(exc).__name__}: {exc}"
        else:
            output = f"DENIED: 人工拒绝了这个操作。审批人：{by}。备注：{note or '无'}。请调整方案或结束工作。"

        if session:
            self.store.append_log(
                session["id"],
                "tool",
                "tool_result",
                {
                    "role": "tool",
                    "kind": "tool_result",
                    "call_id": approval["call_id"],
                    "name": approval["tool"],
                    "output": output,
                },
            )
            self.store.set_session_status(session["id"], "idle")
        if task and task["status"] not in ("done", "silent", "proposed", "failed"):
            self.store.update_task(task["id"], status="active", progress="审批已处理，恢复执行")

        event_id, _ = self.store.enqueue_event(
            source="approval",
            kind="approval_resolved",
            text=(
                f"审批单 {approval_id} 已{'通过' if approved else '拒绝'}（{by}）。"
                f"操作 {approval['tool']} 的返回结果已写入会话，请继续。"
            ),
            thread_key=approval.get("thread_key"),
            task_id=approval.get("task_id"),
            session_id=approval["session_id"],
            dedupe_key=f"approval:{approval_id}:resolved",
            priority=10,
            payload={"approval_id": approval_id, "approved": approved, "note": note},
        )
        self.store.metric("approvals_resolved", tags={"status": status})
        self.console.log(
            "APPROVAL",
            f"{'✅ 已批准' if approved else '⛔ 已拒绝'} {approval_id} → 恢复会话 {approval['session_id']}（事件 {event_id}）",
            detail=clip(output, 300),
        )
        return {"approval": self.store.get_approval(approval_id), "event_id": event_id, "output": output}

    def expire_stale(self, max_age_s: float, executor: Callable[[dict], str]) -> int:
        from .util import now_iso, seconds_between

        expired = 0
        for approval in self.store.pending_approvals():
            if seconds_between(approval["created_at"], now_iso()) >= max_age_s:
                result = self.resolve(
                    approval["id"],
                    approved=False,
                    note="审批超时未处理，已自动拒绝",
                    executor=executor,
                    by="timeout",
                )
                expired += 1 if result else 0
        return expired
