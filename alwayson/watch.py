"""`alwayson watch`: monitor this Mac and surface only what needs a person.

Runs the normal runtime (Router/Worker, approvals, outbox, watchdog) with a
desktop-specific channel and two local event sources: watched folders and system
health. A native dialog supplies the human decision; the dashboard on
127.0.0.1 is the fallback when dialogs are unavailable.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from .config import Settings
from .console import Console
from .desktop import DesktopChannel, LocalEventWatcher
from .outbox import MemoryChannel
from .runtime import Runtime
from .server import DashboardServer

WATCH_INSTRUCTION = (
    "本机看护模式：只提醒需要人注意或需要人决定的事。"
    "新文件只用文件名/大小/位置等元数据判断，不要打开、修改或删除任何文件。"
    "可执行/安装类文件必须先请用户确认。同一问题不要重复提醒。"
)

DEMO_NOTIFICATION = (
    "演示事件（非真实文件）：本机磁盘剩余 8.5%，低于 10% 提醒阈值。"
    "这是 alwayson watch 的提醒链路测试。"
)
DEMO_DECISION = (
    "演示事件（非真实文件）：~/Downloads 新增 demo-installer.pkg（4.2 MB，"
    "可执行/安装类文件，需要用户确认后再处理）。"
)


def build_watch_settings(home: Path, port: int) -> Settings:
    return Settings(
        home=home,
        speed=1.0,
        port=port,
        stale_seconds=480.0,
        watchdog_interval=1.0,
        stall_seconds=600.0,
        max_steps=10,
    )


def run_watch(
    *,
    home: Path,
    directories: list[Path],
    interval: float = 2.0,
    popups: bool = True,
    popup_timeout: int = 1800,
    alerts: bool = True,
    ui: bool = True,
    port: int = 8766,
    demo: bool = False,
    system_checks: bool = True,
    run_for: float = 0.0,
    console: Console | None = None,
) -> None:
    console = console or Console()
    settings = build_watch_settings(home.expanduser(), port)
    runtime = Runtime(settings, console=console, channel=MemoryChannel())
    channel = DesktopChannel(
        runtime.store,
        console,
        popups=popups,
        popup_timeout=popup_timeout,
        alerts=alerts,
    )
    channel.port = port
    channel.runtime = runtime
    runtime.outbox.channel = channel
    runtime.memory.seed_instruction(WATCH_INSTRUCTION)

    watcher = LocalEventWatcher(
        runtime, console, directories, interval=interval, system_checks=system_checks
    )
    server = DashboardServer(runtime, settings, console)
    ui_thread = None

    console.banner(
        "Always-on Agent · 本机看护",
        [
            f"监控目录: {', '.join(str(d) for d in directories) or '（无）'}（只读文件名/大小，不读内容）",
            "提醒方式: "
            + (
                ("Always-on Agent 原生弹窗（标题/正文带标识）" if alerts else "Always-on Agent 通知（不阻塞）")
                + f" · {('直到手动关闭' if popup_timeout <= 0 else f'默认停留 {popup_timeout // 60} 分钟' if popup_timeout % 60 == 0 else f'默认停留 {popup_timeout} 秒')}"
                if popups
                else "仅终端/面板"
            ),
            f"模型: {settings.llm} / {settings.model if settings.llm != 'mock' else 'mock'} · 状态目录: {settings.home}",
            f"面板: http://127.0.0.1:{port}/" if ui else "面板: 关闭（--no-ui）",
            "新建文件、磁盘 <10%、电量 <20% 会进入事件队列；Ctrl+C 退出",
        ],
    )

    runtime.start()
    if ui:
        def serve_ui() -> None:
            try:
                server.serve_forever()
            except OSError as exc:
                console.log("NOTE", f"面板启动失败（{exc}）；弹窗/终端仍可用")

        ui_thread = threading.Thread(target=serve_ui, name="aoa-watch-ui", daemon=True)
        ui_thread.start()

    watcher.prime()

    if demo:
        def demo_feed() -> None:
            time.sleep(3.0)
            runtime.submit_event(
                source="mac",
                kind="system_alert",
                thread_key="mac:system",
                subject="local-system",
                text=DEMO_NOTIFICATION,
                priority=5,
                dedupe_key="watch:demo:notification",
            )
            time.sleep(2.0)
            runtime.submit_event(
                source="mac",
                kind="needs_decision",
                thread_key="mac:demo",
                subject="local-files",
                text=DEMO_DECISION,
                payload={
                    "entries": [
                        {
                            "name": "demo-installer.pkg",
                            "path": "~/Downloads/demo-installer.pkg",
                            "size": 4_404_019,
                            "dangerous": True,
                        }
                    ]
                },
                priority=10,
                dedupe_key="watch:demo:decision",
            )
            console.log("NOTE", "已投递演示提醒和演示确认；请查看 macOS 通知/弹窗")

        threading.Thread(target=demo_feed, name="aoa-watch-demo", daemon=True).start()

    started = time.monotonic()
    try:
        if run_for and run_for > 0:
            deadline = time.monotonic() + run_for
            while time.monotonic() < deadline and not watcher._stop.is_set():
                watcher.poll_once()
                watcher._stop.wait(min(interval, max(0.1, deadline - time.monotonic())))
        else:
            watcher.run()
    except KeyboardInterrupt:
        console.log("NOTE", "收到中断，正在停止本机看护…")
    finally:
        watcher.stop()
        if ui:
            try:
                server.shutdown()
            except Exception as exc:  # noqa: BLE001
                console.log("NOTE", f"面板关闭失败：{type(exc).__name__}: {exc}")
        runtime.stop()
        console.log(
            "NOTE",
            f"本机看护已停止（运行 {time.monotonic() - started:.0f}s）；"
            f"状态和待审批记录保留在 {settings.home}",
        )
