# 内部设计

本文是开发者视角的实现说明：组件边界、状态机、并发模型、故障处理与扩展点。概念层的映射见 [README](../README.md)。

## 图示

![Always-on Agent 系统架构](images/architecture.png)

**图 1 · 系统架构。** 从事件来源进入持久 Inbox，经规则/价值过滤后只有 `wake` 事件才会进入 Router/Worker；Worker 的发布与审批都经过 Outbox，最后到达 Apple 弹窗、面板或 IM。底部是同一份 SQLite 持久状态。

![事件流水线](images/pipeline.png)

**图 2 · 事件流水线。** 一次 8 个事件的洪峰：规则丢弃 2、价值丢弃 2、摘要合并 2（1 条 Outbox 摘要）、模型唤醒 2；最终 3 条消息到达用户。

![Runtime 运行架构](images/runtime.png)

**图 3 · Always-on runtime 架构。** 左区是唤醒源（Event sources、Timers、Handler、Scheduler、Event Inbox），中区是 Router → Worker 以及 Context / Memory / Profile、Policy、Tools & Sandbox / Capabilities，右区是 Outbox → Dispatcher → User。底部是 Run 生命周期与 SQLite 持久状态。结构参考 Anthropic 的五原语，并加入 DeepSeek Router/Worker 与本仓库的 profile/capability。

![Runtime 交互图](images/runtime-interaction.png)

**图 4 · Runtime 交互图。** 一次事件如何经过 Inbox → Pump → Router → Worker → Outbox → Human，以及审批结果如何作为新事件回到同一 Session、开始下一轮。四张图都是根据公开架构与代码重绘的独立实现示意，不是原图复制。

图示为手绘 SVG，源文件在 [`docs/diagrams/generate.py`](diagrams/generate.py) 与 [`docs/images/`](images/)；重新生成：

```bash
python3 docs/diagrams/generate.py
sips -s format png docs/images/architecture.svg --out docs/images/architecture.png
sips -s format png docs/images/pipeline.svg --out docs/images/pipeline.png
sips -s format png docs/images/runtime.svg --out docs/images/runtime.png
sips -s format png docs/images/runtime-interaction.svg --out docs/images/runtime-interaction.png
```

`SVG` 是可编辑源文件；`PNG` 用于 GitHub README 与常规 Markdown 预览。非 macOS 环境可用任意 SVG 渲染器替代 `sips`。

## 参考架构映射

四张图把两篇公开设计中的概念映射到本实现。这里按能力并排对照，不复制原文图表：

| 关注点 | Anthropic《Building always-on agents》 | DeepSeek Harness《Super-agent》 | 本实现 |
| --- | --- | --- | --- |
| 事件接入 | 持久 Event Inbox + Handler/Worker 分离 | Trigger、事件驱动、Thread | `events` 表；`/webhook`；`runtime.py` pump |
| 过滤 | 事件进入 Agent 前的最小检查 | 程序规则 + 模型两级过滤 | `filters.py`（规则）+ `inbox.py`（价值分）+ Router 语义 ignore |
| Run 模型 | Run 唤醒 Session，完成工作后休眠 | Router/Worker 双层、隔离 Session | `runtime.py` / `router.py` / `worker.py`；Run 表 |
| 状态与记忆 | Session 历史 + 四类 Memory | Inline & Spill + Chain-of-Recall | `session_log`、`memory.py`、`context.py`、artifacts |
| 定时/异步 | Timers（follow-up / schedule） | 异步 ReAct、定时任务 | `timers.py`、`start_job` + `job_result` |
| 权限 | Deferred Tool Calls + 凭据隔离 | 面向人的交互、审批 | `approvals.py`、`ask_user`、Always-on 弹窗、`connect` 私有凭据 |
| 投递 | Outbox + Dispatcher | Router 统一对外、减少打扰 | `outbox.py`（优先级/去重/重试）+ `digest.py` + `desktop.py` |
| 持续在线 | 崩溃后从持久 Session 恢复 | 计算/状态/执行环境分离 + Watchdog | 启动恢复、`watchdog.py`、SQLite WAL |
| 注意力预算 | 事件/通知策略 | 两级过滤 + 去抖/合并 | Inbox `drop/digest/wake`、Outbox 摘要、通知 gate |

主要参考：

- Anthropic, [*Building always-on agents*](https://claude.com/resources/articles/building-always-on-agents)
- Anthropic, [*Scaling Managed Agents with stable interfaces*](https://www.anthropic.com/research/managed-agents)
- DeepSeek Harness, [*dsh-superagent-prototype*](https://github.com/deepseek-ai/dsh-superagent-prototype)
- DeepSeek Harness《Super-agent 设计探索》中文解读：[IT之家](https://m.sohu.com/a/1095485776_114760/)

> 本仓库的图和代码是根据公开架构独立实现的，不包含上述项目/文章的原始图表或代码。Apple 弹窗、面板和本地文件监控属于本实现的取舍。

## 1. 组件与职责

| 组件 | 文件 | 职责 | 不负责 |
| --- | --- | --- | --- |
| `Store` | `store.py` | 所有 SQL；事件去重/claim；任务、会话、审批、Outbox 状态；启动恢复 | 业务判断 |
| `Runtime` | `runtime.py` | 组合根；pump/scheduler/outbox/watchdog 线程；Worker/Router 线程池；启动/停止 | 提示词策略 |
| `RulesFilter` | `filters.py` | 第一级过滤：空消息、机器人、社交噪音、突发重复、未授权 | 语义判断 |
| `Inbox` | `inbox.py` | 第二级价值评分：drop/digest/wake；事件价值分与 triage 状态 | 创建任务 |
| `DigestService` | `digest.py` | 低价值事件按 subject 合并为一条 Outbox 摘要 | 调用模型 |
| `Router` | `router.py` | 批处理、语义过滤、`act/attach/ignore/speculate`、创建 Task/Session、Thread 订阅 | 执行工具、直接回复 |
| `Worker` | `worker.py` | 单任务完整执行；加载 profile；工具白名单；上下文/画像；审批挂起；完成/阻塞 | 创建其他任务 |
| `WorkerProfile` | `profiles.py` | profile 注册表；工具白名单、capabilities、strategy、风险策略、workspace 隔离 | 执行工具 |
| `WorkspaceManager` | `workspace.py` | 每任务目录；从 seed workspace 复制；冲突隔离 | 业务判断 |
| `Capabilities` | `capabilities.py` | DeepSearch / VoiceCall provider 接口与 mock；真实 provider 需外部凭据 | 工具编排 |
| `SessionContext` | `context.py` | 日志 → 模型消息；压缩；artifact 溢出；悬空 tool_call 修复 | 业务状态 |
| `Memory` / `ChainOfRecall` | `memory.py` | 四类长期记忆；Inline & Spill；引用链检索 | 向量检索 |
| `Scheduler` | `timers.py` | 一次性 follow-up 与循环 schedule → 事件 | 决定该做什么 |
| `Approvals` | `approvals.py` | 创建审批单、原子决议、注入 tool_result、唤醒会话 | 决定是否需要审批（Worker 依据工具 risk） |
| `NotificationGate` / `Outbox` | `outbox.py` | 通知预算、去重、低置信度抑制；投递重试 | 生成消息内容 |
| `Watchdog` | `watchdog.py` | 心跳超时、停滞任务、审批超时；调用 Runtime 的恢复/升级回调 | 执行恢复本身 |
| `Sandbox` | `sandbox.py` | 目录 jail；文件读写；正则搜索；shell 超时/黑名单 | 容器隔离 |
| `DashboardServer` | `server.py` | webhook、审批面板、`/inbox`、`/outbox`、`/workers`、`/runtime`、profiles/replay API | 业务逻辑 |
| `MockLLM` / `DeepSeekMessagesLLM` / `OpenAICompatLLM` | `llm.py` | 同一 `chat()` 接口下的离线策略 / DeepSeek Messages / OpenAI 兼容端点 | 工具执行 |
| `DesktopChannel` / `LocalEventWatcher` / `watch` | `desktop.py`, `watch.py` | Always-on 品牌弹窗/摘要通知；新文件与磁盘/电量事件；备用面板 | 读取文件内容、自动处置 |
| `connect` | `connect.py` | 读取本机 DSH profile 的 provider/model 与账号 grant，生成 0600 的 `.env` | 调用模型 |

依赖方向：`Runtime` → 所有组件；`Router`/`Worker` → `Store` + `LLM` + 工具；`Watchdog`/`Scheduler`/`Outbox` 只依赖 `Store`。没有循环导入。

## 2. 数据模型

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| `events` | `dedupe_key UNIQUE`, `status`, `value_score`, `value_reason`, `triaged_at`, `digest_id`, `session_id`, `thread_key`, `subject`, `attempts`, `available_at` | 持久 Event Inbox；`status ∈ queued/claimed/done/failed/dead/filtered/ignored/digested` |
| `threads` | `key`, `subscribed_session`, `task_id`, `subject` | Thread 与 Worker 的订阅关系（直通） |
| `tasks` | `mode(normal/speculative)`, `profile_id`, `status`, `owner_session`, `progress`, `result` | 工作项；profile 在创建时固定；`status ∈ open/active/waiting_approval/blocked/done/silent/proposed/failed` |
| `sessions` | `role(router/worker)`, `profile_id`, `status`, `summary`, `compacted_until`, `last_heartbeat` | 持久会话状态；`status ∈ idle/running/waiting_approval` |
| `session_log` | `(session_id, seq)` 主键, `role`, `kind`, `content` JSON | append-only 事件日志；`kind ∈ message/tool_call/tool_result/notice/summary` |
| `runs` | `session_id`, `trigger_event_id`, `status`, `steps`, `tokens_*` | 一次唤醒 |
| `timers` | `kind(followup/schedule)`, `fire_at`, `interval_s`, `session_id`, `prompt` | 未来计划 |
| `approvals` | `tool`, `call_id`, `args`, `risk`, `status` | Deferred Tool Call；`pending/approved/denied` |
| `outbox` | `channel`, `msg_kind`, `dedupe_key UNIQUE`, `status`, `attempts` | 待投递消息；`pending/sending/sent/dead`；摘要 `msg_kind=digest` |
| `memory` | `(scope,key)` 主键, `pinned` | `instruction/note/sent` |
| `artifacts` | `kind`, `body` | 溢出的工具输出、后台任务输出 |
| `jobs` | `command`, `status`, `output` | 异步 ReAct |
| `interventions` | `kind`, `detail`, `action` | Watchdog 审计 |
| `metrics` | `name`, `value`, `tags` JSON | 轻量指标 |

时间统一为 ISO-8601 UTC 毫秒字符串，可字典序比较。IDS 形如 `evt_ab12cd34`、`task_...`。

## 3. 事件与任务状态机

### Event

```text
                 ┌──────────── 规则层过滤 ─────────────┐
webhook ──► queued ──► claimed ──► done
                 │         │
                 │         ├──► failed（可重试）──► queued
                 │         └──► dead（超过重试上限）
                 ├──► filtered（规则层）
                 └──► ignored（语义层 ignore）
```

- `claim_events` 用单条 `UPDATE ... WHERE status='queued' RETURNING *` 原子认领。
- Router 把事件 `requeue` 并 pin 到 Worker session；pump 下一轮唤醒 Worker。
- 过滤器只在 `attempts == 0` 时执行一次；系统事件（timer/approval/job/watchdog）永不被当噪音过滤。

### Task

```text
open ──► active ──► waiting_approval ──► active（批准或拒绝）
  │         │                │
  │         ├──► done / silent / proposed
  │         └──► blocked（审批拒绝 / 停滞升级）
  └────────► failed（运行异常）
```

`done/silent/proposed/failed` 为终态；`blocked` 保留在活跃集合中供人/看门狗处理。任务结束时取消该任务的 follow-up Timer，并解绑 Thread（后续事件重新经 Router 判断，避免吵醒已结束的会话）。

### Run

```text
running ──► done
   │  ├──► waiting_approval（Deferred Tool Call）
   │  ├──► interrupted（Watchdog 检测心跳停止）
   │  └──► failed（LLM/tool 层异常，事件可重试）
```

## 4. 一次 Run 的伪代码

```python
def worker_run(session_id, events):
    session, task = load(session_id)
    repair_dangling_tool_calls(session)         # 崩溃后补齐 tool_result
    run = start_run(session_id, events)
    append_events_once(session, events)         # 按 event_id 去重
    system = worker_system_prompt(task, memory.inline_context())
    maybe_compact(session, system)              # 只改视图，不删日志
    messages = context.build(session)

    for step in range(max_steps):
        response = llm.chat(system, messages, tools=worker_tools)
        if not response.tool_calls:
            append_assistant_text(); break
        for call in response.tool_calls:
            if tool.risk == "high":
                if task.mode == "speculative": reject_high_risk()
                else: defer_to_approval(call); return "waiting_approval"
            result = execute_tool(call)
            output = spill_if_large(result)      # 大输出 → artifacts
            append_tool_result(call.id, output)
            if result.done:
                complete_task(result); return result.outcome
    set_session_idle(); finish_run()
```

关键点：

- **工具结果先落日志再进入下一轮**；崩溃后日志是一致性的来源。
- **审批挂起时本轮立即结束**，不占用线程。审批通过后执行工具、写入带原 `call_id` 的 `tool_result`，再投递一个 pin 到会话的事件。
- **上下文压缩不触碰日志**：`compacted_until` 之前的日志仍在数据库里，`recall` / `read_artifact` 可以找回。

## 5. 并发模型

| 线程 | 频率 | 工作 |
| --- | --- | --- |
| pump | 30ms | 取 due events → 规则过滤 → 按目标会话分组 → claim → 提交 Worker/Router |
| scheduler | 80ms | 到期 Timer → 事件；循环计划重排下一次 |
| outbox | 80ms | 取 due messages → 投递 → sent / 退避重试 / dead |
| watchdog | 可配（demo 0.2s） | 心跳、停滞、审批超时 |
| run pool | 4 线程 | Worker / Router Runs |
| job pool | 2 线程 | 后台命令（异步 ReAct） |

- **每个会话同一时刻最多一个活跃 Run**：pump 用 `_busy_sessions` + 会话 `status=idle` 双重检查；同一会话的多个事件会合并成一次唤醒。
- **Router 单飞**：`_router_busy` 保证同一时刻只有一个 Router Run。
- **SQLite 单写者**：`Database.tx()` 使用 `BEGIN IMMEDIATE` + 进程内锁；WAL 允许读并发。
- **停止**：`Runtime.stop()` 设置 stop event、join 后台线程、`shutdown(wait=True)`、关闭数据库。

### Worker Profile 与隔离

Worker 仍是完整任务执行者；profile 是能力/策略组合，不是封闭类型：

| Profile | 工具 | Strategy | Workspace |
| --- | --- | --- | --- |
| `general` | 14 个代码/执行工具 | react | 每任务独立 |
| `desktop` | 5 个通知/确认/记忆工具 | react | 共享（无 shell/文件写） |
| `research` | deep_search + 读取/交付工具 | plan_execute（prompt 级） | 每任务独立 |
| `voice` | voice_call + 确认/交付工具 | react | 每任务独立 |
| `speculative` | 调查工具，风险策略 observe_only | react | 每任务独立 |

- Router 根据 event 的 `subject/kind/thread/text` 选择 profile；`profile_id` 持久化在 Task/Session，Worker 执行时加载。
- 工具白名单在 Worker 循环中强制检查；profile 未启用的工具即使被模型调用也不会执行。
- `profile:<id>` 是独立的 persona/画像记忆 scope，Run 开始时注入上下文；`remember(scope="profile")` 可更新。
- `WorkspaceManager` 在任务第一次执行时复制 seed workspace 到 `workspace/tasks/<task_id>/`；general/research/voice/speculative 隔离，desktop 不需要文件写。
- `deep_search` / `voice_call` 是 provider 接口 + mock 实现；voice_call 是 high risk、要求 consent、走审批。真实 provider 不在 demo 内。
- 仍是简化：per-profile 模型路由、Mandate/Assignment、人类优先 slot、subagent、真实电话/搜索后端未实现。

## 6. 故障矩阵## 6. 故障矩阵

| 故障 | 检测 | 处理 | 残留风险 |
| --- | --- | --- | --- |
| Worker 进程/线程崩溃 | 心跳超过 `stale_after` | run → interrupted；原事件重投；会话 idle；任务 active | 崩溃前的外部副作用可能已发生，需工具幂等 |
| 整个进程崩溃 | Runtime 启动时 | `claimed` 事件回队列、`sending` 消息回 pending、running run/session 标记中断 | 同上；审批后副作用窗口 |
| LLM 超时/解析失败 | `llm.chat` 抛错 | run failed；事件退避重试；超过上限 dead | 任务可能长时间 active，最终由 Watchdog 升级 |
| Router 输出缺项/坏 JSON | 解析校验 | 事件重试；不会静默丢弃 | 重试次数上限 |
| 审批无人处理 | TTL | 自动拒绝并恢复会话 | 需要业务确认 TTL |
| 消息服务不可用 | `Outbox.flush` 异常 | pending + 指数退避，最多 3 次后 dead | Dead letter 需要人工查看 |
| 任务停滞 | 无 Timer/审批/运行中作业且超过 `stall_seconds` | 标记 blocked，升级消息给人 | 依赖阈值调参 |
| 上下文超预算 | token 估算 | 摘要旧日志，保留完整日志 | 摘要有损，重要信息应主动写 memory |

## 7. 权限与安全边界

1. **工具风险等级**在 `tools.py` 定义；`high`（如生产配置）必须走审批，`medium`（改代码、shell）在沙箱内自动执行，`low` 只读。
2. **主动任务**（`speculative`）不允许调用 `high` 工具，工具层直接返回错误；它只能产出建议。
3. **Sandbox** 做路径归一化，禁止逃出 workspace；shell 有超时和危险命令黑名单。这**不是**容器级隔离。
4. **子进程环境**只传 `PATH/HOME/LANG`，父进程的 API Key 不会进入工具 shell。真实系统仍应使用凭据代理/Vault。
5. **HTTP** 仅监听 loopback，无鉴权；生产必须加认证与请求签名。
6. **本机看护**：`alwayson watch` 只把文件名/大小/时间/目录作为事件元数据送入模型，不读取内容；弹窗确认不会执行安装、打开、移动或删除。弹窗默认停留 30 分钟（`--popup-timeout 0` 为不自动关闭）；系统权限失败时面板仍可审批。
7. **本机凭据**：`alwayson connect --from-dsh` 会把 DSH 的本地账号 grant 写入 0600 的 `.env`。这只是本机开发便利，不是多租户凭据方案；不要把 `.env` 或 grant 复制到共享环境。

## 8. 扩展点

| 需求 | 替换/新增 |
| --- | --- |
| 接真实 IM / GitHub | 实现 `Channel`（发送）与 webhook 归一化；事件字段见 `ingest_webhook` |
| 换真实模型 | 实现 `LLM.chat()`；现有 `DeepSeekMessagesLLM`（Messages/tool_use）与 `OpenAICompatLLM`（chat/completions）可参考 |
| 容器化执行 | 实现 `Sandbox` 的 `read/write/search/shell`；Worker 无需改动 |
| 多机/多副本 | 把 `Store` 换成 Postgres 实现，事件增加租约（`claimed_until`）与 `SKIP LOCKED`；Outbox 用独立 dispatcher |
| 更聪明的前台 | Router prompt 中加入团队规则、更多上下文；或用两级模型（小模型过滤、大模型决策） |
| 长期记忆整理 | 在空闲 Timer 中增加“Dreaming”任务：读历史 session，重写 note/instruction，过期清理 |

## 9. 与参考实现的差异

- DeepSeek 原型是运行在 DSH 上的 TypeScript 插件，生产取向、概念更多（Ticket / Mandate / Eval / Assignment / Effects）。本项目压缩为 `events/tasks/sessions/runs` 五个核心对象，便于阅读。
- Anthropic 的托管实现强调 brain/hands/session 三个可替换接口与凭据代理；本项目把三者拆成 `Worker`/`Sandbox`/`Session Log`，但凭据层用最小环境变量做了简化。
- 两篇设计都强调“通知要克制”。本项目用 `NotificationGate`（置信度、去重、主动任务阈值）+ `finish(quiet)` 表达；生产还需要评测驱动的通知策略。

## 10. Inbox / Outbox 值域

`Inbox.score()` 是一个确定性的预算函数，不调用模型：

| 信号 | 作用 |
| --- | --- |
| `needs_decision` / 审批 / timer / job | 直接 `wake`（系统事件） |
| `alert` / `ci_failed` | 基础 0.85 |
| 明确 @ / mention | +0.30 |
| 直接请求 / 运维关键词 | 各 +0.15 |
| 含糊措辞（听说/可能） | -0.25 |
| 社交/回执 | -0.35 |
| 已有活跃任务的主题 | +0.10 |

分档：`< AOA_INBOX_DROP` 丢弃；`< AOA_INBOX_WAKE` 进摘要；否则唤醒 Router。摘要按 subject 合并（多个目录的本地文件只发一条），Outbox 再做去重、优先级和重试。看护模式下，普通文件默认 `digest`，只有安装类文件和系统告警会唤醒模型。

## 11. 测试策略

52 个测试全部使用离线 Mock / 临时 SQLite / 假 DSH 文件，不依赖网络和外部服务：

- 单元：规则过滤、Inbox 价值评分、摘要合并、Outbox 重试、通知策略、压缩、悬空调用修复、Recall、Watchdog、DSH 凭据解析、Messages 协议转换、本机文件监控、桌面确认弹窗。
- 集成：真实 Runtime + 沙箱，走完告警 → 审批 → 发布 → 定时复查 → 沉默；审批拒绝；崩溃恢复。
- 场景：5 个 demo 本身就是端到端验收，可 `python3 -m alwayson demo all` 重复运行（Mock 确定性）。

```bash
python3 -m unittest discover -s tests -v
```
