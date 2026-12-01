"""Runtime: composes the components and runs the background loops.

Threads:
* pump      — claim due Events, run level-1 filters, dispatch Router batches or
              resume subscribed Worker sessions;
* scheduler — turn due Timers into Events;
* outbox    — deliver pending messages;
* watchdog  — detect stale Runs / stalled Tasks.

Everything durable lives in SQLite, so the process can die at any point and a new
Runtime can resume from the inbox and session logs.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from .approvals import Approvals
from .config import Settings
from .console import Console
from .context import SessionContext
from .db import Database
from .digest import DigestService
from .filters import RulesFilter
from .inbox import Inbox
from .llm import LLM, build_llm
from .memory import ChainOfRecall, Memory
from .outbox import (
    Channel,
    CompositeChannel,
    ConsoleChannel,
    JsonlChannel,
    NotificationGate,
    Outbox,
)
from .profiles import PROFILES, get_profile
from .router import Router
from .store import Store
from .timers import Scheduler
from .tools import execute_tool
from .util import clip, iso, j, now_iso, uj, utcnow
from .watchdog import Watchdog
from .worker import TERMINAL_STATUSES, SimulatedCrash, Worker
from .workspace import WorkspaceManager

SYSTEM_SOURCES = {"timer", "approval", "job", "watchdog"}

CANNED_RECOVERY = "上一次运行异常中断。会话日志和工具结果都在，请从断点继续，避免重复有副作用的操作。"


class Runtime:
    def __init__(
        self,
        settings: Settings,
        *,
        console: Console | None = None,
        channel: Channel | None = None,
        llm: LLM | None = None,
        metrics_provider: Callable[[str], str] | None = None,
        metrics_for: Callable | None = None,
    ) -> None:
        self.settings = settings
        self.console = console or Console(quiet=settings.quiet)
        self.db = Database.open(settings.db_path)
        self.store = Store(self.db)
        recovered = self.store.recover_after_restart()
        if any(recovered.values()):
            self.store.metric("startup_recoveries")
            self.console.log(
                "WATCHDOG",
                "启动恢复：上一次进程遗留 "
                f"events={recovered['events']} messages={recovered['messages']} "
                f"runs={recovered['runs']} sessions={recovered['sessions']}",
            )
        self.llm = llm or build_llm(settings)
        self.workspaces = WorkspaceManager(settings.workspace)
        self.sandbox = self.workspaces.base_sandbox()
        self.metrics_for = metrics_for
        self.memory = Memory(self.store, settings)
        for profile in PROFILES.values():
            self.memory.seed_profile(
                profile.name, f"{profile.description} {profile.instructions}"
            )
        self.recall = ChainOfRecall(self.store)
        self.gate = NotificationGate(self.store, settings)
        self.channel = channel or CompositeChannel(
            [ConsoleChannel(self.console), JsonlChannel(settings.home / "logs" / "outbox.jsonl")]
        )
        self.outbox = Outbox(self.store, settings, self.console, self.channel)
        self.context = SessionContext(self.store, settings, self.llm)
        self.scheduler = Scheduler(self.store, settings, self.console)
        self.filters = RulesFilter(self.store)
        self.inbox = Inbox(self.store, settings, self.console)
        self.digests = DigestService(self.store, settings, self.console)
        self.metrics_provider = metrics_provider
        if settings.chaos == "crash_after_patch":
            self.store.kv_set("chaos:crash_once", "1")

        self._run_pool = ThreadPoolExecutor(max_workers=settings.workers, thread_name_prefix="aoa-run")
        self._job_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="aoa-job")
        self._busy_sessions: set[str] = set()
        self._router_busy = False
        self._lock = threading.RLock()
        self._pump_lock = threading.Lock()

        self.approvals = Approvals(self.store, settings, self.console, self.gate)
        self.worker = Worker(
            self.store,
            settings,
            self.llm,
            self.console,
            self.context,
            self.memory,
            self.recall,
            self.sandbox,
            self.gate,
            approvals=self.approvals,
            metrics_provider=metrics_provider,
            background=self._start_job,
            workspaces=self.workspaces,
            metrics_for=metrics_for,
        )
        self.router = Router(self.store, settings, self.llm, self.console, self.context, self.memory)
        self.watchdog = Watchdog(
            self.store,
            settings,
            self.console,
            recover=self._recover,
            expire_approvals=self._expire_approvals,
            escalate=self._escalate,
        )

        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._started = False
        self._closed = False

    # ------------------------------------------------------------------ ingest
    def submit_event(
        self,
        *,
        source: str,
        text: str,
        thread_key: str | None = None,
        kind: str = "message",
        subject: str | None = None,
        external_id: str | None = None,
        dedupe_key: str | None = None,
        payload: dict | None = None,
        priority: int = 0,
    ) -> tuple[str, bool]:
        thread_key = thread_key or f"{source}:general"
        title = ((payload or {}).get("thread_title") or thread_key)
        self.store.upsert_thread(thread_key, channel=source, title=title, subject=subject)
        event_id, created = self.store.enqueue_event(
            source=source,
            kind=kind,
            text=text,
            thread_key=thread_key,
            subject=subject,
            external_id=external_id,
            dedupe_key=dedupe_key or (f"{source}:{external_id}" if external_id else None),
            payload=payload or {},
            priority=priority,
        )
        self.store.metric("events_ingested" if created else "events_duplicate", tags={"source": source})
        label = "EVENT" if created else "FILTER"
        note = "" if created else "（去重，未重复入队）"
        self.console.log(
            label,
            f"{source}/{thread_key}「{clip(text, 110)}」{note}",
            detail=f"event={event_id} subject={subject or '-'} kind={kind}",
        )
        return event_id, created

    def ingest_webhook(self, source: str, data: dict) -> dict:
        text = str(data.get("text") or data.get("message") or data.get("body") or "").strip()
        thread_key = data.get("thread") or data.get("thread_key") or data.get("channel")
        if thread_key and ":" not in str(thread_key):
            thread_key = f"{source}:{thread_key}"
        payload = {
            "sender": data.get("sender") or data.get("from"),
            "from_bot": bool(data.get("from_bot") or data.get("bot")),
            "allowed": data.get("allowed", True),
            "addressed_to_agent": bool(data.get("addressed_to_agent") or data.get("mention")),
            "title": data.get("title"),
            "raw": data.get("payload") or {},
        }
        event_id, created = self.submit_event(
            source=source,
            text=text,
            thread_key=thread_key or f"{source}:{data.get('channel', 'general')}",
            kind=str(data.get("kind") or "message"),
            subject=data.get("subject"),
            external_id=data.get("external_id") or data.get("id"),
            payload=payload,
        )
        return {"event_id": event_id, "created": created, "status": "accepted" if created else "duplicate"}

    # ------------------------------------------------------------------ loops
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stop.clear()
        self.console.log("NOTE", f"Always-on runtime 启动 · {j(self.settings.describe())}")
        for name, target in (
            ("pump", self._pump_loop),
            ("scheduler", self._scheduler_loop),
            ("digest", self._digest_loop),
            ("outbox", self._outbox_loop),
            ("watchdog", self._watchdog_loop),
        ):
            thread = threading.Thread(target=target, name=f"aoa-{name}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        if self._closed:
            return
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=3.0)
        self._run_pool.shutdown(wait=True, cancel_futures=True)
        self._job_pool.shutdown(wait=True, cancel_futures=True)
        self.db.close()
        self._closed = True

    def __enter__(self) -> Runtime:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()

    def _pump_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.pump_once()
            except Exception as exc:
                self.console.log("WORKER", f"pump error: {type(exc).__name__}: {exc}")
            self._stop.wait(0.03)

    def _digest_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.digests.tick()
            except Exception as exc:
                self.console.log("DIGEST", f"digest error: {type(exc).__name__}: {exc}")
            self._stop.wait(0.5)

    def _scheduler_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.scheduler.tick()
            except Exception as exc:
                self.console.log("TIMER", f"scheduler error: {type(exc).__name__}: {exc}")
            self._stop.wait(0.08)

    def _outbox_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.outbox.flush()
            except Exception as exc:
                self.console.log("OUTBOX", f"dispatcher error: {type(exc).__name__}: {exc}")
            self._stop.wait(0.08)

    def _watchdog_loop(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(self.settings.watchdog_every)
            if self._stop.is_set():
                return
            try:
                self.watchdog.tick()
            except Exception as exc:
                self.console.log("WATCHDOG", f"watchdog error: {type(exc).__name__}: {exc}")

    def step(self) -> int:
        """One deterministic iteration, useful for tests and ``settle()``."""
        self.scheduler.tick()
        self.digests.tick()
        submitted = self.pump_once()
        self.outbox.flush()
        self.watchdog.tick()
        return submitted

    # -------------------------------------------------------------------- pump
    def pump_once(self) -> int:
        with self._pump_lock:
            return self._pump_locked()

    def _pump_locked(self) -> int:
        """Claim due events and dispatch them.

        Events that target the same idle Worker session are merged into one Run
        (the agent does not need one wake-up per message). Events on a thread
        already subscribed by a Worker bypass the Router entirely.
        """
        now = now_iso()
        triage_cutoff = iso(utcnow() - timedelta(seconds=max(0.0, float(self.settings.inbox_debounce))))
        groups: dict[str, list[dict]] = {}
        passthrough_sessions: set[str] = set()
        router_candidates: list[dict] = []

        for row in self.store.due_event_ids(now, 150):
            event = self.store.get_event(row["id"])
            if not event or event["status"] != "queued":
                continue

            # Filters run once, when an event first enters the inbox. A requeued
            # event (router hand-off, retry, recovery) is already admitted, and
            # system-generated events (timers, approvals, jobs) are never "noise".
            system_event = event["source"] in SYSTEM_SOURCES
            verdict = (
                self.filters.check(event)
                if int(event.get("attempts") or 0) == 0 and not system_event
                else None
            )
            if verdict is not None and not verdict.allowed:
                self.store.filter_event(event["id"], "rule", verdict.reason)
                self.store.metric("events_filtered", tags={"stage": "rule", "reason": clip(verdict.reason, 40)})
                self.console.log(
                    "FILTER",
                    f"规则层丢弃 {event['id']}「{clip(event.get('text'), 60)}」：{verdict.reason}",
                )
                continue

            # Value budget: drop/digest before paying for any model call. System
            # events (approval/timer/job/watchdog) bypass it. Once triaged, an
            # event keeps its score and does not get re-charged on the next tick.
            if (
                not system_event
                and int(event.get("attempts") or 0) == 0
                and not event.get("triaged_at")
            ):
                triage = self.inbox.triage(event)
                if triage.action != "wake":
                    continue
                event = self.store.get_event(event["id"]) or event

            session_id: str | None = None
            direct = False
            if event.get("session_id"):
                session_id = event["session_id"]
            else:
                thread = self.store.get_thread(event["thread_key"]) if event.get("thread_key") else None
                if thread and thread.get("subscribed_session"):
                    subscribed = self.store.get_session(thread["subscribed_session"])
                    task = (
                        self.store.get_task(subscribed["task_id"])
                        if subscribed and subscribed.get("task_id")
                        else None
                    )
                    if not subscribed or (task and task["status"] in TERMINAL_STATUSES):
                        self.store.unbind_thread(thread["key"])
                        continue  # next tick it becomes a Router candidate
                    session_id = subscribed["id"]
                    direct = True

            if session_id is None:
                # Small debounce window: a burst of events becomes one Router
                # batch instead of one model call per event.
                if event.get("created_at") and event["created_at"] > triage_cutoff:
                    continue
                router_candidates.append(event)
                if len(router_candidates) >= self.settings.router_batch:
                    break
                continue

            session = self.store.get_session(session_id)
            if not session or session["status"] != "idle" or self._is_busy(session_id):
                continue
            groups.setdefault(session_id, []).append(event)
            if direct:
                passthrough_sessions.add(session_id)

        submitted = 0
        for session_id, events in groups.items():
            picked = self.store.claim_events([event["id"] for event in events[:8]])
            if not picked:
                continue
            direct_events = [event for event in picked if not event.get("session_id")]
            if session_id in passthrough_sessions and direct_events:
                self.store.metric("router_passthrough", value=len(direct_events))
                self.console.log(
                    "ROUTER",
                    f"↪ 直通：线程 {direct_events[0].get('thread_key')} 已订阅 → {session_id}"
                    f"（{len(direct_events)} 条直通事件与 {len(picked) - len(direct_events)} 条系统事件"
                    f"合并为一次唤醒，跳过 Router）",
                )
            self._submit_worker(session_id, picked)
            submitted += 1

        with self._lock:
            router_free = not self._router_busy
        if router_candidates and router_free:
            picked = self.store.claim_events(event["id"] for event in router_candidates)
            if picked:
                self._router_busy = True
                submitted += 1
                self._run_pool.submit(self._run_router, picked)
        return submitted

    def _submit_worker(self, session_id: str, events: list[dict]) -> None:
        with self._lock:
            self._busy_sessions.add(session_id)
        self._run_pool.submit(self._run_worker, session_id, events)

    def _run_worker(self, session_id: str, events: list[dict]) -> None:
        try:
            self.worker.run(session_id, events)
        except SimulatedCrash as exc:
            self.console.log("WATCHDOG", f"Worker 崩溃已注入（{exc}）；等待看门狗恢复")
        except Exception as exc:
            self.store.metric("worker_crashes")
            self.console.log("WORKER", f"Worker 异常退出：{type(exc).__name__}: {exc}")
            self.store.set_session_status(session_id, "idle")
        finally:
            with self._lock:
                self._busy_sessions.discard(session_id)

    def _run_router(self, events: list[dict]) -> None:
        try:
            self.router.handle(events)
        except Exception as exc:
            self.store.metric("router_errors")
            self.console.log("ROUTER", f"Router 异常退出：{type(exc).__name__}: {exc}")
            for event in events:
                current = self.store.get_event(event["id"])
                if current and current["status"] == "claimed":
                    self.store.fail_event(event["id"], f"router crash: {exc}")
        finally:
            with self._lock:
                self._router_busy = False

    def _is_busy(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._busy_sessions

    # ------------------------------------------------------------------ jobs
    def _start_job(self, job_id: str, command: str) -> str:
        self._job_pool.submit(self._execute_job, job_id, command)
        return job_id

    def _execute_job(self, job_id: str, command: str) -> None:
        job = self.store.get_job(job_id)
        if not job:
            return
        started = time.monotonic()
        task = self.store.get_task(job.get("task_id") or "") if job.get("task_id") else None
        profile = get_profile(task.get("profile_id") if task else None)
        sandbox = (
            self.workspaces.for_task(task["id"])
            if task and profile.isolated_workspace
            else self.sandbox
        )
        try:
            result = sandbox.shell(command, timeout_s=120.0)
            status = "done" if result.exit_code == 0 else "failed"
            output = result.output
            exit_code = result.exit_code
        except Exception as exc:
            status = "failed"
            output = f"{type(exc).__name__}: {exc}"
            exit_code = -1
        artifact_id = None
        if len(output) > 1500:
            artifact_id = self.store.save_artifact(
                kind="job_output",
                title=f"job {job_id} output",
                body=output,
                thread_key=job.get("thread_key"),
                task_id=job.get("task_id"),
                session_id=job["session_id"],
            )
        self.store.finish_job(job_id, status, exit_code, output, artifact_id)
        task = self.store.get_task(job["task_id"]) if job.get("task_id") else None
        text = (
            f"后台任务 {job_id}「{job['name']}」完成，status={status} exit={exit_code}，"
            f"耗时 {time.monotonic() - started:.1f}s。\n{clip(output, 1200)}"
        )
        if artifact_id:
            text += f"\n完整输出见 artifact {artifact_id}（用 read_artifact 读取）。"
        self.store.enqueue_event(
            source="job",
            kind="job_result",
            text=text,
            thread_key=(task or {}).get("thread_key"),
            subject=(task or {}).get("subject"),
            session_id=job["session_id"],
            task_id=job.get("task_id"),
            dedupe_key=f"job:{job_id}",
            priority=5,
        )
        self.store.metric("jobs_finished", tags={"status": status})
        self.console.log(
            "WORKER",
            f"后台任务 {job_id} 完成（exit={exit_code}）→ 结果作为新事件返回会话 {job['session_id']}",
        )

    # -------------------------------------------------------------- approvals
    def approve(self, approval_id: str, *, approved: bool = True, by: str = "human", note: str = "") -> dict:
        result = self.approvals.resolve(
            approval_id,
            approved=approved,
            note=note,
            executor=self._execute_approved,
            by=by,
        )
        if result is None:
            raise ValueError(f"approval {approval_id} not found or already resolved")
        return result

    def _execute_approved(self, approval: dict) -> str:
        session = self.store.get_session(approval["session_id"])
        task = self.store.get_task(approval["task_id"]) if approval.get("task_id") else None
        if not session or not task:
            raise RuntimeError("session or task missing for approved tool call")
        profile = get_profile(task.get("profile_id") or session.get("profile_id"))
        sandbox = (
            self.workspaces.for_task(task["id"])
            if profile.isolated_workspace
            else self.sandbox
        )
        metrics = (
            self.metrics_for(sandbox.root) if self.metrics_for else self.worker.metrics_provider
        )
        context = self.worker.tool_context(
            task, session, approval.get("run_id"), allow_risky=True,
            sandbox=sandbox, profile=profile, metrics=metrics,
        )
        result = execute_tool(context, approval["tool"], uj(approval["args"], {}))
        output, _artifact = self.context.spill(
            session=session, task=task, name=approval["tool"], output=result.output
        )
        return output

    def _expire_approvals(self) -> int:
        return self.approvals.expire_stale(self.settings.approval_ttl, self._execute_approved)

    # --------------------------------------------------------------- recovery
    def _recover(self, session: dict, run: dict | None) -> None:
        # A Run may have been processing several batched events. Requeue every
        # event still claimed by this session, not just the run's trigger.
        claimed = self.store.db.q(
            "SELECT id FROM events WHERE session_id=? AND status='claimed'", (session["id"],)
        )
        if claimed:
            for row in claimed:
                self.store.requeue_event(row["id"], session_id=session["id"])
            self.console.log(
                "WATCHDOG",
                f"重新投递 {len(claimed)} 条已认领事件 → 会话 {session['id']} 从断点继续",
            )
        else:
            event = self.store.get_event(run["trigger_event_id"]) if run and run.get("trigger_event_id") else None
            if event and event["status"] == "claimed":
                self.store.requeue_event(event["id"], session_id=session["id"])
                self.console.log("WATCHDOG", f"重新投递触发事件 {event['id']} → 会话 {session['id']} 从断点继续")
            else:
                self.store.enqueue_event(
                    source="watchdog",
                    kind="recovery",
                    text=CANNED_RECOVERY,
                    thread_key=session.get("thread_key"),
                    task_id=session.get("task_id"),
                    session_id=session["id"],
                    dedupe_key=f"recover:{session['id']}:{run['id'] if run else int(time.time() * 1000)}",
                    priority=8,
                )
                self.console.log("WATCHDOG", f"为会话 {session['id']} 创建恢复事件")
        self.store.set_session_status(session["id"], "idle")
        task = self.store.get_task(session.get("task_id") or "") if session.get("task_id") else None
        if task and task["status"] not in TERMINAL_STATUSES:
            self.store.update_task(task["id"], status="active", progress="运行中断，已由看门狗恢复，继续执行")
        self.store.metric("recoveries")

    def _escalate(self, task: dict, text: str) -> None:
        _, created = self.store.enqueue_message(
            channel=task.get("thread_key") or "console",
            text=text,
            thread_key=task.get("thread_key"),
            task_id=task["id"],
            kind="escalation",
            dedupe_key=f"escalation:{task['id']}",
            priority=20,
        )
        if created:
            self.store.metric("escalations")

    # ------------------------------------------------------------------ waits
    def wait_for(self, predicate: Callable[[], bool], timeout: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            self.step()
            time.sleep(0.02)
        return predicate()

    def settle(
        self,
        timeout: float = 60.0,
        quiet: float = 0.6,
        *,
        timers: bool = True,
        approvals: bool = False,
    ) -> bool:
        """Wait until no work is pending. Useful for scripts and tests."""
        deadline = time.monotonic() + timeout
        last_busy = time.monotonic()
        while time.monotonic() < deadline:
            self.step()
            busy = bool(self._busy_sessions) or self._router_busy
            busy = busy or bool(self.store.running_runs())
            busy = busy or self.store.count_events("queued") > 0
            busy = busy or self.store.count_events("claimed") > 0
            if timers and self.store.pending_timers():
                busy = True
            if approvals and self.store.pending_approvals():
                busy = True
            if busy:
                last_busy = time.monotonic()
            elif time.monotonic() - last_busy >= quiet:
                return True
            time.sleep(0.02)
        return False

    def status(self) -> dict:
        snapshot = self.store.status_snapshot()
        snapshot["runtime"] = {
            "busy_sessions": sorted(self._busy_sessions),
            "active_workers": len(self._busy_sessions),
            "pool_size": self.settings.workers,
            "router_busy": self._router_busy,
            "started": self._started,
        }
        return snapshot

    def close(self) -> None:
        self.stop()
