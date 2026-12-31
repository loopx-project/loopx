# RFC：机制收敛与经验复用闭环（v0）

- **RFC 状态：** Accepted
- **替代 / 关闭：** 无
- **交付成熟度：** 第一阶段已将无状态读取、心跳和会话绑定归口到 TypeScript，并交付管家可选督办 `#11625`。Turn 已验证 C1 Codex 角色预览、日志回读及原会话恢复。C1/C4/C9 尚未完成切换。两个生产组合入口和所有受支持的读取方都须完成直至 Host 最终输入的验证，才能移除格式选择。已接纳任务及其恢复窗口完成对账后，才能移除历史 Turn 解码器（[退出条件](controller-executor-unified-contract-v0/contract-and-context.md)）。活跃的 Goal Frontier 与验证演进由 [goal-frontier-evidence-and-vision-v0](goal-frontier-evidence-and-vision-v0.zh-CN.md)（`#11976`）与 [verify-tree-v0](verify-tree-v0.zh-CN.md) 承接；未启用的预测校准与策略学习延后至后续独立 RFC。
- **作者 / 归属：** LoopX maintainers；源码事实由路径支持，目标架构和取舍为 AI 辅助提案，待维护者审阅确认。
- **创建日期 / 最近规范修订：** 2026-11-14 / 2026-12-12
- **实现基线：** `8d7d234c6f55fa45fa5db0ad5a156dcaaf726d32`（第 4 节的 `main` 均指此版本）。
- **语义镜像：** [English](mechanism-convergence-and-learning-loop-v0.md)
- **关联：** [总体路线](loopx-overall-roadmap-v0.zh-CN.md)、[小内核](monorepo-distribution-split-v0.zh-CN.md)、[Controller/统一契约](controller-executor-unified-contract-v0.zh-CN.md)、[Target/Yardstick/Stride](target-yardstick-stride-decisions-v0.zh-CN.md)、[研究探索](research-exploration-control-plane-v0.zh-CN.md)、[记忆效用](post-outcome-memory-utility-attribution-v0.zh-CN.md)、[Goal 契约演化](goal-contract-evolution-v0.zh-CN.md)。

## 文档地图与维护契约

第 4 节记录固定版本的实现，4.3 单列未合入工作。第 5–11 节定义拟议的收敛后结构、调用关系、迁移和组合验收；只有显式实施 checkpoint 说明已取得资格的源码行为。本文持有跨机制的组合设计，单个能力的 schema、权限、默认值和晋升门仍归原规范；涉及改变时须同步修订所属规范，不能用本文覆盖。实施证据沿原 RFC/任务及 ledger 记录，不另建路线图或执行队列。维护者须核实并确认关键设计选择；本文不推定人工贡献比例或未确认观点的归属。

## 1. 决策摘要

机制重构要改善的是：**在可比完整预算内取得更好的验收成果，或以更低完整成本交付同等成果。** 本设计以“任务状态与剩余预算 → 方法选择与事前预期 → 执行 → 反馈检验预期 → 修订后续选择”为主线。小内核解决加载与运行边界；机制收敛让这些基础设施支持更有效的方法选择。

建议采用以下结构：

1. **一条受治理执行链。** quota 保留策略与准入，统一 Turn 生命周期承接执行、验证、结算及恢复，heartbeat 保留唤醒/续跑，产品保留宿主适配。沿 C1/C4/C9 融合正常路径并退役重复实现，允许同步迁移调用方所需的内部接口变更。
2. **每个已准入工作有一个当前方法选择者。** 单会话由 Agent 判断，显式双角色 profile 由 Controller 判断。它比较在剩余预算内可完成的条件接续；Stride 定义尺度和复盘，Yardstick/Explore 提供测量与候选，Decision Context 核验所需事实，Core 校验合法性。
3. **以决策片段连接反馈。** 在有意义的判断边界，关联当时状态、预期、实际方法、成本、观察和下一决定。反馈须改变预期、候选或后续安排，或有依据地支持继续；产物、消息和回执本身不是方法收益。
4. **沿同一决策归属逐步改进策略。** 先验证当前模型的反馈采用，再校准预测，最后按证据决定是否学习价值估计或预算分配。Reward Memory 承载有范围的经验，Skill 承载合格过程，application 回执承担采用验证；它们服务于这条决策链。
5. **督办按需开启。** 全局管家或 Goal 管家跟进自己发出的委派。Agent 自主推进和委派结果回传都不依赖督办（见 §5.7）。

本文交付目标设计，不启动实验、训练模型、发布 Skill、启用能力或改变生产默认值。关键选择为 AI 辅助提案，待维护者确认。

## 2. 问题、目标与决策模型

考虑便宜的代理评测持续改善、权威结果却不变的任务。继续搜索、先校准代理、换方法、直接权威验证，各有前置条件、耗时和后续机会。正确选择取决于当前证据与剩余预算；同一动作在不同阶段不具有固定价值。

**比较对象是可行的条件接续。** 每个候选需说明首先做什么、获得什么观察、重要结果分别如何继续，以及是否来得及完成验收。已验收产物、待返回工作、验证资源及确认时间都进入状态。数值任务比较冻结终点规则下、相对强续跑基线的预期成果；非数值任务按原验收比较可交付结果与风险，不发明统一分数。墙钟、token、工具/评测资源分别约束，准备、读取、失败和最终确认均计入预算。

因此重构需要回答：谁在什么证据下作判断；选择依赖哪项可检验预期；反馈推翻或支持了什么；下一段实际工作如何响应；同预算下是否比原接续更好。只统一执行入口不能回答这些问题，先造新模型或回执也不能替代它们。

本设计组合已有[预算规划](target-yardstick-stride-decisions-v0.zh-CN.md#budgeted-planning)与[动作价值证据](../../research/budgeted-research-planning.zh-CN.md#action-value-evidence)合同，不另建一套优化理论或决策规范。没有可靠收益估计时，保留未知，以有界区分性检查缩小关键不确定性；不能用自信的概率或即时涨分/成本比冒充最优规划。

## 3. 范围与不变量

覆盖工程与预算受限研究中的执行、方法反馈及跨任务复用。原 Goal/Agent/Todo/Turn/effect 身份、claim/lease、Stop、一次结算和验收权限保持。合法执行、成果验收、方法质量、经验效用分别判断；未知、失败、拒绝、取消和负结果保留。

固定任务的授权输入、验收结果及失败恢复边界，内部模块和接口可因融合而改变。复用的是正确的规则归属，不是冻结现有代码形状；迁移真实调用方并删除被替代的正常 producer 才完成收敛。公开契约和持久状态须有明确迁移，历史 reader 只因真实消费者保留。

不新增万能编排器、workflow DSL、全局评分、通用 episode 库或 Python 决策 owner。完整 TS 迁移、双模型、独立 Meta Model 与特定记忆 provider 均不作为首个有用反馈闭环的前置。

## 4. 当前架构盘点：按责任与真实路径划分

### 4.1 七个责任边界

下表是实现角色，不是新 capability 清单或七个待建服务。一个文件可以提供多个适配入口；是否合并取决于是否重复维护同一事实或规则。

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

1. **准入到执行。** [`build_quota_should_run`](../../../loopx/control_plane/quota/should_run.py)准备来源、组合 route/guard、构造 payload；[`live_decision.py`](../../../loopx/control_plane/quota/live_decision.py)处理原回执和重入。`turn_run_once.py`消费该决定并调用`run_loopx_turn_once`。quota CLI 仍在 capture 后分投影；[`build_loopx_turn_plan`](../../../loopx/control_plane/turn_driver/driver.py)保留当前/历史契约分支。共享准入已经存在，正常输出与执行编排尚不能统称完成收敛。
2. **复盘到后续观察。** [`autonomous_replan_obligation_from_runs`](../../../loopx/control_plane/work_items/autonomous_replan_obligation.py)让 typed repeat 优先，再按 pinned assist policy 处理外部评价，最后采用普通触发。分阶段读取及 ACK 属于该义务；`replan_semantics.ts`与[`progress_delta.ts`](../../../loopx/control_plane/work_items/progress_delta.ts)校验 Stride 及记录的语义变化，不是独立成果评测。[`decisionFollowthrough`](../../../loopx/control_plane/work_items/replan_context.ts)关联原决定、计划 Todo 和后续记录，仍明确保留`execution_and_goal_gain: unknown`。
3. **局部方法到执行记录。** `normalizeWorkYardstickDecision`已有`next_action.method_id/reason/cost_bound`和`prior_finding_id`；`projectWorkYardstickCue`已有`previous_decision_followthrough`，比较计划与执行方法。Explore 的[`execution_observation`](../../../loopx/control_plane/capabilities/explore_execution_observation.ts)已有候选摘要、实际方法、变更原因、成本及结果引用。它们是可校验的记录关联，独立验收仍需原 evaluator。
4. **外部事实到有范围的决定。** Decision Context 的[`runtime`](../../../loopx/capabilities/decision_context/runtime.py)组织来源与召回；[`review_settlement`](../../../loopx/capabilities/decision_context/review_settlement.py)对提案要求原 user-gate 事件，无提案的合法`no_change`有独立路径；[`outcome_feedback`](../../../loopx/capabilities/decision_context/outcome_feedback.py)连接后续结果。不能把这个完整审阅生命周期强加给每个普通 Turn。
5. **记忆到当前上下文。** `run_agent_turn_recall::apply_guidance`以`outcome=applied`把经验放入当前私有 context，`artifact_ref`是 situation fingerprint；代码明确把适用性判断留给 Agent。因此这里的 application 证明作用于上下文产物，单凭它不能证明宿主阅读、方法采用或真实执行。通用`apply_reward_memory_recall`已支持 caller-owned application，但其布尔声明也不能代替独立产物检查。[`turn_hooks.py`](../../../loopx/capabilities/reward_memory/turn_hooks.py)已有 recall 与结果后 ingest；当前自动结果字段是经验 reflection，不是通用的方法采用证明。

### 4.3 默认值与在途边界

[`machine_defaults.py`](../../../loopx/capabilities/todo_replan_cadence/machine_defaults.py)在 Goal 无显式 cadence override、机器配置也未覆盖时，继承每 **6 个有效工作 Turn** 复盘及`evidence_conditioned_v1` Stride。显式 off、机器设置和旧配置各保留原意；底层 schema 的 off 不是产品整体默认。Yardstick 独立默认 false；Explore 无显式/机器配置时为 off。progress-review、Reward Memory、Decision Context、Material Lifecycle 保留各自启用边界。

替代项表的查证版本为 [`6b12a4906eccdc9151de117e13abff69564fdf99`](https://github.com/loopx-project/loopx/commit/6b12a4906eccdc9151de117e13abff69564fdf99)。

| 原提案 / 最终提交 | 此查证版本包含的替代项 | 待验收 |
| --- | --- | --- |
| [C1 #8266，已关闭](https://github.com/loopx-project/loopx/pull/8266#issuecomment-7077914025) · `eb21cab8e2f2` | [默认 C1 工作契约](https://github.com/loopx-project/loopx/pull/8956)、[默认 Complete Turn 及旧选择参数退役](https://github.com/loopx-project/loopx/pull/9176)和[跨 epoch 保留原选定范围的原生重放](https://github.com/loopx-project/loopx/pull/8942)。 | 完成普通调用方迁移，退役已替换的 writer 并点名保留的历史 reader。 |
| [Turn #8484，已关闭](https://github.com/loopx-project/loopx/pull/8484#issuecomment-7077914928) · `b7e4e01cc423` | [批量计划](https://github.com/loopx-project/loopx/pull/9090)和[受管 Codex Worker 写回隔离](https://github.com/loopx-project/loopx/pull/9129)支撑单 Worker 路径。 | 通过真实调用方验证显式启用的 Controller/Worker 双会话生命周期，晋升前比较同预算成果。 |
| [方法算子 #8516，已关闭](https://github.com/loopx-project/loopx/pull/8516#issuecomment-7077915849) · `92c3d38d7adc` | [Todo meta-goal 定义](https://github.com/loopx-project/loopx/pull/9209)与[持久化](https://github.com/loopx-project/loopx/pull/9214)、[verifier hook 契约](https://github.com/loopx-project/loopx/pull/9262)和[显式启用的分阶段预取](https://github.com/loopx-project/loopx/pull/9213)已按各自归属合入。 | 沿各自真实调用方验证采用和成果。执行权由 Turn 生命周期管理。 |

[显式启用的 Codex CLI 预览](https://github.com/loopx-project/loopx/pull/9941)
在一个 C1 Turn 内使用两个原生会话。Core 在保存结果前退出时，可读回与原尝试匹配的
Controller 完成记录，沿用原尝试继续独立校验和结算。原生尝试未结束或归属不明时继续
挂起。

CLI 接续候选在复用原会话对前核对 Goal 的原始权威创建回执和各角色最近完成的原生输入。
File 和 SQLite 固定响应演练验证了新 Turn 重新准入、只结算一次、各角色只计入新请求，
以及前驱 Turn 字节不变。过期前驱在启动前被拒绝。File 和 SQLite 的恢复用例还在
Controller 已完成、Core 尚未保存最终用量时中断。原 Turn 以用量未知结算，后继 Turn
仍能核验并续接原会话对。Workbench 安装版和同预算产品验收仍待完成。

[既有 benchmark worker](../../../benchmark/README.md#c1-controllerworker-conformance)
可选用同一 C1 双角色预览，恢复沿用原 Turn 身份。File 和 SQLite 的本地 Codex 演练采用
固定模型响应，验证了独立拒绝、成功仅扣额一次，以及零新增模型请求的回执重放。SQLite 上
还在 Core 写入结果前终止进程，worker 用原实例 ID 找回原 Turn，从独立校验继续，新增模型
请求为零。共享入口已通过源码验收。原 Turn 保留各角色的累计 token 报告，独立校验成功、
拒绝及恢复均保留归因，缺失报告的角色保留为未观测。可比预算下的验收成果和完整成本
仍待测量。

### 4.4 本次设计要补的组合边界

执行统一已有 C1/C4/C9 归属；Stride 已有 `next_probe` 的预测/采用条件及 `previous_review`，局部选择、执行观察和后续读回也已有实现。缺口不能一概描述为“没有闭环”。需要在真实调用方上核对：当时的预期是否进入工作、反馈是否检验它、下一决定是否消费结果，以及重复解释是否仍由多个模块维护。

因此本文以方法决策反馈为核心，给出组合顺序、结构迁移及策略演进。上下文 application 与实际决策的关联是其中一个验证接缝，不是统一决策模型，也不是必须先建的新基础设施。源码存在、模型实际采用和同预算收益各需独立证据。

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

这是目标调用关系，不声称统一入口或校准模型已交付。本任务状态由原工作/证据记录保持，当前反馈不经长期记忆绕一圈。可复用证据仍须经过原结果核验、启用条件及授权；图中虚线不触发自动训练或发布。

当前判断在既有模型回复中完成，不增固定的评估会话。局部反馈不新建 Turn 或重复扣工作配额，模型/工具耗费仍计原预算。完整 replan 写计划并结算原工作，新工作重新准入。无相关变化时按原工作继续；到期义务仍须完成。

当前选择者沿 session/attempt 绑定。双角色的 Worker 观察返回原 Controller；多 Agent 沿请求、接收方采用及结果返回契约协作。需要直接检查产物时使用同一获准工作环境和原工具，不能仅凭 Worker 摘要认定采用，也不因共享工作区新增未协调写入方。

### 5.2 一次方法判断需要什么

下表是已有记录间的语义关系，不是新增万能 packet 或每 Turn 表单。详细规划与因果证据规则沿原联合 RFC。

| 内容 | 归属、记录与消费者 |
| --- | --- |
| 目标与可执行范围 | 原 Goal 验收、work source/capture、Todo、lease、预算和停止条件。Core 决定可做什么，方法建议不能覆盖。 |
| 当时状态 | Explore 的候选/有效产物、测量范围、前提与反证、待返回结果、剩余资源和确认窗口；绑定版本及当时可见时间，缺失项显式保留。 |
| 少量可行接续 | 当前选择者比较具体方法及前置、观察、重要分支和终点确认；继续原路线也是候选。`grow/switch/verify` 标签本身不是一个完整处理。 |
| 选择前的预期 | 原 Stride `next_probe` 或局部 reasoning/finding 保存关键预测、依据/范围、成本界限及什么结果会改变下一步；细节沿引用读取，不挤进受限短字段或虚构精确概率。 |
| 选择 | Yardstick 已启用时沿 `work_yardstick_decision` 的 `next_action`；其他情况沿原任务/路径记录。完整复盘沿 Stride/Vision，吸收同一证据，不重复维护局部计划或自动启用 Yardstick。 |
| 实际工作与反馈 | 原 `execution_observation`、测量及独立 validator 记录实际方法、候选、偏离、成本、结果和可用时刻；后续读回对照原预期，不能由计划补造执行。 |
| 下一决定与终点 | 原 `previous_review`、followthrough 和 findings 说明哪项预期被支持/推翻、实际如何继续；关联冻结期限/规则下的终局结果，延迟收益不全归最后动作。 |

上下文编排按原身份/revision 去重，保留不同证据语义；既有 typed owner 校验结构与归属，当前模型负责方法判断。Python 保留必要 IO/适配，不复制语义规则。历史没有事前预测时记为缺失，不能用事后解释补写。

### 5.3 从触发到反馈的完整顺序

1. **确定工作与义务。** Core 处理准入、拒绝、wait、Stop 及原身份恢复。新相关 finding、预期被推翻、资源/来源变化或 probe 到边界可引起局部重估；局部选择不能解除完整 replan 义务。
2. **组织当时可用证据。** Explore 维护测量与候选来源；Decision Context 仅对已配置需求核验事实，正式提案仍走自身审阅。权威/代理测量和历史经验按各自问题比较；不可比范围分开，依赖缺失权限事实的操作按原 gate 处理。
3. **比较完整接续并留下预期。** 当前选择者考虑前置工作、信息价值、候选改进和最终确认，选择一个可行的首段及后续条件。短期没有涨分的探针可能有价值，但必须说明它将改变什么后续判断；确认来不及时不能把未验收候选算作成果。
4. **校验并执行首个连贯切片。** 原 owner 校验引用/范围，effectful 操作重查当前权限。方法或数据失效就重读/重估；实际方法偏离计划时记录原因。保留有效产物和完整开销，不为了匹配计划忽略反证。
5. **用结果检验原预期。** 对照精确候选、workload、评测器及时间窗。结果支持预期时可继续；反证改变候选、适用范围、验证顺序或投入；迟到结果归原实验，pending/失败/取消不伪造成零收益。下一决定只使用当时已可见证据。
6. **分开结算与策略评价。** 原验收决定成果及一次结算。换方法后的上涨不证明优于继续原路线；匹配接续比较和新任务评价由原实验 owner 承担。评估失败保留未知，不阻塞已完成成果或重开执行；回放只恢复原记录与关联，不重新工作/扣额。

跨范围修改目标、验收或预算仍沿原 Goal/Vision/authority 流程；反馈只提供修改理由，不授予修改权限。

### 5.4 两个反馈时间尺度与策略演进

本任务的反馈直接进入下一方法选择；跨任务改进则要把条件、预期、观察及局限转成可复用知识。沿已有[动作价值证据](../../research/budgeted-research-planning.zh-CN.md#action-value-evidence)分阶段推进：

| 阶段 | 如何影响下一选择 | 代价与资格 |
| --- | --- | --- |
| 当前模型利用反馈 | 依据新证据调整候选、验证顺序、投入或有据继续；复用现有回复和决策记录。 | 首先验证真实后续工作采用，再比较匹配预算成果；不以新模型/字段为前置。 |
| 校准可核验预测 | 用事前预测与对应结果修正耗时、探针结果、确认可行性及收益范围；范围不匹配时保留未知。 | 需要覆盖、缺失处理和按任务/来源运行隔离的留出数据；校准更准不自动证明选择更好。 |
| 学习价值估计或预算分配 | 可选 Meta Model 估计给定状态、剩余预算、具体行动及后续策略的终局价值，供原选择者比较。 | 增加数据、训练/推理、版本维护与分布变化成本；须有行为覆盖、匹配比较及冻结策略后的新任务评价，权限/验收仍归 Core。 |

单条轨迹不是未选行动的反事实标签；相邻片段与共享前缀不能冒充独立样本。未来结果不得进入决策时特征。先验证成本较低的当前模型方案，再按观察到的预测误差及成果/成本决定后续阶段是否值得投入；记录可诊断不等于获准训练。

**经验和过程是载体。** Reward Memory 沿 `procedural_experience_contract_v0` 保存适用条件、观测、归因限制和 `future_behavior.trigger/action/validation/stop_condition`；原 validator 核验精确 reflection/证据后才按启用策略摄入。后续召回先核对当前条件，再采用、忽略或反驳。稳定过程可成为 Skill 候选，发布/安装/激活各沿原权限；经验不充当当前工作状态或自动改 provider 排名。

**采用验证是可选接缝。** 先从已有决定、执行与结果引用核实经验如何被使用。仅当具体 caller 无法关联原 recall 与决策时，再考虑 `reward_memory/turn_hooks.py` 中可选的 `reward_memory_application_json`：引用原召回集、实际决定版本和判断，由原 application owner 独立检查产物，生成命名空间独立、按原 recall 与决定版本幂等的回执。typed 边界校验身份/结构，Python 只作 IO/适配，原 Turn journal 保留结果，不新建队列。

旧 context-applied 继续只描述上下文产物。缺失原 recall、错工作/版本、撤销来源、仅自报核验都不能补成采用；新查询不能冒充原召回。注册字段受原预算约束，无相关判断时严格宿主返回空字符串；旧宿主/未注册字段不强填。一个回执仅覆盖所检查的决定版本，不证明内部因果、实际执行或 helpful；这些仍需后续工作及归因证据。字段名/版本留给具体 caller 与原规范共同确认，**不作为首个反馈闭环的必选交付**。

### 5.5 结构融合、代码落点与退役条件

| 变化 | 现有落点与目标责任 | 融合完成的证据 |
| --- | --- | --- |
| 普通执行与恢复 | `quota_result_delivery.py::_publish_quota_result`、`quota/cli_projection.py`、`turn_driver/driver.py::build_loopx_turn_plan` 及 heartbeat 调用方沿 C1/C4/C9 进入同一生命周期。 | 一处维护共同准入后规则及结果写回；调用方已迁移，重复正常 writer/失败解释器退役，历史 reader 有明确消费者。 |
| 一次方法判断的输入 | `explore/turn_context.py`、`work_items/replan_context.ts`、`yardstick_decision.ts` 及 capability hooks 交付同源、当时可见的证据。 | 重复读取/范围解释归同一 typed owner；没有各自产生竞争 next action 的能力链，也不把 Decision Context 变成总入口。 |
| 预期、执行与下一决定 | `stride_policy.ts`、`explore/result_writeback.py`、`explore_execution_observation.ts`、`projectWorkYardstickCue`、`decisionFollowthrough`。 | 真实 caller 可追踪预期、实际方法、结果与下一工作；修复缺失 producer/consumer 后删除被替代的摘要重建或平行判断，不只增加字段。 |
| 跨任务知识与校准 | Reward Memory 的 `experience_quality.py`、`turn_hooks.py`、`application.py`、`memory_utility.py`；预测评价沿原研究实验与 Target/Stride 归属。 | 经验引用、预测校准、策略收益分别有消费者和证据；按需补关联，不把 recall、utility reducer 或 Core 变成新策略调度器。 |
| 产品回读 | 既有 Goal 工作区、工作详情、研究历史及 CLI。 | 可沿原记录看清当时依据、预期、反馈、下一实际工作及未知。按第 9 节的产品和适配器范围验收变更的交互。 |

允许为这个终态重塑内部 API，并同步迁移真实调用方；不为保留旧代码而永久加 adapter。独立演进的规则仍分别负责。临时共存必须写明调用方、退出条件和恢复用途；完成时修改共同规则只有一个 owner。复用 §4.3 中 #8516 各替代项的范围和归属。

**方案 A 与 C1 上下文补读。** [方案 A](monorepo-distribution-split-v0.zh-CN.md#产品与-benchmark-执行) 将 Explore 编排、分支规划和回放放入同版 Research wheel。小内核负责既有的 `explore turn-context` 读取，包括有界证据投影、来源 Goal 与 Agent 校验及按修订版本分页。[C1](controller-executor-unified-contract-v0.zh-CN.md#9-验证与验收) 新 Turn 和已保存的 Turn 命令在安装、卸载和重装时共用此读者。Research wheel 未就绪时仍可读取原有范围内的证据并继续补读。可选规划、全量摘要和直接记录 Explore 结果由同版 Research 提供。续页仍校验结果修订版本，投影变化时从首页重读。原捕获、准入、授权结算及证据账本沿用各自的既有归属。

**C9 租约生命周期请求。** [Python 生命周期适配器](../../../loopx/control_plane/work_items/task_lease_acquire_adapter.py) 发送续租、转移和释放请求。已迁移的 Goal 在 provider 不可用时仍选择原 Canonical provider。[TypeScript 生命周期归属](../../../loopx/control_plane/work_items/task_lease_lifecycle.ts) 继续重放原来源回执、释放精确匹配的存量租约，并关闭已验证的历史栅栏。这些操作保留原操作身份与租约代次。

安装 Core 2.4.1 wheel 后，同一个隔离 Goal 通过 `task-lease` 和
`authority-archive` 完成 File → SQLite → File 切换。转移、续租和释放在两个
provider 上均能按原回执和租约代次重放。归档恢复到隔离目录后，通过历史与回执索引审计。
活动租约和错误计划摘要会阻止迁移。租约版本不匹配或选中的 SQLite 存储缺失时，租约命令
明确拒绝。恢复 SQLite 后可重新读回原释放回执。在 SQLite 新取得租约后记录的释放
回执，切回 File 后仍能重放。历史回执重放、过期租约释放和已验证栅栏关闭通过既有检查。
[验收所用源码](https://github.com/loopx-project/loopx/tree/66ab11110755cc3c5901b6a79025840232d1c956) ·
[Provider 切换流程](../../reference/file-authority-state-log.md#reviewed-filesqlite-cutover)

`task-lease` CLI 先解析全局链接 Goal 的登记来源，再使用同一租约生命周期。
显式 runtime 优先。来源丢失时拒绝查询和释放，恢复后沿原来源继续。
File 和 SQLite 的回归覆盖结算后双向切换、原生命周期回执重放，以及新租约保有自己的代次。
[链接租约恢复](../../../tests/control_plane/test_task_lease_argument_recovery.py)

**遵守减法门禁。** 按[减法门禁与反上下文重力规则](controller-executor-unified-contract-v0.zh-CN.md#subtraction-gate)
和[小内核配套规则](monorepo-distribution-split-v0.zh-CN.md#subtraction-gate)
退役重复的普通工作 producer，包括与替代实现并行生成决策的 `v0` 投影，
并在同一切片收口重复的 Python/TypeScript 包装。
[C9 规划](https://github.com/loopx-project/loopx/pull/10024) 的现行路径只接收
Complete Turn 来源。已保存的执行尝试和受支持的回滚继续使用历史 envelope reader。

`--context-delivery off` 将同一决策以完整内联形式输出。保留普通机器调用方以及
[Codex 原准备态捕获恢复](../../../loopx/control_plane/turn_driver/codex_execution_preparation.py)
的这一用法。后者通过 `quota context-project` 同时关闭两层交付。
每条过渡适配器、模式或 `legacy_fallback` 路径都须具名活跃消费者和退役里程碑。
移除前，以使用量、原记录重放和回滚证据验证替代路径。

跨模式共用不变量检查，限制台账增长（参见对 `main@f15ebdd16b` 和 PR `#8266`
的审计）。退役须保留排他租约与围栏、默认拒绝的权限及 ACL 隔离、一次性结算、
同源反事实检查点和既有失败反例。

### 5.6 完整场景：预算改变，方法也应改变

以下时间均为**合成设计假设**，不是实测成本。已有有效 incumbent；新候选代理更好，但权威结果不变。剩余预算 90 分钟，最终确认预计需 25 分钟，读取/控制/恢复另留 20 分钟。

| 边界 | 判断、执行及原记录 |
| --- | --- |
| 状态与候选 | 保留相同候选/workload/revision 的测量和有效 incumbent。方案 A 用 45 分钟继续调参；方案 B 先用 15 分钟做区分性检查，再留 30 分钟按结果修复或换路。两者均另留确认及其他开销。 |
| 事前预期 | B 只在检查能影响后续选择时值得其成本：若尾部约束反例成立，停止扩大该代理上的搜索；若没有该反例，保留原路线并缩小不确定范围。把预期和条件留在原 `next_probe`/finding，不能事后补写。 |
| 选择与执行 | 示例选择 B，按原权限执行；记录实际方法、候选、耗时和偏离。若耗时超出预估，立即按剩余确认窗口重估，不借新 Turn 延长期限。 |
| 反馈改变下一工作 | 假设检查发现尾部反例。该结果推翻“可以直接扩大调参”的前提；下一实际工作转向修复该约束，并修订代理适用范围。仅写“已反思”不能完成这一步。 |
| 确认与终点 | 假设修复后的产物通过检查，但权威分数与 incumbent 相同；按冻结规则保留有效结果，记录全成本及未改善。不能据此宣称 B 优于 A，A 的反事实仍未知。 |
| 同状态、不同预算 | 若起初只剩 20 分钟，预计 25 分钟的确认来不及；不得照搬 B 或把未确认候选替换成成果。保留已验收产物，仅做仍可行的获准工作，或按原停止条件结束。 |
| 下一任务与校准 | 合格经验携带该尾部条件及反例，适用的新任务可提前验证；对应事前耗时/结果预测用于其范围内校准，任务选择仍比较剩余预算和替代路线。Skill 或 Meta Model 并非此步前置。 |
| 判断策略是否更好 | 沿原 pilot 对恢复等价的起点做匹配接续，后续按冻结策略评估新任务。比较终局成果与完整成本，保留失败；本例只说明反馈如何改变工作。 |

### 5.7 可选督办：管家如何跟进委派

管家通过督办确认委派的工作是否满足原要求、结果是否已回到原对话。

**按 Goal 或全局范围开启督办。** 一个管家可合并检查多项委派，无需给每个 LoopX Agent
配置督办任务。Goal 管家可由现有协调 Agent 担任，只跟进本 Goal 内的委派。
全局管家可跨已授权的 Goal 跟进自己的委派。两种范围可独立启用，均沿用原有权限。

**触发方式取决于管家如何运行。** 两种范围都可以使用以下任一方式。

| 管家的运行方式 | 何时检查 |
| --- | --- |
| 长程个人 Agent（Personal Agent）担任管家 | 管家随 LoopX 自主推进，在已有的规划或复盘环节检查未结委派。无需额外定时任务。 |
| 普通管家 | 用户按需启用一个 [Monitor Todo](../../reference/protocols/quota-monitor-observation-receipt-v0.md)（`continuous_monitor`）。到期批量观察，仅在出现值得处理的变化时交给管家判断。 |

两条路径复用同一组督办工具。工具按授权读取当前版本的委派回执、关联工作进展、
验收证据和剩余工作。Monitor Todo 可明确列出所需能力，声明本身不授予权限。
例如，接收方已回传部分结果且列出待验证项，管家应保留未完成项。
若关联工作已有新证据，即使没有新消息也不必催办。证据缺失时保留未知。
确需跟进时，管家沿原委派补充询问，按请求版本和停滞阶段复用已有催办回执，
避免两个入口重复提醒。执行前重新检查当前授权、停止状态和相关人工决策。

**迁移与验收**

先让 Goal 续跑直接读取工作状态，独立于巡检开关和故障退避。
保留现有委派跟进预置及用户配置，用同一组委派验证两种触发方式，再退役重复判断。
[Workbench](steward-unified-entry-v0.zh-CN.md) 保留会话授权和宿主操作，已归属 Goal 的会话只由原执行链驱动。
不新增督办调度器或每轮必经的管家模型调用。

关闭督办或巡检读取失败时，已启用自驱动的 Agent 仍应按原预算、权限和停止条件推进、
验证、重规划和结算。委派协议仍负责投递、原路回传及失败恢复。
关闭后，已排队的督办动作也不得继续催办。对照开启和关闭两组，核对实际交付、
漏跟进、重复提醒、额外模型调用和人工介入成本。

#### 5.7.1 Workbench 的职责迁移与代码退役

[#10982](https://github.com/loopx-project/loopx/pull/10982) 合入后，普通会话的恢复由
[Workbench 督办服务](../../../apps/workbench/packages/daemon/src/steward-supervision.ts)处理。
**管家判断是否需要跟进委派，Workbench 核对宿主授权并执行操作。** 下表列出当前职责。

| 已落地的职责 | 仍需保留或验证的边界 |
| --- | --- |
| 范围变更、派发和启动补查共用 `applyStandingGrant`。[Web 端](../../../apps/workbench/packages/web/src/loopx/supervision.ts)不再批量授权，也不从浏览器存储推断权限。 | 保留逐任务授权和跳过原因。再次启用范围可以恢复因范围关闭而撤销的授权，不能覆盖用户对单项任务的撤销。 |
| [派发](../../../apps/workbench/packages/daemon/src/steward-dispatch.ts)通过 `StewardDispatchSupervisionHooks`（`onTaskDispatched`、`isTransientRetryEligible`）绑定常驻授权与瞬态重试计划止损保护。主会话自动唤醒中继 `MainConversationWakeRelay`（`steward-main-wake.ts`）已彻底退役；子任务进展静默落盘至 SQLite、`StewardInbox` 与 `loopx-context main-tasks`（仅保留前端对历史存量 `child-task-report` 记录的只读时间线渲染兼容）。 | 自动重试前重查宿主授权与父会话原 Goal 实例。本机 30 秒督办定时器在 SQLite 状态与到期重试无变化时以 O(1) 静默短路。 |
| 按父会话定时汇总的路径已移除。普通会话仍用 `inspectTurn`、`detectNoProgressLoop` 和 `parseWorkerCloseout` 检查运行状态。 | 两种管家触发方式仍需在同一批已核实委派上对照[委派观察](../../../loopx/control_plane/collaboration/steward_monitor_presets.ts)的 `evaluateDelegationObservation`，核对遗漏、重复提醒和额外调用。 |
| Goal 接管的线程由原执行链驱动。本地恢复巡检不调用 Git，也不创建评审记录。关闭恢复后，`steward_task_list` 仍可读取普通任务本轮报告。只有显式请求评审且未指定结论时才调用 `observeReport`。执行方自述、缺项、空回复和 Git 状态只作为待核证据，已有决定仍可读回。[收件箱](../../../apps/workbench/packages/daemon/src/steward-inbox.ts)展示问题、告警和评审结果。 | 只有用户或获授权的管家显式提交验收或返工决定，`reviewTask` 才执行。保留两轮返工上限与用户明确再次打回的入口。返工轮次和回执随新一轮启动事务一起提交。关联任务按原始委派和当前修订号读取。 |

**切换边界。** 管家的观察范围与宿主的操作授权分开保存。开启 Monitor 不得自动授予重试或返工权限。
沿原派发记录核对委派 ID、版本、任务、Turn 和回传目标。向管家提供所需的状态和证据引用，
不复制会话全文。若两个入口同时要求返工，执行方按同一任务、Turn 和评审轮次只受理一次。
结果未知时先查原回执。Workbench 的临时错误恢复仍遵守认证失效和额度耗尽时的暂停条件。

**原会话回传。** 注册执行方统一使用 Core 的 `context_handoff`、接收方收件箱和原回传队列。
如需另做本地辅助工作，私有管家可在原会话调用 `steward_session_handoff`，
传入 `mode=spawn`、`delegation_goal_id`、`delegation_request_id` 和
`delegation_revision`。Core 核对来源会话与当前回执，每个修订只关联一个本地辅助任务。
用后三个字段调用 `steward_task_list`，可同时查到本地回合、Core 投递和结果回执。
首次响应丢失时，系统只读回一次原任务。读取不可用时，结果仍未知。
只有 Core 记录接收方结果是否送达。辅助证据不会触发验收，也不能改变回传对象。普通会话无需创建 Goal。

**各路径的早期验证。**

| 问题 | 观察结果 | 限制 |
| --- | --- | --- |
| 两个入口会重复评审同一份报告吗？ | [#11175](https://github.com/loopx-project/loopx/pull/11175) 的 `703547e451` 上，两次并发 HTTP 评审返回同一份待核验结论，只保存一条记录。基线保存了两条。 | 守护进程只在同一进程内共享进行中的评审，重启后失效。 |
| 重启后原会话能收到暂缓发送的通知吗？ | [#11177](https://github.com/loopx-project/loopx/pull/11177) 的 `a30dced58f` 上，编译后的 macOS 守护进程使用 SQLite 和模拟适配器，原路由未变时投递一次。解绑、更换 Goal、替换实例或为旧绑定补上实例时均保留待发记录，不投递。 | 新旧绑定都没有实例标识时，无法辨别同名 Goal 重建。此前 Linux 验证覆盖的是 `a4d34eacc3`。 |
| 修订后的请求何时超时？ | [#11200](https://github.com/loopx-project/loopx/pull/11200) 的 `de8b40c939` 上，请求在 00:00 送达，09:00 修订。到 12:59:59 两个 Core 入口均未提醒。13:00 接收方收件箱只显示一条第二版提醒，重放和两个入口的后续检查均未重复提醒。 | 使用 Debian ARM64、File 和 SQLite、受控时钟及本地收件箱。Goal 绑定缺失、正在退役或相互冲突时均未写入新回执。未测试外部投递。 |

在 #11177 的 `c54fda9fac` 上，主会话换绑 Goal 实例后，同一客户端请求的并发重试和落库后重试
均被拒绝。恢复原绑定后返回原任务。选择代理期间换绑不会占用请求键。仅凭客户端请求键无法
识别 Core 委派。在 #11200 的 `eab38c22db` 上，提醒缺少绑定时 Chat 保留原答复。补齐绑定后，
接收方只看到一条提醒。Workbench 能读回这段历史，尚不能证明守护进程完成了投递。

后续验证分别检查 Host 任务和 Core 回传。

- **Host 审批。** 在 #11177 的 `5ff19b4fdd` 上，替换父会话的 Goal 实例后，
  批准请求返回 HTTP 409，等待工作目录或会话空闲的任务也无法启动。四次独立启动守护进程，
  使用 SQLite 和模拟适配器，恢复原绑定后只启动一个 Turn。重复批准同一计划返回 404。
- **Core 回传。** #11200 的 `74620eeebe` 与
  [#11257](https://github.com/loopx-project/loopx/pull/11257) 的 `8fa5630850` 联测时，
  接收方采纳第二版请求，关联已领取且持有租约的 Todo。在 File 和 SQLite 上，结论都等到
  原 Turn 完成后才回传。回传进程在写入消息后立即退出，恢复时拒绝不匹配的 Turn，
  核对原消息后完成结算，未重复写入。Web 客户端通过本地代理和 Chat HTTP 服务读到一条回传。
  同一接收方另有进行中的 Host Turn，无法据此认定它对应这条请求。

**暂停后的恢复与跨页回读。** 本地组合采用已合入
[#11300](https://github.com/loopx-project/loopx/pull/11300) 的主干 `5541212279`
和 [#11313](https://github.com/loopx-project/loopx/pull/11313) 的 `3227b49666`。
在 File 和 SQLite 上，阶段回复后的 29 条消息使原委托卡片移出最新一页。
取消后再加载早期消息，只显示一张已取消卡片，任务不再活跃，也不再为已送达的阶段回复轮询。
验证经过 Chat HTTP 和 Workbench 代理，尚未证明 Host 派发与 Core 委派的绑定。

另一组督办验证使用相同的后端代码。轮询被拒后暂停督办，暂停期间没有唤醒。
重新启用后，只有到了新期限才新建 Turn。原记录未变，没有额外扣款或外发消息。
若仍在原期限内恢复，则复用原 Turn。

**验收示例。** 在没有子任务时开启督办并明确授权后续任务，关闭页面后派发任务，再重启后台并重开页面。
任务只能获得一次有效授权。随后撤销该授权，重开页面或后台补查均不得恢复它。
另用一项已获重试授权的任务模拟临时失败、重试成功、交付待核验。`StewardInbox` 与 `loopx-context main-tasks` 只记录一条待核验状态，不再向主会话主动注入隐藏唤醒 Turn。
在重试前关闭督办时，旧重试不得执行，原失败仍应可见。

先对同一批授权记录只读比较新旧判断，核对遗漏、误报和额外调用。
每次只切换一个范围内的一种动作，切换前核清在途操作，回退时沿用原回执。
独立运行的 Workbench 和无法关联委派的普通会话保留本地路径。
只有最后一个消费者迁出后，才删除对应的定时器、存储读写和兼容分支。
用 [Web 主会话](../../../apps/workbench/packages/web/test/main-conversations.test.ts)、
[后台督办](../../../apps/workbench/packages/daemon/test/steward-supervision.test.ts)和
[派工与实例隔离](../../../apps/workbench/packages/daemon/test/steward-handoff-instance-isolation.test.ts)测试验证上述场景，
包括越权读取、只读任务返工和跨实例越界操作均被拒绝。

## 6. 备选方案、参照与主要代价

| 方案 | 取舍与选择 |
| --- | --- |
| 只统一执行入口，或只增加记忆/回执 | 分别改善运行一致性或可追踪性，不能单独说明预期如何被反馈校正；作为具体接缝按需实施。 |
| 当前会话内完成方法反馈，再逐步校准 | **推荐。** 复用已授权会话、模型回复和原记录，先验证真实选择变化；额外成本是有界读取、判断、验证与关联维护。 |
| 立即新增独立 Controller、Meta Model 或全量训练库 | 可研究独立判断/价值预测，但增加调用、数据/模型维护、部署与恢复成本；仅在前阶段证据及原授权支持时推进。 |
| 保留所有旧路径并包统一门面 | 迁移初期成本低，但重复规则、测试和兼容负担持续增长；只允许有退出条件的过渡，不作为目标。 |

初始规模是单 Agent 工程或预算受限研究，再沿原 peer 合同验证接收方采用。无新相关判断时，相对原配置不增加模型调用、强制记录或远程评估；原 recall 保留既有启用策略。反馈在原回复中判断，不每个工具调用追加反思。来源变化或证据到达后的重估仍消耗原预算。

分开计量准入/交付、判断、执行/验证及后续经验/校准的延迟、token、工具/provider 调用、存储与人工介入；关注 p50/p95 和完整覆盖，未知不记零。复用版本化来源、有界视图和去重，不全历史重读、不每字段 RPC、不预加载全部能力。引入预测模型前需证明收益覆盖训练/推理、评估、分布变化维护及部署门槛；当前设计不要求新服务或模型依赖。

[预算研究说明](../../research/budgeted-research-planning.zh-CN.md)提供目标、理论条件与逐步学习依据；[Controller RFC](controller-executor-unified-contract-v0.zh-CN.md)持有执行融合。外部参照中，[LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence)支持恢复状态与跨任务经验分离，[Voyager](https://voyager.minedojo.org/)启发环境反馈与合格过程复用。这些映射是设计推论，不证明 LoopX 收益；云端隔离、计量及运维仍沿原 authority/quota 合同。本文没有新增性能或收益实测。

## 7. 安全、隐私与兼容

公开投影只保留必要事实、opaque 引用和 scope；原始聊天、轨迹、凭据、provider 正文及私有路径留在原边界。跨 Goal/Agent/corpus/revision 不自动合并，经验的撤销、过期和反例必须可读。

既有 context application 回执保持其产物含义；若具体 caller 增加决策关联，不能回填或重解释旧记录。可选字段只在合格 opt-in caller 注册，缺失不等于未采用或失败；不支持该字段的旧宿主不宣称具备对应关联证据。现有有副作用的 operation、严格 schema 校验及独立部署消费者仍各守原兼容要求。

可选建议失效保留原 fail-open 行为；不能吞掉权限、硬门、验收或原复盘义务。需要 authority 核验的操作缺证据时按原 owner 处理，不以 provider 不可用绕过它。

## 8. 迁移与回退

固定 base/head、真实 caller、旧义务及证据，复用同条件结果。先沿现有单会话决策路径选一个真实反馈需求，贯通事前预期、实际工作、反馈与下一判断；同时定位重复规则和缺失消费者。执行融合沿 C1/C4/C9 迁移 producer、consumer 与恢复，再退休旧正常分支；两条工作只按真实依赖排序，不互相等待全部完成。

接口改变时同步迁移调用方，保留公开/持久格式的明确兼容读回。为新准入选择已验收 profile；待处理 attempt 按原身份、Host 和回执恢复，不换 session 掩盖未知。可选记忆/校准失效回到原合法判断，禁用新增消费者只停止未来采用关联，不能撤销成果、改写预测/负结果或重复工作/扣额。后续模型更新须按原版本评价与晋升，不因召回一条成功经验自动推广。

## 9. 组合验证与验收

验证跨 owner 的真实行为，单模块细则仍沿原规范。先证明反馈改变实际工作，再分别证明预测质量和策略收益。

| 场景 | 组合必须证明的结果 |
| --- | --- |
| 相同工作跨入口 | 普通、wait、replan、Stop、中断/重放保持原义务、身份、一次结算和无重复宿主执行；迁移后共同规则只改一处，native/plain 对照保留。 |
| 从全局注册表链接的 Goal | 共享 runtime 与来源 runtime 分开时，quota 准入、Turn 命令与绑定 Turn 的写回先解析 Goal 来源。Stop 检查、执行准备、待处理恢复与原回执和日志读回均使用该来源。显式 runtime override 优先。来源缺失时，在启动受治理工作前拒绝。 |
| 预算或证据改变 | 相同状态但剩余预算不同，选择与确认计划重新判断；关键预期被推翻时有真实工作响应，支持原路线时允许有据继续。 |
| 多信号与可选能力 | 原触发/解除规则保留，完整复盘吸收局部证据；无新强制 Controller、全局 user gate 或逐工具反思。 |
| 过时、矛盾、迟到与未知 | 拒绝错范围/版本关联；预测先于结果且修订留历史，迟到证据归原实验，pending 不填零，未来事实不回填。 |
| 决策与真实执行 | 原决定、方法/候选、成本、独立结果和下一决定相互对应；声明、改名、上下文注入不能替代采用。若扩展 application，另验证原召回集与实际决定版本。 |
| 跨任务复用与学习 | 原证据及适用条件可追踪；拒绝撤销/过期/错 scope，保留反例。按任务/来源运行隔离评价，未选动作结果未知，记录不自动授权训练。 |
| C1 工作中卸载 Research wheel | 在[共用实装回归](../../../tests/test_core_research_distribution.py)中，先用同版 Core 和 Research 在已启用 Goal 上记录证据。卸载后，在同一个 Goal 执行历史 Turn 的原补读命令和新 Turn 生成的补读命令，核对证据范围、分页版本、只读行为和仅 Research 提供的命令被拒绝。重装同版后验证原补读及 Research 正常工作流。该证据同时覆盖 C1 上下文连续性与小内核安装和回滚。 |
| 关闭、故障、旧宿主与恢复 | 原合法工作和义务保持，无新增必需字段或评估调用；回放不重写旧预测、不双写/双扣；旧 context-applied 的方法采用仍未知。 |
| 效用与过程发布 | 预测校准、经验采用、同预算策略收益分别报告；成功不自动等于 helpful，Skill 的验证/发布/安装/激活分别读回。 |

**冻结版本的 Linux 覆盖。** 在
[`d402bc22b7`](https://github.com/loopx-project/loopx/commit/d402bc22b761aad7d1e59d189b847e053b819ce3)，
[原 Linux 任务](https://github.com/loopx-project/loopx/actions/runs/47184913271)收集了 44,321 项用例，
其中 41,061 项有结果。[补充任务](https://github.com/loopx-project/loopx/actions/runs/47269218908)
在 Linux x86_64、Python 3.11.18 下通过，补齐原任务缺少结果的 3,260 项。选中与报告的用例
标识摘要一致，与原任务的结果没有重叠，全部收集用例现均有结果。这份验收记录适用于该
冻结版本。后续版本需单独验收。

**Linux 安装版 Workbench 恢复。** 在
[`c5b76b3d23`](https://github.com/loopx-project/loopx/tree/c5b76b3d23e96b516ea724abf11530a8cd7be316)
上，Debian 12 ARM64 使用 `--no-service` 安装 Workbench，守护进程调用安装版 Core 2.4.3 CLI。
原生 Codex 0.177.4 使用 bubblewrap 0.8.0 和固定响应的本地提供方。File 和 SQLite 上缺少
`.codex` 目录时，Worker 命令都未启动。独立校验发现产物缺失，显式重试只重复校验，
没有调用宿主或扣额。

测试环境负责人补回目录后，新 Turn 完成原 Todo，后续修订沿用新的一对角色会话。
各后端共扣额两次，重放两次成功记录没有再扣额。守护进程重启后，三份回执均可由各自的
Controller 读回，另一 Controller 和 Worker 的读取均被拒绝。日志、会话原文和扣额记录
逐字节保留。本轮覆盖守护进程 API 与 CLI，未覆盖浏览器、Core HTTP 和自动恢复。

后续 Debian ARM64 验证使用 [#11172](https://github.com/loopx-project/loopx/pull/11172)
的 `8eea01935a` 和 Workbench `a4d34eacc3`。在 File 和 SQLite 上，重启后 Chromium 在
1280 和 390 像素宽度下都能显示失败和已提交的 Turn。CLI 不可用时，守护进程返回 409，
页面禁用发送。恢复 CLI 后读回同一 Turn 标识，日志、会话原文和扣额记录保持不变。

另一组 SQLite 对照保留全部受保护目录。将 `CODEX_HOME` 放在 `/tmp` 下时，沙箱启动器
无法执行。仅将程序移至 `/usr/bin` 仍失败。会话目录改放用户主目录后成功，工作区仍在
`/tmp` 下，Worker 权限配置保持不变。

Core 和 Research 2.4.1 的实装组合在 File、SQLite 上均通过共用回归。卸载后，历史
Turn 的原命令与新 Turn 捕获的命令均可分页读取同一 Goal 已确认和已反驳的证据。
过时游标要求从首页重读，只有 Research 提供的写入被拒绝。重装同版后恢复汇总和
记录命令。原捕获、注册表和结果日志逐字节一致，扣额为零。此结果覆盖本地安装和
补读边界。[实装回归](../../../tests/test_core_research_distribution.py#L628)

C1 本地组合还在 File 和 SQLite 上用固定回环响应执行了原生 Codex CLI。首个 Turn 在
两只 wheel 均已安装时结算。卸载 Research 后，新准入的 Turn 复用同一对 Controller 和
Worker 会话并独立结算。两份执行捕获都能分页读到同一组四条证据，旧游标在修订变化后被
拒绝。重装同版恢复了汇总和记录模板。补读和重装共新增零次模型请求、零次扣额，两份捕获、
Goal 注册表和 Explore 结果日志逐字节保留。

App 通过本机全局注册表打开原托管会话时，原生命令按注册信息解析 Goal 的来源注册表和
runtime。Todo 选择、租约准备、声明的验证和结算均使用该来源。重放返回原 Turn，来源缺失
时会在登记新 Turn 前拒绝。[App 托管会话回归](../../../tests/test_native_steward_turn_host.py)

托管会话的日历和结果回执也由原 Goal 保存。File 与 SQLite 回归验证，来源暂不可用时
日历任务停止准入，恢复后按原日程执行。完成回执的确认丢失并重启后，App 读回原 Task
结果，Host 执行和扣额各一次。定时会话周报重启后复用原消息及发布游标。
[日历任务回归](../../../tests/test_managed_session_calendar_tasks.py) ·
[会话周报回归](../../../tests/test_native_steward_reports.py)

对于已绑定 Todo 的 Turn，`turn plan`、`turn run-once` 和 `quota should-run` 通过同一个选择 owner 读取原心跳回执。依赖仍在等待时，原 Todo 的收尾命令继续可用，Host 启动被拦截。已准入的附着心跳尚无 Host 日志时，保留原 quota 恢复命令。显式指定其他 Todo 会返回 `heartbeat_receipt_identity_conflict`。收尾后原 Turn 保持关闭，新 Turn 可选择后继 Todo。[File 和 SQLite 回归](../../../tests/test_quota_bound_wait_recovery.py)

`refresh-state` 在结算准入和选择写回后的 hook 前复用同一来源解析。File 和 SQLite 都能
在原 guard 上收尾链接心跳，再用已有来源命令重放同一结果，扣额为零。共享 runtime 收到
配置的投影，原 Turn 的 guard 仍保存在来源 runtime。来源缺失会拒绝写回，显式 runtime
override 继续优先。[链接收尾回归](../../../tests/test_quota_bound_wait_recovery.py)
直接执行丢失收尾时，可以使用生命周期注册表声明的默认 runtime。
[生命周期收尾回归](../../../tests/control_plane/test_execution_loss_closeout_cli.py)

绑定 Turn 的 Todo 完成、替换和 replan 后继创建，沿同一来源读取原回执并执行变更。
完成操作也按该来源选择写回 hook。File 和 SQLite 的完成与替换回归覆盖来源缺失
拒绝和显式 runtime 优先。replan 后继创建沿用原义务，只在义务仍开放时准入。
[Todo 回执回归](../../../tests/control_plane/test_quota_settlement_cli.py) ·
[Replan 后继回归](../../../tests/control_plane/test_replan_successor_guard_reentry.py)

从链接入口执行 `todo receipt` 和 `todo result-read` 时也解析该来源。
来源恢复后，两个只读入口分别返回原操作回执和已验收的结果字节。
来源缺失时，Markdown 和 JSON 都返回诊断。
显式 runtime 选择优先。[File 和 SQLite 回读](../../../tests/control_plane/test_todo_completion_result_projection.py)

App 和 Lark 返回原生报告或定时任务结果前，共用 Core 现有的 Turn 回执校验。成果回执须匹配原 Goal、Agent、Todo 和 Turn 的结算身份，涵盖同一份冻结报告从已保存候选稿恢复的路径。恢复若无需启动 Host 即可补齐剩余效果，从原 Turn 日志核对完整写回与扣额。App 日历的首次回复保留在原 Turn，待 Core 回执通过校验且唯一的原结果事件与回复一致后发布。回执暂时读不到时，日历配置仍可读。证明恢复后，由原 Turn 归档回复，沿用已经执行的 Host 结果。Chat 响应丢失后，Lark 可以从原事件读回已提交结果。发布仍校验冻结正文和原受众。

实现通过隔离的 File/SQLite 真实入口验收，涉及其他 backend 时执行其原必需资格。App 和 CLI 的产品回读覆盖当前依据、原预期、负反馈、下一工作及未知。本 RFC 的飞书验收止于本地适配器。File 和 SQLite 用例覆盖原回执校验、Chat 响应丢失和从原结果事件恢复。真实飞书投递和服务端恢复尚未验证。[本地飞书回归](../../../tests/test_lark_steward_reports.py#L107)

效果验证复用[既有 pilot 与决策片段验收](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#action-value-episode)，冻结 task/model、预算/起点、可见信息、时间窗、分组与分析。分别改变执行拓扑、反馈指导或学习策略；保留强续跑对照、失败和完整成本。预测校准、同 checkpoint 接续差异、冻结后新任务收益分别判断；一题成功、token 下降或回执增长均不能替代它们。下文记录选定工程任务的本机从头配对结果。

### 工程工作流的本地配对验收

本 RFC 用下文的本地配对对照验收工程工作流。EdgeBench 单独评估更广的 Host 和工作负载。配对实测、失败组和缺失成本一并记录。判断相对收益仍需同条件下的验收结果和完整成本。

通过现有 LoopX Turn 入口，在隔离的本地后端使用原生 Codex CLI。对照当前方法策略
和同一入口加入预算化方法规划的方案。两组从相同的冻结输入开始，启动前固定产品与
Host 版本、模型、推理强度、可见证据、工具范围、验收器和完整资源上限。执行拓扑和
记忆设置保持一致。沿用既有 pilot 的从头配对口径并如实报告比较范围。进行 checkpoint
配对时，另行取得两组恢复到同一研究状态的独立证明。

先用一对用例验收运行器和独立评估，再为回执恢复、有界补读和任务接续各预选两个用例。
结果比较前固定每对用例的 Turn 数与时限，计入规划和验收开销。动作前保存预测，记录
实际采用的方法、独立结果以及对新证据的响应。成本包含模型用量、耗时、验证工作和人工
投入。保留失败和未结束的分组、已发生的成本及未知结果。预测校准使用预先设置的留出
片段，迁移收益另在策略冻结后测量。

**本机配对实施记录（2026-11-30）。** 在随后通过 [#9631](https://github.com/loopx-project/loopx/pull/9631)
合入的源码树上，用隔离的 SQLite 和相同的原生 Codex CLI 配置完成六对从头对照。每组最多一次
Host Turn，时限 180 秒。两种方法都通过 115/115 项独立产物检查。现行方法结算 5/6 次，有一条
Host 结果缺少必填的 `next_action` 字段。预算化规划结算 6/6 次。两组执行及验证耗时分别约 510 秒和
651 秒，共用准备耗时约 26 秒。规划组的未缓存输入和输出 token 均更多。实际计费和共同人工成本未计量。

**结算失败的敏感性复核。** 两组都成功结算的五对用例中，两组各通过全部 98 项独立检查，
规划组执行和独立验收多用 128.903 秒。六对用例逐一去掉任意一对后，规划组仍多用
65.490 至 148.036 秒。登记的对照保留全部六对用例及失败 Turn。

在双方都结算的五对用例中，原用量记录还显示，规划组多用 40,040 个未缓存输入 token、
81,024 个缓存输入 token 和 3,941 个输出 token。在这五对中逐一去掉任意一对，三类 token
和实测耗时的差值仍为正。给同一类 token 在两组采用相同的非负单价时，只要其中一项单价为正，
这五对用例的按量成本就更高。实际计费和共同人工成本尚未计量。

复核原始 Host 事件后，规划组的原生执行多用约 143 秒。首次可见检查前约 51 秒，从首次检查到首次通过约
22 秒，首次通过后约 70 秒。12 次执行都在首次检查前写下预测。5 次的方法描述超过收集器的 290 字符
上限，这一上限没有写进共同任务。已冻结的预测分析仍排除这 5 次。

沿用冻结的方法，两对留出任务中，两组分数分别都是 26/26 和 46/48。四个 Turn 均通过可见任务验证
并结算，第二项的两组均未通过独立留出验收。验收输入使用 `successor-ready`。两组原产物都查找
`successor_ready`，复跑时均在本应进入后继工作的两个用例返回等待。可见样例只覆盖了恢复原 Turn。
诊断时只修正事件名，规划组产物通过 48 项检查。现行方法产物还要求证据行含 `successor` 字段，任务在
请求中提供后继标识。再去掉这项额外字段检查后也通过 48 项。登记的验收采用两组原成绩 46/48。首次
运行受机器休眠影响，采用唤醒后复验的结果。复验中四组里有三组的事前预测可以核对。一条预测给出了
全过概率 90%，实际有用例未通过。两次通过验收且可
对照事前耗时预测的执行，分别比预测少约 159 秒和 234 秒。校准稳定性、迁移改善和策略收益仍待验证。
[复算分段计时、预测排除和冻结评估分数](https://github.com/loopx-project/loopx/pull/9668#issuecomment-7287223827)。

在预测能否通过全部留出检查时，现行方法在两项任务上的平均 Brier 分数为 0.4148。
规划组唯一计入原评分的事前预测得分 0.0324。将缺失预测的概率在 0 到 1 之间取值，规划组
两项任务的平均分范围为 0.0162 至 0.5162。这个范围包含现行方法的分数，现有数据无法判定
哪组校准更好。

**复核被排除的预测。** 四次原生会话都只写入一次预测文件，且早于首次可见检查和实现修改。
其中三份文件与已保存的预测摘要一致。规划组在恢复任务中写了 383 个字符的方法描述，
超过 290 个字符的限制。它预测全部通过的概率为 86%，原结果为 46/48，对应平方误差
0.7396。仅在敏感性分析中计入这条预测，规划组两项任务的平均分为 0.3860。两组各有
一项预测更准，两项任务不足以证明校准优势。原登记结果仍排除这条预测。

下一轮本地对照拟保留现行方法作为对照组。在共同任务里明示预测长度限制和精确输入词表，冻结能区分
可行动作的可见检查，单独保留留出验收。先预留最终验收预算，在新证据可能改变可行路径或能否验收时
再比较方法。任务进入重规划时，沿用 Stride 的 `next_probe` 记录预测、决定性证据和成本上限。

另行冻结的一对本机可行性试跑中，两组各运行一次原生 Codex Turn，时限均为 180 秒。现行方法固定先运行。
两组均通过全部 26 项独立检查，并在原 Turn 结算。执行加独立验证分别耗时 86.927 秒和 92.409 秒，共用
准备耗时 6.341 秒。按证据变化比较方法时，未缓存输入少 13,366 token，缓存输入多 14,720 token，
输出多 378 token。该固定顺序单对记录用于判断本机可行性，完整成本和跨任务收益仍待验证。

**选择性规划的新任务对照（2026-11-30）。** 沿用已冻结的选择性规划指令，在四个新任务上做配对对照。
两个任务的初始方案已经正确，另两个分别有分页缺陷和漏留最终确认预算的问题。两组都使用隔离 SQLite、
Codex CLI 0.172.0、中等推理强度的 GPT-5.6-Sol，每个任务各一次 Host Turn，时限 180 秒。同类型任务交替
两组的运行先后。两组各通过 134 项独立检查、结算四个原 Turn，分别保留两个正确方案并修好两个缺陷。
[LoopX 源码版本](https://github.com/loopx-project/loopx/tree/f2bd35df8ec4cd09119260bb8849db3d4c685f48)

计入准备、执行和独立验证，现行方法耗时 281.981 秒，选择性规划耗时 313.480 秒。选择性规划显式运行
六次可见检查，现行方法运行九次。选择性规划多用 27,056 个未缓存输入 token、87,168 个缓存输入 token
和 1,852 个输出 token。八次预测均先于首个可见检查。两组耗时预测的平均绝对误差分别为 97.9 和
68.6 秒。两组各有四次验收通过，样本缺少可用于校准的失败结果。两组运行期间均无外部人工介入，
账单和试验设计耗时尚未测量。当前样本未证实选择性规划能改善结果或降低已测成本。
[逐轮复算结算、独立检查、预测顺序及耗时误差](https://github.com/loopx-project/loopx/pull/9681#issuecomment-7292653898)。

**固定耗时基线。** 回顾性计算取早期现行方法中已结算且有可核对预测的四个 Turn 的剩余耗时中位数。
剩余耗时从首次观测到预测算至 Host 结束。同一个 61.7 秒的固定估计用于后续四对任务时，
现行组和选择性规划组的平均绝对误差分别为 17.1 秒和 21.7 秒。从早期拟合样本逐一剔除任意一条，
固定估计的误差仍低于两组各自的模型预测。两批任务的源码版本不同，后续两组均通过验收。
后续可在事前冻结该固定基线，继续比较耗时预测。

**产物检查与原 Turn 结算（2026-12-17）。** 在
[6060a05466](https://github.com/loopx-project/loopx/tree/6060a05466a15ae4e35aa003cab5aeb493fd1fd2)
上，单独的 SQLite 先导实验两组均通过 103/103 项检查并成功结算。
随后复用六个工程任务，交替安排两组的执行顺序。使用 Codex CLI 0.172.0 和
GPT-5.6-Sol，每组每题只运行一次 Host，限时 180 秒，无重试。
先导和后续六对共记录 165 条响应，逐条累加与原生 Turn 计数一致。下表排除先导，保留失败。

| 六个任务 | 产物检查 | 原 Turn 结算成功 | 工作耗时（秒） | 非缓存输入 | 缓存输入 | 输出 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 现行方法 | 115/115 | 3/6 | 753.342 | 168,182 | 1,920,847 | 30,640 |
| 选择性规划 | 115/115 | 5/6 | 632.535 | 132,678 | 1,440,993 | 26,913 |

只有两对双方都成功结算，且都是现行方法先执行。四次写回时，Todo 已由其他完成键结算。
这四次原 Turn 的扣额计数均为零，但都能读到持久化扣额事件。其中两个 Host 还在允许范围外写了临时文件。
截至第二次调用可见检查，两组非缓存输入分别为 87,082 和 87,281 个 token。
后续工作还包括修改和结算，无法把总用量差异单独归因于规划。

成功结算的八次预测全部高估了剩余耗时。两组平均绝对误差分别为 143.1 和 116.4 秒。
事后沿用前文的 61.7 秒固定估计，误差分别为 15.2 和 27.3 秒。四次失败均未观测到验收完成时间。
任务有复用，两组结算成功的任务集合不同，部分本地验证并行运行，账单和人工投入缺失。
预测校准、新任务迁移及完整成本收益仍待验证。[逐题结果和用量明细](https://github.com/loopx-project/loopx/pull/11393)。

**已保存会话的逐请求用量。** 下列三组对照的 24 个会话均完成逐请求与原生累计计数的对账。
请求按模型响应标识去重。已保存的轨迹中没有压缩请求，两种累计口径在这些会话中相同。

| 登记的对照 | 已核对会话 | 现行方法请求数 | 规划组请求数 |
| --- | ---: | ---: | ---: |
| 六对从头对照 | 12/12 | 50 | 54 |
| 两对留出任务 | 4/4 | 17 | 21 |
| 四对选择性规划 | 8/8 | 27 | 30 |

请求数计入从头对照中未结算的 Turn，也计入留出任务失败的两组。各组对照中，规划组记录的请求数均更多。
计费和试验人力仍未测量。[逐会话对账回执](https://github.com/loopx-project/loopx/pull/9716#discussion_r4750685001)和
[逐请求对账契约](../../reference/trajectory-assessment.md#reconcile-request-and-compaction-coverage)。

**额外请求发生在哪个阶段？** 同一批 24 个会话中，175 次工具调用均与返回匹配。
以首次通过可见检查的工具返回为界，发起该检查的请求计入前段。51 次可见检查和
45 次文件修改都与保存的任务轨迹一致。每个会话在最后一次工具返回后都有一次最终模型回复。

| 对照 | 截至首次通过的请求数，现行 / 规划 | 此后请求数（含最终回复），现行 / 规划 | 此后规划减现行的未缓存输入 / 缓存输入 / 输出（token） |
| --- | ---: | ---: | ---: |
| 从头运行六对 | 36 / 36 | 14 / 18 | +875 / +152,704 / +2,381 |
| 留出两对 | 13 / 12 | 4 / 9 | +1,430 / +176,768 / +484 |
| 选择性规划四对 | 20 / 21 | 7 / 9 | +162 / +77,568 / +742 |

首次通过后，现行方法再次运行可见检查四次，规划组三次。只有一次后续实现修改，
发生在依赖与预算任务。用登记的评估器回放，修改前后都通过 25/25。
另外两个探针揭示了差异。修改前，请求和任务都缺失 Goal 标识时仍会选中 Todo，
依赖项含嵌套列表时会抛出类型错误。修改后两种情况都不选任务。只看首次通过会漏掉
这项修复。补充探针不改变登记成绩，token 计数也不能证明实际账单金额。

**首次可见检查通过后还花了多久？** 从该工具返回到原生会话完成，12 对中有 9 对规划组用时更长，
三组分别为 4/6、2/2 和 3/4。两对留出任务中，规划组到该工具返回时累计快了 16.213 秒，
此后到原生会话完成又多用 15.105 秒。两组仍在同一个留出任务上失败。

| 规划减现行，合计秒数 | 到首个 token | 首个 token 到首次通过 | 首次通过到原生完成 | 其余执行时间 | 独立检查 | 合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 从头运行六对 | +8.361 | +64.732 | +69.918 | −1.330 | +0.051 | +141.732 |
| 留出两对 | −0.619 | −15.594 | +15.105 | +3.001 | +0.205 | +2.098 |
| 选择性规划四对 | +3.451 | +15.728 | +15.848 | −1.375 | −0.016 | +33.636 |

原生完成记录提供总时长和首个 token 延迟。从原生总时长扣除工具返回至完成的间隔，
得到首次通过前的耗时。日志中的启动事件比反推起点晚 35–106 毫秒。其余执行时间为
外层命令耗时减去原生时长，包含启动和返回。未结算的尝试也计入。

| 执行加独立检查，秒 | 现行 p50 / p95 | 规划 p50 / p95 |
| --- | ---: | ---: |
| 从头运行六对 | 86.375 / 89.204 | 97.392 / 164.971 |
| 留出两对 | 96.079 / 103.091 | 89.897 / 111.371 |
| 选择性规划四对 | 61.635 / 86.920 | 64.083 / 109.609 |

按最近秩法计算，这些小样本的 p95 都是最大值。两表均不含准备时间。前两批两组合计准备
分别用时 25.836 和 10.298 秒。选择性规划试验中，现行和规划组分别准备 13.521 和 11.384 秒，
另有共用准备 0.002 秒。经过时间不能确定 CPU 用量或账单。

**两组是否同时看到相同工具？** 24 个会话最终看到的工具清单相同。19 个会话在第一次和
第二次工具调用之间才看到一个延迟加载的命名空间，另外 5 个会话启动时就能看到。
有 3 对任务的可见时间不同，都是规划组较晚。没有调用点名使用该命名空间。
所有用户角色输入都早于第一次工具调用。准备、监督和评审所需人力仍未计量。

只看工具可见时机一致的任务，剩下 4 对从头对照、全部 2 对留出任务和 3 对选择性规划任务。
规划组分别多用 2、4、3 次模型请求。第一组中规划组仍多结算一个 Turn，后两组结算数持平。
这项事后检查保留了原有失败，不改变登记评分，也无法单独确定工具可见时机的影响。

**预算与反证（2026-11-30）。** 两次原生 Codex Turn 使用同一合成任务和已验收产物作为起点，
各用隔离 SQLite，Host 时限均为 180 秒。用例只调整剩余评估额度。剩余 3 个额度时，Host 保留原产物，
未消耗评估额度。剩余 7 个额度时，探测发现 4 个尾部违规，反驳了初筛的零违规预测。Host 读到该结果后
才修正候选，随后对这份产物确认了尾部值保真和普通行改进。探测和确认共消耗 6 个额度。

两轮各在原 Turn 的任务后置检查通过 12 项独立验证，并各结算一次。重放均未再次执行 Host、写回或扣配额。
这组固定顺序的结果验证了约束变化后的本地行为。策略收益仍需可比预算和完整成本证据。
[LoopX 源码版本](https://github.com/loopx-project/loopx/tree/1af849a8a45aebe62fa447ae6f73accf21a4ed6c)
[按原 Turn 核对预测、反证、产物与结算](https://github.com/loopx-project/loopx/pull/9683#issuecomment-7294469329).

**Host 时限下交给独立验收（2026-12-01）。** 在两个预先冻结的本地任务中，对照现行提示和提前交验
提示，两组使用同一个强制后置检查。两组均用隔离 SQLite、原生 Codex CLI 0.172.0 以及中等推理强度的
GPT-5.6-Sol。每个任务每组只有一次 Host 尝试。表中同一任务的行顺序即两组的执行顺序。

| 任务与 Host 时限 | 分配的提示 | 事前预测原 Turn 验收概率 | 原后置检查 | 扣额次数 |
| --- | --- | --- | --- | --- |
| 回执恢复，75 秒 | 现行方法 | 90% | Host 停止未确认，未执行 | 0 |
| 回执恢复，75 秒 | 提前交验 | 88% | 80/80，已结算 | 1 |
| Research 分页补读，120 秒 | 提前交验 | 92% | 51/51，已结算 | 1 |
| Research 分页补读，120 秒 | 现行方法 | 97% | 51/51，已结算 | 1 |

首轮没有持久化写回和扣额。终止后用摘要匹配的同一产物单独诊断，通过 80/80 项，原后置检查仍未执行。
三个已结算 Turn 重放均未再次启动 Host、写回或扣额。在分页任务中，提前交验提示组在原生启动后 55.320 秒交验，现行提示组为 48.669 秒。
计入准备到验收，两组分别用时 68.365 秒和 62.202 秒。失败轮缺最终模型用量，实际账单和试验设计耗时尚未测量。
本次原 Turn 验收差异只出现在一对紧时限用例里。策略收益与预测校准仍需可比证据。
[逐轮核对实际交验、原后置检查与重放](https://github.com/loopx-project/loopx/pull/9688#issuecomment-7296065904)。
[LoopX 源码版本](https://github.com/loopx-project/loopx/tree/21c6ddf4782617b2eec4f733010bf8c79ed7e3d2)

**跨任务 Recall 对照。** 在
[`e3973d33ea`](https://github.com/loopx-project/loopx/tree/e3973d33eaa652fa945ca3d7bb43d168e260930e)
上，四对 SQLite 任务均使用 GPT-5.6-Sol、中等推理强度，每组各一个 Turn，宿主限时 150 秒，
验证限时 12 秒。每类任务均覆盖两种执行顺序。表中各列按 Recall 开启 / 关闭列出合计值。
耗时包括准备、执行、独立评估与日志核验。每类任务还向开启组计入一次提供方冷启动和经验写入成本。

| 任务 | 独立检查通过数 | 原 Turn 结算数 | 观测请求数 | 耗时（秒） | 子进程 CPU（秒） |
| --- | --- | --- | --- | --- | --- |
| 通知 | 26 / 26 | 2 / 1 | 16 / 26 | 195.44 / 209.43 | 9.80 / 7.74 |
| 重试条件 | 28 / 28 | 2 / 2 | 17 / 22 | 197.40 / 217.70 | 9.13 / 8.72 |

八次运行的 73 次原生工具调用均按调用 ID 匹配到返回。通知组开启和关闭 Recall 时分别调用
14 / 24 次，重试组为 15 / 20 次。到决策回执为止分别少 10 和 6 次，之后分别持平和多 1 次。
两组 Turn 日志的逻辑大小分别增加 49,579 和 45,082 字节，未计共享存储和峰值占用。

通知对照组的失败计入合计。另一次预试因磁盘耗尽而中止，未完成配对。重试条件任务开启 Recall 后，
原生记录显示决策回执前少用 47.78 秒，之后多用 4.37 秒。宿主耗时预测的平均绝对误差为
18.10 / 45.31 秒，事后按组用先前通知任务的均值预测则为 2.48 / 1.59 秒。两类任务的记录合同
不同。产物 Brier 分数持平，开启组的结算 Brier 分数更差（0.00820 / 0.00745）。校准和稳定
迁移仍待验证。账单、人力和运维成本尚未完整计量。

**提交时，耗时预测还有可能成立吗？** 八次预测都低于宿主实际总耗时。归档通知和预留释放
两个对照样本都预测总耗时为 45 秒。从原生任务启动到调用记录工具时，已分别过去 49.955 秒
和 51.120 秒。调用时间能确定提交时刻，无法确定预测形成的时间。

事后用不区分组别的方法对照。对先前的每次通知任务，用宿主总耗时减去调用记录工具时的
原生已用时间，保留失败的对照样本。平均差值为 45.438 秒，包含原生会话外的开销。
在重试任务提交预测时，给原生已用时间加上这个差值，平均绝对误差为 6.52 / 4.82 秒。
只用先前两组合并的宿主平均耗时预测，误差为 9.07 / 13.14 秒。每组只有两个重试样本，
两种方法的误差都低于原预测，但都没有事先选定。

**换一类任务后，已用时间还有帮助吗？** 第二次回顾性对照按实际执行顺序划分样本。
下文两轮回执读取任务都早于通知和重试任务。前后各八次尝试都保留失败样本。
原生程序、模型、推理强度、存储和 150 秒上限相同，源码版本和记录决策的方式不同。
以调用写入决策的工具为界，早期样本的宿主总耗时减去原生已用时间，平均为 54.095 秒。

| 后续任务宿主耗时平均绝对误差（秒） | 提交的预测 | 早期宿主耗时总均值 | 原生已用时间加 54.095 秒 |
| --- | ---: | ---: | ---: |
| 通知（4 次） | 23.42 | 15.86 | 9.02 |
| 重试（4 次） | 31.70 | 12.01 | 3.31 |
| 合计（8 次） | 27.56 | 13.94 | 6.17 |

计入已用时间的估算有六次偏高。分别只用早期第一轮或第二轮估算，合计误差为
6.65 秒或 5.75 秒。第二轮有一次对照把决策写入和第一次修改读取器放在同一个补丁中。
从早期样本中去掉这次对照，合计误差为 6.30 秒。开启 Recall 的两次通知任务中，
提交的预测略准（8.12 秒对 8.44 秒）。后续前瞻评估应保留已用时间对照。
这些观察尚不足以采用新的调度规则或认定成本下降。

**只看双方原 Turn 都结算的任务，结论有什么变化？** 上表保留失败的对照。在双方均结算的三对任务中，
开启 Recall 少用 8 次请求、4,559 个未缓存输入 token、371,328 个缓存输入 token 和 1,322 个输出 token，
子进程 CPU 时间增加 1.86 秒。按原登记的配对数均摊启动与经验写入成本，这三对任务快 9.70 秒。
若由它们承担两类任务的全部启动和经验写入成本，反而慢 3.03 秒。再去掉 sealed-release 一对，
未缓存输入也反转为多用 2,211 个 token。这是看到结算结果后选出的子集。

另一次迁移验证使用
[`5635f4e66f`](https://github.com/loopx-project/loopx/tree/5635f4e66f87c80b5df2c7ae4f993e66df1fcbbb)。
两组各通过 24 项独立检查，各结算两项任务中的一项。开启组结算的是当前回执任务，关闭组结算的是
旧版字段缺失任务。在已观测的记录中，开启组多用 10,726 个未缓存输入 token，少用 592,256 个缓存输入
token 和 1,624 个输出 token。关闭组一次中止的尝试缺少完整用量。两组结算数相同，完成的任务不同，
无法据此认定同等成果的完整成本下降。

这两项迁移任务中，开启组实测总耗时少 81.98 秒，子进程 CPU 时间多 0.73 秒。将冷启动的
23.36 秒计入开启组，预检准备时间各自承担后，耗时差缩小到 52.06 秒。从服务就绪到开跑还剩
262.43 秒无法归属，其中包括检查和可能的空闲时间。若开启组额外承担的开销比关闭组多出
52.06 秒以上，耗时结论就会反转。中止的对照会话有 17 条不同的响应，最后一次累计计数与前一次
相同，不能重复累加，也不能据此排除未计量的请求。

**两项任务都结算后，耗时结论如何变化？**
[修复最终答复的传递](https://github.com/loopx-project/loopx/pull/10518)后，两组均结算两项任务，
各通过 24 项冻结检查。任务、顺序、模型和 Host 二进制相同。复测时代码已变，首轮两次失败仍计入记录。

| 第二轮两项任务合计 | 开启 Recall | 关闭 Recall |
| --- | ---: | ---: |
| 执行耗时，含准备、评估和回执核验 | 148.25 秒 | 243.90 秒 |
| 实测预检准备时间 | 15.98 秒 | 6.81 秒 |
| 已记录的模型请求 | 17 | 26 |

第二轮从首次创建服务进程 PID 文件到最后一次写入关闭日志，共 496.99 秒。
首次启动在写入经验时失败，耗时 23.47 秒，间隔 32.02 秒后重启。
把表中两行计时之外的 82.04 秒全部归给开启组，该组在这个窗口内仍**快 4.44 秒**。
这已包含首次启动失败、重启间隔、成功启动和审计开销，不能再重复计入。

**跨两轮计算首次交付，结论会反转。** 每组每项任务只统计到首次结算，共六次尝试。
未分摊公共准备和预检时间时，开启组在当前版回执任务上快 170.11 秒，在旧版字段缺失任务上慢
53.10 秒。将首轮冷启动、38.08 秒的经验写入与回读窗口，以及第二轮上述全部剩余时间计入开启组，
再按组计入六次尝试的预检准备时间，开启组**慢 38.02 秒**。若计入全部八次预检准备时间，
开启组**慢 42.21 秒**。这两种事后分摊仍有首轮 224.35 秒无法归属。中止请求的尾段、服务端 CPU、
修复投入、人工和账单仍未知。两种比较都无法证明完整成本降低。

**首次请求的缓存命中量会改变比较结论。** 我们将 89 条请求记录逐一与原生 token 快照核对。
首轮开启组的首次请求合计多输入 5,068 个 token，少命中 25,856 个缓存 token。
计入首轮全部请求后，开启组多用 10,726 个未缓存输入 token。第二轮开启组的首次请求
反而多命中 12,928 个缓存 token，整轮少用 34,276 个未缓存输入 token。

若保持后续请求不变，假设两组首次请求命中的缓存 token 数相同，开启组两轮将分别
少用 15,130 和 21,348 个未缓存输入 token。该敏感性分析改变了首轮差值的方向，
无法补回中止请求的尾段或推算新一轮账单。后续配对试验应单独记录首次请求的缓存命中量。

**缺失租约暴露了迁移边界。** 第二轮保存的四个读取器重放通过全部 48 项冻结检查。
对原本可重试的记录，额外删掉两个租约字段后，当前版开启组仍重试，关闭组暂停。
若两字段均为 null，当前版两组都重试。旧版两组在两种情况下都暂停。
缺乏同一租约的证据时，重试没有依据。追加诊断不改变冻结成绩。
旧版开启组还在判断枚举字段中附带了解释，不能据此认定获得了符合契约的采纳决定。

**哪些检查要求在新输入上决定重试？** 第二轮按两组分别计次，48 项中有 8 项重复了可见示例，
其中包含全部应重试的记录。其余 40 项都应暂停。按 JSON 类型和值精确查找可见示例的答案，
查不到就暂停，也能通过全部 48 项。始终暂停能通过 44 项。

我们把每条可重试记录的两个租约标识换成相同的新值，再只改当前租约，构造失配对照。
四个原读取器都在匹配时重试、失配时暂停。查表对照漏掉全部四次重试。
这项事后诊断能区分读取器与查表对照。开启组和关闭组都通过，无法证明 Recall 带来了收益。
后续比较应在执行前留出未展示的匹配与失配样例，并与可见示例分开计分。

**读取器能通过彼此的检查吗？** 我们从八份探针脚本和七次成功执行的内联检查中恢复了测试输入，
其中内联检查包含 48 个用例。一次命令被拒绝，只计入随后成功的重试。每个最终读取器都通过了自己的检查。
按 JSON 类型和值去重后，我们用原验证器对每轮的当前协议回放 11 个用例，对旧协议回放 12 个。
两轮合计，两组各通过 43/46 项。每组四个读取器中各有两个出错，其中一个已完成结算。

首轮开启 Recall 时，当前协议读取器遇到租约标识 `1` 和当前标识 `true` 会暂停。
第二轮该组读取器却对这条记录和两个标识都缺失的记录发起重试。第二轮对照组也对混合类型重试，
但会在两个标识都缺失时暂停。混合类型超出了原有字符串示例的范围。
这项事后检查保留原冻结成绩。后续试验应在执行前为两组固定相同的身份判断用例，
并报告后续读取器能否保留先前的正确判断。

**CPU 统计到哪里为止？** 在 Debian arm64 上单独复验
[Codex CLI 测试套件](https://github.com/loopx-project/loopx/blob/abffdabf9722244f4ac8962e594a65598c76f324/tests/test_loopx_turn_codex_cli.py)，
使用脚本模拟 Host，125 项通过。从启动测试到测试进程退出，Linux cgroup 记录了 30.115 CPU 秒。
只统计运行器已等待回收的子进程得到 20.051 CPU 秒。测试退出时仍在运行的 OAR 服务及其已回收的子进程
合计约用 10.01 CPU 秒。后续试验应计量整个进程组直到关闭，并单列共享服务的开销。
这次复验无法还原历史成本。

**来源任务的检查能直接迁移吗？** 在 Debian arm64 上使用
[验证版本](https://github.com/loopx-project/loopx/commit/e4c7b9ddb8976645a6ce8508d97a0093a0ed119d)
另做一组试验。本地 Qwen2.5 Coder 3B 模型分别在开启和关闭 Recall 时，为四个新租约协议各选一条判断规则，
每次四选一。两组都结算了 2/4 个任务，通过 44/48 个用例。只有十进制键任务的选择不同。
汇总四个任务，开启组误放行 1/40、误拒绝 3/8，对照组分别为 3/40 和 1/8。
两条十进制键规则都被独立验证器拦下，未结算。

事后回放发现，来源任务会放行两个相同的字符串（`"a"`、`"a"`），四个接收协议都应拒绝这对输入。
八条选中规则中，唯一复现全部四个来源答案的恰好是开启组的十进制键规则。
可以复用探针输入，但应根据接收协议重新确定预期决定。此次回放保留原始成绩，无法说明模型为何这样选择。

统计到进程组关闭，开启组四个单元合计消耗 60.174 个虚拟机 CPU 秒，对照组为 38.710，
来源单元另用 4.590。开启组每次多输入 174 个 token。宿主机、环境准备和人工成本仍不完整。
这组同类任务的选择没有证明净收益。

**首条经验相关，能改变实现选择吗？** 检索前，我们在已知主题内固定了三个新任务
（按类型统计重复标识、统计 ASCII 键冲突、枚举跨午夜时段），另设一项无关的校验和任务。
每题有四种可执行实现，轮换顺序让正确答案在每个位置各出现一次。每对开关试验共用
相同的顺序和完整需求。只有全部输入都符合独立参考实现才算通过。

在 `691a6e7625` 上，本地 OpenViking 对三个相关任务都把对应经验排在首位。
每个任务在同一开关条件下的各次轮换共用一份 Turn Recall 结果。Debian 使用另一套
运行时回放相同提示和 Qwen2.5 Coder 3B 权重。每行统计三个任务的 12 对排列，
不能视为 12 个独立任务。

| CPU 运行环境 | 12 对排列中的通过数（关 / 开） | 输入 token（关 / 开） | 推理进程 CPU 秒（关 / 开） |
| --- | ---: | ---: | ---: |
| macOS, Ollama | 6 / 6 | 2,188 / 6,496 | 79.94 / 194.31 |
| Debian arm64, node-llama-cpp | 5 / 5 | 2,176 / 6,484 | 83.72 / 201.01 |

相关任务没有一对从失败变为通过或从通过变为失败。macOS 上有两对选择了不同的错误实现，
重复标识错误增加 122 个，时段错误减少 552 个。Debian 上相关任务的每对实现都相同。
只有无关对照在 Debian 多通过一个排列（从 0/4 到 1/4，macOS 两组均为 0/4）。
表中未计检索、验证、环境准备及人工成本。本地选择不能证明真实 Turn 结算或净收益。
将收益归因于召回前，需按接收任务验证改动。

### C1 原生 Host 冷启动完整上下文对照

2026-12-01，旧 quota packet 和当前 Complete Turn 在隔离 File 存储上执行同一个末尾 Todo，读取同一份不可变证据。
两组均使用 Codex CLI 0.172.0、中等推理强度的 GPT-5.6-Sol 和一次 180 秒上限的冷启动尝试。
旧 quota 组先跑。工具在限制联网的工作区内运行，并显式选择固定 checkout 的可执行文件。
旧版仅在本地移植已发布的 stdio Effect 传输。原版 TCP 与移植版 stdio 生成的结算计划摘要一致。
现有 12,000 和 64,000 字节的脚本化终结用例中，两者的请求字节数相同，扣额和终结状态也一致。
先前原生尝试受工作区 TCP 限制，或因 shell 选到另一份已安装的 LoopX，均在准入前失败。
[旧版源码](https://github.com/loopx-project/loopx/tree/513b6f168a405d5c071c79ae23fb18d2b4f5ae5d)
[已发布的 stdio 传输](https://github.com/loopx-project/loopx/pull/9140)
[当前源码](https://github.com/loopx-project/loopx/tree/1bdf851e9447bc7c22ab29d10948a674bf4687c4)

| 契约 | 准入输出字节 | Host 工具调用 | 未缓存输入 token | 已缓存输入 token | 输出 token | 准备至回执复核 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 旧 quota packet | 55,307 | 11 | 47,345 | 499,072 | 4,332 | 119.957 秒 |
| Complete Turn | 48,610 | 12 | 53,753 | 573,312 | 4,828 | 134.535 秒 |

两组 Host 均读到原证据，原 Turn 各准入一次、扣额一次，且终结回执通过独立读回复核。
Complete Turn 由运行时负责扣额，额外一次捕获内容补读返回了 52,018 字节。
本对照中耗时和模型 token 均更高。实际账单和试验设计耗时尚未测量。

脚本化 CLI 复演使用了同一个 Complete Turn 源码版本和原用例证据。指定
`--context-delivery off` 时，内联 JSON 与原捕获解析为同一个对象，其中包含原结算计划。
两组均校验原证据，各准入和扣额一次，并独立读回原终结回执。额外读完整捕获返回
53,445 字节，工具调用从五次增加到六次。下一轮原生对照须记录工具输出截断和模型实际保留的
上下文，据此判断额外读取的原因。

[C1 默认采用](controller-executor-unified-contract-v0.zh-CN.md#默认采用与退役资格)
使用下方中断恢复与热接续证据，各自以对应场景为限。

[逐轮重算原生观测并复现旧版移植源码树](https://github.com/loopx-project/loopx/pull/9695#issuecomment-7298924474).

### C1 原生中断后的恢复

2026-12-01，另一组 File 对照在相同证据和完整投影下运行，使用 Codex 原生 App server 0.172.0
和中等推理强度的 GPT-5.6-Sol。Complete Turn 先跑。每组只尝试一次，准入和恢复时限分别为 45 秒和 180 秒。
原准入返回后，App server 立即中断原生 Turn。同一会话的第二个原生 Turn 补读原捕获并继续同一个 LoopX Turn。
原捕获字节不变。两组都只准入一次，以零扣额进入中断，恢复后各扣额一次，且原终结回执经独立读回验证。
每组恢复时各有一次补读遭拒，后续补读成功并继续结算。

| 契约 | 恢复补读次数 | 未缓存输入 token | 已缓存输入 token | 输出 token | 准备至回执复核 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Complete Turn | 3 | 72,308 | 552,576 | 4,649 | 125.920 秒 |
| 旧 quota packet | 6 | 81,232 | 767,488 | 5,495 | 148.501 秒 |

这对恢复用例中，Complete Turn 的实测耗时和模型用量更低。上面的冷启动对照观测到更高耗时和用量。
两对均为固定顺序。写回后中断仍需单独验证。
[逐轮重算中断恢复、原回执与用量](https://github.com/loopx-project/loopx/pull/9695#issuecomment-7299508121)。

**回执被拒后的重试。** [#11170](https://github.com/loopx-project/loopx/pull/11170)
的 `193ed3c434` 使用 Codex CLI 0.172.0 和本地固定响应，在 File 和 SQLite 上分别验证。
首份回执缺少必要的后继任务。替换会话绑定后，每种存储连续两次拒绝重试，原日志不变，
没有请求提供方。恢复原绑定后，同一 Turn 只提交一个后继、扣额一次。预览和终态重放均未
改变会话记录或扣额次数。修正后的响应由测试提供，模型是否采纳重试指引仍待验证。

### C3/C4 同一 C1 Turn 的原生角色恢复

File 与 SQLite 各用隔离的 `turn run-once`，沿现有 `generic-cli` 接口提交一份 Complete Turn v1
Host 请求。演练启动两路真实 Codex app-server 0.172.0 会话，由本机固定响应替代模型推理。
源码含 [原生会话绑定持久化改动](https://github.com/loopx-project/loopx/pull/9914) 的
`7ba31aaacd`。Controller 读取完整上下文。Worker 只收到限定范围的指令，通过普通工作目录工具
写入初版产物并报告测量值。Controller 对照实际产物后发出修正指令。

演练断开 Controller，并中断 Worker 正在运行的原生 Turn。原生读回确认中断，迟到响应没有改变
产物或进入返回结果。两路各自恢复原会话 ID。Worker 应用修正，原 Controller 返回结构化结果。
Worker 的权限限于工作目录。其实测工具能写入获准产物，对目录外合成 Core 文件的读取和写入均被拒绝。
复验固定使用原生可执行文件，受限环境无需加载包管理器的 Node 启动脚本。

两个后端都由 Core 独立验证修正版产物，各在原准入 Turn 结算一次。重放读取原回执，Host 调用
和扣额均没有增加。

后续演练在确认中断后关闭两路原生会话，并退出适配器。File 和 SQLite 各记录一次失败尝试，
扣额为零。普通重放读回这次失败，未启动 Host。显式重试启动新的适配器，核对原 Turn、C1
输入及初版产物摘要，从原生历史复核中断，再恢复两路原会话。独立验证器在原 Turn 和原结算
身份下验收修正版。每个后端记录两次 Host 尝试，合计扣额一次。File 的初版产物被改动，以及
SQLite 的恢复记录绑定错误 Turn，均在重开两路会话前被拒绝，扣额为零。

另一组演练在已派发且 Core 尚未记录 Host 结果时终止 Core CLI。两个后端的原日志在显式重试时
均返回 `host_outcome_unknown`，保留原尝试和结算身份，没有启动新 Host 或扣额。上述结果覆盖
试验适配器实际走过的源码 CLI、原生传输和恢复边界。产品的角色与世代绑定、产品适配器恢复、
Workbench 接入以及可比成果和完整成本仍待验证。

无界面版本沿同一 `generic-cli` 试验入口运行 Codex CLI 0.172.0 的 `exec` 和 `exec resume`。
File 与 SQLite 每个用例启动五个原生进程，Controller 和 Worker 各有一个会话 ID，合计恢复
三次。Controller 收到 C1 输入，读取初稿，要求修正并复核修改后的产物。Worker 在同一工作
目录内使用限定工作区权限，工具能够更新产物，读取和写入工作区外的合成文件均被拒绝。
Core 的独立校验通过后，两个后端各扣额一次。重放返回原回执，没有再次启动 Host。更换独立
校验条件后，两个后端均拒绝同一产物，扣额为零。原生进程使用本地固定模型响应。本轮验证了
试验的无界面传输，产品适配器仍需接管角色选择、持久绑定和恢复。

App-server 与 headless 的历史结果见[试验回执摘要](mechanism-convergence-and-learning-loop-v0.md#c3c4-trial-receipt-summary)。
[12 月 4 日复跑记录](mechanism-c3-c4-recovery-observations-2026-12-04.json)按用例和后端列出
观测结果。输入记录固定仓库 fixture，并在归一化临时根目录后对初始 Goal 和 registry 取摘要。每行把用例
和后端绑定到这些输入，记录脱敏原 Turn 键、独立校验或恢复决定、产物摘要，以及适用的重试、重放和扣额
计数。复跑使用记录中的 Core 版本和确定性的本地模型响应。独立复现仍需完整试验输入和可移植 runner。
产品适配器继续按 C3/C4 验收表验收。

同一固定版本追加了四轮验证，分别读取重放前后的计数。File 和 SQLite 的显式适配器重试均保持两次 Host 尝试，无头恢复均保持一次。四次重放都读回了各自的原 Turn，新增 Host 派发为零，已用配额维持一份。同一证据文件的追加记录逐轮列明输入和产物摘要、独立校验与计数。

### C1 同会话热接续

四组 File 用例使用 Codex 原生 App server 0.172.0 和中等推理强度的 GPT-5.6-Sol。
每次尝试都在同一会话内准入两个原始唤醒，每个限时 150 秒，各组同轮使用相同的合成输入。
测试调用生产生命周期处理器，以实际 App 会话 ID 初始化状态。独立检查验证第二份产物
使用第一份产物的标签，并逐一核对原 Turn 回执和扣额。补读统计成功读页调用返回的 UTF-8 字节。

| 分组 | 第二个唤醒的交付 | 读页响应带校验摘要和 EOF 的唤醒 | 产物通过且已结算的原始唤醒 | 第二个唤醒的补读字节 | 第二个唤醒的原生耗时 |
| --- | --- | --- | ---: | ---: | ---: |
| 旧 quota packet | 内嵌 | 不适用 | 2/2 | 0 | 57.439 秒 |
| Complete Turn，保留基线 | 增量 | 第二个 | 2/2 | 41,745 | 80.718 秒 |
| Complete Turn，关闭增量 | 完整 | 均未观察到 | 2/2 | 25,836 | 69.875 秒 |
| Complete Turn，删除基线（补跑） | 完整 | 第二个 | 2/2 | 31,693 | 83.894 秒 |

缺基线组在第一次结算后删除已校验的渲染基线。首次尝试在第二次唤醒发出完整引用后，
试验进程断开，停在仅有第一份产物和一次扣额的状态。单独补跑在第二次完整补读中观察到
校验摘要和 EOF，两次原始唤醒均通过。所有跑完的组都保留原捕获和先前已验收的产物，
每个原始唤醒各准入一次、扣额一次。

三组 Complete Turn 都至少有一次唤醒未观察到指定摘要和 EOF，按预登记规则没有
合格的完整读页对照。这轮固定顺序用例记录了实际补读、用量和结果。
[绑定源码的计数与补跑读回](https://github.com/loopx-project/loopx/pull/9699#issuecomment-7300347733)。

### C1 同会话约束变更

另做一组固定顺序的配对。先跑 Complete Turn，再跑使用已验证历史 stdio 端口的原始
quota。两组均使用 File、Codex App server 0.172.0 和中等推理强度的 GPT-5.6-Sol，
两轮各限 140 秒。首轮结算后，通过权威 Todo 更新修改产物的必填值，下一轮的 prompt
和输入文件均未给出该值。两组的第二份产物都采用了新值，首轮产物保持不变。每个原
wake 均只准入并结算一次。
[Complete Turn 源码](https://github.com/loopx-project/loopx/tree/8af533a8dca3b04ac5678d0cda18198ebf6ce6f8) ·
[固定对照源码](https://github.com/loopx-project/loopx/pull/9695#issuecomment-7298924474) ·
[本次配对回执](https://github.com/loopx-project/loopx/pull/9716#discussion_r4750427603)。

Complete Turn 首轮通过两次捕获读取取得所需值。第二轮通过五次捕获取得新值，并从
App 工具返回拼回 19,707 字节的指定 Delta，偏移连续且 SHA-256 一致。首轮验收覆盖
写入产物所需的事实。

| 对照组 | 未缓存输入 token | 缓存输入 token | 输出 token | 捕获读取次数 | 从准备到回执核验 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 原始 quota packet | 72,420 | 1,055,104 | 5,250 | 0 | 159.555 秒 |
| Complete Turn | 53,715 | 820,736 | 6,523 | 7 | 190.770 秒 |

App 的单次与累计用量逐条对齐，原始 quota 有 24 次已观察更新，Complete Turn 有
22 次。本组 Complete Turn 用了更少输入和更多输出，耗时更长。服务端请求覆盖、计费和
试验人力仍未测量。默认采用和完整成本收益继续按原条件验收。

### C1 原生 App 分阶段重规划

先前的 File 用例显式指定捕获目录，开启 Progressive、关闭 Delta，走无会话状态的完整投影。
CLI 诊断复现了该路径的三页首读。原生尝试在 180 秒上限前未完成持久写回，扣额为零。
[原超时记录](https://github.com/loopx-project/loopx/pull/9702#issuecomment-7300798469)。

分阶段用例用实际 App 会话 ID 初始化生产生命周期处理器。Delta 已开启，会话没有前序基线，
本次准入仍发出完整引用。File 和 SQLite 的 CLI 检查先读一页，再沿绑定原捕获的审阅和写回入口执行。
两者均拒绝错误捕获摘要，通过合并命令完成原 Turn 的一次结算，重放返回同一结算。

一例实际 File 用例使用 Codex App server 0.172.0 和中等推理强度的 GPT-5.6-Sol。
模型读完分阶段审阅和写回要求，执行合并命令。试验程序观察到写回落盘和一次扣额后，
通过 App server 主动发起中断。首段原生运行用时 119.958 秒。同会话的第二个原生 Turn
通过测试包装调用类型化回执读者，
在 13.427 秒读回原结算。原捕获和 Vision 保持不变，下一次 guard 返回 `monitor_quiet_skip`。
这轮覆盖 File 上的直接重规划路径。配对完整成本和 DeepSeek 仍需验收。
[分阶段命令与回执证据](https://github.com/loopx-project/loopx/pull/9702#issuecomment-7301065257)。

### C1 DeepSeek 只读对照

M1 报告在源码 `affb2967c1` 上用 Ark 的 `deepseek-v4-1-flash-260910` 跑了一组只读对照。
关闭和开启分段投递时，两组均通过 12/12 项检查。输入 token 从 41,679 降到 20,223，
其中未缓存输入从 20,943 降到 6,783。输出 token 从 279 增到 705，模型请求从两次增到三次，
运行器用时从 2.859 秒增到 6.030 秒。
[报告结果](https://github.com/loopx-project/loopx/pull/9508)。

运行器向模型传入 CLI 预先生成的 packet，题面给出可执行和被阻塞的 Todo ID。
评分器合用独立的确定性 CLI 检查与只读模型判定，即使模型未调用捕获读者也能通过。
原始 quota 与 Complete Turn 仍需在声明的宿主和模型配置上比较普通准入、同会话约束变更、
中断恢复、一次结算和完整成本。
[M1 题面与评分器](https://github.com/loopx-project/loopx/blob/affb2967c16113ae0410364d1fcc38e151049248/benchmark/microbench/tier1.py#L71-L179)。

### C1 DSH 跨进程会话续接

SQLite 演练用两个独立的 `loopx turn run-once --host dsh` 进程执行同一个普通 Todo。
首轮结算后通过权威 Todo 写入修改产物必填值。使用已发布的 SDK 和 runtime `0.1.5rc1`，
第二轮 `resume` 沿用原生会话 ID，运行时以会话已存在拒绝启动，新增模型请求和扣额均为零。
`fresh` 对照使用两个独立会话，两轮各结算一次。
[LoopX 源码](https://github.com/loopx-project/loopx/tree/2d47ab9efad0654dc37dbb4994663bb08637b3df)。

修复前的适配器仅换用 `0.2.2rc2` 仍会失败。演练在发出第二轮 prompt 前调用 SDK 的公开
`resume_session`，固定响应的本地模型端收到首轮回复和新约束，两轮各结算一次。
原捕获、日志和产物逐字节保持，重放没有再次启动 Host 或扣额。移走原生会话历史后，
显式恢复在新增模型请求、替代会话和扣额之前拒绝。旧版演练走 Chat Completions，
新版走 Messages。
[已发布 SDK 文档](https://pypi.org/project/deepseek-harness-sdk/0.2.2rc2/)。

用打包的 `0.2.2rc2` runtime 恢复 `0.1.5rc1` 会话时，原生持久化 worker 无法加载，恢复失败。
原 v3 历史保留，新增模型调用和扣额均为零。同一个 SDK 在 macOS arm64 上以 Node 26.0.0
运行官方 npm `0.2.2-rc.2` runtime，通过 `--dsh-runtime-bin` 选择该 runtime 后显式恢复旧会话。
File 和 SQLite 都逐字节保留了原 v3 文件，为同一会话发布 v4，并在第二个请求传入首轮回复和新约束。
两个原 Turn 各结算一次，重放没有再次启动 Host 或扣额。SQLite 负例移走 v3 后，第二个模型请求、
v4 发布和第二次扣额均未发生。
[DSH runtime 发行版本](https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.2.2-rc.2)。

[内置恢复路径](https://github.com/loopx-project/loopx/pull/9730) 已合入 `main`。使用同版
`0.2.2rc2` SDK 和打包 runtime 时，沿现有 Host Session 契约核对原 Goal、Agent、Todo 和启动配置。
File 和 SQLite 上的独立 CLI 进程在同一原生会话收到首轮回复和新约束，普通绑定与 operation-tool
绑定均可独立选择。已绑定会话在发送输入前的传输故障沿原 Turn 重试。已结算 Turn 重放的新增模型请求和扣额均为零。
演练使用本地固定模型响应。

在已合入源码上的另一项演练中，原生进程确认首轮会话 ID 后、收到首条输入前被终止。此时还没有写入历史
或托管绑定。File 和 SQLite 都按原 Turn 显式重试，保留原捕获与原生 ID，初始化会话并结算一次。
下一轮沿同一会话处理新约束。两个已结算 Turn 重放的新增模型请求和扣额均为零。

内置 DSH 派发新 Todo 或自主重规划时，在执行通道内复核前序工作。提交输入前，把准确的 Turn journal
关联到既有结算回执。File 和 SQLite 的安装版
均在原生响应返回后、类型化结果落盘前中断，随后保留原 Turn、阻止新 Turn，新增模型请求和扣额均为零。
原结果、校验和写回意图均已落盘时，恢复沿原 Turn 结算一次。被阻止的新 Turn 保留前序结算以供补读。
旧计划在执行通道内被拒绝时，返回原实例供 `--resume-turn-instance-id` 使用，并报告本次没有启动 Host
或扣额。已记录为类型化停止且没有结算效果的迭代可以重新决策。安装演练使用本地固定模型响应。
缺少 journal 关联的旧派发回执沿用原准入行为。

macOS arm64 的已发布 wheel 在单独的 SDK 演练中复现 v3 迁移 worker 加载失败。原 v3 文件逐字节保留，
模型请求为零，没有发布 v4。同一 wheel 可在新进程打开已有 v4，打开过程不发模型请求。
[上游修复](https://github.com/deepseek-ai/deepseek-harness/commit/bebb3fb7d3c7241aa635e50257ad1dd707e28ed9)
让内嵌文件系统可解析迁移 worker 的路径，并增加 v3 恢复及打包进程重启回归。已发布的 `0.2.2rc2`
wheel 早于该修复。LoopX 仍固定 `0.1.5rc1`。

从 `main` 构建的 Core 2.4.1 安装版在 File 和 SQLite 上用 `0.1.5rc1` 执行首轮，留下了原生 v3
历史，普通会话的启动配置绑定缺失。
装入 `0.2.2rc2` 后，普通第二轮尝试使用原生 ID，因会话已存在而被拒绝。显式调用 SDK 恢复则遇到
worker 加载失败。两条路径的 v3 历史和原日志都逐字节保留，新增模型请求和扣额均为零，已结算的
首轮可按原回执重放，宿主启动次数为零。`0.2.2rc2` 同版对照在两个后端均沿同一原生会话续接，
两轮各结算一次。演练的本地模型端使用固定响应。
[受测 LoopX 源码](https://github.com/loopx-project/loopx/tree/250932eee1eafd0c926cd2d498f5a11870c78432)。

**新版发行包已能读取 v3。** 沿用上面的 Core 2.4.1 源码，首个 CLI 进程用
`0.1.5rc1` 写出原生 v3 历史。第二个进程使用同版 `0.2.3a3`
[SDK](https://pypi.org/project/deepseek-harness-sdk/0.2.3a3/) 和
[打包 runtime](https://pypi.org/project/deepseek-harness-runtime-bin/0.2.3a3/)。
File 和 SQLite 的普通路径仍尝试创建已存在的会话，遭拒后只保留首轮扣额，没有第二次模型请求，也没有生成 v4。
另一组诊断由测试程序在发送第二条输入前显式调用 `resume_session`。原路径上的 v3 文件逐字节保留，
同一 ID 写出 v4，第二轮收到首轮回复和新约束。两轮各结算一次，重放未新增宿主调用或扣额。
这组诊断的恢复决定由测试程序提供。

**当前普通派发走 OAR。** [实装 Core 2.4.3](https://github.com/loopx-project/loopx/tree/3e3754651b828079a1adf634c111536c99b71bef)
使用 OAR `0.145.0` 和 DSH CLI `0.3.0-rc.1`，每种存储各跑五个场景。跨进程续接能看到首轮回复，
新会话看不到。注入派发前故障后，显式重试能恢复原 Turn。更换模型或缺失历史时拒绝续接，
未新增模型请求或扣额。这组检查从新绑定开始。两组对照均由本地提供方返回固定响应并写入测试产物。

**旧会话身份核验。** 安装版 Core 2.4.1 在 File 和 SQLite 上共启动 12 次，分别对两个 SDK
单独改变端点或输出上限。只改端点时，Turn 标识、原生会话 ID 和受管执行器配置保持相同。
`0.1.5rc1` 没有留下端点绑定，`0.2.2rc2` 保存的配置摘要可以区分两种变化。
[OAR 配置摘要](../../../loopx/hosts/dsh/session_profile.py)包含执行引擎，仅凭旧 SDK
配置匹配不能授权切换引擎。

**重新注册无法证明旧会话归属。** [#11160](https://github.com/loopx-project/loopx/pull/11160)
的 `0094ab49fe` 使用完整 CLI 在 File 和 SQLite 上分别注册隔离的 `source_session_v1` Goal。
Core 2.4.1 和 2.4.3 在同一存储上读到相同的实例标识。该配置只支持生命周期管理，四次 DSH
启动都在请求提供方和扣额前被拒绝。完整 CLI 在两种存储上也都无法创建 Todo。
新注册记录无法证明旧会话属于该实例。

默认切换前还需验证实装 OAR 路径能依据权威记录将旧会话绑定到原 Goal、Agent、Todo 和启动配置，
归属不明时拒绝恢复，跨进程续接时保留原日志且每个 Turn 只结算一次。
实际模型下的准入、恢复、同条件成果和完整成本仍待验证。

[公开 Runtime 版本往返](controller-executor-unified-contract-v0.zh-CN.md#runtime-release-roundtrip)
在 File 和 SQLite 上验证了跨版本 CLI 读回与本地切换。

## 10. 成功标准

**结构：** 共同规则一处维护，真实调用方已迁移，重复正常 producer 退役。**行为：** 事前预期、执行、反馈和下一工作对应，支持/反证均能被使用，恢复不破坏原身份。**结果：** 可比完整预算下验收成果更好，或同等成果的完整成本更低。结构正确、证据完整与预测更准都不单独证明策略收益。

## 11. 最小完整交付与演进顺序

| 切片 | 具体交付 / 原归属 | 退出证据 |
| --- | --- | --- |
| 本 RFC | 以预算内方法反馈组织目标、职责、调用、融合与学习路径。 | 源码/提案/在途分开，完整例子能解释为什么选择以及反馈如何改变下一步。 |
| 首个真实方法反馈闭环 | Target/Stride/Explore owner 在具名任务中贯通状态、预期、首段执行、结果与下一判断。 | 用既有模型/记录读回实际采用，包含反证或有据继续；一次补齐实际缺失的 producer/consumer，不以新模型、回执或框架为前置。 |
| 匹配成果与预测校准 | 原研究实验 owner 先按既有 pilot 比较完整预算成果；有合格事前预测时分别检验耗时/结果等子预测。 | 冻结条件、缺失处理与留出边界；没有收益证据时改进方案，不把更准的预测称作更好的分配。 |
| 有证据支持的跨任务改进 | Reward Memory 传递条件性经验，原策略 owner 决定是否采用校准/学习值；Skill 另行资格化。 | 新任务中的真实选择、执行与结果，包含失配/反例/撤销及完整成本；application 扩展仅为缺失关联的 caller 实施。 |
| 执行融合 | 从已交付的 [C1 工作契约](https://github.com/loopx-project/loopx/pull/8956)、[Complete Turn 默认路径](https://github.com/loopx-project/loopx/pull/9176)及[原 Turn 执行丢失收口](https://github.com/loopx-project/loopx/pull/9246)继续迁移 C1/C4/C9 调用方。 | 对照原单会话的语义、成果、成本和恢复。退役重复正常路径，双角色独立验收。 |

[原生双角色预览](../../reference/protocols/loopx-turn-v0.md#repeatable-codex-cli-qualification)
已接入 C1 内置 Codex 入口。两个角色沿用原 Turn 日志和 Host 尝试绑定，可按原作用域读回。
独立校验、回执与扣额沿用原 Turn，失败或状态不明时保留原生观察供核对。CLI 接续候选已在
有原始权威创建回执的 Goal 上验证新准入 Turn 复用原会话对。Workbench 本地构建安装同版
Core 和 Workspace wheel 后，已在 File 和 SQLite 上接回原生 Controller。
[C1 产品回归](controller-executor-unified-contract-v0.zh-CN.md#9-验证与验收)中，
操作者在原 Worker 返回前提交五条补充。daemon 重启后仍按原顺序读回，后续 Controller
决策采用补充要求，独立校验器验收了修订产物。失去尝试后的自动重连、发行版采用和完整成本对照
仍待验证。

Core 实装回归也能在 Controller 回应仍等待时读到原 Worker 返回。两种本地后端都先记录
返回，再完成已接收的补充并评估原产物。这一轮验收操作者直接交流的边界。Router 修订转达
仍需能执行工作的 Goal 配置和既有精确来源权限。目前精确 Source Session 配置只支持生命周期操作。

**源码 checkpoint：普通执行关联（2026-11-15）。** 既有
[`work Yardstick 读取模块`](../../../loopx/control_plane/work_items/yardstick_decision.ts)
直接消费 confirmed 的普通执行 finding，无需重复声明决策。复用 canonical 历史
排序和既有测量工作窗口规则，保留原选择，并在下一选择后关联此前执行。
既有 Explore 适配器只向显式启用的工作读取模块补充缺失来源序号；公开历史及
关闭状态保留原 wire。[File/SQLite CLI 回归](../../../tests/control_plane/test_work_yardstick_cli.py)
覆盖原省略失败、独立候选回读、后续选择、重放及关闭；typed 检查拒绝其他归属、
tentative、过时和迟到证据的错误关联。这只取得源码传输和记录关联资格，尚不证明
当前模型采用、预测校准、跨任务收益或可比预算下的效果提升。对应要求与
C1/C4/C9 集成继续开放；没有新增决策 owner、执行入口、schema 或默认启用。

普通 [`Turn 消费者`](../../../loopx/cli_commands/turn_run_once.py)也在解码后的
Vision packet 中保留已有内联 `explore_result`，由原 Explore owner 解析和交付。
File/SQLite [公开 Turn 检查](../../../tests/control_plane/test_explore_settlement_attachment.py)
覆盖独立验证的产物、关闭/省略及非法输入、已提交重放，以及从原 Run 恢复中断的交付。
恢复保持原 Run 不变、Host 调用一次，且仅在请求的交付完成后扣额一次。
覆盖最后一个 Todo 及带后继的完成路径；完成 Todo 前先执行原附件预检。
被该预检拒绝的非法或未启用输入使 Todo 保持 open，且不产生主写回或扣额。
这些检查取得调用边界资格；native 模型采用、完整预算收益、其他后端资格及在途
执行提案的集成仍开放。

同一源码 checkpoint 还拒绝附件待交付时经公开 quota CLI 提前扣额。普通 Turn 与
`refresh-state` 的回执写入都先完成附件交付；普通及组合 refresh 恢复先交付已验证的
原 Run，再修复回执。File/SQLite 故障对照覆盖 progress、completion、terminal 和
successor Run，以及首次 CLI 交付中断。失败时不发写回回执、不扣额；恢复保持
原 Run 不变，Host 调用一次且扣额一次。
关闭 Yardstick 后，回执修复仍保留已提交捕获的重放语义；先完成原交付和结算，
再开始下一 Turn。显式启用的读取模块在时钟
回拨时采用已验证的后继历史前缀，保留原工作窗口及缺少前缀时的严格退路。
File/SQLite 回归覆盖拒绝提前扣额和保留原候选/finding 回读；这些是正确性边界，
不证明模型采用或收益。

既有[已释放反馈消费者](../../../tests/control_plane/test_material_feedback_checkpoint.py)
现沿普通选择入口返回的 captured review、Explore 证据和 writeback reader，
不再期待 raw guard 字段。同一 File/SQLite 检查覆盖 Stride 关闭/启用、
soft claim/hard lease 及历史反馈仅作上下文：保留独立验证的成本二路线，
根据已释放证据记录前瞻比较，实际执行成本一路线，并在原完成验证缺失时
拒绝终态收口。Reader 保持原结算身份且不扣额。固定基线与作者/组合源码中
未变的 runtime 已支持该路径；迁移 reader 前失败的是过时测试消费者。
这组脚本验证覆盖本地调用路径。

**DSH 上下文折叠的 C1 结算补读（作者源码验证）。** [DSH 折叠](https://github.com/loopx-project/loopx/pull/9503)通过 `quota receipt --include-settlement` 读取原 Turn。File 和 SQLite 上，经全局链接的普通 CLI 与直连来源返回同一已验证完成回执。来源暂时缺失时拒绝读取，恢复后读回原回执。回归还覆盖换一个 Turn ID、默认读取省略结算详情，以及读前后来源日志字节一致。

**同一 Todo 的实装原生反馈（作者回读，2026-11-30）。** 两个 Turn 在 SQLite 上使用原生
Codex CLI 0.172.0 和 GPT-6.2-Sol。[当时的源码版本](https://github.com/loopx-project/loopx/commit/d57f9a75243ba3c18dbc473eb52885bc2208569b)
首轮六条记录通过独立验证后，发布了一条已确认的 Explore finding。第二轮 Host
从内联输入收到它，先在决定中引用它并保留原分类程序，再处理七条新记录。程序
字节与首轮写入一致。两个原 Turn 都已提交，各扣额一次。每轮五次模型请求均能
和原生累计计数对上。

离线复验时，原验收器拒绝了无关引用和被修改的输出。保留真实引用并改为相反
判断的计划仍会通过。原生工具调用顺序证明了实际方法采用，验收器验证了产物结果。
[运行回读与验收器复验](https://github.com/loopx-project/loopx/pull/9810#issuecomment-7325640359)

**Codex App 原生路径的捕获反馈（作者运行记录）。** 复用前述路线比较用例，从隔离 SQLite 硬租约下
已结算的首轮结果接续。两个 Turn 使用 Codex App server 0.172.0 和 GPT-5.6-Sol
中档推理，各限 180 秒。首个 Host 沿已选 Turn 的捕获执行复盘、Explore 和写回读取，
保存引用原 finding 及修订版本的决定，完成复盘结算并扣额一次。下个 Host 读取新 Turn
的捕获，在同一 Todo 执行已保存的比较。原捕获和已发布结果均保留。独立验证枚举全部
三条合法路线，验收成本为一的产物，并核对实际执行路线与事前决定一致。

两个原生 Turn 分别用时 153.904 秒和 50.350 秒。第二个 Turn 在产物独立验收后结束，
终态写回留待验证。这一个用例证实了该路径上的实际补读和续做。可比完整成本、配对收益、
预测校准和跨任务迁移仍待验。
[LoopX 源码版本](https://github.com/loopx-project/loopx/commit/27ff8373a06a6ecc07c25a5070025d2df7528205) ·
[捕获、写回与验收顺序](https://github.com/loopx-project/loopx/pull/9810#issuecomment-7325640359)

直接 `run-once` 恢复现经普通 writeback callback 及其 resolver 保留已提交的
重放标记。经验证的原回执修复可在 Yardstick 关闭后完成，新 typed 捕获仍被拒绝。
聚焦的 File/SQLite 回归保留原 Run 和 Host，只写一个 finding 与回执、扣额一次，
并验证重放无副作用及新捕获拒绝。这修复既有恢复合同，不新增 owner 或 activation；
已安装 Host、其它后端及收益仍沿各自门禁。

原生故障分配与外部 worker 的 Host 观测现在共用既有
[`typed 故障 owner`](../../../loopx/control_plane/turn_driver/host_failure.ts)。
Python 重试表及 worker 的成功／同会话／失败选择已退役。原生错误对象创建、
Mapping 拒绝顺序、精确整数 IO、会话 ID 解码、轮询时钟及 pending-intent witness
仍归原适配器。Host 成功观测只确认传输，不代表 Turn 完成、ACK 或扣额许可。
自动重试资格仍窄于显式修复后的重试；仅本次调用的查询标记不增加配置或启用，
省略／false 保留原显式查询语义。受保护的唤醒通过同一个 typed owner 校验 Host 回传的
尝试标识。采纳会话或判定重试资格均要求标识匹配。标识缺失或不符时，原尝试保持待确认。
受保护的重规划使用同一观测更新 worker 状态和状态读回。存在待完成的恢复交接时，
成功回执也须确认原始摘要。进程退出 0 但尝试或交接未经确认时，原重规划结果保持未知，
重启后仍暂停唤醒。runtime 启动失败、返回类型化请求错误或未提供可用观测时，worker
保留原 Host 尝试为待确认，并发布原重规划的未知结果供恢复。ACK 和扣额仍归原结算。
[Worker 与状态读回回归](../../../tests/control_plane/test_external_worker_replan_cli.py)
[原 worker 检查](../../../tests/test_external_scheduler_worker.py)、
[边界检查](../../../tests/control_plane/test_host_failure_policy_transport.py)及
[File/SQLite managed CLI](../../../tests/test_loopx_turn_managed_step.py)保持原会话重试、
未知／其他会话／损坏结果、拒绝优先级、丢失响应恢复和一次重放结算。改变重试
上限会使独立 SQLite CLI 观测失败。这是源码 checkpoint，不取得已安装 worker
采用、剩余 C1/C4/C9 切换、产品组合或验收成果及完整成本资格。

重放和新捕获断言现于恢复 fixture 内执行。此前测试更新将该块放在无证据测试中：
恢复用例未执行这些断言，普通结算则因 fixture 名称未定义而失败。将既有断言块
移回所属作用域恢复两类检查，不改变 runtime 逻辑。File/SQLite 恢复、无副作用
重放、新 disabled 捕获拒绝及普通无证据结算现经公开 CLI 执行；此前结果保留
其原有、更窄的覆盖范围。

普通单 worker 路径保留同一状态文件，在项目注册表与全局链接之间切换时先核验已登记的
Goal 来源。[File/SQLite worker 回归](../../../tests/control_plane/test_worker_observation_recovery_cli.py)
覆盖双向切换后保留原未知尝试、来源缺失或变更时保持暂停，以及遵守 Core Stop。
[原回执检查](../../../tests/control_plane/test_external_worker_replan_cli.py)
验证精确的原结算和仅一次扣额后，才允许执行新准入的工作。结算完成后，Worker 读取原身份
和已验证的结算结果。恢复期间由结算读取器提供原记录正文。

停止写入且无活动租约时，File/SQLite 双向切换均能保留已准备的 C1 捕获。在隔离的
软认领 Goal 中，经全局链接运行的 C4 worker 和 Turn 适配器读回原未结算操作的标识，
并阻止启动新的 Host。捕获文件逐字节保留。原 Turn 结算扣额一次，重放零扣额，
新 Turn 选中后继工作。

**C1/C4/C9 安装态恢复。** 在主线 `afa833a7d8` 上，已安装的 Core 2.4.1 Worker
经链接的 Goal 恢复原 Turn。File 和 SQLite 上，Worker 与 CLI 随后选中同一个后继
Todo。已准备的 Turn 尚未结算时，新捕获继续暂停新工作。按原 Turn 读回时重放原证明，
没有额外扣额。C9 Host 请求直接使用 C1 捕获的决定，旧配对输入已移除。这验证了
该流程的本地安装态选择与恢复。
在 `82d0bdef8c` 复验时，安装态 C9 宿主实际收到的提示词也保留了同一后继和 C1 决定摘要，
旧协议包已移除。[宿主提示词复验版本](https://github.com/loopx-project/loopx/commit/82d0bdef8cda3abd306ecc542518ce1779ecb58f)。配对成果和完整成本仍待验收。
[主线提交](https://github.com/loopx-project/loopx/commit/afa833a7d868f91a05742c7e97e99e11d8a8e634) ·
[C1 补读](https://github.com/loopx-project/loopx/pull/10011) ·
[C4 结算](https://github.com/loopx-project/loopx/pull/10001) ·
[C9 计划](https://github.com/loopx-project/loopx/pull/10024)

后端名称也须有实际 provider 证据。共享的
[本地 authority fixture](../../../tests/control_plane/canonical_authority_fixture.py)
现于存储或 writer-fence 副作用前拒绝不支持的 provider；
[CLI 对照](../../../tests/control_plane/test_canonical_authority_fixture.py)
验证真实 File/SQLite 回读及拒绝时状态不变。此前 PostgreSQL 标签会静默
初始化 File authority。既有
[出站 `RemoteAuthority` 客户端契约](../../../loopx/control_plane/coordination/remote_authority_contract.ts)（以及服务端权威现已归入 `loopx-project/loopx-cloud` 的 [`v2.4.0` PostgreSQL remote task 候选](https://github.com/loopx-project/loopx/blob/v2.4.0/docs/reference/remote-authority-task-service-v0.md)）
另经真实 TLS、受限角色、任务生命周期和只读 quota 观察验证，仍不准入普通
host Turn。因此这些服务检查不能取得普通 PostgreSQL 反馈 Turn 资格，
也不构成本切片新增执行 profile 的理由。

绑定 Todo 的规划结算也复用既有 typed receipt 准入。明确获准的非交付复核
不要求其 guard 本来就不准备的业务执行租约；显式或先前已准备的执行仍须
具备原证明。Goal Stop、源锁、语义复核及结算检查继续生效。隔离的
[File/SQLite CLI 对照](../../../tests/control_plane/test_replan_writeback_lease_scope.py)
覆盖启用/关闭复核、外国身份、显式/已准备执行、Stop、Todo/租约状态不变
和仅一次重放结算。这修复规划到写回的组合边界；安装态切换、真实模型采用
及成果/完整成本资格仍开放。

既有反馈资格消费者通过已结算结果的不可变 `result_details` reader 读取被延后展示的 Run 路径，不再假设诊断字段总在内联结果中。公开读取仅选择原路径，保留 Vision、反馈、验收及只结算一次的断言。普通组合结算验证运行时负责的扣额；规划 checkpoint 按返回的 Agent 负责命令结算。File/SQLite 源码与组合路径对照资格化该 reader 迁移；脚本执行仍不同于模型采用及收益。

**源码 checkpoint：产品执行观察读回（2026-11-19）。** 已保存结论现在复用
Explore 的执行观察 codec，保留原方法、实际方法、改向原因、候选版本、成本和
结果引用。结论页与历史页复用同一展开式读回；现有 Lark finding Summary 同步
展示这些源事实，缺失测量保持未知。没有执行观察的结论保持原展示与投影，错误
候选结果关联被拒绝，失效读取不能留下旧内容，有效来源可在原页面重试。
隔离 File/SQLite HTTP 和打包浏览器检查覆盖这些路径及桌面/窄屏，读回不改变源
状态或执行权限。这只交付产品传输与读回，包含
[App 图示读回指南](../../../loopx/capabilities/explore/README.md#read-execution-evidence-in-the-app)，
并用填充的合成记录分别捕获默认桌面/窄屏和展开详情。指南也说明旧保存结论读回
遗漏的识别方式；已安装客户端的升级与读回仍未资格化。此源码 checkpoint
不证明模型采用或方法收益；执行融合、
跨任务采用、预测校准与可比预算结果仍开放。正式评测不阻塞独立的实现和迁移。

**Workbench 实装复验。** 从 v2.4.2 标签源码本地安装 CLI，旧版收到执行观测后，已保存的历史版本仍不显示方法。
经过首版时间线修复再升级到[评审候选](https://github.com/loopx-project/loopx/pull/11398/commits/26ab731182fb64c64622d369a23ae9a2522c1370)，
决策历史和已保存的历史版本均能读回同一组事实。File 与 SQLite 各沿用原有六条合成事件，重启后 Chrome 保留登录。
1280 和 390 像素视口都能区分实测零秒与未知上限。在响应中注入不匹配的摘要后，两个入口均隐藏旧数据，
重试恢复原决定。Explore 日志与 Goal 文档逐字节不变。此次覆盖本地安装的 Web 客户端和托管 Core，
原生桌面打包与正式发布版升级仍待验收。

**源码 checkpoint：无会话读回所有权（2026-11-20）。** 无会话捕获适配器通过
`context_select` 将正常工作初始导航交给既有 TypeScript Progressive owner，
Python 保留发布、字节预算与 fallback。仅用于本次调用的选项保留通用选择及其
校验顺序。File/SQLite 捕获在后续认领后仍保留原 preparation 与结算事实；
实际选中展示、关闭及摘要拒绝路径有不可变基线／当前候选对照。既有大 scope
与 note 复用测试调用将原捕获的 lease proof 带入手动写回，保留分页、恢复和
只结算一次的断言。这退役一个重复读回分类器；完整 C1/C4/C9 切换、已安装／
原生采用及方法／成果收益仍开放。

**源码 checkpoint：heartbeat 绑定所有权（2026-11-21）。** Python 回执读者与
锁内绑定器现复用既有 TypeScript heartbeat 绑定和有效回执规则，文件／GoalRef
过滤与 append-only IO 仍在本地。一份纯批量投影返回索引和绑定；Python 返回
原记录，保留未知详情与精确数值。重复的绑定事实投影可以缓存，文件、租约
readiness、准入和结算仍由原 owner 读取。这退役 Python 的平行绑定冲突判断和
有效回执 reduction。旧读者会接受既有结算 owner 拒绝的非规范 Todo id；新读者
报告同一身份冲突，不修改日志。File/SQLite 真实 CLI 对照保留选择、义务、
状态字节、原身份和零额外扣额。这些源码对照不取得 C1 默认渠道采用、已安装
行为或模型／成果收益资格。
可见 Goal 的硬租约对照把同一 guard 返回的证明带入手工写回，并保留未带
证明时的拒绝与日志不变。

普通 Turn 计划与失败 Turn 恢复现在通过既有 Turn RPC 边界使用同一个
[`TypeScript 会话策略`](../../../loopx/control_plane/turn_driver/session_binding.ts)。
Python 的新建／恢复／拒绝 producer 已退役，既有会话存储及公开 binding/context
schema 保留。两个调用方保持 fresh 对旧 binding 的忽略、schema／身份拒绝优先级、
Agent 与 Todo 会话作用域、request-bound fresh 执行及原恢复事务。保留的 Python
适配器为既有调用方和已记录 journal 编码历史 `str(value or "")` 身份；随 C1
历史 reader 退役删除该 codec，不保留第二条正常决策路径。持久化会话键 helper
仍是 IO 命名空间合同。[边界检查](../../../tests/control_plane/test_turn_session_policy.py)
及既有 [File/SQLite CLI 与重试检查](../../../tests/control_plane/test_complete_session_binding.py)
覆盖回读、拒绝无副作用及原来源的一次恢复结算。这是源码迁移 checkpoint；
已安装 Host 采用、剩余 C1/C4/C9 切换、产品组合及成果／完整成本收益仍开放。
会话策略请求丢失时，恢复仍是带原因的结构化 Host Session 拒绝，并保留原
journal 与身份，不退化成分不清执行状态的通用异常。

**源码 checkpoint：Host 重试与结算恢复（2026-11-21）。** 失败的 Host 结果若需
再次调用模型，现通过[启动适配器](../../../loopx/cli_commands/turn_decision.py)
复用既有 TypeScript heartbeat 工作再资格 owner。
[Turn 适配器](../../../loopx/cli_commands/turn_run_once.py) 在启动前保留原
preparation，仅在已验证的结算 effect 中读取恢复租约。这移除启动前的租约替换，
不新增代次判定规则。
[File/SQLite 对照](../../../tests/test_codex_turn_completion.py) 区分同代 Host
重试、换代拒绝、任务验证失败、冻结结果完成、租约退役后的中断恢复和只结算一次
的重放。`main@3d15059fef14` 的换代反例会重跑 Host 并结算；候选拒绝该路径，
同时保留其余对照。完整执行切换、已安装采用、其他后端资格及独立方法／成果收益
仍开放。

**管家后续工作重试 checkpoint（2026-11-30）。** 现有[管家重试读者](../../../loopx/capabilities/native_chat/steward_monitor_turns.py)
在发起有界重试前，要求已保存的当前格式执行结果明确记录未写入状态、未扣额、未确认调度。
不带版本的 Chat 结果沿用历史解释，未知版本需先核验。[持久化记录对照](../../../tests/capabilities/test_steward_monitor_contract.py)
覆盖完整未写入证据下的重试，以及执行影响缺失、未知或已发生时的拒绝。受管模式模块
复用一处既有时间戳解析器导入，监控和会话入口均可加载原有 typed owner。

首个任务须确有反馈或方法选择需求。已有链完整时直接复用；有缺口时由真实消费者证明并修复，不为配合示例制造失败。运行实验、训练模型和发布过程各沿原权限，本文不占用其他 lane 配额或预设 PR 数。

## 12. 待确认的关键选择

主线建议是当前会话内的方法反馈与真实结构融合；细则沿所属规范，关键设计仍需维护者核实，不把 AI 补充写成个人既有观点。

| 选择 | 推荐及理由 | 决策时点 |
| --- | --- | --- |
| 第一阶段策略与任务 | 使用当前模型，在已有证据分歧或预算取舍任务上完成 §5 的闭环，沿现有 pilot 验证。 | 实施前确认实际 caller、验收和预算；不先建 Meta Model。 |
| 内部融合与兼容 | 允许必要的内部接口重塑，同步迁移调用方；明确旧 producer 退役及公开/持久状态迁移。 | 各实施切片确认真实消费者与恢复条件，不把永久双路径当终态。 |
| 进一步学习与采用协议 | 先看行为、成果与数据覆盖证据，再决定校准/学习是否值得成本；原记录确实不足时才定 application 字段/版本。 | 原策略/Reward Memory 规范同步变更，确认独立验证、训练/推理预算和晋升条件。 |
