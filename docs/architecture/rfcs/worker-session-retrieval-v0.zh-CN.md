# RFC：Provider-Neutral 的 Worker Session 检索能力（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** none
- **交付成熟度：** Partial（已完成 M0 契约、作用域/脱敏守卫、`SessionRetrievalProvider` SPI、确定性 fixture provider 与默认关闭的 preview-first CLI；M1–M2 尚未实现）
- **作者 / 责任人：** LoopX 维护者、协作与 Capability 负责人
- **创建：** 2026-12-10
- **最近规范修订：** 2026-12-11
- **实现基线：** `195b69f19`
- **相关契约：** [Router–Controller–Worker 统一契约](controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery)、[Obelisk Session 证据 Provider](obelisk-session-evidence-provider-v0.zh-CN.md)、[SQLite 多 Agent 协作收发信箱](sqlite-collaboration-mailbox-v0.zh-CN.md)、[管家统一入口](steward-unified-entry-v0.zh-CN.md)、[Agent Turn Recall](../../../loopx/capabilities/agent_turn_recall/README.md)、[Session Runtime 投影契约](../../reference/protocols/session-runtime-loopx-projection-v0.md)
- **语言镜像：** [English](worker-session-retrieval-v0.md)

## 文档地图与维护约定

- 第 1–10 节是规范性设计与验收契约。
- 第 11 节是规范性交付计划。
- 第 12 节是待决事项；推荐答案不等于批准。
- 附录 A–E 为非规范性的执行台账、决策日志、证据登记表、被拒备选方案与泛化审阅教训。

本 RFC 为 [Router–Controller–Worker §worker-session-discovery](controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery) 所需的 **controller/coordinator 检索 worker session** 提供 provider-neutral 的 capability 契约（`worker-session-retrieval`）。里程碑 M0 交付默认关闭的 capability 契约、封闭枚举、`worker_session_scope_v0` 校验器、预算/脱敏守卫、`SessionRetrievalProvider` SPI、确定性 fixture provider 与 preview-first CLI；不启动后台索引器，也不改变任何默认行为。中英文互为语义镜像。

---

## 1. 决策摘要

1. **将 `worker-session-retrieval` 定义为调用方无关、provider-neutral、只读、默认关闭的 capability 契约。** 已授权的调用方（例如 controller 会话、task coordinator、peer supervisor、steward/router 或人类 operator）可凭不透明连接键（`goal_id` 或单元作用域、`target_agent_id`、`request_id`、`todo_id`、`session_ref`），按需从 worker 的执行会话中定位并拉取有界、脱敏后的片段。
2. **用“有界拉取”互补“紧凑推送”，避免仅为查看现场而做重型 `fork session`。** 紧凑协作信箱与进度通知（`sqlite-collaboration-mailbox-v0.zh-CN.md`、Workbench `coordination.ts` 静默入箱）继续承担低噪声 push 感知；`worker-session-retrieval` 提供按需排障 pull 能力，免去仅为只读检查而维护工作区隔离的负担。
3. **保持既有 owner 不变。** `agent-turn-recall` 与 [`obelisk-session-evidence-provider-v0.zh-CN.md`](obelisk-session-evidence-provider-v0.zh-CN.md) 继续负责同 Agent Replan 冷路径的历史召回；`evidence-log` 继续保持 `other_agent_event_stream_expanded=false`；`loop_turn_loop_disposition_v0` 保持零 I/O 纯函数；Core Goal/Todo/quota/M7 结算继续是唯一状态迁移权威。
4. **强制严格的安全与建议性边界。** 每次读取都必须经过显式作用域绑定、“先定位再读取”的显式不确定性报告、封闭类型化枚举（禁止子串黑名单）、条数与字符上限以及结构化脱敏。检索内容严格满足 `advisory_only=true`，绝不授予 resume、steer、interrupt、write、takeover 或独立 validator 权限。
5. **里程碑 M0 决策已在第 12 节定稿；M1 Provider 打包保持开放。** 顶层 `worker-session-retrieval` catalog 归属（1a）、标准化不透明 `session_ref` / `binding_ref` 句柄校验（3a）与默认瞬时回执（4a）已在 M0 落地；首个真实本地 provider 的打包位置（2）在里程碑 M1 前保持待决。

## 2. 问题与动机

异步多 agent 与 controller–worker 循环刻意把**通知**和**执行上下文**拆开：

- worker 一轮结束或进入等待态时，把紧凑进度写入 peer mailbox（例如 `进行中`、`等外部` 或简短失败摘要），使主控收件箱保持快速与低噪声。
- 然而，当 controller 或 coordinator 需要定位 worker 为何卡住、在空闲窗口期核实哪条命令报错，或在无需唤醒或分叉 worker 的前提下综合多轮进展时，一行 mailbox 摘要往往不够。

实践中常见的三种替代做法各有明显缺陷：

1. **把原始 session transcript 全量塞入 controller 上下文** 会撑爆 token 预算、强耦合特定 host 日志格式，并泄露凭据、本地路径或内部推理过程。
2. **分叉 worker 会话（`fork`）** 在仅需只读排障时引入过重的 copy-on-write 工作区隔离、租约竞争与结算对账成本。
3. **复用 `agent-turn-recall` 或 `evidence-log`** 会混淆同 Agent Replan 冷路径记忆、Core 事件台账与跨角色/跨会话的在途 worker 会话检查。

正如 [`controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery`](controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery) 所指出的，调用方需要一个统一且 host 中立的只读检索接缝，把不透明的 worker 绑定转化为有界、带来源标注且不带控制权的证据上下文。

### 不变式

1. **先定位再读取，并显式暴露不确定性：** 调用方必须先解析活跃绑定、来源类别、覆盖度与续读锚点再读取正文；遇到 `multiple_bindings`、目标缺失或目标不可读时，必须以类型化不确定性返回，严禁凭名称或最近时间戳猜测。
2. **严格的单元、Goal 与受众隔离：** 每次查询都必须锁定在调用方已授权的 `(goal_id 或单元作用域, caller_agent_id, 目标选择器)` 边界内。原始内部推理、无关 Goal/会话以及其他受众的私有内容始终不可访问。
3. **区分当前 host 观测与历史索引：** 活跃尝试与最新状态来自当前 host/Core owner（`live_host_observation`）；本地/外部索引（`local_indexed_history`、`external_historical_recall`）仅在独立授权范围内提供历史记录，且索引过期或不可用时不得阻塞基础工作。
4. **检索结果严格为建议性参考：** 发现与检索不授予 resume、steer、interrupt、write、takeover、claim、gate 或独立 validator 权限。
5. **零原始会话持久化进 LoopX 状态或公开产物：** 原始 transcript、原始工具输出、凭据与本地文件系统路径绝不写入 LoopX 规范状态、run history 或公开回执/fixture。

## 3. 范围与非目标

### 纳入范围

- Provider-neutral、调用方无关的 `worker-session-retrieval` capability 契约（`v0`，默认关闭）。
- 类型化作用域绑定（`worker_session_scope_v0`）、封闭的操作/事件/覆盖度/状态/原因/脱敏枚举，以及双输出面（瞬时私有上下文 vs. 公共安全回执）。
- Preview-first CLI 契约（`locate`、`timeline`、`search`、`read-slice`）与只读 `SessionRetrievalProvider` 服务提供者接口（SPI）。
- 覆盖 Workbench daemon 历史/FTS、host 原生 session 适配器与可选历史索引 provider 的候选 profile。

### 非目标

- 不把 I/O、模型调用或 session 解析放进纯函数 `loop_turn_loop_disposition_v0` 内核（[`turn-loop-controller-v0.md`](../../reference/protocols/turn-loop-controller-v0.md)）。
- 不替代或改动 `agent-turn-recall` / [`obelisk-session-evidence-provider-v0.zh-CN.md`](obelisk-session-evidence-provider-v0.zh-CN.md) 面向同 Agent Replan 冷路径的记忆召回。
- 不建立第二套任务库、第二套会话库或强制常驻索引器。
- 不吸收外部跨宿主会话索引器（如 Obelisk）的能力：LoopX 内置基础版（`WorkbenchSessionRetrievalProvider`）仅索引 LoopX 自身管理的 Workbench `events`（成员线程、热会话与未结束的热尾 Turn），**不解析** Claude Code、Codex、Kimi、Pi 等外部原生 JSONL 日志，**不直接读取**外部 `.obelisk` SQLite 文件或复用其表结构/AGPL 代码，也**不复刻**跨宿主记忆、周报或 CodeAct 查询面。
- 不在本能力中实现 `fork`、实时消息 `inject`、`interrupt` 或 `takeover`（仍属于独立的 host 能力门禁操作）。
- 不允许未鉴权或跨 Goal 的全局 transcript 检索。

## 4. 当前系统契约

基于 `main` 基线 `195b69f19` 审计：

| 表面 / 契约 | 权威归属 / 位置 | `195b69f19` 基线当前行为 |
| --- | --- | --- |
| Controller 发现 worker 会话需求 | [`controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery`](controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery) | 已接受的设计需求，规定了先定位再读取、作用域检查与当前/历史分离；尚未落地 provider-neutral 的 Python/CLI capability SPI。 |
| 异步 peer 信箱与静默进度入箱 | [`sqlite-collaboration-mailbox-v0.zh-CN.md`](sqlite-collaboration-mailbox-v0.zh-CN.md) · [`collaboration.md`](../../../apps/workbench/docs/collaboration.md) | SQLite 协作收发信箱与 Workbench daemon 存储投递紧凑进度/结果信封（`进行中` / `等外部` 静默入箱），不拷贝原始 worker transcript。 |
| Workbench 本地线程历史分页 | `apps/workbench/packages/daemon/bin/loopx-context`（`history`、`references`） | 暴露绑定 Workbench 凭据的 socket/HTTP 命令（`--turn`、`--tool`、`--tools`、`--before`、`--snapshot`），而非全 LoopX 通用的 provider-neutral SPI。 |
| 同 Agent Replan 冷路径会话证据 | [`obelisk-session-evidence-provider-v0.zh-CN.md`](obelisk-session-evidence-provider-v0.zh-CN.md) · [`agent-turn-recall`](../../../loopx/capabilities/agent_turn_recall/README.md) | 将可选 SQLite/FTS5 历史召回（如 Obelisk）放在 `agent-turn-recall` 下，用于同 Agent 同项目 Replan 连续性；不覆盖跨角色 controller 检视 worker。 |
| Steward 统一会话查找与待办台账 | [`steward-unified-entry-v0.zh-CN.md`](steward-unified-entry-v0.zh-CN.md) | 提出面向 Steward 的 SQLite FTS + 中英文 2/3-gram 会话查找，覆盖 Workbench 线程与本地会话（`交付成熟度：Proposal`）。 |
| Core 事件与运行历史台账 | [`agent-scoped-evidence-ledger-v0.md`](../../reference/protocols/agent-scoped-evidence-ledger-v0.md) | `evidence-log` 读取 Core `rollout-event-log.jsonl` 与紧凑 `run_history`，保证 `other_agent_event_stream_expanded=false`，不读取 host 会话。 |

## 5. 提案架构

### 所有权与权限边界

```mermaid
flowchart LR
    C["已授权调用方<br/>(Controller / Coordinator / Supervisor / Peer / Operator)"] -->|"1. 读取紧凑 push 或投影<br/>(mailbox / status / supervisor-observe)"| P["紧凑投影<br/>(goal_id, target_agent_id, request_id, todo_id, session_ref)"]
    C -->|"2. 预览或 --execute<br/>(locate / timeline / search / read-slice)"| CAP["worker-session-retrieval Capability<br/>(作用域守卫、类型化枚举、预算、脱敏、回执)"]
    CAP -->|"3. 受限只读查询"| PROV["SessionRetrievalProvider<br/>(Workbench daemon / host 适配器 / 历史索引)"]
    PROV -->|"4. 带来源标记的有界命中"| CAP
    CAP -->|"5a. 瞬时脱敏上下文 (advisory_only=true)"| C
    CAP -->|"5b. 公共安全回执 (仅引用、覆盖度与计数)"| R["Public-Safe Receipt"]
    C -->|"6. 独立的 Core 操作与校验"| K["LoopX 内核<br/>(todos, leases, gates, quota, M7 结算)"]
```

| 层级 | 拥有职责 | 不得拥有 |
| --- | --- | --- |
| 已授权调用方 | 决定何时按需拉取、发起受限查询、将瞬时上下文用于本轮推理 | 把检索文本当作 validator/gate 证明，或把原始片段写入 LoopX 状态 |
| `worker-session-retrieval` Capability | `worker_session_scope_v0` 校验、封闭操作/覆盖度/状态/原因/脱敏枚举、预算封顶、结构化脱敏、preview-first 门禁、公共安全回执 | 解析特定 host 日志格式、管理规范 Todo/quota/mailbox 权威，或写回状态权限 |
| `SessionRetrievalProvider` | 在声明的作用域、来源类别与超时内解析受限 worker 会话或索引记录 | 扩大 LoopX 权限、掩盖覆盖度缺失，或修改 worker 会话 |
| LoopX 内核 | Goal/todo/claim/lease/gate/quota 状态、独立校验与持久化结算回执 | 解析 host 会话文件或托管会话索引存储 |

### 状态模型与 Schema

#### 1. 作用域与精确工作尝试绑定（`worker_session_scope_v0`）

每次请求都必须显式绑定到一个活跃的 LoopX 单元或 Goal 生命周期，并直接复用既有的 session/binding、request/attempt 与 host-observation owner（绝不新建第二套生命周期台账）：

- `goal_id`（Goal 场景必填；单单元非 Goal 场景则填显式 `unit_scope_id`——必须至少具备一个权威作用域根）；
- `caller_agent_id`（必填）：已注册的 peer、controller lane 或显式 operator 调用身份；
- 目标选择器（至少提供一项，且所有提供的字段必须在作用域根下校验一致）：
  - `target_agent_id`：worker 或 peer lane 标识；
  - `binding_ref`：由 `locate` 返回的经核验不透明工作绑定句柄，用于在后续读取与回执之间锁定同一份 `(target_agent_id, session_ref, session_generation, request_id, request_revision, turn_id, attempt_id)` 关联关系；
  - `session_ref`：从投影或本地绑定中取得的不透明公共安全会话句柄；
  - `session_generation`：区分同一逻辑 worker 在重启或会话交接前后的原生会话代次（整数或不透明代次标记）；
  - `request_id` 与可选 `request_revision`：协作请求标识及其修订版本；
  - `turn_id` 与可选 `attempt_id`：受管 LoopX Turn 与具体执行尝试标识；
  - `todo_id`：关联的 LoopX Todo 标识。

贯穿 `locate`、续读请求与 `receipt` 的精确工作绑定一致性：

1. `locate` 在精确的 Goal 生命周期与 `target_agent_id` 下解析既有 host/Core 会话与工作尝试绑定，按每一条独立的 `(session_ref, session_generation, request_revision/turn_id/attempt_id)` 谱系返回对应的 `binding_ref` 以及 host 实测运行事实（`provider_id`、`model`、`workspace_ref`、`observed_at`、`host_observed_state`）。
2. 后续的 `timeline`、`search`、`read_slice` 及分页续读调用必须携带（或唯一解析到）该经核验的 `binding_ref`（或匹配的 `session_ref` + `session_generation`）；`worker_session_retrieval_context_v0` 与 `worker_session_retrieval_receipt_v0` 都必须回显同一组经核验的工作绑定字段，使调用方与验收方在 worker 重启进入新代次后仍能将证据精确归因到原始 `request_revision`、`turn_id`、`attempt_id` 与 `session_generation`。
3. 当可选或旧版 provider 对历史记录无法恢复完整的 `request_revision` 或 `attempt_id` 谱系时，必须保留已知字段并将未核验字段留空/省略（严禁凭名称或最近时间戳猜测），同时将 `coverage_state` 降级为 `partial` 或 `stale_index` 并附带明确的 `RetrievalReasonCode`。

类型化边界校验规则（失败即封闭拒绝，返回 `status=scope_rejected`）：

- 缺少作用域根、缺少 `caller_agent_id` 或目标选择器全为空时，封闭拒绝（`reason_code=missing_scope`）。
- 选择器之间存在跨 Goal、跨单元或跨会话代次不一致（包括续读游标内嵌的 `binding_ref` 或 `session_generation` 与当前请求作用域不一致）时，在调用任何 provider 之前封闭拒绝（`reason_code=cross_scope_mismatch`）。
- 路径形态或凭据形态的 `session_ref` / `binding_ref`（含路径分隔符、`..` 目录穿越段、带敏感参数的 URL 或内联凭据特征）在结构校验阶段直接拒绝（`reason_code=invalid_session_ref`）。

#### 2. 封闭类型化枚举

状态分类、来源标注、覆盖度与脱敏结果必须通过封闭类型化枚举与结构化字段表达，严禁使用临时子串黑名单或仅靠自然语言的启发式规则：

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
| `locate` | 在读取正文前先发现经核验的工作绑定、会话代次、工作谱系、来源类别与 host 实测状态 | 作用域（`goal_id`/`unit_scope_id`、`caller_agent_id`、目标选择器） | 候选绑定描述符（`binding_ref`、`session_ref`、`session_generation`、`request_id`、`request_revision`、`turn_id`、`attempt_id`、`role`、`provider_model`、`workspace_ref`、`observed_at`、`source_class`、`host_observed_state`、`coverage_state`、`uncertainty_reason`） |
| `timeline` | 在展开细节前先查看指定经核验绑定的 Turn 与步骤骨架 | 作用域（由 `binding_ref` 或 `session_ref` + `session_generation` 锁定）+ `limit`（封顶）+ 可选 `cursor`/`since`/`until` | 回显 `work_binding` + 有序紧凑条目（`turn_index`、`turn_id`、`event_ref`、`event_kind`、`status`、`duration_ms`、`compact_summary`）+ 绑定锁定的 `next_cursor` |
| `search` | 在经核验绑定或受限 worker 范围内定位工具报错、产物或结论片段 | 作用域 + `query` + 可选 facets/`event_kinds[]` + `limit` + `max_chars_per_hit` | 回显 `work_binding` + 有界摘要（`binding_ref`、`event_ref`、`turn_index`、`turn_id`、`event_kind`、`source_class`、`snippet`、`score_bucket`） |
| `read_slice` | 围绕已定位事件展开有界上下文窗口并确定性翻页 | 作用域（由 `binding_ref` 锁定）+ `event_ref` + `offset`/`cursor` + `max_chars` | 回显 `work_binding` + 严格受 `max_chars` 封顶并已脱敏的有序窗口切片 + 绑定锁定的续读游标（`next_offset` / `next_cursor`） |

#### 4. 双输出面契约

与 [`loopx/capabilities/context_providers/base.py`](../../../loopx/capabilities/context_providers/base.py) 中的 `ContextProviderRetrieval.public_packet()` 及 [`agent-turn-recall`](../../../loopx/capabilities/agent_turn_recall/README.md) 对齐，每次执行都将瞬时私有上下文与公共安全回执分离：

1. **瞬时私有上下文（`worker_session_retrieval_context_v0`）**——仅返回给已授权调用方用于本轮推理，绝不写入 LoopX 状态：

```json
{
  "schema_version": "worker_session_retrieval_context_v0",
  "advisory_only": true,
  "grants_new_action_authority": false,
  "replaces_independent_validator": false,
  "operation": "search",
  "source_class": "live_host_observation",
  "coverage_state": "complete",
  "scope": {
    "goal_id": "example-goal",
    "caller_agent_id": "peer-coordinator",
    "target_agent_id": "worker-alpha",
    "todo_id": "todo_123",
    "binding_ref": "bind_opaque_4c1e",
    "session_ref": "sess_opaque_9f2a",
    "session_generation": 2,
    "request_id": "req_07",
    "request_revision": 1,
    "turn_id": "turn_04",
    "attempt_id": "att_02"
  },
  "hits": [
    {
      "binding_ref": "bind_opaque_4c1e",
      "event_ref": "evt_0042",
      "turn_index": 4,
      "turn_id": "turn_04",
      "event_kind": "tool_error",
      "snippet": "Validation command exited with code 2 while parsing fixture header.",
      "truncated": false
    }
  ]
}
```

2. **公共安全回执（`worker_session_retrieval_receipt_v0`）**——可安全用于遥测、状态与测试，不暴露任何会话正文：

```json
{
  "schema_version": "worker_session_retrieval_receipt_v0",
  "ok": true,
  "status": "completed",
  "reason_code": "ok",
  "operation": "search",
  "provider_id": "workbench-session-store",
  "source_class": "live_host_observation",
  "coverage_state": "complete",
  "goal_id": "example-goal",
  "caller_agent_id": "peer-coordinator",
  "target_refs": {
    "target_agent_id": "worker-alpha",
    "todo_id": "todo_123",
    "binding_ref": "bind_opaque_4c1e",
    "session_ref": "sess_opaque_9f2a",
    "session_generation": 2,
    "request_id": "req_07",
    "request_revision": 1,
    "turn_id": "turn_04",
    "attempt_id": "att_02"
  },
  "result_count": 1,
  "truncated": false,
  "redaction_categories": [],
  "provider_call_count": 1,
  "latency_ms": 14,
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

### 命令与事件生命周期

显式区分机器强制约束与建议性语义：

| 维度 | 约束性质 | 机器规则 / 字段 | 触发或忽略时的后果 |
| --- | --- | --- | --- |
| 预览 vs. 实际读取 | **机器强制约束** | `execute_required_for_read: true`（需显式 `--execute`） | 默认 CLI 调用返回 `status=preview`、`reason_code=preview_only`、`provider_call_count=0` |
| 作用域、受众与句柄校验 | **机器强制约束** | `worker_session_scope_v0` 校验器 | 在调用 provider 前封闭拒绝（`status=scope_rejected`） |
| 歧义或缺失目标 | **机器强制约束** | `locate` 基数与可读性检查 | 返回明确的类型化不确定性（`multiple_bindings`、`target_not_found`、`target_unreadable`），绝不猜测 |
| 体积与脱敏上限 | **机器强制约束** | `max_items`、`max_chars` 与结构化脱敏 | 确定性截断并记录 `redaction_categories[]` |
| 零状态变更 / 零消耗 | **机器强制约束** | `writes_loopx_state=false`、`spends_quota=false` | 绝不修改 todo、lease、gate、mailbox 或 quota |
| 检索片段的使用 | **仅建议性参考** | `advisory_only=true`、`grants_new_action_authority=false`、`replaces_independent_validator=false` | 缺失或忽略检索结果绝不会阻塞合法的 LoopX 状态迁移，也不会触发 user gate |

建议的 preview-first CLI 接口：

```bash
# 1. 默认预览模式（校验作用域与 provider 就绪态；provider_call_count=0）
loopx --format json worker-session-retrieval locate \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --target-agent-id <worker-agent-id>

# 2. 执行 locate 获取锁定目标尝试与会话代次的经核验 binding_ref
loopx --format json worker-session-retrieval locate \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --target-agent-id <worker-agent-id> \
  --execute

# 3. 携带 locate 返回的 --binding-ref 执行有界只读检索与翻页续读
loopx --format json worker-session-retrieval timeline \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --binding-ref <opaque-binding-ref> \
  --limit 20 \
  --execute

loopx --format json worker-session-retrieval search \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --binding-ref <opaque-binding-ref> \
  --query "exit code" \
  --limit 10 \
  --execute

loopx --format json worker-session-retrieval read-slice \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --binding-ref <opaque-binding-ref> \
  --event-ref <event-ref> \
  --offset 0 \
  --max-chars 2000 \
  --execute
```

### Provider 与扩展契约

后端实现只读 `SessionRetrievalProvider` SPI：接收校验后的 `worker_session_scope_v0`、类型化操作与预算参数以及硬超时期限：

- **作用域与权限校验失败必须封闭拒绝**，严禁进入 provider。
- **Provider 临时故障、索引缺失或超时必须开放降级**（`status=degraded` 或 `provider_unavailable`，`coverage_state=provider_unavailable` 或 `stale_index`，空命中），确保基础协作与已准入执行永不等待历史索引。

三种候选 provider profile（核心契约不对任一实现设特权，且**同一 `(scope, source_class)` 路由下至多激活一个历史索引 provider**，避免两套检索规则在同一查询上并行竞争）：

1. **Workbench daemon / SQLite profile**：封装 daemon 显式 opt-in 的单元作用域会话存储、增量序号水位与支持 Unicode 子串匹配的紧凑轮次摘要（`local_indexed_history` + `live_host_observation`），不将 socket 凭据写入 LoopX 状态，且在未显式启用前保持既有 SQLite schema 原样不变。
2. **Host session 适配器 profile**：解析按 `(goal_id, agent_id, todo_id, binding_ref)` 键控的本地会话绑定，返回有界、脱敏片段（`live_host_observation`），不在公开输出中暴露本地路径。
3. **独立进程外部历史索引 profile（如 `packages/loopx-obelisk` / OpenViking，默认关闭）**：后续可通过**独立进程 CLI JSON / 协议边界**作为 `local_indexed_history` 或 `external_historical_recall` 来源类的 `SessionRetrievalProvider` 接入（绝不直接读取外部 `.obelisk` SQLite 文件，不共享表结构，也不将 AGPL-3.0 代码 vendor 进 LoopX，遵守 [`obelisk-session-evidence-provider-v0.zh-CN.md`](obelisk-session-evidence-provider-v0.zh-CN.md) §3 与 [`openviking_session_memory_adapter_v0`](../../reference/protocols/openviking-session-memory-adapter-v0.md)）。双方各自维护独立的 SQLite，仅统一 SPI 输入输出契约。无论接入哪一 provider，均由 LoopX 策略层统一强制把关 `worker_session_scope_v0`（Lead 查看 teammate 的权限绝不扩大为读取对方完整历史归档）、默认 preview-first、输出预算封顶（单条 420 字符、单次搜索 3.4k 字符、`read_slice` 上限 8k 字符）、脱敏、回执、基于 `session_ref` 的重复会话识别以及每种来源单一 provider 选路。

## 6. 备选方案与设计取舍

| 方案 | 按不变式评估 | 结论 |
| --- | --- | --- |
| **A. 独立 `worker-session-retrieval` capability + SPI** | 将调用方无关、跨角色的 worker 会话检索（`locate`/`timeline`/`search`/`read_slice`）与同 Agent Turn 准入记忆及 Core 事件台账清晰分离；保持 `loop_controller.py` 纯净。 | **本 RFC 采用** |
| **B. 复用 `agent-turn-recall`** | 会混淆 Turn 准入阶段的自动同 Agent 经验召回与面向 `request_id`/`session_ref`/`todo_id` 的交互式跨角色 worker 检查。 | 不作为主 owner（`agent-turn-recall` 继续保留同 Agent Replan 冷路径归属） |
| **C. 扩展 `evidence-log`** | 违背 `agent_scoped_evidence_ledger_v0` 的 `other_agent_event_stream_expanded=false` 契约，并把 Core 事件台账与外部 host 会话解析混为一谈。 | 拒绝 |
| **D. 要求通过 `fork session` 检查现场** | 在仅需只读排障时引入不对称的 COW 工作区、分支租约与结算对账开销。 | 拒绝用于只读检查；保留给真正的执行分支 |

## 7. 安全、隐私与兼容性

- **默认关闭对等性：** 未配置或未传 `--execute` 时，现有 Turn、quota、mailbox、supervisor 与 steward 路径行为完全不变（`provider_call_count=0`）。
- **鉴权与受众边界：** 调用方不能仅凭角色标签继承归档或跨 Goal 读取权；原始思维链、无关会话与其他受众的私有线程在 provider 边界即被排除。
- **公共/私有边界：** 公共回执（`worker_session_retrieval_receipt_v0`）只携带不透明引用、类型化枚举、计数、延迟与 `redaction_categories`。
- **封闭拒绝 vs. 开放降级：** 作用域/鉴权/句柄校验失败时封闭拒绝；provider 不可用或超时时开放降级为 `degraded` 并标注 `coverage_state`，防止阻塞活跃任务。

## 8. 迁移与回滚

本提案完全为增量且默认关闭。v0 不修改任何既有 schema、文件存储、SQLite 表或 CLI 默认行为。未来即使落地 Milestone M0/M1，回滚也只需关闭 opt-in provider 配置或卸载扩展，不留存任何失效的 LoopX 控制面状态。

## 9. 验证与验收

| 声明 | 测试或证据 | 要求结果 | 边界 / 排除项 |
| --- | --- | --- | --- |
| Preview-first 门禁 | 未带 `--execute` 调用 `search` 的 CLI/单元测试 | `status=preview`、`reason_code=preview_only`、`provider_call_count=0` | 不验证真实 host daemon 输出格式 |
| 封闭拒绝作用域与句柄校验 | 跨 Goal `todo_id`、缺失 scope、路径/凭据形态 `session_ref` / `binding_ref` 的负向测试 | 返回精确 `RetrievalReasonCode` 的 `scope_rejected`，零 provider 调用 | 作用域成员关系来自测试 fixture |
| 显式 `locate` 不确定性 | `multiple_bindings`、目标缺失、目标不可读负向测试 | 返回精确类型化不确定性，禁止按时间戳猜测 | 不证明未接入 host 的活性探测 |
| 跨会话代次精确工作绑定接续 | Worker 从 `session_generation=1`（`request_revision=1`、`turn_01`、`att_01`）重启至 `session_generation=2`（`att_02`）；调用方按本文档 CLI 调用链执行（`locate --execute` -> `timeline` / `search` / 分页 `read-slice --binding-ref <gen1-binding-ref> --execute`）并核对 `receipt.target_refs` | `locate` 返回区分代次的 `binding_ref` 并保留 `request_revision`/`turn_id`/`attempt_id`/`session_generation`；后续 CLI 读取通过 `--binding-ref` 稳定锁定代次 1；跨代游标或绑定混用封闭拒绝（`cross_scope_mismatch`）；旧数据源缺失谱系字段时显式降级为 `coverage_state=partial` | 依赖 host/Core binding owner 记录尝试与代次元数据 |
| Provider 故障开放降级 | 模拟 provider 超时 / 不可用错误 | `status=degraded` 或 `provider_unavailable`，显式 `coverage_state`，`spends_quota=false`，不产生 user gate | 不测量生产环境长尾延迟 |
| 脱敏与预算封顶 | 超大输出、含凭据与绝对路径的变异/负向测试 | 严格截断至 `max_chars`，敏感内容剥离，填充 `redaction_categories`，回执干净 | 结构化脱敏依赖 provider 按原始边界提交 |
| 非权威建议性边界 | 校验 `replaces_independent_validator=false` 与 M7 结算测试 | 检索结果绝不能满足 Turn 验证或 Todo 完成 | 端到端收益需在 §11 M2 独立验证 |
| RFC 治理与公共边界检查 | `python3 scripts/generate_rfc_status_index.py --check`、`python3 scripts/check_rfc_bilingual.py`、`python3 -m loopx.cli check`、`python3 examples/docs-governance-smoke.py` | 全部返回退出码 `0`，公共边界扫描干净 | 仅覆盖 RFC 文档与元数据 |

## 10. 运行契约

- **受控输入扫描与输出预算：** 检索在 warm 查询上绝不能全量重扫历史原始事件，也不得注入无上限的整条消息命中（例如 Obelisk `#39`/`#46` 的公开会话检索评测表明，单次返回 25–51k 字符的整条原始消息会使重试表现退化回无记忆基线）。Provider 必须将 `after_seq` 水位与单次事件扫描预算下推至存储层，在物化记录前先按索引候选集过滤，触及输入扫描上限时显式返回 `coverage_state=partial` 与续读信息，排除超大原始输出转储并折叠重复报错风暴，同时强制执行紧凑输出上限（如单条命中约 420 字符、单次搜索约 3.4k 字符、`read_slice` 默认 2k / 上限 8k 字符）。
- **默认关闭的存储零侵入：** 未显式启用前，provider 不得创建派生索引表、修改既有 host/Workbench SQLite schema，也不得注入主控提示词。
- **显式覆盖度降级与调用采纳率（uptake）度量：** 索引过期、积压未索引或历史谱系字段缺失时，必须上报 `coverage_state=partial`、`stale_index` 或 `unauthorized_source`，禁止用 `no_matches` 掩盖未覆盖事实。Milestone M2 端到端评估除重复死路率与 token/调用成本外，还须度量调用方的**主动检索率（uptake rate）**。
- **只读诊断：** 未来 Milestone M1 provider 必须提供无副作用的 `doctor` 检查，验证连通性与作用域隔离而不修改会话或消耗 quota。

### Workbench 手动检索候选实现

守护进程内置的 `workbench-session-store` 支持主控读取 Worker 和交接后回查。在守护进程设置 `LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` 后重启即可启用，改为 `0` 并重启可关闭。未设置时沿用 Hub 偏好，默认关闭。在已获授权的 Goal 主会话中，使用前一步返回的引用依次执行以下命令。

```sh
loopx-context session locate --scope workers
loopx-context session locate --scope workers --execute
loopx-context session timeline --binding-ref "$BINDING_REF" --execute
loopx-context session search --binding-ref "$BINDING_REF" --exit-code 1 --execute
loopx-context session read-slice --binding-ref "$BINDING_REF" --event-ref "$EVENT_REF" --offset 0 --max-chars 64 --execute
```

- 交接场景每次调用均指定 `--scope handover`。每次读取重新核验授权与快照上界。原生 `session REF operation` 保持独立鉴权，任一路拒绝后禁止换路重试。
- 时间线和搜索结果的每一条都带上目标、会话和事件引用。用同一条的 `binding_ref`（缺少时使用 `session_ref`）配合 `event_ref` 回读。单独按退出码搜索可直接定位工具。组合条件按整轮匹配，可能分别命中不同工具，需展开整轮核实关联。结果为零且回执为 `budget_truncated` 时，先缩小范围或继续追平索引，不能据此判定证据不存在。工具引用只返回该工具，即使同轮有多个退出码也须指向匹配工具。未知工具不返回内容。若 `read-slice` 返回 `partial` 和 `budget_truncated` 且尚无切片，保持授权引用和偏移不变，重复请求直至扫描完成。保持引用不变，按返回的 `next_offset` 续读至空值。固定快照的整轮输出过大时，部分切片的 `total_chars` 只统计保留的前缀。若 `next_offset` 为空且 `truncated` 为真，请改用单个工具引用读取省略的输出。显式正数预算只封顶、不抬底。实时输出发生变化时重新读取。
- 成功重跑仅供参考，关闭故障前须按当前版本复验。仍在运行、无关成功或缺少数值退出码都不能证明重跑成功。
- 开启后，Workbench 在派发、监督重试和返工实际启动时记录不透明绑定。请求对应派发任务，任务验收条件和提交提示的摘要标识请求版本。会话代次取启动时观测到的宿主会话标识的摘要，尚无原生标识时为本次启动单独分配代次。每次启动都有独立尝试 ID。这些标识只证明 Workbench 的派发关系，不能证明外部 Core 的执行尝试或后续原生会话恢复。
- 每页都携带 `locate` 返回的同一个 `binding_ref`。也可以用唯一匹配的 `session_ref` 与 `session_generation` 选择尝试。同一代次有多次尝试时加 `--attempt-id`。线程读取有歧义时返回 `multiple_bindings`。发现结果截断时用目标或 `--request-id` 缩小范围。选择器冲突、Goal 生命周期变化或引用超出快照时，须在读取内容前拒绝。
- 本地启动记录表只保存标识、摘要和模型元数据，随任务或线程级联删除。检索不追补过去的启动记录，无法核验的历史线程保持 `partial`。关闭功能保留已有本地记录。独立评测前保持自动检索关闭。

#### 同 Goal 的 Peer 检索

在 Workbench 将来源对话作为会话引用附到接收方的 Goal 对话。启用检索后，在接收方运行 `loopx-context session locate --scope peers --execute`，再用 `session search --scope peers --session-ref "$SESSION_REF" --query TEXT --execute` 搜索。每页都保留 Peer 作用域和已选的执行绑定。反向读取需独立授权，无需 Leader 或开启 Team 协作。

两边都必须有 Workbench 或 Core 维护的有效绑定，Goal 和非空实例 ID 必须一致。Goal 套接字验证读取方。只能读取直接引用的来源，沿用已有快照上界或实时指针语义。不会自动开放同级线程、前任、分叉或其他 Worker。生命周期变化后原 Peer 查询失效。只引用一条消息不授予整段会话的读取权。

#### 查询开销与覆盖范围

跨轮反复检索保留增量结构化索引。在授权范围内按字面词过滤摘要，再限制候选数。Workbench 不单独维护字符倒排表。助手回答中的“通过”等措辞不参与加分。遇到超出当前扫描窗口、已结束的短轮次，可以按序号直读，不推进历史索引水位。流式替换和长轮次仍按预算增量回放。部分覆盖时未命中不能证明历史中没有该证据。

## 11. 规范性交付计划

| 里程碑 | 交付行为 | 准入条件 | 退出证据 | 回滚路径 |
| --- | --- | --- | --- | --- |
| M0 | `loopx/capabilities/worker_session_retrieval/` 契约模块、封闭枚举、`worker_session_scope_v0` 校验器、预算/脱敏守卫、`SessionRetrievalProvider` SPI、确定性 fixture provider、preview-first CLI、catalog 注册（默认关闭） | 本 RFC 接受；第 12 节第 1、3 项决策完成 | 第 9 节全部确定性一致性与负向测试 + 薄公开 smoke 通过；`loopx check` 干净 | 回退新增模块与 catalog 注册；零状态迁移 |
| M1 | 首个真实本地 provider profile（Workbench daemon SQLite/FTS 适配器或 host session 适配器），带显式 opt-in 与只读 `doctor` | M0 通过；第 12 节第 2 项决策完成 | 集成测试与在线/历史覆盖度测试通过；实测延迟与扫描预算达标 | 关闭 opt-in provider 配置；对基线信箱/Turn 零影响 |
| M2 | 可选 controller/steward 建议性接入（透出 `session_ref` 发现提示与检索指引） | M1 通过；附带显式行为变更披露 | 按 [`controller-executor-unified-contract-v0.zh-CN.md`](controller-executor-unified-contract-v0.zh-CN.md) §11 完成端到端成本/结果量化验证 | 移除可选 prompt/投影提示 |

## 12. 待决事项

1. **Capability 放置与命名（M0 已定稿 — 选项 a）：** 在 [`loopx/capabilities/worker_session_retrieval/`](../../../loopx/capabilities/worker_session_retrieval/README.md) 下注册为顶层 `worker-session-retrieval` capability（`default_enabled=false`），以保持跨 controller、coordinator、supervisor 与 operator 的调用方中立性，同时让 `agent-turn-recall` 专注于同 Agent Turn 准入召回。
   - **决策负责人：** Capability 与协作模块维护者。
   - **备选项：** (a) 新建 `worker-session-retrieval` capability（M0 已采纳）；(b) 作为 `agent-turn-recall` 子命令/子表面；(c) 作为 `manager_context` 子表面。
   - **结论：** 里程碑 M0 采纳选项 (a)。
2. **首个真实 Provider 的打包位置（M1 前待决）：** 首个真实 provider 应放在 `apps/workbench` daemon 适配器 + 内置 LoopX 客户端桥接中，还是作为 `packages/` 下的独立可安装包分发？
   - **决策负责人：** Workbench 与扩展系统维护者。
   - **备选项：** (a) 内置本地适配器 + 扩展 profile；(b) 仅 `packages/` 独立扩展包。
   - **所需证据：** 对照 [`extensions.md`](../../reference/extensions.md) 完成依赖与打包评审；**M1** 前需定稿。
3. **共享不透明 `session_ref` 定位契约（M0 已定稿 — 选项 a）：** 统一标准化不透明 `session_ref` / `binding_ref` 校验辅助函数（`loopx/capabilities/worker_session_retrieval/handles.py` 中的 `validate_session_ref`、`validate_binding_ref`），使调用方无需按 host 路径转换即可直接传递信箱与运行时投影句柄，并在访问任何 provider 前 fail-closed 拒绝文件路径、URL、路径穿越、空白/控制字符与凭据形态。
   - **决策负责人：** 协作信箱与 session-runtime 负责人。
   - **备选项：** (a) 跨信箱与投影共享标准化 `session_ref` 句柄（M0 已采纳）；(b) 在 `locate` 阶段做按 host 的映射转换。
   - **结论：** 里程碑 M0 采纳选项 (a)。
4. **读取审计事件记录（M0 已定稿 — 选项 a）：** M0 阶段 `--execute` 检索默认保持完全瞬时，仅向调用方返回 `worker_session_retrieval_receipt_v0`（`writes_loopx_state=false`、`spends_quota=false`）；任何可选无正文审计事件留待 M1 结合轨迹卫生评估决定。
   - **决策负责人：** 控制面与轨迹卫生（trajectory-hygiene）负责人。
   - **备选项：** (a) 默认瞬时回执，仅在显式请求时记录审计事件（M0 已采纳）；(b) 始终追加 `session_retrieval_read`。
   - **结论：** 里程碑 M0 采纳选项 (a)。

---

## 附录 A：执行台账（非规范性）

里程碑 M0 已交付默认关闭的 `worker-session-retrieval` capability 契约、作用域/句柄/游标守卫、预算与脱敏守卫、`SessionRetrievalProvider` SPI、确定性 fixture provider 以及 preview-first CLI；M1–M2 尚未实现。未来按日期记录的检查点将存放在 [`ledger/README.md`](ledger/README.md)。

## 附录 B：决策日志

| 日期 | 决策 | 负责人 / 批准 | 备选方案 | 变更的规范章节 |
| --- | --- | --- | --- | --- |
| 2026-12-17 | 定稿第 12 节 M0 选项：(1a) 顶层 `worker-session-retrieval` capability、(3a) 标准化不透明 `session_ref` / `binding_ref` 校验器、(4a) 默认瞬时 `worker_session_retrieval_receipt_v0` 回执。 | Capability 与协作模块维护者 | 1b/1c、3b、4b | §1、§11（M0）、§12 |

## 附录 C：证据登记表

| 证据 ID | 声明 | 基线 / 环境 | 产物或命令 | 结果 | 隐私 / 有效性边界 |
| --- | --- | --- | --- | --- | --- |
| — | 尚无已记录的实现证据（`Proposal`）。 | `195b69f19` | — | — | — |

## 附录 D：被拒绝或被替代的备选方案

- **复用 `evidence-log`（`agent_scoped_evidence_ledger_v0`）：** 已被拒绝，因为 `evidence-log` 明确保证 `other_agent_event_stream_expanded=false`，且作用域仅限于 Core 自身公共安全的 rollout/run-history 台账。若重新考虑该方案，需先修改 Core 台账隐私保证。
- **要求通过 `fork session` 检查 worker 现场：** 已被拒绝用于只读排查，因为当调用方只需有界回读时，COW 工作区隔离、分支租约与结算对账会引入不成比例的运行复杂度。

## 附录 E：事件与审阅教训

不适用：基于 `195b69f19` 的初始提案。
