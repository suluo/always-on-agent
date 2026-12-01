"""Notifications: a notification policy, a durable Outbox and channel adapters.

The agent decides whether a message is worth sending; the Outbox decides when and
how it is delivered. Separating them means a channel outage never loses a report,
and a quiet agent stays quiet without special-casing the transport.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Protocol

from .config import Settings
from .console import Console
from .store import Store
from .util import clip, now_iso, uj


class Channel(Protocol):
    def send(self, message: dict) -> None: ...


class ConsoleChannel:
    """Delivers to the terminal — the demo's "IM"."""

    def __init__(self, console: Console) -> None:
        self.console = console

    def send(self, message: dict) -> None:
        label = f"→ {message['channel']} · {message['msg_kind']} · {message['id']}"
        self.console.log("OUTBOX", label)
        self.console.raw(self._indent(message["text"]))
        if message["msg_kind"] == "approval_card":
            self.console.raw("            → 面板中批准/拒绝，或 CLI: alwayson approve <id> / alwayson deny <id>")

    @staticmethod
    def _indent(text: str) -> str:
        return "\n".join(f"            「 {line}" if line else "" for line in text.splitlines())


class MemoryChannel:
    """Keeps delivered messages in memory (tests, notebooks, custom UIs)."""

    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.failures: int = 0

    def send(self, message: dict) -> None:
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("simulated channel outage")
        self.messages.append(dict(message))

    def texts(self) -> list[str]:
        return [message["text"] for message in self.messages]


class JsonlChannel:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def send(self, message: dict) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(message, ensure_ascii=False) + "\n")


class CompositeChannel:
    def __init__(self, channels: list[Channel]) -> None:
        self.channels = channels

    def send(self, message: dict) -> None:
        errors = []
        for channel in self.channels:
            try:
                channel.send(message)
            except Exception as exc:  # one broken adapter must not lose the message
                errors.append(str(exc))
        if len(errors) == len(self.channels):
            raise RuntimeError("; ".join(errors))


class NotificationGate:
    """The "should the user hear about this?" decision, independent of transport."""

    def __init__(self, store: Store, settings: Settings) -> None:
        self.store = store
        self.settings = settings

    def publish(
        self,
        *,
        task: dict,
        session: dict,
        channel: str,
        text: str,
        confidence: float = 0.8,
        kind: str = "report",
    ) -> dict:
        text = (text or "").strip()
        if not text:
            return {"sent": False, "reason": "empty"}
        if task.get("mode") == "speculative" and confidence < 0.75:
            self.store.metric("notifications_suppressed", tags={"reason": "low_confidence"})
            return {"sent": False, "reason": f"低置信度主动结论（{confidence:.2f} < 0.75），保持沉默"}
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
        priority = {"escalation": 20, "question": 8, "report": 5}.get(kind, 5)
        message_id, created = self.store.enqueue_message(
            channel=channel or task.get("thread_key") or "console",
            text=text,
            thread_key=task.get("thread_key"),
            task_id=task.get("id"),
            session_id=session.get("id"),
            kind=kind,
            dedupe_key=f"task:{task.get('id')}:{digest}",
            priority=priority,
        )
        if not created:
            self.store.metric("notifications_suppressed", tags={"reason": "duplicate"})
            return {"sent": False, "reason": "重复消息，已抑制", "message_id": message_id}
        self.store.memory_set("sent", task.get("id", "unknown"), clip(text, 240))
        self.store.metric("notifications_queued", tags={"kind": kind})
        return {"sent": True, "message_id": message_id}

    def approval_card(self, approval: dict, task: dict | None, session: dict) -> str:
        args = uj(approval.get("args"), {}) or {}
        if approval["tool"] == "ask_user":
            detail = str(args.get("detail") or "").strip()
            text = (
                f"需要你的决定\n"
                f"{args.get('question') or approval['reason']}\n"
                + (f"{detail}\n" if detail else "")
                + f"审批单：{approval['id']}\n"
                "请在弹窗中选择「确认」或「取消」。"
            )
        else:
            text = (
                f"需要你确认一个高风险操作（{approval['risk']}）\n"
                f"审批单：{approval['id']}\n"
                f"动作：{approval['tool']}\n"
                f"原因：{approval['reason']}\n"
                f"参数：{clip(approval['args'], 400)}\n"
                f"Agent 已暂停本轮执行，等待你的决定。"
            )
        message_id, _ = self.store.enqueue_message(
            channel=(task or {}).get("thread_key") or session.get("thread_key") or "console",
            text=text,
            thread_key=(task or {}).get("thread_key"),
            task_id=(task or {}).get("id"),
            session_id=session["id"],
            kind="approval_card",
            dedupe_key=f"approval:{approval['id']}",
            priority=10,
        )
        return message_id


class Outbox:
    def __init__(self, store: Store, settings: Settings, console: Console, channel: Channel) -> None:
        self.store = store
        self.settings = settings
        self.console = console
        self.channel = channel

    def flush(self, limit: int = 10) -> int:
        due = self.store.due_message_ids(now_iso(), limit)
        if not due:
            return 0
        messages = self.store.claim_messages([row["id"] for row in due])
        delivered = 0
        for message in messages:
            try:
                self.channel.send(message)
            except Exception as exc:
                status = self.store.mark_message_failed(message["id"], str(exc))
                self.store.metric("outbox_failed", tags={"status": status})
                self.console.log("OUTBOX", f"投递失败 {message['id']} → 重试（{clip(str(exc), 80)}）")
                continue
            self.store.mark_message_sent(message["id"])
            self.store.metric("outbox_sent")
            delivered += 1
        return delivered
