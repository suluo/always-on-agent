"""Server-rendered operations console.

The UI is deliberately dependency-free: CSS is inlined, there is no JavaScript,
and every dynamic value is escaped before it reaches the page. Dashboard,
event-ledger and worker pages share one shell so the console feels like one
product rather than three separate debug screens.
"""

from __future__ import annotations

import html
import json
import urllib.parse

from .config import Settings
from .metrics import collect
from .runtime import Runtime
from .tools import DESKTOP_TOOLS, TOOLS
from .util import clip, parse_iso, uj

BASE_CSS = """
:root {
  color-scheme: dark;
  --bg: #090c12;
  --bg-soft: #0d111a;
  --panel: #111722;
  --panel-2: #151c29;
  --line: #242d3d;
  --line-soft: #1a2230;
  --text: #edf1f8;
  --muted: #8b96ab;
  --faint: #5d687b;
  --blue: #7aa2f7;
  --cyan: #64d8e8;
  --green: #5ee1a0;
  --amber: #f1c45b;
  --red: #ff7b7b;
  --purple: #c49bff;
  --radius: 14px;
}
* { box-sizing: border-box; }
html, body { margin: 0; min-height: 100%; }
body {
  background:
    radial-gradient(1000px 560px at 8% -10%, rgba(122, 162, 247, .12), transparent 62%),
    radial-gradient(760px 460px at 100% 0%, rgba(100, 216, 232, .06), transparent 60%),
    var(--bg);
  color: var(--text);
  font: 14px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", sans-serif;
  -webkit-font-smoothing: antialiased;
}
a { color: var(--blue); text-decoration: none; }
a:hover { color: #a9c4ff; }
button, input { font: inherit; }
button { cursor: pointer; }
code, .mono { font-family: "SFMono-Regular", Menlo, Consolas, monospace; }
.shell { display: grid; grid-template-columns: 232px minmax(0, 1fr); min-height: 100vh; }
.sidebar {
  position: sticky; top: 0; height: 100vh; padding: 22px 16px;
  display: flex; flex-direction: column; gap: 24px;
  background: linear-gradient(180deg, rgba(15, 20, 30, .96), rgba(9, 12, 18, .98));
  border-right: 1px solid var(--line-soft);
}
.brand { display: flex; align-items: center; gap: 11px; color: var(--text); }
.brand:hover { color: var(--text); }
.brand-mark {
  width: 32px; height: 32px; border: 1px solid rgba(94, 225, 160, .34);
  border-radius: 50%; display: grid; place-items: center; position: relative;
  box-shadow: 0 0 24px rgba(94, 225, 160, .10);
}
.brand-mark::before {
  content: ""; width: 9px; height: 9px; border-radius: 50%;
  background: var(--green); box-shadow: 0 0 12px var(--green);
}
.brand-mark::after {
  content: ""; position: absolute; inset: 5px; border: 1px solid rgba(122, 162, 247, .28);
  border-radius: 50%;
}
.brand-text { display: flex; flex-direction: column; line-height: 1.15; }
.brand-text strong { font-size: 15px; letter-spacing: .2px; }
.brand-text small { color: var(--faint); font-size: 9px; letter-spacing: 1.6px; text-transform: uppercase; margin-top: 4px; }
.nav-label { color: var(--faint); font-size: 9px; letter-spacing: 1.7px; text-transform: uppercase; padding: 0 10px; }
.nav { display: flex; flex-direction: column; gap: 4px; margin-top: -12px; }
.nav-link {
  position: relative; display: flex; align-items: center; gap: 10px;
  padding: 9px 11px; border-radius: 9px; color: var(--muted); font-size: 13px;
  border: 1px solid transparent;
}
.nav-link small { margin-left: auto; color: var(--faint); font-size: 9px; letter-spacing: .8px; text-transform: uppercase; }
.nav-link:hover { color: var(--text); background: rgba(255, 255, 255, .025); }
.nav-link.active { color: var(--text); background: rgba(122, 162, 247, .10); border-color: rgba(122, 162, 247, .18); }
.nav-link.active::before {
  content: ""; position: absolute; left: -1px; top: 9px; bottom: 9px; width: 2px;
  background: var(--blue); border-radius: 2px; box-shadow: 0 0 10px var(--blue);
}
.nav-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--faint); }
.nav-link.active .nav-dot { background: var(--blue); box-shadow: 0 0 9px var(--blue); }
.sidebar-foot { margin-top: auto; display: flex; flex-direction: column; gap: 9px; padding: 14px 11px 0; border-top: 1px solid var(--line-soft); }
.foot-row { display: flex; justify-content: space-between; gap: 10px; color: var(--faint); font-size: 11px; }
.foot-row span:last-child { color: var(--muted); text-align: right; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 116px; }
.online { color: var(--green) !important; }
.sidebar-foot .api-link { color: var(--blue); font-size: 11px; margin-top: 3px; }
.main { min-width: 0; min-height: 100vh; display: flex; flex-direction: column; }
.topbar {
  position: sticky; top: 0; z-index: 20; padding: 18px 32px 15px;
  display: flex; align-items: flex-start; justify-content: space-between; gap: 18px;
  background: rgba(9, 12, 18, .82); border-bottom: 1px solid var(--line-soft);
  backdrop-filter: blur(16px); -webkit-backdrop-filter: blur(16px);
}
.topbar h1 { margin: 2px 0 2px; font-size: 21px; letter-spacing: -.2px; font-weight: 650; }
.topbar p { margin: 0; color: var(--muted); font-size: 12px; }
.eyebrow { color: var(--faint); font-size: 9px; letter-spacing: 1.6px; text-transform: uppercase; }
.top-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.live { display: inline-flex; align-items: center; gap: 7px; color: var(--green); font-size: 10px; letter-spacing: 1.2px; text-transform: uppercase; border: 1px solid rgba(94, 225, 160, .22); background: rgba(94, 225, 160, .06); padding: 5px 9px; border-radius: 999px; }
.live i { width: 5px; height: 5px; border-radius: 50%; background: var(--green); box-shadow: 0 0 9px var(--green); animation: breathe 2.4s ease-in-out infinite; }
@keyframes breathe { 0%, 100% { opacity: 1; } 50% { opacity: .35; } }
.top-pill { color: var(--muted); font-size: 10.5px; border: 1px solid var(--line); background: rgba(255, 255, 255, .02); padding: 5px 9px; border-radius: 7px; }
.ghost { color: var(--muted); font-size: 11px; border: 1px solid var(--line); border-radius: 7px; padding: 5px 9px; background: transparent; }
.ghost:hover { color: var(--text); border-color: rgba(122, 162, 247, .45); }
.content { width: 100%; max-width: 1480px; margin: 0 auto; padding: 26px 32px 52px; flex: 1 0 auto; }
.stat-grid { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 11px; }
.stat {
  position: relative; overflow: hidden; padding: 14px 15px 13px;
  background: linear-gradient(160deg, rgba(21, 28, 41, .92), rgba(14, 19, 28, .92));
  border: 1px solid var(--line); border-radius: var(--radius);
}
.stat::before { content: ""; position: absolute; left: 0; right: 0; top: 0; height: 2px; background: var(--tone, var(--blue)); opacity: .9; }
.stat-label { color: var(--muted); font-size: 11px; display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.stat-label .mark { width: 5px; height: 5px; border-radius: 50%; background: var(--tone, var(--blue)); box-shadow: 0 0 9px var(--tone, var(--blue)); }
.stat-num { margin: 7px 0 3px; font-size: 27px; line-height: 1; font-weight: 650; letter-spacing: -.7px; font-variant-numeric: tabular-nums; }
.stat-hint { color: var(--faint); font-size: 10.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.strip { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; margin-top: 13px; padding: 10px 13px; color: var(--muted); font-size: 11px; border: 1px solid var(--line-soft); border-radius: 10px; background: rgba(255, 255, 255, .018); }
.strip b { color: var(--text); font-weight: 550; }
.strip .sep { width: 1px; height: 11px; background: var(--line); }
.strip .end { margin-left: auto; color: var(--faint); }
.dot { display: inline-block; width: 5px; height: 5px; border-radius: 50%; background: var(--green); margin-right: 5px; box-shadow: 0 0 8px var(--green); }
.dot.amber { background: var(--amber); box-shadow: 0 0 8px var(--amber); }
.notice {
  display: flex; align-items: center; gap: 12px; margin-top: 16px; padding: 12px 14px;
  border: 1px solid rgba(241, 196, 91, .26); background: linear-gradient(90deg, rgba(241, 196, 91, .10), rgba(241, 196, 91, .03));
  border-radius: 11px; color: #f6dda4; font-size: 12px;
}
.notice .notice-mark { width: 21px; height: 21px; border-radius: 50%; display: grid; place-items: center; background: rgba(241, 196, 91, .16); color: var(--amber); font-weight: 700; font-size: 11px; }
.notice strong { color: #ffe6ae; font-weight: 600; }
.notice > span:not(.notice-mark):not(.notice-link) { min-width: 0; flex: 1 1 220px; overflow-wrap: anywhere; }
.notice .notice-link { margin-left: auto; white-space: nowrap; font-size: 11px; color: var(--amber); }
.section { margin-top: 26px; }
.section-head { display: flex; align-items: baseline; gap: 10px; margin: 0 2px 10px; }
.section-head h2 { margin: 0; font-size: 12px; font-weight: 600; letter-spacing: 1.1px; text-transform: uppercase; color: var(--muted); }
.count { color: var(--faint); font-size: 10px; border: 1px solid var(--line); border-radius: 999px; padding: 1px 7px; }
.section-head .hint { color: var(--faint); font-size: 10.5px; }
.section-head .more { margin-left: auto; font-size: 11px; color: var(--blue); }
.panel { background: linear-gradient(160deg, rgba(18, 24, 35, .94), rgba(13, 18, 27, .94)); border: 1px solid var(--line); border-radius: var(--radius); overflow: hidden; }
.table-wrap { overflow: auto; -webkit-overflow-scrolling: touch; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-weight: 500; color: var(--faint); font-size: 9.5px; letter-spacing: 1px; text-transform: uppercase; padding: 11px 14px; border-bottom: 1px solid var(--line); white-space: nowrap; background: rgba(255, 255, 255, .012); }
td { padding: 11px 14px; border-bottom: 1px solid var(--line-soft); vertical-align: top; font-size: 12px; }
tr:last-child td { border-bottom: none; }
tbody tr { transition: background .12s ease; }
tbody tr:hover { background: rgba(255, 255, 255, .022); }
td .sub { display: block; color: var(--faint); font-size: 10px; margin-top: 2px; }
td .sub.mono { font-family: "SFMono-Regular", Menlo, monospace; }
.chip { display: inline-flex; align-items: center; gap: 4px; border: 1px solid var(--line); border-radius: 999px; padding: 2px 8px; color: var(--muted); font-size: 9.5px; line-height: 1.5; white-space: nowrap; vertical-align: middle; }
.chip i { width: 4px; height: 4px; border-radius: 50%; background: currentColor; box-shadow: 0 0 6px currentColor; }
.chip.ok { color: var(--green); border-color: rgba(94, 225, 160, .22); background: rgba(94, 225, 160, .05); }
.chip.warn { color: var(--amber); border-color: rgba(241, 196, 91, .24); background: rgba(241, 196, 91, .05); }
.chip.bad { color: var(--red); border-color: rgba(255, 123, 123, .24); background: rgba(255, 123, 123, .05); }
.chip.run { color: var(--cyan); border-color: rgba(100, 216, 232, .24); background: rgba(100, 216, 232, .05); }
.chip.muted { color: var(--faint); }
.chip.on { color: var(--text); border-color: rgba(122, 162, 247, .55); background: rgba(122, 162, 247, .12); }
.type { color: var(--muted); border-color: var(--line); background: rgba(255, 255, 255, .015); }
.type.general { color: #a9c4ff; border-color: rgba(122, 162, 247, .25); }
.type.desktop { color: #8ce9c4; border-color: rgba(94, 225, 160, .22); }
.type.speculative { color: #d6b6ff; border-color: rgba(196, 155, 255, .22); }
.val { color: var(--text); font-variant-numeric: tabular-nums; }
.text { color: #cbd4e3; }
.text .faint { color: var(--faint); }
.mono { font-size: 10.5px; color: var(--blue); }
.small { color: var(--faint); font-size: 10px; }
.empty { display: flex; align-items: flex-start; gap: 11px; padding: 20px 16px; color: var(--muted); }
.empty .empty-mark { width: 25px; height: 25px; border-radius: 50%; border: 1px solid var(--line); display: grid; place-items: center; color: var(--faint); font-size: 12px; flex: 0 0 auto; }
.empty strong { display: block; color: var(--text); font-size: 12px; font-weight: 550; }
.empty p { margin: 3px 0 0; color: var(--faint); font-size: 10.5px; }
.empty.ok .empty-mark { color: var(--green); border-color: rgba(94, 225, 160, .22); }
.empty.ok strong { color: #b8f4d8; }
.two-col { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(320px, .8fr); gap: 20px; align-items: start; }
.two-col.equal { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.filters { padding: 12px 14px; border-bottom: 1px solid var(--line); display: flex; flex-wrap: wrap; gap: 9px 18px; align-items: center; }
.filter-label { color: var(--faint); font-size: 9px; letter-spacing: 1.1px; text-transform: uppercase; margin-right: 2px; }
.filter-group { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }
.filters .chip { cursor: pointer; }
.pager { display: flex; align-items: center; gap: 14px; padding: 11px 14px; border-top: 1px solid var(--line); color: var(--faint); font-size: 10.5px; }
.pager .next { margin-left: auto; }
.actions { display: flex; gap: 5px; flex-wrap: wrap; }
.approval-cards { display: none; }
.approval-card { border: 1px solid var(--line); background: var(--panel-2); border-radius: 10px; padding: 12px; }
.approval-card-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
.approval-card-tool { color: var(--text); font-size: 12px; font-weight: 600; }
.approval-card-reason { color: var(--muted); font-size: 11px; margin-top: 3px; }
.approval-card .detail { margin-top: 7px; }
.approval-card .actions { margin-top: 10px; }
.btn { border: 1px solid var(--line); background: rgba(255, 255, 255, .02); color: var(--muted); border-radius: 7px; padding: 4px 9px; font-size: 10.5px; }
.btn:hover { color: var(--text); border-color: rgba(122, 162, 247, .45); }
.btn.approve { color: var(--green); border-color: rgba(94, 225, 160, .28); background: rgba(94, 225, 160, .06); }
.btn.deny { color: var(--red); border-color: rgba(255, 123, 123, .25); background: rgba(255, 123, 123, .05); }
.meter { height: 4px; background: var(--line-soft); border-radius: 99px; overflow: hidden; min-width: 80px; }
.meter span { display: block; height: 100%; background: linear-gradient(90deg, var(--cyan), var(--green)); border-radius: inherit; }
.pool { display: flex; align-items: center; gap: 9px; color: var(--faint); font-size: 10.5px; }
.pool .meter { flex: 1; max-width: 170px; }
.messages { display: flex; flex-direction: column; }
.msg { padding: 12px 14px; border-bottom: 1px solid var(--line-soft); }
.msg:last-child { border-bottom: none; }
.msg-head { display: flex; align-items: center; gap: 7px; color: var(--faint); font-size: 9.5px; margin-bottom: 5px; flex-wrap: wrap; }
.msg-text { color: #cbd4e3; font-size: 11.5px; line-height: 1.55; }
.detail summary { cursor: pointer; color: var(--blue); font-size: 10px; list-style: none; }
.detail summary::-webkit-details-marker { display: none; }
.detail summary::before { content: "+ "; }
.detail[open] summary::before { content: "− "; }
.detail pre { white-space: pre-wrap; word-break: break-word; margin: 7px 0 0; padding: 9px; background: #0a0e15; border: 1px solid var(--line); border-radius: 7px; color: #b9c5d8; font: 10.5px/1.5 "SFMono-Regular", Menlo, monospace; max-height: 240px; overflow: auto; }
.detail .kv { color: var(--faint); font-size: 10px; margin-top: 5px; }
.footer { width: 100%; max-width: 1480px; margin: 0 auto; padding: 0 32px 32px; color: var(--faint); font-size: 10px; display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.footer a { color: var(--muted); }
.footer a:hover { color: var(--blue); }
.four { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.head-actions { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
@media (max-width: 1240px) {
  .stat-grid { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .two-col { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 900px) {
  .shell { display: block; }
  .sidebar { position: static; height: auto; padding: 14px 16px; gap: 12px; border-right: none; border-bottom: 1px solid var(--line-soft); }
  .nav { flex-direction: row; margin-top: 0; gap: 5px; overflow-x: auto; }
  .nav-link { flex: 0 0 auto; }
  .nav-link small { display: none; }
  .nav-label, .sidebar-foot { display: none; }
  .topbar { padding: 15px 18px; position: static; }
  .content { padding: 18px 16px 36px; }
  .stat-grid, .four { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .topbar h1 { font-size: 18px; }
  .top-actions { justify-content: flex-start; }
  .notice { align-items: flex-start; flex-wrap: wrap; }
  .notice .notice-link { display: block; width: 100%; margin: 4px 0 0 33px; }
  .approval-table td:last-child, .approval-table th:last-child {
    position: sticky; right: 0; z-index: 2; background: var(--panel);
    box-shadow: -10px 0 14px rgba(9, 12, 18, .8);
  }
  .approval-table th:last-child { background: #141a25; }
  .footer { padding: 0 16px 24px; }
}
@media (max-width: 700px) {
  .approval-cards { display: flex; flex-direction: column; gap: 9px; padding: 12px; }
  .approval-table-wrap { display: none; }
}
@media (max-width: 520px) {
  .stat-grid, .four { grid-template-columns: 1fr 1fr; gap: 8px; }
  .notice { gap: 6px 8px; padding: 11px 12px; }
  .notice .notice-mark { display: none; }
  .notice > span:not(.notice-mark):not(.notice-link) { flex: 1 1 100%; width: 100%; }
  .notice .notice-link { width: auto; margin: 2px 0 0; }
  .stat { padding: 11px 12px; }
  .stat-num { font-size: 22px; }
  .topbar { flex-direction: column; gap: 9px; }
  .top-actions { width: 100%; }
  .top-pill { display: none; }
  .content { padding: 14px 10px 28px; }
  .footer { padding: 0 12px 22px; }
  td, th { padding: 9px 10px; }
}
"""

_STATUS_LABELS = {
    "queued": "排队",
    "claimed": "已领取",
    "done": "完成",
    "filtered": "已过滤",
    "digested": "已摘要",
    "ignored": "已忽略",
    "failed": "失败",
    "dead": "死信",
    "running": "运行中",
    "idle": "空闲",
    "waiting_approval": "等审批",
    "pending": "待投递",
    "sending": "投递中",
    "sent": "已发送",
    "approved": "已批准",
    "denied": "已拒绝",
    "active": "进行中",
    "silent": "静默完成",
    "open": "待处理",
    "blocked": "阻塞",
    "interrupted": "已中断",
    "proposed": "有建议",
}
_STATUS_TONES = {
    "done": "ok",
    "sent": "ok",
    "active": "ok",
    "approved": "ok",
    "silent": "ok",
    "running": "run",
    "waiting_approval": "warn",
    "pending": "warn",
    "queued": "warn",
    "claimed": "warn",
    "blocked": "warn",
    "proposed": "warn",
    "failed": "bad",
    "dead": "bad",
    "denied": "bad",
    "interrupted": "bad",
}
_MESSAGE_KINDS = {
    "report": "报告",
    "approval_card": "审批卡",
    "digest": "摘要",
    "question": "提问",
    "escalation": "升级",
}


def _esc(value) -> str:
    return html.escape(str(value if value is not None else ""))


def _local_time(value: str | None) -> str:
    if not value:
        return "-"
    try:
        return parse_iso(value).astimezone().strftime("%H:%M:%S")
    except Exception:
        return str(value)


def _age(value: str | None) -> str:
    if not value:
        return "-"
    try:
        from datetime import datetime, timezone

        seconds = max(0, int((datetime.now(timezone.utc) - parse_iso(value)).total_seconds()))
    except Exception:
        return "-"
    if seconds < 60:
        return f"{seconds}s ago"
    if seconds < 3600:
        return f"{seconds // 60}m ago"
    return f"{seconds // 3600}h ago"


def _status_chip(status: str | None, label: str | None = None) -> str:
    value = status or "-"
    return (
        f'<span class="chip {_STATUS_TONES.get(value, "muted")}" title="{_esc(value)}">'
        f"<i></i>{_esc(label or _STATUS_LABELS.get(value, value))}</span>"
    )


def _type_chip(profile: dict) -> str:
    name = profile.get("name", "general")
    label = profile.get("label", name)
    return f'<span class="chip type {_esc(name)}"><i></i>{_esc(label)}</span>'


def _worker_profile(worker: dict) -> dict:
    """Derive the display profile; the demo has one Worker class, not a registry."""
    mode = worker.get("task_mode") or "normal"
    subject = worker.get("task_subject") or ""
    thread = worker.get("thread_key") or ""
    desktop = subject in ("local-files", "local-system") or thread.startswith("mac:")
    restricted: list[str] = []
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


def _stat(label: str, value, hint: str, tone: str) -> str:
    return (
        f'<div class="stat" style="--tone:var(--{tone})">'
        f'<div class="stat-label"><span>{_esc(label)}</span><i class="mark"></i></div>'
        f'<div class="stat-num">{_esc(value)}</div><div class="stat-hint">{_esc(hint)}</div></div>'
    )


def _empty(title: str, hint: str = "", tone: str = "") -> str:
    return (
        f'<div class="empty {tone}"><div class="empty-mark">◌</div><div>'
        f"<strong>{_esc(title)}</strong><p>{_esc(hint)}</p></div></div>"
    )


def _section_head(title: str, *, count=None, href: str | None = None, hint: str = "") -> str:
    count_html = f'<span class="count">{_esc(count)}</span>' if count is not None else ""
    hint_html = f'<span class="hint">{_esc(hint)}</span>' if hint else ""
    link = f'<a class="more" href="{_esc(href)}">查看全部 →</a>' if href else ""
    return f'<div class="section-head"><h2>{_esc(title)}</h2>{count_html}{hint_html}{link}</div>'


def _page_shell(
    *,
    title: str,
    subtitle: str,
    active: str,
    body: str,
    settings: Settings | None = None,
    refresh: int | None = None,
) -> str:
    nav_items = [
        ("overview", "总览", "/", "OVERVIEW"),
        ("events", "事件流", "/events", "INBOX"),
        ("workers", "Workers", "/workers", "EXECUTION"),
    ]
    nav_parts = []
    for key, label, href, tag in nav_items:
        current = " active" if key == active else ""
        aria = ' aria-current="page"' if key == active else ""
        nav_parts.append(
            f'<a class="nav-link{current}" href="{href}"{aria}>'
            f'<span class="nav-dot"></span>{_esc(label)}<small>{tag}</small></a>'
        )
    nav = "".join(nav_parts)
    llm = getattr(settings, "llm", "-") if settings else "-"
    model = getattr(settings, "model", "") if settings else ""
    model_label = "offline simulator" if llm == "mock" else (model or llm)
    home = getattr(settings, "home", None) if settings else None
    home_label = getattr(home, "name", "-") if home is not None else "-"
    refresh_meta = ""
    refresh_script = ""
    if refresh:
        refresh_script = (
            "<script>(function(){const delay="
            + str(int(refresh) * 1000)
            + ";setInterval(function(){if(document.hidden||window.scrollY>8)"
            "{return;}if(document.querySelector('details[open],input:focus,textarea:focus,select:focus'))"
            "{return;}location.reload();},delay);})();</script>"
        )
    eyebrow = {"overview": "CONTROL PLANE", "events": "INBOX", "workers": "EXECUTION"}.get(
        active, "CONSOLE"
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{refresh_meta}
<title>alwayson · {_esc(title)}</title>
<style>{BASE_CSS}</style></head>
<body><div class="shell">
  <aside class="sidebar">
    <a class="brand" href="/">
      <span class="brand-mark"></span>
      <span class="brand-text"><strong>alwayson</strong><small>control plane</small></span>
    </a>
    <div class="nav-label">Workspace</div>
    <nav class="nav">{nav}</nav>
    <div class="sidebar-foot">
      <div class="foot-row"><span>Runtime</span><span class="online">● online</span></div>
      <div class="foot-row"><span>Engine</span><span title="{_esc(llm)}">{_esc(model_label)}</span></div>
      <div class="foot-row"><span>State</span><span title="{_esc(home)}">{_esc(home_label)}</span></div>
      <a class="api-link" href="/api/status">JSON status ↗</a>
    </div>
  </aside>
  <main class="main">
    <header class="topbar">
      <div>
        <div class="eyebrow">{_esc(eyebrow)}</div>
        <h1>{_esc(title)}</h1>
        <p>{_esc(subtitle)}</p>
      </div>
      <div class="top-actions">
        <span class="live"><i></i> live</span>
        <span class="top-pill">{_esc(llm)} · {_esc(model_label)}</span>
        <a class="ghost" href="">刷新</a>
        <a class="ghost" href="/api/status">API</a>
      </div>
    </header>
    <div class="content">{body}</div>
    <footer class="footer">
      <span>alwayson · local operations console · 127.0.0.1 only</span>
      <span><a href="/events">事件流</a> · <a href="/workers">Workers</a> · <a href="/api/metrics">metrics</a> · <a href="/api/outbox">outbox</a></span>
    </footer>
  </main>
</div>{refresh_script}</body></html>"""


def _table(headers: list[str], rows: list[str], *, empty: str = "", class_name: str = "") -> str:
    if not rows:
        return empty or _empty("暂无数据")
    head = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    table_class = f' class="{_esc(class_name)}"' if class_name else ""
    return (
        f'<div class="table-wrap"><table{table_class}><thead><tr>'
        + head
        + "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


def _worker_table(workers: list[dict], busy_sessions: set[str], *, limit: int = 20, compact: bool = False) -> str:
    rows: list[str] = []
    for worker in workers[:limit]:
        profile = _worker_profile(worker)
        effective = "running" if worker["id"] in busy_sessions else (worker.get("status") or "idle")
        task_title = worker.get("task_title") or "（无任务）"
        task_status = worker.get("task_status") or "-"
        progress = worker.get("task_progress") or worker.get("summary") or ""
        heartbeat = _age(worker.get("last_heartbeat"))
        if compact:
            rows.append(
                f"""<tr>
                  <td><span class="mono">{_esc(worker['id'])}</span><span class="sub">{_esc(worker.get('thread_key') or '-')}</span></td>
                  <td>{_status_chip(effective)}</td>
                  <td>{_type_chip(profile)}</td>
                  <td><span class="text">{_esc(task_title)}</span><span class="sub">{_status_chip(task_status)}</span></td>
                  <td><span class="small">{_esc(heartbeat)}</span></td>
                </tr>"""
            )
            continue
        capabilities = ", ".join(profile["tools"])
        restricted = (
            f'<span class="sub">受限：{_esc(", ".join(profile["restricted"]))}</span>'
            if profile["restricted"]
            else ""
        )
        rows.append(
            f"""<tr>
              <td><span class="mono">{_esc(worker['id'])}</span><span class="sub">{_esc(worker.get('thread_key') or '-')}</span></td>
              <td>{_status_chip(effective)}</td>
              <td>{_type_chip(profile)}<span class="sub">{_esc(profile['name'])}</span></td>
              <td><span class="text">{_esc(task_title)}</span><span class="sub">{_status_chip(task_status)}</span></td>
              <td><span class="text">{_esc(clip(progress, 80))}</span></td>
              <td>{len(profile['tools'])} tools{restricted}
                <details class="detail"><summary>能力</summary><pre>{_esc(capabilities)}</pre></details>
              </td>
              <td><span class="small">{int(worker.get('run_count') or 0)} runs · {int(worker.get('steps_total') or 0)} steps<br>
                {int(worker.get('tokens_total') or 0)} tokens · {_esc(heartbeat)}</span></td>
            </tr>"""
        )
    if compact:
        headers = ["Worker / 线程", "状态", "类型", "任务", "心跳"]
    else:
        headers = ["Worker / 线程", "状态", "类型", "任务", "进度", "能力", "运行 / 心跳"]
    return _table(
        headers,
        rows,
        empty=_empty("还没有 Worker 会话", "Router 派发任务后会创建独立的 Worker Session。"),
    )


def _event_rows(events: list[dict], *, compact: bool = False) -> list[str]:
    rows = []
    for event in events:
        score = float(event.get("value_score") or 0)
        reason = event.get("value_reason") or event.get("filter_reason") or ""
        payload = uj(event.get("payload"), {}) or {}
        details = (
            f'<details class="detail"><summary>详情</summary>'
            f"<pre>{_esc(event.get('text') or '')}\n\n{_esc(json.dumps(payload, ensure_ascii=False, indent=2))}</pre>"
            f'<div class="kv">id {_esc(event.get("id"))} · kind {_esc(event.get("kind") or "-")}'
            f' · digest {_esc(event.get("digest_id") or "-")}</div></details>'
        )
        if compact:
            rows.append(
                f"""<tr>
                  <td><span class="small">{_local_time(event.get('created_at'))}</span></td>
                  <td>{_status_chip(event.get('status'))}</td>
                  <td><span class="text">{_esc(event.get('source') or '-')}</span><span class="sub">{_esc(event.get('kind') or '-')}</span></td>
                  <td><span class="val">{score:.2f}</span><span class="sub">{_esc(clip(reason, 42))}</span></td>
                  <td><span class="text">{_esc(clip(event.get('text') or '', 150))}</span>{details}</td>
                </tr>"""
            )
        else:
            rows.append(
                f"""<tr>
                  <td><span class="small">{_local_time(event.get('created_at'))}</span><span class="sub">{_esc(event.get('source') or '-')}</span></td>
                  <td>{_status_chip(event.get('status'))}<span class="sub">{_esc(event.get('kind') or '-')}</span></td>
                  <td><span class="small">{_esc(event.get('thread_key') or '-')}</span><span class="sub">{_esc(event.get('subject') or '-')}</span></td>
                  <td><span class="val">{score:.2f}</span><span class="sub">{_esc(clip(reason, 60))}</span></td>
                  <td><span class="text">{_esc(clip(event.get('text') or '', 220))}</span>{details}</td>
                </tr>"""
            )
    return rows


def _event_table(events: list[dict], *, compact: bool = False) -> str:
    headers = (
        ["时间", "状态", "来源", "价值", "内容"]
        if compact
        else ["时间 / 来源", "状态 / 类型", "线程 / 主题", "价值 / 原因", "内容"]
    )
    return _table(
        headers,
        _event_rows(events, compact=compact),
        empty=_empty("还没有收到事件", "Webhook、文件监控、系统告警和审批结果都会出现在这里。"),
    )


def _approval_table(approvals: list[dict]) -> str:
    if not approvals:
        return _empty("当前没有待审批操作", "高风险工具会在这里暂停，等待你确认。", "ok")
    rows = []
    cards = []
    for item in approvals:
        risk = item.get("risk") or "high"
        forms = (
            f'<form method="post" action="/api/approvals/{_esc(item["id"])}">'
            f'<input type="hidden" name="decision" value="approve"><button class="btn approve">批准</button></form>'
            f'<form method="post" action="/api/approvals/{_esc(item["id"])}">'
            f'<input type="hidden" name="decision" value="deny"><button class="btn deny">拒绝</button></form>'
        )
        rows.append(
            f"""<tr>
              <td><span class="mono">{_esc(item['id'])}</span></td>
              <td><span class="chip {'bad' if risk == 'high' else 'warn'}"><i></i>{_esc(risk)}</span></td>
              <td><span class="text">{_esc(item['tool'])}</span><span class="sub">{_esc(clip(item.get('reason') or '', 110))}</span></td>
              <td><span class="small">{_esc(clip(item.get('args') or '', 180))}</span></td>
              <td class="actions">{forms}</td>
            </tr>"""
        )
        cards.append(
            f"""<article class="approval-card">
              <div class="approval-card-top"><span class="mono">{_esc(item['id'])}</span>
                <span class="chip {'bad' if risk == 'high' else 'warn'}"><i></i>{_esc(risk)}</span></div>
              <div class="approval-card-tool">{_esc(item['tool'])}</div>
              <div class="approval-card-reason">{_esc(item.get('reason') or '')}</div>
              <details class="detail"><summary>参数</summary><pre>{_esc(item.get('args') or '')}</pre></details>
              <div class="actions">{forms}</div>
            </article>"""
        )
    table = _table(
        ["审批单", "风险", "动作 / 理由", "参数", ""],
        rows,
        class_name="approval-table",
    )
    return (
        f'<div class="approval-cards">{"".join(cards)}</div>'
        f'<div class="approval-table-wrap">{table}</div>'
    )


def _task_table(tasks: list[dict]) -> str:
    rows = []
    for task in tasks[:10]:
        mode = "巡查" if task.get("mode") == "speculative" else "常规"
        rows.append(
            f"""<tr>
              <td><span class="mono">{_esc(task['id'])}</span></td>
              <td>{_status_chip(task['status'])}</td>
              <td><span class="chip type {'speculative' if task.get('mode') == 'speculative' else 'general'}"><i></i>{mode}</span></td>
              <td><span class="text">{_esc(task['title'])}</span><span class="sub">{_esc(clip(task.get('progress') or '', 150))}</span></td>
              <td><span class="small">{_local_time(task.get('updated_at'))}</span></td>
            </tr>"""
        )
    return _table(
        ["任务", "状态", "模式", "进度", "更新"],
        rows,
        empty=_empty("还没有任务", "事件被 Router 接受后会变成任务。"),
    )


def _message_panel(messages: list[dict], outbox: dict) -> str:
    summary = (
        f'<div class="strip" style="margin:0 0 10px"><span>待投递 <b>{outbox.get("pending", 0)}</b></span>'
        f'<span class="sep"></span><span>已发送 <b>{outbox.get("sent", 0)}</b></span>'
        f'<span class="sep"></span><span>摘要 <b>{outbox.get("digests", 0)}</b></span>'
        f'<span class="sep"></span><span>死信 <b>{outbox.get("dead", 0)}</b></span></div>'
    )
    cards = []
    for msg in list(reversed(messages[:6])):
        kind = _MESSAGE_KINDS.get(msg.get("msg_kind") or "", msg.get("msg_kind") or "-")
        cards.append(
            f'<div class="msg"><div class="msg-head">{_status_chip(msg.get("status"))}'
            f'<span>{_esc(msg.get("channel"))}</span><span>·</span><span>{_esc(kind)}</span>'
            f'<span>·</span><span>{_local_time(msg.get("created_at"))}</span></div>'
            f'<div class="msg-text">{_esc(msg.get("text"))}</div></div>'
        )
    content = summary + (f'<div class="messages">{"".join(cards)}</div>' if cards else _empty("发件箱为空", "审批卡、摘要和报告会出现在这里。"))
    return content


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
    settings: Settings | None = None,
    status: str | None = None,
    source: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> str:
    stats = store.inbox_stats()
    sources = store.event_source_counts()
    total = store.count_events_matching(status=status, source=source)
    events = store.list_events(status=status, source=source, limit=limit, offset=offset)

    def chip(label: str, value: str | None, active: bool) -> str:
        classes = "chip" + (" on" if active else "")
        return f'<a class="{classes}" href="{_esc(_events_url(value, source))}">{_esc(label)}</a>'

    status_filters = [("全部", None)] + [
        (label, value)
        for value, label in (
            ("queued", "排队"),
            ("claimed", "已领取"),
            ("done", "完成"),
            ("filtered", "已过滤"),
            ("digested", "已摘要"),
            ("ignored", "已忽略"),
            ("failed", "失败"),
            ("dead", "死信"),
        )
    ]
    status_bar = "".join(
        chip(label, value, status == value) for label, value in status_filters
    )
    source_bar = chip("全部来源", None, source is None)
    source_bar += "".join(
        chip(f"{name} {count}", name, source == name) for name, count in sources.items()
    )
    filters = (
        '<div class="filters"><div class="filter-group"><span class="filter-label">状态</span>'
        + status_bar
        + '</div><div class="filter-group"><span class="filter-label">来源</span>'
        + source_bar
        + "</div></div>"
    )
    start = offset + 1 if total else 0
    end = min(offset + limit, total)
    pager = f'<div class="pager"><span>显示 {start}–{end} / {total}</span>'
    if offset > 0:
        pager += f'<a class="next" href="{_esc(_events_url(status, source, max(0, offset - limit)))}">← 上一页</a>'
    if offset + limit < total:
        pager += f'<a class="next" href="{_esc(_events_url(status, source, offset + limit))}">下一页 →</a>'
    pager += "</div>"
    body = (
        f'<div class="stat-grid four">'
        f'{_stat("事件总数", stats["total"], "所有进入 Inbox 的事件", "blue")}'
        f'{_stat("待处理", stats["queued"], "等待 Router/Worker", "amber")}'
        f'{_stat("已过滤", stats["filtered"], "规则 + 价值评分", "muted")}'
        f'{_stat("已摘要", stats["digested"], "未唤醒模型", "cyan")}</div>'
        f'<section class="section"><div class="panel">{filters}'
        f'{_event_table(events)} {pager}</div></section>'
    )
    return _page_shell(
        title="事件流",
        subtitle="每个事件的值班记录：规则过滤、价值评分、摘要合并与最终去向",
        active="events",
        body=body,
        settings=settings,
    )


def render_workers(
    runtime: Runtime,
    *,
    settings: Settings | None = None,
    status: str | None = None,
) -> str:
    store = runtime.store
    stats = store.worker_stats()
    runtime_info = runtime.status().get("runtime") or {}
    busy = set(runtime_info.get("busy_sessions") or [])
    workers = store.worker_sessions(status=status, limit=200)
    pool_size = int(runtime_info.get("pool_size") or 0)
    active = int(runtime_info.get("active_workers") or 0)
    pct = (active / pool_size * 100) if pool_size else 0

    def filter_chip(label: str, value: str | None) -> str:
        href = "/workers" + (f"?status={urllib.parse.quote(value)}" if value else "")
        return f'<a class="chip{" on" if status == value else ""}" href="{href}">{_esc(label)} {stats.get(value or "", stats["total"])}</a>'

    filters = (
        '<div class="filters"><div class="filter-group"><span class="filter-label">状态</span>'
        + filter_chip("全部", None)
        + filter_chip("运行中", "running")
        + filter_chip("等审批", "waiting_approval")
        + filter_chip("空闲", "idle")
        + "</div></div>"
    )
    type_counts: dict[str, int] = {}
    for worker in store.worker_sessions(limit=500):
        label = _worker_profile(worker)["label"]
        type_counts[label] = type_counts.get(label, 0) + 1
    type_text = " · ".join(f"{_esc(k)} {v}" for k, v in type_counts.items()) or "暂无"
    body = (
        f'<div class="stat-grid four">'
        f'{_stat("Worker 总数", stats["total"], "持久化执行会话", "blue")}'
        f'{_stat("运行中", stats["running"], "占用 run pool", "cyan")}'
        f'{_stat("等审批", stats["waiting_approval"], "会话已休眠", "amber")}'
        f'{_stat("空闲", stats["idle"], "可被事件唤醒", "muted")}</div>'
        f'<div class="strip"><span class="dot"></span><span>run pool <b>{active}/{pool_size}</b></span>'
        f'<span class="sep"></span><span>Router <b>{"busy" if runtime_info.get("router_busy") else "idle"}</b></span>'
        f'<span class="sep"></span><span>类型：{type_text}</span>'
        f'<span class="end">Worker 是 Session，不是独立进程</span>'
        f'<div class="pool"><div class="meter"><span style="width:{pct:.0f}%"></span></div></div></div>'
        f'<section class="section"><div class="panel">{filters}{_worker_table(workers, busy, limit=200)}</div></section>'
    )
    return _page_shell(
        title="Workers",
        subtitle="执行会话、能力 profile、任务、心跳与 run pool 占用",
        active="workers",
        body=body,
        settings=settings,
    )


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
    worker_stats = snapshot.get("worker_stats") or {}
    workers = snapshot.get("workers") or []
    busy = set(runtime_info.get("busy_sessions") or [])
    sources = snapshot.get("event_sources") or {}
    active = int(runtime_info.get("active_workers") or 0)
    pool_size = int(runtime_info.get("pool_size") or 0)
    pending_approvals = len(approvals)

    queue_hint = (
        f"规则丢弃 {inbox.get('filtered_rule', 0)} · 价值丢弃 {inbox.get('filtered_value', 0)}"
    )
    worker_hint = (
        f"运行中 {active}/{pool_size} · 等审批 {worker_stats.get('waiting_approval', 0)}"
    )
    outbox_hint = f"已发送 {outbox.get('sent', 0)}"
    run_hint = f"步数 {metrics['steps']} · tokens≈{metrics['tokens']}"
    stats = (
        f'<div class="stat-grid">'
        f'{_stat("收到事件", counts["events"], f"{len(sources)} 个来源", "blue")}'
        f'{_stat("待处理", inbox.get("queued", counts["queued"]), queue_hint, "amber")}'
        f'{_stat("Worker 会话", worker_stats.get("total", 0), worker_hint, "green")}'
        f'{_stat("待审批", counts["pending_approvals"], "高风险操作暂停", "purple")}'
        f'{_stat("待投递", outbox.get("pending", counts["pending_messages"]), outbox_hint, "cyan")}'
        f'{_stat("运行次数", metrics["runs"], run_hint, "muted")}</div>'
    )
    strip = (
        f'<div class="strip"><span class="dot"></span><span>Runtime online</span>'
        f'<span class="sep"></span><span>Router <b>{"busy" if runtime_info.get("router_busy") else "idle"}</b></span>'
        f'<span class="sep"></span><span>run pool <b>{active}/{pool_size}</b></span>'
        f'<span class="sep"></span><span>Inbox <b>{inbox.get("queued", 0)}</b> queued</span>'
        f'<span class="sep"></span><span>Outbox <b>{outbox.get("pending", 0)}</b> pending</span>'
        f'<span class="end">自动刷新 3s</span></div>'
    )
    notice = ""
    if pending_approvals:
        notice = (
            f'<div class="notice"><span class="notice-mark">!</span>'
            f'<span><strong>{pending_approvals} 个操作等待确认</strong> · 高风险工具已暂停，批准后会恢复同一会话</span>'
            f'<a class="notice-link" href="#approvals">去处理 →</a></div>'
        )
    approval_section = (
        f'<section class="section" id="approvals">'
        f'{_section_head("需要你处理", count=len(approvals), hint="高风险操作不会自动执行")}'
        f'<div class="panel">{_approval_table(approvals)}</div></section>'
    )
    worker_section = (
        f'<section class="section">'
        f'{_section_head("Workers / 执行会话", count=worker_stats.get("total", 0), href="/workers", hint=f"run pool {active}/{pool_size}")}'
        f'<div class="panel">{_worker_table(workers, busy, limit=8, compact=True)}</div></section>'
    )
    events_section = (
        f'<section class="section">'
        f'{_section_head("收到的事件 / Inbox", count=counts["events"], href="/events", hint="价值过滤后的真实去向")}'
        f'<div class="panel">{_event_table(events[:10], compact=True)}</div></section>'
    )
    tasks_section = (
        f'<section class="section">'
        f'{_section_head("任务", count=len(tasks), hint="最近的任务与进度")}'
        f'<div class="panel">{_task_table(tasks)}</div></section>'
    )
    outbox_section = (
        f'<section class="section">'
        f'{_section_head("发件箱", count=outbox.get("pending", 0), hint="审批优先 · 摘要合并")}'
        f'<div class="panel">{_message_panel(messages, outbox)}</div></section>'
    )
    body = (
        stats
        + strip
        + notice
        + approval_section
        + '<div class="two-col">'
        + worker_section
        + outbox_section
        + "</div>"
        + events_section
        + tasks_section
    )
    return _page_shell(
        title="运行总览",
        subtitle="事件、Worker、审批与投递的统一控制面",
        active="overview",
        body=body,
        settings=settings,
        refresh=3,
    )
