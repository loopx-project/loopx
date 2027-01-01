# RFC：LoopX 反熵增治理——通用 TypeScript SDLC Capability 与统一收敛路线（v0）

- **RFC 状态：** 已接受（M0 离线实证已完成，待 Maintainer 评审）
- **替代 / 关闭：** 无
- **交付成熟度：** Proposal
- **作者 / owner：** JustinIanAI（LoopX Maintainer / Anti-Entropy Capability Owner）
- **创建日期：** 2026-12-20
- **最近规范修订：** 2026-12-21
- **实现基线：** `loopx-project/loopx` `main @ a488961db7`（本地源码与离线实验基线 `f697d09e90`；7-PR pre-M3 试点影子重放对 `main @ 4db8749d18` 只读核验；关联前置 PR `#11598`、`#11620`、`#11621`、`#11636`、`#11638`）
- **相关契约：** `docs/decisions/anti-entropy-benchmark-decisions.md`、`docs/architecture/rfcs/agent-session-execution-modes-v0.zh-CN.md`、`loopx/capabilities/anti_entropy/README.md`、`loopx/capabilities/change_quality/README.md`、`docs/reference/extensions.md`、`loopx/extensions/ts_extension_host.ts`、`loopx/control_plane/testing/cli_output_budget.py`
- **语言镜像：** [English](anti-entropy-governance-v0.md)
- **语言策略说明：** 仓库检查强制双语成对。`scripts/check_rfc_bilingual.py`（由 `loopx canary premerge` 与 PR 清单强制执行）要求既有 RFC 对的英文主版与 `.zh-CN.md` 镜像在同一 PR diff 中同时变更；`examples/docs-governance-smoke.py`（`check_rfc_language_mirrors()`，在 full public smoke sweep 中经 `examples/run-smokes.py` 运行）要求每篇新增非 legacy 英文 RFC 都具备 `.zh-CN.md` 镜像、互指文件名链接以及 "semantic mirror" / "语义镜像" 文本。`scripts/generate_rfc_status_index.py` 还会仅索引非 `.zh-CN.md` 的主文件名并校验 `**Supersedes / closes:**` 头部。因此本 RFC 将 `anti-entropy-governance-v0.md` 与 `anti-entropy-governance-v0.zh-CN.md` 作为同一 PR 中的成对变更交付。

> 语言说明：本文与[英文版](./anti-entropy-governance-v0.md)互为语义镜像；两者不一致属于缺陷。

## 文档地图与维护契约

- 第 1–10 节为持久规范设计、架构边界与验收契约。
- 第 11 节为分阶段交付里程碑与准入/准出门禁。
- 第 12 节为规范性独立盲测协议及其维护者拍板清单。
- 第 13 节记录尚未拍板的开放决策（其中 OD-2 已由 M0 实测数据收敛出明确结论）。
- 附录 A–E 为非规范执行账本、决策记录、实证数据登记表（含 **M0 离线实验实测结果 `EXP-01`–`EXP-04`** 与 **pre-M3 7-PR 非最终试点影子重放证据**）、被否决方案及复盘教训。

## 1. 决策摘要

本 RFC 将反熵增治理定位为**通用 TypeScript `SDLC Capability`**，并确立 LoopX 既有治理资产的统一收敛路线。它不是面向单一仓库的 LOC 棘轮，也不新增独立“治理 Agent”运行时。

1. **定位与统一收敛路线**：
   - 目标架构是**一个通用治理引擎 + 项目可配置架构边界**。既有 `loopx/capabilities/anti_entropy`（确定性退场与 diff 卫生校验）、`loopx/capabilities/change_quality`（最终 diff 资格与交付收据）以及事前查重实践（编写代码前检查需求必要性、既有 owner/能力与重复实现）统一收敛为一份 **`SDLC Capability`** 契约。项目在受 Git 版本管理的清单中声明自身的分层、owner、禁止依赖、`Never Cut` 面与退场水位线；引擎保持领域与仓库中立。
   - **明确推荐 TypeScript 作为实现语言**，覆盖治理引擎、清单/策略评估、报告与 TS/JS 源码分析。这与 `#11598` 已合入的双语言能力/Provider 运行时一致（`ts_module` 入口，以及与 Core `effect_runtime` 隔离的池化 Node.js TypeScript 扩展宿主 `loopx/extensions/ts_extension_host.ts`）。Python 源码事实在 TypeScript 侧等价实现通过盲测前，继续通过既有类型化 CLI/JSON 边界复用已实测的原生 `ast` oracle。
2. **`loopx` 本身是首个试点/狗粮项目**：
   - 试点以**影子 / 只观察模式（shadow / observe-only）**启动（仅输出 advisory 发现与遥测，不阻断）。只有经过第 12 节盲测协议验证稳定性与准确率，并获得维护者明确批准后，才可逐步晋升为强制检查；晋升按规则粒度进行且可回滚。
3. **左移治理与优先级校准**：
   - **优先落地 Tier 2（第 2 层，Layer 2）语义架构评审**：`pr-review` `slow_lane` 语义架构评审维度（跨栈双实现、权威事实源边界越界、分层边界突破、非 Delete-First 替换、跨 PR 模块撞车冻结）作为首要落地项。
   - 治理左移至**需求必要性、设计评审与事前查重**阶段（实现开始之前），而不是只依赖事后 diff 门禁。
   - **架构违规为主，LOC 为辅**。实证证据：已合入的 `#11639`（`101 文件`，`+9,618/-5,805`，净增 `+3,813`）比原 `#11602` 候选（`+5,624/-1,974`，净增 `+3,650`）净增行数更多，却实现了架构收敛（删除 12 个旧 Python 模块、`loopx/extensions/lark` 净减 `-3,016` 行 Python、统一共享 TypeScript 包）。LOC 变动本身不能认证或否决架构收敛。
   - **反刷指标红线**：严禁通过删除测试、移除安全检查或弱化权限/访问约束来达成任何治理或 LOC 目标。
4. **TypeScript 确定性检查保持实验 / 影子态**：
   - TypeScript 确定性检查（当前 `js_reference.py` 及任何 TypeScript Compiler API 后继实现）均为**实验 / 影子态（只观察）**，目前**不是强制阻断门禁**。
   - M0 在真实 `steward-*.ts`（`f697d09e90`：8 文件 `12,585L`，其中除 `steward-main-wake.ts` 外的 7 个兄弟文件反事实合计 `11,732L = 12,585 - 853`，不是任一提交树合计；`#11625` 合并提交 `57935626c7` 与当前 post-`#11625` 基线：7 文件 `11,526L`）上的观察是一项**17 样本保守阻断观察**（`0/17` 通过；因计算属性解构语法触发 `17/17` 保守 `AE004-INSUFFICIENT_SOURCE_EVIDENCE` 阻断）。它只是小规模离线沙箱结果，不是生产合入前拦截率，也不是总体误报率估计。Python AST 路径实测误报率 `0.0%`（`0/9`）。
   - 任何强制确定性门禁都须先完成 TypeScript Compiler API 前置、通过维护者批准的盲测阈值并获得明确晋升；在此之前其输出仅为 advisory 遥测。
5. **Pre-M3 非最终试点影子证据（7 个未见过 Lark PR；历史重放，不是 M3 盲测）**：
   - 2026-12-21 对锁定 7 个未见过 Lark PR 队列（`#11629`、`#10656`、`#11725`、`#11766`、`#10889`、`#11582`、`#10886`；`#11574` 明确排除于样本及全部指标分母之外）在公开 `main @ 4db8749d18` 只读重放，`blocking: false`。若把真实 `classifyPrReviewRiskLane` 的 `slow_lane` 路由当作朴素违规预测，混淆矩阵为 `TP=2, FP=3, TN=2, FN=0`——Precision `40.0%`、Recall `100.0%`、FPR `60.0%`（`FP/(FP+TN)`）、FNR `0.0%`（`FN/(FN+TP)`）——误报了 `#10889`（纯新增功能）、`#11725`（解耦重构）与 `#11582`（定向修复）。L1 + L2 架构为主影子臂（`blocking: false`）为 `TP=2, FP=0, TN=5, FN=0`——Precision `100.0%`、Recall `100.0%`、FPR `0.0%`、FNR `0.0%`——对 `#10889`/`#11725`/`#11766`/`#11582`/`#10886` 零误杀，同时准确命中 `#11629` 与 `#10656` 的跨栈职责重叠。
   - 重放成本与耗时：额外 Token 开销均值 `2,596.9` / 中位 `1,772` / P95 `4,293` tokens/PR；确定性引擎耗时中位 `18.143 ms` / P95 `104.430 ms`；Layer 2 语义观察耗时中位 `8.296 s` / P95 `9.034 s`；实际避免返工 `0`（历史重放不存在合入前已接受阻断发现；合入前返工避免只有在实时影子试点中才可测）。
   - 该证据是由单人在回顾性历史重放中执行的 **pre-M3 非最终试点影子证据**，不是 M3 维护者批准的独立裁定者最终盲测；它用于校准本 RFC，但不满足第 12.1 节独立性要求，不改变 M3 晋升门禁，也不改变第 12.4 节维护者拍板清单。完整证据与五项校准见第 9.3 节及第 5.2/5.4/12.1–12.4 节。
6. **保持不变的边界**：
   - `loopx/control_plane/` 安全与权威核心列为 **`Never Cut`**；禁止为凑 LOC 指标弱化安全断言、权限边界或收据校验。
   - `change_quality` 继续作为唯一交付收据权威；`anti_entropy` 不自建收据库；Governance `Loop` 不拥有免检特权；不新增任何权威。
   - 普通日常 `fast_lane` PR 保持零模型增量审查成本；既有可选（opt-in）`anti_entropy verify`（`default_enabled: false`，不在新影子试点内）仅对命中 `retirement-registry.yaml` 或显式声明 `retirement_basis` 的任务强制阻断；Workbench `reviewTask` 轻钩子首阶段以 advisory 模式灰度，输出 `blocking: false`。
   - 治理设施自身受代码体量预算约束（单次新增核心护栏代码严格控制在 `<= 500 LOC` 参考线，避免“治理设施自身成为新熵源”）。
7. **本 RFC 暂不批准的事项**：
   - 暂不批准对普通 PR 强制阻断任何 TypeScript 确定性检查或未声明退场的 AE001–AE004；
   - 暂不批准自动合并 Governance `Loop` 生成的清理 PR（所有清理 PR 须经独立 Review 与 Gate 放行）；
   - 暂不批准任何规则晋升，也不批准将 pre-M3 7-PR 重放当作 M3 盲测；
   - 暂不批准最终盲测 PR 样本清单、晋升阈值，也不批准执行盲测——这些保留在第 12.4 节维护者拍板清单。

## 2. 问题与动机

### 2.1 真实失效现象（基于 `loopx-project/loopx` 2026-12 真实 PR 与本地源码实证）

在高速并发迭代下，LoopX 连续出现四类结构性熵增，且**现有单点工具未能事前拦住**：

1. **跨栈双实现与临时目录蔓延**：原 `#11602` 候选（2026-12-20 分支重写前）实测 `+5,624/-1,974`（净增 `+3,650`，34 文件），在 Workbench Daemon 新建 8 文件 3,393 行临时目录 `daemon/src/lark-foundation/`，与 Python `loopx/extensions/lark/`（基线 110 文件 57,137 行）形成双语言双实现。该候选在 `loopx canary premerge` 下仍报 `architecture_bloat_detected=false`，直到人工 Review 介入才挂 Hold。最终由 `#11639`（`101 文件`，`+9,618/-5,805`，净增 `+3,813`，合入于 `2026-12-20T10:29:39Z`）收口：物理删除 12 个旧 Python 模块，`loopx/extensions/lark` 净减 `-3,016` 行 Python（37 文件，`+785/-3,799`），并将共享实现统一到 `packages/loopx-lark`。在 `#11639` 吸收共享底座后，`#11602` 于 `2026-12-20T14:43:32Z` 被 force-push 并改名，最终以缩减后的 26 文件 `+411/-175` Lark CLI profile 修复合并。注意：`#11639` 净增 LOC（`+3,813`）**大于**原 `#11602` 候选（`+3,650`），但实现架构收敛的是 `#11639`。
2. **非权威层重复造控制面轮子**：PR `#11557`（`+991/-86`，全 PR 净增 `+905`，19 文件，`del/add=8.7%`，已关闭）继续在 `native_chat`（基线 79 文件 41,473 行）叠加影子 Turn/Quota 逻辑，同样直接通过 `canary premerge`（`ok=true`）。该 PR 内的 `native_chat` 目录子集为 5 文件 `+308/-31`，即目录实际净增 `+277`；全 PR 净增（`+905`）与目录级净增（`+277`）是不同口径的测量，绝不可混用。该 PR 后续被 `#11638` 吸收（合入于 `2026-12-20T05:27:35Z`，`33 文件`，`+2,299/-973`；其 `native_chat` 子集 7 文件 `+370/-881`）。
3. **双脑裂入口合入即回滚**：PR `#11438`（`+2,260/-327`，`del/add=14.5%`）在未做真实 Core 闭环验证的情况下合入，仅 **1 小时 44 分钟**后即被 `#11632` 全量 Revert；同类入口静默回退问题继续在 `#11633` 与 `#11642` 中拉锯。
4. **Workbench 侧 12,585 行 TS 管家旁路与存量债务堆积（M0 基线）**：本地源码精确统计（`f697d09e90`）显示 `apps/workbench/packages/daemon/src/steward-*.ts` 共 8 文件 **12,585 行**（`steward-dispatch.ts` 3,423L、`steward-supervision.ts` 3,343L、`steward-ledger.ts` 2,184L、`steward-inbox.ts` 1,442L、`steward-main-wake.ts` 853L、`steward-reply-recovery.ts` 648L、`steward-budget-guard.ts` 506L、`steward-escalation.ts` 186L），对非 Goal 的 `supervised` 任务直接调度本地 Coding Agent 并本地评审，**全程绕过 Core `loopx turn` 与 `change-quality`**；`#11625` 删掉 `steward-main-wake.ts`（`-853L`），其合并提交 `57935626c7` 剩余 7 文件合计 **11,526 行**，与当前 post-`#11625` 树一致（7 文件、**11,526 行**；87 个现存热点模块，含 79 个 `native_chat` 文件与 `live_decision.py`）。同时基线上 `docs/architecture/rfcs/` 顶层已累积 126 篇 RFC 文件（65 篇英文 + 61 篇中文镜像，其中 **27 篇**处于 `Proposal only` / `Design only` / `Superseded` / `Retired` 未落地或历史态），`live_decision.py` 在 `f697d09e90` 上亦实测已漂移至 **656L**（越过 650L 上限 `+6L`，直到 `#11600` 才事后修补）。

### 2.2 为什么现有单点机制无法在局部解决

- **仅靠 `change-quality` + `anti_entropy` 不够**：`anti_entropy`（commit `ac74f90c47`）是 `default_enabled: false`、task-scoped 的删除校验器，只验证“已声明要删的符号是否删干净”。对于未声明退场的新增重复目录（原 `#11602`）、越层叠逻辑（`#11557`）、合入前缺真实 Core 闭环（`#11438`）及绕过 Core 的 Workbench 督工流，拦截率为 **0%**；且 M0 实测进一步暴露其 TS 词法器在真实 Workbench 代码上因计算属性解构对 17 个抽样 TS 符号全部触发保守 `AE004` 阻断。
- **仅靠 `pr-review` 也不够**：`pr-review` 视野局限于单个 PR 的 diff，无法对无人触碰的存量债务（M0 基线 `f697d09e90` 的 `steward-*.ts` 12,585 行；`#11625` 合并提交 `57935626c7` 与当前 post-`#11625` 基线的 `steward-*.ts` 11,526 行；27 篇未落地/历史 RFC；到期兼容层）主动发起多波次物理减法，也无法把高频人工/模型审查发现自动沉淀回确定性规则，更无法在编写代码前检查需求必要性与重复实现。
- **单点工具不是通用 `SDLC Capability`**：`anti_entropy`、`change_quality` 与零散的事前查重习惯仍是各自为政的仓库级检查。系统缺少统一通用治理引擎、缺少项目可配置架构边界清单，也缺少让项目在不立即承担阻断风险的前提下采用治理的影子试点路径。

### 不变量（Invariants）

1. **唯一收据权威**：`change_quality` 是交付验收收据的唯一签发者，禁止任何治理能力自建平行收据库。
2. **确定性与语义职责正交**：同步阻断路径（`change_quality`、`canary premerge`、`reviewTask` 钩子）必须 100% 确定性、零 LLM 推理、可复现；语义查重与架构裁决仅发生在 `pr-review slow_lane` 与异步 Governance `Loop`。
3. **零新物种原则**：不新增独立治理 Agent 运行时；增量治理复用 `pr-review`，存量治理复用原生 LoopX Goal/Loop，统一引擎是一种能力而非新权威。
4. **安全核心不换行数（Never Cut）**：任何 LOC 棘轮或瘦身目标不得以删除/弱化权限边界、收据校验、防伪造守卫或隔离测试为代价。
5. **治理设施自约束**：新增确定性护栏代码必须受同一维护性与体量预算约束，避免治熵变产熵。
6. **架构为主、LOC 为辅；禁止刷指标**：架构违规判定优先于 LOC 变动；严禁为满足任何治理或 LOC 目标删除测试、移除安全检查或弱化权限/访问约束。
7. **先影子后强制，独立盲测验证**：统一引擎与所有确定性检查在 `loopx` 上先以影子/只观察模式运行；晋升为阻断必须经过独立盲测证据与维护者明确批准。
8. **通用引擎、边界由项目配置**：引擎与规则 Schema 保持仓库中立；架构分层、owner、禁止依赖与退场边界属于项目配置，配置本身不授予任何权威。

## 3. 范围与非目标

### 范围内（In scope）

- 统一的 **`SDLC Capability`** 架构：通用治理引擎（推荐 TypeScript，复用 `#11598` TypeScript 能力/Provider 运行时）加项目可配置架构边界，将 `loopx/capabilities/anti_entropy`、`loopx/capabilities/change_quality` 与事前查重实践收敛为一体。
- 面向需求必要性、设计评审与事前查重（实现开始之前）的左移治理契约。
- 优先落地的 Tier 2（`pr-review slow_lane`）语义架构评审，在 `#11621` 既有风险车道与 `P1 bloat veto` 之上加入 4 项反熵增审查清单。
- `loopx` 首个试点的影子/只观察模式：确定性检查（含 TS 分析）只输出 advisory 遥测；TypeScript Compiler API 升级是未来任何 TS 强制检查的前置条件；Workbench `steward-supervision.ts` `reviewTask` 只读钩子为 advisory；冻结 `calli.sock` RPC 方法集边界。
- `change_quality` / `canary premerge` 确定性集成契约、次级逐模块 LOC 棘轮、退役路径防回流守卫（复用已实测的原生 Python `ast` oracle）、`retirement-registry.yaml` Schema、Governance `Loop`（`anti-entropy-governance` Goal）运行契约，以及第 12 节独立盲测协议。

### 非目标（Non-goals）

- 不重写或替代 Core `control_plane/` 的 Turn/Quota/Authority 内核。
- 不在本 RFC 中直接删除 Workbench 非 Goal 督工栈（仅锁定其当前 11,526L 水位线 [M0 基线 `f697d09e90` 12,585L；`#11625` 合并提交 `57935626c7` 与当前 post-`#11625` 基线 11,526L]，封堵 `reviewTask` 验收旁路并建立后续波次退场机制）。
- 不改造外部 GitHub Actions 基础设施或强推自动合并机器人。
- 不在本 RFC 中将 TypeScript 确定性检查设为强制阻断门禁，也不在本 RFC 中挑选最终盲测 PR 样本清单或执行盲测。

## 4. 当前系统契约

在基线 `main @ a488961db7`（本地实测基线 `f697d09e90`）上，已存在但尚未连成闭环的资产包括：

| 现有组件 | 权威归属路径 | 当前能力 | 缺口 |
| :--- | :--- | :--- | :--- |
| Anti-Entropy 能力 | `loopx/capabilities/anti_entropy/{oracles,js_reference,turn_context}.py`、`loopx/capabilities/anti_entropy/README.md` | AE001–AE004 确定性 AST/词法校验、`loopx anti-entropy inspect/verify` | `default_enabled: false`；Python 误报 0%；`js_reference.py` 在真实 Workbench 代码上对抽样 TS 符号保守触发 `17/17` `AE004` 阻断；无共享引擎或项目边界 |
| Change Quality 能力 | `loopx/capabilities/change_quality/`、`loopx/control_plane/capabilities/change_quality_validation.ts` | 最终 diff 资格契约与 `prepare/record/verify` 交付收据（`default_enabled: false`） | 目前是唯一收据权威，但尚未与 `anti_entropy` 或事前查重收敛；无通用治理引擎 |
| TypeScript 能力/Provider 运行时 | `loopx/extensions/ts_extension_host.ts`、`loopx/extensions/manifest.py`（`#11598` 已合入） | `ts_module` Provider、TypeScript hook factory 与展示校验器运行在与 Core `effect_runtime` 隔离的池化 Node.js worker 上；传递导入树身份绑定 | 只有运行时契约；尚无 TypeScript SDLC 治理引擎或架构边界策略 |
| Premerge Canary | `loopx/canary/premerge.py`（`#11620` 已合入） | TS/Py 编译检查、diff 体量统计、`additions>1500 && del/add<0.15` 膨胀告警 | 不测逐模块水位线或项目架构边界；原 `#11602` 候选与 `#11557` 均被放行 |
| PR Review 风险车道 | `loopx/control_plane/capabilities/pr_review_approval_closeout.ts`、`loopx/capabilities/pr_review_queue/review_contract.py`（`#11621` 已合入） | `fast_lane`/`slow_lane` 分类、跨 PR 撞车检测、`P1 bloat veto`、Steward 膨胀冻结 | 语义架构评审尚未作为优先落地项；未接入左移阶段；缺少向确定性规则的周期沉淀闭环 |
| CLI 输出与单文件预算 | `loopx/control_plane/testing/cli_output_budget.py`、`tests/control_plane/test_live_decision_contract.py` | 10 主 surface + 19 变体预算、`live_decision.py <= 650L` | 覆盖面窄（零散单测），Workbench TS 零覆盖，`f697d09e90` 上 `live_decision.py` 已漂移至 656L |
| Workbench TS 管家 | `apps/workbench/packages/daemon/src/steward-*.ts`（当前 post-`#11625` 基线 7 文件 11,526L；M0 基线 8 文件 12,585L） | 本地 `steward_tasks`、30s 督工、`reviewTask`、`calli.sock` RPC | 非 Goal 路径完全绕过 Core `change-quality` 与 `anti_entropy` |

## 5. 提议架构

### 5.1 定位：通用 TypeScript `SDLC Capability` 与统一收敛路线

- **一个能力、一个引擎、边界由项目配置。** 目标是通用 `SDLC Capability`，把仓库治理从零散单点检查变成可复用的软件开发生命周期控制：左移需求/设计/事前检查、架构边界评估、退场证据与分风险 PR 评审共享同一引擎与同一类型化发现契约。
- **既有资产收敛映射**：
  - `loopx/capabilities/anti_entropy`：为 `retirement-registry.yaml` 条目提供确定性退场/Delete-First 校验 oracle 与证据，消费由统一 `SDLC Capability` 持有的清单 Schema；只输出证据，不持有收据。
  - `loopx/capabilities/change_quality`：继续作为唯一最终 diff 资格与交付收据权威；统一引擎调用同一类型化契约，绝不平行签发收据。
  - 事前查重实践：变成显式左移检查（需求必要性、owner/能力复用、跨栈与重复实现检索），覆盖需求、设计评审与事前阶段。
- **TypeScript 推荐**：使用 **TypeScript** 实现治理引擎、清单/策略评估、报告与 TypeScript/JavaScript 源码分析，复用 `#11598` 运行时（`ts_module` 入口、`loopx/extensions/ts_extension_host.ts`、与 Core `effect_runtime` 隔离的池化 Node.js worker）以及用于 TS/JS 解析的 TypeScript Compiler API。Python 符号事实在 TypeScript 侧等价实现通过盲测前，继续通过既有类型化 CLI/JSON 契约复用已实测的原生 `ast` oracle（`loopx/capabilities/anti_entropy/oracles.py`，`0/9` 上 `0.0%` 误报）。能力契约保持运行时中立；推荐 TypeScript 实现，而不是新增权威。
- **`loopx` 作为首个试点/狗粮项目**：以**影子 / 只观察模式**启动——发现仅为 advisory，只采集遥测，不阻断合入。只有在经过第 12 节稳定性与准确率验证并获维护者明确批准后，才按规则粒度逐步晋升为强制检查；回滚只需切换单个清单/配置开关。

```mermaid
flowchart LR
    subgraph L2["Tier 2 / Layer 2（优先落地）：语义架构评审与左移"]
        SL["左移：需求必要性 -> 设计评审 -> 事前查重"]
        PRR["pr-review slow_lane 语义架构评审（跨栈双实现 / 权威边界 / 分层突破 / Delete-First / 撞车冻结）"]
    end

    subgraph L1["Tier 1（实验 / 影子，只观察）：确定性底座"]
        CQ["change_quality + canary premerge 确定性检查（AE001-004 / 逐模块棘轮 / 退役防回流 / shortcut 到期）"]
        WBH["Workbench reviewTask 轻钩子（只读 anti-entropy inspect + calli.sock 锁表，advisory）"]
        AE["TypeScript SDLC Capability 引擎（影子：TS Compiler API + 项目可配置架构边界）"]
    end

    subgraph L3["Tier 3：存量进攻与规则进化（原生 Governance Loop）"]
        GL["Governance Loop（标准 LoopX Goal：周级体检 / 退场账本派单 / 高频 P1 规则沉淀）"]
    end

    Req["需求 / 设计"] --> SL
    SL --> PRR
    Diff["Core Turn / Workbench Task / GitHub PR"] --> CQ
    Diff --> WBH
    WBH -. "共享同一确定性 Oracle" .-> CQ
    AE -. "影子遥测（仅 advisory）" .-> CQ
    PRR --> Main["main 主干"]
    CQ --> Main
    Main -. "只读水位线 & 遥测扫描" .-> GL
    PRR -. "高频 P1 语义模式" .-> GL
    GL -- "带 retirement_basis 的 Delete-First 清理 PR" --> CQ
    GL -- "新增确定性规则 PR（先进入影子）" --> CQ
```

### 5.2 左移治理与优先级校准

- **优先级 1 —— 先落地 Tier 2（第 2 层，Layer 2）语义架构评审。** 首个治理落地项是 `pr-review slow_lane` 语义架构评审维度：跨栈双实现、权威/事实源边界越界、由项目配置声明的分层边界突破、非 Delete-First 替换，以及跨 PR 模块撞车冻结。它运行在 `#11621` 既有风险车道与 `P1 bloat veto` 之上；架构违规在进入任何面向 LOC 的信号之前先由该层裁决。
- **左移阶段（实现开始之前）**：
  1. **需求必要性**：每项实质性变更须说明为何需要、复用哪个既有 owner/能力、退场或替代什么；缺失必要性/退场说明以 advisory 发现呈现。
  2. **设计评审**：提议设计对照项目可配置 `architecture-boundaries.yaml`（分层、owner、禁止依赖、`Never Cut` 面）并核对状态与收据的单一权威归属。
  3. **事前查重**：编码前检索既有能力、owner 与实现是否重复；如确需替换，声明跨栈/包重复风险与 Delete-First 计划（`retirement_basis`）。
  4. **实现与 PR**：Tier 2 语义评审运行于 PR；Tier 1 确定性检查在晋升前保持实验/影子（advisory）。
  5. **存量退场**：Governance `Loop` 周期性扫描并按波次派发 Delete-First 清理 PR。
- **架构为主、LOC 为辅。** LOC 只是次级回归信号，绝非首要验收 oracle。实证：已合入 `#11639`（`101 文件`，`+9,618/-5,805`，净增 `+3,813`）比原 `#11602` 候选（`+5,624/-1,974`，净增 `+3,650`）净增行数更多，但实现架构收敛的是 `#11639`（删除 12 个旧 Python 模块、`loopx/extensions/lark` 净减 `-3,016` 行 Python、统一共享 TypeScript 包），而原 `#11602` 候选是双栈蔓延。只按 LOC 排序的治理系统会同时误判这两者。
- **纯 net-new、测试为主与定向修复的 CLEAN 边界。** 架构为主 / LOC 为辅下，既有 owner 内的合法纯 net-new 功能（新文件复用既有 owner 模块、带测试、不复制权威）、向单一 owner 解耦/TS 收敛并删除旧实现的合法重构，以及小型定向修复，均属显式 `CLEAN` 模式。由 `> 10` 文件、`> 500` 全 PR 净增或 `> 300` 删除触发的真实 `slow_lane` 规则路由，不得计为架构违规发现。PR 元数据分别记录 `whole_pr`、`production_only`、`test_only`、`docs_only` 与 `per_file` 统计：7-PR 重放中 `#11582` 仅因测试新增 `+380L` 越过 `slow_lane`（生产 `+125/-4`；全 PR 净增 `+501`），`#10889` 为纯 net-new（`net +1,181L`，`additions=1,187 < 1,500` 纯增量膨胀阈值）。
- **基于 owner/职责的跨栈语义判定。** `DUAL_STACK_OVERLAP` 与 `BOUNDARY_VIOLATION` 依据语义归属/职责证据——`canonical_owner_touched`、`new_parallel_dir`、`deleted_legacy_helpers` 以及既有 owner 是否被复用——作出，绝不由朴素的“同时改动 Python 与 TS 文件”扩展名交集或裸 LOC 阈值自动推断。7-PR 重放中两个真阳性（`#11629`、`#10656`）均为 TS-only、Python 改动为 0，而朴素 Python+TS 扩展名信号会误报合法的跨栈 `#11725` 与 `#11766`（作为预测器 `TP=0, FP=2, FN=2`）；`architecture_bloat_pure_additive` 命中两者只是样本阈值巧合（`#10889` 距 `1,500` 阈值仅差 313 行），仍只作为路由/遥测优先级，绝不作为裁决。
- **反刷指标红线。** 严禁通过删除测试、移除安全检查或弱化权限/访问约束来达成任何治理或 LOC 目标。任何以 LOC/治理目标为由减少测试、安全断言或权限/访问检查的清理或 PR，均按 `Never Cut` 评审拒绝。反刷指标评估须替换感知：检查测试净增 LOC、删除测试文件、删除测试定义及显式替换映射、移除安全/权限断言，而不是把裸删除断言行或重命名测试自动视为违规。7 个重放 PR 全部通过反刷指标（`7/7`），测试净增均为正；`#10656` 重写 `47` 行断言同时净增 `2,404` 行测试，`#10886` 重命名 `2` 个测试定义同时净增 `69` 行测试。
- **TypeScript 确定性检查为实验 / 影子态。** 它们目前**不是**强制阻断门禁。真实 `steward-*.ts` 上的 `17/17` 保守 `AE004` 阻断属于 17 符号离线沙箱观察，也必须按此口径汇报——不得当作生产合入前拦截率。真实 `evaluate_diff_hygiene` 在 `7/7` 重放 PR 上 `verdict=passed`、`finding_count=0`（真实 Python 模块上限检查报告 0 违规），证明确定性检查验证删除/diff 卫生，并不替代 Layer 2 架构检出；全部确定性输出仍为影子/遥测。

### 5.3 归属与权威

- **单一裁决权威划分**：
  - 交付收据与确定性阻断唯一权威：`Core change_quality` + `loopx canary premerge`。
  - PR 语义阻断唯一权威：`loopx pr-review`（`slow_lane` 专项维度），作为优先 Tier 2 层落地。
  - 存量退场排期与水位线巡检唯一权威：原生 `anti-entropy-governance` Goal（读写 `retirement-registry.yaml` 与 `module-ratchet-baseline.json`，不修改任何业务收据）。
  - 统一 **`SDLC Capability`** 拥有通用治理引擎、全部三份拟议清单的 Schema（`architecture-boundaries.yaml`、`retirement-registry.yaml`、`module-ratchet-baseline.json`）与类型化发现契约；它只输出证据与提议，不持有任何收据或审批权威。
- **项目可配置边界是声明，不是授权**：`architecture-boundaries.yaml` 告诉引擎项目认为什么是违规；它不能授予权限、绕过用户门禁或弱化 `Never Cut`。
- **禁止的替代权威**：禁止新增独立“治理守护进程”或第二套审批/收据数据库；禁止 Workbench 在 TS 中重写 `anti_entropy` Oracle；影子模式发现在明确晋升前不得阻断合入。

### 5.4 状态模型与 Schema

本 RFC 提议三份新的声明式清单——三个路径当前均不存在于仓库中，本 RFC 不交付其中任何一份，其实现归属 M1–M2。三者均受 Git 版本控制（JSON/YAML，均受 Schema 校验，适用处遵守只降不升约束）。三份清单的 Schema 归属统一由 `SDLC Capability` 持有（第 5.3 节）：

1. **`docs/governance/architecture-boundaries.yaml`**（拟议；项目可配置架构边界）：
   - `schema_version`: `"loopx_architecture_boundaries_v0"`
   - `project`、`layers[]`（`id`、`owner`、`paths[]`、`may_depend_on[]`、`never_cut`、`primary_rule`）、`forbidden_dependencies[]`、`cross_stack_pairs[]`、`hotspots[]`。
   - **语义约束**：边界变更须经设计评审，且自身接受 `slow_lane` 审查；`never_cut: true` 的分层永远不可被棘轮或清债目标退场、瘦身或弱化；每个项目配置自身边界，通用引擎不内置特定仓库路径集。
2. **`docs/governance/retirement-registry.yaml`**（拟议；退场债务账本）：
   - `schema_version`: `"loopx_retirement_registry_v0"`
   - `entries[]`: 每条含 `id`、`owner`、`status`（`active_debt | retiring | retired`）、`remove_by`（ISO 日期或里程碑）、`target_paths[]`、`target_symbols[]`、`allow_compat_seam`（bool）、`replacement_owner`、`rationale`。
   - **语义约束**：
     - 当任意 PR 触及 `active_debt`/`retiring` 条目的 `target_paths`，`change_quality prepare` 自动注入对应的 `anti_entropy_basis`；
     - 当条目进入 `retired` 后，其 `target_paths` 与 `target_symbols` 自动进入 L0 **退役路径防回流黑名单**；在影子/只观察 rollout 期间，重新引入仅报告为 advisory `RETIRED_PATH_REINTRODUCED` 影子发现（`blocking: false`），只有该规则在盲测后获得维护者明确批准并晋升后，才启用 Fail-Closed 阻断。
3. **`docs/governance/module-ratchet-baseline.json`**（拟议；次级逐模块 LOC 水位线基线）：
   - 借鉴 `loopx-workflow` `slimming-baseline.json`，拟议首批锁定 **87 个**现存高熵热点模块的精确行数水位与 `never_cut: true/false` 标注：当前 `apps/workbench/packages/daemon/src/steward-*.ts` 7 文件（当前 post-`#11625` 基线 **11,526L**）、`loopx/capabilities/native_chat/` 79 文件、`loopx/control_plane/quota/live_decision.py`（650L 红线）。M0 基线 `f697d09e90` 当时为 **88 个**模块（`steward-*.ts` 为 8 文件 12,585L）；`#11625` 删除 `steward-main-wake.ts`（`-853L`），其合并提交 `57935626c7` 剩余 7 文件合计 11,526L（与当前 post-`#11625` 树一致）。影子/只观察 rollout 期间棘轮只输出 advisory 发现（`blocking: false`），仅在明确逐规则晋升后才阻断（次级信号）。
   - 模块行数下降时由清理 PR 同步压低基线；若合理新需求必须突破基线，须在 PR 元数据显式声明理由并自动升级 `slow_lane` 审查。棘轮绝不能覆盖架构为主的裁决。
   - **次级棘轮与 Layer 2 抑制。** 87 热点清单只是次级 LOC 回归信号，不是架构覆盖：当 Layer 2 架构为主裁决某 PR 为 `CLEAN`（合法解耦/TS 收敛、既有 owner 内纯 net-new，或定向修复）且已有 owner 文件增长触发水位线时，棘轮发现显式降级为 telemetry-only，且绝不能推翻架构裁决。拟议 87 热点精确水位模拟（清单尚未落库）在 7-PR 重放中只命中两个 `CLEAN` PR——`#11725`（`native_chat` 7 文件净 `+75L`）与 `#11582`（`steward_turn_execution.py` `+72L`）——未命中任何阳性 PR；新的并行 TS 目录由 `architecture-boundaries.yaml` owner 规则而非 LOC 水位处理。拟议清单缺失时报告必须输出 `not_measured`，绝不可推断为 0 误报。

### 5.5 命令或事件生命周期

1. **左移路径（需求、设计、事前）**：
   - 需求与设计入口对照项目的 `architecture-boundaries.yaml` 与既有能力/owner 目录执行需求必要性、设计评审与事前查重检查；发现以 advisory 证据形式在实现开始前附上，缺失退场计划在后续提交代码时升级至 `slow_lane`。
2. **Core 路径（Managed Turn / PR Premerge，确定性检查处于影子/实验态）**：
   - `change_quality prepare` 读取 `retirement-registry.yaml` 与 Todo `retirement_basis` → 命中则运行 `loopx anti-entropy verify --workspace <bound> --format json` → 将 `AntiEntropyReceipt` 摘要写入交付证据包 → `canary premerge` 以影子/只观察模式评估 `module-ratchet-baseline.json`（实测 P95 `4.79 ms`）与 `// shortcut:` 到期标签，输出 `blocking: false` 的 advisory 发现。TypeScript 分析结果同样为影子/只观察，不阻断。
3. **Workbench 旁路补洞（`steward-supervision.ts` `reviewTask`）**：
   - 当非 Goal `supervised` 任务进入 `reviewTask` 且其变更命中 `retirement-registry.yaml` 或任务描述含重构/清理意图时，只读执行 `loopx anti-entropy inspect --workspace <worktree> --format json`（实测暖启动 P50 `353.40 ms` / P95 `374.76 ms`，超时上限 `<= 5s`，失败不破坏本地 SQLite 状态，记录结构化事件至 `steward_supervision_events`）。
   - Phase 1 仅输出 advisory 证据。任何未来阻断或自动返工都须先完成 TypeScript Compiler API 升级、盲测证据与维护者明确晋升；试点不会自动晋升。
4. **Tier 2 语义车道（`pr-review slow_lane`，优先落地）**：
   - 沿用 `#11621` `classifyPrReviewRiskLane`，4 项反熵增审查清单为显式 opt-in（`--anti-entropy-review` / 请求 `anti_entropy_review: true`）。仅当显式开启且 PR 触发 `slow_lane`（`> 10` 文件、`> 500` 净增、跨 Core/Workbench 目录、或命中 Open PR 撞车）时，packet 才附加 4 项 advisory 反熵增审查清单：双栈重复检查、单一权威源检查、Delete-First 核查、临时目录 TTL 检查。默认关闭时 `fast_lane` 与 `slow_lane` 输出保持不变；即使开启，`fast_lane` 也不接收清单；阈值与阻塞门禁不变。发现以架构违规为先。
5. **原生 Governance `Loop` 周期事件**：
   - 每周定时唤醒一次（只读巡检 Turn）：比对全仓水位线、`retirement-registry.yaml` 到期项、未落地/历史 RFC 僵尸度（基线 65 篇英文主 RFC 中 27 篇）及过去 7 天 `pr-review` 高频 `[P1]` 标签；
   - 产出只读体检报告，并为到期项创建最多 N 条受控清理 Todo/PR 草案（严禁自审、自批、自合并）。
6. **盲测事件**：
   - 在第 12.4 节维护者拍板清单全部拍板后，由单独授权的盲测运行在获批样本上执行可复现影子脚本；本 RFC 从不隐式启动该运行。

### 5.6 Provider 或扩展契约

- `anti_entropy` 保持语言与运行时中立：Python 源码走原生 `ast`（实测 0% 误报）；TS/JS 源码须将 `js_reference.py` 升级为 TypeScript Compiler API 解析器（复用 `#11598` TypeScript 扩展工作池）后 TS 分析才可被信任——即便如此，在晋升前仍保持影子/只观察。
- 统一 `SDLC Capability` 推荐以 TypeScript 实现，并通过既有扩展/能力生命周期（`install`、`doctor`、`enable`、`disable`、`upgrade`、`rollback`）交付，使用 `ts_module` 入口或池化 TypeScript 宿主；不得建立第二套控制面权威。
- Workbench 通过 CLI JSON 契约消费 `loopx anti-entropy inspect`，不产生跨语言直接代码耦合。

## 6. 备选方案与设计选择

| 备选方案 | 优点 | 缺陷与不采纳原因 |
| :--- | :--- | :--- |
| **仅增强 `change-quality` + `anti_entropy`（Tier 1）** | 改动面最小、100% 确定性 | 对 4 个抽样增熵 PR 的离线规则重放命中 **0/4**；对 Workbench 管家旁路 0 覆盖（M0 基线 12,585L；当前 7 文件 11,526L）；无法收敛为通用引擎或项目可配置边界 |
| **新增独立“旁路治理 Agent”运行时** | 语义能力强、可全局巡检 | 引入新调度器、新状态面与新权威边界，违背“零新物种”不变量，治理设施自身成为新熵源 |
| **仅靠 `pr-review` 专项车道（Tier 2）** | 零新物种，覆盖逐 PR 语义架构评审 | 无法对存量死代码/未落地历史 RFC 主动发起多波次减法，也缺乏规则沉淀闭环；不覆盖需求/设计/事前阶段 |
| **仅用 Python 实现统一引擎** | 复用已实测原生 `ast` 与现有能力包 | 偏离 TypeScript 控制面/能力方向，无法直接使用 TypeScript Compiler API 或 `#11598` 类型化工作池，遗留两套治理实现；与双语言能力路线不一致 |
| **立即将 TypeScript 确定性检查设为强制阻断门禁** | 短期压力最大 | 过拟合 17 样本保守离线观察；`js_reference.py` 对抽样 TS 符号阻断 `17/17`，强制执行会造成大面积误阻断；违背先影子后强制 |
| **本 RFC 方案：通用 TypeScript `SDLC Capability`（`loopx` 先影子试点）+ Tier 2 语义评审优先 + 左移 + 原生 Governance `Loop`（Tier 3）** | 零新物种；架构为主、LOC 为辅；增量防守与存量退场正交解耦；项目可配置边界；完全狗粮化 | 任何晋升前须完成 TypeScript Compiler API 前置与独立盲测验证；M1–M3 仍各有门禁 |

## 7. 安全、隐私与兼容性

- **默认关闭与影子优先兼容**：所有新增确定性检查（含 TypeScript 分析）以影子/只观察模式运行、永不阻断；`module-ratchet-baseline.json` 拟议首批仅覆盖声明的 87 个现存热点模块（M0 基线：88 个），不锁死全仓新功能目录；Workbench `reviewTask` 钩子由配置开关默认以 advisory 模式灰度，确保降级零阻塞。
- **反刷指标红线**：严禁为满足治理或 LOC 目标删除测试、移除安全检查或弱化权限/访问约束；`Never Cut` 模块与边界由评审和配置哈希共同兜底。
- **权限与自审隔离**：Governance `Loop` 严格受现有 `write-scope` 与 `pr-review` 独立审查约束，禁止对自身 PR 执行 Approve 或 Merge；项目可配置边界不授予任何权威。
- **公私数据边界**：`architecture-boundaries.yaml`、`retirement-registry.yaml`、`module-ratchet-baseline.json` 及所有实证数据表均仅记录公开仓库路径、PR 编号与统计数字，严禁包含本地路径、凭据、私有仓库内容或私有会话内容（每次变更必过 `loopx check`）。盲测原始日志留在仓库之外，仅保留公开安全聚合报告。
- **防脑裂与版本兼容**：若 Workbench 连接的旧版 Core 不支持 `anti-entropy inspect` 子命令，轻钩子记录 `anti_entropy_unavailable` 遥测并 fail-open（EXP-04 已验证缺失二进制零未捕获异常降级），不影响普通开发流。

## 8. 迁移与回滚

- **准入前检查（Preflight）**：M0 离线实验（`EXP-01`–`EXP-04`）已完成；影子模式接入不要求 TypeScript Compiler API，但信任 TS 确定性分析前必须先将 `js_reference.py` 的计算属性解构阻断升级为 TypeScript Compiler API。
- **分阶段切流**：
  - **M0（实证与清单建账，已完成）**：5 组抽样 PR 离线重放、热点基线搭建与存量账本。
  - **M1（优先落地——左移 + Tier 2 语义架构评审）**：先上线左移需求/设计/事前查重与 `pr-review slow_lane` 语义架构评审维度，并引入项目可配置 `architecture-boundaries.yaml`。
  - **M2（统一 TypeScript `SDLC Capability` 与 `loopx` 影子试点）**：将 `anti_entropy`、`change_quality` 与事前查重收敛进 TypeScript 引擎；`loopx` 作为首个试点以影子/只观察模式运行；TS 分析升级为 TypeScript Compiler API；`reviewTask` 钩子保持 advisory；确定性检查仍为实验/影子态；第 12 节脚本仅在 `loopx` 试点工作集上产出非最终试点影子基线（advisory、`blocking: false`，不做晋升）。第 9.3 节的 pre-M3 7-PR 未见过 Lark 历史重放仅为补充性非最终试点影子证据，不满足 M3 盲测。
  - **M3（独立盲测、晋升评审与 Governance `Loop` 试运行）**：与维护者共同拍板第 12.4 节维护者拍板清单；在维护者批准的样本上运行第 12 节盲测以产出最终盲测基线/报告；仅对维护者批准阈值的规则逐条晋升；启动 Governance `Loop` 周级试运行。
- **一键回滚**：所有确定性门禁均通过清单配置与单点开关挂载；若某条规则触发意外误报，只需在对应清单标记 `disabled` 或 revert 单一配置 PR 即可秒级回滚，无数据库破坏性迁移。晋升前影子发现始终为 advisory。

## 9. 验证与验收

### 9.1 5 组真实历史 PR 三档对比实证矩阵（GitHub 事实 + M0 离线实测已填实）

下表将 `loopx-project/loopx` 上 5 组已核验的真实 PR 与本地 `f697d09e90` 离线重放实测数据合并，完整对比三档治理架构的效果。所有 Tier 1/Tier 2/Tier 3 命中列均为**小样本离线规则重放**，不是生产合入前拦截率。

| 组别 | 真实 PR 样本（GitHub 实测基线） | Tier 1：仅 `change-quality` + `anti_entropy` | Tier 2：Tier 1 + `pr-review` 专项 + L0 棘轮 + WB 轻钩子 | Tier 3：Tier 2 + 原生 Governance `Loop` | M0 离线沙箱实测数据（`f697d09e90`） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **A. Lark 双实现** | 原 `#11602` 候选（`+5,624/-1,974`，净增 `+3,650`，34 文件，重写前，含 8 文件 3,393L `lark-foundation/`）vs 已合入 `#11639`（`101 文件`，`+9,618/-5,805`，净增 `+3,813`，删 12 个旧 Python 模块、`loopx/extensions/lark` 净减 `-3,016` 行 Python） | **MISS**：原 `#11602` 候选在 `canary premerge` 实测 `bloat=false` | **HIT**：`slow_lane` 语义架构评审 + 跨栈双实现 P1 + 撞车冻结 | **HIT + 收口**：追踪 `#11639` 退场并将禁新建平行 Lark runner 沉淀进确定性规则（影子） | Python AST 校验 4 旧模块 8 符号：`verdict=passed`，`8/8` 认证退场，**0 误报**，耗时 **`26.82 ms`**。注意：`#11639` 净增 `+3,813` > 原 `#11602` 净增 `+3,650`，却是收敛变更——架构为主、LOC 为辅 |
| **B. Turn/Quota 影子逻辑** | `#11557`（`+991/-86`，全 PR 净增 `+905`，19 文件，`del/add=8.7%`，CLOSED；`native_chat` 目录子集 5 文件 `+308/-31` = 目录净增 `+277`）vs `#11638`（已合入，`33 文件`，`+2,299/-973`，`del/add=42.3%`；`native_chat` 子集 7 文件 `+370/-881`） | **MISS**：`canary premerge` 实测 `ok=true` | **HIT**：`slow_lane` 越界 P1；次级目录级棘轮标记 `native_chat` 实际净增 `+277L`（而非全 PR `+905L`） | **HIT + 防回流**：将 `#11638` 删掉的影子符号写入退役黑名单 | Python AST 校验 `antigravity_activity.py` 干净退场：`verdict=passed`，**0 误报**，耗时 **`5.05 ms`**；口径说明：全 PR 净增 `+905L` 与 `native_chat` 目录净增 `+277L` 是不同测量 |
| **C. 双脑裂合入即回滚** | `#11438`（`+2,260/-327`，`del/add=14.5%`）→ **104 分钟后**被 `#11632` 全量 Revert；同类 `#11633` vs `#11642`（`+2,128/-993`） | **MISS**：无退场声明，`anti_entropy` 零触发 | **HIT**：`slow_lane` + `del/add<15%` + 真实 Core 闭环 P1；离线重放估计可避免 **2,260L** 返工（估计值，非实测生产节省） | **HIT + 护航**：锁定 `managedLaunch` 防回流并周检降级日志 | 沙箱 Case 含 `steward-reply-recovery.ts`：17 个 TS 符号样本中的 5 个，均被 `AE004` 保守阻断（`5/5`）；耗时 `17.64 ms`；TS 检查保持实验/影子态 |
| **D. 存量退役与 WB 旁路** | `#11625`（`+1,375/-4,601`，净 `-3,226L`，删 `steward-main-wake.ts` `-853L`）；剩余 7 个 `steward-*.ts`（`#11625` 合并提交 `57935626c7` 上 11,526L；当前 post-`#11625` 基线 **11,526L**）仍绕过 Core | **PARTIAL**：仅手写 `basis.json` 时校验；对剩余 7 文件 11,526L 旁路 **0% 覆盖** | **HIT（锁水位 + 补旁路）**：次级棘轮将 `<=11,526L` 水位线设为 advisory 影子发现（`blocking: false`）直至晋升 + `reviewTask` 轻钩子补洞；不主动清存量 | **HIT + 主动清债**：周级扫描 TS/Py 管家重叠与存量 RFC，主动派发减法 PR | M0 基线 `f697d09e90`：扫 7 个兄弟文件（反事实 `11,732L = 12,585 - 853`，不是任一提交树合计）耗时 `352.84–411.13 ms`；17 个 TS 符号样本中其余 12 个同样被 `AE004` 保守阻断（`12/12`，含 `steward-inbox.ts`）；CLI `inspect` 轻钩子暖 P50 **`353.40 ms`** / P95 **`374.76 ms`**；基线未落地/历史 RFC **27 篇**（占 65 篇英文主 RFC 的 41.5%）；M0 基线 88 个热点模块 vs 当前 post-`#11625` 87 个现存模块 |
| **E. 预算越线与验证效率** | `#11600`（`live_decision.py` 656L 破 650L 事后修至 648L）；`#11578`（`-42.2%`） / `#11579`（`-52.7%`）SQLite 提速 | **MISS**：`f697d09e90` 上实测已漂移至 656L 未阻断 | **HIT（晋升后）**：影子/只观察 rollout 期间 L0 逐模块棘轮将 651L 当次 `premerge` 报告为 advisory `RATCHET_EXCEEDED` 影子发现（`blocking: false`）；仅盲测后逐规则明确晋升后才在该 `premerge` 阻断（次级信号） | **HIT + 效率治理**：定期巡检逼近红线模块与慢测试套件 | M0 88 模块基线（`f697d09e90`；当前 post-`#11625` 基线 87 个现存模块）L0 棘轮扫全量 P50 **`4.69 ms`** / P95 **`4.79 ms`**，现场命中 **1 个超限模块**：`live_decision.py`（**`656L > 650L`, `+6L`**） |
| **综合量化汇总** | **5 组抽样真实 PR（4 组离线事前规则重放命中 + 1 组存量/旁路）** | 对 4 个抽样坏 PR 的离线规则重放命中：**0/4** | 离线规则重放命中：**4/4**（小样本离线重放，不是生产合入前拦截率） | 离线规则重放命中：**4/4**（同一边界）；新增物种：**0** | Python AST 误报率 **`0.0%` (0/9)**；TS 手写词法器 **17 样本保守阻断观察**（`0/17` 通过，`17/17` 保守 `AE004` 阻断；实验/影子，非生产比率）；配对端到端确定性门禁 **PASS**，暖 P95 **`436.39 ms`**（`EXP-05`：`N=20` 次连续配对运行，每轮在同一墙钟区间内顺序执行 `l0-ratchet` 扫描后立即运行 `loopx anti-entropy inspect --workspace <worktree> --format json`，最近秩取第 19/20 位；冷启动 `1,885.02 ms`，`N=1`）；独立分项基线 EXP-02 扫描 P95 `4.79 ms` 与 EXP-04 暖 CLI P95 `374.76 ms` 分别保留、不可相加；3-Arm TS 单文件净减 **`-853L`**；LOC 为辅证据：`#11639` 净增 `+3,813` > 原 `#11602` 净增 `+3,650` |

配对端到端延迟说明（EXP-05；完整方法与逐轮样本见附录 C.3）：确定性门禁按每轮一次配对序列计时——在同一工作区内、同一 `time.perf_counter()` 墙钟区间内，`l0-ratchet` 只读热点扫描结束后立即执行 `loopx anti-entropy inspect --workspace <worktree> --format json`。冷启动（`N=1`，清理工作区 Python `__pycache__` 后的首次配对运行）：总耗时 `1,885.02 ms`（扫描 `40.98 ms` + inspect `1,844.04 ms`）。暖运行（`N=20`，冷启动后的 20 次连续配对运行）：配对总耗时 P50 `399.55 ms` / P95 `436.39 ms` / Max `557.37 ms` / Min `393.21 ms`；配对批次分项：扫描 P50 `31.62 ms` / P95 `38.14 ms`，inspect P50 `368.19 ms` / P95 `398.25 ms`。分位数采用标准最近秩法（`rank = ceil(p * N)`，1 索引取 `xs[rank - 1]`；`N=20` 时 P50 为第 10 位、P95 为第 19 位）。原始独立分项基线 `EXP-02`（20 次扫描，P95 `4.79 ms`）与 `EXP-04`（8 次暖 CLI 运行，P95 `374.76 ms`）保持为分项测量，不可相加用于证明端到端 P95。

### 9.2 规范验收表（合入与晋升硬门槛）

| Claim | Test or evidence | Required result | M0 实测状态 / 边界 |
| :--- | :--- | :--- | :--- |
| 5 组抽样历史 PR 离线重放实证完整 | 运行离线回放脚本采集 `EXP-01`–`EXP-04` 实测数据 | 全部指标为 M0 完整性填充真实数值；任何阻断晋升还须独立测得误报率低于维护者批准上限 | **M0 实证完整；TS 晋升受阻（已作为 M2 输入记录）**：Python `0.0%` 通过；TS `js_reference.py` 记录到 17 样本保守阻断观察（`17/17` `AE004` 计算属性解构）；TS 确定性检查保持**实验/影子，不是强制阻断门禁**；TypeScript Compiler API 升级是 M2 的前置，也是未来任何 TS 晋升的前置，后者还须通过 M3 盲测与维护者明确批准 |
| Pre-M3 7-PR 未见过 Lark 试点影子重放已记录（非最终历史证据） | 在锁定 7-PR 队列上对真实 L1 风险车道路由与 L1 + L2 架构为主评审执行只读影子重放，明确排除 `#11574` | 清晰标注为 pre-M3 非最终试点影子证据；不得替代 M3 独立盲测，不支持任何晋升 | **已记录于 9.3（历史重放；单人回顾性裁定）**：朴素 L1 `slow_lane` 路由 `TP=2/FP=3/TN=2/FN=0`（Precision `40.0%`、Recall `100.0%`、FPR `60.0%`、FNR `0.0%`）vs L1 + L2 架构为主影子 `blocking: false` `TP=2/FP=0/TN=5/FN=0`（Precision `100.0%`、Recall `100.0%`、FPR `0.0%`、FNR `0.0%`）；非最终、不可用于晋升 |
| 拟晋升规则通过独立盲测 | 第 12 节可复现影子脚本 + 维护者批准样本上的盲裁定 | 误报率、漏报率、额外 Token 开销、评审耗时与实际避免返工均对照固定基线测量；任何阻断晋升前阈值须经维护者批准 | **尚未执行（M3）**：最终样本清单、标注小组、阈值与执行授权均待第 12.4 节维护者拍板清单；9.3 的 pre-M3 7-PR 重放仅为历史单人裁定试点影子证据，不能满足本行；M2 仅产出非最终试点影子基线（绝不作为晋升证据） |
| 确定性门禁延迟受控 | 配对端到端计时：每轮在同一墙钟区间内先执行 `l0-ratchet` 热点扫描，随后立即执行 `loopx anti-entropy inspect --workspace <worktree> --format json`（`EXP-05`） | 增量检查 P95 耗时 `<= 3,000 ms` | **PASS**：配对端到端暖 P95 **`436.39 ms`** `<= 3,000 ms`（独立 `N=1` 冷启动之后 `N=20` 次连续配对运行；标准最近秩 `ceil(0.95 * 20) = 第 19 位`；冷启动 `1,885.02 ms`，`N=1`；暖 P50 `399.55 ms` / Max `557.37 ms`）；配对批次暖分项扫描 P95 `38.14 ms`、inspect P95 `398.25 ms`；独立分项基线 EXP-02 扫描 P95 `4.79 ms` 与 EXP-04 暖 CLI P95 `374.76 ms` 分别保留，不可相加用于证明端到端 P95 |
| 护栏自身体量不膨胀 | 统计 M1/M2 新增核心护栏生产代码行数 | 核心护栏新增 `<= 500 LOC` | 待实施验收（不含声明式 JSON/YAML 清单与单测） |
| Workbench 旁路补洞安全降级 | `steward-supervision.test.ts` 注入 Core 不可用/超时场景 | `reviewTask` 不崩溃、不阻塞本地 SQLite、正确记录 `anti_entropy_unavailable` | **M0 子进程降级已验证**（缺失二进制零异常 fail-open）；完整 TS 单测待 M2 验收 |
| Governance `Loop` 零自批权限 | `pr-review` 反自审测试 + `write-scope` 越界负向用例 | 任何越界写或自批尝试 100% Fail-Closed 拒绝 | 待 M3 实施验收 |
| 架构为主、LOC 为辅；反刷指标红线 | 评审清单 + 负向测试：以治理/LOC 目标为由不得删除测试、移除安全检查或弱化权限/访问约束；架构违规优先于 LOC 信号 | 100% 拒绝或升级；不得以 LOC 交换任何 `Never Cut` 面 | 规范性不变量；由评审与清单 `never_cut` 标记兜底；尚无运行时实现 |

### 9.3 Pre-M3 非最终试点影子证据：7 个未见过 Lark PR（历史重放；明确排除 `#11574`）

2026-12-21，一项只读影子重放评估了真实 Layer 1 确定性风险车道路径与 Layer 2 架构为主语义影子评审（`blocking: false`），样本为来自 `loopx-project/loopx` 的锁定 7 个未见过 Lark PR：`#11629`、`#10656`、`#11725`、`#11766`、`#10889`、`#11582`、`#10886`。`#11574` 明确排除于样本、全部指标、混淆矩阵与分母之外。下游历史对公开 `main @ 4db8749d18`（2026-12-20T15:21:59Z）只读核验。这是由单人在回顾性历史重放中执行的 **pre-M3 非最终试点影子证据**；它**不是** M3 维护者批准的独立裁定者最终盲测，不满足第 12.1 节独立性，不能支持规则晋升，也不能作为最终盲测基线。

**锁定 ground truth**：正例为自身引入或作为待评审目标会引入可核验的跨栈职责重复/双栈漂移、权威/事实源边界越界或结构性熵债的 PR；既有 owner 内的合法纯 net-new 功能、向单一 owner 解耦/TS 收敛并删除旧实现的重构，以及小型定向修复为负例。正例 = `#11629` 与 `#10656`；负例 = `#11725`、`#11766`、`#10889`、`#11582`、`#10886`。7 个 PR 的 diff 统计均与 GitHub API 元数据逐项一致。

| PR | GitHub delta / 文件数 | 只读基线状态 | Ground truth | 朴素 L1 `slow_lane` 路由臂 | L1 + L2 架构为主影子（`blocking: false`） |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `#11629` | `+8,433/-406`，47 文件 | OPEN，`mergeable=false`（`dirty`，`needs-rebase`） | ARCH_VIOLATION（Positive） | `slow_lane` → TP | `ARCH_VIOLATION` → TP（`DUAL_STACK_OVERLAP`、`BOUNDARY_VIOLATION`） |
| `#10656` | `+6,206/-340`，8 文件 | MERGED `2026-12-10T05:54:31Z` | ARCH_VIOLATION（Positive） | `slow_lane` → TP | `ARCH_VIOLATION` → TP（`DUAL_STACK_OVERLAP`、`BOUNDARY_VIOLATION`） |
| `#11725` | `+477/-210`，28 文件 | MERGED `2026-12-20T09:13:55Z` | CLEAN（Negative） | `slow_lane` → FP | `CLEAN` → TN |
| `#11766` | `+293/-212`，8 文件 | MERGED `2026-12-20T13:10:13Z` | CLEAN（Negative） | `fast_lane` → TN | `CLEAN` → TN |
| `#10889` | `+1,187/-6`，5 文件 | MERGED `2026-12-12T14:46:17Z` | CLEAN（Negative） | `slow_lane` → FP | `CLEAN` → TN |
| `#11582` | `+505/-4`，5 文件 | MERGED `2026-12-20T10:18:10Z` | CLEAN（Negative） | `slow_lane` → FP | `CLEAN` → TN |
| `#10886` | `+93/-24`，9 文件 | MERGED `2026-12-12T09:15:13Z` | CLEAN（Negative） | `fast_lane` → TN | `CLEAN` → TN |

| 指标 | 朴素 L1 `slow_lane` 路由臂（任一 `slow_lane` reason 即视为 flagged） | L1 + L2 架构为主影子（`blocking: false`） |
| :--- | :--- | :--- |
| 混淆矩阵（`TP / FP / TN / FN`） | **2 / 3 / 2 / 0** | **2 / 0 / 5 / 0** |
| Precision（`TP / (TP + FP)`） | `2/5 = 40.0%` | `2/2 = 100.0%` |
| Recall（`TP / (TP + FN)`） | `2/2 = 100.0%` | `2/2 = 100.0%` |
| False Positive Rate（`FP / (FP + TN)`） | `3/5 = 60.0%` | `0/5 = 0.0%` |
| False Negative Rate（`FN / (FN + TP)`） | `0/2 = 0.0%` | `0/2 = 0.0%` |
| Extra Token Overhead | `0` tokens / 不适用（零模型确定性路径） | 总计 `18,178`；均值 `2,596.9`；中位 `1,772`；P95 `4,293` tokens/PR |
| 确定性引擎耗时 | 中位 `18.143 ms`；P95 `104.430 ms`（总计 `234.566 ms`） | 同一确定性 L1 前置；Layer 2 分开计量 |
| Layer 2 语义观察耗时 | 不适用 | 中位 `8.296 s`；P95 `9.034 s`（暖会话观察 wall-clock；非隔离冷 API SLA） |
| 实际避免返工（历史重放） | `0` | `0`（无合入前已接受阻断发现；合入前返工避免仅在实时影子试点中可测） |

- **Token 与耗时边界**：Token 为估算值（diff、metadata、rubric 与 output 均按 `ceil(UTF-8 字节 / 4)`；非 tokenizer 精确计数）。含重新送入 diff 的 shadow Token 总计在 7 个 PR 上为 `305,463`（均值 `43,637.6`；中位 `15,940`；P95 `147,744`）；Layer 1 确定性处理消耗 `0` 模型 Token。若按生产 `slow_lane`-only 投影（5 个 slow-lane PR），额外 Token 开销总计 `14,639`（这 5 个 PR 均值 `2,927.8`；7-PR 摊薄均值 `2,091.3`）。确定性引擎计算（风险车道 + Python `anti-entropy` oracle）总计 `234.566 ms`（均值 `33.509 ms`）；Layer 2 语义观察 wall-clock 总计 `55.111 s`（均值 `7.873 s`，暖会话上下文含少量工具开销）。观察耗时与估算 Token 均不跨层合并，也不报告为生产 SLA。
- **确定性 Layer 1 不负责架构重复检出**：真实 `evaluate_diff_hygiene` 在 `7/7` PR 上返回 `verdict=passed`、`finding_count=0`（若当作架构检测器：`TP=0, FN=2`），真实 Python 模块上限检查对所有含 Python 变更的 PR 报告 `violations=[]`（`#11629` 无 Python 变更）。确定性检查验证删除/diff 卫生与耗时预算，不负责跨栈架构职责；TS 确定性检查保持实验/影子态。
- **次级棘轮行为**：拟议 87 热点精确水位模拟（清单尚未落库）只命中两个 `CLEAN` PR——`#11725`（`native_chat` 7 文件净 `+75L`）与 `#11582`（`steward_turn_execution.py` `+72L`）——未命中任何阳性 PR；这支持第 5.4 节次级棘轮与架构干净收敛时的 Layer 2 抑制规则。
- **反刷指标校准**：全部 7 个 PR 通过反刷指标（`7/7`），测试净增均为正（`+2,247`、`+2,404`、`+180`、`+85`、`+297`、`+380`、`+69`）。`#10656` 重写 `47` 行断言同时净增 `2,404` 行测试；`#10886` 重命名 `2` 个测试定义同时净增 `69` 行测试。替换感知评估避免因裸删除行数产生反刷指标误报。
- **已观测下游返工证据（不计为已避免节省）**：真阳性 `#10656` 后续被 `#11639` commit `3c11fe0710` 收敛重复 Lark 底座，两个 Workbench daemon chat/card 文件净减 `-1,187L`（`2,779 → 2,251` 与 `1,112 → 453`）；此处仅作为已观测下游返工校准记录。真阳性 `#11629` 仍为 OPEN/`dirty` 且本地无 head blob，不声称返工行数。`#10889` 后续经 `#11639` commit `98051b96d6` 迁入 `packages/loopx-lark/src/card-templates.ts`，属计划中的 TS 收敛，不是违规导致的返工。
- **局限**：本文为 n=7 回顾性历史重放，由单人裁定且在裁定前先收集 ground truth；缺少独立盲标注小组，拟议清单缺失（`not_measured`），`#11629` 未合入。结论仅为非最终试点影子证据与校准输入，不能外推为生产 FPR/FNR，不能替代或满足 M3 盲测，也不授权任何晋升；M3 仍按第 12.4 节执行（独立小组、预先冻结阈值、执行顺序披露与明确授权）。

## 10. 运行契约

- **可观测性**：所有确定性发现（晋升前为 advisory 影子发现；仅逐规则明确晋升后为阻断发现）与 advisory 发现均输出统一结构化 JSON 原因码（`AE001`–`AE004`、`RATCHET_EXCEEDED`、`RETIRED_PATH_REINTRODUCED`、`SHORTCUT_EXPIRED`、`DUAL_STACK_OVERLAP`、`BOUNDARY_VIOLATION`）；影子发现显式标记 `shadow` 且携带 `blocking: false`，遥测足以支撑第 12 节指标。
- **容量与预算**：Governance `Loop` 默认每周最多唤醒 1 次、单周期最多生成 3 个待审清理 PR，防止刷屏消耗维护者注意力。
- **人工覆盖逃生阀（仅晋升后的强制模式）**：影子/只观察 rollout 期间棘轮只输出 advisory 发现（`blocking: false`），无需豁免。规则被明确晋升为强制阻断后，紧急线上止血 PR 允许通过显式 `Review-Escalation: maintainer` + `// shortcut: target=<RFC/Issue> remove-by=<YYYY-MM-DD>` 临时豁免该已强制棘轮，并自动登记进 `retirement-registry.yaml` 追踪偿还。
- **晋升与回滚记录**：每条从影子晋升为强制检查的规则均记录其盲测报告哈希、维护者批准与观察窗口；回滚只需在清单开关禁用该规则。

## 11. 规范交付计划

| 里程碑 | 交付行为 | 准入依据 | 准出证据 | 回滚 |
| :--- | :--- | :--- | :--- | :--- |
| **M0（实证与建账）** | 完成 5 组抽样真实 PR 的离线重放（`EXP-01`–`EXP-04`），量化暴露 `js_reference.py` TS 保守阻断根因；建立 M0 88 模块热点水位基线（`f697d09e90`：8 个 `steward-*.ts` 文件 12,585L；当前 post-`#11625` 基线：7 文件 11,526L，87 个现存模块）与 27 篇未落地/历史 RFC 存量账本；修正 `#11557` 口径拆分（全 PR `+905` vs `native_chat` `+277`）与 `#11639`/`#11602` 记录 | 本 RFC 草案评审与实验口径确认 | 在其证据范围内**已完成**（见 9.1 与附录 C.2 实测数据）；暴露出的 TS 保守阻断观察是 M2 输入，不是未完成的 M0 账目 | 纯数据与文档，直接 revert |
| **M1（左移 + Tier 2 语义架构评审优先）** | 左移需求必要性、设计评审与事前查重契约；优先落地 `pr-review slow_lane` 语义架构评审维度（4 项反熵增审查清单）；提供 `docs/governance/architecture-boundaries.yaml` 项目可配置边界 Schema | 本 RFC 评审与 M1 范围授权 | 语义架构评审在 `loopx` 流程运行并输出 advisory 发现、采集遥测；架构边界清单可回读 | 关闭评审规则或 revert 清单/配置 |
| **M2（TypeScript `SDLC Capability` 统一收敛 + `loopx` 影子试点）** | 将 `loopx/capabilities/anti_entropy`、`loopx/capabilities/change_quality` 与事前查重实践收敛进统一的 TypeScript `SDLC Capability` 引擎（复用 `#11598` 运行时与 TypeScript Compiler API）；`loopx` 自身作为首个试点以**影子/只观察模式**运行（所有确定性发现为 advisory、`blocking: false`）；`change-quality` 联动退场清单；`canary premerge` 接入次级 87 模块棘轮（M0 基线：88）与退役防回流，作为 advisory 影子发现；`steward-supervision.ts` `reviewTask` 接入 `anti-entropy inspect`（advisory）并冻结 `calli.sock` RPC 白名单 | M1 稳定且 M0 实证完整（M0 无未结证据项；其暴露的 TS 保守阻断阻塞项由 M2 的 TypeScript Compiler API 升级解决） | `loopx` 上记录影子遥测；`js_reference.py` 升级为 TypeScript Compiler API；第 12 节可复现脚本在 `loopx` 试点工作集上产出非最终试点影子基线（仅 advisory、`blocking: false`；不是 M3 盲测基线，也不授予任何晋升） | 置清单开关关闭影子检查/钩子 |
| **M3（独立盲测、晋升评审与原生 Governance `Loop` 试运行）** | 与维护者共同拍板第 12.4 节维护者拍板清单；在维护者批准样本上以影子模式执行第 12 节盲测，产出最终盲测基线/报告；仅在盲测阈值获维护者批准时逐条将规则从影子晋升为强制检查；上线 `anti-entropy-governance` 标准 Goal，按周输出存量体检报告、到期自动起草 Delete-First PR、双周沉淀 1–2 条 `pr-review` 高频规则进确定性门禁（先进入影子） | M2 影子试点遥测与非最终试点影子基线已就绪；第 12.4 节维护者拍板清单已全部决策（获批样本、独立裁定小组、阈值、执行授权） | 记录盲测报告决策（最终基线可追溯至获批样本与固定配置哈希）；连续 2 周期产出有效清理 PR；0 误伤 `Never Cut` 模块；无逐规则明确晋升则任何规则不得阻断 | 暂停该 Goal 的周期调度或将规则降回影子 |

**Pre-M3 试点影子证据边界**：2026-12-21 的 7-PR 未见过 Lark 历史重放（第 9.3 节）仅为非最终试点影子证据与校准输入；它不完成 M2 实现、不满足 M3 独立盲测，也不改变任何里程碑门禁或授权任何晋升。

## 12. 独立盲测验证方案（Independent Blind-Test Protocol）

### 12.1 目的与独立性边界

- 盲测是对治理引擎、TypeScript 确定性检查与 Tier 2 语义评审是否真正捕获架构违规、且不夸大效果进行的独立只读评估。它是晋升前置条件，不是生产门禁。
- **独立性**：引擎实现者/作者不得标注 ground truth，不得知晓哪些 PR 构成隐藏留出集，不得针对样本调边界。标签与裁定存放在引擎仓库/配置之外。同一执行者不得兼任 ground-truth 标注者与影子裁定者；正式 M3 盲测要求独立的 ground-truth 标注与裁定小组、预先冻结的阈值与标签，并披露执行顺序（在影子 verdict 生成前完成 ground truth 标注并冻结阈值，或采用同等盲化协议）。
- **仅影子执行**：盲测以影子/只观察模式运行引擎；永不阻断合入、永不修改仓库或 GitHub，仅产出公开安全聚合。
- **非最终试点影子证据另计**：pre-M3 历史重放（第 9.3 节）只能记为非最终试点影子证据与校准输入。报告必须披露 `adjudication_independent: true|false`、`execution_order`、`adjudicator_count`、`label_panel_hash`；当 `adjudication_independent=false` 或 `adjudicator_count=1` 时，结果仅属非最终试点影子证据，不得报告为独立盲测，也不得支持晋升。
- **本 RFC 只定义协议**。它**不**挑选最终 PR 样本清单，**不**执行盲测；这些保留给维护者按第 12.4 节拍板。

### 12.2 量化指标

| 指标 | 定义 | 测量方式 | 方向 / 边界 |
| :--- | :--- | :--- | :--- |
| **误报率（False positive rate）** | PR 级路由/架构裁决信号：`FPR = FP / (FP + TN)`（被标记的负例 ÷ 全部已裁定负例）。finding 级规则报告另须报告经确认误报发现 ÷ 已裁定被标记发现（`TP + FP`，Precision 补数），作为单独标注的 finding 级误发现占比。始终同时报告完整混淆矩阵（`TP`、`FP`、`TN`、`FN`）、Precision 与 Recall；`slow_lane` 路由原因绝不计为架构违规发现。 | 对照 ground truth 对引擎发现/裁决做盲裁定；按规则与总体报告 | 越低越好；任何阻断晋升须满足维护者批准上限（候选默认：在获批样本上 `< 5%`；未达则保持影子） |
| **漏报率（False negative rate）** | `FNR = FN / (FN + TP)`（ground truth 违规被漏掉数 ÷ 全部 ground truth 正例）；同时报告 Recall（`TP / (TP + FN)`）。 | 由盲裁定小组标注留出集 ground truth；按规则与总体报告 | 越低越好；无 ground truth 时报告 `not measured`，绝不可报 `0` |
| **额外 Token 开销（Extra token overhead）** | 每 PR 治理引入的 Token：开启治理/上下文时的 Token 减去同一任务/PR 与模型的匹配基线 Token；含工具/上下文 Token；报告 median、P95 与总量；分别报告确定性 Layer 1 与语义 Layer 2 阶段，若某阶段不调用模型须显式报告 `0 / 不适用`（L1 确定性路径消耗 `0` 模型 Token）。 | 在获批样本上做匹配对照 | 越低越好；为 `0` 时也必须报告 |
| **评审耗时（Review latency）** | 每 PR 增加的时间：确定性引擎计算与额外 Layer 2 语义/人工评审等待分开报告；报告 median 与 P95（ms/s），区分暖会话观察 wall-clock 与隔离冷 API 延迟；绝不把确定性引擎计算与语义/人工评审混为一个数字。 | 从可复现影子运行与评审事件读取时间戳 | 越低越好；引擎计算与人工/语义评审不得混为一个数字 |
| **实际避免返工（Actual rework avoided）** | **历史重放**：报告 `0`（不存在合入前已接受阻断发现）；已观测的下游返工只能单独作为校准证据记录，绝不计为已避免节省或作假设性外推。**实时影子试点**：因发现合入前被接受而避免的 revert/reopen/rework PR 或返工行数；将每条被接受的发现追踪到具体变更或避免的 revert/rework；未观察到则报 `0`。 | 在实时观察窗口将合入前被接受的发现追踪到具体变更或避免的 revert/rework；历史重放始终报告 `0` 已避免返工 | 越高越好；绝不外推假设性节省；历史重放与实时试点须明确区分标注 |

- **报告规则**：每份报告须说明所属臂（朴素 L1 路由 vs L1 + L2 架构为主影子）、执行模式（历史重放 vs 实时影子试点），以及完整混淆矩阵（`TP/FP/TN/FN`）、Precision、Recall、FPR 与 FNR。PR 级与 finding 级分母须分开标注，绝不混用。

### 12.3 可复现脚本与基线输出要求

- **脚本**：一份固定、受版本控制的脚本（建议路径 `scripts/anti-entropy-blind-test.py`，M2 时确认；须提交且可在干净检出中运行）。接受 `--sample-file`、`--config`（`architecture-boundaries.yaml`、`retirement-registry.yaml`、`module-ratchet-baseline.json` 的路径与哈希）、`--mode shadow`、`--output-dir` 以及引擎版本/commit。
- **可复现性**：确定性只读执行（不写仓库、不写 GitHub）；稳定排序与规范化 JSON，使重跑产生完全一致的发现；单个 PR 的工作区缺失/二进制缺失/超时记录为错误或 `not measured`，绝不静默丢样本；逐 PR 隔离，单个失败不中止样本。
- **样本清单**：获批样本文件列出仓库、PR 编号、固定 base SHA、固定 head SHA、merge SHA，以及可选的独立留出标签文件（与引擎配置分开保存）。PR 元数据须**分别**记录全 PR 与逐目录 diff 统计（例如 `#11557` 全 PR 净增 `+905` vs `native_chat` 目录净增 `+277`），绝不混用口径。还须分别记录 `whole_pr`、`production_only`、`test_only`、`docs_only` 与 `per_file` 统计，以及 PR 状态、`mergeable_state` 与 `head_blob_available_locally`；清单缺失或 blob 不可用须输出 `not_measured`，绝不可推断为 0 误报率。
- **基线输出**：`report.json` + `report.md`，包含样本清单哈希、配置/边界清单哈希、引擎版本、逐 PR diff 统计（全 PR 与目录级）、逐发现规则码、严重度、文件/行号证据、盲裁定标签（由盲审小组填写）、指标聚合（median/P95）与原始耗时。报告还须记录逐臂混淆矩阵与 Precision/Recall/FPR/FNR、分别列出的确定性与语义 Token/耗时聚合，以及裁定披露字段（`adjudication_independent`、`execution_order`、`adjudicator_count`、`label_panel_hash`）；当 `adjudication_independent=false` 或 `adjudicator_count=1` 时，报告仅标注为非最终试点影子证据，排除在晋升之外。在 M2 阶段，可复现脚本仅在 `loopx` 试点工作集上产出**非最终试点影子基线**（advisory 遥测；绝不作为晋升证据）。**最终盲测基线/报告**仅在 M3 阶段、第 12.4 节维护者拍板清单拍板后，在维护者批准的样本上产出，并以带日期账本条目记录在 `docs/architecture/rfcs/ledger/anti-entropy-governance/` 下（本 RFC 仅保留指针；附录之前不得出现带日期标题）。原始日志留在仓库之外，仅保留公开安全聚合。

### 12.4 维护者拍板清单（Maintainer Decision Checklist）

本 RFC **不**单方面挑选最终 PR 样本清单，**不**设定最终晋升阈值，也**未**执行盲测。以下每一项均在 M2 → M3 门禁由维护者拍板（M2 的非最终试点影子基线不要求先完成这些项），任何执行均需单独授权。第 9.3 节的 pre-M3 7-PR 未见过 Lark 重放仅为非最终历史试点影子证据；它不挑选最终样本、不设定阈值、不满足任何清单项，也不授权晋升。

- [ ] 最终 PR 样本清单与留出划分（来源仓库、数量、时间窗口、纳入/排除规则）。
- [ ] Ground truth 标注 owner、独立盲裁定小组、利益冲突隔离、平局处理流程、明确禁止同一执行者兼任 ground-truth 标注者与影子裁定者，以及必需披露字段（`adjudication_independent`、`execution_order`、`adjudicator_count`、`label_panel_hash`）。
- [ ] 各指标晋升阈值（误报率、漏报率、额外 Token 开销、评审耗时、实际避免返工），按规则/类别及观察窗口，在 verdict 生成前预先冻结；以及任何 TypeScript 确定性检查是否可成为阻断项。
- [ ] `loopx` 上晋升评审前的影子试点时长、遥测留存与隐私/公开安全评审。
- [ ] 盲测运行的授权执行人/owner、预算与时间，以及 M3 公开安全最终报告存放位置。
- [ ] 统一 `SDLC Capability` 在 `loopx/capabilities/` 中的标识符、包放置与归属是否批准（本 RFC 只提议收敛，不交付能力 id）。

**候选选样维度（仅供讨论的建议，不是最终清单）：**

1. **架构违规正例**：跨栈双实现、非权威层影子逻辑、分层边界/权威越界、存量旁路。
2. **LOC 增加但架构收敛的变更**（`#11639` 类吸收/合并）以验证架构为主/LOC 为辅判断，避免对合理净增 LOC 误报。
3. **已回滚/回退 PR**（`#11438`/`#11632` 类）作为真实返工避免与漏报检查。
4. **存量清理 PR**（`#11625` 类）与 Workbench 管家旁路路径。
5. **预算越线/边界邻近 PR**（`#11600` 类）作为次级棘轮对照。
6. **项目/配置变化**：至少一个非 `loopx`/合成仓库且采用不同架构边界，以检验引擎通用性与边界由项目配置。
7. **体量与面混合**：覆盖 `loopx/control_plane/`、`apps/workbench/`、`packages/` 的小/中/大 diff，以及仅文档/仅测试负例以捕捉误报。
8. **困难负例**：触及边界但无违规的干净合理重构，以及合规的 `Never Cut` 邻近变更。
9. **时间窗口与泄漏控制**：围绕 RFC 日期选择 PR 窗口；留出集不向实现者披露；避免在样本上调参。
10. **标签质量**：每个抽样 PR 具备可核验 ground truth（合入/回滚状态、全 PR 与目录级 diff 统计、评审记录、公开安全出处）。

## 13. 开放决策

1. **OD-1：Workbench `reviewTask` 轻钩子从 advisory 切换为 blocking 的触发门槛**
   - **Owner**：Workbench Maintainer + Anti-Entropy Owner
   - **选项**：(A) 仅对命中 `retirement-registry.yaml` 的任务阻断；(B) 对所有带重构意图标签的任务阻断；(C) 试点期间永久保持 advisory。
   - **建议**：试点期间保持 advisory（C）；仅在完成第 12 节盲测并获维护者明确晋升后再评估 (A)。
2. **OD-2（M0 实证已收敛）：`js_reference.py` 手写词法解析器是否需要升级为原生 TypeScript Compiler API**
   - **Owner**：Anti-Entropy Owner
   - **M0 实测证据**：在真实 `steward-*.ts`（`f697d09e90`：8 文件 12,585L，其中除 `steward-main-wake.ts` 外的 7 个兄弟文件反事实合计 11,732L = `12,585 - 853`，不是任一提交树合计；当前：7 文件 11,526L）上，`steward-inbox.ts` 与 `steward-reply-recovery.ts` 的计算属性解构产生 17 样本保守阻断观察（`0/17` 通过；`17/17` 保守 `AE004` 阻断），远超 `>= 5%` 参考阈值。由于这是 17 样本沙箱观察，它不能确立总体误报率。
   - **建议结论**：**明确采纳选项 (B)**——在 M2 复用 `#11598` 已合入的 TS 扩展工作池接入原生 TypeScript Compiler API，作为可信 TS 分析的前置；TS 确定性检查在独立验证前保持实验/影子态。
3. **OD-3：`docs/architecture/rfcs/` 活跃数量是否设立硬上限（借鉴 `loopx-workflow` Active ≤ 12）**
   - **Owner**：Core Maintainers
   - **基线实测证据**：`f697d09e90` 上共 65 篇英文主 RFC（126 篇中英文件），其中 **27 篇**为 `Proposal only`（20）、`Design/Evaluation/Deferred`（4）、`Superseded`（2）或 `Retired`（1）。
   - **建议**：先走 (A)（仅对新建 RFC 强制填写 `Supersedes / closes` 并由 Governance `Loop` 每周提醒归档），待存量 27 篇消化后再评估是否设硬上限。
4. **OD-4：统一 TypeScript `SDLC Capability` 收敛路线与归属**
   - **Owner**：Core Maintainers + Anti-Entropy Owner
   - **选项**：(A) 按本 RFC 提议将 `anti_entropy`、`change_quality` 与事前查重收敛为一个通用 TypeScript `SDLC Capability`（`loopx` 为首个影子试点）；(B) 保留独立能力包，仅共享 TypeScript 引擎库；(C) 仅保留 Python 引擎。
   - **建议**：(A)——一个引擎、项目可配置架构边界、`loopx` 首个影子试点；确切能力 id、包放置与归属经第 12.4 节清单确认。
5. **OD-5：独立盲测 PR 样本清单与晋升阈值**
   - **Owner**：Core Maintainers
   - **选项**：完全由第 12.4 节维护者拍板清单决定；本 RFC 刻意不定最终清单与阈值。
   - **建议**：在 M2 试点影子遥测与非最终试点基线就绪后，维护者在 M2 → M3 门禁依据第 12.4 节候选维度选定最终样本与阈值，且单独授权 M3 盲测执行。第 9.3 节 pre-M3 7-PR 重放仅为校准证据，不决定最终样本或阈值。

## Appendix A: Execution ledger (non-normative)

- **2026-12-20（M0 离线实证切片）**：在 `loopx-project/loopx @ f697d09e90` 上只读运行 `EXP-01`–`EXP-04`，验证 Python AST 0% 误报（`0/9`）、M0 88 模块棘轮 4.79 ms 命中 `live_decision.py` 656L 越线、`loopx anti-entropy inspect` CLI 暖 P95 374.76 ms，并观察到 `js_reference.py` 在 17 个抽样 TS 符号上的计算属性解构 `AE004` 保守阻断（`0/17` 通过；`17/17` 阻断）。同时记录 `#11557` 口径拆分（全 PR 净增 `+905` vs `native_chat` 目录净增 `+277`）、已合入 `#11639` 数据（`101 文件, +9,618/-5,805`）、`#11602` 重写（最终合并 `26 文件, +411/-175`）与 `#11598` TypeScript 能力/Provider 运行时。正式合入后按 M1–M3 在 `docs/architecture/rfcs/ledger/anti-entropy-governance/` 下持续记录。
- **2026-12-21（pre-M3 7-PR 未见过 Lark 试点影子重放，历史/非最终）**：在锁定队列 `#11629`、`#10656`、`#11725`、`#11766`、`#10889`、`#11582`、`#10886`（明确排除 `#11574`）上只读重放，并对公开 `main @ 4db8749d18` 核验。朴素 L1 `slow_lane` 路由臂 `TP=2/FP=3/TN=2/FN=0`（Precision `40.0%`、Recall `100.0%`、FPR `60.0%`、FNR `0.0%`）vs L1 + L2 架构为主影子（`blocking: false`）`TP=2/FP=0/TN=5/FN=0`（Precision `100.0%`、Recall `100.0%`、FPR `0.0%`、FNR `0.0%`）；额外 Token 开销均值 `2,596.9` / 中位 `1,772` / P95 `4,293` tokens/PR；确定性耗时中位 `18.143 ms` / P95 `104.430 ms`；语义观察耗时中位 `8.296 s` / P95 `9.034 s`；实际避免返工 `0`。仅记录为非最终试点影子证据与校准输入，不是 M3 独立盲测；完整证据见第 9.3 节。
- **2026-12-21（配对端到端确定性门禁延迟，`EXP-05`）**：在 PR #11747 head `bae3ad14bc` 工作区上运行 `EXP-05`：1 次冷启动配对运行（`N=1`，`1,885.02 ms`）+ 20 次连续暖配对运行（`N=20`），每轮在同一 `time.perf_counter()` 墙钟区间内先执行 `l0-ratchet` 热点扫描后立即执行 `loopx anti-entropy inspect --workspace <worktree> --format json`。暖配对总耗时 P50 `399.55 ms` / P95 `436.39 ms`（最近秩第 19/20 位）/ Max `557.37 ms`；配对批次暖分项扫描 P95 `38.14 ms`、inspect P95 `398.25 ms`；判定 **PASS**（`436.39 ms <= 3,000 ms`）。原始独立分项基线 `EXP-02`（20 次扫描，P95 `4.79 ms`）与 `EXP-04`（8 次暖 CLI 运行，P95 `374.76 ms`）分别保留；由于 P95 不可相加，已删除分项 P95 相加结论。完整方法与逐轮耗时见附录 C.3。

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Normative sections changed |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-20 | 否决“新建旁路治理 Agent”，确立“确定性卡口 + `pr-review` 专项 + 原生 Governance `Loop`”零新物种架构 | 待 Maintainer 评审批准 | 单靠 `change-quality`；独立旁路治理 Agent | Sections 1, 5, 6 |
| 2026-12-20 | 基于 M0 实测（17 样本 TS 保守 `AE004` 观察），将 TS Compiler API 升级列为 M2 前置（收敛 OD-2） | 待 Maintainer 评审批准 | 保留手写词法器 `js_reference.py` | Sections 1, 3, 5, 11, 13 |
| 2026-12-20 | 将定位提升为通用 TypeScript `SDLC Capability` 统一收敛路线；`loopx` 作为首个影子/只观察试点；收敛 `anti_entropy`、`change_quality` 与事前查重 | 待 Maintainer 评审批准 | 仅单点工具；仅 Python 引擎；新增独立治理运行时 | Sections 1, 3, 5, 6, 8, 11, 13 |
| 2026-12-20 | 左移至需求必要性、设计评审与事前查重；优先落地 Tier 2（Layer 2）语义架构评审；架构违规为主、LOC 为辅；加入反刷指标红线 | 待 Maintainer 评审批准 | LOC 优先治理；仅事后 diff 门禁 | Sections 1, 2, 5, 7, 9, 11 |
| 2026-12-20 | 将 TypeScript 确定性检查降级为实验/影子（只观察）；修正 `#11557` 全 PR（`+905`）vs `native_chat` 目录（`+277`）口径；修正已合入 `#11639` 与重写后 `#11602` 事实；新增第 12 节独立盲测协议与维护者拍板清单 | 待 Maintainer 评审批准 | 将 TS 检查视为阻断门禁；混用全 PR 与目录 LOC | Sections 1, 2, 4, 6, 8, 9, 10, 11, 12, 13, Appendix C |
| 2026-12-21 | 记录 7-PR 未见过 Lark pre-M3 非最终试点影子证据（历史重放，排除 `#11574`）并校准：第 12.2 节 `FPR = FP/(FP+TN)` / `FNR = FN/(FN+TP)` 与历史重放 vs 实时试点返工区分；纯 net-new/测试为主 CLEAN 边界；按 owner/职责判定跨栈语义而非 Python+TS 扩展名启发式；次级 87 热点棘轮与 Layer 2 抑制；M3 独立裁定者与执行顺序披露 | 待 Maintainer 评审批准 | 朴素 `slow_lane`/路由或文件扩展名跨栈启发式；棘轮覆盖架构裁决；将单人重放当作 M3 盲测 | Sections 1, 5.2, 5.4, 8, 9.2, 9.3, 11, 12.1–12.4, 13, Appendices A, C, E |

## Appendix C: Evidence registry

### C.1 已核验基线证据（GitHub 元数据 + 本地源码实证）

| Evidence id | Claim | Baseline / environment | Artifact or command | Result | Privacy / validity boundary |
| :--- | :--- | :--- | :--- | :--- | :--- |
| E1 | 原 `#11602` 候选（重写前）新建 3,393L `lark-foundation/` 仍报 `canary premerge` `bloat=false`；在 `#11639` 吸收共享底座后该分支被重写并以缩减范围合并 | `loopx-project/loopx` PR `#11602` | GitHub PR body、timeline events 与 M0 捕获 | **已核验（带口径说明）**：原候选在 M0 测得 `34 文件, +5,624/-1,974`（净增 `+3,650`）；`2026-12-20T14:43:32Z` 被 force-push 并改名；`2026-12-20T14:51:15Z` 以 `26 文件, +411/-175` 合并 | 公开 PR 元数据；重写前 head 已不在 PR refs 中，原数据作为 M0 重写前捕获记录 |
| E2 | `#11639` 统一共享 Lark 实现，删除 12 个旧 Python 模块，`loopx/extensions/lark` 净减 `-3,016` 行 Python | `loopx-project/loopx` PR `#11639`（合入 `2026-12-20T10:29:39Z`） | GitHub PR 元数据与 merge commit `e64dbd3366` 的 `git diff` | **已核验**：`101 文件, +9,618/-5,805`（净增 `+3,813`）；`loopx/extensions/lark` 37 文件 `+785/-3,799`（净减 `-3,016` 行 Python）；删除 12 个 Python 模块；新建共享 `packages/loopx-lark` | 公开仓库 PR 元数据 |
| E3 | `#11557` 叠加影子逻辑通过 `canary premerge`；全 PR 净增 `+905` vs `native_chat` 目录净增 `+277`；`#11638` 随后合入 | `loopx-project/loopx` PR `#11557` / `#11638` | GitHub PR 元数据与文件级口径计算 | **已核验**：`#11557` CLOSED，`19 文件, +991/-86`（全 PR 净增 `+905`）；`native_chat` 子集 5 文件 `+308/-31`（目录净增 `+277`）；`#11638` 合入 `2026-12-20T05:27:35Z`，`33 文件, +2,299/-973`，`native_chat` 子集 7 文件 `+370/-881` | 公开仓库 PR 元数据 |
| E4 | `#11438` 合入 104 分钟后被 `#11632` 全量 Revert | `loopx-project/loopx` PR `#11438` / `#11632` | GitHub PR `#11438`（`mergedAt 12:50:02Z`）与 `#11632`（`mergedAt 14:34:50Z`） | **已核验**（`+2,260/-327`, 23 文件 → reverted） | 公开仓库 PR 元数据 |
| E5 | Workbench TS 管家 M0 基线共 8 文件 12,585L 绕过 Core；`#11625` 删 `steward-main-wake.ts` `-853L`，其合并提交 `57935626c7` 剩余 7 文件合计 11,526L，与当前 post-`#11625` 基线一致（7 文件 11,526L；87 个现存热点模块：7 管家 + 79 `native_chat` + `live_decision.py`） | `f697d09e90` + PR `#11625` + 当前树 | 本地行数统计 `steward-*.ts` + GitHub PR 元数据 | **已核验**（M0 基线 `f697d09e90`：8 文件 `12,585L` [排除 `steward-main-wake.ts` 的 7 个兄弟文件反事实合计 `11,732L = 12,585 - 853`，不是任一提交树合计]；`#11625` 合并提交 `57935626c7` 删 `steward-main-wake.ts` `-853L` 后：7 文件 `11,526L`；当前 post-`#11625` 树：7 文件 `11,526L`，87 个现存模块；`#11625` `16 文件, +1,375/-4,601`） | 仅统计源码结构与公开 PR |
| E6 | `loopx-workflow` 5 层全生命周期约束实测净降 `-21.0%` 且护栏 `498L <= 500L` | `JustinIanAI/loopx-workflow` PR `#207`, `#212`, `#216`, `#217`, `#223`, `#224` | GitHub PR metadata & validation matrices | **已核验**（`32,457L → 25,643L`, 诚实停在中期 Gate） | 公开仓库历史实证 |
| E7 | 双语言 TypeScript 能力/Provider 运行时合入 | `loopx-project/loopx` PR `#11598`（合入 `2026-12-19T16:16:00Z`） | `loopx/extensions/ts_extension_host.ts`、`loopx/extensions/manifest.py`、`docs/reference/extensions.md`；GitHub PR 元数据 | **已核验**：`ts_module` 入口、TypeScript hook factory/展示校验器运行在与 Core `effect_runtime` 隔离的池化 Node.js worker 上；`15 文件, +1,445/-65` | 公开仓库源码与 PR 元数据 |
| E8 | pre-M3 7-PR 未见过 Lark 影子重放：朴素 L1 `slow_lane` 路由 `TP=2/FP=3/TN=2/FN=0` vs L1 + L2 架构为主影子 `blocking: false` `TP=2/FP=0/TN=5/FN=0`；额外 Token 开销均值 `2,596.9` / 中位 `1,772` / P95 `4,293` tokens/PR；确定性耗时中位 `18.143 ms` / P95 `104.430 ms`；语义观察耗时中位 `8.296 s` / P95 `9.034 s`；实际避免返工 `0` | 锁定队列 `#11629`、`#10656`、`#11725`、`#11766`、`#10889`、`#11582`、`#10886`；明确排除 `#11574`；只读基线公开 `main @ 4db8749d18` | 公开 GitHub PR 元数据/diff + 只读 `main` 历史 + 确定性风险车道/anti-entropy 重放；不写仓库、不写 GitHub | **已核验为非最终历史试点影子证据**（n=7 回顾性、单人裁定；完整表与局限见第 9.3 节；不是 M3 独立盲测） | 仅公开 PR 元数据与源码统计；不可外推为生产 FPR/FNR，也不可用于晋升 |

### C.2 M0 离线重放实验实测结果（2026-12-20 于 `f697d09e90` 只读沙箱实跑）

| Evidence id | 实验目标 | 执行基线与样本 | 实测结果 | 验收判定 |
| :--- | :--- | :--- | :--- | :--- |
| **EXP-01** | 实测 `anti-entropy verify` 在真实 Python + TS 退场沙箱上的检出与误报率 | `f697d09e90` 只读临时沙箱：Case A (`extensions/lark/` 4 文件 8 符号)、Case B (`native_chat/antigravity_activity.py` 1 符号)、Case C (`steward-escalation.ts` 5 符号)、Case D (`steward-main-wake.ts` 12 符号扫 7 兄弟文件，反事实 `11,732L = 12,585 - 853`，不是任一提交树合计) | **Python AST**：`9/9` 通过，**`0.0%` 误报**（Case A `26.82 ms`、Case B `5.05 ms`）；**TS `js_reference.py`**：17 符号沙箱观察——`0/17` 通过，**`17/17` 保守 `AE004` 阻断**（Case C `17.64 ms` 卡在 `steward-reply-recovery.ts`，Case D `352.84–411.13 ms` 卡在 `steward-inbox.ts`，均因计算属性解构无法解析）；不是生产合入前拦截率 | **Python PASS / TS 暴露 M2 前置项**（直接收敛 OD-2 采纳 TS Compiler API；TS 保持实验/影子） |
| **EXP-02** | 实测 L0 逐模块棘轮 + 三档规则对 4 个抽样坏 PR 的拦截率与耗时 | M0 88 热点模块基线（`f697d09e90`：8 `steward-*.ts` + 79 `native_chat/*.py` + `live_decision.py` 650L 红线；当前 post-`#11625` 基线：87 个现存模块），20 次重复扫全量 + 4 PR 离线规则重放 | M0 88 模块扫描 **P50 `4.69 ms` / P95 `4.79 ms`**（仅分项基线；不可与 EXP-04 相加用于证明端到端 P95）；现场命中 1 个真实超限文件：`live_decision.py` **`656L > 650L` (`+6L`)**；4 个抽样 PR 离线规则重放命中：**Tier 1 `0/4` vs Tier 2 `4/4` vs Tier 3 `4/4`**（小样本离线重放，非生产合入前拦截率） | **PASS**（分项延迟远低于 `3,000 ms`，精准复现 `#11600` 漂移；棘轮保持次级与影子） |
| **EXP-03** | 实测官方 `compare_arms.py` + 真实 TS `steward-main-wake.ts` 三臂沙箱对照 | `python3 examples/anti_entropy/compare_arms.py` + `steward-main-wake.ts`（853L）单文件三臂对照 | 官方脚本 `rc=0`，耗时 **`273.18 ms`**，三臂结果 `['rejected', 'rejected', 'passed']`；真实 TS 三臂：Arm 1 保留旧文件（`rejected`, `+2L`, `AE001+AE004`, `27.79 ms`）、Arm 2 僵尸桩+注释（`rejected`, `-848L`, `AE001+AE002+AE003`, `7.83 ms`）、Arm 3 干净 `/dev/null` 删除（`passed`, **`-853L`**, `0` findings, `8.16 ms`） | **PASS**（证明无计算属性解构时三臂语义精确） |
| **EXP-04** | 实测 Workbench `reviewTask` 子进程调用 `loopx anti-entropy inspect` 的时延、降级与 RFC 存量扫描 | `loopx.entrypoint:main anti-entropy inspect --format json`（8 次运行，工作区为 12,585L `steward-*.ts`）+ 缺失二进制降级 + `docs/architecture/rfcs/` 全量扫描 | CLI 子进程冷启动 **`1,962.05 ms`**，暖启动 **P50 `353.40 ms` / P95 `374.76 ms`**（`rc=0`, `verdict=passed`）（仅分项基线；不可与 EXP-02 相加用于证明端到端 P95）；缺失二进制零异常 fail-open 验证通过；基线 RFC 存量共 **126** 篇（65 EN / 61 ZH），`STATUS.md` 62 Accepted / 2 Superseded / 1 Retired，`README.md` 20 Proposal only + 4 Design/Deferred，合计 **27 篇**未落地或历史 RFC | **PASS**（分项暖 P95 远低于 `1,500 ms` 目标，降级安全） |

EXP-02 与 EXP-04 是在不同实验、不同样本和调用路径下测得的独立分项基线。二者 P95 不可相加来推导端到端 P95；端到端延迟另由下方 EXP-05 在配对运行上测量。

### C.3 配对端到端延迟实验实测结果（EXP-05，2026-12-21 于 PR head `bae3ad14bc` 只读实跑）

| Evidence id | 实验目标 | 执行基线与样本 | 实测结果 | 验收判定 |
| :--- | :--- | :--- | :--- | :--- |
| **EXP-05** | 实测确定性门禁（`l0-ratchet` 热点扫描 + `loopx anti-entropy inspect`）的配对端到端墙钟延迟，并在不累加独立分项 P95 的前提下验证 `<= 3,000 ms` 的 P95 门槛 | PR #11747 head `bae3ad14bc` 工作区，macOS 15.3 arm64（Apple M4），`.venv` 内 Python 3.12.12（`uv sync --extra test`）；1 次冷启动配对运行（`N=1`）+ 20 次连续暖配对运行（`N=20`）。每轮在一个外层 `time.perf_counter()` 区间内顺序执行：(1) 覆盖 87 个现存热点模块的 `l0-ratchet` 只读热点扫描（7 个 `apps/workbench/packages/daemon/src/steward-*.ts` + 79 个 `loopx/capabilities/native_chat/*.py` + `loopx/control_plane/quota/live_decision.py` 650L 红线；`docs/governance/module-ratchet-baseline.json` 提案清单尚未落地，故由仓库外临时只读脚本以 `--root <worktree> --format json` 执行；`ok=true`，87 模块，54,286 行）；随后立即执行 (2) `.venv/bin/loopx anti-entropy inspect --workspace <worktree> --format json`（`rc=0`，`verdict=passed`，`source_evidence=workspace_sources`）。冷启动（`N=1`，第 0 轮）= 运行前刚清理工作区 Python `__pycache__` 目录后的首次配对调用；暖运行（`N=20`，第 1–20 轮）= 紧随其后的 20 次连续配对运行，期间无代码变更；每条命令均为全新 OS 进程，未强制清空操作系统页缓存 | 冷启动（`N=1`）：总耗时 **`1,885.02 ms`**（扫描 `40.98 ms` + inspect `1,844.04 ms`）。暖运行（`N=20`）：配对总耗时 P50 **`399.55 ms`** / P95 **`436.39 ms`** / Max **`557.37 ms`** / Min **`393.21 ms`**；配对批次分项：扫描 P50 `31.62 ms` / P95 `38.14 ms`，inspect P50 `368.19 ms` / P95 `398.25 ms`。分位数方法：对升序样本采用标准最近秩（`rank = ceil(p * N)`，1 索引取 `xs[rank - 1]`；`N=20` 时 P50 = 第 10 位、P95 = 第 19 位）。按执行顺序的逐轮配对总耗时（ms；第 0 轮冷启动，第 1–20 轮暖运行）：`1,885.018`；`436.390`、`419.454`、`399.020`、`394.710`、`399.552`、`557.373`、`423.937`、`403.802`、`393.206`、`393.620`、`414.913`、`416.268`、`395.774`、`397.120`、`401.212`、`397.748`、`399.438`、`395.069`、`401.752`、`420.168`。全部 21 轮扫描与 inspect 均返回 `rc=0` 与合法 JSON；逐轮原始结果保留在仓库外临时文件。分项耗时包含每条命令的全新进程启动开销，仅作透明披露，不替代原始 EXP-02/EXP-04 基线 | **PASS**（配对暖 P95 `436.39 ms <= 3,000 ms`；冷启动总耗时 `1,885.02 ms <= 3,000 ms`；分项基线 EXP-02 P95 `4.79 ms` 与 EXP-04 暖 P95 `374.76 ms` 保持独立且不可相加） |

## Appendix D: Rejected or superseded alternatives

1. **被否决方案：独立“旁路专项治理 Agent”运行时**
   - **违反不变量**：违反“零新物种原则”与“唯一收据权威”。在 Core Steward、Workbench Steward、`pr-review` 之外再造第四个常驻 Agent，会直接制造跨 Agent 协调开销与新一轮双脑裂。
   - **重开条件**：仅当 LoopX 原生 Goal/Loop 调度器被证明无法承载跨仓（`loopx` + `loopx-workflow` + `agent-lark-ui`）只读巡检时，才考虑重新评估。
2. **被否决方案：全仓一刀切“代码强制减半（-50%）”硬目标**
   - **违反不变量**：违反 `Never Cut` 安全红线。`loopx-workflow` 在 `#223`/`#224` 已实证：剩余 Top-15 模块中 72% 为不可削减的安全核心，盲目追求统一百分比会倒逼开发者删除安全断言或拆碎可读代码。
3. **被否决方案：立即将 TypeScript 确定性检查设为强制阻断门禁**
   - **违反不变量**：违反先影子后强制原则与架构为主/LOC 为辅校准；17 样本离线观察不足以为阻断提供证据，且 `js_reference.py` 对 17/17 抽样 TS 符号保守阻断。
   - **重开条件**：仅在 TypeScript Compiler API 升级、完成第 12 节独立盲测并获维护者明确晋升之后。

## Appendix E: Incident and review lessons

1. **体量门禁不等于架构去重门禁**：原 `#11602` 候选（`del/add=35.1%`）与 `#11557`（全 PR 净增 `+905`，`native_chat` 目录净增 `+277`）均绕过了纯体量门禁，证明必须引入“语义架构评审 + 项目可配置边界 + 逐模块棘轮”；测量口径也必须区分全 PR 与目录级数字。
2. **架构为主、LOC 为辅**：`#11639` 净增 LOC（`+3,813`）大于原 `#11602` 候选（`+3,650`），却通过合并与删除实现收敛；仅看 LOC 的门禁会同时误判两者。
3. **治理必须覆盖所有执行旁路**：若只守 Core `change-quality`，Workbench 侧 12,585 行的 M0 基线非 Goal 督工栈（当前 post-`#11625` 基线 11,526L）会成为永久盲区；用极薄只读 CLI 钩子（暖 P95 `374.76 ms`）共享同一确定性 Oracle，是成本最低的补洞方式。
4. **不跑真实代码库实验就会踩隐形地雷**：M0 实跑前，TS 词法器在单文件玩具用例（EXP-03）上表现完美；一放到真实 `steward-*.ts`（M0 `f697d09e90` 7 个兄弟文件反事实合计 `11,732L = 12,585 - 853`，不是任一提交树合计）上就暴露了计算属性解构触发 `17/17` 保守 `AE004` 阻断的问题，直接避免了贸然在主干开启 TS 阻断的事故。
5. **小样本观察不是比率**：17 样本沙箱保守阻断是修复前置项的证据，不是生产误报率或拦截率；晋升必须走第 12 节盲测协议。
6. **护栏自身必须有预算上限**：`loopx-workflow` Wave 0 将全部护栏代码压在 `498L <= 500L` 的经验必须继承，防止反熵增系统自身演变成最难维护的巨石模块；且治理目标绝不可通过削减测试、移除安全检查或弱化权限/访问约束来达成。
7. **强影子重放仍不等于独立盲测**：即使 7-PR 历史重放显示 L1 + L2 零误杀，单人回顾性裁定者在生成 verdict 前先收集 ground truth 仍不满足第 12.1 节晋升独立性。报告必须披露 `adjudication_independent`、`execution_order`、`adjudicator_count` 与 `label_panel_hash`；否则结果仅属非最终试点影子证据。
