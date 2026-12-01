"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

from .config import Settings, load_dotenv
from .connect import env_values, read_dsh_connection, write_env
from .console import Console
from .db import Database
from .demo.scenarios import SCENARIOS
from .demo.scenarios import run as run_demo
from .llm import build_llm
from .metrics import collect
from .metrics import lines as summary_lines
from .server import serve
from .store import Store
from .util import clip
from .watch import run_watch


def _default_url() -> str:
    return os.environ.get("AOA_URL", "http://127.0.0.1:8765")


def _post_json(url: str, payload: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise SystemExit(f"请求失败 HTTP {exc.code}: {detail}")
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"无法连接 {url}：{exc.reason}。先运行 `alwayson serve --demo`，或用 --url 指定地址。"
        )


def cmd_demo(args: argparse.Namespace) -> int:
    console = Console(color=False if args.no_color else None, quiet=args.quiet)
    report = run_demo(args.scenario, args.speed, console)
    console.raw(f"  状态目录: {report.home}")
    console.raw("  下一步: alwayson status --home " + str(report.home))
    return 0 if report.ok else 1


def cmd_serve(args: argparse.Namespace) -> int:
    home = Path(args.home).expanduser()
    settings = Settings(
        home=home,
        speed=args.speed,
        host=args.host,
        port=args.port,
    )
    console = Console(color=False if args.no_color else None)
    try:
        serve(settings, console, demo=args.demo)
    except OSError as exc:
        console.raw(f"无法监听 {args.host}:{args.port} — {exc}")
        return 1
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    payload = {
        "text": args.text,
        "thread": args.thread,
        "subject": args.subject,
        "kind": args.kind,
        "external_id": args.external_id,
        "sender": args.sender,
        "from_bot": args.from_bot,
        "addressed_to_agent": args.addressed,
    }
    result = _post_json(f"{args.url.rstrip('/')}/webhook/{args.source}", payload)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_resolve(args: argparse.Namespace, approved: bool) -> int:
    decision = "approve" if approved else "deny"
    result = _post_json(
        f"{args.url.rstrip('/')}/api/approvals/{args.approval_id}",
        {"decision": decision, "note": args.note, "by": args.by},
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _open_store(home: str) -> tuple[Store, Database]:
    path = Path(home).expanduser().resolve()
    db_path = path / "alwayson.sqlite"
    if not db_path.exists():
        raise SystemExit(f"没有找到数据库 {db_path}。先运行 `alwayson demo` 或 `alwayson serve`。")
    db = Database.open(db_path)
    return Store(db), db


def cmd_status(args: argparse.Namespace) -> int:
    store, db = _open_store(args.home)
    try:
        snapshot = store.status_snapshot()
        if args.json:
            print(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str))
            return 0
        console = Console()
        console.banner(
            "alwayson 状态",
            [
                f"数据库: {Path(args.home).expanduser().resolve() / 'alwayson.sqlite'}",
                *summary_lines(store),
            ],
        )
        if snapshot["approvals"]:
            console.raw("待审批：")
            for row in snapshot["approvals"]:
                console.raw(f"  {row['id']}  {row['tool']:<20} {clip(row['reason'], 70)}")
        console.raw("")
        console.raw("任务：")
        for task in snapshot["tasks"][:10]:
            console.raw(
                f"  {task['id']}  {task['status']:<16} {task['mode']:<11} {clip(task['title'], 50)}"
            )
        console.raw("")
        console.raw("最近消息：")
        for message in reversed(snapshot["messages"][:6]):
            console.raw(
                f"  [{message['status']:<7}] {message['channel']:<20} {clip(message['text'], 70)}"
            )
        return 0
    finally:
        db.close()


def cmd_inbox(args: argparse.Namespace) -> int:
    store, db = _open_store(args.home)
    try:
        stats = store.inbox_stats()
        if args.json:
            print(json.dumps({"stats": stats, "events": store.recent_events(50)}, ensure_ascii=False, indent=2, default=str))
            return 0
        console = Console()
        console.banner(
            "收件箱 / 事件管理",
            [
                f"待处理 {stats['queued']} · 处理中 {stats['claimed']} · 规则丢弃 {stats['filtered_rule']} · "
                f"价值丢弃 {stats['filtered_value']} · 摘要 {stats['digested']}（待合并 {stats['digest_pending']}）",
                f"已完成 {stats['done']} · 语义忽略 {stats['ignored']} · 失败/死信 {stats['failed']} · 总计 {stats['total']}",
            ],
        )
        console.raw("最近事件：")
        for event in store.recent_events(20):
            score = float(event.get("value_score") or 0)
            reason = event.get("value_reason") or event.get("filter_reason") or ""
            console.raw(
                f"  {event['id']}  {event['status']:<9} {score:.2f}  {clip(event['text'], 64)}"
                + (f"  [{clip(reason, 40)}]" if reason else "")
            )
        return 0
    finally:
        db.close()


def cmd_outbox(args: argparse.Namespace) -> int:
    store, db = _open_store(args.home)
    try:
        stats = store.outbox_stats()
        if args.json:
            print(json.dumps({"stats": stats, "messages": store.recent_messages(50)}, ensure_ascii=False, indent=2, default=str))
            return 0
        console = Console()
        console.banner(
            "发件箱 / 投递管理",
            [
                f"待投递 {stats['pending']} · 发送中 {stats['sending']} · 已发送 {stats['sent']} · 死信 {stats['dead']}",
                f"摘要 {stats['digests']} · 审批卡 {stats['approvals']} · 总计 {stats['total']}",
            ],
        )
        console.raw("最近消息：")
        for message in reversed(store.recent_messages(20)):
            console.raw(
                f"  {message['id']}  {message['status']:<7} {message['msg_kind']:<13} "
                f"{message['channel']:<22} {clip(message['text'], 60)}"
            )
        return 0
    finally:
        db.close()


def cmd_report(args: argparse.Namespace) -> int:
    store, db = _open_store(args.home)
    try:
        console = Console()
        console.banner("alwayson 运行摘要", summary_lines(store))
        data = collect(store)
        console.raw(f"  tokens≈{data['tokens']} · 运行 {data['runs']} 次 · 任务完成 {data['tasks_finished']}")
        return 0
    finally:
        db.close()


def cmd_connect(args: argparse.Namespace) -> int:
    try:
        connection = read_dsh_connection()
    except RuntimeError as exc:
        print(f"连接失败：{exc}")
        return 2
    print("读取到本机 DeepSeek Harness 连接：")
    for key, value in connection.public().items():
        print(f"  {key}: {value}")
    if connection.provider != "deepseek-account":
        print(
            f"\n注意：当前 DSH provider 是 {connection.provider!r}，"
            "下面写入的是本机账号授权；若它不可用于该 provider，请改用 AOA_API_KEY。"
        )
    values = env_values(connection)
    if args.dry_run:
        print("\n--dry-run：未写入。将设置 AOA_LLM/AOA_BASE_URL/AOA_MODEL/AOA_API_KEY/AOA_AUTH_HEADER/AOA_USER_ID。")
        return 0
    env_path = write_env(Path(args.env_file), values)
    print(f"\n已写入 {env_path}（权限 0600，已加入 .gitignore；密钥不会显示）。")
    print("现在可以运行：python3 -m alwayson doctor")
    print("或：python3 -m alwayson demo incident --speed 1")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    directories = [
        Path(part.strip()).expanduser().resolve()
        for part in args.dirs.split(",")
        if part.strip()
    ]
    existing = [directory for directory in directories if directory.is_dir()]
    if not existing:
        print(f"没有可监控的目录：{args.dirs}。用 --dirs 指定，例如 --dirs ~/Desktop,~/Downloads")
        return 2
    console = Console(color=False if args.no_color else None)
    run_watch(
        home=Path(args.home).expanduser(),
        directories=existing,
        interval=args.interval,
        popups=not args.no_popups,
        popup_timeout=args.popup_timeout,
        alerts=not args.notify_only,
        ui=not args.no_ui,
        port=args.port,
        demo=args.demo,
        system_checks=not args.no_system,
        run_for=args.run_for,
        console=console,
    )
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    settings = Settings()
    print(f"LLM={settings.llm} model={settings.model} base={settings.base_url}")
    print(f"credential={'present' if settings.api_key else 'missing'} auth={settings.auth_header or 'default'}")
    try:
        llm = build_llm(settings)
        response = llm.chat(
            system="You are a connectivity check. Answer with exactly OK.",
            messages=[{"role": "user", "content": "ping"}],
            purpose="doctor",
        )
    except Exception as exc:
        print(f"调用失败：{type(exc).__name__}: {exc}")
        return 1
    print(f"调用成功：{response.text.strip()[:120]!r}")
    print(f"usage: {response.usage}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="alwayson",
        description="Always-on Agent demo: durable events, Router/Worker, approvals, timers, watchdog.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="运行端到端演示场景")
    demo.add_argument(
        "scenario",
        nargs="?",
        default="incident",
        choices=[*SCENARIOS.keys(), "all"],
        help="incident(默认) / ambient / digest / async / chaos / all",
    )
    demo.add_argument("--speed", type=float, default=4.0, help="时间压缩倍数（默认 4）")
    demo.add_argument("--no-color", action="store_true", help="关闭 ANSI 颜色")
    demo.add_argument("--quiet", action="store_true", help="只输出摘要")
    demo.set_defaults(func=cmd_demo)

    serve_cmd = sub.add_parser("serve", help="启动 webhook + 审批面板")
    serve_cmd.add_argument("--port", type=int, default=int(os.environ.get("AOA_PORT", "8765")))
    serve_cmd.add_argument("--host", default=os.environ.get("AOA_HOST", "127.0.0.1"))
    serve_cmd.add_argument("--home", default=os.environ.get("AOA_HOME", ".alwayson"))
    serve_cmd.add_argument("--speed", type=float, default=1.0)
    serve_cmd.add_argument("--demo", action="store_true", help="启动后自动投递一组演示事件")
    serve_cmd.add_argument("--no-color", action="store_true")
    serve_cmd.set_defaults(func=cmd_serve)

    send = sub.add_parser("send", help="向运行中的服务发送一条事件")
    send.add_argument("--source", default="im", help="来源，例如 im / github / ci")
    send.add_argument("--thread", default=None, help="线程键，例如 team-checkout")
    send.add_argument("--subject", default=None, help="主题/服务名，例如 checkout-api")
    send.add_argument("--kind", default="message", help="事件类型")
    send.add_argument("--text", required=True)
    send.add_argument("--sender", default=None)
    send.add_argument("--external-id", default=None)
    send.add_argument("--from-bot", action="store_true")
    send.add_argument("--addressed", action="store_true", help="是否明确 @ 了 Agent")
    send.add_argument("--url", default=_default_url())
    send.set_defaults(func=cmd_send)

    approve = sub.add_parser("approve", help="批准一个挂起的工具调用")
    approve.add_argument("approval_id")
    approve.add_argument("--note", default="")
    approve.add_argument("--by", default="cli")
    approve.add_argument("--url", default=_default_url())
    approve.set_defaults(func=lambda args: cmd_resolve(args, True))

    deny = sub.add_parser("deny", help="拒绝一个挂起的工具调用")
    deny.add_argument("approval_id")
    deny.add_argument("--note", default="")
    deny.add_argument("--by", default="cli")
    deny.add_argument("--url", default=_default_url())
    deny.set_defaults(func=lambda args: cmd_resolve(args, False))

    status = sub.add_parser("status", help="查看持久化状态")
    status.add_argument("--home", default=os.environ.get("AOA_HOME", ".alwayson"))
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    report = sub.add_parser("report", help="打印运行摘要")
    report.add_argument("--home", default=os.environ.get("AOA_HOME", ".alwayson"))
    report.set_defaults(func=cmd_report)

    inbox = sub.add_parser("inbox", help="查看收件箱与价值过滤结果")
    inbox.add_argument("--home", default=os.environ.get("AOA_HOME", ".alwayson"))
    inbox.add_argument("--json", action="store_true")
    inbox.set_defaults(func=cmd_inbox)

    outbox = sub.add_parser("outbox", help="查看发件箱、摘要与投递状态")
    outbox.add_argument("--home", default=os.environ.get("AOA_HOME", ".alwayson"))
    outbox.add_argument("--json", action="store_true")
    outbox.set_defaults(func=cmd_outbox)

    connect = sub.add_parser("connect", help="读取本机 DSH 的 DeepSeek 连接并写入 .env")
    connect.add_argument("--from-dsh", action="store_true", default=True)
    connect.add_argument("--env-file", default=".env")
    connect.add_argument("--dry-run", action="store_true")
    connect.set_defaults(func=cmd_connect)

    doctor = sub.add_parser("doctor", help="检查当前模型连接")
    doctor.set_defaults(func=cmd_doctor)

    watch = sub.add_parser("watch", help="监控本机文件/系统事件，用 macOS 弹窗提醒")
    watch.add_argument("--dirs", default="~/Desktop,~/Downloads", help="逗号分隔的监控目录")
    watch.add_argument("--interval", type=float, default=2.0, help="文件轮询间隔（秒）")
    watch.add_argument("--home", default=".alwayson/watch", help="看护状态目录")
    watch.add_argument("--port", type=int, default=8766, help="备用面板端口（默认 8766）")
    watch.add_argument(
        "--popup-timeout",
        type=int,
        default=1800,
        help="弹窗等待秒数；0=直到手动关闭（默认 1800=30 分钟）",
    )
    watch.add_argument("--no-popups", action="store_true", help="只写终端/面板，不弹 macOS 窗口")
    watch.add_argument("--notify-only", action="store_true", help="非审批提醒用系统通知；审批仍用确认弹窗")
    watch.add_argument("--no-ui", action="store_true", help="不启动备用面板")
    watch.add_argument("--no-system", action="store_true", help="不做磁盘/电量检查")
    watch.add_argument("--demo", action="store_true", help="投递一组演示提醒/确认事件")
    watch.add_argument("--run-for", type=float, default=0.0, help="运行指定秒数后退出（0=一直运行）")
    watch.add_argument("--no-color", action="store_true")
    watch.set_defaults(func=cmd_watch)
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\n已停止。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
