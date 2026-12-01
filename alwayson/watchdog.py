"""Watchdog: an independent control loop outside the request path.

It detects infrastructure failures (a Run whose heartbeat stopped), expired
approvals, and Tasks that are active but cannot progress. Recovery is a callback
owned by the Runtime: the Watchdog only decides *that* something is wrong.
"""

from __future__ import annotations

from collections.abc import Callable

from .config import Settings
from .console import Console
from .store import Store
from .util import clip, now_iso, seconds_between


class Watchdog:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        console: Console,
        *,
        recover: Callable[[dict, dict | None], None],
        expire_approvals: Callable[[], int],
        escalate: Callable[[dict, str], None],
    ) -> None:
        self.store = store
        self.settings = settings
        self.console = console
        self.recover = recover
        self.expire_approvals = expire_approvals
        self.escalate = escalate

    def tick(self) -> int:
        actions = 0
        actions += self._stale_sessions()
        actions += self.expire_approvals()
        actions += self._stalled_tasks()
        return actions

    # ------------------------------------------------------------------ stale
    def _stale_sessions(self) -> int:
        now = now_iso()
        count = 0
        for session in self.store.running_sessions():
            heartbeat = session.get("last_heartbeat") or now
            if seconds_between(heartbeat, now) < self.settings.stale_after:
                continue
            fresh = self.store.get_session(session["id"])
            if not fresh or fresh["status"] != "running" or fresh["last_heartbeat"] != session["last_heartbeat"]:
                continue  # it moved on between the query and now
            run = self.store.latest_run(session["id"])
            if run and run["status"] == "running":
                self.store.update_run(
                    run["id"], status="interrupted", error="stale heartbeat", ended_at=now
                )
            self.store.add_intervention(
                "stale_session",
                session["id"],
                f"心跳停止 {seconds_between(heartbeat, now):.1f}s（阈值 {self.settings.stale_after:.1f}s）",
                "标记 run 中断，重新投递触发事件并唤醒会话",
            )
            self.store.metric("watchdog_interventions", tags={"kind": "stale_session"})
            if session.get("task_id"):
                self.store.update_task(session["task_id"], progress="运行中断（心跳停止），看门狗正在恢复")
            self.console.log(
                "WATCHDOG",
                f"检测到会话 {session['id']} 心跳停止（run {run['id'] if run else '-'}）→ 重新排队并恢复",
            )
            self.recover(session, run)
            count += 1
        return count

    # ------------------------------------------------------------------ stalls
    def _stalled_tasks(self) -> int:
        now = now_iso()
        count = 0
        for task in self.store.active_tasks():
            if task["status"] not in ("active", "open"):
                continue
            session = self.store.session_for_task(task["id"])
            if not session or session["status"] in ("running", "waiting_approval"):
                continue
            if self.store.pending_timers(task["id"]):
                continue
            if self.store.pending_approval_for_session(session["id"]):
                continue
            if self.store.db.q1(
                "SELECT 1 AS running FROM jobs WHERE task_id=? AND status='running' LIMIT 1",
                (task["id"],),
            ):
                continue
            if self.store.latest_run(session["id"]) and self.store.latest_run(session["id"])["status"] == "running":
                continue
            if seconds_between(task["updated_at"], now) < self.settings.stall_seconds:
                continue
            self.store.add_intervention(
                "stalled_task",
                task["id"],
                f"任务 {task['title']} 已 {seconds_between(task['updated_at'], now):.0f}s 没有进展，也没有待触发的定时器",
                "标记为 blocked 并升级给用户",
            )
            self.store.metric("watchdog_interventions", tags={"kind": "stalled_task"})
            self.store.update_task(
                task["id"], status="blocked", progress="长时间没有进展，已升级给用户"
            )
            self.store.cancel_timers(task_id=task["id"], kind="followup")
            self.console.log(
                "WATCHDOG",
                f"任务 {task['id']}「{clip(task['title'], 30)}」停滞 → 标记 blocked，升级给人",
            )
            self.escalate(
                task,
                f"任务「{task['title']}」长时间没有进展，我已停止并把它标记为需要人处理。"
                f"当前进度：{clip(task.get('progress') or '-', 160)}",
            )
            count += 1
        return count
