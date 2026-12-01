"""Schema migration test for databases created before inbox triage columns."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from alwayson.db import Database


class MigrationTest(unittest.TestCase):
    def test_legacy_events_table_gets_triage_columns_and_index(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            path = Path(tmp.name) / "legacy.sqlite"
            conn = sqlite3.connect(path)
            conn.execute(
                """
                CREATE TABLE events (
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
                    session_id TEXT,
                    task_id TEXT,
                    priority INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    available_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    claimed_at TEXT,
                    finished_at TEXT,
                    last_error TEXT
                )
                """
            )
            conn.commit()
            conn.close()

            db = Database.open(path)
            columns = {row["name"] for row in db.q("PRAGMA table_info(events)")}
            self.assertTrue({"value_score", "value_reason", "triaged_at", "digest_id"} <= columns)
            task_columns = {row["name"] for row in db.q("PRAGMA table_info(tasks)")}
            session_columns = {row["name"] for row in db.q("PRAGMA table_info(sessions)")}
            self.assertIn("profile_id", task_columns)
            self.assertIn("profile_id", session_columns)
            index = db.q1(
                "SELECT name FROM sqlite_master WHERE type='index' AND name='idx_events_digest'"
            )
            self.assertIsNotNone(index)
            db.close()
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
