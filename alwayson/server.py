"""A dependency-free HTTP surface: webhooks in, dashboard and approvals out.

This is the "always-on" front door: external systems POST events and get a fast
acknowledgement; humans see what needs attention in one page. The runtime and the
SQLite database do the real work.
"""

from __future__ import annotations

import html
import json
import socketserver
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import Settings
from .console import Console
from .demo.world import DemoWorld
from .metrics import collect, lines as summary_lines
from .runtime import Runtime
from .util import clip, now_iso, parse_iso

MAX_BODY = 1_000_000


def _local_time(value: str | None) -> str:
    if not value:
        return "-"
    try:
        return parse_iso(value).astimezone().strftime("%H:%M:%S")
    except Exception:
        return value


def _status_class(status: str) -> str:
    if status in ("done", "sent", "active", "approved"):
        return "ok"
    if status in ("waiting_approval", "pending", "queued", "claimed", "blocked", "proposed", "idle"):
        return "warn"
    if status in ("failed", "dead", "denied", "interrupted"):
        return "bad"
    return "muted"


def render_dashboard(runtime: Runtime, settings: Settings) -> str:
    snapshot = runtime.status()
    metrics = collect(runtime.store)
    counts = snapshot["counts"]
    approvals = snapshot["approvals"]
    tasks = snapshot["tasks"]
    messages = snapshot["messages"]
    events = snapshot.get("recent_events") or snapshot["queued_events"]
    inbox = snapshot.get("inbox") or {}
    outbox = snapshot.get("outbox") or {}
    cards = [
        ("收件箱待处理", inbox.get("queued", counts["queued"]), "warn" if inbox.get("queued") else "muted"),
        ("价值丢弃", inbox.get("filtered_value", 0), "muted"),
        ("摘要事件", inbox.get("digested", 0), "muted"),
        ("待投递", outbox.get("pending", counts["pending_messages"]), "warn" if outbox.get("pending") else "muted"),
        ("活跃任务", counts["tasks_active"], "warn"),
        ("待审批", counts["pending_approvals"], "warn" if counts["pending_approvals"] else "muted"),
        ("运行次数", f"{metrics['runs']} runs", "muted"),
    ]

    approval_rows = []
    for item in approvals:
        approval_rows.append(
            f"""<tr>
              <td><code>{html.escape(item['id'])}</code></td>
              <td><span class="chip warn">{html.escape(item['risk'])}</span></td>
              <td><code>{html.escape(item['tool'])}</code><br><small>{html.escape(item['reason'])}</small></td>
              <td><small>{html.escape(clip(item['args'], 240))}</small></td>
              <td class="actions">
                <form method="post" action="/api/approvals/{html.escape(item['id'])}">
                  <input type="hidden" name="decision" value="approve">
                  <button class="approve">批准</button>
                </form>
                <form method="post" action="/api/approvals/{html.escape(item['id'])}">
                  <input type="hidden" name="decision" value="deny">
                  <button class="deny">拒绝</button>
                </form>
              </td>
            </tr>"""
        )
    approval_table = (
        "<table><thead><tr><th>审批单</th><th>风险</th><th>动作 / 理由</th><th>参数</th><th></th></tr></thead><tbody>"
        + "".join(approval_rows)
        + "</tbody></table>"
        if approval_rows
        else '<p class="empty">没有等待审批的操作。高风险工具调用会暂停会话并出现在这里。</p>'
    )

    task_rows = "".join(
        f"""<tr>
          <td><code>{html.escape(task['id'])}</code></td>
          <td><span class="chip {_status_class(task['status'])}">{html.escape(task['status'])}</span></td>
          <td><span class="chip {'warn' if task['mode'] == 'speculative' else 'muted'}">{html.escape(task['mode'])}</span></td>
          <td>{html.escape(task['title'])}<br><small>{html.escape(clip(task.get('progress') or '', 180))}</small></td>
          <td><small>{_local_time(task['updated_at'])}</small></td>
        </tr>"""
        for task in tasks[:12]
    )
    task_table = (
        "<table><thead><tr><th>任务</th><th>状态</th><th>模式</th><th>进度</th><th>更新</th></tr></thead><tbody>"
        + task_rows
        + "</tbody></table>"
        if task_rows
        else '<p class="empty">还没有任务。用 curl 提交一条 webhook。</p>'
    )

    message_rows = "".join(
        f"""<div class="message">
          <div class="meta"><span class="chip {_status_class(msg['status'])}">{html.escape(msg['status'])}</span>
          {html.escape(msg['channel'])} · {html.escape(msg['msg_kind'])} · {_local_time(msg['created_at'])}</div>
          <div>{html.escape(msg['text'])}</div>
        </div>"""
        for msg in reversed(messages[:8])
    )

    event_rows = ""
    for event in events[:14]:
        score = float(event.get("value_score") or 0)
        reason = event.get("value_reason") or event.get("filter_reason") or ""
        event_rows += (
            f"""<tr><td><small>{_local_time(event['created_at'])}</small></td>
              <td><span class="chip {_status_class(event['status'])}">{html.escape(event['status'])}</span></td>
              <td>{html.escape(event['source'])}</td>
              <td>{score:.2f}</td>
              <td>{html.escape(clip(event['text'], 140))}"""
            + (f"<br><small>{html.escape(reason)}</small>" if reason else "")
            + "</td></tr>"
        )
    event_table = (
        "<table><thead><tr><th>时间</th><th>状态</th><th>来源</th><th>价值</th><th>内容 / 过滤原因</th></tr></thead><tbody>"
        + event_rows
        + "</tbody></table>"
        if event_rows
        else '<p class="empty">收件箱为空。</p>'
    )
    outbox_summary = (
        f"<p class='empty'>发件箱：待投递 <b>{outbox.get('pending', 0)}</b> · 已发送 <b>{outbox.get('sent', 0)}</b> · "
        f"摘要 <b>{outbox.get('digests', 0)}</b> · 审批卡 <b>{outbox.get('approvals', 0)}</b> · "
        f"死信 <b>{outbox.get('dead', 0)}</b></p>"
    )

    metrics_html = "".join(
        f'<div class="metric"><div class="value">{value}</div><div class="label">{label}</div></div>'
        for label, value, _ in cards
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="3">
<title>alwayson · {html.escape(settings.llm)}</title>
<style>
  :root {{ --bg:#0f1117; --panel:#171a23; --line:#272c3a; --fg:#e7e9ef; --dim:#8b93a7; --ok:#3ecf8e; --warn:#e8b64c; --bad:#f16a6a; --accent:#7aa2f7; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--fg); font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif; }}
  header {{ padding:22px 28px 10px; display:flex; align-items:baseline; gap:14px; flex-wrap:wrap; }}
  h1 {{ font-size:19px; margin:0; letter-spacing:.2px; }}
  header .sub {{ color:var(--dim); font-size:12px; }}
  main {{ padding:8px 28px 40px; max-width:1180px; margin:0 auto; }}
  .cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:10px; margin:10px 0 22px; }}
  .metric {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }}
  .metric .value {{ font-size:21px; font-weight:600; }}
  .metric .label {{ color:var(--dim); font-size:12px; }}
  section {{ margin:26px 0; }}
  h2 {{ font-size:13px; text-transform:uppercase; letter-spacing:.8px; color:var(--dim); margin:0 0 10px; }}
  table {{ width:100%; border-collapse:collapse; background:var(--panel); border:1px solid var(--line); border-radius:10px; overflow:hidden; }}
  th {{ text-align:left; font-weight:500; color:var(--dim); font-size:12px; padding:9px 12px; border-bottom:1px solid var(--line); }}
  td {{ padding:10px 12px; border-bottom:1px solid var(--line); vertical-align:top; }}
  tr:last-child td {{ border-bottom:none; }}
  small {{ color:var(--dim); }}
  code {{ font:12px ui-monospace,SFMono-Regular,Menlo,monospace; color:var(--accent); }}
  .chip {{ font-size:11px; border:1px solid var(--line); border-radius:999px; padding:1px 8px; white-space:nowrap; }}
  .chip.ok {{ color:var(--ok); border-color:#245c43; }}
  .chip.warn {{ color:var(--warn); border-color:#5c4a24; }}
  .chip.bad {{ color:var(--bad); border-color:#5c2a2a; }}
  .chip.muted {{ color:var(--dim); }}
  .actions {{ display:flex; gap:6px; }}
  button {{ background:#222838; color:var(--fg); border:1px solid var(--line); border-radius:7px; padding:5px 11px; cursor:pointer; font-size:12px; }}
  button.approve {{ border-color:#2c6b4e; color:#8ff0c0; }}
  button.deny {{ border-color:#6b2c2c; color:#ffb0b0; }}
  button:hover {{ filter:brightness(1.25); }}
  .messages {{ display:flex; flex-direction:column; gap:8px; }}
  .message {{ background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:10px 12px; }}
  .message .meta {{ color:var(--dim); font-size:12px; margin-bottom:4px; display:flex; gap:8px; align-items:center; }}
  .empty {{ color:var(--dim); background:var(--panel); border:1px dashed var(--line); border-radius:10px; padding:16px; }}
  footer {{ color:var(--dim); font-size:12px; padding:0 28px 30px; max-width:1180px; margin:0 auto; }}
  footer a {{ color:var(--accent); text-decoration:none; }}
</style></head><body>
<header>
  <h1>alwayson</h1>
  <span class="sub">{html.escape(settings.llm)} · {html.escape(settings.model if settings.llm != 'mock' else 'offline simulator')} · speed x{settings.speed:g} · {html.escape(str(settings.home))}</span>
</header>
<main>
  <div class="cards">{metrics_html}</div>

  <section><h2>需要你处理</h2>{approval_table}</section>
  <section><h2>任务</h2>{task_table}</section>
  <section><h2>发件箱 / 投递管理</h2>{outbox_summary}<div class="messages">{message_rows or '<p class="empty">暂无消息。</p>'}</div></section>
  <section><h2>收件箱 / 价值过滤</h2>{event_table}</section>
</main>
<footer>
  自动刷新 3s · <a href="/api/status">/api/status</a> · <a href="/api/metrics">/api/metrics</a> ·
  webhook: <code>POST /webhook/&lt;source&gt;</code> · <a href="/api/inbox">/api/inbox</a> · <a href="/api/outbox">/api/outbox</a> · 页面只在 127.0.0.1 上服务
</footer>
</body></html>"""


class _DashboardHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        # HTTPServer.server_bind() calls socket.getfqdn(), which can stall for
        # seconds on a laptop. The demo only needs a loopback listener.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


class DashboardServer:
    def __init__(self, runtime: Runtime, settings: Settings, console: Console) -> None:
        self.runtime = runtime
        self.settings = settings
        self.console = console
        self.httpd: ThreadingHTTPServer | None = None

    def _handler_class(self) -> type[BaseHTTPRequestHandler]:
        runtime = self.runtime
        settings = self.settings
        console = self.console

        class Handler(BaseHTTPRequestHandler):
            server_version = "alwayson/0.1"
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args) -> None:  # keep the console clean
                return

            # ------------------------------------------------------- responses
            def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, payload, status: int = 200) -> None:
                self._send(
                    status,
                    json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"),
                    "application/json; charset=utf-8",
                )

            def _html(self, payload: str, status: int = 200) -> None:
                self._send(status, payload.encode("utf-8"), "text/html; charset=utf-8")

            def _redirect(self, location: str) -> None:
                self._send(303, b"", "text/plain; charset=utf-8", {"Location": location})

            def _body(self) -> dict:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    raise ValueError("body too large")
                raw = self.rfile.read(length) if length else b""
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
                if ctype == "application/json":
                    return json.loads(raw.decode("utf-8") or "{}")
                if ctype in ("application/x-www-form-urlencoded", ""):
                    parsed = urllib.parse.parse_qs(raw.decode("utf-8", "replace"))
                    return {key: values[0] for key, values in parsed.items()}
                raise ValueError(f"unsupported content type: {ctype}")

            # ------------------------------------------------------------ verbs
            def do_GET(self) -> None:  # noqa: N802
                path = urllib.parse.urlsplit(self.path).path
                try:
                    if path == "/":
                        self._html(render_dashboard(runtime, settings))
                    elif path == "/healthz":
                        self._json({"ok": True, "time": now_iso()})
                    elif path == "/api/status":
                        self._json(runtime.status())
                    elif path == "/api/metrics":
                        self._json({"summary": summary_lines(runtime.store), "data": collect(runtime.store)})
                    elif path == "/api/events":
                        self._json(runtime.store.recent_events(50))
                    elif path == "/api/inbox":
                        self._json({
                            "stats": runtime.store.inbox_stats(),
                            "events": runtime.store.recent_events(50),
                        })
                    elif path == "/api/outbox":
                        self._json({
                            "stats": runtime.store.outbox_stats(),
                            "messages": runtime.store.recent_messages(50),
                        })
                    elif path.startswith("/api/approvals/"):
                        approval_id = path.rsplit("/", 1)[-1]
                        approval = runtime.store.get_approval(approval_id)
                        self._json(approval or {"error": "not found"}, 200 if approval else 404)
                    else:
                        self._json({"error": "not found"}, 404)
                except Exception as exc:
                    console.log("NOTE", f"HTTP GET {path} 失败：{exc}")
                    self._json({"error": str(exc)}, 500)

            def do_POST(self) -> None:  # noqa: N802
                path = urllib.parse.urlsplit(self.path).path
                try:
                    data = self._body()
                except Exception as exc:
                    self._json({"error": f"invalid body: {exc}"}, 400)
                    return
                try:
                    if path.startswith("/webhook/"):
                        source = path.rsplit("/", 1)[-1] or "manual"
                        if not (data.get("text") or data.get("message") or data.get("body")):
                            self._json({"error": "text is required"}, 400)
                            return
                        result = runtime.ingest_webhook(source, data)
                        self._json(result, 202)
                    elif path.startswith("/api/approvals/"):
                        approval_id = path.rsplit("/", 1)[-1]
                        decision = str(data.get("decision") or "").lower()
                        approved = decision in ("approve", "approved", "yes", "1", "true")
                        if decision not in ("approve", "approved", "yes", "1", "true", "deny", "denied", "no", "0", "false"):
                            self._json({"error": "decision must be approve or deny"}, 400)
                            return
                        result = runtime.approve(
                            approval_id,
                            approved=approved,
                            by=str(data.get("by") or "dashboard"),
                            note=str(data.get("note") or ""),
                        )
                        if (self.headers.get("Content-Type") or "").startswith("application/x-www-form-urlencoded"):
                            self._redirect("/")
                        else:
                            self._json({"ok": True, "approved": approved, "event_id": result.get("event_id")})
                    else:
                        self._json({"error": "not found"}, 404)
                except ValueError as exc:
                    self._json({"error": str(exc)}, 409)
                except Exception as exc:
                    console.log("NOTE", f"HTTP POST {path} 失败：{exc}")
                    self._json({"error": str(exc)}, 500)

        return Handler

    def serve_forever(self) -> None:
        self.httpd = _DashboardHTTPServer((self.settings.host, self.settings.port), self._handler_class())
        self.console.banner(
            "Always-on Agent · HTTP 服务",
            [
                f"面板: http://{self.settings.host}:{self.settings.port}/",
                f"事件: POST /webhook/<source> · 审批: 面板按钮或 POST /api/approvals/<id>",
                f"状态: GET /api/status · 指标: GET /api/metrics",
            ],
        )
        try:
            self.httpd.serve_forever(poll_interval=0.2)
        finally:
            self.httpd.server_close()

    def shutdown(self) -> None:
        if self.httpd:
            self.httpd.shutdown()


def submit_demo_feed(runtime: Runtime, console: Console) -> None:
    """Feed a realistic little incident into a running server (no auto-approval)."""

    def feed() -> None:
        time.sleep(0.6)
        runtime.submit_event(
            source="im",
            kind="message",
            thread_key="im:team-checkout",
            subject="checkout-api",
            text=(
                "监控告警：checkout-api p95 从 180ms 升到 1180ms，错误率 4.2%，"
                "已有 3 位用户反馈重复扣款，请尽快排查。"
            ),
            payload={"sender": "Prometheus", "addressed_to_agent": True, "thread_title": "团队群 · checkout"},
        )
        time.sleep(0.5)
        runtime.submit_event(
            source="ci",
            kind="ci_failed",
            thread_key="ci:checkout-api",
            subject="checkout-api",
            text="CI #412 失败：tests/check.py 报 RETRY_TIMEOUT_MS=800ms < 2500ms。",
            payload={"sender": "ci-bot"},
        )
        for text, payload in [
            ("李四 joined the channel", {"sender": "李四"}),
            ("+1", {"sender": "王五"}),
            ("已阅，辛苦了", {"sender": "赵六"}),
        ]:
            runtime.submit_event(
                source="im", kind="message", thread_key="im:team-checkout", text=text, payload=payload
            )
        console.log("NOTE", "演示事件已投递；请在面板中审批生产配置变更")

    threading.Thread(target=feed, name="aoa-demo-feed", daemon=True).start()


def serve(settings: Settings, console: Console, demo: bool = False) -> None:
    world = DemoWorld(settings, healthy=False, overwrite=demo)
    runtime = Runtime(settings, console=console, metrics_provider=world.metrics)
    runtime.start()
    if demo:
        submit_demo_feed(runtime, console)
    server = DashboardServer(runtime, settings, console)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        console.log("NOTE", "收到中断，正在停止…")
    finally:
        runtime.stop()
