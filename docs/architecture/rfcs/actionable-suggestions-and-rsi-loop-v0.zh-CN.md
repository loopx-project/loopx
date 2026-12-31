# RFC：可执行建议队列与轨迹驱动自改进闭环（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** Proposal（提案阶段，尚未实现）
- **作者 / 维护者：** LoopX Maintainers
- **创建日期：** 2026-12-27
- **最后规范修订：** 2026-12-27
- **实现基线：** `76ca8af63f`
- **相关契约：** [Dreaming 探索车道](../../product/roadmaps/dreaming-exploration-lane.md)、[智能化审阅与动态展示面 v0](intelligent-review-presentation-surfaces-v0.zh-CN.md)、[RSI-Harness 采用评估 v0](../../research/agent-workflow-audits/rsi-harness-adoption-v0.zh-CN.md)、[TypeScript 控制面迁移 v0](typescript-control-plane-migration-v0.zh-CN.md)
- **语言镜像：** [English](actionable-suggestions-and-rsi-loop-v0.md)（语义镜像）

## 文档结构与维护契约

本中文文档与英文版（[English](actionable-suggestions-and-rsi-loop-v0.md)）互为语义镜像；凡修改规范章节，双语版本须在同一 PR 中同步更新。

- 第 1–9 节为持久设计与验收契约。
- 第 10 节为规范交付切片计划。
- 第 11 节列出待定决策；建议默认值不代表自动批准。
- 当前交付成熟度为 `Proposal`：在实现切片完成独立验证与维护者评审前，不改变任何运行时行为、数据结构或默认开关。

---

## 1. 决策摘要

1. **Goal 旁路候选队列，不新增 Goal 生命周期阶段。** 由 LoopX Core 持有按 Goal 隔离、类型化持久化的 `SuggestionProposal` 候选队列及配套降噪反例表（`dismissed` 模式），不向 Goal 主状态机硬塞强制阶段。
2. **多源统一接入，并将内生对话轨迹挖掘纳入同一契约。** 外部信号（社区反馈、指标波动、验收缺口、开源机制拆解、权威资料登记）与内生自改进（RSI）信号（本地离线只读挖掘重复人工模式与卡点/报错高频项）统一编译为同一种结构化提案。
3. **强制携带根因与可见草稿。** 每条浮现给用户的建议都不得只是链接或表象复述，必须包含核实后的根因诊断、有界可见草稿（UI 类提供改前/改后或组件视觉预览稿；工程类提供改动落点草案与验证计划）以及明确的推翻条件。
4. **严格权限切面与一键采纳闭环。** 后台探索域严格只读、只产提案。仅当 Owner 显式触发 `adopt` 时才转移执行权，原子创建一条标准 LoopX Canonical Todo 并回读确认；`defer` 暂缓保留；`dismiss` 写入降噪反例表，避免后续周期反复推送同类噪声。
5. **视觉优先呈现与 7 日 Reflect 可证伪反验。** Workbench AUI 每周期最多呈现 3–5 条高信噪比提案，采用视觉优先卡片（约 60% 面积给结构化图示草稿 + 1 行根因 + 一键开始；细节收入单层抽屉），并以合入后 7–14 天真实轨迹指标反验成效，不以主观总结替代实测。

## 2. 问题与动机

长周期运行的 Goal 会持续产生两类高价值演进机会：

- **内生卡点与重复人工模式：** 用户在真实日常使用中反复发起同一类补偿性对话（追问当前运行进程是否已更新到最新主干、在评审与开发对话间人工搬运 PR 状态与评论、反复截图纠正窄屏拥挤或系统自生弹窗）。这类高频发言并不代表用户偏好，而是产品缺口或未根治故障逼出来的补偿劳动。
- **外部信号与开源借鉴：** 社区讨论、指标退化、验收缺口及优秀开源项目机制经常蕴含高杠杆改进点，但如果只把原始链接堆成只读清单，用户仍需手工完成源码对照、根因排查与方案起草。

当前这些信息要么散落在历史聊天中流失，要么停留在被动只读证据列表里。用户需要一条受控、直观、低摩擦的闭环：把经过核实的观察直接变成带草稿的可执行提案卡、一键启动交付，同时严格禁止后台探索静默改代码或制造信息轰炸。

### 核心不变量

1. **只读探索绝不越权执行。** 信号采集、轨迹挖掘、根因探查与草稿生成严禁修改已跟踪代码、推送提交、合入 PR 或绕过 Owner `adopt` 私自建执行任务。
2. **单一标准执行路径。** 采纳提案必然经由现有控制面写入 Canonical Todo，不另建平行任务执行器或第二套状态机。
3. **私有轨迹不出本机。** 原始对话日志与本地绝对路径严格保留在机器私有存储内；仅脱敏后的聚合统计与公开安全提案摘要可进入共享视图或公共仓库。
4. **有界注意力预算。** 每个 Goal 每周期最多浮现 3–5 条活跃提案；无达标提案时界面保持安静。
5. **忽略即真实降噪。** 被忽略的提案会将其归一化指纹写入降噪反例表；后续扫描遇到匹配指纹必须跳过，除非新周期出现显著升级的复发严重度。
6. **减法优先分流。** 提案落点严格遵循「修代码根因 > 做成产品能力/预设 > 补自动检查 > 写进文档/规则」，禁止把所有问题堆厚进 Prompt。

## 3. 范围与非目标

### 范围内

- 在 `loopx/control_plane/` 下建立 TypeScript 优先的 `SuggestionProposal`、`SuggestionDraft` 与 `SuggestionSuppression` 规范契约。
- 幂等的 `adopt`、`defer`、`dismiss` 状态转移、Canonical Todo 关联与回读回执。
- 面向外部信号与本地内生轨迹卡点挖掘的只读数据源适配接口。
- Workbench 桌面端与 390px 窄屏的视觉优先 AUI 展示契约。
- 采纳交付后 7 日 Reflect 量化反验口径与推翻阈值。

### 非目标

- 不向 Goal 生命周期状态机新增强制 `suggestion` 阶段。
- 不在未经 Owner 显式 `adopt` 的情况下自动改代码、提 PR 或合入变更。
- 不把原始私有聊天记录转化为公开测试夹具、公共遥测或跨用户记忆。
- 不替代现有的 `VerifyTree`、`GoalAcceptance` 或 `steward_monitor_presets` 归属模块。

## 4. 现行系统契约

基于实现基线 `76ca8af63f` 核查：

- **LoopX Core（`loopx/control_plane/`）：** 已持有标准 Goal、Todo（`user` / `agent` / `continuous_monitor`）、授权门禁及 [Dreaming 探索车道](../../product/roadmaps/dreaming-exploration-lane.md) 设计路线图；尚无持久化 `SuggestionProposal` 实体、降噪反例存储及 `adopt` / `dismiss` 转移。 现有 [Dreaming 决策流程](../../../loopx/dreaming.py) 已能查找已登记提案，批准时调用 `add_goal_todo` 并记录 `promoted_todo_id`。
- **Workbench Daemon（`apps/workbench/packages/daemon/src/product-loops.ts`）：** 仅在旧 `ProductLoop` 记录下维护单条瞬态 `cycle.suggestion`（`title`、`hypothesis`、`expectedImpact`、`findings`、`sources`）与 `ingestSignal()`，未绑定至规范 Core Goal。
- **Workbench Web AUI（`apps/workbench/packages/web/`）：** 仅具备带来源分类与证据等级标签的只读证据展示壳，缺少内嵌 UI/工程草稿、根因链路与一键转 Todo 能力。

## 5. 提案架构

### 归属与唯一权威

- **队列适配层** 由 `loopx/control_plane/work_items/suggestions.ts` 校验、去重、过滤已屏蔽项，每个 Goal 最多五张活跃卡。决策状态由下述 Core 唯一决策入口投影。
- **存储边界：** 提案队列与降噪表通过现有状态提供者（File / SQLite / PostgreSQL）随 Goal 控制面一同持久化，禁止在 Workbench 侧另建独立真相库。
- **禁止平行权威：** Workbench Daemon 与 Web AUI 仅作为类型化投影与动作转发层；在 Core 回读确认返回真实 `adopted_todo_id` 之前，前端严禁提前宣称启动成功。

### 状态模型与结构定义

```ts
export type SuggestionSourceKind =
  | "trajectory_friction"   // 内生 RSI：重复人工模式与卡点/报错高频项
  | "community"             // 社区与沟通渠道反馈
  | "metric"                // 指标或时延/错误退化
  | "oss_teardown"          // 开源项目机制拆解
  | "doc_registry"          // 已登记权威资料变更
  | "acceptance";           // 验收或校验缺口

export type SuggestionTargetLayer =
  | "root_cause_fix"
  | "product_capability"
  | "automated_check"
  | "lesson_or_rule";

export type SuggestionStatus = "open" | "deferred" | "adopted" | "dismissed";

export interface SuggestionDraft {
  kind: "visual_preview" | "artifact_draft" | "workflow_change" | "hybrid";
  /** 有界公开安全视觉产物（结构化安全 SVG / 改前改后对比规范或经核验预览素材） */
  visual_preview?: {
    format: "inline_svg_safe" | "before_after_spec";
    title: string;
    payload: string;
  };
  /** 受影响的产物（代码文件、文档模板、排期日程、协作规则等）、执行步骤与独立验证口径 */
  affected_artifacts: string[];
  verification_plan: string;
  falsification_criterion: string;
}

export interface SuggestionProposal {
  proposal_id: string;
  goal_id: string;
  fingerprint: string;            // 稳定去重与降噪指纹
  source_kind: SuggestionSourceKind;
  evidence_level: "verified" | "observed" | "community" | "teardown";
  frequency_count?: number;       // 窗口内实测出现次数（分母在证据摘要中显式给出）
  title: string;
  problem_summary: string;
  root_cause: string;             // 必填具体根因诊断，不得复述表象
  proposed_solution: string;
  target_layer: SuggestionTargetLayer;
  draft: SuggestionDraft;
  status: SuggestionStatus;
  adopted_todo_id?: string | null;
  created_at: string;
  updated_at: string;
}
```

### 命令与状态转移生命周期

```text
[后台只读探索域 · Dreaming 车道]
  外部信号（community / metric / oss_teardown / doc_registry / acceptance）
  + 内生 RSI 源（本地脱敏对话轨迹 Pattern 与卡点挖掘）
        │
        ▼  1. 对照源码与日志定位真根因   2. 生成视觉预览稿 / 工程草案
        ▼  3. 经降噪反例表过滤并收束至 Top 3-5
[Core SuggestionProposal 候选队列（status: open）]
        │
        ▼  投影至 Workbench AUI 视觉建议卡
  Owner 原地三选一拍板：
    ├─ adopt(proposal_id, idempotency_key)
    │    -> 事务写入：status="adopted" + 创建 Canonical Todo（携带根因与草稿）
    │    -> 回读返回 { proposal_id, adopted_todo_id } -> 进入正常隔离 worktree 交付
    ├─ defer(proposal_id)
    │    -> status="deferred"（暂缓安静，待显式重开或下周期复核）
    └─ dismiss(proposal_id, reason?)
         -> status="dismissed" + 写入降噪反例表(fingerprint) -> 后续扫描跳过同类噪声
```

- **幂等性：** 使用相同 `idempotency_key` 重复调用 `adopt`（或对已 `adopted` 提案重复点击）必须返回原有 `adopted_todo_id`，绝不创建重复 Todo。
- **同一提案共用决策。** 开放采纳前，卡片和 `dreaming decide` 必须接入同一个 Core 状态转移入口，沿用相同权限检查。adopt/defer/dismiss 分别映射到 approve/defer/reject。跨入口和重试复用已登记的 `(goal_id, proposal_id)`，请求键和降噪指纹不作为提案身份。迁入历史决策，将 `promoted_todo_id` 投影为 `adopted_todo_id`。映射不明确时禁止写入。
- **并发与恢复。** 核对预期版本后原子提交一种结果。批准时按提案唯一键写入一条 Todo 和回执，拒绝时同步写入屏蔽记录，暂缓时不创建 Todo。只有暂缓项重开后才能再次决策。拒绝旧版本的冲突操作。超时后显示未确认，仅允许查询或按原版本重放原请求，取回提交回执后才能显示成功。无法提供这些保证的存储后端禁用写入。每种后端都要测试双入口同时批准、采纳与忽略竞争以及提交后回读超时。

### 数据源适配契约

只读挖掘器实现统一窄接口，输出带 `source_kind`、`observed_window`、`sample_denominator` 与 `redacted_evidence` 的候选观察：

- **本地 RSI 挖掘器。** 只读适配器位于 Core 外，默认关闭，显式启用后手动触发。读取会话、回合元数据或仓库证据前，使用[限定范围的检索契约](worker-session-retrieval-v0.md)或等效授权投影。定位和读取前绑定调用者、Goal、工作单元及来源白名单。绑定缺失或跨 Goal 时拒绝访问。分类前排除私有推理，禁止回退到原始日志。区分卡点与真实决策，仅输出脱敏观察。
- 拒读测试须确认分类器收到零内容。通过隔离测试并对照预先声明的预算实测成本后，定时运行仍须单独批准。
- **外部可选源：** 消费社区提炼摘要、指标探针或开源拆解，不把 Core 耦合到特定聊天厂商或爬虫。

## 6. 备选方案与取舍

| 设计问题 | 选定方案 | 放弃的备选方案及理由 |
| --- | --- | --- |
| 与 Goal 生命周期的关系 | Goal 旁路 `SuggestionProposal` 队列，投影到现有 `建议` 视图 | 向 Goal 主状态机硬加 `suggestion` 阶段会拖慢简单任务，并与现有 Todo 生命周期重复。 |
| 卡片信息密度 | 视觉优先卡（约 60% 面积给结构化图示草稿 + 1 行根因 + 一键开始；长文收进单层抽屉） | 三段文字卡片在桌面和 390px 手机都易形成文字墙，掩盖改前/改后直观差异。 |
| 轨迹隐私边界 | 本地离线挖掘 + 写入前严格脱敏 | 把原始聊天记录上传共享存储违反公私隔离红线，存在凭据与私人上下文泄露风险。 |

## 7. 安全、隐私与兼容性

- **权限隔离：** 后台探索严格只读；任何提案均不授予合入、发布、外发消息或重启线上服务的权限。
- **脱敏门禁：** 持久化 `trajectory_friction` 提案前必须剥离本地绝对路径、凭据、邮箱及原始私有逐字对话，仅保留带分母的聚合统计与公开安全问题描述。
- **默认关闭等价性：** 未启用任何建议源或当前活跃提案数为 `0` 时，现有 Goal 概览、Todo 与执行流保持零变化且界面安静。
- **未知枚举失败关闭：** Daemon 与 Web 校验器对未知 `source_kind`、`target_layer`、`draft.kind` 及未清洗标记严格拒绝，AUI 严禁执行任意裸 HTML/JS。

## 8. Workbench AUI 视觉优先展示契约

严格对齐 [design.md](../../development/design.md#earn-the-users-attention) 与 390px 手机优先原则：

- **默认卡片结构：** 视觉草稿画布（改前/改后对比图、占比与闭环图、或趋势反验曲线，自动跟随亮/暗语义令牌切换）+ 类型/频次徽标 + 标题 + 单行 `根因` + 主操作 `一键开始`（`adopt`）、次操作 `完整草稿`（单层抽屉）与弱化 `忽略`。
- **按需展开细则：** 点击草稿图或 `完整草稿` 打开单层抽屉，展示完整卡点/根因/解法、受影响路径、验证计划、推翻条件及改前/改后交互切换。
- **双端响应：** 桌面端支持三列视觉图卡画廊（或聚焦展开流）；390px 窄屏收束为单列大图卡，零横向溢出且单手可达。

### 跨领域示例（非编程与研发同等适用）

LoopX 是领域中立的长程控制面，不仅服务编程任务；同一套 `SuggestionProposal` 数据结构与视觉优先卡片契约天然覆盖非研发与研发场景：

| 领域场景 | 发现的卡点 / 信号 | 定位的根因 | 可见草稿（`SuggestionDraft`） | 7 日 Reflect 反验口径 |
| --- | --- | --- | --- | --- |
| **运营 / 活动统筹** | 截稿当天人工 9 次碎片追问「版权/排版好了没」 | 跨方物料依赖未绑定截稿时间窗，状态稍有变化就反复打扰 | 时间轴前后对比图（9 次碎片催问 vs 截稿前 4h 附齐校样的单次拍板卡） | 截稿日手工催进度次数降至 `<= 1` 次 |
| **研究与内容写作** | 行业周报平均被打回返工 3.2 轮要求补一手出处与对比图 | 写作模板未强制约定图表与原话出处锚点 | 改前纯文字墙 vs 改后内嵌对比柱状图 + 出处锚点的图文版式草稿 | 平均返工轮次从 `3.2` 降至 `<= 1` 轮 |
| **个人效率 / 会议跟进** | 每周三次手工翻聊天记待办，且临时才发现日程撞期 | 聊天承诺与日历忙闲割裂，缺少周期汇总扫描 | 周日程冲突扫描草图 + 自动区分「我要做 / 盯别人」的周日待办清单草稿 | 手工整理耗时降 `>= 50%`，漏看撞期归 `0` |
| **软件研发协作** | 反复追问当前运行版本或跨对话人工传话 PR 评论 | 缺少启动冻结版本视图，且现有 PR 巡检预设仅覆盖 24h 停滞 | 诊断页改前/改后对比图 + 1h 错峰盲审与自治修复闭环图 | 补偿性状态/版本追问占比相对基线持续下降 |

## 9. 评测、Reflect 反验与推翻条件

每轮建议交付均视为可证伪假设，在合入后的 7–14 天内用真实轨迹回看验证：

| 指标 | 定义口径 | 目标方向 |
| --- | --- | --- |
| **补偿性对话占比** | `(手工查状态 + 查运行版本 + 报错/UI 纠偏回合数) / 人工总回合数` | 相对 Goal 基线持续下降 |
| **已修卡点 7 日复发次数** | 已采纳并合入修复的同类卡点在 7 日内再次出现的次数 | 趋近 `0` |
| **提案采纳率** | 浮现 Top 3–5 提案中 `adopted / (adopted + dismissed)` 的比例 | 持续 `>= 30%` 且无打扰膨胀 |
| **决策覆盖率** | `decided / eligible` | 与采纳率同时展示 |
| **减法解决占比** | 通过根因修复/产品化/自动测试解决的采纳项占比（相对仅改 Prompt） | 绝大多数落于代码/产品/测试 |

按 Goal、来源和周分组，周末按已展示的提案去重计数。分母 eligible 包括待处理和暂缓项，decided 仅计已确认的采纳与忽略。采纳一项、暂缓四项，采纳率为 100%，决策覆盖率为 20%。同时公布计数。分母为零时记为 N/A，不得据此达标或累计连续阈值周数。分别记录观察、Owner 决策和独立验证结果，Reflect 不能替代 SessionBench 独立验收。

**推翻 / 停机条件：** 若连续 2 周产出提案采纳率低于 `30%`、补偿性对话占比无明显下降，或产出反复退化为表象复述而非源码根因，立即停止该数据源的自动浮现并收紧过滤与归因口径，绝不靠堆规则继续空转。

## 10. 规范交付切片计划

1. **切片 1 — Core TS 提案契约（`loopx/control_plane/`）：** 新增 `SuggestionProposal` 与 `SuggestionSuppression` 类型契约、状态提供者持久化、幂等 `adopt`（写入 Canonical Todo）/ `defer` / `dismiss` 命令及单测。
2. **切片 2 — Workbench 视觉优先 AUI 建议页（`apps/workbench/`）：** 升级建议视图投影，渲染视觉优先草稿卡、单层完整草稿抽屉及回读失败关闭逻辑，覆盖 390px 与 1440px 亮/暗双主题验收。
3. **切片 3。** 按第 5 节验收手动适配器，报告 7 日 Reflect 前后对照。
4. **切片 4 — 可选外部源适配：** 将开源拆解与社区提炼摘要接入同一 Core 提案契约。

## 11. 待定决策

1. **默认 Workbench 布局：** 在「视觉图卡画廊（桌面三列，推荐一眼挑图）」与「大图焦点流（首条展开，其余折叠单行）」间拍板默认值。
2. **屏蔽冷却期。** 待定升级后是否允许新一轮审查。建议比较连续两个口径一致的 7 日窗口，同指纹重复报告数除以人工回合数所得比率须从正基线翻倍。仅次数增加或缺少曝光量均不解封。保留原拒绝记录。

## 附录 A：执行台账

当前尚无带日期的执行记录（`交付成熟度：Proposal`）。后续里程碑记录将统一归档至 `docs/architecture/rfcs/ledger/actionable-suggestions-and-rsi-loop-v0/`。
