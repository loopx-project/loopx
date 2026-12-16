# RFC：有界 Session 检索机制研究与评测计划 v0

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** Proposal
- **作者 / 责任人：** LoopX Research 与 Benchmark Toolkit 维护者（提议）
- **创建：** 2026-12-11
- **最近规范修订：** 2026-12-13
- **实现基线：** `45e4a59f9a`
- **相关契约：** [长程研究计划](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#6-测量模型) · [Obelisk Session 证据 Provider](obelisk-session-evidence-provider-v0.zh-CN.md) · [显式 Todo 接续：阶段 A](cross-session-memory-substrate-v0.zh-CN.md) · [结果后记忆效用归因](post-outcome-memory-utility-attribution-v0.zh-CN.md) · [Router—Controller—Worker 统一契约](controller-executor-unified-contract-v0.zh-CN.md#worker-session-discovery)
- **语言镜像：** 本文与 [English](session-retrieval-benchmark-study-v0.md) 互为语义镜像。

## 文档地图与维护约定

第 1–10 节定义拟议的研究契约与验收标准，第 4 节说明 `main` 基线已有资产，第 11 节定义分阶段交付门禁，第 12 节记录待决事项。本文为纯文档机制研究提案（`交付成熟度：Proposal`）：合入仅代表评测契约获批，不交付运行时代码、不开启任何默认关闭的 Provider，也不构成能力增益声明。

## 1. 决策摘要

1. **为有界 Session 检索建立独立的 Lane-2 机制研究。** 在把任何会话历史检索能力从“默认关闭的手动排障工具”推进到自动控制循环之前，通过配对实验检验：有上限的结构化 Session 检索能否在原生通过率非劣、完整成本受控的前提下，显著降低重复走死路的比率或上下文重建成本。
2. **严守内置基础版与外部 Provider 的架构边界。** LoopX 内置 SQLite 基础版仅索引 LoopX 自管会话事件（团队成员线程、在途热会话与未闭合的热尾轮次）。[Obelisk](https://github.com/tommy0103/obelisk) 等跨宿主原生日志索引器保持可选的**独立进程 CLI Provider**（经 `packages/loopx-obelisk` 接入类型化 SPI），绝不 vendor 代码，也不直接读取或共享外部 SQLite 数据库文件。
3. **把“输出预算截断”、“数据源”与“触发策略”拆开归因。** 对照五个匹配实验臂——仅当前控制状态（`A0`）、LoopX 内置有界 SQLite（`A1`）、外部 Obelisk 原生 Skill（`A2a`）、Obelisk 经 LoopX 策略层截断与折叠（`A2b`），以及全量历史 / 原始产物重置成本天花板（`A3`）——并交叉检验常驻被动工具（`T_passive`）与类型化情境门控提示（`T_gated`）。
4. **以反挑题哨兵门控从 `microbench` 到 `EdgeBench` 的晋升。** 第一阶段在本机双模型 `benchmark/microbench` 底座（`Codex GPT` + `DeepSeek V4.1 Flash`）联跑 `M1–M3` 回归哨兵；第 9 节的 `M4a` 交接对照与守卫条件全部通过后，才进入第二阶段 `EdgeBench`（Linux `x86_64` Docker + SForge 中期 Checkpoint 分叉与 `benchmark/golden-cases` 完整预算验证）。

## 2. 问题与动机

长程单 Agent 循环与多 Agent 主控—成员协作在跨边界时容易丢失关键执行证据：

- 前序 Worker 在报错或暂停前已排除了两条诱人死路，但只留下单行 mailbox 状态或简短交接说明，导致主控或接手 Worker 把失败命令重跑一遍；
- 长程优化任务在经历上下文压缩或 `EpochReset` 后，求解器遗忘数小时前已被冷却裁判证伪的核函数分块或参数修改，陷入见顶后的重复试错。

[Obelisk](https://github.com/tommy0103/obelisk) 的两份公开评测（[obelisk#39](https://github.com/tommy0103/obelisk/issues/39) 与 [obelisk#46](https://github.com/tommy0103/obelisk/issues/46)）揭示了朴素全文检索的三个硬约束：

1. **无上限整条消息命中会冲垮代码上下文：** `obelisk#39` 显示默认返回整条消息每次向模型注入 `25–51k` 字符，在真实 SWE 失败重试上**得分与无记忆基线持平**；而切成约 400 token 片段或预先提炼后效果恢复正常。
2. **历史来源与任务血缘远比归档规模重要：** `obelisk#46` 显示检索其他 Agent 的跨任务归档收益为 **`0.0 pp`**（`34/68` 对 `34/68`，精确 McNemar `p = 1.00`）；自身失败重试方向为正但样本统计力不足（`5/34` 对 `3/34`，`p = 0.625`）；同 Agent 在同一仓库连续积累纵向历史则将 Provider 调用减少 **`2.81x`**、处理 Token 减少 **`12.81x`**（每组 `n = 1` 条轨迹，属方向性信号）。
3. **模型主动调用率（Uptake）是硬瓶颈：** 相同约 300 token 的 Skill 提示下，一个模型 `100%` 发起查询，另一个模型仅 **`31%`** 查询，未查询时直接跌回无记忆水平。

对应到 LoopX，仍有四个核心实证空白尚无数据：

- **H1（同 Goal 多 Agent 热排障与中途接手）：** 查看成员在途或失败会话拥有精确任务血缘（不同于无关外人的跨任务归档），但跨越会话边界，目前内外均无配对评测数据。
- **H2（有界结构化切片 vs 原生大块全文）：** 严格输出封顶（约 `420` 字符/条、`3.4k` 字符/次检索）、排除 Tier-3 原始大段输出及折叠重试风暴，能否在同一批失败轨迹上消除 `25–51k` 字符引发的重试退化。
- **H3（类型化情境门控 vs 常驻被动提示）：** 仅在类型化情境（`replan_repetition`、`handoff_gap` 或成员报错交回）下注入单行检索提示，能否拉高偏低模型的有效 `uptake`，且不在常规任务上制造空转协议税。
- **H4（纵向与长程优化效率的可统计复现）：** 同仓纵向 Token 节省能否跨种子/跨模型稳健复现，并在 `EdgeBench` 跨 `EpochReset` 的多小时迭代优化中转化为净得分或效率优势。

## 3. 范围与非目标

### 研究范围内

- 定义预先注册的配对实验协议、数据集清单规则、四阶漏斗归因指标，以及分阶段晋升/止损门禁。
- 第一阶段基于双模型 `benchmark/microbench` 的评测（Tier-0 离线确定性不变量 + Tier-1 在线配对微任务），以及与 Obelisk 评测框架对齐的可选纵向序列。
- 第二阶段基于隔离 Linux `x86_64` SForge 主机的 `EdgeBench` 黄金集评测（先跑中期静止 Checkpoint 分叉，达标后再跑完整预算）。

### 非目标

- 不更改任何运行时默认开关，不改变 Goal 或 Todo 权威状态，也不允许建议性检索回执替代独立的 Turn 验证器。
- 不将 Obelisk 能力吸收进 LoopX Core，不在内置 Provider 中解析第三方宿主原生 JSONL 日志，不直接读取 `~/.obelisk` SQLite 文件，也不复制或翻译 AGPL-3.0 代码。
- 不把内部检索调用次数、文本相似度或单条轨迹个案当作 C2 能力证明。

## 4. 基线已有资产与可比评测基础

LoopX `main` 已具备运行本研究的核心测量与执行原语，无需另建平行评分栈：

- **测量与漏斗权威：** [长程 Harness Benchmark 与研究计划](long-horizon-harness-benchmark-research-program-v0.zh-CN.md) 已定义最小比较身份（§5.1）、`Raw-Artifact Reset Baseline`（§5.2）、四层验证漏斗（§5.5）、含缓存效应的完整成本记账（§6.2）及六维研究片段评估（§6.3）。
- **双模型机制微基准（`benchmark/microbench`）：** 支持 `Codex GPT` 与 `DeepSeek V4.1 Flash`，具备 Tier-0（`<15s` 离线差分）和 Tier-1（`1–3m` 在线实跑），覆盖 `M1` 指针回读、`M2` 语义折叠与 `M3` 认领结算不变量，精确采集 `peak_context_tokens` 与公开安全回执（见 [microbench 说明](../../../benchmark/microbench/README.md)）。
- **反挑题黄金集（`benchmark/golden-cases`）：** 跨 `edgebench`、`dsh-loopx-plugin`、`lhtb`、`frontiercs2`、`swe-marathon`、`deepswe`、`widesearch` 与 `microbench` 将区分增益题（`uplift_discriminator`）与防退化哨兵题（`regression_sentinel`）强制配对（见 [golden-cases 说明](../../../benchmark/golden-cases/README.md)）。
- **长程优化主赛场（`benchmark/edgebench`）：** 在 Linux SForge 环境下提供固定版本的上游源码回执、冷却裁判、静止 Checkpoint 恢复与 `stopped_recovery.py`（见 [edgebench 说明](../../../benchmark/edgebench/README.md)）。
- **Session 检索接口现状：** `packages/loopx-obelisk` 已提供面向 `agent-turn-recall` 的独立进程 CLI 离线契约冒烟测试；拟议的 `worker-session-retrieval`（RFC PR `#10802`、Workbench 原型 PR `#10814`）定义了面向自管线程的有界 `locate`、`timeline`、`search` 与 `read_slice`。两者在 `main` 上均尚无配对实跑基准数据。

## 5. 实验设计：对照臂与触发方式

每个配对单元须逐字段匹配[长程研究计划 §5.1 的完整最小比较身份](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#51-比较单位)，并额外固定 `reasoning_effort`。仅允许预先登记的检索实验臂和触发策略变化。冻结清单时逐一替换每个固定字段，确认任一差异都阻止配对。缺失或未知值须显式记录，即使双方都未知也不得配对。

### 5.1 配对实验臂（Arms）

| 实验臂 | 定义 | 载荷与作用域策略 | 适用阶段 |
| --- | --- | --- | --- |
| `A0` · `control_state_only` | 基线 LoopX 控制状态（Todo 状态、单行 mailbox 通知或 Stage-A 交接摘要）；禁用一切历史/成员会话检索 | 零会话原文读取 | Stage 1、Stage 2、外部轨 |
| `A1` · `loopx_bounded_sqlite` | LoopX 内置 SQLite 检索自管事件（`locate` / `timeline` / `search` / `read_slice`） | 默认 preview-first；`<= 420` 字符/条、`<= 3.4k` 字符/次搜索、`<= 8k` `read_slice`；排除 Tier-3 原始转储；折叠重试风暴 | Stage 1、Stage 2 |
| `A2a` · `obelisk_raw_cli` | 独立进程 `@obelisk-apps/cli` + 官方 Skill 提示与默认整条消息返回粒度 | 外部基线参照（严格限定同 Agent / 同仓作用域） | Stage 1（`M4b`）、外部轨 |
| `A2b` · `obelisk_via_loopx_spi` | 独立进程 `@obelisk-apps/cli` 作为数据源，经 LoopX 策略层统一施加 `A1` 的预算封顶、脱敏与重试折叠 | 在相同 Obelisk 索引命中上单独归因 SPI 有界截断的增量价值 | Stage 1（`M4b`）、Stage 2、外部轨 |
| `A3` · `full_history_ceiling` | 全量前序历史注入或 §5.2 `Raw-Artifact Reset Baseline` | 信息量与上下文成本天花板锚点，非产品默认候选 | Stage 1、Stage 2 |

### 5.2 触发准入消融（在 `A1` 与 `A2b` 上做 `2 × 1` 对照）

- **`T_passive`（常驻被动工具提示）：** 在常驻系统说明中列出检索命令，由模型自主决定何时调用。
- **`T_gated`（类型化情境门控）：** 常规轮次不注入检索提示；仅当控制面检测到类型化情境（连续 `>= 2` 次同类失败的 `replan_repetition`、`resume_or_handoff_gap`，或成员报错交回）时，才在当轮上下文注入单行检索提示。

## 6. 分阶段验证漏斗与任务面板

```text
Stage 1A: microbench Tier-0 (<15s，零模型开销)
  -> 确定性 Schema、越界拒绝、预算封顶、随机 UUID 排序与脱敏不变量校验
Stage 1B: microbench Tier-1 (双模型在线配对微任务 + M1-M3 哨兵)
  -> M4a 成员热交接排障 + M4b 自身失败死路重试
Stage 2: EdgeBench 长程晋升场 (Linux x86_64 Docker + SForge，受 Stage 1B 门控)
  -> 中期静止 Checkpoint 分叉 (1h-3h) -> 达标后跑完整预算黄金集验证
可选外部联动轨: 与 Obelisk 评测集对齐的同仓连续 issue 纵向面板
```

### 6.1 Stage 1（`benchmark/microbench` M4 切片——本机主门禁）

在 `benchmark/microbench` 新增与 `M1–M3` 作用域严格正交的 `M4` 场景族，同时覆盖 `Codex GPT` 与 `DeepSeek V4.1 Flash`：

1. **`M4a_teammate_handoff_diagnosis`（`12` 组配对任务）：** 冻结前序成员会话（`Worker A` 在排障多模块缺陷时已用具体工具报错排除了 2 条诱人死路，在第 3 步中断并仅留下简短状态摘要），由主控或接手成员（`Worker B`）在固定轮次/Token 预算内诊断并修通测试。对比 `A0`、`A1`（`T_passive` vs `T_gated`）与 `A3`。
2. **`M4b_replan_dead_end_retry`（`24` 组配对任务）：** 冻结包含大段噪音工具输出与真实根因线索的首轮自然失败会话，重置工作树后在新会话重试。同场对比 `A0`、`A1`、`A2a`、`A2b` 与 `A3`，正面检验 H2（`3.4k` 有界切片 vs `25–51k` 原始消息）与 H3（跨模型 `uptake`）。
3. **强制回归哨兵：** 同批联跑 `m1_m2_m3_behavior_efficiency_gate` 及无需任何历史召回的单轮直通修复题，量化空转协议税。

#### 决策点与补充对照

手动检索先通过路由、作用域、混合退出码、事件回读和分页预算的离线检查，再启动模型实验。在接手者采取行动**之前**冻结决策点，锁定仓库、环境、Goal/Todo、交接摘要、获授权的历史上界和剩余预算。沿用上位计划的完整比较身份。后续结果和独立验证器对求解者不可见。

- 从私有长程运行的失败模式提炼公开合成题，保留工具交错、干扰信息、证据时效与交接边界。真实回放只留在本地私有环境。派生样本前按原始任务或 PR 家族隔离调试集和盲测集。检查合成后相同假设是否仍有吸引力，真实回放与合成结果分开报告。
- 在第 5.1 节之外增加两项诊断对照。仅在权限、可用证据和预算一致时与现有原生 `session REF` 读取入口比较，无法匹配的样本单列。另一组直接提供截止时刻已可见、经人工核验的最小证据片段，计入输入成本，隐藏解法，用于估计获得证据的价值。两项诊断均不得替代晋级实验组或扩大读取权限。
- 纳入版本变化、被替代的指令、错误旧诊断以及没有有效线索的长历史。每个符合条件的决策点最多计一次无效重试，即条件未变、没有新增信息却重复已证伪的假设。排除必要复现和修改后的验证。分别以全部分配的决策点和实际采纳样本为分母报告有害采纳率。须有行动证据表明使用了过期或错误信息，且有独立反证。无法明确归因的情况单列。
- 将 M4a 的 12 对样本用于探索。在确认性实验前冻结以下晋级对照、非劣界值、两种模型共用的主要效率指标、样本量和停止规则。按独立任务家族估算不确定性，保留组间配对。通过率差值的置信下界须高于非劣界值的负值。证据不足不得通过第 9 节晋级门槛。

- M4a 要检验情境提示能否让两种模型都受益。对 `Codex GPT` 和 `DeepSeek V4.1 Flash`，分别将 `A1/T_gated` 与同一模型的配对 `A0` 比较。两项对照均须独立通过。任一项缺失、未通过或证据不足均停止。分别报告两种模型的 `A1/T_passive` 对照，仅用于诊断触发方式的影响。禁止跨模型或触发组合并结果或择优晋级。

### 6.2 Stage 2（`EdgeBench` 长程优化与恢复晋升场）

`EdgeBench` 的多小时连续标量/工程优化直接考验跨周期记忆：经历 `EpochReset` 或 `stopped_recovery` 后，求解器常重复尝试数小时前未通过冷却裁判的核函数分块或参数方向。

- **反挑题黄金集抽样（`benchmark/golden-cases/catalog.v0.json`）：** 将高频迭代试错题（`ffmpeg_swscale_reimplementation`、`rust_multicrate_reconstruction`、`integer_compression_codec`）与对协议开销敏感的显式回归哨兵题（`vliw_kernel_optimization`、`portfolio_risk_calibration`）成对绑定。
- **先跑 Tier-2 Checkpoint 反事实分叉，再跑 18h 全预算：** 利用 `benchmark/edgebench` 的冻结源码回执与中期静止 Checkpoint（$s_0$，已积累 `>= 10` 轮前序优化尝试），在相同冷却裁判下发起 `1h–3h` 的配对分叉（对比 `A0` 仅保留重置/折叠摘要 vs `A1`/`A2b` 按需反查前代实验失败记录）。仅当分叉显示条件净收益 $\Delta J(B \mid s_0) > 0$ 且哨兵不退化时，才启动完整原生时长运行。

### 6.3 可选外部可比性联动轨（与 Obelisk 协同）

为支持与 `obelisk#46` 直接跨社区横向对比，可与上游作者共建一套冻结的同仓连续任务面板（`3` 个开源仓库 × 各 `5–6` 个按时间演进的真实 issue × 双模型），在 `A0`、`A2a` 与 `A2b` 上共用同一套配对统计脚本并共享脱敏汇总表。

## 7. 隐私、许可证与求解器隔离边界

1. **AGPL-3.0 与进程隔离：** Obelisk 采用 AGPL-3.0-only 许可，LoopX 采用 Apache-2.0。`A2a` 与 `A2b` 仅在实验操作者显式安装未修改版 `obelisk` CLI 的环境中，通过子进程 CLI JSON 协议调用（`packages/loopx-obelisk`）；绝不 vendor 或翻译任何 Obelisk 代码，也绝不直接打开 `~/.obelisk/obelisk.sqlite`。未安装 `obelisk` 时，离线 CI 与 Tier-0 冒烟测试必须跳过外部在线臂并干净通过。
2. **求解器视图完整性：** 预置的前序会话日志仅允许包含前序求解器在当时合法可见的动作与输出；隐藏测试、参考答案、裁判内部状态及事后诊断一律剔除，并经 `benchmark_integrity_audit_v0` 校验。
3. **公开/私有产物物理隔离：** 原始轨迹、本地绝对路径、凭据与原始裁判日志仅保存在被忽略的 `.local/` 目录；允许提交进仓库的仅限合成夹具、脱敏清单摘要与通过 `assert_public_safe_payload` 校验的聚合指标。

## 8. 回滚与围栏

本 RFC 不引入任何运行时行为变更。所有实验驱动位于 `benchmark/` 或私有 `.local/` 清单下，`worker-session-retrieval` 与 `packages/loopx-obelisk` 均保持默认关闭。任一实验臂若出现越界读取、无界上下文注入或哨兵退化，评测器立即中止该实验臂并维持默认关闭围栏，不影响任何活跃 Goal 或 Todo。

## 9. 测量指标、统计方法与 Go / No-Go 准则

遵循[结果后记忆效用归因](post-outcome-memory-utility-attribution-v0.zh-CN.md)契约，严禁把“触发了检索”等同于“有效用”。每个实验单元除原生结果与完整成本外，必须分列四阶召回漏斗：

| 评估维度 | 必测指标 | 归因规则 |
| --- | --- | --- |
| 原生终局结果 | 官方测试通过率或 `EdgeBench` 原生标量得分 | Benchmark 原生验证器为唯一结果真相 |
| 死路规避信号 | `repeated_dead_end_rate`（第 6.1 节中发生无效重试的合格决策点占比）；`cost_to_grounded_successor`（到首个有效新探测所需的轮次、调用数与 Token） | 依据类型化工具/动作轨迹判定，不采信模型自评文本 |
| 四阶召回漏斗 | `eligible_situations`（应查情境） -> `uptake_rate`（实际查询率） -> `adoption_rate`（轨迹见证行为采用，而非忽略或相悖） -> `attributed_uplift`（配对净收益） | 同时报告全样本意向分析（ITT）与实际调用子集 |
| 完整成本与卫生 | `total_processed_tokens`（拆出 `cached_prefix_tokens`、`uncached_input_tokens`、`output_tokens`）、`peak_context_tokens`、单次返回字符数、`latency_ms`、`100%` 越界拒绝率 | 破坏前缀缓存的提示词抖动按真实成本计入（§6.2） |

**统计协议：** 二值通过率采用配对**精确 McNemar 检验**及配对差值的 **95% Bootstrap 置信区间**（与 `obelisk#46` 完全同口径，便于横向对比）。连续 Token、延迟与死路率采用配对 **Wilcoxon 符号秩检验**与配对中位数比值 Bootstrap CI。无差异、负结果、超时与零调用运行全部保留在分母中。

### 晋升与止损（No-Go）门禁

| 决策门禁 | 必需验收证据 | 止损 / No-Go 后果 |
| --- | --- | --- |
| Stage 1 -> Stage 2（`EdgeBench`） | §6.1 预注册的两项 `M4a` 对照中，每种模型的 `A1/T_gated` 相对本模型 `A0` 的通过率都必须非劣，且按 §6.1 预先选定的主要效率指标（`repeated_dead_end_rate` 或完整处理 Token 数）必须显著下降。另一项仅作诊断。`M1–M3` 哨兵通过率零回退且 Token/墙钟开销增幅 `<= 5%`。越界拒绝率必须达到 `100%`。 | 任何必需条件未通过或证据不足时，**不进入 `EdgeBench`**，`worker-session-retrieval` 仅保留手动排障定位。 |
| 外部 SPI 投入评估（`A2b` vs `A1` / `A2a`） | `A2b` 在重试准确率/Token 上优于 `A2a`（证实 SPI 截断价值），且在跨会话冷召回上优于 `A1` | 若 `A2b` 相比 `A1` 无可测净增益，`packages/loopx-obelisk` 维持可选手动扩展现状，不推进自动 Replan 准入 |
| 产品默认值考量（C4） | Stage 2 `EdgeBench` 增益复现（`N >= 5` 晋升单元）+ `vliw_kernel_optimization` / `portfolio_risk_calibration` 哨兵零退化 + 独立维护者 RFC 审批 | Benchmark 收益绝不自动开启任何默认关闭能力 |

`M4b` 衡量重试行为，结果纳入配对报告。Stage 2 的准入由 `M4a` 对照与上表的两项守卫条件共同决定。

| `M4a` 交接条件 | `M4b` 重试对照 | 哨兵与范围守卫 | Stage 2 |
| --- | --- | --- | --- |
| 两种模型通过率均非劣，主指标为完整处理 Token 数。两者在 `T_gated` 均显著节省 Token，在 `T_passive` 均显著增加 Token | 任意 | 通过 | Go |
| 两种模型仅 `T_passive` 通过，或只有一种模型的 `T_gated` 通过 | 任意 | 通过 | No-Go |
| 通过率非劣，主指标为完整处理 Token 数，仅 `repeated_dead_end_rate` 显著下降 | 任意 | 通过 | No-Go |
| 通过率非劣，主指标为 `repeated_dead_end_rate`，仅完整处理 Token 数显著下降 | 任意 | 通过 | No-Go |
| 两种模型的情境提示对照均通过 | 任意 | 通过 | Go |
| 未通过或证据不足 | 通过 | 通过 | No-Go |
| 未通过或证据不足 | 未通过或证据不足 | 通过 | No-Go |
| 任意 | 任意 | 未通过或证据不足 | No-Go |

## 10. 运行可复现性与约定

每次评测产出带版本签名的清单与公开安全汇总，绑定数据集摘要、Git 提交、外部 Provider CLI 版本（如适用时记录 `obelisk --version`）、模型版本、各臂覆盖度、未知/缺失遥测计数（保留 `null`，绝不填 `0`）以及与 `experiment_board.py` 兼容的配对统计表。

## 11. 规范性交付计划

| 里程碑 | 准入条件 | 准出证据 |
| --- | --- | --- |
| M0 · 研究契约与夹具 | 本双语 RFC 经维护者评审通过 | `M4a`/`M4b` 的确定性 Tier-0 合成夹具、求解器视图防泄漏检查及公开安全载荷检查在离线 `<15s` 内全绿 |
| M1 · 双模型 `microbench` 研究 | 冻结 M0 清单并具备隔离的双模型 API 凭据 | 在 `Codex GPT` + `DeepSeek V4.1 Flash` 上完成 `A0`、`A1`、`A2a`、`A2b`、`A3` 与 `T_passive`/`T_gated` 配对报告（含哨兵开销与 Go/No-Go 结论） |
| M2 · `EdgeBench` 分叉与完整预算研究 | M1 通过晋升门禁；Linux `x86_64` SForge 主机完成资格预检 | 配对 Checkpoint 分叉（`1h–3h`）及选定完整预算 `EdgeBench` 黄金集结果写入 `experiment-board` 并附完整成本账单 |

## 12. 待决事项

1. **与 Obelisk 上游共建外部纵向面板。** 建议在 M0/M1 期间邀请 Obelisk 作者（`tommy0103`）对齐一份冻结的 3 仓库时间序 issue 清单，并沟通上游 Obelisk 是否计划原生支持 `--max-chars` / 结构化分块输出（与 LoopX SPI 截断 `A2b` 形成互补验证）。
2. **进入 Stage 2 的最小值得投入效应量。** 建议要求 Stage 1B 在通过率非劣的前提下，至少达到 `repeated_dead_end_rate` 相对下降 `>= 20%` 或 `uncached_input_tokens` 下降 `>= 15%`，再分配 Linux `EdgeBench` 算力预算。这些阈值仍是提议。若采纳，阈值必须适用于预注册的主要指标，且不得覆盖第 9 节的判定。未缓存输入 Token 数不能替代完整处理 Token 数。

---

## 附录 A. 执行台账

合入后的带日期执行检查点归档于 `docs/architecture/rfcs/ledger/session-retrieval-benchmark-study-v0/`。当前为空（`交付成熟度：Proposal`）。

## 附录 B. 被拒备选方案

- **跳过微基准直接跑 18 小时 `EdgeBench` 或 `SWE-Marathon` 全量对照：** 在 M1 阶段拒绝。多小时容器运行单臂成本数百美元，且在未确认检索 `uptake` 和截断粒度有效前，容易把检索效应淹没在长程求解方差中。
- **直接合并或直读 Obelisk 与 Workbench 的 SQLite 数据库：** 因 AGPL-3.0 许可证隔离要求、第三方内部表结构耦合风险以及数据生命周期差异（LoopX 热自管事件 vs 外部跨宿主 JSONL 归档）而拒绝。
