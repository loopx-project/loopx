# Workbench 主对话（LoopX Goal-Backed Main Conversations）设计说明

- 复用底座：LoopX `main` 上已合入的 Steward 账本/派工/审核收件箱底座（PR #9355）与既有 Goal/Todo 控制面。
- 原则：不引入并行账本或绕开 LoopX 的普通子线程；主对话直接复用既有 LoopX Goal、Steward 派工、Steward 审批收件箱与 Core Goal 待办链路。

## 1. 核心实体与入口定位

### 1.1 主对话即真实 LoopX Goal 会话
- **归属实体**：主对话不新建平行的 `conversation_kind` 线程表，而是直接绑定真实 LoopX Goal（`LoopxBindings` 的 `<dataDir>/loopx-threads.json` 与线程 `loopx` / `loopxInfo` 投影，携带稳定 `goalId`、`workspace` 与 `permission`）。
- **免手选 LoopX（定名小写 `loop`）**：
  - 侧栏顶栏统一为单个可访问名称为 **「新建」** 的入口（`Sidebar.tsx`，复用 `<Menu>` 展开 **「新 loop」** 与 **「新对话」**，单模式直达「新对话」，同时移除侧栏常驻创建按钮与手机底部悬浮「新对话」胶囊；`⌘K` 命令面板及折叠侧栏顶栏按钮同步提供）；仅柔化左上角 LoopX 品牌图标（浅色/深色均降低饱和与对比），不改动其他图标。
  - 点击「新 loop」即进入 `draftMain` 状态：自动清理 `draftTeam` 与无项目 `scratch`、优先选中支持 Goal 的 Agent、在输入栏保留必要的 `<GoalPermissionPicker>`（`read_only` / `workspace_auto`）与 `<ProjectPicker>`（支持当前项目及既有「新建项目」流程）。
  - 发送首条消息时，自动走既有 `POST /api/loopx/launch/preview` → `<GoalConfirm>` → `POST /api/loopx/launch/apply` 创建真实 LoopX Goal 并绑定 `loop` 线程。
  - **失败显式呈现、绝不静默降级**：当 Core 不可达（`loopx_core_unavailable`）、项目未授权（`workspace_not_granted`）或当前 Agent 不支持 Goal 时，复用 `<GoalConfirm>` 原有错误态与引导，绝不静默降级为普通会话。
- **既有入口与历史数据兼容**：
  - 保留「新对话」（普通会话）与「LoopX 管家」（全局 Steward 收件箱）入口，不破坏既有操作路径。
  - 历史普通会话、历史 Goal 会话与扫描到的本机 Goal 会话直接通过 `isLoopxRow(thread)` 归类；侧栏顶部采用彼此互斥的分段 Tab **对话 / loop / 管家**（`对话` 仅显示 `!isLoopxRow` 的普通会话，`loop` 仅显示 `isLoopxRow` 的 Goal 会话，`管家` 切换至全局 Steward 视图且可自由切回 `对话` / `loop`；搜索时自动跨两类会话统一检索，持久化在 `localStorage`），下方工作区横滑条按当前 Tab 会话计算并折叠噪音目录。默认状态视图按真实数据分为 **要你处理 / 进行中 / 最近**（空组自动收起不占位），其中 **置顶** 维持原语义，**最近** 组内按最近活动顺序保留真实分区、项目名称及 `+` / 菜单等既有操作，同时保留「LoopX 管家」「看板」与溢出入口可达。

## 2. 复用的既有服务与最小扩展边界

| 能力 | 复用的既有组件/服务 | 本次最小扩展 |
|---|---|---|
| 创建与绑定 Goal | `LoopxService`（`/api/loopx/launch/{preview,apply}`）、`LoopxBindings`、`<GoalConfirm>`、`<GoalPermissionPicker>` | 入口改为「开始一件事」直入 `draftMain`，退休 `<LoopxToggle>` |
| 主对话派工（用户 + 模型） | `StewardDispatchService`（`steward_tasks` SQLite 表、`/api/steward/handoff`、`/api/steward/tasks`）、`stewardServer` Unix Socket | 增加 `parent_goal_id`、`parent_thread_id`、`permission_mode`、`client_request_id`、`result_summary` 列（幂等迁移）；`returnRoute` 支持 `{ channel: 'main_conversation', goalId, parentThreadId, originId }`；按 `goalId` / `parentThreadId` 过滤；子任务结轮后回写 `resultSummary` 并触发父线程 `thread.updated` |
| 模型自主派工鉴权 | `StewardLedgerService` + `stewardServer`（`<dataDir>/steward/calli.sock`）+ `bin/loopx-context` + `goalContextBlock` | 仅向绑定了 LoopX Goal 的主对话进程注入作用域令牌 `LOOPX_WORKBENCH_MAIN_SOCKET` / `LOOPX_WORKBENCH_MAIN_TOKEN`；Socket ACL 强制锁定其 `returnRoute` 为自身 `(goalId, threadId)`，仅开放本事项的 `steward_session_handoff` / `steward_task_list` / `steward_surface` / `steward_agent_{send,interrupt}`，子 Agent 与普通线程无令牌且调用返回 `403` |
| 权限审核汇聚与跳转 | `StewardInboxService.surface()`（`/api/steward/surface`）、`ThreadManager.listPendingApprovals()`、`POST /api/approvals/:id`、`<ActionSheet>`、`<CoreActionProposalCard>` | `surface({ goalId, parentThreadId })` 严格按所属 Goal、受管子任务与子线程集合过滤 `thread_approval`、`thread_input`、`plan_approval`、`core_action_proposal`；主对话横幅与审核抽屉支持一键 **「前往审核」** 抵达子线程既有 `<ActionSheet>`，并在子线程顶栏提供 **「← 主对话」** 返回入口；也支持内联裁决 |
| 持久待办 | Core Goal Todos（`<GoalTasks>`、`/api/loopx/status.json?goal_id=`、`/api/loopx/api/chat/todo/{dry-run,apply}`、`/api/loopx/api/actions/*`） | 在主对话下方 Dock 的 **「待办」** 抽屉直接嵌入 `<GoalTasks key={goalId} />`，变更回调刷新主对话计数，不建第二套待办存储 |

## 3. 交互结构（`loop` 顶部督办、内联任务卡与底部状态栏）

`loop` 会话共用单一作用域状态（`useLoopMatterState`，按 `thread.id:goalId` 隔离），不重复请求、不串事项：
1. **顶部「帮我督办」入口与聊天入口共享同一条原生督办路径**（`<LoopSupervisionBar>` + `loopx/supervision.ts`）：
   - 点击当前 `loop` 顶部「帮我督办」或在输入框直接发送显式指令（如「帮我督办」/「停止督办」/ `/supervise` / `/unsupervise`）均执行同一个 `executeLoopSupervision()`，不以普通模型同意回复充当启用成功，也不做虚假语义猜测（带附加说明的多句对话按正常聊天发送）。
   - 仅复用既有公开接口：`GET /api/steward/supervision`、`GET /api/steward/supervision/grants`、`POST /api/steward/tasks/:id/supervision/{grant,revoke}`；**绝不**从局部点击或输入触发作用于全实例的 `POST /api/steward/supervision/tick`，也不把全局巡检数字归因到单个 `loop`，而是仅登记本 `loop` 任务授权并由既有后台调度器自然推进、按本 `loop` 任务事件与实际状态验收。
   - **零子任务先点/说「帮我督办」与后续任务衔接边界**：因后端当前仅有按任务授权表 `steward_supervision_grants`（无服务端 per-loop 常驻继承表），前端按 `thread.id:goalId` 在本浏览器 `localStorage` 保存该 `loop` 的显式督办意图：
     - **0 子任务时先点/说「帮我督办」**：立即登记该 `loop` 督办意图并如实提示覆盖范围；同一 `loop` 后续在本浏览器打开期间派出的可督办子任务会自动调用既有 `POST /api/steward/tasks/:id/supervision/grant` 补授按任务授权（只读任务仅 `['retry', 'continue']`，不扩权限；若某任务在登记后被手动撤销，则尊重撤销不覆盖）。
     - **刷新与切换 `loop`**：刷新页面或从其他 `loop` 切回后仍保留该 `loop` 意图并补授新出现的未撤销可督办子任务；其他 `loop` 绝不继承。
     - **关闭页面 / 跨设备边界**：已补授成功并落入 SQLite 的按任务授权在关闭页面后仍由后台调度器持续跟进；但关闭页面期间或跨设备在该 `loop` 下新派出的子任务，后端不会在无人打开本浏览器时自动继承，须待本浏览器重开该 `loop` 后自动补授（或未来后端新增服务端 per-loop 授权）。撤销授权或说「停止督办」时同步清除该 `loop` 意图并撤销该 `loop` 全部生效任务授权。
   - **真实状态与权限边界**：分子与分母严格同源（仅统计当前可督办子任务集合中的已授权数，`active <= eligible`）；全量授权或零任务已登记且全局已开启时顶栏切为状态按钮而不再重复突出「帮我督办」主按钮；明确区分全局「管家自动督办」开关（未开启时仅记录本 `loop` 子任务授权、不虚报自动巡检已运行，并提供「前往通用设置」引导，绝不静默改动全局开关影响其他项目）；只读子任务仅授予 `['retry', 'continue']` 不扩写权限；存在待审批/待确认项时停在审批前，绝不自动放行审批；连点去重、同授权幂等、切 `loop` 互不阻塞/不串回执；撤销仅撤销本 `loop` 任务授权。
2. **对话流内联子任务卡**（`<LoopInlineTaskCards>`）：
   - 直接在 `loop` 对话流中以无外框轻量任务行呈现真实 `StewardTaskRecord`（相对时间不折行、语义状态圆点、内联 Agent/只读来源文字、已授权督办提示与直达子会话 `↗`），通过 `cleanReadableSummary()` 过滤原始 closeout 模板与内部派工 UUID（无可读摘要时隐藏摘要片段），不伪造未知字段（后端未持久化新建/续接唤醒模式故不虚构该角标）：
     - `waiting` / `awaiting_approval` → `需要你`（雾蓝语义：`--loop-pill-mist-bg` 轻量混合底色 + `--loop-pill-mist-dot` 圆点与箭头 + `--loop-pill-mist-fg` 状态文字 + 深中性主文与中性「已授权督办」辅助层级）
     - `running` → `工作中`（`--positive`）；`queued_workspace` → `排队中`
     - `idle` 且位于 `stewardReviewing` → `待验收`（`--loopx-blue`）
     - `failed` / `cancelled` → `已中断`（`--danger` + 真实错误信息）
     - `user_intervened` → `已接管`；其余 `idle` / `completed` → `已完成`
3. **底部雾蓝（Neon 方案 A）无框状态胶囊栏**（`<MainConversationDock>`）：
   - 合并重复审批入口：提醒条仅保留单个「去处理」按钮打开「要你处理」抽屉，抽屉内每条审批提供真实裁决按钮 + 单个子会话跳转链接。
   - 采用用户选定的 **雾蓝（Mist Blue，Neon 方案 A）** 底部胶囊：**要你处理 N / 进行中 N / 已完成 N / 待办 N**；移除底部细灰分割线（`border-top: 0`）与胶囊常驻描边（`border: 0`），用浅雾蓝/深雾蓝区分待处理与选中态、用独立中性 `:focus-visible` 聚焦环将键盘焦点与状态文字语义分离，手机 390px 单行排布且按钮高度 `>= 34px`；移除输入框旁重复的 Goal 标题芯片；手动派工表单默认收起在「进行中」抽屉右上角「手动派工」按钮后；派工在途状态、Agent/权限选择、输入与错误及审批动作均按 `(thread.id, goalId)` 隔离；`Esc` 关闭抽屉并将焦点还回触发胶囊，且不中断正在进行的对话轮次。
4. **侧栏折叠与返回**：由 `loop` 派出的活跃子线程自动折叠在该 `loop` 行下方；子线程等待审核时父行同步亮起等待圆点；打开子线程后顶栏显示「← loop · 标题」。

## 4. 归属、权限与并发边界

- **跨事项严格隔离与过滤顺序**：
  - 后端：`resolveMainScope({ goalId, parentThreadId })` 统一校验归属合法性，拒绝不存在的父线程（`404 parent_thread_not_found`）、未绑定 Goal 的普通线程（`409 parent_thread_not_bound_to_goal`）以及 `goalId` 与父绑定错配（`409 parent_goal_mismatch`）。
  - 过滤先于截断：`scopeThreadIds` / `scopeTaskIds` 无 `LIMIT` 查询所属子会话，并联合 `loopx.bindings.threadsOf(goalId)` 涵盖被绑定 Goal 线程本身与全部合法子会话；`StewardInboxService` 的 `listConcerns` / `listFollowups` / `countDueFollowups` 与 `StewardDispatchService.listTasks` 均在 SQL `WHERE` 归属过滤后再 `LIMIT` 截断，其他事项或历史普通线程数据绝不串入或挤占。
  - 前端：`useLoopMatterState` 以 `(thread.id, goalId)` 为键同步投影作用域快照（切换 `loop` 当帧即刻清零旧事项数据，避免 1 帧跨事项闪现），并对 `supervise`/`revoke` 引入按作用域单调序号防乱序回写覆盖；`MainConversationDock` 使用 `AbortController` + 作用域 ref 丢弃过期响应并将派工选项与提案忽略动作纳入作用域隔离；`<GoalTasks key={goalId} />` 强制重建。
- **权限边界与服务端 Binding 权威**：
  - 主对话 model-side dispatch 经 `LOOPX_WORKBENCH_MAIN_TOKEN` 访问 `stewardServer` 时，**完全由服务端 `LoopxBinding` 决定** `parentThreadId`、`goalId`、`workspace` 边界与父权限上限：
    - 忽略客户端自报的 `returnRoute` / `repo`；`cwd` 必须落在 `binding.workspace` 目录树内，越界返回 `403 cwd_outside_goal_workspace`。
    - 父 Goal 为 `read_only` 时，一律强制派发只读任务（`readonly=true`、`workspace='none'`），禁止申请 `auto_edit` / `full_access` / `readonly=false` 或可写工作区（`403 permission_escalation_denied`）。
    - 父 Goal 为 `workspace_auto` 时，禁止自行提权为 `full_access`（`403 permission_escalation_denied`）。
    - 子 Agent 进程启动时 `sessionEnvironment` 主动清理 `LOOPX_WORKBENCH_MAIN_SOCKET` / `LOOPX_WORKBENCH_MAIN_TOKEN`（及历史 `LOOCHAT_MAIN_*`），防止权限逃逸。
  - **Fail-Closed 权限校验**：`StewardDispatchService.permissionModeFor` 在 `readonly`、显式 `read_only` 或 `ask` 模式下，若目标 adapter 不支持相应权限级别，直接以 `400 unsupported_permission_mode` 拒绝，绝不回退为 `auto_edit` / `full_access` / `undefined`；在 `taskPlan` / `sessionHandoff(spawn)` / `sessionHandoff(continue)` 三处单独传入 `permissionMode: 'read_only'` 时均等价于 `readonly: true`（强制 `workspacePolicy: 'none'`、不建可写 worktree、不占目录写锁）。
- **并发与重复操作**：
  - 派工幂等与并发去重：`sessionHandoff` 在进入任意 `await` 之前同步注册 `inflightClientRequests`，确保并发同 `clientRequestId` 请求只执行一次（意图不同返 `409 client_request_id_conflict`）；`mode: 'continue'` 先执行幂等命中检查再核验 `expectedLastTurnId`，避免已成功请求重试被误判为 `409 user_intervened`；`goalContextBlock` 指导模型派工携带稳定 `--request-id`。
  - 失败与取消的幂等键边界：仅当首次启动在创建子线程之前失败（`status === 'failed' && threadId === null`）时才由 `failTaskLaunch` 释放 `client_request_id` 并返回 `503`（`retryable: true`）允许同 key 重试；一旦子线程已创建（`threadId !== null`），即使后续进入 `failed` 或 `cancelled`，同 `clientRequestId` 重试一律返回 `reused: true` 复用原状态，不重启或新建子线程。
  - 审批幂等：`POST /api/approvals/:id` 在 `ThreadManager.resolveApproval()` 首次处理后即移除挂起项，重复点击或跨端已处理返回 `404`；前端按 `approvalId` 禁用连点，并在 `404` 时平滑刷新状态并提示已处理。
  - 目录并发：复用 `StewardDispatchService` 既有 Git Worktree 隔离与同目录 FIFO 写互斥队列。
