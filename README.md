# alwayson

> 用 Python 从零实现一个 **Always-on Agent** demo：平时休眠，事件到来时醒来，跨运行保留状态，在高风险操作前停下来等人批准，在崩溃后自己爬起来。

这个项目把两篇公开架构设计拼在一起实现（不是调 API 的聊天壳）：

- **Anthropic《Building always-on agents》**：Run / Session 分离、Event Inbox、Timers、四类 Memory、Deferred Tool Calls、Outbox。
- **DeepSeek Harness《Super-agent 设计探索》**：Router / Worker 双层架构、两级事件过滤、Thread 订阅直通、Speculative Execution、异步 ReAct、Inline & Spill / Chain-of-Recall、计算/状态/环境分离、Watchdog。

**Python 运行时零依赖**（只用 Python 标准库 + SQLite），默认用确定性 Mock 模型离线演示；Runtime 页使用一份已构建的 React Flow 静态资源，日常运行不需要 Node，只有改前端时才需要构建。也可以直接用本机 DSH 的 `deepseek-flash` 账号连接，或切到 API Key / OpenAI 兼容接口。

![Always-on Agent 系统架构](docs/images/architecture.png)

<sub>系统架构 · [事件流水线](docs/images/pipeline.png) · [Runtime 运行架构](docs/images/runtime.png) · [运行交互图](docs/images/runtime-interaction.png) · [设计文档](docs/architecture.md#图示)</sub>

---

## 30 秒体验

```bash
cd always-on-agent
python3 -m alwayson demo
```

你会看到一次生产事故的完整闭环（时间已压缩）：

```text
21:20:27.441 │ EVENT     │ im/im:team-checkout「监控告警：checkout-api p95 从 180ms 升到 1180ms…」
21:20:27.502 │ ROUTER    │ 批处理 1 条事件（活跃任务 0）→ 1 项决策
21:20:27.503 │ ROUTER    │ act「排查 checkout-api 生产异常」→ 任务 task_a3a5e736 / 会话 ses_c85d06b2
21:20:27.547 │ FILTER    │ 规则层丢弃「李四 joined the channel」：社交/流程噪音
21:20:27.893 │ APPROVAL  │ 挂起工具调用 apply_prod_config → 审批单 apr_cfcf4871
21:20:27.9xx │ HUMAN     │ 模拟开发者批准 apr_cfcf4871
21:20:28.7xx │ TIMER     │ 到期 follow-up → 唤醒同一会话
21:20:28.741 │ TOOL      │ recall task:… · observe_metrics → status=healthy
21:20:28.828 │ NOTE      │ 复查恢复，按通知策略保持沉默（不打扰人）
```

没有安装步骤，没有 API Key，没有外部服务。

想看全部机制：

```bash
python3 -m alwayson demo all     # 6 个场景，约 20 秒
python3 -m alwayson demo ambient # 主动巡查：该说话时说话，没结论就闭嘴
python3 -m alwayson demo chaos   # 注入 Worker 崩溃，看 Watchdog 恢复
```

启动带 Webhook 和审批面板的服务：

```bash
python3 -m alwayson serve --demo
# 浏览器打开 http://127.0.0.1:8765
```

面板会列出等待审批的高风险操作，点「批准」后 Agent 从断点继续；也可以：

```bash
python3 -m alwayson approve <审批单ID> --note "同意发布"
python3 -m alwayson send --source im --thread team-checkout --subject checkout-api \
  --text "checkout 又有告警了" --addressed
python3 -m alwayson status --home .alwayson
```

要求：Python **3.11+**，macOS / Linux（Windows 核心可运行，但 demo 里的 shell 命令按 Unix 写）。

---

## 六个演示场景

| 场景 | 故事 | 演示的机制 |
| --- | --- | --- |
| `incident`（默认） | 告警爆发 → 排查 → 改代码 → 生产配置需审批 → 复查恢复 | Event Inbox、批处理、规则过滤、Router/Worker、Deferred Tool Call、Outbox、Timers、复查沉默 |
| `ambient` | 没人 @ Agent，只是有人在群里讨论“下单转圈” | Speculative Execution、主动调查、有结论才汇报、没结论保持沉默 |
| `digest` | 周期性巡检摘要 | 循环 Timer → 事件 → Router → Worker，只发一次不刷屏 |
| `async` | 让 Agent 跑完整回归 | 异步 ReAct：`start_job` 立即返回 Started，本轮休眠，作业完成后作为新事件唤醒 |
| `burst` | 8 个事件同时到达：告警、文件、闲聊、完成回执 | Inbox 价值过滤、去抖批处理、Outbox 摘要合并、ROI 指标 |
| `chaos` | Worker 在改完代码后突然崩溃 | Watchdog：心跳停止 → run 标记中断 → 重投事件 → 从会话日志断点续跑 |

每个场景使用独立的状态目录（`.alwayson/demos/<scenario>-<timestamp>/`），可以直接用 `sqlite3` 检查所有表。

---

## Inbox / Outbox 流水线（ROI）

![事件流水线](docs/images/pipeline.png)

```text
event ──► inbox ─────────────────────────────► run ──► outbox ──► user
          │ 1. 规则过滤：空/机器人/社交/重复/未授权
          │ 2. 价值评分：drop / digest / wake（不调用模型）
          │ 3. 0.5s 去抖 + 按 subject/thread 批处理
          │ 4. 低价值事件按 subject 合并成摘要
                                             │
                            只有 wake 才创建 Router/Worker Run
```

- **drop**：不唤醒模型，只记录原因和价值分，可在 `alwayson inbox`/面板审计。
- **digest**：进入摘要队列，默认每 15 秒按 subject 合并成**一条** Outbox 消息（不调用模型）。
- **wake**：进入 Router 批处理；同一 Thread 的后续事件直通 Worker。
- Outbox 管理：优先级（审批 > 提醒 > 摘要）、去重、重试/死信、摘要合并、投递状态。
- 管理入口：面板顶部「收到的事件 / Inbox」列出最近事件；点「查看全部」进入 `/inbox`，可按状态/来源筛选，展开详情可看事件 ID、kind、thread、subject、payload 和 digest 关联，并能重评、强制唤醒或人工忽略。Outbox 在 `/outbox` 看投递、重试死信和直接审批。也可以使用 `alwayson inbox`、`alwayson outbox`、`/api/inbox`、`/api/outbox`。

一次事件洪峰的实测（`demo burst`）：

```text
8 个事件 → 规则丢弃 2 · 价值丢弃 2 · 摘要 2（1 条摘要消息）· 模型唤醒 2 · Run 4
```

也就是说：**8 个事件只花了 2 次模型唤醒**，其余在 Inbox/Outbox 层被过滤或合并。

关键参数：

```bash
AOA_INBOX_WAKE=0.5        # >= 此分数才唤醒模型
AOA_INBOX_DROP=0.2        # < 此分数直接丢弃
AOA_INBOX_DEBOUNCE=0.5    # 收件箱去抖窗口（秒）
AOA_DIGEST_INTERVAL=15    # 摘要合并周期（秒）
```

---

## 架构

```mermaid
flowchart LR
  subgraph Sources[外部世界]
    IM[IM / 群聊]
    GH[GitHub / PR]
    CI[CI / 监控]
    Mail[邮件 / 日历]
  end

  IM -->|webhook| Inbox
  GH -->|webhook| Inbox
  CI -->|webhook| Inbox
  Mail -->|webhook| Inbox
  Timers[Timers<br/>follow-up / schedule] --> Inbox
  Jobs[后台任务结果] --> Inbox
  Approvals[人工审批结果] --> Inbox

  Inbox[(Event Inbox<br/>SQLite · 去重)] --> Filters[规则层过滤]
  Filters --> Router[Router<br/>批处理 · 语义判断]
  Router -->|act / speculate| Task[Task + Worker Session]
  Router -->|attach| Threads[Thread 订阅]
  Threads -->|直通，跳过 Router| Worker
  Task --> Worker[Worker<br/>ReAct · 工具]
  Worker <--> Sandbox[Sandbox<br/>文件 / shell]
  Worker <--> Memory[(Memory / Artifacts)]
  Worker <--> Session[(Session Log)]
  Worker -->|高风险调用| Approval[Deferred Approval]
  Worker --> Outbox[(Outbox)]
  Watchdog[Watchdog] -.-> Worker
  Worker -->|publish| Outbox -->|deliver| Channels[IM / 面板 / 日志]
```

### 为什么是 Run 而不是“一直跑的循环”

Agent 大部分时间在**休眠**。一个 `Run` 由事件触发：加载会话日志和记忆 → 最多 N 步工具循环 → 写回状态 → 结束。会话（`sessions` + `session_log`）是持久的，运行进程可以是“牲口”（cattle），崩了换一个进程、从日志继续。

这对应 Anthropic 的核心区分：

- **Run**：一次唤醒后的执行（`runs` 表）。
- **Session**：消息与工具调用的持久记录（`session_log` 表，append-only）。
- **Context window**：只是 session log 的一个视图；压缩/摘要只改变视图，不删除日志（`context.py`）。

### 为什么是 Router / Worker 两层

- **Router** 是唯一能“创建工作”的角色：接收批量事件、维护全局任务视图、决定 `act / attach / ignore / speculate`。它不执行工具，也不直接回复用户。
- **Worker** 每个任务一个隔离会话，在自己的上下文里执行工具、发消息、请求审批。某个 Worker 卡住不会阻塞 Router 或别的 Worker。
- **Thread 订阅直通**：Worker 接手一个 Thread 后，后续事件直接进入该 Worker，不再经过 Router。demo 的 incident 场景里可以看到 `↪ 直通`，这就是论文中 Router 负载下降的来源。

#### Worker Profile、能力与隔离

WorkerProfile 现在是持久化的一等对象，`profile_id` 写入 `tasks` 和 `sessions`，Router 创建任务时选择，Worker 执行时加载：

| Profile | 工具 | Capabilities | Strategy | Workspace |
| --- | --- | --- | --- | --- |
| `general` | 14 个代码/执行工具 | code · shell · metrics · jobs · memory · delivery | react | 每任务独立 |
| `desktop` | 5 个通知/确认/记忆工具 | notify · confirm · memory | react | 共享（无 shell/文件写） |
| `research` | 11 个搜索/读取/交付工具 | deep_search · research · memory · delivery | plan_execute | 每任务独立 |
| `voice` | 6 个外呼/确认/交付工具 | voice_call · consent · memory · delivery | react | 每任务独立 |
| `speculative` | 14 个调查工具 | investigate · evidence · memory · proposal | react | 每任务独立 |

关键点：

- **能力可重叠**：profile 是工具白名单 + 能力 + 策略 + 风险策略的组合，不是封闭枚举。
- **工具白名单强制执行**：即使模型调用了 profile 未启用的工具，Worker 也会拒绝执行，见 [`worker.py`](alwayson/worker.py)。
- **画像记忆**：`profile:<id>` scope 会在初始化时种入 persona，并注入 system prompt；`remember(scope="profile")` 可以追加。见 [`memory.py`](alwayson/memory.py)。
- **独立 workspace**：每个编码类任务使用 `workspace/tasks/<task_id>/`，从 seed workspace 复制；两个 Worker 不会改同一批文件。见 [`workspace.py`](alwayson/workspace.py)。
- **能力 provider**：`deep_search` 和 `voice_call` 是 mock provider，明确标注 mock；`voice_call` 是高风险，必须显式 consent 且走人工审批。见 [`capabilities.py`](alwayson/capabilities.py)。
- **策略**：`plan_execute` 目前通过 system prompt 引导先计划再执行，仍是共享 ReAct 循环；不是独立的 Plan-Execute 引擎。
- `/api/profiles` 返回所有 profile，`/api/workers` 返回每个 Session 的持久化 profile、能力、策略和 workspace 隔离标记。

仍未完成的生产项：per-profile 模型路由、Mandate/Assignment 授权层、人类优先 worker slot、子 agent、真实电话/搜索 provider。

### Runtime 运行架构

![Runtime 运行架构](docs/images/runtime.png)

<sub>[打开大图](docs/images/runtime.png) · [可编辑 SVG](docs/images/runtime.svg) · 参考 Anthropic 五原语重绘：触发 → Inbox → Router/Worker → Outbox → 人</sub>

![Runtime 交互图](docs/images/runtime-interaction.png)

<sub>[打开大图](docs/images/runtime-interaction.png) · [可编辑 SVG](docs/images/runtime-interaction.svg) · 事件 → Inbox → Run → Outbox → 用户确认的时序</sub>

---

## 概念 → 代码映射

### Anthropic：Always-on Agent 的五个构件

| 论文概念 | 本 demo 的落地 | 关键代码 |
| --- | --- | --- |
| Run / Session 分离 | 每次唤醒建 `run` 记录；`session_log` 跨 run 持久；Worker 死亡可换进程续跑 | [`worker.py`](alwayson/worker.py)、[`store.py`](alwayson/store.py) |
| Event Inbox | `events` 表：持久化、按 `dedupe_key` 去重、状态机 `queued→claimed→done/failed/ignored`、失败退避 | [`db.py`](alwayson/db.py)、[`runtime.py`](alwayson/runtime.py) |
| Handler 快速返回 | HTTP `POST /webhook/<source>` 只做校验与写入，立即 202；过滤与执行都在后台 | [`server.py`](alwayson/server.py) |
| Timers | `timers` 表区分一次性 `followup` 与循环 `schedule`；到期转成事件，带稳定去重键 | [`timers.py`](alwayson/timers.py) |
| 四类 Memory | `instruction`（每次加载）、`note`（按需索引）、`sent`（避免重复通知）、任务进度 | [`memory.py`](alwayson/memory.py) |
| 上下文压缩 | 超过预算时把旧日志摘要到 `sessions.summary`，日志不丢；崩溃后修复悬空 tool_call | [`context.py`](alwayson/context.py) |
| Deferred Tool Calls | 高风险工具不阻塞线程：落审批单 → 会话休眠 → 人工处理 → 结果作为新事件唤醒同一会话 | [`approvals.py`](alwayson/approvals.py) |
| Outbox | Agent 只写消息，Dispatcher 负责投递、重试、死信；通知策略与传输分离 | [`outbox.py`](alwayson/outbox.py) |
| 凭据隔离 | demo 的 shell 子进程只继承最小环境变量，不继承父进程 API Key；生产应使用 Vault / 代理 | [`sandbox.py`](alwayson/sandbox.py) |

### DeepSeek：Super-agent 的系统设计

| 论文概念 | 本 demo 的落地 | 关键代码 |
| --- | --- | --- |
| Router / Worker 双层 | Router 决策、Worker 隔离执行；Worker 不直接“对用户说话”，结果走 Outbox | [`router.py`](alwayson/router.py)、[`worker.py`](alwayson/worker.py) |
| 两级过滤 | 程序规则（噪音/机器人/突发重复）→ 模型语义判断（`ignore`） | [`filters.py`](alwayson/filters.py)、Router prompt |
| Thread 订阅 / 事件直通 | `threads.subscribed_session`；后续事件跳过 Router，直接唤醒原 Worker | [`runtime.py`](alwayson/runtime.py) `_pump_locked` |
| Speculative Execution | `mode=speculative`：后台调查、只读与验证，**不允许改生产配置**；没结论就 `finish(quiet)` | [`worker.py`](alwayson/worker.py)、[`llm.py`](alwayson/llm.py) Mock 策略 |
| 异步 ReAct | `start_job` 立即返回 Started；作业完成写入 `job_result` 事件，唤醒同一会话 | [`tools.py`](alwayson/tools.py)、[`runtime.py`](alwayson/runtime.py) `_execute_job` |
| Inline & Spill | 短记忆/进度内联到 system prompt；大工具输出写入 `artifacts`，上下文里只留句柄和预览 | [`memory.py`](alwayson/memory.py)、[`context.py`](alwayson/context.py) |
| Chain of Recall | `recall(task:/thread:/session:/event:)` 沿引用找回 thread、task、session、artifact、timer | [`memory.py`](alwayson/memory.py) `ChainOfRecall` |
| 计算 / 状态 / 环境分离 | 编排与状态在 SQLite；沙箱是独立目录；换机器只需换 `Sandbox` / 数据库 | [`config.py`](alwayson/config.py)、[`sandbox.py`](alwayson/sandbox.py) |
| Watchdog | 独立循环：心跳超时 → 中断 run、重投事件；任务停滞 → 升级给人；审批超时 → 自动拒绝 | [`watchdog.py`](alwayson/watchdog.py) |
| 面向人的交互 | 面板只突出“需要你处理”；通知有预算（去重、低置信度抑制、沉默） | [`server.py`](alwayson/server.py)、[`outbox.py`](alwayson/outbox.py) |

---

## 一次事故的生命周期

1. **事件进入**：IM webhook 写入 `events`，返回 202；规则层拦掉“joined / +1 / 机器人重复告警”。
2. **Router 批处理**：把同时到达的事件合成一次模型调用；同一 `subject` 已有任务时 `attach`，而不是开新任务。
3. **创建 Task + Worker Session**：任务、会话、线程订阅在一个事务里建立；事件被重新排队并 pin 到该会话。
4. **Worker 观察**：`observe_metrics` 确认 p95/错误率；`search_code` + `read_file` 找到 retry 配置。
5. **沙箱修复**：`apply_patch` 修改代码，`run_shell` 跑回归；这些都是真实文件修改和真实子进程。
6. **高风险动作**：`apply_prod_config` 被 harness 拦截 → 审批单 + Outbox 审批卡 → 本轮结束，Worker 线程释放。
7. **人工批准**：审批结果写入日志（带原 `tool_call_id`），插入一个 `approval_resolved` 事件，唤醒**同一个**会话。
8. **交付 + 复查计划**：Worker 发布一条报告到 IM，`schedule_followup` 安排 6 秒后复查；本轮休眠。
9. **定时唤醒**：Timer 到期 → 同一会话醒来 → `recall` 找回上下文 → 复查指标健康 → **保持沉默**，任务结束。
10. **全程可观测**：`runs` / `metrics` / `outbox` / `interventions` 都有记录，`alwayson report` 汇总 p50/p95、路由批次、直通、审批、沉默与恢复次数。

Web 面板和 `status` 命令看到的都是同一份 SQLite 状态。

---

## 目录结构

```text
always-on-agent/
├── alwayson/
│   ├── config.py        # AOA_* 环境变量、时间压缩、阈值
│   ├── db.py            # SQLite schema（events/threads/tasks/sessions/...）
│   ├── store.py         # 所有 SQL；去重、claim、状态机、恢复
│   ├── runtime.py       # 组合根 + pump/scheduler/outbox/watchdog 线程
│   ├── router.py        # 批处理、语义决策、act/attach/speculate
│   ├── worker.py        # Run 循环、工具调度、审批挂起、崩溃注入
│   ├── context.py       # session log → 模型上下文、压缩、artifact 溢出
│   ├── memory.py        # 长期记忆、Inline & Spill、Chain-of-Recall
│   ├── filters.py       # 第一级程序规则过滤
│   ├── timers.py        # follow-up / recurring schedule
│   ├── approvals.py     # Deferred Tool Calls
│   ├── outbox.py        # 通知策略 + 可靠投递
│   ├── watchdog.py      # 心跳、停滞、审批超时
│   ├── tools.py         # Worker 工具注册表、风险等级与 capability tools
│   ├── profiles.py      # WorkerProfile：工具白名单/能力/策略/风险
│   ├── workspace.py     # 每任务 workspace 隔离
│   ├── capabilities.py  # DeepSearch / VoiceCall provider + mock
│   ├── sandbox.py       # 目录 jail + shell 策略
│   ├── llm.py           # Mock + DeepSeek Messages + OpenAI 兼容客户端
│   ├── connect.py       # 读取本机 DSH 的 provider/model/账号授权
│   ├── prompts.py       # Router / Worker / 压缩提示词
│   ├── server.py        # webhook + 审批面板 + JSON API
│   ├── desktop.py       # Always-on 品牌弹窗 + 本机文件/系统监控
│   ├── watch.py         # alwayson watch 本机看护编排
│   ├── cli.py           # demo / serve / send / approve / status / report
│   └── demo/
│       ├── world.py     # 可因果影响指标的模拟仓库
│       └── scenarios.py # 6 个端到端场景
├── alwayson/static/runtime-flow/ # 预构建 React Flow 资源
├── web/                   # React 19 + @xyflow/react + Vite 源码
├── docs/architecture.md # 图示、参考映射、状态机、故障矩阵
├── docs/images/         # 架构图 / 流水线图（SVG + PNG）
├── docs/diagrams/       # 图示生成脚本
├── tests/test_runtime.py   # 运行时场景测试
├── tests/test_desktop.py   # 本机监控 + 弹窗审批测试
├── tests/test_connect.py   # DSH 连接读取 + Messages 协议测试
├── tests/test_migration.py # 旧数据库 schema 迁移测试
├── tests/test_workers.py   # Worker Session/profile 测试
├── tests/test_profiles.py  # Profile / persona / workspace 隔离测试
├── tests/test_inbox.py     # 价值过滤 + 摘要合并测试
├── pyproject.toml
└── Makefile
```

---

## HTTP API

```bash
# 1) 启动
python3 -m alwayson serve --demo

# 2) 外部事件（Handler 只落库，立即返回）
curl -s -X POST http://127.0.0.1:8765/webhook/im \
  -H 'content-type: application/json' \
  -d '{"text":"checkout 又超时了","thread":"team-checkout","subject":"checkout-api","addressed_to_agent":true}'

# 3) 审批
curl -s -X POST http://127.0.0.1:8765/api/approvals/<id> \
  -H 'content-type: application/json' \
  -d '{"decision":"approve","note":"已确认影响面"}'

# 4) 观察
curl -s http://127.0.0.1:8765/api/status | python3 -m json.tool
curl -s http://127.0.0.1:8765/api/metrics | python3 -m json.tool
```

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | Runtime 首页：React Flow 总览图、实时高亮、回放 |
| GET | `/overview` | 运行总览（运行历史）：统计、待审批、Router/Worker Run 历史 |
| POST | `/webhook/<source>` | 事件入口，202；按 `id` 去重 |
| POST | `/api/approvals/<id>` | `approve` / `deny`；表单或 JSON |
| POST | `/api/inbox/<id>/requeue` \| `/wake` \| `/ignore` | 重评 / 强制唤醒 / 人工忽略 |
| POST | `/api/outbox/<id>/retry` | 死信重新进入投递队列 |
| GET | `/api/status` | 任务、Worker Session、审批、消息、事件计数与指标 |
| GET | `/api/metrics` | 运行摘要 + 原始指标 |
| GET | `/events` | 收到的事件流水：状态/来源筛选、完整内容与 payload、digest 关联 |
| GET | `/inbox` | 事件管理：筛选、重评、强制唤醒、忽略 |
| GET | `/outbox` | 投递管理 + 待审批交互；死信可重试 |
| GET | `/runtime` | `/` 的兼容别名；React Flow Runtime |
| GET | `/api/replay/events` | 可回放的历史事件列表 |
| GET | `/api/replay/events/<id>` | 只读取的模块时间线（sources → inbox → router → worker → outbox → human） |
| GET | `/api/events?status=&source=&limit=` | 事件 JSON + inbox stats |
| GET | `/api/inbox`、`/api/outbox?status=&kind=&limit=` | 收件箱事件/价值过滤、发件箱摘要/投递状态 |
| GET | `/workers` | Worker Session 面板：持久化 profile、能力、策略、任务、心跳、run 占用 |
| GET | `/api/workers?status=&limit=` | Worker Session JSON（含持久化 profile、能力、策略） |
| GET | `/api/profiles` | 所有 WorkerProfile、工具白名单、capabilities、strategy |
| GET | `/api/runs?limit=` | Router / Worker 运行历史 |
| GET | `/api/runtime/live` | 当前运行中的 Run、排队事件、待审批、模块列表 |

![管理后台总览](docs/images/dashboard.png)

管理后台是六个共用同一套响应式暗色控制台的页面：

- `/`：Runtime 首页（Claude 风格单张总览图、实时高亮、回放）
- `/overview`：运行总览（运行历史）——第二页；统计、待审批和 Router/Worker 运行历史
- `/inbox`（兼容 `/events`）：事件管理，可筛选、重评、强制唤醒或忽略
- `/outbox`：消息投递、死信重试，以及待审批的直接交互
- `/workers`：Worker Session、持久化 profile、能力、策略与 run pool
- `/runtime`：与 `/` 相同的兼容入口

Runtime 首页只负责 Runtime 视图，使用 React Flow 画一张 Claude 风格的 **How everything fits together** 总览图：Sources/Timers → Inbox → Run → Memory + Permissions + Outbox → Human → 新事件回到 Inbox。米白画布、三个大区块、橙色重点框和大量留白；直接参考 [Claude 原文该节](https://claude.com/resources/articles/building-always-on-agents#how-everything-fits-together)。当前运行到哪个模块，对应框就亮起；下方可选择历史事件，按 Play / 上一步 / 下一步逐个点亮 `sources → inbox → router → worker → outbox → human`，只读模拟，**不会重新执行模型或外部动作**。运行历史独立放在第二页 `/overview`。

桌面端是固定侧栏 + 内容区；移动端自动切换为顶部导航和卡片式审批。首页 Runtime 由 React 每 2 秒刷新；进入回放后由 React 状态接管，不再整页刷新。

### Runtime 前端构建

Runtime Flow 使用 React 19 + `@xyflow/react`，源码在 [`web/`](web/)；构建产物提交在 `alwayson/static/runtime-flow/`，所以 Python 服务运行时不需要 Node。

```bash
cd web
npm ci
npm run build
```

或：

```bash
make web
```

需要 Node 22+；React Flow 的 canvas attribution 保留。

服务默认只绑定 `127.0.0.1`，没有鉴权，**只用于本地 demo**。

同一个 `AOA_HOME` 同时只应有一个 Runtime 进程。启动时会把遗留的 `claimed` 事件、`sending` 消息和 `running` 会话恢复为可处理状态；两个进程共享同一目录会互相“抢”在途工作。

---

## 本机看护：让它在你的 Mac 上值守

```bash
python3 -m alwayson watch --demo
```

启动后它会：

- 监控 `~/Desktop` 和 `~/Downloads` 的**新文件**（只读顶层文件名、大小、时间，不读内容）；
- 检查磁盘剩余空间（<10% 提醒，<5% 紧急）和电量（<20% 且未充电）；
- 审批/重要提醒使用标题为 `Always-on Agent` 的原生弹窗，正文以 `【ALWAYS-ON】` 开头，并带提示音，默认停留 **30 分钟**；
- 低价值文件摘要使用同样带 `Always-on Agent · 收件箱摘要` 标识的通知（不阻塞）；
- `.pkg` / `.dmg` / `.app` / `.command` / `.sh` 等可执行/安装类文件 → Always-on 确认弹窗：
  「这个安装包是你预期下载的吗？」选择「确认 / 取消」；
- 确认结果会回到 Agent 的 Deferred Tool Call 流程，会话继续；确认**不会**自动安装、打开、移动或删除任何文件；
- 备用面板：`http://127.0.0.1:8766/`，弹窗错过或不可用时可在面板处理审批。

常用参数：

```bash
python3 -m alwayson watch --dirs ~/Desktop,~/Downloads   # 默认值
python3 -m alwayson watch --no-popups                    # 只写终端/面板
python3 -m alwayson watch --no-ui                        # 不启动备用面板
python3 -m alwayson watch --no-system                    # 只监控文件
python3 -m alwayson watch --popup-timeout 1800           # 默认 30 分钟；0=直到手动关闭
python3 -m alwayson watch --notify-only                  # 非审批提醒改用系统通知（不阻塞）
python3 -m alwayson watch --run-for 60                   # 跑 60 秒后退出
AOA_LLM=mock python3 -m alwayson watch --demo --no-system # 离线验证链路，不耗模型额度
```

弹窗标题固定为 `Always-on Agent`，正文第一行是 `【ALWAYS-ON】`，底部注明「不是系统弹窗」。首次运行时 macOS 可能要求允许终端/Python 发送通知；若弹窗被系统拦截，终端会提示，且面板仍可处理。本机看护状态独立在 `.alwayson/watch/`，不会和 demo/服务混在一起。

> 隐私边界：看护只把**文件名、大小、修改时间、目录**作为事件元数据（会进入你当前配置的模型上下文），不读取文件内容、不截屏、不监听剪贴板、不自动执行文件。安装包确认只是一个「是否知悉/预期」的二选一，不是自动处置。

---

## 接真实模型

默认 `AOA_LLM=mock`。Mock 不是语言模型，而是一个确定性的 ReAct 策略：它读取同一份 prompt、调用同一套工具、经过同一套权限与恢复逻辑，所以整个运行时是“真的”，只有“大脑”是模拟的。

### 直接复用本机 DeepSeek Harness 的登录（推荐）

如果你已经登录 DeepSeek Harness Desktop，不需要再申请 API Key：

```bash
python3 -m alwayson connect --from-dsh   # 读取当前 DSH 的 provider/model 和本地账号授权
python3 -m alwayson doctor               # 发一个最小请求验证连接
python3 -m alwayson demo incident --speed 1
```

`connect` 做四件事，且**不会打印凭据**：

1. 从 `$DSH_HOME/profiles/<profile>/cordis.patch.yml` 读取当前 `provider` / `model`（本机为 `deepseek-account` / `deepseek-flash`）；
2. 从 `$DSH_HOME/.credentials.yaml` 读取当前账号的本地 grant；
3. 用 DeepSeek 官方 **Messages API** 协议：`https://api.deepseek.com/anthropic/v1/messages`，认证头 `x-dsh-auth-token`；
4. 写入 `.env`（权限 `0600`，已被 `.gitignore` 忽略），同时保留 `.env` 里其他配置。

本项目已用这条连接实测通过：

- `demo incident --speed 1`：Router/Worker 真实推理 → `apply_patch` → 审批 → 发布 → 8 秒后定时复查 → 恢复后保持沉默；约 15 秒、约 45k tokens。
- `demo ambient --speed 1`：主动调查真实提交提案；另一条模糊传闻被 Router 语义层直接忽略；约 8 秒。
- 模型：`deepseek-flash`，认证：`x-dsh-auth-token`，请求头带 DSH attribution。

> 这条 grant 属于你本机的 DSH 登录，只在本地 demo 中使用；不要把它复制到聊天、日志或提交到仓库。换机器或重新登录后重跑一次 `connect` 即可。

### API Key / 兼容端点

有 DeepSeek API Key 时，也可以直接走 Messages API：

```bash
export AOA_LLM=deepseek-messages
export AOA_BASE_URL=https://api.deepseek.com/anthropic
export AOA_MODEL=deepseek-flash
export AOA_AUTH_HEADER=x-api-key
export AOA_API_KEY=sk-...
python3 -m alwayson doctor
```

或者使用任意 OpenAI 兼容端点（`/chat/completions`）：

```bash
export AOA_LLM=deepseek          # 或 openai
export AOA_BASE_URL=https://api.deepseek.com/v1
export AOA_API_KEY=sk-...
export AOA_MODEL=deepseek-chat
```

真实模型模式下，Router 输出 JSON 决策、Worker 使用 function calling/tool_use；解析失败会退避重试。`demo` 场景会自动放宽 Watchdog 的心跳阈值，但仍建议 `--speed 1`，否则定时器会被压缩、模型调用却不会变快。

`demo all` 会连跑 6 个场景；真实模型下建议先单跑 `incident` / `ambient`，其余场景用 `AOA_LLM=mock` 验证机制，避免不必要的模型消耗：

```bash
AOA_LLM=mock python3 -m alwayson demo all --speed 10
```

常用环境变量：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `AOA_LLM` | `mock` | `mock` / `deepseek-messages` / `deepseek` / `openai` |
| `AOA_API_KEY` | - | 也接受 `DEEPSEEK_API_KEY` |
| `AOA_AUTH_HEADER` | 按 provider | 例如 `x-dsh-auth-token` 或 `x-api-key` |
| `AOA_USER_ID` | - | DSH 的匿名用户 ID（`x-deepseek-harness-user-id`） |
| `AOA_BASE_URL` | 按 provider | Messages 根路径 / 兼容端点根路径 |
| `AOA_MODEL` | `deepseek-chat` | 模型名；`connect` 会写入当前 DSH 模型 |
| `AOA_MAX_TOKENS` | `4096` | 单次模型输出上限 |
| `AOA_SPEED` | `1.0` | demo 时间压缩倍数（真实模型建议 1） |
| `AOA_HOME` | `.alwayson` | 状态目录（SQLite + workspace + logs） |
| `AOA_MAX_STEPS` | `14` | 单次 Run 的工具步数上限 |
| `AOA_TOKEN_BUDGET` | `7000` | 上下文预算（粗略字符估算） |
| `AOA_INBOX_DEBOUNCE` | `0.5` | 收件箱去抖/批处理窗口（秒） |
| `AOA_INBOX_WAKE` | `0.5` | 价值分达到此值才唤醒模型 |
| `AOA_INBOX_DROP` | `0.2` | 价值分低于此值直接丢弃 |
| `AOA_DIGEST_INTERVAL` | `15` | 低价值事件合并为摘要的周期（秒） |
| `AOA_STALE_SECONDS` | `90` | Watchdog 心跳阈值 |
| `AOA_APPROVAL_TTL` | `3600` | 审批超时（秒），超时自动拒绝 |
| `AOA_CHAOS` | 空 | `crash_after_patch` 注入崩溃 |

`.env` 由 CLI 自动加载（`python3 -m alwayson ...`）；直接 `import alwayson` 的嵌入式用法请自行 `load_dotenv()` 或通过环境变量注入。

---

## 测试

```bash
python3 -m unittest discover -s tests -v
```

52 个测试覆盖：Inbox 去重、规则过滤、价值评分、摘要合并、Router 三档决策、审批通过/拒绝/只能用一次、Outbox 重试、通知抑制、压缩不丢日志、悬空 tool call 修复、Chain-of-Recall、Watchdog 心跳恢复与停滞升级、崩溃/进程重启恢复、HTTP 归一化、WorkerProfile/persona/workspace 隔离、capability mock，以及 DSH 凭据读取与 DeepSeek Messages 协议转换。

---

## 设计边界（请勿直接用于生产）

这是一个**可运行的架构 demo**，刻意保持小而透明。真实上线前需要替换/加强：

- **Mock 大脑**：默认策略是规则驱动的；开放域任务需要真实模型。
- **沙箱**：本地目录 + shell 黑名单，不是容器/微虚拟机。它能阻止路径逃逸，但不是安全边界。
- **单机 SQLite**：没有分布式租约、多副本、消息队列。多进程同时消费会重复执行；生产建议 Postgres + 任务队列 + 幂等键。
- **At-least-once**：事件/后台任务可能重复投递；“先执行外部副作用、后写结果”的窗口需要业务幂等。审批单本身是原子状态转换，但同样存在“副作用已发生、进程崩溃”的极小窗口。
- **凭据**：没有 Vault/代理层；demo 只让子进程继承最小环境变量，不能替代真正的凭据隔离。
- **安全**：HTTP 无鉴权、只监听 localhost；生产必须加认证、限流、请求签名。
- **Watchdog**：当前是确定性的心跳/停滞检测；论文里“用模型判断进度是否偏离”没有实现（接口留好了）。
- **记忆整理**：实现了压缩与 Spill，没有实现论文提到的 Dreaming / 长期记忆自动整理。
- **可观测性**：`metrics` 表 + JSON API，不是 OpenTelemetry；生产应接入 trace/metrics。

---

## 参考

- Anthropic, *[Building always-on agents](https://claude.com/resources/articles/building-always-on-agents)* — Run/Session、Event Inbox、Timers、Memory、Permissions、Outbox。
- Anthropic, *[Scaling Managed Agents with stable interfaces](https://www.anthropic.com/research/managed-agents)* — 分离 brain / hands / session，session 作为 context window 之外的对象。
- Claude Platform, *[Managed Agents overview](https://platform.claude.com/docs/en/managed-agents/overview)*。
- DeepSeek Harness, *Super-agent 设计探索：迈向更自主的 Agent 系统*，2026-10-31；中文解读：[IT之家](https://m.sohu.com/a/1095485776_114760/)。
- DeepSeek Harness, *[dsh-superagent-prototype](https://github.com/deepseek-ai/dsh-superagent-prototype)* — 生产取向的参考原型（TypeScript / DSH 插件），本项目是它的 Python 教学版精简实现。
- 七牛开发者, *[Anthropic：Agent 不必一直运行，也能持续工作](https://developer.aliyun.com/article/1785161)* — 对五构件与运行闭环的中文拆解。

## License

MIT
