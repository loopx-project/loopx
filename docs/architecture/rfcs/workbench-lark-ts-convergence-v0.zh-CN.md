# RFC：`loopx-lark` TypeScript 收敛与 Workbench × Lark 融合方案（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** Proposal
- **作者 / 责任人：** LoopX 维护者、Workbench 与 Lark 集成负责人
- **创建：** 2026-12-19
- **最近规范修订：** 2026-12-19
- **实现基线：** `d64a0fff6c`
- **相关契约：** [TypeScript 控制面迁移 v0](typescript-control-plane-migration-v0.zh-CN.md)、[Goal Channel 协作模型 v0](goal-channel-collaboration-v0.zh-CN.md)、[管家统一入口 v0](steward-unified-entry-v0.zh-CN.md)、[App 对话与可复用异步工作投递 v0](app-conversation-and-async-inbox-v0.zh-CN.md)、[人工确认的领域操作 v0](human-confirmed-domain-operations-v0.zh-CN.md)、[数字员工 Workbench、前端收敛与飞书协作路线图](../../product/roadmaps/digital-worker-workbench-feishu-paths.zh-CN.md)
- **语言镜像：** [English](workbench-lark-ts-convergence-v0.md)

## 文档地图与维护约定

第 1–11 节为规范性内容；第 12 节记录待决事项；附录 A–C 为非规范性内容。中英文文档互为语义镜像，必须同步修改。

---

## 1. 决策摘要

1. **将全部 Lark 传输、事件消费、App 租约仲裁与 Card 2.0 安全能力收敛到单一 TypeScript `loopx-lark` 归属者。** Phase 0 在 `apps/workbench/packages/daemon/src/lark/` 落地共享核心，Phase 1 抽取为独立 TypeScript 包（`@loopx/lark`），与 [TypeScript 控制面迁移 v0](typescript-control-plane-migration-v0.zh-CN.md) 保持一致。
2. **坚持 `loopx-core` 作为唯一任务与控制面权威。** `Goal`、`Todo`、`claim`、领域 `lease`、`quota`、`Turn` 与 `Gate` 状态仍完全由 `loopx-core` 写入与仲裁；所有 Lark 表面仅承担交互入口、受鉴权动作中继与投影下沉，绝不另建并行任务账本。
3. **严格隔离 Lark Channel（`--as bot`）与 Lark Connector（`--as user`）。** Channel 负责双向人机对话、管家与 Goal 话题复用、交互式审批/问答/计划卡片及推送协同；Connector 负责只读个人信号采集（日历、任务、会后纪要/妙记、关注群聊与联系人），并将 `im.message.receive_v1 --as bot` 从默认订阅集合中移除。
4. **消除隐式 `--profile` 漂移与单 App WebSocket 事件总线争抢。** 所有机器人调用与完成迁移的 Connector 调用均绑定显式 profile；临时默认 profile 必须类型化并可见。每个 App 级 WebSocket 消费者启动前均通过跨栈 `LarkAppLeaseRegistry` 预检，与 Core 的 Python 监听器共享由 OS 文件锁支撑的 App ID 租约。
5. **在不破坏既有默认行为的前提下融合 Workbench × Lark 体验与 `F5` 设置面。** 提供 App ↔ Lark 管家对等能力、单次消费的 Web ↔ Lark 双向审批/问答/结果同步、默认关闭的仅主人可开启话题群、默认关闭的可配置快捷触发词新对话，以及带跨面冲突检测的统一 `FeishuIntegrationsSettings`。
6. **本文不批准：** 将 `Goal`/`Todo`/`Gate` 写权威迁入 Lark 或 Workbench、自动批准权限或计划确认卡、在缺乏显式群授权契约前向非主人开放话题群，或在真实路径验收通过前改变任何新增交互能力的默认开关状态。

## 2. 问题与动机

在基线 `d64a0fff6c` 上，LoopX 同时运行着 Python（`loopx/extensions/lark/`、`loopx/chat/lark_api.py`、`loopx/cli_commands/*lark*.py`）与 TypeScript（`apps/workbench/packages/daemon/src/`、`apps/workbench/packages/web/`）两套独立的 Lark 集成栈。两套栈分别围绕不同产品路径演进：Core 构建了受治理的 Goal Channel、管家私聊和可选扩展能力；Workbench 构建了本地私聊机器人（`FeishuChat`）、合并推送服务（`PushService`）以及个人信号采集（`LarkChannel` / `LarkEvents`）。

双栈割裂导致了任一侧都无法单独闭环的实际故障：

| 用户 / 运营故障 | 基线 `d64a0fff6c` 已核对根因 | 架构本质缺口 |
| --- | --- | --- |
| 开启个人信号采集后打断 Core `lark-bridge` 或陷入 `busy-elsewhere` 循环 | `LarkChannel.settings()` 默认将 `events` 设为 `['im.message.receive_v1']`（`channels/lark.ts`），`LarkEvents.launch()` 在不传 `--profile` 的情况下启动 `lark-cli event consume im.message.receive_v1 --as bot`（`channels/lark-events.ts`），且不接入 Core 的 `try_exclusive_file_lock` 文件租约（`goal_topic_runtime_service.py`） | 隐式默认 `--profile` 漂移 + 缺乏跨栈 App-ID 消费者锁仲裁（仅属本机进程围栏，不是领域 lease） |
| 推送通知从错误机器人发出，或在切换 `lark-cli` 默认 profile 后静默失效 | `PushService.run()` 省略 `--profile`（`push.ts`），而 `FeishuChat.run()` 硬编码 `--profile loopx-workbench`（`feishu-chat.ts`） | 各自为战的 CLI 封装，缺少显式 profile 绑定 |
| 在一端处理完审批后，另一端可能残留可点卡片或出现会话割裂 | W2 在 Web 端结案后已能更新仍被本进程跟踪的审批/问答卡，但仅限 Workbench `ThreadManager` 状态与本地仍跟踪的卡片；Core `lark-bridge` 的管家/Goal 会话及计划流程走另一套 Python 卡片与回调管道（`team_plan_confirmation.py`、`goal_channel_operation.py`、`private_steward_triage.py`），缺少统一结案契约 | 两套并行私聊运行时与三套卡片实现；W2 仅部分对等，Core 则是独立链路 |
| 长回复或技术日志触发飞书 `230028` 审核拦截或代码围栏错乱，各通道表现不一致 | `feishu-chat-cards.ts` 实现了线性时间后行断言邮箱脱敏、引用感知围栏闭合、凭据脱敏与 200 组件上限；`feishu-card.ts` 缺少后行断言、引用感知围栏、组件计数与凭据脱敏；Python `message_card.py` / `card_templates.py` 则是第三套 Card 1.0/2.0 混用实现 | 三套未共享的 Card 2.0 预算与安全脱敏实现 |
| 设置页并列展示三块互不知情的飞书配置，无法识别多个入口共用了同一个 App ID | `FeishuIntegrationsSettings.tsx` 将 `LoopxLarkBridgeSettings`、`FeishuSettingsDialog` 与 `assistant/lark` 入口顺序拼装，缺少跨面 App/profile 冲突诊断 | 前端设置页直接暴露了后端割裂 |

**具体故障链路。** 开发者先将某个飞书应用接入 Core `lark-bridge` 并保留为 `lark-cli` 默认 profile，随后打开 Workbench 个人信号功能以监听日历与会议纪要。`LarkEvents` 随即在隐式默认 profile 上拉起 `lark-cli event consume im.message.receive_v1 --as bot`。由于飞书对同一 App ID 只允许建立一条活跃 WebSocket 事件总线，两个进程立即争抢同一应用，Workbench 报 `another event bus is already connected`（`busy-elsewhere`），Core 管家同步掉入断线重试循环。

### 不变量

1. **单一控制面权威：** `loopx-core` 始终是 `Goal`、`Todo`、`claim`、领域 `lease`、`quota`、`Turn` 与 `Gate` 迁移的唯一权威写入者；Lark 回调与投影绝不绕过 Core 或宿主类型化动作 API 修改状态。
2. **显式 profile 身份：** 所有机器人 `lark-cli` 调用必须显式传入 `--profile <name>`；用户态 Connector 调用完成迁移后同样必须绑定显式 profile。迁移期任何未迁移的默认 profile 使用都必须表示为可见的类型化 `legacyDefault` 状态，并在 Phase 3 前解析为显式 profile 或禁用。
3. **单 App ID 唯一 WebSocket 持有者：** 同一主机上跨越 Python Core 与 TypeScript Workbench，至多一个 App 级事件消费者/多路复用器持有同一 `app_id` 的 `im.message.receive_v1` 与 `card.action.trigger` 订阅；该进程内所有事件键共享同一租约。
4. **Channel 与 Connector 严格边界：** 只读个人信号采集（`--as user`）绝不默认订阅机器人 IM 事件，也绝不打开交互式对话写入链路。
5. **单次消费的双向结案：** 审批、问答或计划在 Web 或 Lark 任一端处理后立即原子结案并原地更新远端卡片为不可交互终态；重复点击或迟到文本回复按已结案幂等拒绝。
6. **确定性、线性时间的卡片安全引擎：** 所有外发 Card 2.0 必须经由同一套纯函数预算与脱敏引擎，强制满足 `<= 28 KiB`、`<= 200` 组件、线性时间邮箱脱敏、凭据掩码与引用感知代码围栏闭合。
7. **新增行为默认关闭：** 所有新增交互特性默认处于关闭状态，仅在主人显式配置后生效。

## 3. 范围与非目标

### 范围内

- 盘点并收敛横跨 Python 与 TypeScript 的 5 项重复/漂移聚类。
- 定义三层 TypeScript `loopx-lark` 目标架构：Layer 1 传输/租约/卡片安全核心、Layer 2 Channel 与 Connector 分离层、Layer 3 冲突感知的统一 `FeishuIntegrationsSettings`（`F5`）。
- 定义 App ↔ Lark 管家对等、Web ↔ Lark 双向审批/问答/结果同步、仅主人可开启的话题群白名单，以及可配置的快捷触发词新对话。
- 规划四阶段演进路线（Phase 0–Phase 3）：从零破坏性 TS 核心落盘，经 Core `lark-bridge` 收敛与可选扩展能力迁移，最终安全下线重复 Python 传输模块。

### 非目标

- 替换 `loopx-core` 的状态存储、调度器或 `Goal`/`Todo`/`Gate` 协议。
- 重写非 Lark 的 Workbench 适配器（`codex`、`claude`、`dsh`、`antigravity`、`pi`）或 Core `Turn` 执行语义。
- 支持多租户公共机器人或未授权群成员直接触发工作区动作。
- 在 v0 中用自研 Node OAuth/WebSocket 客户端替换 `lark-cli`；`lark-cli` 继续作为凭据隔离执行边界。

## 4. 当前系统契约

基于 `origin/main` 基线 `d64a0fff6c` 逐文件核验。

### 4.1 跨栈现状盘点

| 表面 / 层级 | 运行时 | 核心源码文件（`d64a0fff6c`） | 当前职责与 profile 行为 |
| --- | --- | --- | --- |
| **Layer A：可选 `loopx-lark` 扩展能力** | Python | `loopx/extensions/lark/extension.toml`（`v1.7.0`）、`event_inbox.py`、`event_collector.py`、`event_collector_runtime.py`、`goal_channel.py`、`goal_channel_operation.py`、`reviewer_notification.py`、`periodic_report_delivery.py`、`periodic_report_request.py`、`document_comment_provider.py`、`presentation/{kanban,explore_results,periodic_report,card_templates}.py`、`loopx/cli_commands/{lark_inbox,lark_kanban,explore_feishu_commands}.py` | README 列出的 8 项能力（`lark-event-inbox`、`lark-reviewer-notification`、`lark-kanban-projection`、`lark-goal-channel`、`lark-explore-projection`、`lark-periodic-report-announcement`、`lark-periodic-report-source`、`lark-miaoda-html-report`）；manifest 含 7 个 `[[provides]]` 条目及 `lark-periodic-report-source` hook adapter，另支持文档评论。已配置 profile 经共享 `lark_args` 传递，未配置时仍会省略 `--profile` |
| **Layer B：Core Chat 外部对话传输** | Python | `loopx/chat/lark_api.py`（`LarkChatRequestMixin`）、`loopx/cli_commands/lark_bridge.py`、`loopx/extensions/lark/{private_conversation_api,private_conversations,private_progress,private_topic_lanes,private_mention_topics,goal_topic_runtime,goal_topic_runtime_service,app_setup,team_plan_confirmation,card_callback}.py` | 承载 `loopx lark-bridge`、私聊管家/项目对话、多 Goal 话题群及 `team.plan` / `operation.execute` 确认卡；监听命令显式传 `--profile`，其他调用仍使用允许空 profile 的 `lark_args`；仅在 Python 进程间使用 `try_exclusive_file_lock` 租约（`sha256(app_id)[:32]`） |
| **W1：Core Bridge 与通知 Web UI** | TypeScript（Web） | `apps/workbench/packages/web/src/loopx/lark-bridge.ts`、`LoopxLarkBridgeSettings.tsx`、`StewardLarkNotifyControls.tsx` | 纯类型化回环代理，对接 `/api/loopx/api/chat/lark/*`；零传输层重复 |
| **W2：Workbench 私聊机器人（`FeishuChat`）** | TypeScript（Daemon + Web） | `apps/workbench/packages/daemon/src/feishu-chat.ts`、`feishu-chat-cards.ts`、`FeishuSettingsDialog.tsx` | 面向 `ThreadManager` 的并行单聊机器人，具备宿主级审批/问答/计划交互卡、实时进度卡、`echoWeb`、斜杠命令与扫码创建；硬编码 `FEISHU_PROFILE = 'loopx-workbench'` |
| **W3：推送通知服务（`PushService`）** | TypeScript（Daemon） | `apps/workbench/packages/daemon/src/push.ts`、`feishu-card.ts`、`push-coalescer.ts`（在 `daemon-main.ts` 装配） | 免打扰暂存、合并汇总、`HOURLY_LIMIT = 30`，通过 `coveringRecipient`/`coverFailed` 与 `FeishuChat` 协同避重；**省略 `--profile`** |
| **W4：个人信号通道（`LarkChannel` / `LarkEvents`）** | TypeScript（Daemon + Web） | `apps/workbench/packages/daemon/src/channels/{lark,lark-events,lark-material}.ts`、`LarkSettings.tsx` | 以 `--as user` 轮询日历/任务/关注会话并读取会后纪要妙记；**省略 `--profile`**，且默认将 `events` 设为 `['im.message.receive_v1']` 并以 `--as bot` 消费 |

### 4.2 重复与漂移矩阵（5 项聚类）

| 聚类 | 份数 | 基线 `d64a0fff6c` 归属源码 | 分叉与缺陷实证 |
| --- | --- | --- | --- |
| **`lark-cli` 进程封装** | 4 | Python `cli_transport.py`（`run_command`）+ `goal_channel_transport.py`；TS `FeishuChat.run`/`api`（`feishu-chat.ts`）；TS `PushService.run`（`push.ts`）；TS `executeLark`/`materialCommand`（`channels/lark.ts`） | 进程、超时、输出与错误处理各不相同；W2/W4 已共用 `larkProcess`，但 Push 重复实现环境清理；`PushService` 与 `LarkChannel` 省略 `--profile`；缺少共享认证/profile 状态缓存 |
| **扫码创建与登录状态机** | 2 | Python `LarkAppSetupManager`（`app_setup.py`，支持 `config init --new --brand`）与 TS `FeishuChat.runSetup`（`feishu-chat.ts`，硬编码 `loopx-workbench` + `auth login --domain im`） | 独立维护状态机、URL 提取规则、品牌参数与取消逻辑 |
| **`event consume` 事件消费循环** | 3 | Python `LarkGoalTopicRuntimeService` + `goal_topic_runtime.py` + `event_collector_runtime.py` + `team_plan_confirmation.py`；TS `FeishuChat.launch`/`launchCardConsumer`；TS `LarkEvents.launch` | 各自实现预检、退避与 NDJSON 解析；Python 文件锁（`lark_event_consumer_owned_elsewhere`）对 TS 消费者不可见 |
| **Card 2.0 预算与脱敏引擎** | 3 | Python `presentation/{message_card,card_templates,team_plan,triage_card}.py` + `goal_channel_operation.py`；TS `feishu-chat-cards.ts`；TS `feishu-card.ts` | `feishu-chat-cards.ts` 具备 28 KB + 200 组件上限、线性后行断言 `EMAIL_RE`、引用感知 `FENCE_LINE_RE` 与 `maskFeishuSecrets`；`feishu-card.ts` 缺少后行断言、引用感知围栏、组件计数与凭据掩码；Python 混用 Card 1.0/2.0 且无统一 28 KB 降级 |
| **隐式 `--profile` 漂移与事件总线争抢** | 跨栈运行时隐患 | `push.ts`、`channels/lark.ts`、`channels/lark-events.ts`、`feishu-chat.ts`、`goal_topic_runtime_service.py` | `LarkEvents` 在隐式默认 profile 上默认消费 `im.message.receive_v1 --as bot`，`PushService` 同样省略 `--profile`，在 Core 与 Workbench 共存时直接触发身份漂移与 `another event bus is already connected` |

## 5. 目标架构

```text
+-----------------------------------------------------------------------------+
| Layer 3：统一冲突感知 Web 设置面（FeishuIntegrationsSettings，F5 收敛）       |
|  - 跨面 App/Profile 实时冲突条（Core Bridge / Channel / Push / 个人信号）     |
|  - 主次职责分层  |  话题群白名单与快捷触发词配置                              |
+--------------------------------------+--------------------------------------+
                                       |
           +---------------------------+---------------------------+
           v                                                       v
+--------------------------------------+  +-----------------------------------+
| Layer 2A：Lark Channel（--as bot）    |  | Layer 2B：Lark Connector          |
|  - App <-> Lark 管家对等会话/话题模型  |  |           （--as user，只读）      |
|  - 双向审批/问答/计划卡片（单次令牌）   |  |  - 日历与任务信号                  |
|  - 仅主人可开启的话题群（1:1 隔离）    |  |  - 会后纪要与妙记                  |
|  - 快捷触发词新对话（OnIt -> DONE）   |  |  - 关注群聊与联系人                |
|  - 与 PushService 避重协同            |  |  - 默认不含 bot IM 事件            |
+------------------+-------------------+  +-----------------+-----------------+
                   |                                        |
                   +-------------------+--------------------+
                                       v
+-----------------------------------------------------------------------------+
| Layer 1：共享 TS Lark 传输与卡片核心（@loopx/lark）                           |
|  - LarkCliTransport（强制显式 --profile、凭据脱敏、30s 状态缓存、错误分类）    |
|  - LarkEventConsumer + LarkAppLeaseRegistry（跨栈 App ID 冲突预检与租约）     |
|  - card-safety（28 KiB、200 组件、线性 230028 邮箱脱敏、引用感知围栏闭合）     |
+--------------------------------------+--------------------------------------+
                                       | 类型化回环 HTTP / RPC API
                                       v
+-----------------------------------------------------------------------------+
| loopx-core（唯一权威：Goal、Todo、Claim、Lease、Quota、Turn、Gate）           |
+-----------------------------------------------------------------------------+
```

### 5.1 归属与权威边界

- **`loopx-core`** 独占 `Goal`、`Todo`、`claim`、领域 `lease`、`quota`、`Turn`、`Gate`、会话绑定及规范动作提案（`operation.execute`、`team.plan`）的持久写权威。
- **`@loopx/lark`（Layer 1）** 拥有 `lark-cli` 进程执行、显式 profile 解析、状态缓存、扫码引导编排、受管 `event consume` 子进程、跨栈 App-ID 消费者锁仲裁（仅属本机进程围栏，不是领域 lease）以及纯函数 Card 2.0 安全降级。Phase 0 落盘于 `apps/workbench/packages/daemon/src/lark/`，Phase 1 抽取为独立工作区 TypeScript 包供 Workbench 与 Core 共用。
- **Lark Channel（Layer 2A）** 拥有机器人双向收发、管家与 Goal 话题复用、双向审批/问答/计划卡片结案、白名单话题群路由、快捷触发词新对话以及 `PushService` 协同去重。
- **Lark Connector（Layer 2B）** 拥有只读 `--as user` 个人信号采集（日历、任务、会后产物、关注联系人与群聊），不持有交互式对话写权威。

### 5.2 Layer 1 — 共享 TS 传输、租约注册表与卡片安全核心

#### `LarkCliTransport`

- **强制显式 profile：** 所有机器人命令必须传入经校验的非空 `profile`（匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$`）并显式传递 `['--profile', profile, ...]`。Connector 的 `--as user` 调用在完成配置后同样传递显式 profile；仅对未迁移的存量 Connector 配置允许携带类型化 `legacyDefault` 标记，并在设置页明确提示迁移。
- **凭据与环境隔离：** 剥离 `LOOPX_WORKBENCH_*` 与 `LOOCHAT_*` 环境变量，注入 `LARKSUITE_CLI_NO_UPDATE_NOTIFIER=1` 与 `LARKSUITE_CLI_NO_SKILLS_NOTIFIER=1`，拒绝内联敏感参数（`--app-secret`、`--client-secret`、`--access-token`、`--tenant-access-token`、`--user-access-token`、`--authorization`、`--bearer-token`），抛出的错误绝不回带原始 `stdout`/`stderr`。
- **30 秒有界状态缓存与主动失效：** 按 profile 缓存 `auth status --json` 与 `profile list` 观测结果 `30_000 ms`，消除 `FeishuChat`、`PushService`、`LarkChannel` 与冲突检查之间的重复子进程探测；在扫码创建完成、用户登录、切换 profile 或认证失败时立即失效缓存。
- **统一类型化错误分类：** 将进程与平台错误归一为封闭枚举：`cli_missing`、`timeout`、`sensitive_rejected`（`230028` / `EMAIL_ADDRESS`）、`card_rejected`（`200621`、`230001`、`230025`、`230099` 或不支持交互卡参数）、`bus_busy`（`another event bus is already connected`）、`console_off`、`auth_unavailable`、`cli_failed`。
- **统一扫码引导控制器：** 合并 `LarkAppSetupManager`（`app_setup.py`）与 `FeishuChat.runSetup`（`feishu-chat.ts`）为单一状态机，支持显式 `profile`、`brand`（`feishu` | `lark`）、应用创建（`config init --new`）与用户身份授权（`auth login --domain ...`），且仅接受官方飞书/Lark 域名验证链接。

#### `LarkEventConsumer` 与 `LarkAppLeaseRegistry`

- **单一事件消费运行时：** 替代 `FeishuChat` 与 `LarkEvents`（以及 Phase 1 中 Python `goal_topic_runtime.py`）各自维护的拉起、预检、退避与 NDJSON 解析循环。上线前统一执行 `--dry-run` 前置检查，以 stderr ready 标记或有效 NDJSON 载荷作为就绪门禁，按代际令牌隔离重启残余流，并将 `reason: signal` 退出明确归类为异常断连。
- **跨栈 `LarkAppLeaseRegistry`：** 启动任何 WebSocket 消费者前，经 `LarkCliTransport` 将已配置 profile 解析为规范 `app_id`（`cli_...`）并执行独占仲裁：
  1. 复用 Python 的机器级目录 `~/.loopx/lark-consumers/` 与 `sha256(app_id)[:32]` 键，并在同一路径上获取与 `try_exclusive_file_lock` **相同的 OS 级排他文件锁**；仅检查锁文件是否存在或 PID 是否存活不算互斥。增量持有者元数据权限为 `0600`，仅含 `{ ownerSurface, profile, pid, acquiredAt }`，不得包含凭据或群 ID。
  2. 预检汇总 Core bridge 接口（`/api/chat/lark/private-conversations`、`/api/chat/lark/connections`）、Workbench Channel、Push 与个人信号的 App 占用清单，在 `lark-cli` 尝试建立竞争 WebSocket 前确定性拦截冲突。
  3. 检测到冲突时 fail-closed 返回类型化状态 `bus_conflict`，指明冲突归属面与 profile，绝不反复抢占重连。

#### 纯函数 `card-safety` 引擎

抽取零 IO 纯函数模块，统一 `feishu-chat-cards.ts` 与 `feishu-card.ts`：

- 递归校验 `FEISHU_CARD_MAX_BYTES = 28 * 1024` UTF-8 字节上限与 `FEISHU_CARD_MAX_COMPONENTS = 200` 组件上限（覆盖 `elements`、`columns`、`collapsible_panel` 与 `form`）。
- 统一采用线性时间后行断言 `EMAIL_RE`（`(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@...`），防止长字符串在 Node 事件线程上触发二次回溯，同时规避 `230028` 拒收。
- 统一采用支持引用块的 CommonMark 围栏追踪（`^( {0,3}> ?)? {0,3}(\`{3,}|~{3,})(.*)$`）执行 `splitMarkdownSafe` 与 `clipMarkdownSafe`。
- 先执行 `maskSecrets` 与敏感键脱敏再截断，避免截断暴露半段凭据；在 `lark_md` 中保留显式 `<at ...>` 标记并将其他原始 XML 类标签转义为可见字符。
- 提供确定性 4 档降级策略（`tier 0` 全量 → `tier 1` 收缩折叠区 → `tier 2` 摘要加链接 → `tier 3` 必达极简卡）及有界 Markdown 兜底正文。

### 5.3 Layer 2 — Channel 与 Connector 分离契约

#### Layer 2A：Lark Channel（对话与交互入口）

1. **App ↔ Lark 管家对等：**
   - 全局管家与 Goal 管家在 Web 与 Lark 两端共享同一套会话/话题能力模型：每个 Goal 由一名管家协同多个已注册 LoopX Agent，同时保持按受众隔离的会话记录（`audience: owner | group`）。
   - Lark 话题串以 1:1 方式映射到 `(binding_id, source_ref, topic_ref)` 独立会话车道（对齐 `private_topic_lanes.py` 与 `steward-unified-entry-v0`），多话题并行推进互不阻塞、互不串上下文。
2. **Web ↔ Lark 双向审批、问答与结果对等：**
   - 每张待处理审批、问答或计划卡片嵌入绑定到 `(interaction_id, target_revision, audience_id)` 的单次消费结案令牌及规范卡片摘要。
   - 在 Web 端处理该交互后，系统立即发出规范结案事件并通过 `PATCH /open-apis/im/v1/messages/<id>` 原地将对应 Lark 卡片更新为不可交互终态（`已批准` / `已拒绝` / `已回答` / `已在网页端处理`）。
   - 在 Lark 端通过 `card.action.trigger` 回调令牌或经校验的引用回复处理后，原子认领并结案底层宿主或 Core 动作，原地更新卡片并同步刷新 Web 端；重复点击或过期操作幂等返回已处理提示，绝不重复执行。
   - 可选的 Web 轮次结果回显（`echoWeb`，默认 `false`）将源自 Lark 线程的 Web 轮次终态同步回 Lark，并与 `PushService` 通过 `coveringRecipient` / `coverFailed` 避重协同，确保同一等待、失败或完成事件最多通知主人一次。
3. **仅主人可开启的话题群白名单（默认关闭）：**
   - 由 `topicGroups.enabled`（默认 `false`）与显式白名单 `allowedChatIds` 控制。
   - 在机器人已入群的群聊内，仅经身份校验的主人可通过 `/topics` 开启、`/topics off` 关闭（或在设置页配置）；已开启群内所有非主人消息静默丢弃，不发回复、不建会话。
   - 话题群内每个话题根（`root_id`）严格 1:1 映射到独立线程（`(chat_id, root_id) -> thread_id`），绝不改写主人私聊的当前活跃线程指针。
4. **快捷触发词新对话（默认关闭）：**
   - 由 `quickTriggers: QuickTriggerRule[]`（默认 `[]`）控制，支持主人自定义精确短语或前缀（如 `"我看看"`、`"炼化一下"` 或自定义前缀及可选模板/目标 Agent）。
   - 主人消息命中触发词后，Channel 创建一条全新隔离线程，按已校验的消息回查注入被引用消息或话题上下文，接收时打 `OnIt` 表情、完成后打 `DONE` 表情并回复该触发消息，绝不劫持当前活跃会话。

#### Layer 2B：Lark Connector（只读个人信号，`--as user`）

- 保留以 `--as user` 读取日历、任务、会后纪要/妙记及关注群聊与联系人的只读信号链路。
- **修正默认订阅：** 新创建的 `LarkChannelSettings` 默认仅包含用户态事件（默认 `[]`，提供一键启用 `vc.meeting.participant_meeting_ended_v1`、`vc.note.generated_v1`、`minutes.minute.generated_v1` 与 `task.task.update_user_access_v2`），明确将 `im.message.receive_v1 --as bot` 移出默认列表。
- 若需在 Connector 中订阅任何机器人维度 `im.*` 事件，必须同时满足两项前置条件：配置显式机器人 profile，并通过 `LarkAppLeaseRegistry` 冲突预检确认该 `app_id` 未被 Channel 或 Core bridge 占用。

### 5.4 Layer 3 — 统一冲突感知 Web 设置面（`F5` 收敛）

`FeishuIntegrationsSettings.tsx` 收敛为单一分层设置页：

1. **顶部实时 App/Profile 冲突条：** 消费统一守护进程诊断接口，集中展示 Core 私聊桥接、Core Goal Channel、Workbench Channel、Push 与个人信号各自解析出的 `profile`、`appId`、`identityMode`（`bot` | `user`）和 `leaseState`（`live` | `standby` | `conflict` | `unconfigured`）。当两个入口在机器人事件消费上解析到同一 `appId` 时，冲突条精确点名双方并提供直接修复操作（解绑重复项或切换独立 profile）。
2. **清晰的主次入口角色：**
   - **主入口 — 工作区与 Goal 桥接 / Channel：** Core 管家与 Goal Channel 绑定（`LoopxLarkBridgeSettings`）与交互式 Channel 能力（在 Phase 1 收敛为单一界面）。
   - **辅入口 — 本地推送与免打扰：** 通知兜底、合并汇总、免打扰时段与显式 profile 选择。新配置默认继承 Channel profile；既有 Push 配置通过一次性显式迁移或主人选择保留当前解析到的 App，绝不静默改绑到 `loopx-workbench`。
   - **辅入口 — 个人信号 Connector（`--as user`）：** 日历、任务、会后纪要/妙记与关注范围配置，内置显式 profile 选择与机器人 IM 冲突守卫。
3. **Channel 策略配置：** 原位管理 `echoWeb`、仅主人可开启的话题群白名单（`allowedChatIds`）以及快捷触发词列表。

## 6. 备选方案与设计取舍

| 决策点 | 选定方案 | 放弃方案 | 取舍说明 |
| --- | --- | --- | --- |
| `loopx-lark` 目标实现语言 | TypeScript（`daemon/src/lark/` → `@loopx/lark`） | 长期保留 Python `loopx/extensions/lark/` 并在 TS 维护镜像 | 需要分阶段迁移，但彻底终结双栈重复并与 Workbench 及 TS 控制面迁移保持单一归属 |
| v0 底层传输介质 | 通过统一 `LarkCliTransport` 封装 `lark-cli` | 在 Node 内直接实现飞书 OAuth/WebSocket SDK | 保留子进程边界开销，但延续 `lark-cli` 凭据隔离且 LoopX 零凭据落盘 |
| 跨栈 WebSocket 仲裁 | 共享机器级 `sha256(app_id)` OS 文件租约 + HTTP 预检 | 依赖 `lark-cli` 运行期报错（`busy-elsewhere`）再重试 | 增加少量本地租约元数据管理，但避免静默抢断与重连风暴 |
| 个人信号 bot IM 默认项 | 将 `im.message.receive_v1 --as bot` 移出默认列表，需显式 profile + 预检开启 | 继续在 `LarkChannel` 中默认开启 `im.message.receive_v1` | 需要 bot 事件的用户需显式绑定独立 profile，直接根除最高频的跨栈总线冲突 |

## 7. 安全、隐私与兼容性

- **默认关闭对等：** `topicGroups.enabled` 默认 `false`、`quickTriggers` 默认 `[]`、`echoWeb` 默认 `false`、Connector 默认排除 `im.message.receive_v1`。既有已开启配置在不破坏启动的前提下继续可读，若隐式默认 profile 与其他入口冲突则给出可操作的冲突诊断。
- **鉴权与租户边界：** Channel 私聊与话题群严格校验 `owner` 的 `open_id`，白名单话题群内非主人消息静默丢弃；Core `operation.execute` 与 `team.plan` 卡片继续保留操作人白名单、租户成员核验、过期校验与不可变卡片摘要校验。
- **凭据与公私数据边界：** 应用密钥、token、`chat_id`、`open_id`、本机路径与原始 `lark-cli` stderr 绝不进入公开日志、错误文本或仓库测试夹具；租约文件与游标状态以 `0600` 权限原子写入本机主人私有目录。
- **新旧读写共存：** Phase 0–2 期间，Python Core 监听器与 TS 消费者通过共享 `sha256(app_id)[:32]` 锁目录及回环 HTTP 契约安全共存；包含 `im.message.receive_v1` 的旧版 `LarkChannelSettings` 仍可解析并触发非破坏性冲突预检。
- **Fail-closed 约束：** 引用目标查询未知时绝不对当前活跃会话执行 `/stop` 或审批决定；发信结果不明时记为未确认且不脱离幂等键盲目重发；机器人命令缺失显式 profile 时在启动 `lark-cli` 前直接失败。

## 8. 迁移与回滚

### 8.1 准入与切换门禁

- **Phase 0 → Phase 1：** `FeishuChat`、`PushService`、`LarkChannel`、`LarkEvents` 的 TS 单测/集成测试全绿，且跨栈租约冲突负例在真实 Python Core 锁路径下通过验证。
- **Phase 1 → Phase 2：** Core `lark-bridge` 全部会话能力（私聊管家、项目对话、多 Goal 话题群、outbox 重启续投、受众隔离、交互式审批/问答卡）在真实 SQLite Core 上达成对等后，方可将默认对话运行时切换为 TS。
- **Phase 2 → Phase 3：** `extension.toml` 下每一项可选扩展能力在 TS provider 上通过共享黄金夹具与真实回读测试后，方可删除对应 Python 实现。

### 8.2 回滚保障

- **Phase 0：** 纯增量内部 TS 收敛 + 默认关闭开关；关闭开关或回退提交即可恢复既有行为；新增 profile/设置字段无需向下逆迁移。
- **Phase 1：** Core 对话传输切换受运行时选择器门控（`LOOPX_LARK_RUNTIME=python|ts`，在 Phase 1 退出门禁通过前默认 `python`）。切回 `python` 可直接沿用既有投递日志与绑定记录，无需数据导出或逆迁移。
- **Phase 2：** 每项可选扩展能力在 `extension.toml` 中独立切换入口且保持磁盘收件箱、游标与回执格式不变；通过 `loopx extension rollback loopx-lark --execute` 即可按能力安全回滚。
- **Phase 3：** 仅在 `SP1`–`SP4` 与 `F5` 真实路径验收全部通过且获得明确维护者合并授权后，才执行破坏向后兼容的重复 Python 传输模块删除。

## 9. 验证与验收

| 阶段 / 声明 | 测试或证据载体 | 达标结果 | 验证边界 / 排除项 |
| --- | --- | --- | --- |
| **P0-A：显式 `--profile` 与传输层收敛** | TS daemon 单元测试（`lark-transport.test.ts` 及更新后的 `feishu-chat.test.ts`、`push.test.ts`、`lark-channel.test.ts`） | 100% 机器人 CLI 调用携带 `--profile`；内联密钥参数被拒绝；30 秒状态缓存在扫码/登录/错误后立即失效 | 不覆盖飞书云端真实 OAuth 交互 |
| **P0-B：跨栈 App 租约与冲突守卫** | 双向负例集成测试：Python 持锁后启动 TS；再由 TS 持锁并让 Python `try_exclusive_file_lock` 对同一 `app_id` 尝试加锁 | 后启动方均在拉起 `lark-cli` 前 fail-closed；任一侧释放后另一方可正常获锁 | 单机 OS 文件锁，不检测跨机器共用同一 App ID |
| **P0-C：纯函数 `card-safety` 对等** | 性质测试与边界测试（`card-safety.test.ts`）：`>28 KiB`、`>200` 组件、诱发回溯的 `100 KB` `@` 字符串（`<50 ms`）、嵌套引用块代码围栏、敏感键 | 4 档降级均满足预算；零未闭合围栏；零明文邮箱或凭据泄漏 | 不替代真实飞书客户端视觉核验 |
| **P0-D：双向同步、白名单话题群与快捷触发词** | Daemon 集成测试（`feishu-chat.test.ts`、`push.test.ts`）含负例：Web 结案原地更新 Lark 卡片、过期卡片点击幂等拒绝、话题群非主人静默丢弃、快捷触发词新建隔离线程且不改活跃线程、`PushService` 对已覆盖等待/失败事件避重 | 全部正负例通过；默认关闭时行为与基线完全一致 | 使用本地仿真 `lark-cli` 夹具；线上回调链路需授权测试 App 单独实测 |
| **P0-E：冲突感知 Web 设置面（`F5`）** | Web 单元测试 + Playwright E2E（`1440×900` 与 `390×844`），对接打包 daemon 与独立 SQLite Core | 冲突条准确标出冲突表面与 profile；话题群与快捷触发词配置可持久保存并回读一致 | 需在打包产物环境下运行浏览器回归 |
| **P1：Core `lark-bridge` TS 运行时统一** | 跨栈对等测试集（对照 `tests/test_lark_bridge_cli.py`、`tests/test_lark_private_conversations.py`、`tests/extensions/test_lark_goal_topic_runtime.py`、`tests/extensions/test_lark_private_conversations_equivalence.py` 或其 TS 等价测试）+ 真实 SQLite 重启恢复 + 授权测试 App 冒烟 | Core 回执逐字节等价、重启零重复轮次、宿主级审批/问答卡在 Core 管家与 Goal 会话闭环 | 不含 Base/看板/Explore/Miaoda 等可选下沉能力 |
| **P2：可选扩展能力 TS provider 迁移** | 逐能力黄金夹具对等测试（`lark-event-inbox`、`lark-reviewer-notification`、`lark-goal-channel`、`lark-kanban-projection`、`lark-explore-projection`、`lark-periodic-report-*`、`lark-miaoda-html-report`、文档评论）+ `loopx extension doctor` | 原生 `<at>` 成员核验与精确回读、幂等键、游标绑定与 `0600` 私有存储完全保持 | 真实 Miaoda/Base 发布需授权测试目标 |
| **P3：旧传输模块下线门禁** | 删除重复 Python 传输模块后的完整 `SP1`–`SP4` 与 `F5` 真实路径回归 | CLI、Workbench daemon、Web UI 与授权测试 App 零退步 | 仅在维护者明确批准下线后执行 |

## 10. 运行契约

- **可观测性：** 提供只读诊断接口（`GET /api/lark/diagnostics`），按表面输出 `profile`、脱敏 `app_id` 指纹、`identity_mode`、`lease_state`、`realtime_status`、最近错误码与丢弃/冲突计数，绝不输出凭据、token 或消息正文。
- **类型化错误码：** 在 Web 设置页与 `loopx lark-bridge status` 统一呈现可操作错误码（`bus_conflict`、`profile_required`、`console_off`、`auth_unavailable`、`sensitive_rejected`、`card_rejected`、`callback_already_settled`、`quote_target_unknown`）。
- **容量与退避：** 保留非紧急推送 `HOURLY_LIMIT = 30`、有界内存缓存（`MAX_BOUNDED_CACHE = 500`）、上限 `300s`（`console_off` / `bus_conflict` 为 `600s`）的指数退避，并对已确认的本机租约冲突停止无效重试直至持有方释放。
- **升级与降级：** 租约目录、键摘要与 OS 文件锁语义是新旧版本共存契约。持有者元数据采用增量 advisory `v1` 格式；旧版 Python 可能重写或丢弃未知字段，因此互斥绝不能依赖这些字段。

## 11. 规范性交付计划

| 阶段 | 交付行为 | 准入门禁 | 退出证据 | 回滚路径 |
| --- | --- | --- | --- | --- |
| **Phase 0：共享 TS 核心、冲突守卫与 Workbench 融合切片** | 落盘 `daemon/src/lark/`（`LarkCliTransport`、`LarkEventConsumer`、`LarkAppLeaseRegistry`、`card-safety`）；将 `FeishuChat`、`PushService`、`LarkChannel`、`LarkEvents` 接入显式 profile 绑定（仅未迁移 Connector 配置允许类型化 `legacyDefault`）与冲突预检；从新建 Connector 默认配置移除 `im.message.receive_v1`；交付默认关闭的白名单话题群与快捷触发词新对话，完成 Workbench 会话的审批/问答/计划双向结案及可选结果回显；升级冲突感知 `FeishuIntegrationsSettings` | 基线 `d64a0fff6c` 洁净 | P0-A 至 P0-E 验收行全绿 | 关闭默认开关或回退 Phase 0 PR；仅新增设置字段，无破坏性迁移 |
| **Phase 1：Core `lark-bridge` 对话传输统一** | 抽取独立 TS 包 `@loopx/lark`；将 Core `lark-bridge` 私聊管家、项目对话与多 Goal 话题传输收敛到经 Core 类型化 API 通信的 TS 运行时，并在 `LOOPX_LARK_RUNTIME` 门控下替换 `private_conversations.py` 与 `goal_topic_runtime.py` 传输路径；将 Workbench 交互审批/问答/计划卡移植到 Core 管家与 Goal 会话 | Phase 0 退出证据全绿 + Core 类型化对话/动作 API 稳定 | P1 对等测试、重启恢复与授权测试 App 冒烟全绿 | 切回 `LOOPX_LARK_RUNTIME=python`，沿既有投递日志恢复 Python 监听 |
| **Phase 2：可选扩展能力增量迁移** | 在共享 `@loopx/lark` 传输与卡片安全核心上，将 `loopx-lark` 可选扩展能力（`lark-event-inbox`、`lark-reviewer-notification`、`lark-goal-channel`、`lark-kanban-projection`、`lark-explore-projection`、`lark-periodic-report-*`、`lark-miaoda-html-report`、文档评论）逐项迁至 TS provider | Phase 1 退出证据全绿 + TS 扩展宿主生命周期就绪 | P2 逐能力黄金对等测试与 `extension doctor` 全绿 | 按能力执行 `loopx extension rollback loopx-lark --execute` |
| **Phase 3：重复传输模块下线** | 全部调用方完成迁移后，删除重复的 Python 传输、扫码引导、事件消费、卡片渲染模块与旧版独立回退路径 | Phase 2 退出证据全绿 + `SP1`–`SP4` 与 `F5` 真实路径门禁全绿 + 维护者显式批准 | P3 完整真实路径套件在删除重复模块后全绿 | 发版前直接回退下线 PR |

## 12. 待决事项

1. **Phase 1 `@loopx/lark` 的包存放位置：**
   - **决策人：** LoopX 控制面与 Workbench 维护者。
   - **选项：**（A）独立工作区包 `packages/loopx-lark/`，同时被 `apps/workbench` 与 Core TS 运行时消费；（B）留在 `apps/workbench/packages/lark/` 由 monorepo 引用。
   - **推荐：** 选项 A（`packages/loopx-lark/`），与 `monorepo-distribution-split-v0.zh-CN.md` 对齐，避免 Core 反向依赖 Workbench Web/daemon 内部实现。
   - **截止里程碑：** Phase 1 启动前。
2. **Core 无 Workbench 独立运行时的进程托管模式：**
   - **决策人：** 单一本地守护进程与 Core 维护者。
   - **选项：**（A）Workbench 守护进程未运行时由 Core 直接拉起 `@loopx/lark` Node 运行时；（B）统一收归 `loopxd`（`single-owner-local-daemon-v0.zh-CN.md`）。
   - **推荐：** Phase 1 采用选项 A 保证无头 `loopx lark-bridge` 自包含运行，待 `loopxd` 落地后平滑过渡到选项 B。
   - **截止里程碑：** Phase 1 切换前。
3. **白名单话题群超出“仅主人”之后的多人授权模型：**
   - **决策人：** 协作与安全维护者。
   - **选项：**（A）Phase 0 保持 Workbench 话题群严格仅主人可用，待 Phase 1 与 Core 已审计的群受众模型合一；（B）在 Phase 0 单独新增群成员白名单。
   - **推荐：** 选项 A，避免在 Phase 1 收敛前衍生出第二套群鉴权模型。
   - **截止里程碑：** Phase 1 群聊收敛前。

---

## 附录 A：执行台账（非规范性）

当前尚无实现切片落地。后续带日期的记录按[台账约定](ledger/README.zh-CN.md)放入 `ledger/workbench-lark-ts-convergence-v0/`。

## 附录 B：决策日志

| 日期 | 决策 | 负责人 / 批准依据 | 备选方案 | 变更的规范章节 |
| --- | --- | --- | --- | --- |
| — | 尚无基线后规范修订记录 | — | — | — |

## 附录 C：证据登记表

| 证据 ID | 声明 | 基线 / 环境 | 产物或命令 | 结果 | 隐私 / 有效性边界 |
| --- | --- | --- | --- | --- | --- |
| E1 | Python `loopx-lark` `v1.7.0` README 列出 8 项能力（7 个 `[[provides]]` + 1 个报告来源 hook），Core Chat 承载私聊/话题传输并仅在 Python 侧维护 `sha256(app_id)` 文件锁 | `d64a0fff6c` 静态源码核验 | `loopx/extensions/lark/extension.toml`、`loopx/chat/lark_api.py`、`loopx/extensions/lark/goal_topic_runtime_service.py` | pass | 公开安全静态核验；不含真实运行日志 |
| E2 | Workbench W2（`FeishuChat`）硬编码 `FEISHU_PROFILE = 'loopx-workbench'`；W3（`PushService`）与 W4（`LarkChannel` / `LarkEvents`）省略 `--profile` | `d64a0fff6c` 静态源码核验 | `apps/workbench/packages/daemon/src/feishu-chat.ts`、`push.ts`、`channels/lark.ts`、`channels/lark-events.ts` | pass | 公开安全静态核验 |
| E3 | `LarkChannel.settings()` 默认 `events: ['im.message.receive_v1']` 且 `LarkEvents.launch()` 对 `im.*` 事件以 `--as bot` 消费 | `d64a0fff6c` 静态源码核验 | `apps/workbench/packages/daemon/src/channels/lark.ts`、`channels/lark-events.ts` | pass | 公开安全静态核验 |
| E4 | `feishu-chat-cards.ts`、`feishu-card.ts` 与 `loopx/extensions/lark/presentation/` 存在三套独立的 Card 2.0 / 脱敏实现 | `d64a0fff6c` 静态源码核验 | `feishu-chat-cards.ts`、`feishu-card.ts`、`loopx/extensions/lark/presentation/{message_card,card_templates,team_plan}.py` | pass | 公开安全静态核验 |
| E5 | `FeishuIntegrationsSettings.tsx` 顺序呈现 3 个未协同配置区块，缺少跨面 App/profile 冲突检测 | `d64a0fff6c` 静态源码核验 | `apps/workbench/packages/web/src/components/{FeishuIntegrationsSettings,LoopxLarkBridgeSettings,FeishuSettingsDialog,LarkSettings}.tsx` | pass | 公开安全静态核验 |
