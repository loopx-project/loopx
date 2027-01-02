# LoopX 查 bug 入门

[English](first-bugfix-loop.md)

用你已经在用的 Agent 修好一个小型购物车项目：先复现两个失败检查，通过 LoopX
修复代码，再检查补丁、完成本地提交。练习不需要远端仓库。

**先完成第 1–4 步。** 第 5–6 步是用于真实仓库的持续查错与重构扩展，跑通练习后再读。

已经在用 Codex `/goal`？给长任务加上 LoopX 前，先看[值得比较什么](#when-to-use-loopx)。

练习需要 Python 3.11+。使用 LoopX 还需要 Node.js 24.21.0+（24 LTS）、
LoopX，以及你已经在用的 Agent 宿主。练习测试只用 Python 标准库，不需要模型。

## 1. 准备一个可以丢弃的小项目

打开[练习项目](../../examples/bugfix-loop/README.md)，把 `cart.py` 和 `checks.py`
下载到 **LoopX 源码目录之外的新目录**。示例属于你正在阅读的仓库版本，旧版已安装
LoopX 不一定包含这些文件。普通使用无需克隆 LoopX 源码。

在终端进入这个目录，运行：

```bash
python3 checks.py
```

预期结果是 **6 项检查、2 项失败，退出码为 1**。这正是练习的起点。
如果报的是 Python 或导入错误，先修好环境，再让 Agent 修购物车逻辑。

需求很简单：金额使用整数分；空购物车费用为零；商品总价达到 10,000 分免运费；
其他非空购物车加 500 分运费；负价格必须拒绝，输入列表不能被修改。
初始代码在空购物车和刚好达到免运费门槛时有 bug。

例如，`[]` 应返回 `0`，初始代码却返回 `500`；`[6_000, 4_000]` 应返回
`10_000`，却返回 `10_500`。这两项失败是要修复的业务逻辑，不是 LoopX 安装失败。

初始化这个复制出来的项目，保存故意带错的起点：

```bash
git init -b main
printf '__pycache__/\n.loopx/\n' > .gitignore
git add cart.py checks.py .gitignore
git commit -s -m "demo: record intentionally failing cart exercise"
git switch -c codex/cart-bugfix
```

如果 Git 要求设置姓名、邮箱，配置你自己的提交身份后重试。起点提交故意保留失败
测试，修复提交则必须通过后面的检查。本地练习没有远端，不涉及 push 或合并。

## 2. 安装一次，选择当前真正使用的宿主

尚未安装时，先看[安装指南](installing-loopx.md)。普通 Python 包安装使用：

```bash
python3 -m pip install --upgrade loopx
loopx workflow-skills --install
loopx doctor
```

先处理 `doctor` 报出的 Python、Node.js 或 CLI 就绪问题。升级沿用同一个安装渠道，
不要为了绕过环境错误同时安装多个互相竞争的副本。若机器保留了旧版 `~/.codex/loopx`
与当前 `~/.loopx`，在此尚未接入的练习目录裸跑 `loopx doctor` 会提示
`local_state_route: conflict`；可先执行 `loopx --runtime-root ~/.loopx doctor`
核对当前运行时的 CLI 与 Node.js 就绪状态，迁移旧状态前再分别检查两个目录。

- **Codex App：** 把复制出来的项目设为工作目录，在项目对话里发送下面的 `$loopx`
  请求。App 使用 heartbeat automation 自动续跑。
- **Codex CLI：** 在练习项目目录运行 `codex`，在 Codex 内发送同一条 `$loopx`
  请求。CLI 使用当前会话可见的原生 `/goal` 续跑。
  OpenAI 文档注明 Goals 从 Codex 0.128.0 开始提供，先确认当前版本有 `/goal`。
- **Claude Code：** 打开同一目录，把 `$loopx` 换成已安装的 `/loopx` 命令技能。
  其他差异见[宿主选择表](newcomer-command-path.md#choose-the-loop-driver)。

在 Codex 中，用 `$loopx` 或 `/skills` → `loopx` 显式调用技能。LoopX 生成的入口关闭了隐式调用，单发普通任务文本不保证
启动 LoopX。找不到技能时，核对当前 Codex 进程使用的安装位置，包括 `CODEX_HOME`；
修好安装后若仍不可见，再重启 Codex。

## 3. 给 Agent 一个完整任务

把下面的内容粘贴到 **Agent 对话里**，工作目录保持为复制出来的练习项目：

```text
$loopx 修复当前购物车练习。先运行 python3 checks.py，按 cart.py 中的需求解释
失败原因，再修好空购物车和免运费门槛的 bug。保留已有 6 项检查、负价格拒绝和
输入列表不变的要求。只有发现缺失需求时才补回归，不要削弱测试来获得通过。
项目已经连接 LoopX 就复用；否则按当前实际宿主完成引导式初始化，注册自己的
Agent，写入有实际工作的 Todo。确认宿主的自动续跑已激活，不能只报告初始化完成。
遵守 LoopX 当前的额度和停止条件。修改后运行全部 6 项检查，展示实际 diff 和结果。
先保留未提交补丁，让我在第 4 步检查后提交。不要 push、新建远端仓库、合并或调用
额外的外部服务。全部需求验证后停止；若有阻塞，说明具体原因。
```

你应该看到一次失败复现、一份小补丁，以及最后的测试结果。6 项检查通过，且 diff
保留全部需求，练习就完成了。这一轮无需一直运行。

分清两个输入位置：`python3 checks.py` 和 Git 命令在**项目终端**运行，
`$loopx …` 请求发到 **Agent 对话**。Agent 的解释帮助理解原因，下一步仍要检查实际补丁。

### 确认它真的开始执行

让 Agent 说明当前 LoopX 目标、自己的 Agent、下一个 Todo，以及已经激活的宿主驱动。
**只生成初始化命令包，仍然是预览。**

Codex CLI 中输入 `/goal`，查看当前原生 Goal。如果尚未激活，让 Agent 给出准确的、
生成好的 `/goal <task_body>`，粘贴到同一个 CLI 会话。保留生成的 LoopX loader，
不要换成绕过 LoopX 检查的普通目标。需要恢复初始化时，在项目终端运行
`loopx codex-cli-bootstrap-message --project .`，把返回的初始化消息交给 Codex，
完成后再恢复修复任务。

Codex App 中确认对应的 heartbeat automation 已实际保存。若当前宿主没有 automation
操作能力，Agent 应明确报告缺少哪一步，不能说自动执行已经就绪。

两条路径都依赖宿主可用。安装 LoopX 不会让已经关闭的终端或不可用的 App 自动运行。

遇到问题时，按现象处理：

| 看到什么 | 下一步检查什么 |
| --- | --- |
| `doctor` 报 `local_state_route: conflict` | 机器同时存在 `~/.loopx` 与旧版 `~/.codex/loopx` 且当前目录尚未生成 `.loopx/registry.json`；先用 `loopx --runtime-root ~/.loopx doctor` 检查就绪状态，迁移前分别核对两个目录 |
| 找不到 `$loopx` | 在当前宿主使用的安装环境运行 `loopx workflow-skills --install`，必要时重启宿主 |
| 只有初始化命令包，没有修复 | 在同一宿主完成上述激活，再接着做原任务，不另建 Goal |
| Python 或导入错误 | 先修本机 Python 环境，再判断购物车逻辑 |
| Agent 说“完成了” | 按第 4 步自己运行检查、查看 diff，再接受修复 |

<a id="5-测试检查提交再进入评审"></a>

## 4. 测试、检查、提交，再进入评审

Agent 完成本地练习后，自己再运行：

```bash
python3 checks.py
git diff --check
git diff -- cart.py checks.py
git status --short
```

预期结果是 **6 项检查全部通过，退出码为 0**。确认修的是 `cart.py`，没有删除检查、
削弱预期或改变运费规则。`not prices` 和 `subtotal == 0` 都可能通过这 6 项检查。
提交前，再试一次只放了一件免费赠品的购物车。

```bash
python3 -c "from runpy import run_path; total = run_path('cart.py')['total_with_shipping']; print(total([]), total([0]))"
```

预期输出为 **`0 500`**。这两个例子里，只有空购物车免运费。如果看到 `0 0`，
检查修复是否把小计为零当成了列表为空。请 Agent 修正这一分支，再跑一遍
6 项检查和上面的例子。只记录实际运行过的检查结果。

如果愿意反馈首次运行到了哪一步，可用 `loopx first-run-report` 在本地生成公开
反馈链接。命令不会发送数据。提交前请检查表单，去掉日志、路径、凭据和私有项目信息。

然后只提交预期修复的文件，通常只有 `cart.py`：

```bash
git add cart.py
git diff --cached
git commit -s -m "fix: handle empty carts and free-shipping boundary"
git show --stat --oneline HEAD
```

如果确实增加了有价值的回归，也要先检查，再显式暂存 `checks.py`。不要把 `.loopx/`、
凭证、本地配置或 Agent 原始日志放进提交。到这里，本地 demo 已完成，不需要远端。

真实项目继续遵守仓库要求的测试与评审流程：核对正确的远端和目标分支，在已有授权
内推送工作分支，再创建说明实际原因、行为变化和测试结果的 PR，读回其 head 和检查
状态。本地 commit、推送分支、打开 PR、合并 PR 是不同结果。CI 或评审反馈可能带来
下一轮修复，创建 PR 本身不授予合并权限。

<a id="4-改成持续查-bug-的工作方式"></a>

## 5. 改成持续查 bug 的工作方式

完成小练习后，可以在真实项目使用下面的请求。把范围和测试命令替换成项目实际值：

```text
$loopx 持续检查 <我负责的模块或目录> 中可复现的 bug。先读仓库说明，确定相关
测试命令、工作范围和已有预算，在仓库要求的独立分支或 worktree 中工作。
每个真实问题依次完成：复现、失败回归测试、最小且完整的修复、相关测试与回归、
按仓库规则准备带 sign-off 的提交和可评审 PR。把结果与下一步写回既有 LoopX 工作。
没有新证据支持行动时，按 LoopX 调度等待，记录下一次有意义的触发条件，不重复
执行同样的空扫描。遵守当前额度和费用边界；如实报告环境失败和未解决的测试。
合并与发布留给我明确决定。
```

这里的“无限循环”，是允许有用且已授权的工作持续推进或恢复。每次修复仍有验收终点。
没有新问题时，监控按事件或计划等待；唤醒频率更高，不代表取得了更多进展。
初次只选一个模块、一个明确的测试命令，以及自己接受的费用边界。

暂停时，让 Agent 暂停这个 LoopX 目标及其对应驱动，并读回两者的实际状态。
CLI 可以先用 `/goal pause`，App 暂停对应 automation。暂停宿主驱动和暂停 LoopX
目标是两次不同的状态变化，不要靠删除项目状态停止循环。恢复时打开同一项目，明确
恢复同一个 Agent 的工作，读已有状态和上次证据，再激活当前宿主的驱动。

<a id="continuous-refactoring"></a>

## 6. 持续重构仓库，提升代码质量

同一套流程也能用于维护：例如重复规则已经出现分歧，模块依赖让局部修改牵动多个
位置，或关键逻辑难以独立验证。先从你负责的一个模块开始，说明当前维护困难，再
用前后对照和测试验证改进。可以给 Agent 这样的任务：

```text
$loopx 持续重构 <我负责的仓库或模块>，提升可维护性。先读仓库说明，复用已有
Goal、任务归属和待评审 PR，确认写入范围、测试命令、当前额度与停止条件。
根据真实代码和维护问题选择下一项重构，说明当前问题、预期收益和取舍；优先处理
重复规则、职责混杂或难以测试的边界。每次交付一个完整、可独立评审的改进，在仓库
要求的分支或 worktree 中实现。保留外部行为、公共 API、错误语义、配置兼容与权限/
隐私边界；需要改变这些契约时先说明，按既有流程处理，不混进普通重构。
运行相关测试与边界回归，展示前后结构、实际 diff 和验证结果，按仓库规则准备提交
与 PR。已有评审反馈回到原 PR 修正；将采用的反馈、结果和下一步写回原 Goal。
以维护问题是否得到解决判断质量，不以改名、格式调整、文件数或代码行数充当成果。
在当前授权和额度内，根据新证据继续下一项；依赖未满足时按既有调度等待。没有值得
继续的改进、额度用尽或达到停止条件时，说明结果并停止，不重复空扫描。不要合并或发布。
```

例如，两个导入入口复制了同一套字段校验，可以评估提取共享校验函数，同时保留
各入口原有的默认值、合法输入和错误行为。前后对照要说明规则如何从两处维护变成
一处，测试仍覆盖两条真实入口及错误输入；若新抽象反而让调用更绕，就不值得采用。
英文完整示例见
[长程编程任务指南](long-running-coding-agents.md#example-keep-improving-repository-quality)。

<a id="when-to-use-loopx"></a>

## 已经在用 Codex `/goal`，可以拿什么任务试 LoopX？

[OpenAI 官方指南](https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex)
说明，原生 Goal 已有线程内的持久状态、完成条件、预算和续跑控制。LoopX 增加的是
项目层的工作记录：已接受要求、Todo、归属、决定和证据，供已接入的会话与 Agent
共用。如第 2 步所述，它在 Codex CLI 中仍用原生 `/goal` 驱动续跑。可以从一个
Agent 开始；增加宿主或 Agent 需要各自接入。要检查的是，留下的工作记录有没有
真正影响后续行动。

选一个确实需要检查这种连续性的任务：

| 任务 | 中途发生的具体变化 | 验收前看什么 |
| --- | --- | --- |
| 持续检查并修复一个模块的 bug | 修了几轮后，你补充一条兼容要求 | 既有 LoopX Goal 留下新要求、仍有效的旧要求和证据，下一次修复实际遵守它们 |
| 持续处理 PR 评审队列 | PR 换了 head，或其中一次合并需要你决定 | 结论对应实际评审版本；只等待受影响的合并，其它已授权的独立评审仍可继续 |
| 看护一项长程研究 | 实验失败，或新证据挑战了当前方向 | 失败和未知结果仍可查；Agent 说明为什么换方向或继续，并记录后续成果与成本 |

如果已经启用第 5 步的持续任务，可以在**同一个 Goal**里接着说：

```text
后面的修复都先留着补丁，等我 review 后再提交。
其它已接受的要求和已有结果保留。继续前，说明这条修订留在了哪里，
下一步具体改了什么。
```

接着检查保留的工作状态和下一份实际补丁。回复“收到”或勾选 Todo，都不能说明
修订已被执行；你也不应该需要自己再维护一份目标文档。

作者[公开报告的用法](https://x.com/huangruiteng/status/2118539848235803121)包括研究看护、
PR 评审、产品迭代和持续重构。这些是使用场景，不是受控性能对照。如果现有 Goal
工作流已经能交付你需要的结果，可以继续沿用。LoopX 的状态维护、验证与续跑也有
成本；这个小练习不能证明它比原生 Goal 效果更好或效率更高。

## 准备成本、持续费用与适用范围

复制练习只需两个文件和 Python 标准库。LoopX 另外需要一次 CLI/技能安装和宿主激活。
升级后检查当前宿主仍能找到技能、激活驱动；不同 Codex profile 可能使用不同安装目录。

6 项本地检查不调用模型或付费服务。Agent 修复会消耗宿主的模型额度和本机测试资源。
周期自动执行还会带来唤醒与检查工作，具体成本取决于频率、上下文、重试和提供商计费。
本教程不承诺固定价格或节省比例，继续采用 LoopX 的额度和调度，不另写 shell
`while true` 循环。

示例从红到绿，只验证这份购物车逻辑；进一步操作见[长程编程任务指南](long-running-coding-agents.md)。
Codex 原生 Goal 行为见 [OpenAI 官方指南](https://developers.openai.com/cookbook/examples/codex/using_goals_in_codex)。
