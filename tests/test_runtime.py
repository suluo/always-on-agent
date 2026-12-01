"""Tests for the always-on runtime.

Run with:  python -m unittest discover -s tests -v
No third-party packages are required.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from alwayson.config import Settings
from alwayson.console import Console
from alwayson.demo.world import DemoWorld
from alwayson.llm import MockLLM
from alwayson.outbox import MemoryChannel
from alwayson.prompts import batch_block
from alwayson.runtime import Runtime
from alwayson.util import now_iso


def make_settings(tmp: str, **overrides) -> Settings:
    values = dict(
        home=Path(tmp),
        speed=20.0,
        stale_seconds=2.0,
        watchdog_interval=0.1,
        stall_seconds=6.0,
        approval_ttl=120.0,
        token_budget=8000,
        max_steps=14,
        inbox_debounce=0.0,
        digest_interval=3600.0,
    )
    values.update(overrides)
    return Settings(**values)


class RuntimeTest(unittest.TestCase):
    healthy = False

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(self.tmp.name)
        self.world = DemoWorld(self.settings, healthy=self.healthy)
        self.console = Console(quiet=True)
        self.channel = MemoryChannel()
        self.runtime = Runtime(
            self.settings,
            console=self.console,
            channel=self.channel,
            metrics_provider=self.world.metrics,
            metrics_for=self.world.metrics_for,
        )

    def tearDown(self) -> None:
        self.runtime.stop()
        self.tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    def submit_alert(self):
        return self.runtime.submit_event(
            source="im",
            kind="message",
            thread_key="im:team-checkout",
            subject="checkout-api",
            text="监控告警：checkout-api p95 升到 1180ms，错误率 4.2%，有重复扣款。",
            payload={"sender": "Prometheus", "addressed_to_agent": True},
        )

    def wait(self, predicate, timeout: float = 20.0) -> bool:
        return self.runtime.wait_for(predicate, timeout)

    def task(self) -> dict | None:
        return self.runtime.store.find_task_by_subject("checkout-api", active_only=False)


class IncidentFlowTest(RuntimeTest):
    def test_approval_publish_and_silent_recheck(self) -> None:
        self.runtime.memory.seed_instruction("生产配置变更必须人工审批；复查恢复后保持沉默。")
        self.submit_alert()
        self.assertTrue(self.wait(lambda: bool(self.runtime.store.pending_approvals())), "approval should be requested")
        approval = self.runtime.store.pending_approvals()[0]
        self.assertEqual(approval["tool"], "apply_prod_config")
        self.assertEqual(approval["status"], "pending")

        self.runtime.approve(approval["id"], note="已确认影响面，批准")
        task = self.task()
        self.assertIsNotNone(task)

        done = self.wait(lambda: (self.task() or {}).get("status") in ("silent", "done"), timeout=25)
        self.assertTrue(done, f"task did not finish; status={(self.task() or {}).get('status')}")
        task = self.task()
        self.assertEqual(task["status"], "silent", "the follow-up should end silently")

        texts = self.channel.texts()
        self.assertEqual(len(texts), 2, texts)  # approval card + one report, no duplicate recheck message
        self.assertTrue(any("已定位" in text for text in texts))
        self.assertTrue(any("审批单" in text for text in texts))
        metrics = self.runtime.store.metric_totals()
        self.assertEqual(metrics.get("approvals_resolved"), 1.0)
        self.assertEqual(metrics.get("runs_silent"), 1.0)
        self.assertEqual(self.runtime.store.metric_totals().get("recoveries", 0), 0.0)
        # The follow-up timer fired and the task is final.
        self.assertFalse(self.runtime.store.pending_timers(task["id"]))

    def test_denied_approval_blocks_instead_of_looping(self) -> None:
        self.submit_alert()
        self.assertTrue(self.wait(lambda: bool(self.runtime.store.pending_approvals())))
        approval = self.runtime.store.pending_approvals()[0]
        self.runtime.approve(approval["id"], approved=False, note="影响面不清晰，暂不发布")

        self.assertTrue(
            self.wait(lambda: (self.task() or {}).get("status") == "blocked", timeout=20),
            f"status={(self.task() or {}).get('status')}",
        )
        approval = self.runtime.store.get_approval(approval["id"])
        self.assertEqual(approval["status"], "denied")
        self.assertTrue(any("拒绝" in text for text in self.channel.texts()))
        self.assertFalse(self.runtime.store.pending_approvals())

    def test_incident_without_manual_approval_recovers_from_crash(self) -> None:
        # Chaos is covered by the demo; here we assert the crash left a recoverable
        # state and the watchdog re-queued it rather than losing the work.
        self.runtime.stop()
        self.settings = make_settings(self.tmp.name, chaos="crash_after_patch")
        self.world = DemoWorld(self.settings, healthy=False)
        self.channel = MemoryChannel()
        self.runtime = Runtime(
            self.settings, console=self.console, channel=self.channel,
            metrics_provider=self.world.metrics, metrics_for=self.world.metrics_for,
        )
        self.submit_alert()
        self.assertTrue(self.wait(lambda: bool(self.runtime.store.pending_approvals()), timeout=25))
        interventions = self.runtime.store.interventions(10)
        self.assertTrue(any(item["kind"] == "stale_session" for item in interventions), interventions)
        self.assertGreaterEqual(self.runtime.store.metric_totals().get("simulated_crashes", 0), 1.0)
        approval = self.runtime.store.pending_approvals()[0]
        self.runtime.approve(approval["id"], note="恢复后批准")
        self.assertTrue(
            self.wait(lambda: (self.task() or {}).get("status") in ("silent", "done"), timeout=30)
        )


class InboxAndFilterTest(RuntimeTest):
    def test_inbox_deduplicates_external_id(self) -> None:
        first, created = self.runtime.submit_event(
            source="im", thread_key="im:x", text="hello", external_id="msg-1"
        )
        second, created_again = self.runtime.submit_event(
            source="im", thread_key="im:x", text="hello", external_id="msg-1"
        )
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first, second)
        self.assertEqual(self.runtime.store.count_events(), 1)

    def test_rule_filter_drops_noise_bots_and_bursts(self) -> None:
        rt = self.runtime
        rt.submit_event(source="im", thread_key="im:x", text="李四 joined the channel", payload={"sender": "李四"})
        rt.submit_event(source="im", thread_key="im:x", text="+1", payload={"sender": "王五"})
        rt.submit_event(source="im", thread_key="im:x", text="deploy finished", payload={"from_bot": True, "sender": "ci-bot"})
        rt.submit_event(source="im", thread_key="im:x", text="")
        rt.step()
        filtered = rt.store.db.q("SELECT * FROM events WHERE status='filtered'")
        reasons = [row["filter_reason"] for row in filtered]
        self.assertEqual(len(filtered), 4, reasons)
        self.assertTrue(any("社交" in reason for reason in reasons))
        self.assertTrue(any("机器人" in reason for reason in reasons))
        self.assertTrue(any("空消息" in reason for reason in reasons))

        # Same text twice in one thread: the later one is a burst duplicate.
        rt.submit_event(source="im", thread_key="im:y", text="这是一条普通消息")
        rt.submit_event(source="im", thread_key="im:y", text="这是一条普通消息")
        rt.settle(timeout=10, timers=False)
        duplicates = rt.store.db.q("SELECT * FROM events WHERE filter_reason LIKE '%重复%'")
        self.assertEqual(len(duplicates), 1)

    def test_webhook_normalisation(self) -> None:
        payload = {
            "text": "请看一下 checkout 的错误率",
            "thread": "team-checkout",
            "subject": "checkout-api",
            "id": "ext-1",
            "from_bot": False,
            "addressed_to_agent": True,
        }
        first = self.runtime.ingest_webhook("im", payload)
        second = self.runtime.ingest_webhook("im", payload)
        self.assertEqual(first["status"], "accepted")
        self.assertEqual(second["status"], "duplicate")
        self.assertTrue(first["event_id"] == second["event_id"])

    def test_legacy_event_is_not_re_filtered(self) -> None:
        # An event that a router has already claimed/requeued must not be dropped
        # because of a later duplicate in the same thread.
        event_id, _ = self.runtime.submit_event(
            source="im", thread_key="im:z", text="checkout p95 告警", subject="checkout-api"
        )
        self.runtime.store.claim_events([event_id])
        self.runtime.store.requeue_event(event_id)
        self.runtime.submit_event(source="im", thread_key="im:z", text="checkout p95 告警")
        self.runtime.step()
        status = self.runtime.store.get_event(event_id)["status"]
        self.assertNotEqual(status, "filtered")
        self.assertIn(status, ("queued", "claimed", "done", "ignored"))


class RestartRecoveryTest(RuntimeTest):
    def test_startup_recovery_requeues_inflight_work(self) -> None:
        rt = self.runtime
        task_id = rt.store.create_task(title="进行中", goal="g", thread_key="im:restart", subject="checkout-api")
        session_id = rt.store.create_session("worker", "im:restart", task_id)
        rt.store.update_task(task_id, owner_session=session_id)
        event_id, _ = rt.store.enqueue_event(
            source="im", kind="message", text="触发", thread_key="im:restart", subject="checkout-api"
        )
        rt.store.claim_events([event_id])
        run_id = rt.store.start_run(session_id, "worker", event_id)
        rt.store.set_session_status(session_id, "running")
        message_id, _ = rt.store.enqueue_message(channel="im:restart", text="未发完", kind="report")
        rt.store.claim_messages([message_id])

        counts = rt.store.recover_after_restart()
        self.assertEqual(counts["events"], 1)
        self.assertEqual(counts["runs"], 1)
        self.assertEqual(counts["sessions"], 1)
        self.assertEqual(counts["messages"], 1)
        self.assertEqual(rt.store.get_event(event_id)["status"], "queued")
        self.assertEqual(rt.store.get_run(run_id)["status"], "interrupted")
        self.assertEqual(rt.store.get_session(session_id)["status"], "idle")
        self.assertEqual(rt.store.get_message(message_id)["status"], "pending")


class ApprovalAndOutboxTest(RuntimeTest):
    def test_outbox_retries_after_channel_failure(self) -> None:
        rt = self.runtime
        self.channel.failures = 1
        message_id, created = rt.store.enqueue_message(
            channel="im:test", text="需要送达的消息", kind="report", dedupe_key="retry:1"
        )
        self.assertTrue(created)
        rt.outbox.flush()
        message = rt.store.get_message(message_id)
        self.assertEqual(message["status"], "pending")
        self.assertEqual(message["attempts"], 1)
        self.assertIn("outage", message["error"])

        rt.db.x("UPDATE outbox SET available_at=? WHERE id=?", (now_iso(), message_id))
        rt.outbox.flush()
        self.assertEqual(rt.store.get_message(message_id)["status"], "sent")

    def test_notification_policy_suppresses_low_confidence_and_duplicates(self) -> None:
        rt = self.runtime
        session = rt.store.get_session(rt.store.router_session()["id"])
        task = {
            "id": "task_test",
            "mode": "speculative",
            "thread_key": "im:test",
            "title": "proactive",
        }
        first = rt.gate.publish(
            task=task, session=session, channel="im:test", text="发现一个可疑回归", confidence=0.6
        )
        self.assertFalse(first["sent"])
        second = rt.gate.publish(
            task=task, session=session, channel="im:test", text="发现一个可疑回归", confidence=0.9
        )
        self.assertTrue(second["sent"])
        third = rt.gate.publish(
            task=task, session=session, channel="im:test", text="发现一个可疑回归", confidence=0.9
        )
        self.assertFalse(third["sent"])
        self.assertIn("重复", third["reason"])

    def test_outbox_prioritises_reports_questions_and_escalations(self) -> None:
        rt = self.runtime
        session = rt.store.get_session(rt.store.router_session()["id"])
        task = {"id": "task_prio", "mode": "normal", "thread_key": "im:prio"}
        for kind, expected in [("report", 5), ("question", 8), ("escalation", 20)]:
            result = rt.gate.publish(
                task=task,
                session=session,
                channel="im:prio",
                text=f"{kind} — priority check",
                confidence=0.9,
                kind=kind,
            )
            self.assertTrue(result["sent"])
            message = rt.store.get_message(result["message_id"])
            self.assertEqual(message["priority"], expected)

    def test_approval_cannot_be_resolved_twice(self) -> None:
        rt = self.runtime
        self.submit_alert()
        self.assertTrue(self.wait(lambda: bool(rt.store.pending_approvals())))
        approval_id = rt.store.pending_approvals()[0]["id"]
        rt.approve(approval_id, note="ok")
        with self.assertRaises(ValueError):
            rt.approve(approval_id, note="again")


class ContextAndMemoryTest(RuntimeTest):
    def test_compaction_keeps_log_and_replaces_context_prefix(self) -> None:
        rt = self.runtime
        session_id = rt.store.create_session("worker")
        for index in range(14):
            rt.store.append_log(session_id, "user", "message", {"text": f"第 {index} 条记录 " + "内容" * 60})
        session = rt.store.get_session(session_id)
        before = len(rt.store.log_slice(session_id))
        changed = rt.context.maybe_compact(session, system="system prompt", force=True)
        self.assertTrue(changed)
        session = rt.store.get_session(session_id)
        self.assertGreater(session["compacted_until"], 0)
        self.assertTrue(session["summary"])
        self.assertEqual(len(rt.store.log_slice(session_id)), before + 1)  # log is append-only
        messages = rt.context.build(session)
        self.assertIn("此前运行摘要", messages[0]["content"])

    def test_dangling_tool_call_is_repaired(self) -> None:
        rt = self.runtime
        session_id = rt.store.create_session("worker")
        rt.store.append_log(session_id, "assistant", "tool_call", rt.context.tool_call("call_x", "read_file", {"path": "a"}))
        repaired = rt.context.repair_dangling_tool_calls(session_id)
        self.assertEqual(repaired, 1)
        rows = rt.store.log_slice(session_id)
        self.assertEqual(rows[-1]["kind"], "tool_result")
        messages = rt.context.build(rt.store.get_session(session_id))
        self.assertEqual(messages[-1]["tool_call_id"], "call_x")

    def test_chain_of_recall_walks_task_thread_session_and_artifact(self) -> None:
        rt = self.runtime
        task_id = rt.store.create_task(title="调查", goal="g", thread_key="im:r", subject="checkout-api")
        session_id = rt.store.create_session("worker", "im:r", task_id)
        rt.store.bind_thread("im:r", session_id, task_id)
        rt.store.append_log(session_id, "user", "message", {"text": "上次查到哪里了"})
        artifact_id = rt.store.save_artifact(kind="log", title="metrics", body="x" * 100, task_id=task_id)
        trace = rt.recall.trace(f"task:{task_id}")
        self.assertIn(task_id, trace)
        self.assertIn("im:r", trace)
        self.assertIn(artifact_id, trace)


class WatchdogTest(RuntimeTest):
    def test_stale_run_is_interrupted_and_requeued(self) -> None:
        rt = self.runtime
        task_id = rt.store.create_task(title="卡住的任务", goal="g", thread_key="im:w", subject="checkout-api")
        session_id = rt.store.create_session("worker", "im:w", task_id)
        rt.store.update_task(task_id, owner_session=session_id)
        rt.store.upsert_thread("im:w", "im", "watchdog test", "checkout-api")
        event_id, _ = rt.store.enqueue_event(
            source="im", kind="message", text="触发任务", thread_key="im:w", subject="checkout-api"
        )
        rt.store.claim_events([event_id])
        run_id = rt.store.start_run(session_id, "worker", event_id)
        rt.store.set_session_status(session_id, "running")
        rt.store.update_session(session_id, last_heartbeat="2020-01-01T00:00:00.000+00:00")

        rt.watchdog.tick()

        self.assertEqual(rt.store.get_run(run_id)["status"], "interrupted")
        self.assertEqual(rt.store.get_session(session_id)["status"], "idle")
        self.assertEqual(rt.store.get_event(event_id)["status"], "queued")
        interventions = rt.store.interventions()
        self.assertTrue(any(item["kind"] == "stale_session" for item in interventions))
        self.assertGreaterEqual(rt.store.metric_totals().get("watchdog_interventions", 0), 1.0)

    def test_stalled_task_escalates_exactly_once(self) -> None:
        rt = self.runtime
        task_id = rt.store.create_task(title="无人推进", goal="g", thread_key="im:s", subject="ops")
        session_id = rt.store.create_session("worker", "im:s", task_id)
        rt.store.upsert_thread("im:s", "im", "stall", "ops")
        rt.store.start_run(session_id, "worker", None)
        rt.store.finish_run(rt.store.latest_run(session_id)["id"], "done", outcome="idle")
        rt.db.x("UPDATE tasks SET updated_at=? WHERE id=?", ("2020-01-01T00:00:00.000+00:00", task_id))
        rt.watchdog.tick()
        task = rt.store.get_task(task_id)
        self.assertEqual(task["status"], "blocked")
        self.assertEqual(rt.store.metric_totals().get("escalations", 0), 1.0)
        rt.watchdog.tick()
        self.assertEqual(rt.store.metric_totals().get("escalations", 0), 1.0)


class JsonParsingTest(unittest.TestCase):
    def test_skips_bracket_chatter_before_the_json_array(self) -> None:
        from alwayson.util import parse_json_loose

        parsed = parse_json_loose('[router decisions] [ {"event_id": "evt_1", "action": "act"} ]')
        self.assertEqual(parsed, [{"event_id": "evt_1", "action": "act"}])

    def test_plain_and_fenced_json_still_parse(self) -> None:
        from alwayson.util import parse_json_loose

        self.assertEqual(parse_json_loose('{"a": 1}'), {"a": 1})
        self.assertEqual(parse_json_loose('```json\n[{"a": 1}]\n```'), [{"a": 1}])


class MockBrainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(self.tmp.name)
        self.llm = MockLLM(self.settings)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_router_three_levels_of_judgement(self) -> None:
        cards = [
            {
                "event_id": "evt_1",
                "source": "im",
                "kind": "message",
                "thread": "im:a",
                "subject": "checkout-api",
                "text": "监控告警：checkout-api p95 暴增，错误率 4.2%",
            },
            {
                "event_id": "evt_2",
                "source": "im",
                "kind": "message",
                "thread": "im:b",
                "subject": "search-api",
                "text": "听说搜索页最近有点慢，可能是 CDN 吧，也不确定",
            },
            {
                "event_id": "evt_3",
                "source": "im",
                "kind": "message",
                "thread": "im:c",
                "subject": None,
                "text": "午饭吃什么？投票吧",
            },
        ]
        response = self.llm.chat(system="router", messages=[{"role": "user", "content": batch_block(cards)}], purpose="router")
        import json as _json

        decisions = {item["event_id"]: item for item in _json.loads(response.text)}
        self.assertEqual(decisions["evt_1"]["action"], "act")
        self.assertEqual(decisions["evt_2"]["action"], "speculate")
        self.assertEqual(decisions["evt_3"]["action"], "ignore")

    def test_related_task_becomes_attach(self) -> None:
        cards = [
            {
                "event_id": "evt_9",
                "source": "ci",
                "kind": "ci_failed",
                "thread": "ci:checkout-api",
                "subject": "checkout-api",
                "text": "CI 失败",
                "related_task": {"id": "task_1", "title": "排查", "status": "active", "thread": "im:a"},
            }
        ]
        response = self.llm.chat(system="router", messages=[{"role": "user", "content": batch_block(cards)}], purpose="router")
        import json as _json

        decision = _json.loads(response.text)[0]
        self.assertEqual(decision["action"], "attach")
        self.assertEqual(decision["task_id"], "task_1")


if __name__ == "__main__":
    unittest.main()
