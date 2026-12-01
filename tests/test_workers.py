"""Worker session view and derived profile tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from alwayson.db import Database
from alwayson.store import Store
from alwayson.ui import _worker_profile


class WorkerViewTest(unittest.TestCase):
    def test_session_joins_task_and_run_totals(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            store = Store(Database.open(Path(tmp.name) / "workers.sqlite"))
            task_id = store.create_task(
                title="排查 checkout 回归",
                goal="定位失败并给出结论",
                thread_key="im:team-checkout",
                subject="checkout-api",
            )
            session_id = store.create_session(
                "worker", "im:team-checkout", task_id, status="waiting_approval"
            )
            run_id = store.start_run(session_id, "worker")
            store.update_run(run_id, steps=3, tokens_in=100, tokens_out=20)
            store.finish_run(run_id, "done")

            workers = store.worker_sessions()
            self.assertEqual(len(workers), 1)
            worker = workers[0]
            self.assertEqual(worker["id"], session_id)
            self.assertEqual(worker["task_title"], "排查 checkout 回归")
            self.assertEqual(worker["task_status"], "open")
            self.assertEqual(worker["run_count"], 1)
            self.assertEqual(worker["steps_total"], 3)
            self.assertEqual(worker["tokens_total"], 120)
            self.assertEqual(store.worker_stats()["waiting_approval"], 1)
            store.db.close()
        finally:
            tmp.cleanup()

    def test_recent_runs_and_live_runtime_expose_current_state(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            store = Store(Database.open(Path(tmp.name) / "live.sqlite"))
            task_id = store.create_task(title="live task", goal="stay visible", profile_id="research")
            session_id = store.create_session(
                "worker", "im:live", task_id, status="running", profile_id="research"
            )
            run_id = store.start_run(session_id, "worker")
            store.update_run(run_id, steps=2, tokens_in=10, tokens_out=5)
            store.enqueue_event(source="im", kind="message", text="queued event")
            runs = store.recent_runs()
            self.assertEqual(runs[0]["id"], run_id)
            live = store.live_runtime()
            self.assertIn("worker", live["modules"])
            self.assertIn("inbox", live["modules"])
            self.assertTrue(live["items"])
            store.db.close()
        finally:
            tmp.cleanup()

    def test_profiles_show_overlapping_capabilities(self) -> None:
        general = _worker_profile({"task_mode": "normal", "thread_key": "im:x"})
        desktop = _worker_profile(
            {"task_mode": "normal", "thread_key": "mac:files:Desktop", "task_subject": "local-files"}
        )
        speculative = _worker_profile({"task_mode": "speculative", "thread_key": "im:x"})
        self.assertEqual(general["name"], "general")
        self.assertEqual(desktop["name"], "desktop")
        self.assertEqual(speculative["name"], "speculative")
        self.assertGreater(len(general["tools"]), len(desktop["tools"]))
        self.assertTrue(set(desktop["tools"]) <= set(general["tools"]))
        self.assertTrue(set(general["tools"]) == set(speculative["tools"]))
        self.assertIn("apply_prod_config", speculative["restricted"])
        speculative_desktop = _worker_profile(
            {
                "task_mode": "speculative",
                "thread_key": "mac:system",
                "task_subject": "local-system",
            }
        )
        self.assertEqual(speculative_desktop["name"], "speculative")
        self.assertTrue(speculative_desktop["desktop"])
        self.assertEqual(set(speculative_desktop["tools"]), set(desktop["tools"]))
        self.assertEqual(speculative_desktop["restricted"], ["schedule_followup"])


class OutboxManagementTest(unittest.TestCase):
    def test_list_dead_messages_and_retry(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            store = Store(Database.open(Path(tmp.name) / "outbox.sqlite"))
            message_id, _ = store.enqueue_message(channel="mac:test", text="dead message")
            store.claim_messages([message_id])
            self.assertEqual(store.mark_message_failed(message_id, "boom", max_attempts=1), "dead")
            self.assertEqual([m["id"] for m in store.list_messages(status="dead")], [message_id])
            self.assertEqual(store.count_messages_matching(status="dead"), 1)
            self.assertTrue(store.retry_message(message_id))
            self.assertEqual(store.get_message(message_id)["status"], "pending")
            self.assertEqual(store.get_message(message_id)["attempts"], 0)
            store.db.close()
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
