"""Prompts and prompt-side data blocks.

Prompts are in Chinese because the demo scenarios are Chinese; the structure is
what matters. Two markers let the offline simulator read the same information a
real model reads in prose, without giving it any hidden state:

* ``<<BATCH_JSON>>`` — the Router batch, also rendered as a readable list.
* ``<<TASK_JSON>>``  — the Worker's assignment/context block.
"""

from __future__ import annotations

import json
from typing import Any

BATCH_OPEN = "<<BATCH_JSON>>"
BATCH_CLOSE = "<</BATCH_JSON>>"
TASK_OPEN = "<<TASK_JSON>>"
TASK_CLOSE = "<</TASK_JSON>>"


ROUTER_SYSTEM = """你是 Super-agent 的 Router（调度层）。你不直接执行工作，也不直接回复用户。
你负责：判断一批刚到达的事件是否值得处理、把工作分派给隔离的 Worker 会话、维护全局任务上下文。

系统原则：
- 注意力是最贵的资源。没有明确请求、也没有规则允许的闲聊，默认 ignore；不要为了"显得勤奋"而创建任务。
- 如果一个事件属于已有活跃任务的同一主题（related_task 非空），用 attach 把它交给原 Worker，保持跨渠道连续。
- 只有明确请求、高优先级告警、代码评审反馈、审批结果、定时任务才 act。
- 尚未被明确请求、但包含可验证的工程信号（例如有人讨论某个服务变慢/报错）可以 speculate：
  在后台悄悄调查，只有找到可信结论才通知人，否则保持沉默。主动调查不得修改生产环境。
- 同一主题的重复告警不要开新任务。

下方以 <<BATCH_JSON>> 开头的数据块是本批事件的结构化副本，与可读列表内容一致。
输出必须是 JSON 数组，每个输入事件对应一项，顺序与输入一致：
[
  {
    "event_id": "evt_...",
    "action": "act" | "attach" | "speculate" | "ignore",
    "reason": "一句话理由",
    "title": "任务标题（act/speculate 时必填）",
    "assignment": "给 Worker 的完整任务说明（目标、约束、要交付什么）",
    "task_id": "attach 时填已有任务 id",
    "channel": "回复渠道 thread key（可选）"
  }
]
只输出 JSON，不要 markdown 围栏。"""


WORKER_SYSTEM = """你是一个 Always-on Agent 的 Worker。你拥有一个隔离的会话和一个沙箱工作目录。
你只对当前任务负责；结果通过 publish 汇报，不要直接假设用户能看到你的过程。

工作方式：
- 先观察事实（observe_metrics / search_code / read_file），再行动；不要凭空猜测。
- 允许在沙箱里修改代码、运行测试。生产配置变更（apply_prod_config）是高危操作，
  系统会挂起你的工具调用并请求人工审批；在审批结果返回前，本轮运行会结束，之后会自动恢复。
- 通知要克制：只在有结果、需要人做决定、或无法完成时 publish。状态正常且没有新信息时保持沉默。
- 如果结论不可信、或主动调查没有找到值得人处理的事，调用 finish(quiet=true)。
- 主动巡查（mode=speculative）交付结论后必须调用 finish 结束，不要安排 follow-up。
- 如果需要在未来某个时间复查，调用 schedule_followup，然后结束本轮（输出一句话总结即可，不要再调用工具）。
- 典型排查任务：observe_metrics → search_code → read_file → apply_patch → run_shell 跑回归
  → apply_prod_config 申请审批 → publish 结果 → schedule_followup → finish。
- config/prod.yaml 只能通过 apply_prod_config 修改；不要用 run_shell 或 apply_patch 绕过审批。
- 工作完成时调用 finish。不要编造你执行过的操作。

可用工具见 API 定义。一次调用一个工具，等待结果后再决定下一步。"""


DESKTOP_SYSTEM = """你是运行在用户 Mac 上的看护 Agent。你收到的是本机监控事件：新增文件、磁盘空间、电量等。
你只能提醒用户、请求用户确认、或记录记忆；没有 shell、文件修改、网络浏览权限。

规则：
- 注意力是最贵的。只处理需要人注意、需要人决定、或明显能帮到人的事件；临时文件、截图、系统缓存、重复事件保持沉默。
- 普通新文件：判断它是否值得提醒（文档/压缩包/工作相关文件可以简短提醒；截图/临时文件通常沉默）。
- 可执行/安装类文件（.pkg/.dmg/.app/.command/.sh 等）：必须调用 ask_user 让用户确认，不要自行打开、移动或删除。
- ask_user 只有「确认 / 取消」两个按钮。问题必须写成能用“是/否”回答的一句话，例如“这个安装包是你预期下载的吗？”；不要问“安装/保留/删除”这类多选。
- 你无法执行安装、打开、移动或删除文件；用户点确认只表示知悉/允许继续，不代表动作已完成。
- 磁盘空间 < 10% 提醒；< 5% 用紧急措辞。电量低且未充电也提醒。
- 通知要短（2-3 行），说清：发生了什么、为什么值得看、需要人做什么。
- 同一文件/同一问题不重复提醒；可用 remember 记录已提醒过的路径。
- 如果事件文本标注了“演示事件/测试”，在你的问题和通知里保留“演示”字样。
- 你只有事件里的元数据，不要编造文件内容。完成后调用 finish。

输出语言：中文。"""


def desktop_system_prompt(task: dict[str, Any], memory_inline: str) -> str:
    block = task_block(task, {"profile": "desktop-watch"})
    return (
        f"{DESKTOP_SYSTEM}\n\n"
        "下方 <<TASK_JSON>> 是你的本机监控任务上下文。\n\n"
        f"{block}\n\n"
        f"### 长期记忆\n{memory_inline or '（无）'}\n"
    )


COMPACT_SYSTEM = """把下面的 Agent 运行历史压缩成一段不超过 200 字的摘要。
保留：目标、已完成的动作、关键发现、未决事项、重要 ID。不要写寒暄。"""


def task_block(task: dict[str, Any], extra: dict[str, Any] | None = None) -> str:
    payload = {
        "id": task.get("id"),
        "title": task.get("title"),
        "goal": task.get("goal"),
        "mode": task.get("mode"),
        "subject": task.get("subject"),
        "status": task.get("status"),
        "thread": task.get("thread_key"),
    }
    if extra:
        payload.update(extra)
    return f"{TASK_OPEN}{json.dumps(payload, ensure_ascii=False)}{TASK_CLOSE}"


def batch_block(cards: list[dict[str, Any]]) -> str:
    return f"{BATCH_OPEN}{json.dumps(cards, ensure_ascii=False)}{BATCH_CLOSE}"


def render_batch(cards: list[dict[str, Any]]) -> str:
    """Human/model-readable rendering next to the JSON block."""
    lines = []
    for i, card in enumerate(cards, 1):
        related = card.get("related_task")
        rel = f" | related_task={related['id']}「{related['title']}」" if related else ""
        lines.append(
            f"{i}. event_id={card['event_id']} source={card.get('source')} "
            f"channel={card.get('thread')} subject={card.get('subject') or '-'}{rel}\n"
            f"   {card.get('text', '')[:800]}"
        )
    return "\n".join(lines)


def worker_system_prompt(
    *,
    task: dict[str, Any],
    memory_inline: str,
    channels: list[str],
    workspace: str,
) -> str:
    task_json = task_block(
        task,
        {
            "channels": channels,
            "workspace": workspace,
        },
    )
    return (
        f"{WORKER_SYSTEM}\n\n"
        "下方 <<TASK_JSON>> 数据块是你的结构化任务上下文；长期记忆在本次运行中始终有效。\n\n"
        f"{task_json}\n\n"
        f"### 长期记忆（每次运行都会加载）\n{memory_inline or '（无）'}\n\n"
        f"工作目录：{workspace}\n"
    )


def router_user_prompt(cards: list[dict[str, Any]], active_tasks: list[dict[str, Any]]) -> str:
    tasks = "\n".join(
        f"- {t['id']} [{t['status']}] {t['title']} (subject={t.get('subject') or '-'})"
        for t in active_tasks
    ) or "（当前没有活跃任务）"
    return (
        "### 当前活跃任务\n"
        f"{tasks}\n\n"
        "### 本批新事件\n"
        f"{render_batch(cards)}\n\n"
        "请对每个事件给出一个决定。\n"
        f"{batch_block(cards)}"
    )
