"""Inbox value filter and outbox digest tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from alwayson.config import Settings
from alwayson.console import Console
from alwayson.db import Database
from alwayson.digest import DigestService
from alwayson.inbox import Inbox
from alwayson.store import Store


class InboxTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(
            home=Path(self.tmp.name),
            inbox_debounce=0.0,
            inbox_wake=0.5,
            inbox_drop=0.2,
            digest_interval=0.0,
        )
        self.db = Database.open(self.settings.db_path)
        self.store = Store(self.db)
        self.console = Console(quiet=True)
        self.inbox = Inbox(self.store, self.settings, self.console)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def add(self, **kwargs) -> dict:
        event_id, _ = self.store.enqueue_event(**kwargs)
        return self.store.get_event(event_id)

    def test_alert_with_request_wakes_the_model(self) -> None:
        event = self.add(
            source="im",
            kind="alert",
            thread_key="im:checkout",
            subject="checkout-api",
            text="生产告警：p95 1180ms，错误率 4.2%，请尽快排查",
            payload={"addressed_to_agent": True},
        )
        triage = self.inbox.triage(event)
        self.assertEqual(triage.action, "wake")
        self.assertGreaterEqual(triage.score, 0.9)
        event = self.store.get_event(event["id"])
        self.assertIsNotNone(event["triaged_at"])
        self.assertGreater(event["value_score"], 0)

    def test_benign_file_batch_goes_to_digest(self) -> None:
        event = self.add(
            source="mac",
            kind="files_batch",
            thread_key="mac:files:Desktop",
            subject="local-files",
            text="本机文件监控：~/Desktop 新增 report.pdf（1.2 MB）。",
        )
        triage = self.inbox.triage(event)
        self.assertEqual(triage.action, "digest")
        self.assertEqual(self.store.inbox_stats()["digested"], 1)
        self.assertEqual(self.store.inbox_stats()["digest_pending"], 1)

    def test_vague_and_social_events_are_dropped_before_a_model_call(self) -> None:
        vague = self.add(
            source="im",
            kind="message",
            thread_key="im:random",
            text="听说搜索页最近有点慢，可能是 CDN 吧，也不确定。",
        )
        self.assertEqual(self.inbox.triage(vague).action, "drop")
        social = self.add(
            source="im", kind="message", thread_key="im:team", text="已阅，辛苦了"
        )
        self.assertEqual(self.inbox.triage(social).action, "drop")
        stats = self.store.inbox_stats()
        self.assertEqual(stats["filtered_value"], 2)
        self.assertEqual(stats["queued"], 0)
        dropped = self.store.get_event(vague["id"])
        self.assertEqual(dropped["status"], "filtered")
        self.assertEqual(dropped["filter_stage"], "value")
        self.assertGreater(dropped["value_score"], 0)  # score is retained for inspection

    def test_manual_event_actions_requeue_wake_and_ignore(self) -> None:
        event = self.add(source="im", kind="message", thread_key="im:x", text="李四 joined the channel")
        self.inbox.triage(event)
        self.assertEqual(self.store.get_event(event["id"])["status"], "filtered")

        self.assertTrue(self.store.manual_requeue_event(event["id"], force_wake=True))
        woken = self.store.get_event(event["id"])
        self.assertEqual(woken["status"], "queued")
        self.assertEqual(woken["value_score"], 1.0)
        self.assertGreaterEqual(woken["attempts"], 1)
        self.assertEqual(woken["value_reason"], "manual:wake")

        self.assertTrue(self.store.manual_ignore_event(event["id"], "UI 忽略"))
        ignored = self.store.get_event(event["id"])
        self.assertEqual(ignored["status"], "ignored")
        self.assertEqual(ignored["filter_stage"], "manual")

    def test_event_ledger_filters_by_status_and_counts_sources(self) -> None:
        digested = self.add(
            source="mac",
            kind="files_batch",
            thread_key="mac:files:Desktop",
            subject="local-files",
            text="本机文件监控：~/Desktop 新增 report.pdf。",
        )
        self.inbox.triage(digested)
        social = self.add(source="im", kind="message", thread_key="im:x", text="李四 joined the channel")
        self.inbox.triage(social)

        rows = self.store.list_events(status="digested")
        self.assertEqual([row["id"] for row in rows], [digested["id"]])
        filtered = self.store.list_events(status="filtered", source="im")
        self.assertEqual([row["id"] for row in filtered], [social["id"]])
        self.assertEqual(self.store.count_events_matching(status="filtered", source="im"), 1)
        self.assertEqual(self.store.event_source_counts(), {"mac": 1, "im": 1})

    def test_needs_decision_bypasses_the_value_budget(self) -> None:
        event = self.add(
            source="mac",
            kind="needs_decision",
            thread_key="mac:demo",
            subject="local-files",
            text="新增 installer.pkg，需要用户确认",
        )
        self.assertEqual(self.inbox.triage(event).action, "wake")
        self.assertEqual(self.store.get_event(event["id"])["status"], "queued")


class DigestTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(home=Path(self.tmp.name), digest_interval=0.0)
        self.db = Database.open(self.settings.db_path)
        self.store = Store(self.db)
        self.digest = DigestService(self.store, self.settings, Console(quiet=True))

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_events_from_multiple_threads_coalesce_by_subject(self) -> None:
        ids = []
        for thread, text in [
            ("mac:files:Desktop", "~/Desktop 新增 report.pdf"),
            ("mac:files:Downloads", "~/Downloads 新增 archive.zip"),
        ]:
            event_id, _ = self.store.enqueue_event(
                source="mac",
                kind="files_batch",
                thread_key=thread,
                subject="local-files",
                text=text,
            )
            self.store.mark_event_digested(event_id, 0.35, "base:files_batch")
            ids.append(event_id)

        self.assertEqual(self.digest.tick(), 1)
        messages = self.store.recent_messages(10)
        digests = [message for message in messages if message["msg_kind"] == "digest"]
        self.assertEqual(len(digests), 1)
        self.assertIn("2 条低价值事件", digests[0]["text"])
        self.assertIn("report.pdf", digests[0]["text"])
        self.assertIn("archive.zip", digests[0]["text"])
        self.assertEqual(digests[0]["priority"], 0)

        for event_id in ids:
            event = self.store.get_event(event_id)
            self.assertEqual(event["digest_id"], digests[0]["id"])
        self.assertEqual(self.store.outbox_stats()["digests"], 1)
        self.assertEqual(self.digest.tick(), 0)  # already coalesced


if __name__ == "__main__":
    unittest.main()
