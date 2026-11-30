"""Metrics and a human-readable run summary."""

from __future__ import annotations

from statistics import median

from .store import Store
from .util import seconds_between


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    import math

    rank = max(0, min(len(ordered) - 1, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[rank]


def collect(store: Store) -> dict:
    metrics = store.metric_totals()
    tasks = store.all_tasks(limit=200)
    finished = [t for t in tasks if t.get("finished_at")]
    durations = [seconds_between(t["created_at"], t["finished_at"]) for t in finished]
    runs = store.db.q(
        "SELECT COUNT(*) AS n, COALESCE(SUM(steps),0) AS steps, "
        "COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout FROM runs"
    )[0]
    tool_calls = store.db.q(
        "SELECT json_extract(tags, '$.name') AS tool, SUM(value) AS n FROM metrics "
        "WHERE name='tool_calls' GROUP BY tool ORDER BY n DESC"
    )
    return {
        "metrics": metrics,
        "tasks_total": len(tasks),
        "tasks_finished": len(finished),
        "task_p50": _percentile(durations, 50),
        "task_p95": _percentile(durations, 95),
        "runs": int(runs["n"]),
        "steps": int(runs["steps"]),
        "tokens": int(runs["tin"]) + int(runs["tout"]),
        "messages_sent": int(metrics.get("outbox_sent", 0)),
        "notifications_queued": int(metrics.get("notifications_queued", 0)),
        "notifications_suppressed": int(metrics.get("notifications_suppressed", 0)),
        "silent_runs": int(metrics.get("runs_silent", 0)),
        "filtered_rule": int(metrics.get("events_filtered", 0)),
        "filtered_semantic": int(metrics.get("filtered_semantic", 0)),
        "deduplicated": int(metrics.get("events_duplicate", 0)),
        "events_ingested": store.count_events(),
        "router_batches": int(metrics.get("router_batches", 0)),
        "router_batch_size": int(metrics.get("router_batch_size", 0)),
        "router_passthrough": int(metrics.get("router_passthrough", 0)),
        "approvals_requested": int(metrics.get("approvals_requested", 0)),
        "approvals_resolved": int(metrics.get("approvals_resolved", 0)),
        "interventions": int(metrics.get("watchdog_interventions", 0)),
        "recoveries": int(metrics.get("recoveries", 0)),
        "compactions": int(metrics.get("context_compactions", 0)),
        "spills": int(metrics.get("context_spills", 0)),
        "jobs_started": int(metrics.get("jobs_started", 0)),
        "jobs_finished": int(metrics.get("jobs_finished", 0)),
        "speculative": len([t for t in tasks if t["mode"] == "speculative"]),
        "tool_calls": [(row["tool"], int(row["n"])) for row in tool_calls if row["tool"]],
        "median_task": median(durations) if durations else 0.0,
    }


def lines(store: Store) -> list[str]:
    data = collect(store)
    tool_text = " · ".join(f"{name}×{n}" for name, n in data["tool_calls"][:4]) or "—"
    return [
        f"任务 {data['tasks_finished']}/{data['tasks_total']} 完成 · p50 {data['task_p50']:.1f}s · "
        f"p95 {data['task_p95']:.1f}s · 主动巡查 {data['speculative']}",
        f"运行 {data['runs']} 次 · 步数 {data['steps']} · tokens≈{data['tokens']} · 工具 {tool_text}",
        f"事件总数 {data['events_ingested']} · 规则层拦截 {data['filtered_rule']} · 语义层忽略 "
        f"{data['filtered_semantic']} · 去重 {data['deduplicated']}",
        f"路由 {data['router_batches']} 批（共 {data['router_batch_size']} 事件）· 线程直通 "
        f"{data['router_passthrough']} · 审批 {data['approvals_resolved']}/{data['approvals_requested']}",
        f"注意力：发出消息 {data['messages_sent']} · 抑制 {data['notifications_suppressed']} · "
        f"主动沉默 {data['silent_runs']} · 升级 {data['metrics'].get('escalations', 0):.0f}",
        f"可靠性：看门狗介入 {data['interventions']} · 恢复 {data['recoveries']} · "
        f"上下文压缩 {data['compactions']} · 溢出 {data['spills']} · 后台任务 {data['jobs_finished']}",
    ]
