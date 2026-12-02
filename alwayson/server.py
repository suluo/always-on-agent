"""A dependency-free HTTP surface: webhooks in, dashboard and approvals out.

This is the "always-on" front door: external systems POST events and get a fast
acknowledgement; humans see what needs attention in one page. The runtime and the
SQLite database do the real work.
"""

from __future__ import annotations

import json
import mimetypes
import socketserver
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .config import Settings
from .console import Console
from .demo.world import DemoWorld
from .metrics import collect
from .metrics import lines as summary_lines
from .profiles import available_profiles
from .replay import build_replay, recent_events
from .runtime import Runtime
from .ui import (
    _decorate_worker,
    render_dashboard,
    render_events,
    render_outbox,
    render_overview,
    render_runtime,
    render_workers,
)
from .util import now_iso

MAX_BODY = 1_000_000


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
            def do_GET(self) -> None:
                path = urllib.parse.urlsplit(self.path).path
                try:
                    if path == "/":
                        self._html(render_dashboard(runtime, settings))
                    elif path == "/overview":
                        self._html(render_overview(runtime, settings))
                    elif path in ("/inbox", "/events"):
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        status = query.get("status", [None])[0] or None
                        source = query.get("source", [None])[0] or None
                        try:
                            offset = max(0, int(query.get("offset", ["0"])[0]))
                        except (TypeError, ValueError):
                            offset = 0
                        self._html(render_events(runtime.store, settings=settings, status=status, source=source, offset=offset))
                    elif path == "/outbox":
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        status = query.get("status", [None])[0] or None
                        self._html(render_outbox(runtime.store, settings=settings, status=status))
                    elif path == "/runtime":
                        self._html(render_runtime(runtime, settings=settings))
                    elif path.startswith("/assets/runtime-flow/"):
                        name = path.rsplit("/", 1)[-1]
                        if not name or name.startswith(".") or "/" in name or "\\" in name:
                            self._json({"error": "asset not found"}, 404)
                        else:
                            asset = Path(__file__).resolve().parent / "static" / "runtime-flow" / name
                            if asset.is_file():
                                ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
                                self._send(200, asset.read_bytes(), ctype)
                            else:
                                self._json({"error": "asset not found"}, 404)
                    elif path == "/assets/runtime.png" or path == "/assets/runtime-interaction.png":
                        asset = (Path(__file__).resolve().parents[1] / "docs" / "images" / path.rsplit("/", 1)[-1])
                        if asset.exists():
                            self._send(200, asset.read_bytes(), "image/png")
                        else:
                            self._json({"error": "asset not found"}, 404)
                    elif path == "/healthz":
                        self._json({"ok": True, "time": now_iso()})
                    elif path == "/api/workers":
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        status = query.get("status", [None])[0] or None
                        limit = max(1, min(500, int(query.get("limit", ["100"])[0])))
                        runtime_info = runtime.status().get("runtime") or {}
                        self._json({
                            "stats": runtime.store.worker_stats(),
                            "pool": {
                                "active_workers": len(runtime_info.get("busy_sessions") or []),
                                "pool_size": runtime_info.get("pool_size"),
                                "router_busy": runtime_info.get("router_busy"),
                            },
                            "workers": [
                                _decorate_worker(worker)
                                for worker in runtime.store.worker_sessions(status=status, limit=limit)
                            ],
                        })
                    elif path == "/api/runs":
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        try:
                            limit = max(1, min(200, int(query.get("limit", ["50"])[0])))
                        except (TypeError, ValueError):
                            limit = 50
                        self._json({"runs": runtime.store.recent_runs(limit)})
                    elif path == "/api/runtime/live":
                        self._json(runtime.store.live_runtime())
                    elif path == "/api/profiles":
                        self._json({"profiles": available_profiles()})
                    elif path == "/api/status":
                        self._json(runtime.status())
                    elif path == "/api/metrics":
                        self._json({"summary": summary_lines(runtime.store), "data": collect(runtime.store)})
                    elif path == "/workers":
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        status = query.get("status", [None])[0] or None
                        self._html(render_workers(runtime, settings=settings, status=status))
                    elif path == "/api/events":
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        status = query.get("status", [None])[0] or None
                        source = query.get("source", [None])[0] or None
                        limit = max(1, min(200, int(query.get("limit", ["50"])[0])))
                        self._json({
                            "stats": runtime.store.inbox_stats(),
                            "events": runtime.store.list_events(
                                status=status, source=source, limit=limit
                            ),
                        })
                    elif path == "/api/inbox":
                        self._json({
                            "stats": runtime.store.inbox_stats(),
                            "events": runtime.store.recent_events(50),
                        })
                    elif path == "/api/outbox":
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        status = query.get("status", [None])[0] or None
                        kind = query.get("kind", [None])[0] or None
                        try:
                            limit = max(1, min(200, int(query.get("limit", ["50"])[0])))
                        except (TypeError, ValueError):
                            limit = 50
                        self._json({
                            "stats": runtime.store.outbox_stats(),
                            "messages": runtime.store.list_messages(
                                status=status, kind=kind, limit=limit
                            ),
                        })
                    elif path == "/api/replay/events":
                        self._json({"events": recent_events(runtime.store, limit=40)})
                    elif path.startswith("/api/replay/events/"):
                        event_id = path.rsplit("/", 1)[-1]
                        replay = build_replay(runtime.store, event_id)
                        self._json(replay or {"error": "event not found"}, 200 if replay else 404)
                    elif path.startswith("/api/approvals/"):
                        approval_id = path.rsplit("/", 1)[-1]
                        approval = runtime.store.get_approval(approval_id)
                        self._json(approval or {"error": "not found"}, 200 if approval else 404)
                    else:
                        self._json({"error": "not found"}, 404)
                except Exception as exc:
                    console.log("NOTE", f"HTTP GET {path} 失败：{exc}")
                    self._json({"error": str(exc)}, 500)

            def do_POST(self) -> None:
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
                    elif path.startswith("/api/inbox/") or path.startswith("/api/outbox/"):
                        parts = path.strip("/").split("/")
                        is_form = (self.headers.get("Content-Type") or "").startswith(
                            "application/x-www-form-urlencoded"
                        )
                        if len(parts) == 4 and parts[0] == "api":
                            resource, item_id, action = parts[1], parts[2], parts[3]
                            if resource == "inbox" and action in ("wake", "requeue", "ignore"):
                                event = runtime.store.get_event(item_id)
                                if not event:
                                    self._json({"error": "event not found"}, 404)
                                    return
                                if action == "wake":
                                    changed = runtime.store.manual_requeue_event(item_id, force_wake=True)
                                elif action == "requeue":
                                    changed = runtime.store.manual_requeue_event(item_id, force_wake=False)
                                else:
                                    changed = runtime.store.manual_ignore_event(item_id, "manual:UI ignore")
                                if not changed:
                                    self._json({"error": "event is not in a manageable state"}, 409)
                                    return
                                if is_form:
                                    self._redirect("/inbox")
                                else:
                                    self._json({"ok": True, "event_id": item_id, "action": action})
                                return
                            if resource == "outbox" and action == "retry":
                                if not runtime.store.retry_message(item_id):
                                    self._json({"error": "message is not a dead letter"}, 409)
                                    return
                                if is_form:
                                    self._redirect("/outbox")
                                else:
                                    self._json({"ok": True, "message_id": item_id, "action": "retry"})
                                return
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
                            referer = self.headers.get("Referer") or ""
                            self._redirect("/outbox" if "/outbox" in referer else "/")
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
                "事件: POST /webhook/<source> · 审批: 面板按钮或 POST /api/approvals/<id>",
                "状态: GET /api/status · 指标: GET /api/metrics",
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
    runtime = Runtime(settings, console=console, metrics_provider=world.metrics, metrics_for=world.metrics_for)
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
