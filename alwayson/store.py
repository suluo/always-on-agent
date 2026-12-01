"""Repository layer: every SQL statement lives here.

Rows are plain dicts. Time is stored as ISO-8601 UTC strings, which keeps
ordering simple in SQLite and makes the database readable with any client.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any

from .db import Database
from .util import j, later_iso, new_id, now_iso

ACTIVE_TASK_STATUSES = ("open", "active", "waiting_approval", "blocked")
ROUTABLE_TASK_STATUSES = ("open", "active", "waiting_approval")
FINAL_TASK_STATUSES = ("done", "silent", "failed", "proposed")


def _digest(value: Any) -> str:
    return hashlib.sha1(j(value).encode("utf-8")).hexdigest()[:16]


class Store:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------ events
    def enqueue_event(
        self,
        *,
        source: str,
        kind: str,
        text: str,
        thread_key: str | None = None,
        subject: str | None = None,
        external_id: str | None = None,
        dedupe_key: str | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
        payload: dict | None = None,
        priority: int = 0,
        available_at: str | None = None,
    ) -> tuple[str, bool]:
        """Persist an inbound event. Returns (event_id, created).

        Deduplication happens at the inbox boundary, exactly like the durable
        Event Inbox in Anthropic's always-on design. A repeated provider event
        returns the existing row and ``created=False``.
        """
        if dedupe_key:
            existing = self.get_event_by_dedupe(dedupe_key)
            if existing:
                return existing["id"], False
        eid = new_id("evt")
        now = now_iso()
        try:
            self.db.x(
                """INSERT INTO events(id, source, kind, external_id, dedupe_key, thread_key, subject,
                       text, payload, status, session_id, task_id, priority, available_at, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?, 'queued', ?,?,?,?,?)""",
                (
                    eid, source, kind, external_id, dedupe_key, thread_key, subject,
                    text, j(payload or {}), session_id, task_id, priority,
                    available_at or now, now,
                ),
            )
        except Exception as exc:  # unique constraint on dedupe_key
            if "UNIQUE" not in str(exc).upper():
                raise
            existing = self.get_event_by_dedupe(dedupe_key or "")
            if not existing:
                raise
            return existing["id"], False
        return eid, True

    def get_event(self, event_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM events WHERE id=?", (event_id,))

    def get_event_by_dedupe(self, dedupe_key: str) -> dict | None:
        return self.db.q1("SELECT * FROM events WHERE dedupe_key=?", (dedupe_key,))

    def due_event_ids(self, now: str, limit: int = 64) -> list[dict]:
        return self.db.q(
            """SELECT id, thread_key, session_id, source, kind, priority, created_at
               FROM events WHERE status='queued' AND available_at<=?
               ORDER BY priority DESC, created_at ASC LIMIT ?""",
            (now, limit),
        )

    def claim_events(self, ids: Iterable[str]) -> list[dict]:
        ids = list(ids)
        if not ids:
            return []
        now = now_iso()
        marks = ",".join("?" for _ in ids)
        return self.db.q(
            f"""UPDATE events SET status='claimed', claimed_at=?, attempts=attempts+1
                WHERE id IN ({marks}) AND status='queued' RETURNING *""",
            (now, *ids),
        )

    def finish_event(self, event_id: str, status: str = "done", reason: str | None = None) -> None:
        self.db.x(
            "UPDATE events SET status=?, finished_at=?, filter_reason=COALESCE(?, filter_reason) WHERE id=?",
            (status, now_iso(), reason, event_id),
        )

    def filter_event(self, event_id: str, stage: str, reason: str) -> None:
        self.db.x(
            "UPDATE events SET status='filtered', filter_stage=?, filter_reason=?, finished_at=? WHERE id=?",
            (stage, reason, now_iso(), event_id),
        )

    def set_event_value(self, event_id: str, score: float, reason: str) -> None:
        self.db.x(
            "UPDATE events SET value_score=?, value_reason=?, triaged_at=? WHERE id=?",
            (round(float(score), 3), reason[:600], now_iso(), event_id),
        )

    def mark_event_digested(self, event_id: str, score: float, reason: str) -> None:
        self.db.x(
            """UPDATE events SET status='digested', value_score=?, value_reason=?,
                   triaged_at=?, finished_at=? WHERE id=?""",
            (round(float(score), 3), reason[:600], now_iso(), now_iso(), event_id),
        )

    def digested_events(self, cutoff: str, limit: int = 200) -> list[dict]:
        return self.db.q(
            """SELECT * FROM events WHERE status='digested' AND digest_id IS NULL
               AND created_at<=? ORDER BY created_at LIMIT ?""",
            (cutoff, limit),
        )

    def mark_events_digested(self, event_ids: list[str], digest_id: str) -> int:
        if not event_ids:
            return 0
        marks = ",".join("?" for _ in event_ids)
        return self.db.x(
            f"UPDATE events SET digest_id=? WHERE id IN ({marks}) AND status='digested'",
            (digest_id, *event_ids),
        )

    def inbox_stats(self) -> dict:
        status_counts = {
            row["status"]: int(row["n"])
            for row in self.db.q("SELECT status, COUNT(*) AS n FROM events GROUP BY status")
        }
        stages = {
            row["filter_stage"] or "unknown": int(row["n"])
            for row in self.db.q(
                "SELECT filter_stage, COUNT(*) AS n FROM events WHERE status='filtered' GROUP BY filter_stage"
            )
        }
        return {
            "queued": status_counts.get("queued", 0),
            "claimed": status_counts.get("claimed", 0),
            "done": status_counts.get("done", 0),
            "ignored": status_counts.get("ignored", 0),
            "filtered": status_counts.get("filtered", 0),
            "filtered_rule": stages.get("rule", 0),
            "filtered_value": stages.get("value", 0),
            "digested": status_counts.get("digested", 0),
            "digest_pending": int(
                self.db.scalar(
                    "SELECT COUNT(*) FROM events WHERE status='digested' AND digest_id IS NULL"
                )
            ),
            "failed": status_counts.get("failed", 0) + status_counts.get("dead", 0),
            "total": sum(status_counts.values()),
        }

    def outbox_stats(self) -> dict:
        status_counts = {
            row["status"]: int(row["n"])
            for row in self.db.q("SELECT status, COUNT(*) AS n FROM outbox GROUP BY status")
        }
        kind_counts = {
            row["msg_kind"]: int(row["n"])
            for row in self.db.q("SELECT msg_kind, COUNT(*) AS n FROM outbox GROUP BY msg_kind")
        }
        return {
            "pending": status_counts.get("pending", 0),
            "sending": status_counts.get("sending", 0),
            "sent": status_counts.get("sent", 0),
            "dead": status_counts.get("dead", 0),
            "digests": kind_counts.get("digest", 0),
            "approvals": kind_counts.get("approval_card", 0),
            "total": sum(status_counts.values()),
        }

    def fail_event(self, event_id: str, error: str, max_attempts: int = 4) -> str:
        row = self.get_event(event_id)
        if not row:
            return "missing"
        attempts = int(row["attempts"])
        if attempts >= max_attempts:
            self.db.x(
                "UPDATE events SET status='dead', last_error=?, finished_at=? WHERE id=?",
                (error[:2000], now_iso(), event_id),
            )
            return "dead"
        delay = min(30.0, 0.5 * (2 ** max(0, attempts - 1)))
        self.db.x(
            "UPDATE events SET status='queued', available_at=?, last_error=? WHERE id=?",
            (later_iso(delay), error[:2000], event_id),
        )
        return "queued"

    def requeue_event(
        self,
        event_id: str,
        session_id: str | None = None,
        delay: float = 0.0,
        task_id: str | None = None,
    ) -> None:
        self.db.x(
            """UPDATE events SET status='queued', claimed_at=NULL, finished_at=NULL,
                   available_at=?, session_id=COALESCE(?, session_id),
                   task_id=COALESCE(?, task_id) WHERE id=?""",
            (later_iso(delay), session_id, task_id, event_id),
        )

    def manual_requeue_event(self, event_id: str, *, force_wake: bool = False) -> bool:
        """Re-admit a terminal/non-routed event from the Inbox UI.

        force_wake skips both filters and the value budget for an explicit human
        escalation. Normal requeue resets triage so rules/value scores run again.
        """
        now = now_iso()
        if force_wake:
            changed = self.db.x(
                """UPDATE events SET status='queued', claimed_at=NULL, finished_at=NULL,
                       available_at=?, attempts=MAX(attempts, 1), triaged_at=?,
                       value_score=1.0, value_reason='manual:wake',
                       filter_stage=NULL, filter_reason=NULL, digest_id=NULL
                   WHERE id=? AND status IN ('filtered','digested','ignored','failed','dead')""",
                (now, now, event_id),
            )
        else:
            changed = self.db.x(
                """UPDATE events SET status='queued', claimed_at=NULL, finished_at=NULL,
                       available_at=?, attempts=0, triaged_at=NULL,
                       value_score=NULL, value_reason=NULL,
                       filter_stage=NULL, filter_reason=NULL, digest_id=NULL
                   WHERE id=? AND status IN ('filtered','digested','ignored','failed','dead')""",
                (now, event_id),
            )
        return changed > 0

    def manual_ignore_event(self, event_id: str, reason: str = "manual ignore") -> bool:
        changed = self.db.x(
            """UPDATE events SET status='ignored', filter_stage='manual', filter_reason=?,
                   finished_at=?, claimed_at=NULL
               WHERE id=? AND status IN ('queued','filtered','digested','ignored','failed','dead')""",
            (reason[:600], now_iso(), event_id),
        )
        return changed > 0

    def events_for_session(self, session_id: str) -> list[dict]:
        return self.db.q(
            "SELECT * FROM events WHERE session_id=? AND status='queued' ORDER BY created_at",
            (session_id,),
        )

    def recent_events(self, limit: int = 30) -> list[dict]:
        return self.db.q("SELECT * FROM events ORDER BY created_at DESC LIMIT ?", (limit,))

    def list_events(
        self,
        *,
        status: str | None = None,
        source: str | None = None,
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict]:
        conditions: list[str] = []
        params: list[Any] = []
        for column, value in (("status", status), ("source", source), ("kind", kind)):
            if value:
                conditions.append(f"{column}=?")
                params.append(value)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        return self.db.q(
            f"SELECT * FROM events{where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (*params, max(1, min(200, limit)), max(0, offset)),
        )

    def count_events_matching(
        self, *, status: str | None = None, source: str | None = None, kind: str | None = None
    ) -> int:
        conditions: list[str] = []
        params: list[Any] = []
        for column, value in (("status", status), ("source", source), ("kind", kind)):
            if value:
                conditions.append(f"{column}=?")
                params.append(value)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        return int(self.db.scalar(f"SELECT COUNT(*) FROM events{where}", params))

    def event_source_counts(self) -> dict[str, int]:
        return {
            row["source"]: int(row["n"])
            for row in self.db.q("SELECT source, COUNT(*) AS n FROM events GROUP BY source ORDER BY n DESC")
        }

    def count_events(self, status: str | None = None) -> int:
        if status:
            return int(self.db.scalar("SELECT COUNT(*) FROM events WHERE status=?", (status,)))
        return int(self.db.scalar("SELECT COUNT(*) FROM events"))

    def recent_duplicate_text(
        self,
        thread_key: str | None,
        text: str,
        within_seconds: int = 120,
        exclude_id: str | None = None,
        before: str | None = None,
        before_id: str | None = None,
    ) -> bool:
        from datetime import timedelta

        from .util import iso, utcnow

        since = iso(utcnow() - timedelta(seconds=within_seconds))
        row = self.db.q1(
            """SELECT id FROM events WHERE thread_key IS ? AND text=? AND created_at>=? AND id!=?
                   AND (created_at < ? OR (created_at = ? AND rowid < (
                        SELECT rowid FROM events WHERE id=?)))
                   LIMIT 1""",
            (
                thread_key, text, since, exclude_id or "",
                before or iso(utcnow()), before or iso(utcnow()), before_id or "",
            ),
        )
        return row is not None

    # ----------------------------------------------------------------- threads
    def upsert_thread(self, key: str, channel: str, title: str, subject: str | None = None) -> dict:
        now = now_iso()
        self.db.x(
            """INSERT INTO threads(key, channel, title, subject, created_at, updated_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET title=excluded.title,
                   subject=COALESCE(excluded.subject, threads.subject), updated_at=excluded.updated_at""",
            (key, channel, title, subject, now, now),
        )
        return self.get_thread(key)  # type: ignore[return-value]

    def get_thread(self, key: str) -> dict | None:
        return self.db.q1("SELECT * FROM threads WHERE key=?", (key,))

    def bind_thread(self, key: str, session_id: str, task_id: str, subject: str | None = None) -> None:
        self.db.x(
            """UPDATE threads SET subscribed_session=?, task_id=?, subject=COALESCE(?, subject), updated_at=?
               WHERE key=?""",
            (session_id, task_id, subject, now_iso(), key),
        )

    def unbind_thread(self, key: str) -> None:
        self.db.x(
            "UPDATE threads SET subscribed_session=NULL, task_id=NULL, updated_at=? WHERE key=?",
            (now_iso(), key),
        )

    def threads_for_session(self, session_id: str) -> list[dict]:
        return self.db.q("SELECT * FROM threads WHERE subscribed_session=?", (session_id,))

    # ------------------------------------------------------------------- tasks
    def create_task(
        self,
        *,
        title: str,
        goal: str,
        thread_key: str | None = None,
        subject: str | None = None,
        mode: str = "normal",
        owner_session: str | None = None,
        status: str = "open",
        profile_id: str | None = None,
    ) -> str:
        tid = new_id("task")
        now = now_iso()
        self.db.x(
            """INSERT INTO tasks(id, thread_key, subject, title, goal, mode, profile_id, status,
                   owner_session, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (tid, thread_key, subject, title, goal, mode, profile_id, status, owner_session, now, now),
        )
        return tid

    def get_task(self, task_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM tasks WHERE id=?", (task_id,))

    def update_task(self, task_id: str, **fields: Any) -> None:
        allowed = {"status", "progress", "result", "owner_session", "subject", "title", "goal"}
        sets = [(k, v) for k, v in fields.items() if k in allowed]
        if not sets:
            return
        assignments = ", ".join(f"{k}=?" for k, _ in sets)
        values = [v for _, v in sets]
        status = next((v for k, v in sets if k == "status"), None)
        finished = now_iso() if status in FINAL_TASK_STATUSES else None
        self.db.x(
            f"UPDATE tasks SET {assignments}, updated_at=?, finished_at=COALESCE(?, finished_at) WHERE id=?",
            (*values, now_iso(), finished, task_id),
        )

    def active_tasks(self) -> list[dict]:
        marks = ",".join("?" for _ in ACTIVE_TASK_STATUSES)
        return self.db.q(
            f"SELECT * FROM tasks WHERE status IN ({marks}) ORDER BY created_at",
            ACTIVE_TASK_STATUSES,
        )

    def find_task_by_subject(self, subject: str | None, active_only: bool = True) -> dict | None:
        if not subject:
            return None
        if active_only:
            marks = ",".join("?" for _ in ROUTABLE_TASK_STATUSES)
            return self.db.q1(
                f"SELECT * FROM tasks WHERE subject=? AND status IN ({marks}) ORDER BY created_at DESC LIMIT 1",
                (subject, *ROUTABLE_TASK_STATUSES),
            )
        return self.db.q1(
            "SELECT * FROM tasks WHERE subject=? ORDER BY created_at DESC LIMIT 1", (subject,)
        )

    def tasks_for_thread(self, thread_key: str) -> list[dict]:
        return self.db.q("SELECT * FROM tasks WHERE thread_key=? ORDER BY created_at", (thread_key,))

    def all_tasks(self, limit: int = 50) -> list[dict]:
        return self.db.q("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,))

    # ---------------------------------------------------------------- sessions
    def create_session(
        self,
        role: str,
        thread_key: str | None = None,
        task_id: str | None = None,
        status: str = "idle",
        profile_id: str | None = None,
    ) -> str:
        sid = new_id("ses")
        now = now_iso()
        self.db.x(
            """INSERT INTO sessions(id, role, thread_key, task_id, profile_id, status,
                   last_heartbeat, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
            (sid, role, thread_key, task_id, profile_id, status, now, now, now),
        )
        return sid

    def get_session(self, session_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM sessions WHERE id=?", (session_id,))

    def update_session(self, session_id: str, **fields: Any) -> None:
        allowed = {
            "status", "summary", "compacted_until", "step_count", "last_heartbeat",
            "task_id", "thread_key", "profile_id",
        }
        sets = [(k, v) for k, v in fields.items() if k in allowed]
        if not sets:
            return
        assignments = ", ".join(f"{k}=?" for k, _ in sets)
        values = [v for _, v in sets]
        self.db.x(
            f"UPDATE sessions SET {assignments}, updated_at=? WHERE id=?",
            (*values, now_iso(), session_id),
        )

    def set_session_status(self, session_id: str, status: str) -> None:
        self.update_session(session_id, status=status)

    def touch_session(self, session_id: str) -> None:
        self.db.x(
            "UPDATE sessions SET last_heartbeat=?, updated_at=? WHERE id=?",
            (now_iso(), now_iso(), session_id),
        )

    def sessions_with_status(self, status: str) -> list[dict]:
        return self.db.q("SELECT * FROM sessions WHERE status=? ORDER BY updated_at", (status,))

    def running_sessions(self) -> list[dict]:
        return self.sessions_with_status("running")

    def session_for_task(self, task_id: str) -> dict | None:
        return self.db.q1(
            "SELECT * FROM sessions WHERE task_id=? AND role='worker' ORDER BY created_at DESC LIMIT 1",
            (task_id,),
        )

    def router_session(self) -> dict:
        row = self.db.q1("SELECT * FROM sessions WHERE role='router' ORDER BY created_at LIMIT 1")
        if row:
            return row
        sid = self.create_session("router", status="idle")
        return self.get_session(sid)  # type: ignore[return-value]

    def append_log(
        self,
        session_id: str,
        role: str,
        kind: str,
        content: dict | str,
        run_id: str | None = None,
    ) -> int:
        payload = content if isinstance(content, str) else j(content)
        with self.db.tx() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS seq FROM session_log WHERE session_id=?",
                (session_id,),
            ).fetchone()
            seq = int(row["seq"])
            conn.execute(
                """INSERT INTO session_log(session_id, seq, role, kind, content, run_id, created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (session_id, seq, role, kind, payload, run_id, now_iso()),
            )
        return seq

    def log_slice(self, session_id: str, after_seq: int = 0, limit: int = 500) -> list[dict]:
        return self.db.q(
            """SELECT * FROM session_log WHERE session_id=? AND seq>?
               ORDER BY seq ASC LIMIT ?""",
            (session_id, after_seq, limit),
        )

    def log_tail(self, session_id: str, n: int = 12) -> list[dict]:
        rows = self.db.q(
            "SELECT * FROM session_log WHERE session_id=? ORDER BY seq DESC LIMIT ?",
            (session_id, n),
        )
        return list(reversed(rows))

    def log_after(self, session_id: str, seq: int) -> list[dict]:
        return self.log_slice(session_id, seq)

    def set_summary(self, session_id: str, summary: str, until_seq: int) -> None:
        self.db.x(
            "UPDATE sessions SET summary=?, compacted_until=?, updated_at=? WHERE id=?",
            (summary, until_seq, now_iso(), session_id),
        )

    # -------------------------------------------------------------------- runs
    def start_run(self, session_id: str, role: str, trigger_event_id: str | None = None) -> str:
        rid = new_id("run")
        self.db.x(
            """INSERT INTO runs(id, session_id, role, trigger_event_id, status, started_at)
               VALUES(?,?,?,?, 'running', ?)""",
            (rid, session_id, role, trigger_event_id, now_iso()),
        )
        return rid

    def update_run(self, run_id: str, **fields: Any) -> None:
        allowed = {"status", "steps", "tokens_in", "tokens_out", "outcome", "error", "ended_at"}
        sets = [(k, v) for k, v in fields.items() if k in allowed]
        if not sets:
            return
        assignments = ", ".join(f"{k}=?" for k, _ in sets)
        self.db.x(f"UPDATE runs SET {assignments} WHERE id=?", (*[v for _, v in sets], run_id))

    def finish_run(
        self,
        run_id: str,
        status: str = "done",
        outcome: str | None = None,
        error: str | None = None,
    ) -> None:
        self.db.x(
            "UPDATE runs SET status=?, outcome=?, error=?, ended_at=? WHERE id=?",
            (status, outcome, error, now_iso(), run_id),
        )

    def get_run(self, run_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM runs WHERE id=?", (run_id,))

    def latest_run(self, session_id: str) -> dict | None:
        return self.db.q1(
            "SELECT * FROM runs WHERE session_id=? ORDER BY started_at DESC LIMIT 1", (session_id,)
        )

    def running_runs(self) -> list[dict]:
        return self.db.q("SELECT * FROM runs WHERE status='running' ORDER BY started_at")

    def recover_after_restart(self) -> dict[str, int]:
        """At-least-once recovery for work that was in flight when the process died.

        There is exactly one Runtime per state directory, so on startup every
        ``claimed`` event and every ``sending`` message is abandoned. Events go
        back to the inbox; messages back to the outbox; interrupted runs and
        sessions become visible to the Watchdog / next pump.
        """
        now = now_iso()
        with self.db.tx() as conn:
            events = conn.execute(
                """UPDATE events SET status='queued', claimed_at=NULL, available_at=?
                   WHERE status='claimed'""",
                (now,),
            ).rowcount
            messages = conn.execute(
                "UPDATE outbox SET status='pending' WHERE status='sending'"
            ).rowcount
            runs = conn.execute(
                """UPDATE runs SET status='interrupted',
                       error=COALESCE(error, 'process restarted'),
                       ended_at=COALESCE(ended_at, ?)
                   WHERE status='running'""",
                (now,),
            ).rowcount
            sessions = conn.execute(
                "UPDATE sessions SET status='idle' WHERE status='running'"
            ).rowcount
        return {"events": events, "messages": messages, "runs": runs, "sessions": sessions}

    # ------------------------------------------------------------------ timers
    def add_timer(
        self,
        *,
        kind: str,
        name: str,
        prompt: str,
        delay_s: float | None = None,
        fire_at: str | None = None,
        interval_s: float | None = None,
        session_id: str | None = None,
        task_id: str | None = None,
        thread_key: str | None = None,
        subject: str | None = None,
    ) -> str:
        tid = new_id("tmr")
        self.db.x(
            """INSERT INTO timers(id, kind, name, fire_at, interval_s, session_id, task_id, thread_key,
                   subject, prompt, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                tid, kind, name, fire_at or later_iso(delay_s or 0.0), interval_s, session_id,
                task_id, thread_key, subject, prompt, now_iso(),
            ),
        )
        return tid

    def get_timer(self, timer_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM timers WHERE id=?", (timer_id,))

    def due_timers(self, now: str, limit: int = 20) -> list[dict]:
        return self.db.q(
            "SELECT * FROM timers WHERE status='pending' AND fire_at<=? ORDER BY fire_at LIMIT ?",
            (now, limit),
        )

    def claim_timer(self, timer_id: str) -> dict | None:
        """Atomically mark a due timer fired; returns the row when this caller won."""
        return self.db.q1(
            "UPDATE timers SET status='fired', fired_at=? WHERE id=? AND status='pending' RETURNING *",
            (now_iso(), timer_id),
        )

    def reschedule_timer(self, timer_id: str, next_fire_at: str) -> None:
        self.db.x(
            "UPDATE timers SET status='pending', fire_at=?, fired_at=NULL WHERE id=?",
            (next_fire_at, timer_id),
        )

    def cancel_timers(
        self, *, task_id: str | None = None, session_id: str | None = None, kind: str | None = None
    ) -> int:
        conditions, params = ["status='pending'"], []
        if task_id:
            conditions.append("task_id=?")
            params.append(task_id)
        if session_id:
            conditions.append("session_id=?")
            params.append(session_id)
        if kind:
            conditions.append("kind=?")
            params.append(kind)
        return self.db.x(f"UPDATE timers SET status='cancelled' WHERE {' AND '.join(conditions)}", params)

    def pending_timers(self, task_id: str | None = None) -> list[dict]:
        if task_id:
            return self.db.q(
                "SELECT * FROM timers WHERE status='pending' AND task_id=? ORDER BY fire_at", (task_id,)
            )
        return self.db.q("SELECT * FROM timers WHERE status='pending' ORDER BY fire_at")

    # --------------------------------------------------------------- approvals
    def create_approval(
        self,
        *,
        session_id: str,
        tool: str,
        args: dict,
        reason: str,
        call_id: str | None = None,
        task_id: str | None = None,
        thread_key: str | None = None,
        risk: str = "high",
        run_id: str | None = None,
    ) -> str:
        aid = new_id("apr")
        self.db.x(
            """INSERT INTO approvals(id, session_id, task_id, thread_key, tool, call_id, args, args_digest,
                   reason, risk, created_at, run_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (aid, session_id, task_id, thread_key, tool, call_id, j(args), _digest([tool, args]), reason, risk, now_iso(), run_id),
        )
        return aid

    def get_approval(self, approval_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM approvals WHERE id=?", (approval_id,))

    def pending_approvals(self) -> list[dict]:
        return self.db.q("SELECT * FROM approvals WHERE status='pending' ORDER BY created_at")

    def pending_approval_for_session(self, session_id: str) -> dict | None:
        return self.db.q1(
            "SELECT * FROM approvals WHERE session_id=? AND status='pending' ORDER BY created_at DESC LIMIT 1",
            (session_id,),
        )

    def resolve_approval(self, approval_id: str, status: str, resolution: str = "") -> bool:
        """Exactly-once transition pending -> approved/denied."""
        changed = self.db.x(
            "UPDATE approvals SET status=?, resolution=?, resolved_at=? WHERE id=? AND status='pending'",
            (status, resolution, now_iso(), approval_id),
        )
        return changed > 0

    # ------------------------------------------------------------------ outbox
    def enqueue_message(
        self,
        *,
        channel: str,
        text: str,
        thread_key: str | None = None,
        task_id: str | None = None,
        session_id: str | None = None,
        kind: str = "report",
        dedupe_key: str | None = None,
        priority: int = 0,
        available_at: str | None = None,
    ) -> tuple[str, bool]:
        if dedupe_key:
            existing = self.db.q1("SELECT id FROM outbox WHERE dedupe_key=?", (dedupe_key,))
            if existing:
                return existing["id"], False
        mid = new_id("msg")
        now = now_iso()
        try:
            self.db.x(
                """INSERT INTO outbox(id, channel, thread_key, task_id, session_id, msg_kind, text,
                       dedupe_key, priority, available_at, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (mid, channel, thread_key, task_id, session_id, kind, text, dedupe_key, priority,
                 available_at or now, now),
            )
        except Exception as exc:
            if "UNIQUE" not in str(exc).upper():
                raise
            existing = self.db.q1("SELECT id FROM outbox WHERE dedupe_key=?", (dedupe_key,))
            if not existing:
                raise
            return existing["id"], False
        return mid, True

    def claim_messages(self, ids: Iterable[str]) -> list[dict]:
        ids = list(ids)
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        return self.db.q(
            f"UPDATE outbox SET status='sending', attempts=attempts+1 WHERE id IN ({marks}) AND status='pending' RETURNING *",
            ids,
        )

    def due_message_ids(self, now: str, limit: int = 20) -> list[dict]:
        return self.db.q(
            "SELECT id FROM outbox WHERE status='pending' AND available_at<=? ORDER BY priority DESC, created_at LIMIT ?",
            (now, limit),
        )

    def mark_message_sent(self, message_id: str) -> None:
        self.db.x(
            "UPDATE outbox SET status='sent', sent_at=? WHERE id=?", (now_iso(), message_id)
        )

    def mark_message_failed(self, message_id: str, error: str, max_attempts: int = 3) -> str:
        row = self.db.q1("SELECT attempts FROM outbox WHERE id=?", (message_id,))
        attempts = int(row["attempts"]) if row else 1
        if attempts >= max_attempts:
            self.db.x("UPDATE outbox SET status='dead', error=? WHERE id=?", (error[:500], message_id))
            return "dead"
        delay = min(10.0, 0.5 * (2 ** (attempts - 1)))
        self.db.x(
            "UPDATE outbox SET status='pending', error=?, available_at=? WHERE id=?",
            (error[:500], later_iso(delay), message_id),
        )
        return "pending"

    def get_message(self, message_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM outbox WHERE id=?", (message_id,))

    def recent_messages(self, limit: int = 12) -> list[dict]:
        return self.db.q("SELECT * FROM outbox ORDER BY created_at DESC LIMIT ?", (limit,))

    def list_messages(
        self,
        *,
        status: str | None = None,
        kind: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict]:
        conditions: list[str] = []
        params: list[Any] = []
        for column, value in (("status", status), ("msg_kind", kind)):
            if value:
                conditions.append(f"{column}=?")
                params.append(value)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        return self.db.q(
            f"SELECT * FROM outbox{where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (*params, max(1, min(500, limit)), max(0, offset)),
        )

    def count_messages_matching(self, *, status: str | None = None, kind: str | None = None) -> int:
        conditions: list[str] = []
        params: list[Any] = []
        for column, value in (("status", status), ("msg_kind", kind)):
            if value:
                conditions.append(f"{column}=?")
                params.append(value)
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        return int(self.db.scalar(f"SELECT COUNT(*) FROM outbox{where}", params))

    def retry_message(self, message_id: str) -> bool:
        changed = self.db.x(
            """UPDATE outbox SET status='pending', attempts=0, available_at=?, error=NULL,
                   sent_at=NULL WHERE id=? AND status='dead'""",
            (now_iso(), message_id),
        )
        return changed > 0

    def recent_runs(self, limit: int = 50) -> list[dict]:
        return self.db.q(
            """SELECT r.*, s.role AS session_role, s.task_id, s.profile_id,
                      t.title AS task_title, t.mode AS task_mode, t.status AS task_status,
                      e.text AS trigger_text, e.source AS trigger_source
               FROM runs r
               LEFT JOIN sessions s ON s.id=r.session_id
               LEFT JOIN tasks t ON t.id=s.task_id
               LEFT JOIN events e ON e.id=r.trigger_event_id
               ORDER BY r.started_at DESC LIMIT ?""",
            (max(1, min(200, limit)),),
        )

    def live_runtime(self) -> dict:
        """A compact, read-only view of what is running right now."""
        runs = self.db.q(
            """SELECT r.*, s.role AS session_role, s.task_id, s.profile_id,
                      t.title AS task_title, t.status AS task_status,
                      e.text AS trigger_text, e.source AS trigger_source
               FROM runs r
               LEFT JOIN sessions s ON s.id=r.session_id
               LEFT JOIN tasks t ON t.id=s.task_id
               LEFT JOIN events e ON e.id=r.trigger_event_id
               WHERE r.status IN ('running','waiting_approval')
               ORDER BY r.started_at"""
        )
        approvals = self.pending_approvals()
        approval_by_run = {row.get("run_id"): row for row in approvals if row.get("run_id")}
        items: list[dict] = []
        for run in runs:
            approval = approval_by_run.get(run.get("id"))
            if run.get("status") == "waiting_approval" or approval:
                module = "human"
                label = "HUMAN · 等审批"
                detail = (
                    f"{approval.get('tool')} · {approval.get('reason')}"
                    if approval
                    else "等待人工确认"
                )
            elif run.get("role") == "router":
                module = "router"
                label = "ROUTER · 决策中"
                detail = "single-flight · 批处理"
            else:
                module = "worker"
                label = "WORKER · 执行中"
                detail = f"{run.get('task_title') or run.get('session_id')}"
            items.append(
                {
                    "kind": "run",
                    "module": module,
                    "label": label,
                    "title": run.get("task_title") or run.get("trigger_text") or run.get("id"),
                    "detail": detail,
                    "status": run.get("status"),
                    "steps": int(run.get("steps") or 0),
                    "tokens": int(run.get("tokens_in") or 0) + int(run.get("tokens_out") or 0),
                    "started_at": run.get("started_at"),
                    "session_id": run.get("session_id"),
                    "profile_id": run.get("profile_id"),
                }
            )

        queued = self.db.q(
            """SELECT id, source, kind, text, status, created_at, attempts
               FROM events WHERE status IN ('queued','claimed')
               ORDER BY created_at LIMIT 8"""
        )
        for event in queued[:4]:
            items.append(
                {
                    "kind": "event",
                    "module": "inbox",
                    "label": "INBOX · 排队",
                    "title": event.get("text"),
                    "detail": f"{event.get('source')} · {event.get('kind')} · attempts={event.get('attempts')}",
                    "status": event.get("status"),
                    "steps": 0,
                    "tokens": 0,
                    "started_at": event.get("created_at"),
                    "session_id": None,
                    "profile_id": None,
                }
            )

        pending_messages = int(
            self.db.scalar("SELECT COUNT(*) FROM outbox WHERE status='pending'")
        )
        if pending_messages:
            items.append(
                {
                    "kind": "outbox",
                    "module": "outbox",
                    "label": "OUTBOX · 待投递",
                    "title": f"{pending_messages} 条消息等待 Dispatcher",
                    "detail": "priority · retry · dedupe",
                    "status": "pending",
                    "steps": 0,
                    "tokens": 0,
                    "started_at": None,
                    "session_id": None,
                    "profile_id": None,
                }
            )

        modules = sorted({item["module"] for item in items})
        return {
            "items": items,
            "modules": modules,
            "queued_events": len(queued),
            "pending_messages": pending_messages,
            "pending_approvals": len(approvals),
        }

    def sent_messages_for_task(self, task_id: str, limit: int = 5) -> list[dict]:
        return self.db.q(
            "SELECT * FROM outbox WHERE task_id=? AND status='sent' ORDER BY created_at DESC LIMIT ?",
            (task_id, limit),
        )

    # ------------------------------------------------------------------ memory
    def memory_set(self, scope: str, key: str, value: str, pinned: bool = False) -> None:
        self.db.x(
            """INSERT INTO memory(scope, key, value, pinned, updated_at) VALUES(?,?,?,?,?)
               ON CONFLICT(scope, key) DO UPDATE SET value=excluded.value,
                   pinned=MAX(memory.pinned, excluded.pinned), updated_at=excluded.updated_at""",
            (scope, key, value, 1 if pinned else 0, now_iso()),
        )

    def memory_get(self, scope: str, key: str) -> dict | None:
        return self.db.q1("SELECT * FROM memory WHERE scope=? AND key=?", (scope, key))

    def memory_list(self, scope: str | None = None) -> list[dict]:
        if scope:
            return self.db.q(
                "SELECT * FROM memory WHERE scope=? ORDER BY pinned DESC, updated_at DESC", (scope,)
            )
        return self.db.q("SELECT * FROM memory ORDER BY pinned DESC, updated_at DESC")

    # --------------------------------------------------------------- artifacts
    def save_artifact(
        self,
        *,
        kind: str,
        title: str,
        body: str,
        thread_key: str | None = None,
        task_id: str | None = None,
        session_id: str | None = None,
    ) -> str:
        aid = new_id("art")
        self.db.x(
            """INSERT INTO artifacts(id, kind, title, body, thread_key, task_id, session_id, created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (aid, kind, title, body, thread_key, task_id, session_id, now_iso()),
        )
        return aid

    def get_artifact(self, artifact_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM artifacts WHERE id=?", (artifact_id,))

    def artifacts_for(self, *, task_id: str | None = None, thread_key: str | None = None) -> list[dict]:
        if task_id:
            return self.db.q("SELECT * FROM artifacts WHERE task_id=? ORDER BY created_at", (task_id,))
        if thread_key:
            return self.db.q("SELECT * FROM artifacts WHERE thread_key=? ORDER BY created_at", (thread_key,))
        return []

    # -------------------------------------------------------------------- jobs
    def create_job(self, *, session_id: str, task_id: str | None, name: str, command: str) -> str:
        jid = new_id("job")
        self.db.x(
            "INSERT INTO jobs(id, session_id, task_id, name, command, created_at) VALUES(?,?,?,?,?,?)",
            (jid, session_id, task_id, name, command, now_iso()),
        )
        return jid

    def finish_job(self, job_id: str, status: str, exit_code: int | None, output: str, artifact_id: str | None) -> None:
        self.db.x(
            "UPDATE jobs SET status=?, exit_code=?, output=?, artifact_id=?, ended_at=? WHERE id=?",
            (status, exit_code, output[:20000], artifact_id, now_iso(), job_id),
        )

    def get_job(self, job_id: str) -> dict | None:
        return self.db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))

    # ----------------------------------------------------------- interventions
    def add_intervention(self, kind: str, target: str, detail: str, action: str) -> str:
        iid = new_id("iv")
        self.db.x(
            "INSERT INTO interventions(id, kind, target, detail, action, created_at) VALUES(?,?,?,?,?,?)",
            (iid, kind, target, detail, action, now_iso()),
        )
        return iid

    def interventions(self, limit: int = 20) -> list[dict]:
        return self.db.q("SELECT * FROM interventions ORDER BY created_at DESC LIMIT ?", (limit,))

    # ---------------------------------------------------------------------- kv
    def kv_set(self, key: str, value: str) -> None:
        self.db.x(
            """INSERT INTO kv(key, value, updated_at) VALUES(?,?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
            (key, value, now_iso()),
        )

    def kv_get(self, key: str) -> str | None:
        row = self.db.q1("SELECT value FROM kv WHERE key=?", (key,))
        return row["value"] if row else None

    def kv_pop(self, key: str) -> str | None:
        with self.db.tx() as conn:
            row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM kv WHERE key=?", (key,))
            return row["value"]

    # ----------------------------------------------------------------- metrics
    def metric(self, name: str, value: float = 1.0, tags: dict | None = None) -> None:
        self.db.x(
            "INSERT INTO metrics(ts, name, value, tags) VALUES(?,?,?,?)",
            (now_iso(), name, float(value), j(tags or {})),
        )

    def metric_totals(self) -> dict[str, float]:
        rows = self.db.q("SELECT name, SUM(value) AS total FROM metrics GROUP BY name")
        return {r["name"]: float(r["total"] or 0) for r in rows}

    def metric_series(self, name: str) -> list[dict]:
        return self.db.q("SELECT ts, value, tags FROM metrics WHERE name=? ORDER BY id", (name,))

    # ------------------------------------------------------------------- views
    def worker_sessions(self, *, status: str | None = None, limit: int = 100) -> list[dict]:
        where = " WHERE s.role='worker'"
        params: list[Any] = []
        if status:
            where += " AND s.status=?"
            params.append(status)
        return self.db.q(
            f"""
            SELECT s.*, t.title AS task_title, t.status AS task_status, t.mode AS task_mode,
                   t.progress AS task_progress, t.subject AS task_subject,
                   (SELECT COUNT(*) FROM runs r WHERE r.session_id=s.id) AS run_count,
                   (SELECT COALESCE(SUM(r.steps), 0) FROM runs r WHERE r.session_id=s.id) AS steps_total,
                   (SELECT COALESCE(SUM(r.tokens_in + r.tokens_out), 0) FROM runs r
                     WHERE r.session_id=s.id) AS tokens_total,
                   (SELECT MAX(r.started_at) FROM runs r WHERE r.session_id=s.id) AS last_run_at
            FROM sessions s LEFT JOIN tasks t ON t.id=s.task_id
            {where}
            ORDER BY CASE s.status WHEN 'running' THEN 0 WHEN 'waiting_approval' THEN 1 ELSE 2 END,
                     s.updated_at DESC
            LIMIT ?
            """,
            (*params, max(1, min(500, limit))),
        )

    def worker_stats(self) -> dict:
        rows = self.db.q(
            "SELECT status, COUNT(*) AS n FROM sessions WHERE role='worker' GROUP BY status"
        )
        stats = {row["status"]: int(row["n"]) for row in rows}
        stats["total"] = sum(stats.values())
        for key in ("running", "waiting_approval", "idle"):
            stats.setdefault(key, 0)
        return stats

    def status_snapshot(self) -> dict:
        tasks = self.db.q(
            """SELECT t.*, s.status AS session_status FROM tasks t
               LEFT JOIN sessions s ON s.task_id=t.id AND s.role='worker'
               ORDER BY t.created_at DESC LIMIT 20"""
        )
        return {
            "tasks": tasks,
            "sessions": self.db.q("SELECT * FROM sessions ORDER BY updated_at DESC LIMIT 20"),
            "workers": self.worker_sessions(limit=30),
            "worker_stats": self.worker_stats(),
            "approvals": self.pending_approvals(),
            "timers": self.pending_timers(),
            "messages": self.recent_messages(10),
            "interventions": self.interventions(10),
            "counts": {
                "events": self.count_events(),
                "queued": self.count_events("queued"),
                "filtered": self.count_events("filtered"),
                "dead": self.count_events("dead"),
                "tasks_active": len(self.active_tasks()),
                "pending_approvals": len(self.pending_approvals()),
                "pending_messages": int(
                    self.db.scalar("SELECT COUNT(*) FROM outbox WHERE status='pending'")
                ),
            },
            "inbox": self.inbox_stats(),
            "outbox": self.outbox_stats(),
            "event_sources": self.event_source_counts(),
            "recent_events": self.recent_events(20),
            "metrics": self.metric_totals(),
            "queued_events": self.db.q(
                "SELECT * FROM events WHERE status IN ('queued','claimed') ORDER BY created_at DESC LIMIT 20"
            ),
        }
