"""End-to-end demo scenarios.

Each scenario runs the real runtime (SQLite, Router, Workers, filters, timers,
approvals, Outbox, Watchdog) against a simulated production environment. Only two
things are simulated: the model (unless AOA_LLM is set) and the humans.

Run ``python -m alwayson demo incident``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..config import Settings
from ..console import Console
from ..metrics import lines as summary_lines
from ..runtime import Runtime
from ..util import clip
from .world import DemoWorld

INCIDENT_INSTRUCTION = (
    "生产配置变更必须经过人工审批。"
    "故障修复后安排一次复查（演示环境：follow-up 延迟用 5-10 秒，便于观察完整闭环）；"
    "复查确认恢复正常就保持沉默，不要重复通知。"
    "只有出现新异常、需要人做决定、或任务无法完成时才发消息。"
)
AMBIENT_INSTRUCTION = (
    "允许对 checkout 服务的公开讨论做主动巡查，但主动巡查只做调查、验证和建议，"
    "不得修改生产配置，也不得为了刷存在感而发言。"
    "主动巡查给出结论后必须调用 finish(outcome='proposed' 或 'silent') 结束，"
    "不要安排 follow-up，也不要留下悬而未决的活跃任务。"
)
DIGEST_INSTRUCTION = "每 15 秒生成一次 checkout 巡检摘要，只报告异常或值得注意的变化。"

ALERT_TEXT = (
    "监控告警：checkout-api p95 从 180ms 升到 1180ms，错误率 4.2%，"
    "已有 3 位用户反馈重复扣款，请尽快排查。"
)
CI_TEXT = "CI #412 失败：tests/check.py 报 RETRY_TIMEOUT_MS=800ms < 2500ms。"
NOISES = [
    ("李四 joined the channel", {"sender": "李四"}),
    ("+1", {"sender": "王五"}),
    (ALERT_TEXT, {"sender": "prometheus-bot", "from_bot": True}),
    ("已阅，辛苦了", {"sender": "赵六"}),
]


@dataclass
class Report:
    name: str
    ok: bool
    home: Path
    detail: list[str]


def _settings(name: str, speed: float, *, chaos: str = "") -> Settings:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    home = Path.cwd() / ".alwayson" / "demos" / f"{name}-{stamp}"
    settings = Settings(
        home=home,
        speed=max(0.5, float(speed)),
        chaos=chaos,
        stale_seconds=2.0,
        watchdog_interval=0.2,
        stall_seconds=25.0,
        approval_ttl=600.0,
    )
    if settings.llm != "mock":
        # Real model calls take seconds; do not let the Watchdog kill a healthy Run.
        if not chaos:
            settings.stale_seconds = 480.0
        settings.watchdog_interval = 1.0
        settings.stall_seconds = 600.0
        settings.max_steps = max(settings.max_steps, 20)
    return settings


def _seed_instruction(
    settings: Settings, instruction: str, world: DemoWorld, console: Console
) -> Runtime:
    runtime = Runtime(settings, console=console, metrics_provider=world.metrics, metrics_for=world.metrics_for)
    runtime.memory.seed_instruction(instruction)
    return runtime


def _task(store, subject: str) -> dict | None:
    return store.find_task_by_subject(subject, active_only=False)


def _banner(console: Console, name: str, settings: Settings, world: DemoWorld, extra: list[str]) -> None:
    console.banner(
        f"Always-on Agent · {name}",
        [
            f"模式: {settings.llm} · 时间压缩 x{settings.speed:g} · 状态目录: {settings.home}",
            "架构: Event Inbox + Timers + Router/Worker + Approvals + Outbox + Watchdog",
            *extra,
            *world.describe(),
        ],
    )


def _approve_once(runtime: Runtime, console: Console, *, note: str) -> dict | None:
    timeout = 240 if runtime.settings.llm != "mock" else 40
    seen = runtime.wait_for(lambda: bool(runtime.store.pending_approvals()), timeout=timeout)
    if not seen:
        console.log("APPROVAL", "没有等到审批请求（演示超时）")
        return None
    approval = runtime.store.pending_approvals()[0]
    console.log(
        "HUMAN",
        f"模拟开发者收到审批卡 {approval['id']}，阅读影响面…",
        detail=f"动作：{approval['tool']} · 理由：{clip(approval['reason'], 120)}",
    )
    time.sleep(runtime.settings.scaled(1.2))
    console.log("HUMAN", f"批准 {approval['id']}：{note}")
    return runtime.approve(approval["id"], approved=True, by="模拟开发者 · 小陈", note=note)


def _finish(console: Console, summary: list[str], ok: bool) -> None:
    console.raw("")
    console.banner("运行摘要", summary)
    console.raw(f"  {'✅ 场景完成' if ok else '⚠️ 场景超时或失败'} · 状态目录可继续用 sqlite3 检查")
    console.raw("")


def run_incident(speed: float = 4.0, console: Console | None = None) -> Report:
    console = console or Console()
    settings = _settings("incident", speed)
    world = DemoWorld(settings, healthy=False)
    runtime = _seed_instruction(settings, INCIDENT_INSTRUCTION, world, console)
    _banner(
        console,
        "生产事故：从告警到修复、审批、复查",
        settings,
        world,
        [
            "看点：突发告警批处理 · 规则层拦截噪音 · 生产配置人工审批 · 定时复查后保持沉默",
        ],
    )
    runtime.start()
    ok = False
    try:
        runtime.submit_event(
            source="im",
            kind="message",
            thread_key="im:team-checkout",
            subject="checkout-api",
            text=ALERT_TEXT,
            payload={"sender": "Prometheus", "addressed_to_agent": True, "thread_title": "团队群 · checkout"},
        )
        time.sleep(settings.scaled(0.5))
        runtime.submit_event(
            source="ci",
            kind="ci_failed",
            thread_key="ci:checkout-api",
            subject="checkout-api",
            text=CI_TEXT,
            payload={"sender": "ci-bot", "thread_title": "checkout-api CI"},
        )
        for text, payload in NOISES:
            runtime.submit_event(
                source="im",
                kind="message",
                thread_key="im:team-checkout",
                subject=None,
                text=text,
                payload=payload,
            )
        time.sleep(settings.scaled(0.3))

        approval_note = "已确认变更范围仅限 retry 超时，批准发布"
        _approve_once(runtime, console, note=approval_note)

        # A later CI event on the now-subscribed thread: must bypass the Router.
        runtime.submit_event(
            source="ci",
            kind="status",
            thread_key="ci:checkout-api",
            subject="checkout-api",
            text="CI #413：重跑通过，但日志仍记录 retry_timeout_ms=800，确认生产配置是否已更新。",
            payload={"sender": "ci-bot"},
        )
        time.sleep(settings.scaled(0.4))
        runtime.submit_event(
            source="ci",
            kind="status",
            thread_key="ci:checkout-api",
            subject="checkout-api",
            text="CI #414：流水线稳定，等待复查结果。",
            payload={"sender": "ci-bot"},
        )

        def settled() -> bool:
            task = _task(runtime.store, "checkout-api")
            return bool(task and task["status"] in ("done", "silent", "failed"))

        ok = runtime.wait_for(settled, timeout=300 if settings.llm != "mock" else 60)
        runtime.settle(timeout=15)
        task = _task(runtime.store, "checkout-api")
        if task:
            console.log(
                "NOTE",
                f"最终任务状态 {task['status']} · 结果：{clip(task.get('result') or '-', 140)}",
            )
    finally:
        summary = summary_lines(runtime.store)
        runtime.stop()
    _finish(console, summary, ok)
    return Report("incident", ok, settings.home, summary)


def run_ambient(speed: float = 4.0, console: Console | None = None) -> Report:
    console = console or Console()
    settings = _settings("ambient", speed)
    world = DemoWorld(settings, healthy=False)
    runtime = _seed_instruction(settings, AMBIENT_INSTRUCTION, world, console)
    _banner(
        console,
        "主动巡查：没人 @ 也要判断该不该出手",
        settings,
        world,
        [
            "看点：speculative execution · 只调查不落地 · 一条有价值就汇报，没结论就保持沉默",
        ],
    )
    runtime.start()
    ok = False
    try:
        runtime.submit_event(
            source="im",
            kind="message",
            thread_key="im:public",
            subject="checkout-api",
            text="有人在群里说 checkout 下单一直转圈，是不是 retry 又出问题了？",
            payload={"sender": "小王", "thread_title": "公共频道"},
        )
        time.sleep(settings.scaled(0.6))
        runtime.submit_event(
            source="im",
            kind="message",
            thread_key="im:random",
            subject="search-api",
            text="听说搜索页最近有点慢，可能是 CDN 吧，也不确定。",
            payload={"sender": "产品-阿杜", "thread_title": "闲聊频道"},
        )

        def done() -> bool:
            first = _task(runtime.store, "checkout-api")
            second = _task(runtime.store, "search-api")
            first_ok = bool(first and first["status"] in ("proposed", "done", "silent", "failed"))
            # The Router may either open a quiet speculative task or ignore the
            # vague gossip outright; both are correct attention-saving outcomes.
            second_ok = second is None or second["status"] in ("silent", "done", "failed")
            return first_ok and second_ok

        ok = runtime.wait_for(done, timeout=240 if settings.llm != "mock" else 45)
        runtime.settle(timeout=15)
        first = _task(runtime.store, "checkout-api")
        second = _task(runtime.store, "search-api")
        if first:
            console.log("NOTE", f"checkout-api: {first['status']} · {clip(first.get('result') or '-', 140)}")
        if second:
            console.log("NOTE", f"search-api: {second['status']} · {clip(second.get('result') or '-', 140)}")
        else:
            console.log("NOTE", "search-api: 未创建任务（Inbox 价值过滤或 Router 语义层忽略了模糊传闻），同样保持沉默")
    finally:
        summary = summary_lines(runtime.store)
        runtime.stop()
    _finish(console, summary, ok)
    return Report("ambient", ok, settings.home, summary)


def run_burst(speed: float = 4.0, console: Console | None = None) -> Report:
    """A burst of simultaneous events: rules -> value filter -> digest -> runs -> outbox."""
    console = console or Console()
    settings = _settings("burst", speed)
    settings.digest_interval = max(0.3, settings.scaled(2.0))
    settings.inbox_debounce = max(0.05, settings.scaled(1.5))
    world = DemoWorld(settings, healthy=True)
    runtime = _seed_instruction(
        settings, "本机看护：低价值事件只做摘要，不要为每条噪音唤醒模型。", world, console
    )
    _banner(
        console,
        "事件洪峰：先过滤，再决定是否唤醒模型",
        settings,
        world,
        [
            "看点：规则过滤 → 价值评分 → 摘要队列 → 少量 Run → 发件箱（摘要/提醒）",
        ],
    )
    runtime.start()
    ok = False
    try:
        events = [
            dict(
                source="im", kind="message", thread_key="im:team-checkout", subject="checkout-api",
                text="帮我跑一遍 checkout 的完整回归（后台跑），跑完总结失败项。",
                payload={"sender": "开发者-小林", "addressed_to_agent": True},
            ),
            dict(
                source="mac", kind="files_batch", thread_key="mac:files:Desktop", subject="local-files",
                text="本机文件监控：~/Desktop 新增 report.pdf（1.2 MB）、notes.txt（3 KB）。",
                payload={"entries": [{"name": "report.pdf", "size": 1_200_000}]},
            ),
            dict(
                source="mac", kind="files_batch", thread_key="mac:files:Downloads", subject="local-files",
                text="本机文件监控：~/Downloads 新增 archive.zip（48 MB）。",
                payload={"entries": [{"name": "archive.zip", "size": 48_000_000}]},
            ),
            dict(
                source="im", kind="message", thread_key="im:random", subject="search-api",
                text="听说搜索页最近有点慢，可能是 CDN 吧，也不确定。",
                payload={"sender": "产品-阿杜"},
            ),
            dict(
                source="mac", kind="system_alert", thread_key="mac:system", subject="local-system",
                text="本机系统提醒：磁盘剩余 8.5%，低于 10% 提醒阈值。",
                payload={},
            ),
            dict(
                source="im", kind="message", thread_key="im:team-checkout", subject=None,
                text="李四 joined the channel", payload={"sender": "李四"},
            ),
            dict(
                source="im", kind="message", thread_key="im:team-checkout", subject=None,
                text="+1", payload={"sender": "王五"},
            ),
            dict(
                source="im", kind="message", thread_key="im:team-checkout", subject=None,
                text="已阅，辛苦了", payload={"sender": "赵六"},
            ),
        ]
        for event in events:
            runtime.submit_event(**event)

        def finished() -> bool:
            stats = runtime.store.inbox_stats()
            metrics = runtime.store.metric_totals()
            return (
                stats["queued"] == 0
                and stats["digest_pending"] == 0
                and metrics.get("outbox_digests", 0) >= 1
                and metrics.get("jobs_finished", 0) >= 1
                and stats["filtered_rule"] >= 2
                and stats["filtered_value"] >= 2
                and stats["digested"] >= 2
            )

        ok = runtime.wait_for(finished, timeout=240 if settings.llm != "mock" else 45)
        runtime.settle(timeout=20)
        stats = runtime.store.inbox_stats()
        metrics = runtime.store.metric_totals()
        console.log(
            "NOTE",
            f"ROI：{len(events)} 个事件 → 规则丢弃 {stats['filtered_rule']} · 价值丢弃 {stats['filtered_value']} · "
            f"摘要 {stats['digested']}（{int(metrics.get('outbox_digests', 0))} 条摘要消息）· 模型唤醒 "
            f"{int(metrics.get('events_woken', 0))} · Run {runtime.store.db.scalar('SELECT COUNT(*) FROM runs')}",
        )
        if not ok:
            metric_view = {
                name: metrics.get(name, 0)
                for name in ("outbox_digests", "jobs_finished", "events_woken")
            }
            console.log("NOTE", f"burst 条件未满足：inbox={stats} metrics={metric_view}")
    finally:
        summary = summary_lines(runtime.store)
        runtime.stop()
    _finish(console, summary, ok)
    return Report("burst", ok, settings.home, summary)


def run_digest(speed: float = 4.0, console: Console | None = None) -> Report:
    console = console or Console()
    settings = _settings("digest", speed)
    world = DemoWorld(settings, healthy=True)
    runtime = _seed_instruction(settings, DIGEST_INSTRUCTION, world, console)
    _banner(
        console,
        "周期性巡检：Timers 唤醒而不是人催",
        settings,
        world,
        ["看点：recurring schedule → 事件 → Router → 摘要 Worker · 只发一次，不刷屏"],
    )
    runtime.store.add_timer(
        kind="schedule",
        name="checkout 巡检摘要",
        prompt="生成 checkout-api 的运行摘要，只报告异常或值得注意的变化。",
        delay_s=settings.scaled(1.0),
        interval_s=settings.scaled(15.0),
        thread_key="ops:alerts",
        subject="checkout-api",
    )
    runtime.start()
    ok = False
    try:
        def digested() -> bool:
            task = _task(runtime.store, "checkout-api")
            sent = runtime.store.metric_totals().get("outbox_sent", 0)
            return bool(task and task["status"] == "done" and sent >= 1)

        ok = runtime.wait_for(digested, timeout=180 if settings.llm != "mock" else 30)
        runtime.store.cancel_timers()
        runtime.settle(timeout=10)
        console.log("NOTE", "演示只运行一次；循环计划已取消，数据库中可看到下一次 fire_at")
    finally:
        summary = summary_lines(runtime.store)
        runtime.stop()
    _finish(console, summary, ok)
    return Report("digest", ok, settings.home, summary)


def run_async(speed: float = 4.0, console: Console | None = None) -> Report:
    console = console or Console()
    settings = _settings("async", speed)
    world = DemoWorld(settings, healthy=True)
    runtime = _seed_instruction(
        settings, "耗时命令放到后台执行；完成后再汇总，不要阻塞对话。", world, console
    )
    _banner(
        console,
        "异步 ReAct：耗时命令先返回 Started",
        settings,
        world,
        ["看点：start_job 立即返回 → 本轮休眠 → 作业完成后作为新事件唤醒同一会话"],
    )
    runtime.start()
    ok = False
    try:
        runtime.submit_event(
            source="im",
            kind="message",
            thread_key="im:team-checkout",
            subject="checkout-api",
            text="帮我跑一遍 checkout 的完整回归（后台跑），跑完总结失败项。",
            payload={"sender": "开发者-小林", "addressed_to_agent": True, "thread_title": "团队群"},
        )

        def finished() -> bool:
            task = _task(runtime.store, "checkout-api")
            jobs = runtime.store.metric_totals().get("jobs_finished", 0)
            return bool(task and task["status"] in ("done", "failed") and jobs >= 1)

        ok = runtime.wait_for(finished, timeout=240 if settings.llm != "mock" else 40)
        runtime.settle(timeout=10)
    finally:
        summary = summary_lines(runtime.store)
        runtime.stop()
    _finish(console, summary, ok)
    return Report("async", ok, settings.home, summary)


def run_chaos(speed: float = 4.0, console: Console | None = None) -> Report:
    console = console or Console()
    settings = _settings("chaos", speed, chaos="crash_after_patch")
    world = DemoWorld(settings, healthy=False)
    runtime = _seed_instruction(settings, INCIDENT_INSTRUCTION, world, console)
    _banner(
        console,
        "故障恢复：Worker 崩溃后，Watchdog 接住",
        settings,
        world,
        ["看点：心跳停止 → Watchdog 标记 run 中断 → 重投事件 → 会话从断点继续 → 最终交付"],
    )
    runtime.start()
    ok = False
    try:
        runtime.submit_event(
            source="im",
            kind="message",
            thread_key="im:team-checkout",
            subject="checkout-api",
            text=ALERT_TEXT,
            payload={"sender": "Prometheus", "addressed_to_agent": True, "thread_title": "团队群"},
        )
        time.sleep(settings.scaled(0.3))
        runtime.submit_event(
            source="ci",
            kind="ci_failed",
            thread_key="ci:checkout-api",
            subject="checkout-api",
            text=CI_TEXT,
            payload={"sender": "ci-bot"},
        )
        _approve_once(runtime, console, note="恢复后重新审批：同意发布")
        def chaos_done() -> bool:
            task = _task(runtime.store, "checkout-api")
            return bool(task and task["status"] in ("done", "silent", "failed"))

        ok = runtime.wait_for(chaos_done, timeout=300 if settings.llm != "mock" else 60)
        runtime.settle(timeout=15)
        interventions = runtime.store.interventions(10)
        recovered = any(item["kind"] == "stale_session" for item in interventions)
        console.log(
            "NOTE",
            f"看门狗介入 {len(interventions)} 次，心跳恢复 {'成功' if recovered else '未发生'}",
        )
        ok = ok and recovered
    finally:
        summary = summary_lines(runtime.store)
        runtime.stop()
    _finish(console, summary, ok)
    return Report("chaos", ok, settings.home, summary)


SCENARIOS = {
    "incident": run_incident,
    "burst": run_burst,
    "ambient": run_ambient,
    "digest": run_digest,
    "async": run_async,
    "chaos": run_chaos,
}


def run(name: str, speed: float = 4.0, console: Console | None = None) -> Report:
    if name == "all":
        reports = []
        for key in SCENARIOS:
            reports.append(SCENARIOS[key](speed, console))
            if console:
                console.raw("")
        return Report(
            "all",
            all(report.ok for report in reports),
            reports[-1].home,
            [line for report in reports for line in report.detail],
        )
    if name not in SCENARIOS:
        raise KeyError(f"unknown scenario: {name}")
    return SCENARIOS[name](speed, console)
