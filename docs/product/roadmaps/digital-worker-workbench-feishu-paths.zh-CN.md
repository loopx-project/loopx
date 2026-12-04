# 数字员工工作台、飞书协作与本地会话迁移产品路径路线图

本路线图将 LoopX 的**单栈工作台收敛**（[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1，替代 [L0 会话与额度底座 RFC](../../architecture/rfcs/session-and-quota-fabric-v0.zh-CN.md) 中早期的双前端假设）与面向**共享上下文数字员工（Digital Worker）**的四条核心产品及飞书（Feishu/Lark）体验路径（`D6` 战线 `6.5` 与 `6.6`）统一对齐。

- **语言镜像：** [English](digital-worker-workbench-feishu-paths.md)
- **权威边界：** `loopx-core` 始终是 `Goal`、`Todo`、`claim`、`lease`、`quota`、`Turn` 与 `Gate` 状态的唯一写入方。Workbench（`apps/workbench`）与飞书通道提供统一的交互、观测与审批表面，绝不另建平行任务账本。
- **交付口径：** 下表严格区分**已合入 `main` 的基线能力**与**已完成隔离 SQLite Core + 桌面/窄屏真实浏览器验证、待维护者合入的在审候选 PR**；未合入切片在合并前不宣称为 `main` 默认行为。

## 核心产品命题：共享上下文的数字员工

在本地多 CLI/App 编码工具与重度飞书协作并存的真实工程场景中，核心用户体验收敛为四条彼此咬合的路径：

1. **飞书 Agent 快速接入与单消费者保护：** 支持在数分钟内通过 CLI 或 Workbench 设置页将授权工作区或管家连接至飞书应用，强制先预览后执行、按 `revision` 读回校验，并防止同一飞书 App 出现双消费者冲突。
2. **飞书群聊与私聊的低噪音协作纪律：** 普通飞书群默认采用主群平铺回复（`source_context`）与“三点发声、中间静默”纪律（仅接单确认、门禁/故障求助、阶段里程碑/结案发声，静默中间工具流），仅在原生话题群或用户显式串聊时进入话题串（`source_thread`）；同时支持双 `@`（`@管家 + @Worker`）防重执行与断线重放恢复。
3. **同一身份下的“日常对话 + 受管 LoopX Turn + 定时巡检 + `/stop`”闭环：** 让同一个 `(Goal, Agent)` 数字员工既能在原会话直接响应日常闲聊与补充指令，又能在同一条原会话上拉起受管 `Todo` 长程轮次（`native_turn`）、按 `continuous_monitor` 周期自动唤醒巡检并直观展示 `next_due_at`，且随时响应无遮挡的 `停止 Goal`（`/stop`）。
4. **本地普通会话与 Attached LoopX 目标零拷贝平滑迁入：** 不移动原生 CLI 目录（`~/.codex`、`~/.claude`、`~/.gemini`）、不改写 `.loopx` 权威状态库、不中断本机正在运行的 `:8767` Core 服务，直接把既有本地会话与已挂接（attached）或受管（managed）的 LoopX 目标纳入 Workbench 统一协作。

```text
loopx-core 单写者权威下的同一 (Goal, Agent) 状态（File / SQLite）
├── 日常对话面   ：Workbench 线程 / 原会话（Original Conversation）/ 飞书私聊与主群
├── 受管执行面   ：原生 LoopX Turn（Todo 认领与租约、回执谱系校验、/stop 受控停止）
└── 周期唤醒面   ：continuous_monitor 定时节奏 + 管家唤醒与断连自愈泵
```

## 四条端到端产品路径与验证矩阵

### 路径一：飞书快速接入与桥接运维闭环（`6.6`）

| 能力切片 | 当前交付状态 | 归属模块与契约 | 确定性单测与实机验证标准 |
| --- | --- | --- | --- |
| 仓库目录外可发现的飞书桥接 CLI（预览、连接、状态与断开） | **已合入 `main`**（[#9899](https://github.com/loopx-project/loopx/pull/9899)） | `loopx lark-bridge list\|connect\|status\|disconnect`（[集成指南](../../integrations/feishu-native-bridge.md)） | `tests/test_lark_bridge_cli.py`：只读预览零副作用、仅允许本机回环地址、兼容双全局注册表发现、原路由回复回读、重复事件幂等、提交后响应异常保留核对态（禁止盲目重试）及绑定 `revision` 撤销 |
| 飞书传输层与 Windows 对等邮箱合并门禁 | **已合入 `main`**（[#9997](https://github.com/loopx-project/loopx/pull/9997)） | `loopx/extensions/lark` 与跨平台邮箱检查 | 恢复合并前飞书传输门禁与 Windows 邮箱回归验证 |
| Workbench `Settings → Lark Bridge` 管理页与管家概览桥接状态条 | **在审候选 PR**（[#10131](https://github.com/loopx-project/loopx/pull/10131)） | `apps/workbench/packages/web/src/loopx/lark-bridge.ts`、`LoopxLarkBridgeSettings.tsx`、`StewardOverview.tsx` | 直连 Core 回环接口 `/api/loopx/api/chat/lark/*`；严格区分已确认 `listening` 与未确认状态（`starting`/`retrying`/`stopped`/`unknown`），支持显式 `workspace_read`/`workspace_write` 授权、主管家绑定选择，并通过 `1440×900` 桌面与 `390×844` 窄屏真实浏览器验证 |

### 路径二：飞书群聊低噪音协作与断线重放恢复（`6.6`）

| 能力切片 | 当前交付状态 | 归属模块与契约 | 确定性单测与实机验证标准 |
| --- | --- | --- | --- |
| 群聊显式回传落位核验与原发布者身份绑定 | **已合入 `main`**（[#9816](https://github.com/loopx-project/loopx/pull/9816)、[#9845](https://github.com/loopx-project/loopx/pull/9845)） | `loopx/extensions/lark` 结果回传读回 | 通过 `lark-cli` 读回校验显式返回位置，并核对群回传与原始发布者一致 |
| 按消息源恢复飞书 Router 投递回执与待办提案 | **已合入 `main`**（[#9712](https://github.com/loopx-project/loopx/pull/9712)） | `apps/workbench` `.loochat/router-receipts/` 与 `/api/personal/signals?outcome=unconfirmed` | 跨工作台重启保留单消息尝试标记，异常中断信号展示于“飞书消息待核对”且重试不造重复待办 |
| 普通群默认主群平铺、三点发声静默与双 `@`（`@管家 + @Worker`）防重 | **在审候选 PR**（[#10052](https://github.com/loopx-project/loopx/pull/10052)） | `conversation_trigger.ts`（`co_addressed_worker` -> `worker_co_addressed`）、`LarkPrivateConversations`、`PrivateProgressMixin` | 7 组 Lark pytest（`925 passed`）：普通群（`chat_type=="group"`）默认平铺回复主群（`source_context`），仅在原生话题群（`chat_mode=="topic"`）、存在 `thread_id` 或命中 `topic_root_message_id` 时跟串；平铺主群静默中间流式工具进度（保留私聊与话题串流式进度）；双 `@` 时仅在同群 Worker 具备可执行活跃路由时将管家降为只读记账 |
| 飞书订阅 Worker 重放对账与 Goal Channel 卡片唯一投递证明 | **在审候选 PR**（[#9727](https://github.com/loopx-project/loopx/pull/9727)、[#9768](https://github.com/loopx-project/loopx/pull/9768)） | Workbench 飞书订阅重放协调器与卡片恢复门禁 | 修复中断/归档订阅 Worker 回执重放投影且不重复起轮（`720` 项 Web 单测 + `1440×900`/`390×844` 零重叠懒加载实测）；卡片恢复强制要求唯一投递证据 |

### 路径三：同一身份“日常闲聊 + 受管 LoopX Turn + 定时巡检 + `/stop`”闭环（`6.5`、`4.4`）

| 能力切片 | 当前交付状态 | 归属模块与契约 | 确定性单测与实机验证标准 |
| --- | --- | --- | --- |
| 原会话（Original Conversations）目录与历史回看（`main` 基线）及打包态 Daemon 端到端核验 | **UI 已合入 `main`**（`OriginalConversations.tsx`）；**端到端核验在审**（[#10039](https://github.com/loopx-project/loopx/pull/10039)） | `OriginalConversations.tsx`、`original-conversations.ts` + Workbench Daemon 与 Core `loopx_chat_session_list_v1`（`/api/chat/sessions`） | `main` 基线支持按 `(Goal, Agent, sessionId)` 选择原会话并只读回看校验后的历史记录（`3` 次只读 `GET` 与返回控件）；[#10039](https://github.com/loopx-project/loopx/pull/10039) 补齐打包态 Workbench + 真实 Core HTTP + 隔离 SQLite 跨 Daemon 重启不重跑宿主的端到端核验 |
| 同一原会话内直接对话与受管 `Todo` 执行闭环 | **在审候选 PR**（[#10086](https://github.com/loopx-project/loopx/pull/10086)） | `Goal details → Original conversations`（`original-conversations.ts`、`/native-turn`） | 在选定原会话直接发送普通对话，或展开 **受管待办（Managed task）** 提交该 Agent 已认领的 `todo_id`（`POST .../native-turn`）；覆盖 `409 managed_turn_unavailable` 拒绝后重选恢复、标签页刷新请求续接、拒绝兄弟 Agent 回执伪造及独立验收通过（`1440×900`/`390×844`） |
| 原生 C1 Controller 轮次接入与无遮挡 `停止 Goal`（`/stop`） | **在审候选 PR**（[#10114](https://github.com/loopx-project/loopx/pull/10114)） | Workbench C1 Controller 视图与 `suppressOrdinaryActionSheet(controller)` | 直连原 C1 Controller Turn，修复历史含 `hub-plan` 时 `<ActionSheet>` 遮挡 `停止 Goal` 按钮与追问输入框的缺陷，验证停止状态跨刷新持久化及 Core 离线时普通 Codex 会话独立可用（`722` Web + `431` Python 单测 + 浏览器复验） |
| `continuous_monitor` 周期唤醒回读与管家监控断连自愈 | **在审候选 PR**（[#10131](https://github.com/loopx-project/loopx/pull/10131)、[#10134](https://github.com/loopx-project/loopx/pull/10134)） | `todo_detail.py`、`GoalTasks.tsx`、`GoalTodoInspector.tsx`、`steward_managed_mode.ts`、`coordination.py` | 在任务列表与详情面板展示 `cadence`、`next_due_at`、`last_checked_at` 与实时轮次状态；补齐只读 `managed_turn.admit` 超时零副作用恢复、`steward-agent-*` 全局注册表断连自愈、单任务退避磁盘见证失效、同轮恢复后 `context_handoff` 作用域修复及 500 笔求改 PR 分页覆盖 |
| 侧栏三态协作徽标、ACP 审批收口、看板基线修复与终端预构建 | **在审候选 PR**（[#9635](https://github.com/loopx-project/loopx/pull/9635)、[#9826](https://github.com/loopx-project/loopx/pull/9826)、[#10133](https://github.com/loopx-project/loopx/pull/10133)、[#10105](https://github.com/loopx-project/loopx/pull/10105)、[#10107](https://github.com/loopx-project/loopx/pull/10107)、[#10111](https://github.com/loopx-project/loopx/pull/10111)） | Workbench 侧栏、ACP 适配器、`#/board`、`#/steward`、macOS PTY 与 SSE 历史流 | 分支三态头像徽标与 `MM-DD` 定时前缀（`#9635`）、随请求生命周期结算 ACP 审批（`#9826`）、看板目标状态中文化与 `查看全部` 保留目标详情（`#10133`）、macOS `arm64` 交互终端 `spawn-helper` 权限修复（`#10107`）、完整 SSE 历史事件重放（`#10105`）与待办测试时钟冻结（`#10111`） |

### 路径四：本机普通会话与 Attached LoopX 目标零拷贝迁入（`6.5`、`5.1`）

Workbench（`apps/workbench`）采用**非侵入式叠加宿主**设计：本机各 Agent 原生目录（`~/.codex`、`~/.claude`、`~/.gemini`）、Git 工作区与 `.loopx` 状态目录均原地保留、零迁移锁死。

| 迁入前的本机存量形态 | 迁入 / 挂载机制 | 权威与安全不变量 | 当前支持范围与已知边界 |
| --- | --- | --- | --- |
| **本机已在运行的 LoopX Core（`127.0.0.1:8767`）** | 配置 `LOOCHAT_LOOPX_CORE_URL=http://127.0.0.1:8767`（及可选 `LOOCHAT_LOOPX_STATUS_URL`、`LOOCHAT_LOOPX_REGISTRY`）后执行 `loopx workbench start`；`workbench.ts` 探测 `/healthz` 可达即以 `managed: false` 复用现有 Core，零中断线上服务；仅当 `:8767` 未运行时才可由 `--with-core` 托管拉起 | 完整保留线上飞书监听、定时监控与进行中轮次；执行 `loopx workbench stop` 绝不误杀外部独立运行的 Core | `status` 中的 `Core: reachable` 仅证明 HTTP 连通，不等同具体 Goal 的执行资格已验收 |
| **本机普通 CLI / App 会话（Codex、Claude Code、TRAE CLI、pi）** | `LocalSessions`（`packages/daemon/src/local-sessions.ts`）在启动后及每 5 分钟（`FRESH_MS`）扫描本机既有会话库（自动过滤 `/usage` 探针与根目录/家目录级过宽路径）。在导入面板点击任一会话即可按原 `sessionId` 接续；若目录尚不在 `LOOCHAT_WORKDIRS` 内，点击导入会自动追加至 `workdirs.json`（Core 通过 `--scan-roots-file` 动态感知，无需重启） | 原生会话文件零搬迁；设置 `LOOCHAT_LOCAL_SCAN=off` 可随时关闭本机后台扫描 | 外部历史列表导入与分叉当前支持 Claude Code、Codex、TRAE CLI 与 pi；Antigravity（`agy acp`）、DeepSeek Harness（`dsh`）与 zcode 支持在工作台内发起与恢复会话，暂不提供外部历史列表导入 |
| **本机已挂接（Attached）或 `/loopx` 引导的 Goal 会话（`bind-agent-thread` / `attached-session-bind`）** | `SessionEnricher`（`session-enrich.ts`）同时联合两路线索识别：Core `GET /api/attached-sessions` 绑定表（`basis: 'core'`）与本地 rollout 首尾 `/loopx` 激活标记（`basis: 'content'`）。对位于 `LOOCHAT_WORKDIRS` 内且**空闲满 60 秒（`idleMs = 60_000`）**的活跃 Goal 会话，`LoopxService.syncSessions` 自动导入并在 `loopx-threads.json` 绑定至该 Goal 注册根目录 | 绝不抢占宿主正在写入的活跃轮次（未满 60 秒静默跳过）；自动关闭 `autoHandover` 防止跨 Agent 越界；若该 Goal 此前无工作区写入会话，默认以 `read_only` 权限上限安全挂接 | 位于 `LOOCHAT_WORKDIRS` 之外的会话仅在导入列表展示、等待用户显式点击导入，后台同步绝不静默扩大允许目录 |
| **工作台内已有普通线程或存量活跃 Goal 的交互接管** | 可通过 `attachExistingThreadToGoal` 将已有普通线程原地挂接至活跃 Goal（`source: 'promote_attach'`，完整保留原 `threadId`、对话记录与 Git worktree），或经 `POST /api/loopx/launch/join` 新开绑定会话（`source: 'join'`），或在 `Goal 详情 → 原会话` 中选择并查看 `managed_runtime` 原会话历史 | 严格校验 Goal 处于 `active`、线程目录与注册表 `registeredGoalRoot` 精确一致、适配器能力 fail-closed 及权限上限不越级（`I1`–`I4`） | 当前 `main` 基线中 `原会话` 仅支持选择与只读历史回看，在同一原会话内直接发送消息与发起受管 `native_turn` 待办依赖在审 [#10086](https://github.com/loopx-project/loopx/pull/10086)；严禁在 `attached_host` 与 `managed_runtime` 之间发生隐式模式切换（遵循 `session-and-quota-fabric-v0` `I4` 围栏） |

## 分阶段收敛退出条件（面向 `v2.5.0` `D6` 门禁）

1. **就绪批次合入与主干联调复验：** 将已完成精确头评审与真实浏览器实测的 Workbench 及飞书 PR 批次合入 `main`，在合并后的主干 `HEAD` 上复跑 Web 单测、飞书集成测试及打包态 Daemon + SQLite Core 端到端冒烟。
2. **单一入口日常闭环（`6.5`）：** 在干净安装或连接现有 `:8767` Core 的条件下，仅通过 `apps/workbench` 完成本机普通会话导入、Attached Goal 自动识别、原会话日常对话与受管 `Todo` 轮次切换、`continuous_monitor` 唤醒查看及 `/stop` 停止，无需回退旧 `apps/presentation/dashboard`。
3. **飞书数字员工闭环（`6.6`）：** 在测试飞书应用上完成 `loopx lark-bridge connect` 与 `Settings → Lark Bridge` 双端读回、普通群平铺三点静默发声、双 `@` 防重及订阅 Worker 重放恢复验收后，再按 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P2 退役旧面板与多余 Python HTTP 服务。
