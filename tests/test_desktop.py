"""Desktop watch tests: local event detection, desktop tool profile and popup approval."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from alwayson.config import Settings
from alwayson.console import Console
from alwayson.desktop import DesktopChannel, LocalEventWatcher
from alwayson.outbox import MemoryChannel
from alwayson.runtime import Runtime
from alwayson.tools import desktop_tool_specs


class FakeRuntime:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def submit_event(self, **kwargs):
        self.events.append(kwargs)
        return f"evt_{len(self.events)}", True


class LocalEventWatcherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.inbox = self.root / "inbox"
        self.inbox.mkdir()
        (self.inbox / "existing.txt").write_text("old", encoding="utf-8")
        self.console = Console(quiet=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_detects_new_files_groups_batch_and_ignores_noise(self) -> None:
        runtime = FakeRuntime()
        watcher = LocalEventWatcher(
            runtime, self.console, [self.inbox], interval=1, system_checks=False
        )
        watcher.prime()
        self.assertEqual(runtime.events, [])

        (self.inbox / "report.pdf").write_text("pdf", encoding="utf-8")
        (self.inbox / "installer.pkg").write_text("pkg", encoding="utf-8")
        (self.inbox / ".hidden").write_text("x", encoding="utf-8")
        (self.inbox / "partial.crdownload").write_text("x", encoding="utf-8")

        created = watcher.poll_once()
        self.assertEqual(created, 1)
        event = runtime.events[0]
        self.assertEqual(event["source"], "mac")
        self.assertEqual(event["kind"], "needs_decision")
        self.assertEqual(event["subject"], "local-files")
        self.assertIn("installer.pkg", event["text"])
        self.assertIn("report.pdf", event["text"])
        names = {entry["name"] for entry in event["payload"]["entries"]}
        self.assertEqual(names, {"report.pdf", "installer.pkg"})

        # The same entries are not announced twice.
        self.assertEqual(watcher.poll_once(), 0)

    def test_modified_existing_file_is_not_an_event(self) -> None:
        runtime = FakeRuntime()
        watcher = LocalEventWatcher(runtime, self.console, [self.inbox], system_checks=False)
        watcher.prime()
        (self.inbox / "existing.txt").write_text("changed content that is longer", encoding="utf-8")
        self.assertEqual(watcher.poll_once(), 0)


class DesktopToolProfileTest(unittest.TestCase):
    def test_desktop_tools_are_narrow(self) -> None:
        names = {spec["function"]["name"] for spec in desktop_tool_specs()}
        self.assertEqual(names, {"publish", "ask_user", "remember", "recall", "finish"})
        self.assertNotIn("run_shell", names)
        self.assertNotIn("apply_prod_config", names)


class DesktopRuntimeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = Settings(
            home=Path(self.tmp.name),
            speed=20.0,
            stale_seconds=2.0,
            watchdog_interval=0.1,
            stall_seconds=10.0,
            max_steps=8,
            inbox_debounce=0.0,
            digest_interval=3600.0,
        )
        self.console = Console(quiet=True)
        self.channel = MemoryChannel()
        self.runtime = Runtime(
            self.settings, console=self.console, channel=self.channel
        )
        self.event = dict(
            source="mac",
            kind="needs_decision",
            thread_key="mac:demo",
            subject="local-files",
            text="演示事件：新增 demo-installer.pkg（4.2 MB，可执行/安装包，需要确认）。",
        )

    def tearDown(self) -> None:
        self.runtime.stop()
        self.tmp.cleanup()

    def test_ask_user_creates_a_deferred_confirmation_and_finishes(self) -> None:
        rt = self.runtime
        rt.submit_event(**self.event)
        self.assertTrue(rt.wait_for(lambda: bool(rt.store.pending_approvals()), timeout=15))
        approval = rt.store.pending_approvals()[0]
        self.assertEqual(approval["tool"], "ask_user")
        rt.approve(approval["id"], note="确认")
        self.assertTrue(
            rt.wait_for(
                lambda: (rt.store.find_task_by_subject("local-files", active_only=False) or {}).get("status")
                in ("done", "silent"),
                timeout=15,
            )
        )
        approval = rt.store.get_approval(approval["id"])
        self.assertEqual(approval["status"], "approved")
        self.assertEqual(
            (rt.store.find_task_by_subject("local-files", active_only=False) or {}).get("status"),
            "done",
        )
        # The approval card is the only user-visible message; confirmation itself is the dialog.
        self.assertEqual(len(self.channel.messages), 1)

    def test_info_alert_is_branded_and_long_lived(self) -> None:
        rt = self.runtime
        seen: list[tuple[str, str, int]] = []
        channel = DesktopChannel(
            rt.store,
            self.console,
            popup_timeout=1800,
            dialog_fn=lambda question, title, timeout: "确认",
            alert_fn=lambda body, title, timeout: seen.append((body, title, timeout)) or True,
            notify_fn=lambda body, title: True,
        )
        channel.runtime = rt
        channel.send(
            {
                "id": "msg_test",
                "channel": "mac:system",
                "msg_kind": "report",
                "text": "磁盘剩余 8.5%。",
                "session_id": None,
                "task_id": None,
            }
        )
        self.assertEqual(len(seen), 1)
        body, title, timeout = seen[0]
        self.assertEqual(title, "Always-on Agent")
        self.assertIn("【ALWAYS-ON】", body)
        self.assertIn("不是系统弹窗", body)
        self.assertEqual(timeout, 1800)

    def test_digest_is_a_non_blocking_branded_notification(self) -> None:
        rt = self.runtime
        notifications: list[tuple[str, str]] = []
        alerts: list[tuple[str, str, int]] = []
        channel = DesktopChannel(
            rt.store,
            self.console,
            popup_timeout=1800,
            dialog_fn=lambda question, title, timeout: "确认",
            alert_fn=lambda body, title, timeout: alerts.append((body, title, timeout)) or True,
            notify_fn=lambda body, title: notifications.append((body, title)) or True,
        )
        channel.send(
            {
                "id": "msg_digest",
                "channel": "mac:files:Desktop",
                "msg_kind": "digest",
                "text": "【收件箱摘要】2 条低价值事件已合并。",
                "session_id": None,
                "task_id": None,
            }
        )
        self.assertEqual(alerts, [])
        self.assertEqual(len(notifications), 1)
        body, title = notifications[0]
        self.assertIn("ALWAYS-ON", body)
        self.assertIn("收件箱摘要", title)

    def test_desktop_channel_confirmation_dialog_approves_and_resumes(self) -> None:
        rt = self.runtime
        prompts: list[str] = []

        def fake_dialog(question: str, title: str, timeout: int) -> str:
            prompts.append(question)
            return "确认"

        channel = DesktopChannel(
            rt.store,
            self.console,
            popup_timeout=1,
            dialog_fn=fake_dialog,
            notify_fn=lambda body, title: True,
        )
        channel.runtime = rt
        rt.outbox.channel = channel

        rt.submit_event(**self.event)

        def task():
            return rt.store.find_task_by_subject("local-files", active_only=False)

        self.assertTrue(rt.wait_for(lambda: (task() or {}).get("status") in ("done", "silent"), timeout=20))
        approvals = rt.store.db.q("SELECT * FROM approvals")
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approvals[0]["status"], "approved")
        self.assertEqual((task() or {}).get("status"), "done")
        self.assertTrue(prompts)
        self.assertIn("安装包", prompts[0])
        self.assertIn("【ALWAYS-ON】", prompts[0])


if __name__ == "__main__":
    unittest.main()
