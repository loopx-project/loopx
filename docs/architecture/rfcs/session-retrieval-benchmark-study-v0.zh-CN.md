# RFC：有界 Session 检索机制研究与评测计划 v0

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** Partial（M0 Tier-0 套件与 `promptMode` 解耦已在 `#11513` / `#11515` 合入；独立仓库 `LoopX-SessionBench` 已发布；Stage 1B 双模型家族 Go 门禁开放）
- **作者 / 责任人：** LoopX Research 与 Benchmark Toolkit 维护者
- **创建：** 2026-12-11
- **最近规范修订：** 2026-12-24
- **实现基线：** `fe528b4beb`
- **相关契约：** [Worker Session 检索能力](worker-session-retrieval-v0.zh-CN.md) · [长程研究计划](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#6-测量模型) · [Obelisk Session 证据 Provider](obelisk-session-evidence-provider-v0.zh-CN.md) · [显式 Todo 接续：阶段 A](cross-session-memory-substrate-v0.zh-CN.md) · [结果后记忆效用归因](post-outcome-memory-utility-attribution-v0.zh-CN.md) · [LoopX-SessionBench](https://github.com/loopx-project/LoopX-SessionBench)（[Agentic 检索 RFC](https://github.com/loopx-project/LoopX-SessionBench/blob/main/docs/AGENTIC_RETRIEVAL_RFC.zh-CN.md)）
- **语言镜像：** 本文与 [English](session-retrieval-benchmark-study-v0.md) 互为语义镜像。

## 文档地图与维护约定

第 1–10 节定义收敛后的 `v0` 研究契约与验收标准，第 4 节说明 `main`（`fe528b4beb`）已有基线，第 11 节定义分阶段门禁，第 12 节记录待决事项。本机制研究契约（`交付成熟度：Partial`）记录已合入的 M0 工具链，同时维持运行时默认值不变（`promptMode=off`），在双模型家族 Stage 1B 配对实验通过第 9 节门禁前不构成能力增益声明。

## 1. 决策摘要

1. **将 `v0` 机制研究收敛为面向已合入 Workbench 有界检索（`#10814`）、基于真实长程轨迹决策点的自包含配对评测。** 在将 `worker-session-retrieval` 从默认关闭的手动排障工具推进到自动提示准入之前，在从复杂长程轨迹提取的冻结决策点上检验：有界检索（`A1`）相比仅控制状态（`A0`）与全量历史注入（`A3`），能否在通过率非劣、完整成本受控的前提下显著降低重复死路率或上下文重建开销。
2. **将核心 `v0` 评测与尚未构建的外部跨宿主桥接解耦。** 在当前 `main`（`fe528b4beb`）上，`WorkbenchSessionRetrievalProvider`（`#10814`）已合入，而 `packages/loopx-obelisk` 目前仅服务于 `decision-context` 的单任务召回（`host-session:codex:<thread-id>`），尚未对接 `worker-session-retrieval` 四步 SPI。因此 `A0`、`A1`、`A3` 与最小人工核验证据诊断臂（`D_oracle`）构成 `v0` 必测核心矩阵；外部 `@obelisk-apps/cli` 对照臂（`A2a` / `A2b`）及多小时 Linux `EdgeBench` 运行降级为可选/后续扩展项，不再阻塞 `v0` 评测落地。
3. **拆开归因“信息发现瓶颈”、“信息使用瓶颈”、“触发策略”与“KV-Cache 成本结构”。** 基于 `#11513` 已完成的 Workbench 提示词注入与后端开关解耦，对比 `A1` 在类型化情境门控（`T_gated`）与常驻被动提示（`T_passive`）下的表现；用 `D_oracle` 区分“没搜到/未发起查询”与“拿到证据仍未采纳”；并按“同执行器前缀 KV-Cache 复用”与“跨执行器零共享缓存交接”分层核算 `A3` 成本。
4. **严格执行行动前决策点冻结、有害采纳记账与零开销哨兵门禁。** 在接手方采取行动前冻结决策点，物理隔离本地私有 `.local/` 轨迹回放与脱敏公开合成题，显式统计采信过期/错误旧诊断的有害采纳率，并要求无需历史召回的常规哨兵任务在 `T_gated` 下保持零提示词抖动。

## 2. 问题与动机

长程单/多 Agent 循环、跨 Harness 订阅切换与同 Goal 协作在跨会话边界时容易丢失关键执行证据：

- 前序 Worker 或前一段宿主会话在暂停、报错或切换模型/订阅前，已通过具体工具退出码排除了多条诱人死路（或留下了未经核验的完成声明）；仅看到单行摘要的接手会话要么把失败探针重跑一遍，要么盲信过期诊断。
- 反之，直接塞入原始长对话会冲垮代码上下文：[Obelisk](https://github.com/tommy0103/obelisk) 的公开评测（[obelisk#39](https://github.com/tommy0103/obelisk/issues/39)、[obelisk#46](https://github.com/tommy0103/obelisk/issues/46)）表明，单次注入 `25–51k` 字符整条消息在 SWE 重试上与无记忆基线持平，检索无关 Agent 跨任务归档收益为 `0.0 pp`（`34/68` 对 `34/68`），且相同被动提示下不同模型的查询率从 `100%` 跌至 `31%`。

`worker-session-retrieval` `v0` 聚焦检验三个核心实证问题：

- **H1（同 Goal 交接与跨会话查证）：** 基于精确任务/交接血缘的四步有界检索（`locate -> timeline -> search -> read-slice`），能否在子任务交接、跨模型/跨订阅接力及同 Goal Peer 核查中减少死路重走并识破过期/不完整工作。
- **H2（有界结构化切片 vs 全量历史 / 原始倾倒）：** `<= 420` 字符/条与 `<= 3.4k` 字符/次搜索封顶（配合排除 Tier-3 原始转储与折叠连续报错）能否保住准确率，并在无法共享前缀 KV-Cache 的跨执行器交接场景下显著优于 `A3` 全量未缓存输入成本。
- **H3（类型化情境门控 vs 常驻被动提示）：** `T_gated` 能否拉高应查情境下的有效 `uptake`，且不在常规单轮任务上产生常驻提示词税。

## 3. 范围与非目标

### 研究范围内（`v0`）

- 面向 `worker-session-retrieval` 的配对决策点回放协议、真实轨迹转夹具提取规则、四阶召回/采纳漏斗指标及 Go/No-Go 门禁。
- Stage 1 离线确定性检查（Tier-0，`<15s`）与跨两个不同模型家族的在线配对决策点评测（`M4a` 跨会话交接/Peer 诊断 + `M4b` 强噪音失败死路重试 + 零召回常规哨兵）。
- 信息发现 vs. 信息使用诊断分离（`D_oracle`）以及区分缓存命中的完整成本记账。

### 非目标（`v0`）

- 不更改任何运行时默认开关，不改变 Goal/Todo 权威状态，也不允许检索回执替代独立验证器。
- 不将安装外部 AGPL `@obelisk-apps/cli`、开发跨宿主 Obelisk 四步 SPI 桥接器或运行 18 小时 Linux `EdgeBench` 集群实验设为完成 `v0` Stage 1 评测的前置阻塞项。
- 不复制或引入 Obelisk 代码，不直读 `~/.obelisk` SQLite 文件，也不向仓库提交私有本地轨迹。

## 4. `main`（`fe528b4beb`）已有基线

- **测量与比较权威：** [长程 Harness Benchmark 与研究计划](long-horizon-harness-benchmark-research-program-v0.zh-CN.md)已定义最小比较身份（§5.1）、`Raw-Artifact Reset Baseline`（§5.2）、含缓存效应的完整成本记账（§6.2）及结果后记忆效用归因（[`post-outcome-memory-utility-attribution-v0.zh-CN.md`](post-outcome-memory-utility-attribution-v0.zh-CN.md)）。
- **已合入的 Workbench 有界检索与 M0 卫生检查（`#10802`、`#10814`、`#11513`、`f1d3985a4b`）：** `apps/workbench/packages/daemon/src/worker-session-retrieval.ts` 与 `bin/loopx-context session` 已在 Workbench SQLite `events` 上实现覆盖 `workers`、`handover`、`peers` 的默认关闭有界检索。`#11513`（`f9c9c022b1`）已将 `promptMode`（`off | gated | passive`，默认 `off`）与后端 `enabled` 开关解耦，并补齐 `--todo-id` 与多值 `--event-kind` 对等性；`f1d3985a4b` 加固了远程 CLI 参数解析、类型转换与实时吊销校验。
- **已合入的 M0 Tier-0 套件（`#11515`，`2f6099a1b2`）：** `benchmark/microbench/m4_session_retrieval.py`、`m4_workbench_harness.mjs`、`m4_contribute.py`、`m4_cases/` 与 `benchmark/tests/test_m4_session_retrieval_microbench.py` 已实现确定性离线 Tier-0 检查（`python -m benchmark.microbench.run --tier 0 --suite m4`）。由于 `benchmark/microbench/models.py`（`DoubaoExecToolClient` / `execute_loopx_cli`）仅执行 Core `loopx` CLI 结构化判定（`M1–M3`）而不挂载 Workbench Unix 套接字，Stage 1B 在线决策点实验仍须挂载隔离的 Workbench 守护进程套接字回放底座（同时保留 `M1–M3` 及常规零召回修复题作为回归哨兵）。
- **独立长历史基准仓库（[`LoopX-SessionBench`](https://github.com/loopx-project/LoopX-SessionBench)）：** 由 `benchmark/microbench/m4_cases/OPEN_EVALUATION.md`（`6a1a018d14`、`1ee79a88dd`）路由引流。`LoopX-SessionBench` 负责公开长历史 Core/Long/Native 任务面板、证据移除对照审阅规则与多阶段 Agentic 检索器构建 RFC（[`docs/AGENTIC_RETRIEVAL_RFC.zh-CN.md`](https://github.com/loopx-project/LoopX-SessionBench/blob/main/docs/AGENTIC_RETRIEVAL_RFC.zh-CN.md)）；`loopx/benchmark/microbench/` 负责 Workbench Provider Tier-0 检查与隔离的 Workbench Unix 套接字 Stage 1B 配对决策点回放。
- **相邻召回表面：** [`turn-memory`](../../../loopx/capabilities/turn_memory/README.zh-CN.md)（`#10828`）与 [`packages/loopx-obelisk`](../../../packages/loopx-obelisk/README.md)（`decision-context` 单任务召回）作为独立可选扩展存在，目前在 `main` 上均尚无配对在线基准数据。

## 5. 实验设计：对照臂、诊断臂与触发方式

每个配对单元须逐字段匹配[上位研究计划 §5.1 的完整最小比较身份](long-horizon-harness-benchmark-research-program-v0.zh-CN.md#51-比较单位)，并额外固定 `reasoning_effort`。仅允许预先登记的实验臂和触发模式变化。缺失或未知字段须显式记录为 `null`，严禁配对。

### 5.1 `v0` 核心对照臂与可选扩展臂

| 实验臂 | 层级 | 定义 | 载荷与成本策略 |
| --- | --- | --- | --- |
| `A0` · `control_state_only` | **`v0` 核心** | 基线 Goal/Todo 状态与紧凑交接/任务摘要；禁用一切会话原文检索 | 零会话正文 Token |
| `A1` · `loopx_bounded_sqlite` | **`v0` 核心** | 已合入的 Workbench `loopx-context session`（`locate` / `timeline` / `search` / `read-slice`） | 默认 preview-first；`<= 420` 字符/条、`<= 3.4k` 字符/次搜索、`<= 8k` `read_slice`；排除 Tier-3 原始转储；折叠连续重复报错 |
| `A3` · `full_history_ceiling` | **`v0` 核心** | 注入全部获准前序会话文本 / §5.2 `Raw-Artifact Reset Baseline` | 信息量与上下文上限锚点；分别核算同执行器前缀缓存复用与跨执行器未缓存输入成本 |
| `D_oracle` · `minimal_verified_evidence` | **核心诊断** | 仅直接提供截止时刻已可见、经人工核验的最小关键证据片段（计入输入 Token，隐藏解法） | 估计证据可用性的效用上界，用于分离“发现瓶颈”（`A1` vs `D_oracle`）与“使用瓶颈”（`D_oracle` vs `A0`） |
| `A2a` / `A2b` · `obelisk_raw_cli` / `obelisk_via_loopx_spi` | **可选扩展** | 独立进程 `@obelisk-apps/cli`（原生整条消息返回 vs. 经 LoopX SPI 封顶折叠） | 仅在测试 Workbench 之外的跨宿主原生 JSONL 历史时启用（`M4b` / 外部轨）；离线 CI 与 `v0` 核心门禁默认跳过 |

在权限、可见证据与预算完全一致的子集上，可额外记录一条与既有 `loopx-context history` 原始轮次翻页入口的诊断对照（无法对齐的样本单列）。诊断臂绝不替代 `A1` 晋级门禁。

### 5.2 触发准入消融（在 `A1` 上对照）

- **`T_passive`（常驻被动提示）：** 每轮系统上下文均列出检索命令语法，由模型自主决定何时查询。
- **`T_gated`（类型化情境门控）：** 常规轮次不注入任何检索提示（保持静态前缀缓存逐字节不变）；仅当检测到类型化情境（`handoff_or_peer_gap`、连续 `>= 2` 次同类失败的 `replan_repetition`，或子任务报错交回/待核验完成声明）时，注入单行检索提示。

## 6. 验证漏斗与基于真实长程轨迹的任务面板

```text
Stage 1A: Tier-0 离线确定性门禁 (<15s，零模型开销)
  -> Schema、作用域/生命周期拒绝、混合退出码、分页预算、提示词模式对等性与求解器防泄漏检查
Stage 1B: Tier-1 配对决策点在线回放 (2 个独立模型家族 + 零召回常规哨兵)
  -> M4a 跨会话交接与 Peer 查证 (12 对探索样本 -> 冻结确认集)
  -> M4b 强噪音失败死路重试 (12-24 对样本)
延后的 Stage 2 (v0 之后，仅在申请 C4 默认开启或跨周期自动召回时触发):
  -> EdgeBench 中期静止 Checkpoint 分叉 (1h-3h) 与黄金集完整预算验证
```

### 6.1 基于长程轨迹提炼的决策点面板（`Stage 1B`）

从真实复杂长程多轮/多会话运行中的失败、交接与跨会话核查轨迹中提炼冻结决策点：

- **私有回放与公开合成夹具隔离：** 原始本地长程轨迹严格留在被忽略的 `.local/` 目录。从中提炼保留工具交错、干扰噪音、被替代旧指令、误导性旧诊断与长段无关历史的公开安全合成题；在派生样本**之前**按原始任务或 PR 家族切分调优集与盲测集，校验合成后诱人死路假设依然成立，并将 `.local/` 真实回放与合成题结果分列报告。
- **行动前冻结决策点：** 在接手会话采取行动**之前**锁定仓库版本、环境、Goal/Todo 状态、交接摘要、获授权历史上界（`maxSeq`）与剩余轮次/Token 预算，剔除截止时刻之后的结果与验证器内部状态（`benchmark_integrity_audit_v0`）。

任务切片（在两个不同模型家族上独立配对运行——例如主力 Codex/GPT 宿主模型 + 另一模型家族如 Gemini/AGY 或 Ark Flash——严禁跨模型合并刷分）：

1. **`M4a_handoff_and_peer_diagnosis`（`12` 对探索决策点）：** 冻结前序或同 Goal Peer 会话（`Session A` 在排障多模块缺陷或跨订阅交接时已凭具体退出码排除诱人死路，或留下过期/未完成声明，仅交接简短摘要），由接手方 `Session B` 在固定预算内执行，对比 `A0`、`A1/T_gated`、`A1/T_passive`、`D_oracle` 与 `A3`。
2. **`M4b_noisy_dead_end_retry`（`12–24` 对决策点）：** 冻结含超大 Tier-3 噪音输出与真实根因线索的首轮失败会话，重置工作树后在新会话重试（对比 `A0`、`A1`、`D_oracle`、`A3`；测试跨宿主 Obelisk CLI 时可选加跑 `A2a`/`A2b`）。
3. **零召回常规哨兵：** 同批联跑无需任何历史召回的单轮直通修复题（及适用时的 `M1–M3` 控制面回归检查），核验 `T_gated` 在常规任务上的零提示词/Token 税。

死路与有害采纳记账规则：

- 条件未变且无新增信息时重复已证伪假设，每个合格决策点最多计一次无效死路重试（排除必要复现与修改后的验证）。
- **有害采纳率（harmful adoption rate）**：有明确动作证据表明接手方采信了过期或错误旧线索且被独立反证推翻；分别以全部分配决策点（ITT）和实际采纳子集为分母报告，归因不明样本单列。

### 6.2 延后的 Stage 2（`EdgeBench`，`v0` 之后）

基于 Linux SForge 的多小时 `EdgeBench` 中期静止 Checkpoint 分叉（`1h–3h`）与完整预算黄金集运行，移出 `v0` 必做交付，仅在后续 RFC 提议将能力设为默认开启（C4）或接入跨周期优化自动召回时作为晋升门禁。

## 7. 隐私、许可证与求解器隔离边界

1. **AGPL-3.0 隔离（仅针对可选臂 `A2a`/`A2b`）：** Obelisk 为 AGPL-3.0-only，LoopX 为 Apache-2.0。可选 Obelisk 实验臂仅通过子进程调用实验者自行安装的未修改版 `obelisk` CLI，绝不直读 `~/.obelisk/obelisk.sqlite` 或引入 Obelisk 代码。所有离线 CI 与 `v0` 核心矩阵（`A0`/`A1`/`D_oracle`/`A3`）在未安装 `obelisk` 时必须完整运行并干净通过。
2. **求解器视图与公开产物卫生：** 冻结历史仅保留截止时刻前求解器合法可见的观测；入库产物须通过 `assert_public_safe_payload` 校验。

## 8. 回滚与围栏

所有评测驱动严格限制在 `benchmark/` 与私有 `.local/` 清单内，`worker-session-retrieval` 保持默认关闭。任一实验臂若出现越界读取（越界拒绝率 `< 100%`）或哨兵退化，立即中止晋升并维持默认关闭的纯手动围栏。

## 9. 测量指标、统计方法与 Go / No-Go 门禁

遵循[`post-outcome-memory-utility-attribution-v0.zh-CN.md`](post-outcome-memory-utility-attribution-v0.zh-CN.md)，每个实验单元分列四维指标：

| 评估维度 | 必测指标 | 归因规则 |
| --- | --- | --- |
| 原生终局结果 | 任务独立测试通过率 | 任务原生独立验证器为唯一真相 |
| 死路规避与错误卫生 | `repeated_dead_end_rate`、`cost_to_grounded_successor`、`harmful_adoption_rate` | 仅认类型化工具/动作轨迹，不采信模型自评文本 |
| 发现 vs. 使用四阶漏斗 | `eligible_situations` -> `uptake_rate` -> `adoption_rate` -> `attributed_uplift`（联合对照 `A1`、`D_oracle`、`A0`） | 同时报告全样本意向分析（ITT）与实际查询子集 |
| 区分缓存的完整成本 | `total_processed_tokens`（拆分 `cached_prefix_tokens`、`uncached_input_tokens`、`output_tokens`）、`peak_context_tokens`、单次返回字符数、`latency_ms`、`100%` 越界拒绝率 | 分层报告同执行器前缀缓存复用与跨执行器零缓存交接成本 |

**统计协议：** 在两个模型家族上统一锁定 **`repeated_dead_end_rate`** 为唯一预注册的主要效率指标。当 `A0` 提前失败而 `A1/T_gated` 借助有界检索成功完成任务时，成功运行天然比提前中止的 `A0` 处理更多 Token，因此相对失败 `A0` 的绝对 Token 数受通过率混杂。将完整处理 Token 数、分层缓存输入 Token 与墙钟耗时保留为强制次级成本护栏（对比 `A1/T_gated` 与 `A1/T_passive`、`A3`，并要求零召回哨兵的 Token/墙钟开销 `<= 5%`）。将首批 `12` 对 `M4a` 样本作为探索试点，在确认性实验前按独立任务家族冻结非劣界值、样本量与停止规则。二值通过率采用配对精确 McNemar 检验与 95% Bootstrap 置信区间；连续成本与死路率采用配对 Wilcoxon 符号秩检验与配对 Bootstrap CI。零查询、负结果与超时运行全部保留在分母中。

### Go / No-Go 门禁

| 决策门禁 | 必需验收证据 | 未达标或证据不足时的后果 |
| --- | --- | --- |
| `v0` Stage 1（`M2` 情境门控准入就绪度） | Tier-0 离线检查 100% 通过；在两个评测模型家族上各自独立检验，`A1/T_gated` 相对同模型配对 `A0` 通过率均非劣（置信下界高于负非劣界值），预注册主要效率指标 `repeated_dead_end_rate` 显著下降，且具备完整的 Provider 实报遥测；越界拒绝率 `100%`；零召回哨兵通过率零回退且 Token/墙钟开销增幅 `<= 5%`（次级成本护栏对比 `A1/T_gated` 与 `A1/T_passive`、`A3`；`A1/T_passive` 仅作触发诊断报告，禁止择优刷分） | `worker-session-retrieval` 维持纯手动模式（`promptMode=off`），不推进自动门控提示，也不进入 Stage 2 |
| 可选跨宿主 SPI 评估（`A2b` vs `A1` / `A2a`） | `A2b` 在准确率/Token 上优于 `A2a`，且提供 `A1` 无法覆盖的跨宿主冷召回净收益 | 不开发、不推进跨宿主 Obelisk 自动会话接入 |
| 产品默认开启考量（C4，`v0` 之后） | Stage 1 通过 + 延后的 Stage 2 `EdgeBench` 增益复现（`N >= 5` 单元）且哨兵零退化 + 独立维护者 RFC 审批 | 能力维持默认关闭 |

## 10. 运行可复现性约定

每次评测产出带版本签名的清单与公开安全汇总，绑定数据集摘要、Git 提交、Workbench/Provider 版本、精确模型 ID 与 `reasoning_effort`、提示词模式（`off | gated | passive`）、缓存命中 Token 明细、缺失遥测计数（保留 `null`，绝不填 `0`）以及兼容 `experiment_board.py` 的配对统计表。

## 11. 规范性交付计划（收敛后的 `v0`）

| 里程碑 | 准入条件 | 准出证据 |
| --- | --- | --- |
| M0 · 评测前解耦卫生与 Tier-0 夹具 | **已在 `main` 落地（`#11513`、`#11515`）** — `promptMode`（`off \| gated \| passive`，默认 `off`）已与后端 `enabled` 解耦；M4 Tier-0 夹具套件与 `LoopX-SessionBench` 协作分流已合入 | `python -m benchmark.microbench.run --tier 0 --suite m4` 与 `benchmark/tests/test_m4_session_retrieval_microbench.py` 在 `<15s` 内全绿（路由、越界拒绝、混合退出码、切片翻页、求解器防泄漏、公开安全载荷扫描） |
| M1 · Stage 1 配对决策点研究 | **开放** — 需在两个独立模型家族上通过隔离的 Workbench Unix 套接字在线回放底座完成评测，具备完整的 Provider 实报遥测与干净零召回哨兵 | 完成核心矩阵（`A0`、`A1` `T_gated`/`T_passive`、`D_oracle`、`A3`）+ 零召回哨兵的配对报告与明确 Go/No-Go 结论（通过前维持 `promptMode=off`） |
| `v0` 之后（延后） | M1 通过 Go 门禁，且后续 RFC 申请 C4 默认开启或跨宿主扩展 | 可选 `A2a`/`A2b` 跨宿主面板及/或 Stage 2 `EdgeBench` Checkpoint 分叉与黄金集完整预算报告 |

**2026-12-26 评估结论：暂不晋升。** [在线回放工具](../../../benchmark/microbench/m4_live_replay.py) 已随 #12364 合入。真实 Workbench 套接字和 CLI 测试验证了调用链。单模型家族试点采用估算 Token，无法证明两族各自达标或哨兵开销符合 §9。保持手动检索（`promptMode=off`）。确认性运行前按独立任务族冻结非劣界值、样本量和停止规则。两族分别提交五臂配对结果、Provider 实报用量和零召回哨兵开销后再评估。

## 12. 待决事项（已收敛）

1. **团队共建长程轨迹提取格式对齐——已解决 / 收敛：** 公开长历史任务 Schema、证据移除对照规则与独立贡献者审阅现由 [`LoopX-SessionBench`](https://github.com/loopx-project/LoopX-SessionBench) 与 [`benchmark/microbench/m4_cases/OPEN_EVALUATION.md`](../../../benchmark/microbench/m4_cases/OPEN_EVALUATION.md) 承载，`loopx` 仅负责 Workbench 专属的 Tier-0 检查与 Stage 1B Unix 套接字回放夹具。
2. **确认性 `M1` 签收的最小值得投入效应量：** 建议在满足第 9 节 `repeated_dead_end_rate` 统计显著性的基础上，要求通过率非劣且 `repeated_dead_end_rate` 相对下降 `>= 20%`，零召回哨兵开销 `<= 5%`，且次级成本相对 `A1/T_passive` 与 `A3` 有界受控。

---

## 附录 A. 决策与执行记录

- **2026-12-16（`#10853`）：** 接受初始有界 Session 检索机制研究契约。
- **2026-12-17（`#11512`）：** 同步基线至 `main@300f8eef60`（反映已合入的 `#10814` Workbench 检索与 `#10828` `turn-memory`）；将 `v0` 必测矩阵收敛为基于长程轨迹冻结决策点的自包含 `A0` / `A1` / `D_oracle` / `A3` 对照；明确 Workbench 提示词解耦与守护进程套接字回放前置条件；将外部 Obelisk CLI 对照臂（`A2a`/`A2b`）与 Linux `EdgeBench` 长程实验调整为可选/`v0` 之后门禁。
- **2026-12-24：** 同步基线至 `main@fe528b4beb`：标记 M0 已合入（`#11513` 提示词模式解耦、`#11515` Tier-0 M4 套件），关联独立仓库 [`LoopX-SessionBench`](https://github.com/loopx-project/LoopX-SessionBench)（`6a1a018d14`、`1ee79a88dd`）并关闭待决事项 #1，在第 9 节将 `repeated_dead_end_rate` 锁定为唯一预注册主效率指标（完整/缓存分层 Token 与墙钟耗时作为次级成本护栏并保留哨兵 `<= 5%` 约束），在双模型家族 Stage 1B 资格确认完成前维持 `promptMode=off`。

### 2026-12-27 双模型探索复验，维持 `promptMode=off`

截至主线 `e80530e636`，#12585 已区分未探测与有历史、执行探针、无重复且通过的联合结果。原门控在固定名称下，Astra 从 18/24 提至 23/24，30B 仍为 0/24。改传结构化参数分别为 19/24 和 0/24。提前退出也会降低重复死路率。

下表每格为 24 题通过数和每成功 Token（输入含缓存一次，加生成，失败也计入）。星号表示失败调用用量缺失，仅为下界。

|候选换位|Qwen3-Coder-30B-A3B 4-bit|GPT-6.3 Astra|
|---|---:|---:|
|无历史|6 / 6,023|10 / 205,329*|
|自动短片段|16 / 2,507|24 / 37,991|
|自动完整搜索回执|17 / 5,720|23 / 41,786|
|提示查询短片段|19 / 2,610|24 / 53,340|
|提示查询完整回执|15 / 6,900|24 / 55,198|

两种模型在此模板上用自动短片段的单位成功成本最低。短片段与完整回执也有元数据差异，通过率差异未达显著。独立单轮代码修复（6 组相反政策，基线每组生成一次，两侧共用）中，Astra 从 6/12 到 11/12，30B 从 1/12 到 0/12。仅计回归和目标行为，不计引用。不能外推跨任务收益或视为 §9 验收通过。

### 自动摘录对照

对比结果前先记录哪个组件提供了 `auto_short`。

| 路径 | 读取方式与计量单位 |
| --- | --- |
| M4 评测器 [`_short_history`](../../../benchmark/microbench/m4_live_replay.py) | 按请求执行 `locate`，有绑定时用第一条绑定执行一次 `search --query probe --compact`。Python 将每段返回文本裁至 420 个 Unicode 码点，按换行拼接后裁至 3,400 个码点，含分隔符。该命令沿用提供方默认的五条命中上限，因此实际拼接文本可能更短。哨兵跳过预取。执行器只收到文本，不持有检索凭据。 |
| [Workbench Goal 提示词](worker-session-retrieval-v0.zh-CN.md#workbench-自动摘录)，#12991 的 `026ac62c39` | 命中信号后读取一次授权时间线，至多补读一条相关且被裁短的记录。摘录正文最多 800 个 UTF-16 代码单元，引用和封装另计。以补充字符 `U+20000` 为例，Workbench 计两个单元，Python 计一个码点。 |

以下命令只串行执行 M4 的 `A0` / `auto_short` 两组。完整面板按种子 530 打乱 24 种候选排列，同题两组共用映射，展示顺序固定。预取只证明材料已送达，模型是否采纳需另取证据。历史实验使用受限动作接口，实时执行器的耗时和 Token 需重新测量。

```sh
uv run --extra test python -m benchmark.microbench.run --suite m4 --tier 1 --live --m4-pair-limit 24 --m4-permuted-comparison
```

**Workbench 评测仍待完成。** #12991 报告了早期构建上三对任务的探索回放。预置的 Worker 报告和合成切片测试只验证行为边界。以下产品对照在本次文档更新中**未运行**。

| 授权和截止位置相同的配对输入 | 在同一构建上对比 `off` 与 `auto_short` |
| --- | --- |
| 轻分叉首轮、重复失败、Worker 待核验 | 核对来源和截止位置，记录时间线与切片调用、证据采纳、重复死路和独立核验的成功结果。 |
| 普通轮次、重试后恢复、Goal 实例失效 | 检查自动读取是否为零，在适用场景核对提示词文本不变。计入本地检查、墙钟耗时和完整 Token 成本，含失败和缓存用量。 |

§9 的双模型家族门禁仍独立适用。M4 双组及上述拟议对照均不能替代 `A0`、`A1/T_gated`、`A1/T_passive`、`D_oracle`、`A3` 五组和哨兵的完整矩阵。默认保持 `promptMode=off`。

## 附录 B. 被拒备选方案

- **让尚未构建的跨宿主 Obelisk SPI 桥接器或 18 小时 `EdgeBench` 容器运行阻塞 `#10814` 的 `v0` 评测：** 已拒绝，以便先在低成本、可控的真实轨迹冻结决策点上快速验证或证伪 `#10814`。
- **在不挂载守护进程套接字的情况下直接套用 `microbench` 仅支持 Core CLI 的 `execute_loopx_cli` 评测 `loopx-context session`：** 已拒绝，因为 `#10814` 依赖 Workbench Unix 套接字鉴权与多步渐进式工具交互。
- **合并或直读外部 `~/.obelisk` SQLite 数据库：** 因 AGPL-3.0 许可证隔离与内部表生命周期耦合而拒绝。
