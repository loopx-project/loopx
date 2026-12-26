# LoopX 整体路线总纲 v0：产品、协作、技术与交付

- 状态：已接受
- 替代 / 关闭：无
- 范围基线：架构审计使用 2026-09-16 的 `0aa6179de`；RFC inventory 依据
  `5c62c5c03` 更新至 2026-10-11；controller/契约修订使用 2026-10-27 的
  `08e290fb5`。管家故障复现基线单独保留在第 8 节。历史工作集 RFC 的清单新增
  使用 2026-11-09 的 `701795db2`；面向终局目标的切片选择、零仪式感渐进式入口、
  结构性护城河及所选当前优先级／RFC 边界依据 2026-11-11 的 `bf8a66eb9c` 核对更新，
  并依据 `e235cde9c8` 细化 Bitter-Lesson 减法纪律与六大结构性护城河。2026-12-02
  依据 `main@255aef4da` 与 `#9852` 架构审计（`0950cea5`）完成新一轮核对，将
  **以 Verify Tree 为核心的演化与减法**（`#9664` 设计、`#9262`、`#9508`、`#9570`）
  与 **#9852 架构收敛与稳定性重构**（P0-1–P2-2，含细化后的 P1-1 KV-Cache 优先／VerifyTree
  门控上下文交付与 P0-3 VerifyTree 支撑双层 CI）提升为总纲一级支柱；不代表对所有历史
  子系统重新审计，也不将未合并提案写为已交付默认值。
- 责任：总纲拥有产品目标、跨领域依赖、优先级和组合验收；领域 RFC/稳定协议拥有具体规则；运行 Todo 拥有执行状态。
- 语言：[English](loopx-overall-roadmap-v0.md) 与本文互为语义镜像。

**本地权威检查点（2026-10-23）。** 贡献者主导的 #6396 已完成 2.0 普通 writer
截止；[#7032](https://github.com/loopx-project/loopx/pull/7032) 也已结束未迁移 Goal 的
普通读取回退。复用 canonical 创建及显式备份／迁移／恢复，不重建已退役兼容路径，
也不把这些已完成变更列为待实现前置。沿 [R5 合入后顺序](#post-6396-delivery-plan)
继续验收适用的安装升级、完整恢复／生命周期集成及剩余 D2/D3 证据。保留具名失败、
贡献者署名和兼容 1.4.2 路线；源码集成或一次安装可用不能证明所有平台、完整 CI、
存储持续证据或长程收益。

**S2/S12 启动诊断检查点（2026-10-04）** 已移至[执行账本](ledger/loopx-overall-roadmap-v0/2026-10-04-s2-s12-startup-diagnostic.zh-CN.md)。
**目标导向聚焦与渐进式治理检查点（2026-11-11）** 记录于[`ledger/loopx-overall-roadmap-v0/2026-11-11-goal-oriented-focus-and-progressive-governance.zh-CN.md`](ledger/loopx-overall-roadmap-v0/2026-11-11-goal-oriented-focus-and-progressive-governance.zh-CN.md)。

[PR #4376](https://github.com/loopx-project/loopx/pull/4376) 的对话式准备已在 R1/GQ01
下整合到既有 Chat draft 与已审阅 Goal 创建路径，见
[吸收映射](app-conversation-and-async-inbox-v0.zh-CN.md#对话式目标准备吸收团队工作台提案)。
没有采用其独立 workspace/executor；草稿创建入口改进不代表 GQ01 执行/回传或 R2 小队验收完成。

## 1. 总目标与产品路线

LoopX 的目标是让人在 Workbench 或飞书中提出、修订和验收复杂目标，由持久管家协调在本地或云端各自承担任务的长程 Agent。它们可以沿用已有宿主会话，也可以由 LoopX 托管。单 Agent 的长程可靠性是基础，多个 Agent 的协作、handoff、恢复和共享目标收敛是核心能力，百 Agent 规模是需要独立证明的系统资格。

产品成效以**在约束内交付的已验收成果、人的注意力成本和恢复能力**衡量。在线 Agent 数、生成内容量、工具调用数和 PR 数是过程信号。模型、runtime、存储 provider、IM 或 memory 服务可以替换；Goal/Todo/claim/lease/quota/effect 与验收规则必须保持明确、可追溯的唯一 owner。

优化目标是**长程效果和长程效率**：在可比预算下取得更好的独立验收成果，或以更低的
完整成本与人工介入交付同等验收成果。可靠性、恢复与协作为此服务。LoopX 通过以下
机制追求这一目标：

- **结构化状态：** 跨上下文压缩、重启与交接保留已接受目标、约束、证据来源、
  未决问题、依赖和决策。
- **闭环反馈：** 将实际执行、产物验证及允许的任务／用户反馈接回当前状态和下一步
  决策，保留负结果、不确定性，以及支持继续当前方向的证据。
- **基于证据的重规划过程监督：** 检查相关反馈是否送达负责 Agent、影响其决策并被
  后续执行实际采用，再验证结果。有依据的继续执行是合法选择；强制换方向可能丢弃
  有用工作。

这条链路的验证独立于保存 checkpoint、增加图边、确认已读或完成一次重规划。
在来源版本、起始状态、反馈、预算和观察窗口对齐的条件下，比较任务原生结果和完整
成本。按实际覆盖纳入模型／上下文处理、工具、控制开销、评测、恢复与人的注意力；
未知成本保持未知，恢复后重新处理的上下文仍计成本。复用既有
[计量模型](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#6-测量模型)
和[证据驱动重规划研究](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#82-evidence空转检测与-semantic-replan)。
这些机制和研究假设本身不构成已测得收益，不改变生产默认配置，也不授予额外执行权限。

| 用户与工作 | 最短价值路径 | 必须能验收的结果 |
| --- | --- | --- |
| 个人开发者/研究者 | 连接项目→一个现有或 managed Agent→连续工作→中断接续 | 安装与首次有效动作可复现；工作、产物、成本和下一步可读；不用理解全部 RFC |
| 项目负责人/管家操作者 | 目标与约束→小团队→依赖产物→方向补充→综合验收 | 能看清谁负责什么、为什么阻塞、需要什么判断；直接与 worker 对话仍可用 |
| 多项目/多主机操作者 | 有范围父子目标→本地/云端分工→共享权威与预算→整体回报 | peer 协作、隔离、公平性和恢复成立；不能因角色变成全局超级管理员 |
| 已有 agent 系统的采用者 | L1 被动诊断→L2 建议→经授权的 L3 seam→可选 L4 控制面 | 先证明无干扰和诊断价值，再证明控制效果；支持不替换原 runtime 的采用路径 |
| 能力/host/provider 开发者 | 最小 adapter→兼容与权限检查→资格证据→安装/卸载 | 扩展不复制内核真相，关闭不影响核心；版本与能力支持可发现 |

产品范围包括工程交付、研究探索、材料与知识工作、office/content 工作等可复用场景。先用一个工程交付案例和一个知识/研究案例证明可迁移性；领域能力归 capability/package，不能把某个场景的评分、阶段或私有语义写入通用内核。金融等受保护外部效果按独立领域合同模拟资格化，不能借“通用管家”直接取得执行权限。

两条采用路线共用工程资产但分别验收：**原生 LoopX 长程协调**优先完成 G1/G2；**observer-first 可靠性诊断**可并行证明价值，不等待百 Agent 或 shared service。收费部署、企业功能和托管服务仍是产品假设，不能把架构规划写成已有市场验证或运营承诺。

### 一个工作台，两种执行方式

[Workbench 工作台](../../../apps/workbench/README.md) 是 LoopX.app 默认打开的界面。用户在同一处跟进目标、查看执行过程、处理审批和核对交付证据。旧版 Dashboard 尚待迁移的能力见[工作台路线图](../../product/roadmaps/digital-worker-workbench-feishu-paths.zh-CN.md)。

| 用户选择 | 当前由谁驱动执行 | 后续扩展要验证什么 |
| --- | --- | --- |
| 挂接式 Attached · LoopX Quota（`attached_host`） | 显式绑定已有会话，原宿主保留会话和执行循环。插件或心跳通过 `loopx quota should-run` 检查本轮能否继续。 | 断连后如实显示不可用，核实原会话再重连，避免另启执行器。 |
| 受管式 Managed · LoopX Turn（`managed_runtime`） | LoopX 启动并监督已获授权的运行时，按[单轮协议](../../reference/protocols/loopx-turn-v0.md)完成准入、执行、验证和结算。 | 重启后仍尊重暂停决定。恢复原轮次，核对已有操作结果后再决定是否重试。 |

两条路径共用 Core 的目标、待办、额度、审批与证据记录。验收时应以同一个目标结果为准，并检查结果是否回到原对话。打开工作台不会切换[会话归属](agent-session-execution-modes-v0.zh-CN.md)。

### 内核重、入口零仪式感与渐进式治理披露

LoopX 内部保持严格、唯一 owner 的类型化内核（`AuthorityStore`、CAS、`claim/lease`、
`receipt`、`Turn` 围栏与 `Stride/Yardstick` 决策记录），同时要求外部用户上手与
日常无竞争单 Agent 轮次保持**零前置治理仪式感**：

- **极简入口：** 启动工作应像 `git init` 一样轻量——一句自然语言目标、日常无竞争任务上的
  静默单 owner claim/lease 处理、直接推进到可检查产物，不要求用户或执行模型先学完
  Goal/Todo/Turn 概念体系。
- **触发驱动的渐进式披露：** 受治理控制项（`Vision` 修订、`Quota` 门禁、多 lane 团队计划、
  `Yardstick/Stride` 附件、跨主机租约）**只在真实触发条件命中时才浮出水面**：中断或跨会话恢复、
  端云交接、多 Agent 并发争用、显式 owner 审批门、多轮证据空转，或代理指标与权威评测发生排序反转。
- **控制面税计入完整成本：** 控制 token、工具调用、额外 RPC 往返与人工打断都消耗任务总预算。
  在事实未发生实质变化时强加每 Turn 必填表单、额外 RPC 往返或冗长治理提示词，会降低净长程效率，
  应当拒绝。
- **Bitter-Lesson 减法纪律：** 随着前沿基座模型持续增强，拒绝脆弱的手写提示词微操、投机性兼容垫片，
  以及会被更强模型原生吸收或诱发上下文重力的回合中动态提示词改写（见[减法门禁](controller-executor-unified-contract-v0.zh-CN.md#subtraction-gate)）。
  工程与研究只投入单次前向推理之外的可验证确定性不变量，一旦单一类型化 owner 替代旧路径，
  立即退役被取代的封装与无引用适配器。

<a id="three-compounding-structural-moats"></a>

### 六大复利结构性护城河

随着前沿基座模型快速升级，LoopX 贯彻上述 Bitter-Lesson 减法纪律——避免投入会被更强基模原生吸收的
脆弱手写提示词微操（预设工具调用顺序、每 Turn 机械清单、冗长战术提醒；见
[研究计划 Bitter-Lesson 边界](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#22-bitter-lesson-边界原始产物重置与受治理控制面)），
把工程与研究重心集中在单次模型前向推理之外的**六项复利结构能力**：

1. **非标量 Yardstick 校准（`S3/S6/S11`、`T01–T04`）：**
   围绕 `Target/Yardstick/Stride` 联合决策（`grow / switch / verify`）开展多证据、决策局部邻域
   保真度校准，而非依赖未校准的标量代理指标；并将已验证轨迹成果沉淀为闭环过程召回与经校准的预算分配
   （`当前模型试验 -> 校准预期 -> 学习预算分配`；见[联合决策](target-yardstick-stride-decisions-v0.zh-CN.md)）。
2. **树外确定性 Merge、Visual 与 Boundary 门禁（`S5/S8/S11/S12`）：**
   在求解器写边界之外执行宿主与进程隔离的确定性验证——包含 `benchmark_integrity_audit_v0` 的
   verifier/挂载隔离、树外 BYOC 领域验证树（`#9570`）、`VerifiedClose` 权威 Oracle 回执（`#9262`）、
   公私边界扫描、精确 head 的 `loopx pr-review` 与 merge-readiness 契约，以及锚定 **Verify Tree**
   约束与 `VerifiedScopeIdentity` 回执的高信息密度首屏视觉与行为证据；Agent 无法在文本中改写、伪造或自证通过。
3. **唯一 owner `AuthorityStore` + CAS + 默认拒绝 ACL（`S2/S3/S9`、`R4/R5/R6`）：**
   将 Goal/Todo/effect 真相锚定在事务化事件、投影与回执提交中，跨 File/SQLite/NoKV/PostgreSQL
   provider 强制条件版本 `CAS`、独占 `claim/lease` 与代际围栏、显式 `ambiguous_commit` 处理、
   仅一次幂等结算，以及默认拒绝的受众、凭据与能力 ACL 隔离边界。
4. **管家异步 inbox 闭环（`S1/S3/S4/S5`、`R1–R3`）：**
   通过作用域受限的 `collaboration_brief_v0` 委派载荷、有界 `remaining_work` 投影与类型化
   `resume_when` 恢复谓词完成跨 Agent 协作与原路回报，使管家与 controller 会话在已验证唤醒触发器
   到达前保持休眠（**零空轮询循环**）。
5. **前缀 KV-Cache 保序与 VerifyTree 门控的上下文交付（`S2/S6/S7`、`T02`）：**
   标准化冻结静态系统前缀（Static System Prefix）+ `<4KB` 仅追加 `TurnDirective` 与分组 `--select`
   （`#9763`、`#9833`/`#9843`），同时**保留并瘦身**受回执门控的 `KeepRaw` / `FoldToReceipt` /
   `EpochReset (Stage-then-Swap)`（`#9213`、`#9262`、`#9503`；见[历史工作集策略](history-working-set-context-policy-v0.zh-CN.md#51-单一投影-owner)），
   要求折叠仅在叶节点 `VerifiedScopeIdentity` 回执与净 token 收益同时满足时触发，避免回合中破坏前缀缓存的改写，
   并分别计量 cached 与 uncached 输入 token 成本。
6. **持久状态与临时沙盒分离（`S2/S4/S10/S11`、`R5/R6`）：**
   将持久 `AuthorityStore`、capture 与静默 checkpoint 状态——可在已消耗预算 $t_0$ 处精确恢复，
   支持端云异构连续性与同状态反事实接续（$\tau_B(s; a, a_0, \pi)$），而非混淆起点的观察动作日志——与
   一次性 worker 沙盒及 worktree（`--worker turn-resume`、隔离容器、归一化补丁交付）严格分离，
   确保沙盒重置或故障不会破坏控制权威或暴露宿主凭据。

### 与 Harness 无关的内核与三层协同设计

LoopX 的权威与决策基座（`AuthorityStore`、`CAS`、`claim/lease`、`Turn` 围栏、
仅一次幂等 `receipt` 结算与 `Target/Yardstick/Stride` 记录）保持**与 Harness 无关**：
内核绝不把单一厂商 CLI 的提示词语法、私有循环驱动或会话文件布局写死在核心规则里。
同时，不同宿主向 LoopX 暴露的控制接缝差异很大，因此 LoopX 以**三层 Harness 协同设计**
加上统一能力描述符承接宿主差异，而不是强行套用同一种重型包装器：

| 协同层级 | 适用宿主表面 | 核心优化与边界机制 | 源码归属与收敛方向 |
|---|---|---|---|
| **Level 1 · `BoundaryCLI`** | 进程边界隔离的外部 CLI 宿主（`codex-cli`、`claude-code`、`opencode`、`pi`、`zcode`、`kiro-cli`、`kunluncode` 及 skill-facade CLI），LoopX 仅在 Turn 边界接入 | 保持无竞争日常轮次零仪式感（**`Quiet-Turn`**，零每 Turn 必填表单税），在阶段内保持原生 `KeepRaw` 前缀 KV-cache 稳定，并把前缀重定基与精简增量/快照重置推迟到显式静止的 **`EpochReset`** 边界 | [`loopx/host_loop_activation.py`](../../../loopx/host_loop_activation.py)、[`loopx/hosts/skill_facade.py`](../../../loopx/hosts/skill_facade.py)、`context_delivery.ts`（[历史工作集策略](history-working-set-context-policy-v0.zh-CN.md#51-单一投影-owner)） |
| **Level 2 · `OrchestratedApp`** | 协调并发 lane 与交接的多单元 App、IDE、IM 及 `Controller–Worker` 编排器 | 强化 **`Subagent Scope`** 隔离（`collaboration_brief_v0`、有界 `remaining_work` 投影、按 worker 隔离的 workspace/lease 围栏与异步唤醒谓词），使长程 worker 执行不阻塞 controller 与用户交互，也不跨切片泄漏父上下文重力 | [`controller-executor-unified-contract-v0.zh-CN.md`](controller-executor-unified-contract-v0.zh-CN.md#router-controller-worker)、[`capable-manager-semantic-handoff-v0.zh-CN.md`](capable-manager-semantic-handoff-v0.zh-CN.md) |
| **Level 3 · `InTree`** | 运行在 LoopX 进程内或直连进程传输的原生协同宿主（如 DeepSeek Harness 的 `loopx turn run-once --host dsh`） | 把受回执门控的 `FoldToReceipt` / `EpochReset` 队列压缩与回合启动时的确定性上下文/产物预取（**`FoldAndPrefetch`**）及类型化故障恢复（`loopx_turn_host_failure_v0`）融合在同一受控生命周期内 | [`loopx/hosts/dsh/turn_host_adapter.py`](../../../loopx/hosts/dsh/turn_host_adapter.py)、[`harness-selection-dsh-pi-v0.zh-CN.md`](harness-selection-dsh-pi-v0.zh-CN.md) |

为避免各宿主适配器在顶层包中重复复制控制面逻辑：

- **统一 `HostHarnessCapabilities` 描述符：** 每个宿主绑定通过单一类型化的
  `HostHarnessCapabilities` 契约声明事实能力（循环驱动归属、原生 goal/automation/cron/subagent-scope
  原语、支持 `EpochReset` 还是 `FoldAndPrefetch`、stdio/编码边界以及 stop/pause
  围栏保真度），绝不伪造宿主无法执行的自治承诺或预算强约束。
  V1 独立声明本地指针读取、会话身份绑定、已捕获文件增量与生命周期 Hook 增量。
  分支折叠、进程内区间折叠和轨迹大小观测须分别取得宿主证据。既有 v0 描述符仍可读取。
  对已知的可见宿主，`loopx host-mode-plan --host-identity` 返回已登记的描述符和操作者
  提供的就绪条件。
- **把 `loopx/*_goal_mode/` 收敛至 `loopx/hosts/`：** 按
  [统一契约的退役门禁](controller-executor-unified-contract-v0.zh-CN.md#3-具名退役清单与棘轮规则)与
  [`top_level_module_budget.json`](../../../tests/architecture/top_level_module_budget.json)，`9`
  个顶层 `loopx/*_goal_mode/` 包已全部收敛迁入 `loopx/hosts/` 并统一到共享
  `HostHarnessCapabilities` 投影（`hosts/agy`、`hosts/claude_goal_mode`、`hosts/dsh`、
  `hosts/kiro_cli`、`hosts/kunluncode_goal_mode`、`hosts/opencode`、`hosts/opencode2`、
  `hosts/pi`、`hosts/zcode_goal_mode`）。仅 AGY 和 DSH 继续为外部调用方保留原有转发包。
  Claude、KunlunCode 和 ZCode 的导入和脚本路径须分别改用 `loopx.hosts` 和 `loopx/hosts/`。
  已有 Claude 和 KunlunCode 注册请用各自的安装器刷新。`loopx-kunluncode` 命令名不变。
- **漏斗验证门禁：** `BoundaryCLI`、`OrchestratedApp` 与 `InTree` 的协同优化（`Quiet-Turn`、
  `EpochReset`、`Subagent Scope`、`FoldAndPrefetch`）在通过[四层漏斗验证协议](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#55-四层漏斗验证协议)前均为架构与设计目标，不直接等同已测收益或默认切换。

### 以 Verify Tree 为核心的演化与减法架构

为保证架构减法与模型升级过程中的行为不退化，LoopX 将已合入的 **Verify Tree** 设计
（[PR #9664](https://github.com/loopx-project/loopx/pull/9664)，见 [Verify Tree RFC](verify-tree-v0.zh-CN.md)）
确立为一级工程支柱：

- **四层 Verify Tree 结构：**
  1. **用户成果（User Outcomes）：** 明确用户真正要的结果与项目希望保护的取舍。
  2. **约束与不变量（Constraints / Invariants）：** 写清所属 owner、作用域、触发事件、预期状态或效果、必需检查、条件性适用与性能预算，令规则可被维护者直接审阅。
  3. **洞见与可复现反例（Insights & Reproducible Counterexamples）：** 保存观察、成立条件、反证、最小可复跑轨迹与正常对照；洞见须经所属合同评审才升级为必需规则。
  4. **版本化证据（Versioned Evidence）：** 关联精确源码基线、产物、verifier 身份、作用域与运行条件；规则变化时保留历史版本，并在依据变更时重新核验受影响消费者。
- **四种验证方法分工：**
  1. **Typecheck（排除非法状态）：** 在编译与解码边界拒绝畸形状态与不兼容报文（如 [PR #9849](https://github.com/loopx-project/loopx/pull/9849) 将 TS 控制面测试 `tsc` 覆盖率从 `27.4%` 提升至 `87.5%`，以及 `#9852` P0-3 全仓 `mypy` 存量基线棘轮）。
  2. **TLA+ & TLC（事件交错与有条件活性）：** 对不可逆提交、回执观测与下游发布开展有界模型检验，并在声明可用性、公平调度与前置条件下检查有条件推进。
  3. **Lean 4（稳定纯规则的全输入域证明）：** 对排序、分页、节拍、租约与身份等纯规则做机检证明——如 Steward 精确 head 评审排序/关联/分页（[#9546](https://github.com/loopx-project/loopx/pull/9546) 已合入；[#9548](https://github.com/loopx-project/loopx/pull/9548) 候选反例捕获混代同计数不同 ID 分页）、周期报告独立节拍准入（[#9525](https://github.com/loopx-project/loopx/pull/9525)）、委托租约跨墙钟回拨过期判定（[#9523](https://github.com/loopx-project/loopx/pull/9523)）、争用恢复保留原 Turn（[#9805](https://github.com/loopx-project/loopx/pull/9805)）以及重放后继作用域身份保留（[#9813](https://github.com/loopx-project/loopx/pull/9813)）——同时对提供时间与身份的适配层保留独立实现测试。
  4. **真入口回放与双模型“行为先于效率”微基准：** 将最小反例映射回真实 CLI/生产入口与 File/SQLite 后端做故障注入回放，并运行双模型（Codex GPT + DeepSeek Ark）M1–M3 微基准（[PR #9508](https://github.com/loopx-project/loopx/pull/9508)）：要求 Base 与 Head 两端均先通过必需行为不变量，才允许归因效率提升。
- **三层演化闭环：**
  1. **Loop 1 — 固定树下的任务内提升：** 固定 Verify Tree 与裁决 verifier，用低成本检查与反例选择下一步修复，仅在强检查能改变准入、验收或接续决策时调用强验证。
  2. **Loop 2 — 基于留出样本的 Verify Tree 演化：** 将反复出现的边缘反例或洞见（含旧规则可复现失败、预期判定与留出对照）沉淀为树规则；对同一批轨迹回放新旧规则以防漏检与误拒，再交由所属 owner 审阅，并将强独立检查置于求解器写边界之外。
  3. **Loop 3 — 面向固定树的架构重写与减法：** 冻结 Verify Tree、样本与测量口径，通过真实入口对照可回退替换／删减切片与基线——**先保住强制约束，再比较独立验收成功率、墙钟延迟、完整 Token/USD 成本与人工注意力**（含同等强检查的 Stop-Hook 反事实对照）。
- **五条验证面收敛至同一 `VerifiedScopeIdentity` 回执谱系：**
  围绕 Goal、Todo、父 epoch、子作用域、`candidate_sha`、`acceptance_digest` 与 `verifier_version` 统一验证血缘：
  1. *合入前与代码变更门禁：* `canary premerge`、变更质量回执（`CQR`）与精确 head 的 `loopx pr-review`。
  2. *运行时 `VerifiedClose` / `task_postcondition` 与上下文折叠门禁（[#9262](https://github.com/loopx-project/loopx/pull/9262)、[#9503](https://github.com/loopx-project/loopx/pull/9503)）：* 要求 `FoldToReceipt` / `EpochReset` 持有当前候选与验收基线匹配的叶节点验证器回执，闭合“通用完成回执绕过叶节点验证器直接触发折叠”的真实反例。
  3. *Goal / 团队 `acceptance_verification`：* 小团队协作周期中的独立验收与聚合 Goal 关闭。
  4. *树外 BYOC 领域验证树（[#9570](https://github.com/loopx-project/loopx/pull/9570)）：* 位于求解器写边界之外、进程与回环隔离的领域验证插件与快尺，附带试验回执及对 Oracle 的排序保真核查。
  5. *微基准（[#9508](https://github.com/loopx-project/loopx/pull/9508)）与 Stop-Hook 反事实基准：* 双模型 M1–M3 行为×效率套件与同条件 Stop-Hook 反事实对比。

**可重放的验收路径。** [微基准场景](../../../benchmark/microbench/README.md)分别检查三个状态转换。行为约束通过后，才比较交付字节、token 和耗时。

| 场景 | 必须保留的行为 | 证据边界 |
| --- | --- | --- |
| M1，按需读取 | 选择可运行 Todo，保留阻塞的 P0，并能按指针读回所需内容。 | 对照完整交付与按需交付，记录上下文占用。 |
| M2，语义折叠 | 保留每项失败事实、未结义务及对应 Todo ID。缺完成回执或节省为负时返回 `KeepRaw`。 | 同提交机制对照检验折叠规则。生产验收还需在实际结算入口读回结果。 |
| M3，领取与结算 | Gate 阻止交付与消耗，其他执行者无法抢占，重放结算最多扣减一次。 | 检查单一所有者和幂等性，跨宿主恢复另行验证。 |

用[现有场景](../../../benchmark/microbench/scenarios.py)生成反例和对照。M1 若漏掉阻塞的 P0 或无法按指针恢复原文，即使输入变短也判失败。一次按需读取节省输入但耗时上升的对照，只支持该次运行的结论。

按 [Verify Tree 的组合验收路径](verify-tree-v0.zh-CN.md)，M2 的实机负例只给普通完成回执，或替换其中一个叶子的候选版本，期望保留原文。正例固定 Goal、Todo、父 epoch、子作用域、候选提交、验收摘要与验证器版本，通过所有必需叶子，再从实际宿主读回折叠决策和原始回执。M3 的普通重放仅覆盖相同身份的重复结算。提交后丢响应须找回原回执，旧租约须被拒绝，接任者须重新取得授权。分别从后端读回这三种结果，再评定组合恢复。M3 的两个 Tier-1 子场景不作效率归因。

离线分叉回放（[#9923](https://github.com/loopx-project/loopx/pull/9923)）、分配边界和组合反例（[#9940](https://github.com/loopx-project/loopx/pull/9940)）提供局部证据。[#9947](https://github.com/loopx-project/loopx/pull/9947) 将折叠收敛到单一 TypeScript 实现。下一步是在实际宿主和后端组合回放领取、回写、结算。

**统一验收树主干、反漂移门禁、长程 RSI 基准耦合与可插拔 TypeScript `DomainVerifyTreePack`。** 如 [Verify Tree v0 §5/§9](verify-tree-v0.zh-CN.md#统一验收树主干与共享不变量-ref-dag) 与[统一 TypeScript 验收树检查点](ledger/verify-tree-v0/2026-12-06-unified-ts-tree-and-domain-pack-architecture.zh-CN.md)所界定，LoopX 将 4 大产品领域与人工定义的 Top-10 核心旅程（覆盖 Workbench Chat、Workbench Loop、飞书协作与 Global Steward 的 `J01`–`J10`）、通过 Ref-DAG 零重复引用的 8 条共享内核不变量（`SYS-1`–`SYS-8`）、管家 Token 效率子系统分支 `S1`–`S6`（[PR #10290](https://github.com/loopx-project/loopx/pull/10290)）、`B01` Tier-0/1 `M1`–`M3` 微基准（[PR #9508](https://github.com/loopx-project/loopx/pull/9508)、[PR #10292](https://github.com/loopx-project/loopx/pull/10292)，任一必需行为失败即令效率读数降级为 `diagnostic_only`）以及 `B02` Tier-2/3 `FrontierCS-2 / SForge / EdgeBench` 长程 RSI 基准（[Target/Yardstick/Stride](target-yardstick-stride-decisions-v0.zh-CN.md)：`<5%` 控制面税、`grow/switch/verify` 元决策、留出集 Oracle 排序保真校准与 $\tau_B(s; a, a_0, \pi)$ 配对因果增益 $\Delta J > 0$）收敛进可执行 TypeScript 主干与机械反漂移门禁（`loopx/control_plane/verify_tree/`、`examples/control_plane/verify-tree-drift-smoke.py`，`qualified_on_main`；独立 `@loopx/verify-tree` 拆包与 UI／自动文档投影保持为 `planned_gap`），通过领域无关的 `DomainVerifyTreePack` 契约在零污染 `loopx-core` 的前提下统一承载 Pack 0（`loopx-self-host`）与 `LOOPX_BYOC_ZERO_EGRESS=1`（[PR #9570](https://github.com/loopx-project/loopx/pull/9570)）隔离的垂直行业 RSI 客户领域包。

**Goal 作用域 `AcceptanceTree` 三合一融合、不对称自主演化与两阶段从零会话验收纪律（`planned_gap`）。** 在仓库级静态 `Pack 0` 治理之上，[Verify Tree v0 §5](verify-tree-v0.zh-CN.md#goal-作用域-acceptancetree-三合一融合不对称自主演化与三层渐进开启边界)进一步界定了静态 `GoalAcceptance`、独立“研究模式”指标视图（`GoalResearch`）与 Goal 级动态 `VerifyTree` 的三合一收敛形态 **`AcceptanceTree`（`GateNode` + `MetricNode`）**：
- **三层渐进开启边界（首日零仪式感）：**（1）*`Default-On`（默认开启）*——所有 `/loopx <目标>` 首轮自动提炼轻量 `GateNode` + 可选 `MetricNode`、执行单向保优棘轮（`L1`）与单向追加反例加严、提供 Workbench 首屏自适应渲染（含 `MetricNode` 自动绘制攀升棘轮曲线，仅含 `GateNode` 自动显示极简门禁绿灯，废除手动“研究模式”开关）及语义里程碑汇报，彻底隐藏租约／结算内部术语；（2）*`Auto-Escalated`（按物理信号自动升级）*——多轮定量优化在 `Turn-0` 自动生成由验证器持有的树外不可变 `Tier-2` 留出快照（`out_of_tree_seal`：在求解器写权限外建立独立 `0444` inode 快照，`os.link` 仅限已独立受写保护的材料，无法证实写隔离时确定性受阻或降级为 `diagnostic_only` 且严禁推进保优棘轮）、基线抖动方差 `>1%`（或微增益落入经验噪声底内）时自动切换／复跑 `ABBA` 同父抗噪配对测量、跨过噪声底后发生自校准步幅衰减或边际 Token-ROI 塌缩（`evaluateTrajectoryPlateau`，具备对数域步幅校准与可选 `theoretical_bound` 剩余缺口削减豁免）时自动唤醒 `L4` 反事实分叉（健康斜率期静默）；（3）*`Explicit Opt-In / Owner-Gated`（显式挂载或人审拍板）*——任何删门禁、降阈值或改写主指标公式均强制触发人类 `Owner Gate`（不对称演化铁律防模型改试卷自判及格），重隔离或远程 GPU `WorkspaceProvider`（保持本地无特权 Git Worktree 为一等 `L0/L1` 默认路径）及形式化证明叶节点（`Lean 4 / TLA+ / Quint`）按需挂载。
- **时间与查询频次维度的留出集暴露度计量与三级验证漏斗（`planned_gap`，演进自 [PR #10775](https://github.com/loopx-project/loopx/pull/10775)）：** 在 [PR #10775](https://github.com/loopx-project/loopx/pull/10775) 已落地的空间树外物理密封（`sealed_holdout_ref` + `SHA-256` 指纹防篡改）之上，补齐防多重比较“赢家诅咒（Winner's Curse）”的时间与频次暴露度计量：（1）在 `sealed_holdout_ref` 元数据中维护只增不减的 `exposure_count`（被用于候选筛选的累计次数）；（2）产品化**「秒级零调用受控重放 → 分钟级局部配对探针 → 小时级冰封留出集」三级漏斗**——日常分支迭代只跑前两级，仅越过显著性门槛的候选获准消耗一次 `Tier-2` 冰封留出预算，一旦 `exposure_count` 越界则由 Workbench 直接亮起**「留出集高暴露预警」**。
- **半开放任务的「渐进式长出形式验证器（Progressive Verification Ladder）」与五大核心主权状态机变异捕获率（Mutation Score）验真（`planned_gap`，与 [PR #10865](https://github.com/loopx-project/loopx/pull/10865) 互补）：** 面向无封闭真值表的半开放工程与研究任务，不强求 `Turn-0` 预先手写闭合域重型状态机，而是以零开关轻量可执行 `GateNode` + 树外密封起步，在实战踩坑（如输入越界 OOM、多路规约分母漂移）或 `L4` 高原停滞时将新发现的不变量单调右向收紧（`Append-Only Tightening`）沉淀入树，渐进长出专属“小而可验证的铁尺”；同时在单门禁非空洞自检（[PR #10865](https://github.com/loopx-project/loopx/pull/10865)）之上，对 LoopX 五大核心主权状态机（`Todo/Lease`、`Turn` 准入结算、`Steward` 观测投递、`Context Folding`、外部通道幂等与公私边界）引入自动化单点逻辑变异注入与**变异捕获率（Mutation Score）**硬标尺验真（非等价单点变异须被确定性捕获，存活变异须证明数学等价或补齐反例门禁）。
- **两阶段落地次序与前沿强模型评测铁律：** **Stage 1** 先完成 `AcceptanceTree` 三合一底座、无副作用未结算 Turn 零仪式感自动恢复、无消费准入指数退避以及领域无关的 `paired_abba`／`out_of_tree_seal` 通用叶节点原语；达标后 **Stage 2** 才在**全新的零状态会话（禁止预先在维护分支手搓任务特化 VerifyTree 脚本）**中启动外部硬核战役（如 `<15ms` 可组合 `CLI` 轨迹／代码检索内核与具备确定性 Reference Oracle 的 AI 推理算子／调度回放优化），统一采用前沿强推理模型执行跨族系统推演与多跳 `CLI` 组合评测，并将实战暴露的摩擦实时反向沉淀回 LoopX 通用原语。

### 架构收敛与稳定性重构专项（#9852 细化路线）

[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) 在 `main@0950cea5`
（全仓约 `3.05M LOC`）上的源码审计表明，LoopX 已有实证支撑的四项内核壁垒（独占租约与代际围栏、
仅一次幂等结算回执、默认拒绝权威隔离、树外验证门禁）正被双产品栈分裂、跨语言短连接 IPC 与存储税、
瘫痪的 Python CI、破坏前缀缓存的上下文交付以及失控成本缺口所掩埋。总纲因此将 `#9852` 收敛与稳定性重构
（含细化后的 VerifyTree 支撑双层 CI `P0-3` 与 KV-Cache 优先／VerifyTree 门控上下文交付 `P1-1`）
确立为核心执行主线（Hotfix → P0 底座 → P1 效果与防失控 → P2 物理拆包与 OS 沙盒）：

| 优先级 | 支柱与范围 | 核心收敛与减法方向 | 锚定 PR / 契约 |
| --- | --- | --- | --- |
| **Hotfix** | 紧急安全与类型盲区止血 | 修复 `#9424` 公开边界原始凭据漏检（`PRESENTATION_PUBLIC_BOUNDARY_PATTERNS` 与 `contract.py` bearer 检查），将 TS `tsc` 测试覆盖率从 `27.4%` 提至 `87.5%` 并对遗留 53 文件加棘轮，推进大小写/Unicode 租约重叠修复（`#7243`/`#9205`） | [#9848](https://github.com/loopx-project/loopx/pull/9848)、[#9849](https://github.com/loopx-project/loopx/pull/9849) |
| **P0-1** | 单一产品栈收口 | 确立 `apps/workbench` 常驻 TS Daemon（`node:sqlite` + WS + React）为唯一本地交互与控制面宿主；将 `deprecated/dashboard` 不可替代的 Goal/Todo/Gate 治理视图并入统一前端；合并 4 个 Python `ThreadingHTTPServer` 并退役 Python `chat*/native_chat` HTTP 层；将 Tauri Desktop 瘦身为薄壳／单 Sidecar | [#9852](https://github.com/loopx-project/loopx/issues/9852)、[session-and-quota-fabric-v0](session-and-quota-fabric-v0.zh-CN.md) |
| **P0-2** | 传输与存储底座重建 | **立即停止**机械化的 `s1-wave142+` 单函数 `effect_runtime_request_scope()` 微包装（顶层 CLI 分发器已在 `#9850` 覆盖 Request Scope）；通过 Keep-Alive TCP 持久连接池（非 Scope 路径实测提速 `14.1×`）、wheel 构建期不可变指纹（消灭冷启全树 `scandir`）、常驻 `DatabaseSync` WAL SQLite 连接池（消除 `openSelectedLocal` 双开并拆除 30 秒外层 `O_EXCL` 锁）、规范化表 + 事务 Outbox（`ACTIVE_GOAL_STATE.md` 改为异步非阻塞投影）以及整条热路径 TS 化并同 PR 硬删 `47` 对 `.py/.ts` 双胞胎完成收敛 | [#9850](https://github.com/loopx-project/loopx/pull/9850)、[R5](#r5ts-收敛与本地持久化) |
| **P0-3** | VerifyTree 支撑的双层 CI 与仓库卫生 | 用进程内共享 CLI 夹具与 worker 级常驻 Daemon 将 `~509m` Python CI（6×60m 全超时）压至 `<40m` Nightly 全量验收；补齐 `<5–8m` 轻量 PR 级 CI（`kernel-static-checks` + 全量 TS `tsc` + VerifyTree L0 不变量 + 受影响快速 Python 测试，闭合 `99.6%` / `1,665/1,671` 测试盲区），同时**保持**本地优先零等待 CI 规则（[CI 按职责分层](../../development/ci-impact-selection.md) 中的 `wait_for_ci=false`）；推行全仓 `mypy` 存量报错基线棘轮；将带日期实验日记剥离双语强制门禁，并将 Git Tag 限制为仅 Release/Nightly 生成 | [#9849](https://github.com/loopx-project/loopx/pull/9849)、[CI 按职责分层](../../development/ci-impact-selection.md) |
| **P1-1** | KV-Cache 优先 Turn 与 VerifyTree 门控上下文交付 | 消除实测造成 `+11.2%–+40.5%` 耗时退化与首 2 小时 `+304.7%` 未命中输入 token 的缓存杀手：移除每轮 6–10KB 动态拼接提示词、随机 `loopx_<32hex>` profile、动态 `--output-schema`/env 抖动、`session_scope="todo"` 清缓存重置与 15 遍可变 `should-run`；标准化冻结静态系统前缀 + `<4KB` 仅追加 `TurnDirective` + 分组 `--select`；**保留并瘦身**受 VerifyTree 回执门控的 `KeepRaw -> FoldToReceipt -> EpochReset (Stage-then-Swap)` 而非一刀切删除，并由 `#9508` M1–M3 双模型微基准实证裁决 | [#9213](https://github.com/loopx-project/loopx/pull/9213)、[#9262](https://github.com/loopx-project/loopx/pull/9262)、[#9503](https://github.com/loopx-project/loopx/pull/9503)、[#9508](https://github.com/loopx-project/loopx/pull/9508)、[#9763](https://github.com/loopx-project/loopx/pull/9763)、[#9777](https://github.com/loopx-project/loopx/pull/9777)、[#9833](https://github.com/loopx-project/loopx/pull/9833)、[#9843](https://github.com/loopx-project/loopx/pull/9843) |
| **P1-2** | 失控成本与循环熔断治理 | 将整数 Slot 配额（`ORIGINAL_TURN_SPEND_SLOTS = 1`）升级为真实 Token/USD/墙钟硬账本（覆盖失败、重试与唤醒）；在 Daemon 侧增加 Pre-Model 唤醒闸门；落地跨 Bot `@mention` 冷却与传递委派 DAG 环检测及 `max_hop_depth` 熔断器，加上 Lead 终态失败级联止损 | [#9852](https://github.com/loopx-project/loopx/issues/9852) |
| **P1-3** | Host 驱动收口与 Managed 状态权威合一 | 将 ~60K+ LOC 私有宿主抓取与 6 套重复 `should-run` 轮询循环收口至 **ACP v1 / OAR / `codex app-server`** + Workbench `AgentAdapter` 薄传输层 + Core 唯一续跑调度器（`loopx/managed_runtime/`）+ 统一 `HostHarnessCapabilities` 描述符 + Core 单一阻塞状态权威（见下文 Phase 1–5） | [#7568](https://github.com/loopx-project/loopx/pull/7568)、[#9389](https://github.com/loopx-project/loopx/pull/9389)、[#9654](https://github.com/loopx-project/loopx/pull/9654)、[#12409](https://github.com/loopx-project/loopx/pull/12409)–[#12413](https://github.com/loopx-project/loopx/pull/12413) |
| **P2-1** | 物理 Open-Core 拆包与极简 CLI | 从提案列出的飞书、媒体、金融和 ML 领域逐项拆出可选 provider，验证 Core wheel 已排除对应实现。保留完整解析器回退，直至受支持命令通过 V3 兼容验收。#9852 提议采用 `importlib.metadata.entry_points` 和构建时 CLI 清单，目标是核心 `<150K LOC`、约 15 个核心动词、冷启与报错 `<50ms`。 | [monorepo-distribution-split-v0](monorepo-distribution-split-v0.zh-CN.md) |
| **P2-2** | 生产级 OS 沙盒与凭据代理 | 将 Linux `unshare`/`pivot_root`/`--net`/seccomp/Landlock、macOS Seatbelt 与 Windows AppContainer/JobObject 泛化为普通 Turn 沙盒；子进程白名单清空 `os.environ`，由宿主机凭据代理 Broker 注入并配合 `HostOutputLines` 流式脱敏 | [#9852](https://github.com/loopx-project/loopx/issues/9852) |

#### Managed LoopX 解耦与状态权威合一（Phase 1–5）

面向长程自治自愈并彻底消除“影子调度器双脑死锁”与重度管家／工作台督办膨胀（与 [#10963](https://github.com/loopx-project/loopx/pull/10963)、[#10982](https://github.com/loopx-project/loopx/pull/10982) 及 [#11625](https://github.com/loopx-project/loopx/pull/11625) 的单一权威薄工作台收敛方向对齐）：

- **Phase 1–4（已合入 `main`）：** 通过 `managed_session_admission.ts` 与静态 import 守卫切断 `managed_* -> steward_*` 反向耦合（[#12409](https://github.com/loopx-project/loopx/pull/12409)）；抽离强类型 `ManagedAttemptLedger` 槽位与重试状态机（[#12411](https://github.com/loopx-project/loopx/pull/12411)）；独立 `managed_session_scheduler` 并确立 `loopx/managed_runtime/` 包归位（[#12412](https://github.com/loopx-project/loopx/pull/12412)、[#12413](https://github.com/loopx-project/loopx/pull/12413)）；加固中途中断重启、pre-host、零扣额回放、首轮选单重试与 live-steer 原文保真（[#12430](https://github.com/loopx-project/loopx/pull/12430)、[#12432](https://github.com/loopx-project/loopx/pull/12432)、[#12436](https://github.com/loopx-project/loopx/pull/12436)），并清理 Phase 1/4 遗留兼容薄壳。
- **Phase 5A — 状态权威合一（本轮交付切片）：** 将 Managed LoopX 阻塞语义与规范 `loopx quota` 统一：
  1. **全局 `user_gate` vs. 局部 `user_action_required` 拆分绕路：** 仅 Goal 级规范 `user_gate`（`blocking_user_open_count > 0`）挂起整个 Goal。当所有开放可执行 Agent Todo 在 `native_chat` 中均被局部 `user_action_required` 停止项锁住、同时存在开放的非阻塞 `user_action` 用户待办且 Core 确认 `should_run=true`、无全局 `user_gate` 时，Core 按每个 `held_advancement_digest` 仅下发**一次有界 `held_frontier_bypass` 自主重规划**，由 Agent 将受阻子切片显式拆出/挂起至规范 Todo 状态并绕路推进正交工作，或写回循证耗尽后以 0-Token 静默休眠；零用户待办下的直接 `user_action_required` 提问、普通 `wait` 与不确定 hook 副作用停止项保持静默直至人工输入或显式重试。
  2. **Owner-Wake 与新事件覆盖对齐：** 人工显式「重试」（`owner_wake`）以及更新的用户输入或已提交重规划轮次可覆盖过期的非配额 `wait` 与 `user_action_required` 停止项，不再抛出 `409: no eligible work`，同时严格保留活跃订阅 `quota_exhausted` 冷却、失败/修复门禁及不确定副作用护栏。
- **Phase 5B — 下一步减法与薄工作台对齐（规划中）：** 在结算期直接把局部阻塞写回规范 Todo 的 `resume_when` / `blocked_by`，逐步退役 `writeback: false` 的 `user_action_required` 影子停止态；将 `managed_goal_continuation` / `managed_retry` 残留的聊天记录考古逻辑收口至 `loopx/managed_runtime/` 与 `ManagedAttemptLedger` 并持续净删代码；保持 `apps/workbench` 作为 Core/Daemon 之上的薄观测、插话与审批宿主（不回流重度管家唤醒中继或影子任务权威）；并在仓外 `VerifyTree` 套件中固化各类防卡死不变量及其负向安全边界。

##### Managed、Turn 与 Quota 的决策归属和异常恢复

**目标是让同一份事实只产生一个决定。** Core 是各项规则的归属层。Attached 由外部宿主推进，Managed 由 LoopX 推进。两者用相同的工作资格和结算规则，后者额外负责执行器交接。下面是 Phase 5B 的实施约定，尚未全部落地。沿用[控制器与执行器契约](controller-executor-unified-contract-v0.zh-CN.md)和[回合协议](../../reference/protocols/loopx-turn-v0.md)。

| 要回答的问题 | 唯一决策来源 | 调用方责任 |
| --- | --- | --- |
| 当前允许做什么，谁能做 | Core 的 Goal、Todo、审批及租约记录提供事实，Quota 的 `should-run` 汇总成当前授权 | 两种入口消费同一决定。新任务启动前重新检查暂停、归属、预算和能力。唤醒事件只能请求重查 |
| 上一轮做到了哪一步 | Core Turn 的原始日志和 `turn_journal_effect_readback.ts` 判定已发生的副作用及下一合法阶段 | `managed_progress.ts` 核对原会话和执行者绑定。Python 加锁、读原件并执行获准的那一步 |
| 是否已写回或扣次 | Quota 的 `settlement_readback.ts` 核对原结算身份，`spend_commit.ts` 执行幂等扣次 | 通过原 Goal、Agent、Todo 或复盘义务、回合实例和效果标识核对。Chat 完成、超时或缺回复都不能证明已扣或未扣 |
| 可以重试或接下一项吗 | Core 的 `managed_attempt_ledger.ts` 解释尝试序号，`loop_controller.ts` 依据已核验历史和当前 Quota 决定续跑窗口 | Managed 定位记录、绑定会话、唤醒和送达。Workbench、管家及 CLI 展示原因、下次检查时间或所需动作，不能从文案推断状态 |

**先核对旧回合，再考虑新工作。** 每次恢复都在原锁下重读日志和结算凭据，按当前阶段执行。记录互相矛盾时保留原身份，指出缺少的证据。禁止从头重放有未知副作用的操作。

| 可核验事实 | 下一步 | 反例与验收 |
| --- | --- | --- |
| 宿主尚未收到任务，或已证实没有任务副作用 | 按原请求核对当前资格和退避，允许一次符合条件的启动 | 并发唤醒、重复送达和切换执行器后仅一人执行。旧执行者和错误会话被拒绝 |
| 宿主已执行，写回或扣次的回执丢失 | 用原标识查账，只续缺失的合法阶段。未决外部操作先查提供方 | 不再次调用模型。已确认无扣次的等待保持零扣次，不能因查不到回执而推断零副作用 |
| 写回和扣次已确认，日志停在 `scheduler_apply` | 只补调度确认。涵盖写回时遇锁后已推进，以及确认时才遇锁两条路径 | 原观察与最新日志必须能串联。错身份、缺扣次或阶段倒退都拒绝。重复恢复后仍为一次执行、一次扣次、一次确认 |
| 已结清但界面缺结果，或任务在等输入 | 前者重建显示和原路回传。后者按 Todo 范围等待，新证据到达时重查，独立工作可继续 | 人工重试不能解除未知副作用或配额冷却。明确暂停、全局用户门禁和预算仍然生效 |

**按以下顺序交付。** 先统一已扣次回合的调度确认，再合并重试与退避，最后收回等待、历史与展示判断。每步同时删除被替代的分支。在隔离的文件和 SQLite 后端测试重启、重复送达和故障注入，比较 Attached 与 Managed 在同一输入下的授权、原始回执、调用和扣次数。对比恢复成功率、人工补救次数和从可执行到首次动作的中位数及 P95，分别报告样本量和未完成项。若多执行、多扣或丢失停止记录，回退该步代码，保留日志和已结算结果。

以下是相对 `f649b02f2c8e` 的规划目标。用 `git show <提交>:<路径> | wc -l` 统计 `loopx/capabilities/native_chat/` 下的物理行。每个列出的判断算一项，只有所有调用方改用同一 Core 实现且旧判断删除才计入。搬文件、改名和删除测试不算。

| Python 模块 | 基线 | 首期净删 | 最终上限 | 移出 Python 的独立判断 |
| --- | ---: | ---: | ---: | --- |
| `managed_retry.py` | 1740 | 520 | 560 | 4 项，启动前拒绝、重试序号、冷却到期、旧停止是否解除 |
| `managed_goal_continuation.py` | 1258 | 340 | 450 | 3 项，候选排除、复盘时机、续跑窗口 |
| `managed_progress.py` | 649 | 170 | 250 | 2 项，回执是否已结清、允许恢复的阶段 |
| `managed_route.py` | 250 | 80 | 80 | 1 项，复盘是否允许沿用历史任务版本 |
| `managed_history.py` | 263 | 40 | 150 | 0 项，只精简索引读取，保留旧会话定位 |
| `steward_monitor_turns.py` | 606 | 0 | 460 | 1 项，新信号能否重新启动已耗尽尝试的跟进任务 |
| `control_plane/turn_driver/loop_controller.py`（相对 `loopx/`） | 654 | 0 | 380 | 1 项，已验证进展能否跨过复盘进入下一次有上限的 Turn |
| 合计 | 5420 | 1150 | 2330 | 12 项 |

**累计目标。** 首期前五个模块净删 1150 行，其他生产代码合计最多净增 250 行，生产代码至少净减 900 行。最终七个模块净删 3090 行（57%），本系列其他生产路径含桥接层合计最多净增 590 行，**生产代码至少净减 2500 行**。其中下列五个 TypeScript 文件合计由基线 2897 行控制在 3100 行以内。

**核对两种语言的实现。** 核对 `loopx/control_plane/` 下的 `collaboration/{managed_progress,managed_session_admission,managed_attempt_ledger}.ts` 和 `turn_driver/{turn_journal_effect_readback,loop_controller}.ts`。沿所有调用方追查调度确认中断、执行前拒绝、重试编号、未绑定选择被拒、冷却和续跑。这些检查包含在 12 项内。每个问题只留一条规则，TypeScript 内部也要消除重复分类。适配层保留读写、锁和取证。每个 PR 列出删除的分支、剩余调用方、共用规则，分列生产和测试代码差值。旧格式读者须通过历史会话回放才能退役。预算冲突时公开修订估算，保留安全校验。

### 总纲与现有文档的关系

- 本页是跨产品、工程、研究和采用的路线总纲；第 2 节定义 S1–S13 工作流，第 3 节定义 G0–G5 组合里程碑，第 4 节映射全部 RFC，第 5–6 节细化多 Agent 核心路径，第 8 节保存可复核审计。
- [技术方向页](../../project/technical-directions.md) 维护公开贡献入口与 tracker，[RFC 索引](README.md) 维护领域路由；它们投影本页的跨域次序，领域 RFC 保持自己的 T/M/D/A 编号和权限门槛。
- [产品愿景](../../product/vision.md)、[能力目录](../../../loopx/capabilities/README.md)、[稳定协议](../../reference/protocols/README.md) 和已发布版本定义各自范围。总纲不创造第二套任务账本、状态 schema 或 release 支持声明。

### App 优先的持续工作对话

本机 App 是优先交付和验收入口，Lark 复用相同语义，独立验证传输。
managed 与 attached 的工作对话都应能持续在 LoopX 中进行：沿用实际负责人、
上下文和唯一执行驱动，显示真实活动，接收纠偏，结果回到原会话。
嵌入聊天记录、发送消息或 Inbox ACK 都不等于完成了这种接入。

[App 对话与通用异步 inbox 设计](app-conversation-and-async-inbox-v0.md)
细化既有 R1–R3：先修普通输入与持久受理，再验证连接／继续、可信状态、
停止／恢复和可读结果。最近的可感知交付是一句 App 请求，经合格的已有负责人，
带着实际采用的纠偏与恢复能力，把可审阅草稿返回原对话；用户不用找人、催办或搬结果。
延期回复送达仍是延期。随后完成 G1 两轮真实协作，按
[具体试点与退出条件](app-conversation-and-async-inbox-v0.zh-CN.md) 验收。
它们优先于各渠道外观一致或
扩大规模。Lark 中可复用的 inbox 生命周期逐步收敛到现有 TS coordination owner，
认证、寻址、反应和消息限制保留在扩展。产品 TS 重构按完整用户路径推进，
不能变成逐字段 RPC 增长或全量重写前置条件。

在 [Issue #9852](https://github.com/loopx-project/loopx/issues/9852)（`P0-1`，见
[L0 会话与额度底座 RFC](session-and-quota-fabric-v0.zh-CN.md)）单栈收敛方向下，本地交互立即切主至
`apps/workbench`：`LoopX.app` 现默认打开 `apps/workbench`（保留显式 `LOOPX_DESKTOP_SURFACE=legacy`
应急回退开关），且 `scripts/install-local.sh` 在 macOS 上自动构建/复用并安装 `LoopX.app`；采取“先切再融能力”策略，
跨 `F1`–`F6` 逐步分析吸收旧 `deprecated/dashboard` 剩余治理与研究视图，随后完成 `C2` 多余 HTTP 服务退役，同时保持 `loopx-core` 的单写者权威。
[数字员工工作台、前端底座融合与飞书协作全景路线图](../../product/roadmaps/digital-worker-workbench-feishu-paths.zh-CN.md)
串联六种核心“人 × Agent”交互场景（双轨闲聊+受管 Turn、`Stop`/`Steer`/`Queue` 运行中干预、多角色入群三级通道绑定、忙时并发 `0-Token Fork -> Merge`、Controller 异步 HTML 战报与渐进式托管升级）与五条端到端验证路径：[原生飞书桥接快速接入](../../integrations/feishu-native-bridge.md)
（[#9899](https://github.com/loopx-project/loopx/pull/9899)）、单仓多 `loop` 目标（[#10072](https://github.com/loopx-project/loopx/pull/10072)）与普通群默认主群平铺三点静默发声及双 `@` 防重、
同一 `(Goal, Agent)` 原会话上的日常对话与受管 `native_turn`／`continuous_monitor`／`/stop` 闭环、
独立 Origin 异步 HTML 战报审阅与只读 `Explore` 多臂实验对比，
以及既有本机会话与 Attached Goal 的零拷贝迁入，并严格区分已合入基线与在审候选 PR。

## 2. 全领域工作流：目标、缺口与执行切片

优先级定义：P0 是当前用户旅程的正确性/连续性阻塞；P1 是可重复交付与协作基础；P2 是有证据后扩展规模、场景或采用；P3 保持设计、等待需求触发。优先级表示工作选择，不覆盖安全门槛或既有运行 quota。负责方指模块/能力 owner，不预先指定某个模型或个人。

| 工作流 | 目标及当前基础 | 下一完整切片、前置与退出证据 |
| --- | --- | --- |
| **S1 产品与持久管家 · P0** | 从需求、调查、分解到验收回报；现有 manager runtime、team intake 和 settings 是基础，端到端持续工作未完整证明 | 以 R1/R2 为第一批：承诺保留、已绑定 worker 实际推进、用户补充方向后继续；CLI/packaged frontend/Lark 分别标记资格。以两轮依赖产物及独立验收关闭最小旅程 |
| **S2 typed 内核与 durable authority · P0/P1** | Effect/Todo/quota/recovery owner 及 canonical File/SQLite/PostgreSQL 路径已存在；2.0 普通 writer 与未迁移读取截止已集成，完整恢复、适用安装升级及 D2/D3 证据仍未全闭合 | 按 `#9852` P0-2 停止机械化的 `s1-wave142+` 单函数 `effect_runtime_request_scope()` 微包装，收敛至 Keep-Alive IPC（`#9850`）、wheel 构建期指纹、常驻 `DatabaseSync` WAL 连接池（拆除 30 秒 `O_EXCL` 锁）、规范化表 + 事务 Outbox（异步 `ACTIVE_GOAL_STATE.md`）与整条热路径 TS 化（同 PR 硬删 `47` 对 `.py/.ts` 双胞胎）。每次迁移一个真实事务/恢复生命周期，按 Verify Tree Loop 3 先语义反例再切换/删除旧 owner；真实 backend、并发/fence、ambiguous commit、保留/导出恢复、bridge 成本及 D1–D3 资格 |
| **S3 目标规划与 multi-Agent 协作 · P0/P1** | Vision/replan、peer frontier、claim/lease、directory、manager_context 和显式接续有基础；通用 handoff/共享修订未闭环 | R2 必须证明 peer 依赖；R3 完成并行汇合、流水线、求助/复核、接续、自动回报；R4 做一个保持 intent 的 amendment class。按 `#9852` P1-2 落地跨 Bot `@mention` 冷却与传递委派 DAG 环及 `max_hop_depth` 熔断。检查依赖环、输入失效、拒绝/延期、lease 转移、同基线竞争及 aggregate acceptance |
| **S4 runtime/host/daemon · P0/P1** | attached/managed、Turn、broker、runtime connector 和 Desktop 修复存在；“registered”不等于可执行 | 按 `#9852` P0-1 / P1-3 收敛至 `apps/workbench` 常驻 TS Daemon 唯一宿主与瘦身 Tauri Desktop，并将宿主驱动统一至 ACP v1 / OAR / `codex app-server`（`#7568` + Workbench `AgentAdapter`）+ Core 唯一续跑调度器 + `HostHarnessCapabilities`（`#9389`/`#9654`）。选择一个真实合格组合完成多 Turn supervision；restart/cancel/drain/stop 不丢工作且旧 executor 被 fence；按 adapter 能力显示不支持项 |
| **S5 前端、Lark 与人机交互 · P0/P1** | 本地对话、settings、proposal 和部分 Goal Channel vertical 已有；Goal 概览、任务、W1 工作地图、用量、验收回读与生命周期停止作为分散区域已交付，但没有统一页面 owner；`apps/workbench` 与遗留 `deprecated/dashboard` + Python `chat*/native_chat` 当前仍双栈并存 | 按 `#9852` P0-1 将 `deprecated/dashboard` 不可替代的 Goal/Todo/Gate 治理视图并入统一 `apps/workbench` 前端并退役 4 个 Python `ThreadingHTTPServer` 与 Python Chat HTTP 层，保留 `session-and-quota-fabric-v0` L0 不变量。用一个团队旅程贯穿设置、工作图、handoff、阻塞、成本、修订、产物和回报。**页面：**[Goal 工作区](goal-workspace-surface-v0.zh-CN.md)在共享 typed projection 之上按 Goal 组合这条旅程：带限定范围停止的常驻页头、每个数字只有一种含义的指标（标明窗口与覆盖度，未知不是零）、按负责人分组的工作、成果与全部工作侧栏；先做 M1–M2，将具体首屏放入 PR description；获准方向内的细化不重复确认。**场景：**验证重连/重复点击/stale/原路反馈。**实时 IM** 复用 Chat/Turn：先让同一 listener 下的独立会话互不阻塞，再按[共享运行契约](capable-manager-semantic-handoff-v0.zh-CN.md#10-运行契约)验收普通私聊开通、显式角色选择、忙碌会话准入、临时进度、媒体和精确权限回调。**团队：**[团队实时工作区](live-team-workspace-v0.zh-CN.md)让交换、修订与原协调员继续推进可见；其[工作尺度地图分线](live-team-workspace-v0.zh-CN.md#11-交付顺序与激进推进-r2-的关系)先画出每个 Goal 的类型化 Todo 关系（W1，即 Goal 工作区的地图镜头），再在同一节点叠加实时状态与产出。再做 intelligent review、无障碍键盘流程与只作启动器的命令面板、中英术语、错误可恢复和离线降级；只在真实决策处打断人 |
| **S6 材料、证据、记忆与学习 · P1** | authority registry、material lifecycle/frontier、decision context、reward memory、turn recall 已有；方向基线和部分归因仍是提案 | 先打通“材料 revision→同 Agent 阅读→决策引用→产物/结果”；失效、撤销、来源消失与遗忘策略可回读。handoff 保存影响决策的摘要与授权 artifact；OpenViking/Obelisk 按可选 provider 资格化。utility 的因果收益另以对照证明，不把相关性当提升 |
| **S7 预算、调度与 fleet 规模 · P0 观测/P1–P2 扩展** | quota/scheduler 与部分 usage aggregate 存在；全 provider 成本、分布式资源预留及百 Agent 并发尚需证据 | 按 `#9852` P1-2 将整数 Slot 配额（`ORIGINAL_TURN_SPEND_SLOTS = 1`）升级为真实 Token/USD/墙钟硬账本（覆盖失败、重试与唤醒），并落地 Daemon 侧 Pre-Model 唤醒闸门与 Lead 终态失败级联止损。先区分配置预算、准入、消耗与估算；未知成本不记零、重复事件不双记。R7 分页/有界摘要及[完整历史传输](typescript-control-plane-migration-v0.zh-CN.md)，验收超出 RPC 上限后的写回/重放/单次扣记；provider/host 限流、公平性、背压、事件唤醒与失败隔离；分别报告注册数/活跃数/吞吐量和每个验收成果成本 回执支持的语义进展已能关闭原 host Turn，保留未完成/等待中的 Todo；file/SQLite guard 回放覆盖 frontier 改变，边界见[quota 结算契约](../../quota-allocation.md#receipt-backed-settlement-progress)。external-wait authoring 现复用 resume owner 从锁定 Todo 快照重算后继，以完成依赖/monitor 代际证明恢复，不再相信展示字段；[#8491](https://github.com/loopx-project/loopx/pull/8491) 也在 File/SQLite CLI 上将受因果前置阻塞的任务归入同一 resume owner 下的静默等待（quiet pending wait）；源证据续接与真实 Host backoff/readback 仍须分别验收。这项有界修复不证明 fleet 规模或宿主延迟。 当前连续计数有界修复让 status 与 Goal-frontier 调用方共用一个 typed Monitor 过期规则。File/SQLite Codex CLI 回读保留计数及等待中的工作：过期及恰好到期的 Monitor 不再引起当前计数重规划；活跃但未来 due 的监控及独立历史触发保持。源码行为、安装采用与完整 Goal/CI 资格分别验收。 |
| **S8 能力、扩展与领域集成 · P1/P2** | 已有 capability catalog、extension 生命周期、hook、工程/研究/content/office 能力及 computer-use 合同 | 优先用现有 issue-fix/PR-review、树外 BYOC 领域验证树（`#9570`）和材料/研究 caller 检验共享控制面。P2-1 逐项确认可选 provider 的调用方，分别验证未安装该 provider 的 Core 和装有对应版本扩展包的路径。每个 provider 带 readiness、版本、权限、默认关闭、卸载/回滚、失败隔离与真实入口证据。新 domain effect 从模拟单操作闭环开始，不先建市场或通用工作流 DSL |
| **S9 身份、权限、隐私与信任 · P0 持续/P1–P2 远端** | public/private 边界、作用域、capability gate、fence 与确认合同分布在已有 owner | Hotfix（`#9848`）：修复 `#9424` `PRESENTATION_PUBLIC_BOUNDARY_PATTERNS` 原始凭据漏检并加固 `contract.py` bearer 校验。随 R1/R3 验 sender/audience/artifact scope 和 stale authority；远端 R6 必须认证 tenant/Goal/actor/host、轮换撤销与最小权限。按 `#9852` P2-2 推进生产级 OS 沙盒（Linux `unshare`/`pivot_root`/`--net`/seccomp/Landlock、macOS Seatbelt、Windows AppContainer/JobObject），子进程清空 `os.environ`，由宿主机凭据代理注入并配合 `HostOutputLines` 流式脱敏；角色、消息或 memory 不铸造写权限 |
| **S10 可靠性、诊断与运行运营 · P0/P1** | recovery/canary、read-only diagnostics 原型及 DSH event adapter 已有；C0/C1、开销和完整运营资格仍未闭合 | 将五条验证面收敛至 `VerifiedScopeIdentity`（`canary premerge`/CQR/`pr-review`、`VerifiedClose`、Goal/团队验收、BYOC 验证树、微基准/Stop-Hook）。故障分类→可观察状态→恢复演练→防复发；覆盖进程/存储/网络/投递故障和数据增长。Chat 上下文或 provider 读取晚于停止等待返回时，按持久 Turn 和精确 Session claim 判断：即使新请求已完成，也不得再启动旧请求或交接迟到结果。迟到的队列恢复只能释放它观察到的 Turn claim；必须保留新 Turn 的活动声明，并保持已关闭 Session 的关闭状态。这项有界 GQ08 修复不证明上游 interrupt 保真，也不取消其他 owner 已准入的效果；完整恢复仍遵循[共享对话运行契约](capable-manager-semantic-handoff-v0.md#10-operational-contract)。定义并冻结 SLO、RPO/RTO、容量/保留边界，实测后标 qualified；Lark 传输背压与 drain 保留 App consumer lease；未持久化的缓冲消息不算已受理工作或完成回执。运行手册含升级、备份恢复、停止与人工接管，不以测试数代替恢复结果 |
| **S11 评测与科学研究 · P1 持续/P2 研究** | benchmark toolkit、限定任务的 Explore 证据和独立 Research 阅读入口已集成；完整成本覆盖、实际决策采用及匹配研究收益仍是独立缺口 | 固定 native/passive/governed arm、模型/harness/预算/task split 与 evaluator；执行 Verify Tree 三层循环与 `#9508` M1–M3 双模型“行为先于效率”门禁及 Stop-Hook 反事实对照；报告原生分数、成本、失败、人工介入和不确定性。sequential evidence、continuation、stride 为早期研究；memory、formal kernel、curriculum/evolution、主动实验与多尺度状态按 T01–T10 分阶段，不自动影响生产 |
| **S12 发布、开发体验与社区治理 · P0 卫生/P1** | 安装、源码验证、扩展注册、DCO/PR、测试层级、contributor route 与双语文档已存在 | 按 `#9852` P0-3 与 P2-1：将 `~509m` Python CI 压至 `<40m` Nightly，新增 `<5–8m` 轻量 PR 级 CI（`kernel-static` + 全量 TS `tsc` `#9849` + VerifyTree L0 不变量 + 受影响快速 Python 测试闭合 `99.6%` 盲区），同时**保持**本地优先 `wait_for_ci=false`；推行全仓 `mypy` 基线棘轮；剥离带日期 RFC 实验日记出双语强制门禁；改为 Release/Nightly-only Tag；对照现有解析器验收已迁移 CLI 命令的输出、错误和退出码。从干净机器/发布包验一条首次工作和一次升级/回滚；保留精确 head、可重复 fixture、兼容窗口、维护者路由和贡献归属 |
| **S13 采用、生态与商业可持续性 · P1 发现/P2 试点** | 公开 adoption loop、showcase、license/governance、observer-first 产品合同已存在；付费 PMF 未证明 | 先收集真实独立首次使用/重复使用/退出原因，做可复现案例和有固定预算/验收/回滚的试点；沉淀 reusable adapter 与交付手册。核算模型/计算/存储/支持成本及维护负担；满足重复需求后再决策商业托管边界、支持等级和分发，不承诺 SLA 或擅改开源条款 |

**S3/S7 行政收尾检查点。** [#7117](https://github.com/loopx-project/loopx/pull/7117)
进一步区分已验收的阻塞重规划与前一个真实成果 checkpoint。File/SQLite CLI 回读和
长期／压缩历史回归保留原里程碑或真实缺口，避免行政收尾制造新的成果义务。源码
覆盖已包括通知／真门禁叠加、原截止恢复，以及各自持有 Vision 和时钟时的原生取消
认领／转派。canonical fixture 整合及原 Turn 记账检查后的完整受影响 CLI 套件通过；
保留此前失败及 base/head 归因。后续重构删除 Python 重试资格判定，由已有 TypeScript
结算 owner 批量核对行政／重试历史事实，供语义保留和旧状态读路使用。各维度仍独立，
保留原时钟及历史微秒到期边界；畸形 Turn 身份不再取得重试活动的正向证明。
周期历史调用者也尊重同 Agent 最新工作的已接受重试直至原期限，不清零已累积的复盘
计数。File/SQLite 真实 CLI 覆盖阈值、独立工作、真实用户门禁与自然到期恢复。
完全相同的 Explore 指引改为同一 CLI 包内引用，保留全部条款及独立读取。整仓
资格、可比完整调用成本、安装采用与长程实测收益仍是分别验证的未完成项。

后续定时等待修复保留 CLI 正向工作准入时的就绪事实。File/SQLite 重入区分准入时
已经到期且未改变的等待与后来设置的等待，后者即使在回读时已到期也保留原结果
收尾义务。两条路径均保留原绑定及单次结果结算；共享 TypeScript owner 核对微秒，
旧回执缺失事实时保守进入恢复。这一源码资格不新增调度器、不改写历史回执，也不
证明安装或真实 Host 采用。

**S5/S11 长程进展设计。** [研究计量细化](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#基于证据的研究片段评估拟议细化)
与[产品阅读旅程](../../product/use-cases/auto-research/long-horizon-progress-design.zh-CN.md)
把原生结果关联到研究片段、证据与实际采用。研究侧牵头方法、基线/窗口/成本口径及独立
校准，产品侧细化既有 Goal/团队实时工作区中的共享选择。后续切片先做可复算证据绑定的
只读分析，再交付含来源/访问/恢复及理解检查的一条打包证据阅读旅程。设计、科学资格、
安装行为和因果收益分开。本提案不改变分线优先级、实验预算、冻结处理或评分规则，
不阻塞其它合法实验准备或既有 L1/R2 旅程。

作者提案 [#7233](https://github.com/loopx-project/loopx/pull/7233) 将既有 typed
assessment 中有证据绑定的研究综合分析接入指标 → 汇报 → 研究历程，深入对照解释与
建议实验，并在输出被拒绝时保留已观测成本。打包来源／恢复与理解检查只验证这一阅读切片；独立科学校准、安装采用和
2.0 发布验收仍未完成。提出的实验属于建议，不授予执行权限。

### 统一契约与 controller/executor 交付

[Controller/executor RFC](controller-executor-unified-contract-v0.zh-CN.md) 细化
S2/S4/S6/S7/S11：用一份受治理工作 schema 替代 quota/Turn packet 格式选择。
[双层交付设计](controller-executor-unified-contract-v0.zh-CN.md#差分上下文)以跨 Host 默认
Progressive、仅已资格化 Host 独立 Delta auto，以及当前完整 capture 的未读发现为目标；
保留显式 off 与分版本迁移。可选 controller 模型负责该单元的 Core 工作控制与结算；
executor 接收自然语言工作和材料；身份、权限、恢复、结算仍归既有 host/Core owner。Session role、执行模式、
唤醒来源和 benchmark 评估组保持正交。这是设计方向，不是已交付行为或成本收益证据。

Controller 会话的[智能中介作用](controller-executor-unified-contract-v0.zh-CN.md#controller-的智能与语义压缩)
把任务选择、必要材料和结果解释集中到该会话；确定性 composition 与精确 delta 编码
仍归各自 owner。以保留义务及后续验收成果，对照 controller 新增完整成本验收，不能
用查询次数或文本体积代替。

C6/C8 还拥有[执行期间人机交互](controller-executor-unified-contract-v0.zh-CN.md#human-interaction-during-execution)
产品目标：executor 忙时 controller 对话不被阻塞；有实质变化时主动循证汇报，并按任务
提供丰富展现，反馈可追踪到后续工作和产物。经既有 session/request/projection owner
验收安静/去重汇报、受众限制、可访问降级及 revision/Stop/恢复竞态。这是提议成果，
不证明当前 runtime 合格，也不增加独立 C1 工作的 gate。保留单会话先行对照，在后续
opt-in 组中计入全部汇报、展现和人工注意力成本。

C1 的[消费链切换表](controller-executor-unified-contract-v0.zh-CN.md#c1-消费链替换与切换单元)
覆盖 quota emission、直接生产契约的 Turn 入口和最终 native/structured host prompt。
共享 capture 不表示这些消费者已统一。资格检查须追踪来源义务经过组合、重建到实际
最终输入；新准入切换与历史回执重放分别处理。

[固定版本的打包对照](ledger/controller-executor-unified-contract-v0/2026-10-29-packaged-source-comparison.zh-CN.md)
在真实 File/SQLite fixture 验证 C1 来源/恢复行为，同时记录更大的冷态/累计输出，
以及尚开放的独立数值 hash 边界。保留这些反证和原成果/完整成本门；文件差分或一次
结算回执可用，不证明长程收益。

[上下文交付指南](../../guides/context-delivery.zh-CN.md) 解释当前行为和最小双模型对照。
文档先交付；在 C1/C2/C9 内，用明确版本的 DeepSeek 与强模型，分别对照原 quota 路径，
固定可比条件并计入完整成本。随后验收受支持 profile 的可回退采用与发布，再决定默认
范围扩展建议；reference 已有的 Codex 范围默认仍是当前行为，不证明模型收益。
结果混合或某模型退步时，保留范围化 opt-in 或明确限制。退役须点名已替换的
producer/consumer，以实际迁移、历史 reader 兼容和回退证据为依据；保留完整快照、
完整性、权限、身份、停止与恢复。指南、仅 Codex adapter 或更短输出不通过模型／默认
门。此顺序不阻塞独立获授权工作，也不启动实验。

把该 RFC 的 C1–C9 任务/删除表放在既有工作流内：先验收统一单会话输入，再做角色绑定
与共享生命周期、replan/结果编写、executor 交流、benchmark 复用、打包 App readback
及退役。App heartbeat 流程和实际 benchmark 消费者分别验收；managed Codex 可以作为
实现载体，但不能单独证明二者。复用活跃的上下文/恢复工作。这些任务项不创建新 Goal、
scheduler 或并行路线图，不启动 benchmark，不提升默认。

RFC 的[职责收敛交接](controller-executor-unified-contract-v0.zh-CN.md#职责收敛与贡献者交接)
补充有源码依据的 C3/C4/C7/C8/C9 工作包，覆盖公共受管操作、binding 调用方、继续决策、
worker/settlement adapter 和有条件的旧路径退役。从全局成果与实际瓶颈选择契约交付、
精简或其他当前工作，不按工作包行序或固定 Agent 工作线选择；协调在途归属而不重复
实现。复用已有 owner，在真实调用方删除被替代的规则。核对也列出已经共享的代码，以及不能
因外形相似就合并的不同生命周期。工作包是可认领切片，不是固定 PR 数量或 controller
新前置条件；runtime 交付与资格仍未完成。

[Router—Controller—Worker 扩展](controller-executor-unified-contract-v0.zh-CN.md#router-controller-worker)
将管家定位为跨 Agent router，每个 controller + worker 沿用一个 Agent 绑定单元。
Worker 长操作不能阻塞 controller 处理用户/router 输入；既有 Core、请求、会话、
队列与返回 owner 保留 authority。Router 可用授权请求操作，不能替单元结算或复制预算。
[注意力与安全插队](controller-executor-unified-contract-v0.zh-CN.md#controller-attention-and-preemption)
优先当前用户交互，再处理已就绪的 [controller—worker 主循环工作](controller-executor-unified-contract-v0.zh-CN.md#controller-worker-main-loop)，
包括普通结果评估与反馈，不只阻塞求助。没有用户新消息时，有用的已准入工作仍经原结算与
新准入持续推进；处理完输入返回这个循环，不默认恢复汇报。后台汇报可让出，原 effect
对账与单一控制写入方仍保留。
[当前源码核对](controller-executor-unified-contract-v0.zh-CN.md#current-delivery-audit)区分
已共享 managed-operation、多接收方与 revision 机制，以及仍缺的双角色绑定/异步旅程。
[依赖与交付切片](controller-executor-unified-contract-v0.zh-CN.md#delivery-path-from-current-state)
复用 C1–C9：一个自主单元循环 → 忙时交互/纠偏/Stop → 两单元 router 采用 → 成果/成本与退役。
这是所选 profile 的依赖，不是全局固定优先级，也不向在途 C1 追加 router 合入门。
现有正确性修复与有真实 caller 的精简可独立推进；不新建 scheduler、消息总线或任务库。
完整 schema cutover 与双会话尚未交付，默认仍不变。

### 研究与验收集成后的当前优先级

本检查点保留 `5550e91bab`（2026-10-23）基线，并核对公共源码交付至 main
`bf8a66eb9c`（2026-11-11），不公布私有实验结果，也不认证整体规模资格。优先完成以下
既有路径，而非再增加 controller、提示词仪式层或统计存储：

| 路径 | 已集成边界 | 下一决定性成果与既有 owner |
| --- | --- | --- |
| 保留意图 · S3/R4、S5 | 重复复核保留声明来源；声明／复核容量及恢复分离；完整 Goal 叙述避免生成 Todo 重复；语义重规划恢复保留 Todo 绑定并由精确后续 ACK 结算旧回执。 [#7035](https://github.com/loopx-project/loopx/pull/7035)、[#7056](https://github.com/loopx-project/loopx/pull/7056)、[#7057](https://github.com/loopx-project/loopx/pull/7057)、[#7069](https://github.com/loopx-project/loopx/pull/7069)、[#8495](https://github.com/loopx-project/loopx/pull/8495) | Goal/acceptance 与产品 owner 验证：纠正到达负责 Agent，改变或有依据地保留后续工作，并满足累计要求。复核证据不是新的声明来源或独立验收。 |
| 证据进入决策 · S6/S11 | 当前任务证据排序、版本化比较、分页结论／完整关联任务恢复、Yardstick 比较中的 canonical 前缀引用测量复用，以及 Stride 中的有界 Explore 测量／排序反转提示已集成。 [#7053](https://github.com/loopx-project/loopx/pull/7053)、[#7077](https://github.com/loopx-project/loopx/pull/7077)、[#7084](https://github.com/loopx-project/loopx/pull/7084)、[#8382](https://github.com/loopx-project/loopx/pull/8382)、[#8385](https://github.com/loopx-project/loopx/pull/8385) | Explore/研究及产品 owner 验证“来源 → 交付证据 → 实际下一探针 → 可归属产物／结果”。先影子观察；考虑可选强制前保留合理接续、负证据和未知。证据可达不等于数值 fidelity、模型采用或策略收益成立。 |
| 预算内规划与反事实比较 · S6/S11 | [预算内研究规划说明](../../research/budgeted-research-planning.zh-CN.md)、三阶段策略演进边界（`当前模型试验 -> 校准预期 -> 学习预算分配`）、§8.7 EdgeBench pilot 协议，以及 `main` 上带受信 `--validation-command-json` 与原唤醒恢复的 EdgeBench 单 worker `--worker turn-resume` 入口（[#8499](https://github.com/loopx-project/loopx/pull/8499)；C1 集成分支验证见 [#8480](https://github.com/loopx-project/loopx/pull/8480)）已在源码／协议层集成。 [#8441](https://github.com/loopx-project/loopx/pull/8441)、[#8461](https://github.com/loopx-project/loopx/pull/8461)、[#8480](https://github.com/loopx-project/loopx/pull/8480)、[#8499](https://github.com/loopx-project/loopx/pull/8499) | 研究/benchmark 与 Stride/Yardstick owner 验证静默同状态 checkpoint 恢复（$\tau_B(s; a, a_0, \pi)$）及计入完整控制／评测开销后的净收益（$\Delta J(B \mid s_0) > 0$）。`#8499`（主干）与 `#8480`（C1 分支）仅验证 E1/E2 单 worker 唤醒接缝，不代表 checkpoint 分叉等价、E3/C2 收益或 C1 schema 切换。 |
| 静默渐进式接续 · S2/S4/S7 | 受因果前置阻塞的任务已在 File/SQLite CLI 上作为静默等待通过验证（[#8491](https://github.com/loopx-project/loopx/pull/8491)）；有界 M1 `backup-state verify` 与打包 Settings/Capability Center 的只读 File/SQLite 审计已存在（`execution_authority_granted=false`）；T02 可回读历史工作集（[#8450](https://github.com/loopx-project/loopx/issues/8450)）仍为提案，尚未交付策略或插件端口 | 控制面、宿主与恢复 owner 保持无变化日常轮次零仪式感，将 T02 与 C1 及同 capture 的 M2/M3 恢复对齐，并在推广任何上下文或节拍策略前实测完整调用／控制税。源码等待与只读审计不代表真实宿主节拍、M3 重新激活或百 Agent 规模通过。 |
| 可解释结果与成本 · S7/S11 | 未完成 Turn 用量须显式选择观测模式；部分 native 分数不证明完成。 [#7054](https://github.com/loopx-project/loopx/pull/7054)、[#7072](https://github.com/loopx-project/loopx/pull/7072) | Benchmark/usage owner 验证请求、压缩与重试覆盖，再按既有测量模型比较匹配结果和含控制面税在内的完整边际成本。[#7087](https://github.com/loopx-project/loopx/pull/7087) 在 `5550e91bab` 仍是未合并提案，不代表覆盖已集成或计费已验收。 |
| 可信验证 · S10/S12 | 普通读取要求 canonical authority；显式导入／恢复仍可用。 [#7032](https://github.com/loopx-project/loopx/pull/7032) | 通过既有真实 provider fixture 修复过期的合成消费者，保留原行为断言及未迁移拒绝。同负载做 base/head 归因；完整必需测试失败仍保持 hold。不恢复 fallback、不放宽预算、不复跑健康矩阵制造就绪。 |

先恢复阻断所选交付的实际验证路径；由既有 owner 推进来源到决策的旅程，不等待无关
RFC。然后比较验收成果和完整成本。晚期已验证提升是仍有有效收益空间的积极信号：
保留最高有效产物，对照可信替代方案研究接续。单独一段平台期不是停止规则；该信号
不延长预算，也不证明因果优势。具体比较由研究 RFC 拥有。

#### 从 Authority 到上下文的效率分化：Agent 效能优化与纯存储工程优化

对长周期、多 Outcome 的本地 Goal 的结构审计表明，从持久权威状态（`head.projection`、checkpoint 与 commit delta）到单轮上下文投影（`loopx_turn_envelope_v1`、`context_delivery` 及渐进读取器）的映射存在两类性质不同的瓶颈。为优先压缩直接影响模型推理与执行成本的开销、避免阻塞在底层存储重构上，优化拆分为两条优先级明确的路径（以下仅记录单机有界观测与交付排序，不代表百 Agent 规模通过或修改默认行为）：

- **Track A（优先）— 直接面向 Agent 效率与效果的优化（`#9852` P1-1 KV-Cache 优先与 VerifyTree 门控上下文交付）：** 直接削减每轮输入冗余、启动读取往返次数、重复上下文干扰与 Prefix KV-Cache 失效的操作，并由 `#9508` M1–M3 双模型微基准实证约束：
  1. *消除 KV-Cache 杀手与回合中动态改写：* 移除每轮 6–10KB 动态拼接协议套话、随机 `loopx_<32hex>` profile、动态 `--output-schema`/env 抖动、`session_scope="todo"` 清缓存重置与 15 遍可变 `should-run` 字典变异；标准化冻结静态系统前缀 + `<4KB` 仅追加 `TurnDirective` + 固定工具序/schema + 默认 `agent` 长会话与 KV 命中率遥测。
  2. *包内细粒度去重（超越整包相等匹配）：* **`#9328` 已落地** 当 `goal_objective` 等外层摘要不同但内部 `outcome_requirements` 完全相同时，通过 `outcome_requirements_ref` 在 `work_context`、`agent_todo_summary` 与 `planning_horizon` 间共享同一份完整要求列表（保留原 source hash 与 CLI/replan 读回）。另一方面，既有的普通 quota CLI 展示投影会在 `heartbeat_recommendation.blocked_priority_fallback` 与根诊断完全一致时输出 `blocked_priority_fallback_ref = "$.blocked_priority_fallback"`，而原始完整 Turn 决策（`loopx_turn_envelope_v1`）、保存的 capture 与 `--include-detail agent-todos` 仍完整保留两份内联 fallback 诊断（其余决策载体中尚未覆盖的重复切片沿同源身份规则按需收敛）。
  3. *压缩启动 CLI 往返税与分组 `--select`：* **有界 `normal_run` CLI 开场已通过 `#9253` 落地**——在满足 `MAX_INLINE_WORK_RESPONSE_BYTES` 与输出上限时直接内联 `work_opening` / `before_work` 并保留绑定摘要的 `first_read_command` / `recovery`；配合分组 `--select`（`#9763` 已合并，`#9833`/`#9843` 在途）与冷捕获补读归因（`#9777` 已合并）压缩多跳 `should-run -> context-read` 往返，不弱化必读约束与权限边界。
  4. *保留并瘦身 VerifyTree 门控单调前缀框架（`KeepRaw -> FoldToReceipt -> EpochReset (Stage-then-Swap)`）：* 不一刀切删除折叠与预取原语，而是在同一 epoch 内保持前缀追加稳定（`#9213` 已合并），并要求 `FoldToReceipt` / `EpochReset`（`#9262` 契约、`#9503` 显式启用的 Todo 折叠）严格以叶节点 `VerifiedScopeIdentity` 回执、零未结义务、低重叠与净 token/prefill 收益同时成立为门禁（见[可回读历史工作集 RFC](history-working-set-context-policy-v0.zh-CN.md#51-单一投影-owner)）。
- **Track B（延后工程项）— 纯存储与本地传输工程优化：** 改善本地磁盘占用、序列化 CPU 与写放大，但不直接改变模型可见决策质量的工作；排在 Track A 之后或由容量阈值触发：
  1. *实体归一化／子树哈希化权威快照：* 将单体大 JSON 投影（`head.projection` 与周期性 `checkpoints`）逐步演进为按实体／子树哈希索引及有界保留策略。
  2. *面向大跨度数组修改的按实体 ID 索引 delta：* 现行 `arraySpliceOperations` 已会裁剪共享前缀与共享后缀，因此队首或中间单条插入只记录单个新增项；真正产生放大的是把尾部移至队首等大跨度重排或跨长区间的多点修改（会重放中间区间内所有历史条目），实体 ID 补丁用于收敛此类大跨度 commit delta 并保持回放 proof 不变。
  3. *捕获文件去重与保留 GC：* 消除单轮内 `decision.json` 与完全相同的 `delivery.json` 的双份落盘，并为本地 `context-delivery` 历史目录增加有界清理机制。

### RFC 之外的关键覆盖与 owning sources

[执行、探索与纠偏集成指南](../long-running-execution-exploration-and-correction.zh-CN.md)
通过既有 Host、replan、Explore 和验收 owner 衔接 S3/S4/S6/S7/S10/S11，
源码对照覆盖已有反馈、有界唤醒、managed native Goal、合同验收及 Explore 来源重放页；
Direction M1 仍为纯 candidate builder。恢复当前依据后的真实采用、完整 Goal 要求覆盖
及运行收益分别沿现有里程碑验收，不增加平行交付计划。

下列不是可忽略的配套事项；它们直接决定一个长程团队是否可用。目录或 README 证明的是可发现的实现/合同入口，具体安装可用性仍从 `loopx capability list/show` 与选定版本读取。

| 领域与已有入口 | 所属工作流 | 当前总纲要求的下一步 |
| --- | --- | --- |
| [Goal Vision/replan](../../reference/protocols/goal-vision-replan-contract-v0.md)、[work graph](../../reference/protocols/task-graph-projection-v0.md)、[peer runtime](../../reference/protocols/peer-agent-runtime-v1.md)、[监督](../../reference/protocols/peer-supervisor-v0.md) | S2/S3 | 将跨工作依赖、重规划、验收与 handoff 放进同一个真实案例；aggregate closeout 必须消费验收事实 |
| [quota](../../quota-allocation.md)、[cadence](../../operations/long-task-cadence-policy.md)、[attention](../../operations/attention-queue.md) | S5/S7 | 预算耗尽/延期/被阻塞时有明确下一次触发及用户回读；百 Agent 不靠高频全文轮询 |
| [材料生命周期](../../reference/protocols/material-lifecycle-architecture-v0.zh-CN.md)、[材料 frontier](../../reference/protocols/agent-material-frontier-v0.md)、[authority 注册](../../operations/authority-source-registration.md) | S6 | 路线/RFC 更新能由 Agent 按 revision 发现并登记阅读；read receipt 不表示同意或获得权限；归档不丢原始来源 |
| [Decision Context](../../../loopx/capabilities/decision_context/README.md)、[Reward Memory](../../../loopx/capabilities/reward_memory/README.md)、[Semantic Preference](../../../loopx/capabilities/semantic_preference/README.md)、[Turn Recall](../../../loopx/capabilities/agent_turn_recall/README.md) | S6/S11 | 区分事实、偏好、建议、归因和权威；同一 scope 的回忆/失效/结果反馈负例先行。以 [#5944 的 Git 经验](../../../loopx/capabilities/pr_review_queue/experiences/README.zh-CN.md)起步：保留机器与维护者指引下的口径，将合格建议投递到明确 opt-in 的 review Agent，再验证当前 head 的采用与有用评审结果。投递不关闭质量/utility gate；held-out 误阻断、成本和注意力对照遵循[现有 utility RFC](post-outcome-memory-utility-attribution-v0.zh-CN.md#91-评审学习试点先沉淀仓库经验再证明效用) |
| [Issue Fix](../../../loopx/capabilities/issue_fix/README.md)、[PR Review](../../../loopx/capabilities/pr_review_queue/README.md)、[Change Quality](../../../loopx/capabilities/change_quality/README.md)、[Integration Branch](../../../loopx/capabilities/integration_branch/README.md)、[Change Window](../../../loopx/capabilities/repository_change_window/README.md) | S8/S12 | 作为工程团队的端到端 caller：问题→实现→独立 review→验证→批准范围内交付；head 漂移不复用旧证据 |
| [Explore](../../../loopx/capabilities/explore/README.md)、[Benchmark Toolkit](../../../loopx/capabilities/benchmark_toolkit/README.md)、[auto-research](../../product/use-cases/auto-research/README.md) | S8/S11 | 作为第二类协作旅程：问题/假设→并行实验→独立解释→后继；无提升/失败也形成有效结果 |
| [Content Operations](../../../loopx/capabilities/content_ops/README.md)、[Periodic Report](../../../loopx/capabilities/periodic_report/README.md)、[office operations](../../product/use-cases/office-operations/README.md)、[domain packs](../../product/domain-capability-packs.md) | S5/S8 | 公共投影驱动显示；草稿、review、发布权限与结果分离；不将 generic sink 绑定项目私有文档 |
| [Extensions](../../reference/extensions.md)、[runtime catalog](../../integrations/runtime-connector-catalog.md)、[host surface](../../reference/protocols/host-integration-surface-v0.md)、[skill delivery](../../../loopx/capabilities/project_skill_delivery/README.md) | S4/S8/S12 | 最小 adapter 示例与注册 readback 一致；兼容矩阵、升级/禁用/卸载有实测；host skill 不成为第二内核 |
| [Computer Use](../../reference/protocols/computer-use-runtime-v0.md)、[operator credential](../../reference/operator-model-credential.md)、[private boundary](../../public-private-boundary.md) | S8/S9 | 按实际 host 限制与敏感操作授权验收；外部文本无法自行提升权限，截图/日志与凭据有隔离和留存边界 |
| [Testing/quality](../../development/testing-and-quality.md)、[CI impact](../../development/ci-impact-selection.md)、[source correctness](../../reference/protocols/local-state-write-correctness-v0.md)、[release readiness](../../product/release-readiness.md) | S2/S10/S12 | 独立语义预期、真实 backend 与安装入口、负例/mutation；控制验证成本，但不把 skipped 当通过 |
| [Install](../../guides/installing-loopx.md)、[newcomer path](../../guides/newcomer-command-path.md)、[design](../../development/design.md)、[user guide](../../guides/personal-workspace-user-guide.md) | S1/S5/S12 | 首次价值路径、错误修复、支持平台、可访问性和双语一致性；UI 变化使用既有 design 和 first-screen review |
| [Public adoption](../../product/public-adoption-loop.md)、[scenario gaps](../../product/scenario-capability-gap-map.md)、[SaaS assessment](../../product/roadmaps/saas-opportunity-assessment.zh-CN.md)、[licensing](../../project/licensing.md)、[governance](../../../.github/GOVERNANCE.md) | S12/S13 | 公开成果与失败反馈可追溯；商业假设独立验收，license/贡献者归属/社区权限按既有政策，不由总纲改写 |

[飞书个人事项跟进 profile](../../product/use-cases/office-operations/personal-follow-through.zh-CN.md) 是[管家 RFC](capable-manager-semantic-handoff-v0.zh-CN.md)在 S1/S5/S6/S8/S9 的有界应用。通用授权、持续跟进和返回沿用管家既有验收；场景文档保留来源理解与评测。原独立提案已归并，安装版私有桌面流程仍待验收，不关闭已有门槛。

S6/S8 的有界来源读取切片提供[现有 Ego Page 的只读 MCP adapter](../../integrations/ego-source-reader.md)。它返回受限 origin 与确切 URL 下的渲染文本、图片索引，以及按序号读取的单张渲染图片区域；不创建会话、材料 authority 或浏览器服务。原生 Bot 已验证单图内容消费；原渠道回复须独立验收。单图不证明全部图片、完整原文或引用原帖已读。来源捕获、验证墙、截断、未加载图片与可选 provider 设置入口仍保留各自的验收边界，不以文本或单图提取关闭整个材料工作流。

自动下发现有具体 provider 检查点，见
[会话暂停／恢复边界](agent-session-execution-modes-v0.zh-CN.md#暂停恢复与自动下发边界)：
Pi 与 OpenCode 隔离暂停前检查，OpenCode 2 首次下发也经过准入，Core stop 与已验证终态
解除 provider 自动续跑。Codex Goal Chat 核验暂停读回并拒绝迟到输入投递；Codex App
各 prompt 模式保留一次停止、核验及未确认结果的处理。受控适配器、文件与 CLI 资格化不等于安装态停止延迟或 App 心跳
已关闭；既有依赖等待仍由原 owner 处理。
同一链路拒绝外部 worker 的错误准入值、交付当前来源上下文，并沿既有类型化 replan owner
处理纠偏；提示中的唤醒计数不再授权重规划或自行暂停。来源交付与决定记录仍不证明模型
实际采纳或纠偏收益。

## 3. 组合里程碑、资源次序与完成定义

S 工作流表示长期责任，G 里程碑表示一次可验收的产品组合，R 卡表示当前主线实现切片。三者互相引用，不新增运行状态机。未列日期表示按证据晋级；可用资源和业务优先级改变时更新 canonical Todo，而不是假定全部同期开工。

| 里程碑 | 产品退出条件 | 必须闭合的工作流 / 核心路径 |
| --- | --- | --- |
| **G0 可信基线** | 当前功能/默认值/资格可读；已复现承诺丢失、stale、空成功、部分提交等错误有回归和修复；发布包的单 Agent 基本循环及成本未知项显式可见 | S1/S2/S7/S9/S10/S12；R1。不会因总纲合并自动完成 |
| **G1 小团队交付** | 管家和 2–3 个长程 LoopX worker 至少两轮真实协作，含依赖产物、peer handoff、故障恢复、用户补充与独立验收；单 Agent 路径继续可用 | G0；S3/S4/S5；R2 + R3 的最小现有路径，不等通用迁移或新 store |
| **G2 可恢复的协作工作台** | 通用 peer 请求/复核/结果返回、会话接续、材料与方向基线可追溯；本地前端/Lark 使用相同事实；本地 durable profile 通过适用资格 | G1；S2–S7/S9/S10；R3/R4/R5。D3 等显式晋升仍单独决策 |
| **G3 本地/云端共同工作** | 至少两真实 host（含云端），认证作用域、撤销、网络故障、共享预算与旧 worker fence 成立；依赖产物和回报跨 host 可恢复 | G2 相关合同；S3/S4/S7/S9/S10；R6 |
| **G4 百 Agent 资格** | 10→30→100+ 的活跃 cohort 分级满足预先冻结的吞吐/延迟/成本/恢复 SLO；宏观目标经历方向变化仍收敛，管家不成为消息瓶颈 | G3；R7；S5/S7/S10/S11。注册百行不能替代该门槛 |
| **G5 可重复采用与生态** | 外部用户可独立安装、复现、升级、导出/回滚；至少工程及知识/研究两类旅程形成可验证案例；支持成本、维护归属、试点成效有记录 | S8/S10–S13 从 G0 并行投入；小范围采用不等待 G4。商业服务须额外明确运营与许可边界 |

首批资源顺序：先落地 `#9852` 紧急止血盲区修复（`#9848`、`#9849`），再与 R1 用户承诺/恢复闭环及 G1 小团队验收同期推进 `#9852` P0 底座重建（P0-1 单一 `apps/workbench` TS Daemon 栈、P0-2 Keep-Alive IPC / WAL SQLite 连接池 / Outbox / 硬删双胞胎并停发 `s1-wave142+`、P0-3 保留 `wait_for_ci=false` 的 VerifyTree 支撑双层 CI）。随后在该 P0 底座上推进 P1 效果与安全升级（P1-1 KV-Cache 优先与 VerifyTree 门控上下文交付、P1-2 Token/USD 硬账本与循环熔断、P1-3 ACP/OAR 宿主驱动收口），最终完成 P2 物理 Open-Core 拆包（`P2-1`）与生产级 OS 沙盒（`P2-2`）。每个实现切片只有一个主 owner、一个主验收结果和明确依赖；同时进行多少项按实际 review 与验证容量决定，不按 Agent 数填满任务板。

暂停/降级条件：新方案复制权威或扩大默认权限、真实 backend 资格缺失、改动无法独立回滚、Verify Tree Loop 1–3 行为约束失败、成本或人工干预随规模失控、benchmark integrity 失败、用户无法解释当前工作与阻塞。保留事实/回执，停止相关新 admission，修复规则或缩小 cohort；不能靠放松验收、删失败样本、刷测试预期或换名晋级。

### 近期本地 Agent 产品与发布路线

**规划修订：2026-09-20；属于提案，不代表版本验收通过。**
把 native 路线收敛成 **用已有本地 Agent 持续办事、带回可检查成果的开源个人 Agent**。
首批用户是已拥有受支持 Agent 登录态的开发者和重度研究用户。先面对一位长期管家，
需要时再展开专家团队。这是 S1/S4/S5/S12/S13 对 G0/G1 与早期 G5 的有界交付，
不新增运行时、平行路线图，也不阻塞 observer-first 路线。

“让你的 local Agent 像 Grok Bot / Muse 一样工作”可以作为理解入口。
主要承诺应是“给 Agent 一个目标，回来验收成果”。比较必须说明支持范围，不宣称
完整开源替代、模型能力等价、免费推理、保证无人值守成功或官方关联。本地编排不
等于离线推理，也不代表模型服务商不接收任务数据。后台执行依赖宿主在线；关闭
浏览器与关闭电脑是两件事。

#### 调研依据与产品取舍

以下来源于 2026-09-20 检索；厂商能力属于 **声明，未经本次实测**。

| 原始来源 | 有关发现 | LoopX 取舍与限制 |
| --- | --- | --- |
| [Grok Bot 产品页](https://x.ai/bot)与[发布说明](https://x.ai/news/introducing-grok-bot) | 厂商描述常驻云端队友、共享工具、工作交接与成果返回 | 借鉴对话委派和可见成果；本地宿主不能继承云端 24/7 承诺 |
| [Meta Muse 发布](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/)与[设计说明](https://introducing.muse.ai/) | 厂商描述长期主对话、Goals、有价值才主动通知、丰富产物和明确操作控件 | 以一位管家和首次有用成果为中心；重要动作采用确定性控件，工具细节渐进展开 |
| [X 原始体验比较](https://x.com/Michaelzsguo/status/2101057424115253645) | 一位用户更认可 Muse 的成品体验，而非配置组件 | 作为产品化假设，不作为性能优劣证据；另做独立首次使用验证 |

X 原帖通过 Ego Lite 阅读；官方文章已读取，未登录实测产品或完整观看演示视频。
Muse 设计页在浏览器超时，其文章通过网页检索读取。本次调研不能证明实际可靠性、
隐私保护等价或转化率。

#### 一条首次使用路径，一个标志性成果

1. 沿现有安装 owner 安装发行包，打开 `loopx dashboard`。在原处诊断 Python/Node、
   宿主登录、所选模型/profile 和工具就绪；安装成功不能直接显示 Agent 已就绪。
2. 显式引导配置可用运行时、模型账户、工具、预算与权限。以用户明确意图为约束，
   Agent 在范围内自主选择和分配。锁定管家/Chat profile 时必须遵守；授权灵活资源池
   时可自主选路。Codex 与 Ark 都是配置方案，不是统一偏好。展示有效选择，不复制
   密钥、不迁移旧会话、不静默越权回退。缺少条件时给出具体修复入口。
   凭证归机器管理，成员分配与请求方授权归 Goal 管理。混合团队 showcase 应复用
   已配置运行时，支持调节人数，展示实际解析的模型与执行环境就绪状态；依赖产物
   必须经独立验收并被采用，之后才能把一键拉起称为可发布产品。
3. 直接交给管家真实任务，不先建团队，不要求理解 Goal/Todo/Turn。预览有关范围、
   交付物与资源上限；已经授权、可逆的日常步骤不反复弹确认卡。
4. 从公开资料交付带来源的研究简报。加入矛盾或更新资料，展现独立异议、精确修订、
   验收和请求方采用后的综合结论。团队不可用时，单 Agent 的首个成果仍应有用。
5. 把产物和下一个值得决策的问题带回原对话。可以查证据、改方向、暂停或停止明确的
   执行范围；重开浏览器能恢复上下文，过期/失联状态明确。主动通知需要实质变化。
   回来的 owner 在 Goal 工作区页面看到同一成果、决定、限定范围的停止，以及
   自上次查看以来的变化（M3 起）。

同一案例同时服务产品、可复现公开样例和宣传片。领域研究可建立在它之上，但金融
建议与交易权限不进入通用内核。工程 issue→审阅后的补丁是下一个已有 owner 的
场景，不成为首次研究预览的第二个阻塞项。Lark 后续作为可选 transport，复用相同
会话、受众和结果 owner；本地首次使用不要求配置 Lark。每条宣称可用的本地路径
均保留独立 CLI 回读。

#### 交付顺序、owner 与可宣传边界

下列是人员到位后的累计工作时间估计，假设一位专职工程师配合 Agent 辅助、共享
设计/QA 支持、维护者每日可 review、先验收一种 macOS + Codex 配置，且模型额度
和测试工具授权可用。不是实测速度、SLA 或全宿主承诺。依赖没到位就顺延日期，
不能降低验收标准。

| 阶段 / 累计目标 | 完整工作与既有 owner | 出口 / 可以宣称什么 |
| --- | --- | --- |
| 定位与分镜 · 2–3 个工作日 | S1/S5/S13：一个人群、一个任务、首屏设计、60–90 秒脚本、双语文案、公开证据计划 | 可审阅的精美草稿；概念与回放明确标注，不宣称产品已可用 |
| 产品实录预览 · 5–7 个工作日 | R2/R3 + S5：复用已合并协作与宿主工具授权，复现一次真实 L1 纠偏，打磨真实结果与证据视图 | 打包前端 + CLI 展示精确版本的异议/修订/验收/采用、干预和范围准确的停止；实录运行，不把合成活动当 live |
| 聚焦公开 alpha · 2–3 周 | S1/S4/S12：发行包引导、遵守用户意图的管家/Chat 选路、就绪修复、单 Agent 降级、重启/重连和有用结果返回；S5 提供聚焦团队视图 | 测试前冻结五次独立干净安装，至少四次无需维护者 shell 救场拿到首个有用成果，保留全部失败。宣传持续团队协作前必须通过 G1 两轮真实协作 |
| 可重复 beta / 完整发布包 · 4–6 周 | S4/S5/S10/S12/S13：升级/回滚、撤权/失联/额度恢复、试用反馈驱动 UX、实测成本与支持负担；可选 Lark 单独验收 | 至少三位独立用户隔天再次完成任务，公开样本分母、干预和限制；每个宣传平台/transport 都有发行包证据 |

建议 alpha 易用性目标，在招募前冻结：满足文档前置条件并登录后，10 分钟内配置
完成；明确预算的有界样例 15 分钟内拿到首个有用产物。这是拟定目标，不是当前
性能数据。同时记录包含环境准备/登录的完整引导耗时与就绪后耗时，认证或环境
失败仍计入漏斗。小规模试用用于发现问题，不能据此宣称统计可靠性或 PMF。

[App 独立首次/重复使用协议](../../product/use-cases/steward/first-use-evaluation.md)
已准备五个固定样本的冻结表、简短 GQ01 参与者请求、独立答案依据，以及分别记录
引导/成果/注意力/成本的观察表。复用已有可选 first-run/usage-story 反馈，失败或
未参与样本保留在分母中。目前仅完成协议准备；执行仍等待验收过的固定发行包和
自愿参与者，不宣称试用结果，也未发起招募。

已合并 [#4814](https://github.com/loopx-project/loopx/pull/4814) 推进可选 S1/S5 入口：
管家和 Goal 飞书卡片共享 canonical 团队计划决策、认证投递绑定与重试恢复。真实
双卡交互单独验收；分配不是执行、采用或完整投研旅程。可读成果与本地首次使用
仍是关键路径，再把已验证旅程连接到可选飞书入口。

关键路径是：证据可读的产品表现 → 可复现真实过程 → 打包首次使用修复 → 独立复现。
截至 2026-09-21，#4762 与 #4811 已合并；#4811 记录了原生 Codex MCP 执行和真实
模型纠偏闭环，原 MCP 审批阻塞已解除。这仍不能证明发布包首次使用、连续两轮协作
或精美宣传片已经完成。复用现有 owner 和 canonical Todo；发布前验收实际安装包，
并通过它的前端录制真实过程；不能为了录屏全局关闭审批。

首次发布不等待百 Agent、新状态 provider、完整 3D、全宿主、原生移动壳、连接器
市场、支付/订票或示教自动化。这些保留既有 owner 与独立需求/验收，不挤占 R1
可靠性工作。

#### 视觉与宣传资产

标志性瞬间是 **同伴找到更好的证据，结论因此改变**。精确指挥台承载对话、结果和
决策；稳定空间位置与局部事件动画解释交接。展示前后结论、引用来源和被验收采用
的版本。一次突出一件事，保留可访问列表、减少动态以及诚实的安静/失败状态。
不能用持续动画或 Agent 数量替代工作。遵循既有[设计契约](../../development/design.md)，
实际公开首屏遵循仓库首屏证据规则，将具体首屏放入 PR description，
不为范围内普通细化增加额外审批轮次。

同步准备统一发布包：60–90 秒真实运行影片（披露时间剪辑）、15 秒短版、三张有
注释的产品截图、标明历史的可访问回放、双语发布文章与社交短稿、一条安装/试用
路径、支持版本/成本/隐私/在线条件 FAQ，以及含预期结果、纠偏输入和恢复步骤的
公开安全样例。随实现准备草稿，再用合格证据替换占位；先讲用户请求、成果和纠偏，
配置细节放进帮助。[Goal 工作区](goal-workspace-surface-v0.zh-CN.md) M1–M2 交付后，
产品截图取自打包页面：页头与指标、按负责人的工作及一个决定、带独立验收状态的已交回
成果；其组合研究始终标明为合成，不能替代。准备发布包不等于已授权对外发帖。

每句发布承诺关联被测包/版本、入口与用户可见结果。“开源”按 LoopX 既有 license
解释；模型、付费额度、第三方连接器与托管设施各有条件。本修订不改变 license，
不发布社交内容、不开通在线服务，也不扩大权限。

### 跨领域指标与验证矩阵

| 维度 | 统一口径 | 最低证据 |
| --- | --- | --- |
| 成果/收敛 | 已验收成果率、目标关闭质量、失效产物重做率；分开无提升、失败和未知 | 独立 verifier/验收 owner；完整失败分母、目标与输入版本 |
| 协作/接续 | 请求采纳延迟、依赖等待、交接后首次有效动作、原路回报达成率、重复受保护效果 | request/work/artifact/receipt lineage；接收方拒绝、来源消失、中断重放及旧 lease 反例 |
| 人的注意力/UX | 首次有效成果时间、每个已验收成果的人工介入/决策次数、阻塞定位时间 | 本地与 Lark 真实旅程；授权边界与未测试入口分别记录 |
| 资源/规模 | host/provider 并发、队列 p50/p95、成功吞吐、tokens/费用/存储、成本/成果 | 区分观测/估算/未知、registered/active；冻结负载、预算、价格来源和样本窗口 |
| 可靠性/安全 | stale/越权拒绝、重复效果、RPO/RTO、恢复时延、隔离/删除结果 | 故障注入 + 隔离真实 backend/host；备份恢复与密钥撤销演练 |
| 工程/采用 | 兼容与升级成功、模块/bridge 简化、复现时间、独立首次/重复使用、支持成本 | 发布 artifact 而非只验源码；公开脱敏案例、可追溯反馈；不凭安装数宣布 PMF |

不预先发明未经测量的性能数字。每个实验/试点开始前，由对应 owner 固定目标阈值、基线、预算、停止条件与证据范围；结果出炉后改变阈值应作为新实验。G4 correctness 要求无重复受保护效果和过期/越权提交，性能/成本阈值另行测量资格化。

## 4. 全部 RFC 的落位与下一步

下表覆盖 header 日期所示的主 RFC inventory，中英镜像合并计数。架构状态仍使用
另行标注的审计基线。它同时记录已接受、局部实现、研究和 Held 方向，不表示全部
立即开工。状态来自 RFC、现有 reference 与重点源码核对；除第 8 节外，未做每个
子系统的完整运行资格。

| RFC | 工作流 | 当前边界 | 下一切片 / 验收要求 |
| --- | --- | --- | --- |
| [完整状态恢复与受控重新激活 v0](complete-state-recovery-v0.zh-CN.md) | S2/S10 | 已接受；备份创建、仅配置的隔离恢复，以及有界 M1 `backup-state verify` + 打包 Settings/Capability Center 只读 File/SQLite 审计（`execution_authority_granted=false`，v0 仍保持 hold）已存在；M2 捕获一致性与 M3 受控重新激活尚不存在 | M2：捕获一致性及字节流／静默 checkpoint 不变量；M3：恢复一个 packaged local 文件／SQLite Goal、继续未完成工作，并记录找回／丢失工作、人工成本、hold、owner 复用及零受保护重复 operation |
| [面向独立验证的 Hook 协同契约（v0）](verifier-hook-co-design-v0.zh-CN.md) | S2/S4/S6/S11 | 已接受；双语 RFC、TypeScript 接口及可执行契约样例已合入（[#9262](https://github.com/loopx-project/loopx/pull/9262)），定义 `VerifiedClose`（`KeepRaw -> FoldToReceipt -> EpochReset`）、树外 Oracle 与 Yardstick 分离及 L0–L2 能力档位；树外 BYOC 领域验证隔离已合入（[#9570](https://github.com/loopx-project/loopx/pull/9570)）；真实 Todo 单元折叠已合入（[#9503](https://github.com/loopx-project/loopx/pull/9503)），需显式启用。默认启用、其他宿主与历史工作集消费者端到端验收仍待验证 | 将运行时 `VerifiedClose` / `task_postcondition` 与折叠门禁收敛至 `VerifiedScopeIdentity` 回执；在实际安装宿主上验收 L0–L2 Hook、缺证/陈旧回执拒绝以及同条件 Stop-Hook 反事实对照 |
| [Verify Tree：面向语义状态机与系统演化的分层验证（v0）](verify-tree-v0.zh-CN.md) | S2/S3/S10 | 已有有界 Turn 结算恢复和局部一致性证据；跨域组合及运行时折叠门禁仍待验收 | P1：一条 typed 边界，再验 ownership/writeback/settlement 故障序列与有条件推进；真实入口及后端证据 |
| [Agent Loop Effect Interpreter](agent-loop-effect-interpreter-v0.zh-CN.md) | S2 | Accepted；核心已实现，继续采用 | P0：复用 effect/recovery，先补 R1 部分提交反例，保持 replan ACK domain-local |
| [Controller / Executor 与统一工作契约](controller-executor-unified-contract-v0.zh-CN.md) | S2/S4/S6/S7/S11 | 仅设计；schema cutover 与双会话未实现 | P1：C1–C9 收敛统一契约、精确差分、角色绑定、共享生命周期与 benchmark/App 采用；独立成果和完整成本先于默认提升 |
| [可回读历史工作集与上下文策略扩展 v0](history-working-set-context-policy-v0.zh-CN.md) | S2/S4/S6/S8/S11 | 已接受；默认关闭（`default-off`）的 Stage-then-Swap EpochReset（`#9213`）、Todo 语义单元折叠（`#9503`，`#9947` 收敛至单一 TS owner）、Agent 提议上下文策略（`#9864`/`#9963`）及来源/续跑/前缀稳定性加固（`#9672`/`#9676`/`#9711`/`#9714`/`#10140`/`#10210`）已合入 `main`；`#8450` 已关闭。异步 LLM 摘要器（`HistorySummaryProvider`）、M3 插件端口、M4 多层摘要及端到端全成本验收尚未实现且暂缓 | 按 `#9852` P1-1 保留并瘦身受 VerifyTree 回执门控的 `KeepRaw -> FoldToReceipt -> EpochReset (Stage-then-Swap)`，与冻结静态前缀 + `<4KB` `TurnDirective` + 分组 `--select`（`#9763`/`#9833`/`#9843`）配合，在任何推广或评估暂缓的 LLM 摘要／插件扩展前先通过 `#9508` M1–M3 双模型微基准验收 |
| [机制收敛与经验复用闭环（v0）](mechanism-convergence-and-learning-loop-v0.zh-CN.md) | S6/S7/S11 | 已接受；部分源码链路关联已存在；C1 / `#9508` / `#9777` 实测记录上下文分页带来 `+11.2%–+40.5%` 墙钟耗时与首 2 小时 `+304.7%` 未命中 token；方法净收益与收敛目标架构仍为**提案**／未验收 | 执行 `#9852` P1-1 KV-Cache 优先 Turn 与 VerifyTree 门控上下文交付，经 `#9508` M1–M3“行为先于效率”双模型套件评估，证明真实反馈采用与可比全预算净提升后再推进校准与学习型分配 |
| [Monorepo 发行拆分与小内核运行时装配（v0）](monorepo-distribution-split-v0.zh-CN.md) | S2/S8/S12 | 设计已接受。主干可构建 Core、Workspace 和部分能力 wheel。拆包元包安装同版本的 [CLI 兼容包](../../../packages/loopx-cli-compat/README.md)。 | 在干净安装中验收选定的包和 CLI 路径。完整 R1 恢复与成本验收、M3 拆包发布、D1–D7 决策继续由 [#5072](https://github.com/loopx-project/loopx/issues/5072) 跟踪。 |
| [TypeScript Control-Plane Migration Direction v0](typescript-control-plane-migration-v0.zh-CN.md) | S2 | Accepted；整笔事务迁移中 | P0/P1：按 `#9852` P0-2 停发机械化 `s1-wave142+` 单函数包装，落地 `#9850` Keep-Alive IPC + WAL SQLite 连接池 + Outbox，整条热路径（`quota should-run`/`status`/`todo`）切为 TS 并硬删 `47` 对 `.py/.ts` 双胞胎；R1–R4 热事务附 T0–T4 caller/删除/成本证据 |
| [Semantic Vocabulary Convergence and Commit-Time Drift Checks (v0)](semantic-vocabulary-convergence-v0.zh-CN.md) | S2 | 已接受；registry/inventory/drift 与后续 typed 切片存在 | P1：按语义角色收敛 vocabulary；盘点真实 producer/consumer；不凭枚举同名合并，schema 改动单独审阅 |
| [LoopX Shared Control-Plane Authority and Pluggable State Providers (v0)](shared-goal-authority-state-provider-v0.zh-CN.md) | S2/S3/S7 | 已接受；store、局部事务和 service admission 基础已存在 | P1→P2：R5 本地 D1–D3（含 P0-2 常驻 `DatabaseSync` WAL 连接池与事务 Outbox）；R6 认证跨 host；真实 backend/soak/恢复资格后才晋升 |
| [Shared Goal Alignment and Governed Amendment Protocol (v0)](shared-goal-alignment-and-governed-amendment-v0.zh-CN.md) | S3 | 已接受；Stage 1/2 与有界本地 root/template commit，通用采纳未闭合 | P1：R4 一个 work-graph amendment class；CAS/lease impact、冲突及丢响应回执 |
| [Goal 契约演化与有界工作上下文 v0](goal-contract-evolution-v0.zh-CN.md) | S3/S5/S6/S7 | 提案；main 的目标修订与只增成果仍分离 | R4/R5 M1：已满 Goal 接收纠正、精确保留、有界完整读取及打包恢复；M2 统一变更／peer 采用；S11、R6/R7 验行为、共享权威及完整成本 |
| [持久化 Goal 成果细化（v0）](goal-outcome-refinement-v0.zh-CN.md) | S1/S3/S5 | 已接受；安装态/模型采用与比较收益仍未资格化 | 跨 Goal 验收与重规划保留累积成果；真实模型采用与 EdgeBench 结果独立验收 |
| [后续设计：重启与实例替换中的 Goal 连续性](goal-immutability-coherence-defense-v0.zh-CN.md) | S2/S3/S10 | 已接受（非规范性延后设计跟踪）；不新增运行时契约 | 相关场景归属 Goal 实例、方向基线、修订与交接 RFC，不另建第二套状态 owner |
| [Goal 实例身份与孤儿状态恢复（v0）](goal-instance-identity-and-orphan-recovery-v0.zh-CN.md) | S2/S3/S4 | 已接受；部分来源会话生命周期与绑定 owner 已实现（`#5389` 配额）；激活、孤儿恢复与产品验收仍处于 hold | 在 R5/#5206 补齐剩余绑定/效果围栏与旧 writer 兼容后，再解除身份激活或孤儿重建的 hold |
| [Goal Direction Baseline (v0)](goal-direction-baseline-v0.zh-CN.md) | S3/S6 | 已接受；只读设计 | P1：合成 fixture 验同 Agent/current revision 的材料阅读；不写 Vision、不自动建 Todo |
| [Goal Artifact Lifecycle Projection (milestone / guard / next-transition) v0](goal-artifact-lifecycle-projection-v0.zh-CN.md) | S3/S5 | 已接受；只读设计 | P1：从现有 typed facts 显示 milestone/guard/next transition；不加流程引擎 |
| [App 会话与可复用的异步工作投递](app-conversation-and-async-inbox-v0.zh-CN.md) | S1/S3/S5 | 已接受；对话入口修复已交付；完整托管/附着 App 旅程未验收 | 在 `#9852` P0-1 单一工作台收敛下验收“App 请求 → 合格负责人推进 → 采纳纠偏 → 恢复 → 原会话回报” |
| [Capable Agent Manager and Semantic Work Handoff (v0)](capable-manager-semantic-handoff-v0.zh-CN.md) | S1/S3 | 已接受；共享请求评估/Core 链接上下文与沙盒关联工作已验证，M1–M4 未完整验收 | P0→P1：R1/R2 真实团队及 R3 验证接收方采用、实际工作与原路回传；接续矩阵及 A1–A20 |
| [管家统一入口——让既有管家同时管住所有会话与 LoopX Goal（v0）](steward-unified-entry-v0.zh-CN.md) | S1/S3/S4/S5 | 已接受；仅**提案**（复用已合入 `#9320` 缓存与 Goal monitor 基础） | 按 `#9852` P0-1/P1-2 在非 Goal 工作台线程、围栏 `session_handoff`、飞书 Topic Lanes 与渐进 Goal 升级中验收 S1–S4 与 A1–A10 |
| [Manager runtime profile v0](manager-runtime-profile-v0.zh-CN.md) | S1/S4 | 已接受；private Codex profile 已有，通用资格未完成 | P0：真实工具/会话/恢复与权限分级；runtime label 不代替资格 |
| [DSH / Pi: L1 Observation and Managed Runtime Selection](harness-selection-dsh-pi-v0.zh-CN.md) | S4 | 持续选型记录；局部 runtime 与 team card 证据 | P0：沿已合格 binding 验 R2；按 harness/model/profile/host 记录资格，不据一次 smoke 统一晋级 |
| [Explicit Todo continuation: Stage A](cross-session-memory-substrate-v0.zh-CN.md) | S3/S6 | Stage A 已交付；文件名不代表通用 memory substrate | P1：R3 复用 prepare/inspect/adopt；同机无 lease 限制保留至新接续路径验收 |
| [Agent Session Execution Modes (v0)](agent-session-execution-modes-v0.zh-CN.md) | S4 | 已接受；attached binding/broker/fence 局部实现 | P0→P2：一个 binding 一个 executor，managed supervision，再做跨 host admission；禁止静默模式切换 |
| [面向单一工作台收敛的 L0 会话与额度底座（v0）](session-and-quota-fabric-v0.zh-CN.md) | S4/S5/S7 | 领域 RFC 已在 [#9890](https://github.com/loopx-project/loopx/pull/9890) 中修订前端方向，目标是以 Workbench 为唯一本地交互宿主。L0 仍保留 Core 的唯一权威、遇缺证拒绝的主机目录、不透明 profile 标识和 Turn/租约围栏。完整 Goal CRUD 与调用方迁移仍待端到端验收 | 保留 L0 不透明额度、SSH 主机目录与 Turn/租约围栏交接不变量，并将前端/守护进程收敛至 `apps/workbench` TS Daemon（`P0-1`）与统一 Token/USD 账本（`P1-2`） |
| [Single-Owner Local Daemon (v0)](single-owner-local-daemon-v0.md) | S4/S10 | 已接受；现有 Desktop ownership repair 不等于 loopxd | P1：收敛至 `apps/workbench` 常驻 TS Daemon（`#9852` P0-1），按 service-profile 唯一 owner/readiness/drain/restart 验最小组合；无第二 scheduler |
| [回滚全程保留所选运行目录 v0](self-update-explicit-runtime-route-v0.zh-CN.md) | S4/S12 | 已接受；#8470 有界回滚路由传递与失败子检查有界 CLI 输出已实现 | P1：安装态回滚验收与隔离回滚、生产存储恢复分开验证 |
| [LoopX Desktop Execution Frontends v0](desktop-execution-frontends-v0.zh-CN.md) | S4/S5 | 已接受；attached/managed/UI 基础存在，统一旅程未完整验收 | P0→P1：收敛至 `apps/workbench` + 薄壳 Tauri（`#9852` P0-1）；本地设置→绑定→团队→修订→恢复→回报，packaged frontend 实测；保留直接 worker 对话 |
| [Goal Channel Collaboration v0](goal-channel-collaboration-v0.zh-CN.md) | S5 | 已接受；Lark vertical 局部已交付 | P1：team card/回报/幂等/受众实测；Goal channel 与 Agent session binding 不混同 |
| [Provider-Neutral Turn-Start Inbox Hook v0](provider-neutral-turn-start-inbox-hook-v0.md) | S3/S8 | 显式配置下已实现 | P0 硬化：有界读→语义 triage→ACK/replay；默认关闭与 provider 私有 cursor 保持 |
| [Provider-Neutral Post-Writeback Capability Hooks v0](provider-neutral-post-writeback-capability-hooks-v0.zh-CN.md) | S3/S8 | 已接受；periodic-report 首个 vertical 已实现 | P1：R3 返回/后继复用 durable intent；hook 失败隔离，不能加入主事务或直接执行 effect |
| [Agent IM, LoopX, And OpenViking Collaboration v0](agent-im-openviking-collaboration-v0.md) | S3/S6/S8 | 已接受；三 owner 集成仍待资格 | P1/P2：IM 投递、LoopX work authority、OV context 分离；断线重放/权限撤销/来源失效 |
| [外部证据研究能力 v0](external-evidence-research-capability-v0.zh-CN.md) | S8/S11 | 已接受；已实现类型化 Core/CLI；[已运行有界 host-method 与公开来源 connector 复用](ledger/external-evidence-research-capability-v0/2026-10-11-host-provider-reuse.zh-CN.md) | P1：沿既有同源投影验收 provider 撤权/失败/恢复、带认证范围与真实 frontend/Lark 送达 |
| [自动执行准入 v0](automatic-execution-admission-v0.zh-CN.md) | S7/S2/S4 | 已接受；本地候选，宿主未推广 | P0：App 调度建议下限优先；M2 原子启动/hook 验收，M3 设置验收 |
| [Per-Goal Usage, Token, and Cost Surfacing v0](goal-usage-token-cost-v0.md) | S7/S5 | 已接受；Codex aggregate/cost 展示已有切片 | P0 观测→P1 多 provider 与 `#9852` P1-2 真实 Token/USD/墙钟硬账本：未知不作零、重复扣费去重、价格来源/时效；usage 不自动授权预算 |
| [Intelligent Review and Dynamic Presentation Surfaces v0](intelligent-review-presentation-surfaces-v0.zh-CN.md) | S5 | 已接受；action/attention 纵切及本地交付链/验收复盘已实现 | P1：跨渠道披露和受治理的修订/结算复盘；本地可见性不代表 G2 通过 |
| [Goal Workspace Surface v0](goal-workspace-surface-v0.zh-CN.md) | S5/S7 | 已接受；在已交付的概览、任务、W1 地图、用量、验收回读与生命周期停止之上的组合提案 | P1：M1 常驻页头与停止回读，以及带规范窗口/覆盖度/未知语义的指标；M2 在收敛后的 `apps/workbench` 界面（`#9852` P0-1）中落地按负责人的工作、全部工作侧栏与共享选中。设为默认前将具体首屏证据放入 PR description；不新增权限、Todo 字段或累计用量 |
| [团队实时工作区 v0](live-team-workspace-v0.zh-CN.md) | S5/S3 | 已接受；有界团队检查与 Goal Chat 对比（`#4828`）已交付；托管非 Chat 回读与空间流式展示仍未资格化 | L1 在打包 UI 完成真实异议→修订→验收→采用闭环，随后验收 L2 两轮协调员推进与 L3 有界展示规模 |
| [Human Attention Wishlist v0](human-attention-wishlist-v0.zh-CN.md) | S5/S11 | 已接受；Held | P3：第二个重复真实需求出现才重开；sidecar 不改变 gate/quota/调度 |
| [Human-confirmed domain operations (v0)](human-confirmed-domain-operations-v0.zh-CN.md) | S8/S9 + R2/R3 | 已接受；规范操作接缝存在，受管原生传输待 owner review | 验收来源上下文与已准入执行者分离、精确用户批准→单次消费→垂域证据→原路返回；自有 Turn/delegation 不等待 Desktop 认证。真实批准/效果/唤醒仍未资格化；金融 provider 保持独立 |
| [Provider 在效果接受点执行授权（v0）](provider-effect-acceptance-v0.zh-CN.md) | S8/S9，S2/S4 支撑 | 已接受设计；尚未接入 runtime，也未准入 provider | M1：controlled provider 与 deterministic revoke/crash/replay conformance；strict production 接线仍需精确 Goal 生命周期、receipt retention 与独立 provider 资格 |
| [Agent 判断与可选独立评估——以 Jev 为候选方案（v0）](optional-semantic-assistance-jev-v0.zh-CN.md) | S6/S11 | 已接受；仅研究**提案**；未确立任何模型资格或自动纠偏收益 | 仅接纳 M0 讨论输入；后续探索沿既有领域 owner、留出校准与完整成本门推进，不新增运行权限 |
| [Research Exploration Control Plane v0](research-exploration-control-plane-v0.zh-CN.md) | S11/S3 | 已接受；M2 composition/successor 局部实现；§11.5 result/adoption 修订为提案 | P1：一条真实 provider result -> 有范围 interpretation -> adopted step/successor，精确 lineage/shared write gate 与 packaged readback；shadow 资格先于 opt-in，保留 composition gap；推断与 M4 portfolio 排序继续 defer |
| [LoopX × LayerFS 复杂工程探索与效果评测 v0](layerfs-engineering-exploration-evaluation-v0.zh-CN.md) | S4/S8/S11 | 提案；无集成或收益声明 | 有界实验：真实环境 fork/handoff/干净导出，然后匹配预热 worktree 与控制策略进行比较；保留现有研究状态/权限 owner，计入完整成本和负结果；不新增优先级或默认值 |
| [面向模型与沙箱双中立的快照与分叉 SPI v0](provider-neutral-sandbox-snapshot-fork-spi-v0.zh-CN.md) | S4/S8/S11 | 提案；含 M0 `replay_runtime` 契约一致性测试切片，未接入真实微虚拟机扩展 | 由默认关闭扩展承载 `pause`/`resume`/`snapshot`/`fork`/`destroy` 原语，保持 LoopX 租约/结算权威外置与 `SandboxFidelityTier -> ReplayFidelity` 映射，先过 M1–M3 实机与对照验收 |
| [Hierarchical Agent Stride Control v0](hierarchical-agent-stride-control-v0.zh-CN.md) | S11/S7 | 已接受；M1 观测及源码层面的 replan 决策接续；自适应策略/恢复接续未资格化 | P2：§7.6 机制/证据范围复盘 -> 真实探针/采用/完整成本；§7.7 同起点接续及恢复验证先于自适应 promotion。保留每 Turn 结算与权限，不按固定小时强制转向、不改变默认 cadence |
| [Target、Yardstick 与 Stride 联合决策 v0](target-yardstick-stride-decisions-v0.zh-CN.md) | S3/S6/S11 | M1 源码路径、#8382 引用测量 canonical 前缀复用与 #8385 有界 Stride Explore/反转投影已存在；#8441/#8461 预算内规划与三阶段学习边界为提案；数值 fidelity、实际采用与匹配收益（$\Delta J(B \mid s_0) > 0$）未资格化 | P1：保持无变化普通 Turn 零仪式感；复用 Stride/Yardstick owner 做[预算内 EdgeBench pilot](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#edgebench-budgeted-planning)，再验完整预算收益；校准/学习型分配随后依证据推进。M2/M3 保留邻域范围化 fidelity、采用和完整效果/成本资格化，先于推广 |
| [Goal-scoped Capability Portfolio v0](goal-scoped-capability-portfolio-v0.zh-CN.md) | S1/S3/S6/S8/S11 | 已接受；只读配置/上下文检查切片 | P1：复用既有 owner 验收纠正→新会话决策，再做按需组合与可测方法演化；不建万能记忆库或第二个启用开关 |
| [Post-Outcome Memory Utility Attribution v0](post-outcome-memory-utility-attribution-v0.zh-CN.md) | S6/S11 | 已接受；Stage 1 verified-outcome 绑定 | P1 只读 reducer→P2 pilot：区分 recalled/applied/utility，归因不自动改 ranking |
| [Obelisk Session Evidence Provider v0](obelisk-session-evidence-provider-v0.zh-CN.md) | S6/S8 | 已接受；可选只读评估 | P2：显式 gap recall、来源与权限可解析、关闭不影响主流程；不当 work authority |
| [Frontier Science Research Program v0](frontier-science-research-program-v0.zh-CN.md) | S11 | 已接受；十轨研究提案 | P2：优先 sequential evidence/continuation/stride；T01–T10 按现有 owner、冻结实验与升降级门槛 |
| [Long-Horizon Harness Benchmark and Research Program v0](long-horizon-harness-benchmark-research-program-v0.zh-CN.md) | S11 | 已接受；活跃六基准研究计划；#8441/#8461 §8.7 预算内规划协议与 #8499 `main` EdgeBench `--worker turn-resume` 单 worker 原唤醒恢复接缝已集成（#8480 为 C1 分支验证；仅 E1/E2 工程接缝，E3/C2 收益未证） | P1 持续：ALE/LHTB/DeepSWE/StartupBench/LoopsBench/WideSearch 原生结果、`#9508` M1–M3 双模型微基准、静默同状态 checkpoint 反事实接续（$\tau_B(s; a, a_0, \pi)$）与全成本 $\Delta J(B \mid s_0)$ 比较；研究环境不进入产品运行面 |
| [Benchmark Study Upload and Dashboard Projection v0](benchmark-study-upload-dashboard-v0.md) | S11/S5 | 已接受；manifest/upload projection 提案 | P2：紧凑 public-safe study→readback，保留 benchmark-native score authority；显式 opt-in upload |
| [Long-Running Agent Reliability Diagnostics and Governed Delivery v0](long-running-agent-reliability-diagnostics-governed-delivery-v0.zh-CN.md) | S10/S13 | 已接受；L1 default-off 原型与 DSH event adapter 存在，P0 未验收 | P1：C0 adapter fidelity/C1 non-interference/overhead；再讨论 L2 advice/L3 governed seams/L4 adoption |

共享权威的[证据 companion](shared-goal-authority-state-provider-v0-evidence.zh-CN.md) 属于 S2/S10 的 backend/soak 资格；[RFC 模板](TEMPLATE.md) 和[索引](README.md) 属于 S12 的维护合同，不作为额外产品能力。未来新增主 RFC 必须补一行，删除/合并必须保留替代指针；历史文件名不能提升交付成熟度。

## 5. 多 LoopX Agent 的架构与协作验收

```mermaid
flowchart TD
  UI[本地前端 / Lark] --> M[持久管家 Agent]
  M --> C[共享请求 / 判断 / 结果]
  C --> K[TS Goal / Todo / lease / quota / effect owner]
  K --> A[已选择的 authority provider]
  K --> H[managed supervisor / attached adapter]
  H --> L[本地 Agent]
  H --> R[云端 Agent]
  L --> K
  R --> K
  K --> C
  C --> O[持久 outbox / 受众投影]
  O --> UI
```

这张图是目标依赖图，不能读作所有接缝已经实现。

| 边界 | Owner / 落位 | 禁止的替代权威 |
| --- | --- | --- |
| 用户意图与共享修订 | alignment RFC 的 Goal intent/amendment owner | 聊天摘要、计划 digest、管家人格或 provider revision 直接批准修订 |
| 计划、依赖、claim、lease、quota、终态 | 既有 typed control-plane bounded contexts | 新增管家 task DB、Python 决策镜像、host-local 工作真相 |
| 请求、接收方判断、结果关系 | 从 `manager_context` 收敛的 collaboration 边界；manager→worker 与 worker→worker 共用 | 用消息 sent 表示 adopted/completed，或复制 Todo 状态机 |
| 进程与会话 | session mode + 实际 host adapter/supervisor | 根据在线 presence 接管；managed/attached 静默切换 |
| 持久化与跨主机准入 | `AuthorityStore` 与所选 provider/service | Agent 直写数据库，或把所有 Goal 状态随意塞入 coordination head |
| 显示与回传 | packaged frontend、Lark adapter、已有 outbox | 前端/Lark 各存一份计划、权限或运行状态 |

本次只修改设计文档，不新增 capability/provider。后续 R1/R3 优先扩展既有 work-items/collaboration owner；runtime profile 复用 `manager_runtime`，执行器选择复用 `steward_executor`，会话生命周期复用既有 controller。云端 provider adapter 若独立分发，归 extension/package；generic registration/lifecycle 才归 `loopx/extensions/`。每个实现 PR 先写 placement rationale。

“管家协调”允许逻辑上的目标分解、优先级建议、委托和综合；`peer_v1` 不禁止这种产品角色，但禁止因角色获得单方写入、抢占或提权。跨多个 Goal 的宏观目标应通过已有 Goal 关系和有范围请求关联；跨 Goal 依赖或汇总验收若缺少 owner，先交付一个有真实 caller 的有界合同，不能先造全局调度 DSL。

主 Agent 可以是已有 attached Agent 或 managed Agent；获授权的 worker 能用同样操作
协调下一层。区分 Agent 创建/复用、会话挂接/启动、通信和工作验收。
[会话 RFC](agent-session-execution-modes-v0.zh-CN.md#reusable-agent-operations-and-continuation-ownership)
拥有通用生命周期与每 binding 唯一续跑 owner；
[前端 RFC](desktop-execution-frontends-v0.zh-CN.md#agent-scoped-bot-ingress-modes)拥有
inbox/queue/steer 投递语义；handoff RFC 拥有接收者采用和分层返回。这些是拟议集成
要求，不是新 runtime、provider 保证或权限默认。

Agent 决定并修订工作图；通用 host 服务负责准入、派送、预算和恢复，不编码业务
phase。先让本地/云端 managed 工作通过同一 governed Turn 合同，同时保留分别
资格化的 native Goal、同会话 driver 路径。整队资源额度不能复制给每个子协调者。

下一轮 R2/R3 集成优先验收一条可复用契约链，而不是增加 coordinator 专用工具：
实际 profile/上下文解析及注册/驻留/活跃读回，由[会话 RFC](agent-session-execution-modes-v0.zh-CN.md#创建时的实际上下文与可恢复驻留)拥有；
独立于创建父子关系的请求身份、请求者可恢复结果，由[交接 RFC](capable-manager-semantic-handoff-v0.zh-CN.md#团队中的请求身份与结果路由)拥有；
独立于唤醒准入的投递意图，由[前端 RFC](desktop-execution-frontends-v0.zh-CN.md#投递意图不决定唤醒策略)拥有。
复用现有 operation、request、ingress 和 outbox owner。先覆盖兄弟请求、多输入合流、
成员中断且无答案、结果提交与通知之间重启，再考虑驻留优化。这些是提议中的验收
细化，不新增运行时保证，不改变 G1–G4 门槛。

### 多个 LoopX Agent 的协作与 handoff 验收

协调对象是各自持有目标、承诺、frontier 与执行绑定的长程 LoopX Agent，不只是管家进程中的临时子任务。管家→worker 与 worker→worker 使用同一协作合同；worker 可以主动求助、提供结果、质疑依赖和提出重规划，无需每次让管家转发。管家负责整体推进与综合，不能成为每条消息或每次状态提交的串行中转站。

| 协作方式 | 持久关系与正确性 | 最小真实验收 / 路线 |
| --- | --- | --- |
| 并行分工后汇合 | 分支工作身份、输入版本、产物/验收引用及 join 条件属于 canonical work graph；消息完成不满足 join | 两个 worker 独立产物进入第三个集成步骤；一个失败时不误报整体成功，互不依赖分支继续。R2/R3 |
| 流水线依赖交接 | A 的已验收结果绑定 B 的输入；B 自行接受或报告缺口；上游修订使相关消费基线失效 | A→B→C 至少两轮推进，B 拒绝不完整产物并向 A 请求补充；不能只演示三条 Todo 同时创建。R2/R3 |
| 同伴求助与独立复核 | 请求/回复关联原工作与期望回报；保留各自已有承诺和受众边界；复核不自动取得提交权 | worker→worker 发起有界求助/复核，拒绝、延期和证据不可读都可回读，管家看到聚合卡点。R3 |
| 执行责任接续 | 语义包与所有权转移分别记录；接收消息不转移 claim/lease。活动工作交接由现有 work/lease owner 决定释放、重获或 fenced transfer | A 中断，B 根据允许转移的工作和持久上下文恢复；旧 A 返回不能重复提交。#4094 仅证明同机无 lease 的窄路径，不能冒充该完整能力。R3/R4/R6 |
| 跨 Goal / 跨 host 协作 | 显式授权的父子目标/请求、产物与回报关系；远端身份、访问和提交经 authority owner 校验 | 本地规划/集成与云端执行共享可验证依赖，断网重放、撤销权限及来源会话消失均不丢失回报义务。R6 |

语义 handoff 的最小信息是目标/请求/工作身份、来源与接收者、意图及输入基线、目的与已作决策、约束/非目标、已完成和剩余工作、可授权解析的产物与证据、验收/回报要求及当前 claim/lease disposition。由已有合同承载这些事实，不能为表中每项新造一个 envelope。只交公共工作摘要，不复制原始 session 数据或私人推理轨迹。请求接收、工作采纳、效果提交、结果验收和答案送达是不同事实，复用各自 owner 的回执及幂等身份；超时不能凭空代表拒绝、失败或接管成功。

R2 的一条依赖必须通过真实 LoopX Agent 间的请求/产物交接完成；这是 P0 小团队退出门槛，不能推迟到百 Agent 阶段。R3 补齐通用 peer 协作、持久返回和恢复迁移；R4/R6 再资格化有 lease 与跨主机转移。所有阶段禁止循环等待无人发现：依赖环、拒绝、超时与失效输入需成为管家可见阻塞，沿已有 replan owner 求解，不能另建全局调度器。前端与 Lark 应显示请求→采纳→工作→产物→验收→回报的关系和当前阻塞，不能只显示 Agent 在线数或消息历史。

下一项可复用的对话检查点以管家为首个接入者，聚焦原始对话：问题得到相称、可读的结果，真实工作事件可查；停止和纠偏作用于正确的 Turn；实质请求到达上下文最合适的活跃 Agent；其评估和有证据的结论返回同一个前端或飞书受众。[展示 RFC §8.8](intelligent-review-presentation-surfaces-v0.zh-CN.md#88-可复用的对话工作界面)拥有共用交互；[管家 RFC §5.14](capable-manager-semantic-handoff-v0.zh-CN.md#514-管家接入可复用的对话工作界面)拥有管家接入与 A21–A24 旅程。沿既有 Chat、session、collaboration、presentation owner 作为 R2/R3 集成推进。候选列表、转圈提示、已排队的收件箱回执均不等于完成 worker 交接；该检查点不降低 R1–R3 或 G1 门槛。

### 注意力成本验收：创建、接入、协作、看懂

[公开安全的 golden-query 集](../../product/use-cases/steward/golden-queries.md)是下一阶段产品验收目标，不是当前支持声明。用户只表达简短目标和纠偏，无需自己找 Agent ID、重述已知约束、催办和搬运结果。保留有价值的学习、主动判断、必要批准，以及与长期负责人的直接讨论；这些不算应该消除的注意力成本。

P0 从入口开始：创建请求发出后不能消失；创建 Goal、接入已有 Agent、按授权建立新执行者，都要有可观察结果。随后把 R3/M2/M3 意图分发与 R2 实际采用并列验收：找到合适负责人、真实执行、使用精确版本产物、独立验收、综合结果返回原对话。注册不等于有效执行绑定；目录缺一行不等于没有合适负责人。应先做范围内的发现和可恢复操作，再向用户索要确实缺失的信息。主人私有管家默认广泛发现本机已登记资源与已授权接入来源；委派名单窄、缺活跃绑定或首屏条数受限，不能隐藏原本可见的负责人。发现、受众证据读取、委派和执行就绪分别判断，具体规则归[管家 §5.5](capable-manager-semantic-handoff-v0.zh-CN.md#55-职责发现与接收方重规划)。

P0 首批是负责人路由和真实 2–3-worker 协调：两轮并行汇合、同伴求助、分歧处理、独立复核、工程交付给研究采用，伴随入口检查、纠偏、中断和恢复。P1 做材料分发、决策摘要、依赖重排、合格混合模型分配和约束复用；P2 在真实结果可理解后扩展规模和宣传表现力。可读结果、真实活动和 scoped controls 服务于同一 P0 旅程，不再要求先打磨完所有展示渠道才能尝试路由。必要的 R1/TS 事务修复保留 owner，但整条旅程不等待全面迁移或新的可选记忆设施。

验收集在运行前冻结成对基线/候选任务、结果与注意力指标、反例和逐入口证据；所有真实运行初始都未验收。沿用 R/G/M/A 编号和 canonical Todo，不另建路线图、调度器或成绩账本。发布主张依据实际结果，不能以规划或前置 PR 合并代替。

### 创建与小团队交付中的 Goal 生命周期

R1–R3/G1 通过既有 [golden-query 生命周期变体](../../product/use-cases/steward/golden-queries.md#goal-lifetime-creation-collaboration-and-recovery)
接入 [Goal-instance RFC 的产品集成路径](goal-instance-identity-and-orphan-recovery-v0.zh-CN.md#通过既有-roadmap-旅程接入产品)。
优先将 GQ01/02 的创建与 Agent 复用、GQ05/11/12 的依赖交付与复核、GQ08/09 的
纠偏/停止/恢复串成一条小团队旅程。区分同一 Goal 的正常继续和明确退役后的同名重建；
注册 Agent、host session/执行代次、工作尝试仍是独立身份。旧工作不能结算继任者的
额度、完成其工作或进入其已验收汇总；当前工作和无关工作仍须推进并返回发起会话。

R5 生命周期/恢复交付继续归 #5206；R1–R3 保留入口、接收方采用、独立验收和返回。
#5389 资格化 quota owner，不代表整条旅程完成。普通试点使用已支持 profile；隔离的
重建变体须满足所选 profile 的 M2/M3 门槛，涉及恢复时还需 M4。保留 activation 与
`execution_authority: false` hold。P1 增加 GQ15 预算分配及创建/接入时的孤儿恢复；
P2 增加 GQ16 的认证跨主机恢复。先做 packaged App 与独立 CLI 回读，Lark 单独资格化。
这些细化既有验收，不新增 roadmap 里程碑，也不把前置 PR 合并记为产品完成。

## 6. 核心交付路径：R1–R7 执行卡

| 卡 | 优先级 / 可验收结果 | 硬前置 | 可同时推进但无需等待 |
| --- | --- | --- | --- |
| R1 | P0：确认内容与工作落盘一致，失败/重试可恢复 | 当前 main + F1–F4 回归 | TS 其余事务、provider 晋升 |
| R2 | P0：一个管家驱动 2–3 个已绑定 managed worker 完成连续工作 | R1；选定 runtime/profile 的真实资格 | 通用 collaboration 全迁移、PostgreSQL |
| R3 | P0：在已支持路径跑通合格负责人→真实执行→原请求回传；P1：通用迁移和更广恢复 | 现有 inbox/outbox 与合格 runtime；通用 producer 依赖事务迁移 | 与 R1/R2 先交付真实旅程，不等待所有传输和存储迁移 |
| R4 | P1：共享意图/工作基线与受治理修订形成闭环 | alignment Stage 1/2、相关 TS 事务 | 不阻塞不改变共享意图的 R1–R3 |
| R5 | P1：本地 durable authority + 长程存储资格 | T0–T3 受影响事务、D1/D2/D3 | 与 R1–R4 同期准备，不把全部 TS 重写设为前置 |
| R6 | P2：本地与云端使用同一权威、可恢复执行 | R2/R3；所选 shared profile、认证服务与相关 R4 合同 | PostgreSQL service 工程可早做；不得提前晋升 |
| R7 | P2：分级扩到 10 / 30 / 100+，有容量和恢复证据 | 对应规模的 R1–R6 闭合 | 分页/性能诊断可早做，不以大 prompt 或提高 cap 代替设计 |

这些优先级是产品推进次序，不改变现有 Goal 的运行 quota，也不授权启动实验或云端资源。安全的本地小团队使用已支持的 authority profile，无需等待新 provider；改变 profile 或保留策略时，原有真实 backend、soak 与显式晋升条件继续是硬门槛。

### R1：可靠的团队计划提交

- **要求的连续性：** selected work 只是当前焦点，不能替代整个 Goal 的未完成要求。共享 interaction contract 先投影 Goal 原文、已启用的结构化验收和精确 Todo 详情读取，普通 heartbeat 与 TurnEnvelope 在 plan→selection→Turn→host 消费同一清单；再由 R4 将结构化验收条件关联到持久、版本化的要求。摘要、局部工作成功或非空证据引用均不能证明完整目标交付。
- **真实入口与 owner：** `ChatActionService`、受治理 proposal、canonical Todo writer，以及前端的确认/回读；Lark 有对应入口时使用同一服务。
- **先复现：** F1–F4；另外覆盖相同 text 的不同 lane、已有 Todo 在 retry 前完成/修改、两个确认并发、receipt 写入后响应丢失。
- **最小完整修改：** 对计划字段逐个明确是执行约束、持久验收引用还是 advisory。priority 通过现有 Todo 合同保留；quota/stop 只能消费已有 policy owner，未支持的强制项须在确认前报不支持，不能只存一份 JSON。保留 lane→Todo→acceptance 的关系。
- **事务要求：** 基线绑定相关 Goal/授权/工作事实，在 commit 时复验；不能只 hash 整个 registry。选用已有可支持的整笔事务，或有逐 lane 身份/receipt、持久恢复游标及执行屏障的可恢复流程，明确原子性边界。不能因 API 名字叫 settle 就声称原子。复用 Effect recovery，不建第二 scheduler。
- **退出：** 独立回读证明承诺保留；all-gap/partial/stale/rejected/committed 区分；中断后恢复不复制、不扩大工作，原接收界面显示精确结果。新增独立语义反例，不能只断言一行存在。
- **回滚：** 停新计划 producer，保留可读旧预览/receipt 及未完成对账；不删除已经形成的工作。

**恢复检查点（2026-09-24）：** 已启用验收的缺失关联与过期关联统一进入 Agent 范围的
有界重规划；精确阻塞检查点不会被拥挤的 vision 展示挤掉，重规划不再同时选择候选观察任务。
所有者绑定与完成时的新鲜验证仍然必需。这修复 R1/S2/S3 的持续运行路径，不代表 R4 通用
意图保持 amendment 或 provider 晋升。真实 File/SQLite CLI 回归覆盖恢复准入与继续拒绝
未绑定任务完成。

### R2：小团队持续执行

**产品职责。** 管家负责所有者跨项目的上下文、取舍和注意力；项目 coordinator 是
对有范围目标、实质调查与综合负责的普通注册 Agent。成员可以用同一操作协调更小
范围的工作。本地 Goal Chat 复用范围内证据、语义交接和原对话返回；显式开启
[LoopX 模式](../../reference/goal-chat-continuation.md)后支持原生持续推进、授权成员
委派和暂停恢复，普通对话不隐式启动 worker。见[共用能力、本地路径与实施顺序](../../reference/project-coordination.md)。
这一进展补齐 R3 本地入口，不关闭 R2/G1，也不新增 Lark 资格声明。

- **入口与 owner：** 现有 session binding、Turn driver、quota/scheduler、manager runtime 配置；复用已有设置 editor，不新建 profile。
- **交付：** 区分 registered、可接收请求、已绑定、可启动、正在执行和阻塞；计划 ready 不能暗示正在工作。对已授权且具备资格的 managed binding，沿现有 launch/supervision 路径启动下一有界 Turn。attached host 继续由其原 host 驱动。
- **资格：** 用真实选定 runtime 执行至少两轮“取工作→产物→独立验证→settle→下一工作”，中断并重启一个 worker，另一个保持推进；验证旧执行器返回时的 fence、取消及停止后不再启动。DSH 单段 read-only Chat 与 Codex `trusted_owner` 分别验收，不互借资格。
- **退出：** 2–3 worker、一个依赖、一个故障、一个方向补充；Agent 自主选择和修订委派，无人工 phase 输入或结果转发。经 packaged frontend 查看，同一状态能从 CLI 读回；Lark 的授权入口能读到对应受众可见反馈。无 Lark 实测则该入口标为未验收。
- **回滚：** 停止新增 admission，drain 已接受工作并保留绑定/receipt；不能借 attached fallback 保持“在线”。

**可选混合团队 Turn 切片（Ark 适配器已退役）。** 历史上的 Ark 适配器（已从 `main`
移除）曾与 DSH 复用既有 Turn 边界。[通用本地委派接口](../../reference/local-delegation.md)
组合已有 peer 请求、采用、返回、显式执行绑定及已合并 TS 验收 owner，替换示例专用
委派逻辑。主协调员与普通成员使用同一授权合同；未启用执行配置的 stdio 服务保持
原有五个非执行工具。文件形式的 provider 配置缩短启动参数，不改变默认执行器。

owner 所选验收范围外的独立工作，现可通过同一 TS 校验计划使用规范 Todo 显式声明的
完成校验。范围内仍须具备当前 owner 关联，且所有适用校验都须通过。成员完成保留
Goal active，再仅恢复原 Turn 的结算，不声明 terminal no-follow-up。File/SQLite CLI
及本地 host 回归只验收该边界，不代表真实模型投研、请求方综合或 Lark 等价；不激活
任何 binding grant 或 provider。

[合成投研示例](../../../examples/managed-research-team/README.md)在历史上曾由本地主 Agent
组织两个 DSH 和两个 Ark 成员（云端核验员采用本地分析，另一 Ark 成员继续委派
DSH 后向本地主 Agent 返回；将 Ark Managed Agent 从 `main` 移除后，
`main` 上的示例现以 `--team-size LUNA DSH` 通过本地 `codex` worker
运行云端槽位）。五个稳定预授权任务一次绑定精确验收；Turn
验证与普通 Todo 完成入口分别执行当前 pinned 检查，accepted 返回读 canonical 完成状态
及精确产物。问题与委派顺序由模型决定，总体 Goal 保持 active。

持久操作 ID 与既有 Turn journal 支持来源会话消失后的结果接回。在历史上已归档的 Ark
适配器中，曾实测在输入 ACK 后杀掉本地 worker/Turn/provider 进程组，再以原
Session/输入恢复到 canonical 完成；观察到云端等待本地工具，且自有资源清理已确认。
不明的创建、输入 ACK 或工具副作用仍须核对；该适配器重连时不重发任务、不重置原执行期限。
这是本地可信宿主底座，不代表 G1/G3 完成。长期 attached 会话、通用 Agent 创建、动态
受治理工作派生、完整 inbox/queue/steer、认证远端权威与 packaged frontend/Lark
配套仍归 R2/R3/R4/R6；不晋升已有 Goal。

该隔离示例在历史上也曾支持 `--team-size LUNA DSH ARK`（现 `main` 上为
`--team-size LUNA DSH`）：独立 Luna max Turn 分析原始财报，DSH 采用已验收分析并
处理修订，Ark 成员则曾采用已验收的修订证据。准备阶段复用机器凭证，仅生成 Goal 范围的
执行绑定；DSH 协调员沿用同一委派服务，最终必须采用每位成员的产物。这消除了合成验收场景中
手工修改成员配置的步骤，尚未关闭 release 缺口：真实公开资料投研、可视化启动、原对话返回和
成员停止/恢复，需要一起验证后才能宣传一键投研 showcase。

有 shell 能力的原 coordinator 可通过 `delegation list/operations/start/read/wait/resume` 调用已有执行 owner，无需替换会话。`operations` 从自身持久记录找回上下文丢失前的工作，重新核验 accepted，保留不可用分支与分页；已启用的 MCP 和新挂载工具的 Goal Chat 共用该读模型；已有原生线程恢复时保留原工具 schema。读取不启动工作，也不把展示列表当整体 readiness。合成示例 `prepare` 仍只准备隔离绑定。Codex binding 现可将精确 model/reasoning effort 送入独立且可续接的 Turn Session，并由同一 preflight/规划投影读回；这与父执行内部的原生临时 child profile 分开。下一步先将实际执行/验收事实接入已有 R2 readiness，再沿现有注册及 runtime 配置扩展经授权的身份创建，并验证原请求返回与主力继续推进。无人值守唤醒、完整跨宿主 inbox/queue/steer 和 Lark 等价仍分别验收，不因 profile 参数接通而晋升 G1/G3。

本地 Goal 对话现可按需读取该持久目录，并按绑定调用实际 Turn dry-run 与所选
executor/profile 检查启动条件。任务准入、当前 pinned 验收绑定、运行时可用性分开
表达；未探测的通用/云端运行时保留未知。CLI、已启用 MCP 和新 Chat 工具共用此
检查，不新增状态账本，也不启动执行。

[#6163](https://github.com/loopx-project/loopx/pull/6163) 拟交付 S2/S7/S10
PR 依赖观察切片：既有 opt-in heartbeat prequota 不依赖 open review 队列成员，
Todo 类型化 owner 从完整保留的事实选择精确未完成等待及持久核验节奏。恢复回读
在展示裁剪前复用同一源，历史增长和重启保留原合并证明，不清要求、不改认领、
lease 或状态。真实 File/SQLite CLI 的增长／重启及仓库／失败负例只验收本批；
安装态 host 采用、TurnEnvelope 核验分别跟踪，不关闭 legacy 退役或 authority
持续运行资格。参见
[Todo 回读](../../reference/todo-continuation-readback.md#pr-dependency-observation--pr-依赖观察)。

[#5283](https://github.com/loopx-project/loopx/pull/5283) 是拟交付的 S2/S10
只读预检成本切片：摘要与继承验证共用既有 TS owner 请求，空继承行跳过传输；
读模型与写适配器分离，未选中的报告、Lark、扩展及 Host 路由延迟加载。兼容导出
保持原 owner 对象身份，完整源事实、计数、排序与当前验收仍是权威。
只有长驻 MCP 服务复用由既有 TS Host 监督的私有只读 Python CLI worker，每次
重新进入原 CLI/Turn owner 并新读权限与 validator；CLI 与 Goal Chat HTTP 保留
fresh subprocess，执行、恢复和写入沿用原租约传输。固定 workspace/registry/
runtime/Goal/Agent/Todo 分区、源码/环境失效、单次 60 秒、最多 128 次、空闲 30 秒
及总寿命 5 分钟形成边界。确认正常退役且请求尚未接收时，才可在原截止时间内换一次
worker；已接收请求失败或清理不确定不允许重放。源码元数据仍完整新读，目录条目
遍历只减少调用方 IO，不缓存权限或结果。Git 根目录只在同次新鲜观测内复用。
投影发现仍拒绝歧义镜像，不选择机器默认、不迁移状态。

按既定[调用路径标准](../../reference/local-delegation.md#preview-performance-qualification--预检性能验收)
保留全部原功能案例，核对完整结果相等、fixture 未变及每个 File/SQLite provider
六组交替配对。旧失败保持失败：`b7cb2dc3` 的 File 冷读最大值新增超过 1 秒，虽热读、
序列净节省及 SQLite 已通过。本次还修复了已复现的空闲/寿命退役竞争，最终头须
独立验收；导入/RPC 减少或单次加速不算验收。确切头及当前结果由 PR 验证记录维护。
R2 持续运行、真实调用方采用、冷 CLI/p95 与 provider 准入仍是独立开放验收；
此 PR 不代表 Python 规划退役或机器默认切换。

English:
[PR #6163](https://github.com/loopx-project/loopx/pull/6163) proposes the
S2/S7/S10 PR dependency observation slice in the existing opt-in heartbeat
prequota path, independent of open review-queue membership. The Todo typed owner
selects exact unfinished waits and durable polling cadence from complete
retained facts. Resume readback shares that source before display compaction,
retaining the original merge proof through history growth and restart without
clearing requirements or changing claims, leases or status. Real File/SQLite
CLI growth/restart and repository/failure negatives qualify this bounded slice;
installed host adoption and TurnEnvelope polling remain distinct. It does not
close legacy retirement or sustained authority qualification. See
[Todo readback](../../reference/todo-continuation-readback.md#pr-dependency-observation--pr-依赖观察).

[PR #5283](https://github.com/loopx-project/loopx/pull/5283) is the proposed
S2/S10 read-preview cost slice. Summary and succession validation share the
existing TS owner request; empty succession skips transport. Read models are
isolated from mutation adapters, and unselected report, Lark, extension and Host
routes load lazily. Compatibility exports retain the original owner objects;
complete provider facts, counts, ordering and acceptance remain authoritative.
Only the long-lived MCP service reuses a private read-only Python CLI worker,
under the existing TS Host supervisor. Each request re-enters the original
CLI/Turn owner with fresh authority and validation reads. CLI and Goal Chat HTTP
retain fresh subprocesses; execution, resume and mutations keep their existing
leased transport. Fixed workspace/registry/runtime/Goal/Agent/Todo partitions,
source/environment invalidation, 60-second requests, 128 requests, 30-second idle
and five-minute lifetime limits bound the worker. A confirmed ordinary retirement
can replace the worker for an unaccepted request within the original deadline;
accepted-request failures and uncertain cleanup never permit replay. Source
metadata remains complete and fresh; directory-entry traversal reduces caller
IO without caching authority or results. Git-root reuse is confined to a single
fresh observation. Projection discovery still rejects ambiguous mirrors and
never selects a machine default or migrates state.

Qualification follows the frozen
[caller-path protocol](../../reference/local-delegation.md#preview-performance-qualification--预检性能验收),
with all original functional cases, exact complete-result parity, unchanged
fixtures and six alternating pairs per File/SQLite provider. Historical failed
experiments remain failed: at `b7cb2dc3`, File's added cold maximum exceeded the
one-second allowance, although warm/sequence savings and SQLite passed. The
current repair also closes reproduced idle/lifetime retirement races. Its final
head needs independent qualification; fewer imports/RPCs or one fast sample are
not acceptance. Current results and exact head belong in the PR's validation
record. Sustained R2, real caller adoption, cold-CLI/p95 qualification and provider
admission remain separate open acceptances; this PR does not retire Python
planning or establish a machine default.

同一 owner 本地面板可打开当前核验产物正文、版本及来源标识，向原协调员收件箱
反馈，并显示协调员暂停的实际范围。读取失效时清除旧内容；投递不等于应用、验收
不等于请求方采用、暂停协调员不等于停止成员。可选的类型化输入现可绑定回应、修订、
使用所针对的已验收版本；请求方显式采用记录绑定使用该输入的后续已验收结果。面板
可沿关系打开两端产物；版本或验收失效即撤下当前有效证据。领域 validator 仍负责
实际依赖使用及结论正确性。文件/SQLite 与打包浏览器验证不构成真实模型纠偏场景
验收；包含独立异议和有效综合结论的 L1 仍未通过。
这只验收本地执行事实的读回；计划分配回执
整合、通用创建、远端探针、两轮持续协作及 Lark 等价仍由原 owner 继续推进。
对于托管非 Chat 工作，[PR #4978](https://github.com/loopx-project/loopx/pull/4978)
已合入已验收、精确版本的 Goal 成果回读：canonical Todo 完成时绑定本地报告字节，
CLI 重新核验，打包 Goal「文件」读取按 Goal 限定的本机回环投影。
[团队实时工作区 RFC](live-team-workspace-v0.zh-CN.md) 定义产出到读取的边界。
该合入证明报告读回边界，不证明完整意图路由、请求方采用或恢复旅程。

托管结果读回将当前已验收的 Todo 报告绑定到 canonical 完成事实和精确摘要。
Goal 成果页可打开正文；原管家对话仅在已确认团队计划的回执明确包含该 Todo，
且恰好有一份匹配报告时显示。多份报告留在 Goal 内供选择；失败、过期或跨 Goal
读回会撤下正文。这证明报告返回，不证明请求方采用或最终综合答案。要验收一键
投研旅程，原协调员还须在真实执行中继续推进并显式采用已验收结果。

**团队现场是 S5 核心产品目标。** [团队实时工作区 RFC](live-team-workspace-v0.zh-CN.md)
融合精确指挥台与空间研究工作室：展示产物交换、有来源的分歧、结论修订、回放与
语义缩放。它复用既有 owner，不建立第二套编排。下一完整前端切片在打包工作区
呈现一次真实异议→修订→独立验收→请求方采用，提供可检查证据、干预 / 停止
反馈、独立 CLI 回读与真实降级状态；随后按上述标准验收原投研 coordinator 的两轮真实协作。既有 runtime
准入 / provider 修复保留原 owner；合成场景不能充当 readiness 证据。展示负载
10→30→100 在测前冻结渲染 / 注意力预算，和 R7 实际并发分开资格化。当前为设计
提案，不晋升 G1 或默认首屏。

### R3：语义请求与自动回报

**同回合多接收者边界。** 一个 Chat Turn 可通过已有 inbox/return owner 投递逐接收者
简报。单对象继续兼容；数组保留各 Goal/Agent 的独立授权、重放身份、失败与结论
读回。部分投递或一方返回不能证明整项请求完成；不新增团队分配或调度器。验收
跨 Goal 的部分撤权、重启/重放、乱序返回与打包原对话卡片；真实模型的语义选路、
安装态 App 与 Lark provider 投递仍须分别取证。

**交互任务寿命 checkpoint。** 普通 Codex/ACP Chat 不再设置隐式总时长截止，
既有无活动/启动检测与停止仍有效。已接收排队输入默认不设 TTL；显式期限、
队列容量、来源校验和有界 managed-host segment 仍由原 owner 负责。
合成长活动、显式期限、无活动、排队与服务配置回归只验收此切片。
保留安装态既有设置及不可变旧失败；实际启用与核对效果后的原超时请求恢复
仍是独立验收，不据此推断已重放。

**S1/S5 注意力 checkpoint。** 本地管家/Goal Turn 无须 Lark 连接，即收到 canonical
阻塞与具体用户请求。共用 TS 读模型合成同一 Todo 的阻塞/决策；正文 adapter 和
阻塞收集服务本地与外部投递。这闭合 Turn preparation 的证据缺口；已有外发使用
配置的 restricted 管家生成，复用保存正文的重试与同阻塞版本覆盖，不关闭本地主动
呈现或 G1/G2。Presentation Stage 2 与 [Goal Channel 合同](goal-channel-collaboration-v0.zh-CN.md#本地管家接收与可选-channel-投递)
继续承接实质变化 admission、既有预算内唤醒、语义汇总、已呈现/已读/恢复回执及
独立授权的 sink 投递。宣称自动智能通知前，在原打包对话验收无 Channel 的阻塞、
安全回退、用户决定与恢复旅程。

- **Owner：** 管家 RFC M2/M3；从已有 `manager_context` request/tracking/return 迁移到单一 typed collaboration 事务，纳入 #4094 adapter。
- **交付：** 交接保存目的、决策、约束、证据引用和期望回报；receiver 读取后自行 adopt/defer/reject/replan。用独立事实表示 accepted work、result committed、answer delivered；从已有 outbox 自动回传。
- **退出：** manager→worker 和 worker→worker 两个真实 caller，补充消息、来源会话消失、超长答案、重复回调、发送成功但 ACK 丢失及传输重启；同一结果在 CLI、packaged frontend、Lark 回读一致且受众隔离。普通已授权工作不增加第二次人工确认。
- **迁移/回滚：** characterization 先行，记录旧 writer/reader 映射与删除收益；关新 producer 后可 drain 旧请求。不要同时保留两份可写生命周期。

App 纠偏复用共享 TS 客户端缓存，在切换视图和刷新时保留追加指令与 ingress 身份；
恢复不自动派发，终止回合不能继承新回合的目标。共享对话排序把原请求放在进行中的
工作之前，即使持久受理时间稍晚；已接收的纠偏保留会话身份与创建时间。打包恢复、
存储不可用、共存草稿及真实 Chat ingress/store 回归仅为有界证据；真实接收者采用、
安装后读回与 Lark 纠偏仍须完成 R3 验收。

R3 还需验证 handoff RFC 的分层 A6/A8/A13 扩展：普通 managed worker 请求、验证并
综合另一 peer 的产物后再返回主 Agent；各层复用相同 request/work owner。入口
fixture 在未决工具、取消、迟到结果下区分 inbox 收件、后续 queue 工作和已采用
steer；传输成功不关闭请求。复用现有 R2/R3 后继，不另开平行团队编排项目。

R3 入口验收也覆盖显式配置的管家群内无需 @ 的普通用户消息。触发语义由共享
TS 对话准入规则负责；Lark 提供消息身份，现有收件箱负责去重和回传。App 设置
按连接选择并回读触发方式。外部渠道的工具权限、发信人绑定的委派授权仍需单独
验收；收到请求不代表已经具备执行授权。

R2/R3 的回答可读性复用同一条自适应写作指导，覆盖普通项目 Chat、管家上下文和
协作返回工具。减少例行协议噪声，但保留用户要求的实质内容，也不评判验收是否
完成；长期执行、steer 和原渠道返回仍须单独资格化。私聊 Markdown 已归现有
Lark 传输 owner，本切片不再重复修改它。

### R4：共享目标对齐与演化

- **当前工作与完整义务：** 遵循 [alignment RFC §3.7](shared-goal-alignment-and-governed-amendment-v0.zh-CN.md#37-当前工作与-goal-要求)。跨重规划、压缩、重启和 Agent 交接保留 criterion 身份与覆盖关系；只有授权且留痕的 amendment 可改变承诺。经 R5 复用既有 Goal acceptance 与 Todo owner。全局收口前验证证据内容、范围和时效，局部 `no_followup` 不足以结清目标。共享 Goal/当前任务读取前置之外的部分仍未完成；模型实际采用的资格归 S11。
- **成果连续性切片：** [默认细化与自查](goal-outcome-refinement-v0.zh-CN.md) 保留原始意图和累计要求，复用内联工作上下文，把有变化的证据合并进正常写回。未覆盖要求进入现有 replan，局部自查不改变根目标停止／预算权威。Rebase 后的基础组合验收／ACK 兼容、已配置检查、累计成果与未覆盖成果重规划；外部 worker 尝试去重及 Explore 方法选择仍由各自 owner 负责。只增式 File／SQLite 与打包 UI 验证，同 S11 模型采用及匹配 EdgeBench 收益分开记录；这里不发起实验。
- **执行目标过期：** [owner 修订与逐 Agent 采用](goal-outcome-refinement-v0.zh-CN.md#current-operating-objective) 复用 Goal update 和验收传输，由 Agent 准备、owner 应用。Canonical 上下文优先于旧文件展示；各 Agent 在新执行前独立对齐，在途恢复保留。原始承诺及受保护修改权限不变。脚本 CLI／原生工具和真实存储验证不代表模型识别能力、已安装宿主或线上协作已验收。
- **统一契约演化：** [Goal 契约演化](goal-contract-evolution-v0.zh-CN.md)在既有 R4 权威下统一当前目标与要求变更，保留精确历史、受治理替换／撤回、受影响 peer 采用，并衔接 R5 索引存储。M1 须让已满 Goal 通过 CLI／原生工具和打包 App 恢复路径保留新纠正；M2 验证关联变更及 peer 返回；S11 测自然触发识别和后续成果。它是提案，不提高上限、不增权威，也不因工具存在就声称模型会用。
- **Owner：** alignment RFC Stage 3–5；TS Goal/work-graph owner。
- **先收口：** `intent_basis` 仅是现有 source-facts digest；保留兼容 reader，真正引入 intent revision 时单独版本化并盘点 producer/reader。不得改名后假装历史回执拥有新语义。
- **交付次序：** 明确 root intent/permissions/acceptance/stop 的 authority；先做保持 intent 的一个 work-graph commit class。普通 Todo 编辑仍走现有 owner，不能给每次 add 强加 amendment 流程。跨共享承诺修改才消费有范围 policy、必要的 verifier、精确 CAS 与 lease-impact disposition。
- **退出：** 两个 peer 在同基线竞争最多一个冲突提交成功；响应丢失返回原 receipt；已租用工作明确继续/重基/停止；所有受影响 frontier 更新或被 gate。扩张权限拒绝；无关 peer 继续，不等待全员投票。
- **回滚：** 停该 commit class，新 proposal 保留且不产生 effect；不恢复旧 revision 或放松 fence。

### R5：TS 收敛与本地持久化

L2/L5 终结检查点：Agent 完成、Monitor 停止现使用绑定来源的 TS 验证与 canonical
回执/显示恢复；真实 provider 的混合图反例覆盖并发变化和响应丢失。
[范围及剩余边界](../../reference/canonical-terminal-review.zh-CN.md)，不据此结清 R5 或 D1–D3。

L3 检查点：独立领取/接管、原子 claim 准入与维护共用 typed lease facts/rules 和 provider opening；原领取重试校验当前执行 proof，真实 CLI 完成可恢复缺失 Markdown 展示。覆盖完整 scope 冲突、进程中断及 File/SQLite/PostgreSQL 只读演练。[剩余 executor 与集成边界](../../reference/canonical-lease-renew.md)；R5、D2/D3 和默认化资格仍未完成。

- **Owner：** TS RFC T0–T4、shared-authority D1–D3；保留两套编号及原门禁，并与 `#9852` P0-2 传输与存储底座收敛对齐。
- **选择规则与传输/存储收敛（`#9852` P0-2）：** **立即停止**机械化的 `s1-wave142+` 单函数 `effect_runtime_request_scope()` 微包装（顶层 CLI 分发器已在 [#9850](https://github.com/loopx-project/loopx/pull/9850) 覆盖 `effect_runtime_request_scope`）。通过五步收敛传输与持久化：(1) Keep-Alive TCP 持久连接池（`#9850`），(2) wheel 构建期不可变指纹以消灭冷启全树 `scandir`，(3) 常驻 `DatabaseSync` WAL SQLite 连接池（消除 `openSelectedLocal` 双开并拆除 30 秒外层用户态 `O_EXCL` 锁），(4) 规范化关系表 + 事务 **Outbox**（将 `ACTIVE_GOAL_STATE.md` 改为异步非阻塞投影，收口分散 JSON/JSONL 至单一 ACID 事务并退役 `shadow_lock_host.py`），以及 (5) 整条热路径 TS 化（`quota should-run`、`status`、`todo`）并在同 PR 硬删 `47` 对 `.py/.ts` 双胞胎。每次切换按 Verify Tree Loop 3 约束（先守住 Typecheck/`mypy` 棘轮、TLA+/TLC、Lean 4 与真实 File/SQLite 回放不变量，再证明延迟/成本/删减收益）。停止按单字段增加 Python→TS RPC；不重建已合入的 Todo update。
- **交付：** 用已选本地 profile 验证完整来源读取、单向异步/非阻塞 Markdown 投影、event/receipt 保留、重启恢复、容量与长期成本；source 失败不能回退 legacy。R1 不能把大计划正文塞入 coordination head。
- **退出：** 按 shared-authority 7.2 分别决定有界改动、可回退自愿 cohort、发布默认值，各自在适用范围具备真实 CLI/backend、独立基线、负例和恢复证据。正式 D2 保留适用容量及至少十日证据，cohort 不必等该证书。D3 保留明确切换权限。本计划没有启动 soak 或晋升 provider。
- **回滚：** 按已审阅的 fenced export/import 和 schema-aware downgrade，不能靠替换二进制恢复旧写权威。

<a id="post-6396-delivery-plan"></a>

#### 合入后的交付顺序（2026-10-16）

[#6396](https://github.com/loopx-project/loopx/pull/6396) 已在 `a4483aaec` 落地 2.0
普通 Markdown writer 与 live legacy 执行截止，最终 PR head `404433aee` 完整 tree
相同。保留 Duang 的贡献与已吸收补缺。这关闭该实现家族，不等于 R5、安装 cohort
或发布默认资格完成。[证据记录](https://github.com/loopx-project/loopx/pull/6396#issuecomment-6208115093)
将早期已执行源码与尚未执行的最终组合分开；下方具名源码检查点不能再次派生已完成
writer 工作。

| 既有里程碑／优先级 | 下一独立可评审结果 | 验收与后续 |
| --- | --- | --- |
| Agent 协助 2.0 原地升级 · P0 有界打磨 | 在同一安装／项目中，复用已有安装更新、备份、authority 格式升级／导入和所有权策略原子能力，配合可复制 prompt 升级现有 1.x 工作 | 按[原地升级路径](complete-state-recovery-v0.zh-CN.md#in-place-major-upgrade)验证原路由、完整活动／归档记录、配置和原 receipts 保留，并继续原工作；覆盖相关拒绝与原 operation 恢复，保持有效显式 provider/policy。不要求跨机搬迁、会话转移或专用 executor/UI；M2/M3 灾难恢复、D2 与发布权限分别保留。 |
| T4/C1 + D1 · P1，伴随 | 冻结最终 main 源码及正常安装的 CLI／App／受影响本地 Host 升级旅程，包含 #6597 重启恢复 | 比较完整 active／archive、claim、lease epoch、原 receipt 和后写；覆盖过期未释放租约、旧 preview／proof、provider 不可用、中断 apply，拒绝时状态不变；通过审核迁移退出且保留新写。既有安装修复证据先核对源码／caller 适用性再复用。 |
| 完整恢复 M2 → M3 · P1 | 为一个受支持本地 profile 声明捕获一致性，再从不可用来源恢复一个 Goal 并继续未完成工作 | 复用 manifest／registry／Goal／provider／session／effect owner；演练前冻结 decision-owner 矩阵和 RPO/RTO，对账 pending effect 与目标身份。M1 检查仍隔离无执行权；M3 须 owner 准入、受保护重复操作为零、hold 可见，并在发起产品入口返回独立验收的结果。 |
| Goal lifetime M2–M5／#5206 · 仅涉及的 P1 依赖 | 补齐所选 profile 剩余旧／warm writer 和 effect drain fence，再做其孤儿恢复／退役同名重建旅程 | 删除源码 writer 不排除已安装 1.x 二进制或缓存 executor。旧 A 不得写入、投递、扣额或结算同名 B；B 和无关工作仍推进。profile 的必要 owner 行通过前保持 activation hold；不重建已交付 codec／source-session 事务。 |
| D2 · P1，与相关实现并行 | 同负载 File／SQLite 对照归因剩余完整命令／历史增长成本，对账正式容量和经过时间证据 | 分开 caller／bridge、共享 typed 事务和 provider 成本；保留当前 release 与迁移前对照、冻结失败／缺失轴、durability、恢复空间及十日／事务量要求。无关改动不重置有效经过时间证据，本计划不启动新 soak。 |
| D3 · 自身证据齐备后 | 决定受支持发布／默认 profile，具备可用升级、故障恢复及关闭／回退说明 | 新 Goal 的 SQLite／hard-lease 源码选择已存在，应资格化而非再加 selector。既有显式 provider 保持，provider 缺失不选 Markdown；发布／平台支持与维护者权限分别判断。 |

这里复用既有 RFC 里程碑，不另建 roadmap 或全局依赖链。可回退开发者 cohort 按
shared-authority 7.2 自身的可恢复安装门槛；完整备份重新激活声明另需完整恢复 M3。
已支持 profile 上的普通 R1–R4 交付不等待全部生命周期、云端或 fleet 工作。
Goal workspace／Settings／Task 交互投影同一 owner，人工管理与 Agent 执行 proof
保留各自权限；伴随工作须有真实 unavailable／retry／readback，不以复制命令按钮
或第二套 UI 决策源代替。

后续 TS 收益只针对实证热事务：重复权威与最后废弃跨界一起删除，报告完整 caller／
恢复行为和端到端成本。保留仍有消费者的 Python provider／OS IO、格式 reader 和
永久文档投影。本计划不启动新框架、逐字段 bridge 系列、付费运行、live 迁移或发布。

#### 具名源码实现证据

冷旧 Goal 导入复用既有 TS source/promotion/receipt owner，CLI/App 使用绑定实际
备份字节的预览、明确确认、停写 fence 与原操作恢复。POSIX 人工停止旅程现以真实
owned Host 进程、未晋升源的原生租约和 File/SQLite 验证：进程退出不释放租约，
过期 active 租约仍拒绝导入；原生释放后保留历史身份，切换后旧 grant 在 Host 启动前
拒绝。这是合成工作对既有 supervisor/lease 边界的验证，不是自动发现/停止 Host
或 live 模型验收。可证明的原 Todo outbox 现与 File/SQLite 冷导入串联：四种中断窗口
保留待处理源备份、精确原回执及绑定 revision 的 rollback 归档；队列 drain 后 capture
仍活跃则继续拒绝导入。处置后重新备份并审核导入，原操作重试保留后续 canonical
新写入和原归档字节，接收端旧正常生产者物理缺席。原 lease 处置后仍拒绝导入，
直到原 owner 原生释放；新审核备份保留已释放记录，不转新 grant。无证明的 A→B→A
记录仍被拒绝，通过原操作 rollback 保留原始字节；重新备份并明确确认当前来源的
导入，不把歧义队列当作已提交回执，后续写入和导入重试仍保留其历史。这验收惰性
历史保留，不证明歧义写入提交，也不自动停止 Host／结算 lease。旧正常 writer 物理缺席的 App 加载、
完整状态重新激活继续开放；协调源备份验证不结算完整恢复。详见
[冷源导入与支持边界](../../reference/local-authority-provider-selection.md)。

仍有调用方的 prose 写入保护现归属于既有 source/fence 边界，source partition
projector 共用同一 owner，并保留旧导入兼容。配置和直接 guard 可在两个 capture
模块物理缺席时运行。纯 runtime-root 解析及其真实 canonical Todo、terminal
lifecycle、acceptance、Chat 和 CLI 调用方现复用既有 paths owner；旧 capture adapter
兼容导出同一个函数。源码与 fresh wheel 的 File/SQLite App HTTP 使用同一 oracle，
在两个 capture 模块均存在/均物理缺席时验证导入、进程重启、原操作恢复、后续
canonical 写入及 prose 保护。保留相对项目路由、显式 override 优先、source/maintenance
身份、Todo/handoff 不变、JSON 类型与失败不写；历史 outbox 处置和独立数据／历史
恢复保留下述独立资格，授权重新激活及其余 App writer 调用方继续开放，不据此
删除受支持旧 writer 或结算发布默认资格。

冷旧源保留检查点：本项目全量备份现盘点注册的自定义状态与来源 registry 路由。
真实 CLI 冷导入→新增 canonical 写入→全量备份→独立静态解包现已串联验证
File/SQLite 完整 head、全部 committed journal、未引用的归档要求、存储配置和原始
capture/rollback/已释放 lease 字节。回读前让原项目与 runtime 不可访问；选定 provider
存储缺失时明确失败，不新建替代库或回退 File。导入前备份另行保留投影前的原始
Markdown。这资格化独立数据与历史回读，不代表身份采用、pending effect 处置或
Host 重新激活。有界的完整恢复 M1 检查现增加 `backup-state verify` 与打包设置旅程：
建立新隔离副本，复用 File/SQLite Todo/history reader，区分可读、仅历史与未知。
损坏输入、已有目标及危险路径被拒绝，数据库验证在有时间/内存边界的独立进程内进行。
源码与隔离 wheel 旅程保留原 Goal 字节，不注册或启用副本；v0 的 capture/owner 缺口使
审计保持 held。继续既有 R5/T4 的身份、pending effect 与授权采用边界，通过后才退役
受影响旧 writer；D2 与发布默认值继续开放。详见
[全量状态恢复边界](../../reference/configuration-backup.md#full-state-recovery-after-cold-import)。

[Goal instance/recovery RFC](goal-instance-identity-and-orphan-recovery-v0.zh-CN.md)
为 R2/R3 retirement 和迟到结果安全提供有界 R5 依赖。Codec 和 source-session lifetime
transaction 已存在；attached Chat、handoff、Turn journal 的 fence 已分别资格化，
#5389 补充 quota settlement。第一方 host enforcement 仍为部分实现；其余 inventory
owner、旧 writer/effect-drain 资格、M4 恢复、M5 产品验收继续在 #5206 保持开放。
复用这些 TS/provider owner 和前述创建/协作旅程；R6 service identity 与 D1–D3
promotion 独立验收。本检查点不激活 identity，也不要求所有 R1–R4 改动等待完整
lifecycle。

<a id="r6-localcloud-convergence"></a>

### R6：本地与云端汇合

- **跨人产品路径** 参见[共享权威的 R6 跨人验收](shared-goal-authority-state-provider-v0.zh-CN.md#cross-person-delivery-under-r6)。M1 验证资源级默认拒绝及共享阅读，M2 验证可回传的跨设备工作及团队工作区 L1/L2。M3 保留下方完整 G3/R6 退出条件。
- **Owner：** shared-authority provider/service、session host adapter、collaboration；基础是已有 PostgreSQL admission/identity-rotation seam，不重写 store。
- **交付：** 真正的认证传输、tenant/Goal/actor 权限、host identity 和 capability admission；跨主机 request/receipt/wake 只通过各 owner。处理断网、租约过期、旧 worker 回归、service restart/restore incarnation、ambiguous commit。
- **退出：** 至少两个真实 host（含一个云端 worker）在隔离 tenant 上协作；错 tenant/actor、撤销与 split-brain 负例通过；共享预算与 admission 有明确 owner，不能声称本地 quota 就是分布式资源预留。
- **回滚：** 停远端 admission，保留已提交事实并 drain；不导入或重绑另一 host 的原始 session 数据。

有用的前置切片可以保留已支持的单一本地 authority，经有范围 host facade 执行云端
工作，不部署共享数据库服务也能推进 R2/R3 并验证 provider adapter。应标为
**单一权威、混合执行**，不因此通过 G3/R6 的独立 host 恢复、共享预留或 service
资格。禁止向云端复制可独立写入的 Goal 状态；完整 R6 保留认证服务和 D1–D3 要求。
各续跑 profile 分别验证，同一 binding 不并行运行外层 Turn 与 native Goal driver。

### R7：百 Agent 资格化

- **Owner：** 现有目录/投影、quota/scheduler、authority/provider 和 host supervisor；管家只消费有界摘要、分页及按需证据。
- **交付次序：** 先让第 25 个及以后注册 Agent 可通过稳定身份/分页发现，再在 10、30、100+ cohort 验并发。保留 8-lane 计划的有界合同，较大工作按可追溯批次/子目标组织；不能只改成 100。
- **调度：** 合并唤醒、退避、每 provider/host admission、预算与公平性、隔离失败；已有 scheduler 是唯一调度 owner。采用完成/失败/需决策事件驱动关注，周期读回只作修复。不得让每个 Agent 每轮把所有同伴状态放进 prompt。
- **退出：** 每一级记录注册数/活跃数、成功/失败/未测、p50/p95 排队与恢复时间、首次有效动作时延、重复效果、过期写拒绝、成本/已验收产物、人工介入率、队列/历史增长。进入实验前冻结预算、负载与 SLO；不在结果出来后调阈值。
- **最终验收：** 用户从两个入口下达与修订宏观目标，本地/云端异构 worker 持续交付依赖产物；管家自行发现卡点、按授权重规划、回报并最终按独立验收关闭目标。无重复受保护效果、无过期/越权提交；性能目标须由真实测量资格化。先完成合成压力再运行明确授权的真实 cohort，本计划不启动百个付费 Agent。
- **回滚：** 降低并发/admission，保留注册、历史和在途对账，不降低 correctness 门槛。

## 7. 执行与审阅合同

每次只选择一个已满足前置条件的、完整可验收切片。每个切片必须锚定**可比完整预算下的净终局已验收成果提升（$\Delta J(B \mid s_0) > 0$），或同等验收质量下更低的人工注意力与控制面开销**：新增字段、已读回执、图边、重规划次数、逐叶 RPC 迁移和追加带日期状态段落都是过程产物，不是成果。先查最新 main 与 canonical Todo，已有工作补验证，已有任务更新并保留 supersedes 关系，不能凭本文件创建重复任务。日常无竞争轮次保持零仪式感：没有命中真实治理触发条件时，不增加每 Turn 必填表单、额外 RPC 往返或手写提示词微操。执行卡是静态路线，实际负责人、状态、PR 和阻塞保存在 LoopX Todo。

实施 Todo/PR 必须回答：

1. **结果：** 用户做什么、前后行为是什么、属于 R 卡及原 RFC 哪个验收 ID，以及该切片如何推进终局已验收成果或降低人工注意力／控制面税（且不给静默普通轮次增加仪式负担）。
2. **事实：** baseline/head、已交付依赖、未闭合字段/状态；不以 PR 标题代替代码。
3. **归属：** 一个 semantic owner、provider/profile、真实 caller；哪些旧 decision/writer 被删除，哪些因真实兼容调用保留。
4. **不变量：** 先写独立 expected outcomes，再做 characterization/负例；现状有错先修规则，不刷新 golden 掩盖。
5. **故障：** 无副作用拒绝、并发、超时、部分完成、crash/replay、stale basis、default-off parity；按涉及边界选取。
6. **产品：** CLI/managed、packaged frontend、Lark 的入口、状态回读和反馈；不需要 companion 修改时给出已核实原因，未测就写未测。
7. **交付：** 精确路径 staging、DCO、相关 canary、公开边界扫描、PR；保留真实权限门和首屏 PR 证据。
8. **接续：** 一个可执行后继、依赖/阻塞变化、回滚办法；禁止“字段存在/已读回执/图边/重规划计数/测试通过/有回执”直接推出完整里程碑通过或实测收益成立。

能力较弱的执行 Agent 可以在这套合同内修复已定义反例和进行机械迁移。新增 authority、状态机、跨 host 身份、schema 不兼容变化必须由相应 owner 审阅；审阅的是精确 diff、规则及证据，不是 Agent 自评或模型等级。bounded future-facing pass 优先删除重复知识——把重复校验、摘要／截断辅助、决策与研究阶段编解码及碎片化说明收敛到共享类型化 owner，而非继续平铺复制模块；较大的邻接重构只登记有范围后继。

推荐首批：R1 的语义与回读修复作为一个内聚批次；随后完成同路径的持久恢复与源基线约束，再验 R2 小团队闭环。R3 的既有结果投递修复和 R5 已选 profile 资格准备可由不同任务同期执行，不能用它们掩盖 R1 阻塞。

## 8. 管家近期交付审计与证据

当前 main 已具备管家通道、执行器配置、团队计划确认、首批 Todo 物化和本地 peer directory。近期交付有实际价值，保留了 canonical Todo owner、同 Goal 校验及受众边界；但还没有证明“管家协调一组持续工作的 Agent，直到目标验收并自动回报”。现有测试主要证明局部链路，团队承诺的部分语义在落盘时丢失，错误结果与成功结果也没有完整区分。

目标是：用户从本地前端或 Lark 表达目标、补充约束和调整方向，管家持续调查、组织工作、协调本地 managed 与云端 Agent、处理失败并汇总可验证成果。规模目标为上百个注册 Agent，随后资格化上百个同时活跃的 Agent；注册数量、活跃执行器数量和已验证吞吐必须分别报告。

推进标准从“合入了多少字段和 PR”改为“又有哪条用户旅程可以独立复现”。本路线评价提交及实现，不从提交者或模型名称推断质量，也不把相邻作者的工作全部归给同一个 Agent。

### 已有进展及其边界

| 领域 | 可复用的事实 | 当前不能据此声称 |
| --- | --- | --- |
| 管家入口与配置 | `steward_executor` 机器配置、通道执行器读回；`manager_runtime` 的 Codex 私人 `trusted_owner` profile；#4510、#4557 | DSH 单段 Chat 已成为同等强能力、持久工具会话 |
| 团队入端 | #4519/#4522/#4524/#4535/#4538：有界计划、Goal 身份、注册校验、Todo owner、回执；#4547/#4548/#4552：前端确认与浏览器 fixture | 团队已启动、预算已生效、已完成 Goal-intent 对齐，或已验证 Lark 同路径 |
| peer 发现 | #4544：同 Goal 本地 directory，24 行上限，明确 presence/lease coverage 缺口 | 100 Agent 可完整发现；远端身份可信；可据此接管或取得 lease |
| TS 内核 | Todo、lease、quota/replan 等已有 typed owner 与部分整笔事务切换 | 所有 writer 已迁移；新增 Python 编排天然符合 replacement-first |
| shared authority | `AuthorityStore`、File/SQLite 候选与 PostgreSQL store/service admission 接缝、恢复及 conformance 基础 | 已部署 authenticated 跨主机服务；已晋升任一默认 provider；分布式 quota 已成立 |
| alignment | Stage 1/2 source-basis reader 与 amendment admission/retention | `source_basis_digest` 是完整 Goal intent revision；Stage 3 自动 commit 已成立 |
| managed | `turn run-once`、managed step、attached broker 及单执行器围栏已有实现 | 有界片段等于无人值守长程监督；每个注册 Agent 都有健康执行器 |
| 语义同伴协作 | 既有 Inbox/reply owner 承载不可变交办、同 Goal 同伴请求、结果消费及原对话读回；[真实 managed demo](../../../examples/collaboration-delivery/README.md#中文操作说明) | 控制器驱动阶段不证明自主调度、跨主机/Lark 同伴或完整 G1/M2–M4 |

### 已复核的问题

以下是精确基线上的合成 fixture 结果，不含线上用户内容。F1–F4 用现有 `ChatActionService.preview/apply` 及隔离 Goal 复核；F4 只在第二次 Todo 写入前注入失败，其余走实际本地 Todo writer。F5–F7 是源码/合同审计。

**R1 验收覆盖检查点。** 新的 owner 验收配置必须明确选择指定任务或全部推进工作；
局部实验不再隐式阻断未来独立任务。旧合同在 owner 重新配置前保留原范围。
认领、租约、完成、验证与只读交付界面共用 TS 验收 owner。阻塞 ACK 仅为等待检查点，
不是恢复完成；范围修正必须证明独立工作恢复准入且自身校验保持有效。
见[验收合同](../../reference/goal-acceptance-observations.md#owner-authorized-contract-v0)。
这修复局部恢复缺口，不代表 R1/R2 协同整体验收完成。

**R1 事务检查点。** 团队计划准入与整批规划现在归 `work_items/team_plan.ts`。确认后，全部已准入 lane 与持久操作回执一次提交；身份由 proposal + lane 决定，不再由 Todo 文本决定。File/SQLite 权威复用现有 CAS 与回执 owner；legacy Markdown 在原有 fence 和锁内同时写入任务和不可变回执。同一操作重试只读历史结果，接收者后来修改、完成或删除任务也不会触发重建。提交前失败不会留下部分 lane；canonical 展示投递仍 pending 时，Chat 必须恢复后才能报告验证成功。卡片列出部分分配及缺口；quota/stop 是参考，显式强制声明会被拒绝。Agent 发起的结算在 journal 首次写入时绑定同一状态基线并在结算时重读；基线缺失或已变动、或全部 lane 均为缺口的计划，记录为类型化的失败回执，不创建 Todo，重放结果不变。

这完成 F4 的本地分配/重试部分，不等于 R1 协同验收。注册接收者可以被分配任务，但不会被冒充为作者；Agent 发起的结算未经业主确认不能给另一 peer 分配任务。分配不证明接收者采纳、lease、执行、依赖消费或独立验收。普通已授权工作不应普遍增加第二次确认。解决缺口需要明确的新意图；重放不能静默扩展原确认子集。fingerprint 绑定当前本地状态与 canonical revision，不是完整共享 Goal 意图事务。本地 registry 与活动状态锁现在持续保护到类型化提交结束：native token claim 在调用进程退出后仍有效；源字节变化拒绝新分配；失效交接只能重放精确匹配的已提交回执。registry 竞争返回可重试失败，不创建任务；canonical 展示恢复在源锁释放后执行。允许安全重试的失败 Team Plan 提案在 Goal 或管家工作区刷新后仍保留原评审身份；重试重新核验当前源事实，并恢复已有分配，不生成新提案。stale、gated 和不允许安全重试的失败仍不提供此恢复入口，已打开的抽屉也遵循同一判定。Chat 恢复在查找回执前解析当前注册 Goal 与源绑定；Goal 被移除或绑定源不可读时可能阻断恢复。canonical 展示恢复使用当前注册源，本次修复不恢复已删除的源绑定。R2/R3/R4 仍负责执行器资格、接收者采纳/结果返回及共享意图/授权；跨主机 Turn lease 不是计划屏障。

验证覆盖真实 Chat apply、文件权威投递恢复、打包确认卡片，以及 FileAuthorityStore 和隔离 PostgreSQL 上的同文不同身份、并发提交、末条 lane 非法、响应丢失和接收者变更。这些 fixture 不验收 Lark 传输或跨主机 worker 执行。

| ID / 优先级 | 触发、结果与影响 | 定位与修复卡 |
| --- | --- | --- |
| F1 / P0 | 计划声明 P0，apply 成功，`list_goal_todos` 中该 Todo 的 `priority` 为 null。`acceptance`、quota envelope、stop condition 也未进入该 apply 的工作/执行约束路径。用户确认的计划与实际工作不一致。 | `governed_transition_proposal.py::_apply_team_plan` 只传 text/action/claim；`team-plan-preview.ts` 展示这些声明。→ R1 |
| F2 / P0 | 预览后改变 active-state 的 objective、保持 registry 不变，旧计划仍返回 `team_plan_applied`。预览锁的是 registry bytes，未锁 Goal 意图或相关工作/授权基线。 | `chat_actions.py::_registry_fingerprint`、`_apply_team_plan`。`_intent_basis_for` 在 apply 时才读取且可省略；不是 commit precondition。→ R1/R4 |
| F3 / P1 | 全部 lane 未注册、零 Todo 创建，仍返回 `team_plan_lanes_already_present`、`projection_verified: true` 和空 todo id。成功文案掩盖了缺人。 | `chat_actions.py::_apply_team_plan`；现有 gap 测试只断言空列表。→ R1 |
| F4 / P0 | 第二条 lane 写入失败后，第一条 Todo 已存在，Chat proposal 为 `applying` 且没有完整 receipt。手动 retry 可以补齐；没有证明逐 lane 持久对账、自动恢复、执行前屏障或中途工作被修改后的幂等性。 | 多次 `add_goal_todo` 后才 checkpoint；Chat caller 用空 receipts 和 no-op checkpoint。→ R1 |
| F5 / P1 | `intent_basis` 名称与“规范意图修订”文案过强。alignment owner 明确其 digest 仅覆盖 source facts/事件轴及适用的 Todo revision；它不是完整 intent envelope。 | `goals/shared_goal_alignment.py` 模块合同；harness 选型文档旧团队段。→ 本次文档纠偏 + R4 |
| F6 / P1 | `ready` 只证明注册和 action kind 通过校验；不检查 runtime binding、实际工具资格或已配置执行容量。gap reason 的存在不证明这些条件都被机器检测。 | `validate_steward_team_plan_preview`；`agents/directory.py` 明示无 presence provider。→ R2 |
| F7 / P1 | 管家主 RFC 仍称提案，选型 RFC 仍说无前端确认面，新增交付又留在后续段落；共享权威开头仍说 service admission 未交付。后续 Agent 会重做已有工作或跳过真实缺口。 | 本次统一检查点、压缩旧进度段并建立本路线；不得靠再追加一段更晚日期维持双重真相。 |

评估结论：局部实现与边界意识值得保留；跨模块的语义追踪、故障恢复、现状维护和完整旅程验收需要补强。当前适合有限范围试用与硬化，不能以计划确认、一次回答或测试数量宣传百 Agent 长程协调已就绪。

在上述基线、source-checkout Python 3.13.13 下执行以下两组，分别 **69 passed** 和 **108 passed**：

```sh
uv run --extra test python -m pytest -q tests/test_steward_team_plan_preview.py tests/test_steward_team_plan_apply.py tests/test_chat_team_plan_action.py tests/test_manager_team_plan_guidance.py tests/test_manager_channel_binding.py tests/control_plane/test_peer_agent_directory.py tests/capabilities/test_steward_executor_machine_defaults.py tests/capabilities/test_manager_runtime_profile.py
uv run --extra test python -m pytest -q tests/test_turn_managed_executor_binding.py tests/test_loopx_turn_managed_step.py tests/test_attached_session_cli.py tests/test_manager_context_handoff.py tests/test_manager_context_roundtrip.py tests/control_plane/test_shared_goal_alignment.py tests/control_plane/test_shared_goal_alignment_cli.py
```

这 177 项不是全仓测试，也不是云端、真实模型、packaged browser、Lark 或 PostgreSQL 现场资格。#4552 的 browser fixture 与选型 RFC 记录的既有现场读取为历史证据，本轮未复跑，不能推广到团队执行验收。F1–F4 的复现步骤在上表固定，实施时将对应的独立语义反例加入已有测试，不提交本次临时诊断脚本或私有运行日志。

维护规则：本页只更新当前判断、卡的边界及通过证据；历史长账本移至 companion，领域 RFC 的状态与这里同步。领域状态/权限/迁移规则发生冲突时，停相关实现并修正文档，不用本路线覆盖已接受的 authority 合同。该文档合并表示路线可发现，不表示 R1–R7 已完成或 实现或晋升门槛已通过。

## 附录 A：执行账本

本 RFC 的带日期检查点是 [`ledger/loopx-overall-roadmap-v0/`](ledger/loopx-overall-roadmap-v0/) 下的文件，
一次改动一条带日期的条目，命名与镜像配对遵循[账本约定](ledger/README.zh-CN.md)。条目写清这次改动测到了
什么、改了什么、以及没有确立什么；本页正文只保留指向它的一行指针。
