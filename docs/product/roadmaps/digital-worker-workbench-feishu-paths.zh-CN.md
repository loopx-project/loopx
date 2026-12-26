# 数字员工工作台、前端底座融合与飞书协作全景路线图

本路线图将 LoopX 的**前端底座单栈收敛**（[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1，替代 [L0 会话与额度底座 RFC](../../architecture/rfcs/session-and-quota-fabric-v0.zh-CN.md) 中早期的双前端假设）与面向**共享上下文数字员工（Digital Worker）**的**五条完整端到端产品路径（`SP1`–`SP4` 及本机平滑迁入）**、**六种核心“人 × Agent”交互场景**统一对齐（对应 `D6` 战线 `6.5` 与 `6.6`）。

- **语言镜像：** [English](digital-worker-workbench-feishu-paths.md)
- **权威边界：** `loopx-core` 始终是 `Goal`、`Todo`、`claim`、`lease`、`quota`、`Turn` 与 `Gate` 状态的唯一写入方。Workbench（`apps/workbench` 常驻 TypeScript Daemon + 统一 React Web 前端）与飞书（Feishu/Lark）通道提供统一的交互、观测、预览与审批表面，绝不另建平行任务账本。
- **交付口径：** 下文各矩阵严格区分**已合入 `main` 的基线能力**、**已完成隔离 SQLite Core + 桌面/窄屏真实浏览器验证、待维护者合入的在审候选 PR**，以及**中长期规划切片**；未合入切片在合并前不宣称为 `main` 默认行为。

## 一、核心产品命题与六种“人 × Agent”交互场景

在本地多 CLI/App 编码工具与重度飞书团队协作并存的真实工程与研究场景中，目标形态并非零散的聊天机器人补丁，而是驻留在飞书与统一工作台里的**共享上下文数字员工**——同一身份既能毫秒级响应日常对话、支持跨角色入群对齐，又能将自然语言目标受控转化为由 `LoopX Turn` 驱动的长程任务或周期巡检，并通过异步可视化战报回收人类注意力。

```text
loopx-core 单写者权威下的同一 (Goal, Agent) 状态（File / SQLite）
├── 日常对话快车道 ：Workbench 线程 / 原会话（Original Conversation）/ 飞书私聊与平铺主群
├── 受管执行慢车道 ：原生 LoopX Turn（Todo 认领与租约、语义单元折叠、/stop 与 Steering）
├── 周期唤醒巡检面 ：continuous_monitor 定时节奏（无变化 quiet/no-spend）+ 管家断连自愈泵
└── 注意力回收战报 ：Controller 里程碑/周期汇总 -> 飞书精炼摘要卡 + Workbench 独立 Origin HTML 沙箱
```

围绕个人研发、团队协作与免盯屏治理，整体规划覆盖**六种核心“人 × Agent”交互场景**：

| 交互场景 | 参与主体与表面 | 核心交互机制与原语边界 | 当前落地状态与归属切片 |
| --- | --- | --- | --- |
| **场景 1：同身份“前台秒回闲聊 + 后台受管 Turn / 定时巡检”双轨合一** | `1 人 × 1 数字员工`（飞书私聊/群或 Workbench 原会话） | 同一 `(Goal, Agent)` 身份下分设交互快车道（日常问答、澄清与指令受理，快慢通道隔离不因慢轮次阻塞新提问）与受管慢车道（`native_turn` 独占租约执行 `advancement_task`、单 Todo 收口触发 `FoldToReceipt` 压缩，或按 `continuous_monitor` 周期唤醒且无变化零消耗静默） | **原会话只读选择已合入 `main`**（[#10045](https://github.com/loopx-project/loopx/pull/10045)）；同会话发言+受管 `Todo`（[#10086](https://github.com/loopx-project/loopx/pull/10086)）、快慢通道隔离（[#10136](https://github.com/loopx-project/loopx/pull/10136)）与监控唤醒读回（[#10131](https://github.com/loopx-project/loopx/pull/10131)）**在审** |
| **场景 2：运行中三态实时干预（`Stop` 急停 / `Steer` 纠偏 / `Queue` 排队）** | `人 → 运行中 Controller / Worker`（Workbench 或飞书） | 告别“指令发出后只能等旧轮次跑完”：`Stop`（`/stop` 或无遮挡 `停止 Goal`）立即中断当前执行并安全结算/释放租约；`Steer` 直接向运行中会话/轮次插入实时消息以补充约束与纠偏（[#9185](https://github.com/loopx-project/loopx/pull/9185)、[#9200](https://github.com/loopx-project/loopx/pull/9200)）；`Queue` 经会话队列留存并在当前轮次结算后自动投递至下一合法轮次（区别于需协调器通过 `messages` 显式读取的 `Inbox`） | **私聊 Steering 恢复已合入 `main`**（[#9185](https://github.com/loopx-project/loopx/pull/9185)、[#9200](https://github.com/loopx-project/loopx/pull/9200)）；Workbench 原生 C1 Controller 挂载与无遮挡 `停止 Goal`（[#10114](https://github.com/loopx-project/loopx/pull/10114)）**在审** |
| **场景 3：多角色（PM/研发）入群低噪协同与三级通道绑定** | `多人 ×（全局管家 + Goal 管家 + 专职 Worker）`（飞书普通群 / 话题群） | 支持单代码仓并列多业务 Goal 与专职 `agent-id`，覆盖 `全局管家↔群`、`Goal 管家↔群`、`专职 Worker↔群/Topic` 三级绑定。普通群默认**主群平铺 + 三点发声纪律**（仅发①接单确认、②阻塞/门禁审批卡、③里程碑/结案摘要，静默中间工具流）；原生话题群或主动回复串走 `source_thread`；双 `@`（`@管家 + @Worker`）仅由可执行活跃 Worker 唯一接单，管家静默记账并在 Worker 未就绪时兜底 | **群回传核验与 Router 恢复已合入 `main`**（[#9712](https://github.com/loopx-project/loopx/pull/9712)、[#9816](https://github.com/loopx-project/loopx/pull/9816)、[#9845](https://github.com/loopx-project/loopx/pull/9845)）；`loop` 主对话作用域派发已合入（[#10072](https://github.com/loopx-project/loopx/pull/10072)）；主群平铺三点静默与双 `@` 防重（[#10052](https://github.com/loopx-project/loopx/pull/10052)、[#10054](https://github.com/loopx-project/loopx/pull/10054)）**在审** |
| **场景 4：多群/多话题忙时并发唤醒（`0-Token Fork` 旁路响应 → 结案蒸馏 `Merge`）** | `多群/多话题并发调用同一数字员工` | 当同一数字员工在群 A 执行重型长程 Turn 时被群 B 或新话题 `@`，不打断群 A 正在持有的执行流与 `git worktree`，而是复用 Workbench 1-click 原生分叉底座（[#9566](https://github.com/loopx-project/loopx/pull/9566)）从最近已结算锚点 `0-Token Fork` 派生临时分支会话响应，结案后将有效结论蒸馏写回共享账本（代码修改保持独立 `worktree` 隔离） | **Workbench 手动 0-Token 原生分叉底座已合入 `main`**（[#9566](https://github.com/loopx-project/loopx/pull/9566)）；跨飞书群/话题忙时自动分叉与结案蒸馏归并属于**中期演进原语（规划中）** |
| **场景 5：免盯屏注意力回收（Controller 异步 HTML 战报 + 双端审阅闭环）** | `人 × Controller × 多 Worker`（飞书卡片 + Workbench 沙箱） | Worker 专注执行；Controller/管家在里程碑收口、定时窗口或闲时汇总已验证回执生成交互式 HTML 战报：飞书推送 30 秒速览摘要卡与深链，Workbench 通过 `preview.ts` 独立端口 Origin + CSP 隔离沙箱渲染完整图表与多臂实验对比，并严格区分“已打开浏览”与“验收通过/打回修订” | **Core `periodic-report` 已合入 `main`**；Workbench 独立 Origin 异步 HTML 战报审阅中心（[#10144](https://github.com/loopx-project/loopx/pull/10144)）与只读 `Explore` 多臂实验对比（[#10145](https://github.com/loopx-project/loopx/pull/10145)）**在审**；飞书卡片直跳深链与闲时自动触发**待续** |
| **场景 6：跨表面渐进式托管升级与域外验证隔离** | `开发者本地 CLI/普通线程 → Workbench loop/Goal → 域外 Verifier` | 日常从零门槛本地会话起步，按需原地升级（`promote_attach` 或 S4 双轨账本晋升）为受管 `Goal`，开启顶部“帮我督办”（`LoopSupervisionBar`）；针对私有业务数据或评测集，通过域外验证器（Out-of-Tree Domain Verifier）在本地隔离执行，仅向内核回传结构化通过/反例证据 | **S4 单向升级、自动挂接与 `loop` 督办已合入 `main`**（[#9892](https://github.com/loopx-project/loopx/pull/9892)、[#10072](https://github.com/loopx-project/loopx/pull/10072)）；域外验证树契约见 [#9570](https://github.com/loopx-project/loopx/pull/9570) / [#9664](https://github.com/loopx-project/loopx/pull/9664)，启动模板与只读发现（[#10153](https://github.com/loopx-project/loopx/pull/10153)）**在审** |

## 二、前端底座融合路线图（`apps/presentation/dashboard` → `apps/workbench`）

按 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) `P0-1` 与已合入的 [PR #9890](https://github.com/loopx-project/loopx/pull/9890)，LoopX 采取**“先切默认入口、再逐项融合能力、迁入 `deprecated/` 渐进删文件”**策略终结双前端栈分裂：`LoopX.app` 现直接切换默认工作区为 `apps/workbench`（且 `scripts/install-local.sh` 在 macOS 上自动安装/更新 `LoopX.app`，仅保留显式 `LOOPX_DESKTOP_SURFACE=legacy` 应急回退开关）；随后跨 **六个模块切片（`F1 → F6`）** 持续分析并吸收旧 `apps/presentation/dashboard`（约 `79.3K LOC`）的高价值治理与透视能力，在节点将其移入 `deprecated/` 并随能力迁入逐步删除旧文件，最终完成 `C2` 多余 Python HTTP 服务退役。

### 1. 六模块能力融合矩阵（`F1 → F6`）与推进状态

| 融合阶段与切片 | 吸收的旧 `dashboard` 核心资产 | 当前交付进展（`main` vs 在审候选 PR） | 剩余缺口与退出标准 |
| --- | --- | --- | --- |
| **`F1`（`P0` · V1 地基必融）：Todo 全生命周期治理、交付地图与 15 类审批卡** | `goal-tasks-view.tsx`、`goal-work-map.tsx`、`attention-actions.tsx`、`team-plan-preview.ts` 及原 `status_server` 4 组独占接口 | **核心底座已合入 `main`：** [#9890](https://github.com/loopx-project/loopx/pull/9890)（单栈契约）、[#9891](https://github.com/loopx-project/loopx/pull/9891)（`V1-A`：统一 `:8767` 代理、`--with-core`、完整 Todo 读写与 `DeliveryWorkMap`）、[#9892](https://github.com/loopx-project/loopx/pull/9892)（`V1-B`：15 类 `TypedActions` 行内审批卡 + S4 双轨账本单向升级）、[#10043](https://github.com/loopx-project/loopx/pull/10043)、[#9926](https://github.com/loopx-project/loopx/pull/9926)、[#9957](https://github.com/loopx-project/loopx/pull/9957)、[#10072](https://github.com/loopx-project/loopx/pull/10072)（Goal-backed `loop` 主对话派发/督办/待办）<br>**加固切片在审：** [#10141](https://github.com/loopx-project/loopx/pull/10141)（认领 actor 作用域与未知线程同步修复）、[#10133](https://github.com/loopx-project/loopx/pull/10133)（看板中文化、窄屏换行与 `GoalDetails` 保留）、[#9826](https://github.com/loopx-project/loopx/pull/9826)（ACP 审批收口）、[#9635](https://github.com/loopx-project/loopx/pull/9635)（三态徽标）、[#10153](https://github.com/loopx-project/loopx/pull/10153)（启动模板与发现） | 合入在审加固批次后，仅开启 `apps/workbench` 即可零回退完成日常 Goal 的创建、派工、认领、审批与修改闭环 |
| **`F2`（`P0` · 实时运行态与双轨会话）：宿主轮次观测、原会话双轨、监控唤醒与多源切换** | `goal-agent-work-page.tsx`、`turn-steps-view.tsx`、`monitor-readback.ts`、`worker-roster.tsx`、`status-source-switcher.tsx` | **部分已合入 `main`：** [#9955](https://github.com/loopx-project/loopx/pull/9955)（Goal 概览接入真实宿主轮次，消除“后台运行中却显示 `0 running`”失真，严格区分活跃/观测不完整/零）、[#10045](https://github.com/loopx-project/loopx/pull/10045)（原会话选择与只读历史回看）<br>**核心交互栈在审：** [#10039](https://github.com/loopx-project/loopx/pull/10039) & [#10086](https://github.com/loopx-project/loopx/pull/10086)（原会话直接发言 + 受管 `Todo` `native_turn`）、[#10114](https://github.com/loopx-project/loopx/pull/10114)（C1 Controller 挂载与无遮挡 `停止 Goal`）、[#10131](https://github.com/loopx-project/loopx/pull/10131)（`continuous_monitor` `cadence`/`next_due_at` 唤醒回读与管家实时轮次体征）、[#10056](https://github.com/loopx-project/loopx/pull/10056)（丢回执重发恢复） | 补齐本机与远端 SSH（`ssh_host_catalog_v0`）多数据源一键切换器及细粒度单 Turn 步骤流深钻视图 |
| **`F3`（`P1` · 异步战报与成果验收）：独立 Origin HTML 战报中心与周期汇报排程** | `answer-report-page.tsx`、`steward-report.tsx`、`delivery-review.tsx`、`goal-acceptance-contract.tsx`、`periodic-report-schedule-field.tsx` | **核心切片在审：** [#10144](https://github.com/loopx-project/loopx/pull/10144)（将 Core 被动报告审阅 API 接入 Workbench `preview.ts` 独立端口 Origin + 短时 HMAC Cookie + 严格 CSP 沙箱，内嵌桌面/390px 预览，严格区分只读打开与 `review_periodic_report` 验收通过/打回，绝不因浏览误改 Core 状态） | 补齐 UI 内周期汇报窗口排程配置控件，以及飞书精简摘要卡片一键直达 Workbench 对应报告预览的深链闭环 |
| **`F4`（`P1`，由原 `P2` 提级）：Explore 多臂实验对比、Benchmark 研究面板与成本归因** | `goal-explore-results.tsx`、`explore-measurements.tsx`、`benchmark-study-page.tsx`、`research-usage-comparison.tsx`、`research-turn-costs.tsx`、`research-case-study.tsx` | **首枚核心切片在审：** [#10145](https://github.com/loopx-project/loopx/pull/10145)（在 Workbench `GoalDetails` 交付只读 `研究对比` 页签，直连 `/api/chat/explore-results?view=history`，严格按 `(metric, unit, higher_is_better, comparison_scope, input_revision, evaluation_ref)` 六元组分组展示多臂对照，保留并列领先、`0` 与 `未测量` 区分、被替代版本链与受阻臂，零合成评分） | 继续迁入跨 Goal 的 `BenchmarkStudy` 完整榜单、Token/控制面税分项成本对照视图（`research-usage-comparison`）及十余小时长程研究全历史主图 |
| **`F5`（`P1` · 治理配置与通道收口）：Goal 级策略开关与飞书三通道统一设置** | `goal-capability-settings.tsx`、`automation-cadence-settings.tsx`、`goal-storage-settings.tsx`、`lark-settings-page.tsx` | **桥接入口已贯通：** 仓库外可用的 `loopx lark-bridge` CLI 已合入 `main`（[#9899](https://github.com/loopx-project/loopx/pull/9899)）；Workbench `Settings → Lark Bridge` 管理页与管家桥接状态条在审（[#10131](https://github.com/loopx-project/loopx/pull/10131)） | 迁入 Goal 级能力策略（如 `wait_for_ci`）、自动步频与存储边界设置面板，并将 Workbench `feishu-chat.ts`、`lark-bridge` 与 `goal-channel` 收口为单一配置体验 |
| **`F6`（`P2` · 溯源恢复与渐进退役 `C2` + `C4` 收尾）：版本溯源、备份对比与旧 `dashboard` 渐进删减** | `decision-research-surface.tsx`、`configuration-backup-comparison.tsx`、`state-recovery-settings.tsx` | **桌面默认切主已前置推进（`LoopX.app` 默认切向 `apps/workbench` + `install-local.sh` 自动装 App）；旧 `dashboard` 渐进 `deprecated/` 迁移与删减按能力推进** | `LoopX.app` 切主至 `apps/workbench` 后：① 在切换节点将旧 `apps/presentation/dashboard` 移入 `deprecated/` 目录，随 `F5`/`F6` 溯源与备份恢复对比能力逐项分析融合逐步删文件直至彻底清零；② 合并退役多余 Python `ThreadingHTTPServer`（`C2`）；③ 收尾清理桌面壳遗留 `/chat/` 回退路径（`C4`） |

### 2. 明确不迁移、直接随旧栈退役的三类历史包袱

1. **旧 `dashboard` 自建聊天输入框、排队条与模型切换器：** 已被 Workbench 原生多宿主流式对话、附件与内联审批卡片全面替代。
2. **历史重定向空壳与单次演示页：** 包括 `/frontstage`、`/deprecated/frontstage/ops` 等兼容跳转壳及无真实消费者的静态演示面板。
3. **无常驻守护进程时代的 HTTP 轮询胶水层：** 由 Workbench 常驻 TypeScript Daemon 的 WebSocket / SSE 增量事件流与版本化快照读取统一替代。

## 三、五条完整端到端产品路径与验证矩阵（`SP1`–`SP4` + 本机平滑迁入）

### 路径一（`SP1`）：飞书快速接入与双端桥接运维闭环（`6.6`）

| 能力切片 | 当前交付状态 | 归属模块与契约 | 确定性单测与实机验证标准 |
| --- | --- | --- | --- |
| 仓库目录外可发现的飞书桥接 CLI（预览、连接、状态与断开） | **已合入 `main`**（[#9899](https://github.com/loopx-project/loopx/pull/9899)） | `loopx lark-bridge list\|connect\|status\|disconnect`（[集成指南](../../integrations/feishu-native-bridge.md)） | `tests/test_lark_bridge_cli.py`：只读预览零副作用、仅允许本机回环地址、兼容双全局注册表发现、原路由回复回读、重复事件幂等、提交后响应异常保留核对态（禁止盲目重试）及绑定 `revision` 撤销 |
| 飞书传输层与 Windows 对等邮箱合并门禁 | **已合入 `main`**（[#9997](https://github.com/loopx-project/loopx/pull/9997)） | `loopx/extensions/lark` 与跨平台邮箱检查 | 恢复合并前飞书传输门禁与 Windows 邮箱回归验证 |
| Workbench `Settings → Lark Bridge` 管理页与管家概览桥接状态条 | **在审候选 PR**（[#10131](https://github.com/loopx-project/loopx/pull/10131)） | `apps/workbench/packages/web/src/loopx/lark-bridge.ts`、`LoopxLarkBridgeSettings.tsx`、`StewardOverview.tsx` | 直连 Core 回环接口 `/api/loopx/api/chat/lark/*`；严格区分已确认 `listening` 与未确认状态（`starting`/`retrying`/`stopped`/`unknown`），支持显式 `workspace_read`/`workspace_write` 授权、主管家绑定选择，并通过 `1440×900` 桌面与 `390×844` 窄屏真实浏览器验证 |

### 路径二（`SP3`）：单仓多目标、飞书群聊低噪音协作与断线重放恢复（`6.6`）

| 能力切片 | 当前交付状态 | 归属模块与契约 | 确定性单测与实机验证标准 |
| --- | --- | --- | --- |
| Goal-backed `loop` 主对话、作用域派发与顶部“帮我督办” | **已合入 `main`**（[#10072](https://github.com/loopx-project/loopx/pull/10072)；模板与只读发现在审 [#10153](https://github.com/loopx-project/loopx/pull/10153)） | `apps/workbench/docs/main-conversations-design.md`、`StewardDispatchService`、`MainConversationDock.tsx` | 支持同仓库多 `loop` 目标并行隔离（按 `thread.id:goalId` 严格隔离派工、审批与待办），服务端 `LoopxBinding` 强制校验目录与权限上限，连点幂等防重 |
| 群聊显式回传落位核验与按消息源恢复 Router 信号 | **已合入 `main`**（[#9712](https://github.com/loopx-project/loopx/pull/9712)、[#9816](https://github.com/loopx-project/loopx/pull/9816)、[#9845](https://github.com/loopx-project/loopx/pull/9845)） | `loopx/extensions/lark` 与 `.loopx-workbench/router-receipts/` | 通过 `lark-cli` 读回校验群回传位置与原始发布者一致；跨工作台重启保留单消息尝试标记，异常中断展示于“飞书消息待核对”且不造重复待办 |
| 普通群默认主群平铺、三点发声静默与双 `@`（`@管家 + @Worker`）防重 | **在审候选 PR**（[#10052](https://github.com/loopx-project/loopx/pull/10052)、[#10054](https://github.com/loopx-project/loopx/pull/10054)） | `conversation_trigger.ts`（`co_addressed_worker` -> `worker_co_addressed`）、`LarkPrivateConversations`、`PrivateProgressMixin` | 7 组 Lark pytest（`925 passed`）及组合重投回归：普通群（`chat_type=="group"`）默认平铺回复主群（`source_context`），仅在原生话题群（`chat_mode=="topic"`）、存在 `thread_id` 或命中 `topic_root_message_id` 时跟串；平铺主群静默中间流式工具进度；双 `@` 时仅在同群 Worker 具备可执行活跃路由时由 Worker 唯一回复、管家静默记账，未绑定时由管家兜底 |
| 飞书订阅 Worker 重放对账、快慢通道隔离与卡片唯一投递证明 | **在审候选 PR**（[#9727](https://github.com/loopx-project/loopx/pull/9727)、[#9768](https://github.com/loopx-project/loopx/pull/9768)、[#10136](https://github.com/loopx-project/loopx/pull/10136)） | Workbench 飞书订阅重放协调器、`steward` 快慢话题通道隔离与卡片恢复门禁 | 修复中断/归档订阅 Worker 回执重放投影且不重复起轮；隔离快慢话题通道并提供软超时转交；卡片恢复强制要求唯一投递证据 |

### 路径三（`SP1` / `SP2`）：同一身份“日常闲聊 + 受管 LoopX Turn + 定时巡检 + `/stop`”闭环（`6.5`、`4.4`）

| 能力切片 | 当前交付状态 | 归属模块与契约 | 确定性单测与实机验证标准 |
| --- | --- | --- | --- |
| 原会话（Original Conversations）选择回看、宿主轮次观测与会话归档轮转 | **UI 与运行态已合入 `main`**（[#9955](https://github.com/loopx-project/loopx/pull/9955)、[#10045](https://github.com/loopx-project/loopx/pull/10045)）；**端到端核验与归档轮转在审**（[#10039](https://github.com/loopx-project/loopx/pull/10039)、[#10139](https://github.com/loopx-project/loopx/pull/10139)） | `OriginalConversations.tsx`、`original-conversations.ts`、`loopx_chat_session_list_v1` | `main` 基线支持按 `(Goal, Agent, sessionId)` 选择原会话只读回看历史并展示真实宿主轮次；[#10039](https://github.com/loopx-project/loopx/pull/10039) 补齐打包态 Daemon + 隔离 SQLite 重启不重跑核验；[#10139](https://github.com/loopx-project/loopx/pull/10139) 补齐大历史会话 fail-closed 归档轮转 |
| 同一原会话内直接对话与受管 `Todo` 执行闭环 | **在审候选 PR**（[#10086](https://github.com/loopx-project/loopx/pull/10086)、[#10141](https://github.com/loopx-project/loopx/pull/10141)） | `Goal details → Original conversations`（`original-conversations.ts`、`/native-turn`） | 在选定原会话直接发送普通对话，或展开 **受管待办（Managed task）** 提交该 Agent 已认领的 `todo_id`（`POST .../native-turn`）；覆盖 `409 managed_turn_unavailable` 拒绝后重选恢复、标签页刷新请求续接、拒绝兄弟 Agent 回执伪造及认领作用域校验（`1440×900`/`390×844`） |
| 原生 C1 Controller 轮次接入与无遮挡 `停止 Goal`（`/stop`） | **在审候选 PR**（[#10114](https://github.com/loopx-project/loopx/pull/10114)） | Workbench C1 Controller 视图与 `suppressOrdinaryActionSheet(controller)` | 直连原 C1 Controller Turn，修复历史含 `hub-plan` 时 `<ActionSheet>` 遮挡 `停止 Goal` 按钮与追问输入框的缺陷，验证停止状态跨刷新持久化及 Core 离线时普通 Codex 会话独立可用（`722` Web + `431` Python 单测 + 浏览器复验） |
| `continuous_monitor` 周期唤醒回读与管家监控断连自愈 | **在审候选 PR**（[#10131](https://github.com/loopx-project/loopx/pull/10131)、[#10134](https://github.com/loopx-project/loopx/pull/10134)） | `todo_detail.py`、`GoalTasks.tsx`、`GoalTodoInspector.tsx`、`steward_managed_mode.ts`、`coordination.py` | 在任务列表与详情面板展示 `cadence`、`next_due_at`、`last_checked_at` 与实时轮次状态；补齐只读 `managed_turn.admit` 超时零副作用恢复、`steward-agent-*` 全局注册表断连自愈、单任务退避磁盘见证失效、同轮恢复后 `context_handoff` 作用域修复及 500 笔求改 PR 分页覆盖 |
| 侧栏三态协作徽标、ACP 审批收口、看板基线修复与终端预构建 | **在审候选 PR**（[#9635](https://github.com/loopx-project/loopx/pull/9635)、[#9826](https://github.com/loopx-project/loopx/pull/9826)、[#10133](https://github.com/loopx-project/loopx/pull/10133)、[#10105](https://github.com/loopx-project/loopx/pull/10105)、[#10107](https://github.com/loopx-project/loopx/pull/10107)、[#10111](https://github.com/loopx-project/loopx/pull/10111)） | Workbench 侧栏、ACP 适配器、`#/board`、`#/steward`、macOS PTY 与 SSE 历史流 | 分支三态头像徽标与 `MM-DD` 定时前缀（`#9635`）、随请求生命周期结算 ACP 审批（`#9826`）、看板目标状态中文化与 `查看全部` 保留目标详情（`#10133`）、macOS `arm64` 交互终端 `spawn-helper` 权限修复（`#10107`）、完整 SSE 历史事件重放（`#10105`）与待办测试时钟冻结（`#10111`） |

### 路径四（`SP4`）：Controller 异步 HTML 可视化战报与多臂评测对比闭环（`6.5`、`S5/S11`）

| 能力切片 | 当前交付状态 | 归属模块与契约 | 确定性单测与实机验证标准 |
| --- | --- | --- | --- |
| 带固定时间窗与证据溯源的周期报告生成与被动审阅接口 | **已合入 `main`** | `loopx/presentation/`、`GET /api/chat/report-reviews` 与 `review_periodic_report`（[周期报告说明](../periodic-reports.md)） | 严格校验 `[window_start, window_end)` 窗口与证据引用，禁止在聊天流直接内嵌可执行 HTML |
| Workbench 独立 Origin 异步 HTML 战报审阅中心（`F3`） | **在审候选 PR**（[#10144](https://github.com/loopx-project/loopx/pull/10144)） | `apps/workbench/packages/daemon/src/preview.ts`、`GET /api/loopx/report-preview-link` 与战报审阅面板 | 通过独立预览端口 Origin、路径限域 `HttpOnly; SameSite=Lax` 短时 HMAC Cookie 与严格 `REPORT_PREVIEW_CSP` 隔离渲染 HTML 战报；预览读取保持零 Core 写副作用，显式区分“已查看”与“验收通过/打回”（`1440×900` 与 `390×844` 实测通过） |
| Workbench 只读 `Explore` 多臂实验对比面板（`F4`） | **在审候选 PR**（[#10145](https://github.com/loopx-project/loopx/pull/10145)） | `apps/workbench/packages/web/src/loopx/explore.ts`、`GoalDetails` `研究对比`（`#/steward?goal=...&section=research`） | 严格按 `(metric, unit, higher_is_better, comparison_scope, input_revision, evaluation_ref)` 六元组聚合多臂指标，保留并列领先、`0` 与 `未测量` 区分、被替代修订链及受阻节点，未展开页签时零额外请求 |

### 路径五（`SP2`）：本机普通会话与 Attached LoopX 目标零拷贝迁入（`6.5`、`5.1`）

Workbench（`apps/workbench`）采用**非侵入式叠加宿主**设计：本机各 Agent 原生目录（`~/.codex`、`~/.claude`、`~/.gemini`）、Git 工作区与 `.loopx` 状态目录均原地保留、零迁移锁死。

| 迁入前的本机存量形态 | 迁入 / 挂载机制 | 权威与安全不变量 | 当前支持范围与已知边界 |
| --- | --- | --- | --- |
| **本机已在运行的 LoopX Core（`127.0.0.1:8767`）** | 执行 `loopx workbench start`；`workbench.ts` 探测 `/healthz` 可达即以 `managed: false` 复用现有 Core，零中断线上服务；仅当 `:8767` 未运行时才可由 `--with-core` 托管拉起 | 完整保留线上飞书监听、定时监控与进行中轮次；执行 `loopx workbench stop` 绝不误杀外部独立运行的 Core | `status` 中的 `Core: reachable` 仅证明 HTTP 连通，不等同具体 Goal 的执行资格已验收 |
| **本机普通 CLI / App 会话（Codex、Claude Code、TRAE CLI、pi、Antigravity）** | `LocalSessions`（`packages/daemon/src/local-sessions.ts`）在启动后及每 5 分钟（`FRESH_MS`）扫描本机既有会话库（自动过滤 `/usage` 探针与根目录/家目录级过宽路径）。在导入面板点击任一会话即可按原 `sessionId` 接续；若目录尚不在 `LOOPX_WORKBENCH_WORKDIRS` 内，点击导入会自动追加至生效数据目录下的 `workdirs.json`（即 `<LOOPX_WORKBENCH_DATA_DIR>/workdirs.json`，未显式配置 `LOOPX_WORKBENCH_DATA_DIR` 时默认为 `<state-dir>/data/workdirs.json`；`--with-core` 托管 Core 会自动注入指向该生效路径的 `--scan-roots-file` 动态读取，而复用外部独立运行的 Core 时，须该外部 Core 启动时已配置指向同一生效 `workdirs.json` 的 `--scan-roots-file` 或静态 `--scan-path` 已覆盖该目录，Core 侧才会同步感知） | 原生会话文件零搬迁；设置 `LOOPX_WORKBENCH_LOCAL_SCAN=off` 可随时关闭本机后台扫描 | 外部历史列表导入与分叉支持 Claude Code、Codex、TRAE CLI、pi 与 Antigravity（同时覆盖 `~/.gemini/antigravity-cli` 与桌面端 `~/.gemini/antigravity`，支持整会话 SQLite `VACUUM INTO` 分叉与快照接续）；DeepSeek Harness（`dsh`）与 zcode 支持在工作台内发起与恢复会话（16 个 OAR 运行时对齐在审 [#10097](https://github.com/loopx-project/loopx/pull/10097)），暂不提供外部历史列表导入 |
| **本机已挂接（Attached）或 `/loopx` 引导的 Goal 会话（`bind-agent-thread` / `attached-session-bind`）** | `SessionEnricher`（`session-enrich.ts`）同时联合两路线索识别：Core `GET /api/attached-sessions` 绑定表（`basis: 'core'`）与本地 rollout 首尾 `/loopx` 激活标记（`basis: 'content'`）。对位于 `LOOPX_WORKBENCH_WORKDIRS` 内且**空闲满 60 秒（`idleMs = 60_000`）**的活跃 Goal 会话，`LoopxService.syncSessions` 自动导入并在 `loopx-threads.json` 绑定至该 Goal 注册根目录 | 绝不抢占宿主正在写入的活跃轮次（未满 60 秒静默跳过）；自动关闭 `autoHandover` 防止跨 Agent 越界；若该 Goal 此前无工作区写入会话，默认以 `read_only` 权限上限安全挂接 | 位于 `LOOPX_WORKBENCH_WORKDIRS` 之外的会话仅在导入列表展示、等待用户显式点击导入，后台同步绝不静默扩大允许目录 |
| **工作台内已有普通线程或存量活跃 Goal 的交互接管** | 可通过 `attachExistingThreadToGoal` 将已有普通线程原地挂接至活跃 Goal（`source: 'promote_attach'`，完整保留原 `threadId`、对话记录与 Git worktree），或经 `POST /api/loopx/launch/join` 新开绑定会话（`source: 'join'`），或在 `Goal 详情 → 原会话` 中选择并查看 `managed_runtime` 原会话历史 | 严格校验 Goal 处于 `active`、线程目录与注册表 `registeredGoalRoot` 精确一致、适配器能力 fail-closed 及权限上限不越级（`I1`–`I4`） | 当前 `main` 基线中 `原会话` 仅支持选择与只读历史回看，在同一原会话内直接发送消息与发起受管 `native_turn` 待办依赖在审 [#10086](https://github.com/loopx-project/loopx/pull/10086)；严禁在 `attached_host` 与 `managed_runtime` 之间发生隐式模式切换（遵循 `session-and-quota-fabric-v0` `I4` 围栏） |

## 四、分阶段收敛退出条件（面向 `v2.5.0` `D6` 与 `P0-1` 门禁）

1. **就绪批次合入与主干联调复验：** 将已完成精确头评审与真实浏览器实测的 Workbench 前端底座（`F1`–`F5`）及飞书数字员工 PR 批次合入 `main`，在合并后的主干 `HEAD` 上复跑 Web 单测、飞书集成测试及打包态 Daemon + SQLite Core 端到端冒烟。
2. **单一入口日常与研发闭环（`6.5` + `F1`–`F4`）：** 在干净安装或连接现有 `:8767` Core 的条件下，仅通过 `apps/workbench` 完成本机普通会话导入、Attached Goal 自动识别、原会话日常对话与受管 `Todo` 轮次切换、`continuous_monitor` 唤醒查看、`/stop` 停止、独立 Origin HTML 战报审阅及 `Explore` 多臂对比，无需回退旧 `apps/presentation/dashboard`。
3. **飞书数字员工闭环与旧栈退役门禁（`6.6` + `F5`–`F6`）：** 在测试飞书应用上完成 `loopx lark-bridge connect` 与 `Settings → Lark Bridge` 双端读回、普通群平铺三点静默发声、双 `@` 防重及订阅 Worker 重放恢复验收，并在补齐 `F5`/`F6` 剩余治理配置与溯源恢复面板后，按 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) `P2`（`C2` + `C4`）下线 `apps/presentation/dashboard`、收敛多余 Python HTTP 服务并瘦身 Tauri 桌面壳。
