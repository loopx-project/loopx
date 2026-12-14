# RFC：Open Stitch Loop × A2UI Goal 展示面 v0

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** 提案
- **维护者：** Workbench 展示与 daemon 维护者。Goal、Todo、验收与 Reward Memory 的权限仍归 LoopX Core 的各自 owner。
- **创建 / 规范修订：** 2026-12-10
- **实现基线：** `be7c918568`
- **语言镜像：** 本文与 [English](open-stitch-loop-a2ui-goal-surfaces-v0.md) 互为语义镜像，差异属于缺陷。
- **相关契约：** [Goal 工作区页面](goal-workspace-surface-v0.zh-CN.md)、[智能化审阅与动态展示面](intelligent-review-presentation-surfaces-v0.zh-CN.md)、[控制面 TypeScript 渐进迁移](typescript-control-plane-migration-v0.zh-CN.md)、[整体路线总纲](loopx-overall-roadmap-v0.zh-CN.md)、[设计系统](../../development/design.md)、[前端交付](../../development/frontend-delivery.md)、[公私边界](../../public-private-boundary.md)

第 1–10 节是设计与验收合同，其中第 4 节记录在实现基线上核对的事实；第 11 节是交付计划，
第 12 节列出未决事项。附录为非规范性材料。接受本 RFC 确立的是设计基础，
不批准修改默认行为、自动合并或发布、任何付费执行，也不批准改动任何 LoopX Core capability。

## 1. 决策摘要

1. **一个 Goal 页面，布局随工作而变。** Workbench（`apps/workbench`）中的 Goal 可以渲染
   **A2UI Goal 展示面**：一份声明式 JSON 布局，profile 版本为 `a2ui/0.9`，目录为
   `loopx-workbench-v0`，绘制在既有的 `GoalDetails` 面板内。不另设 Loops 页面。
   该模式按 Goal、按设备选择启用，默认关闭。
2. **布局与数据是两份文档。** Surface JSON 只说明哪个白名单组件放在哪里，以及每个字段通过
   `{ "$bind": "<JSON Pointer>" }` 读取哪个值。所有值都放在 `GoalSurfaceDataModel` 里，
   由 Workbench daemon 从 Goal 及其 Stitch Loop 投影得到。已保存的布局自身不持有任何测量值，
   因此数据变化时它仍然成立。
3. **打开页面不调用模型。** 确定性合成器根据 Goal、其阶段和 DataModel 推导展示面。
   agent 可以通过 `goal_surface_put` 替换它；覆盖在写入时校验一次，在读取时再校验一次。
4. **一个 Stitch Loop 绑定一个 Goal。** Stitch Loop 围绕一个既有 LoopX Goal 的仓库与指标运行
   `suggest → solution → build → reflect`，以 `goalId` 为键。`apps/workbench` 内的 TypeScript
   是 loop、周期、探针、证据与展示面状态的唯一 owner。LoopX Core 仍是 Goal、Todo、验收
   与 Reward Memory 权限的唯一 owner。
5. **目录失败即拒绝。** 十五个原生组件。未知的组件类型、畸形的组件图、不安全的指针，或十个
   动作允许清单之外的动作，都会在绘制任何内容之前被拒绝，页面改为显示经典 `GoalDetails`
   页签并给出原因。
6. **PR 是上限。** 自主档位为 `observe`、`propose` 或 `pr`。任何词汇表、路由、动作或工具都
   不包含合并。合并与发布仍由仓库的人工评审者决定。

**不变：** LoopX Core 中 Goal、Todo、验收、quota 与生命周期的权限；经典页签作为默认；
主动行动服务面向个人任务的既有沙盒行为；每个 Core capability 的启用规则。
**默认边界：** 每一部分都是增量且需主动开启。在 owner 挂载之前不存在任何 Stitch Loop，
在 owner 为某个 Goal 切换之前不显示任何展示面。**本文不批准：** 自动合并、发布或部署；
默认开启的展示面；第二套 Goal、Todo 或记忆权限；付费执行；容器或远程沙盒档位；团队聊天工作流。

## 2. 问题与动机

coding agent 的工作通常止于 PR 合并那一刻。决定产品是否变好的工作从那之后才开始：
漏洞只有到下一次扫描干净时才算关闭，结账流程只有再次测量转化率才算完成调优，
一次修复会在没人记得一个月前同样的改动失败过时被重做一遍。

这样一位 Goal 的 owner 有四个问题：我们观察到了什么、该选哪个方向、这次改动合并是否安全、
改动之后是否守住了。Goal 页面的形态回答不了其中任何一个。`GoalDetails` 给结账转化率 Goal
和安全加固 Goal 显示同样的页签，不管工作处在哪个阶段。测量数据留在外部工具里，
于是提出修复的 agent 引用不了它们，评审合并的 agent 也看不到上一次修复是否奏效。

一个具体例子。一个 Goal 要求把仓库中的高危发现清零。定时扫描发现一处。今天这条发现以一段
文字出现在某个对话里。两种修复方案的比较、沙盒 diff、测试报告、受影响页面的截图，
以及之后的复测，产生于互不相通的地方，从未出现在同一张页面上。六周后出现类似发现时，
之前的尝试只能靠人工重新拼起来。

现有 owner 都无法在局部解决。 [Goal 工作区页面](goal-workspace-surface-v0.zh-CN.md)
拥有单个 Goal 页面的组合方式及其摘要数字，止于已投影的事实。智能展示拥有条目披露与审阅面。
主动行动服务把个人任务变成沙盒分支，止于本地合并。LoopX Core 的 Reward Memory 能保存经验，
但它是实验性的、默认关闭，而且没有产出合并后结果的来源。它们都不拥有围绕 Goal 的测量闭环，
也不拥有随阶段变化的页面。

### 参考对照

Google Labs 的 [Stitch Loop](https://blog.google/innovation-and-ai/models-and-research/google-labs/stitch-loop/)
展示了这个闭环的形态。[A2UI](https://a2ui.org/) 贡献了声明式布局。LoopX 取其思路，守自己的边界：

| 参考对象 | 借鉴 | 不照搬 |
| --- | --- | --- |
| 托管的产品优化闭环 Stitch Loop | 每个 loop 四步：Suggestions、Solutions、Build、Reflect；内置的安全、延迟与无障碍 loop；外部 coding agent 可经 CLI 或 MCP 读取的产品上下文；必须由人批准的 PR | 云托管与单一厂商模型；托管 SaaS 集成目录；云沙盒作为唯一构建场所 |
| Agent-to-User Interface 协议 A2UI | 白名单组件目录；以 id 引用组合的平铺组件列表；按 JSON Pointer 绑定到独立数据模型的字段 | 流式消息协议、双向绑定与客户端函数。LoopX 为每个 Goal 和阶段保存一份完整文档，并派发固定的动作允许清单 |
| 按事件修复的 agent | 一条发现通向可编辑的方案，以及带复现与验证的 PR | 以单个事件为工作单位。LoopX 跨轮次保留基线 |

### 不变量

- **I1 人工合并门禁。** 自主运行的最高产出是一个打开的 PR。任何路径都不合并。
- **I2 布局不承载事实。** 展示面只持有拓扑与绑定。值来自 DataModel，解析不到内容的绑定
  显示为不可用状态。
- **I3 未知不是零。** 缺失、失败或过期的测量如实显示。
- **I4 数据不是指令。** 遥测、证据文本、issue 文本和 agent 编写的展示面都是数据。
  它们被校验、限界和展示，从不被执行或服从。
- **I5 失败即拒绝。** 目录无法证明的东西连同原因一起拒绝，经典页面保留。
- **I6 打开没有副作用。** 打开、刷新、切换阶段或打开 Inspector 都不启动探针、构建、模型调用
  或 Core 写入。
- **I7 每个事实只有一个权限方。** Core 拥有 Goal、Todo 与 Reward Memory；Workbench 拥有
  loop、证据与展示面状态；没有任何数据归两个 owner 共有。
- **I8 无人值守的工作有界。** 节奏、运行预算与连败熔断约束每个 loop，被熔断的 loop 由人恢复。
- **I9 默认关闭时行为不变。** 模式关闭且未挂载 loop 时，Workbench 的行为与此前一致。
- **I10 对外公开安全。** 在失败即拒绝的扫描通过之前，任何内容都不发往公开仓库。
- **I11 建议有据。** 每条建议都引用带来源、观测时间与新鲜度状态的证据；每个方案都写明取舍、
  风险与范围。
- **I12 本地标记留在本地。** 勾选清单只记录 owner 的标记，不写入验收、Todo 状态或合并决定。

## 3. 范围与非目标

### 范围内

- A2UI 展示面 profile：信封、十五组件目录、校验器、指针解析器、阶段合成器与覆盖存储。
- `GoalSurfaceDataModel` 及其从 Goal 状态与 Stitch Loop 状态得到的投影。
- `GoalDetails` 中默认关闭的展示面模式、渲染器、阶段条、Inspector 与页面本地兜底。
- Stitch Loop 引擎：模板、自主档位、周期状态机、本地探针、沙盒构建、PR 交付、按需复盘、
  预算与熔断。
- `/api/loopx/goal-surfaces` 与 `/api/loopx/stitch-loops` 下的 HTTP 路由。
- 七个工具的 Open Loop 面及其写入门禁。
- 以上内容的测试、演示 fixture 与首屏证据。

### 非目标

- 自动合并、发布或部署。
- 替代监控或 APM 平台。loop 只保留有界快照与证据引用。
- 由模型生成的任意 HTML、脚本或 iframe。
- 平行的 Loops 页面或第二套导航树。
- LoopX Core 中新增 Goal、Todo 或验收字段。
- 改动 Loop starters 与 loop discovery，它们保有各自对“Loop”的含义。
- 团队聊天工作流、遥测 connector 集群与更强的沙盒隔离。第 11 节把它们连同各自的门槛
  放在后续切片。

## 4. 当前系统合同

`be7c918568` 上核对的事实，路径未另行说明时均位于 `apps/workbench/packages` 下：

| 领域 | 当前 owner / 入口 | 已核对行为 | 对本文的缺口 |
| --- | --- | --- | --- |
| Goal 页面外壳 | `web/src/components/GoalsPage.tsx`、`GoalDetailPanel.tsx`、`GoalDetails.tsx` | `GoalDetails` 把 `DIRECT_PRIMARY_TABS` 渲染为 `overview`、`tasks` 与 `files`，对话、controller profile、验收、研究、报告与治理放在 More 菜单中 | 所有 Goal、所有阶段共用一种固定布局 |
| Goal 状态读取 | `web/src/loopx/goal-detail.ts` | 从 `/api/loopx/status.json?goal_id=...` 读取 `LoopxGoalDetail`：标题、状态、等待对象、推荐动作、两份 todo 列表、监控 | 没有指标、证据或 PR 投影 |
| 自上次查看 | `web/src/loopx/since-you-looked.ts` | 按状态来源与 Goal 保存的浏览器本地标记，遵循 [Goal 工作区页面](goal-workspace-surface-v0.zh-CN.md)第 5.7 节 | 复用，不替换 |
| daemon 路由 | `daemon/src/http.ts` | 部分 `/api/loopx/*` 路由由 daemon 在 `proxyToCore` 之前应答；其余被代理或交给 `LoopxService` | 没有展示面或 loop 路由 |
| 主动沙盒 | `daemon/src/proactive.ts`、`proactive-advance.ts`、`proactive-sandbox.ts` | 每个事项一条 worktree 分支，改动的文件统计、测试，并以 `--no-ff` 合并回仓库；由个人任务按计划触发，带安静时段与容量上限 | 本地合并即交付终点；没有 PR，之后也没有测量 |
| agent 运行时 | `daemon/src/threads.ts`、`adapters/`、`scheduler.ts`、`relay.ts`、`hosts.ts` | 经 adapter 运行并观测 quota 的 agent Turn；计划任务；向 hub 主动连接的远程主机 | 没有针对构建阶段的路由 |
| 预览与截图 | `daemon/src/preview.ts`、`videos.ts`、`browser-computer.ts` | 隔离的预览 origin；录屏；存在浏览器时的无头浏览器截图 | 前后对比证据没有附到审阅面上 |
| MCP | `daemon/src/mcp.ts` | 读写各个 agent 自己的 MCP server 配置与一份注册表 | 不对外暴露任何 Workbench 工具 |
| 存储 | `daemon/src/store.ts` | daemon 数据目录中基于 `node:sqlite` 的 `Store` | 没有 loop 或展示面记录 |
| Goal 权限 | `loopx/control_plane/goals/operator_actions.ts`、Todo 投影 | 带确认与状态指纹的类型化生命周期动作；`continuous_monitor` Todo | 无。按原样读取 |
| Reward Memory | `loopx/capabilities/reward_memory` | provider 中立、实验性、默认关闭；在单个 Goal 内为具名 Agent 启用；语料注册表、候选评审、召回与带回执的结果写入 | 没有合并后结果经验的产出方 |
| 公开安全出口 | `loopx/capabilities/public_safe_outbound`、`apps/workbench/scripts/check-publish.mjs` | 针对凭据、私有绝对路径与部署注入的内部标记的失败即拒绝扫描 | 未应用于沙盒 PR 发布 |
| 仓库健康度 | `packages/loopx-repo-health` | 来自 GitHub REST API 的公开安全仓库指标快照 | 不是 loop 的指标来源 |
| 设计系统 | [设计系统](../../development/design.md)、`web/src/styles.css`、`web/src/components/icons.tsx`、`web/src/i18n/locales/` | 纸面 token 浅色 `--bg: #f8f6f1`、深色 `#1b1a18`，由 `data-theme` 与 `data-palette` 选择；描边 SVG 图标；`zh` 为源语言，`en` 与 `ja` 同时补齐 | 没有声明式组件 |
| “Loop”的含义 | `web/src/components/LoopStarters.tsx`、`daemon/src/loop-discovery.ts` | 起步模板与来自日历、对话、git 活动的发现，一键创建 Goal | “Stitch Loop”必须与它保持区分 |
| 单一宿主 | [整体路线总纲](loopx-overall-roadmap-v0.zh-CN.md)，架构收敛 P0-1 | `apps/workbench` 的 TypeScript daemon 是 Core 写权限之下唯一的本地交互与控制面宿主 | 无。落位遵循该决定 |

## 5. 架构方案

### 5.1 归属与落位

本 RFC 新增的全部内容都位于 `apps/workbench`：`packages/web` 中的 React 页面与
`packages/daemon` 中的常驻 TypeScript daemon。单一宿主的决定使该 daemon 成为 Core 写权限之下的
本地交互与控制面宿主，因此绑定 Goal 的 loop 及其展示面就归属此处。v0 不新增 LoopX capability、
extension 或 provider。Core capability 只通过它们已发布的接口来读取或调用。

| 关注点 | 唯一 owner | 位置 | 禁止的替代 |
| --- | --- | --- | --- |
| Goal、Todo、验收、生命周期 | LoopX Core | `loopx/control_plane/goals`、Todo 投影 | Workbench 写 Goal 或 Todo 状态；把勾选清单当作验收 |
| Reward Memory | LoopX Core `loopx/capabilities/reward_memory` | 语料注册表、候选评审与写入接口 | 直接写 provider；把一份 Workbench 列表当作 Reward Memory |
| Stitch Loop 状态：loop、周期、指标快照、证据、经验 | Workbench daemon | 基于 daemon 存储的引擎模块 | 平行的 Goal 存储；Python 决策 owner |
| 展示面契约：词汇表、校验器、指针解析器、合成器、覆盖存储 | Workbench TypeScript；daemon 校验器具有权威 | daemon 中的展示面模块；页面镜像该契约 | 只在浏览器里校验；渲染时调用模型 |
| 展示面渲染 | Workbench 页面 | `GoalDetails` 内的 `GoalSurfaceRenderer` | 原始 HTML、脚本、iframe |
| 动作 | Workbench daemon 中调用引擎方法的路由处理器 | goal-surface 与 stitch-loop 路由 | 在浏览器里计算状态迁移；允许清单之外的动作 |
| 探针与沙盒 | Workbench daemon | 探针模块；对 `ProactiveSandbox` 的扩充 | 用健康的值顶替失败的探针；把本地合并当作 loop 的交付 |

### 5.2 闭合词汇表

每个集合都是闭合的 TypeScript 联合类型。状态从不靠文字推断。

```ts
type A2UIVersion = 'a2ui/0.9';
type A2UICatalogId = 'loopx-workbench-v0';
type A2UIComponentType =
  | 'Stack' | 'Grid' | 'Section' | 'StatusBanner' | 'MetricCard' | 'TrendChart'
  | 'EvidenceList' | 'SolutionCompare' | 'VisualBeforeAfter' | 'DiffPreview'
  | 'Checklist' | 'DataTable' | 'HypothesisTree' | 'MemoryList' | 'ActionBar';
type GoalSurfaceStage = 'explore' | 'decide' | 'review' | 'watch';
type AllowedSurfaceActionId =
  | 'advance_stage' | 'run_probe' | 'select_solution' | 'dismiss_cycle' | 'start_build'
  | 'toggle_checklist' | 'refresh_reflect' | 'pause_loop' | 'resume_loop' | 'reset_surface';
type TelemetryFreshness = 'fresh' | 'stale' | 'unavailable';
type MetricDirection = 'higher_is_better' | 'lower_is_better';
type ReflectionVerdictKind = 'improved' | 'neutral' | 'regressed' | 'inconclusive';

type LoopTemplate = 'security' | 'latency' | 'accessibility' | 'repo_health' | 'custom';
type LoopAutonomyMode = 'observe' | 'propose' | 'pr';
type LoopHealthState = 'optimizing' | 'watching' | 'degraded' | 'paused' | 'unknown';
type CycleStage =
  | 'observing' | 'suggested' | 'solving' | 'awaiting_direction' | 'building'
  | 'pr_open' | 'reflecting' | 'settled' | 'dismissed' | 'failed';
```

每个集合都是新的 Workbench 本地契约，并按
[词汇表告知](../../../CONTRIBUTING.md#check-new-semantic-vocabulary-while-developing)
如此声明。没有扩展任何 Core 词汇表。`passed`、`failed` 与 `untested` 作为测试状态沿用既有拼写。

**与 A2UI 的关系。** A2UI 是一个开放的生成式 UI 协议。本 RFC 取用其中三个想法：白名单组件
目录、以 id 引用组合的平铺组件列表，以及按 JSON Pointer 绑定到独立数据模型的字段。
Workbench 展示面是这些想法的“存储文档”profile：每个 Goal、每个阶段一份 JSON 文档，
使用原生目录、只用绝对指针，并把固定的动作允许清单派发给 Workbench daemon。
字面量 `a2ui/0.9` 命名的是这个 profile 的信封，并不声称与 A2UI 流式渲染器线上兼容。

**名称。** **Stitch Loop** 是绑定到一个 Goal 的测量闭环。它区别于一键创建 Goal 的 Loop starters
与 loop discovery，也区别于一次 LoopX Turn。

**阶段映射。** 展示面阶段是当前周期的全函数。周期与页面之间不存在任何存储的中间量。

| 当前周期的 `CycleStage` | `GoalSurfaceStage` |
| --- | --- |
| `observing`、`suggested` | `explore` |
| `solving`、`awaiting_direction` | `decide` |
| `building`、`pr_open`、`failed` | `review` |
| `reflecting`、`settled`、`dismissed` | `watch` |
| 没有当前周期 | loop 状态为 `watching` 时取 `watch`，否则取 `explore` |

请求可以用 `?stage=` 指定一个阶段来预览。预览不持久化，在下一次打开或引擎事件时结束。
未挂载 loop 时阶段为 `explore`。

### 5.3 Surface JSON 与 DataModel

```ts
interface A2UISurfaceSpec {
  version: A2UIVersion;         // required
  catalogId?: A2UICatalogId;    // must equal loopx-workbench-v0 when present
  surfaceId?: string;           // informational name
  rootId: string;               // id of the root component
  components: A2UIComponent[];  // flat list, composed by id references
}
type A2UIComponent = {
  id: string;
  type: A2UIComponentType;
  children?: string[];
} & Record<string, unknown>;    // any other field: a literal or one binding
```

- 字段的值是一个字面量，或一个绑定 `{ "$bind": "<pointer>" }`。解析只有一层：
  绑定替换整个值。
- 指针是指向 DataModel 的绝对 JSON Pointer，即 RFC 6901。查找只读取自有属性。
  数组下标必须是不越界的非负整数。
- 任一段命名为 `__proto__`、`constructor` 或 `prototype` 的指针，在校验时被拒绝，
  在运行时解析不到任何内容。
- 解析不到内容的绑定得到 `undefined`。组件显示其不可用或空状态，
  不顶替任何默认数字，也不顶替健康状态。
- 组件未定义的字段被忽略。未知的组件类型被拒绝。
- 字面量用于标签、顺序、语气与展开状态。合成器绑定每一个测量值。编写的展示面也必须如此；
  是否由校验器强制执行由 D7 决定。
- 展示面不携带 HTML、脚本、函数或样式对象。URL 只能是不带凭据的 `http(s)` 地址，
  或 Workbench 同源的路径。

### 5.4 十五个原生组件的目录

| 组件 | 角色 | 读取 | 交互 |
| --- | --- | --- | --- |
| `Stack` | 布局 | `children` | 无 |
| `Grid` | 布局 | `children`、取 2 或 3 的 `columns` | 无 |
| `Section` | 渐进展示 | `title`、`open`、`children` | 折叠与展开；展开之前不请求任何内容 |
| `StatusBanner` | 状态 | 取 `neutral`、`positive`、`warn`、`danger` 或 `info` 的 `tone`，`title`、`subtitle` | 无 |
| `MetricCard` | 指标 | `/metric`、`/secondaryMetric` | 无 |
| `TrendChart` | 图表 | history 或 watchHistory、target、unit、direction、freshness | 无 |
| `EvidenceList` | 证据 | `/evidence` | 打开证据 URL |
| `SolutionCompare` | 决策 | `/solutions`、`/selectedSolutionId` | 选中即派发 `select_solution` |
| `VisualBeforeAfter` | 视觉 | `/visual` | 在前与后之间切换 |
| `DiffPreview` | 工程 | `/pr` | 打开 PR |
| `Checklist` | 验收 | `/checklist` | 勾选即派发 `toggle_checklist` |
| `DataTable` | 调研 | `/table` | 无；带 `hl` 的行被高亮 |
| `HypothesisTree` | 调研 | `/hypotheses` | 无 |
| `MemoryList` | 记忆 | `/memory` | 无 |
| `ActionBar` | 动作 | `hint`，以及带 label、`actionId` 与样式的 `actions` | 派发一个允许清单内的 `actionId` |

`actionId` 是展示面中的字面量。数据永远不能决定运行哪个动作。`TrendChart` 为缺失的采样画出
断口，绝不画成零点。

### 5.5 失败即拒绝的校验

| 拒绝的情形 | 规则 |
| --- | --- |
| 不是对象 | 文档必须是一个 JSON 对象 |
| `version` 错误或缺失 | 必须为 `a2ui/0.9` |
| `catalogId` 错误 | 出现时必须为 `loopx-workbench-v0` |
| 缺少 `rootId` 或 `components` | `rootId` 为非空字符串，`components` 为数组 |
| 组件 `id` 缺失或重复 | 每个组件有且只有一个非空 id |
| 未知 `type` | 不属于十五个之一 |
| `rootId` 指不到组件 | 根必须在列表中 |
| `children` 悬空引用 | 每个子 id 都指到一个组件 |
| `children` 成环 | 任何组件都不是自己的祖先 |
| 同一组件被放置两次，或根被当作子组件 | id 即渲染键，因此每个组件至多绘制一次 |
| 组件超过 128 个，或距根深度超过 12 | 对规模与嵌套的限界 |
| 文档任意位置出现禁止的键 | `__proto__`、`constructor`、`prototype` |
| 不安全的 `$bind` 指针 | 第 5.3 节 |
| 允许清单之外的 `actionId` | 包括 `merge_pr`、`auto_merge` 以及 merge 的任何其他写法 |

校验在三处进行。daemon 在写入时校验，即 `PUT` 与 `goal_surface_put`。daemon 在读取时再校验：
无法读取或无效的已存覆盖被跳过，信封以 `validationError` 报告 `source: "synthesized"`，
页面显示诊断。页面在绘制前再校验一次。任何拒绝都让 owner 留在经典 `GoalDetails` 页签上，
并有一条指明缺陷路径的内联诊断和一键返回。

从根不可达的组件是惰性的。它从不被绘制，但仍要经过目录、键规则与动作允许清单的检查。

### 5.6 打开路径与阶段合成器

```text
以展示面模式打开一个 Goal
        │
        ▼
GET /api/loopx/goal-surfaces/:goalId
        │
        ├─ 阶段       ◀── 由 CycleStage 映射，或请求中指定的预览阶段
        ├─ DataModel  ◀── Stitch Loop 状态
        │              ╌╌ Core Goal 状态，有界读取，尽力而为
        └─ Surface    ◀── 已存储的 agent 覆盖，读取时再校验
                       ╎   否则由阶段合成器生成
        ▼
页面校验 ──▶ 十五个原生组件
         └─▶ 被拒时回到经典 GoalDetails 并给出诊断
```

这条路径不调用模型。Core 读取失败或超时，会保留本地 loop 证据与已存覆盖，页面说明缺失了什么。

合成器是 `goalId`、阶段与 DataModel 的纯函数。相同的输入得到相同的展示面，
且每个合成出的展示面都通过第 5.5 节。

| 阶段 | 回答的问题 | 合成的区域 | 提供的动作 |
| --- | --- | --- | --- |
| `explore` | 我们观察到了什么？ | 状态、当前指标、趋势、证据、折叠的假设树 | `run_probe`、`advance_stage` |
| `decide` | 选哪个方向？ | 状态、带取舍的方案、存在时的前后对比与对比数据、折叠的证据与既往经验 | `dismiss_cycle`、`start_build` |
| `review` | 这次改动合并是否安全？ | 状态、指标、视觉核验、diff 与 PR、清单 | `refresh_reflect`、`advance_stage` |
| `watch` | 守住了吗？ | 状态、改后指标、观察期趋势、经验、折叠的归档数据 | 无 |

可选数据缺失的区域不出现。绑定的列表为空时显示明确的空状态。

**覆盖的生命周期。**

- 展示面覆盖只由 `PUT /api/loopx/goal-surfaces/:goalId` 或 `goal_surface_put` 工具写入，
  并在存储前校验。
- 它以 Goal 为键，可选地再以一个阶段为键。记录保留作者与时间。
- 读取时，针对阶段的覆盖优先于 Goal 级覆盖，Goal 级覆盖优先于合成展示面。每次读取都再校验。
- 带 `?stage=` 的 `DELETE` 删除该阶段的覆盖。不带 `?stage=` 的 `DELETE` 删除该 Goal 的全部覆盖。
- 引擎从不调用模型来生成布局。为 agent 设计的写入时机是阶段迁移，是否调用工具由 agent 决定。

### 5.7 `GoalSurfaceDataModel`

DataModel 由 daemon 构建。它是 `$bind` 寻址的唯一文档。

| 指针 | 形状 | 必需 |
| --- | --- | --- |
| `/goal` | `id`、`title`、`sinceDelta`、`stage`、`kind` | 是 |
| `/metric` | `GoalMetric` | 是 |
| `/secondaryMetric` | `GoalMetric` | 否 |
| `/evidence` | `GoalEvidence[]` | 是 |
| `/selectedSolutionId` | 字符串或 `null` | 是 |
| `/solutions` | `GoalSolution[]` | 是 |
| `/visual` | `GoalVisual` | 否 |
| `/pr` | `GoalPr` | 否 |
| `/checklist` | `GoalChecklistItem[]` | 是 |
| `/hypotheses` | `GoalHypothesis[]` | 是 |
| `/table` | `GoalTable` | 否 |
| `/memory` | `GoalMemory[]` | 是 |
| `/loop` | `GoalLoopRef` 或 `null` | 是 |

| 形状 | 字段 |
| --- | --- |
| `GoalMetric` | `label`、取数字或 `null` 的 `current`、可选的 `after`、`unit`、取数字或 `null` 的 `target`、`direction`、可选的 `delta` 与 `afterDelta`、`freshness`、`history`、可选的 `watchHistory` 与 `observedAt` |
| `GoalEvidence` | 可选的 `id`、`source`、取 `high`、`medium` 或 `low` 的 `severity`、`title`、`detail`、可选的 `observedAt` 与 `url` |
| `GoalSolution` | `id`、`title`、`summary`、取 `low`、`medium` 或 `high` 的 `risk`、`scope`、可选的 `recommended` 与 `visualPreviewPath`、`tradeoffs` |
| `GoalVisual` | 前与后各自的 `Title`、`Tag`、`Tone`、`Rows` 与 `Cta`，可选的 `beforeImageUrl` 与 `afterImageUrl` |
| `GoalPr` | 可选的 `number` 与 `url`、`branch`、`stats`、`testReport`、取 `passed`、`failed` 或 `untested` 的可选 `testStatus`，以及类型为 `hunk`、`add`、`del` 或 `ctx` 并带文本的 `lines` |
| `GoalChecklistItem` | `id`、`text`、`owner`、`done` |
| `GoalHypothesis` | `id`、取 `supported`、`testing` 或 `refuted` 的 `status`、`title`、`note` |
| `GoalTable` | `headers`，以及带可选 `hl` 的 `cells` 行 |
| `GoalMemory` | 可选的 `id`、`verdict`、`text`、可选的 `createdAt` |
| `GoalLoopRef` | `id`、`template`、`autonomyMode`、`state`、`cycleId` 或 `null`、`cycleStage` 或 `null` |

- 消费方容忍任何路径的缺失。缺失的绑定显示不可用状态。
- `/goal/sinceDelta` 是关于变化的一行有界文字。自上次查看的 owner 产出了变化时沿用它的措辞，
  否则说明最近一次观测的时间。它不含成本，也不断言任何未被观测到的变化。
- `/goal` 还可以携带 `status`、`recommendedAction` 与 `todoProgress`。它们是增量字段，
  正是页面本地兜底所绑定的内容。
- `/memory` 保存 loop 自己的复盘经验。它是供 Reward Memory 使用的证据，本身不是 Reward Memory；
  回写方式见第 5.10 节。
- **页面本地兜底。** 当 daemon 没有某个 Goal 的展示面、不可达或运行于演示模式时，
  页面从 Goal 的状态读取结果合成同一形状。它绑定实时的 `LoopxGoalDetail`，
  并把没有读数的 loop 显示为没有读数。

**不静默归零。** 新鲜度由生产方携带，由页面遵守。

| 新鲜度 | 含义 | 页面 |
| --- | --- | --- |
| `fresh` | 在探针的窗口内测得 | 值及其单位 |
| `stale` | 最近一次有效读数已超出其窗口 | 值，并标出其时长 |
| `unavailable` | 什么都没有测到：探针失败、超时、目标不可达或工具缺失 | 明确的不可用状态及原因 |

- 失败的探针得到 `value: null` 与 `freshness: "unavailable"`。它绝不得到 `0`，也绝不得到健康的结论。
- 无论声明的新鲜度是什么，页面同样把 `null`、缺失或非有限的值视为不可用。
- 测得的零是一个值，渲染为 `0`。
- 变化量只在两个测量值之间计算。

### 5.8 受控动作

`ActionBar` 派发十个动作 id 之一。daemon 逐个执行，并返回更新后的信封，
其中一行 `toast` 回读已记录的内容。

| `actionId` | 效果 | 前提 |
| --- | --- | --- |
| `advance_stage` | 返回本次查看中下一阶段的信封。它不存储任何内容，也绝不改变 `CycleStage`。`watch` 之后没有阶段，在该处请求被拒绝 | 无 |
| `run_probe` | 立即运行所挂载 loop 的探针 | 该 Goal 挂载了 loop |
| `select_solution` | 在当前周期上记录 owner 选中的方案。它绝不触发构建 | 存在当前周期；`payload.solutionId` 属于该周期 |
| `dismiss_cycle` | 关闭当前周期，并把 `payload.reason` 记录为一条经验 | 存在当前周期 |
| `start_build` | 在页面上一次确认之后，为选中的方案启动沙盒构建 | 挂载了处于 `propose` 或 `pr` 档位的 loop、已选中的方案与一个仓库 |
| `toggle_checklist` | 设置或翻转 `payload.itemId` 的本地完成标记 | 无 |
| `refresh_reflect` | 复测当前周期，并从测量值记录结论与经验。payload 只携带周期的标识 | 存在已结束构建的当前周期 |
| `pause_loop` | 暂停 loop 的节奏 | 挂载了 loop |
| `resume_loop` | 恢复节奏并清除已触发的熔断 | 挂载了 loop |
| `reset_surface` | 删除该 Goal 持久化的覆盖并返回合成展示面 | 无 |

loop 动作按 `payload.loopId` 或该 Goal 最近更新的 loop 找到 loop。未挂载 loop 时返回 409
且不改变任何内容。`merge_pr` 与 `auto_merge` 不是动作，也无法通过数据添加。

### 5.9 HTTP API

两个路由族都注册在 Workbench daemon 中，位于 Core 代理之前，因此在连接或停止 LoopX Core 时
都能应答。这两个前缀之下路由器不认识的请求以 404 失败，绝不会被转发为 Core 写入。

每个 goal-surface 路由返回同一个信封：

```json
{
  "ok": true,
  "goalId": "goal-1",
  "stage": "decide",
  "source": "agent_override",
  "surface": { "version": "a2ui/0.9", "catalogId": "loopx-workbench-v0", "surfaceId": "goal-1-decide", "rootId": "root", "components": [] },
  "dataModel": { "goal": { "id": "goal-1", "title": "Checkout conversion", "sinceDelta": "Last probe 09:12", "stage": "decide", "kind": "product" } },
  "loop": { "id": "loop-1", "template": "custom", "autonomyMode": "pr", "state": "optimizing", "cycleId": "cyc-1", "cycleStage": "solving" },
  "activeCycle": { "id": "cyc-1", "stage": "solving" },
  "updatedAt": "2026-12-10T09:12:00.000Z",
  "toast": "Solution direction recorded"
}
```

其中 `surface`、`activeCycle` 与 `dataModel` 字段为缩略形式。`source` 取 `agent_override`
或 `synthesized`。`validationError` 只在 `synthesized` 时出现，表示某个已存覆盖被跳过。
`toast` 只在动作之后出现。

| 方法与路径 | 请求体或查询参数 | 成功 |
| --- | --- | --- |
| `GET /api/loopx/goal-surfaces/:goalId` | 可选的 `?stage=` | 所解析阶段的信封 |
| `PUT /api/loopx/goal-surfaces/:goalId` | `{ surface, stage?, authoredBy? }` | `source: "agent_override"` 的信封；展示面无效时返回 400 |
| `DELETE /api/loopx/goal-surfaces/:goalId` | 可选的 `?stage=` | 合成的信封 |
| `POST /api/loopx/goal-surfaces/:goalId/action` | `{ actionId, payload? }` | 信封与一条 `toast`；`actionId` 未知或不受允许时返回 400 |
| `GET /api/loopx/stitch-loops` | 可选的 `?goalId=` | `{ ok, loops }` |
| `POST /api/loopx/stitch-loops` | loop 配置 | `{ ok, loop, activeCycle }` |
| `GET /api/loopx/stitch-loops/:loopId` | 无 | `{ ok, loop, activeCycle, history, memory }` |
| `PATCH /api/loopx/stitch-loops/:loopId` | 要更新的字段 | `{ ok, loop }` |
| `POST /api/loopx/stitch-loops/:loopId/probe` | 可选的 `skipExternalTools` | `{ ok, loop, activeCycle, snapshot }` |
| `POST /api/loopx/stitch-loops/:loopId/ingest` | 一份遥测 payload | `{ ok, loop, activeCycle, snapshot }` |
| `POST /api/loopx/stitch-loops/:loopId/cycles/:cycleId/select` | `{ solutionId, build? }` | `{ ok, loop, activeCycle }` |
| `POST /api/loopx/stitch-loops/:loopId/cycles/:cycleId/dismiss` | `{ reason }` | `{ ok, loop, activeCycle, memory }` |
| `POST /api/loopx/stitch-loops/:loopId/cycles/:cycleId/build` | 无 | `{ ok, loop, activeCycle }` |
| `POST /api/loopx/stitch-loops/:loopId/cycles/:cycleId/reflect` | 无 | `{ ok, loop, activeCycle, memory }` |

loop 配置须给出 `template`，并可携带 `goalId`、`repoPath`、`targetUrl`、`autonomyMode`、
`targetValue`、`regressionThreshold`、`cadenceMinutes`、`budget`、`name`、`testCommand`、`agent`、
`model` 与 `runInitialProbe`。带 `goalId` 创建的 loop 即挂载到该 Goal。以相同的模板与仓库再次
挂载时更新既有 loop，而不是新增一个。探针或数据写入返回它记录的 `snapshot`：
观测时间、值、新鲜度、标签与单位。

对 API 调用方而言，带 `build: true` 的 `select` 是一次选择后紧跟一次构建。
页面始终把它们当作两个分别确认的动作。

失败返回带 HTTP 状态码的 `{ ok: false, error }`：

| 状态码 | 含义 |
| --- | --- |
| 400 | 展示面无效、动作未知或不受允许、输入格式错误、方案不在该周期上 |
| 404 | 路由、loop 或周期未知 |
| 405 | 方法错误 |
| 409 | 该 Goal 未挂载 loop、没有当前周期、构建已在运行、从不允许构建的阶段或档位发起构建、越过最后一个阶段的推进 |
| 413 | 信号超过大小上限 |
| 500 | 意外失败 |
| 503 | daemon 没有 loop 服务 |

### 5.10 Stitch Loop 引擎

**loop 记录。** `ProductLoopRecord` 保存 `id`、`goalId`、`template`、`repoPath`、可选的
`targetUrl`、`autonomyMode`、`cadenceMinutes`、`paused`、`state`、`failureStreak`、
`circuitOpen`，以及带有标签、单位、方向、目标、回归阈值、当前值、改后值、新鲜度与历史的指标，
还有当前 `LoopCycle`、`cycleHistory` 与该 loop 的经验。`state` 是 loop 的健康度：
周期打开期间为 `optimizing`，目标达成时为 `watching`，回归之后为 `degraded`，
由 owner 或熔断器暂停时为 `paused`，遥测不可用期间为 `unknown`。

**自主档位。** 在任何档位下，构建都只由人工的显式动作启动。

| 档位 | 方案 | 构建 | 交付上限 |
| --- | --- | --- | --- |
| `observe` | 不请求；周期止于 `suggested` | 拒绝 | 证据与一条建议 |
| `propose` | 至少两个，带取舍、风险与范围 | 由 owner 的动作触发 | 一条通过验证的沙盒分支 |
| `pr` | 同上 | 由 owner 的动作触发 | 已推送的分支与一个打开的 PR |

**周期迁移。**

| 起点 | 事件 | 终点 | 条件 |
| --- | --- | --- | --- |
| 无、`settled`、`dismissed` 或 `failed` | 探针发现证据 | `observing` | 开启带依据的新周期 |
| `observing` | 发现被记录 | `suggested` | 证据带来源与新鲜度状态 |
| `suggested` | 方案准备完毕 | `awaiting_direction` | `propose` 或 `pr` 档位；至少两个方案 |
| `suggested` 或 `awaiting_direction` | owner 选中一个方案 | `solving` | 该方案属于此周期 |
| `suggested`、`solving`、`awaiting_direction` 或 `failed` | owner 启动构建 | `building` | 已挂载仓库且档位允许构建 |
| `building` | 验证通过 | `pr_open` | 测试通过且有改动 |
| `building` | 验证失败或没有改动 | `failed` | 不打开 PR |
| `awaiting_direction` | owner 驳回 | `dismissed` | 理由被记录为一条经验 |
| `pr_open` | owner 合并后请求复盘 | `reflecting` | 改前值已记录在周期上 |
| `reflecting` | 测得改后值且达成目标 | `settled` | 结论为 `improved`；loop 进入 `watching` |
| `reflecting` | 测得改后值且未达成目标 | `settled` | 记录经验；回归会开启一轮后续观察 |
| `reflecting` | 改后值不可用 | `reflecting` | 结论为 `inconclusive`；连败计数加一 |
| `observing` 或 `suggested` | 探针未发现问题且目标达成 | `settled` | 读数新鲜；loop 进入 `watching` |

其他任何迁移都以 409 拒绝，状态保持不变。构建持有该 loop 的锁，因此双击只启动一次构建。

**零 SaaS 本地探针。** 探针使用本地工具运行，不需要任何 SaaS 账号。缺失的工具按来源报告为
`skipped` 或 `unavailable`。

| 模板 | 指标 | 来源 | 何时为 `unavailable` |
| --- | --- | --- | --- |
| `security` | 高危发现数 | 对检出目录的静态扫描；已安装时的依赖审计工具 | 路径缺失，或扫描失败、超时 |
| `repo_health` | 仓库卫生发现数 | 本地 git 读取；已安装且获授权时的 `loopx-repo-health` 快照 provider | 检出目录不是可读的 git 仓库 |
| `latency` | 响应时间 | 针对 `targetUrl` 的实时 HTTP 采样 | 没有目标 URL、状态码非成功，或没有有效采样 |
| `accessibility` | 无障碍得分 | 静态 HTML 检查；存在浏览器时的无头浏览器 | 没有 HTML 入口也没有目标 URL，或没有浏览器 |
| `custom` | 写入的指标 | 外部信号 | 直到写入带新鲜度状态的值 |

**构建与交付。**

- 每个 loop、每个周期一个沙盒 worktree 与一条分支，由 `ProactiveSandbox` 准备。
  主检出目录从不被编辑。
- 构建是一次普通的 agent Turn，受既有的 quota 准入约束。它的 prompt 以 JSON 数据的形式
  携带选中的方案、证据与既往经验。
- 验证运行该 loop 的测试命令。`failed` 或改动为空时，周期以 `failed` 结束，不打开 PR，
  并保留证据供检查。
- 在 `pr` 档位下，通过的构建只推送沙盒分支，并针对仓库的默认分支打开一个 PR。
  PR 正文包含摘要、指标上下文、有界的证据行、改动文件、测试报告与视觉证据引用，
  并以“必须由人审阅并合并”一行结尾。
- CLI 或其认证缺失，或推送失败时，已验证的本地分支被保留，周期说明为何没有发布。
- 改动涉及页面或路由时，构建在桌面与窄屏宽度下截取前后截图，并记录到周期上。
- 任何构建路径都不合并。

**复盘。** 一次复盘重新测量，并根据两个测量值分类。

| 改前与改后 | 结论 |
| --- | --- |
| 任一值为 `null`，或新鲜度为 `unavailable` | `inconclusive` |
| 相等 | `neutral` |
| 沿指标方向改后更好 | `improved` |
| 改后更差 | `regressed` |

- 结论只来自测量值。随请求提交的文字不是结论。没有自动遥测的 owner 先写入测量结果。
- `inconclusive` 的复盘如实记录，不声称任何改善。
- 回归或持平的结果记录尝试了什么、为何未达预期。下一轮建议在提出方案之前先读近期的经验。
- **Reward Memory 回写。** 已定论的经验只能经由该 capability 既有的写入接口进入 LoopX
  Reward Memory，并遵守它自己的启用、回执与身份规则。Workbench 从不直接写 provider 语料。
  capability 关闭时，经验留在 loop 上，页面如实说明。

**预算与熔断。**

- `cadenceMinutes` 约束 loop 的探测频率：每个 loop 每个间隔一次探测，正在构建的 loop 被跳过。
- `budget.maxRunsPerDay` 约束每天的探测次数。设置了 `budget.maxUsdPerWeek` 时，它约束花费。
  构建是由 quota owner 准入的 agent Turn。
- `budget.maxConsecutiveFailures` 默认为 3，在连续出现不可用的探测，或失败与未定论的复盘之后
  触发熔断。loop 自行暂停，记录 `circuitOpen` 与原因，展示面显示暂停状态。
  只有 `resume_loop` 能清除它。
- 安静时段复用主动行动服务已经在读取的个人复盘设置。因安静时段跳过的探测不算失败。

### 5.11 Open Loop 工具面

七个工具让 Goal 自己的 agent，或任何支持 MCP 的外部 coding agent，读取 loop 并向其中提案。

| 工具 | 方向 | 效果 | 门禁 |
| --- | --- | --- | --- |
| `loop_list` | 读 | loop 列表，可选限定到一个 Goal | Goal 范围 |
| `loop_get_context` | 读 | loop、当前周期、历史、经验与 DataModel | loop 属于该 Goal |
| `loop_get_suggestions` | 读 | 某个周期的发现、假设与方案 | loop 属于该 Goal |
| `loop_ingest_signal` | 写 | 以结构化证据形式保存的有界遥测 | 写入授权 |
| `loop_submit_solution` | 写 | 新增一个带取舍、风险与范围的方案 | 写入授权 |
| `loop_link_pr` | 写 | 把一个已存在的 PR 关联到某个周期 | 写入授权 |
| `goal_surface_put` | 写 | 校验并保存展示面覆盖 | 写入授权 |

- 写入授权是显式的：受信任的本地宿主可以为整座桥授予，否则每次调用自带授权。
- 为单个 Goal 创建的桥固定在该范围。指名其他 Goal 的调用被拒绝，属于其他 Goal 的 loop 找不到。
- 没有任何工具会合并、推送、启动构建或改变自主档位。选择方向的权力留在 owner 手中，
  因此 `loop_submit_solution` 只新增方案，从不选中方案。

### 5.12 呈现与设计系统一致性

- **纸面设计系统。** 十五个组件只使用 `styles.css` 顶部的 token。深色是同一套 token 的反色。
- **零 emoji。** 图标一律来自 `components/icons.tsx` 的统一描边 SVG。
- **颜色留给需要注意的状态。** 正常状态使用中性色。颜色只用于需要 owner 注意的状态。
- **让布局来解释。** 含义由控件名称、间距与层级承载。生产界面不出现口号，也不出现写给
  agent 的说明文字。
- **不可信文本保持为文本。** 每个绑定的字符串都以文本渲染。
- **响应式与主题。** 桌面 1440×900、手机 390×844，窄屏下无横向溢出，亮色与深色都要覆盖。
- **界面文字进词表。** 界面字符串写在 `packages/web/src/i18n/locales/`：`zh` 为源语言，
  `en` 与 `ja` 同时补齐。
- **模式开关。** `GoalDetails` 页头中的一个紧凑控件在展示面与经典页签之间选择。
  选择按 Goal 与宿主保存在浏览器本地存储中，除非主动开启，否则保持关闭。
- **阶段条。** 四个步骤标出当前阶段。选中某一步即预览该阶段。
- **loop 控制。** 一个克制的控件为 Goal 挂载 Stitch Loop，选择模板、自主档位与目标，
  并运行第一次探测。
- **Inspector。** 一个按需出现的抽屉，可编辑 Surface JSON 并实时校验、保存与重置，
  只读地展示 DataModel，并插入目录组件。
- **反馈。** 每个动作都以一行回读结束。失败显示原因与恢复路径，绝不显示成空的成功。

## 6. 备选方案与设计取舍

| 备选 | 决定 | 理由 |
| --- | --- | --- |
| 在 Goals 之外另建 `LoopsPage` | 否决 | 第二套导航树，并且脱离 Goal 的权限。Goal 页面是唯一去处，`GoalDetails` 内默认关闭的模式使它保持唯一 |
| 由模型为每个 Goal 生成任意 HTML 或 iframe | 否决 | owner 的会话中出现不可信内容，没有可检查的边界，而且布局能携带自己的断言。白名单目录提供了可证明的适应能力 |
| 每次打开页面都由模型生成 | 否决 | 每次打开都有延迟与 token 成本，不同访问之间布局会漂移，而且 owner 只想看一眼时这次调用还可能失败。确定性合成加已存覆盖在打开时零成本且保持稳定 |
| A2UI 流式线上协议配上游渲染器 | 推迟 | 它为增量式的 agent 到渲染器更新、双向绑定与客户端函数而设计。Goal 页面需要一份可整体校验的已存文档、绝对指针与固定的动作允许清单。当上游渲染器能够学会 Workbench 目录时，此项可以重启 |
| 以 Workbench 私有的 loop 表充当第二套 Goal 存储 | 否决 | 一个 Goal 两个 owner。loop 通过 `goalId` 挂载 |
| 现在就把引擎做成 LoopX Core capability | 推迟 | 在 Workbench 之外还没有第二个读取方需要这份数据。D3 写明了触发条件 |
| 用 Python 承担校验或合成的 owner | 否决 | TypeScript 优先的单一权限方 |
| 把本地合并当作 loop 的交付终点 | 对 loop 否决 | PR 是评审载体，也是人工合并门禁。主动行动服务为个人任务保留原有行为 |
| 遥测缺失时给出健康的值 | 否决 | I3。不可用的来源必须可见 |
| 在最高自主档位自动合并 | 否决 | I1 |
| 默认使用容器沙盒 | 推迟 | worktree 让安装保持轻量。更强的隔离在 D4 中有独立的门槛 |
| 直接写 Reward Memory 的 provider | 否决 | 只能经由该 capability 的写入接口，并带上它的回执 |
| 只在 daemon 校验，或只在页面校验 | 否决 | daemon 是存储与下发内容的权威。页面在绘制前需要自己的检查，页面本地兜底也需要 |
| 早期原型的三套固定布局 | 已被替代 | 附录 D |

## 7. 安全、隐私与兼容

**人工合并门禁。** 自主档位止于 `observe`、`propose` 与 `pr`。动作允许清单、路由处理器、
工具面与沙盒交付路径都经过测试，确认不存在任何合并。构建的 prompt 与证据文本不授予合并权限。

**不静默归零。** 第 5.7 节定义了三种新鲜度状态。该规则在探针、存储、DataModel、复盘与页面
各处都成立。不对 `null` 值做目标比较。

**不可信遥测隔离。**

- 外部遥测经 `POST .../ingest` 或 `loop_ingest_signal` 进入，是一个不超过 32 KiB 的 JSON 对象。
- 它以有界的结构化字段保存：`source`、`severity`、`title`、`detail`、`observedAt`
  与一个 `http(s)` URL。原始 payload 经同样的限界后作为数据保留。
- payload 只有在带有明确的有限数值与新鲜度状态时才能改变指标。除此之外指标保持不变。
- 放进 agent prompt 的证据是一个明确标为数据的 JSON 数据块。suggest 或 decide 步骤
  不持有仓库写权限。
- 证据文本以文本渲染。其中的 URL 按第 5.3 节限制。
- agent 编写的展示面同样是数据。它被校验，从不被执行。

**预算与连败熔断。** 见第 5.10 节。触发熔断的 loop 保持暂停，直到有人恢复它。

**默认关闭的隔离。** 未挂载 loop 且模式关闭时，daemon 不会为任何 Goal 新增唤醒、探测或构建，
页面与经典页签逐字节一致，所有既有的 Goal、对话、设置与写作行为都不变。路由存在但保持空闲。

**公私出口边界。**

- PR 的标题与正文在推送或打开任何内容之前，先通过 `public_safe_outbound` 扫描。命中时保留
  已验证的本地分支并说明原因。D1 处理没有 LoopX Core 的 daemon。
- loop 状态、原始信号 payload、探针产物与展示面覆盖都留在 daemon 数据目录中。它们都不是受
  版本管理的文件。
- 主文案不显示协议 id、机器路径、凭据或 provider id。

**纸面设计系统一致性。** 见第 5.12 节。

**兼容性。** 每一处改动都是增量的：新路由、一个新的存储键、数据目录中的新文件与一个新的
页面模块。没有任何 Core 记录改变，较旧的 daemon 或页面会忽略这些增量。

## 8. 迁移与回滚

没有数据迁移。Goal 保留其 `goalId`、页签与已访问视图。首次启用不需要任何准备。

| 部分 | 回滚 | 残留 |
| --- | --- | --- |
| 展示面模式 | 把该 Goal 切回经典页签 | 一条可删除的浏览器本地存储条目 |
| 已存覆盖 | `DELETE /api/loopx/goal-surfaces/:goalId` | 无 |
| Stitch Loop | 删除 loop 记录 | daemon 数据目录中的惰性文件 |
| 代码 | 回退改动 | 同样的惰性文件；较旧的 daemon 没有读取它们的代码 |

为其他 profile 版本写入的覆盖在读取时被拒绝，页面显示合成展示面并给出原因。
回滚从不需要导出，因为没有改变任何既有 owner 的数据。

## 9. 验证与验收

| 声明 | 测试或证据 | 要求结果 | 边界 |
| --- | --- | --- | --- |
| V1 校验器失败即拒绝 | 依第 5.5 节编写的 fixture 语料，含作为动作 id 的 `merge_pr` 与 `auto_merge`，分别跑 daemon 校验器与页面校验器 | 两者拒绝每个无效用例并给出缺陷路径，接受每个有效用例，且在每个判定上一致 | 不证明各组件如何绘制 |
| V2 绑定安全 | 带 `~0` 与 `~1` 的指针、数组下标、继承属性与缺失路径 | 只做自有属性查找；不安全或缺失的指针得到不可用状态，不从原型读到任何内容 | — |
| V3 打开时不调用模型 | 在连接真实 daemon 的打包页面上，于打开、刷新、切换阶段与打开 Inspector 期间做网络与 trace 断言 | 只有展示面信封与既有的状态读取；没有模型调用、探测、构建或 Core 写入 | — |
| V4 合成器确定性 | 相同的 `goalId`、阶段与 DataModel 运行两次，并以打乱的输入再运行一次 | 展示面逐字节相同；四个阶段全部通过 V1 | 不证明布局质量 |
| V5 覆盖生命周期 | 有效与无效的 `PUT`、损坏的已存文件、回读、带与不带 `?stage=` 的 `DELETE` | 无效时不存储并返回 400；损坏时得到带 `validationError` 的 `synthesized`；有效时得到带作者与时间的 `agent_override`；`DELETE` 回到 `synthesized` | — |
| V6 默认关闭时行为不变 | 改动前后的经典页签，覆盖有内容与窄屏视图 | 页签与行为一致；在每个 Goal 于该设备上被主动开启之前，模式保持关闭 | — |
| V7 不静默归零 | 探针失败、超时、目标不可达与工具缺失；不带值的写入；带断口的历史 | 得到带 `unavailable` 与原因的 `value: null`；`MetricCard` 显示不可用；`TrendChart` 显示断口；不出现任何 `0`；结论为 `inconclusive` | — |
| V8 新鲜度状态 | 新鲜的读数、超出窗口的读数、宕机的来源与测得的零 | `fresh`、带时长的 `stale` 与 `unavailable` 肉眼可分；测得的零渲染为 `0` | 窗口长度按模板而定 |
| V9 人工合并门禁 | 用伪造的命令执行器测试动作路由、校验器、工具桥与沙盒交付路径 | 合并类动作 id 与未知 id 返回 400；没有代码路径调用合并；只推送沙盒分支；验证失败时不打开 PR；CLI 缺失时保留本地分支并给出原因 | 不证明任何托管 git provider |
| V10 自主档位 | 让处于每个档位的 loop 走完选择与构建 | `observe` 不请求方案并拒绝构建；`propose` 止于已验证的本地分支且不推送任何内容；`pr` 推送并打开 PR | — |
| V11 周期迁移 | 第 5.10 节的表格，每条合法迁移，以及每个阶段一条非法迁移 | 合法迁移被记录并可回读；非法迁移返回 409 且状态不变；双击只启动一次构建 | — |
| V12 复盘结论 | 两个方向的改前改后组合、`null`、`unavailable`，以及随请求提交的结论 | 结论只跟随测量值；提交的文字不改变它；回归开启一轮后续观察；三次未定论的复盘触发熔断 | — |
| V13 预算与熔断 | 节奏限界、每日上限、安静时段与连续三次失败 | 上限生效；熔断器暂停 loop 并给出原因；只有人能恢复它；因安静时段跳过的探测不算失败 | — |
| V14 不可信遥测 | 类指令文本、超限 payload、非 `http(s)` URL 与不带值的 payload | 以有界证据保存；超限返回 413；没有值时指标不变；文本被展示而从不被执行 | — |
| V15 公开安全出口 | 含凭据形态、家目录路径与内部标记的 PR 正文 | 扫描失败即拒绝；不推送也不打开任何内容；保留本地分支并呈现原因 | 标记集由部署注入 |
| V16 工具门禁 | 有无写入授权下的读与写、Goal 范围不匹配、属于其他 Goal 的 loop | 读取成功；无授权的写返回 403；不匹配返回 403 或 404；没有任何工具合并、推送、构建或选中 | — |
| V17 不依赖 Core 的路由 | 在 Core 停止与连接两种状态下运行 daemon | 两个路由族都在本地应答；未知动作从不到达 Core 代理；Core 读取失败时保留本地数据并说明缺失了什么 | — |
| V18 设计一致与响应式 | 打包构建中的四个阶段、一次遥测中断与一次被拒的覆盖，亮与暗，1440×900 与 390×844，`en` 与 `zh` | 只用 token；零 emoji；AA 对比度；390 下无横向溢出；零页面错误；带一键返回的诊断 | 截图公开安全且为合成数据 |
| V19 文本词表 | `i18n` 一致性检查与类型检查 | `zh`、`en` 与 `ja` 齐全 | — |
| V20 Reward Memory 回写 | 在 capability 开启与关闭时各做一次已定论的经验 | 开启：经验经写入接口进入并带回执。关闭：留在 loop 上，页面如实说明 | 不证明召回 |
| V21 端到端旅程 | 用真实 daemon 配一个一次性仓库与一次性 Goal | 挂载，探针发现真实问题，至少两个方案，owner 选择，沙盒构建通过并带截图，PR 打开且保持未合并，owner 合并，复盘测量并记录经验；另有一次测试失败的负向运行不打开 PR | 一个仓库不等于产品收益 |

合成 fixture 可以证明 V1 至 V8 与 V14 至 V17。V11 与 V12 使用注入的探针与构建 runner 运行。
V9、V10、V13 与 V21 还需要一次性状态上的真实 owner 后端。跳过的行不算通过。

## 10. 运行合同

| 限界 | 取值 |
| --- | --- |
| 每个展示面的组件数 | 128 |
| 距根的深度 | 12 |
| 每个 daemon 的 loop 数 | 60 |
| 每个 loop 保留的周期数 | 30 |
| 每个 loop 保留的经验数 | 50 |
| 每个周期保留的证据数 | 40 |
| 每个周期保留的信号数 | 50 |
| 单条写入信号 | 32 KiB |
| 返回给页面的 diff | 256 KiB，之后为 `truncated` |

- **类型化失败。** 每次失败返回一个状态码与 `{ ok: false, error }`。页面显示原因与恢复路径。
- **可见状态。** `pausedReason`、`circuitOpen`、`failureStreak`、探针按来源的状态与
  `validationError` 都会被显示，或可在 Inspector 中查看。
- **拒绝。** 被拒绝的展示面或动作连同原因一起记录，从不记录其内容。
- **读取。** 页面在 Goal 状态刷新时以及动作之后重新读取。它不新增轮询循环，也不新增唤醒策略。
  loop 探测在 daemon 内按该 loop 的节奏运行。
- **Core 状态。** Core 读取有超时限制，并在短时间内复用。读取失败只会让页面降级，
  从不抹掉本地证据。
- **恢复。** loop 记录、覆盖与探针产物位于 daemon 数据目录，遵循其既有的备份与恢复做法。
- **成本。** 一次探测消耗机器时间。一次构建是 quota owner 之下的一个 agent Turn。
  打开页面两者都不消耗。

## 11. 规范交付计划

| 里程碑 | 交付行为 | 进入门槛 | 退出证据 | 回滚 |
| --- | --- | --- | --- | --- |
| 契约 | 本 RFC 与索引条目 | — | 文档治理 smoke 与 owner 评审 | 回退文档 |
| 切片 1：A2UI 核心与渲染器 | 闭合词汇表、daemon 与页面两侧的校验器、指针解析器、阶段合成器、覆盖存储、`GoalSurfaceDataModel`、十五个组件、默认关闭的模式开关、阶段条、Inspector、页面本地兜底与 goal-surface 路由 | 契约合入；十五个组件通过设计系统评审 | V1 至 V6、V17、V18、V19；首屏证据进入 PR description | 关闭模式；回退组合 |
| 切片 2：探针、沙盒 PR 与绑定 Goal 的 loop | 以 `goalId` 为键的 Stitch Loop 引擎、五个模板、本地探针、方案、选择与驳回、沙盒构建、带回退的 PR 交付、按需复盘、预算与熔断、stitch-loop 路由、页面上的 loop 控件与带写入门禁的工具处理器 | 切片 1；D1 已决定 | V7 至 V17、V21 | 暂停 loop；卸载；回退 |
| 切片 3：完整复盘、Reward Memory、外部 MCP 与团队聊天 | 合并检测、观察窗口与回归唤醒；Reward Memory 回写；供外部 agent 使用、基于 MCP 传输的工具面；遥测 connector；频道简报 | 切片 2；D2、D4、D5 与 D6 已决定；Reward Memory 与频道 owner 批准 | V20，以及随各部分新增的验收行 | 各部分可单独停用 |

进度百分比与带日期的状态报告不写进本节。带日期的检查点写入执行账本。

## 12. 未决事项

| # | 事项 | Owner | 选项 | 建议 | 需在何时前决定 |
| --- | --- | --- | --- | --- | --- |
| D1 | 没有 LoopX Core 的 daemon 如何做公开安全扫描 | Workbench daemon 维护者与 `public_safe_outbound` owner | 只在扫描通过后发布，此类 daemon 因此止于已验证的本地分支；把扫描规则移植到 TypeScript；按 TypeScript 子集发布 | 第一项。规则的第二份副本会漂移，子集会放出它看不见的内容 | 切片 2 退出 |
| D2 | Reward Memory 回写接口 | Reward Memory capability owner | 经验作为结果写入事件，经由既有写入接口进入，并受该 capability 的启用约束；Goal 级共享语料；经验留在 Workbench 本地 | 第一项。该 capability 自己的合同已把共享语料留给独立的 owner | 切片 3 |
| D3 | Stitch Loop 状态放在哪里 | 架构维护者 | Workbench daemon 存储中以 `goalId` 为键；现在就做成 LoopX Core capability | 在第二个宿主需要在没有 Workbench 的情况下读取这份数据之前，先用 Workbench 存储，之后再以独立的 RFC 做成 Core capability | 任何非 Workbench 的读取方 |
| D4 | 沙盒隔离档位 | 运行时与 daemon 维护者 | 只用 worktree；增加容器档位；经既有 relay 使用远程主机 | 切片 2 用 worktree；无人值守的安全 loop 之前增加容器档位；当合上笔记本也不能让 loop 停止时使用远程主机 | 无人值守的 loop |
| D5 | 团队聊天范围 | 频道 owner 与身份及权限 owner | 只读简报；带选择与构建审批的简报，且仅限仓库审批者；不做聊天 | 先做只读简报。从聊天发起构建需要它自己的审批契约 | 切片 3 的聊天 |
| D6 | 遥测 connector | capability 与 extension 维护者 | 经 HTTP 路由与工具写入；每个 loop 配只读 MCP connector；两者都要 | 先做写入；connector 放在 D1 与 D3 之后 | 切片 3 的 connector |
| D7 | 编写的展示面中的字面量测量值 | 展示维护者 | 校验器拒绝 `MetricCard.value`、`MetricCard.freshness` 与 `TrendChart.points` 上的字面量；只作为编写规则 | 采用校验器规则，时间在 agent 覆盖超出选择启用范围之前 | agent 覆盖超出选择启用范围 |
| D8 | 把展示面提升为默认 | 展示维护者 | 保持选择启用；成为默认 | 在切片 3 验收、一次有内容页面评审，以及 owner 能更快找到决策的证据之前，保持选择启用 | 任何默认行为变化 |

建议在决策日志记录批准之前不具有权威性。

## 附录 A：执行账本

暂无已测量的切片。带日期的条目放在
[`ledger/open-stitch-loop-a2ui-goal-surfaces-v0/`](ledger/README.zh-CN.md)。

## 附录 B：决策日志

| 日期 | 决定 | Owner / 批准 | 备选 | 章节 |
| --- | --- | --- | --- | --- |
| 2026-12-10 | 在既有 Core owner 之上提出声明式 Goal 展示面与绑定 Goal 的 Stitch Loop | 本 RFC 的 PR 评审 | 第 6 节与附录 D | 1–12 |

## 附录 C：证据登记

| 证据 id | 声明 | 基线 | 来源 | 结果 |
| --- | --- | --- | --- | --- |
| E1 | `GoalDetails` 有三个直接页签与一个 More 菜单 | `be7c918568` | `apps/workbench/packages/web/src/components/GoalDetails.tsx` | 阅读核对 |
| E2 | daemon 在 Core 代理之前应答部分 `/api/loopx/*` 路由 | `be7c918568` | `apps/workbench/packages/daemon/src/http.ts` | 阅读核对 |
| E3 | 主动沙盒止于本地合并 | `be7c918568` | `apps/workbench/packages/daemon/src/proactive-sandbox.ts` | 阅读核对 |
| E4 | Reward Memory 是实验性的且默认关闭 | `be7c918568` | `loopx/capabilities/reward_memory/README.md` | 阅读核对 |
| E5 | 纸面 token 为 `#f8f6f1` 与 `#1b1a18` | `be7c918568` | `apps/workbench/packages/web/src/styles.css` | 阅读核对 |
| E6 | `apps/workbench` 是 Core 写权限之下的唯一本地宿主 | `be7c918568` | [整体路线总纲](loopx-overall-roadmap-v0.zh-CN.md) | 阅读核对 |
| E7 | Stitch Loop 运行 Suggestions、Solutions、Build 与 Reflect，要求逐个 PR 批准，并可经 CLI 与 MCP 读取 | 公开产品页面，2026-12-10 | [Stitch Loop 发布文章](https://blog.google/innovation-and-ai/models-and-research/google-labs/stitch-loop/) | 阅读核对 |
| E8 | A2UI 以 id 引用组合平铺组件列表，并按 JSON Pointer 绑定 | 公开规范，2026-12-10 | [A2UI v0.9 协议](https://github.com/a2ui-project/a2ui/blob/main/specification/v0_9/docs/a2ui_protocol.md) | 阅读核对 |

## 附录 D：否决或被替代的方案

**独立的 loops 页面。** 更早的一个原型把 loop 渲染成一个独立的页面，带四阶段状态机、指标条、
方案卡片与交付卡片，并有三种布局：带按需抽屉的安静流、带阶段画布的流水线工作台，
以及带实时产物坞的对话优先管家。它被搁置有三个原因。第二个页面把 loop 从拥有它的 Goal
那里带走了。每种布局都按领域手工搭建，于是新的 Goal 类型需要新的 UI。布局持有自己的数字，
无法与测量值区分开。`GoalDetails` 内的声明式展示面同时回答了这三点：唯一的去处、
任何领域都能组合的目录，以及只存在于 DataModel 中的值。

**作为最终形态的三套固定布局。** 阶段条保留了流水线布局的线性阅读方式，
折叠的 `Section` 保留了安静流的按需细节。两者现在都是同一批十五个组件的组合，而不是各自的页面。
