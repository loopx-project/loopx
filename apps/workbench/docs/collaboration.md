# 协作对话

从输入区的协作入口选择成员、填写任务。点开成员后，可以读它的工作记录、直接发消息，并在成员自己的输入区修改权限、模型和思考强度。修改成员的设置不会改变主对话；直接给成员写字，也不会额外叫醒主控。

![桌面上的成员对话与输入区设置](images/collaboration-member-desktop.png)

<details>
<summary>从旧版升级：设置位置的变化</summary>

原 main（`d316980c6`）把成员的模型和权限放在面板顶部；现在两项设置随成员自己的输入区显示，与主对话一致。

![旧版成员面板的顶部设置](images/collaboration-member-before.png)

</details>

## 成员回报

成员最后一行的 `[进度]` 决定回报何时送达主控：

| 回报 | 主对话的行为 |
| --- | --- |
| `进行中`、`等外部` | 留在信箱，随主控下一轮作为只读上下文送达，不单独开一轮 |
| `待验收`、`需要你`、执行失败、没有有效进度行 | 积压的回报合成一轮，主控读取后决定需要向用户汇报什么 |

用户正在发送或排队的消息优先。一次只读上下文最多带五条通报，未带上的仍留在信箱；查看预览不算已读，重启也不丢失未读通报。成员之间互相传话仍按原有顺序投递。

`待验收` 用于带来新成果、需要检查的交回。纯确认、收尾和没有新成果的回复用 `进行中`，避免反复打断主对话。引用、代码块或正文中提到的进度示例不会将一封需要处理的回报变成静默通报。

## 引用其他对话

点击回复里的对话链接，在桌面右侧阅读对应对话，手机则打开整页阅读面板。两个对话各有自己的滚动区域和草稿。关闭或按 Escape 返回原对话后，阅读位置、键盘焦点和未发送内容仍保留；加载失败可在原处重试，也可以打开完整页面。

![桌面上的并排对话阅读](images/collaboration-reference-desktop.png)

![手机上的引用对话阅读面板](images/collaboration-reference-phone.png)

这个入口接在 LoopX 现有的对话页。Calli 的旧助手首页不作为 LoopX 的新入口。

## 概况、变更和产物

概况里的计划、成员、变更、图片、文件和接力历史都可以展开完整列表。桌面上，列表、文件差异、HTML/SVG 预览和图片使用右侧一列；打开新内容时会让出前一个侧栏，主对话和未发送草稿保留。宽度与文件面板共用，拖动后再次打开或返回列表仍沿用该宽度。

从列表打开差异、网页或图片后，用“返回”回到原来的列表、搜索条件和阅读位置；关闭内容则收起这一层。图片可继续放大查看，网页仍可刷新、在新标签打开和加批注。加载失败直接在阅读处重试，成功后清除错误。手机沿用窄屏的列表、预览和图片阅读方式。

![桌面上的变更侧栏](images/overview-changes-desktop.png)

![手机上的变更阅读](images/overview-changes-phone.png)

<details>
<summary>迁移前：变更通过居中的弹层查看</summary>

![迁移前的变更弹层](images/overview-changes-before.png)

</details>

“接力”列表标明当前和正在查看的对话。点击旧对话先读到它的交接点；交接后的消息由“查看交接后的后续消息”展开，不丢失原记录。该阅读边界使用现有历史接口，不改变后台的交接或继续执行规则。链接初次加载时保留对话标题栏、输入区和概况列的位置。

## 交接协作

在“分叉与交接 → 交接”中新建接手对话时，默认带走协作成员；取消勾选则让团队留在原对话。正在运行的协作轮次需要先结束，再进行手动席位转移。自动交接仍在接手轮次成功领取工作时转移席位。旧凭据会提示接手后的对话位置，不能继续操作已转移的协作。

### 按任务查询原请求的回传记录

在本机用持有者身份打开「目标 → 任务 → 详情」，展开「请求与回传」。每份关联请求会分别显示接收方的决定、各次回传的送达状态和请求人是否采用。需要查看后续决定时，点「刷新记录」。如果任务已变更，重新读取任务后再展开。

本机持有者可通过工作台接口 `GET /api/loopx/api/chat/todo/returns` 读取一项 Agent 任务关联的原请求。先从任务详情取得 `review_basis`，将其中各字段与 `goal_id`、`todo_id` 一起作为查询参数。共享链接、远程代理和普通任务详情均不提供这些记录。此接口只读，不会确认接收或触发新一轮工作。

每页最多八份请求，`offset` 从零开始。每份请求保留按结果键排序的最后十六条回传，`return_count` 是总数。请求的接收决定、每版的送达状态和请求人的采用决定各自记录。缺少 `requester_disposition` 时采用情况未知。一份请求可关联多项任务，采用某版结果无法证明每项任务均已独立验收。

来源或任务版本改变时，重新打开详情并从第一页读取。分页期间记录可能变化。扫描不完整、有无法读取的记录或行内警告时，保留已知结果并提示缺口。旧端未支持、断连和受限访问都不能显示为没有关联。

## Goal 子 Agent 层级与只读实时预览

当 Goal 中的具体 LoopX Agent（包括已托管席位与普通绑定会话）通过宿主机异步派发子 Agent（例如 Antigravity `invoke_subagent` 或 Codex `spawn_agent`）时，左侧栏会将该「子 Agent」缩进挂载在对应父级 LoopX Agent 行正下方，而不再平铺混在 Goal 底部或“历史会话”下方。

在左侧栏父级 Agent 下方的子条目、Goal 概览卡片的“协同执行”或主对话底部协作栏点击任一子 Agent 条目：若已观测到子会话 `conversationId`，直接展开 `SubagentPeek` 只读实时预览抽屉（复用 `AgentPanelFrame` 与 `ThreadView` 展示任务提示、工具步骤与进展输出，运行中自动轮询刷新，不可读时提示重试）；若子会话尚未生成独立 `conversationId`，则自动选中并打开所属父级 Agent 会话，绝不误跳回 Goal 默认概览页。

![桌面上的 Goal 子 Agent 对话阅读](images/goal-subagent-desktop.png)

![手机上的 Goal 子 Agent 对话阅读](images/goal-subagent-phone.png)

<details>
<summary>修复前：点击子 Agent 退回 Goal 概览页</summary>

修复前（`442014e88`），宿主机原生子 Agent 缺少本地会话目标，左侧栏点击会落回 Goal 默认概览页，“协同执行”条目也无法直接打开子 Agent 对话。

![修复前桌面点击子 Agent 落回 Goal 概览](images/goal-subagent-before-desktop.png)

![修复前手机点击子 Agent 落回 Goal 概览](images/goal-subagent-before-phone.png)

</details>

## 验证与来源

`coordination.test.ts` 覆盖批量回报、用户消息优先、未读上限、重启恢复及交接；`subagent-navigation.test.ts`、`agy-subagents.test.ts` 和 `codex-subagents.test.ts` 覆盖宿主机子 Agent 只读历史接口、父子归属校验及侧栏/协同执行/底部协作栏跳转；`coordination.spec.mjs`、`collaboration-preview.spec.mjs`、`overview-dock.spec.mjs`、`overview-panel.spec.mjs`、`overview-adaptive.spec.mjs` 和 `preview-notes.spec.mjs` 从真实页面入口验证桌面、手机宽度和亮暗主题。指南图片来自构建后的 Workbench、隔离 daemon 和测试 agent，不代表真实模型服务或已部署版本；手机为浏览器仿真。

主要迁入 Calli 的 `edf2708`、`2ee2853`、`26ad76d`、`556dc46`、`f1f7150`、`fc8fe24`，以远端 `cb2b6d6` 为核对版本；授权声明见 [第三方声明](../THIRD_PARTY_NOTICES.md)。现有成员直聊、远程成员和引用消息能力继续沿用，不另建协作系统。

概况侧栏迁入 `09aebf4`，并迁入 `abc2105` 的接力分组、`7db2955` 的加载布局、`a2504cc` 的旧主对话标记修正；`4d5a108` 的旧段阅读边界适配到现有历史读取接口。LoopX 已有的 Goal 分组与概况自适应修正继续保留。
