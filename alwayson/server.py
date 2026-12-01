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
from .metrics import collect
from .metrics import lines as summary_lines
from .runtime import Runtime
from .tools import DESKTOP_TOOLS, TOOLS
from .util import clip, now_iso, parse_iso, uj

MAX_BODY = 1_000_000


def _local_time(value: str | None) -> str:
    if not value:
        return "-"
    try:
        return parse_iso(value).astimezone().strftime("%H:%M:%S")
    except Exception:
        return value


def _age(value: str | None) -> str:
    if not value:
        return "-"
    try:
        seconds = max(0, int(time.time() - parse_iso(value).timestamp()))
    except Exception:
        return "-"
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    return f"{seconds // 3600}h ago"


def _worker_profile(worker: dict) -> dict:
    """Derive a display profile; this demo has one Worker class, not a profile registry."""
    mode = worker.get("task_mode") or "normal"
    subject = worker.get("task_subject") or ""
    thread = worker.get("thread_key") or ""
    desktop = subject in ("local-files", "local-system") or thread.startswith("mac:")
    restricted = []
    if desktop:
        tools = list(DESKTOP_TOOLS)
        if mode == "speculative":
            name, label = "speculative", "巡查"
            restricted = ["schedule_followup"]
        else:
            name, label = "desktop", "桌面"
    elif mode == "speculative":
        name, label, tools = "speculative", "巡查", list(TOOLS)
        restricted = ["apply_prod_config", "schedule_followup"]
    else:
        name, label, tools = "general", "通用", list(TOOLS)
    return {
        "name": name,
        "label": label,
        "tools": tools,
        "restricted": restricted,
        "desktop": desktop,
    }


def _decorate_worker(worker: dict) -> dict:
    decorated = dict(worker)
    decorated["profile"] = _worker_profile(worker)
    return decorated


def _worker_rows(workers: list[dict], busy_sessions: set[str], limit: int = 20) -> str:
    rows = []
    for worker in workers[:limit]:
        profile = _worker_profile(worker)
        effective = "running" if worker["id"] in busy_sessions else (worker.get("status") or "idle")
        capabilities = ", ".join(profile["tools"])
        restricted = (
            f"<br><small>受限：{html.escape(', '.join(profile['restricted']))}</small>"
            if profile["restricted"]
            else ""
        )
        task_title = worker.get("task_title") or "（无任务）"
        task_status = worker.get("task_status") or "-"
        progress = worker.get("task_progress") or worker.get("summary") or ""
        rows.append(
            f"""<tr>
              <td><code>{html.escape(worker['id'])}</code><br><small>{html.escape(worker.get('thread_key') or '-')}</small></td>
              <td><span class="chip {_status_class(effective)}">{html.escape(effective)}</span><br><small>{html.escape(worker.get('status') or '')}</small></td>
              <td><span class="chip muted">{html.escape(profile['label'])}</span> <small>{html.escape(profile['name'])}</small></td>
              <td>{html.escape(task_title)}<br><small>{html.escape(task_status)}</small></td>
              <td>{html.escape(clip(progress, 90))}</td>
              <td>{len(profile['tools'])} tools{restricted}</td>
              <td><small>{int(worker.get('run_count') or 0)} runs · {int(worker.get('steps_total') or 0)} steps<br>
                {int(worker.get('tokens_total') or 0)} tokens · {_age(worker.get('last_heartbeat'))}</small></td>
              <td><details><summary>能力</summary><div><small>{html.escape(capabilities)}</small></div>
                <div><small>id {html.escape(worker['id'])}</small></div></details></td>
            </tr>"""
        )
    if not rows:
        return '<p class="empty">还没有 Worker 会话。Router 派发任务后会创建独立的 Worker Session。</p>'
    return (
        "<table><thead><tr><th>Worker / 线程</th><th>状态</th><th>类型</th><th>任务</th>"
        "<th>进度</th><th>能力</th><th>运行</th><th>详情</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
    )


def _status_class(status: str) -> str:
    if status in ("done", "sent", "active", "approved"):
        return "ok"
    if status == "running":
        return "run"
    if status in ("waiting_approval", "pending", "queued", "claimed", "blocked", "proposed", "idle"):
        return "warn"
    if status in ("failed", "dead", "denied", "interrupted"):
        return "bad"
    return "muted"


EVENT_PAGE_CSS = """
  :root { --bg:#0f1117; --panel:#171a23; --line:#272c3a; --fg:#e7e9ef; --dim:#8b93a7; --ok:#3ecf8e; --warn:#e8b64c; --bad:#f16a6a; --accent:#7aa2f7; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--fg); font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif; }
  header { padding:22px 28px 8px; }
  h1 { font-size:20px; margin:0; }
  h1 a, header a { color:var(--accent); text-decoration:none; font-size:13px; }
  header .sub { color:var(--dim); font-size:12px; margin-top:5px; }
  main { padding:12px 28px 40px; max-width:1500px; margin:0 auto; }
  .bar { display:flex; gap:10px; flex-wrap:wrap; align-items:center; margin:10px 0 16px; }
  .chip { font-size:11px; border:1px solid var(--line); border-radius:999px; padding:3px 9px; color:var(--dim); text-decoration:none; }
  .chip.on { color:var(--fg); border-color:var(--accent); }
  .chip.ok { color:var(--ok); border-color:#245c43; }
  .chip.warn { color:var(--warn); border-color:#5c4a24; }
  .chip.bad { color:var(--bad); border-color:#5c2a2a; }
  .chip.muted { color:var(--dim); }
  .chip.run { color:var(--accent); border-color:#2e4a7a; }
  table { width:100%; border-collapse:collapse; background:var(--panel); border:1px solid var(--line); border-radius:10px; overflow:hidden; }
  th { text-align:left; font-weight:500; color:var(--dim); font-size:12px; padding:9px 11px; border-bottom:1px solid var(--line); }
  td { padding:9px 11px; border-bottom:1px solid var(--line); vertical-align:top; font-size:12.5px; }
  tr:last-child td { border-bottom:none; }
  small { color:var(--dim); }
  code { font:11.5px ui-monospace,SFMono-Regular,Menlo,monospace; color:var(--accent); }
  pre { white-space:pre-wrap; word-break:break-word; background:#0b0d12; border:1px solid var(--line); border-radius:6px; padding:8px; color:#cbd5e1; font-size:11.5px; }
  details summary { cursor:pointer; color:var(--accent); font-size:11.5px; }
  .empty { color:var(--dim); border:1px dashed var(--line); border-radius:10px; padding:16px; }
  .pager { display:flex; gap:12px; margin-top:14px; font-size:12px; }
  .pager a { color:var(--accent); text-decoration:none; }
"""


def _events_url(status: str | None, source: str | None, offset: int = 0) -> str:
    params = {}
    if status:
        params["status"] = status
    if source:
        params["source"] = source
    if offset:
        params["offset"] = str(offset)
    return "/events" + (("?" + urllib.parse.urlencode(params)) if params else "")


def render_events(
    store,
    *,
    status: str | None = None,
    source: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> str:
    stats = store.inbox_stats()
    sources = store.event_source_counts()
    total = store.count_events_matching(status=status, source=source)
    events = store.list_events(status=status, source=source, limit=limit, offset=offset)

    def chip(label: str, active: bool, href: str, tone: str = "") -> str:
        classes = "chip" + (f" {tone}" if tone else "") + (" on" if active else "")
        return f'<a class="{classes}" href="{html.escape(href)}">{html.escape(label)}</a>'

    status_filters = [("全部", None)] + [
        (name, name) for name in ("queued", "claimed", "done", "filtered", "digested", "ignored", "failed", "dead")
    ]
    status_bar = "".join(
        chip(label, status == value, _events_url(value, source), _status_class(value or ""))
        for label, value in status_filters
    )
    source_bar = chip("全部来源", source is None, _events_url(status, None))
    source_bar += "".join(
        chip(f"{name} {count}", source == name, _events_url(status, name), "muted")
        for name, count in sources.items()
    )

    rows = []
    for event in events:
        value = float(event.get("value_score") or 0)
        reason = event.get("value_reason") or event.get("filter_reason") or ""
        payload = uj(event.get("payload"), {}) or {}
        detail_bits = [
            f"<div><b>id</b> <code>{html.escape(event['id'])}</code></div>",
            f"<div><b>kind</b> {html.escape(event.get('kind') or '-')} · <b>thread</b> {html.escape(event.get('thread_key') or '-')} · <b>subject</b> {html.escape(event.get('subject') or '-')}</div>",
        ]
        if event.get("digest_id"):
            detail_bits.append(f"<div><b>digest</b> <code>{html.escape(event['digest_id'])}</code></div>")
        detail_bits.append(f"<pre>{html.escape(json.dumps(payload, ensure_ascii=False, indent=2))}</pre>")
        full_text = f"<pre>{html.escape(event.get('text') or '')}</pre>"
        rows.append(
            f"""<tr>
              <td><small>{_local_time(event.get('created_at'))}</small><br><small>{html.escape(event.get('source') or '')}</small></td>
              <td><span class="chip {_status_class(event.get('status') or '')}">{html.escape(event.get('status') or '')}</span><br><small>{html.escape(event.get('kind') or '')}</small></td>
              <td><small>{html.escape(event.get('thread_key') or '-')}</small><br><small>{html.escape(event.get('subject') or '-')}</small></td>
              <td>{value:.2f}<br><small>{html.escape(clip(reason, 90))}</small></td>
              <td>{html.escape(clip(event.get('text') or '', 180))}
                <details><summary>详情</summary>{full_text}{''.join(detail_bits)}</details>
              </td>
            </tr>"""
        )
    table = (
        "<table><thead><tr><th>时间 / 来源</th><th>状态 / 类型</th><th>线程 / 主题</th>"
        "<th>价值 / 原因</th><th>内容</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table>"
        if rows
        else '<p class="empty">还没有收到事件。新文件、系统告警、Webhook 或人工审批结果都会出现在这里。</p>'
    )

    start = offset + 1 if total else 0
    end = min(offset + limit, total)
    pager = f'<div class="pager"><span>显示 {start}–{end} / {total}</span>'
    if offset > 0:
        pager += f'<a href="{html.escape(_events_url(status, source, max(0, offset - limit)))}">← 上一页</a>'
    if offset + limit < total:
        pager += f'<a href="{html.escape(_events_url(status, source, offset + limit))}">下一页 →</a>'
    pager += "</div>"

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>alwayson · 收到的事件</title>
<style>{EVENT_PAGE_CSS}</style></head><body>
<header>
  <h1>收到的事件 <a href="/">← 返回面板</a> · <a href="/api/inbox">/api/inbox</a></h1>
  <div class="sub">事件总数 {stats['total']} · 待处理 {stats['queued']} · 规则丢弃 {stats['filtered_rule']} · 价值丢弃 {stats['filtered_value']} · 摘要 {stats['digested']} · 已完成 {stats['done']}</div>
</header>
<main>
  <div class="bar">{status_bar}</div>
  <div class="bar">{source_bar}</div>
  {table}
  {pager}
</main>
</body></html>"""


def render_workers(runtime: Runtime, *, status: str | None = None) -> str:
    store = runtime.store
    stats = store.worker_stats()
    runtime_info = runtime.status().get("runtime") or {}
    busy = set(runtime_info.get("busy_sessions") or [])
    workers = store.worker_sessions(status=status, limit=200)

    def chip(label: str, value: str | None, active: bool) -> str:
        href = "/workers" + (f"?status={urllib.parse.quote(value)}" if value else "")
        tone = _status_class(value or "")
        return f'<a class="chip {tone}{" on" if active else ""}" href="{href}">{html.escape(label)} {stats.get(value or "", stats["total"]) if value else stats["total"]}</a>'

    filters = [("全部", None), ("运行中", "running"), ("等审批", "waiting_approval"), ("空闲", "idle")]
    filter_bar = "".join(chip(label, value, status == value) for label, value in filters)
    table = _worker_rows(workers, busy, limit=200)
    profile_counts = {}
    for worker in store.worker_sessions(limit=500):
        name = _worker_profile(worker)["label"]
        profile_counts[name] = profile_counts.get(name, 0) + 1
    profile_text = " · ".join(f"{html.escape(k)} {v}" for k, v in profile_counts.items()) or "暂无"

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>alwayson · Workers</title>
<style>{EVENT_PAGE_CSS}</style></head><body>
<header>
  <h1>Workers / 执行会话 <a href="/">← 返回面板</a> · <a href="/api/workers">/api/workers</a></h1>
  <div class="sub">worker sessions {stats['total']} · running {stats['running']} · waiting_approval {stats['waiting_approval']} · idle {stats['idle']} · run pool {runtime_info.get('active_workers', 0)}/{runtime_info.get('pool_size', 0)} · Router {'busy' if runtime_info.get('router_busy') else 'idle'}</div>
</header>
<main>
  <div class="bar">{filter_bar}</div>
  <div class="bar">当前类型：{profile_text}　<span>单一 Worker 类；桌面是通用的子集，巡查与通用重叠但限制高风险工具。</span></div>
  {table}
</main>
</body></html>"""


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
    runtime_info = snapshot.get("runtime") or {}
    busy_sessions = set(runtime_info.get("busy_sessions") or [])
    worker_stats = snapshot.get("worker_stats") or {}
    workers = snapshot.get("workers") or []
    cards = [
        ("已接收事件", counts["events"], "ok"),
        ("收件箱待处理", inbox.get("queued", counts["queued"]), "warn" if inbox.get("queued") else "muted"),
        ("价值丢弃", inbox.get("filtered_value", 0), "muted"),
        ("摘要事件", inbox.get("digested", 0), "muted"),
        ("待投递", outbox.get("pending", counts["pending_messages"]), "warn" if outbox.get("pending") else "muted"),
        ("活跃任务", counts["tasks_active"], "warn"),
        (
            "Worker 占用",
            f"{runtime_info.get('active_workers', 0)}/{runtime_info.get('pool_size', settings.workers)}",
            "ok" if runtime_info.get("active_workers") else "muted",
        ),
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
    sources = snapshot.get("event_sources") or {}
    source_summary = (
        "<div class='bar'>来源："
        + (" · ".join(f"{html.escape(name)} {count}" for name, count in sources.items()) or "暂无")
        + "　<a href='/events'>查看全部事件与详情 →</a></div>"
        if sources
        else ""
    )
    outbox_summary = (
        f"<p class='empty'>发件箱：待投递 <b>{outbox.get('pending', 0)}</b> · 已发送 <b>{outbox.get('sent', 0)}</b> · "
        f"摘要 <b>{outbox.get('digests', 0)}</b> · 审批卡 <b>{outbox.get('approvals', 0)}</b> · "
        f"死信 <b>{outbox.get('dead', 0)}</b></p>"
    )

    worker_table = _worker_rows(workers, busy_sessions, limit=10)
    worker_bar = (
        f"run pool <b>{runtime_info.get('active_workers', 0)}/{runtime_info.get('pool_size', settings.workers)}</b>"
        f" · Router <b>{'busy' if runtime_info.get('router_busy') else 'idle'}</b>"
        f" · 运行中 <b>{worker_stats.get('running', 0)}</b>"
        f" · 等审批 <b>{worker_stats.get('waiting_approval', 0)}</b>"
        f" · 空闲 <b>{worker_stats.get('idle', 0)}</b>"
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
  .chip.run {{ color:var(--accent); border-color:#2e4a7a; }}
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
  h2 .more {{ float:right; font-size:11px; color:var(--accent); text-decoration:none; text-transform:none; letter-spacing:0; }}
  .bar {{ color:var(--dim); font-size:12px; padding:8px 12px; background:var(--panel); border:1px solid var(--line); border-radius:8px; margin-bottom:10px; }}
  .bar a {{ color:var(--accent); text-decoration:none; margin-left:8px; }}
</style></head><body>
<header>
  <h1>alwayson</h1>
  <span class="sub">{html.escape(settings.llm)} · {html.escape(settings.model if settings.llm != 'mock' else 'offline simulator')} · speed x{settings.speed:g} · {html.escape(str(settings.home))}</span>
</header>
<main>
  <div class="cards">{metrics_html}</div>

  <section><h2>收到的事件 / Inbox <a class="more" href="/events">查看全部 →</a></h2>{source_summary}{event_table}</section>
  <section><h2>需要你处理</h2>{approval_table}</section>
  <section><h2>Workers / 执行会话 <a class="more" href="/workers">查看全部 →</a></h2>
    <div class="bar">{worker_bar}　<span>Worker 是持久 Session，不是独立进程；类型由任务派生，能力可重叠。</span></div>
    {worker_table}
  </section>
  <section><h2>任务</h2>{task_table}</section>
  <section><h2>发件箱 / 投递管理</h2>{outbox_summary}<div class="messages">{message_rows or '<p class="empty">暂无消息。</p>'}</div></section>
</main>
<footer>
  自动刷新 3s · <a href="/api/status">/api/status</a> · <a href="/api/metrics">/api/metrics</a> ·
  webhook: <code>POST /webhook/&lt;source&gt;</code> · <a href="/events">/events 事件流</a> · <a href="/workers">/workers 执行会话</a> · <a href="/api/inbox">/api/inbox</a> · <a href="/api/outbox">/api/outbox</a> · 页面只在 127.0.0.1 上服务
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
            def do_GET(self) -> None:
                path = urllib.parse.urlsplit(self.path).path
                try:
                    if path == "/":
                        self._html(render_dashboard(runtime, settings))
                    elif path == "/events":
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        status = query.get("status", [None])[0] or None
                        source = query.get("source", [None])[0] or None
                        try:
                            offset = max(0, int(query.get("offset", ["0"])[0]))
                        except (TypeError, ValueError):
                            offset = 0
                        self._html(render_events(runtime.store, status=status, source=source, offset=offset))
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
                    elif path == "/api/status":
                        self._json(runtime.status())
                    elif path == "/api/metrics":
                        self._json({"summary": summary_lines(runtime.store), "data": collect(runtime.store)})
                    elif path == "/workers":
                        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                        status = query.get("status", [None])[0] or None
                        self._html(render_workers(runtime, status=status))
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
