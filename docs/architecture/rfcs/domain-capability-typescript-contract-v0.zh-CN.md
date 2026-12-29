# RFC：基于 10% 状态微内核的统一 TypeScript DomainCapability 契约与 DSH/Cordis 生态互通设计（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** 部分实现；本切片已落地统一 TypeScript `DomainCapability` 核心契约、`DomainPackManifest` 收敛合一、常驻 `effect_runtime` 清单校验桥接，以及 6 个真实内置能力（`issue_fix`、`pr_review_queue`、`material_lifecycle`、`explore_scientific`、`periodic_report`、`goal_capability_organization`）的迁移收敛；存量 Python `loopx/capabilities/*` 目录元数据消费者按阶段增量对齐
- **作者 / 负责人：** 控制面架构维护者与领域能力维护者
- **创建：** 2026-12-12
- **最近规范修订：** 2026-12-12
- **实现基线：** `750cbbb6160f4f0e17df24f4595ec52e2419a8fe`
- **相关契约：** [Verify Tree](verify-tree-v0.zh-CN.md)、[TypeScript 控制面迁移](typescript-control-plane-migration-v0.zh-CN.md)、[Target/Yardstick/Stride 决策](target-yardstick-stride-decisions-v0.zh-CN.md)、[长程评测研究计划](long-horizon-harness-benchmark-research-program-v0.zh-CN.md)、[总路线](loopx-overall-roadmap-v0.zh-CN.md)、[Domain Capability Packs](../../product/domain-capability-packs.md)、[扩展与能力参考](../../reference/extensions.md)
- **语言镜像：** [English](domain-capability-typescript-contract-v0.md)（语义镜像）

## 文档地图与维护契约

第 1–10 节定义长期有效的设计与验收契约，第 11 节定义规范交付里程碑，第 12 节记录未决决策。附录 A–D 记录非规范性的执行台账索引、决策日志、证据登记表与已拒绝备选方案。合入即代表本 RFC 成为可认领的架构设计基线；具体交付成熟度与默认行为变更仍由实证代码与验收表独立裁决。中英文版本在所有规范章节保持严格语义同步。

---

## 1. 决策摘要

在 LoopX **10% 状态微内核（State Microkernel）** 之上，于 `loopx/control_plane/domain_pack/` 内确立统一的 TypeScript **`DomainCapability`** 通用契约，打通外围 `DomainPackManifest` 安全打包壳与内部 TypeScript 领域能力／科学算子执行层：

1. **直接与 `domain_pack/manifest.ts` 收敛合一（绝不叠第 4 套空壳目录）。** 在 `loopx/control_plane/domain_pack/` 内统一运行期 `DomainCapabilityDefinition` 与外围安装／BYOC 安全清单 `DomainPackManifest`（`loopx_domain_pack_manifest_v0`），支持从已注册的 TS `DomainCapability` 确定性派生并校验 `DomainPackCapabilityDecl[]`，终结 Python 目录、扁平 opcode 表与冷启动 CLI 胶水三处割裂。
2. **标准化领域翻译四大切面，同时将 100% 控制权威留在 10% 状态微内核。** 每个 `DomainCapabilityDefinition` 统一表达四条标准切面：（a）紧凑、指纹去重的 `DomainState` 状态边界声明；（b）纯函数／有界算子与面向微内核四类通用原语（`advancement_task`、`continuous_monitor`、`user_gate`、`no_followup`）的非越权转移提案 `KernelTransitionProposal`；（c）声明式挂载 `AcceptanceTree`（`GateNode` M1 行为前置门禁 + `MetricNode` 保优棘轮）与四大非神经科学算子（`scoped_yardstick_fidelity`、`counterfactual_continuation`、`checkpoint_ratchet` / `trajectory_plateau`、`evolutionary_population`）；（d）只读前台状态投影与有界 `AgentContextProvider` 上下文注入。
3. **系统借鉴 `@deepseek-ai/cordis`（`dsh-loopx-plugin`）声明式依赖与确定性卸载机制，坚决拒绝进程内共享可变内核 `Context` 与 Core 外部依赖耦合。** 以纯 TypeScript 原语吸收 Cordis 的声明式 `inject` 依赖向量、未配置零打扰默认关闭、确定性 `dispose` 作用域生命周期以及 `host`/`client` 双表面隔离；同时严禁向领域插件暴露可直接改写内核状态的共享可变 `ctx`（捍卫 `SYS-1`–`SYS-4`），且绝不将 `@deepseek-ai/*` 预发布包引入 LoopX Core。
4. **严格正交区分 `DomainCapability` 与 `HostHarnessCapabilities`。** `HostHarnessCapabilities` 负责跨宿主会话与执行环适配（`BoundaryCLI`、`OrchestratedApp`、`InTree`，覆盖 Codex、Claude Code、Antigravity、Pi、DSH）；`DomainCapability` 负责与宿主无关的垂域状态演化、科学算子与工作流翻译，在任意宿主上语义完全一致。
5. **通过真实内置能力收敛兑现胶水净删减。** 自底向上将 6 个真实内置能力（`issue_fix`、`pr_review_queue`、`material_lifecycle`、`explore_scientific`、`periodic_report`、`goal_capability_organization`）收敛迁入该 TS 通用契约，净删 `effect_runtime_handlers.ts` 中散落的手写能力 opcode 绑定，以及 `domain_pack_manifest.py` 与 `manifest.ts` 中逐次冷启动 `node manifest.ts --action` 子进程的重复胶水。本 RFC 不授予任何新的 Goal、合并、外部写入或自动启动权限。

## 2. 问题与动机

在 LoopX W1 架构主线（`10% 状态微内核 × Domain Capability & AcceptanceTree`）中，`AcceptanceTree` 已完成静态治理树、Goal 验收标准与定量指标攀升曲线的三合一收敛；但另一半 **`DomainCapability` 的 TypeScript 通用表达** 仍处于三处割裂状态：

1. **外围清单壳缺少运行期语义（`loopx/control_plane/domain_pack/manifest.ts`）。** `DomainPackManifest`（`loopx_domain_pack_manifest_v0`）与 `packages/loopx-domain-pack-reference` 仅定义了安装包摘要、VerifyTree 绑定与 `LOOPX_BYOC_ZERO_EGRESS=1` 零外联资格校验，参考包仍是 Python wheel 包裹的玩具数组样例（`[3, 4, 6]`），且 `loopx/control_plane/domain_pack_manifest.py` 每次校验都通过 `subprocess.run` 冷启动全新 Node 进程。
2. **59 个扁平 TypeScript 策略模块靠手写字符串 opcode 散装挂载（`loopx/control_plane/capabilities/*.ts` + `effect_runtime_handlers.ts`）。** 仓内真实高频能力——包括 `issue_fix`（`issue_fix_monitor_reconciliation.ts`）、`pr_review_queue`（`pr_review_order.ts`、`pr_review_approval_closeout.ts`）、`material_lifecycle`（`material_wave_ranking.ts`）以及耦合四大非神经科学算子的 `explore` / `benchmark_toolkit`（`yardstick_fidelity.ts`、`counterfactual_continuation.ts`、`checkpoint_ratchet.ts` / `trajectory_plateau.ts`、`evolutionary_search.ts` / `stage_methodology_operator.ts`）——全部以零散字符串字面量逐条手写进 `effect_runtime_handlers.ts` 的大 `Map` 中，而能力目录注册仍在 Python（`loopx/capabilities/catalog.py`、`loopx/domain_packs/*.py`）。缺少统一 TS 契约来机械校验非越权边界、统一输出微内核转移提案，或声明与 `AcceptanceTree` 及科学算子的组合关系。
3. **`dsh-loopx-plugin`（`@deepseek-ai/cordis`）插件生态尚未做系统取舍与互通定界。** `packages/dsh-loopx-plugin` 基于 Cordis 的 `inject` 服务声明、`apply(ctx)` + `ctx.effect` 确定性清理、`cordis.patch.yml` 声明式装配树与 `host`/`client` 双表面导出实现了 DSH 宿主接入与 L1 影子观测器（`dsh-session-events`）。若不明确界定哪些生态机制值得吸收或桥接互通、哪些共享可变上下文模式必须拒绝，后续极易出现宿主插件重复实现领域状态机或破坏微内核 CAS 权威的架构退化。

### 不变量

- **I1 —— 微内核单一权威（`SYS-1`、`SYS-2`、`SYS-3`）：** 唯有 10% 状态微内核（`AuthorityStore` CAS 事务、带 `lease_epoch` 围栏的 `task_lease_v0`、配额准入、`Owner Gate` 与单次幂等 `Turn` 结算）拥有 `Goal` 与 `Todo` 生命周期写权限。`DomainCapability` 绝不直接改写内核存储，也绝不自行签发执行、Goal 或合入权限。
- **I2 —— 机械式非越权门禁（`SYS-4`、`SYS-6`）：** 每个领域能力算子输出与转移提案批次在跨出运行期边界前均须通过 `assertNonEscalatingCapabilityOutput` fail-closed 校验，一旦携带受禁内核特权键（`should_run`、`normal_delivery_allowed`、`lease_granted`、`gate_override`、`admin_bypass`、`execution_authorized`）或 `grants_goal_authority: true` / `grants_merge_authority: true` 立即拒绝。
- **I3 —— 垂域能力轴与宿主适配轴严格正交：** `DomainCapability` 实现不导入任何特定宿主会话驱动（Codex、Claude Code、Antigravity、DSH）；宿主插件（`packages/dsh-loopx-plugin`、`loopx/hosts/*`）也不内嵌第二套垂域评分或状态转移真值。
- **I4 —— LoopX Core 零第三方运行时依赖：** `loopx/control_plane/` 在标准 Node.js 24（`--experimental-strip-types`）上零外部 npm 运行时依赖直跑，绝不引入 `@deepseek-ai/*` 预发布包。
- **I5 —— 只读投影纯净性（`SYS-5`、`SYS-6`）：** 前台投影显式声明并强制校验 `writes_source_state: false`、`creates_parallel_state_machine: false` 与 `external_writes_performed: false`，剔除原始日志、凭据与本机私有路径。

## 3. 范围与非目标

### 范围内

- 对比审计 `@deepseek-ai/cordis`（`dsh-loopx-plugin`）及同类 TypeScript 插件机制与 LoopX 10% 状态微内核的吸收、互通与拒绝边界。
- 在 `loopx/control_plane/domain_pack/capability_contract.ts` 落地统一的 TypeScript `DomainCapability` 通用契约，并与 `DomainPackManifest`（`manifest.ts`）、`AgentContextProvider`（`agent_context.ts`）、`AcceptanceTree` 及四大非神经科学算子收敛打通。
- 在 `loopx/control_plane/domain_pack/builtin_capabilities.ts` 自底向上收敛 6 个真实内置能力（覆盖 `issue_fix`、`pr_review_queue`、`material_lifecycle`、`explore_scientific`、`periodic_report`、`goal_capability_organization` 四大异构类别）。
- 用注册表驱动挂载替代 `effect_runtime_handlers.ts` 中散落的手写能力 opcode，并切掉 `domain_pack_manifest.py` 与 `manifest.ts` 的逐次冷启动 Node 子进程 CLI 胶水。

### 非目标

- 不将 `Todo` 认领／租约、配额准入、`Turn` 结算或 `Owner Gate` 裁决下沉到领域插件。
- 不将 `HostHarnessCapabilities`（`loopx/hosts/*`、`packages/dsh-loopx-plugin` Driver/GoalBar）混入 `DomainCapability`。
- 不向仓库根 `package.json` 或 `loopx/control_plane/` 引入 `@deepseek-ai/cordis` 或 `@deepseek-ai/dsh` 依赖。
- 不破坏现有 Python CLI 命令入口（`loopx capability list`、`loopx issue-fix`、`loopx pr-review`、`loopx explore`）或既有 `effect_runtime` RPC 方法名的向后兼容性。

## 4. 现行系统契约

在实现基线 `750cbbb6160f4f0e17df24f4595ec52e2419a8fe` 上：

- **外围 DomainPack 清单校验（`loopx/control_plane/domain_pack/manifest.ts` 与 `external_event_ledger.ts`）：** 校验 `loopx_domain_pack_manifest_v0` 清单（含 `operator | verifier | adapter | connector` 四类 `DomainPackCapabilityDecl`、`verify_tree_pack`、`external_event_ledger`、`byoc_policy` 与 `authority_policy`）并签发 `loopx_domain_pack_qualification_v0` 回执。Python 侧 `loopx/control_plane/domain_pack_manifest.py` 每次调用均通过 `subprocess.run` 冷启动 `node --experimental-strip-types manifest.ts --action validate|qualify`。
- **控制面能力策略模块（`loopx/control_plane/capabilities/*.ts`）：** 59 个 TypeScript 文件实现了确定性垂域归约器与科学方法论算子（涵盖 `issue_fix_monitor_reconciliation.ts`、`pr_review_order.ts`、`pr_review_approval_closeout.ts`、`material_wave_ranking.ts`、`periodic_report_progress.ts`、`goal_capability_organization.ts`、`yardstick_fidelity.ts`、`counterfactual_continuation.ts`、`checkpoint_ratchet.ts`、`trajectory_plateau.ts`、`evolutionary_search.ts`、`stage_methodology_operator.ts` 等），由 `effect_runtime_handlers.ts` 逐条手写绑定。
- **协调器生命周期上下文钩子（`loopx/control_plane/agent_context.ts`）：** `projectAgentContext` 在进程内执行 `AgentContextProvider`（`before_plan`、`before_delegate`、`after_delegate_result`），严格限制单条 `2,048` 字节、整包 `3,072` 字节且固定 `authority: "guidance_only"`。
- **DSH 插件（`packages/dsh-loopx-plugin`）：** 基于 `@deepseek-ai/cordis` 提供四个解耦表面（`loopx-goalbar` Host + `./client` Web 面板、`loopx-init-command`、`loopx-driver` 以及默认关闭的 L1 影子观测器 `loopx-shadow-observer` / `dsh-session-events`）。

## 5. 拟议架构

### 所有权与权限边界

`loopx/control_plane/domain_pack/` 成为同时统领 **静态 DomainPack 清单资格校验**（`manifest.ts`）与 **运行期 `DomainCapability` 语义契约、转移提案门禁及内置能力注册表**（`capability_contract.ts`、`builtin_capabilities.ts`、`index.ts`）的单一 TypeScript 权威。

运行期四层职责边界严格固化如下：

| 层级 | 单一 Owner | 拥有什么 | 明确禁止越权的边界 |
| --- | --- | --- | --- |
| **10% 状态微内核** | `AuthorityStore`、`todos/`、`quota/`、`turn_driver/`、`goals/acceptance_authority.ts` | `Goal`/`Todo` 真值、带 `lease_epoch` 的 `task_lease_v0`、配额与扣费、`Owner Gate`、单次幂等 `Turn` 结算 | 任何特定业务的 GitHub PR、素材波次或实验指标启发式 |
| **`DomainCapability`** | `loopx/control_plane/domain_pack/` + `capabilities/` 垂域算子 | 紧凑 `DomainState` 归约、类型化 `KernelTransitionProposal` 提案生成、`AcceptanceTree` 与四大科学算子挂载、只读前台投影 | 直接写内核存储、绕过租约／门禁、保存凭据、直接做不可重放裸外部 I/O |
| **Provider / Extension** | `loopx/extensions/*`、`packages/*` | 可替换外部读取、带远端回读回执的受控外部写入、安装／启停／`doctor` 生命周期 | 领域状态转移策略、Goal/Todo 所有权 |
| **Host Harness 适配层** | `loopx/hosts/*`、`packages/dsh-loopx-plugin` | 宿主会话传输、回合边界唤醒、`KeepRaw`/`FoldToReceipt` 宿主钩子、回环 UI 嵌入 | 领域策略真值、第二套并行 Goal/Todo 状态 |

### 状态模型与通用契约 Schema

`capability_contract.ts` 定义 `DOMAIN_CAPABILITY_CONTRACT_SCHEMA_VERSION = "loopx_domain_capability_contract_v0"`，包含声明式 `inject` 元数据与四条标准切面：

1. **身份标识、`DomainPack` 对齐与声明式 `inject`：**
   - `capability_id`、`pack_id`、`version`、`title`、`kind`（复用 `DomainPackCapabilityKind`：`"operator" | "verifier" | "adapter" | "connector"`）、`entrypoint`（采用与 `DomainPackCapabilityDecl` 完全一致的安全相对路径规则）、`autonomy_ceiling`（`"suggest_only" | "advisory" | "delivery"`）、`side_effect`（`DomainPackSideEffectMode`）、`requires_network: boolean`。
   - `inject`: `{ readonly runtime_capabilities: readonly string[]; readonly scientific_operators: readonly ScientificOperatorId[]; readonly context_phases: readonly AgentContextPhase[] }` —— 纯声明式依赖向量；当前置条件未就绪时保持安静不激活。
2. **切面 1 —— 紧凑 `DomainState` 规范（`domain_state`）：**
   - 声明 `stream_ids`、`stable_key_fields`、`idempotency_fingerprint_field` 以及强制合并全局黑名单的 `forbidden_fields`（禁止原始报文、凭据、本机绝对路径以及 `claimed_by`/`task_lease`/`quota` 等微内核所有权字段混入垂域状态）。
3. **切面 2 —— 算子操作与非越权微内核转移提案（`operations` 与 `propose_transitions`）：**
   - 每个 `DomainCapabilityOperation` 绑定 `effect_runtime` `opcode`、`side_effect` 与纯函数／有界 `handler`。
   - `propose_transitions` 将领域计算结果翻译为有界提案包（`loopx_domain_transition_batch_v0`），其中每条 `KernelTransitionProposal` 严格收敛到微内核四类原语：
     - `advancement_task`（提议有界推进任务 `todo_item_v0`，含 `action_kind`、`target_key`、`required_write_scopes`、`required_capabilities`）；
     - `continuous_monitor`（提议幂等分组或目标监控任务，含 `target_key`、`cadence`、`result_hash`、`material_change`、`monitor_operation: "add" | "observe" | "reactivate" | "complete" | "unchanged"`）；
     - `user_gate`（提议需人类拍板的门禁，含 `decision_scope`、`blocking_reason`、`verification_check`）；
     - `no_followup`（提议终态收口或无变化静默保持，含 `reason_code`、`evidence_summary`）。
   - 所有算子输出与提案批次均由 `assertNonEscalatingCapabilityOutput` 强制锁定 `grants_goal_authority: false`、`grants_merge_authority: false` 与 `grants_execution_authority: false`。
4. **切面 3 —— `AcceptanceTree` 与四大非神经科学算子挂载（`scientific_operators` 与 `acceptance_tree_binding`）：**
   - 一等公民类型化挂载四大非神经科学算子（及 `stage_methodology_operator.ts` 配套阶段算子）：
     1. `scoped_yardstick_fidelity`（`yardstick_fidelity.ts`）：快速代理指标与求解器隔离权威标尺之间的多点秩相关（Kendall $\tau_b$、Spearman $\rho$）与前沿偏置悬崖（frontier bias cliff）检测；
     2. `counterfactual_continuation`（`counterfactual_continuation.ts`）：同一冻结检查点隔离工作区反事实分叉评估 $\tau_B(s; a, a_0, \pi)$、防未来泄漏校验与五维完整边际成本核算；
     3. `checkpoint_ratchet`（`checkpoint_ratchet.ts` + `trajectory_plateau.ts`）：自校准平台期元算子、Git 树内容寻址保优棘轮（incumbent ratchet）与死胡同排除台账；
     4. `evolutionary_population`（`evolutionary_search.ts` + `stage_methodology_operator.ts`）：机制岛屿精英选择、正交机制交叉配对与 Goodhart 代理指标隔离检疫。
   - `acceptance_tree_binding` 声明领域正确性门禁与定量指标如何映射至 `AcceptanceTree`（`GateNode` M1 硬前置约束与 `MetricNode` 棘轮），严格遵守 `SYS-9` 不对称演化与 `Owner Gate` 规则。
5. **切面 4 —— 只读前台投影与协调器上下文贡献（`project_frontstage` 与 `context_providers`）：**
   - `project_frontstage` 输出 `DomainFrontstageProjection`（`loopx_domain_frontstage_projection_v0`），强制固化 `writes_source_state: false`、`creates_parallel_state_machine: false`、`external_reads_performed: false`、`external_writes_performed: false`。
   - `context_providers` 直接复用 `AgentContextProvider[]` 接入 `projectAgentContext`（`agent_context.ts`）。

### 命令与生命周期流转

1. **注册期与编译期校验：** `createDomainCapabilityRegistry(capabilities)` 校验 `capability_id` 与 `opcode` 全局唯一性、安全相对路径 `entrypoint`、科学算子引用合法性，并通过 `synthesizeDomainPackCapabilities` 与 `validateDomainPackManifest` 做双向结构一致性校验。
2. **受保护的 `effect_runtime` 统一分发：** `createEffectHandlersFromDomainCapabilities(registry)` 自动挂载全部能力 `operations` 以及标准内省／翻译接口（`domain_capability.catalog`、`domain_capability.propose_transitions`、`domain_capability.project_frontstage`、`domain_pack.manifest.validate`、`domain_pack.manifest.qualify`），每次调用返回前自动执行非越权门禁。
3. **确定性作用域卸载：** `activateDomainCapabilityScope(registry, { capabilityIds, availableRuntimeCapabilities })` 对 `inject.runtime_capabilities` 执行 fail-closed 预检（缺前置能力时返回未激活原因码而非半残运行），并返回按后进先出（LIFO）逆序执行清理的 `dispose()` 句柄。

### Provider / 扩展契约与 DSH 双向薄桥互通

`packages/dsh-loopx-plugin` 与 `DomainCapability` 通过两条单向薄桥互通，绝不共享可变内存状态：

- **宿主事件 -> 垂域观测（`dsh-session-events`）：** `dsh-loopx-plugin/observer` 只读订阅 Cordis `session/*` 事件，落盘公开安全的 `reliability_observer_envelope_v0` NDJSON（`outbound_endpoints: []`、`observation_entered_worker_context: false`、`observation_entered_scheduler_inputs: false`），供 LoopX 领域能力作为外部事实源消费。
- **垂域投影 -> 宿主客户端（`GoalBar` / Workbench）：** `dsh-loopx-plugin` 通过固定参数 CLI 或回环只读投影读取 `DomainCapability` 的前台视图与回执，不在宿主插件内复制领域状态转移规则。

## 6. 备选方案与生态取舍：DSH / Cordis 插件生态深度对比

对照不变量 `I1`–`I5`，我们对 `@deepseek-ai/cordis`（`4.1.0`，驱动 `packages/dsh-loopx-plugin` 及 Koishi 系 TS 插件树）、VS Code Extension Host 与 MCP 模式进行了逐项评估与取舍：

| DSH / `@deepseek-ai/cordis` 机制 | 生态优势 | LoopX W1 取舍结论 | 架构依据与边界 |
| --- | --- | --- | --- |
| 声明式依赖数组（`export const inject = [...]`） | 防止前置服务未就绪时抢跑；依赖拓扑可静态审计 | **借鉴吸收（纯 TS 元数据）** | 在 `DomainCapabilityDefinition` 中表达为 `inject: { runtime_capabilities, scientific_operators, context_phases }`，前置缺失时保持零副作用静默 |
| 作用域副作用与确定性卸载（`ctx.effect(() => () => dispose())`） | 热停用或模块重载时不留僵尸定时器、不拖垮宿主 | **借鉴吸收（纯可释放作用域）** | 通过 `activateDomainCapabilityScope()` 提供 LIFO `dispose()` 清理句柄，仅管理运行期临时钩子，不触碰持久化权威 |
| 声明式多行装配（`cordis.patch.yml`）与默认关闭子入口（`./observer`） | 将只读 L1 观测器与主动驱动器物理隔离（`observer.ts` 无法调用 `agent.send`） | **借鉴并互通** | 对应 `DomainCapability` 三档自主权上限（`suggest_only` / `advisory` / `delivery`）与 `DomainPackManifest` 能力表 |
| `host` + `client` 双入口导出、独立 `tsconfig` 与传输白名单（`goalbar/protocol.ts`） | 同一版本化包交付后端与前端槽位，同时防止 Node/凭据打进浏览器包 | **借鉴并互通** | 将后端 `operations` 与浏览器安全的 `project_frontstage`（`writes_source_state: false`）及零 `node:*` 科学算子严格分离 |
| 进程内共享可变 `Context`（`ctx`）服务图与事件总线原地改写 | 单进程聊天机器人插件开发便捷 | **在内核态坚决拒绝（捍卫 `I1`、`I2`）** | 直接违反 `SYS-1`–`SYS-3`：共享可变 `ctx` 会绕过 `AuthorityStore` CAS 版本校验、`lease_epoch` 租约围栏与单次 `Turn` 结算 |
| 在 Core 内直接依赖 `@deepseek-ai/cordis` / `@deepseek-ai/dsh`（`0.2.2-rc.*`） | DSH 单一宿主内免胶水 | **在 Core 坚决拒绝（捍卫 `I4`）；保留于 `packages/dsh-loopx-plugin`** | LoopX Core 必须保持宿主中立与零第三方 npm 运行时依赖，平等服务 Codex、Claude Code、Antigravity、Pi 与 DSH |
| 在 `capabilities/`、`domain_packs/`、`extensions/` 之外新建第 4 套 `plugins/` 目录 | 表面上类似传统插件目录 | **坚决拒绝（微内核减法门禁）** | 制造第 4 套空壳包装；直接在 `loopx/control_plane/domain_pack/` 合一即可打通外围安全清单与内部 TS 执行契约 |

## 7. 安全、隐私与兼容性

- **默认关闭与存量协议 100% 兼容：** 既有 `effect_runtime` 方法名（`capabilities.issue_fix.monitor_reconciliation.plan`、`capabilities.pr_review.*`、`material_lifecycle.plan_wave_rerank`、`capabilities.periodic_report.*`、`explore.*.evaluate`、`methodology.operators.*`）保持请求／响应 JSON 形状完全不变，同时自动接入非越权输出门禁。未启用的能力零上下文开销、零状态写入。
- **权限上限锁死：** `DomainCapability` 在注册期强制 `grants_goal_authority: false` 与 `grants_merge_authority: false`，在运行期强制校验 `grants_execution_authority: false`。声明 `external_gated` 的能力在 `DomainPackManifest` 中继续强制要求 `require_explicit_owner_gate_for_external_writes: true`。
- **公私数据边界：** `DomainState` 规范与 `project_frontstage` 守卫禁止原始载荷、凭据与 `local_path` 本机路径字段，与 `manifest.ts` 的 `findForbiddenLocalPathKey` 及 `decision_context_hook.ts` 的 `FORBIDDEN_PRIVATE_KEYS` 完全对齐。

## 8. 迁移与回滚

1. **自底向上真实能力收敛（本切片）：** 在 `loopx/control_plane/domain_pack/builtin_capabilities.ts` 将 6 个跨四类异构场景的真实内置能力（`issue_fix`、`pr_review_queue`、`material_lifecycle`、挂载四大非神经科学算子的 `explore_scientific`、`periodic_report`、`goal_capability_organization`）表达为统一 `DomainCapabilityDefinition`；在 `effect_runtime_handlers.ts` 通过 `createBuiltinDomainCapabilityEffectHandlers()` 统一挂载全部能力算子与 `domain_pack.manifest.{validate,qualify}`；并将 `loopx/control_plane/domain_pack_manifest.py` 从逐次 `subprocess.run(["node", ...])` 冷启动切换至常驻 `effect_runtime_result`，净删 `manifest.ts` 尾部冗余的 `runCli` 胶水。
2. **Python 目录增量对齐（后续切片）：** `loopx/capabilities/catalog.py` 剩余纯元数据项可渐进从 `domain_capability.catalog` 派生或交叉校验，不破坏 `loopx capability list`。
3. **回滚路径：** 纯 TypeScript 控制面与传输适配层收敛重构，零持久化 `AuthorityStore` 格式变更，单笔提交即可无损回滚。

## 9. 验证与验收

| 验收主张 | 测试或证据 | 要求结果 | 边界与排除范围 |
| --- | --- | --- | --- |
| `DomainCapabilityRegistry` 强制唯一 ID/opcode、安全相对路径并无损合成 `DomainPackManifest`（`loopx_domain_pack_manifest_v0`） | `node --experimental-strip-types --test tests/control_plane_ts/domain_capability_contract.test.ts` | 全部内置包合成的 `DomainPackManifest` 均通过 `validateDomainPackManifest`（`ok: true, violations: []`），重复／路径穿越／越权声明均被拒绝 | 确定性 TS 单测一致性 |
| 机械式非越权门禁拦截携带受禁内核特权键的算子输出或转移提案 | `tests/control_plane_ts/domain_capability_contract.test.ts` | 夹带 `should_run`、`lease_granted`、`gate_override`、`admin_bypass` 或 `execution_authorized` 时以 `EffectRuntimeRequestError` fail-closed 拒绝 | 证明 RPC 出口处 `I1`/`I2` 边界 |
| 异构真实内置能力（`issue_fix`、`pr_review_queue`、`material_lifecycle`、含四大非神经科学算子的 `explore_scientific`）执行并翻译为 `KernelTransitionProposal` 与只读 `DomainFrontstageProjection` | `tests/control_plane_ts/domain_capability_contract.test.ts` + `tests/control_plane_ts/material_wave_ranking.test.ts` | 既有 opcode 100% 协议兼容，且验证 `continuous_monitor` / `user_gate` / `advancement_task` / `no_followup` 提案与 `writes_source_state: false` 只读投影 | 覆盖四大异构家族共 6 个真实内置能力 |
| Python `domain_pack_manifest.py` 通过常驻 `effect_runtime` 完成清单校验与资格认证，净删冷启动 CLI 胶水 | `uv run --extra test python -m pytest -q tests/control_plane/test_domain_pack_manifest_adapter.py` | 往返校验、实时 BYOC 零外联探针、OS 守卫未就绪 fail-closed 与 `local_path` 泄漏拦截全部通过 | 本机回环 `effect_runtime` 守护进程路径 |
| 双语 RFC 与状态索引完整性 | `scripts/check_rfc_bilingual.py` 与 `scripts/generate_rfc_status_index.py --check` | 退出码 `0`，中英文章节与 `STATUS.md` / `STATUS.zh-CN.md` 同步 | 结构对齐；正文语义等价由评审把关 |

## 10. 运维契约

- **可观测性：** `domain_capability.catalog` 输出所有已注册内置能力的确定性公开安全描述（含绑定 opcodes、挂载的科学算子、`AcceptanceTree` 角色与合成的 `DomainPackManifest` 摘要）。
- **类型化错误：** 非法输入、未知能力 ID、缺失注入前置或非越权违规均抛出不回显敏感值的 `EffectRuntimeRequestError`。
- **容量上限：** 单次提案批次上限 `<= 64` 条、前台投影摘要上限 `<= 16,384` UTF-8 字节、协调器上下文单条贡献上限 `<= 2,048` UTF-8 字节（复用 `agent_context.ts`）。

## 11. 规范交付里程碑

| 里程碑 | 交付行为 | 准入条件 | 退出证据 | 回滚方式 |
| --- | --- | --- | --- | --- |
| M0 | 在 `loopx/control_plane/domain_pack/` 落地统一 TS `DomainCapability` 契约、DSH/Cordis 对比双语 RFC、6 个真实内置能力（含四大非神经科学算子）收敛、`effect_runtime_handlers.ts` 注册表驱动挂载及 `domain_pack_manifest.py` 常驻 `effect_runtime` 切换 | W1 架构范围确认及基线 `750cbbb6160f4` | `domain_capability_contract.test.ts`、`domain_pack_manifest.test.ts`、`test_domain_pack_manifest_adapter.py`、`check_rfc_bilingual.py` 与 `loopx canary premerge` 全绿 | 回滚 M0 单笔提交，零持久化迁移 |
| M1 | 将 Python `loopx/capabilities/catalog.py` 与 `domain_capability.catalog` 做交叉一致性校验，并将 `loopx/domain_packs/ml_experiment.py` 归约逻辑迁入 TS `DomainCapability` | M0 合入 `main` | `loopx capability list` 与 `ml-experiment` CLI 一致性 smoke 通过 | 回滚 M1 适配层切换 |
| M2 | 在 `LOOPX_BYOC_ZERO_EGRESS=1` 隔离工作进程内支持第三方外部 BYOC TypeScript `DomainCapability` 加载 | M0 + OS 级零外联沙箱配置就绪 | 树外 BYOC 包通过 `qualifyDomainPackExecution` 与 `AcceptanceTree` Tier-2 密封评测 | 关闭外部加载开关 |

## 12. 未决决策

1. **OD-1 —— 第三方外部 BYOC TypeScript `DomainCapability` 工作进程沙箱形态（负责人：控制面安全维护者，目标里程碑：M2）：** 外部第三方 BYOC TypeScript `DomainCapability` 模块应运行于启用 Node.js `--permission` 模型的受限子进程，还是完全依赖容器／OS 级回环隔离（`LOOPX_BYOC_ZERO_EGRESS=1`）？*建议：* 对不受信任或客户侧 BYOC 包强制要求 OS 级 `LOOPX_BYOC_ZERO_EGRESS=1` 进程隔离；在 M2 完成资格认证前，常驻 `effect_runtime` 进程内注册仅限第一方内置能力。

---

## 附录 A：执行台账（非规范性）

本 RFC 后续按日期记录的执行检查点存放于 [`ledger/domain-capability-typescript-contract-v0/`](ledger/README.md)。

## 附录 B：决策日志

| 日期 | 决策内容 | 负责人 / 批准依据 | 备选方案 | 变更的规范章节 |
| --- | --- | --- | --- | --- |
| 2026-12-12 | 在 10% 状态微内核之上将 TypeScript `DomainCapability` 直接与 `loopx/control_plane/domain_pack/` 收敛合一；吸收 Cordis 的 `inject`／作用域 `dispose`／双表面模式，拒绝共享可变 `ctx` 与 Core 侧 `@deepseek-ai/*` 依赖 | 控制面架构维护者（W1 主线） | 基于 Cordis 重写内核；新增第 4 套 `plugins/` 抽象目录；维持扁平手写 opcode 现状 | 第 1–12 节（初始 RFC） |

## 附录 C：证据登记表

| 证据 ID | 主张 | 基线 / 环境 | 产物或命令 | 结果 | 隐私 / 有效性边界 |
| --- | --- | --- | --- | --- | --- |
| E1 | 内置 `DomainCapability` 注册表、非越权门禁、`DomainPackManifest` 合成、四大科学算子挂载及真实能力转移提案（`issue_fix`、`pr_review_queue`、`material_lifecycle`、`explore_scientific`） | `750cbbb6160f4` / Node.js 24 + Python 3.11+ | `node --experimental-strip-types --test tests/control_plane_ts/domain_capability_contract.test.ts` | pass | 100% 公开安全确定性夹具 |
| E2 | 净删冷启动 CLI 胶水后 `domain_pack_manifest.py` 经常驻 `effect_runtime` 完成清单校验与资格认证 | `750cbbb6160f4` / pytest | `uv run --extra test python -m pytest -q tests/control_plane/test_domain_pack_manifest_adapter.py` | pass | 本机回环 `effect_runtime` |

## 附录 D：已拒绝或已替代的备选方案

1. **直接将 `@deepseek-ai/cordis` 引入 LoopX Core 作为内部能力容器：** 已拒绝。Cordis 的核心抽象是进程内共享可变 `Context`（`ctx`）服务图且伴随 `@deepseek-ai/*` 预发布依赖链；若允许领域插件直接持有可变内核 `ctx`，将绕过 `AuthorityStore` CAS 版本控制、`task_lease` 代际围栏与 `Owner Gate` 审批不变量（`SYS-1`–`SYS-4`）。
2. **在 `capabilities/`、`domain_packs/`、`extensions/` 旁新建第 4 套 `loopx/plugins/` 目录：** 已按苦涩教训减法门禁拒绝。`loopx/control_plane/domain_pack/` 已经拥有 `DomainPackManifest`，直接在此收敛运行期 `DomainCapability` 契约可彻底省去跨层清单翻译胶水。
