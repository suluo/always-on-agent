"""SQLite persistence: one database, explicit transactions, WAL mode.

The schema is intentionally close to the two reference architectures:

* ``events``      durable Event Inbox (Anthropic) / inbound Triggers (DeepSeek)
* ``threads``     conversation/work threads, with a subscribed worker session
* ``tasks``       units of work ("work items") owned by one worker session
* ``sessions``    durable session state (the log lives outside the context window)
* ``session_log`` append-only event log
* ``runs``        one wake-up execution of a session
* ``timers``      follow-ups and recurring schedules
* ``approvals``   deferred tool calls waiting for a human
* ``outbox``      messages waiting for delivery
* ``memory``      long-lived instructions/notes/progress
* ``artifacts``   spilled context (large tool output) addressed by id
* ``jobs``        async tool calls that return immediately
* ``interventions`` watchdog actions
* ``metrics``     observability
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    external_id TEXT,
    dedupe_key TEXT UNIQUE,
    thread_key TEXT,
    subject TEXT,
    text TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'queued',
    filter_stage TEXT,
    filter_reason TEXT,
    value_score REAL NOT NULL DEFAULT 0,
    value_reason TEXT,
    triaged_at TEXT,
    digest_id TEXT,
    session_id TEXT,
    task_id TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    claimed_at TEXT,
    finished_at TEXT,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_status ON events(status, available_at);
CREATE INDEX IF NOT EXISTS idx_events_thread ON events(thread_key, created_at);

CREATE TABLE IF NOT EXISTS threads (
    key TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    title TEXT NOT NULL,
    subject TEXT,
    subscribed_session TEXT,
    task_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    thread_key TEXT,
    subject TEXT,
    title TEXT NOT NULL,
    goal TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'normal',
    profile_id TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    owner_session TEXT,
    progress TEXT NOT NULL DEFAULT '',
    result TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_subject ON tasks(subject, status);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    thread_key TEXT,
    task_id TEXT,
    profile_id TEXT,
    status TEXT NOT NULL DEFAULT 'idle',
    summary TEXT,
    compacted_until INTEGER NOT NULL DEFAULT 0,
    step_count INTEGER NOT NULL DEFAULT 0,
    last_heartbeat TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status);

CREATE TABLE IF NOT EXISTS session_log (
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    run_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, seq)
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    trigger_event_id TEXT,
    status TEXT NOT NULL,
    steps INTEGER NOT NULL DEFAULT 0,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    outcome TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_session ON runs(session_id, started_at);

CREATE TABLE IF NOT EXISTS timers (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    fire_at TEXT NOT NULL,
    interval_s REAL,
    session_id TEXT,
    task_id TEXT,
    thread_key TEXT,
    subject TEXT,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    fired_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_timers_due ON timers(status, fire_at);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    task_id TEXT,
    thread_key TEXT,
    tool TEXT NOT NULL,
    call_id TEXT,
    args TEXT NOT NULL,
    args_digest TEXT NOT NULL,
    reason TEXT NOT NULL,
    risk TEXT NOT NULL DEFAULT 'high',
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    resolution TEXT,
    run_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status, created_at);

CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    thread_key TEXT,
    task_id TEXT,
    session_id TEXT,
    msg_kind TEXT NOT NULL,
    text TEXT NOT NULL,
    dedupe_key TEXT UNIQUE,
    priority INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    available_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, available_at);

CREATE TABLE IF NOT EXISTS memory (
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (scope, key)
);

CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    thread_key TEXT,
    task_id TEXT,
    session_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    task_id TEXT,
    name TEXT NOT NULL,
    command TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    exit_code INTEGER,
    output TEXT,
    artifact_id TEXT,
    created_at TEXT NOT NULL,
    ended_at TEXT
);

CREATE TABLE IF NOT EXISTS interventions (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    target TEXT,
    detail TEXT NOT NULL,
    action TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    name TEXT NOT NULL,
    value REAL NOT NULL,
    tags TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_metrics_name ON metrics(name, ts);
"""


class Database:
    """Thread-safe SQLite wrapper with a single write transaction at a time."""

    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=15.0, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=15000")
        self._conn.executescript(SCHEMA)
        self._ensure_columns()
        self._conn.execute(
            "INSERT OR REPLACE INTO schema_meta(key, value) VALUES('version', '3')"
        )

    def _ensure_columns(self) -> None:
        """Add columns introduced by later schemas without breaking old DBs."""
        additions = {
            "events": {
                "value_score": "REAL NOT NULL DEFAULT 0",
                "value_reason": "TEXT",
                "triaged_at": "TEXT",
                "digest_id": "TEXT",
            },
            "tasks": {"profile_id": "TEXT"},
            "sessions": {"profile_id": "TEXT"},
        }
        for table, columns_to_add in additions.items():
            columns = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, ddl in columns_to_add.items():
                if name not in columns:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_digest ON events(status, digest_id, created_at)"
        )

    @classmethod
    def open(cls, path: Path | str) -> Database:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        return cls(path)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    def q(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def q1(self, sql: str, params: tuple | list = ()) -> dict[str, Any] | None:
        rows = self.q(sql, params)
        return rows[0] if rows else None

    def x(self, sql: str, params: tuple | list = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
        return cur.rowcount

    def scalar(self, sql: str, params: tuple | list = (), default: Any = 0) -> Any:
        row = self.q1(sql, params)
        if not row:
            return default
        value = next(iter(row.values()))
        return default if value is None else value

    def close(self) -> None:
        with self._lock:
            self._conn.close()
