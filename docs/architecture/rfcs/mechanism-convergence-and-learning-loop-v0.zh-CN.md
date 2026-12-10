# RFC：机制收敛与经验复用闭环（v0）

- **RFC 状态：** Accepted（合并后生效；合并前是讨论提案）
- **替代 / 关闭：** 无
- **交付成熟度：** `main` 部分落地：C1 工作/Turn 契约（`#8956`、`#9176`）、Workbench/CLI C1 统一配置（`#10535`、`#10599`、`#10606`）、C9 租约与 Explore 补读（`#10024`）及 Verify Tree 架构（`#9664`）已合入；当前重心由 C1 外围微补丁转向物理下线旧 C9 生产器/旧 reader，并将重型黑盒不变量沉淀至 Verify Tree。匹配预算下的策略收益仍待验证。
- **作者 / 归属：** LoopX maintainers；源码事实由路径支持，目标架构和取舍为 AI 辅助提案，待维护者审阅确认。
- **创建日期 / 最近规范修订：** 2026-11-14 / 2026-11-30
- **实现基线：** 对齐 `#10535` / `#10606` 后的 `main` C1/C4/C9 收敛基线（原锚定版本 `8d7d234c6f55fa45fa5db0ad5a156dcaaf726d32`）。
- **语义镜像：** [English](mechanism-convergence-and-learning-loop-v0.md)
- **关联：** [总体路线](loopx-overall-roadmap-v0.zh-CN.md)、[小内核](monorepo-distribution-split-v0.zh-CN.md)、[Controller/统一契约](controller-executor-unified-contract-v0.zh-CN.md)、[Target/Yardstick/Stride](target-yardstick-stride-decisions-v0.zh-CN.md)、[研究探索](research-exploration-control-plane-v0.zh-CN.md)、[记忆效用](post-outcome-memory-utility-attribution-v0.zh-CN.md)、[Goal 契约演化](goal-contract-evolution-v0.zh-CN.md)。

## 文档地图与维护契约

第 4 节概述责任边界、现有链路及当前收敛基线；第 5–11 节定义收敛后的结构、调用关系、迁移和组合验收。本文持有跨机制组合设计，单个能力的 schema、权限、默认值和晋升门仍归原规范。早期草案中的分阶段单次演练流水账与合成观测 JSON 已从正文裁减，历史记录保留于 Git 历史，重型黑盒恢复与不变量套件归入 Verify Tree（`verify-tree-v0.zh-CN.md`）。

## 1. 决策摘要

机制重构要改善的是：**在可比完整预算内取得更好的验收成果，或以更低完整成本交付同等成果。** 本设计以“任务状态与剩余预算 → 方法选择与事前预期 → 执行 → 反馈检验预期 → 修订后续选择”为主线。小内核解决加载与运行边界；机制收敛让这些基础设施支持更有效的方法选择。

1. **一条受治理执行链。** quota 保留策略与准入，统一 Turn 生命周期承接执行、验证、结算及恢复，heartbeat 保留唤醒/续跑，产品保留宿主适配。沿 C1/C4/C9 融合正常路径，直接物理下线重复的 C9 生产器与旧 reader（`git rm`，不建 `deprecated/` 留存区），并确保 Workbench/研究模式配置原位复用 `#10535` 既有管道，严禁叠第二套平行配置层。
2. **每个已准入工作有一个当前方法选择者。** 单会话由 Agent 判断，显式双角色 profile 由 Controller 判断。它比较在剩余预算内可完成的条件接续；Stride 定义尺度和复盘，Yardstick/Explore 提供测量与候选，Decision Context 核验所需事实，Core 校验合法性。
3. **以决策片段连接反馈。** 在有意义的判断边界，关联当时状态、预期、实际方法、成本、观察和下一决定。反馈须改变预期、候选或后续安排，或有依据地支持继续；产物、消息和回执本身不是方法收益。
4. **沿同一决策归属逐步改进策略。** 先验证当前模型的反馈采用，再校准预测，最后按证据决定是否学习价值估计或预算分配。Reward Memory 承载有范围的经验，Skill 承载合格过程，application 回执承担采用验证；它们服务于这条决策链。

本文交付目标设计，不启动实验、训练模型、发布 Skill、启用能力或改变生产默认值。

## 2. 问题、目标与决策模型

考虑便宜的代理评测持续改善、权威结果却不变的任务。继续搜索、先校准代理、换方法、直接权威验证，各有前置条件、耗时和后续机会。正确选择取决于当前证据与剩余预算；同一动作在不同阶段不具有固定价值。

**比较对象是可行的条件接续。** 每个候选需说明首先做什么、获得什么观察、重要结果分别如何继续，以及是否来得及完成验收。已验收产物、待返回工作、验证资源及确认时间都进入状态。数值任务比较冻结终点规则下、相对强续跑基线的预期成果；非数值任务按原验收比较可交付结果与风险，不发明统一分数。墙钟、token、工具/评测资源分别约束，准备、读取、失败和最终确认均计入预算。

本设计组合已有[预算规划](target-yardstick-stride-decisions-v0.zh-CN.md#budgeted-planning)与[动作价值证据](../../research/budgeted-research-planning.zh-CN.md#action-value-evidence)合同，不另建一套优化理论或决策规范。没有可靠收益估计时，保留未知，以有界区分性检查缩小关键不确定性。

## 3. 范围与不变量

覆盖工程与预算受限研究中的执行、方法反馈及跨任务复用。原 Goal/Agent/Todo/Turn/effect 身份、claim/lease、Stop、一次结算和验收权限保持。合法执行、成果验收、方法质量、经验效用分别判断；未知、失败、拒绝、取消和负结果保留。

固定任务的授权输入、验收结果及失败恢复边界，内部模块和接口可因融合而改变。迁移真实调用方并物理删除被替代的正常 producer 才完成收敛；历史 reader 只因具名活跃消费者保留。不新增万能编排器、workflow DSL、全局评分、通用 episode 库或 Python 决策 owner。

## 4. 当前架构盘点：按责任与真实路径划分

### 4.1 七个责任边界

| 责任 | 当前机制及实际归属 | 不承担什么 |
| --- | --- | --- |
| 目标与执行权威 | Goal/Vision/验收/Todo；[acceptance authority](../../../loopx/control_plane/goals/acceptance_authority.ts)、[quota decision](../../../loopx/control_plane/quota/run_decision.ts)、[lease](../../../loopx/control_plane/work_items/task_lease_acquire_decision.ts)、[effect](../../../loopx/control_plane/effect_program.ts) | 不由经验、评测分数或模型建议授予执行权。 |
| 运行与恢复 | heartbeat/scheduler、[公开 Turn](../../../loopx/cli_commands/turn_run_once.py)、[executor](../../../loopx/control_plane/turn_driver/executor.py)、[settlement](../../../loopx/control_plane/turn_driver/settlement.ts)、[纯 continuation controller](../../../loopx/control_plane/turn_driver/loop_controller.ts)；[请求/纠偏](../../../loopx/control_plane/collaboration/request_control.ts)及[返回](../../../loopx/control_plane/collaboration/return_delivery.ts)沿原身份接入 | 唤醒不是准入；进程退出不是验收；接续控制器不替模型选择方法。 |
| 上下文编排与交付 | [quota emitter](../../../loopx/cli_commands/quota.py)、[TurnEnvelope](../../../loopx/control_plane/quota/turn_envelope.ts)、Capture/Progressive/Delta/[native lifecycle](../../../loopx/control_plane/quota/native_context_lifecycle.ts)；[capability hooks](../../../loopx/control_plane/capability_hooks.py)及[贡献校验](../../../loopx/control_plane/turn_driver/capability_context.ts)绑定已选工作 | 选择内容、编码和恢复职责不同；投影不是新的事实库或方法决策者。 |
| 方法选择及其规格 | 宿主中的 Agent 作判断；[Stride](../../../loopx/control_plane/work_items/stride_policy.ts)规范尺度/复盘，[Yardstick](../../../loopx/control_plane/work_items/yardstick_decision.ts)规范局部目标/尺子/下一方法，[replan semantics](../../../loopx/control_plane/work_items/replan_semantics.ts)校验既有义务 | TS codec 不会自行研究；结构化声明不证明方法执行或目标收益。 |
| 证据、触发与事实核验 | [Explore context](../../../loopx/control_plane/capabilities/explore_turn_context.ts)及[result writeback](../../../loopx/capabilities/explore/result_writeback.py)管理 findings/measurement；[重复/周期触发](../../../loopx/control_plane/work_items/replan_history.ts)、[外部 review policy](../../../loopx/control_plane/work_items/progress_review_policy.py)形成有范围信号；[Decision Context](../../../loopx/capabilities/decision_context/README.md)、[Material Lifecycle](../../../loopx/capabilities/material_lifecycle/README.md)管理来源及核验 | 不把所有证据归一为一个分数。外部 assist 可按已启用策略形成义务，不能一概当作可忽略提示。 |
| 经验及过程复用 | [Turn Recall](../../../loopx/capabilities/agent_turn_recall/core.py)、[Reward Memory application](../../../loopx/capabilities/reward_memory/application.py)、[procedural experience](../../../loopx/capabilities/reward_memory/experience_quality.py)、[utility](../../../loopx/capabilities/reward_memory/memory_utility.py)及[reducer](../../../loopx/capabilities/reward_memory/utility_reducer.py)、[Skill delivery](../../../loopx/capabilities/project_skill_delivery/README.md) | 构造上下文、采用方法、带来收益和发布过程是不同事实；不自动改 provider 排名。 |
| 独立验证与质量 | 原任务 validator/验收、[change-quality](../../../loopx/capabilities/change_quality/README.md)、[Anti-Entropy](../../../loopx/capabilities/anti_entropy/README.md)专项 oracle | 质量通过不证明任务成功或经验有效；Anti-Entropy 不另持有 delivery receipt store。 |

### 4.2 五条已经存在的链路

1. **准入到执行。** [`build_quota_should_run`](../../../loopx/control_plane/quota/should_run.py) 准备来源、组合 route/guard、构造 payload；[`live_decision.py`](../../../loopx/control_plane/quota/live_decision.py) 处理原回执和重入。`turn_run_once.py` 消费该决定并调用 `run_loopx_turn_once`。quota CLI 中的旧投影与 [`build_loopx_turn_plan`](../../../loopx/control_plane/turn_driver/driver.py) 保留的历史契约分支应在真实 caller 迁移后直接随 C9 物理下线。
2. **复盘到后续观察。** [`autonomous_replan_obligation_from_runs`](../../../loopx/control_plane/work_items/autonomous_replan_obligation.py) 优先 typed repeat，再按 pinned assist policy 处理外部评价，最后采用普通触发。`replan_semantics.ts` 与 [`progress_delta.ts`](../../../loopx/control_plane/work_items/progress_delta.ts) 校验 Stride 与语义变化；[`decisionFollowthrough`](../../../loopx/control_plane/work_items/replan_context.ts) 关联原决定、计划 Todo 与后续记录，并保留 `execution_and_goal_gain: unknown`。
3. **局部方法到执行记录。** `normalizeWorkYardstickDecision` 保存 `next_action.method_id/reason/cost_bound` 与 `prior_finding_id`；`projectWorkYardstickCue` 比较计划与执行方法。Explore 的 [`execution_observation`](../../../loopx/control_plane/capabilities/explore_execution_observation.ts) 记录候选摘要、实际方法、偏离原因、成本及结果引用。
4. **外部事实到有范围的决定。** Decision Context 的 [`runtime`](../../../loopx/capabilities/decision_context/runtime.py) 组织来源与召回；[`review_settlement`](../../../loopx/capabilities/decision_context/review_settlement.py) 区分正式提案与合法 `no_change`；[`outcome_feedback`](../../../loopx/capabilities/decision_context/outcome_feedback.py) 连接后续结果，避免把完整审阅强加给普通 Turn。
5. **记忆到当前上下文。** `run_agent_turn_recall::apply_guidance` 以 `outcome=applied` 插入经验上下文，适用性仍由 Agent 判断，不能单凭此断言宿主阅读或方法采用。通用 `apply_reward_memory_recall` 支持 caller-owned application；[`turn_hooks.py`](../../../loopx/capabilities/reward_memory/turn_hooks.py) 记录经验 reflection，而非通用方法采用证明。

### 4.3 默认值与收敛基线

[`machine_defaults.py`](../../../loopx/capabilities/todo_replan_cadence/machine_defaults.py) 在 Goal 与机器配置未覆盖时默认每 **6 个有效工作 Turn** 复盘及 `evidence_conditioned_v1` Stride；Yardstick 默认 false，Explore 无显式/机器配置时为 off。

- **主干已落地替代项：** 默认 C1 工作契约（[#8956](https://github.com/loopx-project/loopx/pull/8956)）、Complete Turn 默认与旧选择退役（[#9176](https://github.com/loopx-project/loopx/pull/9176)）、跨 epoch 原生重放（[#8942](https://github.com/loopx-project/loopx/pull/8942)）、批量计划（[#9090](https://github.com/loopx-project/loopx/pull/9090)）、受管 Worker 写回隔离（[#9129](https://github.com/loopx-project/loopx/pull/9129)）、Todo meta-goal 与 verifier hook（[#9209](https://github.com/loopx-project/loopx/pull/9209)、[#9214](https://github.com/loopx-project/loopx/pull/9214)、[#9262](https://github.com/loopx-project/loopx/pull/9262)、[#9213](https://github.com/loopx-project/loopx/pull/9213)）、Workbench/CLI C1 有效配置统一（[#10535](https://github.com/loopx-project/loopx/pull/10535)）、工作上下文保留（[#10599](https://github.com/loopx-project/loopx/pull/10599)）、Todo 作用域结算引导（[#10606](https://github.com/loopx-project/loopx/pull/10606)）以及 C9 规划来源收敛（[#10024](https://github.com/loopx-project/loopx/pull/10024)）。
- **待推进收口与验收：** 停止 C1 外围微补丁扩张并直接物理下线被替代的旧 C9 生产器与历史 envelope reader，保持 Workbench/研究模式配置复用 `#10535` 既有管道，并在匹配完整预算下验证显式 Controller/Worker 双角色成果。

### 4.4 本次设计要补的组合边界

在真实调用方上核对：事前预期是否进入工作、反馈是否检验预期、下一决定是否消费结果，以及重复规则是否仍由多模块维护。上下文 application 与实际决策关联是一个可选验证接缝，而非统一决策模型或前置新基建。

## 5. 收敛后的目标设计（AI 提案，待维护者确认）

### 5.1 执行、方法反馈与经验复用如何协作

```mermaid
flowchart TD
    ENTRY[产品 / heartbeat / benchmark] --> CORE[Core：准入、原身份、义务与预算]
    CORE --> CONTEXT[绑定当时状态、证据与剩余资源]
    SOURCES[Explore / 权威来源 / 已启用经验] --> CONTEXT
    CONTEXT -->|需要判断| CHOOSE[当前 Agent 或已选 Controller：比较接续、记录预期]
    CONTEXT -->|无新判断需求| WORK[原授权范围内执行]
    CHOOSE --> CHECK[原 typed owner：校验决定、范围与当前权限]
    CHECK -->|局部方法| WORK
    CHECK -->|完整 replan 的计划| SETTLE[原身份验证、写回与一次结算]
    WORK --> OBS[实际方法、产物、成本与独立结果]
    OBS -->|反馈可用时| REVIEW[检验原预期：继续、修订或保留未知]
    REVIEW -->|下一局部判断| CONTEXT
    OBS --> SETTLE
    SETTLE -->|后续新工作重新准入| CORE
    REVIEW -.合格可复用证据.-> REUSE[原经验与评估归属：经验候选 / 预测校准]
    REUSE -.后续获准范围内使用.-> SOURCES
```

任务状态由原工作/证据记录保存，当前反馈在既有模型回复中完成（不新建 Turn 或重复扣配额，模型/工具消耗仍计原预算）。双角色中 Worker 观察返回原 Controller，且不因共享工作区新增未协调写入方。

### 5.2 一次方法判断需要什么

| 内容 | 归属、记录与消费者 |
| --- | --- |
| 目标与可执行范围 | 原 Goal 验收、work source/capture、Todo、lease、预算与停止条件。 |
| 当时状态 | Explore 候选/有效产物、测量范围、反证、待返回结果、剩余资源与确认窗口，缺失项显式保留。 |
| 少量可行接续 | 当前选择者比较具体方法、前置、观察、分支与终点确认（继续原路线仍为候选）。 |
| 选择前的预期 | 原 Stride `next_probe` 或 findings 保存关键预测、成本界限与触发变更条件，禁止事后补写。 |
| 选择 | Yardstick 启用时走 `work_yardstick_decision.next_action`，否则走原任务路径记录；完整复盘走 Stride/Vision。 |
| 实际工作与反馈 | `execution_observation`、测量与独立 validator 记录实际方法、偏离、成本、结果与可用时刻。 |
| 下一决定与终点 | `previous_review`、followthrough 与 findings 说明预期是否被推翻及冻结规则下的终局结果。 |

上下文编排按原身份/revision 去重；TypeScript typed owner 校验结构与归属，Python 仅保留必要 IO 适配。

### 5.3 从触发到反馈的完整顺序

1. **确定工作与义务。** Core 处理准入、拒绝、wait、Stop 及原身份恢复。
2. **组织当时可用证据。** Explore 维护测量与候选来源；Decision Context 按配置核验事实，不拦截普通 Turn。
3. **比较完整接续并留下预期。** 计入前置工作、信息价值、候选改进与最终确认时长；确认来不及时不能把未验收候选算作成果。
4. **校验并执行首个连贯切片。** effectful 操作重查当前权限；如实记录方法偏离与反证。
5. **用结果检验原预期。** 对照精确候选、workload、评测器与时间窗；迟到/pending/失败保留显式状态（pending 不计零）。
6. **分开结算与策略评价。** 原验收负责一次结算；匹配对照与新任务评价归原实验 owner。

### 5.4 两个反馈时间尺度与策略演进

| 阶段 | 如何影响下一选择 | 代价与资格 |
| --- | --- | --- |
| 当前模型利用反馈 | 依据新证据调整候选、验证顺序、投入或继续，复用现有回复和决策记录。 | 先验证后续真实工作采用，再比匹配预算成果；不以新模型/字段为前置。 |
| 校准可核验预测 | 用事前预测与匹配结果修正耗时、探针结果与确认可行性。 | 需要覆盖、缺失处理与留出切分；校准更准不自动等于选择更好。 |
| 学习价值估计或预算分配 | 可选 Meta Model 估计条件终局价值供原选择者参考。 | 增加训练/推理与分布漂移成本，须有匹配比较与冻结策略迁移证据后才可考虑。 |

**经验和过程是载体。** Reward Memory 沿 `procedural_experience_contract_v0` 记录适用条件与 `future_behavior`；Skill 仍独立晋升。优先沿既有决定与结果引用核实采用；仅当具体 caller 确实无法关联原 recall 与决策时，才在 `reward_memory/turn_hooks.py` 考虑可选的独立命名空间回执，不作为首个闭环阻塞项。

### 5.5 结构融合、代码落点与退役条件

| 变化 | 现有落点与目标责任 | 融合完成的证据 |
| --- | --- | --- |
| 普通执行与恢复 | `quota_result_delivery.py::_publish_quota_result`、`quota/cli_projection.py`、`turn_driver/driver.py::build_loopx_turn_plan` 与 heartbeat 调用方沿 C1/C4/C9 归并。 | 共同准入后规则与写回归单一 owner；调用方迁移后物理删除（`git rm`）重复 C9 生产器与失败解释器，历史 reader 仅保留具名现役消费者。 |
| 一次方法判断的输入 | `explore/turn_context.py`、`work_items/replan_context.ts`、`yardstick_decision.ts` 与 capability hooks 读取当时来源。 | 重复范围解释收口至单一 TS typed owner；无能力链各自输出竞争 next action。 |
| 预期、执行与下一决定 | `stride_policy.ts`、`explore/result_writeback.py`、`explore_execution_observation.ts`、`projectWorkYardstickCue`、`decisionFollowthrough`。 | 真实 caller 贯通预期到结果与下一工作，并删除被替代的摘要重建而非只添字段。 |
| 跨任务知识与校准 | Reward Memory（`experience_quality.py`、`turn_hooks.py`、`application.py`、`memory_utility.py`）与研究/Target/Stride 归属。 | 校准、采用与策略收益边界清晰，不把 recall 或 Core 变成新调度器。 |
| 产品回读 | 既有 Goal 工作区、工作详情、研究历史与 CLI。 | 原记录清晰呈现当时依据、预期、反馈、下一实际工作与未知。 |

**方案 A 与 C1 上下文补读。** [方案 A](monorepo-distribution-split-v0.zh-CN.md#产品与-benchmark-执行) 将 Explore 编排与回放迁入同版 Research wheel；小内核保留 `explore turn-context` 补读、来源 Goal/Agent 校验与按修订版本分页，覆盖安装/卸载/重装连续性。

**C9 租约与减法门禁。** [TypeScript 租约生命周期归属](../../../loopx/control_plane/work_items/task_lease_lifecycle.ts)负责 File 与 SQLite 上的原回执重放、过期接管与代际围栏（`task_lease_acquire_adapter.py` 仅作轻量 IO 适配）。严格执行 [Controller 减法门禁](controller-executor-unified-contract-v0.zh-CN.md#subtraction-gate) 与 [小内核配套规则](monorepo-distribution-split-v0.zh-CN.md#subtraction-gate)：C9 现行路径只接收 Complete Turn 来源（[#10024](https://github.com/loopx-project/loopx/pull/10024)），仅在 `codex_execution_preparation.py` 等具名恢复消费者需要时保留 `--context-delivery off`，其余旧 `v0` 投影、`legacy_fallback` 与双写包装随迁移完成直接物理删除，并完整保留排他租约、默认拒绝权限、一次性结算、同源反事实检查点与失败反例。

### 5.6 完整场景：预算改变，方法也应改变

在合成时间假设下（剩余 90 分钟，确认预计 25 分钟，控制开销 20 分钟）：方案 A 用 45 分钟在代理上继续调参；方案 B 先用 15 分钟做区分性检查，留 30 分钟按结果修复或换路。动作前由 Stride `next_probe` 记下推翻扩大调参的尾部反例条件；发现反例后，后续真实工作转向修复该约束并修正代理适用范围（若最初仅剩 20 分钟、确认来不及完成，则不执行 B 也不冒充成果）。策略是否真正改进，仍须按冻结条件和完整成本做匹配对照。

## 6. 备选方案、参照与主要代价

| 方案 | 取舍与选择 |
| --- | --- |
| 只统一执行入口，或只增加记忆/回执 | 分别改善一致性或可追踪性，不能单独把反馈接回预期修正。 |
| 当前会话内完成方法反馈，再逐步校准 | **推荐。** 复用授权会话、模型回复与原记录，最小新增开销下先验证真实选择变化。 |
| 立即新增独立 Controller、Meta Model 或训练库 | 增加调用、数据/模型维护与部署代价，仅在前阶段同预算证据支持后推进。 |
| 保留全部旧路径并包统一抽象层 | 持续推高胶水代码与组合测试体积，除具名退出期过渡外一概拒绝。 |

依据与代价分别见[预算研究说明](../../research/budgeted-research-planning.zh-CN.md)和 [Controller RFC](controller-executor-unified-contract-v0.zh-CN.md)；分开计量延迟、token、工具调用、存储与人工成本，并复用版本化读取而非全量扫描或预加载全部能力。

## 7. 安全、隐私与兼容

公开投影只保留必要事实、opaque 引用与 scope，原始轨迹、凭据、私有路径与 provider 正文留在原边界。既有 context application 回执语义不变、不事后回填；可选采用字段仅对合格 opt-in caller 注册。可选建议保持 fail-open，不绕过硬权限门、验收与原复盘义务。

## 8. 迁移与回退

在现有单会话决策链选取真实反馈需求，贯通预期 → 执行 → 反馈 → 下一决定，并按真实依赖推进 C1/C4/C9 调用方迁移与旧生产器/旧 reader 物理退役。待处理尝试按原身份、Host 与回执恢复；禁用可选校准/复用消费者只停止后续关联，不改写既往结果、负例或计费。

## 9. 组合验证与验收

验证跨 owner 真实行为，重型多进程/组合不变量回归归入 Verify Tree（`verify-tree-v0.zh-CN.md`），不留在慢速 Python 排列组合单测。先证明反馈改变真实选择，再分别验证校准与同预算策略收益。

| 场景 | 组合必须证明的结果 |
| --- | --- |
| 相同工作跨入口 | 普通、wait、replan、Stop、中断/重放保持原义务、身份、一次结算与无重复宿主执行，native/plain 对照保留。 |
| 从全局注册表链接的 Goal | 准入、Turn 命令与绑定写回前解析 Goal 来源；显式 override 优先，来源缺失先拒绝受治理工作。 |
| 预算或证据改变 | 同状态下剩余预算改变时重新判断选择与确认窗口；关键预期被推翻后有真实工作改变。 |
| 多信号与可选能力 | 保留原触发/解除规则，完整复盘吸收局部证据，不新增强制 Controller 或逐工具反思。 |
| 过时、矛盾、迟到与未知 | 拒绝错范围/版本关联；预测先于结果，pending 不填零，未来事实不回填。 |
| 决策与真实执行 | 决定、方法/候选、成本、独立结果与下一决定互相对应；上下文注入不能冒充采用。 |
| 跨任务复用与学习 | 拒绝撤销/过期/错 scope 经验，保留反例；按 run 隔离评价，记录不自动授权训练。 |
| C1 工作中卸载 Research wheel | 在 [`test_core_research_distribution.py`](../../../tests/test_core_research_distribution.py) 下跨卸载与重装保持历史/新 Turn 补读作用域与分页，同时拒绝仅 Research 命令。 |
| 关闭、故障、旧宿主与恢复 | 保持原合法工作与义务，无新增必填字段或评估调用；重放不改写旧预测、不双扣。 |
| 效用与过程发布 | 校准、采用与匹配预算策略收益分别报告；Skill 验证/发布/安装/激活各保留独立读回。 |

效果评估复用[既有决策片段验收](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#action-value-episode)，固定对照、保留失败组与完整成本。

### 工程工作流的本地配对验收

通过现有原生 Codex CLI Turn 入口在隔离后端对比现行方法策略与预算化方法规划（EdgeBench 另行负责更广宿主与负载覆盖）。启动前冻结产品/Host 版本、模型、推理强度、可见证据、工具范围、独立验收器与总 Turn/时间/token 上限（保持拓扑与记忆一致，checkpoint 对照另附状态等价独立证明）；记录事前预测、实际方法、独立结果、完整成本（用量、耗时、校验与人工投入）及失败/未完成分组；并在留出片段上单独区分预测校准与冻结策略迁移收益。

*（注：早期草案中的 C1/C3/C4/DSH/DeepSeek 单次演练流水账、原始耗时日志与 `mechanism-c3-c4-recovery-observations-2026-12-04.json` 已随本次精简移除；历史检验快照保留于 Git 历史与 `tests/`，重型多轮/多进程黑盒不变式验收统一归入 Verify Tree。）*

## 10. 成功标准

**结构：** 共同规则单一归属，真实调用方完成迁移，重复正常 C9 生产器与旧 reader 物理下线。**行为：** 事前预期、执行、反馈与下一工作相互对应且恢复不断原身份。**结果：** 同等完整预算下取得更好验收成果，或以更低完整成本交付同等成果。

## 11. 最小完整交付与演化顺序

| 切片 | 具体交付 / 现有归属 | 退出证据 |
| --- | --- | --- |
| 本 RFC | 以对齐 `main` 的预算化方法反馈组织目标、职责、调用、收敛与学习边界。 | 源/提案/在途边界清晰；决策 → 反馈 → 接续合同完整。 |
| 首个真实方法反馈闭环 | Target/Stride/Explore 在具名任务贯通状态、预期、执行、结果与下一判断。 | 真实记录读回采用证据（含反例或有据继续），修复真实断点而不另造框架。 |
| 匹配成果与预测校准 | 在原 pilot 匹配预算下先对比终局成果，再在留出集单独校验预测。 | 冻结条件、缺失处理与留出切分，不把校准更准冒充调度更好。 |
| 有证据支持的跨任务改进 | Reward Memory 传递条件经验，原策略 owner 决定采用；Skill 独立验收。 | 新任务真实选择与成本归因，包含失配/反例/撤销与完整成本。 |
| 执行融合 | 沿 `#8956`、`#9176`、`#9246`、`#10535`、`#10599`、`#10606` 继续收口 C1/C4/C9 并物理移除旧 C9 生产器与旧 reader。 | 对齐单会话语义、成本与恢复；直接删除重复正常路径而非继续包裹。 |

## 12. 待确认的关键选择

| 选择 | 推荐及理由 | 决策时点 |
| --- | --- | --- |
| 第一阶段策略与任务 | 用当前模型在既有证据分歧或预算取舍任务上走通 §5 闭环并沿现有 pilot 验证。 | 实施前确认真实 caller、验收与预算；不先建 Meta Model。 |
| 内部融合与兼容 | 按需重塑内部 API，复用 `#10535` 统一配置管道并直接 `git rm` 重复 C9 路径。 | 按切片核对活跃消费者，不保留永久双路径或 `deprecated/` 副本。 |
| 进一步学习与采用协议 | 先看成果/成本覆盖证据再决定校准与学习；仅对确实缺少关联的 caller 按需考虑可选回执字段。 | 原规范同步修订独立验证、预算与晋升条件。 |
