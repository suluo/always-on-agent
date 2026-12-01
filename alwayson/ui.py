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
from .profiles import PROFILES, get_profile
from .runtime import Runtime
from .tools import DESKTOP_TOOLS, TOOLS
from .util import clip, now_iso, parse_iso, seconds_between, uj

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
  --teal: #64d8e8;
  --orange: #f0a36b;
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
.flow-board {
  margin-top: 18px; padding: 17px 17px 14px;
  border: 1px solid var(--line); border-radius: 16px;
  background:
    radial-gradient(700px 180px at 20% 0%, rgba(122, 162, 247, .10), transparent 70%),
    linear-gradient(160deg, rgba(21, 28, 42, .96), rgba(12, 17, 26, .96));
}
.flow-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; margin-bottom: 13px; }
.flow-head h2 { margin: 2px 0 0; font-size: 15px; letter-spacing: -.1px; font-weight: 600; }
.flow-head .flow-sub { color: var(--faint); font-size: 10.5px; margin-top: 3px; }
.flow-facts { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; color: var(--faint); font-size: 10px; }
.flow-facts b { color: var(--text); font-weight: 600; }
.flow-facts .sep { width: 1px; height: 10px; background: var(--line); }
.flow-scroll { overflow-x: auto; -webkit-overflow-scrolling: touch; padding-bottom: 2px; }
.flow { display: flex; align-items: stretch; gap: 5px; min-width: 980px; }
.flow-stage {
  --tone: var(--blue); flex: 1 1 0; min-width: 142px; padding: 11px 11px 10px;
  border: 1px solid var(--line); border-top: 2px solid var(--tone); border-radius: 11px;
  background: rgba(255, 255, 255, .018); color: var(--text); display: block;
  transition: background .15s ease, transform .15s ease, border-color .15s ease;
  scroll-snap-align: start;
}
.flow-stage:hover { background: rgba(255, 255, 255, .04); transform: translateY(-1px); color: var(--text); }
.flow-stage.active { background: color-mix(in srgb, var(--tone) 8%, rgba(255, 255, 255, .018)); }
.flow-stage-top { display: flex; align-items: center; gap: 6px; color: var(--faint); font-size: 8px; letter-spacing: 1.1px; text-transform: uppercase; }
.flow-num { color: var(--tone); font-weight: 700; }
.flow-dot { width: 4px; height: 4px; border-radius: 50%; background: var(--tone); margin-left: auto; opacity: .45; }
.flow-stage.active .flow-dot { opacity: 1; box-shadow: 0 0 8px var(--tone); }
.flow-value { margin: 9px 0 1px; font-size: 25px; line-height: 1; font-weight: 650; letter-spacing: -.8px; font-variant-numeric: tabular-nums; }
.flow-name { color: var(--muted); font-size: 9.5px; }
.flow-hint { margin-top: 7px; color: var(--faint); font-size: 9.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.flow-arrow { flex: 0 0 24px; display: grid; place-items: center; color: var(--faint); font-size: 17px; opacity: .55; }
.flow-stage.is-live { border-color: var(--tone); box-shadow: 0 0 0 1px color-mix(in srgb, var(--tone) 32%, transparent), 0 0 26px color-mix(in srgb, var(--tone) 16%, transparent); }
.flow-stage.is-live .flow-dot { opacity: 1; box-shadow: 0 0 10px var(--tone); }
.flow-stage.is-replay { border-color: var(--text); box-shadow: 0 0 0 2px var(--tone), 0 0 32px color-mix(in srgb, var(--tone) 35%, transparent); transform: translateY(-2px); }
.flow-stage.is-replay .flow-dot { opacity: 1; box-shadow: 0 0 12px var(--tone); animation: breathe .8s ease-in-out infinite; }
.runtime-loops { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; margin: 0 0 10px; }
.runtime-loops .loop-label { color: var(--faint); font-size: 8px; letter-spacing: 1.2px; text-transform: uppercase; margin-right: 3px; }
.loop-chip { display: inline-flex; align-items: center; gap: 4px; color: var(--faint); border: 1px solid var(--line-soft); border-radius: 999px; padding: 2px 7px; font-size: 8.5px; }
.loop-chip i { width: 3px; height: 3px; border-radius: 50%; background: var(--teal); opacity: .7; }
.runtime-state { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; margin-top: 10px; padding: 7px 10px; border: 1px solid var(--line-soft); border-radius: 8px; color: var(--faint); font-size: 8.5px; }
.runtime-state b { color: var(--muted); font-weight: 550; }
.runtime-state code { color: var(--muted); font-size: 8.5px; background: rgba(255,255,255,.025); border: 1px solid var(--line-soft); border-radius: 4px; padding: 1px 5px; }
.replay-panel { margin-top: 12px; padding: 11px 12px; border: 1px solid var(--line); border-radius: 10px; background: rgba(255, 255, 255, .015); }
.replay-head { display: flex; align-items: center; gap: 9px; margin-bottom: 8px; }
.replay-head strong { font-size: 10px; letter-spacing: 1px; color: var(--muted); text-transform: uppercase; }
.replay-head span { color: var(--faint); font-size: 9.5px; }
.replay-controls { display: flex; gap: 5px; align-items: center; flex-wrap: wrap; }
.replay-controls select { background: #0d121b; color: var(--text); border: 1px solid var(--line); border-radius: 6px; padding: 5px 7px; font-size: 10px; max-width: min(360px, 100%); }
.replay-controls button { background: rgba(255,255,255,.025); color: var(--muted); border: 1px solid var(--line); border-radius: 6px; padding: 4px 8px; font-size: 10px; }
.replay-controls button:hover { color: var(--text); border-color: rgba(122,162,247,.45); }
.replay-controls button:disabled { opacity: .35; cursor: default; }
.replay-status { margin-left: auto; color: var(--faint); font-size: 9.5px; }
.replay-progress { height: 3px; background: var(--line-soft); border-radius: 99px; margin-top: 9px; overflow: hidden; }
.replay-progress span { display: block; height: 100%; width: 0; background: linear-gradient(90deg, var(--blue), var(--purple)); transition: width .2s ease; }
.replay-detail { min-height: 17px; margin-top: 7px; color: var(--muted); font-size: 10px; }
.replay-detail b { color: var(--text); font-weight: 550; }
.flow-loop {
  margin-top: 11px; padding: 8px 11px; display: flex; align-items: center; gap: 8px;
  color: var(--faint); font-size: 10px; border: 1px dashed rgba(196, 155, 255, .30);
  border-radius: 8px; background: rgba(147, 51, 234, .035); flex-wrap: wrap;
}
.flow-loop .loop-mark { color: var(--purple); font-size: 14px; line-height: 1; }
.flow-loop > span:not(.loop-mark):not(.loop-link) {
  min-width: 0; flex: 1 1 220px; overflow-wrap: anywhere; white-space: normal; word-break: break-word;
}
.flow-loop .loop-link { margin-left: auto; color: var(--purple); white-space: nowrap; }
.flow-tone-blue { --tone: var(--blue); }
.flow-tone-teal { --tone: var(--teal); }
.flow-tone-orange { --tone: var(--orange); }
.flow-tone-green { --tone: var(--green); }
.flow-tone-purple { --tone: var(--purple); }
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
.row-actions { display: flex; gap: 4px; flex-wrap: nowrap; align-items: center; white-space: nowrap; }
.row-actions .btn { padding: 3px 6px; font-size: 9px; }
.row-actions form { margin: 0; }
.btn.wake { color: var(--amber); border-color: rgba(241, 196, 91, .28); background: rgba(241, 196, 91, .05); }
.action-note { padding: 9px 14px; color: var(--faint); font-size: 10.5px; border-bottom: 1px solid var(--line); background: rgba(255, 255, 255, .012); }
.action-note b { color: var(--muted); font-weight: 550; }
.live-list { display: flex; flex-direction: column; }
.live-item { display: flex; align-items: flex-start; gap: 12px; padding: 11px 14px; border-bottom: 1px solid var(--line-soft); }
.live-item:last-child { border-bottom: none; }
.live-stage { flex: 0 0 auto; padding-top: 2px; }
.live-main { min-width: 0; flex: 1; }
.live-title { color: var(--text); font-size: 12px; font-weight: 550; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.live-detail { color: var(--faint); font-size: 10px; margin-top: 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.live-side { flex: 0 0 auto; text-align: right; color: var(--faint); font-size: 9.5px; white-space: nowrap; }
.live-side b { display: block; color: var(--muted); font-weight: 600; }
.run-outcome { max-width: 320px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.outbox-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; padding: 12px; }
.outbox-card { border: 1px solid var(--line); background: var(--panel-2); border-radius: 10px; padding: 12px; }
.outbox-card.wide { grid-column: 1 / -1; }
.outbox-head { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; margin-bottom: 7px; color: var(--faint); font-size: 10px; }
.outbox-text { color: var(--text); font-size: 12px; line-height: 1.55; }
.outbox-meta { color: var(--faint); font-size: 10px; margin-top: 7px; }
.outbox-card .actions { margin-top: 9px; }
.diagram-card { background: #fff; border: 1px solid var(--line); border-radius: 14px; padding: 10px; overflow: auto; }
.diagram-card img { display: block; width: 100%; height: auto; border-radius: 9px; }
.rt-map { background: linear-gradient(150deg, #121824, #0c1119); border: 1px solid var(--line); border-radius: 16px; padding: 16px; }
.rt-loops { display: flex; gap: 5px; flex-wrap: wrap; align-items: center; margin-bottom: 13px; }
.rt-loops .loop-label { color: var(--faint); font-size: 8px; letter-spacing: 1.2px; text-transform: uppercase; margin-right: 3px; }
.rt-loop { display: inline-flex; align-items: center; gap: 4px; color: var(--muted); border: 1px solid var(--line-soft); border-radius: 999px; padding: 2px 7px; font-size: 8.5px; }
.rt-loop i { width: 3px; height: 3px; border-radius: 50%; background: var(--teal); opacity: .75; }
.rt-flow { display: grid; grid-template-columns: minmax(0, 1fr) 38px minmax(0, 1.28fr) 38px minmax(0, 1fr); gap: 0; align-items: stretch; }
.rt-zone { display: flex; flex-direction: column; gap: 8px; padding: 12px; border: 1px solid var(--line-soft); border-radius: 13px; background: rgba(255, 255, 255, .014); min-width: 0; }
.rt-zone-label { color: var(--faint); font-size: 8.5px; letter-spacing: 1.3px; text-transform: uppercase; margin-bottom: 1px; }
.rt-zone-label b { color: var(--blue); font-weight: 700; margin-right: 5px; }
.rt-node { --tone: var(--blue); display: block; position: relative; padding: 13px 14px 12px; border: 1px solid var(--line); border-left: 2px solid var(--tone); border-radius: 10px; background: linear-gradient(145deg, #171f2d, #121822); color: var(--text); text-decoration: none; transition: border-color .18s ease, background .18s ease, box-shadow .18s ease; }
.rt-tone-blue { --tone: var(--blue); } .rt-tone-teal { --tone: var(--teal); } .rt-tone-orange { --tone: var(--orange); } .rt-tone-green { --tone: var(--green); } .rt-tone-purple { --tone: var(--purple); }
.rt-node:hover { color: var(--text); border-color: color-mix(in srgb, var(--tone) 55%, var(--line)); }
.rt-node-top { display: flex; align-items: center; gap: 6px; color: var(--muted); font-size: 9px; letter-spacing: 1.1px; text-transform: uppercase; }
.rt-node-dot { width: 4px; height: 4px; border-radius: 50%; background: var(--tone); margin-left: auto; opacity: .45; }
.rt-value { margin-top: 9px; font-size: 27px; line-height: 1; font-weight: 650; letter-spacing: -.8px; font-variant-numeric: tabular-nums; }
.rt-label { color: var(--muted); font-size: 10px; margin-top: 2px; }
.rt-sub { color: var(--muted); font-size: 10px; margin-top: 8px; line-height: 1.5; }
.rt-node.is-live { border-color: var(--tone); background: linear-gradient(145deg, color-mix(in srgb, var(--tone) 13%, #171f2d), color-mix(in srgb, var(--tone) 5%, #121822)); box-shadow: 0 0 0 1px color-mix(in srgb, var(--tone) 35%, transparent), 0 0 24px color-mix(in srgb, var(--tone) 18%, transparent); }
.rt-node.is-live .rt-node-dot { opacity: 1; box-shadow: 0 0 9px var(--tone); }
.rt-node.is-replay { border-color: var(--tone); background: linear-gradient(145deg, color-mix(in srgb, var(--tone) 18%, #171f2d), color-mix(in srgb, var(--tone) 7%, #121822)); box-shadow: 0 0 0 2px var(--tone), 0 0 34px color-mix(in srgb, var(--tone) 32%, transparent); animation: rt-pulse 1.2s ease-in-out infinite; }
.rt-node.is-replay .rt-node-dot { opacity: 1; box-shadow: 0 0 10px var(--tone); }
@keyframes rt-pulse { 0%,100% { box-shadow: 0 0 0 2px var(--tone), 0 0 24px color-mix(in srgb, var(--tone) 24%, transparent); } 50% { box-shadow: 0 0 0 3px var(--tone), 0 0 38px color-mix(in srgb, var(--tone) 38%, transparent); } }
.rt-arrow { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 3px; color: var(--faint); font-size: 16px; }
.rt-arrow small { font-size: 7.5px; letter-spacing: .3px; color: var(--faint); transform: rotate(-90deg); white-space: nowrap; }
.rt-down { display: flex; justify-content: center; color: var(--faint); font-size: 14px; line-height: 1; padding: 1px 0; }
.rt-pair { display: grid; grid-template-columns: 1fr 1fr; gap: 7px; }
.rt-support { display: flex; gap: 4px; flex-wrap: wrap; margin-top: 6px; }
.rt-chip { color: var(--muted); border: 1px solid var(--line-soft); border-radius: 5px; padding: 2px 6px; font-size: 8.5px; }
.rt-feedback { display: flex; align-items: center; gap: 8px; margin: 4px 4px 0; padding: 7px 9px; color: var(--muted); font-size: 9.5px; border: 1px dashed rgba(196, 155, 255, .28); border-radius: 7px; background: rgba(147, 51, 234, .035); }
.rt-feedback .loop-mark { color: var(--purple); font-size: 13px; line-height: 1; }
.rt-feedback a { color: var(--purple); margin-left: auto; white-space: nowrap; }
.rt-state { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; margin-top: 11px; padding: 7px 9px; color: var(--faint); font-size: 8.5px; border: 1px solid var(--line-soft); border-radius: 7px; background: rgba(255,255,255,.012); }
.rt-state b { color: var(--muted); font-weight: 600; }
.rt-state code { color: var(--muted); font-size: 8.5px; background: rgba(255,255,255,.025); border: 1px solid var(--line-soft); border-radius: 4px; padding: 1px 5px; }
.arch-shell { background: #fff; border: 1px solid var(--line); border-radius: 14px; padding: 10px; }
.arch-stage { position: relative; overflow: hidden; border-radius: 9px; line-height: 0; }
.arch-stage img { display: block; width: 100%; height: auto; border-radius: 9px; }
.arch-hotspot {
  position: absolute; border: 2px solid transparent; border-radius: 10px;
  pointer-events: none; transition: border-color .2s ease, background .2s ease, box-shadow .2s ease;
  --tone: var(--blue);
}
.arch-hotspot.is-live {
  border-color: var(--tone);
  background: color-mix(in srgb, var(--tone) 10%, transparent);
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--tone) 45%, transparent), 0 0 24px color-mix(in srgb, var(--tone) 24%, transparent);
}
.arch-hotspot.is-replay {
  border-color: var(--tone);
  background: color-mix(in srgb, var(--tone) 16%, transparent);
  box-shadow: 0 0 0 2px var(--tone), 0 0 32px color-mix(in srgb, var(--tone) 42%, transparent);
  animation: arch-pulse 1.1s ease-in-out infinite;
}
@keyframes arch-pulse { 0%,100% { box-shadow: 0 0 0 2px var(--tone), 0 0 26px color-mix(in srgb, var(--tone) 30%, transparent); } 50% { box-shadow: 0 0 0 3px var(--tone), 0 0 42px color-mix(in srgb, var(--tone) 48%, transparent); } }
.arch-legend { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-top: 9px; color: var(--faint); font-size: 10px; }
.arch-legend .legend-dot { width: 7px; height: 7px; border-radius: 50%; display: inline-block; margin-right: 4px; }
.arch-legend .live-dot { background: var(--green); box-shadow: 0 0 8px var(--green); }
.arch-legend .replay-dot { background: var(--purple); box-shadow: 0 0 8px var(--purple); }
.arch-toolbar { margin-top: 10px; padding: 11px 12px; border: 1px solid var(--line); border-radius: 10px; background: rgba(255,255,255,.018); }
.arch-toolbar .replay-head { margin-bottom: 7px; }
.steps { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 9px; margin-top: 14px; }
.step { border: 1px solid var(--line); background: var(--panel); border-radius: 10px; padding: 11px 12px; }
.step b { display: block; color: var(--blue); font-size: 10px; letter-spacing: 1px; margin-bottom: 3px; }
.step span { color: var(--muted); font-size: 11px; }
.event-cards { display: none; }
.event-card { border: 1px solid var(--line); background: var(--panel-2); border-radius: 10px; padding: 12px; }
.event-card-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; color: var(--faint); font-size: 9.5px; margin-bottom: 7px; }
.event-card-text { color: var(--text); font-size: 12px; line-height: 1.55; }
.event-card-meta { color: var(--faint); font-size: 10px; margin: 6px 0 8px; }
.event-card .detail { margin-top: 8px; }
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
  .rt-flow { grid-template-columns: minmax(0, 1fr) 26px minmax(0, 1.2fr) 26px minmax(0, 1fr); }
  .steps { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .outbox-grid { grid-template-columns: 1fr; }
}
@media (max-width: 900px) {
  .shell { display: block; }
  .rt-flow { grid-template-columns: 1fr; gap: 7px; }
  .rt-arrow { padding: 2px 0; }
  .rt-arrow small { transform: none; }
  .rt-support { gap: 3px; }
  .flow { min-width: 0; }
  .flow-stage { flex: 0 0 158px; scroll-snap-align: start; }
  .flow-arrow { flex-basis: 18px; }
  .flow-head { flex-direction: column; gap: 8px; }
  .flow-loop > span:not(.loop-mark):not(.loop-link) {
    flex: 1 1 100%; width: 100%; white-space: normal; word-break: break-word;
  }
  .flow-loop .loop-link { display: block; width: 100%; margin: 2px 0 0 22px; }
  .replay-status { margin-left: 0; width: 100%; }
  .replay-controls select { max-width: 100%; width: 100%; }
  .sidebar { position: static; height: auto; padding: 14px 16px; gap: 12px; border-right: none; border-bottom: 1px solid var(--line-soft); }
  .nav { flex-direction: row; margin-top: 0; gap: 2px; overflow-x: auto; scrollbar-width: none; }
  .nav::-webkit-scrollbar { display: none; }
  .nav-link { flex: 0 0 auto; padding: 8px 7px; font-size: 12px; }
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
  .event-cards { display: flex; flex-direction: column; gap: 9px; padding: 12px; }
  .event-table-wrap { display: none; }
  .steps { grid-template-columns: 1fr; }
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
    """Resolve the persisted profile; fall back to derivation for old rows."""
    profile_id = worker.get("profile_id") or ""
    if profile_id in PROFILES:
        profile = get_profile(profile_id)
        return {
            "name": profile.name,
            "label": profile.label,
            "tools": list(profile.tools),
            "capabilities": list(profile.capabilities),
            "strategy": profile.strategy,
            "risk_policy": profile.risk_policy,
            "isolated_workspace": profile.isolated_workspace,
            "restricted": [],
        }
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
        "capabilities": [],
        "strategy": "react",
        "risk_policy": "observe_only" if name == "speculative" else "normal",
        "isolated_workspace": True,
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


def _section_head(
    title: str,
    *,
    count=None,
    href: str | None = None,
    hint: str = "",
    link_label: str = "查看全部 →",
) -> str:
    count_html = f'<span class="count">{_esc(count)}</span>' if count is not None else ""
    hint_html = f'<span class="hint">{_esc(hint)}</span>' if hint else ""
    link = f'<a class="more" href="{_esc(href)}">{_esc(link_label)}</a>' if href else ""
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
        ("inbox", "Inbox", "/inbox", "EVENTS"),
        ("outbox", "Outbox", "/outbox", "DELIVERY"),
        ("workers", "Workers", "/workers", "EXECUTION"),
        ("runtime", "运行 Runtime", "/runtime", "RUNTIME"),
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
            + ";setInterval(function(){if(document.hidden||document.body.dataset.replaying==='1')"
            "{return;}if(window.scrollY>8){return;}"
            "if(document.querySelector('details[open],input:focus,textarea:focus,select:focus'))"
            "{return;}location.reload();},delay);})();</script>"
        )
    eyebrow = {
        "overview": "CONTROL PLANE",
        "inbox": "INBOX / EVENT MANAGEMENT",
        "outbox": "OUTBOX / USER INTERACTION",
        "workers": "EXECUTION",
        "runtime": "RUNTIME",
    }.get(active, "CONSOLE")
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{refresh_meta}
<title>alwayson · {_esc(title)}</title>
<style>{BASE_CSS}</style></head>
<body data-replaying="0"><div class="shell">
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
      <span><a href="/inbox">Inbox</a> · <a href="/outbox">Outbox</a> · <a href="/workers">Workers</a> · <a href="/runtime">Runtime</a> · <a href="/api/metrics">metrics</a></span>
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
              <td>{len(profile['tools'])} tools
                <span class="sub">strategy {_esc(profile.get('strategy') or 'react')}</span>{restricted}
                <details class="detail"><summary>能力</summary>
                  <pre>{_esc(capabilities)}</pre>
                  <div class="kv">capabilities: {_esc(", ".join(profile.get("capabilities") or []))}</div>
                </details>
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


def _inbox_actions(event: dict) -> str:
    event_id = event["id"]
    status = event.get("status")
    forms = []
    if status in ("filtered", "digested", "ignored", "failed", "dead"):
        forms.append(
            f'<form method="post" action="/api/inbox/{_esc(event_id)}/requeue">'
            f'<button class="btn" title="重新走规则和价值评分">重评</button></form>'
        )
        forms.append(
            f'<form method="post" action="/api/inbox/{_esc(event_id)}/wake">'
            f'<button class="btn wake" title="跳过过滤，强制进入 Router">唤醒</button></form>'
        )
        forms.append(
            f'<form method="post" action="/api/inbox/{_esc(event_id)}/ignore">'
            f'<button class="btn" title="标记为人工忽略">忽略</button></form>'
        )
    elif status == "queued":
        forms.append(
            f'<form method="post" action="/api/inbox/{_esc(event_id)}/ignore">'
            f'<button class="btn" title="标记为人工忽略">忽略</button></form>'
        )
    elif status in ("claimed", "running"):
        return '<span class="small">处理中</span>'
    else:
        return '<span class="small">—</span>'
    return '<div class="row-actions">' + "".join(forms) + "</div>"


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
                  <td>{_inbox_actions(event)}</td>
                </tr>"""
            )
    return rows


def _event_card(event: dict) -> str:
    score = float(event.get("value_score") or 0)
    reason = event.get("value_reason") or event.get("filter_reason") or ""
    payload = uj(event.get("payload"), {}) or {}
    detail = (
        f'<details class="detail"><summary>详情</summary>'
        f"<pre>{_esc(event.get('text') or '')}\n\n{_esc(json.dumps(payload, ensure_ascii=False, indent=2))}</pre>"
        f'<div class="kv">id {_esc(event.get("id"))} · digest {_esc(event.get("digest_id") or "-")}</div></details>'
    )
    return f"""<article class="event-card">
      <div class="event-card-head">{_status_chip(event.get('status'))}
        <span>{_esc(event.get('source') or '-')}</span><span>·</span>
        <span>{_esc(event.get('kind') or '-')}</span><span>·</span>
        <span>{_local_time(event.get('created_at'))}</span></div>
      <div class="event-card-text">{_esc(clip(event.get('text') or '', 240))}</div>
      <div class="event-card-meta"><span class="val">{score:.2f}</span> · {_esc(clip(reason, 80))}</div>
      {_inbox_actions(event)}
      {detail}
    </article>"""


def _event_table(events: list[dict], *, compact: bool = False) -> str:
    rows = _event_rows(events, compact=compact)
    if not rows:
        return _empty("还没有收到事件", "Webhook、文件监控、系统告警和审批结果都会出现在这里。")
    if compact:
        return _table(
            ["时间", "状态", "来源", "价值", "内容"],
            rows,
        )
    cards = '<div class="event-cards">' + "".join(_event_card(event) for event in events) + "</div>"
    table = _table(
        ["时间 / 来源", "状态 / 类型", "线程 / 主题", "价值 / 原因", "内容", "操作"],
        rows,
    )
    return cards + f'<div class="event-table-wrap">{table}</div>'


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
        profile = get_profile(task.get("profile_id"))
        rows.append(
            f"""<tr>
              <td><span class="mono">{_esc(task['id'])}</span></td>
              <td>{_status_chip(task['status'])}</td>
              <td><span class="chip type {'speculative' if task.get('mode') == 'speculative' else 'general'}"><i></i>{mode}</span></td>
              <td><span class="chip type {_esc(profile.name)}"><i></i>{_esc(profile.label)}</span></td>
              <td><span class="text">{_esc(task['title'])}</span><span class="sub">{_esc(clip(task.get('progress') or '', 150))}</span></td>
              <td><span class="small">{_local_time(task.get('updated_at'))}</span></td>
            </tr>"""
        )
    return _table(
        ["任务", "状态", "模式", "Profile", "进度", "更新"],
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
    return "/inbox" + (("?" + urllib.parse.urlencode(params)) if params else "")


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
        f'<div class="action-note">管理动作：<b>重评</b>会重新走规则/价值过滤；'
        f'<b>唤醒</b>会跳过过滤，强制创建新的 Router/Worker 运行；<b>忽略</b>只做审计，不唤醒模型。</div>'
        f'{_event_table(events)} {pager}</div></section>'
    )
    return _page_shell(
        title="Inbox · 事件管理",
        subtitle="规则、价值评分、摘要与手动处置；终态事件可重评、强制唤醒或忽略",
        active="inbox",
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
        subtitle="持久化 profile、能力、策略、任务、心跳与 run pool 占用",
        active="workers",
        body=body,
        settings=settings,
    )


def _outbox_url(status: str | None) -> str:
    return "/outbox" + (f"?status={urllib.parse.quote(status)}" if status else "")


def _message_card(msg: dict) -> str:
    kind = _MESSAGE_KINDS.get(msg.get("msg_kind") or "", msg.get("msg_kind") or "-")
    retry = ""
    if msg.get("status") == "dead":
        retry = (
            f'<div class="actions"><form method="post" action="/api/outbox/{_esc(msg["id"])}/retry">'
            f'<button class="btn wake">重试投递</button></form></div>'
        )
    error = (
        f'<div class="outbox-meta">错误：{_esc(clip(msg.get("error") or "", 180))}</div>'
        if msg.get("error")
        else ""
    )
    return f"""<article class="outbox-card">
      <div class="outbox-head">{_status_chip(msg.get('status'))}
        <span>{_esc(kind)}</span><span>·</span><span>{_esc(msg.get('channel'))}</span>
        <span>·</span><span>priority {int(msg.get('priority') or 0)}</span>
        <span>·</span><span>{_local_time(msg.get('created_at'))}</span></div>
      <div class="outbox-text">{_esc(msg.get('text') or '')}</div>
      <div class="outbox-meta">{_esc(msg.get('id'))} · attempts {int(msg.get('attempts') or 0)}</div>
      {error}{retry}
    </article>"""


def render_outbox(store, *, settings: Settings | None = None, status: str | None = None) -> str:
    stats = store.outbox_stats()
    messages = store.list_messages(status=status, limit=100)
    total = store.count_messages_matching(status=status)
    approvals = store.pending_approvals()

    def chip(label: str, value: str | None) -> str:
        count = stats.get(value or "", stats["total"])
        return f'<a class="chip{" on" if status == value else ""}" href="{_esc(_outbox_url(value))}">{_esc(label)} {count}</a>'

    filters = (
        '<div class="filters"><div class="filter-group"><span class="filter-label">投递状态</span>'
        + chip("全部", None)
        + chip("待投递", "pending")
        + chip("投递中", "sending")
        + chip("已发送", "sent")
        + chip("死信", "dead")
        + "</div></div>"
    )
    approval_panel = _approval_table(approvals)
    messages_panel = (
        '<div class="outbox-grid">' + "".join(_message_card(msg) for msg in messages) + "</div>"
        if messages
        else _empty("没有匹配的消息", "审批卡、报告、摘要和死信会出现在这里。")
    )
    body = (
        f'<div class="stat-grid four">'
        f'{_stat("消息总数", stats["total"], "Outbox 持久队列", "blue")}'
        f'{_stat("待投递", stats["pending"], "Dispatcher 将按优先级投递", "amber")}'
        f'{_stat("已发送", stats["sent"], "已到达通道", "green")}'
        f'{_stat("死信", stats["dead"], "可手动重试", "red")}</div>'
        f'<section class="section" id="approvals">'
        f'{_section_head("需要你回复", count=len(approvals), hint="Agent 的高风险操作在等你")}'
        f'<div class="panel">{approval_panel}</div></section>'
        f'<section class="section">'
        f'{_section_head("消息投递 / Outbox", count=total, hint="按优先级、去重和重试策略投递")}'
        f'<div class="panel">{filters}'
        f'<div class="action-note">审批卡会先在这里出现；批准/拒绝会恢复原 Worker Session。'
        f'死信可以手动重试，重试后进入 Dispatcher 队列。</div>'
        f'{messages_panel}</div></section>'
    )
    return _page_shell(
        title="Outbox · 用户交互",
        subtitle="Agent 对人的出口：审批卡、报告、摘要、投递重试",
        active="outbox",
        body=body,
        settings=settings,
    )


def render_runtime(runtime: Runtime, settings: Settings | None = None) -> str:
    snapshot = runtime.status()
    metrics = collect(runtime.store)
    events = snapshot.get("recent_events") or snapshot["queued_events"]
    live = runtime.store.live_runtime()
    arch = _arch_map(
        live_modules=live.get("modules") or [],
        counts=snapshot["counts"],
        inbox=snapshot.get("inbox") or {},
        outbox=snapshot.get("outbox") or {},
        worker_stats=snapshot.get("worker_stats") or {},
        runtime_info=snapshot.get("runtime") or {},
        metrics=metrics,
        approval_count=len(snapshot["approvals"]),
        events=events,
    )
    body = (
        '<section class="section" id="runtime-arch">'
        + _section_head(
            "Always-on Runtime 架构",
            hint="运行到哪个模块，哪一块就亮起来；下方可回放历史事件",
        )
        + arch
        + '<div class="action-note">左侧是“什么唤醒它”，中间是“Run 用什么工作”，右侧是“什么离开 Run”；'
        '人的回答/审批作为新事件回到 Inbox。'
        '<a href="https://claude.com/resources/articles/building-always-on-agents" target="_blank" rel="noreferrer">'
        'Anthropic 原文 ↗</a></div>'
        '</section>'
        '<section class="section" id="live">'
        + _section_head(
            "实时执行",
            count=len(live.get("items") or []),
            hint="当前事件走到了哪个模块；页面每 2 秒刷新",
        )
        + f'<div class="panel">{_live_panel(live, settings)}</div>'
        '</section>'
        '<section class="section"><div class="action-note">'
        '<a href="/assets/runtime.png">静态架构 PNG</a> · '
        '<a href="https://github.com/suluo/always-on-agent/blob/main/docs/architecture.md">设计文档</a>'
        '</div></section>'
    )
    return _page_shell(
        title="Runtime",
        subtitle="实时架构高亮、当前执行进度，以及历史事件只读回放",
        active="runtime",
        body=body,
        settings=settings,
        refresh=2,
    )


def _arch_map(
    *,
    live_modules: list[str],
    counts: dict,
    inbox: dict,
    outbox: dict,
    worker_stats: dict,
    runtime_info: dict,
    metrics: dict,
    approval_count: int,
    events: list[dict],
) -> str:
    live = set(live_modules or [])
    active = int(runtime_info.get("active_workers") or 0)
    pool = int(runtime_info.get("pool_size") or 0)
    queued = int(inbox.get("queued") or 0)
    pending_out = int(outbox.get("pending") or 0)
    sent = int(outbox.get("sent") or 0)
    dead = int(outbox.get("dead") or 0)
    batches = int(metrics.get("router_batches") or 0)
    waiting = int(worker_stats.get("waiting_approval") or 0)
    sessions = int(worker_stats.get("total") or 0)

    def node(
        module: str,
        kicker: str,
        value,
        label: str,
        sub: str,
        tone: str,
        href: str | None = None,
        extra: str = "",
    ) -> str:
        tag = "a" if href else "div"
        href_attr = f' href="{_esc(href)}"' if href else ""
        classes = f"rt-node rt-tone-{tone}" + (" is-live" if module in live else "")
        return (
            f'<{tag} class="{classes}" data-module="{module}"{href_attr}>'
            f'<div class="rt-node-top"><span>{_esc(kicker)}</span><i class="rt-node-dot"></i></div>'
            f'<div class="rt-value">{_esc(value)}</div><div class="rt-label">{_esc(label)}</div>'
            f'<div class="rt-sub">{_esc(sub)}</div>{extra}</{tag}>'
        )

    sources_node = node(
        "sources", "EVENT SOURCES", counts.get("events", 0), "received",
        f"{len(events)} recent · webhook · files · timers", "blue", "/inbox",
    )
    inbox_node = node(
        "inbox", "INBOX", queued, "queued",
        f"filtered {inbox.get('filtered', 0)} · digested {inbox.get('digested', 0)}", "teal", "/inbox",
    )
    router_node = node(
        "router", "ROUTER", batches, "batches",
        "pump + single-flight · act / attach / speculate", "orange",
    )
    support = (
        '<div class="rt-support">'
        '<span class="rt-chip">context + session</span>'
        '<span class="rt-chip">memory + profile</span>'
        '<span class="rt-chip">policy / approval</span>'
        '<span class="rt-chip">tools + capabilities</span>'
        '</div>'
    )
    worker_node = node(
        "worker", "WORKER · FULL TASK", f"{active}/{pool}", "running / pool",
        f"{sessions} sessions · {waiting} waiting · ReAct / plan / workflow", "orange", "/workers", support,
    )
    outbox_node = node(
        "outbox", "OUTBOX", pending_out, "pending",
        f"sent {sent} · dead {dead} · priority / digest / retry", "green", "/outbox",
    )
    human_node = node(
        "human", "HUMAN", approval_count, "approvals",
        "approve / deny · answer becomes a new event", "purple", "/outbox",
    )

    loops = (
        '<div class="rt-loops"><span class="loop-label">DAEMON LOOPS</span>'
        '<span class="rt-loop"><i></i>Pump 30ms</span>'
        '<span class="rt-loop"><i></i>Scheduler 80ms</span>'
        '<span class="rt-loop"><i></i>Digest 15s</span>'
        '<span class="rt-loop"><i></i>Outbox 80ms</span>'
        '<span class="rt-loop"><i></i>Watchdog 200ms</span></div>'
    )
    flow = (
        '<div class="rt-flow">'
        '<section class="rt-zone"><div class="rt-zone-label"><b>01</b>什么唤醒它</div>'
        + sources_node + '<div class="rt-down">↓</div>' + inbox_node + '</section>'
        '<div class="rt-arrow">→<small>wake</small></div>'
        '<section class="rt-zone"><div class="rt-zone-label"><b>02</b>Run 用什么工作</div>'
        + router_node + '<div class="rt-down">↓</div>' + worker_node + '</section>'
        '<div class="rt-arrow">→<small>publish</small></div>'
        '<section class="rt-zone"><div class="rt-zone-label"><b>03</b>什么离开 Run</div>'
        + outbox_node + '<div class="rt-down">↓</div>' + human_node + '</section>'
        '</div>'
    )
    state = (
        '<div class="rt-state"><b>SQLite WAL</b><span>single writer · restart recovery</span>'
        '<code>events</code><code>sessions</code><code>runs</code><code>approvals</code>'
        '<code>outbox</code><code>memory</code><code>artifacts</code></div>'
    )
    feedback = (
        '<div class="rt-feedback"><span class="loop-mark">↩</span>'
        '<span>人的确认 / 拒绝 / 新指令作为事件回到 Inbox，恢复原 Session</span>'
        '<a href="#live">实时执行 ↓</a></div>'
    )

    options = ['<option value="">LIVE · 实时状态</option>']
    for event in events[:24]:
        label = (
            f"{_local_time(event.get('created_at'))} · "
            f"{_STATUS_LABELS.get(event.get('status') or '', event.get('status') or '')} · "
            f"{event.get('source') or '-'} · {clip(event.get('text') or '', 34)}"
        )
        options.append(f'<option value="{_esc(event["id"])}">{_esc(label)}</option>')
    if not events:
        options.append('<option value="" disabled>暂无历史事件</option>')

    script = r"""
<script>
(function () {
  const select = document.getElementById('replay-event');
  if (!select) return;
  const modules = Array.from(document.querySelectorAll('.rt-node[data-module]'));
  const status = document.getElementById('replay-status');
  const detail = document.getElementById('replay-detail');
  const progress = document.getElementById('replay-progress');
  const prev = document.getElementById('replay-prev');
  const play = document.getElementById('replay-play');
  const next = document.getElementById('replay-next');
  const reset = document.getElementById('replay-reset');
  const liveModules = new Set(modules.filter(el => el.classList.contains('is-live')).map(el => el.dataset.module));
  let steps = [];
  let index = 0;
  let timer = null;

  function stop() {
    if (timer) { clearInterval(timer); timer = null; }
    play.textContent = '▶ 播放';
  }
  function clearVisual() {
    modules.forEach(el => { el.classList.remove('is-live'); el.classList.remove('is-replay'); });
  }
  function restoreLive() {
    clearVisual();
    liveModules.forEach(name => {
      const el = document.querySelector('.rt-node[data-module="' + name + '"]');
      if (el) el.classList.add('is-live');
    });
    progress.style.width = '0%';
    status.textContent = 'LIVE · 点击历史事件开始回放';
    detail.textContent = '回放只读，不会重新执行模型或外部动作。';
    prev.disabled = true;
    next.disabled = true;
    reset.disabled = true;
    play.disabled = false;
    document.body.dataset.replaying = '0';
  }
  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  function render() {
    if (!steps.length) {
      status.textContent = '该事件没有可回放的步骤';
      detail.textContent = '';
      return;
    }
    index = Math.max(0, Math.min(index, steps.length - 1));
    const step = steps[index];
    clearVisual();
    const el = document.querySelector('.rt-node[data-module="' + step.module + '"]');
    if (el) el.classList.add('is-replay');
    status.textContent = '回放 ' + (index + 1) + ' / ' + steps.length + ' · ' + step.module;
    detail.innerHTML = '<b>' + escapeHtml(step.label || '') + '</b> · ' + escapeHtml(step.detail || '');
    progress.style.width = (((index + 1) / steps.length) * 100) + '%';
    prev.disabled = index <= 0;
    next.disabled = index >= steps.length - 1;
    reset.disabled = false;
  }
  async function load() {
    stop();
    if (!select.value) { restoreLive(); return; }
    document.body.dataset.replaying = '1';
    status.textContent = '加载回放…';
    detail.textContent = '';
    progress.style.width = '0%';
    try {
      const response = await fetch('/api/replay/events/' + encodeURIComponent(select.value), {cache: 'no-store'});
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      steps = data.steps || [];
      index = 0;
      play.disabled = false;
      render();
    } catch (error) {
      steps = [];
      status.textContent = '回放加载失败';
      detail.textContent = String(error);
    }
  }
  play.addEventListener('click', function () {
    if (!steps.length) return;
    if (timer) { stop(); return; }
    if (index >= steps.length - 1) { index = 0; render(); }
    play.textContent = '⏸ 暂停';
    timer = setInterval(function () {
      if (index >= steps.length - 1) { stop(); return; }
      index += 1;
      render();
    }, 900);
  });
  prev.addEventListener('click', function () { stop(); if (index > 0) { index -= 1; render(); } });
  next.addEventListener('click', function () { stop(); if (index < steps.length - 1) { index += 1; render(); } });
  reset.addEventListener('click', function () { stop(); index = 0; render(); });
  select.addEventListener('change', load);
  const initial = new URLSearchParams(location.search).get('replay');
  if (initial) { select.value = initial; load(); } else { restoreLive(); }
  document.body.dataset.replayReady = '1';
})();
</script>
"""
    return (
        '<div class="rt-map">' + loops + flow + feedback + state + '</div>'
        '<div class="arch-toolbar"><div class="replay-head"><strong>历史回放</strong>'
        '<span>只读模拟 · 不重新执行</span></div>'
        '<div class="replay-controls"><select id="replay-event" aria-label="选择历史事件">'
        + "".join(options)
        + '</select><button type="button" id="replay-reset">⏮</button>'
        '<button type="button" id="replay-prev">◀</button>'
        '<button type="button" id="replay-play">▶ 播放</button>'
        '<button type="button" id="replay-next">▶|</button>'
        '<span class="replay-status" id="replay-status">LIVE · 点击历史事件开始回放</span></div>'
        '<div class="replay-progress"><span id="replay-progress"></span></div>'
        '<div class="replay-detail" id="replay-detail">回放只读，不会重新执行模型或外部动作。</div>'
        '</div>'
        + script
    )


def _duration(start: str | None, end: str | None = None) -> str:
    if not start:
        return "-"
    try:
        seconds = seconds_between(start, end or now_iso())
    except Exception:
        return "-"
    if seconds < 60:
        return f"{seconds:.1f}s"
    return f"{seconds / 60:.1f}m"


def _run_table(runs: list[dict]) -> str:
    rows = []
    for run in runs[:24]:
        profile = get_profile(run.get("profile_id"))
        role = run.get("session_role") or run.get("role") or "-"
        task = run.get("task_title") or run.get("trigger_text") or "（无任务/触发信息）"
        outcome = run.get("outcome") or run.get("error") or ""
        rows.append(
            f"""<tr>
              <td><span class="small">{_local_time(run.get('started_at'))}</span>
                <span class="sub">{_duration(run.get('started_at'), run.get('ended_at'))}</span></td>
              <td>{_status_chip(run.get('status'))}</td>
              <td><span class="small">{_esc(role)}</span>
                <span class="sub">{_esc(profile.label)} · {_esc(profile.name)}</span></td>
              <td><span class="text">{_esc(clip(task, 110))}</span>
                <span class="sub">{_esc(run.get('trigger_source') or '-')} · {_esc(run.get('session_id') or '-')}</span></td>
              <td><span class="small">{int(run.get('steps') or 0)} steps<br>
                {int(run.get('tokens_in') or 0) + int(run.get('tokens_out') or 0)} tokens</span></td>
              <td><span class="run-outcome text">{_esc(clip(outcome, 120))}</span></td>
            </tr>"""
        )
    return _table(
        ["开始 / 耗时", "状态", "角色 / Profile", "任务 / 触发", "步骤", "结果"],
        rows,
        empty=_empty("还没有运行记录", "Router/Worker 的每次 Run 都会出现在这里。"),
    )


def _live_panel(live: dict, settings: Settings | None = None) -> str:
    items = live.get("items") or []
    if not items:
        return _empty(
            "当前没有正在运行的事件",
            f"Inbox 队列 {live.get('queued_events', 0)} · Outbox 待投递 {live.get('pending_messages', 0)} · 待审批 {live.get('pending_approvals', 0)}",
            "ok",
        )
    rows = []
    for item in items:
        module = item.get("module") or "-"
        label = item.get("label") or module
        tone = {"human": "warn", "router": "run", "worker": "run", "inbox": "warn", "outbox": "ok"}.get(module, "muted")
        step = ""
        if module == "worker":
            max_steps = settings.max_steps if settings else 14
            step = f"step {int(item.get('steps') or 0)} / {max_steps}"
        elif module == "router":
            step = "single-flight"
        elif module == "human":
            step = "waiting approval"
        elif module == "inbox":
            step = "queued"
        elif module == "outbox":
            step = "dispatcher"
        rows.append(
            f"""<div class="live-item">
              <div class="live-stage"><span class="chip {tone}"><i></i>{_esc(label)}</span></div>
              <div class="live-main"><div class="live-title">{_esc(clip(item.get('title') or '-', 150))}</div>
                <div class="live-detail">{_esc(clip(item.get('detail') or '', 180))}</div></div>
              <div class="live-side"><b>{_esc(step)}</b>{_local_time(item.get('started_at'))}</div>
            </div>"""
        )
    return '<div class="live-list">' + "".join(rows) + "</div>"


def render_dashboard(runtime: Runtime, settings: Settings) -> str:
    snapshot = runtime.status()
    metrics = collect(runtime.store)
    counts = snapshot["counts"]
    approvals = snapshot["approvals"]
    inbox = snapshot.get("inbox") or {}
    outbox = snapshot.get("outbox") or {}
    runtime_info = snapshot.get("runtime") or {}
    worker_stats = snapshot.get("worker_stats") or {}
    runs = runtime.store.recent_runs(30)
    active = int(runtime_info.get("active_workers") or 0)
    pool_size = int(runtime_info.get("pool_size") or 0)
    pending_approvals = len(approvals)
    source_count = len(snapshot.get("event_sources") or {})
    queue_hint = f"过滤 {inbox.get('filtered', 0)} · 摘要 {inbox.get('digested', 0)}"
    worker_hint = (
        f"{worker_stats.get('total', 0)} 个会话 · "
        f"{worker_stats.get('waiting_approval', 0)} 等审批"
    )
    outbox_hint = f"已发送 {outbox.get('sent', 0)} · 死信 {outbox.get('dead', 0)}"
    run_hint = f"步数 {metrics['steps']} · tokens≈{metrics['tokens']}"
    stats = (
        f'<div class="stat-grid">'
        f'{_stat("收到事件", counts["events"], f"{source_count} 个来源", "blue")}'
        f'{_stat("待处理", inbox.get("queued", counts["queued"]), queue_hint, "amber")}'
        f'{_stat("Worker 占用", f"{active}/{pool_size}", worker_hint, "green")}'
        f'{_stat("待审批", counts["pending_approvals"], "高风险操作暂停", "purple")}'
        f'{_stat("待投递", outbox.get("pending", counts["pending_messages"]), outbox_hint, "cyan")}'
        f'{_stat("累计运行", metrics["runs"], run_hint, "muted")}</div>'
    )
    strip = (
        f'<div class="strip"><span class="dot"></span><span>Runtime online</span>'
        f'<span class="sep"></span><span>Router <b>{"busy" if runtime_info.get("router_busy") else "idle"}</b></span>'
        f'<span class="sep"></span><span>run pool <b>{active}/{pool_size}</b></span>'
        f'<span class="sep"></span><span>Inbox <b>{inbox.get("queued", 0)}</b> queued</span>'
        f'<span class="sep"></span><span>Outbox <b>{outbox.get("pending", 0)}</b> pending</span>'
        f'<a class="loop-link" style="margin-left:auto" href="/runtime">实时 Runtime →</a></div>'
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
    run_section = (
        f'<section class="section">'
        f'{_section_head("运行历史", count=len(runs), href="/runtime", hint="Router / Worker 的每次 Run", link_label="实时 Runtime →")}'
        f'<div class="panel">{_run_table(runs)}</div></section>'
    )
    body = stats + strip + notice + approval_section + run_section
    return _page_shell(
        title="运行总览",
        subtitle="统计与运行历史；实时架构请看 Runtime",
        active="overview",
        body=body,
        settings=settings,
        refresh=3,
    )


render_inbox = render_events
