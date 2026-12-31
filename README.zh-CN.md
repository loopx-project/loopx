<div align="center">

<h1 align="center">LoopX 2.0</h1>

<a href="https://trendshift.io/repositories/102379"><img src="https://trendshift.io/api/badge/repositories/102379" alt="LoopX — GitHub Trending #1，由 Trendshift 记录" width="220" height="48"></a>

**从一个目标开始，让长程 Agent 工作可验证。**

在 **[LoopX Workbench](#用-workbench-跟进一个目标)**（*实验性 / Experimental*）里，你可以同时跟进 Codex、Claude Code 等多个 Agent 的工作。打开目标，查看最新进展，确认待审批的操作，核对交付报告里的证据。<br>
<sub>面向 7×24 常驻在线 Agent 的开源、Harness 中立控制面——连接 Codex、Claude Code、DeepSeek Harness 等运行时，从个人本地 SQLite 平滑延伸到多 Agent 团队协作。</sub>

[![Release](https://img.shields.io/github/v/release/loopx-project/loopx?color=brightgreen)](https://github.com/loopx-project/loopx/releases/latest) [![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE) [![TypeScript core](https://img.shields.io/badge/core-TypeScript-3178C6?logo=typescript&logoColor=white)](docs/architecture/rfcs/typescript-control-plane-migration-v0.zh-CN.md) [![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

[![Local first](https://img.shields.io/badge/control--plane-local--first-brightgreen.svg)](docs/public-private-boundary.md) [![Loop Agents](https://img.shields.io/badge/status-loop%20agents%20supported-brightgreen.svg)](docs/product/release-readiness.md) [![GitHub contributors](https://img.shields.io/github/contributors-anon/loopx-project/loopx?color=blue)](https://github.com/loopx-project/loopx/graphs/contributors) [![Discord](https://img.shields.io/badge/Discord-Join-5865F2?logo=discord&logoColor=white)](https://discord.gg/XmGgQyCFZd) [![Listed on dsh-plugin.org](https://dsh-plugin.org/badges/listed.svg)](https://dsh-plugin.org/plugins/loopx-project/loopx)

[快速上手](#快速开始) · [为什么需要 LoopX](#为什么需要-loopx) · [7×24 常驻架构](#always-on-agents) · [看看实际使用](#看看-loopx-如何工作) · [证据与案例](#证据) · [参与贡献](#贡献) · [官网](https://loopx-project.github.io/loopx/) · [文档](https://loopx-project.github.io/loopx/docs/) · [博客](https://loopx-project.github.io/loopx/blog/) · [English](README.md) · [日本語](README.ja.md)

</div>

https://github.com/user-attachments/assets/eeb95ecd-6e5b-43d7-a8aa-b3d1b4449423

<p align="center"><sub><b>60 秒看懂 LoopX</b>：一句话设定长程目标，跨 Codex、Claude Code、Gemini 与 DeepSeek 分工协作、未过校验自动重规划、关键决策人类拍板、首读上下文压至 3% 跨会话续跑 200+ 小时（社区贡献者 <a href="https://x.com/lemomo_ai">@lemomo_ai</a> 制作 · <a href="#看看-loopx-如何工作">更多实录演示见下文</a>）。</sub></p>

---

<a id="快速开始"></a>

## 从一个目标开始

**已安装桌面版？** 打开 **LoopX.app**，默认进入处于实验性阶段（*Experimental*）的 [Workbench](docs/guides/getting-started.md#open-workbench)。选择已有目标，打开主对话，就能查看 Agent 最近做了什么，或补充一条要求。[查看示例](#用-workbench-跟进一个目标)

**用已有 Agent 开始。** 安装 LoopX 和技能需要 Python 3.11+ 和 Node.js 24.21.0+（Node.js 24 LTS）。

```bash
python3 -m pip install --upgrade loopx && loopx workflow-skills --install
```

[其他安装方式与升级说明](docs/guides/installing-loopx.md)

重启 Agent 宿主，打开项目，再发送一个自然语言目标：

```text
$loopx 优化这个项目最慢的流程，对比方案并验证性能提升
```

Claude Code 使用 `/loopx <复杂任务>`，其他运行时见[宿主接入](#从你已经在用的-agent-启动)。也可以[跟着教程试一次](#试用-loopx)。

**从命令行打开 Workbench（Experimental）。** LoopX Workbench 当前处于 **experimental（实验性）** 阶段，仍在快速迭代，部分交互与多宿主衔接还存在已知问题；追求稳定工作流时可直接通过 CLI 与原有 Agent 宿主使用 LoopX。在 macOS 或 Linux 上通过 pip 安装 LoopX 后，先用 `--no-service` [单独安装 Workbench](apps/workbench/docs/install-agent.md#用-loopx-cli-管理-workbench)。运行 `loopx workbench start --with-core`，打开命令输出的私密登录链接，选择刚才的目标。

**谁来继续执行？** 两种方式都可以在 Workbench 里跟进，也可以只用原来的 Agent 或命令行。

| 你想怎么工作 | 选择哪种方式 |
| --- | --- |
| 保留正在使用的会话和上下文 | **挂接式 Attached · LoopX Quota**。原宿主负责续跑，插件或心跳在继续前用 `loopx quota should-run` 检查本轮能否执行。[挂接已有会话](docs/integrations/attached-agent-session-broker.md) |
| 交给 LoopX 启动和监督执行 | **受管式 Managed · LoopX Turn**。LoopX 调用已配置的运行时，核验结果并记录本轮结论。[试跑一轮](docs/product/runtimes/codex-cli/loopx-turn-codex-cli-quickstart.md) |

两种方式共用同一套目标、待办、额度规则和证据。打开工作台不会改变会话归属。本机 Codex App 或 Antigravity 会话已在 Core 明确绑定且空闲时，可从会话旁的更多操作中选择[交接给 LoopX 托管](apps/workbench/docs/install-agent.md#将已挂接的-agent-交给-loopx-托管)。

## 📰 最新动态

<!-- Curate major product/architecture releases, research findings, consequential
     engineering lessons and substantive community milestones. Each needs a public
     source and a distinct reader takeaway; version bumps or PR merges alone are
     not news. Keep both languages aligned, newest first, using verified publication
     dates (UTC). -->

- **2026-12-21 · [用 LoopX 2.4.4 交接未完成的工作](https://github.com/loopx-project/loopx/releases/tag/v2.4.4)** — 回归测试跑到一半，模型额度用完了？在 Workbench 打开这名成员，核对接手方的待办和权限，换个执行器，再回到同一目标查看下一轮结果。[查看交接步骤](docs/product/releases/v2.4.4.md#agent-handoff-1)
- **2026-12-15 · 🖥️ LoopX Workbench（Experimental）** — 在这个处于实验性阶段的开源工作台里，集中管理多个 Agent 的对话、待办和审批。你可以在目标主对话里补充要求、审阅 Agent 提议的操作，再从待办查看交付报告。[打开托管会话](https://github.com/loopx-project/loopx/pull/11386)就能看到最新消息，[切换执行器](https://github.com/loopx-project/loopx/pull/11383)时也能保留草稿。[CLI 用户单独安装](docs/product/releases/v2.4.3.md#安装与升级) · [启动 Workbench](apps/workbench/README.md#统一启动命令) · [2.4.2](https://github.com/loopx-project/loopx/releases/tag/v2.4.2) → [2.4.3](https://github.com/loopx-project/loopx/releases/tag/v2.4.3)
- **2026-12-07 · 🌳 [用 Verify Tree 把用户目标和验收测试连起来](docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-06-unified-ts-tree-and-domain-pack-architecture.zh-CN.md)** — 如果额度已扣，但回执丢了，重试会再扣一次吗？[看这条测试](https://github.com/loopx-project/loopx/blob/c995763a0876e1a33d8169069a21b89535b38a7c/tests/verify_tree/test_nextgen_quota_settlement_tree.py#L631-L650)如何重发同一请求，验证同一轮只扣一次额度。
- **2026-11-01 · 📘 [面向 7×24 Agent 的渐进式上下文交付](https://loopx-project.github.io/loopx/blog/zh/context-delivery/)** — 受 Compaction 周期约束的结构化差分与按需视图在 213 次模型唤醒中将单层渐进载荷降至原文 `32.5%`，112 次同周期续跑的叠加首读入口降至 `3.0%` 正文 / `5.0%` 含封装，同时保留压缩失配时原子回切完整基线的能力。
- **2026-10-25 · 🤝 [长程 Agent 研究：欢迎学术与企业合作者](https://loopx-project.github.io/loopx/blog/zh/edgebench-feedback-and-memory/)** — 探索**等预算下的长期效果突破**：围绕 EdgeBench 和真实长程任务，研究反馈、重规划与可复现评测，同时核对效果与完整成本。欢迎学术与企业团队合作。[交流合作](https://github.com/loopx-project/loopx/discussions)。
- **2026-10-20 · 🚀 [LoopX 2.0](https://github.com/loopx-project/loopx/releases/tag/v2.0.0)** — 共享 TypeScript 控制面与长程研究工作台。[迁移指南](docs/product/releases/v2.0.0.md#中文指南) · [重构历程](https://loopx-project.github.io/loopx/blog/zh/typescript-control-plane-refactor/)。
- **2026-10-14 · 🤖 [Agentic Software](https://loopx-project.github.io/loopx/blog/zh/semantic-software-development/)** — 连接目标、证据、人的反馈与工程交付。
- **2026-10-02 · 🧠 [长程自举与 RSI](https://loopx-project.github.io/loopx/blog/zh/long-horizon-rsi/)** — 回顾用 LoopX 开发 LoopX 的四个月公开历史，讨论长程连续性如何支撑系统级自我改进。
- **2026-09-18 · 🧪 [LoopX × LHTB](https://loopx-project.github.io/loopx/benchmarks/lhtb/?lang=zh)** — 46 个长程任务、同一模型的对照研究，为**“计算换效果”提供实证支持**：LoopX Heartbeat 平均 Reward 较 Plain Codex 提升 17.3%、较原生 Goal 提升 10.6%。预算不同，方法与适用边界公开。
- **2026-09-06 · 🎉 [LoopX 1.0](https://github.com/loopx-project/loopx/releases/tag/v1.0.0)** — 个人 Agent 工作区：跨会话跟进 Agent 工作、处理待决事项、核对交付结果。[工作区指南](https://github.com/loopx-project/loopx/blob/v1.0.0/docs/guides/personal-workspace-user-guide.md)。
- **2026-08-02 · ⏱️ [200+ 小时长程轨迹在 X 公开分享](https://x.com/huangruiteng/status/2083904257494024425)** — 早期 owner-run 案例跨越 200+ 小时自然时长，展示执行、等待、人工决策与恢复的衔接，并在 X 获得广泛传播。[轨迹与边界](#开源-issue-fix)。

[全部发布记录](https://github.com/loopx-project/loopx/releases)

## 为什么需要 LoopX

昨天让 Agent 优化测试，今天回来看到一句“已完成”。它改了哪里？测试还覆盖原来的场景吗？究竟快了多少？[在 Workbench 里核对这次交付](#用-workbench-跟进一个目标)。

一个 Agent 可以在单次会话里完成任务。长程工作更难：目标会变化，用户决策会出现，
证据会过期，多个 Agent 会交接。定时器能让任务继续运行，却不能保证仍在做有用的工作。

- **接着做，不必重头交代。** 目标、已接受要求、决策与证据跨会话、跨重启保留。
- **[分工协作，责任始终清楚。](https://loopx-project.github.io/loopx/blog/zh/agent-facing-kanban/#walkthrough)** 串起委派、依赖产物、独立评审与结果返回，保留每个 Agent 的工作归属。
- **看成果和依据，而不只看活动。** 检查交付物、支持与反驳证据、成本，以及下一步决策。

模型与工具由你的 Agent 运行时提供。LoopX 的语义控制面跨会话、跨运行时保留目标、
验收条件、决策、分工与证据，支撑工程、研究与运营中的持续协作。Agent 与人据此
重新判断下一步；受保护操作仍须遵守人类授权。

<a id="学习-loopx"></a>

| 你想做什么 | 从这里开始 |
| --- | --- |
| 让编程或研究 Agent 跨会话持续干活 | [安装并开始](#快速开始) |
| 在一个入口管理个人项目、定时任务与待决事项 | [个人 Agent 工作区](#认识个人-agent-工作区) |
| 不从零手搓基础设施，直接搭建 7×24 常驻在线 Agent | [7×24 常驻 Agent 控制面](#always-on-agents) |
| 让多个 Agent 分工协作，交付可验收的结果 | [Agent 协作指南](docs/product/use-cases/cross-runtime/README.md#中文指南) |

LoopX 把长期控制状态留在同一层紧凑状态里：

<picture>
  <source media="(max-width: 640px)" srcset="docs/assets/harness-neutral.zh.mobile.svg">
  <img src="docs/assets/harness-neutral.zh.svg" alt="Harness 执行每一轮，LoopX 延续整份工作。" width="1200">
</picture>

Agent runtime 负责执行，LoopX 负责治理跨运行延续的控制状态，让工程、
研究、discovery 和运营 Loop 能持续推进。

<picture>
  <source media="(max-width: 640px)" srcset="docs/assets/control-plane-board.zh.mobile.svg">
  <img src="docs/assets/control-plane-board.zh.svg" alt="一轮工作是受约束的状态迁移，不是定时器。" width="1200">
</picture>

<details>
<summary>控制面如何工作，适合哪些场景</summary>

一个形象化理解是：LoopX 是
**[面向长程 Agent 的可执行看板](docs/development/control-plane-course/00-concept-primer.md)**。
卡片带有稳定身份、权限、证据和 continuation；移动卡片要经过 claim、gate、
monitor、validate、writeback 等 typed operator。看板是 projection，LoopX state
才是事实源。

注册 agent 彼此平级。todo claim、lease、任务边界、能力门和 typed continuation
共同决定下一步谁执行，不需要一个长期拥有全局权限的 leader agent。

LoopX 适合：

- 多天或多周的工程、研究、benchmark、实验目标；
- 需要跨轮保留 scope、证据和 review 状态的 issue / PR Loop；
- recurring heartbeat 或 monitor-style agent 工作；
- 带 owner、安全、发布或私有数据 gate 的项目；
- 需要 ownership、lease 和 handoff 的平级 agent team；
- 需要把进展、阻塞和反馈入口清晰呈现给非技术用户的创作、研究或运营工作。

LoopX 不是生产自动化控制器。危险权限、生产写入、公开发布和最终 ownership
仍由人类负责。

</details>

<a id="always-on-agents"></a>

### 搭建 7×24 常驻在线 Agent：无需从零手搓 5 大底层组件

[Anthropic 在《Building always-on agents》中指出](https://claude.com/resources/articles/building-always-on-agents)，真正能长期稳定运行的常驻 Agent 大部分时间其实在**零 Token 休眠**，只在事件到来时被唤醒执行一轮有界工作，围绕 **Event Inbox、Timers、Memory、Permissions、Outbox** 五个底层原语运转。现实工程中，团队常常为每个宿主机重复手搓 cron 脚本、JSON 队列、Prompt 压缩和临时审批检查，运行几周后还是会在状态过期、重复写入或消息刷屏中翻车。

LoopX 把这套**开源、Harness 中立**的控制面直接做成可运行基础设施，让 Codex CLI、Claude Code、DeepSeek Harness 或自研运行时共享持久状态与人工决策门：

| 常驻 Agent 原语 | LoopX 对应控制面子系统 | 解决跨周运行中的哪类故障 |
| --- | --- | --- |
| **Event Inbox（事件收件箱）** | Single-flight **Goal / Todo / Hard Lease** 队列、异步对话收件箱，以及飞书 / GitHub 事件监听 | 多 Worker 并发踩踏同一份仓库状态；运行中途用户消息丢失 |
| **Timers（定时与唤醒）** | **Guarded Heartbeat** 与安全周期预设（`daily-triage`、`changelog-draft`、`pr-watch`，可用 `loopx preset list` 只读查看） | 盲目 cron 在零增量或人门尚未批准时反复唤醒模型白烧 Token |
| **Memory（记忆与压缩恢复）** | [`Decision Context`](loopx/capabilities/decision_context/README.md) 来源追踪、受 Compaction 周期约束的 **Progressive + Delta** [`context_delivery`](https://loopx-project.github.io/loopx/blog/zh/context-delivery/)（213 次唤醒中单层渐进降至原文 `32.5%`，112 次同周期续跑首读降至原文 `3.0% / 5.0%`），以及可选 [`Reward Memory`](loopx/capabilities/reward_memory/README.md) | 数据源过期却一路亮绿灯；上下文压缩后全量重放或差分悬空 |
| **Permissions（权限与延后批准）** | 显式 **Owner / 安全 / 公开发布 / 私有数据 Gate**、隔离 Worktree 与可评审交付交接 | 定时任务在无人确认时私自对外发布、强行合并或越界读写 |
| **Outbox（低噪成果回传）** | 本地工作区与飞书共享同一份 Goal / 决策 / 证据视图，仅在真正完成、阻塞或待决时打扰人类 | 碎片化终端日志与各端高频无效推送，避免人肉盯盘 |

**个人开发者本地运行 → 工程团队与组织级扩展，同一套协议无缝衔接：**

| 使用形态 | LoopX 运行方式 | 权威存储、协作与治理形态 |
| --- | --- | --- |
| **个人开发者 & 本地 Agent** | `python3 -m pip install --upgrade loopx` 零外部依赖直接运行，接入已有 CLI / 桌面端 | 默认本地权威 **SQLite** + hard lease（兼顾既有 File 配置），跨重启、跨压缩保留现场且闲置零 Token |
| **工程团队 & 组织级扩展** | 多 Agent 认领 Todo、基于同一 Goal 经工作区 / GitHub / 飞书协同交付与互审（[三 Agent 协作示例](examples/collaboration-delivery/README.md)） | 保留各自责任边界与人工审批门；本地 **File**/**SQLite** 权威及出站 HTTPS **RemoteAuthority** 客户端契约（[协议契约](loopx/control_plane/coordination/remote_authority_contract.ts)）在 `loopx` 中保持 Apache-2.0 开源，服务端 PostgreSQL 权威、分布式协调与多租户组织治理（RBAC、SSO、配额与签名审计）承载于 `loopx-project/loopx-cloud`（见[许可证边界](docs/project/licensing.md#open-core-and-commercial-boundaries)与[组织治理路线图](docs/product/roadmaps/saas-opportunity-assessment.zh-CN.md)） |

## 看看 LoopX 如何工作

### 用 Workbench 跟进一个目标

> **实验性阶段说明（Experimental）**：[LoopX Workbench](apps/workbench/README.md) 当前处于 **experimental（实验性）** 阶段，仍在密集迭代，部分会话衔接与界面交互尚存在问题。打开或关闭 Workbench 不会改动 LoopX Core 的权威状态或原有 Agent 会话，你随时可以切回 CLI 或原宿主继续工作；遇到问题欢迎提交 [Issue](https://github.com/loopx-project/loopx/issues)。

假设你让 Agent 给项目提速，它发现最耗时的是跑测试。你可以在 [Workbench](apps/workbench/README.md) 里这样跟进：

1. **补充要求。** 在目标主对话里写下“保留全部测试用例，用同一台机器对比修改前后的耗时”。
2. **审阅方案。** 查看 Agent 的执行步骤。如果有操作需要批准，先检查它打算改什么，再决定是否同意。
3. **核对交付。** 打开这条待办的交付报告，检查测试结果和前后耗时。如果只有优化后的数字，就在原对话里要求补测原版本。

### [启动与管理 Workbench](apps/workbench/README.md#统一启动命令)

`loopx workbench` 命令需要 macOS 或 Linux 和 Node.js 24.21.0+。
本机有 npm 时，`scripts/install-local.sh` 会在安装 CLI 时一并构建工作台。
如果用 pip 安装了 LoopX，请先用 `--no-service` [单独安装工作台](apps/workbench/docs/install-agent.md#用-loopx-cli-管理-workbench)。

要打开 Goal，运行 `loopx workbench start --with-core`，打开命令输出的私密登录链接。
工作台会复用已运行的 Core，也可以自行启动一个。只启动工作台用 `loopx workbench start`。
用 `loopx workbench status` 检查连接。等 Agent 空闲后，运行 `loopx workbench stop`
可以保留历史，并且只关闭由这个工作台启动的 Core。

用 `loopx workbench start --autostart` 开启登录自启，用
`loopx workbench stop --disable-autostart` 取消。

<a id="research-workbench"></a>

### 让研究接得下去

<a href="https://github.com/user-attachments/assets/543af0b1-c3d4-4cfb-aedd-a68563a20601"><img src="docs/assets/personal-workspace/research-workbench-hero.zh-CN.webp" alt="LoopX 2.0，面向企业、研究机构与超级个体的长程研究工作台；应用画框内保留真实研究历史与来源范围，状态条按原计数校正比例" width="960"></a><br>
<sub><a href="https://github.com/user-attachments/assets/543af0b1-c3d4-4cfb-aedd-a68563a20601">观看研究工作台影片 · 86秒</a> · <a href="docs/assets/personal-workspace/loopx-research-films.zh-CN.md">双语文字稿、字幕与来源</a>。App 实录、合成示例与机制示意分别标注。</sub>

打开 Goal 查看任务归属、Agent 与已记录的 Explore 历史。通过 **深度分析 / Deep analysis**
检查已登记轨迹的引用、原生结果读回，以及单独测量的成本。研究页还可展示有来源的
[人工注意力投入](docs/reference/trajectory-assessment.md#human-attention-in-research-optional)，
包括介入次数、时间覆盖和可核查的优化点。Agent 准备来源；
打开页面、刷新和读取结果不会启动模型，执行分析需要显式操作及已配置的宿主和账号。

保留支持、反驳与未知，核对新证据为什么改变了路线，或为什么值得继续，再进入下一轮。

### 认识个人 Agent 工作区

把长程目标收进同一个 local-first 工作区。Goal、待关注事项、对话、任务、
文件、定时计划与恢复状态跨天数、跨重启、跨 harness 保持持久。重新打开项目时，
可以检查上一轮的状态与证据，再继续下一项允许执行的工作。

新建默认 Codex Goal 时，先核对任务和工作区权限，再确认**创建 Goal 并开始首轮**。
原任务在独立检查和额度就绪后沿原对话继续执行，普通消息保持只读。
等待、结果核对和恢复见[工作区指南](docs/guides/personal-workspace-user-guide.md#在原对话执行已检查的任务--run-the-checked-original-task)。

LoopX 将这些长程控制状态汇入 Personal Workspace。你可以在一个页面中：

- 看清哪些事项正在等你、执行中、观察中、已安排或已停止；
- 配置 Goal 的 Capability，区分机器默认值与 Goal 覆盖，预览变更后再应用；
- 从关联的飞书会话进行实时 steering、消息排队或异步收件，不丢失 Goal/Agent/Session 路由；
- 查看交付文件、周期报告与关联证据；
- 在 Codex、Claude Code、direct-model 等已注册 Agent 会话之间延续工作，
  不丢失 Goal 状态与证据；
- 通过 typed preview、显式确认与 receipt 审阅受保护变更；浏览器只负责投影，
  LoopX state 始终是权威事实源。

`loopx dashboard` 已弃用并默认引导使用 `loopx workbench start --with-core`（仅在临时应急回退时显式传入 `--legacy`）。也可从
[最新 Release](https://github.com/loopx-project/loopx/releases/latest) 下载桌面预览版，
复用同一组 loopback 服务与 Goal 状态。Apple Silicon macOS 支持签名 App 更新，
将桌面壳与内置运行时配套升级，并提供修复与恢复入口；需要 Python 3.11+，
App 为 ad-hoc 签名，尚未 notarize。Windows 预览版需单独安装 CLI。
使用 NSIS 安装的桌面应用可在 main 通道接收签名更新。stable 通道和 MSI 安装版需手动更新。
Windows 暂不支持应用内回滚和修复。安装程序未使用 Authenticode 签名，系统可能显示 SmartScreen 提示。
[桌面安装、更新与源码开发指南](apps/desktop/loopx-control-plane/README.md)。

<img src="docs/assets/personal-workspace/capability-1.0.webp" alt="工作区实录：配置子任务数量上限与允许的职责范围" width="960">

<details>
<summary>能力设置与可复现工作区场景</summary>

在源码 checkout 中运行 `python -m demo.workspace serve`，可探索社区活动、家庭能源比较
和社区网站发布三个复杂项目；每个项目有四个工作角色、18 项任务、两项决策与两项观察。
上图来自这份可复现工作区。[场景与回放说明](demo/workspace/README.md)。

</details>

[观看 32 秒完整演示](docs/assets/personal-workspace/loopx-dashboard-launch.mp4)
· [阅读工作区指南](docs/guides/personal-workspace-user-guide.md)
· [开始五分钟体验](docs/guides/personal-workspace-trial-guide.md)

## 试用 LoopX

选一个能检查实际成果的教程：

| 从哪里开始 | 你会完成什么 |
| --- | --- |
| [查 bug 入门教程](docs/guides/first-bugfix-loop.zh-CN.md) | 在小型 Python 项目中复现两个 bug，让 Agent 修复，再检查测试和补丁。 |
| [长程编程任务指南（English）](docs/guides/long-running-coding-agents.md) | 修复 issue 或持续改进自己的仓库，保留评审、证据和跨会话恢复。 |
| [图文工作区手册](docs/guides/personal-workspace-user-guide.md) | 跟着截图在 App 中管理项目、对话、任务和交付结果。 |

### 从你已经在用的 Agent 启动

完成上面的[快速上手](#快速开始)后，在打开了你项目的会话里使用对应入口：

| 宿主 | 启动并确认续跑 |
| --- | --- |
| Codex App | `$loopx <复杂任务>`；确认 [heartbeat 自动化已保存](docs/guides/first-bugfix-loop.zh-CN.md#确认它真的开始执行)。 |
| Codex CLI | `$loopx <复杂任务>`；在同一会话中激活生成的[原生 `/goal`](docs/product/runtimes/codex-cli/codex-cli-packaged-install.md#current-user-path)。 |
| Claude Code | `/loopx <复杂任务>`；按 [loop driver 接入说明](docs/guides/newcomer-command-path.md#choose-the-loop-driver)设置周期性续跑。 |
| DeepSeek Harness | 安装 [DSH 原生 Plugin](packages/dsh-loopx-plugin/README.md)，在技能选择器中选 `loopx`，然后直接描述任务 |

LoopX 会复用项目已有状态或连接项目，把工作规划成 Todo，并引导宿主激活。
让 Agent 回报当前 Goal、下一条 Todo 和实际续跑机制；生成 setup packet 不等于循环已经启动。
持续工作需要宿主保持可用。`loopx status` 显示目标、等你处理的决策和下一条 Todo；
`loopx doctor` 诊断安装。

原生 Windows、`pipx`、升级、回滚与卸载见[安装指南](docs/guides/installing-loopx.md)。

**从 1.x 升级？** 继续既有 Goal 前，先读 [2.0 迁移与恢复指南](docs/product/releases/v2.0.0.md#中文指南)。

<details>
<summary><b>其他宿主、Loop driver 与自有 runner</b></summary>

| Host | 推荐入口 | Loop driver |
| --- | --- | --- |
| Codex App | 在打开了项目的对话里用 `$loopx <复杂任务>`，或从 `/skills` 选 `loopx`。 | Codex App heartbeat；cadence 跟随 `quota should-run.scheduler_hint` |
| Codex App over SSH | `loopx agent-onboard --agent-type codex-app-ssh --project .` | 返回的可见 `/goal <task_body>` |
| Codex CLI | 在项目里启动 `codex`，然后用 `$loopx <复杂任务>` 或 `/skills`。 | 可见 `/goal <task_body>`；默认不走隐藏 headless 执行 |
| Claude Code | 安装 opt-in adapter，然后运行 `/loopx <任务>`，再运行 `/loop`。 | 由 LoopX gate 的原生 Claude Code `/loop` |
| KunlunCode | 运行 `loopx-kunluncode connect --project . --goal-id <goal-id> --agent-id <registered-agent-id>`，添加一条有边界的 todo，再运行 `loopx-kunluncode run --project .`。 | 经 app-server 驱动原生 Goal Pro；只有 strict verification 通过后，LoopX 才写回完成与 quota |
| OpenCode | 安装静态 command facade；recurring goal 显式 opt in `--with-goal-bridge`。 | OpenCode command facade 与显式 goal bridge |
| Pi | 用 `loopx slash-commands --install --surface pi` 安装 opt-in goal extension，然后在受信任的 Pi 会话里用 `/loopx <任务>`。 | 由 LoopX quota gate 的可见 Pi goal extension（`loopx_goal_activate` + `agent_settled` 续跑） |
| ZCode | 用 `loopx slash-commands --install --surface zcode` 安装 skill facade，然后在项目里的 ZCode 会话中调用 `$loopx` skill（或 `/loopx <复杂任务>`）。 | ZCode 会话自身的 turn loop；每次续跑都从 `quota should-run` 进入 |
| Antigravity CLI（agy） | 用 `loopx slash-commands --install --surface agy` 安装 skill facade，然后在项目里的 `agy` 会话中调用 `loopx` skill（或 `/loopx <复杂任务>`）。 | 会话原生 `/goal` 循环（审计至 `<!-- GOAL_COMPLETE -->`）加 `schedule` 自唤醒，随会话存活；facade 指示每次 turn/唤醒都先过 `quota should-run`——advisory 节流，非宿主强制 gate |
| Kiro CLI | 用 `loopx slash-commands --install --surface kiro-cli` 安装 skill facade，然后在项目里的 `kiro-cli` 会话中执行 `/loopx <复杂任务>`。 | 会话原生 `/goal --max <N> <任务> Done when: <验收条件>` 循环，验收条件写入目标语句本身（宿主由该语句推导验收标准），由宿主自己的迭代预算兜底（默认 5），并通过内置 `goal` 完成契约收口；facade 指示每次 turn 与迭代都先过 `quota should-run`——advisory 节流，非宿主强制 gate |
| DeepSeek Harness（dsh） | 安装 [DSH 原生 Plugin](packages/dsh-loopx-plugin/README.md)，在技能选择器中点 `loopx`，然后直接描述任务；[dsh goal-mode adapter](loopx/hosts/dsh/README.md) 继续支持 headless turn。 | 原生同会话续跑与 GoalBar，或 headless dsh 工作段；两条路径都遵守 LoopX authority |
| Cursor、shell、自有 runner | `loopx start-goal --guided --project . --goal-text "<任务>"`，或由你的 runner 调用 LoopX。 | 你的 shell、scheduler 或 runner |

可直接粘贴的完整 setup message、host-specific 路由和故障恢复见
[Getting Started](docs/guides/getting-started.md)。Host 集成还可以查看
[Codex App host command registry](docs/reference/protocols/codex-app-host-command-registry-v0.md)、
[Codex CLI packaged install](docs/product/runtimes/codex-cli/codex-cli-packaged-install.md)和
[Claude Code adapter](loopx/hosts/claude_goal_mode/README.md)、
[KunlunCode 原生 Goal adapter](docs/guides/kunluncode-adapter.zh-CN.md)、
[Kiro CLI goal-mode adapter](loopx/hosts/kiro_cli/README.md)，以及
[DeepSeek Harness turn adapter](loopx/hosts/dsh/README.md)。

可查看 [60 秒 DSH × LoopX Replan 真实录屏和可复现
fixture](docs/showcases/cases/dsh-loopx-replan-demo.md)：安装 Plugin、选择一个
skill、加入新的关键约束，并检查完整保留的决策证据链。

自有 runner 请先看
[最小自定义 Runtime 示例](docs/guides/minimal-custom-runtime-example.zh-CN.md)
（`python3 examples/custom-runtime-minimal-cli-turn-smoke.py`），再读完整的
[把 LoopX 嵌入你的 Agent Runner](docs/guides/custom-agent-runner-integration.zh-CN.md)
与 [Worker Bridge Install Contract](docs/integrations/worker-bridge-install-contract.md)。
核心 tick 很小：

```text
loopx quota should-run      # 当前注册 agent 是否应该执行？
loopx todo claim            # 谁拥有这个 slice？
loopx todo update           # 发生了什么？
loopx refresh-state         # 下一轮应该看到什么？
loopx quota spend-slot      # 为完成并验证的 slice 记账
```

Clone 安装只面向需要 live canary wrapper 的贡献者：

```bash
git clone https://github.com/loopx-project/loopx ~/loopx
~/loopx/scripts/install-local.sh
loopx doctor
```

</details>

### 首次运行反馈

如果 LoopX 帮你跑通了第一个任务，欢迎用一分钟提交一条公开反馈（可选，无任何
遥测；不要粘贴日志、路径、凭据、内部项目名或 goal 内容）：

- [首次运行反馈](https://github.com/loopx-project/loopx/issues/new?template=first_run.yml)
- [长程使用案例](https://github.com/loopx-project/loopx/issues/new?template=usage_story.yml)

`loopx first-run-report` 会在本地打印同样的预填链接，不会发送任何数据。

基础使用统计在首次显著告知后默认开启：每日随机 ID 心跳用于平台支持与持续使用分析，
另行发送不带 ID 的 CLI 汇总，不采集内容。可在设置 → 能力中心，或通过
`loopx usage-ping disable` / `LOOPX_USAGE_PING=0` 统一关闭；
`loopx usage-ping status` 可预览数据。详见[基础使用统计](docs/reference/usage-ping.zh-CN.md)。

<a id="看几个例子"></a>

## 证据

<a id="lhtb-results"></a>

### LHTB：同一模型，更高的平均 Reward

**46 个相同任务上，LoopX 1.0.3 Heartbeat 平均 Reward 达到 0.4948：**
较 **Plain Codex 提升 17.3%**，较**原生 Codex Goal 提升 10.6%**。
三者均使用 GPT-5.6 Sol、max 推理档位，关闭 Web Search。
[Long-Horizon Terminal-Bench](https://zli12321.github.io/LHTB/index.html) 不只考察代码：任务覆盖研究复现、科学仿真、
多模态分析、专业工作流、游戏与系统工程等方向。

| 执行模式 | 平均 Reward ↑ | 严格通过率（≥0.95） | 通过率（≥0.80） |
| --- | ---: | ---: | ---: |
| Plain Codex | 0.4218 | 7/46（15.2%） | 12/46（26.1%） |
| 原生 Codex Goal | 0.4475 | 4/46（8.7%） | 14/46（30.4%） |
| **LoopX 1.0.3 Heartbeat** | **0.4948** | **7/46（15.2%）** | **15/46（32.6%）** |

≥0.80 是事后补充观察口径，≥0.95 仍是 benchmark 的严格通过阈值。
本组没有恰好等于 0.80 的分数，因此这里的计数与研究简报的 >0.80 一致。

相对原生 Goal，逐题 Reward **23 胜、13 平、10 负**。
严格通过题数与 Plain Codex 相同；平均 Reward 也计入部分完成的得分。

每个任务、每种模式仅一条有效轨迹；包含指定替代运行，运行时与预算不完全相同，
部分 Heartbeat 替代运行使用了更长预算。这是观测到的系统结果。

[交互结果、逐题对比与方法](https://loopx-project.github.io/loopx/benchmarks/lhtb/?lang=zh)
· [五臂研究与边界](benchmark/LHTB/studies/five-arm-gpt56sol-max/README.md)
· [公开逐题分数](benchmark/LHTB/studies/five-arm-gpt56sol-max/data.json)

Benchmark 之外，LoopX 也有可检查的长程项目证据。
OpenViking 的公开贡献序列跨越
**200+ 小时自然时长**，保留多轮 Todo、决策和证据更新。这里衡量的是项目经过的
wall-clock 时间，不是连续模型执行时长或无人值守的生产自治。点击原图查看
公开安全的任务图、证据分支和跨轮决策；案例说明了来源与可复现边界。

### 开源 Issue Fix

**超过 200 小时的公开贡献轨迹：Focused PR 交付与可复用修复知识互相反哺。**

<a href="docs/assets/long-running-loop-openviking-trajectory.png">
  <img src="docs/assets/long-running-loop-openviking-trajectory.png" alt="开源 Issue Fix 轨迹：连接 Focused PR 交付与 LoopX 通用能力沉淀" width="760">
</a>

<details>
<summary>贡献来源与证据边界</summary>

LoopX 的创建者以
[OpenViking contributor](https://github.com/volcengine/OpenViking/pulls?q=is%3Apr+author%3Ahuangruiteng)
身份把这条路径用于持续的 issue-to-PR 修复。图中公开贡献序列从首个 PR 创建到
最后一次所示 review 或 update，跨越 200+ 小时。
[Issue-Fix 能力说明](loopx/capabilities/issue_fix/README.zh-CN.md)把 rolling
repository context、带 revision 的修复知识和 reviewer-facing preference
分开管理；所链接 PR 与当前 checkout 的源码、测试始终具有最高权威。

</details>

### 真实项目中的使用

- **外部独立用户 · `>13h` C++ 精度修复。** 用户报告多阶段任务持续对齐目标，
  触发 public research 后采用[公开代码记忆工具](https://github.com/DeusData/codebase-memory-mcp)，
  最终精度明显提升。[查看证据边界](docs/showcases/cases/independent-cpp-accuracy-long-run.md)。
- **外部独立用户 · `4d` 无人干预运行。** 用户报告 Agent 连续四天无需人工
  干预，持续处理有价值的工作，并提供周期报告入口。
  [查看脱敏案例](docs/showcases/cases/independent-four-day-unattended-agent.md)。
- **外部独立用户 · `7` 个合并 PR。** 一次归因于 LoopX 的 Engine 重构可由
  [公开 Issue](https://github.com/zilliztech/mfs/issues/166)和七个合并 PR 检查；
  LoopX 归因与用户报告的 `10 亿+` token 规模仍按用户自述标记。
  [检查完整案例](docs/showcases/cases/independent-public-engine-refactor.md)。
- **外部独立用户 · vLLM 性能优化合入上游。**
  [Zheng Cai](https://x.com/zigzagcai/status/2109952174822408443) 公开报告以
  LoopX 为 workflow engine，持续做 profiling、研究、实验和正确性检查。
  [vLLM PR #54951](https://github.com/vllm-project/vllm/pull/54951) 已合并；
  sparse indexer 优化报告的总 token 吞吐提升 **32.59%**，条件为
  GLM-5.3-Flash、1M 输入 token、4×H200、TP4、C1。
  [查看工作流、完整测试条件与证据边界](docs/showcases/cases/independent-vllm-long-context-optimization.md)。

这里展示四个外部独立用户案例，不复制全量清单。完整的 contributor case、
creator dogfooding、reproducible demo 和证据强度标签见
[Showcase 全量目录](docs/showcases/README.md)。

### 探索性 Benchmark 研究

- **[SWE-Marathon](https://loopx-project.github.io/loopx/benchmarks/swe-marathon/?lang=zh)**：
  在相同的 15 个任务上对照 5 种执行模式，比较自验证行为、得分与成本。
  更多自验证并未稳定转化为更高得分。
- **[LHTB × LoopX](https://loopx-project.github.io/loopx/benchmarks/lhtb/?lang=zh)**：
  从[上方核心结果](#lhtb-results)进入五种执行机制、逐题对比、退步案例
  与探索性任务类型分析。
- **[DeepSWE 行为分析](https://loopx-project.github.io/loopx/benchmarks/deepswe/behavior-discovery/)**：
  通过精选案例观察领域提示、需求保留与验证选择之间的关系，提出有待复验的机制假设。

SWE-Marathon 与 LHTB 每个任务、每种模式仅保留一条有效轨迹；DeepSWE 包含精选案例与
事后分析。

更多可检查入口：

- [产品首页](https://loopx-project.github.io/loopx/)：查看产品叙事、快速开始和长程证据；
- [Showcase 全量目录](docs/showcases/README.md)和
  [中英双语托管索引](docs/showcases/index.html)；
- [Agent 协作指南](docs/product/use-cases/cross-runtime/README.md#中文指南)：产物依赖、独立审阅与结果回传；
- 公开[用户手册](https://my.feishu.cn/wiki/CaL5wMk9ui17ngkWzeUcMlAYnZg)。

## 能力

先按需要的成果选择。可选能力复用同一 Goal、工作归属与证据；使用前查看各自的
支持等级和权限边界。

### 产品 Capability 路径

Capability 把上述通用原语组成 outcome-owned 工作泳道。先按结果选择，再检查当前
已注册实现及其写入边界：

| 你需要…… | Capability | 从这里开始 |
| --- | --- | --- |
| 把公开 issue 推进为可审查、有证据的变更 | [Issue Fix](loopx/capabilities/issue_fix/README.zh-CN.md) | `loopx capability show issue-fix --format json` |
| 在交付前对精确 final diff 做质量验收 | [Change Quality](loopx/capabilities/change_quality/README.md) | `loopx capability show change-quality-qualification --format json` |
| 在周期复审之前发现“忙碌但偏离目标”的工作轮次 | [进展评估哨兵](loopx/capabilities/progress_review/README.zh-CN.md) | `loopx capability show progress-review-sentinel --format json` |
| 维护由多个已审查分支组成、持续变化的集成栈 | [Integration Branch](loopx/capabilities/integration_branch/README.md) | `loopx capability show integration-branch-reconcile --format json` |
| 在不丢失假设和发现的前提下探索不确定研究问题 | [Explore](loopx/capabilities/explore/README.zh-CN.md) | `loopx capability show explore --format json` |
| 基于当前证据和已验证结果重新建立决策上下文 | [Decision Context](loopx/capabilities/decision_context/README.zh-CN.md) | `loopx capability show decision-context --format json` |
| 生成带 receipt 的定时或进展触发报告 | [Periodic Report](loopx/capabilities/periodic_report/README.md) | `loopx capability show periodic-report --format json` |

运行 `loopx capability list --format json`，读取当前安装版本的权威目录。Capability
详情包含用户价值、成熟度、Provider readiness、入口命令、写入边界、协议和持久
验证。可从[人类可读 Capability 索引](loopx/capabilities/README.md)按结果选择；安装或
开发 Provider 时，再进入[Extension 与 Capability](docs/reference/extensions.md)。

### 控制面核心承诺

Kernel 把控制面归结为五个用户可以直接行动的问题。每个问题对应一个产品
承诺：目标 → 长程状态；下一步 → 语义决策；人类判断 → 人机协同；
证据 → 恢复；能否继续 → 治理。

| 问题 | LoopX 保持可见的状态 |
| --- | --- |
| 当前目标是什么？ | Active goal、明确 scope 和当前 authority。 |
| 下一步是什么？ | 有序 user / agent todo、ownership、claim 和 lease。 |
| 哪一步需要人判断？ | 具体 user gate，而不是模糊的“等待 owner”。 |
| 证据发生了什么变化？ | 紧凑 run history、验证、blocker 和已接受 writeback。 |
| Loop 是否可以继续？ | Quota、capability、安全侧路、scheduler hint 和停止条件。 |

用 `loopx goal-lifecycle --goal-id <id> --operation stop` 预览 Goal 停止；
改用 `--operation resume` 可恢复资格。加入 `--actor-kind owner --execute`
执行变更；Goal actions 视图提供了新鲜指纹时，保留
`--expected-state-fingerprint`。普通 CLI 与独立
[`loopx-core`](packages/loopx-core/README.md) CLI 使用同一个生命周期 owner。

<details>
<summary>架构、控制面能力与运行责任</summary>

LoopX 显式保留架构边界，使同一个受治理结果在更换 Agent harness 或外部 Provider
后仍然成立。以下术语描述的是不同边界：

| 边界 | 含义 | 深入阅读 |
| --- | --- | --- |
| **Kernel** | 持有持久化 goal、todo、gate、evidence、quota、恢复和调度事实。 | [核心架构](docs/architecture.md) |
| **Capability** | 定义稳定、provider-neutral 的合同，从 LoopX 状态交付一个有界、可验证的调用者结果。 | [Capability 目录](loopx/capabilities/README.md) |
| **Provider** | 调用外部系统或本地实现，返回有界 observation、effect result 和 readback。 | [Provider 运行责任](docs/reference/extensions.md#runtime-responsibilities) |
| **Extension** | 通过显式安装、readiness、启用、升级、停用和回滚生命周期交付可选 Provider。 | [Extension 生命周期](docs/reference/extensions.md#runtime-lifecycle) |

`--available-capability shell` 等 host 声明描述的是已观测到的执行支持；在这张
产品图里属于 runtime capacity。真正执行前，
Capability 仍须应用自己的 policy 和 authority check，再提出 typed transition。

### 控制面能力

| Surface | 作用 | 从这里开始 |
| --- | --- | --- |
| Goal state 与 status | 跟踪 active state、todo、claim、gate、evidence、run history 和首屏关注点。 | `loopx status`、`loopx diagnose`、`loopx review-packet` |
| Quota 与 interaction contract | 决定一轮应该执行、提问、等待、自修复还是静默。 | `loopx quota should-run`、[Quota Allocation](docs/quota-allocation.md) |
| Agent runtime bridge | 让 Codex App、Codex CLI、Claude Code 和 generic worker 服从同一 guard。 | `loopx heartbeat-prompt`、`loopx codex-cli-bootstrap-message`、`loopx worker-bridge` |
| Operator surface | 呈现紧凑状态，但不让浏览器成为状态事实源。 | `loopx workbench start --with-core`、`loopx serve-status`、[旧版 Dashboard](deprecated/dashboard/README.md) |
| Session dash 静态快照 | 从 Core 状态投影导出一次性自包含 HTML 或 JSON 进度快照（实时轮询 `loopx dash` 已收敛至 Workbench）。 | `loopx dash generate`、[Session Dash 设计](docs/product/surfaces/session-dash-panel-design.md) |
| External projection | 把 todo / gate 投影到协作表面，同时保持 LoopX 权威。 | `loopx lark-kanban`、[Lark Kanban adapter](docs/integrations/lark-kanban-control-plane-adapter.md) |
| Domain capability | 打包 Issue Fix、内容运营、value connector、ML 实验、benchmark 与 Explore 等可重复泳道。 | `loopx issue-fix`、`loopx content-ops`、`loopx value-connectors`、`loopx ml-experiment`、`loopx benchmark`、[Explore](loopx/capabilities/explore/README.md) |
| 实验性上下文学习 | 通过 ignored、默认关闭的项目配置，为明确注册的 agent 试用 provider-neutral Reward Memory；OpenViking 是 provider 之一。 | `loopx reward-memory experiment-status`、[Reward Memory 中文架构](loopx/capabilities/reward_memory/README.zh-CN.md) |
| Governance pattern | 沉淀可复用的 routing、gate、evidence、projection 和 planning 形状。 | [Interaction Pattern Catalog](docs/concepts/interaction-pattern-catalog.md)、[State Model](docs/state-interaction-model.md) |

这些能力共同提供 lifetime goal、具体 user gate、经过审计的安全侧路、平级 todo
ownership、quota 与 steering、紧凑 run history、证据化 handoff、read-first 管理面、
项目级价值信号和 public/private boundary check。

### 四种运行责任

| 角色 | 负责什么 |
| --- | --- |
| **Agent** | 通过 host/runtime 完成方案、分析、工具使用和一次有界执行。 |
| **Provider** | 调用外部系统，返回 observation、effect result 与 readback。 |
| **Capability** | 定义调用者结果，归一化并验证 provider 输出，提出 typed transition。 |
| **Kernel** | 持久化 todo、gate、monitor、已接受 writeback、quota、恢复与调度。 |

执行路径是 `Agent -> Capability -> Provider`，控制结果沿
`Provider readback -> Capability transition -> Kernel` 返回。Extension 负责可选
provider 的打包和生命周期。详见
[核心架构](docs/architecture.md)与
[Extension / Capability 参考](docs/reference/extensions.md)。

</details>

<details>
<summary>个人 Agent、数字团队与自我改进</summary>

### 个人 Agent、数字团队与自我改进

[Meta Muse](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/)、
[Grok Bot](https://x.ai/news/introducing-grok-bot) 以及
[Anthropic《Building always-on agents》](https://claude.com/resources/articles/building-always-on-agents)
正在让“把工作交给 7×24 常驻个人 Agent”与“休眠—事件唤醒”成为越来越清晰的产品与架构共识。LoopX
选择的是开放、Provider-neutral 的[7×24 控制面](#always-on-agents)路线，连接你已经在用的 Agent。

- **个人 Agent：**通过已发布的工作区与关联飞书入口查看目标、调整方向、处理决策。
  [常驻管家与语义交接 RFC](docs/architecture/rfcs/capable-manager-semantic-handoff-v0.zh-CN.md)
  进一步探索“一个能干活的管家入口，背后一支 Agent 团队”；完整闭环仍在验收中。
- **Agent 团队：**共享目标，不抹平各自的工作责任。通过认领、证据和明确的结果回传，
  将实现与审阅接起来。[三 Agent 协作示例](examples/collaboration-delivery/README.md)
  展示了一个有界场景，包括中途纠正与两轮审阅。
- **自我改进：**用 [Reward Memory](loopx/capabilities/reward_memory/README.md)
  将反馈带入下一次尝试，用 [Explore](loopx/capabilities/explore/README.md) 评估候选改动，
  两者均按需启用。与 **RSI（递归自我改进）** 的交集在于“提出改动—验证—审阅—保留”的
  工程闭环。

个人管家是一种交互角色。后台执行仍需要可用的主机和已配置的运行时。
[整体路线图](docs/architecture/rfcs/loopx-overall-roadmap-v0.zh-CN.md)
区分了已交付的基础与下一步需要验收的端到端能力。

</details>

<a id="loopx-20-1"></a>
<a id="20-新变化"></a>

<details>
<summary>2.0 背景与迁移</summary>

| 共享控制面 | 长程研究工作台 |
| --- | --- |
| 已迁移事务、权威与恢复规则由 TypeScript 统一拥有；Python 保留真实宿主 / provider IO 和专业计算。 | 从研究问题出发，串起任务委派、Explore 历史、产物、轨迹分析与下一轮决策。 |
| [两个月的重构历史、技术细节与核心研发统计](https://loopx-project.github.io/loopx/blog/zh/typescript-control-plane-refactor/) | [86 秒产品影片](https://github.com/user-attachments/assets/543af0b1-c3d4-4cfb-aedd-a68563a20601) · [轨迹分析合同](docs/reference/trajectory-assessment.md) |

**从 1.x 升级？** 2.0 停止对未迁移 Markdown Goal 的普通写入。
继续这些 Goal 前先看[迁移与恢复指南](docs/product/releases/v2.0.0.md#中文指南)；
安装新版不会静默转换既有状态。

</details>

## 进阶路径

第一次有用的 Loop 不依赖全部可选能力。只有工作真正需要时再开启这些路径。

启用进阶能力前，先只读查看当前目标的能力目录：

```bash
loopx configure-goal --goal-id <goal-id>
```

不带 `--execute` 时，它只报告当前/默认状态、适用条件、边界和可复制命令，
不会修改项目状态。

### 周期性工作 Preset

安全 preset 覆盖 Daily Triage、Changelog Draft 和 PR Watch。更高级的 CI /
Dependency Sweeper 需要明确授权、隔离 worktree、verifier、quota/cost gate 和人工
review。详见[入门 Preset 指南](docs/product/foundations/beginner-loop-presets.md)。

```bash
loopx preset list
loopx preset show daily-triage
```

查看 preset 是只读操作。对已连接的周期性目标，可运行
`loopx ready-score --goal-id <goal-id> --agent-id <agent-id>`，检查它是否适合重复运行。

### Governed Turn

LoopX 可以根据 validated receipt、fresh quota state 和 provider-neutral budget
生成一次纯函数、有界的 turn decision。当前 Codex CLI 启动路径和 activation contract
见 [LoopX Turn Codex CLI Quickstart](docs/product/runtimes/codex-cli/loopx-turn-codex-cli-quickstart.md)。

### Explore Graph / Harness

Explore 正式支持、可选、默认关闭。它适合具有可量化 offline eval、baseline、
treatment 和 guardrail 的任务，不替代生产审批。先读
[Explore Capability](loopx/capabilities/explore/README.md)及其
[Lark Presentation Mapping](loopx/capabilities/explore/README.md#presentation-sink-lark-mapping)。

### 审阅 Agent 工作

`loopx review-packet` 提供 owner-facing 的紧凑视图：决策、证据、验证和未解决 gate。
[Intelligent Management Surface](docs/product/surfaces/intelligent-management-surface.md)
解释 operator model；[Project-Level Reward Model](docs/product/foundations/project-level-reward-model.md)
定义产出数量、质量、token cost 和 user attention cost 的保守价值信号。

一个具体的协作路径见 [Agent 协作指南](docs/product/use-cases/cross-runtime/README.md#中文指南)：
builder 使用 analyst 的产物实现方案，交给 reviewer 独立审阅，接收用户纠正后重新验证，
最后回到原对话交付。指南区分了可运行的同主机示例与早期跨运行时设计草案。

### App 与 Projection

- 本地 read-first UI：[Dashboard Guide](deprecated/dashboard/README.md)
- 公开产品概览：[产品首页](https://loopx-project.github.io/loopx/)
- 文档门户：[线上文档](https://loopx-project.github.io/loopx/docs/)
- 飞书投影：[Lark Kanban Adapter](docs/integrations/lark-kanban-control-plane-adapter.md)
- 通用 host 集成：[Integration Guide](docs/integration.md)
- 自有 multi-agent runner：
  [最小自定义 Runtime 示例](docs/guides/minimal-custom-runtime-example.zh-CN.md)，
  再看 [Custom Runner 中文指南](docs/guides/custom-agent-runner-integration.zh-CN.md)

可选 projection 让状态更易检查，但不会成为新的事实源。

### 日常操作与恢复

日常检查从这三个命令开始：

```bash
loopx status
loopx history --goal-id your-project-goal
loopx quota should-run --goal-id your-project-goal
```

自动轮次必须先检查 quota，只有完成验证与 writeback 后才记录 spend。静默 skip、
preflight failure 和 dry-run preview 不消耗 quota。一个 lane 被 user gate 阻塞时，
独立审计过的安全侧路可以继续，但不能绕过 gate。

平级 agent 在执行前使用 `loopx todo claim`，验证后使用 `loopx todo update`，
让 ownership 与证据持续可见。

Scheduler cadence 跟随 `quota should-run.scheduler_hint`；Codex App automation
通过 payload 返回的 `ack_hint.cli_args` 确认当前 hint。Collision recovery、monitor、
self-repair 和精确 operator 命令统一维护在
[Getting Started](docs/guides/getting-started.md)、
[Quota Allocation](docs/quota-allocation.md)和
[Long-Task Cadence Policy](docs/operations/long-task-cadence-policy.md)。

公开发布前运行：

```bash
loopx check \
  --scan-path README.md \
  --scan-path docs/ \
  --scan-path examples/
```

## 当前技术方向

LoopX 当前有三个活跃战略计划和一个架构与研究孵化器。这些内容用于表达方向；`main`、已发布 artifact 和 stable reference contract 仍然定义真实
已交付行为。

- **长程 Benchmark 与证据：**在互补 benchmark 环境中建立可复现的能力证据，
  并开展受控的机制研究。
  [方向 Tracker](https://github.com/loopx-project/loopx/issues/3243)
- **Operator Surface 与 IM Integration：**建设 operator workspace、session
  record 与有界协作表面。Personal Workspace 已交付；统一管家、执行与恢复
  旅程仍在验收，由 `@maxliux5` 作为 implementation lead。
  [方向 Tracker](https://github.com/loopx-project/loopx/issues/3244)
- **Shared Goal Authority 与跨 Host 协作：**为显式共享 goal 提供
  provider-neutral 协调；NoKV 是尚未晋级的 provider candidate。
  [方向 Tracker](https://github.com/loopx-project/loopx/issues/3245)
- **架构与研究孵化器：**以明确不同的成熟度推进 Effect Program hardening、
  TypeScript parity migration、hierarchical stride、research exploration、human
  attention、artifact lifecycle 与 memory utility。
  [方向 Tracker](https://github.com/loopx-project/loopx/issues/3246)

完整阶段、promotion gate、贡献者安全切片和 ownership 边界见
[当前技术方向地图](docs/project/technical-directions.zh-CN.md)；社区讨论使用置顶的
[GitHub Discussion](https://github.com/loopx-project/loopx/discussions/2851)。核心控制面
可靠性继续作为这些计划共同的底座。

## 进阶文档

[产品首页](https://loopx-project.github.io/loopx/) · [博客](https://loopx-project.github.io/loopx/blog/zh/) · [开发者手册](https://loopx-project.github.io/loopx/docs/book/)

按当前任务选择入口；[线上文档](https://loopx-project.github.io/loopx/docs/)
提供发布后的浏览入口，[完整文档索引](docs/README.md)仍是权威地图。这里仅保留
精选入口；每个分类索引负责承接更深层的文档和版本化协议。

### 使用与运维

- [Getting Started](docs/guides/getting-started.md)：安装、连接、诊断、heartbeat、
  dashboard、开发和命令参考。
- [用户手册](https://my.feishu.cn/wiki/CaL5wMk9ui17ngkWzeUcMlAYnZg)：
  公开 onboarding、概念、FAQ 和案例。
- [Operations](docs/operations/README.md)：goal continuation、todo、cadence、
  attention 和 authority 工作流。
- [Quota Allocation](docs/quota-allocation.md)与
  [Heartbeat Automation Prompt](docs/heartbeat-automation-prompt.md)：scheduler
  eligibility、spend 和定时续跑。
- [Dashboard](deprecated/dashboard/README.md)与
  [Status Data Contract](docs/status-data-contract.md)：面向操作者的状态与投影契约。
- [Release Readiness](docs/product/release-readiness.md)：安装升级、兼容性 gate、
  release note 和稳定表面。

### 理解控制面

- [Architecture](docs/architecture.md)：lifetime-goal invariant 与 kernel。
- [State Interaction Model](docs/state-interaction-model.md)：actor、store、
  interaction contract 与 writeback。
- [Concepts](docs/concepts/README.md)：可复用的 routing、gate、evidence、
  projection 与 planning pattern。
- [Product Foundations](docs/product/foundations/README.md)：Loop Engineering
  原则、project-level reward 和 reward-style replanning。
- [Product Vision](docs/product/vision.md)：更广义的 Loop Agent 产品方向。

### 集成与扩展

- [Integration Guide](docs/integration.md)
- [最小自定义 Runtime 示例](docs/guides/minimal-custom-runtime-example.zh-CN.md)
- [Custom Agent Runner 中文指南](docs/guides/custom-agent-runner-integration.zh-CN.md)
- [Integrations](docs/integrations/README.md)：runtime、host、协作和外部系统 adapter，
  包括 worker bridge 与 Lark。
- [Extensions and Capabilities](docs/reference/extensions.md)

### 构建与评审 LoopX

- [Developer Guide](docs/development/README.md)：贡献者工作流、benchmark 开发、
  文档布局和质量 gate。
- [Reference and Protocols](docs/reference/README.md)：稳定契约和版本化实现协议，
  包括 host command 与 reward memory architecture。
- [控制面开发者 9 讲](docs/development/control-plane-course/README.md)。
- [Testing and Quality](docs/development/testing-and-quality.md)：分层验证与风险检查。
- [Public/Private Boundary](docs/public-private-boundary.md)：安全的 fixture、示例、
  evidence 与发布边界。

### 查看结果与证据

- [Showcase Catalog](docs/showcases/README.md)：public-safe 案例和 evidence label。
- [Research and Evidence](docs/research/README.md)：benchmark 调查和有来源的结论。
- [Update Notes](docs/update-notes/README.md)：公开安全的进展记录。

### 项目与社区

- [当前技术方向](docs/project/technical-directions.zh-CN.md)
- [Project Governance](.github/GOVERNANCE.md)
- [Contributing](CONTRIBUTING.md)与[Contributor Tasks](docs/development/contributor-tasks.md)
- [Authors and Contributors](docs/project/authors.md)
- [Project History](docs/project/history.md)
- [Name and Marks](docs/project/trademarks.md)
- [对外品牌使用指南](docs/project/brand-guide.zh-CN.md)：开源项目、公司和用户如何引用 LoopX、描述集成并使用图形素材
- [ADOPTERS](ADOPTERS.md)：项目与用户自愿维护的采用目录
- [生态采用清单](docs/community/ecosystem-adoption.zh-CN.md) - 我们观察并持续追踪的
  真实集成、采样借鉴与衍生周边

## 合作伙伴项目

LoopX 欢迎与其他开源项目协作，共建长程 Agent 生态。已确认的合作伙伴包括：

- [OpenViking](https://github.com/volcengine/OpenViking) - 面向 AI Agent 的自进化
  上下文数据库
- [NoKV](https://github.com/NoKV-Lab/NoKV) - AI 原生分布式文件系统

## 当前状态

LoopX 已经是一套可用的长程 Agent 本地控制面，正在进入更广泛的采用阶段。

目前 LoopX 已交付围绕 goal、typed todo / decision scope、平级 claim / lease、
evidence / writeback、quota-aware scheduling 和跨轮 continuation 的 durable state
kernel。在这套共享控制状态之上，已经提供 guided start、recurring heartbeat、
隔离 Codex CLI Turn、evidence-backed Issue-Fix admission、可选 Explore / auto
research 路径、公开 validation canary，以及多项目 Personal Workspace。

不同表面的支持等级仍需明确区分：state 与 CLI contract 是稳定核心；部分 host
integration 和进阶路径仍是 optional、default-off 或 experimental。LoopX 不会自行
获得 credential，不会替用户批准 destructive / production action，不会在未授权时
公开发布，也不会把未经验证的 run 当成成功证据。

当前投入按[技术方向地图](docs/project/technical-directions.zh-CN.md)组织：长程
benchmark 证据、operator surface 与 IM integration、shared-goal 跨 host 协作，以及
明确分阶段的架构与研究孵化器。

<a id="贡献"></a>
<a id="用户群与反馈"></a>

## 社区与贡献

一起探索长程 Agent 团队的工作方式。分享你的工作流、复现一个问题、接入新的宿主，
或展示 Agent 做出的成果。代码、文档、示例、评审和边界清楚的证据研究，都欢迎参与。

- **了解项目：**[使用文档](https://loopx-project.github.io/loopx/docs/) ·
  [技术博客](https://loopx-project.github.io/loopx/blog/zh/) ·
  [技术方向](docs/project/technical-directions.md)。
- **提问与分享：** 在 [GitHub Discussions](https://github.com/loopx-project/loopx/discussions)
  交流使用问题、比较工作流、展示你的项目。
- **报告问题或建议功能：** 提交
  [GitHub Issue](https://github.com/loopx-project/loopx/issues/new/choose)，说明版本、
  宿主／运行时、预期行为，并附上可公开的复现步骤。
- **开始第一次贡献：** 通过 `loopx domain-pack list` 与
  [5 分钟中立标准 Loop Pack 快速上手](CONTRIBUTING.md#5-minute-neutral-quickstart-standard-loop-packs)
  零飞书/零云凭据体验微内核标准包（Issue 闭环修复 / Exact-Head PR 评审 / 长程消融），
  或从 [Contributor Tasks](docs/development/contributor-tasks.md) 选择公开任务、直接提交独立完整的修复。
  [贡献指南](CONTRIBUTING.md)介绍环境搭建、验证与 PR 流程；较大改动请先讨论。
- [**LoopX-SessionBench**](https://github.com/loopx-project/LoopX-SessionBench) 评测长程任务中的会话检索。
  和你的 Agent 一起[贡献合成轨迹或挑战现有题目](https://github.com/loopx-project/LoopX-SessionBench/blob/main/CONTRIBUTING.md)，真实会话留在本机。
- **加入交流：**[Discord](https://discord.gg/XmGgQyCFZd) ·
  [飞书开发群](docs/assets/loopx-lark-developer-group.png) ·
  [微信](docs/assets/loopx-wechat-contact.png)。

渠道分工、支持边界和官方发布源见 [Support](.github/SUPPORT.md)，
社区参与约定见[行为准则](CODE_OF_CONDUCT.md)。

<details>
<summary>分享代码、日志或示例之前</summary>

不要提交 `.loopx/`、`.codex/goals/`、live `ACTIVE_GOAL_STATE.md`、内部链接、
原始 Agent 会话、raw benchmark task/log/trajectory/verifier output、credentials、
token、私有日志、私有路径、操作员产物或未脱敏的用户与团队信息。

</details>

### 贡献者

感谢每一位贡献代码、文档、问题报告、评审和真实使用反馈的朋友。
你们让长程 Agent 工作更容易运行、检查和信任。

[![LoopX GitHub 贡献者](https://contrib.rocks/image?repo=loopx-project/loopx&columns=12&max=120)](https://github.com/loopx-project/loopx/graphs/contributors)

[全部 GitHub 贡献者](https://github.com/loopx-project/loopx/graphs/contributors) ·
[创建者与贡献记录](docs/project/authors.md) ·
[项目治理](.github/GOVERNANCE.md) · [项目历史](docs/project/history.md) ·
[名称与标识](docs/project/trademarks.md)。

### 社区群聊

<p align="center">
  <a href="docs/assets/loopx-lark-developer-group.png"><img src="docs/assets/loopx-lark-developer-group.png" alt="LoopX 飞书开发群二维码" width="280"></a>
  <a href="docs/assets/loopx-wechat-contact.png"><img src="docs/assets/loopx-wechat-contact.png" alt="LoopX 微信联系人二维码" width="220"></a>
</p>
<p align="center">
  <sub><strong>飞书：</strong>扫码直接加入<br><strong>微信：<code>huangrt00</code></strong> · 好友申请备注 LoopX</sub>
</p>

## Star 趋势

<p align="center">
  <a href="https://github.com/loopx-project/loopx/stargazers"><img src="https://loopx-project.github.io/loopx/site-assets/star-history.svg" alt="LoopX GitHub Star 历史趋势，来自已校验快照" width="800"></a><br>
  <sub>由仓库授权的 workflow 每 6 小时基于 GitHub 官方 stargazer 时间戳生成；仅当拉取条数与 GitHub 当前 Star 总数一致时发布。GitHub 图片缓存可能延迟刷新。</sub>
</p>

## License

Copyright 2026 LoopX contributors。LoopX 由
[`@huangruiteng`](https://github.com/huangruiteng) 创建，创建者与社区贡献记录见
[Authors and Contributors](docs/project/authors.md)。

从 `v0.4.8` 起采用 Apache License 2.0，见 [LICENSE](LICENSE) 与
[NOTICE](NOTICE)。`v0.4.7` 及更早版本永久保留原 MIT 许可；历史许可证全文与
notice 保存在 [LICENSE-MIT](LICENSE-MIT)。[许可证政策](docs/project/licensing.md)
说明版本、贡献、专利授权与 open-core 边界。

不得以 AI 生成、代码重写、跨语言转换或项目改名为由，删除或规避适用许可证要求保留的
版权、署名及 NOTICE 通知。若分发内容构成 LoopX 的衍生作品，相关义务仍然适用。
该说明不限制适用许可证允许的修改与再分发。具体见
[复用与署名说明](docs/project/licensing.md#reuse-ports-and-attribution)及
[名称与标识使用](docs/project/trademarks.md)；衍生分发不得冒充官方 LoopX 版本。
