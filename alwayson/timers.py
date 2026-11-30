"""Timers: one-shot follow-ups and recurring schedules.

Timers store *plans*; the Event Inbox stores *ready work*. The Scheduler bridges
them: when a timer is due it writes an event (with a stable dedupe key) and either
retires the timer or computes its next firing time.
"""

from __future__ import annotations

from datetime import timedelta

from .config import Settings
from .console import Console
from .store import Store
from .util import clip, now_iso, parse_iso


class Scheduler:
    def __init__(self, store: Store, settings: Settings, console: Console) -> None:
        self.store = store
        self.settings = settings
        self.console = console

    def tick(self) -> int:
        fired = 0
        now = now_iso()
        for timer in self.store.due_timers(now):
            claimed = self.store.claim_timer(timer["id"])
            if not claimed:
                continue  # another ticker won
            fire_at = claimed["fire_at"]
            dedupe = f"timer:{claimed['id']}:{fire_at}"
            if claimed["kind"] == "followup":
                text = f"复查/跟进：{claimed['prompt']}"
            else:
                text = f"周期性计划「{claimed['name']}」到期：{claimed['prompt']}"
            event_id, created = self.store.enqueue_event(
                source="timer",
                kind="followup" if claimed["kind"] == "followup" else "schedule",
                text=text,
                thread_key=claimed.get("thread_key"),
                subject=claimed.get("subject"),
                session_id=claimed.get("session_id"),
                task_id=claimed.get("task_id"),
                dedupe_key=dedupe,
                priority=5,
                payload={"timer_id": claimed["id"], "kind": claimed["kind"]},
            )
            if claimed.get("interval_s"):
                next_fire = parse_iso(fire_at) + timedelta(seconds=float(claimed["interval_s"]))
                if next_fire <= parse_iso(now):
                    next_fire = parse_iso(now) + timedelta(seconds=float(claimed["interval_s"]))
                from .util import iso

                self.store.reschedule_timer(claimed["id"], iso(next_fire))
            self.store.metric("timers_fired", tags={"kind": claimed["kind"]})
            self.console.log(
                "TIMER",
                f"到期 {claimed['id']}「{claimed['name']}」→ 事件 {event_id}"
                + ("（已安排下一次）" if claimed.get("interval_s") else "（一次性）"),
                detail=clip(claimed["prompt"], 160),
            )
            fired += 1
        return fired
