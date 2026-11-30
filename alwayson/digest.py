"""Outbox-side digest: coalesce low-value inbox events into one message.

These events were deliberately not allowed to wake a model. A periodic cheap
pass turns them into a single outbox message instead of N interruptions, which
is the second half of the ROI story (inbox filtering + outbox coalescing).
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

from .config import Settings
from .console import Console
from .store import Store
from .util import clip, iso, utcnow


class DigestService:
    def __init__(self, store: Store, settings: Settings, console: Console) -> None:
        self.store = store
        self.settings = settings
        self.console = console

    def tick(self) -> int:
        wait = max(0.0, float(self.settings.digest_interval))
        cutoff = iso(utcnow() - timedelta(seconds=wait))
        events = self.store.digested_events(cutoff, limit=200)
        if not events:
            return 0

        groups: dict[str, list[dict]] = {}
        for event in events:
            # Coalesce across threads when they belong to one subject: a burst of
            # Desktop + Downloads files becomes one digest, not one per folder.
            key = event.get("subject") or event.get("thread_key") or f"{event.get('source') or 'inbox'}:digest"
            groups.setdefault(key, []).append(event)

        sent = 0
        for _key, rows in groups.items():
            channel = rows[0].get("thread_key") or f"{rows[0].get('source') or 'inbox'}:digest"
            digest_id = "dgt_" + hashlib.sha1(
                "|".join(row["id"] for row in rows).encode()
            ).hexdigest()[:12]
            lines = [f"【收件箱摘要】{len(rows)} 条低价值事件已合并，未唤醒模型："]
            for row in rows[:8]:
                lines.append(
                    f"- {clip(row.get('text') or '', 140)}"
                    + (f"  [score={row['value_score']:.2f}]" if row.get("value_score") else "")
                )
            if len(rows) > 8:
                lines.append(f"- …另有 {len(rows) - 8} 条")
            lines.append("查看收件箱：/api/inbox")
            text = "\n".join(lines)
            message_id, created = self.store.enqueue_message(
                channel=channel,
                text=text,
                kind="digest",
                priority=0,
                dedupe_key=f"digest:{digest_id}",
            )
            self.store.mark_events_digested([row["id"] for row in rows], message_id)
            if created:
                self.store.metric("outbox_digests")
                self.console.log(
                    "DIGEST",
                    f"{len(rows)} 条事件 → 1 条摘要 {message_id} → {channel}（不唤醒模型）",
                )
                sent += 1
        return sent
