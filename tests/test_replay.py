"""Read-only replay timeline tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from alwayson.db import Database
from alwayson.replay import build_replay, recent_events
from alwayson.store import Store
from alwayson.util import now_iso


class ReplayTest(unittest.TestCase):
    def test_event_path_covers_all_modules(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        try:
            store = Store(Database.open(Path(tmp.name) / "replay.sqlite"))
            task_id = store.create_task(
                title="checkout 回归排查",
                goal="定位失败并交付结论",
                thread_key="im:team-checkout",
                subject="checkout-api",
            )
            session_id = store.create_session("worker", "im:team-checkout", task_id, status="idle")
            event_id, _ = store.enqueue_event(
                source="im",
                kind="message",
                text="checkout p95 报警",
                thread_key="im:team-checkout",
                subject="checkout-api",
                task_id=task_id,
                session_id=session_id,
            )
            store.db.x(
                "UPDATE events SET status='done', triaged_at=?, value_score=0.95, value_reason='test' WHERE id=?",
                (now_iso(), event_id),
            )
            router_run = store.start_run(session_id, "router", event_id)
            store.finish_run(router_run, "done")
            worker_run = store.start_run(session_id, "worker", event_id)
            store.update_run(worker_run, steps=3, tokens_in=80, tokens_out=20)
            store.finish_run(worker_run, "done", outcome="已给出结论")
            approval_id = store.create_approval(
                session_id=session_id,
                task_id=task_id,
                tool="apply_prod_config",
                args={"path": "a"},
                reason="生产变更",
            )
            store.resolve_approval(approval_id, "approved", "允许")
            message_id, _ = store.enqueue_message(
                channel="im:team-checkout",
                text="结论已出",
                task_id=task_id,
                session_id=session_id,
            )
            store.mark_message_sent(message_id)

            replay = build_replay(store, event_id)
            self.assertIsNotNone(replay)
            modules = [step["module"] for step in replay["steps"]]
            self.assertIn("sources", modules)
            self.assertIn("inbox", modules)
            self.assertIn("router", modules)
            self.assertIn("worker", modules)
            self.assertIn("outbox", modules)
            self.assertIn("human", modules)
            self.assertEqual(recent_events(store)[0]["id"], event_id)
            store.db.close()
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
