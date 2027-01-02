# RFC：Verify Tree：面向语义状态机与系统演化的分层验证（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** 部分实现；有界 Turn 结算恢复已落地，跨领域 M2 组合与 Verify Tree 运行时门禁仍按阶段推进
- **作者 / 负责人：** 控制面领域维护者与测试维护者
- **创建：** 2026-10-01
- **最近规范修订：** 2026-12-30
- **实现基线：** `82edec25e82fbf50781721f9334918117e578a99`
- **相关契约：** [Effect Interpreter](agent-loop-effect-interpreter-v0.zh-CN.md)、[Verifier Hook](verifier-hook-co-design-v0.zh-CN.md)、[历史工作集策略](history-working-set-context-policy-v0.zh-CN.md)、[机制收敛与学习闭环](mechanism-convergence-and-learning-loop-v0.zh-CN.md)、[Target/Yardstick/Stride 决策](target-yardstick-stride-decisions-v0.zh-CN.md)、[长程评测研究计划](long-horizon-harness-benchmark-research-program-v0.zh-CN.md)、[TS 迁移](typescript-control-plane-migration-v0.zh-CN.md)、[共享权威](shared-goal-authority-state-provider-v0.zh-CN.md)、[质量分层](../../development/testing-and-quality.md)、[总路线](loopx-overall-roadmap-v0.zh-CN.md)
- **语言镜像：** [English](verify-tree-v0.md)

## 文档地图与维护契约

第 1–10 节定义设计与验收合同，第 11 节定义交付里程碑，第 12 节记录未决事项。接受设计不等于实现合格、修改默认值或授权晋升。中英文互为语义镜像并同步维护。本文采用 `verify-tree-v0` 文件名，定义 **Verify Tree（验收树）** 作为语义状态转换、分层形式化验证与三层系统演化闭环的统一框架。切片交付后的日期证据写入现有领域 RFC ledger，不另建任务账本。

## 1. 决策摘要

[原子内核验证](atomic-kernel-verification-v0.zh-CN.md)第 5 节定义命令的四项观测。
Verify Tree 负责将这些观测绑定到可执行检查。目标是由
[`pack_loopx.ts`](../../../loopx/control_plane/verify_tree/pack_loopx.ts)
统一注册每个 `regression/*.lean` 和 `regression/*Parity.mjs` 叶节点并绑定 SYS-1 至 SYS-9 中的对应义务。
CI 从该注册表选择检查，`drift_guard.ts` 发现未注册文件即失败。

只有执行实际生产路径的对照才可标记为 `production_parity`。
独立模型标记为 `spec_prototype`，即使使用真实 SQLite 也不能证明生产代码符合契约。
覆盖缺口和后续分阶段耗时记录在[执行账本](ledger/atomic-kernel-verification-v0/2026-12-30-kernel-registration.zh-CN.md)。


将 **Verify Tree** 确立为 LoopX 跨语义状态机与领域能力的可演化验证契约：

1. **在同一棵验收树中沉淀目标、约束、洞见与反例。** 根节点定义用户真正关心的业务成果与受保护取舍；中间节点将每条语义状态转换与性能预算绑定到单一 owner；叶节点固定可裁决的版本化证据（类型检查、有界模型检验、形式化小证明、生产入口回放、独立领域 verifier 与配对测量）。
2. **在不引入第二套运行时的前提下验收跨状态机交接与恢复。** 纯 TypeScript 决策、typed effect 与持久化回执继续作为 `Todo`、`Turn`、`Lease`、`Steward` 观测和上下文折叠的生产接缝；可执行模型与形式证明仅在测试和评审中提供独立预期，不充当生产调度器或状态写入器。
3. **以三层耦合循环驱动任务提效、验收树演化与减法重构。** 循环 1 在固定验收树下提升任务内能力与效率，且要求行为门禁先于效率结论通过；循环 2 从高频边界故障与留出样本中演化验收树与 verifier；循环 3 冻结验收树与反例集，按真实入口对照推进架构减法与系统重写（如 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) 的双栈去重与 RPC 收敛），先在 LoopX 自举落地，再迁移到通用外部领域。

复用既有 conformance 夹具、质量目录与 PR 证据。本 RFC 不新增常驻服务、provider、wire schema、运行时开关或审批流。

## 2. 问题与动机

在 LoopX 高频自主演进与近期管家评审中，三类结构性问题反复出现：

1. **跨语义状态机的交接与恢复缺口。** 单看合法的 `Todo` 转换可能留下未结算的 `Turn`；写回已提交但响应丢失可能诱发重复扣额或重复外部效果；门禁解除后合法后继可能永久静默；`Steward` 分页读取在总条数一致且 ID 互异时仍可能混入两代快照；普通完成回执可能在验收依据变更后误触发上下文折叠。针对单一 owner 的局部单测无法证明这些跨边界交接的因果安全。
2. **合法报文与正确哈希掩盖业务或血缘失效。** 格式与哈希合法的 Host 结果或退出码为零的命令，仍可能包含错误计算或依赖已失效的上游输入。失败证据必须在后续工作或上下文压缩消费该结果之前送达所属准入与恢复边界；进程重启恢复、journal 推进或任务接管本身都不证明业务错误已被修复。
3. **高速迭代与重构中的上下文引力与规则漂移。** 若缺少将用户成果、设计约束、洞见与最小反例显式关联的载体，高频修改极易不断堆叠防御性补丁与双语栈重复代码，而局部微调也可能在压低峰值上下文的同时劣化未缓存输入、端到端耗时或恢复安全性。项目需要一份在大规模代码删减与重写中持续有效的验收底座。

### 不变量

- 每个领域状态转换只有一个决策 owner；投影与回执不能凭空铸造权限。
- `Todo` 完成、`Turn` 结算、`Goal` 完成、上下文折叠与结果投递含义彼此独立：运行中写回可结算 `Turn` 而不完成 `Todo`，监控收口可不扣配额，普通完成回执不等于独立 verifier 验收通过。
- 重试保留原逻辑 operation 与载荷绑定；新意图不继承历史回执的执行权限。
- 已过期或已转移的执行者不得提交新的受保护效果；历史只读回放与当前执行资格严格区分。
- 提交结果未知时必须显式保留不确定状态，直至所属权威读回完成对账。
- 投影失败既不撤销已提交事实，也不授权重放外部副作用。
- 聚合验收成立，要求所有适用且必需的子节点均持有绑定**同一当前候选／来源世代**与**同一验收依据**的合格证据；兄弟分支失败或不可用时，已验明子节点仍可在自身作用域内使用；可选诊断或性能优化不能抵消必需行为失败。
- 裁决用 verifier 与留出样本必须位于求解者写权限之外；放宽检查或把生产代码复制进预期模型都不算修复。

## 3. 范围与非目标

**纳入范围：** Verify Tree 四层结构与聚合判定规则、跨领域语义状态转换与恢复契约、按问题选型的分层形式化与生产入口回放、以行为约束为前提的效率对照，以及覆盖 LoopX 自举与跨领域迁移的三层演化闭环（对应总路线 S2/S3/S10、R1–R5 及 [#9852](https://github.com/loopx-project/loopx/issues/9852) 架构收敛主线）。

**非目标：** 单一全局状态枚举、通用工作流 DSL、通用 effect monad、强制全仓定理证明、隐藏推理链逐步验证、全局事件溯源、新建权威存储、在线 Goal 数据迁移、自动启用 provider 以及不带公平性前提的无条件活性承诺。

## 4. 当前系统契约

`effect_program.ts` 拥有结算身份、有序归约与回执；`turn_driver/settlement.ts` 拥有 Turn 结算解释；Coordination 拥有 `Todo` 与租约事务；配额、调度、`Steward` 巡检观测、上下文交付与外部渠道各自维护独立账本。共享权威 RFC 已界定这些账本通过契约协作，而非合并为单一协调聚合根。

仓内已具备多层验证资产：`tests/control_plane_ts` 覆盖重放与真实存储后端；`tests/models/turn_recovery` 用 TLA+ 检验单步结算抽象下的有界中断恢复；`tests/models/host_lease` 与 `regression/Steward*.lean` 用 Lean 4 证明租约截止时间、精确头评审 UTC 排序、链接归属与分页不变量；[VerifiedClose](verifier-hook-co-design-v0.zh-CN.md#3-verifiedclose) 与 [Stage-then-Swap](history-working-set-context-policy-v0.zh-CN.md) 定义了独立验收与工作集切换接缝；`benchmark/microbench` 将确定性检查与双模型消费探针配对。这些资产在各自边界内构成可复用证据，但尚未单独证明跨状态机交错、生产折叠门禁或端到端推进已整体合拢；语义词表注册表只做有界静态检查，声明不变量不等于时序执行证明。

## 5. 提议架构

### 用 Verify Tree 验收语义状态转换

Verify Tree 记录用户成果为何可验收、哪些语义状态转换与不变量保护该成果，以及哪份版本化证据支撑每项判断。它为维护者与 Agent 提供随实现演进持续保留核心目标、约束、设计洞见与可复跑反例的项目契约。验收树是架在所属规范、类型、形式模型、证明、测试与测量之上的结构化视图，不另建平行任务账本；多条分支可引用同一固定版本的共用规则，每个分支明确标出所属 owner 与裁决证据。

- **目标（Outcome）：** 写明用户真正需要的可观察结果，以及项目必须守住的核心取舍。
- **约束（Constraint）：** 指明唯一 owner、作用域、触发命令或事件、预期状态或效果，并以维护者可直接审阅的语言标明必需检查、条件性适用前提与性能预算。
- **洞见与反例（Insight & Counterexample）：** 保存实测现象、触发条件、反证、最小可复跑失败序列与正常对照；经验洞见须经所属契约评审后，才升级为强制规则。
- **证据（Evidence）：** 链接权威来源，固定验收条款、候选提交或产物、verifier 版本、工作作用域与运行条件。规则修订时保留版本号与历史结果读回；底层依据变化时重新核验受影响的下游消费者。

聚合结论通过的前提是：每个适用且必需的子项均具备合格证据，且共同绑定**同一当前候选或来源世代**与**同一验收依据**，满足各自声明的 verifier 与作用域。仅当所属 owner 明确声明替代检查语义等价时，才允许择一放行。即使其他兄弟分支失败或证据暂缺，已验证子项仍可在其声明范围内继续使用。“唯一”“不存在其他项”“全量覆盖”等判断必须附带正面完整性证据，不能仅凭未报错推断。明确区分验证失败、证据不可用与条款不适用三种状态；附加诊断或局部提速均不能替代必需行为通过。

### 统一验收树主干与共享不变量 Ref-DAG

Verify Tree 将产品用户旅程、内核状态机不变量与长程递归自我改进（RSI）学术基准收敛至同一棵自顶向下的 **Tree Spine + Shared Invariant Ref-DAG（树状主干 + 共享不变量引用图，`L0 -> L1 -> L2 -> L3 -> L4`）**，并在每个节点显式标注成熟度状态（`qualified_on_main`、`candidate_in_review`、`planned_gap`），严禁将未合入 PR 或目标包架构伪报为 `main` 现行默认行为：

- **`L0` 根北极星目标与全局元不变量：** 在有界预算与最小人工注意力开销内交付经独立验证的成果，受三条全局元不变量约束：**（M1）** 确定性行为与恢复门禁严格先于效率／成本归因（控制面税目标 `<5%`；若 Base 或 Head 任一必需行为叶节点失败，效率读数自动降级为 `diagnostic_only`）；**（M2）** 零仪式感渐进式入口与 Bitter-Lesson 减法纪律；**（M3）** 求解 Agent 与裁决 verifier、留出样本集及公私边界扫描之间的硬写边界隔离。
- **`L1` 产品领域 -> `L2` 规范核心旅程（`J01`–`J10`）与分层基准：** 公开的抽象产品领域契约登记在 `pack_loopx.ts` 中，而高密度 L2/L3 验收明细与私有测试实现位于仓外私有 `DomainVerifyTreePack` 仓库（如 `loopx-project/loopx-verify-trees`）：
  1. *Workbench Chat：* `J01` 零配置启动、单常驻回环 Core 复用与指针式本机会话导入；`J02` 多宿主流式对话、运行中 `Stop/Steer/Queue` 与前缀保序 Fork。
  2. *Workbench Loop：* `J03` 会话晋升挂载 Goal、监督栏与内联类型化审批门禁；`J04` 前台快车道对话 + 后台受管 `native_turn` 双车道协作及无阻塞 `/stop`；`J05` 沙盒只读产物审阅（零读侧变更）与多臂 `Explore` 血缘对比。
  3. *Lark / Feishu Collaboration：* `J06` 仓外 IM 桥接回环连接与双端已确认 `listening` 对比未确认状态的对等一致；`J07` 频道／话题路由隔离、低噪里程碑发声与活跃 worker 防重；`J08` 运行中纠偏、一次性认领门禁与归档后精确受众原路回传。
  4. *Global Steward（`DOM-D`）：* `J09` 跨 Goal 真实分诊（区分 `user_gate`／`user_action`／`agent_work`／未核实依赖）与独立作用域交接派发；`J10` 零消耗静默 `continuous_monitor`、有界窗口战报对账与订阅资格／循环熔断——并整合管家上下文连续性子系统分支（`S1` 多区块无损私有快照卸载、`S2` 完成后提交增量与换轨重封帧、`S3` `manager_input_matches` 精确源绑定、`S4` `not_read` 覆盖诚实性、`S5` 零首轮条款流失的已预热样板消除、`S6` 行为门控 Token 效率棘轮）。
  5. *长程效果 × 效率与 RSI 基准（`DOM-E`）：* `B01` Tier-0/1 `M1`–`M3` 双模型微基准与 `B02` Tier-2/3 `FrontierCS-2 / SForge / EdgeBench` 长程元推理基准。
- **`L3` 旅程专属不变量 × 共享系统不变量（`SYS-1`–`SYS-9` Ref-DAG）-> `L4` 可复现反例与多模态叶节点：**
  各条旅程在声明局部产品不变量的同时，通过类型化 DAG 引用（`systemInvariantRefs`，零复制粘贴）复用九条共享内核不变量：**`SYS-1`** 单一纯 TS 决策 owner 与 File/SQLite/PG CAS 权威；**`SYS-2`** 独占租约与 `lease_epoch` 代际围栏；**`SYS-3`** 仅一次幂等结算与 `prepared`／未知提交状态保留；**`SYS-4`** 五态语义正交（`Todo != Turn != Goal != Fold != Delivery`）与同代 `VerifiedBasis`（`candidate_sha`、`acceptance_digest`、`verifier_version`）聚合；**`SYS-5`** 父前缀逐字节一致的 KV-Cache 保序与 `VerifiedClose` 折叠门禁（回退 `KeepRaw`）；**`SYS-6`** 默认拒绝公私边界、受众、来源血缘（64-op／16 层／15 秒超时 fail-closed）与 BYOC 零外联隔离；**`SYS-7`** 跨认领者公平的多 Agent 重规划活性且防空转；**`SYS-8`** 执行服务就绪性严于进程存活（无额度 `free` 计划即便 0% 已用仍判为 `plan_ineligible`）+ 成本与循环熔断器；以及 **`SYS-9`** 零正则确定性 `AcceptanceTree` 结构化建尺、Turn-0 未锁草稿定型对比 Owner 锁定／有读数后 `Owner Gate` 拦截与多硬门禁 `M1` 自举治理（*VerifyTree 的 VerifyTree*）。

### 工程化 TypeScript 表征与可插拔领域包架构

扁平的 Python `pytest` 函数无法在编译期校验跨旅程 `SYS-*` 引用完整性，也无法作为非测试投影的唯一真实来源。因此，Verify Tree 将规范声明式主干锚定在 TypeScript（`loopx/control_plane/verify_tree/` —— `qualified_on_main`，独立 `@loopx/verify-tree` 工作区拆包保持为 `planned_gap`）：

- **可辨识联合节点、四值裁决与反漂移门禁（`loopx/control_plane/verify_tree/`）：** 采用可辨识联合节点 schema（`OutcomeNode`、`DomainNode`、`JourneyNode`、`BenchmarkNode`、`SubsystemBranchNode`、`SystemInvariantNode`）与 `VerifierLeafBinding`（`active` 对比 `pending_pr_reservation`），强制编译期与加载期 Ref-DAG 无环及引用完整性、`M1` `EfficiencyGateSpec` 硬前置行为门禁、`M3` 写边界隔离、四值裁决（`passed | failed | evidence_unavailable | not_applicable`），以及语言无关的叶节点执行器（`tsc`、`lean4`、`tla`、经 `LOOPX_VERIFY_BIN` 调用的 `cli_blackbox`、`pytest_release_invariant`、`workbench_e2e`、`paired_microbench`、`out_of_tree_oracle`）。`drift_guard.ts` 对任何未绑定的孤儿 `tests/verify_tree/*.py`、未配对或孤儿 `ledger/verify-tree-v0/*.md`、超出过渡白名单的扁平 Python 验收树文件、同一叶节点生命周期冲突（无论遍历顺序一律拒绝冲突并保留 `active` 核验义务）以及双语 RFC 规范节点 ID 缺失一律 fail-closed 拦截，并在预登记的开放 PR 合入时自动晋升绑定。
- **单源四路投影（除反漂移冒烟门禁外为 `planned_gap`）：** 同一份声明式注册表统一驱动（1）CLI 与双层 CI 执行器（轻量 PR 门禁对比 Nightly 全量验收）、（2）自动生成 Onboarding 与用例文档、（3）`apps/workbench` 交互式 VerifyTree 视图，以及（4）Loop 3 架构减法门禁。公开仓库 `tests/verify_tree/*.py` 中的 7 项 L0/L1 黑盒契约套件（`test_nextgen_portable_contract_tree.py`、`test_nextgen_cli_entrypoint_tree.py`、`test_nextgen_quota_settlement_tree.py`、`test_nextgen_turn_driver_executor_tree.py`、`test_nextgen_context_delivery_tree.py`、`test_nextgen_coordination_hooks_tree.py`、`test_nextgen_projection_output_budget_tree.py`）与 `tests/control_plane/test_verify_tree_release_invariants.py` 在 `pack_loopx.ts` 中显式受管为 `active` 过渡期叶节点探针，而非平行 Python 验收树 DSL。
- **三层公私分布与 `externalPackBindings` 外置包绑定（禁止 Git Submodule）：**
  - *公开 L0/L1（`loopx-project/loopx` — `loopx-self-host`，`pack_loopx.ts`）：* 注册 LoopX 自身的 Top-10 核心旅程（`J01`–`J10`）、`SYS-1`–`SYS-9`、`S1`–`S6`、`B01`–`B02` 与 7 项公开 L0/L1 套件，确保开源贡献者无需私有仓库权限或 Git Submodule 即可直接克隆并全量通过公开门禁。
  - *私有 L2/L3（`loopx-project/loopx-verify-trees` — `L2_private_deep` 层级的 `loopx-core-deep` 与可选 `L3_private_eval`）：* 承载高密度 L2 验收明细、跨状态机黑盒套件与私有留出评测，在 `pack_loopx.ts` 与 `tests/verify_tree/external_pack_bindings.json` 中通过 `externalPackBindings` 声明式绑定（`pack_id`、`repository`、`tier`、`mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR"`、`manifest_path`，并支持可选的 `pinned_revision` 与 `manifest_sha256`）。默认公开绑定省略 `pinned_revision` 与 `manifest_sha256`，避免私有仓日常迭代阻塞公开 `loopx` PR；当 `LOOPX_PRIVATE_VERIFY_TREES_DIR` 未设置或为空（未挂载贡献者模式）时，`drift_guard.ts` 显式输出 `skipped_unmounted_public_contributor` 且公开门禁以零错误 `ok: true` 通过（严禁为未挂载私有包伪报 `passed`）；当 `LOOPX_PRIVATE_VERIFY_TREES_DIR` 指向本地检出（已挂载模式）时，`drift_guard.ts` 校验 Git 检出、清单 JSON／元数据及非空套件文件与校验和（并回报实测 `HEAD` 与清单 SHA-256），当绑定显式提供 `pinned_revision` 和／或 `manifest_sha256`（如发布锁文件）时继续按精确比对 fail-closed 拦截。严禁使用 Git Submodule 绑定私有 VerifyTree 仓库。
  - *垂直 RSI 客户领域包（通过 [PR #9570](https://github.com/loopx-project/loopx/pull/9570) `LOOPX_BYOC_ZERO_EGRESS=1` 实现仓外／BYOC 隔离）：* 支持垂直行业长程 RSI 部署（量化投研、系统／算子内核优化、EDA／硬件形式化验证、企业数字员工工作流）自主注册领域目标、硬性合规与风控不变量、位于求解器写边界之外的树外权威 Oracle 以及经留出集校准的快速代理 Yardstick，在零污染 `loopx-core` 的前提下直接复用 LoopX 双层 RSI 闭环、`VerifiedClose` 上下文压缩与 Workbench VerifyTree 巡检能力。

### Goal 作用域 AcceptanceTree 三合一融合、不对称自主演化与三层渐进开启边界

Goal 以一棵 **`AcceptanceTree`** 记录验收条件和指标。`bootstrap-tree` 与
`run-tree` 已提供建树和执行入口。下述反例检查是 Stage 2 验收要求，
运行时自动执行仍为 `planned_gap`。

- **单一 Goal 作用域对象（`AcceptanceTree = GateNode + MetricNode`）：**
  每个 Goal 统一维护一棵动态 `AcceptanceTree`，仅由两类正交原语节点构成：
  1. **`GateNode`（布尔不变量门禁）：** 产出确定性通过／失败裁决与反例回执（如编译通过、参考真值 `assert_close` 等价、崩溃恢复零脏读、延迟／内存硬上限或补丁行数极简预算）。
  2. **`MetricNode`（连续标尺与保优棘轮）：** 声明定量指标、优化方向（`maximize` / `minimize`）、测量协议（`single_run` | `paired_abba` | `held_out_seal`）及单向历史最优棘轮指针。严格执行全局元不变量 **`M1`**：每个 `MetricNode` 显式绑定前置 `GateNode` 集合；任一前置 `GateNode` 未通过时，当轮定量读数自动降级为 `diagnostic_only`，严禁推进保优棘轮。
- **定性目标与组合指标。** 目标尚模糊时，保留自然语言描述，先用证据门槛验收。有可复现的计分规则后再添加指标。
  一棵树保留一个引导优化的主指标，可通过 `composition` 引用多个独立测量的子指标。
  例如 `{"kind":"weighted_mean","metric_ids":["quality","coverage"],"weights":[3,1]}` 让质量占四分之三。
  直接相加用 `sum`，省略权重。两种算法都要求单位和优化方向一致，请求上层读数时省略数值。
  使用 `external` 时需提供有长度限制的 `rule` 和验收方计算的读数，例如同一批样例同时通过两项检查的比例。
  评测方负责核实逐题对应关系。LoopX 不执行规则文本，也不从两个边际通过率推算交集。
  每个上层读数都要求同一批次、同一候选和同一轮次的每个子指标恰有一次读数，也可全部省略轮次。
  任何子指标仅供诊断时，其上层也只能用于诊断。不可妥协的要求仍使用门槛。改写已测量的组合规则遵循指标重定义流程。
  未使用组合的旧树保持原有摘要。组合树仅可用支持此契约的客户端读写。
- **不对称自主演化铁律（防止模型放宽试卷自我判过）：**
  在新会话从零面向目标自主演化 `AcceptanceTree` 时，执行严格的权限不对称约束：
  - **向右单调加严（`Append-Only Tightening`）与 Turn-0 未锁草稿定型默认全自动：** 裸 `bootstrap-tree` 严禁对自然语言目标做正则关键词／阈值猜测（仅初始化确定性正确性骨架 `gate.correctness_invariants` 且 `metrics: []`）；在 Turn-0（尚无任何测量读数或基线前），Agent 可直接通过结构化 JSON 注入多条并行硬约束 `GateNode` 与主优化 `MetricNode`（或修正未锁定的 Turn-0 草稿主指标），并在执行中随时追加反例 `GateNode` 或收紧门槛而无需人工审批。
  - **向左放宽或改写已锁定／已有读数的主指标（`Tree Relaxation`）强制触发 `Owner Gate`：** 凡涉及删除既有 `GateNode`、调低已验证基线门槛、改写已绑定的可执行 `check_argv`／`measure_argv`、解封 `Tier-2` 留出密封集，或修改由 Owner 显式锁定／已产生测量读数的主 `MetricNode`，控制面权威边界一律确定性拦截，必须经人类 Owner 显式拍板确认。
- **三层渐进式能力开启边界（首日零礼仪税 × 深水区自动满血升级）：**

| 开启层级 | 纳入能力清单 | 触发机制与产品界面表现 |
| --- | --- | --- |
| **1. `Default-On`**<br/>*（所有 Goal 零配置默认具备）* | • 零正则确定性 `bootstrap-tree` 正确性骨架（`gate.correctness_invariants`、`metrics: []`）与 Turn-0 结构化 `GateNode[]`／`MetricNode[]` 建尺（`SYS-9`，零后台 LLM 偷调与零正则盲猜）<br/>• 单向保优棘轮（`L1`）与单向追加反例加严<br/>• **Workbench 首屏自适应产品化视图**（废除手动开启“研究模式”开关：树中含 `MetricNode` 时——含外部 CLI／宿主驱动的独立 Core Goal——Overview 首屏自动渲染保优棘轮攀升曲线；仅含 `GateNode` 时自动展示极简门禁绿灯）<br/>• `L2` 高水位免记忆税上下文治理与语义里程碑阶段汇报（晋升、撞墙或受阻时主动汇总，日常静默） | 任意 `/loopx <目标>` 零配置文件即刻开跑，彻底隐藏租约／幂等键等内部治理术语；普通修 Bug 任务零评测税，定量优化任务自动长出指标攀升看板。 |
| **2. `Auto-Escalated`**<br/>*（按目标特征与物理观测自动升级）* | • **`Turn-0` 验证器独占 `Tier-2` 不可变留出集封存（`L3 out_of_tree_seal`）：** 检测到多轮 `MetricNode` 定量优化时，首轮建尺阶段在求解器写权限边界外生成由验证器持有的只读不可变快照（对求解器可写工作区文件执行独立 `0444` inode 拷贝，硬链接 `os.link` 仅允许用于已独立受写保护的只读材料），经验证器核实写隔离与 SHA-256 完整性后方才接纳留出读数；若无法建立或证实写隔离，则确定性受阻（或降级为 `diagnostic_only`），严禁推进保优棘轮<br/>• **`ABBA` 同父抗噪配对运行器：** 首轮双次基线探针检出指标抖动方差 `> 1%`（如墙钟延迟／吞吐）时自动启用；纯确定性指标保持单次运行省时<br/>• **`L4` 自校准平台期检测与五元组反事实分叉（`evaluateTrajectoryPlateau`）：** 斜率健康期（`No-Harm Gate`）保持静默；微增益落入经验噪声底内时导引复跑 `paired_abba` 消噪，仅在跨过噪声底后确认发生自校准步幅衰减或边际 Token-ROI 塌缩（支持可选 `theoretical_bound` 剩余缺口削减豁免）时激活跨族分叉，并附带死胡同候选排除与剩余预算可行性检查 | 不给简单任务强加双倍测速与分叉开销；一旦进入长程深水区，防过拟合、抗硬件噪声与跨族破局三大机制自动就位。 |
| **3. `Explicit Opt-In / Owner-Gated`**<br/>*（人审拍板或显式插件挂载）* | • 门禁放宽或主指标重定义（强制 `Owner Gate` 人审）<br/>• 重隔离或外部算力 `WorkspaceProvider`（本地无特权 Git Worktree 默认作为一等 `L0/L1` 路径；Docker `--network none` 零出域认证、锁频远程 GPU 队列或集群执行器作为可选插件挂载）<br/>• 重型形式化证明叶节点（`Lean 4 / TLA+ / Quint`）与独立双会话 `Verifier-Critic` 裁判席 | 将高权限试卷修改权锁在人类手中，并将重型 IaaS／形式化工具链与核心微内核启动彻底解耦。 |

- **时间与查询频次维度的留出集暴露度计量（Contamination Ledger）与三级验证漏斗（`planned_gap`，演进自 [PR #10775](https://github.com/loopx-project/loopx/pull/10775)）：**
  [PR #10775](https://github.com/loopx-project/loopx/pull/10775) 已完成空间维度上的树外物理密封（`sealed_holdout_ref` + `SHA-256` 指纹防篡改），阻断了求解器对留出集的数据写入；但在多分支并发迭代下，即便盲测集具备 `0444` 只读隔离，反复读取同一份留出集挑选候选配方仍会触发多重假设检验下的**赢家诅咒（Winner's Curse，候选试得越多，随机噪声正向偏高的候选越容易胜出，系统性高估真实泛化能力）**，令标尺在统计意义上“热透失真”。LoopX 在空间密封之上补齐时间与查询频次维度的暴露度治理（`planned_gap`）：
  1. **`sealed_holdout_ref` 单调暴露计数（`exposure_count`）：** 在 `sealed_holdout_ref` 元数据中维护只增不减的 `exposure_count`（累计被用于候选筛选或棘轮晋升裁决的次数；除非轮换全新未暴露留出分片或经人类 `Owner Gate` 显式拍板，严禁清零或回退）。
  2. **产品化「秒级零调用受控重放 → 分钟级局部配对探针 → 小时级冰封留出集」三级漏斗与 Workbench 高暴露预警：** 日常分支迭代仅运行前两级（Tier-0 复用已录制基线输出／轨迹做秒级零调用确定性差分重放定位受影响样本，Tier-1 仅对受影响样本与构造边界反例运行分钟级 `paired_abba` 局部配对探针），只有越过统计显著性门槛的候选才获准消耗一次 `Tier-2` 冰封留出预算；一旦 `exposure_count` 越过暴露上限，Workbench 直接亮起**「留出集高暴露预警」**，防止过热标尺静默放行过拟合改动。
- **面向半开放通用工程与研究任务的「渐进式长出形式验证器（Progressive Verification Ladder）」：**
  不同于状态坐标完备、可预先写出纯函数真值状态机做全空间穷举的闭合有限域问题，LoopX 面对的通用工程与开放系统研究任务（如数十万块长程轨迹 `<15ms` 可组合 `CLI` 检索、算子／调度器压测或大规模架构重构）不存在封闭全局真值表——若强求 `Turn-0` 冷启动前先写重型形式化规范，过高的冷启动门槛将直接劝退绝大多数真实任务与开发者。LoopX 以**渐进式验证阶梯（Progressive Verification Ladder）**求解这一边界：`Turn-0` 以零开关的轻量可执行 `GateNode` + 树外物理密封（`out_of_tree_seal`）低门槛起步；每当 Agent 在运行中踩到真实故障边界（如超长输入触发 OOM 后补进前置长度边界门禁、并发或多卡规约出现分母漂移后补进单路／多路整步零差分检查）或进入 `L4` 高原停滞时，将新发现的局部不变量通过**单调右向收紧（`Append-Only Tightening`）**持续沉淀进该 Goal 的 `AcceptanceTree / VerifyTree`——让半开放任务在演进过程中自己长出专属的“小而可验证的铁尺”，以精炼可验的局部不变量监督高吞吐生成系统。

### 从成功修复中发现系统问题

导入器每次碰到有歧义的单位，就补一种拼写。每张单都能关，每次验收都绿，
下一次失败却仍然可以预见。系统可能需要让输入显式携带单位，而原评测只考
已知拼写。等已有指标下跌才复盘，就会错过这种问题。

**一个 Goal 维护一份目标和验收树。** Loop 按认领范围做事，Session 提供执行上下文。
在现有重规划点，Agent 可以选择复查系统机制，包括在成功交付后。无需常驻评审会话、
额外额度通道或定时器。需要独立验证或不同权限时，可以委托另一条 Loop，在明确范围内
取证并回传同一个 Goal。共享目标不授予读取同伴私有历史的权限。

| 要回答的问题 | 证据与决策 |
| --- | --- |
| 这次哪里错了？ | 修复个案，记录复现条件，交付达成就关单。不要为研究保留已完成的任务。 |
| 什么机制持续制造这些问题？ | 对照近期修复，包括成功样本。还原补丁各自在替系统做什么判断。比较“缺少共同不变量”和“彼此独立的局部缺陷”两种解释。找一个让两种解释给出不同预测的新样本，再选一个可能被改坏的对照。若问题无关或实验价值低，可以保留局部方案。 |
| 现有验收能看出差别吗？ | 用原评测和独立增量集分别回放两个实现，核对目标路径是否执行。调优前隔离发现问题的样例和未见变体。分列路径覆盖、失败、成本和不确定性。缺权限或未命中路径时，迁移收益未知。 |
| 下一步改什么？ | 用现有步幅决策记录预测差异、最少证据和成本上限。值得长期保留的反例按上述规则补入共享验收树，通用检查沉淀在领域 Verify Tree。读回新基准，在同一口径重测旧实现，再比较下一次改动。原评测继续防回退。 |

**周期复盘。** managed Turn 日志已记录 Agent 做了什么、测了什么。工作记录只增加
日志定位键。无需另写摘要，也不能从下一步动作推断本次修了什么。

从当前执行者的有界证据视图中最多对照六次工作。优先看本窗口，保留多次“等待评审”
之间的实际修复。窗口较短时可补充另一项任务和同一 Todo 上更早的工作，最新样本必须
来自本窗口。仅按入选记录的键读取已提交日志，核对目标实例、执行者、Todo 和结算身份。
逐条展示工作与验证证据，标明省略条数。按原证据引用可查看更完整的报告和原始总结。
缺键或绑定不符时只保留引用，不扫描全部日志，不改写历史回执。

Agent 自述只能提供线索，不能证明问题同源、通过独立验证或在另一项任务上达成交付。
若怀疑有共同规则，可以先用未见变体和负对照做低成本验证。Agent 可不采纳、等待、保留
或换路。复盘频率、关单、评测权限和验收树写入规则保持不变。

**复盘示例。** 上轮决定继续 A，后来 B 的修复暴露出评测集的共同盲区，可以据此提出
能区分两种方案的用例。要认定 A 有进展，仍需引用决策后属于 A 的工作记录。
同名产物或计划旁的说明都不能证明归属。若上轮已明确改道到 B，则按该决策复盘 B。
要证明系统普遍改进，还需用真正走到目标路径的未见变体检验。

**验证与后续。** 配对回放同样全绿的连续修补与无关成功，加入重复记录、扣额、
归属缺失和读取受阻。先验证 Agent 实际收到什么，再在同预算下比较有无提示的决策，
测量人提醒前的发现率、错误归类、留出样本收益、回退和人工介入。单纯增加题目或提案
不计收益。进一步自动化前，要看到下一条 Loop 读到新标准并在未见变体上改进。
撤回提示不改写已记录的决策。

### 归属与权威

每个协作状态机在所属契约与验证矩阵中声明其状态／决策 owner、可接受命令或观测、前置条件、副作用、提交点、回执及下游消费者，禁止把生产转换逻辑直接复制进测试模型充当预期真相。

生产状态转换拆分为三项职责：

1. 将外部输入与历史存储解码为合法的领域类型值。
2. 基于不可变快照、命令与显式权威事实做纯函数决策，返回 typed decision 或 effect 描述，不执行 IO 或读取系统时钟。
3. 在既有权威边界内重验当前前置条件、持久化提交，并将回执传给下一消费者。

报文符合 schema 与纯决策通过，均不证明快照在提交刻仍然有效；锁、CAS、租约世代、来源见证与 provider 接受仍由各自执行边界负责。

### 状态模型与 schema

遵循[状态分类](../../product/core-control-plane/state-definitions.md)区分持久领域状态、派生决策、执行／结算阶段与只读投影：正交维度建模为积类型，互斥分支建模为和类型，不为简化测试或界面展示而落盘可推导布尔标记。

形式化或状态机测试模型仅抽象所选不变量涉及的身份、状态与跨 owner 依赖，显式声明有限参与者／资源上限、轨迹深度、故障集合与省略行为。模型动作映射到公开命令或生产事务入口，每次转换后通过独立路径读回持久状态。本 RFC 不要求新增生产持久化字段。

### 门禁如何证明自己有效

Turn 0 写明承诺及范围外的性质。每次新增或修改关键 `GateNode`，在相同条件下
让有效样本通过，让只违反该性质的样本稳定地因预期原因失败。例如同一 Turn
恢复后应只扣额一次。让门禁分别读取一次扣额和重复扣额的记录，后者必须触发
重复扣额断言。超时、依赖缺失或两者都通过均不能证明门禁有效。机制与输入
基线不变时可复用这对证据。该检查不证明跨存储后端的并发正确性。

对有状态切换，先用有界模型枚举事件顺序，再在提交与确认之间注入故障，
最后从生产入口回放并独立读回结果。将三层证据绑定到同一条轨迹。
只保留一个生产决策方，迁移时一并移除被替代的实现和桥接测试。
手写模型和纯谓词证明都不能单独证明运行时与模型等价。

### 形式化在 Verify Tree 中的位置

形式化用于把高风险规则收敛为机器可检命题，而非要求全仓所有逻辑一律定理化。先从用户成果与可读反例出发：当事件交错、租约／快照世代、时间算术或跨状态机交接令样例测试难以穷尽边界时，对关键规则做形式化；涉及开放式定性判断的条款则保留授权评审人与声明输入。采用能复现目标反例的最小模型，并将模型结论与其到生产代码的映射覆盖一并审阅。

| 要回答的问题 | 方法与证据边界 |
| --- | --- |
| 数据能否表示非法状态？ | 用静态类型与边界解码测试拒绝非法状态组合及不兼容报文；当前执行权限仍在效果边界复核。 |
| 各自合法的事件交错后是否会出错或永久卡死？ | 用有限枚举或 TLA+/TLC 探索关键顺序，对每段前缀检查安全性；推进性检查须写明可用性、公平调度与门禁前提，有界结果仅覆盖所建模型与假设。 |
| 稳定的纯规则是否在全输入域成立？ | 谓词与输入明确时使用小型 Lean 4 证明（如租约截止时间算术、UTC 评审排序与分页不变量）；提供时钟、身份与 IO 的适配层仍需实现测试。 |
| 候选代码是否忠实实现了规则？ | 将模型事件与观测映射到真实命令与持久状态 owner，通过状态序列生成、确定性回放与故障注入按独立预期核验，并在声称支持的各后端或宿主读回效果与保留状态。 |
| 开放式产物是否合格，或某项优化是否净收益为正？ | 由领域独立 verifier 或已声明的人工评审裁决验收；在必需行为全部通过后，用配对测量评估可观察范围内的完整成本与收益。 |

只要不可逆提交、回执观测与下游发布可能交错，就必须建模为分立转换而非单步原子操作。原子模型可用于厘清纯规则本身；崩溃恢复与并发安全则必须展开真实存在的中间间隙，并在对应实现接缝注入故障。同时保留最短失败序列与正常对照，并借助定向语义变异确认缺少护栏时回归用例确实报错。[Resonate 规格](https://github.com/resonatehq/resonate-specification/blob/6b120adc47a45f5b2e796fede1ae6b245e1a6d66/README.md#layout)展示了抽象规则模型、展开交错模型与实现轨迹检查器的分层配合。

例如，受验收树门控的上下文折叠可写为如下形式不变量：每次实际执行折叠时，所有适用且必需的叶节点均持有绑定同一当前候选与验收摘要的通过回执；若固定其余叶节点而仅将其中一张回执改为旧候选或旧验收版本，参考模型必须保持 `KeepRaw`，随后再经真实宿主回放核对实际交换决策、保留前缀字节与持久读回。模型、代码映射与运行时回放分别作为独立证据留存。

常规改动优先运行低成本检查，将状态空间深搜与真实宿主回放集中在有实质后果的状态转换和已声明故障边界。引入或晋升新 verifier 前须评估构建、评审、维护与重复执行成本；运行时调用仍受既有能力与验收权限约束。

**系统级变异测试（`planned_gap`）。** 除了单项门禁的反例，还要检查 **LoopX 五大核心主权状态机**——（1）**`Todo / Lease`** 独占认领与 `lease_epoch` 代际围栏、（2）**`Turn`** 准入与仅一次幂等结算恢复、（3）**`Steward`** 跨 Goal 观测与作用域委派投递、（4）**`Context Folding`** 受回执门控的 `VerifiedClose`（`KeepRaw` 回退）与前缀保序、以及（5）**外部通道**幂等回传与默认拒绝公私边界隔离——系统性自动注入**单点逻辑／语义变异（Single-Point Logic/Semantic Mutants）**并核算**变异捕获率（Mutation Score）**（`planned_gap`）：凡非等价单点逻辑变异（如移除 `lease_epoch` 比对、放行旧口径回执折叠、跳过 `CommitUnknown` 权威读回或放宽受众脱敏），必须被所属 `VerifyTree` 叶节点确定性捕获；任何存活变异要么经严格证明属于数学／语义等价转换，要么直接定性为必须补齐反例 `GateNode` 的验证盲区（严禁以测试通过数量或行覆盖率替代变异捕获率）。

### 命令与恢复生命周期

跨状态机旅程至少覆盖以下交错与故障顺序：派发前拒绝、提交前中断、提交后丢失响应、同 operation 精确重试、冲突重试、租约转移或过期、飞行中效果取消、进程重启以及投影延迟送达。

取消按所属领域契约阻止后续新派发，但不抹除可能已提交的外部结果；恢复始终沿用原 operation 身份，结果未知时必须经权威读回对账，禁止换新身份或盲目重跑。纯决策回放、回执恢复与反事实模拟遵循 [Effect Interpreter](agent-loop-effect-interpreter-v0.zh-CN.md) 的独立契约。

### 检测、控制与恢复证据

下表界定跨 owner 组合处置边界，不构成新的全局错误枚举或生产事故账本。可选偏离检测遵循[有界检测合同](optional-semantic-assistance-jev-v0.zh-CN.md#检测结果与所属规则的衔接)，失效证据对下游消费者的影响遵循[对齐 §3.8](shared-goal-alignment-and-governed-amendment-v0.zh-CN.md#38-失效证据与受影响消费者)。

| 观察与所属证据 | 可采取的控制 | 恢复需要的证据 |
| --- | --- | --- |
| 身份、权限或 lease 检查失败 | 拒绝新的受保护执行/提交；仅按已资格化 Host 合同停止所拥有进程 | 当前合法 owner 与有效前提；旧输出不授予新权限 |
| 类型化瞬时 Host 故障 | 既有有限重试政策、同一逻辑 intent 与已检查次数预算 | 当前准入与已解决的效果不确定性；退避不证明修复 |
| 独立 task/acceptance 检查发现具名 criterion 失败 | 阻断该范围的成功验收/结算；保留失败 candidate 与原身份 | 实际修复或合法重规划，再按当前依据检查 criterion 及声明输入 |
| Validator 不可用、无定论或必要输入不可读 | 保留证据缺失与既有 fail-closed gate | 取得可用证据；无法检查不等于内容为假 |
| Observer/模型怀疑偏离 | Advisory，或显式启用的既有 replan 路径 | 领域调查/当前验证；信心或未触发信号不解除已确认失败 |
| 显式消费依据失效/不可用 | 在所属依赖/验收边界拒绝新的当前使用；保留历史与无关工作 | 当前获准来源与 consumer eligibility；语义失败已确认时另需 criterion 重验 |
| Provider 效果未知 | 保留 intent，阻断后续效果 | 同 operation 的权威读回；不能生成替代身份 |

每条恢复轨迹保留被质疑的条款或前提、来源与 validator 依据、受影响的 `Goal`/`Todo`/`Turn`/产物/effect 身份、已提交或未知效果、允许的下一步动作及解除限制所需的复核检查。直接复用既有领域记录；确需扩展字段时归真实生产者与消费者所有，不设通用报文信封。

外层 JSON 与哈希合法但内部计算错误的产物，仍违反检验计算正确性的条款；文件存在不能证明更高阶的业务主张。声明的 verifier 必须固定版本、作用域与当前来源依据，在产生实质后果的验收、上下文折叠或下游采用前以及依据变更后执行检查，并写明成本与覆盖上限。滞后发现时严格区分已拦截、已提交与仍未知三类效果；本地状态恢复不能静默抵消外部 provider 已产生的副作用。

```text
观察 + 声明的 criterion/source basis
  → 所属检查：失败、证据不足或有界疑虑
  → 原身份下的有范围准入/验收决定
  → 获授权修复、重规划、接管或同 operation 对账
  → 当前验证 + 未解决效果读回
  → 继续合格工作，或保留可见的有范围限制
```

上述链路组合既有领域 owner，而非构造单一全局状态机。接管未完成的修复工作不要求事先通过完成态 validator，但要求具备当前归属权、如实继承失败／未知事实并通过既有执行准入；声明恢复前，接收方必须独立满足受影响的验收条件。

最近可信恢复点必须是**具名且已核实的依据**（身份、固定产物／来源版本、适用验证与效果回执）。若仅存阶段 journal，则只可声明阶段恢复；产物、版本或验证覆盖缺失时须保留显式限制并经授权重建与复验，不等同于自动回滚工作区或任意外部状态。重规划采纳、上下文送达、进程续跑与业务恢复保持各自独立判定。

### 安全性与有条件推进

安全性断言必须在所有已探索轨迹前缀上成立；推进性断言必须显式列出成立前提（provider 最终可达、存在当前合法 owner、预算充足、消息最终送达及公平调度机会）。用户门禁未放行或 provider 永久不可达会使推进前提失效，此时必须保持可见阻塞状态，不得伪报为成功完成。有界探索用于验证声明调度下的可达性或捕获反例；无界最终活性结论需具备带公平性假设的形式证明及实现精化论证。

**工作区修复重放（SYS-3、SYS-4）。** [四步轨迹](verify-tree-workspace-replay.json)从共享仓库主工作区中一项已认领的实现任务开始。固定 Goal、Agent 和 Todo，依次以 A、A、B、C 为 Turn ID 调用 `quota should-run --codex-app`，期间保持工作区不变，不提交进展。每行给出预期动作、修复权限、心跳观测，以及从新到旧排列的不同历史修复 Turn。

重试 A 后，B 只能看到一个历史 Turn。按请求次数计数会让 B 过早升级。在调度再次满足准入条件且已有两份持久化的修复回执时，C 必须携带这两个 ID 请求重规划，并关闭工作区修复和恢复交付权限。全程禁止普通交付。每步都要读回准入回执并核对配额扣减为零。轨迹止于结算前。

运行 `uv run --extra test python -m pytest -q tests/control_plane/test_verify_tree_release_invariants.py -k workspace_guard_replan` 验证 File 和 SQLite。替代适配器可自行初始化并读取回执，须保留新进程重试和最终读回。轨迹记录重写时必须保留的不变量（`rewrite_invariant`），当前工作区初始化方式和 CLI 参数属于 2.x 过渡适配器（`2x_transitional`）。

### Provider 合同

同一语义场景必须在每个声称支持的存储后端上穿过真实持久化边界执行；各后端注入崩溃或未决状态的方式可因实现而异，但内存替身不能资格化 PostgreSQL、SQLite 或 File 存储。外部副作用保障仍归 [provider acceptance](provider-effect-acceptance-v0.zh-CN.md) 所有，领域独立 verifier 运行在求解者写边界之外。

## 6. 备选与选择

- **仅靠分散样例测试与临时补丁：** 容易遗漏跨 owner 交错边界，且在高频自主修改中不断堆积防御性包装，无法追溯某条护栏究竟保护哪项用户成果或哪条历史反例。
- **单一全局状态机或全仓强制形式化证明：** 状态空间急剧膨胀、模糊单一 owner 权限边界，拖慢实际产品演进。
- **选定方案——建立在单一 owner 语义状态机之上的 Verify Tree 与分层验证：** 保持领域权威模块化，仅对高风险纯规则与交错接缝做精巧建模与证明，将最小反例锚定到真实生产入口，并为大规模减法重构提供冻结的验收契约。外部模型检验或证明工具仅在能降低具体切片验证成本与风险时按需引入。

## 7. 安全、隐私与兼容

资格验证使用合成隔离 Goal、一次性存储与受控 provider，不改动活跃 Goal、不触发真实外部通知，除显式启用的基准层级外不消耗付费模型调用。公开反例与验收树夹具仅包含有界合成事实，严禁混入用户对话原文或本机私有路径；跨领域迁移仅传递获准公开的回执与引用。既有 wire 版本、`omitted`/`null`/显式清空语义、回执身份与默认关闭行为保持不变，确需调整时仍走所属契约评审。

## 8. 三层演化、迁移与回滚

### 三个循环如何演化

Verify Tree 将验证从“事后静态门禁”升级为驱动系统持续演进与做减法的三层闭环：

1. **循环 1——固定验收树下的任务内提升。** 在单次任务执行与候选对照期间冻结验收树版本与裁决 verifier，先用廉价检查和既有反例定位下一步修复，仅在强检查证据足以改变准入、验收、上下文折叠或接续决策时调用高成本验证。
2. **循环 2——基于反例与留出样本改进验收树。** 将生产故障、管家评审发现或群聊沉淀的设计洞见提炼为显式规则，配套可复现旧失败、预期裁决与留出正常对照；在同一批轨迹上回放新旧规则，量化漏检、误拒与新增验证开销并交由所属 owner 审定。尚无低成本精确 verifier 的领域可先构建诊断代理指标，再用求解者写边界之外的独立强检查与留出样本持续校准；一旦相关性退化，代理指标即退回仅供参考直至重校准通过。
3. **循环 3——面向固定验收树的减法重构与系统重写。** 冻结验收树、反例集与配对测量口径，按可回退切片逐步替换或硬删除冗余实现（例如 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) 中的 Python/TS 双生逻辑、逐 RPC 短连接包装与旧前端栈），全量穿过真实生产入口与基线对照：**先守住全部强制行为与恢复叶节点，再比较独立验收达成率、墙钟耗时、完整 Token/USD 成本与人工注意力开销**（评估控制面或 verifier 增益时须设置具备同等独立检查能力的强 Stop-Hook 反事实对照，并将构建 verifier 的一次性投入与单轮重复执行成本分开记账）。

LoopX 自举是首个落地场景；通用外部领域直接复用这套目标—约束—反例—版本化证据结构与三层循环协议，由领域 owner 接入各自的状态定义、隔离 verifier 与获准样本。

### 切换与回滚

替换实现前先建立独立不变量与最小反例，经同一生产入口完成固定 `base`/`head` 对照后一次性切换单个完整 owner 并删除冗余旧分支；仅保留带明确退出条件的最小兼容读取器，迁移完成后即拆除临时比对脚手架。回滚沿切片既有协议执行，完整保留已提交回执与未决恢复义务；本 RFC 不授权静默数据迁移。

## 9. 验证与验收

| 主张 | 证据 | 必须结果 | 边界 |
| --- | --- | --- | --- |
| 内部状态合法 | 编译期负例与边界解码测试 | 拒绝非法组合，保留受支持报文输入 | 类型不等于当前权限 |
| 决策确定 | 同一可信事实与命令，附输入隔离检查 | 决策一致且可观察输入不被篡改 | 纯决策核不执行 IO、不读时钟 |
| 组合安全 | 独立模型上的有界动作与故障交错序列 | 无陈旧提交、重复扣额、跨代混读或虚构回执 | 写明探索值域与省略情形 |
| 恢复推进 | 依赖可达且调度公平的具名序列 | 原工作恢复推进，或停在契约定义的可见门禁 | 不声称无界活性 |
| 实现一致 | 固定 base/head 生产入口轨迹与独立持久读回 | 保持预期语义，有意变更具备独立论证 | 必须穿过真实受影响后端 |
| 测试敏感 | 历史真实缺陷或定向语义变异 | 修复前／注入变异时必挂，修复后通过 | 禁止从候选输出倒推预期 |
| 用户接续 | 受影响的 CLI 与打包 App/Lark 旅程 | 状态、下一步动作与原上下文回传真实可核 | 未覆盖入口显式标为未资格化 |
| 业务错误控制 | 身份与哈希合法但内容违反声明 criterion | 独立失败阻断该作用域新的成功验收与采用 | 仅检测报文格式损坏不够 |
| 恢复与折叠依据 | 检查与消费之间产物、verifier、条款或来源变化 | 旧通过回执不得验收新依据或折叠原始上下文；未知效果仍须读回 | 不声称任意文件或外部状态自动回滚 |

在既有 PR 证据中记录随机种子或确定性枚举上界、归一化观测、失败／跳过计数与最小反例；缩减失败序列时不得裁掉触发缺陷的因果前提，长期只保留守护持久行为的反例。

### 以通过行为约束为前提比较效率

[行为约束与效率微基准套件](https://github.com/loopx-project/loopx/blob/5b72966c4d42631a605a9bfd95f144df22aff977/benchmark/microbench/README.md)示范了如何把效率读数挂接到验收树的三个有界行为子目标下：恢复决策关键上下文、在工作集切换时保住失败事实与未结义务、以及维持重放安全的执行权限与结算。Tier-0 确定性检查与真实模型消费探针分别支撑不同叶节点，真实宿主的端到端联合运行则单独验收；任一实验臂未通过必需行为时，所得数字仅留作诊断，暂停导出效率结论。

面向窗口容量目标时，报告峰值占用及有效窗口已知时的最小余量，注明单次请求输入代理值，并将不可观测的窗口分母或残缺遥测保留为未知。累计输入、缓存命中与未缓存输入、输出、墙钟耗时、模型／工具往返次数以及恢复和验证自身开销须分项报告：更小的首包可能带来额外补读，更低的窗口峰值也可能伴随未缓存输入或墙钟延迟上升。效率对照须在相同验收成果、起始状态、宿主、模型与预算下进行——运行开关用同版本 A/B，代码改动固定开关做 `base`/`head`，并用同条件重复 A/A 估计噪声，历史读数与失败始终保留原始运行条件。

Verify Tree 将 **Tier-0 / Tier-1 微基准**与 **Tier-2 / Tier-3 长程效果 × 效率学术基准**统一纳入叶节点验收体系：

- **`B01` — Tier-0 / Tier-1 双模型微基准（`benchmark/microbench` M1–M3，[PR #9508](https://github.com/loopx-project/loopx/pull/9508)、[PR #10292](https://github.com/loopx-project/loopx/pull/10292)）：** **M1** 核验作用域按需读取（`context-read --select`，保留可运行任务选择、高优阻塞 `P0` 可见性与指针原文恢复）；**M2** 核验 `VerifiedClose` + `Stage-then-Swap`（`FoldToReceipt` / `EpochReset` 逐字保留 `failure_facts` 与 `open_obligations` 且实现净正 Token 节省，否则回退 `KeepRaw`）；**M3** 核验认领／门禁／单次幂等结算及共享同一独立检查的强 Stop-Hook 反事实对照。只要 Base 或 Head 任一必需行为叶节点失败，效率读数一律降级为 `diagnostic_only`。
- **`B02` — Tier-2 / Tier-3 长程 RSI 与元推理基准（`FrontierCS-2 / SForge / EdgeBench` 及 [Target/Yardstick/Stride 决策](target-yardstick-stride-decisions-v0.zh-CN.md)）：** 将长程自主演化的四类典型失败模式直接映射为可验证分支：（1）分母膨胀／控制面税（目标 `<5%`）与未缓存输入抖动消除；（2）依托显式 `Target / Yardstick / Stride`（`grow / switch / verify`）元决策跳出短视局部爬山平台期；（3）在留出样本集上对照树外权威 Oracle 持续校准非标量代理 Yardstick 的局部邻域排序保真度（防止头部排序反转）；以及（4）确认截止期（confirmation-deadline）完整记账与保护在位已验证产物的同状态反事实沙盒分支 $\tau_B(s; a, a_0, \pi)$——要求证明配对因果净增益（$\Delta J > 0$）。

### LoopX 自举分支与迁移

在扩展更多宿主与外部领域前，LoopX 先在三条核心自举分支上打通验收树闭环：

**PR 评审依据可信。** 维护者与管家巡检必须基于当前提交的可信评审证据决定下一步。在已合入的 [PR #9546](https://github.com/loopx-project/loopx/pull/9546) 中，[排序证明](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardExactHeadReviewOrder.lean#L39)核验记录保留、UTC 时刻排序与平局决胜及关键时间不可读时的回退；[链接归属证明](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardReviewLinkCorrelation.lean#L35)区分唯一节点 ID 直配与须先证实读取完整且匹配唯一的后备路径；[分页证明](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardReviewLinkPagination.lean#L50)与[实现测试](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/tests/test_steward_pr_merge_and_review_signal.py#L470)将有界读取规则映射回真实评审记录，并保证全量列表不可得时单条精确匹配仍可在自身范围内使用。开放候选 [PR #9548](https://github.com/loopx-project/loopx/pull/9548) 进一步给出关键[跨代混读反例](https://github.com/loopx-project/loopx/blob/973f8178c2a3309071880d7c8c9f16ae8c8973ee/regression/StewardPrSignalPagination.lean#L1496)：多页返回相同总数且 ID 无重复时仍可能混入前后两代仓库状态，无法确认同代一致时必须保留上一份可信观测（与经核实的完整空列表严格区分），在所属 owner 验收合入前按候选证据保留。

**安全折叠上下文。** 将上述依据一致性规则迁移到工作集压缩场景即可捕获核心反例：表面全部通过的一组必需回执中，只要有一张仍绑定旧候选或旧验收摘要，就不得折叠。按 [VerifiedClose](verifier-hook-co-design-v0.zh-CN.md#3-verifiedclose) 核对当前候选、验收摘要、verifier 版本、`Goal`/`Todo`、父纪元与子作用域；证据残缺、陈旧、失败或不可读时一律返回 `KeepRaw` 与作用域内原因，普通完成回执不能替代独立验收。即便当前验证通过，仍须满足无未结义务与低材料重叠前提，再由 [Stage-then-Swap](history-working-set-context-policy-v0.zh-CN.md) 核验有界预取与净收益替换。真实宿主回放须分别观测独立验收、折叠资格与实际上下文切换，确保父前缀逐字节不变以复用 KV-Cache 并隔离私有证据；模型可提议上下文策略，由宿主与所属契约准入执行。

**Turn 恢复与后继准入。** 跨状态机交接分别保留原操作与租约世代、持久提交、回执读回、后继发布与准入及结果送达，按四类序列核验：

| 检查 | 事件顺序与预期观察 |
| --- | --- |
| 原效果恢复 | Provider 已提交、响应丢失、进程重启。先按同一 operation 读回：已提交则返回原回执且不重复扣额；确认未提交且当前有权才沿原身份重试；结果未知则保留待对账状态。 |
| 陈旧租约世代 | 旧执行者首次写回送达前，新租约世代已生效。拒绝旧世代提交新的受保护效果，历史回执仍按自身权限规则只读访问。 |
| 陈旧的后继证据 | 后继 `Todo` 已登记，但在迟到 ACK 用于关闭原重规划 Turn 前已被转交或延期。拒绝将该后继就绪态当作当前结案证据，保留原 Turn 恢复身份，后继新轮须独立准入。 |
| 有条件推进 | 当持久状态可读、适用门禁解除、当前权限与额度有效且调度公平时，验证恢复后合格后继可正常进入可运行态，并记录前提与实测观察。 |

现有[有界 Turn TLA+ 模型](../../../tests/models/turn_recovery/README.md)（将结算抽象为单步）、[恢复状态机测试](../../../tests/control_plane/test_turn_recovery_state_machine.py)与[租约截止时间 Lean 证明](../../../tests/models/host_lease/README.md)构成分层起点；共用反例还须穿过受管 `Turn` 与原生 `quota` 生产入口及真实存储后端回放，并在静默等待、强制重规划与写回已落盘三类对照中分别读回宿主启动次数、原 Turn 绑定与扣额次数。

## 10. 运维契约

本 RFC 不增加后台常驻进程或人工运维步骤。既有状态与注意力投影直接暴露待办工作、未知效果、阻塞门禁与投递失败；资格回执严格绑定精确提交与存储后端，形式模型或合成回放通过不会自动晋升 runtime profile 或切换默认开关。

## 11. 规范性交付计划

| 里程碑 | 交付 | 前置 | 出口 | 回滚 |
| --- | --- | --- | --- | --- |
| M1 | 一条拒绝非法状态的 typed 决策／结算边界 | 真实调用方与独立不变量 | 类型负例、解码兼容与公开路径证据；不声称完整跨机组合 | 撤销有界替换 |
| M2 | `ownership → writeback → settlement` 恢复序列与 Verify Tree 自举首轮试点（PR 评审证据 + 旧回执折叠拦截回放） | M1、具名真实后端、故障接缝与固定反例 | 有界轨迹、变异敏感性、租约／崩溃读回及真实入口 `KeepRaw`/`FoldToReceipt` 验证 | 保留持久反例回归，回退规则或适配改动 |
| M3 | 后继调度、原上下文结果送达与循环 3 减法切片门禁 | 真实调度／投递调用方与 M2 契约 | 有条件推进、行为优先的完整成本对照及打包 UI/CLI/Lark 读回证据 | 按既有切片与投递协议回滚 |

落地推进沿用既有领域任务与总路线检查点，不要求无关迁移先于有界修复完成。[Monitor 静默到到期 checkpoint](ledger/typescript-control-plane-migration-v0/2026-10-02-monitor-quiet-due-recovery.zh-CN.md) 记录了有界 CLI 重放与后继推进证据及其 M2／M3 覆盖边界。

### Turn 结算资格范围

在 Turn 有界上下文内（初始实现基线 `98acf52e7e41c193959bd45db622c65298273714`），`settlement_provider.ts` 先在 TypeScript 纯规则层准入 provider 返回值与读回结果，再允许 Python 写入 checkpoint、中止被拒尝试或重试确认不存在的 effect，Python 仅保留回调调用与 journal IO，在删除重复分类包装的同时不引入通用 effect 执行器。

有界序列覆盖三步有序效果（`writeback`、配额扣减、终态收口）、提交或 checkpoint 前后的单次中断、未决读回等待、失败 Turn 显式重试与幂等重放。`tests/test_loopx_turn_settlement_recovery.py` 穿过生产 Turn 入口、真实 File journal 与持久化**合成** provider 账本验证单逻辑效果单次提交、阶段有序、未知期保留 `prepared`、零重复宿主启动与对账后推进（含 4 项修复前先写 checkpoint 后校验的历史缺陷回归）；`tests/test_loopx_turn_driver.py` 在一次性 File 状态上验证真实 CLI 写回与配额 provider 及 run index 独立读回。进程异常注入不代表断电持久性证明；租约转移、过期 owner 竞争、PostgreSQL 权威后端、后继调度与 App/Lark 送达仍归开放的 M2／M3 范围。

### 基于源码的实现顺序

下表跟踪 M2／M3 与路线图 R2／R3／R4 下的独立组合切片（源码基线 `233cc76fd22760947d73e1501032b8b77e28148b`）；候选检查点不代表完整 M2 验收收口。

| 有界结果 | 既有入口与 owner | 当前 checkpoint 与决定性出口 |
| --- | --- | --- |
| 声明来源链失效阻断当前使用 | `Delegations.read/start`、`delegation_results.py`、`delegation_result_use.ts` | `current_use` 区分历史完成和当前资格。新派发、采用与结算共用来源链检查；原 operation 重放只读回。File/SQLite 三层来源反例和打包团队证据页验证撤回、原因、输入引用与修复后重读。 |
| 独立检查失败可复核原任务 | `executor`、`task_validation_failure.ts`、canonical controller JSON、`Delegations.revalidate` | 已资格化 task-postcondition 失败保留 repair/replan；旧记录仍 generic repair。CLI/MCP/App 显式复核原 Turn 的缓存结果，未修复继续失败，修复产物后沿原效果结算；持久化复核意图及原提交回执支持响应丢失后的同一执行恢复，不重复 Host 或扣额度。 |
| shadow 说明条款及观察范围 | progress-review receipt/context、`progress_review_evidence.ts`、canonical acceptance inspect | 可选择任务当前规范 criterion；精确 GoalRef 保持实例身份，任务变化或实例重建撤回旧判断。独立旧核心只保留手工研究的旧格式；规范 scope 不降级。显示独立维度、净文件变化覆盖、缺失及存储未知。默认 off 和 assist 既有触发规则保持不变。 |

`validation_failed` 扩展统一由 canonical JSON、代码生成器与语义词表派生，不手改生成代码；Host 格式异常不会误判为后置条件失败。`revalidate` 是显式有副作用的恢复操作，产物修复通过后沿原结算继续推进，本身不改代码、不重跑模型、不切换 Agent，也不会抹除未对账的未知 journal 效果。`validation_stage=task_postcondition` 的失败重试直接复用缓存 Host 输出重跑校验，而实际代码或产物修复须走当前有界执行准入并按固定 criterion 复验；未保留验证依据的普通零退出码命令不能升格为持久业务检查点。

来源链单次准入最多读取 64 个 operation、16 层并按 operation 合并重复读取，以 15 秒经过时间限制发起新检查（已启动 validator 保留各自超时，预算耗尽按不可用 fail-closed 处理而非回退缓存成功；多个本地委派输入不构成跨源原子快照）。可选 `acceptance_scope` 严格限定在选定工作区内的 registry/runtime 路径，不把私有命令或本机路径拼入模型输入；CLI、MCP、打包 App 与受影响飞书入口共用同一后端 owner，不新增飞书专有协议，实时纠偏、远端恰好一次、任务接管、observer 质量与受控干预仍归各自既有 RFC 所有。

- **跨状态机发布不变量整合：** 真实 File 与 SQLite 后端上的可执行发布检查（`tests/control_plane/test_verify_tree_release_invariants.py`）已与仓内 Lean 4 证明（`regression/`）及有界 host-lease / turn-recovery 模型（`tests/models/`）合拢；具体基线与保留在 M2/M3 开放范围的事项见 [VerifyTree 整合检查点账本](ledger/verify-tree-v0/2026-12-05-v2-4-2-consolidation-checkpoint.zh-CN.md)。
- **多 Agent 重规划活性与执行就绪性：** 展示预算无关的 deferred resume 跨 Agent 公平保留、跨 peer 无人认领阻塞后继的车道隔离、Vision ACK 防空转与未闭环活性重写契约，以及执行层账号订阅资格就绪性已沉淀至 [多 Agent 重规划活性 VerifyTree 检查点](ledger/verify-tree-v0/2026-12-06-multi-agent-replan-liveness-verify-tree.zh-CN.md)，并在 `tests/control_plane/test_verify_tree_release_invariants.py` 中接入真实 File + SQLite 后端校验。
- **管家 Token 效率与上下文连续性（`S1`–`S6`）：** 多区块无损私有快照卸载、完成后提交的语义增量投递与 cascade 换轨前重封帧、精确源绑定（`manager_input_matches`）、`not_read` 覆盖诚实性、零首轮条款流失的已预热样板消除，以及行为门控 Token 效率棘轮与关闭开关等价性已沉淀至 [管家 Token 效率 VerifyTree 检查点](ledger/verify-tree-v0/2026-12-06-steward-token-efficiency-verify-tree.zh-CN.md)；公开 L0/L1 上下文投递契约在 `loopx` 中执行，深度 L2 管家验收套件位于仓外私有包（`loopx-project/loopx-verify-trees` 中的 `loopx-core-deep`）。
- **统一 TypeScript VerifyTree 主干、机械反漂移门禁与 `externalPackBindings` 公私分层架构：** 承载 `J01`–`J10`、`B01`–`B02`、`SYS-1`–`SYS-9`、`S1`–`S6`、7 项公开 L0/L1 套件、BYOC 垂直 RSI `DomainVerifyTreePack` schema、`externalPackBindings`（`loopx-project/loopx-verify-trees` `loopx-core-deep` 外置绑定，`LOOPX_PRIVATE_VERIFY_TREES_DIR` 未挂载 `skipped_unmounted_public_contributor` 对比已挂载检出／清单／套件核验及可选固定版本与 SHA-256 校验，不使用 Git Submodule）以及 `qualified_on_main`／`candidate_in_review`／`planned_gap` 成熟度边界的可执行 TypeScript 主干与反漂移门禁（`loopx/control_plane/verify_tree/`、`examples/control_plane/verify-tree-drift-smoke.py`）已记录于 [统一 TypeScript 验收树与领域包架构检查点](ledger/verify-tree-v0/2026-12-06-unified-ts-tree-and-domain-pack-architecture.zh-CN.md)。

## 12. 未决事项

1. **M2 最小充分探索边界：** 由领域与测试维护者按跨状态机切片确定最小参与者与故障上界，优先复用既有夹具与确定性枚举，凭可重放反例与实测成本决定是否引入外部检验工具。
2. **生产折叠入口的 `VerifiedClose` 切换条件：** 明确生产上下文折叠从消费普通完成回执切换为默认强制核验 Verify Tree 叶节点回执所需的持久索引路径与延迟预算。
3. **跨领域代理 verifier 校准门槛：** 界定外部领域中低成本代理指标相对独立强检查所需的最小留出样本量与排序一致性下界。
4. **`@loopx/verify-tree` 包与四路投影切换顺序：** 规划声明式 TypeScript `@loopx/verify-tree` 注册表与 `DomainVerifyTreePack` 加载器的分步落地顺序，经 `LOOPX_VERIFY_BIN` 平滑吸收过渡期 `tests/verify_tree/*.py` 黑盒探针而不产生双份 CI 维护负担。
5. **`AcceptanceTree` 两阶段切换、留出集暴露度台账、主权状态机变异捕获率验真与从零新会话（Clean-Slate Session）实战验收顺序：** 先完成 **Stage-1** 基础融合与减法收敛——打通 `GoalAcceptance`、自主演化 `AcceptanceTree`（`GateNode` + `MetricNode`）、首屏自适应指标视图、零仪式感 Turn 自动恢复及领域无关的 `paired_abba`／`out_of_tree_seal` 通用叶节点执行器（[PR #10775](https://github.com/loopx-project/loopx/pull/10775)），并在其上补齐时间与查询频次维度的留出集暴露度计量（`sealed_holdout_ref` 只增不减的 `exposure_count`、Tier-0 受控重放 → Tier-1 局部配对探针 → Tier-2 冰封留出集三级漏斗及 Workbench「留出集高暴露预警」）与五大核心主权状态机 `VerifyTree` 的单点变异捕获率（Mutation Score）验真（衔接 [PR #10865](https://github.com/loopx-project/loopx/pull/10865)）；同时推进 **Stage-2**，从全新零状态会话（禁止在维护分支预先手搓特化任务验收脚本）依托前沿强推理模型与**渐进式验证阶梯（Progressive Verification Ladder）**在可组合 `CLI` 轨迹检索与推理算子／调度等硬核场景自主完成指标定义与 `VerifyTree` 单调演化，并将实战暴露的摩擦反向沉淀为 LoopX 通用原语。

## Appendix A: Execution ledger / 执行记录

源码检查点及后续交付证据位于
[`ledger/verify-tree-v0/`](ledger/verify-tree-v0/)。
目录即索引。历史记录保持 append-only，当前规范性计划在本文修订，不能把
某日检查点当作永久执行队列。
