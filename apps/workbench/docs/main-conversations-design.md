# Workbench 主对话（LoopX Goal-Backed Main Conversations）设计说明

- 复用底座：LoopX `main` 上已合入的 Steward 账本/派工/审核收件箱底座（PR #9355）与既有 Goal/Todo 控制面。
- 原则：不引入并行账本或绕开 LoopX 的普通子线程；主对话直接复用既有 LoopX Goal、Steward 派工、Steward 审批收件箱与 Core Goal 待办链路。

## 1. 核心实体与入口定位

### 1.1 主对话即真实 LoopX Goal 会话
- **归属实体**：主对话不新建平行的 `conversation_kind` 线程表，而是直接绑定真实 LoopX Goal（`LoopxBindings` 的 `<dataDir>/loopx-threads.json` 与线程 `loopx` / `loopxInfo` 投影，携带稳定 `goalId`、`workspace` 与 `permission`）。
- **免手选 LoopX**：
  - 侧栏一级入口新增 **「开始一件事」**（`Sidebar.tsx`、`⌘K` 命令面板及折叠侧栏顶栏按钮同步提供），同时移除旧输入框上的手选 `<LoopxToggle>` 按钮。
  - 点击「开始一件事」即进入 `draftMain` 状态：自动清理 `draftTeam` 与无项目 `scratch`、优先选中支持 Goal 的 Agent、在输入栏保留必要的 `<GoalPermissionPicker>`（`read_only` / `workspace_auto`）与 `<ProjectPicker>`（支持当前项目及既有「新建项目」流程）。
  - 发送首条消息时，自动走既有 `POST /api/loopx/launch/preview` → `<GoalConfirm>` → `POST /api/loopx/launch/apply` 创建真实 LoopX Goal 并绑定主对话线程。
  - **失败显式呈现、绝不静默降级**：当 Core 不可达（`loopx_core_unavailable`）、项目未授权（`workspace_not_granted`）或当前 Agent 不支持 Goal 时，复用 `<GoalConfirm>` 原有错误态与引导，绝不静默降级为普通会话。
- **既有入口与历史数据兼容**：
  - 保留「新对话」（普通会话）与「LoopX 管家」（全局 Steward 收件箱）入口，不破坏既有操作路径。
  - 历史普通会话、历史 Goal 会话与扫描到的本机 Goal 会话直接通过 `isLoopxRow(thread)` 归类，侧栏支持 **全部 / 主对话 / 普通** 三态筛选（持久化在 `localStorage`），刷新、重开后归属稳定。

## 2. 复用的既有服务与最小扩展边界

| 能力 | 复用的既有组件/服务 | 本次最小扩展 |
|---|---|---|
| 创建与绑定 Goal | `LoopxService`（`/api/loopx/launch/{preview,apply}`）、`LoopxBindings`、`<GoalConfirm>`、`<GoalPermissionPicker>` | 入口改为「开始一件事」直入 `draftMain`，退休 `<LoopxToggle>` |
| 主对话派工（用户 + 模型） | `StewardDispatchService`（`steward_tasks` SQLite 表、`/api/steward/handoff`、`/api/steward/tasks`）、`stewardServer` Unix Socket | 增加 `parent_goal_id`、`parent_thread_id`、`permission_mode`、`client_request_id`、`result_summary` 列（幂等迁移）；`returnRoute` 支持 `{ channel: 'main_conversation', goalId, parentThreadId, originId }`；按 `goalId` / `parentThreadId` 过滤；子任务结轮后回写 `resultSummary` 并触发父线程 `thread.updated` |
| 模型自主派工鉴权 | `StewardLedgerService` + `stewardServer`（`<dataDir>/steward/calli.sock`）+ `bin/loochat` + `goalContextBlock` | 仅向绑定了 LoopX Goal 的主对话进程注入作用域令牌 `LOOCHAT_MAIN_SOCKET` / `LOOCHAT_MAIN_TOKEN`；Socket ACL 强制锁定其 `returnRoute` 为自身 `(goalId, threadId)`，仅开放本事项的 `steward_session_handoff` / `steward_task_list` / `steward_surface` / `steward_agent_{send,interrupt}`，子 Agent 与普通线程无令牌且调用返回 `403` |
| 权限审核汇聚与跳转 | `StewardInboxService.surface()`（`/api/steward/surface`）、`ThreadManager.listPendingApprovals()`、`POST /api/approvals/:id`、`<ActionSheet>`、`<CoreActionProposalCard>` | `surface({ goalId, parentThreadId })` 严格按所属 Goal、受管子任务与子线程集合过滤 `thread_approval`、`thread_input`、`plan_approval`、`core_action_proposal`；主对话横幅与审核抽屉支持一键 **「前往审核」** 抵达子线程既有 `<ActionSheet>`，并在子线程顶栏提供 **「← 主对话」** 返回入口；也支持内联裁决 |
| 持久待办 | Core Goal Todos（`<GoalTasks>`、`/api/loopx/status.json?goal_id=`、`/api/loopx/api/chat/todo/{dry-run,apply}`、`/api/loopx/api/actions/*`） | 在主对话下方 Dock 的 **「待办」** 抽屉直接嵌入 `<GoalTasks key={goalId} />`，变更回调刷新主对话计数，不建第二套待办存储 |

## 3. 交互结构（参考 Persona Dock）

主对话线程在输入框上方挂载 `<MainConversationDock>`（仅对真实 Goal 会话渲染）：
1. **待审核提醒条**：当本事项存在子 Agent 权限请求、等待输入或 Core Action 提案时，以克制的琥珀态单行提示浮现，提供「前往审核」直达子线程 `<ActionSheet>` 或「查看审核」展开抽屉。
2. **单行胶囊条**：`待审核 N`、`派工 N`、`待办 N` 三个 30px 单色胶囊 + 右侧当前 Goal 标识；同一时间仅展开一个可滚动抽屉，`Esc` 关闭抽屉且不中断正在进行的对话轮次。
3. **侧栏折叠与返回**：由主对话派出的活跃子线程自动折叠在该主对话行下方（复用意图一致的并行子行抽屉）；子线程等待审核时父行同步亮起等待圆点；打开子线程后顶栏显示「← 主对话 · 标题」。

## 4. 归属、权限与并发边界

- **跨事项严格隔离与过滤顺序**：
  - 后端：`resolveMainScope({ goalId, parentThreadId })` 统一校验归属合法性，拒绝不存在的父线程（`404 parent_thread_not_found`）、未绑定 Goal 的普通线程（`409 parent_thread_not_bound_to_goal`）以及 `goalId` 与父绑定错配（`409 parent_goal_mismatch`）。
  - 过滤先于截断：`scopeThreadIds` / `scopeTaskIds` 无 `LIMIT` 查询所属子会话，并联合 `loopx.bindings.threadsOf(goalId)` 涵盖被绑定 Goal 线程本身与全部合法子会话；`StewardInboxService` 的 `listConcerns` / `listFollowups` / `countDueFollowups` 与 `StewardDispatchService.listTasks` 均在 SQL `WHERE` 归属过滤后再 `LIMIT` 截断，其他事项或历史普通线程数据绝不串入或挤占。
  - 前端：`MainConversationDock` 在 `thread.id` / `goalId` 切换时立即清空旧态并使用 `AbortController` + 作用域 ref 丢弃过期响应；`<GoalTasks key={goalId} />` 强制重建。
- **权限边界与服务端 Binding 权威**：
  - 主对话 model-side dispatch 经 `LOOCHAT_MAIN_TOKEN` 访问 `stewardServer` 时，**完全由服务端 `LoopxBinding` 决定** `parentThreadId`、`goalId`、`workspace` 边界与父权限上限：
    - 忽略客户端自报的 `returnRoute` / `repo`；`cwd` 必须落在 `binding.workspace` 目录树内，越界返回 `403 cwd_outside_goal_workspace`。
    - 父 Goal 为 `read_only` 时，一律强制派发只读任务（`readonly=true`、`workspace='none'`），禁止申请 `auto_edit` / `full_access` / `readonly=false` 或可写工作区（`403 permission_escalation_denied`）。
    - 父 Goal 为 `workspace_auto` 时，禁止自行提权为 `full_access`（`403 permission_escalation_denied`）。
    - 子 Agent 进程启动时 `sessionEnvironment` 主动清理 `LOOCHAT_MAIN_SOCKET` / `LOOCHAT_MAIN_TOKEN`，防止权限逃逸。
  - **Fail-Closed 权限校验**：`StewardDispatchService.permissionModeFor` 在 `readonly`、显式 `read_only` 或 `ask` 模式下，若目标 adapter 不支持相应权限级别，直接以 `400 unsupported_permission_mode` 拒绝，绝不回退为 `auto_edit` / `full_access` / `undefined`；在 `taskPlan` / `sessionHandoff(spawn)` / `sessionHandoff(continue)` 三处单独传入 `permissionMode: 'read_only'` 时均等价于 `readonly: true`（强制 `workspacePolicy: 'none'`、不建可写 worktree、不占目录写锁）。
- **并发与重复操作**：
  - 派工幂等与并发去重：`sessionHandoff` 在进入任意 `await` 之前同步注册 `inflightClientRequests`，确保并发同 `clientRequestId` 请求只执行一次（意图不同返 `409 client_request_id_conflict`）；`mode: 'continue'` 先执行幂等命中检查再核验 `expectedLastTurnId`，避免已成功请求重试被误判为 `409 user_intervened`；`goalContextBlock` 指导模型派工携带稳定 `--request-id`。
  - 失败与取消的幂等键边界：仅当首次启动在创建子线程之前失败（`status === 'failed' && threadId === null`）时才由 `failTaskLaunch` 释放 `client_request_id` 并返回 `503`（`retryable: true`）允许同 key 重试；一旦子线程已创建（`threadId !== null`），即使后续进入 `failed` 或 `cancelled`，同 `clientRequestId` 重试一律返回 `reused: true` 复用原状态，不重启或新建子线程。
  - 审批幂等：`POST /api/approvals/:id` 在 `ThreadManager.resolveApproval()` 首次处理后即移除挂起项，重复点击或跨端已处理返回 `404`；前端按 `approvalId` 禁用连点，并在 `404` 时平滑刷新状态并提示已处理。
  - 目录并发：复用 `StewardDispatchService` 既有 Git Worktree 隔离与同目录 FIFO 写互斥队列。
