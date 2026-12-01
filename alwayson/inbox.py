"""Inbox value filter and event management.

Every inbound event passes through three gates before it may spend model tokens:

1. hard rules (``filters.py``): empty/bot/social/duplicate/unauthorized;
2. **value scoring** here: a cheap deterministic score decides
   ``drop`` (noise), ``digest`` (worth a line in a periodic summary) or
   ``wake`` (worth a Router/Worker run);
3. Router semantic judgement, for the events that survive.

This is the ROI layer: the expensive part is the model Run, so the inbox only
spends it on events that need a decision, a fix, or a reply.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Settings
from .console import Console
from .store import Store
from .util import clip, uj

SYSTEM_SOURCES = {"approval", "timer", "job", "watchdog"}
ALWAYS_WAKE_KINDS = {"needs_decision"}

OPS_SIGNAL = re.compile(
    r"(告警|错误率|失败|超时|宕机|不可用|重复扣款|p95|p99|error|failed|failure|"
    r"timeout|\bdown\b|retry|bug|问题|异常|很慢|变慢|卡住|崩溃)",
    re.IGNORECASE,
)
DIRECT_REQUEST = re.compile(
    r"(请|麻烦|帮我|帮忙|修复|改成|补充|提交|处理一下|跑一遍|回归|确认|审批|"
    r"please|could you|fix|add)",
    re.IGNORECASE,
)
VAGUE = re.compile(r"(听说|好像|可能|不确定|感觉|有人说|吐槽|随便|不知道)", re.IGNORECASE)
SOCIAL = re.compile(
    r"(joined|已阅|辛苦了|收到|谢谢|午饭|团建|投票|表情|"
    r"lgtm|\+1|^\s*(ok|好的|thanks)\s*$)",
    re.IGNORECASE,
)


@dataclass
class Triage:
    action: str  # wake | digest | drop
    score: float
    reason: str


class Inbox:
    def __init__(self, store: Store, settings: Settings, console: Console) -> None:
        self.store = store
        self.settings = settings
        self.console = console

    # ------------------------------------------------------------------ scoring
    def score(self, event: dict) -> Triage:
        kind = (event.get("kind") or "message").lower()
        source = (event.get("source") or "").lower()
        text = event.get("text") or ""
        payload = uj(event.get("payload"), {}) or {}

        if source in SYSTEM_SOURCES or kind in ALWAYS_WAKE_KINDS:
            return Triage("wake", 1.0, f"system:{source}/{kind}")
        if kind == "needs_decision":
            return Triage("wake", 1.0, "needs human decision")

        if kind == "system_alert":
            score = 0.9
        elif kind in ("alert", "ci_failed"):
            score = 0.85
        elif kind in ("comment", "review", "pr_comment"):
            score = 0.6
        elif kind in ("file_new", "files_batch"):
            score = 0.35
        elif kind == "status":
            score = 0.3
        else:
            score = 0.35

        reasons = [f"base:{kind}"]
        if payload.get("addressed_to_agent") or payload.get("mention"):
            score += 0.3
            reasons.append("+addressed")
        if DIRECT_REQUEST.search(text):
            score += 0.15
            reasons.append("+direct")
        if OPS_SIGNAL.search(text):
            score += 0.15
            reasons.append("+ops")
        if VAGUE.search(text):
            score -= 0.25
            reasons.append("-vague")
        if SOCIAL.search(text):
            score -= 0.35
            reasons.append("-social")
        if event.get("subject"):
            try:
                if self.store.find_task_by_subject(event["subject"]):
                    score += 0.1
                    reasons.append("+active-subject")
            except Exception:  # noqa: BLE001, S110 - continuity is a best-effort hint
                pass
        score = max(0.0, min(1.0, round(score, 3)))

        if score < self.settings.inbox_drop:
            action = "drop"
        elif score < self.settings.inbox_wake:
            action = "digest"
        else:
            action = "wake"
        return Triage(action, score, "; ".join(reasons))

    # ------------------------------------------------------------------ triage
    def triage(self, event: dict) -> Triage:
        if int(event.get("attempts") or 0) > 0 or event.get("triaged_at"):
            # Already admitted/handed off; never re-charge the value budget.
            return Triage("wake", float(event.get("value_score") or 1.0), "already triaged")

        result = self.score(event)
        label = clip(event.get("text"), 70)
        if result.action == "drop":
            self.store.set_event_value(event["id"], result.score, result.reason)
            self.store.filter_event(event["id"], "value", result.reason)
            self.store.metric("events_value_dropped")
            self.console.log(
                "INBOX",
                f"价值过滤丢弃 {event['id']}「{label}」score={result.score:.2f}（{result.reason}）",
            )
        elif result.action == "digest":
            self.store.mark_event_digested(event["id"], result.score, result.reason)
            self.store.metric("events_digested")
            self.console.log(
                "INBOX",
                f"进入摘要队列 {event['id']}「{label}」score={result.score:.2f}（不唤醒模型）",
            )
        else:
            self.store.set_event_value(event["id"], result.score, result.reason)
            self.store.metric("events_woken")
            self.console.log(
                "INBOX",
                f"价值过滤通过 {event['id']}「{label}」score={result.score:.2f}",
            )
        return result
