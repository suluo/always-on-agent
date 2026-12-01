"""Read-only reconstruction of an event's path through the runtime.

The replay is deliberately observational: it reads the event, task, run,
approval and outbox records and produces an ordered list of module steps. It
never re-executes a model call or an external action.
"""

from __future__ import annotations

from .store import Store
from .util import clip, parse_iso

MODULE_LABELS = {
    "sources": "事件来源",
    "inbox": "Inbox / 价值过滤",
    "router": "Router",
    "worker": "Worker",
    "outbox": "Outbox",
    "human": "Human",
}


def _event_step(store: Store, event: dict, module: str, label: str, detail: str, at: str | None) -> dict:
    return {
        "module": module,
        "label": label,
        "detail": clip(detail, 300),
        "at": at or event.get("created_at"),
    }


def build_replay(store: Store, event_id: str) -> dict | None:
    event = store.get_event(event_id)
    if not event:
        return None

    steps: list[dict] = []
    steps.append(
        _event_step(
            store,
            event,
            "sources",
            "事件到达",
            f"{event.get('source') or '-'} · {event.get('kind') or '-'} · {clip(event.get('text') or '', 160)}",
            event.get("created_at"),
        )
    )
    steps.append(
        _event_step(
            store,
            event,
            "inbox",
            "写入 Inbox",
            f"status={event.get('status')} · priority={event.get('priority', 0)}",
            event.get("created_at"),
        )
    )

    status = event.get("status")
    if event.get("triaged_at"):
        if event.get("filter_stage") or status in ("filtered", "ignored"):
            label = "规则 / 价值过滤"
            detail = (
                f"stage={event.get('filter_stage') or '-'} · {event.get('filter_reason') or 'manual'}"
                f" · score={float(event.get('value_score') or 0):.2f}"
            )
        elif status == "digested":
            label = "进入摘要队列"
            detail = f"score={float(event.get('value_score') or 0):.2f} · {event.get('value_reason') or ''}"
        else:
            label = "价值评分通过"
            detail = f"score={float(event.get('value_score') or 0):.2f} · {event.get('value_reason') or ''}"
        steps.append(_event_step(store, event, "inbox", label, detail, event.get("triaged_at")))

    # A digest is produced without any model call.
    if event.get("digest_id"):
        message = store.get_message(event["digest_id"])
        if message:
            steps.append(
                _event_step(
                    store,
                    event,
                    "outbox",
                    "摘要合并",
                    f"{message.get('msg_kind') or 'digest'} → {message.get('channel') or '-'} · {clip(message.get('text') or '', 160)}",
                    message.get("created_at"),
                )
            )

    task = store.get_task(event.get("task_id") or "") if event.get("task_id") else None
    session = store.get_session(event.get("session_id") or "") if event.get("session_id") else None
    if task is None and session and session.get("task_id"):
        task = store.get_task(session["task_id"])
    if session is None and task:
        session = store.session_for_task(task["id"])

    if task:
        steps.append(
            _event_step(
                store,
                event,
                "router",
                "创建 Task / Session",
                f"{task.get('profile_id') or 'general'} · {task.get('mode') or 'normal'} · {task.get('title') or ''}",
                task.get("created_at"),
            )
        )

    session_id = (session or {}).get("id") or event.get("session_id")
    if session_id:
        runs = store.db.q(
            """SELECT * FROM runs WHERE session_id=? OR trigger_event_id=?
               ORDER BY started_at""",
            (session_id, event["id"]),
        )
        for run in runs:
            if run.get("role") == "router":
                module, label = "router", "Router 批处理"
            else:
                module, label = "worker", "Worker ReAct"
            detail = (
                f"{run.get('status')} · steps={int(run.get('steps') or 0)}"
                f" · tokens={int(run.get('tokens_in') or 0) + int(run.get('tokens_out') or 0)}"
            )
            if run.get("outcome"):
                detail += f" · {run['outcome']}"
            steps.append(_event_step(store, event, module, label, detail, run.get("started_at")))
            if run.get("ended_at"):
                steps.append(
                    _event_step(
                        store,
                        event,
                        module,
                        f"{label} 结束",
                        f"status={run.get('status')} · {run.get('outcome') or run.get('error') or ''}",
                        run["ended_at"],
                    )
                )

    if task:
        approvals = store.db.q(
            "SELECT * FROM approvals WHERE task_id=? OR session_id=? ORDER BY created_at",
            (task["id"], session_id or ""),
        )
        for approval in approvals:
            steps.append(
                _event_step(
                    store,
                    event,
                    "human",
                    "等待人工确认" if approval.get("status") == "pending" else "人工审批",
                    f"{approval.get('tool')} · {approval.get('risk')} · {approval.get('status')} · {clip(approval.get('reason') or '', 140)}",
                    approval.get("created_at"),
                )
            )
            if approval.get("resolved_at"):
                steps.append(
                    _event_step(
                        store,
                        event,
                        "human",
                        "审批结果",
                        f"{approval.get('status')} · {clip(approval.get('resolution') or '', 120)}",
                        approval["resolved_at"],
                    )
                )

        messages = store.db.q(
            "SELECT * FROM outbox WHERE task_id=? OR session_id=? ORDER BY created_at",
            (task["id"], session_id or ""),
        )
        for message in messages:
            steps.append(
                _event_step(
                    store,
                    event,
                    "outbox",
                    "生成 Outbox 消息",
                    f"{message.get('msg_kind')} · {message.get('channel')} · {clip(message.get('text') or '', 150)}",
                    message.get("created_at"),
                )
            )
            if message.get("sent_at"):
                steps.append(
                    _event_step(
                        store,
                        event,
                        "outbox",
                        "投递完成",
                        f"{message.get('channel')} · {message.get('status')}",
                        message["sent_at"],
                    )
                )

    if not steps:
        steps.append(
            _event_step(store, event, "inbox", "事件已记录", f"status={status}", event.get("created_at"))
        )

    # sequence numbers are stable for equal timestamps; build them explicitly
    indexed = list(enumerate(steps))
    indexed.sort(key=lambda pair: (_sort_stamp(pair[1]), pair[0]))
    ordered = [step for _, step in indexed][:60]
    return {
        "event": {
            "id": event["id"],
            "source": event.get("source"),
            "kind": event.get("kind"),
            "text": event.get("text"),
            "status": event.get("status"),
            "created_at": event.get("created_at"),
        },
        "steps": ordered,
    }


def _sort_stamp(step: dict) -> float:
    try:
        return parse_iso(step["at"]).timestamp() if step.get("at") else 0.0
    except Exception:
        return 0.0


def recent_events(store: Store, limit: int = 30) -> list[dict]:
    return [
        {
            "id": event["id"],
            "source": event.get("source"),
            "kind": event.get("kind"),
            "text": event.get("text"),
            "status": event.get("status"),
            "created_at": event.get("created_at"),
        }
        for event in store.list_events(limit=limit)
    ]
