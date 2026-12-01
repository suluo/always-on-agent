"""Level 1 of DeepSeek's two-level trigger filter: cheap program rules.

Most events should never reach a model. These rules are deterministic, logged
with a reason, and run before batching/dispatch. Level 2 (semantic judgement)
lives in the Router prompt and produces ``ignore`` decisions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .store import Store
from .util import uj

SOCIAL = re.compile(
    r"(\bjoined\b|\bleft the channel\b|已加入|退出了|搬到|午饭|团建|红包|投票|接龙|"
    r"^\s*(\+1|👍|ok|好的|收到|已阅|lgtm|thanks|谢谢)\s*[!！。.]?\s*$)",
    re.IGNORECASE,
)
MENTION_ONLY = re.compile(r"^\s*[@＠][\w.-]+\s*$")


@dataclass
class FilterVerdict:
    allowed: bool
    stage: str = "rule"
    reason: str = ""

    def as_dict(self) -> dict:
        return {"allowed": self.allowed, "stage": self.stage, "reason": self.reason}


class RulesFilter:
    def __init__(self, store: Store, bot_allowlist: tuple[str, ...] = ()) -> None:
        self.store = store
        self.bot_allowlist = tuple(bot_allowlist)

    def check(self, event: dict) -> FilterVerdict:
        payload = uj(event.get("payload"), {}) or {}
        text = (event.get("text") or "").strip()

        if not text:
            return FilterVerdict(False, reason="空消息")
        if len(text) > 20_000:
            return FilterVerdict(False, reason="消息过大")
        if payload.get("allowed") is False:
            return FilterVerdict(False, reason="发送者不在授权名单")
        sender = str(payload.get("sender") or "")
        if payload.get("from_bot") and sender not in self.bot_allowlist:
            return FilterVerdict(False, reason=f"机器人噪音（{sender or 'bot'} 未在允许名单）")
        if payload.get("noise"):
            return FilterVerdict(False, reason="来源标记为噪音")
        if SOCIAL.search(text) or MENTION_ONLY.match(text):
            return FilterVerdict(False, reason="社交/流程噪音")
        if self.store.recent_duplicate_text(
            event.get("thread_key"),
            text,
            60,
            exclude_id=event["id"],
            before=event.get("created_at"),
            before_id=event["id"],
        ):
            return FilterVerdict(False, reason="60 秒内同一渠道的重复内容（突发去重）")
        return FilterVerdict(True, reason="通过规则层")
