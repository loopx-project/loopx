# RFC：Provider-Neutral 的 Worker Session 检索能力（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** none
- **交付成熟度：** Partial（Workbench 默认关闭手动检索切片 `#10814`、`promptMode` 解耦与 `--todo-id` / `--event-kind` 选择器 `#11513` 及 CLI 加固 `f1d3985a4b` 已合入；将 `promptMode` 提升至 `off` 之外与外部跨宿主 Provider 仍延后）
- **作者 / 责任人：** LoopX 维护者、协作与 Capability 负责人
- **创建：** 2026-12-10
- **最近规范修订：** 2026-12-24
- **实现基线：** `fe528b4beb`
- **相关契约：** [Router–Controller–Worker 统一契约](controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery)、[Monorepo 发行包拆分](monorepo-distribution-split-v0.zh-CN.md)、[Obelisk Session 证据 Provider](obelisk-session-evidence-provider-v0.zh-CN.md)、[回合记忆](../../../loopx/capabilities/turn_memory/README.zh-CN.md)、[SQLite 多 Agent 协作收发信箱](sqlite-collaboration-mailbox-v0.zh-CN.md)、[管家统一入口](steward-unified-entry-v0.zh-CN.md)、[Session Runtime 投影契约](../../reference/protocols/session-runtime-loopx-projection-v0.md)
- **语言镜像：** [English](worker-session-retrieval-v0.md)

## 文档地图与维护约定

- 第 1–10 节是规范性设计与验收契约。
- 第 11 节是规范性交付计划。
- 第 12 节是收敛后的待决事项；推荐答案不等于批准。
- 附录 A–E 为非规范性的执行台账、决策日志、证据登记表、被拒备选方案与审阅教训。

本 RFC 定义满足 [Router–Controller–Worker §worker-session-discovery](controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery) 所需的默认关闭、只读 **会话检索** 契约（`worker-session-retrieval`），覆盖已派发 Worker 检查、Agent Handoff 接力续读与同 Goal Peer 查证。在当前 `main`（`fe528b4beb`）上，TypeScript Workbench 首刀实现（`#10814`）、`promptMode`（`off | gated | passive`，默认 `off`）解耦与 `--todo-id` / 多值 `--event-kind` 选择器（`#11513`）以及 `loopx-context` 远程 CLI 加固（`f1d3985a4b`）均已通过 `LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` / Hub 偏好（默认关闭）落地；遵循 [`monorepo-distribution-split-v0.zh-CN.md`](monorepo-distribution-split-v0.zh-CN.md) 的减法边界，`v0` **不在** `loopx-core` 中新增内置 Python capability 模块或顶层 `loopx` CLI 子命令。中英文互为语义镜像。

---

## 1. 决策摘要

1. **将 `worker-session-retrieval` `v0` 收敛为调用方中立、只读、默认关闭、由 Workbench TypeScript（`workbench-session-store`）承载的契约。** 已获授权的调用方——检查已派发子任务（`workers`）的 Goal/管家主会话、读取交接前任历史（`handover`）的接手会话，或持有显式对话引用授权的同 Goal 对等会话（`peers`）——凭不透明句柄（`binding_ref`、`session_ref`、`request_id`、`todo_id`）定位并拉取有界、脱敏片段。
2. **用“有界拉取”互补“紧凑推送”，且无需引入 Team Leader 层级。** 紧凑的 Goal/Todo 状态投影、协作信箱（`sqlite-collaboration-mailbox-v0.zh-CN.md`）与交接摘要继续承担低噪声 push 通知；`worker-session-retrieval` 在 `workers`、`handover` 与同 Goal `peers` 三类作用域上提供按需只读 pull 排障，既无需 `fork session` 工作区隔离，也不绑定 Workbench 对话内 Team Lead 主从结构。
3. **严守 `loopx-core` 减法边界并保持既有 owner 不变。** 依据 [`monorepo-distribution-split-v0.zh-CN.md`](monorepo-distribution-split-v0.zh-CN.md)，`v0` 不在 `loopx/capabilities/` 下新建内置 Python 模块，也不注册新的顶层 `loopx` CLI 命令。[`turn-memory`](../../../loopx/capabilities/turn_memory/README.zh-CN.md)（`#10828`）、`agent-turn-recall` 与 [`obelisk-session-evidence-provider-v0.zh-CN.md`](obelisk-session-evidence-provider-v0.zh-CN.md)（`decision-context` 下的 `packages/loopx-obelisk`）继续负责同 Agent Turn/Replan 召回；`evidence-log` 保持 `other_agent_event_stream_expanded=false`；`loop_turn_loop_disposition_v0` 保持零 I/O 纯函数；Core Goal/Todo/quota/M7 结算继续是唯一状态迁移权威。
4. **强制严格的安全边界、提示词准入解耦与纯建议性语义。** 每次读取须经过显式作用域绑定、“先定位再读取”的不确定性报告、封闭类型化枚举、字符/条数封顶与结构化脱敏。后端检索开关必须与常驻或情境门控提示词注入（`M2`）解耦；检索内容恒为 `advisory_only=true`，绝不授予 resume、steer、interrupt、write、takeover 或独立 validator 权限。

## 2. 问题与动机

异步多 Agent 协作、子任务派发与跨会话交接刻意将**紧凑控制状态**与**原始执行记录**分离：

- 被派发的 Worker 或前序会话在一轮结束、暂停或交接时仅留下简短任务摘要或 Todo 状态，从而保持活跃上下文精简。
- 但当 Goal 主会话、接手会话或已获授权的同 Goal Peer 需要核实哪条命令返回非零退出码、排除前任已证伪的死路，或在不唤醒、不分叉目标会话的前提下核验重跑声明时，单行摘要往往不够。

三种常见替代做法在实践中存在明显硬伤：

1. **直接塞入原始会话全文** 会撑爆 Token 预算、冲垮重试准确率（如单次注入 `25–51k` 字符整条消息导致表现退化回无记忆基线）、耦合宿主日志格式，并泄露凭据、本地路径或内部推理流（`reasoning.delta`）。
2. **分叉目标会话（`fork`）** 在仅需只读排障时引入多余的写时复制工作区隔离、租约竞争与结算开销。
3. **混用 `turn-memory` / `agent-turn-recall` 或 `evidence-log`** 会把同 Agent 回合准入记忆或 Core 公共安全结算台账与交互式跨会话只读查证混为一谈。

### 不变式

1. **先定位再读取，并显式暴露不确定性：** 调用方必须在读取正文前解析经核验绑定、来源类别、覆盖度与续读锚点；遇到 `multiple_bindings`、目标缺失或不可读时返回类型化不确定性，严禁按名称或时间戳猜测。
2. **严格的单元、Goal 与受众隔离：** 每次查询都锁定在调用方获准的 `(goal_id / unit_scope_id, caller_agent_id, scope 路由, 目标选择器)` 边界内。内部推理增量、无关 Goal/生命周期以及未授权对话始终不可访问。
3. **区分实时宿主观测与增量摘要索引：** 未闭合的在途轮次标记为 `live_host_observation`；增量归约的已完结轮次标记为 `local_indexed_history`（未来独立进程外部 Provider 则为 `external_historical_recall`），覆盖不完整或不可用时绝不阻塞基础工作。
4. **检索结果严格为建议性参考：** 检索不授予 resume、steer、interrupt、write、takeover、claim、gate 或独立 validator 权限。
5. **零原始会话落盘进 LoopX 状态或公开产物：** 原始 transcript、原始工具输出、凭据与本地绝对路径绝不写入 LoopX 规范状态、rollout 事件日志或公开回执/夹具。

## 3. 范围与非目标

### 纳入范围（`v0`）

- 类型化作用域绑定（`worker_session_scope_v0`）、封闭操作/事件/覆盖度/状态/原因/脱敏枚举、只读 `SessionRetrievalProvider` SPI，以及双输出面契约（`worker_session_retrieval_context_v0` vs. `worker_session_retrieval_receipt_v0`）。
- 默认关闭的 Workbench TypeScript 实现（`apps/workbench/packages/daemon/src/worker-session-retrieval.ts` 中的 `WorkbenchSessionRetrievalProvider`）与覆盖 `workers`、`handover`、同 Goal `peers` 的 preview-first `loopx-context session` CLI。
- 后端 Provider 启用态与提示词触发策略（`off | gated | passive`）的显式解耦契约，支撑配对机制评测。

### 非目标（`v0`）

- 不在 `loopx/capabilities/` 下新增内置 Python 模块，不在 `loopx-core` 注册顶层 `loopx` CLI 子命令，也不向纯函数 `loop_turn_loop_disposition_v0` 引入任何 I/O。
- 不替代 [`turn-memory`](../../../loopx/capabilities/turn_memory/README.zh-CN.md)、`agent-turn-recall` 或 [`packages/loopx-obelisk`](../../../packages/loopx-obelisk/README.md)（`decision-context` 单任务历史召回）。
- 不在内置 `WorkbenchSessionRetrievalProvider` 中解析第三方宿主原生 JSONL 日志（Claude Code、Codex、Kimi、Pi、Antigravity），不直读外部 `.obelisk` SQLite 文件，也不复制或引入 AGPL-3.0 代码。脱离 Workbench 的跨宿主原生日志适配器延后至 `v0` 评测达标后，按 `packages/` 独立进程可选包演进。
- 不依赖 Workbench 对话内 Team Lead（`coordination.ts`），也不允许未鉴权或跨 Goal 的全局检索。
- 不实现 `fork`、实时消息 `inject`、`interrupt` 或 `takeover`。

## 4. 当前系统契约

基于 `main` 基线 `fe528b4beb` 审计：

| 表面 / 契约 | 权威归属 / 位置 | `fe528b4beb` 基线当前行为 |
| --- | --- | --- |
| Worker 会话发现需求 | [`controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery`](controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery) | 已接受的架构要求，规定先定位再读取、作用域隔离以及实时/历史分离。 |
| Workbench 默认关闭会话检索（`#10814`、`#11513`、`f1d3985a4b`） | [`worker-session-retrieval.ts`](../../../apps/workbench/packages/daemon/src/worker-session-retrieval.ts) · [`loopx-context`](../../../apps/workbench/packages/daemon/bin/loopx-context) | 默认关闭（`LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` 或 Hub 设置开启）；在 `--scope workers`、`handover` 与同 Goal `peers` 上暴露 preview-first 的 `locate` / `timeline` / `search` / `read-slice`，关闭时不会创建派生表，先前执行时已建的表保留在磁盘上。`#11513` 已将 `promptMode`（`off \| gated \| passive`，默认 `off`）与后端启用态解耦，并补齐 `--todo-id` 绑定与多值 `--event-kind` CLI 解析；`f1d3985a4b` 加固了 `loopx-context` 远程 CLI 参数解析、类型转换与实时吊销校验。 |
| Workbench 原始线程历史与交接链 | [`context-references.ts`](../../../apps/workbench/packages/daemon/src/context-references.ts) · `loopx-context history` / `handover` | 绑定交接祖先链与人工附加对话引用的快照分页读取（`#10990`）。 |
| 回合记忆与 Replan 冷路径召回 | [`turn-memory`](../../../loopx/capabilities/turn_memory/README.zh-CN.md)（`#10828`）· [`packages/loopx-capability-agent-turn-recall`](../../../packages/loopx-capability-agent-turn-recall/README.md) · [`packages/loopx-obelisk`](../../../packages/loopx-obelisk/README.md) | 进程外 `turn_memory_provider_v1`（如 OpenViking）及 `decision-context` 下的单任务 Obelisk CLI 召回（`host-session:codex:<thread-id>`）；面向同 Agent 回合/Replan 上下文，而非四步渐进式跨会话查证。 |
| Core 拆包与减法边界 | [`monorepo-distribution-split-v0.zh-CN.md`](monorepo-distribution-split-v0.zh-CN.md) | 冻结 `loopx-core` 膨胀；可选能力须放在 `packages/` 或既有 TypeScript 运行时 owner 中，不再新增 Python Core 模块。 |
| Core 事件与运行历史台账 | [`agent-scoped-evidence-ledger-v0.md`](../../reference/protocols/agent-scoped-evidence-ledger-v0.md) | `evidence-log` 读取 Core rollout/run-history 台账，保证 `other_agent_event_stream_expanded=false`，不读取宿主会话。 |

## 5. 架构与协议契约

### 所有权与权限边界

```mermaid
flowchart LR
    C["已授权调用方<br/>(Goal 主会话 / 管家 / 交接接手方 / 同 Goal Peer)"] -->|"1. 读取紧凑状态或引用授权<br/>(Goal 状态 / 任务列表 / 交接链 / 会话引用)"| P["受限目标句柄<br/>(unit_scope_id, goal_id, binding_ref, session_ref, request_id)"]
    C -->|"2. 预览或 --execute<br/>(loopx-context session locate|timeline|search|read-slice)"| CAP["WorkerSessionRetrieval 策略层<br/>(作用域守卫、封闭枚举、预算封顶、脱敏、回执)"]
    CAP -->|"3. 受限只读查询"| PROV["SessionRetrievalProvider<br/>(workbench-session-store；后续可选独立进程适配器)"]
    PROV -->|"4. 带来源标记的有界条目"| CAP
    CAP -->|"5a. 瞬时脱敏上下文 (advisory_only=true)"| C
    CAP -->|"5b. 公共安全回执 (仅引用、覆盖度与计数)"| R["Public-Safe Receipt"]
    C -->|"6. 独立的 Core 操作与校验"| K["LoopX 内核<br/>(todos, leases, gates, quota, M7 结算)"]
```

| 层级 | 拥有职责 | 不得拥有 |
| --- | --- | --- |
| 已授权调用方 | 决定何时按需拉取、发起受限查询、将瞬时切片用于当轮推理 | 把检索文本当作 validator/gate 证明，或把原始片段写入 LoopX 状态 |
| `WorkerSessionRetrieval` 策略层 | `worker_session_scope_v0` 校验、封闭枚举、输出封顶、结构化脱敏、preview-first 门禁、公共安全回执 | 规范 Todo/quota/mailbox 权威或写回状态迁移 |
| `SessionRetrievalProvider` | 在声明的作用域与扫描预算内解析已授权线程/绑定及增量轮次摘要 | 扩大 LoopX 权限、掩盖部分覆盖度，或修改目标会话 |
| LoopX 内核 | Goal/todo/claim/lease/gate/quota 状态、独立校验与持久化结算回执 | 解析宿主会话日志或托管派生会话索引表 |

### 状态模型与 Schema

#### 1. 作用域与工作尝试绑定（`worker_session_scope_v0`）

每次请求显式绑定到一个活跃单元或 Goal 生命周期（`unit_scope_id`，绑定 Goal 时同时携带 `goal_id`）及经鉴权的 `caller_agent_id`，直接复用既有派发、交接或会话引用授权 owner：

- **作用域选择器（`scope`）**：`unit_scope_id`（必填，如 `goal:<goal_id>:<thread_id>` 或 `handover:<thread_id>`）、可选 `goal_id`、`caller_agent_id`（必填），以及可选目标选择器（`target_agent_id`、`request_id`、`todo_id`、`session_ref`）。
- **经核验派发谱系（`work_binding` / `DispatchBinding`）**：`binding_ref`（`bind_<uuid>`）、`session_generation`（启动时观测到的宿主会话代次 SHA-256 摘要，绝不暴露原生 ID）、`request_id`、`request_revision`（任务验收条件与提交提示词摘要）、`turn_id`、`attempt_id`、`observed_at`、`workspace_ref`（工作目录摘要）与 `provider_model`。

绑定连续性与封闭拒绝规则（`status=scope_rejected`）：

1. `locate` 解析获准目标并返回携带 `session_ref`（`sess_<digest>`）的候选描述符；若目标由启用检索后的 Workbench 派发/重试/返工启动，同时返回经核验的 `DispatchBinding` 字段（`binding_ref`、`session_generation`、`request_revision`、`turn_id`、`attempt_id`）。
2. 后续 `timeline`、`search`、`read_slice` 通过 `binding_ref`（或唯一匹配的 `session_ref` + `session_generation`，同代次多尝试时加 `--attempt-id`）锁定目标，并在 `context` 与 `receipt.target_refs` 中回显同一 `work_binding`。未记录历史启动谱系的旧线程省略未核验字段（严禁猜测）并标记 `coverage_state=partial`。
3. 缺失作用域或过滤参数格式非法时以 `missing_scope` 封闭拒绝；跨 Goal、跨生命周期或绑定不一致（含 `event_ref` 不属于锁定 `binding_ref` 的 `turn_id`）时以 `cross_scope_mismatch` 封闭拒绝；带路径穿越或内联凭据特征的 `session_ref` / `binding_ref` 以 `invalid_session_ref` 封闭拒绝。

#### 2. 封闭类型化枚举

- `SessionRetrievalOperation`：`locate | timeline | search | read_slice`
- `SessionEventKind`：`assistant_summary | tool_call | tool_error | state_handoff | status_note`
- `SessionSourceClass`：`live_host_observation | local_indexed_history | external_historical_recall`
- `CoverageState`：`complete | partial | stale_index | provider_unavailable | unauthorized_source`
- `RetrievalStatus`：`preview | completed | empty | degraded | scope_rejected | provider_unavailable`
- `RetrievalReasonCode`：`ok | preview_only | missing_scope | cross_scope_mismatch | invalid_session_ref | multiple_bindings | target_not_found | target_unreadable | provider_not_configured | provider_timeout | provider_error | budget_truncated | no_matches`
- `RedactionCategory`：`credential_secret | absolute_path | raw_env_value | oversized_payload`

#### 3. 渐进式只读原语

| 操作 | 用途 | 关键输入 | 有界输出形态 |
| --- | --- | --- | --- |
| `locate` | 读取正文前先发现已授权绑定、不透明 `session_ref` / `binding_ref`、运行态与覆盖度 | `--scope workers\|peers\|handover` + 可选目标 / `--request-id` / `--session-ref` / `--binding-ref` | `bindings[]`（`binding_ref`、`session_ref`、`target_agent_id`、`target_name`、`role`、`source_class`、`host_observed_state`、`coverage_state`、`latest_turn_id`、`last_error_ref`、`touched_files`、派发谱系字段与可选 `uncertainty_reason`） |
| `timeline` | 展开细节前查看紧凑轮次骨架 | 锁定的 `--binding-ref`（或 `--session-ref`）+ `--limit`（默认 `20`，上限 `50`） | 回显 `work_binding` + `timeline[]`（`turn_index`、`turn_id`、`event_ref`、`event_kind`、`status`、`source_class`、`compact_summary`、`touched_files`、`has_error`） |
| `search` | 按字面词与结构化条件定位工具报错、退出码或改动文件，并自动折叠连续重复报错 | 锁定的 `--binding-ref` / `--session-ref` + `--query` 及可选过滤（`--file`、`--tool`、`--exit-code`、`--event-kind`）+ `--limit`（默认 `5`，上限 `10`） | 回显 `work_binding` + `hits[]`（`binding_ref`、`session_ref`、`event_ref`、`turn_index`、`turn_id`、`event_kind`、`source_class`、`snippet` `<= 420` 字符、`score_bucket`、`truncated`、可选 `repeat_count` 与 `superseded_by_turn`；单次总计 `<= 3,400` 字符） |
| `read_slice` | 围绕命中轮次或单个工具事件展开脱敏窗口并确定性翻页 | 锁定的 `--binding-ref` / `--session-ref` + `--event-ref` + `--offset` + `--max-chars`（默认 `2,000`，硬上限 `8,000`） | 回显 `work_binding` + `slice`（`event_ref`、`turn_id`、`session_ref`、`source_class`、`offset`、`next_offset`、`total_chars`、`truncated`、`entries[]`） |

#### 4. 双输出面契约

默认响应为 `{ context, receipt }`。检索 worker 或同级会话成功且有命中时，`--compact` 保留每条建议性命中的完整 `session_ref` 和 `event_ref`，并将两个回执标志放在顶层。空结果、降级和拒绝请求均保留完整响应。

1. **瞬时私有上下文（`worker_session_retrieval_context_v0`）**——仅返回给已授权调用方用于本轮推理，绝不写入 LoopX 状态：

```json
{
  "schema_version": "worker_session_retrieval_context_v0",
  "advisory_only": true,
  "grants_new_action_authority": false,
  "replaces_independent_validator": false,
  "operation": "search",
  "source_class": "local_indexed_history",
  "coverage_state": "complete",
  "scope": {
    "unit_scope_id": "goal:example-goal:thread_main",
    "goal_id": "example-goal",
    "caller_agent_id": "thread_main",
    "target_agent_id": "thread_worker"
  },
  "work_binding": {
    "target_agent_id": "thread_worker",
    "session_ref": "sess_9f2a4c1e8b7d",
    "binding_ref": "bind_4c1e9f2a-0000-4000-8000-000000000001",
    "session_generation": "a8c1...e412",
    "request_id": "task_07",
    "request_revision": "d3f9...10ab",
    "turn_id": "turn_04",
    "attempt_id": "att_02"
  },
  "hits": [
    {
      "target_agent_id": "thread_worker",
      "session_ref": "sess_9f2a4c1e8b7d",
      "binding_ref": "bind_4c1e9f2a-0000-4000-8000-000000000001",
      "event_ref": "turn_04:tool:call_2",
      "turn_index": 4,
      "turn_id": "turn_04",
      "event_kind": "tool_error",
      "source_class": "local_indexed_history",
      "snippet": "Validation command exited with code 2 while parsing fixture header.",
      "score_bucket": "high",
      "truncated": false
    }
  ]
}
```

2. **公共安全回执（`worker_session_retrieval_receipt_v0`）**——可安全用于遥测与测试，不暴露任何会话正文：

```json
{
  "schema_version": "worker_session_retrieval_receipt_v0",
  "ok": true,
  "status": "completed",
  "reason_code": "ok",
  "operation": "search",
  "provider_id": "workbench-session-store",
  "source_class": "local_indexed_history",
  "coverage_state": "complete",
  "unit_scope_id": "goal:example-goal:thread_main",
  "goal_id": "example-goal",
  "caller_agent_id": "thread_main",
  "target_refs": {
    "target_agent_id": "thread_worker",
    "session_ref": "sess_9f2a4c1e8b7d",
    "binding_ref": "bind_4c1e9f2a-0000-4000-8000-000000000001",
    "session_generation": "a8c1...e412",
    "request_id": "task_07",
    "request_revision": "d3f9...10ab",
    "turn_id": "turn_04",
    "attempt_id": "att_02"
  },
  "result_count": 1,
  "truncated": false,
  "index_truncated": false,
  "page_truncated": false,
  "redaction_categories": [],
  "provider_call_count": 1,
  "latency_ms": 4,
  "boundary": {
    "advisory_only": true,
    "grants_new_action_authority": false,
    "replaces_independent_validator": false,
    "raw_transcript_persisted": false,
    "raw_tool_outputs_persisted": false,
    "credentials_captured": false,
    "local_paths_captured": false,
    "writes_loopx_state": false,
    "spends_quota": false
  }
}
```

回执区分两种独立的预算限制，两者可以同时触发。

- `index_truncated` 表示索引仍有积压、候选扫描达到上限、切片回放尚未完成或仅保留了有界前缀。即便 `next_offset=null`，可读内容也可能不完整。
- `page_truncated` 表示绑定或匹配行受条数、字符上限限制而未全部返回，或切片存在下一页。原有 `truncated` 表示两者任一触发，唯有 `locate` 仍只表示绑定列表是否截断。
- `hits[].truncated` 只表示当前摘要被裁短。相关摘要被裁短时可按原作用域调用 `read-slice`。两个回执标志都不能单独证明这条摘要丢字。血缘未核实时，即便两者都为假，覆盖度仍可能是部分覆盖。

### 命令生命周期与 Provider 边界

| 维度 | 约束性质 | 机器规则 / 字段 | 触发或忽略时的后果 |
| --- | --- | --- | --- |
| 预览 vs. 实际读取 | **机器强制约束** | 实际读取必须显式传 `--execute` | 启用态下未传 `--execute` 返回 `status=preview`、`reason_code=preview_only`、`provider_call_count=0`；关闭态下未传 `--execute` 返回 `status=preview`、`reason_code=provider_not_configured`、`provider_call_count=0`（关闭态传 `--execute` 返回 `status=provider_unavailable`、`reason_code=provider_not_configured`、`provider_call_count=0`） |
| 作用域、套接字与句柄校验 | **机器强制约束** | Socket 凭据 + `worker_session_scope_v0` 校验器 | 调用 provider 前直接封闭拒绝（`status=scope_rejected` 或 HTTP `403`） |
| 歧义或缺失目标 | **机器强制约束** | 基数与可读性检查 | 返回 `multiple_bindings`、`target_not_found` 或 `target_unreadable`，绝不猜测 |
| 体积封顶与脱敏 | **机器强制约束** | 单条 `<= 420` 字符、搜索 `<= 3.4k` 字符、`read_slice` `<= 8k` 字符与结构化脱敏 | 确定性截断并记录 `redaction_categories[]` |
| 零状态变更 / 零消耗 | **机器强制约束** | `writes_loopx_state=false`、`spends_quota=false` | 绝不修改 todo、lease、gate、mailbox 或 quota |
| 建议性边界 | **仅建议性参考** | `advisory_only=true`、`replaces_independent_validator=false` | 绝不能替代 Turn 验证或 Todo 验收结算 |

Provider profile（同一 `(scope, source_class)` 路由下至多激活一个历史索引 provider）：

1. **Workbench daemon SQLite profile（`workbench-session-store`，已在 `#10814` 落地）**：把 Workbench `events` 增量归约为带水位的轮次摘要（`_watermarks` + `_turns`）及在途热尾折叠（按 `toolId` 追踪并发 `openTools[]`，结构化数值 `exitCode` 优先于标准输出文本启发式，直接按字面词与结构化条件过滤，不单独维护字符倒排表）。关闭状态下在全新数据库上创建 `0` 张派生表；若此前已执行过检索再重新关闭，已有两张表保留在磁盘上，仅停止新的读取、写入与建表。
2. **延后的独立进程外部 / 宿主原生 profile（`packages/`，不在 `v0` 运行时范围内）**：跨宿主原生 CLI 会话适配器（如外部 Attached 会话或 [`packages/loopx-obelisk`](../../../packages/loopx-obelisk/README.md)）继续严守进程外 JSON 预算与许可证边界，待 `v0` 配对评测证明净收益后再按独立可选包推进。

## 6. 备选方案与设计取舍

| 方案 | 按不变式评估 | 结论 |
| --- | --- | --- |
| **A. Workbench TypeScript `worker-session-retrieval` + SPI（`v0`）** | 在已拥有线程事件与鉴权套接字的 Workbench 守护进程内直接覆盖 `workers`、`handover` 与同 Goal `peers`，且遵守 `monorepo-distribution-split-v0`（零新增 Python Core 模块）。 | **`v0` 采用（`#10814`）** |
| **B. 在 `loopx/capabilities/` 新建内置 Python 模块与顶层 `loopx` CLI 命令** | 与 `monorepo-distribution-split-v0` 减法门禁冲突，会制造 Python ↔ TS 包装重复并扩大 `loopx-core`。 | **移出 `v0`**（后续非 Workbench CLI 适配统一走 `packages/`） |
| **C. 复用 `turn-memory` / `agent-turn-recall` 或 `evidence-log`** | 混淆同 Agent 回合准入记忆、Core 公共安全台账（`other_agent_event_stream_expanded=false`）与交互式跨会话查证。 | **拒绝** |
| **D. 要求通过 `fork session` 做只读排查** | 在仅需有界只读切片时引入多余的 COW 工作区、租约与结算开销。 | **拒绝用于只读检查** |

## 7. 安全、隐私与兼容性

- **默认关闭对等性与提示词注入解耦：** 未启用或未传 `--execute` 时，`provider_call_count=0` 且在全新数据库上不建任何派生 SQLite 表；此前执行后再重新关闭时，不删除已建表但不再执行任何新读取、写入或建表。后端 Provider 启用态还必须与常驻提示词注入解耦，确保提示词模式设为 `off` 或 `gated` 时常规轮次保持完整的前缀 KV-Cache 对等性。
- **受众与生命周期隔离：** 调用方不会仅凭角色名称或单条引用消息继承跨 Goal、同级兄弟线程、分叉或归档访问权；Goal 生命周期变化后原有 Peer/派发查询自动失效。
- **封闭拒绝 vs. 开放降级：** 作用域、凭据与句柄不一致时封闭拒绝；Provider 不可用或触及单次扫描预算时显式降级（`provider_unavailable` 或 `coverage_state=partial` / `budget_truncated`），绝不阻塞在途任务。

## 8. 迁移与回滚

守护进程配置中，`LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` 开启检索，`0` 关闭检索，两者均优先于 Hub 设置。修改环境变量后需重启守护进程。未设置该变量时，守护进程读取 Hub 中的 `workerSessionRetrieval.enabled`，默认关闭。生效配置切换为关闭后，检索停止，已有索引表保留，Core 的 Goal/Todo 状态保持不变。

拟议的 `auto_short` 模式及其独立回退方式见 [Workbench 自动摘录](#workbench-自动摘录)。默认仍为 `promptMode=off`。

## 9. 验证与验收

| 声明 | 测试或证据 | 要求结果 | 边界 / 排除项 |
| --- | --- | --- | --- |
| 默认关闭与 Preview-first 门禁 | `worker-session-retrieval.test.ts` 全新库关闭态、启用预览与再关闭回退用例 | 全新库关闭态不创建派生表（`0` 张），未传 `--execute` 预览返回 `status=preview`、`reason_code=provider_not_configured`、`provider_call_count=0`，传 `--execute` 返回 `status=provider_unavailable`、`reason_code=provider_not_configured`、`provider_call_count=0`；启用态未传 `--execute` 返回 `status=preview`、`reason_code=preview_only`、`provider_call_count=0`；曾执行后再关闭时原有 `2` 张派生表仍在，保持 `provider_call_count=0` 且无新读、新写或新建表（`preview` / `provider_unavailable` 且 `reason_code=provider_not_configured`） | Workbench 守护进程范围 |
| 封闭拒绝作用域与句柄校验 | 跨 Goal、跨生命周期、非法过滤参数及路径/凭据形态 `session_ref` / `binding_ref` 负向测试 | 返回精确 `RetrievalReasonCode` 的 `scope_rejected`，零正文泄露 | 作用域成员关系来自 Workbench / LoopX 绑定 |
| 跨代次绑定与快照分页连续性 | 跨 `session_generation` 的派发重试/返工 + 固定快照与超大轮次的分页 `read-slice` | `locate` 返回区分尝试的 `binding_ref`；后续 `timeline` / `search` / `read-slice` 严格受快照上界约束；跨轮次 `event_ref` 混用封闭拒绝（`cross_scope_mismatch`）；旧线程缺失谱系降级为 `coverage_state=partial` | Workbench 派发绑定不证明外部 Core 执行尝试 |
| 并发热尾与退出码保真度 | 交错 `openTools[]` 生命周期及含 `"Error"` 文本但 `exitCode: 0` 的命令测试 | 未结束工具不误报 `has_error`；结构化数值退出码优先于文本启发式 | 依赖宿主适配器上报工具生命周期事件 |
| 脱敏与纯建议性边界 | 超大 Tier-3 输出、密钥、环境变量原值与绝对路径测试 | 输出严格封顶在 `420` / `3,400` / `8,000` 字符，填充 `redaction_categories`，`replaces_independent_validator=false` | 端到端提示词效用受 [`session-retrieval-benchmark-study-v0.zh-CN.md`](session-retrieval-benchmark-study-v0.zh-CN.md) 门控 |
| RFC 治理与公共边界检查 | `python3 scripts/generate_rfc_status_index.py --check`、`python3 scripts/check_rfc_bilingual.py`、`python3 examples/docs-governance-smoke.py` | 退出码为 `0`，双语镜像与公共安全边界干净 | 覆盖 RFC 文档与元数据 |

## 10. 运行契约与 Workbench CLI

- **受控增量扫描与输出封顶：** 温热查询不得全量重扫历史原始事件（`syncThread` 在单次 600 条事件预算下拆分 `scan_seq` 与 `indexed_seq`，消除跨页巨型轮次活锁；超出当前扫描窗口的已结束短轮次可按序号直读而不推进历史水位）。助手回答中的“通过”等自然语言措辞不参与排序加分。
- **显式部分覆盖信号：** 当扫描预算或超大轮次前缀发生截断时，回执上报 `coverage_state=partial` 及 `reason_code=budget_truncated`——调用方须缩小范围或继续翻页，严禁将零命中当作“历史中不存在该证据”。

### Workbench CLI 调用流程（`#10814`）

在守护进程设置 `LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` 并重启即可启用（设为 `0` 强制关闭；未设置时沿用 Hub `workerSessionRetrieval.enabled`，默认关闭）。

```sh
# 1. 已派发 Worker 检查（在获准的 Goal 主会话或管家监督器中调用）
loopx-context session locate --scope workers
loopx-context session locate --scope workers --execute
loopx-context session timeline --binding-ref "$BINDING_REF" --limit 20 --execute
loopx-context session search --binding-ref "$BINDING_REF" --exit-code 1 --execute
loopx-context session read-slice --binding-ref "$BINDING_REF" --event-ref "$EVENT_REF" --offset 0 --max-chars 2000 --execute

# 2. Agent Handoff / 交接前任检查（每次读取重新核验授权与快照上界）
loopx-context session locate --scope handover --execute
loopx-context session search --scope handover --session-ref "$SESSION_REF" --query "exit code" --execute

# 3. 同 Goal Peer 查证（需人工附加对话引用且双方绑定同一 Goal 与非空实例 ID；无需 Leader 或开启 Team）
loopx-context session locate --scope peers --execute
loopx-context session search --scope peers --session-ref "$SESSION_REF" --query "$QUERY" --execute
```

运行约定：

- 任一鉴权路径拒绝后禁止换用另一套接字路径重试。
- 单独按退出码搜索可直接关联到匹配工具（`turn_id:tool:tool_id`）；组合条件按整轮匹配，需展开整轮核实多工具关联。工具级 `event_ref` 只返回该工具内容；若 `read-slice` 返回 `partial` + `budget_truncated` 且尚无条目，保持同一引用与偏移重发以推进增量回放，随后按 `next_offset` 续读至 `null`。
- 检索中看到的重跑成功仅为建议性线索，关闭故障或 Todo 前须基于当前工作区版本独立复验。

## 11. 规范性交付计划（收敛后的 `v0`）

| 里程碑 | 交付行为 | 状态 / 门禁 | 退出证据 | 回滚路径 |
| --- | --- | --- | --- | --- |
| M1 · 默认关闭的 Workbench 检索引擎与 CLI | TypeScript `worker-session-retrieval.ts`、`worker-session-bindings.ts`、`loopx-context session`（`workers`、`handover`、`peers`）及默认关闭零侵入对等性 | **已在 `main` 落地（`#10814`，`925eb95a1f`）** | Workbench 全工作区 typecheck + `worker-session-retrieval.test.ts` 一致性、并发、分页与越界拒绝测试全绿 | 设 `LOOPX_WORKBENCH_SESSION_RETRIEVAL=0` 或关闭 Hub 开关 |
| M2 · 提示词触发解耦与选择器对齐（实现） | 在 `worker-session-retrieval.ts`、`adapters/loopx/context.ts` 与 `service.ts` 中将提示词注入模式（`off \| gated \| passive`，默认 `off`）与后端 `enabled` 开关拆开；补齐目标绑定中的 Todo ID（`--todo-id`）与多值 `--event-kind` CLI 解析 | **已在 `main` 落地（`#11513`，`f9c9c022b1`）** | `worker-session-retrieval.test.ts` 全绿，覆盖提示词模式解耦、零提示词抖动对等性、`--todo-id` 与多值 `--event-kind` | 设 `promptMode` / `LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT=off`；后端保持纯手动可用 |
| M2 · 提示词触发晋升门禁 | 将 `promptMode` 从 `off` 提升为默认或推荐模式（例如 `gated`） | **暂不晋升（2026-12-26） / 维持 `promptMode=off`** — 受 [`session-retrieval-benchmark-study-v0.zh-CN.md`](session-retrieval-benchmark-study-v0.zh-CN.md) Stage 1 双模型家族 Go/No-Go 门控 | 在两个独立模型家族上完成 `A0` vs `A1`（`T_gated` / `T_passive`）配对报告，哨兵开销 `<= 5%` 且遥测完整 | 将提示词模式回退为 `off`；后端保持纯手动可用 |
| `v0` 之后（延后） | 免 UI 手动引用的同 Goal Peer/Verifier 策略授权定位，以及 `packages/` 下的独立进程跨宿主原生 CLI 会话 Provider | 延后至 `M2` 配对评测证明净收益之后 | 独立扩展包契约 + 跨 Harness 交接配对评测通过 | 卸载可选包或关闭策略授权 |

## 12. 待决事项（已收敛）

1. **Workbench Goal 与 Handover 上下文的提示词触发解耦（`off | gated | passive`）——已关闭（`#11513`，`f9c9c022b1`）：** 后端启用开关与 `promptMode` 已在 `worker-session-retrieval.ts`、`adapters/loopx/context.ts` 与 `adapters/loopx/service.ts` 中解耦，默认 `off`（纯手动/CLI 模式），确保常规轮次保持逐字节一致的静态前缀。将 `promptMode` 提升至 `off` 之外仍受 Stage 1 双模型家族资格门禁约束。
2. **无人值守同 Goal Peer / 异步独立 Verifier 的策略授权（`v0` 之后）：** `v0` 的 `--scope peers` 要求显式人工附加对话引用。后续是否允许同 Goal 自治 Peer 或异步独立 Verifier 会话直接依据 Core Todo 交接/请求谱系定位目标会话，延后至 `M2` 评测完成后决定。

---

## 附录 A：执行台账（非规范性）

里程碑检查点统一浓缩记录于[附录 B](#附录-b决策日志)与[附录 C](#附录-c证据登记表)；遵循 [`monorepo-distribution-split-v0.zh-CN.md`](monorepo-distribution-split-v0.zh-CN.md) 控制文档膨胀的约定，在多阶段实证运行产出外部归档前不单独拆分数千行 `ledger/` 流水账。

### Workbench 自动摘录

[PR #12991](https://github.com/loopx-project/loopx/pull/12991) 的 `026ac62c39` 提出一种需显式启用的 Goal 提示词模式。在包含该改动的构建中，须按 §8 启用检索，**同时**设置 `workerSessionRetrieval.promptMode=auto_short` 或 `LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT=auto_short`。非空白环境变量优先，未知模式按 `off` 处理。将生效模式改回 `off` 可停止自动摘录，保留手动读取。修改环境变量后需重启守护进程。

问题非空且 Workbench 或 Core 的当前 Goal 绑定与实例有效时，`ContextReferences.autoShortRetrieval` 按下列顺序至多选取一个来源。

| 信号 | 来源与边界 |
| --- | --- |
| 子任务报告 | 第一条已完成或空闲的报告项须对应本父会话下的空闲子任务，最新轮次处于待核验状态，且请求和轮次在当前 Goal 实例中有唯一准入绑定。报告不合格即结束查询。 |
| 轻分叉首轮 | 只读同一 Goal 实例的直接父会话。启用该模式时创建的轻分叉用 `sourceUpperSeq` 同时限定进度锚点和证据。之后切换模式仍保留已有上限。没有固定上限的分叉不会自动查父会话。 |
| 重复失败 | 当前会话最近 256 条事件中的最近两轮必须存在相同的结构化失败特征（事件类型、工具和代码）。仅有相同字样不会触发读取。 |

无信号时仍可能检查本地状态，但不会调用检索。选定来源后保持不变。从一次成功的 `timeline` 读取中取至多 20 行，选出至多五段并按时间顺序排列。仅当入选摘要明确被裁短且与问题相关时，才对第一条符合条件的记录从偏移量 0 调用一次 `read_slice`，最多读取 420 个 UTF-16 代码单元。仅有索引或分页受限信号不会触发补读。扩展内容须与会话、绑定、事件、类型及摘要前缀匹配。

摘录正文合计最多 **800 个 UTF-16 代码单元**（五段各 160，或一段扩至 320、其余四段各 120）。计算提示词成本时还需计入警示语、JSON 转义、`session_ref` 和各条 `event_ref`。摘录属于不可信上下文，不能授权操作或充当核验结果。取不到证据时，当前轮次仍可继续。[M4 对照](session-retrieval-benchmark-study-v0.zh-CN.md#自动摘录对照)使用不同的输入和预算。

## 附录 B：决策日志

| 日期 | 决策 | 关联引用 | 更新的规范章节 |
| --- | --- | --- | --- |
| 2026-12-11 | 接受 provider-neutral `worker-session-retrieval` `v0` 契约与经核验 `binding_ref` 工作谱系 | PR `#10802`（`20c8c874f7`） | 第 1–12 节 |
| 2026-12-16 | 合入默认关闭的 Workbench TypeScript 实现（覆盖 `workers`、`handover` 与同 Goal `peers`），移除 Workbench Team Lead 耦合并省去字符倒排表 | PR `#10814`（`925eb95a1f`） | 第 10 节 |
| 2026-12-17 | 对齐 `main@300f8eef60` 与 `monorepo-distribution-split-v0` 收敛 `v0` 范围：砍掉未建的 Python Core 模块/顶层 CLI M0 切片，统一至 `loopx-context session`，并明确 M2 提示词门控解耦 | PR `#11512`（`e0c4590f93`） | 第 1、3–6、9–12 节 |
| 2026-12-24 | 同步基线至 `main@fe528b4beb`：记录已合入的 `#11513`（`promptMode` 解耦与 `--todo-id` / 多值 `--event-kind`）、`#11515`（Tier-0 M4 套件）与 `f1d3985a4b`（`loopx-context` 加固）；关闭待决事项 #1，保持 `promptMode=off` 等待双模型家族 Stage 1 资格认证 | 本次修订 | 头部、第 4、11–12 节 |

## 附录 C：证据登记表

| 证据 ID | 声明 | 基线 / 提交 | 验证产物 | 结果 |
| --- | --- | --- | --- | --- |
| `E1` | 覆盖 `workers`、`handover`、`peers` 的默认关闭 Workbench 检索，满足关闭态零建表、双游标增量回放、`openTools[]` 并发追踪与结构化 `exitCode` 归因 | `925eb95a1f`（`#10814`） | `apps/workbench/packages/daemon/test/worker-session-retrieval.test.ts` | 已合入 `main` 且测试全绿 |
| `E2` | `promptMode`（`off \| gated \| passive`，默认 `off`）解耦、常规轮次零提示词抖动对等性、`--todo-id` 目标绑定与多值 `--event-kind` CLI 解析 | `f9c9c022b1`（`#11513`） | `apps/workbench/packages/daemon/test/worker-session-retrieval.test.ts` | 已合入 `main` 且测试全绿 |
| `E3` | 加固 `loopx-context` 远程 CLI 参数解析、类型转换与实时吊销校验 | `f1d3985a4b` | `apps/workbench/packages/daemon/test/remote-context-cli.test.ts`、`apps/workbench/packages/daemon/test/remote-files.test.ts` | 已合入 `main` 且测试全绿 |

## 附录 D：被拒绝或被替代的备选方案

- **在 `loopx/capabilities/` 新增内置 Python 模块与顶层 `loopx` CLI 子命令：** 在 `v0` 中移除，以遵守 `monorepo-distribution-split-v0` 减法门禁并避免 Python ↔ TypeScript 重复包装。
- **将检索绑定到 Workbench 对话内 Team Lead（`coordination.ts`）：** 在 `#10814` 审阅中已替换为 `workers`、`handover` 与无 Leader 的同 Goal `peers` 作用域。
- **复用 `evidence-log` 或要求通过 `fork session` 做只读排查：** 因违背 `other_agent_event_stream_expanded=false` 隐私保证或引入不成比例的 COW 工作区/租约开销而拒绝。

## 附录 E：审阅教训

1. **拆分 `scan_seq` 与 `indexed_seq`：** 若只记录已完结轮次水位 `indexed_seq`，跨多页预算的超长单轮会在每页上限处反复重扫活锁，必须独立推进增量扫描游标 `scan_seq`。
2. **按 `toolId` 追踪并发工具并优先采用数值 `exitCode`：** 若并发工具共用单槽位或仅凭零退出码标准输出中的 `"Error"` 字样推断失败，热尾中途读取会污染持久化错误归因。
3. **后端启用开关须与提示词注入正交：** 将 Provider 启用与常驻系统提示词绑定会破坏前缀缓存对等性，并阻塞 `T_gated` 与 `T_passive` 的干净消融对照。
