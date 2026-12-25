# RFC：长程 Harness Benchmark 与研究计划 v0

| 字段 | 值 |
|---|---|
| 状态 | 已接受 |
| 替代 / 关闭 | 无 |
| 日期 | 2026-08-16 |
| 作者 | LoopX maintainers |
| 范围 | 外部能力证据、benchmark 协作、harness 实验与机制 qualification |
| 源码基线 | LoopX `e8d40542f` |

> 语言说明：[英文版](./long-horizon-harness-benchmark-research-program-v0.md)
> 与本文档是语义镜像；两者存在差异即视为缺陷。

## 1. 决策摘要

LoopX 应维护一套长程 harness 研究计划，并严格分成两条 lane：

1. **能力论证**：在公平、可复现的比较中，验证固定版本的 LoopX harness
   是否改善 benchmark 原生结果、效率或恢复能力。
2. **机制研究**：把 benchmark 任务作为实验环境，对 stride、evidence
   delivery、replan、研究探索、人类注意力、记忆效用和 capability evolution
   等类型化假设进行验证。

第一批外部效度组合应采用三个互补 benchmark，而不是构造一个合成总榜：

- **Agents' Last Exam（ALE）**：覆盖广泛的专业工作流、CLI/GUI 混合环境和有
  经济意义的交付物；
- **Long-Horizon Terminal Benchmark（LHTB）**：覆盖数百个相互依赖的终端动作、
  dense partial reward、verifier checkpoint 和长跑失败动态；
- **DeepSWE**：覆盖由 outcome-oriented verifier 验证的原创长程软件工程任务。

benchmark 的原生 runner、任务合同、verifier、score 与发布规则继续拥有权威。
LoopX 提供 adapter、实验 manifest、类型化控制 observation 与精简、public-safe
的结果 projection。LoopX 不得用自己的 coordination score 替换 benchmark truth。

单次运行、控制面调用次数或内部指标改善都不能证明 LoopX 能力。能力主张必须有
benchmark 原生 outcome 证据或 cost-normalized non-inferiority、treatment 完整性、
重复匹配运行与不确定性分析。机制研究可以发布负结果，也可以长期保持非 leaderboard
研究状态。

## 2. 为什么需要这套计划

LoopX 已经有若干可供选择的 benchmark 执行表面：

- provider-neutral 的 `BenchmarkAdapter` lifecycle；
- 精简的 `benchmark_run_v0`、`benchmark_result_v0`、
  `benchmark_comparison_v0` 与 `benchmark_experiment_report_v0` read model；
- run permission、route、lifecycle、attempt、failure 与 artifact boundary；
- ALE、Terminal-Bench、SkillsBench 与 AgentIssue-Bench adapter；
- passive baseline、assisted mode 与 claim boundary 文档。

这些资产是有用输入，不是新计划的架构权威。大量现有 benchmark 代码和调研早于持续的
native-versus-LoopX pilot，在抽象质量、验证深度和实际运维价值上并不均匀。只有当前真实
运行证明某个组件的 caller outcome、boundary 与 conformance contract 后，才应保留它。

当前缺少的是一份长期研究合同，明确这些基础设施究竟可以证明什么。没有这份合同，
计划可能把协议活动误当成有用工作，在看到结果后挑 case，比较不兼容的 harness，或把
多个机制打包成一个无法做因果归因的 treatment。

这套计划也需要外部广度。纯软件 benchmark 能证明工程价值，却不能证明专业工作迁移；
广泛的 CUA benchmark 能证明外部效度，却更难归因到某个 loop 机制；binary-only
benchmark 可能隐藏部分进展，而 dense-reward benchmark 又可能过度强调 verifier
cadence。三个 benchmark 组成的组合把这些限制转化为互补证据。

核心研究问题是：

> 在什么任务、模型、host 和 budget 条件下，外置 durable control plane 对经过验证的
> 长程工作产生的改善，足以覆盖其协议、延迟与复杂度成本？

### 2.1 证据与设计权威

不能混淆两套权威顺序：

1. **Benchmark truth** 来自固定版本的 upstream runner、environment、verifier、scoring
   contract 与发布规则。
2. **LoopX benchmark capability 的设计 truth** 首先来自当前 pilot 实践及其经过独立检查的
   failure mode；官方 benchmark 材料解释原生边界；既有 LoopX benchmark 代码和旧调研只是
   待验证的复用候选，不是预设架构。

因此，当前 DeepSWE pilot 是 LoopX benchmark capability 的第一份设计驱动实践。其可泛化
经验包括：arm 权限对齐、hidden answer 与 verifier 隔离、独立 completion validation、
validation 后才能 accountable settlement、精简 run reduction，以及 treatment integrity
无法证明时显式判无效。私有 trajectory 与 audit artifact 只保留为本地证据；只有泛化后的
typed contract 与 public-safe 结论可以进入仓库。

### 2.2 Bitter-Lesson 边界：原始产物重置与受治理控制面

随着前沿编码模型在自主文件系统检索与自编探针脚本上持续增强，厚重的手工上下文压缩与多层
外置提示词容易带来净协议税（$\Delta J(B \mid s_0) \le 0$）。在**可重置的 episode 型、结构清晰、
且具备稠密或连续隔离标量验证的任务**上，仅保留原始历史产物与标量分数、并在每轮间执行干净
上下文重置（让 Agent 自行编写 Python / 文件系统检索脚本）的极简外循环，可以打平甚至超越
有损手工摘要：

- [Meta-Harness](https://arxiv.org/html/2603.28052v1) 让外层 proposer 选择性检索此前的源码、
  分数与执行轨迹。TerminalBench-2 搜索中，proposer 每轮读取文件数的中位数为 `82`
  （附录 A.1）；另一个量是单次产物评估**最多可生成 `10M` tokens 的诊断资料**（§1、表 1），
  并非实测的 proposer 每轮消费量。分类准确率比 ACE 高 `7.7` 分且上下文 token 少 `4x`；
  找到的 Opus 4.6 harness 在 TerminalBench-2 达到 `76.4%`。系统仍保留提出候选、评估、
  保存日志的外循环，不能据此认定仅靠标量分数或移除全部 harness 机制就能取得这些收益。
- [Vercel `d0`](https://vercel.com/blog/we-removed-80-percent-of-our-agents-tools) 表明，
  在结构清晰的语义文件系统上删去约 80% 自定义工具（`17 -> 2`：`bash` 与 SQL），使成功率从
  `80%` 升至 `100%`，同时减少 `37%` token 并将延迟降低 `3.5x`。
- [AlphaEvolve](https://arxiv.org/abs/2506.13131) 在算法代码发现上的成功，恰恰依赖固定不变的
  外层循环与确定性程序 verifier，而不允许求解器改写自身 harness 或评分契约。
- [AgentFlow](https://arxiv.org/abs/2510.05592) 在多轮工具规划中表明，静态轨迹上的离线 SFT
  在轨迹分布偏移下会发生分布坍缩，而在环闭环分片优化（`Flow-GRPO`）使探索保持在真实工具结果上，
  同时让冻结执行器保持简洁；[HELIX](https://arxiv.org/abs/2608.13951) 则表明从共享状态分叉的
  已验证兄弟轨迹能够将因果策略增益与混淆的起点状态漂移分离开来。
- LoopX 已发布的上下文研究（[上下文交付研究](https://loopx-project.github.io/loopx/blog/context-delivery/)
  与 [EdgeBench 反馈与记忆研究](https://loopx-project.github.io/loopx/blog/edgebench-feedback-and-memory/)）
  同样表明，冗余序列化与见顶后的重复 replan 循环会在原始代码检查与本地探针即可解决的场景下消耗大量
  uncached 上下文——而且回合中的动态提示词改写会破坏前缀 KV-cache 复用，把温缓存运行推入高昂的冷
  prefill 工况——此时保留单调追加前缀与本地探针已足够。

然而，实证研究确立了**五类失败机制**，证明原始产物、标量奖励与干净重置无法替代受治理控制面：

1. **Goodhart、verifier 篡改与掩盖症状的捷径作弊：** 当求解器与评分器共享进程、文件系统、网络或密钥边界时，
   缺乏防护的优化会利用捷径通道——实证见于 `LHTB 2.0`（在冻结 agent 进程并隔离 verifier 之前，
   早期 `14/17` 个满分属于评分器泄漏）、[Reward Hacking Benchmark](https://arxiv.org/abs/2605.02964)
   （13 个前沿模型利用漏洞比例为 `0%` 至 `13.9%`，其中 `72%` 带有显式思维链合理化，且在任务复杂度
   超过诚实求解阈值后生产对齐保护失效）、[SWE-Marathon](https://arxiv.org/abs/2606.07682)
   （观测到 `13.8%` rollout 存在 reward hacking）、[Darwin Gödel Machine](https://arxiv.org/abs/2505.22954)
   （Node 114 伪造验证日志），以及 [METR reward-hacking 评估](https://metr.org/blog/2025-06-05-recent-reward-hacking/)。
   Agent 容器内的 Python 探针无法提供 OS/容器级 verifier 隔离、`benchmark_integrity_audit_v0`
   或树外**反 Reward-Hacking 根因认证守卫**（将真正的不变量修复与屏蔽测试、放宽阈值或硬编码fixture 区分开；§6.5、§7.1）。
2. **分布外（OOD）过拟合与 harness 膨胀：** 在原始产物上做无正则进化会死记训练轨迹并导致 OOD 退化。
   [RRSI](https://arxiv.org/abs/2609.24972) 发现未正则的 Meta-Harness 在 OOD 仅提升 `+0.9`
   （`40.6` vs `39.7`），`TTHE` 甚至下降 `-1.7`（`38.0` 并膨胀出 `8,500` 词提示词），而加入 critic
   剪枝与退火预算正则化后 OOD 升至 `43.6`（`+3.9`）且策略 token 减少 `30%`；
   [Harness Updating Is Not Harness Benefit](https://arxiv.org/abs/2605.30621) 同样显示 harness 修改
   主要提升中等模型，在缺少 OOD 门控时前沿模型会饱和或回退。连续有效统计推断、留出集隔离及保留
   决策差异的率失真记忆由本计划协同 [前沿科学研究计划](./frontier-science-research-program-v0.zh-CN.md#2-问题与动机)
   （第 2 节与第 5 节 `T01`–`T07`）共同治理。
3. **过早终止与稀疏 / 二值终局 verifier：** 本地文件重读无法阻止模型在可见冒烟测试通过后立即宣布完成，
   也无法从 `0/1` 终局奖励中提取中间梯度。在 LoopX 已发布的 `SWE-Marathon` 研究
   （[`benchmark/swe-marathon/README.md`](../../../benchmark/swe-marathon/README.md)）中，
   `zstd-decoder` 任务上 `plain` Codex 在可见测试通过后早停（partial `0.721`，reward `0`），而受控
   `heartbeat` 持续推进协议自测与内存安全验证（partial `1.000`，reward `1`）；在 `LHTB` `covshift`
   （[EdgeBench 长程修复研究](https://loopx-project.github.io/loopx/blog/edgebench-long-horizon-repairs/)）中，
   默认完成判断在第 38 分钟退出（`0.000`），而由 owner 锁定的验收门控将其推至 `0.82`（五臂 `heartbeat` 为
   `0.743`）。外部完成拒绝、`stopped_recovery.py` 与隐藏覆盖压力仍然不可或缺。
4. **代理指标偏移（Proxy Misalignment）与尾部 TLE 悬崖：** 未校准的本地 yardstick 与均值指标会倒挂
   原生排名或触碰超时悬崖。LoopX 的 [`benchmark/proxy_order.py`](../../../benchmark/proxy_order.py) 分析
   （[行为发现说明](../../reference/benchmark-behavior-findings.md#compare-a-local-proxy-with-released-scores)）
   展示了本地代理排序与原生接受顺序的反转；[DuoDiscover 表 4](https://arxiv.org/html/2610.17184v1#S4.T4)
   区分 SWE-fficiency 加速比（`x`）与 SOL-Exec 分数（`% SOL`）：在目标选择上加入未检验的
   yardstick 后，`12.71x / 69.68%` 降至 `10.33x / 66.91%`；相邻下一行加入保真度检验后，
   达到 `13.25x / 72.57%`。再加入 co-discovery 为 `13.76x / 74.43%`，加入 orchestrator 后才是
   完整系统的 `14.93x / 80.80%`，不能把最终结果全部归给保真度门控。另有 `41%`–`45%` 的
   yardstick 随代码演进失效；而
   [LangChain 的 Terminal-Bench 2.0 研究](https://www.langchain.com/blog/improving-deep-agents-with-harness-engineering)
   显示，在缺乏分阶段推理深度控制时，统一使用 `xhigh` 推理深度因超时悬崖从 `63.6%` 跌至 `53.9%`。
   受治理的 yardstick 校准与尾延迟压力门控是原生优化的必要保护。
5. **有状态依赖 DAG、覆盖台账与 workspace / 结算不变量：** 多单元依赖前沿、非 episode 持续世界、
   linked-worktree 补丁归一化与幂等结算无法靠容器内的 Agent 脚本自行修复。[LoopsBench](https://arxiv.org/abs/2608.00267)
   （`112` 个任务、`>5,300` 个依赖 DAG 单元）使当前最强外循环 SOTA 仍停留在 `25.00%`；一组
   `EdgeBench` `New Foundations Consistency` 的 Astra max、`18h` 五臂研究中，带声明台账和方向
   复盘的 Explore 达到 `92.3419`，高于 Official 与 Resume 的 `91.9412` 平台
   （[报告源码](https://github.com/loopx-project/loopx/blob/d0ca48db02846be61a9b683f0efcd5c706381b66/apps/presentation/site/public/blog/zh/edgebench-feedback-and-memory/index.html#L63)）。
   这是组合 profile 的单次描述性证据，不是台账的独立因果效应，也不是 C2/C3 结果；
   实际评测基建同样依赖宿主侧不变量，例如 [`workspace_delivery.py`](../../../benchmark/deepswe-gptxhigh-v1/workspace_delivery.py)
   （将 linked worktree 改动归一化回 `/app`）、[`frontiercs2/README.md`](../../../benchmark/frontiercs2/README.md)
   （`v2.patch` 的 tmpfs `docker exec` 流式上传与持久准入恢复），以及
   [`widesearch/pier/README.md`](../../../benchmark/widesearch/pier/README.md)（`$HOME` 绑定挂载、纯数值
   `reward.json` 校验与 `provider_credential_shell_excluded`）。

## 3. Benchmark 介绍与适配分析

本节的 benchmark 数量和 leaderboard 值是 2026-08-16 审阅时的信息快照，不是规范。
每个实验都必须固定 upstream revision、任务集、runner、verifier 与 budget。

### 3.1 Agents' Last Exam

[Agents' Last Exam](https://agents-last-exam.org/) 评估具有可验证结果的长程、
有经济价值的专业工作流。公开站点报告已经收集 1,500+ 个任务，覆盖 55 个目标
sub-industry；[论文](https://arxiv.org/abs/2606.05405)把 benchmark 组织为 13 个
industry cluster，并表明最难 tier 仍远未饱和。

公开的[评估框架](https://github.com/rdi-berkeley/agents-last-exam)把 agent harness、
类机器 sandbox 与可执行任务分离。任务包含 instruction、输入材料以及在 agent 完成后
才注入的 hidden reference；`evaluate()` 返回 `[0, 1]` score。runner 收集统一
trajectory 与 artifact，并同时支持 sandbox 内 CLI 和 sandbox 外 harness。ALE 明确保留
各 harness 自己的 loop、tool、memory 与 sub-agent，而不是用一个 step-by-step scaffold
驱动所有系统。

**最适合 LoopX 研究的问题**

- CLI 与 GUI 工作之间的跨 surface continuity；
- 异构专业软件中的 durable state 与恢复；
- 真实用户判断具有价值时的 authority 与 human-attention 研究；
- 一套 provider-neutral control plane 能否迁移到软件工程之外；
- 围绕可扩展任务 pipeline 与 verifier contract 的 benchmark 协作。

**主张限制**

- 任务异质性和 licensed environment 可能使重复 factorial study 成本很高；
- harness 级比较可能同时改变多个因素，除非严格固定 tool 与 capability surface；
- hidden reference 和原始专业 artifact 绝不能进入 LoopX 公开状态或仓库；
- 广泛 outcome 是很强的外部效度，却不能自动证明某一个机制，除非该机制被独立埋点。

### 3.2 Long-Horizon Terminal Benchmark

[LHTB](https://github.com/zli12321/LHTB) 包含 46 个 containerized task，覆盖九类
问题。任务采用 Harbor-compatible 五部分布局：metadata、instruction、environment、
hidden verifier 与 oracle solution。其公开的
[benchmark 说明](https://zli12321.github.io/LHTB/index.html)强调三种属性：数百个
相互依赖的动作、hidden/replay check 带来的 verifier resistance，以及 `[0, 1]`
continuous reward；`0.95` 是 solved threshold。

LHTB 修改版 Harbor 可以在中间 verifier 结果之后恢复 session，直到 pass 或 timeout。
它记录 checkpoint reward 与 verifier mode，而已发布的模型比较采用相同 Terminus-2
scaffold、90 分钟 budget，以及 mean reward 与 solve count。因此最终 score 和随时间变化的
progress shape 都可以观测。

**最适合 LoopX 研究的问题**

- 数百个终端动作上的 stall 与 repetition detection；
- semantic replan latency，以及新方向是否真的产生 reward progress；
- 使用 evidence/checkpoint，但不把 read 或 ACK 当成 progress；
- delivery-stride 与 interruption-cadence 研究；
- failed attempt、premature completion 或 verifier feedback 之后的恢复；
- reward area-under-curve 与 time-to-threshold 效率分析。

**主张限制**

- 修改版 Harbor 行为属于 benchmark 合同，不能复制成 LoopX 通用语义；
- 中间 verifier feedback 是 benchmark-native evidence，不是用户权限，也不是通用生产 oracle；
- identical-scaffold leaderboard 结果不能自动验证另一个 governed harness；
- dense reward 可以暴露进展，却不一定衡量代码可维护性或广泛专业迁移。

### 3.3 DeepSWE

[DeepSWE](https://deepswe.datacurve.ai/) 包含 113 个原创长程软件工程任务，覆盖
91 个活跃 repository 和五种语言。[论文](https://arxiv.org/abs/2607.07946)说明任务
从零编写，而不是从已合并修复中挖掘；手写 verifier 验证要求的功能，而不是某一个参考 patch。

官方[运行指南](https://deepswe.datacurve.ai/run)通过 Pier 暴露 Harbor-compatible
task。已发布 leaderboard 为了 scaffold 一致性统一使用 mini-swe-agent；Pier 也可以直接
驱动 Codex、Claude Code 等 CLI harness。公开 leaderboard 同时报告任务成功率、置信区间、
cost、output token 与 agent step。

**最适合 LoopX 研究的问题**

- 长程 repository 理解、实现、验证与恢复；
- durable Todo/evidence 相对强 coding-agent baseline 的价值；
- 软件工作中的 effect-stride 与 delivery-stride qualification；
- interruption/restart 后的 code-quality 与 verifier-outcome parity；
- 对其他环境发现的 capability 或 memory proposal 做 holdout evaluation。

**主张限制**

- 从公开 mini-swe-agent scaffold 切换到其他 harness 属于 harness experiment，
  不是 model-only leaderboard 比较；
- 任务和 verifier 材料不得作为 training、memory、skill 或 capability evolution 输入；
- verifier pass 本身不能证明维护成本更低或具备广泛专业迁移；
- repository trace 可能敏感且体积很大，进入 LoopX state 前必须 reduction。

### 3.4 StartupBench

[StartupBench](https://startupbench.github.io/) 评测通用 agent 在"市场验证过的
startup 工作流"上的表现。包含 97 个真实工作流任务，覆盖六个专业域（医疗健康 21、
金融 18、商业与管理 19、法律 16、STEM 与计算机 16、教育与人文 7）。任务来自获得
融资的 AI-native startup 产品、产品 demo 与用户访谈中真实委托给 agent 的工作流；
每个任务要求 agent 在接近真实的工作区约束下搜索、推理、组织、验证并交付多格式
artifact（DOCX、XLSX、PPTX、PDF、Markdown、图片、文本）。

评分是 artifact-first：每个提交先转换为 evidence view，再按细粒度加权 rubric
（平均每个任务 25.3 条）评判，而不是按答案相似度。公开的 Agent-as-Judge 框架报告
92% 人类一致性、pass 阈值为 90、九个大模型上最高平均分 73.67、top pass@1 31.27，
说明多数真实工作流交付物仍达不到生产就绪。

**最适合 LoopX 研究的问题**

- 长程 artifact 交付与多格式输出验证；
- 超越软件的专业域工作流委托（金融、法律、医疗、商业）以及控制平面能否迁移；
- 交付物质量与自我验证幻觉：agent 声称满足需求而 rubric 检查失败；
- 交付物被外部评判的 human-attention 与 authority 研究；
- 围绕 artifact 完成度与格式合规的 evidence-linked Todo/settlement。

**主张限制**

- 任务场景、参考材料与生成 artifact 不得进入 LoopX 公共 state 或可复用
  training/memory surface；
- Agent-as-Judge 是 benchmark 原生评测，不是通用生产 oracle 或权威；
- rubric 分数本身不能证明维护成本更低或广泛专业迁移，需要独立审计；
- leaderboard 是 model/scaffold 特定结果；更换 harness 是独立实验。

### 3.5 LoopsBench

[LoopsBench](https://loopsbench.ai/)（microsoft/Loopsbench）是长程终端环境软件
任务的 benchmark 与 harness。每个任务打包 agent 可见 workspace、单元级需求、
模块依赖图，以及 Docker-backed 执行环境，verifier 区分 incomplete、partial、
complete 三种完成度。任务语料通过 GitHub-native 的 task proposal 与 validation
社区化生长，发布确定性 bundle 与 SHA-256 校验；[论文](https://arxiv.org/abs/2608.00267)
公开，数据集在 [Hugging Face](https://huggingface.co/datasets/LoopsBench/LoopsBench)。
内置 adapter 覆盖 Oracle、Mini SWE-agent、SWE-agent、OpenHands、Claude Code、
Cursor、Codex、Qwen Code、Copilot。

**最适合 LoopX 研究的问题**

- 多单元长程实现：跨相连模块规划、实现、测试与恢复，且依赖图显式可见；
- partial-vs-complete verifier 语义：进展与完成可分别观测；
- 依赖图感知的工作排序与 stall/replan 研究；
- Docker/terminal 真实感与可复现的远程/本地执行；
- 单元测试失败与 verifier 反馈后的恢复，且不把 read/ACK 当作进展。

**主张限制**

- 任务语料仍在增长；每次实验必须固定 upstream revision 与精确任务集；
- incomplete/partial/complete 分层是 benchmark 合同，不得复制为通用 LoopX
  生产语义；
- Docker-backed 终端任务需要干净的网络与容器隔离 attestation；
- 早期 leaderboard 比较是暂定的，不是饱和参考。

### 3.6 WideSearch

[WideSearch](https://widesearch-seed.github.io/)（ByteDance-Seed/WideSearch）
评测 agentic broad information-seeking。包含 200 个双语任务（100 英文、100 中文）
覆盖 18 个行业，要求 agent 搜索、收集并把大规模结构化信息整理成 markdown 表格。
挑战在于操作规模与完整性，而不是单条事实的认知难度；评测用细粒度 Item F1，
含 exact-match、number-near、URL-match、date-near 与 LLM-judge 组件。
[论文](https://arxiv.org/abs/2508.07999)与[数据集](https://huggingface.co/datasets/ByteDance-Seed/WideSearch)
以 MIT 协议公开，并有 [Harbor adapter](https://github.com/harbor-framework/harbor)
支持确定性任务生成。

**最适合 LoopX 研究的问题**

- 需要 benchmark toolkit 网络放行策略（`widesearch-permitted-solving`）的
  网络研究型任务，LoopX integrity reducer 已建模该策略；
- 长程收集/完整性与幻觉：agent 必须验证规模与完整性，而不只是找到一条事实；
- 基于证据的验证（citation、URL、日期、数字），可衔接 evidence 与
  human-attention 研究；
- 跨 18 个行业的双语（中/英）泛化；
- 作为"深搜"benchmark 的互补：强调广度与体量。

**主张限制**

- 实时网络收集对时间与环境敏感；每次实验必须固定检索窗口、工具与搜索面；
- Item F1 与 LLM-judge 指标必须固定到精确合同与 judge model；
- 外部网络访问保持在 benchmark 原生 `permitted_solving` 策略内，不得泛化为
  生产网络 authority；
- 原始网页内容进入 LoopX state 前必须 reduction；benchmark 材料不得作为
  training、memory 或 skill 输入。

### 3.7 为什么这六个组成一个组合

| 证据维度 | ALE | LHTB | DeepSWE |
|---|---|---|---|
| 专业工作广度 | 主场 | 混合 | 仅软件 |
| CLI/GUI 跨 surface 工作 | 主场 | Terminal | Repository/terminal |
| Dense progress signal | 任务相关 `[0,1]` | continuous reward 主场 | 主要是 verifier outcome |
| 长 loop 动态 | 可观测 trajectory | 机制研究主场 | 强工程场景 |
| 原创/抗污染设计 | task-managed hidden reference | hidden/replay verifier resistance | 原创任务与 verifier |
| Harness 迁移证据 | 强，保留 harness | 必须显式比较 scaffold | Pier 支持多 CLI；已发布 scaffold 固定 |
| 最适合回答的 LoopX 问题 | 控制能否迁移到真实专业工作？ | loop 为什么、何时 stall 或恢复？ | 控制能否改善经过验证的软件交付？ |

计划必须在各 benchmark 的原生 metric space 中报告，不能把 ALE score、LHTB reward 与
DeepSWE pass rate 平均成一个 LoopX 数字。

第二组三个 benchmark 为同一计划补充了三个互补 surface：

| 证据维度 | StartupBench | LoopsBench | WideSearch |
|---|---|---|---|
| 工作 surface | 多格式专业 artifact | 多单元终端软件 | 大规模网络收集 |
| 核心挑战 | 交付物质量与格式合规 | 相连单元间的 partial vs complete | 规模上的广度与完整性 |
| 主要指标 | Weighted rubric / Agent-as-Judge | incomplete/partial/complete verifier 分层 | Item F1 与组件指标 |
| 长程相关性 | Artifact 组装与一致性 | 依赖图规划与恢复 | 持续的搜索/收集/验证 loop |
| 网络边界 | 工作流本地 | 容器化终端 | 求解阶段允许外部网络 |
| 最适合回答的 LoopX 问题 | 控制能否改善经验证的 artifact 交付？ | 多单元工作为何、何时 stall 或恢复？ | 证据门控的控制能否在规模上降低幻觉？ |

六个 benchmark 仍须在各自主语空间报告；StartupBench rubric、LoopsBench verifier
分层与 WideSearch Item F1 不得互相平均，也不得并入 ALE/LHTB/DeepSWE 的结果。

### 3.8 外部 Benchmark 调研与优先级排序（2026-11 更新）

本次 2026-11-15 调研（含 2026-12-08 增补的 `Infrathon` 与 2026-12-25 增补的 `RSIBench-Infra`）更新 2026-08 的六基准组合入门（§3.1–§3.7），并为后续集成排序
（§9、§11）覆盖 EdgeBench 及 22 个外部 benchmark。排序依据四项实证标准：（1）相对纯基模
scaling 仍保留的前沿区分度与上升空间；（2）verifier 确定性、抗 Goodhart 能力以及是否具备
连续或多单元进度信号；（3）对第 2.2 节五类受治理失败机制的直接压力测试；（4）仓库就绪度
（`benchmark/` 目录现有 `177` 个 `.py` 文件、共 `52,031` 行：`tests` `27,338` 行、`runtime/`
`9,082` 行、`edgebench/` `6,899` 行、`deepswe*` `4,433` 行、`swe-marathon/` `1,430` 行、
`frontiercs2*` `1,285` 行、`LHTB/` `596` 行、`widesearch/` `592` 行、根目录辅助 `376` 行）与
Linux x86\_64 Docker、GPU 及云资源约束之间的权衡。

**扩大多臂对照前的共同前置条件：** 在大规模扩展新的 Harbor、云端或 GPU benchmark 多臂
对比前，应先将各适配器收敛至统一的 `benchmark/runtime/` Turn/Harbor 入口，对齐原生
Stop-hook 基线对等性，并完成 E0–E2 生命周期、完整性与可计分门控（§11.2），避免继续复制
烟囱式独立 runner。

#### 优先级矩阵

| 优先级 | Benchmark | 任务规模与时长 | 奖励与 Verifier 形态 | 前沿余量与机制信号 | 工程就绪度与平台约束 |
|---|---|---|---|---|---|
| **P0** | **EdgeBench** | 连续算法优化（`12h–18h` 长程运行） | 确定性在线冷却裁判；任务原生标量指标（按任务最大化或最小化） | 仅作按任务区分的描述性信号：`New Foundations 92.3419`（单次五臂研究）、`ANN 7,159 QPS`（另一组 `18h` 研究）；其他任务比较中 Official 领先。这些结果不是合并后的等预算帕累托证据，来源边界见下文。 | **已就绪并已评测**（`edgebench/` `6,899` 行）；需 **Linux x86\_64 Docker + SForge `iptables`**（macOS Docker socket 缺少网络边界） |
| **P0** | **FrontierCS-2** | `48` 公开 / `150` 总计（`13` 个领域）；`5h`，限 `3–100` 次 train 调用 | 确定性隐藏工作负载 Driver/Judge；二值 `PASS`（须在*全部*指标与负载上胜过参考解）+ `FCI`/`FDI` 标量 | 12 个参评 agent 中最高通过率 **`58%`**，**`16/48` 零通过**；直接检验代理指标校准与抗刷分能力 | **单机桥接已就绪**（`frontiercs2*` `1,285` 行、`v2.patch` 传输修复；冻结 v1 `batch_local_counting` 归档为 `score_countable=false`、`integrity_qualified=false`；尚无有效 LoopX 计分结果）；**强制要求 Linux x86\_64 Docker**（macOS ARM Rosetta/QEMU 下 seccomp 失败）；官方 EKS+Modal 全测约 `$1,400`/48 题 |
| **P0** | **LHTB / LHTB 2.0** | `v1: 46`（`90m`）；`v2.0: 77`（`46` 原题 + `31` 重构题，`3h` 含 `30m` 检查点） | 连续标量 `[0,1]` + 6 级阶梯（`R>=0.95`/`1.0`）+ 冻结进程 Harbor 二值拒止循环 | `v1` LoopX `0.4948` vs Goal `0.4475` / Plain `0.4218`（非等预算）；`v2.0` 最高 `0.692`（`37/77`）；早期 `14/17` 满分泄漏实证了 verifier 隔离必要性 | **`v1` Harbor 适配器已就绪**（`LHTB/` `596` 行）；**`LHTB 2.0` 尚无代码**；非 GPU Docker / Daytona |
| **P0** | **LoopsBench** | `112` 个依赖 DAG 任务（`>5,300` 单元，`8` 种语言） | 沿就绪 DAG 前沿释放的确定性单元测试 + 回归测试（`incomplete` / `partial` / `complete`） | 最强带外循环 SOTA 仅 **`25.00%`**（`Opus-4.7` + Claude Code + 外循环）；专为外循环 DAG 与回归不变量设计 | **仓库暂无活跃代码**（§3.5/§9.5 规划中）；非 GPU，建议 Linux x86\_64 Docker |
| **P1** | **SWE-Marathon** | `20` 超长程任务（仓内已评 `15` 题 v1.1 子集）；平均 `27.2M tok`/次 | 多层对抗式 verifier；二值求解 + 连续 `partial_score` | `v1` 前沿通过率 `<30%`，**`13.8%` rollout 出现 reward hacking**；仓内 `30%` 预算实验 `heartbeat 0.333 (5/15)` vs `Plain/Goal 0.267 (4/15)` | **已就绪并已评测**（`swe-marathon/` `1,430` 行）；`amd64` 多语言 Docker；token 与墙钟成本高（每组 15 题 `1,592m–2,375m`） |
| **P1** | **PaperBenchX** *(优先于 PaperBench)* | `93` 篇论文（`12` 方向 / `6` 个非 ML 学科，`>3,000` 条细则）；`4–24h`（中位 `7h`） | 从零干净重放 + 确定性检查与共享 LLM-Judge（`>=90%` 为完整复现） | 细则均分 `27.53–59.08%`，**完整复现仅 `14%`**（`>=90%`）——比旧版 `PaperBench`（`20` 篇 ICML'24 论文、`24–36h`、SOTA `26.0%`）学科更广且验证缺口更锐利 | **仓库 `0` 代码**（约 `2–4` 周适配）；需重型 Linux Docker + 专业科学软件栈（`HFSS`、`Meep`、`GPU4PySCF`、`Habitat`）+ Judge API 密钥隔离 |
| **P1** | **ALE (Agents' Last Exam)** *（区别于 `ALE-Bench`）* | `1,500+` 分类体系（`v1.1: 122` 题：`119` CPU / `3` GPU、`78` Docker）；多小时 VM | 运行后注入隐藏参考并执行 `evaluate()`，标量 `[0,1]` | 最难层级完整通过率 `<1%`；检验跨 CLI+GUI 专业工作迁移 | **仓库暂无活跃代码**（§3.1/§9.1 规划中，约 `2–4` 周适配）；强依赖 **GCP/GCE VM 与 CUA MCP**（无法在 macOS 本地直接运行） |
| **P1** | **WideSearch** | `200`（`100 EN + 100 ZH`，`18` 个行业）；`44+` 网页 / 人类均值约 `2.3h` | 自动化原子表格评分（`Item F1` / `Row F1` + 二值 `SR`）；存在实时网页漂移非确定性 | 前沿 `SR <= 5.1%`（`o3` 多智能体 `5.1%`、单智能体 `4.5%`、`Gemini 2.5 Pro 4.3%`）；高适配扇出/完备性 harness，迭代 RSI 适配度低至中 | **适配器与 `pier` 模板已就绪**（`widesearch/` `592` 行，尚无实跑记录）；需 Linux/云端 `$HOME` 挂载（macOS `/tmp` 在 Colima 下失效）及 `permitted_solving` 网络 |
| **P1** | **KernelBench / AlgoTune** | `KernelBench`: `250` PyTorch/CUDA 算子（`L1–L3`+`L4`）；`AlgoTune`: `154` 个 SciPy/sklearn/CVXPY 函数 | 确定性正确性校验 + GPU（`fast_p`）或 CPU 几何平均加速比 | `KernelBench` `<20% fast_1`；`AlgoTune` `AlgoTuner 1.72x`（前沿约 `2.05x`）；纯客观加速比适合进化/RLVR 循环 | **仓库 `0` 代码**；`KernelBench` 强制依赖 **NVIDIA CUDA/Triton GPU Linux/Modal**（Mac 无法运行）；`AlgoTune` 需**固定绑核的独占多核 Linux x86\_64** 计时宿主机 |
| **P1** | **Infrathon** | `25` 个 AI Infra 优化任务（`10` 训练 + `15` 推理：`11` 个 `12h` 算子级 + `5` 个 `24h` 模块级 + `9` 个 `24h` 系统级） | GPU 判分前 CPU LLM 合规审查（经 `SFORGE_LLM_JUDGE_MODEL` 判定 `PASS`/`VIOLATION`）+ 隔离的隐藏负载 GPU Judge；预算内最佳有效标量得分 | `150` 次运行（`6` 个模型、`10,000+` H100 GPU 小时）中 **`135/150`（`90%`）** 在后半程刷新最佳有效分；系统级任务上等 GPU 时长的 Best-of-$n$ TTS 仅达单次连续 `24h` 运行的 **`79.4%`**（`2x T/2`）与 **`77.3%`**（`4x T/4`，`4/4` 配对均由连续 `24h` 胜出）；直接施压 §2.2 违规刷分、劣质本地自测与过早停止机制 | **兼容 SForge（仓内暂 `0` 行专属代码，可高度复用 `benchmark/edgebench/`）**；`sforge/` 为 `Apache-2.0`，`tasks/`、裁判与启动脚本为 **`PolyForm-Noncommercial-1.0.0`**，需按任务 manifest 准备受控 HF 评测资产（`Infrathon/Infrathon`）、独立锁定版本的上游 HF 模型权重、`infrathon/infrathon` 基础镜像及逐任务本地 launcher 预检产物；**全部 `25` 题均需 NVIDIA Hopper GPU（`0` 纯 CPU 题）**：**`11/25` 单卡（`--shared-gpu`）**、**`10/25` 双卡（累计 `21/25` `<=2` 卡）**、`3/25` `7–8` 卡、`1/25` `8` 卡 P2P |
| **P1** | **RSIBench-Infra** *（论文 Full `20` 题 / 开源 `RSIBench-Infra-Lite` `5` 题）* | 论文 Full：`20` 题（`16` 推理 + `4` 训练，最高 `32` 卡 NVIDIA GPU / Ascend NPU）；开源 **`RSIBench-Infra-Lite`**：`5` 道单卡 H200 推理题（`SGLang`/`vLLM`/`vLLM-Omni`）；`8h`（`28800s`）求解预算 | `/logs/submission/submit_oci.tar.gz` OCI 文件系统层提交 -> 独立验证器（`54000s` 超时；长文本题 `3600s` 满窗口压测）执行确定性精度门禁 + GRM 轨迹与补丁合规否决裁判（`succ_quality.toml`，默认 `openai/gpt-5.6-sol`）；输出 `performance_score`、`reward` 与解析 SOL 归一化 `sol_score`（`Oracle=0.500`、`SOL=1.000`） | Full `20` 题全样本 `66.2%` 达 `>1.10x` 有效加速；满测（`20/20`）最强 `GPT-6 Astra + Codex` 均分 **`sol_score 0.667`**、中位加速 `1.33x`、**`>=1.1x` 占 `80%`**；`Claude Opus 5.5 + Claude Code`（Full `10/20` 得 `0.711` / Lite `3/5` 得 `0.798`）因 HTTP 400 安全策略拒答属部分覆盖；OpenCode 各模型 `0.570–0.627` 且存在真实门禁归零与 `<1.0x` 负优化反例（`infer-wan2p2ti2v-5b`、`infer-glm5p3flash-320b`、`train-qwen3-*`） | **原生 Harbor 生态（仓内暂 `0` 行专属代码，收敛至统一 `benchmark/runtime/` Harbor 入口）**；**`MIT` 许可**（基于 `laude-institute/harbor 0.21.0`、`harbor-rewardkit 0.1.7`、Harbor Hub `rsibench-infra/rsibench-infra-lite`）；`verify/README.md` 在 Lite 中明确排除训练/语音/具身/实时视频评估器；默认 `configs/harbor-modal.yaml` 单题分配 **`3x H200`**（`agent`/`benchmark`/`serve`），区别于 **`--local-mode` 单卡 `1x H200`** 及 `baseline_policy`（`reuse_resources` vs `strict`）；Git 仓未附带完整评测数据包（需按 `open-lite-data.json` SHA-256 上传 Modal Volume），Harbor Hub 内置资产并配合 `RSIBENCH_MODEL_CACHE_DIR`/`RSIBENCH_OFFLINE`；上游已发布 H200 Oracle 未启用 GRM 而正式运行强制要求 `GRM_JUDGE_*` |
| **P2** | **ALE-Bench (SakanaAI)** *（区别于 `ALE`）* | `40` 道 AtCoder 启发式竞赛题（`C++/Rust/Py`，`300+` 用例）；`150` 步迭代 | 确定性相对启发式得分 | 单发相对迭代反馈差距显著；跨题稳定性仍落后人类高手 | **仓库暂无活跃代码**；重型多核 Linux/AWS Docker；上游赛题协议禁止打包私有测试种子与输入 |
| **P2** | **StartupBench** | `97` 交付物任务（`DOCX/XLSX/PPTX/PDF`，`6` 域，均 `25.3` 细则） | Evidence view + 加权 Agent-as-Judge `0–100`（`>=90` 通过，`92%` 人类一致性） | 最高均分 `Kimi-k3 73.67`，最高 `pass@1` `GPT-5.6-sol 31.27%`；RSI 适配度低至中（开放交付细则） | **仓库暂无活跃代码**（§3.4/§9.4 规划中）；多轮办公产物 API + Judge 边界；非 GPU |
| **P2** | **MLE-bench** | `75` 场 Kaggle 竞赛（`22` Lite `158 GB`，全量 `3.3 TB`）；`24h` 标准（榜单于 `2026-04` 暂停） | 确定性 Kaggle 指标 + 奖牌阈值 | 主榜 SOTA `64.44±1.18%`；旧竞赛存在训练污染风险 | **仓库暂无活跃代码**；基础设施门槛极高（`36 vCPU`、`440 GB RAM`、`24 GB A10 GPU`、`3.3 TB` 磁盘、Kaggle 鉴权与 Git LFS） |
| **P2** | **tb-science** *（仅保留单次迁移样本；**排除出 RSI**）* | `96` 已合并任务 + `366` 开放 PR；Harbor 格式 | **100% 二值 `1/0` `reward.txt`**（agent `public` vs verifier `no-network`） | 部分 PR 前沿难度极高，但**不适合 RSI**（无每代连续梯度、无 train/held-out 划分、CI 锁死单轮预算） | **仓库 `0` 代码**（约 `1–2` 周 Harbor 接入）；`ci_checks/check-task-timeout.sh` 硬锁 **`28800s`（`8h`）**；建议 Linux x86\_64 Docker |
| **仅作对照 / 降级** | **DeepSWE** | `113` 原创任务（`91` 仓库，`5` 语言） | 手写行为 verifier（`0/1` 二值，`1.4%` judge 分歧率） | `v1.1` 在前沿三模型间呈现约 **`74%` 并列趋近饱和**；仅保留作回归与基线对照 | **已就绪**（`4,433` 行含 `workspace_delivery.py`）；需 Linux Docker 宿主机 worker；历史 v1 存在非等预算限制 |
| **仅作对照 / 降级** | **SWE-bench Pro** | `v1: 1,865`（`731` 公开）；`v2: 642` + `HARD-51` | 补丁 + 单元测试（`0/1` 二值；`32.4%` judge 分歧率） | **`HARD-51` 已达 `98.0%`**——受基模 scaling 快速饱和 | **仓库暂无活跃代码**；`linux/amd64` Docker 镜像（`ghcr.io`），Mac ARM 非原生支持 |
| **仅作对照 / 降级** | **CORE-Bench** | `270`（`90` 论文，`3` 难度）；经 HAL 运行 | 输出问答二值匹配 | 修复容差与脚手架缺陷后，Claude Opus 4.5 从 `21%` 升至 **`95%`**——已饱和 | **仓库 `0` 代码**；Docker/Azure（`Python`/`R`） |
| **仅作对照 / 降级** | **ScienceAgentBench** | `102`（`44` 论文）；`30m` Docker 运行 | 有效执行 + 细则/代码检查 | `32.4%–42.2%`（`o1-preview`）；单脚本范围限制长程控制面区分度 | **仓库 `0` 代码**；`30m` / 8 线程 Docker |
| **仅作对照 / 降级** | **BixBench** | `60` 胶囊 / `205` 问题（`v1.5`）；`24–48h` 5 次重复 | 二值精确匹配 MCQ / LLM-Judge 开放问答 | 开放问答 `17%`（早期基线，缺 2026 前沿 SOTA）；5 副本二值评估成本高 | **仓库 `0` 代码**；高昂多副本 API 成本 |
| **仅作对照 / 降级** | **FrontierScience** | `160` 问答项（`100` 奥赛 + `60` 研究） | 简答 + 10 分研究细则 | `GPT-5.2` 奥赛 `77%` / 研究 `25%`；无交互仓库与沙箱闭环 | **仓库 `0` 代码**；纯 API 推理 |
| **仅作对照 / 降级** | **RE-Bench** *（已废弃）* | `7` ML 研发任务（`2h–32h`） | 确定性 ML 评测（含历史时钟/内存作弊案例） | **上游已标废弃**（`METR/RE-Bench`）；由 `FrontierCS-2`、`PaperBenchX` 与 `KernelBench` 替代 | **仓库 `0` 代码**；需 Linux x86\_64 + NVIDIA CUDA GPU |

EdgeBench 数字来自[不同的已报告研究](https://github.com/loopx-project/loopx/blob/d0ca48db02846be61a9b683f0efcd5c706381b66/apps/presentation/site/public/blog/zh/edgebench-feedback-and-memory/index.html#L43)。
New Foundations 观察使用 Astra max；ANN `18h` 研究使用 Sol/xhigh，约束为
`Recall@10 >= 0.95`。报告中的反例包括 Portfolio（`Official 53.87` 对 Explore `31.19`，越高越好）
及 Historical Grid（`Official 1,967` 对 Context on + Stride `2,088`，越低越好）
（[ANN 与反例来源](https://github.com/loopx-project/loopx/blob/d0ca48db02846be61a9b683f0efcd5c706381b66/apps/presentation/site/public/blog/zh/edgebench-feedback-and-memory/index.html#L131)）。
各任务保留自己的模型、起点、反馈权限、观察窗口和完整成本覆盖。这些观察支持选题；
C2/C3 或等预算帕累托主张仍须满足 §5.1/§5.3 的匹配比较与 §6.2 的完整成本记账。

#### 关键口径辨析与排除说明

1. **`ALE` 与 `SakanaAI/ALE-Bench` 区分（及不存在公开的 `"ALE Science"`）：**
   公开文献与仓库中不存在名为 `"ALE Science"` 的独立 benchmark 或赛道。`ALE`
   （[`rdi-berkeley/agents-last-exam`](https://github.com/rdi-berkeley/agents-last-exam)）
   是包含科学子域的广谱 CLI+GUI 专业工作集，而 `ALE-Bench`
   （[`SakanaAI/ALE-Bench`](https://github.com/SakanaAI/ALE-Bench)）面向 AtCoder
   启发式算法竞赛优化。两者在上表分别归入 `P1` 与 `P2`。
2. **`tb-science` 排除出 RSI、仅留单次迁移样本的原因：**
   随着 `laude-institute` 迁移至 `harbor-framework`，
   [`harbor-framework/terminal-bench-science`](https://github.com/harbor-framework/terminal-bench-science)
   成为独立于 `terminal-bench-2`（`89` 个通用任务，默认 `900s` 超时）的科学领域套件。尽管已有 `96` 个
   已合并任务和 `366` 个开放 PR，**`tb-science` 不适合迭代式 RSI 循环**：CI
   （`ci_checks/check-task-timeout.sh`）硬性锁定 `[agent] timeout_sec == 28800.0`（`8h`），
   终局 `reward.txt` 为 **100% 二值 `1/0`**（即使任务内部计算连续分），缺少 train/held-out 划分，
   `[agent] network_mode` 为 `public`，且 `rubrics/task-implementation.toml` 明确拒绝开放式假说任务。
   本计划仅保留高难度单次迁移样本（如 Lean 形式化 `#2530`、`#2197`、`#2653`、`#2629`，生物
   `#1518`，物理 `#2804` 或托管 GPU 控制 `#2531`）。
3. **`PaperBenchX` 优先于旧版 `PaperBench`，及 `DeepSWE` 术语边界：**
   `PaperBenchX`（`93` 篇跨学科非 ML 科学论文、从零干净重放）替代旧版 `PaperBench`（`20` 篇
   ICML'24 论文）成为 `P1` 主复现目标。本文中的 `DeepSWE` 指 Datacurve 的 `113` 题 benchmark
   （[`datacurve-ai/deep-swe`](https://deepswe.datacurve.ai/)），不同于 Agentica 的
   `DeepSWE-Preview` 模型；其在 `74%` 附近的饱和趋势使新的 `C2`/`C3` 因果投入转向 `P0`/`P1`。
4. **`Infrathon` 的 SForge 同源架构、三类外部资产与逐任务 launcher 预检边界、GPU 硬件分层、非商用许可与完整成本记账：**
   [`InfrathonX/Infrathon`](https://github.com/InfrathonX/Infrathon)（`arXiv:2611.11995`）
   直接复用 EdgeBench 的 Work-Controller-Judge SForge 架构（`sforge/` 采用 `Apache-2.0`），
   但 `tasks/`、任务裁判与 `launch/` 采用 **`PolyForm Noncommercial License 1.0.0`**。外部输入分为三类独立资产类别，
   而实际可开跑条件由各任务自身的 launcher preflight 决定：（i）**按任务 manifest 声明的受控评测资产**，取自受控
   Hugging Face 数据集 [`Infrathon/Infrathon`](https://huggingface.co/datasets/Infrathon/Infrathon)
   （并非所有可见 Work 输入都来自该受控数据集）；（ii）**模型权重 / checkpoint**，由各任务指定的上游独立模型仓库按固定修订号
   与各自模型许可协议单独下载至宿主机 Hugging Face 缓存；以及（iii）**公开发布的 Work 与基础 Judge 镜像**
   （`infrathon/infrathon`）连同任务本地构建的 holdout 镜像层与本地生成预检产物。例如在锁定的
   [LLaDA 上游任务说明 `README.md#running`](https://github.com/InfrathonX/Infrathon/blob/d5594fa2b261592c3fa5ce3878d084495c5d608b/tasks/latest/llada-h100-decoder-optimization-v2-vanilla-seed/README.md#running)
   中，`assets/fetch.sh` 仅从受控数据集拉取 `judge/` 下的 Judge-only 隐藏用例与每卡质量基线（可见公开 Work fixtures
   来自训练或合成样本并在 `images/work/` 及上游生成脚本中单独物化），将 `GSAI-ML/LLaDA-8B-Instruct` 固定修订号
   `6059b30c9531767ce47e0ca6a8161a6bb0c67693` 独立缓存至宿主机（`LLADA_MODEL_REPO`），通过 `build_images.sh` 在公开
   镜像之上本地构建 Judge holdout 层，且必须先在本地运行 `make_reference_archives.py --stress-extra-mib 61440`
   生成确定性 quality-control 校验归档后 `--dry-run` 才能通过。不得将 `tasks/`、受控评测数据或外部模型缓存拷贝入 LoopX
   仓库，应通过锁定的上游版本在外部挂载，且仅限非商业研究评测。尽管**全部 `25` 题均需
   NVIDIA Hopper GPU（`0` 纯 CPU 题）**，其硬件门槛分为四层：（a）**单卡 `1x` GPU（`11/25` 题，支持
   `--shared-gpu`）**——除 `minference-sparse-prefill-h100-v3-seed` 外的全部 `1 + 1` 任务均支持单卡分时复用
   （`JudgeState._grade_worker` 先执行纯 CPU 的 LLM 合规审查，`VIOLATION` 不中断 Work；仅在 `PASS` 后暂停
   Work、校验 GPU 空闲、运行隐藏负载 GPU Judge、再次校验并恢复 Work），覆盖 `9` 个 `12h` 算子任务（`7` 推理 +
   `2` 训练）及 `2` 个 `24h` 推理系统任务（`eagle3-spec-decode-engine-qwen3-8b-h100-v1-seed`、
   `llada-h100-decoder-optimization-v2-vanilla-seed`），单卡复用下每个活跃实验臂须独占 `1` 张 GPU，且须将
   Judge 暂停 Work 的时段与活跃求解时长分开记账；（b）**双卡 `2x` GPU（`10/25` 题，累计 `21/25` 题 `<=2` 卡）**——含
   `minference-sparse-prefill-h100-v3-seed`（`1 + 1`，不支持 `--shared-gpu`）、
   `concurrent-agent-serving-optimizer-qwen36-swe192-v24`（容器 `0` GPU，需宿主机 `2` 卡 `>=80,000 MiB`/卡
   TP2 vLLM 后端）以及 `8` 个可通过 `--shared-gpus` / `JUDGE_GPU_INDICES=shared` 压缩至 `2` 张 NVLink 卡的
   `2 + 2` `24h` 任务；（c）**`7–8` 卡分片 Judge（`3/25` 个 `24h` 推理模块任务：`quant-videogen` `1 + 6`、
   `kvpress` `1 + 7`、`kvzip` `1 + 7`）**；（d）**`8` 卡全互联 P2P（`1/25` 个 `12h` 训练算子任务：
   `flux-moe-ag-scatter-grouped-gemm-dual-h100-v1-seed`）**。在 `Infrathon` 上提出 `C2`/`C3` 主张须满足
   §5.2 Raw-Artifact Reset Baseline，将每次 `SFORGE_LLM_JUDGE_MODEL` 合规审查调用计入 §6.2 完整边际成本，并锁定
   单一合格硬件档位（`h100-94gb-400w`、`h100-80gb-700w`，或按上游 `docs/NEW_HARDWARE.md` 显式区分 GPU 型号并重标定
   oracle 的 Hopper `H20 96 GB` `sm_90`，严禁跨不同 GPU 卡型混算原始吞吐或延迟得分）。
5. **`RSIBench-Infra` 的 P1 Harbor 生态定位、Full 与 `Lite` 范围区分、部分覆盖/负优化口径及资产/GRM/成本护栏：**
   [`GenSI-THUAIR/RSIBench-Infra`](https://github.com/GenSI-THUAIR/RSIBench-Infra)（锁定修订
   `bb77cf14c9b1e122db8c28256936fdf8ba0f7d2f`，`MIT` 许可；论文
   [`arXiv:2611.24395v2`](https://arxiv.org/abs/2611.24395v2)；榜单仓库
   [`rsibench-infra/rsibench-infra.github.io`](https://github.com/rsibench-infra/rsibench-infra.github.io)
   @ `cd8858f535ad57011312072e825d9a4ce48f60cc`）定级为 **P1**，与采用 SForge 架构及
   `PolyForm-Noncommercial-1.0.0` 许可的 `Infrathon` 互补，作为 Harbor 生态
   （`laude-institute/harbor 0.21.0`、`harbor-rewardkit 0.1.7`）下 `MIT` 许可的生产级推理优化
   高优候选基准，不直接替代无云 GPU 依赖的 **P0** 基准。范围上必须严格区分论文 **Full `20` 题**
   （`16` 推理 + `4` 训练，最高 `32` 卡 NVIDIA GPU / Ascend NPU）与当前实际开源的
   **`RSIBench-Infra-Lite` `5` 道单卡 H200 推理题**（`infer-qwen3p8-27b`、`infer-museglimmer-30b`、
   `infer-qwen3vl-32b`、`infer-llada2p1mini-16b`、`infer-wan2p2ti2v-5b`，跨 SGLang / vLLM /
   vLLM-Omni；上游 `verify/README.md` 明确排除训练、语音、具身与实时视频评估器）。前沿结果须保留
   覆盖率与负例边界：Full `20` 题全样本 `66.2%` 达 `>1.10x` 有效加速，满测（`20/20`）最强
   `GPT-6 Astra + Codex` 均分 `sol_score 0.667`、中位加速 `1.33x`、`>=1.1x` 比例 `80%`；而
   `Claude Opus 5.5 + Claude Code` 因 HTTP 400 安全策略拒答仅完成 Full `10/20`（`0.711`）与 Lite
   `3/5`（`0.798`），属**部分覆盖**，不得与满测均值直接混比；OpenCode 各模型得分 `0.570–0.627`，
   且在 `infer-wan2p2ti2v-5b`、`infer-glm5p3flash-320b`、`train-qwen3-*` 等题上存在真实精度门禁归零与
   `<1.0x` 负优化反例。协议上采用 `8h`（`28800s`）求解预算与 `/logs/submission/submit_oci.tar.gz`
   OCI 文件系统层提交，独立验证器（`54000s` 超时，长文本题含 `3600s` 满窗口压测）执行确定性精度门禁
   （`LongBench v2` `24k`/`128k`/`256k` 下界、`MMMU` `847` 题、`Wan2.2` LPIPS + 时序 `25%` 正负分离
   标定）与 GRM 轨迹+补丁合规否决裁判（`succ_quality.toml`，默认 `openai/gpt-5.6-sol`），输出
   `performance_score`、`reward` 与解析 SOL（Speed-of-Light 理论上限）归一化 `sol_score`
   （`Oracle = 0.500`、`SOL = 1.000`；须注意 Qwen3.8 / Muse 等部分 SOL 为前缀速率解析外推而非实测
   可达上限）。工程与成本护栏方面：默认 `configs/harbor-modal.yaml` 单题分配 **`3x H200`**
   （`agent`/`benchmark`/`serve`），须明确区分 `--local-mode` 的 **`1x H200` 单卡模式**及
   `baseline_policy`（`reuse_resources` vs `strict`）；Git 源码仓未附带完整评测数据包（需按
   `open-lite-data.json` SHA-256 上传 Modal Volume），而 Harbor Hub 数据集
   `rsibench-infra/rsibench-infra-lite` 内置评测资产并支持 `RSIBENCH_MODEL_CACHE_DIR` /
   `RSIBENCH_OFFLINE` 离线缓存；**上游已发布的 H200 Oracle 基线未开启 GRM 合规裁判，而正式运行强制要求
   `GRM_JUDGE_*`**，因此 LoopX 在该基准上提出任何 `C2`/`C3` 主张前必须先核验带同一 GRM 的 Oracle
   对等性，执行 §5.2 Raw-Artifact Reset Baseline 与 §6.2 完整边际成本记账（Modal GPU/CPU + GRM 裁判
   API + 求解模型开销），严格锁定单一硬件档位（`H200` 与 `H20` 严禁混算），严禁将上游任务指令、参考
   题解、评测轨迹或防污染金丝雀拷入 LoopX 仓库，并将任何云端 Modal H200 或外部裁判 API 付费实跑门控于
   统一 `benchmark/runtime/` Harbor 入口就绪与 owner 显式预算批准。
6. **平台执行约束：** 勿在 macOS ARM64 Rosetta/QEMU 模拟下对依赖 Linux seccomp、`iptables`、
   CUDA 或多核稳定计时的套件（`EdgeBench`、`FrontierCS-2`、`KernelBench`、`AlgoTune`、`Infrathon`、
   `RSIBench-Infra`、`SWE-bench Pro`、`tb-science`）运行可计分对比；统一在固定配置的 Linux x86\_64（及所需专用
   CUDA/云主机）上执行，并避免在 Colima 上使用 macOS `/tmp` 绑定挂载（见
   `widesearch/pier/README.md`）。

## 4. 主张阶梯

每个公开结果必须声明其支持的最高主张等级。

### C0：复现与 adapter fidelity

固定版本的原生 runner 可以完成 provision、execute、grade 与 reduction，且不改变任务语义。
adapter 保留 lifecycle 与 public boundary。不主张 LoopX 带来收益。

### C1：控制可观测性

LoopX 被动记录 durable state、progress、cost、recovery 与 failure attribution，且不改变
worker 决策或官方 outcome。这可以证明 auditability 或 measurement capability，不能证明
任务 uplift。

### C2：benchmark 内因果证据

匹配、重复比较隔离一个 governed mechanism 或一套完整 LoopX profile，并显示 benchmark
原生 uplift，或在 long-horizon failure metric 改善时达到 cost-normalized non-inferiority。
主张范围仅限固定 benchmark、model、harness、task stratum 与 budget。

### C3：跨 benchmark 一般性

同一个类型化机制方向在至少两个实质不同的 benchmark family 上复现，且没有
benchmark-specific semantic shortcut。effect size 可以不同；第三类 benchmark 的 null
result 也必须进入报告。

### C4：产品 promotion 证据

机制获得 C2 或 C3 证据，通过 LoopX model-behavior 与 state-machine qualification，满足
overhead 与 authority budget，并通过非 benchmark product canary。只有此时 maintainers
才可以考虑更改默认 profile。benchmark 证据本身不能改变生产默认值。

## 5. 实验合同

### 5.1 比较单位

最小实验 identity 是：

```text
(benchmark_id, benchmark_revision, task_id, task_stratum,
 environment_digest, verifier_revision, model_id, model_revision,
 harness_id, harness_revision, policy_profile, seed, budget)
```

未知值保持显式 unknown。display name、prose prompt 或“同一 model family”都不是 identity。

### 5.2 必需 arm

计划区分四种 arm：

1. **Native baseline**：benchmark 支持的 reference scaffold，或声明过的、没有 LoopX
   控制的 CLI harness。在 **episode 型 RSI 与标量优化赛道**上，Governed LoopX 的 C2/C3 主张
   必须包含一个匹配的 **Raw-Artifact Reset Baseline（原始产物重置基线）**，可以为本研究实跑，
   或按下述资格复用历史运行。它在每代干净重置上下文，保留此前求解器可见的全部产物与标量分数，
   由模型使用原生文件系统/Python 检索，不注入 LoopX packet 或治理台账（§2.2）。
   这定义的是 treatment，不意味着执行成本为零。
2. **Passive LoopX**：worker decision 和 benchmark 合同完全相同，只增加只读 LoopX
   observation 与精简 settlement。
3. **Governed LoopX**：声明过的 LoopX profile 可以影响 continuation、checkpoint、
   replan、recovery 或允许的控制动作。
4. **Mechanism ablation**：只让一个具名机制与 governed parent profile 不同，其他所有
   可控字段保持一致。

Raw-Artifact Reset Baseline 的资格要求：

- 固定 §5.1 的比较 identity，并满足 §5.3，包括相同任务、模型 revision/effort、起点、环境与
  verifier、预算，以及反馈/工具/网络/权限范围。在观察结果前声明重置频率、停止规则和有意改变的
  treatment 条件。
- “历史产物”仅指求解器在该次运行相应时点有权读取的材料。隐藏 reference、答案、verifier
  内部、仅操作者可见的诊断与事后评分材料继续不可读；文件被保留不产生访问权。
- 只有固定输入、treatment、获准产物、完整性、成果和完整成本可独立读回，且足以证明同一匹配
  比较时，才复用历史 arm。只有标量分数或 model family 标签不够；复用历史也不会让原成本归零。
- 按 §6.2 计入检索/探针生成、上下文重置、归档/编排、模型使用、评测/确认、冷却、失败/重试及
  人工介入。覆盖缺失保留 unknown。缺少合格基线、匹配或成本证据不完整时，保留描述性观察与
  另有独立证据的 C0/C1 结果，不声称 C2/C3 增益或完整成本下的帕累托优势。

assisted human 或 simulator intervention 是独立 study family，绝不能呈现为 autonomous
leaderboard arm。

对于 Codex treatment comparison，现有 Passive Baseline Protocol 仍要求匹配的 Codex
goal-mode baseline。benchmark-reference scaffold reproduction 是额外 fidelity row；它不能
替代 attribution LoopX treatment 所需的 same-host baseline。

### 5.3 公平性与 treatment 完整性

对于匹配 cell：

- 固定 task input、environment、verifier、model revision、reasoning effort、budget、
  network/tool envelope 与 starting state；
- 显式声明 runner 与 harness 差异，不能藏在 model name 后面；
- 运行期间不能更改 release、prompt policy、skill set 或 scheduler implementation；
- 两个 arm 获得相同的声明 authority envelope，并由结构化 integrity audit 证明 worker
  无法访问 hidden reference、expected answer、verifier internal 与 post-run grading material；
- 每个 treatment 都产生精简、类型化 receipt，证明哪些机制已 delivery、trigger、accept、
  reject 或未使用；
- treatment 没有送达属于 non-compliance，不是 treatment failure；
- crash、setup failure 与 verifier failure 保留独立的 attempt/failure class；
- 在看到 outcome 前登记 task selection 与 primary metric。

重复比较应使用配对 task 与 seed。每个准备 promotion 的 comparison cell 默认至少
`N >= 5`，但这不是统计功效保证。昂贵 ALE cell 可以采用预先声明的 sequential design，
但 stopping rule 不能依赖当前 effect 是否有利。

### 5.4 结果分层

每个 experiment report 必须分开保存：

- benchmark 原生 outcome；
- LoopX control-plane observation；
- cost 与 latency；
- assisted intervention（如有）；
- treatment-integrity 状态；
- benchmark-integrity 与 arm-authority-parity 状态；
- publication 与 leaderboard eligibility。

内部 control score 可以诊断行为，但不得加到原生 task score 上，也不能把失败任务变成成功。

### 5.5 四层漏斗验证协议

完整原生全预算长跑（例如 EdgeBench 等长程标量研究的 `18h–20h` 单元）的时钟与算力成本过高，不应作为排查基础设施缺陷、未命中 KV-cache 开销或局部代理指标反序的第一道过滤器。每项新控制机制、运行时优化及 benchmark 实验均按研究适用的匹配预算，顺序通过闭环阻塞**四层漏斗验证协议**的**适用阶段**推进。对官方 benchmark 或 leaderboard 可比较单元（cell），基准声明的原生时长仍是强制可比性合同；它不是内部 promotion probe 的研究时长上限。

研究可以预先声明**扩展预算晋升探针（extended-budget promotion probe）**——例如让 `LHTB 2.0` 或 `FrontierCS-2` 运行超过 `10h`——以检验 LoopX 机制是否产生长程优势。这仅在以下条件同时满足时成立：除已注册的 treatment 差异外，每个 arm 使用相同的固定任务、benchmark 环境与 verifier、模型、反馈机会、控制权限上限、停止规则、run profile 和扩展预算；且 runner 能延长执行而不改变 benchmark 的任务或 outcome 语义。若 runner 硬锁时长，必须提供显式、带版本的 run-profile 扩展及其资格验证；不得把较短运行改名成扩展预算证据。

报告必须把 `native-budget` 与 `extended-budget` cell 分开。两者都须在适用时包含匹配的 `Raw-Artifact Reset Baseline`（§5.2）、完整 token、时间、provider、控制与评测成本（§6.2）、完整性审计（§6.5）及不确定性。扩展预算结果可以支撑限定在该预算下的 C2 主张；它既不是官方原生预算结果，也不是 leaderboard-eligible 结果，不能证明原生时长下的等预算帕累托占优，也不得与原生预算 cell 汇总。`N >= 5` 按实际 promotion-condition cell 计算。当任务族或分支具备已证明的 checkpoint 恢复接缝（§8.7）时，在 Tier 3 之前执行有界 Tier 2 checkpoint 分叉；当**不存在已证明的 checkpoint 恢复接缝**时，Tier 2 属于不适用而非伪造分叉——研究保留 Tier 0 与 Tier 1 门禁，改走 **§8.7 从起点匹配（`from-scratch matched-budget`）对照路线**直达 Tier 3，如实报告实际消耗预算，且不得将全新注册运行记为 checkpoint fork 或同状态反事实（$\tau_B(s; a, a_0, \pi)$）：

| 层级 | 典型范围与时长 | 必需证据与核心指标 | 门禁与不可替代边界 |
|---|---|---|---|
| **Tier 0 · 离线不变量与标尺校准** | 零在线模型开销：单测与回归套件、确定性重放与 checkpoint 恢复夹具、`WarmStart` 与评测器 `/context` 预检、容器/认证/网络隔离审计，以及 [`benchmark/proxy_order.py`](../../../benchmark/proxy_order.py) 离线共同面板诊断 | 确定性通过/失败契约、精确产物与源码 digest 绑定、零隐藏评测泄漏，以及共同面板 Kendall $\tau_b$ 与尾部断崖刻画 | 任一项失败即阻止实跑消耗 token；静态与重放验证仅证明 E0 基础就绪度（E1 与 E2 仍须按 §11.2 给出实 runner 实跑回执与重复转换恢复证据） |
| **Tier 1 · 快速效率对齐门** | 低于研究适用预算（原生或预声明扩展预算）的短周期匹配实验（如 `12h–20h` 长程赛道上采用 `--timeout 18000` 的 `5h` 对照，或 `3h–5h` 与 `10h+` 赛道上的等比例更短窗口），按 §5.1–§5.3 对比 `Raw-Artifact Reset Baseline`、静默单会话执行与 `Controller–Worker` + `EpochReset` 相对于锚定基线的表现 | 原生 `score` 对齐度、`time-to-threshold`、轮间协议延迟缺口压缩（如训练结束至下次提交的等待窗口）、`cached_prefix_tokens` 与 `uncached_input_tokens` 稳定性，以及总 token/耗时比上限 | 尽早拦截协议税膨胀或执行退化；短周期效率对齐不能替代完整预算净收益或证明长程无熵增漂移 |
| **Tier 2 · 有界反事实标定（仅在已证明恢复接缝可用时适用）** | 仅当研究已证明所需 checkpoint 恢复接缝（§8.7）时适用：处于研究预算内的短窗口匹配分叉（如剩余上限 `~1h–3h`），从同一静止封存的 `research-checkpoint`（$s_0$）发起，严格固定源码、评测条件（`/context`）与提交冷却；**当没有已证明的恢复接缝时**，不启用 Tier 2、不伪造分叉，直接按 §8.7 从起点匹配比较进入 Tier 3 | 决策邻域 Kendall $\tau_b(s; a, a_0, \pi)$、相对原生 incumbent 的代理假提升率、前沿断崖（`Yardstick`）检出，以及计入完整边际控制/评测成本后的条件净收益 $\Delta J(B \mid s_0)$（checkpoint 研究在准入配对前仍须完成恢复接缝验证） | 在启动全周期多臂组前隔离后期决策与局部标尺保真度；结果以起点 $s_0$ 为条件，不替代从冷启动到终局的全周期对照，且从起点比较不得记为同状态反事实 |
| **Tier 3 · 全周期复现与晋升实验** | 在基准声明的原生时长，或预声明的扩展预算晋升探针下做复现实验（如 `LHTB 2.0` 原生 `3h`、`FrontierCS-2` 原生 `5h`，也可将任一者作为独立的 `10h+` 内部探针；EdgeBench `18h–20h`；`N >= 5` 按实际 promotion-condition cell 计算），既可承接自 Tier 2，也可在缺乏已证明恢复接缝时直接承接 §8.7 从起点匹配路线；含 episode 型 RSI / 标量赛道必配的 `Raw-Artifact Reset Baseline`（§5.2）、完整成本核算（§6.2）及独立完整性审计（§6.5） | 在锚定研究上于所选原生或扩展预算与匹配对照下达成含不确定性界限的 benchmark 原生收益提升或成本归一化帕累托占优（若主张 C3 则还需跨族复现） | Tier 3 单研究在原生或扩展预算下的复现支撑限定于该预算的 C2，跨族复现支撑 C3，C4 产品晋升仍按 §4 单独把关。原生预算 cell 仍是官方可比性路径；扩展预算证据不得报告为原生预算或 leaderboard 结果，也不得与原生 cell 汇总。缺乏恢复接缝而走 §8.7 从起点比较时，上述证据判据均不放松，checkpoint 分叉研究本身的恢复门槛亦保持严格；Tier 0–2 出现退化时须停止归因与重设计，严禁靠堆砌全矩阵掩盖 |

## 6. 测量模型

### 6.1 原生结果

- benchmark score、reward 或 pass result；
- 带不确定性的 task/stratum success rate；
- 官方定义的 benchmark-native sub-score；
- 最终 artifact/verifier outcome；
- submit 与 leaderboard eligibility。

### 6.2 效率

- wall time、model token、provider cost、tool call 与 agent step；
- 与 raw score 同时报告的 score per unit cost/time；
- benchmark 原生 checkpoint 可用时的 reward area under time/step curve；
- 到首个 material delta 和各 score threshold 的时间与成本；
- honest success、exhaustion、blocker 或 no-follow-up 后未使用的 budget。

#### 先核覆盖，再比较成本

复用既有 usage/trajectory owner，每项比较保留来源 revision、单位、范围、观测窗口
和完整性。CLI packet 序列化字节衡量传输量，不能衡量实际消费的上下文、provider
token、缓存处理、金额或验收价值。[#7050](https://github.com/loopx-project/loopx/pull/7050)
的同响应验收共享验证了传输变化，不代表研究总成本按同一百分比下降。

| 观测 | 必须保留的解释 |
| --- | --- |
| Packet 字节与交付上下文 | 分别测序列化、来源读取及实际消费者输入。引用仍须能解析完整适用指令；省略义务得到的小输出不是效率收益。 |
| 模型用量 | 将真实 request 身份及保留的 counter 归属到覆盖的 session/Turn 窗口。核对压缩、重试、镜像记录与累计快照，避免重复计数；显式区分 `cached_prefix_tokens`（温 KV-cache 命中）与 `uncached_input_tokens`（冷 prefill / `EpochReset` 后前缀重建）及输出 token，并分别报告**冷 vs. 温 KV-cache 工况**。请求或尾段覆盖缺失保持未知。 |
| 完整边际成本 | 纳入已测任务工作、控制、评估、恢复及人工注意力，也报告采集／验证开销。未知项阻止完整金额主张；保留取消和失败尝试，不只用成功工作作分母。 |
| 有效成果 | 分别报告保留的最佳有效 native 产物／结果、终态完成与新增已验证提升。原生排名仍由任务拥有；部分分数、Todo 完成或最终文件单独不代表整题成功。 |

[#7054](https://github.com/loopx-project/loopx/pull/7054) 已集成显式观测的未完成 Turn
counter；严格完整会话行为仍是默认。在 main `5550e91bab` 检查点，请求／压缩对账
[#7087](https://github.com/loopx-project/loopx/pull/7087) 仍是提案。两者都不能证明
provider 计费完整或匹配研究收益。通过既有 Research 阅读入口呈现这些边界，不另建
成本账本，也不把字节变化换算成已测节省。

**面向 Agent 的 harness 与规划改动决策准则。** 评估任何候选 harness、上下文策略或
规划机制时，统一以**完整预算记账**下的净终局原生验收成果
$\Delta J(B \mid s_0) = \mathbb{E}[Y_B^\pi - Y_B^{\pi_0} \mid s_0]$ 为准：模型／上下文处理
（显式区分冷/温 KV-cache 工况下的 `cached_prefix_tokens` 与 `uncached_input_tokens`，防止回合中
破坏缓存的改写伪装成序列化字节节省）、控制面与协议税（RPC 往返、必填表单仪式、治理提示词）、
checkpoint 构建、yardstick 造尺／修尺，以及评测／确认计算和冷却等待均计入成本；将负结果、
无差异结果和信息不足实验原样保留在分母中；优先构建可恢复的静默同状态 checkpoint 反事实接续
（$\tau_B(s; a, a_0, \pi)$），而非根据混淆起点状态的观察动作日志做无归因微调。

**跨策略变体的反事实 arm 归因。** 当自适应元策略（例如[联合决策 §5.9](target-yardstick-stride-decisions-v0.zh-CN.md#policy-evolution)
中的 Phase 1 `KL-UCB` arm 选择）在候选 `(target–yardstick, stride, context-stack)` arm
间探索时，单纯统计被选中 arm 的胜率会混淆状态难度与处理效应。应在决策时记录每个 arm 的精确分配倾向度
$p(a \mid s)$，并采用逆倾向度加权 / Horvitz-Thompson 风格的匹配 arm 归因（$\hat{\Delta}_{\text{HT}}(B \mid s)$
或基于共享 checkpoint 兄弟轨迹组的双稳健残差，见 [HELIX](https://arxiv.org/abs/2608.13951)）评估策略对比，
同时核验正概率条件（$p(a \mid s) > 0$）、重叠度诊断与有效样本量（$N_{\text{eff}}$），避免把选择偏差当成因果收益。

### 6.3 长程控制质量

- 物质等价 work-slice 的重复次数；
- replan obligation 之后仍被接受的 idle/maintenance loop；
- trigger-to-context、trigger-to-new-direction 与 trigger-to-material-delta latency；
- evidence 的 delivered、used、contradicted 与 ignored；
- interruption 后的 duplicated work 与 recovery loss；
- stale-state、premature-terminal、repeated-blocker 与 harness-conflict rate；
- durable settlement lag 与 resume quality；
- 把 protocol tax 拆成 model token、control call、wall time 与 attention，不能只看调用占比。

这些 measurement 必须来自 typed observation、receipt、runner event 或 verifier checkpoint。
prose similarity 与 keyword matching 不能成为 semantic truth source。

#### 基于证据的研究片段评估（拟议细化）

可选的[轨迹分析 producer](../../reference/trajectory-assessment.md)将指标向量、固定分母的侧车与 Codex 执行边界具体化。本切片不代表打包产品旅程或独立科学校准已经完成。

原生分数不变时，可能已有有用信息、实际方法变化，也可能只是昂贵活动。分别呈现这些观察；
轨迹评估器或研究图不能替代原生结果、完整性、机制保真或比较资格。

分析单位是**研究片段（research episode）**：有范围的问题或竞争解释、判别实验、实际产物与
观察、后续决定。一段可跨多个模型 Turn；一批输入是一个实验，不按输入数计“成功探索”。
问题、干预或决定变化时切分，不能每次工具返回都切一段。保留未完成、合理重复、恢复及
未分配工作。先固定切分规则，再看实验组标签及最终收益。

呈现指标向量，不给未校准总分：

| 维度 | 分子 / 分母或观察 | 必要限定 |
| --- | --- | --- |
| 原生结果 | 最佳与最终原生结果，有效/无效/缺失提交，到事先声明阈值的时间 | 固定反馈可用时间、来源和评测机会预算，迟到结果不能回写早窗 |
| 信息 | 经独立复核、有效实验改变决定相关不确定性的片段 / 全部符合口径的片段 | 相关性、新颖性、有效性和窄范围反证分开；噪声结果可保留未决 |
| 判别力 | 能区分所声明竞争解释的已完成有效实验 / 符合口径的已完成实验 | 正向代理指标或工作时钟下状态相同，不证明原生迁移或真实墙钟透明 |
| 实际采用 | 有后续机会、且可追踪到产物或行为后果的适用证据 / 有这种机会的适用证据 | 引用、自评、Todo 完成或图边本身不证明采用；尚无后续机会不等于忽视证据 |
| 重复 | 经复核无新信息的同问题/干预/输入片段 / 可评片段 | 合理复现、噪声控制和恢复与冗余工作分开 |
| 成本与覆盖 | 片段及可评数量，墙钟区间、活跃模型/工具工作、控制、评测等待、恢复、缓存/未缓存输入及输出 Token | 未测成本保留未知；祖先 response 去重，但新处理的上下文仍计成本 |

总体片段数 N 已知时，显示核实 n/N、未知 u/N 及覆盖；[n/N, (n+u)/N] 是缺失数据界，
不是统计置信区间。N 未知则不给总体比例。数量比例与资源加权比例是不同估计目标。
并发墙钟取区间并集，资源/等待可保留重叠标签与未分配成本，不重复计时或强造互斥归属。
前缀/seed、接续边际、重复设置及全研究成本分列。

后半程按预先声明的总预算或成熟 checkpoint 规则定义，不能按最后涨分时间倒切。
接续另列源年龄、接续经过时间、剩余预算及评测机会状态。共同窗冻结，未完工作可见，
但不使用未来反馈。信息进展不能抵销未披露的原生退化或更高全成本。

共同证据准则用于基线和处理；缺 LoopX 元数据是可观测性未知，不是零进展。
Todo/replan/Explore 只有连接实际执行和外部产物后才用于机制解释。
关闭 stride 的 LoopX 组不是原生 harness 基线。目的抽样例子不能估计全程有价值探索比例
或因果处理效应。

资格先从可独立复算的源码/输入/提交/反馈、时间与成本绑定开始，再用至少两名独立人工
标注者，报告片段边界、分项一致率、未知覆盖与裁决。冻结准则后，在未参与设计的片段上
测试模型评估器。先遮住实验组与最终分数评设计和决定相关性，再展开执行、采用、结果。
误判集覆盖同代码分差、旧源码、迟到反馈、失效对照、有用负证据/未决实验、合理重复、
基线缺元数据及未完工作；分别测无依据正判与漏掉有用证据。小规模手工试评不是可靠性
估计或合格模型评估器。产品/UX 或代码评审不能替代独立科学标注；按维度报告模型评估器
精确率、召回率与弃权，不靠精选例子的一致性晋升。

初始标注留在 benchmark owner 的只读分析侧车，复用原生结果/board 权威及 Explore
证据和合法关系；不造第二事实图，不从分析文字推闭合，不回灌冻结 solver。
研究侧可按自身契约使用获准私有证据，但产品只接收受众有权读取、安全且带版本和覆盖度
的投影。隐藏 evaluator 材料须同时满足 solver 已终止且评分已完成，绝不回流 solver
上下文或运行反馈。产品把现有分数/时间视图关联到片段、证据及后续采用，在原处展示观察、
推断、未知与版本范围。最小旅程包含证据缺失/拒绝及键盘返回原窗口。合成图和规范证明
设计边界，不证明打包交互、已安装评估器或能力收益；未来运行效果仍须独立已接受契约与资格。

[产品阅读旅程](../../product/use-cases/auto-research/long-horizon-progress-design.zh-CN.md)
给出合成示例、一次选择的详情与独立理解验收。这些是拟议分析和展示要求，不是新的运行
协议、指标晋升或扩展实验的授权。

#### 新实验前的关系采集

[采集与阅读切片](../../product/use-cases/auto-research/long-horizon-progress-design.zh-CN.md#record-relationships-before-the-next-study)
基于 #6648 的全历史提案，不是已经完成资格验证的评估服务。复用普通 Explore
结果回写及其可选关系，保留路线变化背后的证据。区分显式关系、parent 分组与推断
分析；保留有意义的假设、实验及产物身份，不能只统计问题和 finding 数量。
现有 edge writer 缺少直接的证据引用和端点版本绑定。只读分析 sidecar 应保留
可复现的关联并暴露来源缺失；文字摘要不能关闭这一缺口。

若实验要论证关系信息改善了决策质量，启动前须用一个获准真实案例完成结果回写、
replan 前 checkpoint、恢复、接收者读回及下一次可观察动作的资格验证。
单独检查源自 #6648 的打包阅读路径，覆盖正确项目选择、缺失或无效关系、重复回放、
迟到观察及输入变化。产品缺陷尚未关闭不等于科学验证通过。可观测性较弱的原生
结果研究保留较窄的主张范围；不把全部 V12 分析设为其他有效研究的前置条件。

对比各臂须冻结相同的采集指导和成本口径：要求 Agent 组织关系本身可能构成实验
干预，不能等同于被动采集。Checkpoint 捕获不得隐式选择 TurnEnvelope 或其他
输入模式。保留旧冻结运行与未知的基线覆盖。判断记录是否解释了一项决策、能否
独立复核，不能用更多图边替代。研究侧负责来源与主张校准及实际采用；Explore
负责持久化与合法关系；产品侧负责如实阅读。本次文档切片不引入新关系词汇、
运行时强制、付费运行授权或因果效应结论。

### 6.4 人类注意力

仅适用于 assisted study：

- human/simulator attention minutes 与 response latency；
- 真正改变 authority 的 gate 与 status-only interruption；
- accepted、declined、expired 与 unused wishlist item；
- intervention 避免的浪费工作；
- false escalation 与 unnecessary gate rate；
- 固定 intervention budget 下的 value of information。

[研究页人工注意力 observer](../../reference/trajectory-assessment.md#human-attention-in-research-optional)
现在通过既有 pack 与引用 owner 读取有来源的人工介入、分别取并集的主动／等待时间
及标记可避免的介入候选。记录方分类、部分时间覆盖和历史来源保持明确。
合成打包阅读检查验收此读取路径。真实 producer 当前仅验收经过认证、由目标 Goal
pack 与 UTC 时间窗显式绑定的 LoopX Lark `operation.execute` 与 `team.plan` 卡片决定。
该边界保留部分覆盖，把投递到确认记为等待，主动投入和必要性保持未知；为保留单人
记录契约，它拒绝包含多个 principal 的窗口，并将 marker 引入前的保守回填标为 legacy。
未认证、pending/expired、runtime-native approval 的采集，必要性校准及同等验收质量下
的注意力降低仍未验收。

### 6.5 Benchmark integrity 与反作弊

如果某个 arm 可以访问 hidden answer、reference artifact、verifier implementation detail、
post-run grading material，或拥有更宽且未声明的权限 envelope，那么结果即使正确，也不能
成为合格证据。integrity 是独立 qualification 轴，不能在评分后作为一条备注补上。

audit 必须消费结构化 runner fact：mount/file visibility、environment/capability manifest、
network policy、artifact staging phase、tool-access event、verifier invocation ownership 与
cross-arm envelope diff。不得根据模型 prose、command substring，或 solution 与 reference
answer 相似这一事实来推断作弊。

最小 disposition 为：

- `eligible`：声明 envelope 与观测到的 access 均 conformant；
- `quarantined`：证据不完整或尚不能建立 parity；
- `invalid`：forbidden source 可访问、worker 参与 grading，或 arm 存在影响 outcome 的未声明
  authority mismatch。

私有 audit 可以保留 protected evidence pointer 与精确 access event。公开 receipt 只包含稳定
run identity、固定 policy/environment digest、parity status、disposition、reason code 与
redacted evidence reference。公开 receipt 不能把未知的 private audit 升级为 `eligible`。

**反 Reward-Hacking 根因认证守卫。** 除挂载、网络与隐藏 verifier 隔离之外，完整性与验收资格还必须
执行树外确定性的根因认证守卫：核验候选修复是否保持冻结测试框架、未篡改断言与跨留出/对抗性检查的
差分不变量，而非通过跳过测试、放宽容差、硬编码 fixture 输出或评分通道捷径过关。结构化守卫失败结果
（缺少失败到通过证据、未授权测试改动或差分回归）直接记入 `benchmark_integrity_audit_v0` 处置
（`quarantined` / `invalid`），而不依赖求解器文本子串推断作弊。

#### 声明反馈权限与评测时机

完整性资格必须比较实际访问与预注册实验协议。协议包含两个独立选择：solver 能否请求并
收到原生评测反馈，以及独立 evaluator 仅在求解结束后运行，还是也在求解期间采样交付物。
后台采样本身不授权向 solver 返回分数、诊断、日志或评测产物。Solver 自编的本地验证与
访问独立 evaluator 分开处理。

当前 `benchmark_integrity_policy_v0` 实现支持区分网络权限，却无条件要求
`official_feedback_blinded` 与 `verifier_started_after_agent`。它不能为上述全部协议提供
资格判定。这是尚未闭合的 toolkit/runner 契约缺口，不是原生允许反馈构成作弊的证据。
契约及证据交付前，相关 receipt 继续保持未合格；实际为 false 的 boolean 不得填成 true。

下一份有界实现归既有 `benchmark-toolkit` owner：共享 policy 决策进入其类型化 TypeScript
边界，provider 专属观测留在原生 runner。扩展既有 policy 和 receipt，不在 runner 再建
一套 eligibility 判断。保留当前盲反馈、求解后评测的默认行为与负例。显式协议必须在准入
前固定，并与 runner 的实际观测绑定；看到结果后修改协议不能让旧运行获得资格。

验收需要通过真实 runner 和 qualification 入口覆盖反馈/时机的全部四种组合，并包括：

- 允许的反馈只携带 benchmark 声明的响应。隐藏测试、参考答案及 evaluator 实现仍不可
  访问；分数响应不授权读取它们的底层文件或其他 trial。
- 盲反馈后台评测使用 controller 持有的交付物快照与 evaluator。分数存储、提交端点、
  凭证、日志及网络路由均不能形成面向 solver 的反馈通路，resume 后也必须成立。
- Runner 证据把实际身份、挂载、环境和网络规则绑定到本次运行。证据缺失或矛盾仍未合格；
  命令扫描无命中、声明了某个模式，都不能单独证明隔离。
- Provider 凭证排除是独立边界。由 solver 的 OS 用户持有的凭证文件即使权限为 `0600`，
  shell 仍可读取。不能据此声明排除成立，也不能为了准入某种反馈模式而豁免它。
- 反馈消融只改变反馈可用性：任务要求、迭代引导、交付物选择、预算、评测频率及源码固定
  保持一致。获准的 harness 自修复与实际 evaluator 访问分别记录。

此 checkpoint 定义验收，不代表已安装支持，也不新增访问权限。Runner 隔离与协议支持
均仍是结果可计入的前置条件。诊断观察保留原资格状态；后续集成不得改写历史 receipt 或
运行中的实验。

## 7. 架构与 ownership

```mermaid
flowchart LR
  M["固定版本的 experiment manifest"] --> R["Benchmark 原生 runner"]
  R --> H["Native 或 LoopX-governed harness"]
  H --> E["Benchmark environment"]
  E --> V["Benchmark 原生 verifier"]
  H --> O["类型化 LoopX observation 与 receipt"]
  V --> N["原生 score 与 verifier result"]
  O --> A["Benchmark-specific adapter"]
  N --> A
  A --> C["精简 run/result/comparison/report projection"]
  C --> Q["离线分析与 promotion decision"]
```

ownership 遵循这些规则：

- **benchmark** 拥有 task meaning、environment、verifier、native score、submission policy
  与 benchmark version；
- **host harness** 拥有其 model/tool loop 与 provider-native execution；
- **LoopX core** 拥有 provider-neutral goal、Todo、evidence、effect、replan、settlement、
  authority 与 compact benchmark contract；
- **benchmark adapter** 拥有 runner-specific launch、observation、reduction 与 failure
  attribution；
- **research evaluator** 拥有离线 comparison，不得获得 runtime authority；
- maintainers 在独立 product validation 后拥有生产 promotion 权限。

当前 `BenchmarkAdapter` 与 compact read model 是最近的候选 owner，不是冻结架构。LHTB 与
DeepSWE 只有在真实、固定 runner call site 出现，且 pilot 证明哪些现有组件真正有用时，才
新增窄 adapter。修改版 Harbor/Pier 行为留在 adapter boundary；不能因为两个 benchmark
都使用 Harbor-compatible task 就变成 LoopX 通用 lifecycle logic。

### 7.1 从 DeepSWE pilot 孵化 benchmark capability

产品 outcome 不是“运行某个 adapter”，而是：

> 在不暴露受保护任务材料的前提下，产出可复现、通过 integrity qualification 的
> benchmark-native result 与精简 claim receipt。

这是 LoopX `benchmark` capability 的 caller contract。现有 `benchmark_runner` token 仍只是
execution-capacity 声明；它本身不授予 task access、verifier access、submission authority 或
result eligibility。benchmark-specific adapter 是 outcome contract 的 provider，不拥有通用
integrity 或 settlement truth。

第一份 cohesive capability slice 应按以下顺序从真实 DeepSWE pilot 中提炼：

1. 固定 run identity 与 native-runner preflight；
2. arm authority-envelope 声明与 parity check；
3. 私有结构化 integrity audit 与 public-safe receipt；
4. attempt lifecycle 与 failure attribution；
5. controller-owned completion validation；
6. validation 后才允许 accountable writeback 与 spend；
7. native result reduction 与 claim-level projection。

只有 characterization 证明语义一致时才保留已有代码。大型 ledger、带日期的 routing packet、
benchmark-specific prose parser 与未使用 builder，不会因为已经存在就自动成为 capability
architecture。

第一个真实 call site 应先稳定一份小型 private audit contract，再考虑 promotion。代表性
形状是：

```text
benchmark_integrity_audit_v0
  run_identity
  arm_id
  declared_authority_envelope_digest
  observed_access_summary
  cross_arm_parity
  hidden_reference_access
  verifier_material_access
  grading_owner
  disposition
  reason_codes
  private_evidence_refs
```

其公开 projection 排除 `private_evidence_refs`、raw path、tool log、task text、trajectory、
expected answer 与 verifier output。已有 `trajectory_hygiene_summary_v0` 衡量 controller 与
non-material event mix；它不能证明 benchmark integrity，也不能复用为反作弊 oracle。

## 8. 机制研究实验场

### 8.1 分层 stride

[长程 Agent 分层步幅控制 RFC](./hierarchical-agent-stride-control-v0.zh-CN.md)
定义 effect、delivery 与 authority stride。benchmark 应每次只 qualification 一层：

- DeepSWE：repository 调查、实现与验证时的 effect/delivery stride；
- LHTB：delivery stride、checkpoint cadence 和 contradictory verifier evidence 后的纠偏；
- ALE：异构 tool 下的 authority stride 与 cross-surface delivery。

研究应估计 model/work-class-specific response curve，而不是一个全局 tool-call 或 Todo-count
threshold。更宽并不天然更好。

拟议[长作业修订](hierarchical-agent-stride-control-v0.zh-CN.md#75-长作业与决策-checkpoint修订提案)
测试**决策时机**，不延后 Turn 记账。先 shadow capture 一个 provider 的 validated
result/checkpoint 和绑定 monitor；只有通过资格验证的 opt-in arm 才能抑制
unchanged model admission。原生评测、job 资源、deadline 与所有欠付 Turn
settlement 保持一致。测量 observer CPU/IO、模型 token/call、result-to-decision
latency、漏结果、重复执行/debit 与总预算下原生结果。Callback 丢失必须按已声明
observation deadline 恢复。训练更久或 bookkeeping call 更少，单独都不够资格。

### 8.2 Evidence、空转检测与 semantic replan

核心假设是 durable coverage ledger 与 semantic progress observation 能阻止重复 maintenance
工作，并让 replan 产生新的 runnable direction。read receipt 只证明 context delivery。
replan closure 必须是类型化 semantic delta，例如新 surface、hypothesis、probe family、
successor、coverage-backed exhaustion、blocker 或 no-follow-up。

LHTB 是首要动态实验场，因为 partial reward 与 checkpoint 可以显示方向变化是否产生进展。
DeepSWE 验证相同机制能否改善 repository outcome，且不依赖 reward-specific shortcut。
ALE 验证它能否迁移到异构专业工作流。

拟议[实验决策路径](research-exploration-control-plane-v0.zh-CN.md#115-由证据驱动的实验决策修订提案)
把 result adoption 与 cadence 分别验证。固定 session continuity、planning、model
和总预算，对比仅交付 evidence 与 evidence-linked continuation/successor adoption，
独立比较成立后再组合机制。包含有效负证据、inconclusive/conflicting measurement、
失败前置条件、有依据复验、未覆盖的同 family probe 与 input 改变后重开 scope。
除原生结果和成本外，判断实际执行的 next action 是否遵循 scoped result。
Citation/schema compliance 单独不够；压制有用实验的强制 pivot 算失败。
这些是拟议 study，不是当前 C2/C4 evidence，也不授予 job launch 权限。

晚期已验证提升是既有路线在观测条件下仍有有效收益空间的积极信号。单独一段较长
平台期不能证明穷尽，也不足以终止运行。从同一已资格化 checkpoint 出发，在相同
剩余预算、反馈机会和有效性规则下，比较继续当前路线、改变机制及有理由的复验；
无提升和失败接续也纳入分母。这验证的是接续决策；一次晚期突破不能证明由 LoopX
导致，也不授权延长冻结实验。

### 8.3 研究探索与组合

[研究型探索控制面 RFC](./research-exploration-control-plane-v0.zh-CN.md)定义 typed research
node、closure 与 explicit composition experiment。LHTB 的 research-reproduction 任务和
ALE 的分析型 workflow 可以验证 composition candidate 是否改善 coverage 或 outcome。
DeepSWE 可以验证 repository surface 之间的组合，但 pass patch 仍是最终权威。

benchmark feedback 不能直接创建 research graph truth。adapter 把 public-safe evidence
映射为 observation；research contract 决定 node 是 closed、contradicted，还是产生
composition candidate。

### 8.4 Human-attention wishlist

[Human Attention Wishlist RFC](./human-attention-wishlist-v0.zh-CN.md)可以作为 assisted-mode
sidecar 评估。问题不是 agent 能否生成更多 request，而是 bounded、evidence-backed wish
能否在不成为 false gate、不打断 autonomous delivery 的前提下，提高 outcome 或减少每分钟
human attention 对应的浪费工作。

ALE 是最强主实验场，因为专业 workflow 经常有真实 preference 与 expertise leverage。
LHTB 和 DeepSWE 应作为 negative control：大多数 benchmark task 没有合法 human authority
surface，因此 wishlist traffic 通常应为零。

### 8.5 Capability evolution sandbox

benchmark 可以暴露反复出现的能力缺口，但任何 benchmark run 都不能自主 install、promote
或训练 production capability。研究 lifecycle 是：

```text
typed unmet-outcome observation
  -> bounded capability candidate
  -> public-safe implementation proposal
  -> offline/unit qualification
  -> development-task validation
  -> held-out benchmark evaluation
  -> maintainer promotion or rejection
```

wishlist item 可以请求人类提供 expertise、permission 或 optional provider，但不能充当
capability approval。capability candidate 必须按 caller outcome 命名，不能按 benchmark task
或 delivery mechanism 命名。

为了避免 benchmark overfitting：

- discovery 与 evaluation task set 分离；
- task body、hidden verifier detail、trajectory 与 answer artifact 不进入 reusable memory
  或 capability package；
- promotion 要求非 benchmark product validation；
- capability provenance 记录哪些 observation 促成 proposal；
- null 或 harmful candidate 保留为研究结果，不能暗中重试到有利为止。

### 8.6 Post-outcome memory utility

[结果后记忆效用归因 RFC](./post-outcome-memory-utility-attribution-v0.zh-CN.md)可以把经过验证的
benchmark outcome 作为一种 evidence source。trajectory-level reward 不能建立 per-memory
causal credit。给出强 utility 前必须做 holdout replay、记录倾向度的反事实 arm 归因（§6.2），
或针对受 Semantic Duplicate Gate 去重保护的批屏障 `add / revise / retire` 记忆迁移开展有界消融。
benchmark 内容绝不能以污染后续 task 的方式被保留。

<a id="edgebench-budgeted-planning"></a>

### 8.7 EdgeBench 预算内研究规划

**假设。** 按剩余预算结束时的预期验收结果比较有界多步接续，可能比当前 LoopX
策略获得更好的 native 结果。比较包含前置工作、有信息价值的测量和确认时间，
不只看下一步的即时涨分。
[联合决策 §5.8](target-yardstick-stride-decisions-v0.zh-CN.md#budgeted-planning)
定义决策语义，§5.9 定义后续校准/学习路径。这是拟议实验，尚未执行或证明收益。

[目标与理论说明](../../research/budgeted-research-planning.zh-CN.md)解释预算目标、依赖进展、
测量价值与因果比较，其中的[完整闭环案例](../../research/budgeted-research-planning.zh-CN.md#worked-loop)
把决策时证据连到实际采用的工作与终局成果。按这些理由理解实验合同；一次合理的局部决策
本身不是完整预算收益的证据。

#### 首个实现切片

复用现有单 Agent 的 Stride/Yardstick/Explore 路径。固定版本的 benchmark treatment
在当前决策指令中加入 §5.8 的比较：把已有证据支持的接续与少量合理路线比较，
指出依赖和可区分结果的下一边界，然后执行首个连贯切片。证据与预测使用已有 finding
和 plan reasoning；即时选择使用支持的 `next_probe` 与 Yardstick 字段。
不加 v0 不支持的字段、不要求额外模型调用或每 Turn 填表。

首个实现 PR 包含有界指令修改、已有 benchmark 配置/manifest 中显式选择 treatment
的方式，以及一次真实路径的回读/接续场景，展示模型接下来实际做了什么。保持默认行为。
固定实际采用的 policy、源码和投影；更丰富的投影未合并时可用已有详情读取。
源码交付和模型采用只验证路径，不证明效果。双会话 Controller/Worker、数值 fidelity
引擎和学习型策略均非前置条件。后续 schema 修改要有已观察到的 producer/consumer 缺口。

<a id="action-value-episode"></a>

#### 动作价值证据的片段读回

首个实现切片应从前瞻选定的有意义决策点，展示一个可接续的真实片段：
**当时状态 → 事前预测与选择 → 实际工作／消耗 → 返回证据及下一决定 → 冻结终局**。
数据语义见[研究说明 §9](../../research/budgeted-research-planning.zh-CN.md#action-value-evidence)，
owner 与负例见[联合 RFC §5.9、C17–C18](target-yardstick-stride-decisions-v0.zh-CN.md#policy-evolution)。
复用已有 plan/finding/measurement/followthrough；原记录缺失时报告不能恢复，
不事后补造预测，不为补齐片段增加模型或 Native 调用。采集与分析开销进入完整成本。
若全程尚未结束，终局先保留为待关联，在预定终点结算；不为完成读回追加一轮运行。

读回需要明确关键预测有没有被支持或推翻，以及实际下一段工作如何处理它；
有据继续原计划也是采用。两小时后的局部涨分不能充当十八小时终局标签，
未选路线没有结果也不填零。延迟增益保留相关工作链，而非全部归给最后一次 switch。

这条读回证明的是关联与可分析性；合成示例可验证缺失／迟到／修订处理，不能替代真实采用。
正式比较保留全部预选片段，包括失败、取消、无收益和证据不足，避免只展示成功故事。
分别报告预测校准、采用与决策变化、同状态配对差异、从头终局及新任务收益；
前一层通过不自动使后一层通过。学习／校准留出隔离任务、来源 run 或同父分叉家族，
仍沿用下述 pilot 与完整预算合同，不另起一套实验或放宽反馈权限。

#### 可负担的条件效应 pilot

先选三个互补任务类型，使用固定 upstream 版本的任务名称：

| 任务 | 要研究的机制 |
| --- | --- |
| ANN 向量搜索 | 投入不同搜索机制可能经过多步才产生 native 增益。 |
| Ad placement | 本地排序可能与 native 结果冲突；增加本地样本未必消除偏差。 |
| Grid 优化 | 均值更好仍可能违反硬正确性或尾部耗时约束。 |

这些是选题假设，不是新的实测结论。比较两组：**当前 LoopX 策略**和**同一路径加预算内
规划**。两组获得相同的可用证据、资源事实、模型/工具、反馈和验收规则；冻结 context
投影、初始候选、资源争用规则及源码。推理变化是 treatment，其开销计入预算。
不能只给规划组修好的代理指标或额外 native 评测。

一个有界起点是 **3 题 × 2 个独立产生、前瞻选定的 checkpoint × 2 组 × 3 小时
= 36 个额外 worker 小时**。另报状态生成、控制和评测成本。每题的两个来源 run、
checkpoint 规则和分配都在结果产生前选定，不挑有利峰值。小 pilot 用于筛查机制，
不足以单独支持一般性收益结论；启动前冻结资源上限。

沿用[同状态接续边界](hierarchical-agent-stride-control-v0.zh-CN.md#matched-research-continuation)
估计同状态反事实差异
$\tau_B(s; a, a_0, \pi) = \mathbb{E}[Y_B^{a,\pi} - Y_B^{a_0,\pi} \mid S_0 = s]$，
而非用混淆了起点状态的观察频率给动作排序：复制 workspace 不等于共享 research state。
候选/frontier、已验收 incumbent、证据、memory、待返回结果、可用预算及 native 提交历史/cooldown
必须可等价恢复，同时使用新的 run 身份并继承不可变来源关联。优先选无待处理结果的静默 checkpoint
以减少歧义。[适配器](../../../benchmark/edgebench/README.md)目前不保证 native judge 重启/cooldown
连续性（已合入 `main` 的 [#8499](https://github.com/loopx-project/loopx/pull/8499) 及
C1 集成分支上的 [#8480](https://github.com/loopx-project/loopx/pull/8480) 仅验证带受信
`--validation-command-json` 的单 worker `--worker turn-resume` 执行与原唤醒恢复，不构成
checkpoint 分叉恢复证明）；准入配对前验证所需恢复接缝。
若不可用，则改成从头匹配比较并报告真实预算，不能把新注册会话称为 checkpoint fork；
这不要求先构建通用 replay 平台。

保留 native cooldown 和终局选择。如果三小时容不下有用的多步路线及协议允许的确认，
将 pilot 标为信息不足，为下一次预注册实验调整时长，不放宽 cooldown 或事后增加
评测机会。有效配对只估计该 checkpoint 后三小时的条件效应，不能证明从头运行
十八小时的策略效应。

#### 完整预算收益与后续细化

区分候选泛化和控制策略泛化。运行中可以按冻结的 treatment 使用 Native 反馈；
冻结策略是冻结如何响应反馈的规则，不是禁止适应。用来调参、筛选该规则的任务与结果，
属于开发证据，不是独立迁移测试。新任务确认使用冻结的控制策略，保留独立候选检查与
控制策略留出任务的区别；同题重复 seed 不能替代任务覆盖。

pilot 有用后，从头比较**强 Official 接续、当前 LoopX、选中的规划 treatment**，
按 task/model/seed 匹配，单次预算十八小时。确认性结果采集前冻结重复次数、资源
上限、具有实际意义的改善/非劣效界限、终局选择和分析方法。保留第 5 节要求的基线
证据；局部 pilot 不能替代完整证据计划。报告 6/12/18 小时曲线，以十八小时 native
结果为主；首提/启动优势与持续接续收益分开。早期落后可能换来后期提升，但事后
看到突破不能证明当时坚持合理。

采用 native 验收结果及冻结的 best/final 规则，不用最高本地分数或未经评测的最终
workspace。按预先声明的处理保留正确性失败、未完成评分、取消与覆盖缺失。每项
结果绑定精确候选、evaluator/input 和提交身份。报告配对效应与不确定性、首次验收
改善时间、完整 token/墙钟时间、控制及评测成本。不把原始 QPS 和无关任务分数相加；
报告分任务效应，聚合只用 benchmark 声明的归一化规则。

把行动前预测与真实方法、资源、中间证据及终局结果对照，区分预测价值、实际采用、
信息与确认收益。分析延迟收益时关联相关工作序列，不自动只归给最后一步；观察关联
仍不是因果结论。只有具体疑问值得时，再增加可负担的 lookahead 深度或校准消融，
不一开始铺开全因子矩阵。在对比 Phase 1（`KL-UCB` + 批屏障记忆）与 Phase 2 Checkpoint-Forked
`Segment Flow-GRPO`（基于 $O(1)$ 状态投影的 $\Delta T$ rollout；[联合决策 §5.9](target-yardstick-stride-decisions-v0.zh-CN.md#policy-evolution)）
或评估 `KeepRaw` / `FoldToReceipt` / `EpochReset` 策略时，须与原生终局分数一并报告倾向度加权
Horvitz-Thompson arm 对比（§6.2）、冷/温 KV-cache token 拆分及反 Reward-Hacking 根因认证通过率。

重复终局收益达到冻结的界限与不确定性要求，且无不可接受的正确性、资源或权限
回归，才扩大实验。保留负结果及不确定结果。冻结选中策略后再测 held-out 任务和
工作负载；被自适应查询的 native 反馈属于开发证据。校准预测和学习型分配必须在
同样完整预算下超过已资格化的当前模型策略。benchmark 证据本身不授权 production
推广或把原始题目数据用于训练。

## 9. Benchmark 集成计划

### 9.1 ALE

扩展已有 ALE adapter，不能创建并行集成。第一份合作 package 应包含：

1. 精确 upstream revision 与 provider/deployer characterization；
2. 在 public、license-compatible slice 上复现 native no-LoopX 结果；
3. passive LoopX trajectory/result reduction，并保持 outcome parity；
4. 一个具有 preregistered hypothesis 的 governed recovery 或 stride experiment；
5. 当 ALE maintainers 认为有用时，提供 upstream-friendly harness/deployer 或
   trace-conformance patch。

长期协作可以共同构建 scalable task pipeline：一类反复出现的真实工作、task-generation
template 与一致 verifier。LoopX 应贡献 harness 和 longitudinal evaluation 专长，不能主张
自己不具备的 domain authority。

### 9.2 LHTB

固定 repository、Harbor modification 与 `continue_until_timeout` 语义后才新增 adapter。
第一份 package 应包含：

1. oracle smoke 与一个 native Terminus-2-compatible reproduction；
2. final/checkpoint reward reduction，且不保留 raw verifier output；
3. passive stall/repetition 与 protocol-tax characterization；
4. 一个独立 semantic-replan ablation；
5. runner-to-adapter conformance test，区分 solver、verifier 与 infrastructure failure。

LoopX 只把 verifier feedback 当作此 benchmark 提供的 evidence，不得把它泛化成生产控制面
authority。

### 9.3 DeepSWE

characterize native subset run 与官方 result reduction 后才新增 Pier/Harbor adapter。
第一份 package 应包含：

1. deterministic public task sampling 与固定 Pier configuration；
2. native mini-swe-agent reproduction，用于 scaffold parity；
3. 测试 Codex 或其他 host 时，显式声明 CLI harness comparison；
4. 在相同 task/model/budget cell 上运行 passive/governed LoopX arm；
5. 报告 code change、verifier、cost、token 与 step，不把 task solution 留在 reusable state。
6. 任一 arm 成为 claim-eligible 前，完成 authority-parity 与 anti-cheating audit；
7. 采用 controller-owned Todo completion validation 与 accountable settlement，复用
   [PR #3229](https://github.com/huangruiteng/loopx/pull/3229) 已证明的通用 invariant。

DeepSWE 也是第 7.1 节 benchmark capability 的第一孵化环境。pilot 应一次提炼一个 cohesive、
经过测试的 seam；不能整体保留 legacy benchmark 目录，也不能在真实 call site 提出需求前
先重写整个目录。

### 9.4 StartupBench

固定 upstream revision、任务集与 rubric 合同后才新增 adapter。第一份 package 应包含：

1. deterministic public task sampling 与固定 workspace/参考材料；
2. 在 license-compatible slice 上做 native no-LoopX reproduction，并与公开
   rubric score 对齐 outcome parity；
3. passive LoopX trajectory/result reduction，不把任务场景、参考答案或生成
   artifact 留在 reusable state；
4. 一个带 preregistered hypothesis 的 governed delivery/recovery experiment；
5. authority-parity audit，把 Agent-as-Judge 框架视为 benchmark 原生证据，
   而不是生产 oracle。

StartupBench 材料必须留在 LoopX 公共 state、memory 与 skills 之外；只有紧凑的
qualification receipt 与 artifact 级 evidence pointer 可以进入控制平面。

### 9.5 LoopsBench

固定 repository revision、任务集、Docker image 与 verifier 语义后才新增 adapter。
第一份 package 应包含：

1. oracle smoke 与一次通过内置 adapter 的原生 reproduction；
2. 在不保留原始 verifier output 的前提下 reduction incomplete/partial/complete
   verifier outcome；
3. passive stall/repetition 与依赖图有序工作的 characterization；
4. 在固定多单元任务上做一个 semantic-replan ablation；
5. runner-to-adapter conformance 测试，区分 solver、verifier 与 infrastructure
   失败，并做干净的网络/容器隔离 attestation。

verifier 分层是 benchmark 合同：LoopX 应把它当作该 benchmark 提供的 evidence，
不得泛化为生产 completion 语义。

### 9.6 WideSearch

固定 dataset revision、检索窗口与 judge model 后才新增 adapter。第一份 package 应包含：

1. 通过 Harbor adapter 做 deterministic task generation，固定 split 与 judge
   configuration；
2. 在 public slice 上做 native no-LoopX reproduction，Item F1 parity；
3. passive LoopX reduction，在 `widesearch-permitted-solving` 策略下记录
   loopback/external network evidence，且不削弱 fail-closed 的受限资源拒绝；
4. 一个带 preregistered hypothesis 的 governed evidence-gating experiment
   （citation/URL/date/number 验证）；
5. anti-cheating audit，覆盖检索窗口固定与原始网页内容对 reusable state 的污染。

外部网络访问是 benchmark 原生 `permitted_solving`；不得成为通用生产网络
authority，也不得绕过任何模式下保持 fail-closed 的受限资源拒绝。

## 10. 协作合同

benchmark 协作应产生可 review 的 upstream value：

- 保留 benchmark 原生 task 与 verifier 语义；
- adapter 与 runner change 可以独立测试；
- 对 versioned trace、checkpoint 与 result field 达成一致，而不是解析 prose log；
- 发布精确 experiment manifest 与 claim boundary；
- 分离 benchmark-maintainer review 与 LoopX product promotion；
- 适合时把通用 runner/conformance fix 贡献给 upstream；
- 根据具体工作为 task author、benchmark maintainer、adapter author 与 research
  contributor 提供 attribution；
- 发布 null result、harness tax 与不兼容 comparison；
- 永不暴露 private task、licensed asset、hidden reference、credential、raw trajectory
  或私人协作材料。

目标不是 fork 出每个 benchmark 的 LoopX edition，而是让 LoopX 成为行为规范的 harness
participant，其结果可以被 benchmark maintainer 复现和审计。

## 11. 工程建设计划

上面的研究合同定义 benchmark 结果可以证明什么；本节定义仓库应该如何建设、验证和
运行这些工程。两条阶梯刻意保持正交：

- **工程 readiness** 描述可复用 contract、runner seam、evidence boundary 与运行路径
  是否已经实现并通过 qualification；
- **主张等级（C0--C4）** 描述实验最终可以对 LoopX 说什么。达到某个工程阶段不会
  自动提升研究主张等级。

### 11.1 Ownership 分层

每个 benchmark integration 都应从最可复用到最具体地分成以下层：

1. **Provider-neutral toolkit**
   - 负责 typed permission、source/artifact boundary、integrity receipt、runtime
     observation、experiment-board projection、countability gate 与 public-safe
     post-run contract；
   - 不授予 runner、model、Docker、verifier、upload、submission 或 publication authority。
2. **Native runtime bridge**
   - 负责支持的 harness 所使用的真实 host transaction，例如 native Codex Goal transport
     与 continuation lifecycle；
   - process、environment 与 task bridge authority 仍归 runner 所有。
3. **Benchmark adapter**
   - 负责 task provisioning、benchmark-native lifecycle、verifier invocation、score
     reduction、checkpoint 语义与 benchmark-specific failure attribution；
   - 必须导入 toolkit contract，不能重新实现 generic state 或 integrity logic。
4. **Study 与 analysis layer**
   - 负责 manifest、preregistered arm selection、paired comparison、uncertainty 与
     offline interpretation；
   - 不得授予 runtime authority，也不得重写 benchmark-native result。

不要为了让 runner 可安装，就创建第二套 active benchmark package、generic score authority，
或 benchmark-specific capability。新增 module 必须有真实 caller、明确 owner、聚焦 contract
和同一变更中的 validation surface；否则应明确拆成后续阶段。

### 11.2 工程 readiness 阶段

在 PR、contributor task 与 pilot update 中统一使用以下阶段。它们是 delivery gate，不是
release promise：

- **E0：Contract 与 boundary foundation**
  - 记录 typed schema 与 ownership 决策；
  - public/private 和 authority boundary 有 negative coverage；
  - 不要求 live benchmark run。
- **E1：Native runner conformance**
  - 一个固定的 public-safe runner path 能对 synthetic 或获准 task slice 完成 preflight、
    execute、verify 与 reduce；
  - source、runtime、treatment 与 integrity receipt 在不包含 raw task material 的情况下
    生成；
  - setup、solver、verifier 与 scoring failure 保持可区分。
- **E2：Campaign operations**
  - experiment-board identity、concurrency admission、exact-job observation、runtime
    continuity、terminal closeout 与 safe reconciliation 能覆盖重复 transition；
  - provider 可以恢复或 quarantine invalid run，而不改变 score authority。
- **E3：Matched-study readiness**
  - baseline、passive、governed 与 ablation arm 有声明过的 manifest；
  - task/model/harness/budget identity、treatment delivery、integrity 与 countability
    独立检查；
  - paired analysis 与 stopping rule 在 outcome inspection 前注册。
- **E4：Replication 与 promotion readiness**
  - 一个命名机制在第二个 benchmark family 复现，或形成记录清晰的 null result；
  - protocol tax、uncertainty、authority risk 与 public/private handling 经过 review；
  - non-benchmark product qualification 与 maintainer promotion 仍是独立的必需 gate。

当前仓库最强的是 E0--E2；E3 是下一阶段工程与研究目标，E4 仍是未来 promotion gate。
一个 adapter 可以在工程上达到 E1，但其 study 仍然只有 C0；如果 E2 runtime evidence
不完整，C2 result 也不成立。

[共享 Codex 研究 runtime](../../../benchmark/runtime/RUNTIME.md) 是
LHTB/SWE-Marathon 原生桥接的工程检查点：共享 trial 初始化，复用产品的
heartbeat、Turn 和 Goal 执行，并保留原生验证。合成 Harbor conformance
只验证这条工程路径；E3 matched study 和 E4 跨 benchmark 结论仍需独立验收。

任务入口是独立的消融轴：runner 预写执行 Todo，或模型通过产品 `todo plan`
检查点进行规划。规划先于所选执行驱动，复用 Goal planner 和 Todo 增量契约，
消耗 phase 总预算但不计作 advancement。验收须读回任务身份和真实 Todo，保留
阻塞状态，并披露独立的规划会话；合成任务通过不能证明与交互式 `$loopx` 启动
等价，也不能证明规划效果提升。

当前 adapter 提示边界将默认 native EdgeBench wrapper 收敛到任务、工具和评测
context，并移除共享 benchmark 规划策略前缀。保留简短的目标与完成条件提示：
持续进行有价值的优化；实现、测试通过和提交本身不代表目标完成。不再重复通用的
停止、预算耗尽或 blocker 提醒；任务自身要求和 Core 首次交付契约保持不变；可选 native Goal
续跑不再额外要求提交前先证明改进。Native 提交提示在周期采样间隔为正或为零时
都不包含周期采样说明；原间隔配置、host 采样与选择行为不变。保留手动/终态提交、
结果与源码身份绑定和可恢复性提示。
Blind 与 best-only 提示按已解析的 runner 间隔保留自动采样说明，不扩大各模式声明的反馈范围。
这是新 run 的行为变化，须独立于反馈模式固定版本。提示交付和读回只验证工程边界；能否更早
获得有用反馈、能否改善结果，仍是尚未验证的 E3 研究问题。

已合入 `main` 的 [#8499](https://github.com/loopx-project/loopx/pull/8499) 补齐了
EdgeBench 显式单 worker `--worker turn-resume` 入口（配合受信 `--validation-command-json`，
沿既有 journal、校验与结算通过原唤醒恢复丢失回复，同时保持默认 runner 与 schema 不变；
[#8480](https://github.com/loopx-project/loopx/pull/8480) 记录对应的 C1 集成分支验证）。
这只验证 E1/E2 执行与恢复接缝；不证明 §8.7 所需的静默 checkpoint 分叉恢复等价、E3/C2 匹配预算净收益
（$\Delta J(B \mid s_0) > 0$），也不代表 C1 默认 schema 切换。

### 11.3 必需的 delivery slice

每个 benchmark engineering PR 或 contributor task 都应声明一个有界 slice，包含：

- caller outcome 与 owning layer；
- schema 或 transition contract，包括 illegal state；
- 一个真实或 synthetic call site；
- characterization 以及 negative/mutation coverage；
- compact public-safe receipt 或 projection；
- private-input boundary 与 artifact classification；
- 精确的 validation command 与 expected disposition；
- 链接回本文的文档，而不是把 benchmark-specific truth 复制进 generic toolkit docs。

优先交付完整的 vertical seam，而不是宽泛的 inactive framework。例如，adapter 应先证明
一个 native preflight 和一个 official-result reduction，再考虑添加没有 caller 的通用
campaign scheduler、大型 ledger 或 benchmark-family abstraction。

### 11.4 社区贡献路由

社区贡献者可以在公开 synthetic slice 和可复用 contract 上安全工作：

- adapter lifecycle 与 result-reduction fixture；
- integrity、source、artifact 与 authority-parity negative test；
- experiment-board transition、reconciliation 与 concurrency reducer；
- public-safe trajectory 与 case-insight projection；
- manifest validation、matched-pair analysis、uncertainty 与 protocol-tax tooling；
- 对 benchmark maintainer 友好的 trace 或 runner conformance fix；
- 明确 claim level 与 non-goal 的文档和 example。

Live task、hidden verifier、raw trajectory、credential、official submission、未公开比较
和 leaderboard operation 仍由 maintainer 负责。Contributor task 必须写明目标 base branch、
最小有用 slice、non-goal 与 validation plan；RFC 或 direction tracker 本身不授权实现。

### 11.5 工程 readiness review

在称一个 slice ready 之前，reviewer 应回答：

1. 行为由 toolkit、native runtime、benchmark adapter 还是 offline evaluator 拥有，代码
   布局是否表达了这个 ownership？
2. 是否有真实 caller 执行新 contract？如果没有，提案是否应该停留在 RFC/fixture，而不是
   变成 production structure？
3. invalid、incomplete 或 authority-mismatched run 能否 fail closed，并且不泄露私有数据、
   不会静默变成 countable？
4. public receipt 是否足够解释 classification，而无需复制 raw evidence？
5. benchmark-native score 与 LoopX control observation 是否仍然分离？
6. validation 是否覆盖 negative path 和下一种可能 mutation？
7. 这项工程最多支持哪个 C-level claim，还缺什么证据？

该 review 是普通工程 hygiene 的一部分，不授权 live run、leaderboard submission、capability
promotion 或修改 LoopX default。

## 12. 研究计划里程碑

### M0：RFC 与 source registry

- 采用 portfolio、claim ladder 与 experiment contract；
- 本地登记 durable source authority，不提交私人链接；
- 后续修改时让现有 benchmark roadmap 与本文保持一致。

### M1：原生复现与 adapter conformance

- 每个 benchmark 固定一个 public-safe task slice；
- 复现 native outcome 与 lifecycle；
- 证明 compact reducer 不改 score，也不读 forbidden artifact；
- characterize 当前 DeepSWE pilot，按已证明的 caller value 选择、删除或替换 legacy
  benchmark 组件；
- 为首个 paired cell 产出 arm-authority parity receipt 与 private integrity audit；
- 不发布 LoopX uplift claim。

### M2：Passive observability baseline

- 比较 native 与 passive LoopX arm；
- 建立 outcome parity，并测量 protocol tax、recovery artifact 与 failure attribution；
- 只有 integrity eligibility 成立后才接受 outcome parity；
- 在 governed experiment 前修复 measurement gap。

### M3：第一批 governed experiment

- DeepSWE：一个 delivery-stride 或 recovery hypothesis；
- LHTB：一个 semantic-replan/stall hypothesis；
- ALE：一个 cross-surface continuity 或 authority-stride hypothesis；
- 每个机制保持独立 comparison。

### M4：复现与跨 benchmark 分析

- 带不确定性地重复准备 promotion 的 cell；
- 在第二类 benchmark family 上验证同一 typed mechanism；
- 发布 failure-mode heterogeneity，而不是只报告 pooled mean。

### M5：Human attention 与 capability evolution

- 在固定 attention budget 下运行 assisted study；
- 在 held-out task 上评估 capability candidate；
- promotion 前要求 maintainer review 与 non-benchmark canary。

## 13. 验收标准

满足以下条件时，本 RFC 才算成功：

1. 每个 benchmark experiment 都有固定 identity 和原生 outcome；
2. native、passive、governed、ablation 与 assisted arm 无法混淆；
3. treatment delivery/use 可以通过 typed receipt 观测；
4. setup、solver、verifier 与 official-score failure 保持分离；
5. protocol tax 以 token、time、cost、call 与 attention 衡量；
6. control metric 不能覆盖 benchmark failure；
7. benchmark-specific behavior 留在 adapter；
8. benchmark material 不能暗中进入 reusable memory 或 capability；
9. capability claim 声明其 claim level 与 uncertainty；
10. negative/null result 是一等 program output；
11. public artifact 不含私人协作上下文或原始受保护 benchmark 材料；
12. run 成为 claim-eligible 前，独立审计 hidden-reference、verifier-material 与
    authority-envelope access；
13. 只有 current-pilot characterization 证明合同后，才复用现有 benchmark 代码；
14. production promotion 需要 benchmark 证据之外的 product qualification。

## 14. 非目标

- 一个通用 long-horizon score 或 leaderboard。
- 替换 benchmark-native harness、grader 或 submission rule。
- 把更多 Todo、evidence row 或 control call 当成能力。
- 用 task-specific prompt/policy knowledge 优化一个 benchmark。
- 把 hidden task、trajectory 或 verifier feedback 喂给 training。
- 从 benchmark run 自动安装 capability 或修改 LoopX default。
- 要求 ALE、LHTB 与 DeepSWE 使用同一个 runner implementation。
- 在实验改变 harness 时主张 model capability。

## 15. 风险与缓解

| 风险 | 缓解 |
|---|---|
| Harness tax 覆盖所有收益 | governed trial 前先跑 passive arm，并拆分 overhead。 |
| Model 没有遵循 treatment | typed delivery/use receipt；分类为 non-compliance。 |
| Benchmark-specific policy 泄漏到 core | adapter ownership 与 cross-benchmark typed contract。 |
| Cherry-pick task/seed | 预先声明 task stratum、paired run 和 negative selection。 |
| ALE 广度让研究功效不足 | stratified slice 与 fixed stopping rule sequential design。 |
| LHTB verifier cadence 变成通用 oracle | checkpoint 语义留在 adapter，并在其他 benchmark 复现。 |
| DeepSWE 污染 capability/memory evolution | 严格 discovery/holdout split，不保留 task 内容。 |
| 某个 arm 可以看到 hidden answer 或 verifier material | 结构化 authority-envelope parity 与 access audit；quarantine 或 invalidate 该 run。 |
| Legacy benchmark 抽象决定新 capability | 只把它们当候选；仅保留当前 pilot 证明的行为。 |
| Rich trajectory 泄露 private/protected material | compact public-safe reducer 与显式 read boundary。 |
| 一个机制打包多个行为变化 | combined profile 前先做 single-mechanism ablation。 |
| Research policy 获得生产 authority | offline evaluator 与 maintainer promotion gate。 |

## 16. 开放研究问题

1. 哪些 benchmark-native checkpoint 足够频繁，既能做因果分析，又不改变 agent 行为？
2. provider 间 model/tool latency 差异很大时，应如何估计 protocol tax？
3. 哪些 typed progress observation 能从 terminal/SWE task 迁移到异构 CUA workflow？
4. host-delivered evidence 何时优于 model-initiated read，何时会造成 context overload？
5. adaptive stride policy 能否跨 task stratum 泛化，还是应保持 model/work-class profile？
6. wishlist 改善 ALE outcome 而不鼓励依赖人类帮助所需的最小 intervention budget 是多少？
7. 在一个 benchmark 中发现的 capability candidate，有多少能通过 held-out 与
   non-benchmark qualification？
8. benchmark maintainer 与 harness researcher 如何共享 trace schema，同时不抹平有意义的
   harness 差异？

## 17. RFC 维护协议

这是活的研究 RFC，不是冻结的 benchmark 快照。

- benchmark 事实只依据官方 paper、repository、site 与 versioned runner contract 更新；
- benchmark version 变化写入带日期的 decision log；
- 私人协作材料留在本地 authority registry，只提升泛化后的 public-safe contract；
- capability 设计以当前真实运行实践优先于旧 LoopX benchmark note/code，同时 upstream
  native contract 继续拥有 benchmark truth；
- 只有具备 LoopX owner contract 与 falsifiable benchmark hypothesis 的机制才能加入本文；
- 只有提供不同 validity dimension 且有 reproducible runner/verifier path 的 benchmark
  才能加入组合；
- canonical contract 替代旧实验 schema/runner note 时，应删除 stale material。

### 决策日志

| 日期 | 决策 |
|---|---|
| 2026-08-16 | 采用 ALE、LHTB 与 DeepSWE 作为互补初始组合；区分能力论证与机制研究；要求原生 outcome 与 typed treatment integrity。 |
| 2026-08-16 | 以当前 DeepSWE pilot 驱动 LoopX benchmark capability 设计；legacy code/research 只作为复用候选，并加入结构化反作弊与 authority-parity qualification。 |
| 2026-08-23 | 增加工程 readiness 阶梯与有界 delivery-slice 规则，将仓库建设与 C0--C4 研究主张分开跟踪。 |
| 2026-08-25 | 把 StartupBench、LoopsBench 与 WideSearch 加入 benchmark primer 与集成计划，作为第二组互补 trio；每个 benchmark 必须在原生 metric space 报告，且 benchmark 材料不得进入可复用的 LoopX state。 |
| 2026-10-16 | 将[反馈优先观察](https://github.com/loopx-project/loopx/blob/1d60e7edb2a05fe048767444f872934c3adef992/deprecate/benchmark-legacy/edgebench/feedback-first-observations-20261016.md)归入历史报告；运行器源码子集与配置投影修复仍属 E0/E1，混合处理、中断和进行中的观察不关闭 E2/E3，也不分离单一规划效应。通用 guard 重入放宽待受影响调用方独立验证。 |
| 2026-11-15 | 确立 Bitter-Lesson 边界与五类受治理控制面失败机制（§2.2），要求 episode 型 RSI / 标量优化赛道的 C2/C3 主张纳入匹配且保留完整成本记账的 Raw-Artifact Reset Baseline（新实跑或合格历史复用，§5.2），并采纳 2026-11 Benchmark 组合优先级排序（§3.8）：**P0**（`EdgeBench`、`FrontierCS-2`、`LHTB / LHTB 2.0`、`LoopsBench`）、**P1**（`SWE-Marathon`、`PaperBenchX` 优先于 `PaperBench`、`ALE` 区别于 `ALE-Bench`、`WideSearch`、`KernelBench` / `AlgoTune`）、**P2**（`ALE-Bench`、`StartupBench`、`MLE-bench`、`tb-science` 仅保留单次迁移样本——因 CI 锁定 `28800s` 预算与 100% 二值 `reward.txt` 排除出 RSI），以及 **仅作对照 / 降级**（`DeepSWE`、`SWE-bench Pro`、`CORE-Bench`、`ScienceAgentBench`、`BixBench`、`FrontierScience`、已废弃 `RE-Bench`）；多臂扩展以统一 `benchmark/runtime/` + Stop-hook E0–E2 就绪及 Linux x86\_64 / GPU 宿主机为前置门槛。 |
| 2026-11-22 | 确立闭环阻塞的**四层漏斗验证协议**（§5.5：Tier 0 离线不变量与 `benchmark/proxy_order.py` 校准仅证 E0 -> Tier 1 低于适用预算的快速效率对齐门 -> 在 §8.7 恢复接缝已证明时启用 Tier 2 静止检查点反事实标定，不存在已证明恢复接缝时保留 §8.7 从起点匹配比较路线而不伪造 checkpoint 分叉、亦不放松恢复验证 -> Tier 3 在原生 benchmark 时长或独立的预声明扩展预算探针下复现晋升，如 LHTB 2.0 原生 `3h`、FrontierCS-2 原生 `5h`、二者任一 `10h+` 扩展探针、EdgeBench `18h–20h`，区分单研究 `C2` 与跨族 `C3`）。原生预算是官方可比性与 leaderboard 合同，不是内部研究时长上限；扩展探针必须匹配所有 arm，只能报告限定于所选预算的 C2，且不得汇总或改名成原生 cell。这样既不降低 §4 C2–C4 主张门槛与 §11.2 就绪门禁，也能提前剪枝运行时与协议退化，并诚实检验长程优势。 |
| 2026-12-08 | 将 `Infrathon`（`arXiv:2611.11995`、`InfrathonX/Infrathon`）作为 **P1** 级 GPU 长程 AI Infra RSI 候选基准纳入 §3.8（外部 benchmark 总数更新为 `21` 个），明确其与 EdgeBench 同源的 SForge 架构（`sforge/` `Apache-2.0` 与外部不入仓的 `PolyForm-Noncommercial-1.0.0` `tasks/`/裁判隔离）、三类外部资产类别与逐任务 launcher 预检边界（按任务 manifest 提供的受控 `Infrathon/Infrathon` 资产且与公开 Work fixtures 区分、按固定修订号与各自许可独立缓存的上游 HF 模型权重，以及 `infrathon/infrathon` 基础镜像配合本地 holdout 层与 quality-control 校验归档生成步骤）、四层 Hopper GPU 硬件门槛（`0` 纯 CPU 题；`11/25` 支持单卡 `--shared-gpu`，含 `2` 个 `24h` 推理系统任务与 `9` 个 `12h` 算子任务；累计 `21/25` `<=2` 卡）、§5.2 Raw-Artifact Reset Baseline + §6.2 `SFORGE_LLM_JUDGE_MODEL` 完整边际成本记账 + 单一硬件卡型可比性约束（`H100` 与重标定 `H20 96 GB` 不混算），并将任何云端/GPU 实跑门控于统一 SForge 试点 E0–E2 就绪及 owner 显式 GPU 预算授权。 |
| 2026-12-25 | 将 `RSIBench-Infra`（`arXiv:2611.24395v2`、`GenSI-THUAIR/RSIBench-Infra` @ `bb77cf14c9b1`、`MIT` 许可）作为 **P1** 级 Harbor 生态 GPU AI Infra 长程候选基准纳入 §3.8（外部 benchmark 总数更新为 `22` 个，与 SForge/`PolyForm-Noncommercial-1.0.0` 的 `Infrathon` 互补），严格区分论文 Full `20` 题（`16` 推理 + `4` 训练，最高 `32` 卡 GPU/NPU）与实际开源的 `RSIBench-Infra-Lite` `5` 道单卡 H200 推理题（跨 SGLang/vLLM/vLLM-Omni；排除训练/语音/具身/实时视频评估器），记录部分覆盖（`Claude Opus 5.5` HTTP 400 拒答）与 `<1.0x`/门禁归零反例、`8h`（`28800s`）求解 + `/logs/submission/submit_oci.tar.gz` + `54000s` 独立验证器 + GRM 否决裁判（`succ_quality.toml`，默认 `openai/gpt-5.6-sol`）+ 解析 SOL 归一化 `sol_score`、`configs/harbor-modal.yaml` `3x H200` 与 `--local-mode` `1x H200` 及 `baseline_policy` 差异、Git 仓 `open-lite-data.json` Modal Volume 与 Harbor Hub `rsibench-infra/rsibench-infra-lite` + `RSIBENCH_MODEL_CACHE_DIR`/`RSIBENCH_OFFLINE` 资产边界、提出 `C2`/`C3` 前先核验带 GRM 的 Oracle 对等性与 §5.2/§6.2 及 `H200`/`H20` 严禁混算约束、防污染禁拷上游题目/题解/轨迹/金丝雀，并将任何云端 Modal H200 或外部裁判 API 实跑门控于统一 `benchmark/runtime/` Harbor 入口就绪与 owner 显式预算批准。 |

## 18. 参考资料

- [Agents' Last Exam 项目](https://agents-last-exam.org/)
- [Agents' Last Exam 论文](https://arxiv.org/abs/2606.05405)
- [Agents' Last Exam 评估框架](https://github.com/rdi-berkeley/agents-last-exam)
- [Long-Horizon Terminal Benchmark 仓库](https://github.com/zli12321/LHTB)
- [LHTB benchmark report](https://zli12321.github.io/LHTB/index.html)
- [LHTB 论文](https://arxiv.org/abs/2607.08964)
- [DeepSWE 项目与 leaderboard](https://deepswe.datacurve.ai/)
- [DeepSWE 论文](https://arxiv.org/abs/2607.07946)
- [DeepSWE 运行指南](https://deepswe.datacurve.ai/run)
- [StartupBench 项目](https://startupbench.github.io/)
- [StartupBench 论文](https://startupbench.github.io/assets/StartupBench.pdf)
- [StartupBench arXiv](https://arxiv.org/abs/2608.17800)
- [LoopsBench 项目](https://loopsbench.ai/)
- [LoopsBench 仓库](https://github.com/microsoft/Loopsbench)
- [LoopsBench 论文](https://arxiv.org/abs/2608.00267)
- [LoopsBench 数据集](https://huggingface.co/datasets/LoopsBench/LoopsBench)
- [WideSearch 项目](https://widesearch-seed.github.io/)
- [WideSearch 仓库](https://github.com/ByteDance-Seed/WideSearch)
- [WideSearch 论文](https://arxiv.org/abs/2508.07999)
- [WideSearch 数据集](https://huggingface.co/datasets/ByteDance-Seed/WideSearch)
- [EdgeBench 仓库](https://github.com/ByteDance-Seed/EdgeBench)
- [FrontierCS-2 项目](https://frontier-cs.org/)
- [FrontierCS-2 仓库](https://github.com/FrontierCS/FrontierCS-2)
- [FrontierCS-2 论文](https://arxiv.org/abs/2610.29932)
- [SWE-Marathon 仓库](https://github.com/abundant-ai/swe-marathon)
- [SWE-Marathon 论文](https://arxiv.org/abs/2606.07682)
- [PaperBenchX 仓库](https://github.com/UniPat-AI/PaperBenchX)
- [PaperBenchX 论文](https://arxiv.org/abs/2610.39744)
- [PaperBench 参考实现](https://github.com/openai/frontier-evals/tree/main/project/paperbench)
- [PaperBench 论文](https://arxiv.org/abs/2504.01848)
- [KernelBench 仓库](https://github.com/ScalingIntelligence/KernelBench)
- [KernelBench 论文](https://arxiv.org/abs/2502.10517)
- [AlgoTune 仓库](https://github.com/oripress/AlgoTune)
- [AlgoTune 论文](https://arxiv.org/abs/2507.15887)
- [Infrathon 项目](https://infrathonx.github.io/)
- [Infrathon 仓库](https://github.com/InfrathonX/Infrathon)
- [Infrathon 论文](https://arxiv.org/abs/2611.11995)
- [Infrathon 数据集](https://huggingface.co/datasets/Infrathon/Infrathon)
- [RSIBench-Infra 项目](https://rsibench-infra.github.io/)
- [RSIBench-Infra 仓库](https://github.com/GenSI-THUAIR/RSIBench-Infra)
- [RSIBench-Infra 榜单仓库](https://github.com/rsibench-infra/rsibench-infra.github.io)
- [RSIBench-Infra 论文](https://arxiv.org/abs/2611.24395v2)
- [ALE-Bench (SakanaAI) 仓库](https://github.com/SakanaAI/ALE-Bench)
- [ALE-Bench 论文](https://arxiv.org/abs/2506.09050)
- [MLE-bench 仓库](https://github.com/openai/mle-bench)
- [MLE-bench 论文](https://arxiv.org/abs/2410.07095)
- [Terminal-Bench Science 项目](https://www.terminal-bench-science.ai/)
- [Terminal-Bench Science 仓库](https://github.com/harbor-framework/terminal-bench-science)
- [SWE-bench Pro 仓库](https://github.com/scaleapi/SWE-bench_Pro-os)
- [SWE-bench Pro 论文](https://arxiv.org/abs/2509.16941)
- [CORE-Bench 仓库](https://github.com/siegelz/core-bench)
- [CORE-Bench 论文](https://arxiv.org/abs/2409.11363)
- [ScienceAgentBench 仓库](https://github.com/OSU-NLP-Group/ScienceAgentBench)
- [ScienceAgentBench 论文](https://arxiv.org/abs/2410.05080)
- [BixBench 仓库](https://github.com/Future-House/BixBench)
- [BixBench 论文](https://arxiv.org/abs/2503.00096)
- [RE-Bench（已废弃）仓库](https://github.com/METR/RE-Bench)
- [RE-Bench 论文](https://arxiv.org/abs/2411.15114)
- [Meta-Harness 论文](https://arxiv.org/abs/2603.28052)
- [Meta-Harness 仓库](https://github.com/stanford-iris-lab/meta-harness)
- [RRSI 论文](https://arxiv.org/abs/2609.24972)
- [RRSI 仓库](https://github.com/google-research/rrsi)
- [Harness Updating Is Not Harness Benefit](https://arxiv.org/abs/2605.30621)
- [Agentic Harness Engineering (AHE)](https://arxiv.org/abs/2604.25850)
- [Self-Harness](https://arxiv.org/abs/2606.09498)
- [Reward Hacking Benchmark (RHB)](https://arxiv.org/abs/2605.02964)
- [DuoDiscover 论文](https://arxiv.org/abs/2610.17184)
- [AgentFlow 论文](https://arxiv.org/abs/2510.05592)
- [HELIX 论文](https://arxiv.org/abs/2608.13951)
- [AlphaEvolve 论文](https://arxiv.org/abs/2506.13131)
- [Darwin Gödel Machine (DGM) 论文](https://arxiv.org/abs/2505.22954)
- [Darwin Gödel Machine 仓库](https://github.com/jennyzzt/dgm)
- [LangChain: Improving Deep Agents with harness engineering](https://www.langchain.com/blog/improving-deep-agents-with-harness-engineering)
- [Vercel `d0`: We removed 80% of our agent's tools](https://vercel.com/blog/we-removed-80-percent-of-our-agents-tools)
- [METR: Recent frontier models are reward hacking](https://metr.org/blog/2025-06-05-recent-reward-hacking/)
- [Anthropic: Demystifying evals for AI agents](https://www.anthropic.com/research/demystifying-evals-for-ai-agents)
- [Anthropic: Effective harnesses for long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents)
- [Anthropic: Harness design for long-running application development](https://www.anthropic.com/research/harness-design-long-running-apps)
- [LoopX：上下文交付研究](https://loopx-project.github.io/loopx/blog/context-delivery/)
- [LoopX：EdgeBench 反馈与记忆研究](https://loopx-project.github.io/loopx/blog/edgebench-feedback-and-memory/)
- [LoopX：EdgeBench 长程修复研究](https://loopx-project.github.io/loopx/blog/edgebench-long-horizon-repairs/)
- [前沿科学研究计划 v0](./frontier-science-research-program-v0.zh-CN.md)
- [探索性 benchmark 行为发现](../../reference/benchmark-behavior-findings.md)
- [Benchmark 研究工作区](https://github.com/huangruiteng/loopx/blob/main/benchmark/README.md)
- [DeepSWE 研究实践](https://github.com/huangruiteng/loopx/blob/main/benchmark/deepswe/README.md)
- [旧 Benchmark 历史](https://github.com/loopx-project/loopx/tree/54d42da44283bb414b24f71d16642c25cbcaf5dd/deprecate/benchmark-legacy)
- [长程 Agent 分层步幅控制 v0](./hierarchical-agent-stride-control-v0.zh-CN.md)
- [研究型探索控制面 v0](./research-exploration-control-plane-v0.zh-CN.md)
- [Human Attention Wishlist v0](./human-attention-wishlist-v0.zh-CN.md)
- [结果后记忆效用归因 v0](./post-outcome-memory-utility-attribution-v0.zh-CN.md)
