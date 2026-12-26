# Welcome Wagon：30 分钟从读者到参与者

<!-- welcome-wagon:small-first-outcome -->

跑一个测试，再回到同一个 Goal 核对结果。也可以[选择其他参与方式](#choose-finish-line)。

!!! tip "Highlights · v2.4.5 → v2.4.9"

    **[For Agent](#for-agent)** · 接手托管会话后，核对工作目录，沿用上一轮已验证的结果。

    **[For Human](#for-human)** · 在侧栏单独查看管家会话，拖动调整追问顺序，查看 Antigravity 子 Agent 的进展。

    **[验收改动](#review-changes)** · 在 Loop 或 Goal 里对照本轮差异和测试报告。[已有项目如何升级？](#install-cli)

<!-- welcome-wagon:four-routes -->

<div class="grid cards" markdown>

-   :material-play-circle-outline: **跑通一次**

    在自己的项目里完成安装、连接和第一次状态回读。

    **约 15 分钟 · 产物：可恢复的 Goal**

-   :material-message-text-outline: **反馈一次**

    提交脱敏的 first-run、问题或长期使用记录。

    **约 10 分钟 · 产物：可行动的公开反馈**

-   :material-source-pull: **贡献一次**

    选一个范围明确的任务，完成最小改动与验证。

    **约 45–60 分钟 · 产物：可审阅的 PR**

-   :material-comment-check-outline: **评审一次**

    用证据评论一个 RFC、Issue 或 PR，不急着写实现。

    **约 30 分钟 · 产物：一条推进决策的 review**

</div>

## 先选你的完成线 {#choose-finish-line}

| 你现在想做什么 | 完成标准 | 从哪里开始 |
| --- | --- | --- |
| 判断 LoopX 是否适合自己的项目 | `doctor` 通过，项目状态可读，本地状态未进入 Git | [路线 A](#run-once) |
| 告诉维护者哪里好用或卡住 | 留下最小、公开安全、可复现的反馈 | [路线 B](#share-feedback) |
| 提交第一份代码或文档贡献 | 目标明确，改动有界，验证与 DCO 完整 | [路线 C](#first-contribution) |
| 参与方向和架构讨论 | 区分已发布事实与提案，并指出证据、风险或最小切片 | [路线 D](#review-path) |

四条路线互不依赖。使用者不必成为贡献者；贡献也不只等于修改 Kernel。复现问题、改善文档、
补充 deterministic fixture、回答社区问题和评审设计都属于有效参与。

## 共同起点：只读确认环境 {#inspect-first}

<!-- welcome-wagon:inspect-before-write -->

还没装 CLI？从[安装](#install-cli)开始。已经有桌面版？直接看 [Workbench](#for-human)。
已安装 CLI 的用户先在目标项目根目录运行：

```bash
loopx --version
node --version
loopx doctor
git status --short --branch
```

CLI 要求 Python 3.11+ 与 Node.js 24.21.0+。如果 `doctor` 失败，先按
[安装指南](/loopx/docs/guides/installing-loopx/)修复安装，不要在错误环境里继续写项目状态。

<!-- welcome-wagon:public-private-boundary -->

在任何公开反馈或贡献中，都不要粘贴凭据、私有项目名、内部链接、本机绝对路径、raw transcript、
`.loopx/`、`.loopx/goals/` 或未脱敏日志。

## A. 跑通一次 LoopX {#run-once}

<!-- welcome-wagon:run-first-goal -->

### 1. 安装或升级 CLI {#install-cli}

```bash
python3 -m pip install --upgrade loopx
loopx workflow-skills --install
loopx --version
loopx doctor --deep --installation-only
```

重启宿主以重新加载技能。上面的深度检查只验证安装包和工具链。如果 `doctor` 提示普通版和 Core
版安装重叠，先解决环境冲突再连接项目。

**从 v2.4.5 升到 v2.4.9？** 可以直接升级。在原项目运行 `loopx doctor` 和 `loopx status`。
看到原来的 Goal 和待办就可以继续。如果没看到，先核对项目目录和 CLI 版本，避免重复创建。
可选的 Node.js Chat 网关保持关闭即可。

### 2. 首次连接项目

```bash
cd /path/to/your-project
loopx connect --dry-run
```

确认预览中的目标和拟写入内容无误后再继续：

```bash
loopx connect
loopx status
```

如果项目尚无可继续的 Goal，优先让当前 Agent 执行：

```text
$loopx <一个跨会话、可验证、完成条件明确的任务>
```

Codex 用 `$loopx`，Claude Code 用 `/loopx`。其他宿主参见
[Newcomer Command Path](/loopx/docs/guides/newcomer-command-path/) 中的 guided route。

<!-- welcome-wagon:verify-first-goal -->

### 3. 验收，而不是只看退出码

第一次成功至少应满足：

- `loopx doctor` 能检查发布物、skill 与 Effect runtime；需要 Host-specific
  检查时，先用 `loopx agent-onboard --list-agent-types` 选择准确类型，再运行
  `loopx doctor --agent-type <agent-type>`；
- `loopx status` 能看到精确 Goal、当前进展和下一步（如有）；
- `.loopx/`、`.loopx/goals/` 与 `.local/` 没有进入 Git；
- 当前 Host 的 loop driver 已激活，或返回了明确的人工启动步骤；
- 遇到 Goal 选择、identity takeover、凭据或外部写入时，流程停在 Gate。

完整的 Agent 接入合同见[连接你的 Git 项目](chapters/05-connect-existing-project.md)。

### For Agent · 留下别人能复核的结果 {#for-agent}

沿用路线 A 的 Goal。第一次练习可以在宿主里发出这条请求：

> 从项目文档里找出运行单个测试的命令，在项目根目录跑一个测试，告诉我实际跑了哪一条。不要改源码或依赖。

用 `loopx status` 核对当前 Goal。在待办的交付报告里写明工作目录（相对项目根目录）、完整命令、
测试名和实际结果。即使命令成功退出，若选中了 0 条测试，也要写清楚没跑到测试。缺依赖时，列出缺项，先询问再安装。

在 [v2.4.9](https://github.com/loopx-project/loopx/releases/tag/v2.4.9) 接手托管会话时，
先核对当前工作目录和上一轮已验证的记录。如果测试已经跑过，只缺测试名，先从已有输出里找，避免重复执行。

### For Human · 在 Workbench 验收同一个 Goal {#for-human}

**桌面版**直接打开 **LoopX.app**。

**macOS 或 Linux CLI** 用户若尚未安装工作台，先按[安装指南](https://github.com/loopx-project/loopx/blob/main/apps/workbench/docs/install-agent.md)
用 `--no-service` 单独安装。启动时运行 `loopx workbench start --with-core`，在本机打开输出的私密登录链接。
不要把链接放进截图或反馈。

1. 选择路线 A 的项目和 Goal。找不到目标时，先在项目目录运行 `loopx status`，核对工作台打开的项目，避免重复创建。
2. 在主对话里对照任务检查待审批操作。比如，安装依赖就超出了这次练习的范围。
3. 打开待办的交付报告，看看能否找到具体测试并复跑。如果只看到“通过”，就在原对话里追问：
   “请补上完整命令、测试名和实际运行的测试数。”再回到报告核对结果。

#### 对照报告检查改动 {#review-changes}

从 [v2.4.8](https://github.com/loopx-project/loopx/releases/tag/v2.4.8) 起，
Loop 和 Goal 视图都能查看这一轮的 Git 或工作树差异。检查源码和依赖是否被意外改动。
差异为空也要核对测试输出，才能确认测试确实跑了。

**在执行中补充要求。** [v2.4.9](https://github.com/loopx-project/loopx/releases/tag/v2.4.9)
的侧栏把管家和普通会话分区显示。排队中的消息要等到出队才会写入对话记录。回到原会话，如果有两条追问在排队，可以把“核对跑了哪个测试”
拖到“总结结果”前面。使用 Antigravity 时，还可以在 Loop 视图里查看子 Agent 的执行情况。

**一起看多张截图。** 如果只有界面测试失败，可以把预期和实际画面放在同一条消息里，请管家指出第一处差异。
从 [v2.4.6](https://github.com/loopx-project/loopx/releases/tag/v2.4.6) 起，管家、Core 聊天和 Lark
每条消息最多支持 20 张图片，合计不超过 40 MiB。发送前先遮住敏感信息。

Workbench 仍处于实验阶段。打开工作台不会接管原宿主的会话，界面卡住时可以回原宿主继续。

## B. 反馈一次真实体验 {#share-feedback}

<!-- welcome-wagon:share-feedback -->

不需要先修代码。高质量反馈本身就是贡献。

```bash
loopx first-run-report
```

这个命令只生成本地环境摘要和预填 Issue 链接，**不会发送 telemetry**。提交前仍需人工检查并
删除任何不适合公开的信息。

<!-- welcome-wagon:route-community-channel -->

| 你的情况 | 使用入口 | 应包含 |
| --- | --- | --- |
| 第一次安装或连接 | [First-run feedback](https://github.com/loopx-project/loopx/issues/new?template=first_run.yml) | 版本、OS、Host、完成步骤 |
| 运行了数小时或数天 | [Usage story](https://github.com/loopx-project/loopx/issues/new?template=usage_story.yml) | 时长、使用能力、恢复方式、结果 |
| 可复现错误 | [Bug report](https://github.com/loopx-project/loopx/issues/new?template=bug_report.yml) | 最小复现、期望、实际、脱敏诊断 |
| 使用或设计问题 | [GitHub Q&A](https://github.com/loopx-project/loopx/discussions/categories/q-a) | 目标、当前版本、已尝试路径 |
| 可公开工作流或成果 | [Show and tell](https://github.com/loopx-project/loopx/discussions/categories/show-and-tell) | 真实运行方式、证据与限制 |

如果只是想先与其他使用者交流，可以加入
[Discord](https://discord.gg/XmGgQyCFZd)。聊天适合探索；最终 bug、决定和可复现结论应回到
Issue、Discussion、PR 或版本化文档。

## C. 完成第一次贡献 {#first-contribution}

<!-- welcome-wagon:find-current-work -->

### 1. 从当前任务开始

复现后能独立修复的缺陷、已有共识的需求或目标明确的维护任务，可以直接提 PR。
写清谁受影响、问题是什么、改完能做什么、如何验证。大改动或尚无共识的行为变化，先开 Issue 协调。

如果想从社区任务开始，可以看：

1. [Current Technical Directions](/loopx/docs/project/technical-directions/)：方向处于
   已交付、孵化验证、研究、设计已接受待实现，还是暂缓；
2. [Contributor Task Board](/loopx/docs/development/contributor-tasks/)：选择 `Available` 任务。
   标为 `Needs design` 的任务先讨论方案；
3. [CONTRIBUTING](https://github.com/loopx-project/loopx/blob/main/CONTRIBUTING.md)：安装、DCO、
   public/private boundary 和验证要求。

认领任务板上的任务时，优先使用关联 Issue。没有关联 Issue 时，用
[Contributor task 表单](https://github.com/loopx-project/loopx/issues/new?template=contributor-task.yml)
建立公开协作边界。

<!-- welcome-wagon:claim-bounded-slice -->

### 2. 认领任务板上的任务

一条有效认领应说明：

```text
我准备处理：
- 最小结果：
- 不做什么：
- 预计文件或 owner：
- 验证命令：
- 目标 base branch：
```

`Maintainer-owned` 任务不要重复实现；可以询问是否能拆出 fixture、文档、可访问性或
public-safe replay 等独立 helper slice。

<!-- welcome-wagon:deliver-clean-loop -->

### 3. 在干净分支完成一个闭环

```text
problem
  -> canonical owner
  -> invariant
  -> smallest coherent change
  -> focused validation
  -> signed commit
  -> pull request
```

第一次贡献优先考虑：

- 文档导航、术语和中英文一致性；
- 已有 smoke 的一个遗漏反例；
- public-safe synthetic fixture；
- CLI 错误信息或输出一致性；
- 已有 Capability/Host 的 narrow parity check。

不要把“容易改”误认为“可以随便改”。即使只有几行，也要说明改变了什么用户结果，以及什么
证据能证明它。

## D. 参与一次 RFC 或 Review {#review-path}

<!-- welcome-wagon:review-by-maturity -->

从 [RFC Index](/loopx/docs/architecture/rfcs/) 找到设计归属，再看 **Delivery on `main`**
和 **Current boundary**，分别核对实现证据和剩余工作。判断用户是否已经能用，还要查正式版说明。

| 材料 | 评审重点 |
| --- | --- |
| 未合并提案（草稿或评审中） | 先明确问题、范围和验证方法。 |
| 已接受且仍有效的 RFC（Accepted） | 对照设计检查实现，找出遗漏场景或测试。 |
| 已取代、已退役或已拒绝的 RFC（Superseded、Retired、Rejected） | 仅作历史参考，认领前先找到当前有效设计。 |

第一次 review 可以只回答六个问题：

1. 它解决的是哪个用户或维护者问题？
2. 当前 canonical authority 在哪里？
3. 哪些是已发布事实，哪些只是提案？
4. 默认行为、权限或 public/private boundary 是否变化？
5. 最小可验证切片和最强反例是什么？
6. 失败或回滚后，哪个状态仍然可信？

跨方向问题可以进入
[Open Strategy Review](/loopx/docs/community/open-strategy-reviews/)。它形成 disposition、owner、
下一产物和复核 trigger，但不会用一次会议投票替代 RFC、Issue 或 PR。

## 卡住时怎么求助 {#ask-for-help}

<!-- welcome-wagon:ask-with-signal -->

提问时附上：

- `loopx --version`；
- Host/runtime surface；
- 你想完成的结果；
- 最小公开复现；
- expected 与 actual；
- 已运行的只读诊断及其脱敏摘要。

不要只贴一大段日志，也不要只说“不能用”。好的问题让其他人能复现、判断 owner，并给出下一条
可执行动作。渠道与响应边界见
[LoopX Support](https://github.com/loopx-project/loopx/blob/main/.github/SUPPORT.md)。

## 你的下一站 {#next-stop}

<!-- welcome-wagon:choose-next-depth -->

- 想理解为什么要用控制面：读[从一次会话到长程任务](chapters/01-from-session-to-loop.md)；
- 想把自己的项目接进来：读[连接你的 Git 项目](chapters/05-connect-existing-project.md)；
- 想修改 LoopX：读[开发者贡献地图](chapters/source-protocol-map.md)；
- 想深入 Kernel：进入 [Control-Plane Developer Course](chapters/12-control-plane-course.md)。

完成一条路线以后再选择下一条。Welcome Wagon 的目标是让第一次真实行动足够安全、可验证，并且能被社区接住。
