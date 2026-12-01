#!/usr/bin/env python3
"""Generate the architecture SVG source files.

The images are hand-drawn SVG (no external renderer at runtime). Regenerate with:
    python3 docs/diagrams/generate.py
    # PNGs are produced with macOS `sips`:
    sips -s format png docs/images/architecture.svg --out docs/images/architecture.png
    sips -s format png docs/images/pipeline.svg --out docs/images/pipeline.png
    sips -s format png docs/images/runtime.svg --out docs/images/runtime.png
    sips -s format png docs/images/runtime-interaction.svg --out docs/images/runtime-interaction.png
"""
from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape

FONT = "PingFang SC, Hiragino Sans GB, 'Helvetica Neue', Arial, sans-serif"
MONO = "SFMono-Regular, Menlo, Consolas, monospace"
INK = "#0F172A"
MUTED = "#64748B"
FAINT = "#94A3B8"
LINE = "#CBD5E1"
BG = "#F7F9FC"

COLORS = {
    "blue": ("#EFF6FF", "#2563EB", "#1D4ED8"),
    "teal": ("#F0FDFA", "#0D9488", "#0F766E"),
    "orange": ("#FFF7ED", "#EA580C", "#C2410C"),
    "green": ("#F0FDF4", "#16A34A", "#15803D"),
    "purple": ("#FAF5FF", "#9333EA", "#7E22CE"),
    "slate": ("#F8FAFC", "#64748B", "#475569"),
    "red": ("#FEF2F2", "#DC2626", "#B91C1C"),
}


class SVG:
    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.parts: list[str] = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}">',
            f'<rect width="{width}" height="{height}" fill="{BG}"/>',
        ]

    def add(self, markup: str) -> None:
        self.parts.append(markup)

    def rect(self, x, y, w, h, fill="#FFFFFF", stroke=LINE, rx=14, sw=1.4, dash=None) -> None:
        dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
        self.add(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="{sw}"{dash_attr}/>'
        )

    def text(self, x, y, value, size=13, weight=400, fill=INK, anchor="start", mono=False) -> None:
        family = MONO if mono else FONT
        self.add(
            f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}">{escape(str(value))}</text>'
        )

    def lines(self, x, y, items, size=12.5, lh=18, fill=MUTED, weight=400) -> None:
        for index, line in enumerate(items):
            self.text(x, y + index * lh, line, size=size, weight=weight, fill=fill)

    def pill(self, x, y, w, h, label, tone="slate", size=11.5) -> None:
        fill, stroke, fg = COLORS[tone]
        self.rect(x, y, w, h, fill, stroke, rx=h / 2, sw=1)
        self.text(x + w / 2, y + h / 2 + 4, label, size=size, weight=600, fill=fg, anchor="middle")

    def tag(self, x, y, label, tone="slate") -> None:
        fill, stroke, fg = COLORS[tone]
        self.rect(x, y, 34, 24, fill, stroke, rx=7, sw=1)
        self.text(x + 17, y + 16, label, size=11, weight=700, fill=fg, anchor="middle")

    def arrow(self, points, color="#475569", width=2, dashed=False, head=9) -> None:
        (x1, y1), (x2, y2) = points[-2], points[-1]
        import math

        angle = math.atan2(y2 - y1, x2 - x1)
        hx = x2 - head * math.cos(angle)
        hy = y2 - head * math.sin(angle)
        wing = head * 0.45
        left = (hx - wing * math.sin(angle), hy + wing * math.cos(angle))
        right = (hx + wing * math.sin(angle), hy - wing * math.cos(angle))
        dash = ' stroke-dasharray="7 6"' if dashed else ""
        d = "M " + " L ".join(f"{x} {y}" for x, y in points)
        self.add(
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" '
            f'stroke-linecap="round" stroke-linejoin="round"{dash}/>'
        )
        self.add(
            f'<polygon points="{x2},{y2} {left[0]:.1f},{left[1]:.1f} '
            f'{right[0]:.1f},{right[1]:.1f}" fill="{color}"/>'
        )

    def save(self, path: Path) -> None:
        self.add("</svg>")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(self.parts), encoding="utf-8")


def panel(svg: SVG, x, y, w, h, number, title, subtitle, tone) -> None:
    _fill, stroke, _fg = COLORS[tone]
    svg.rect(x, y, w, h, "#FFFFFF", "#E2E8F0", rx=18, sw=1.4)
    svg.rect(x, y, 6, h, stroke, stroke, rx=3, sw=0)
    svg.tag(x + 18, y + 16, number, tone)
    svg.text(x + 62, y + 34, title, size=17, weight=700)
    svg.text(x + 62, y + 55, subtitle, size=11.5, fill=MUTED)
    svg.add(
        f'<line x1="{x + 18}" y1="{y + 66}" x2="{x + w - 18}" y2="{y + 66}" '
        f'stroke="#E2E8F0" stroke-width="1"/>'
    )


def card(svg: SVG, x, y, w, h, title, body, tone, title_size=14.5, body_size=11.8) -> None:
    fill, stroke, _fg = COLORS[tone]
    svg.rect(x, y, w, h, fill, stroke, rx=11, sw=1.2)
    svg.text(x + 14, y + 23, title, size=title_size, weight=700, fill=INK)
    svg.lines(x + 14, y + 44, body, size=body_size, lh=17, fill=MUTED)


# ---------------------------------------------------------------------------
def build_architecture() -> None:
    svg = SVG(1800, 1160)
    svg.text(48, 55, "Always-on Agent · 系统架构", size=31, weight=700)
    svg.text(49, 85, "事件驱动 · 持久 Inbox · 价值过滤 · Router/Worker · Outbox · 人工确认", size=14.5, fill=MUTED)
    for label, x, w, tone in [
        ("durable", 1120, 92, "slate"),
        ("event-driven", 1222, 118, "blue"),
        ("approval-gated", 1350, 136, "purple"),
        ("ROI-aware", 1496, 104, "green"),
        ("local-first", 1610, 100, "teal"),
    ]:
        svg.pill(x, 32, w, 28, label, tone, size=11)

    # ---------------- sources ----------------
    panel(svg, 40, 120, 290, 735, "01", "事件来源", "everything becomes an event", "blue")
    sources = [
        ("Webhook", ["IM · GitHub · CI · Mail", "POST /webhook/<source>"], "blue"),
        ("本机文件", ["Desktop / Downloads", "只读文件名/大小/时间"], "teal"),
        ("系统健康", ["磁盘 < 10%", "电量 < 20% · 冷却"], "teal"),
        ("Timers", ["follow-up / recurring", "到期转成事件"], "blue"),
        ("后台任务", ["job_result", "异步 ReAct 完成"], "orange"),
        ("人工审批", ["approve / deny", "结果作为事件回来"], "purple"),
    ]
    y = 198
    for title, body, tone in sources:
        card(svg, 58, y, 254, 86, title, body, tone)
        svg.arrow([(312, y + 43), (330, y + 43)], color="#64748B", width=1.6, head=7)
        y += 104
    svg.add('<line x1="335" y1="241" x2="335" y2="721" stroke="#94A3B8" stroke-width="2"/>')
    svg.arrow([(335, 420), (352, 420)], color="#2563EB", width=2.2, head=8)
    svg.text(339, 431, "", size=10)

    # ---------------- inbox ----------------
    panel(svg, 355, 120, 425, 735, "02", "INBOX / 事件管理", "filter before spending a model call", "teal")
    card(svg, 373, 198, 389, 108, "events · SQLite", [
        "dedupe_key · status · attempts · priority",
        "queued → claimed → done / failed",
        "filtered / digested / ignored / dead",
    ], "teal")
    card(svg, 373, 320, 389, 92, "① 规则过滤", [
        "机器人 · 社交 · 重复突发 · 未授权 · 空消息",
        "确定性规则，零模型成本",
    ], "teal")
    card(svg, 373, 426, 389, 118, "② 价值评分（0–1，不调用模型）", [
        "drop < 0.2   ·   digest < 0.5   ·   wake ≥ 0.5",
        "明确请求 / 告警 / 系统事件 → 高分",
        "含糊、回执、闲聊 → 低分或摘要",
    ], "teal")
    card(svg, 373, 558, 389, 92, "③ 去抖 & 批处理", [
        "0.5s 窗口 · 按 subject / thread 聚合",
        "同一批事件只做一次 Router 决策",
    ], "teal")
    card(svg, 373, 664, 389, 78, "低价值 → 摘要队列", [
        "digest：不唤醒模型",
        "按 subject 合并后进入 Outbox",
    ], "slate")
    for y1, y2 in [(306, 320), (412, 426), (544, 558), (650, 664)]:
        svg.arrow([(567, y1), (567, y2)], color="#0D9488", width=2, head=7)
    svg.lines(375, 782, ["示例：8 个事件 → 2 唤醒 · 2 摘要 · 2 丢弃"], size=11.5, fill="#0F766E", weight=600)

    # wake path from debounce to Router
    svg.arrow([(762, 604), (790, 604), (790, 258), (840, 258)], color="#EA580C", width=2.6, head=9)
    svg.pill(784, 410, 40, 24, "wake", "orange", size=9.5)
    # digest path to outbox (bottom lane)
    svg.arrow(
        [(762, 703), (800, 703), (800, 930), (1372, 930), (1372, 395), (1398, 395)],
        color="#0D9488", width=2, dashed=True, head=8,
    )
    svg.text(1000, 946, "digest → one summary", size=10.5, fill="#0F766E")

    # ---------------- runtime ----------------
    panel(svg, 825, 120, 515, 735, "03", "RUN / 执行平面", "the model sleeps between runs", "orange")
    card(svg, 843, 198, 479, 122, "Router · 批处理决策", [
        "act / attach / speculate / ignore",
        "全局任务视图 · 线程订阅 · 合并同主题事件",
        "不执行工具，也不直接回复用户",
    ], "orange", title_size=15.2)
    card(svg, 843, 355, 230, 185, "Worker A · Session", [
        "ReAct loop", "tools + sandbox", "session log", "approval gate",
    ], "orange")
    card(svg, 1092, 355, 230, 185, "Worker B · Session", [
        "隔离任务", "并行执行", "独立上下文", "可订阅 Thread",
    ], "orange")
    svg.arrow([(1082, 320), (958, 320), (958, 352)], color="#EA580C", width=2, head=8)
    svg.arrow([(1082, 320), (1207, 320), (1207, 352)], color="#EA580C", width=2, head=8)
    svg.text(873, 548, "dispatch", size=10.5, fill="#C2410C")
    card(svg, 843, 572, 230, 108, "Deferred Tool Call", [
        "高风险工具 → 挂起", "会话休眠，不占线程", "审批结果 → 恢复同一会话",
    ], "purple", title_size=13.2)
    card(svg, 1092, 572, 230, 108, "Session log · Memory", [
        "append-only 日志", "Inline & Spill / recall", "上下文只是日志视图",
    ], "purple", title_size=13.2)
    svg.arrow([(958, 540), (958, 572)], color="#9333EA", width=1.8, head=7)
    svg.arrow([(1207, 540), (1207, 572)], color="#9333EA", width=1.8, head=7)
    card(svg, 843, 708, 479, 78, "Watchdog · 外部控制回路", [
        "心跳超时 · 任务停滞 · 审批超时 → 中断/重投/升级",
    ], "red", title_size=13.2)
    svg.arrow([(1082, 705), (1082, 542)], color="#DC2626", width=1.8, dashed=True, head=8)
    svg.text(1090, 630, "", size=10)

    # publish -> outbox
    svg.arrow(
        [(1322, 445), (1360, 445), (1360, 240), (1398, 240)],
        color="#16A34A", width=2.2, head=8,
    )

    # ---------------- outbox ----------------
    panel(svg, 1383, 120, 377, 735, "04", "OUTBOX / 投递", "priority · dedupe · retry", "green")
    card(svg, 1401, 198, 341, 126, "outbox · SQLite", [
        "approval 10 > report 5 > digest 0",
        "Worker publish / approval card",
        "dedupe_key · backoff · dead letter",
        "Dispatcher 单线程顺序投递",
    ], "green", body_size=11.2)
    card(svg, 1401, 338, 341, 92, "摘要合并", [
        "按 subject 合并低价值事件",
        "一条摘要代替 N 次打扰",
    ], "teal")
    card(svg, 1401, 448, 341, 92, "Dispatcher", [
        "claim → send → sent / retry",
        "失败退避，超过上限进死信",
    ], "green")
    card(svg, 1401, 558, 341, 126, "Channels", [
        "macOS Always-on 弹窗 / 通知",
        "Dashboard / JSON API",
        "Console / JSONL（可扩展 IM）",
    ], "green")
    card(svg, 1401, 704, 341, 92, "用户交互", [
        "确认 / 取消 · 知道了",
        "审批结果回到 Inbox 事件流",
    ], "purple")
    for y1, y2 in [(316, 338), (430, 448), (540, 558), (684, 704)]:
        svg.arrow([(1571, y1), (1571, y2)], color="#16A34A", width=2, head=7)

    # approval outcome feedback to inbox
    svg.arrow(
        [(1571, 796), (1571, 887), (567, 887), (567, 850)],
        color="#9333EA", width=2, dashed=True, head=8,
    )
    svg.text(700, 903, "approve / deny → event → resume session", size=10.5, fill="#7E22CE")

    # ---------------- storage ----------------
    svg.rect(40, 965, 1720, 120, "#FFFFFF", "#CBD5E1", rx=16, sw=1.2)
    svg.text(60, 994, "05 · 持久状态", size=16, weight=700)
    svg.text(190, 994, "SQLite WAL · single writer · 进程重启可恢复", size=11.5, fill=MUTED)
    tabs = [
        ("events", 60, 72), ("threads", 142, 74), ("tasks", 226, 66), ("sessions + log", 302, 142),
        ("runs", 454, 60), ("timers", 524, 70), ("approvals", 604, 92), ("outbox", 706, 76),
        ("memory", 792, 78), ("artifacts", 880, 92), ("jobs", 982, 58), ("metrics", 1050, 76),
    ]
    for label, x, w in tabs:
        svg.rect(x, 1008, w, 26, "#F1F5F9", "#CBD5E1", rx=7, sw=1)
        svg.text(x + w / 2, 1026, label, size=10.5, fill="#334155", anchor="middle", mono=True)
    svg.text(1150, 1026, "Session 日志 ≠ 上下文窗口；上下文压缩不丢日志", size=10.8, fill=MUTED)
    svg.text(60, 1062, "启动恢复：claimed → queued · sending → pending · running → interrupted", size=11, fill=MUTED)
    svg.text(60, 1080, "同一 AOA_HOME 同时只允许一个 Runtime；外部副作用需幂等。", size=11, fill=MUTED)

    svg.text(48, 1125, "参考 Anthropic《Building always-on agents》与 DeepSeek Harness《Super-agent》公开架构；本图为独立实现示意，未复制原图。", size=10.5, fill=FAINT)
    svg.text(1320, 1125, "实线 = 事件/投递流 · 虚线 = 回馈/控制", size=10.5, fill=MUTED)
    svg.save(Path(__file__).resolve().parents[1] / "images" / "architecture.svg")


# ---------------------------------------------------------------------------
def build_pipeline() -> None:
    svg = SVG(1800, 640)
    svg.text(48, 55, "事件流水线 · 8 个事件如何只唤醒 2 次模型", size=29, weight=700)
    svg.text(49, 84, "event → inbox（规则 + 价值 + 去抖）→ run → outbox（优先级 + 去重 + 摘要）→ 用户", size=14, fill=MUTED)

    # events
    svg.rect(48, 128, 250, 390, "#FFFFFF", "#E2E8F0", rx=16, sw=1.2)
    svg.text(68, 158, "突发事件", size=16, weight=700)
    svg.text(68, 180, "8 events", size=11.5, fill=MUTED)
    event_rows = [
        ("请求 ×1", "帮我跑完整回归", "orange"),
        ("文件 ×2", "Desktop / Downloads", "teal"),
        ("系统 ×1", "磁盘 8.5%", "orange"),
        ("闲聊 ×1", "“是不是有点慢？”", "slate"),
        ("噪音 ×3", "joined / +1 / 已阅", "slate"),
    ]
    y = 210
    for name, detail, tone in event_rows:
        fill, stroke, _fg = COLORS[tone]
        svg.rect(66, y, 214, 50, fill, stroke, rx=8, sw=1)
        svg.text(78, y + 21, name, size=11.5, weight=700, fill=INK)
        svg.text(78, y + 38, detail, size=10, fill=MUTED)
        y += 58
    svg.text(68, 500, "2 wake · 2 digest · 4 drop", size=10.5, fill=MUTED, mono=True)

    # inbox
    svg.rect(338, 128, 400, 390, "#FFFFFF", "#E2E8F0", rx=16, sw=1.2)
    svg.tag(356, 144, "02", "teal")
    svg.text(400, 162, "Inbox", size=16, weight=700)
    svg.text(456, 162, "价值过滤 ≈ 1ms，不调用模型", size=10.5, fill=MUTED)
    steps = [
        ("规则过滤", "2 噪音 → 丢弃", "#64748B"),
        ("价值评分", "2 低价值 → 摘要 / 丢弃", "#0D9488"),
        ("去抖 + 聚合", "0.5s → 按 subject 合并", "#0D9488"),
        ("只唤醒有价值的", "2 事件 → Router 1 批", "#EA580C"),
    ]
    y = 188
    for title, detail, color in steps:
        svg.rect(356, y, 364, 70, "#F8FAFC", "#E2E8F0", rx=9, sw=1)
        svg.text(370, y + 24, title, size=12.5, weight=700)
        svg.text(370, y + 44, detail, size=10.8, fill=MUTED)
        svg.add(f'<rect x="356" y="{y}" width="5" height="70" rx="2.5" fill="{color}"/>')
        y += 80
    svg.arrow([(298, 320), (338, 320)], color="#2563EB", width=2.4, head=9)

    # branches
    branch_x = 805
    svg.rect(branch_x, 128, 330, 86, "#F8FAFC", "#CBD5E1", rx=11, sw=1.2)
    svg.text(branch_x + 16, 152, "drop · 4 条", size=13, weight=700, fill="#475569")
    svg.text(branch_x + 16, 173, "规则 2 + 价值 2 · 只审计，不打扰", size=10.5, fill=MUTED)
    svg.text(branch_x + 16, 194, "zero model cost", size=10, fill="#64748B", mono=True)

    svg.rect(branch_x, 240, 330, 110, "#F0FDFA", "#0D9488", rx=11, sw=1.2)
    svg.text(branch_x + 16, 266, "digest · 2 条 → 1 条摘要", size=13, weight=700, fill="#0F766E")
    svg.text(branch_x + 16, 289, "不唤醒模型 · 15s 合并", size=10.5, fill=MUTED)
    svg.text(branch_x + 16, 310, "Outbox 摘要消息 → 通知", size=10.5, fill=MUTED)
    svg.text(branch_x + 16, 332, "多目录按 subject 合并", size=10.5, fill=MUTED)

    svg.rect(branch_x, 376, 330, 110, "#FFF7ED", "#EA580C", rx=11, sw=1.2)
    svg.text(branch_x + 16, 402, "wake · 2 条", size=13, weight=700, fill="#C2410C")
    svg.text(branch_x + 16, 425, "请求 1 + 系统告警 1 → Router", size=10.5, fill=MUTED)
    svg.text(branch_x + 16, 447, "4 Runs · 工具 / 审批 / 恢复", size=10.5, fill=MUTED)
    svg.text(branch_x + 16, 469, "复杂任务才值得", size=10.5, fill=MUTED)

    svg.arrow([(738, 171), (805, 171)], color="#64748B", width=1.8, dashed=True, head=8)
    svg.arrow([(738, 295), (805, 295)], color="#0D9488", width=2, dashed=True, head=8)
    svg.arrow([(738, 430), (805, 430)], color="#EA580C", width=2.2, head=8)
    svg.arrow([(1135, 295), (1180, 295)], color="#0D9488", width=2, dashed=True, head=8)

    # outbox
    svg.rect(1180, 128, 300, 240, "#FFFFFF", "#E2E8F0", rx=16, sw=1.2)
    svg.tag(1198, 144, "04", "green")
    svg.text(1242, 162, "Outbox", size=16, weight=700)
    svg.text(1312, 162, "priority · dedupe", size=10.5, fill=MUTED)
    svg.rect(1198, 182, 264, 54, "#F0FDF4", "#16A34A", rx=8, sw=1)
    svg.text(1212, 204, "3 messages", size=12, weight=700, fill="#15803D")
    svg.text(1212, 222, "1 digest + 2 reports · 审批优先", size=10.5, fill=MUTED)
    svg.rect(1198, 246, 264, 46, "#F8FAFC", "#E2E8F0", rx=8, sw=1)
    svg.text(1212, 267, "retry / dead letter", size=10.8, weight=600, fill="#475569")
    svg.text(1212, 283, "投递失败指数退避", size=10, fill=MUTED)
    svg.rect(1198, 302, 264, 46, "#F8FAFC", "#E2E8F0", rx=8, sw=1)
    svg.text(1212, 323, "Channels", size=10.8, weight=600, fill="#475569")
    svg.text(1212, 339, "Always-on 弹窗 / 通知 / 面板", size=10, fill=MUTED)

    # run
    svg.rect(1180, 410, 300, 108, "#FFF7ED", "#EA580C", rx=12, sw=1.2)
    svg.text(1198, 436, "Run · 2 Workers / 4 runs", size=13, weight=700, fill="#C2410C")
    svg.text(1198, 459, "Router 决策 → Worker 隔离执行", size=10.5, fill=MUTED)
    svg.text(1198, 480, "高风险工具 → 审批弹窗", size=10.5, fill=MUTED)
    svg.text(1198, 500, "完成后会话休眠", size=10.5, fill=MUTED)
    svg.arrow([(1150, 430), (1180, 430)], color="#EA580C", width=2.2, head=8)
    svg.arrow([(1330, 410), (1330, 368)], color="#16A34A", width=2, head=8)

    # human
    svg.rect(1520, 150, 240, 200, "#FFFFFF", "#E2E8F0", rx=16, sw=1.2)
    svg.tag(1538, 166, "05", "purple")
    svg.text(1582, 184, "用户交互", size=16, weight=700)
    svg.rect(1538, 202, 204, 54, "#FAF5FF", "#9333EA", rx=8, sw=1)
    svg.text(1552, 224, "Always-on 弹窗", size=11.5, weight=700, fill="#7E22CE")
    svg.text(1552, 242, "确认 / 取消 / 知道了", size=10.5, fill=MUTED)
    svg.text(1538, 286, "审批结果回到同一 Session", size=10.5, fill=MUTED)
    svg.text(1538, 306, "不需要重新开始任务", size=10.5, fill=MUTED)
    svg.text(1538, 330, "30 分钟 · 品牌标识", size=10.5, fill=MUTED)
    svg.arrow([(1480, 250), (1520, 250)], color="#16A34A", width=2.2, head=8)
    svg.arrow([(1520, 430), (1480, 430)], color="#9333EA", width=2, dashed=True, head=8)

    # ROI
    svg.rect(48, 548, 1712, 58, "#ECFDF5", "#16A34A", rx=12, sw=1.2)
    svg.text(70, 584, "ROI：8 个事件 → 2 次模型唤醒 · 4 次 Run · 4 条过滤 + 2 条摘要合并（6/8 不触发模型）", size=15.5, weight=700, fill="#15803D")
    svg.text(1430, 584, "模型只处理需要决策/修复的事件", size=11.5, fill="#166534")
    svg.save(Path(__file__).resolve().parents[1] / "images" / "pipeline.svg")




# ---------------------------------------------------------------------------
def build_runtime() -> None:
    # A deliberately sparse diagram in the visual language of Anthropic's
    # always-on agent article: three zones, one main path, numbered arrows.
    BG = "#F6F3EC"
    ZONE = "#F0EBE1"
    INK = "#211C17"
    MUTED = "#6E6458"
    ORANGE = "#C2410C"
    TAN = "#F7E8D6"
    WHITE = "#FFFFFF"
    ZSTROKE = "#E5DCCD"

    svg = SVG(1800, 1160)
    svg.rect(0, 0, 1800, 1160, BG, BG, rx=0, sw=0)
    svg.text(48, 55, "Always-on runtime", size=32, weight=700, fill=INK)
    svg.text(49, 86, "一个任务如何被唤醒、执行并回到人 · 参考 Anthropic 五原语与 DeepSeek Router/Worker 重绘", size=13.5, fill=MUTED)
    svg.pill(1250, 31, 105, 27, "sleep → run", "slate", size=10)
    svg.pill(1365, 31, 98, 27, "SQLite", "slate", size=10)
    svg.pill(1473, 31, 112, 27, "at-least-once", "slate", size=10)
    svg.pill(1595, 31, 90, 27, "local-first", "slate", size=10)

    def zone(x, y, w, h, number, title, subtitle):
        svg.rect(x, y, w, h, ZONE, ZSTROKE, rx=18, sw=1)
        svg.text(x + 22, y + 28, number, size=10, weight=700, fill=ORANGE)
        svg.text(x + 49, y + 28, title, size=10, weight=700, fill=INK)
        svg.text(x + 22, y + 48, subtitle, size=10.5, fill=MUTED)

    def box(x, y, w, h, title, subtitle="", *, fill=WHITE, stroke=INK, title_size=14.5):
        svg.rect(x, y, w, h, fill, stroke, rx=11, sw=1.8)
        svg.text(x + 14, y + 25, title, size=title_size, weight=700, fill=INK)
        if subtitle:
            svg.text(x + 14, y + 44, subtitle, size=10.5, fill=MUTED)

    def step(x, y, number, label):
        svg.text(x, y, number, size=10, weight=700, fill=ORANGE)
        svg.text(x + 12, y, label, size=9.5, weight=600, fill=ORANGE)

    def row(x, y, w, when, what, status, tone="pending"):
        svg.rect(x, y, w, 40, WHITE, "#E4DCCF", rx=7, sw=1)
        svg.text(x + 12, y + 17, when, size=10, fill=MUTED)
        svg.text(x + 12, y + 32, what, size=10.5, fill=INK)
        color = ORANGE if tone == "pending" else "#9A9082"
        svg.text(x + w - 12, y + 25, status, size=10, weight=600, fill=color, anchor="end")

    zone(40, 130, 440, 730, "01", "WHAT STARTS A RUN", "事件与定时器只负责把工作放进 Inbox")
    zone(500, 130, 760, 730, "02", "WHAT A RUN WORKS WITH", "Router 派发；Worker 带着上下文与能力完成整个任务")
    zone(1280, 130, 480, 730, "03", "WHAT LEAVES A RUN", "Outbox 决定什么时候、以什么形式到达人")

    # ---- left: triggers
    box(64, 180, 190, 82, "Event sources", "webhook · files · jobs")
    box(274, 180, 182, 82, "Timers", "follow-up / schedule")
    box(64, 300, 190, 72, "Handler", "HTTP · write event")
    box(274, 300, 182, 72, "Scheduler", "poll due timers")

    svg.arrow([(159, 262), (159, 300)], color=ORANGE, width=1.8, head=8)
    svg.text(172, 282, "event", size=9.5, fill=MUTED)
    svg.arrow([(365, 262), (365, 300)], color=ORANGE, width=1.8, head=8)
    svg.text(378, 282, "due", size=9.5, fill=MUTED)
    svg.arrow([(159, 372), (159, 420)], color=ORANGE, width=1.8, head=8)
    step(172, 397, "1", "write event")
    svg.arrow([(365, 372), (365, 420)], color=ORANGE, width=1.8, head=8)
    step(378, 397, "2", "add event")

    svg.rect(64, 420, 392, 220, TAN, ORANGE, rx=12, sw=2)
    svg.text(84, 449, "Event Inbox", size=16, weight=700, fill=INK)
    svg.text(190, 449, "durable table", size=10.5, fill=MUTED)
    row(84, 465, 352, "09:00", "A record changed · webhook", "pending")
    row(84, 511, 352, "14:02", "A background job finished", "pending")
    row(84, 557, 352, "14:05", "The user sent a message", "done", tone="done")
    svg.text(84, 620, "dedupe · status · retry", size=9.5, fill=MUTED)

    svg.arrow(
        [(456, 530), (490, 530), (490, 240), (524, 240)],
        color=ORANGE, width=2.2, head=9,
    )
    step(462, 550, "3", "wake / claim")

    # ---- middle: router and worker
    box(524, 205, 180, 70, "Pump", "poll · claim batch", title_size=13)
    box(734, 195, 250, 90, "Router", "single-flight · no tools", title_size=15)
    svg.text(748, 264, "act · attach · ignore · speculate", size=9.5, fill=MUTED)
    svg.arrow([(704, 240), (734, 240)], color=ORANGE, width=2, head=8)
    step(708, 226, "4", "route")

    box(620, 350, 480, 120, "Worker · a full task", "one task · isolated session · full tool loop", title_size=17)
    svg.text(636, 420, "ReAct / plan-execute / workflow", size=10.5, fill=MUTED)
    svg.pill(1006, 360, 78, 22, "run pool 4", "slate", size=9)
    svg.arrow([(859, 285), (859, 350)], color=ORANGE, width=2.2, head=9)
    step(872, 320, "5", "create Task + Session")

    # context / policy / hands
    box(540, 520, 250, 100, "Context", "", title_size=13.5)
    svg.text(554, 565, "session log · memory", size=10, fill=MUTED)
    svg.text(554, 583, "profile / persona · artifacts", size=10, fill=MUTED)
    svg.text(554, 601, "event + task + thread", size=10, fill=MUTED)
    box(810, 520, 200, 100, "Policy", "", title_size=13.5)
    svg.text(824, 565, "permissions · risk", size=10, fill=MUTED)
    svg.text(824, 583, "deferred approval", size=10, fill=MUTED)
    svg.text(824, 601, "budget · scope", size=10, fill=MUTED)
    box(1030, 520, 210, 100, "Hands", "", title_size=13.5)
    svg.text(1044, 565, "tools + sandbox", size=10, fill=MUTED)
    svg.text(1044, 583, "code · search · voice", size=10, fill=MUTED)
    svg.text(1044, 601, "capability providers", size=10, fill=MUTED)

    svg.arrow([(740, 470), (665, 520)], color=INK, width=1.5, head=7)
    svg.arrow([(860, 470), (910, 520)], color=INK, width=1.5, head=7)
    svg.arrow([(1000, 470), (1135, 520)], color=INK, width=1.5, head=7)
    svg.text(668, 500, "reads / writes", size=9, fill=MUTED)
    svg.text(920, 500, "checks", size=9, fill=MUTED)
    svg.text(1120, 500, "uses", size=9, fill=MUTED)

    # publish
    svg.arrow([(1100, 410), (1304, 410)], color=ORANGE, width=2.2, head=9)
    step(1152, 397, "6", "publish")

    # ---- right: outbox and human
    svg.rect(1304, 180, 432, 230, TAN, ORANGE, rx=12, sw=2)
    svg.text(1324, 209, "Outbox", size=16, weight=700, fill=INK)
    svg.text(1390, 209, "durable table", size=10.5, fill=MUTED)
    row(1324, 225, 392, "09:00", "The export failed", "sent", tone="done")
    row(1324, 271, 392, "14:10", "Approve a refund?", "pending")
    row(1324, 317, 392, "15:05", "The report is ready", "pending")
    svg.text(1324, 380, "priority · dedupe · retry · digest", size=9.5, fill=MUTED)

    box(1304, 450, 190, 72, "Dispatcher", "claim · send · retry", title_size=13)
    svg.arrow([(1400, 410), (1400, 450)], color=ORANGE, width=2, head=8)
    step(1412, 430, "7", "deliver")

    svg.rect(1520, 450, 216, 100, WHITE, INK, rx=11, sw=1.8)
    svg.add(f'<circle cx="1552" cy="484" r="10" fill="{INK}"/>')
    svg.add(f'<path d="M1534 516 C1534 498 1570 498 1570 516" fill="none" stroke="{INK}" stroke-width="8" stroke-linecap="round"/>')
    svg.text(1584, 483, "User", size=14, weight=700, fill=INK)
    svg.text(1584, 503, "approve · answer", size=10, fill=MUTED)
    svg.text(1584, 521, "the human in the loop", size=9.5, fill=MUTED)
    svg.arrow([(1494, 486), (1520, 486)], color=ORANGE, width=2, head=8)

    # human answer becomes a new event
    svg.arrow(
        [(1628, 550), (1628, 790), (260, 790), (260, 640)],
        color=INK, width=1.7, dashed=True, head=8,
    )
    svg.text(800, 810, "8", size=10, weight=700, fill=ORANGE)
    svg.text(812, 810, "answer / approval as a new event", size=10, fill=MUTED)

    # ---- run lifecycle strip
    svg.rect(40, 885, 1720, 102, "#FBF8F2", ZSTROKE, rx=14, sw=1)
    svg.text(62, 912, "RUN LIFECYCLE", size=9.5, weight=700, fill=ORANGE)
    svg.text(62, 932, "most of the time asleep; wake only for an event", size=10, fill=MUTED)
    svg.add('<line x1="180" y1="950" x2="1710" y2="950" stroke="#D8CEBF" stroke-width="2"/>')
    phases = [
        (240, "asleep", "#9A9082"),
        (500, "event arrives", ORANGE),
        (760, "run / session", INK),
        (1020, "agent loop", INK),
        (1280, "write state", INK),
        (1540, "asleep", "#9A9082"),
    ]
    for x, label, color in phases:
        svg.add(f'<circle cx="{x}" cy="950" r="7" fill="{color}"/>')
        svg.text(x, 977, label, size=10, fill=color, anchor="middle")
    svg.text(1650, 940, "repeat", size=9, fill=MUTED)

    # ---- durable state
    svg.rect(40, 1002, 1720, 48, "#FBF8F2", ZSTROKE, rx=10, sw=1)
    svg.text(62, 1031, "DURABLE STATE · SQLite WAL · single writer", size=9.5, weight=700, fill=INK)
    svg.text(470, 1031, "events · sessions · runs · approvals · outbox · memory · artifacts", size=9.5, fill=MUTED)
    svg.text(1502, 1031, "restart recovery", size=9.5, fill=MUTED)

    svg.text(48, 1102, "Redrawn from Anthropic《Building always-on agents》(event inbox · timers · memory · permissions · outbox) and DeepSeek Harness Router/Worker.", size=9.5, fill=MUTED)
    svg.text(48, 1120, "本图按本仓库实现调整：Pump、Router、Worker、profile/persona、capabilities 与 SQLite 状态。不是原图复制。", size=9.5, fill=MUTED)
    svg.save(Path(__file__).resolve().parents[1] / "images" / "runtime.svg")


def build_interaction() -> None:
    svg = SVG(1800, 1200)
    svg.text(48, 52, "Runtime 交互图 · 从事件到用户确认", size=31, weight=700)
    svg.text(49, 82, "实线：主动路径 · 虚线：回馈 / 异步 · 同一个 Runtime 内完成 Inbox → Run → Outbox 闭环", size=14, fill=MUTED)
    svg.pill(1280, 30, 112, 27, "run pool 4", "slate", size=10)
    svg.pill(1402, 30, 138, 27, "1 Run / session", "slate", size=10)
    svg.pill(1550, 30, 130, 27, "local-first", "green", size=10)

    lanes = [
        (150, "EVENT SOURCE", "webhook / file / timer", "blue"),
        (390, "INBOX", "persist · triage · debounce", "teal"),
        (630, "PUMP", "30ms loop", "slate"),
        (870, "ROUTER", "single-flight", "orange"),
        (1110, "WORKER", "ReAct Session", "orange"),
        (1350, "OUTBOX", "priority · retry", "green"),
        (1590, "HUMAN", "macOS / dashboard", "purple"),
    ]
    for x, title, subtitle, tone in lanes:
        fill, stroke, fg = COLORS[tone]
        svg.rect(x - 100, 125, 200, 78, fill, stroke, rx=10, sw=1.3)
        svg.text(x, 150, title, size=12, weight=700, fill=INK, anchor="middle")
        svg.text(x, 170, subtitle, size=9.5, fill=MUTED, anchor="middle")
        svg.add(f'<line x1="{x}" y1="203" x2="{x}" y2="1000" stroke="#CBD5E1" stroke-width="1" stroke-dasharray="4 6"/>')

    def badge(x, y, n, tone):
        color = COLORS[tone][1]
        svg.add(f'<circle cx="{x}" cy="{y}" r="10" fill="{color}"/>')
        svg.text(x, y + 3.5, str(n), size=9.5, weight=700, fill="#FFFFFF", anchor="middle")

    def label(x, y, text, tone="muted"):
        color = {"muted": MUTED, "blue": "#1D4ED8", "teal": "#0F766E", "orange": "#C2410C", "green": "#15803D", "purple": "#7E22CE"}.get(tone, MUTED)
        svg.text(x, y, text, size=10, fill=color, anchor="middle")

    # 1 source -> inbox
    svg.arrow([(250, 255), (290, 255)], color="#2563EB", width=2, head=7)
    badge(270, 237, 1, "blue")
    label(270, 278, "event(s)", "blue")
    # 2 inbox -> pump
    svg.arrow([(490, 315), (530, 315)], color="#0D9488", width=2, head=7)
    badge(510, 297, 2, "teal")
    label(510, 338, "triage: rule + value + debounce", "teal")
    # branch note
    svg.pill(530, 365, 200, 23, "drop / digest / wake", "orange", size=9.5)
    label(630, 405, "drop: 不产生 Run  ·  digest: 合并到 Outbox", "muted")
    # digest lane
    svg.arrow([(630, 430), (1350, 430)], color="#0D9488", width=1.6, dashed=True, head=7)
    label(940, 418, "digest: 低价值事件合并，不调用模型", "teal")
    # 3 pump -> router
    svg.arrow([(630, 470), (870, 470)], color="#EA580C", width=2.2, head=7)
    badge(750, 452, 3, "orange")
    label(750, 493, "wake batch · Router 决策", "orange")
    # 4 router -> worker
    svg.arrow([(870, 535), (1110, 535)], color="#EA580C", width=2.2, head=7)
    badge(990, 517, 4, "orange")
    label(990, 558, "create Task + Session", "orange")
    # 5 worker self
    svg.arrow([(1110, 590), (1185, 590), (1185, 625), (1110, 625)], color="#EA580C", width=1.7, head=7)
    badge(1185, 575, 5, "orange")
    label(1245, 607, "ReAct · tools · sandbox · session log", "orange")
    # 6 approval worker -> outbox
    svg.arrow([(1110, 665), (1350, 665)], color="#16A34A", width=2, head=7)
    badge(1230, 647, 6, "green")
    label(1230, 688, "high-risk → approval card", "green")
    # 7 outbox -> human
    svg.arrow([(1350, 715), (1590, 715)], color="#16A34A", width=2, head=7)
    badge(1470, 697, 7, "green")
    label(1470, 738, "approval card / alert / digest", "green")
    # 8 human -> inbox
    svg.arrow([(1590, 770), (390, 770)], color="#9333EA", width=1.8, dashed=True, head=7)
    badge(1510, 752, 8, "purple")
    label(1050, 793, "approve / deny → 新事件", "purple")
    # 9 inbox -> worker
    svg.arrow([(390, 820), (1110, 820)], color="#9333EA", width=1.8, dashed=True, head=7)
    badge(440, 802, 9, "purple")
    label(870, 843, "approval result → resume same session", "purple")
    # 10 worker -> outbox publish
    svg.arrow([(1110, 890), (1350, 890)], color="#16A34A", width=2.2, head=7)
    badge(1230, 872, 10, "green")
    label(1230, 913, "publish report / finish", "green")
    # 11 outbox -> human deliver
    svg.arrow([(1350, 940), (1590, 940)], color="#16A34A", width=2, head=7)
    badge(1470, 922, 11, "green")
    label(1470, 963, "popup / notification / dashboard", "green")
    # 12 human -> inbox new instruction
    svg.arrow([(1590, 990), (390, 990)], color="#9333EA", width=1.7, dashed=True, head=7)
    badge(1510, 972, 12, "purple")
    label(1050, 1013, "new instruction / ack → 下一个事件", "purple")

    # callouts
    svg.rect(48, 1070, 500, 52, "#F8FAFC", "#CBD5E1", rx=9, sw=1)
    svg.text(63, 1090, "DROP", size=9, weight=700, fill="#64748B")
    svg.text(63, 1108, "只审计，不创建 Run，不调用模型", size=10, fill=MUTED)
    svg.rect(562, 1070, 500, 52, "#F0FDFA", "#99F6E4", rx=9, sw=1)
    svg.text(577, 1090, "DIGEST", size=9, weight=700, fill="#0F766E")
    svg.text(577, 1108, "按 subject 合并，进入 Outbox，不唤醒 Worker", size=10, fill=MUTED)
    svg.rect(1076, 1070, 676, 52, "#FFF7ED", "#FED7AA", rx=9, sw=1)
    svg.text(1091, 1090, "WAKE / APPROVAL", size=9, weight=700, fill="#C2410C")
    svg.text(1091, 1108, "Router 单飞；run pool 并列；高风险调用挂起会话，审批后恢复", size=10, fill=MUTED)

    svg.text(48, 1155, "按 runtime.py 绘制：pump/scheduler/digest/outbox/watchdog 为 daemon threads；Router 和 Worker 共用 run pool；审批结果是下一条事件。", size=9.8, fill=FAINT)
    svg.text(48, 1175, "这张图是交互时序；组件/线程/持久状态见 docs/images/runtime.png。", size=9.8, fill=FAINT)
    svg.save(Path(__file__).resolve().parents[1] / "images" / "runtime-interaction.svg")


if __name__ == "__main__":
    build_architecture()
    build_pipeline()
    build_runtime()
    build_interaction()
    print("wrote docs/images/architecture.svg, pipeline.svg, runtime.svg and runtime-interaction.svg")
