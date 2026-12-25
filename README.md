<div align="center">

<h1 align="center">LoopX 2.0</h1>

<a href="https://trendshift.io/repositories/102379"><img src="https://trendshift.io/api/badge/repositories/102379" alt="LoopX — #1 on GitHub Trending, tracked by Trendshift" width="220" height="48"></a>

**Start with one goal. Keep long-running agent work verifiable.**

Follow Codex, Claude Code and other agents in **[LoopX Workbench](#follow-a-goal-in-workbench)** *(experimental)*. Open a goal to see what changed, which actions need your approval and how the agent verified the result.<br>
<sub>An open, harness-neutral control plane for 24/7 always-on agents across Codex, Claude Code, DeepSeek Harness and other runtimes—scaling from local SQLite workflows to multi-agent teams.</sub>

[![Release](https://img.shields.io/github/v/release/loopx-project/loopx?color=brightgreen)](https://github.com/loopx-project/loopx/releases/latest) [![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE) [![TypeScript core](https://img.shields.io/badge/core-TypeScript-3178C6?logo=typescript&logoColor=white)](docs/architecture/rfcs/typescript-control-plane-migration-v0.md) [![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

[![Local-first state](https://img.shields.io/badge/local--first-state-brightgreen.svg)](docs/public-private-boundary.md) [![Loop Agents](https://img.shields.io/badge/status-loop%20agents%20supported-brightgreen.svg)](docs/product/release-readiness.md) [![GitHub contributors](https://img.shields.io/github/contributors-anon/loopx-project/loopx?color=blue)](https://github.com/loopx-project/loopx/graphs/contributors) [![Discord](https://img.shields.io/badge/Discord-Join-5865F2?logo=discord&logoColor=white)](https://discord.gg/XmGgQyCFZd) [![Listed on dsh-plugin.org](https://dsh-plugin.org/badges/listed.svg)](https://dsh-plugin.org/plugins/loopx-project/loopx)

[Get started](#quick-start) · [Why LoopX](#why-loopx) · [24/7 Always-On](#always-on-agents) · [See it in action](#see-loopx-in-action) · [Evidence](#evidence) · [Contribute](#contributing) · [Website](https://loopx-project.github.io/loopx/) · [Docs](https://loopx-project.github.io/loopx/docs/) · [Blog](https://loopx-project.github.io/loopx/blog/) · [简体中文](README.zh-CN.md) · [日本語](README.ja.md)

</div>

https://github.com/user-attachments/assets/6d459488-4834-40ef-90bc-d6649c4f0ef1

<p align="center"><sub><b>60-second overview</b> — one sentence sets a long-horizon goal across Codex, Claude Code, Gemini &amp; DeepSeek; LoopX keeps Todos, replanning, human sign-off, and 3% first-read session recovery verifiable across 200+ hour runs (community film by <a href="https://x.com/lemomo_ai">@lemomo_ai</a> · <a href="#see-loopx-in-action">more product recordings below</a>).</sub></p>

---

<a id="quick-start"></a>

## Start with one goal

**Already have the desktop app?** Open **LoopX.app**. It starts in [Workbench](docs/guides/getting-started.md#open-workbench) *(experimental)*. Select an existing goal and open its main conversation to review the latest work or add a requirement. [See an example](#follow-a-goal-in-workbench).

**Start in your existing agent.** Install LoopX and its skills with Python 3.11+ and
Node.js 24.21.0+ (Node.js 24 LTS).

```bash
python3 -m pip install --upgrade loopx && loopx workflow-skills --install
```

[Install options and upgrades](docs/guides/installing-loopx.md)

Restart your agent, open your project and describe the outcome you want.

```text
$loopx speed up this project's slowest workflow; compare approaches and verify the gains
```

In Claude Code, use `/loopx <complex task>`. See [host setup](#start-from-your-agent) for other runtimes or [try a guided task](#try-loopx).

**Open Workbench from the CLI (experimental).** LoopX Workbench is currently **experimental** and still has rough edges under active iteration; CLI and native Agent host workflows remain the stable baseline. If you installed LoopX with pip on macOS or Linux, [install Workbench separately](apps/workbench/docs/install-agent.md#用-loopx-cli-管理-workbench) with `--no-service`. Run `loopx workbench start --with-core`, open the private sign-in link it prints and select the goal you just started.

**Who runs the next turn?** You can follow either path in Workbench or work entirely from your host or CLI.

| What you want | How it works |
| --- | --- |
| Keep the session you already use | **Attached · LoopX Quota.** Your host runs the loop. Its plugin or heartbeat checks `loopx quota should-run` before continuing. [Connect an existing session](docs/integrations/attached-agent-session-broker.md). |
| Have LoopX supervise the work | **Managed · LoopX Turn.** LoopX starts a configured runtime, checks the result and records the outcome. [Try one bounded turn](docs/product/runtimes/codex-cli/loopx-turn-codex-cli-quickstart.md). |

Both paths use the same Goal, Todos, quota rules and evidence. Opening Workbench does not change who runs a session. For an idle local Codex App or Antigravity session explicitly bound in Core, you can [hand control to LoopX](apps/workbench/docs/install-agent.md#将已挂接的-agent-交给-loopx-托管) from the session menu.

## 📰 News

<!-- Curate major product/architecture releases, research findings, consequential
     engineering lessons and substantive community milestones. Each needs a public
     source and a distinct reader takeaway; version bumps or PR merges alone are
     not news. Keep both languages aligned, newest first, using verified publication
     dates (UTC). -->

- **2026-12-21 · [Hand off unfinished work in LoopX 2.4.4](https://github.com/loopx-project/loopx/releases/tag/v2.4.4)** — If a model reaches its limit during a regression run, open the member in Workbench. Check which tasks and permissions will carry over, switch executors and follow the next run from the same goal. [Handoff guide](docs/product/releases/v2.4.4.md#agent-handoff)
- **2026-12-15 · 🖥️ LoopX Workbench (Experimental)** — An experimental open-source workspace for conversations, tasks and approvals across agents. In a goal’s main conversation, add a requirement, review a proposed action and follow the task to its delivery report. [Managed conversations open at the latest message](https://github.com/loopx-project/loopx/pull/11386) and [switching executors keeps your draft](https://github.com/loopx-project/loopx/pull/11383). [Add Workbench to a CLI-only install](docs/product/releases/v2.4.3.md#install-and-update) · [Start Workbench](apps/workbench/README.md#统一启动命令) · [2.4.2](https://github.com/loopx-project/loopx/releases/tag/v2.4.2) → [2.4.3](https://github.com/loopx-project/loopx/releases/tag/v2.4.3)
- **2026-12-07 · 🌳 [Verify Tree connects user goals to tests](docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-06-unified-ts-tree-and-domain-pack-architecture.md)** — What if LoopX deducts quota but the reply gets lost? [See the test](https://github.com/loopx-project/loopx/blob/c995763a0876e1a33d8169069a21b89535b38a7c/tests/verify_tree/test_nextgen_quota_settlement_tree.py#L631-L650) that retries the same request and checks that the turn counts only once.
- **2026-11-01 · 📘 [Progressive context delivery for 24/7 agents](https://loopx-project.github.io/loopx/blog/context-delivery/)** — Compaction-cycle structured deltas and progressive views cut control-plane bytes across 213 model-facing wakes (`32.5%` single-layer progressive view; `3.0%` body / `5.0%` CLI stacked first-read entry across 112 in-cycle continuations) while preserving lossless baseline recovery.
- **2026-10-25 · 🤝 [Long-horizon agent research: collaborators welcome](https://loopx-project.github.io/loopx/blog/edgebench-feedback-and-memory/)** — Exploring **breakthroughs in long-horizon outcomes under equal budgets**, through feedback, replanning and reproducible evaluation on EdgeBench and real-world tasks. Academic labs and industry teams are welcome to collaborate, comparing outcomes and total cost. [Discuss collaboration](https://github.com/loopx-project/loopx/discussions).
- **2026-10-20 · 🚀 [LoopX 2.0](https://github.com/loopx-project/loopx/releases/tag/v2.0.0)** — A shared TypeScript state layer and long-horizon research workbench. [Migration guide](docs/product/releases/v2.0.0.md) · [Engineering story](https://loopx-project.github.io/loopx/blog/typescript-control-plane-refactor/).
- **2026-10-14 · 🤖 [Agentic software](https://loopx-project.github.io/loopx/blog/semantic-software-development/)** — Connecting goals, evidence and human feedback to engineering delivery.
- **2026-10-02 · 🧠 [Long-horizon bootstrapping & RSI](https://loopx-project.github.io/loopx/blog/long-horizon-rsi/)** — Four months of developing LoopX with LoopX: public project history and a design perspective on system-level self-improvement.
- **2026-09-18 · 🧪 [LoopX × LHTB](https://loopx-project.github.io/loopx/benchmarks/lhtb/)** — A 46-task, same-model study provides empirical support for **trading more compute for better outcomes**: LoopX 1.0.3 Heartbeat continued runs reach mean reward 17.3% above Plain Codex and 10.6% above native Goal.
- **2026-09-06 · 🎉 [LoopX 1.0](https://github.com/loopx-project/loopx/releases/tag/v1.0.0)** — A Personal Agent Workspace to follow agent work, act on decisions, and inspect delivered results across sessions. [Workspace guide](https://github.com/loopx-project/loopx/blob/v1.0.0/docs/guides/personal-workspace-user-guide.md).
- **2026-08-02 · ⏱️ [200+ hour trajectories shared on X](https://x.com/huangruiteng/status/2083904257494024425)** — Early owner-run examples spanning 200+ elapsed hours drew broad attention on X, showing work across execution, waits, human decisions and recovery. [Trajectories and limits](#open-source-issue-fix).

[All releases](https://github.com/loopx-project/loopx/releases)

<a id="how-it-works"></a>

## Why LoopX

Yesterday you asked an agent to speed up the tests. Today it says “done.” What changed? Do the tests still cover the same cases? How much faster are they? [Check the result in Workbench](#follow-a-goal-in-workbench).

An agent can finish a task in one session. Long-running work is harder:
objectives change, owner decisions appear, evidence goes stale, and agents
hand work to peers. A timer can keep a loop running without making it useful.

- **Continue without starting over.** Keep the Goal, accepted requirements,
  decisions and evidence across sessions and restarts.
- **[Coordinate without dropping context.](https://loopx-project.github.io/loopx/blog/agent-facing-kanban/#walkthrough)** Connect delegated work, dependent
  artifacts, review and returned results while keeping responsibility explicit.
- **Judge progress by what changed.** Inspect deliverables, supporting and
  refuting evidence, costs and the next decision—not just activity.

Your Agent runtime supplies the model and tools. LoopX’s durable state layer
preserves goals, acceptance, decisions, ownership and evidence across sessions
and runtimes for engineering, research and operations. Agents and people use
those facts to reassess what to do next. Human authorization still governs
protected actions.

<a id="learn-loopx"></a>

| What you want to do | Start here |
| --- | --- |
| Keep a coding or research agent working across sessions | [Install and start](#quick-start) |
| Manage personal projects, schedules and decisions in one place | [Personal Agent Workspace](#meet-the-personal-agent-workspace) |
| Wire up a 24/7 always-on agent without hand-rolling infra | [24/7 Always-On Agent Control Plane](#always-on-agents) |
| Let agents collaborate and deliver verifiable results | [Agent collaboration guide](docs/product/use-cases/cross-runtime/README.md) |

LoopX keeps the durable work state in one compact layer:

<picture>
  <source media="(max-width: 640px)" srcset="docs/assets/harness-neutral.en.mobile.svg">
  <img src="docs/assets/harness-neutral.en.svg" alt="Your harness runs the turn. LoopX carries the work." width="1200">
</picture>

Agent runtimes execute the work. LoopX keeps the state that lets engineering,
research, discovery, and operations loops continue across runs. It is not
another agent framework or a provider-specific orchestration runtime.

<details>
<summary>Advanced: how the control layer works and where it fits</summary>

<picture>
  <source media="(max-width: 640px)" srcset="docs/assets/control-plane-board.en.mobile.svg">
  <img src="docs/assets/control-plane-board.en.svg" alt="Advanced view of a governed state transition, not just a timer." width="1200">
</picture>

A useful mental model is an
**[agent-native Kanban for long-running work](docs/development/control-plane-course/00-concept-primer.md)**.
Cards carry identity, authority, evidence, and continuation. Moves are validated
operators such as claim, gate, monitor, and writeback. The board is a
projection; LoopX state remains the source of truth.

Registered agents are peers. Claims, leases, task boundaries, capabilities, and
typed continuation decide who acts next; no durable leader identity is
required.

LoopX is useful when you run:

- multi-day engineering, research, benchmark, or experiment objectives;
- issue and PR loops that must preserve scope, evidence, and review state;
- recurring heartbeat or monitor work;
- projects with owner, safety, publication, or private-data gates;
- peer-agent teams where ownership, leases, and handoff matter;
- creator, research, or operations workflows whose progress must remain
  legible to a non-engineering operator.

LoopX is not an autonomous production controller. Dangerous permissions,
publishing, production writes, and final ownership stay with the human.

</details>

<a id="always-on-agents"></a>

### Building 24/7 Always-On Agents Without Hand-Rolling the 5 Subsystems

[Anthropic's *Building always-on agents*](https://claude.com/resources/articles/building-always-on-agents)
notes that effective persistent agents spend most of their wall-clock life
asleep at zero tokens and wake for bounded runs across five surrounding
subsystems: **Event Inbox**, **Timers**, **Memory**, **Permissions**, and an
**Outbox**. In practice, teams often re-build fragile glue—cron scripts, JSON
queues, prompt compaction, and ad-hoc approval checks—for every agent host, only
to hit silent staleness, duplicate writes, or noisy status spam by week two.

LoopX packages that open, harness-neutral control layer so the runtimes you
already use (Codex CLI, Claude Code, DeepSeek Harness, or custom runners) can
operate 24/7 with explicit durability and human gates:

| Always-on primitive | LoopX control-plane subsystem | What it prevents in multi-week runs |
| --- | --- | --- |
| **Event Inbox** | Single-flight **Goal / Todo / Hard Lease** queue, async app inbox, and connected Lark / GitHub listeners | Duplicate workers mutating the same repo state; dropped human inputs mid-run |
| **Timers & Wakeups** | **Guarded Heartbeat** and safe recurring presets (`daily-triage`, `changelog-draft`, `pr-watch`; inspect via `loopx preset list`) | Blind cron loops burning tokens when nothing changed or a gate is still waiting on a human |
| **Memory & Compaction** | [`Decision Context`](loopx/capabilities/decision_context/README.md) source tracking, compaction-cycle **Progressive + Delta** [`context_delivery`](https://loopx-project.github.io/loopx/blog/context-delivery/) (`32.5%` view across 213 wakes; `3.0% / 5.0%` first-read entry across 112 in-cycle wakes), and optional [`Reward Memory`](loopx/capabilities/reward_memory/README.md) | Silent source staleness; compounding prompt replay or broken deltas across compaction |
| **Permissions & Deferred Calls** | Explicit **owner, safety, publication, and private-data gates**, isolated worktrees, and review-ready handoffs | Autonomous cron runs publishing externally, forcing merges, or leaking private context |
| **Outbox** | Shared Workspace & Lark Goal/Decision/Evidence views surfacing genuine completions, blockers, and open gates | Fragmented terminal logs and high-noise pings that force humans to babysit runs |

**Solo local to team & organizational scale—on one set of contracts:**

| Scale | How LoopX runs | Authority, collaboration & governance posture |
| --- | --- | --- |
| **Solo developer & local agent** | `python3 -m pip install --upgrade loopx` with zero external infrastructure; connect your existing CLI/Desktop runtime | Canonical local **SQLite** store with hard leases (plus existing File setups), surviving restarts and compaction at zero idle tokens |
| **Engineering team & enterprise path** | Peer workers claim todos and return reviewed artifacts on shared Goals via Desktop Workspace, GitHub, and Lark ([three-agent demo](examples/collaboration-delivery/README.md)) | Preserves worker ownership and human approval gates; keeps local **File**/**SQLite** authority and the outbound HTTPS **RemoteAuthority** client contract ([wire contract](loopx/control_plane/coordination/remote_authority_contract.ts)) Apache-2.0 in `loopx`, while server-side PostgreSQL authority, distributed coordination, and multi-tenant org governance—RBAC, SSO, quotas, signed audit—live in `loopx-project/loopx-cloud` ([licensing boundary](docs/project/licensing.md#open-core-and-commercial-boundaries), [adoption & SaaS roadmap](docs/product/roadmaps/saas-opportunity-assessment.md)) |

## See LoopX in Action

### Follow a goal in Workbench

> **Experimental stage:** [LoopX Workbench](apps/workbench/README.md) is currently **experimental** and still has known issues while under rapid iteration. Opening or stopping Workbench never alters LoopX Core's authoritative state or your native Agent sessions—you can switch back to the CLI or your existing Agent host at any time, and [issue reports](https://github.com/loopx-project/loopx/issues) are welcome.

Suppose the agent finds that tests are the slowest part of the workflow you asked it to optimize. Open the goal in [Workbench](apps/workbench/README.md).

1. **Set a constraint.** In the main conversation, ask the agent to “keep every test case and time both versions on the same machine.”
2. **Review the work.** Inspect the agent’s steps. If an action needs approval, check what it would change before deciding.
3. **Check the result.** Open the task’s delivery report and compare test results and timings. If it only shows the new time, ask for a baseline run in the same conversation.

### [Start and manage Workbench](apps/workbench/README.md#统一启动命令)

The `loopx workbench` commands require macOS or Linux and
Node.js 24.21.0+. With npm available, `scripts/install-local.sh` builds Workbench
alongside the CLI. If you installed LoopX with pip, [install Workbench separately](apps/workbench/docs/install-agent.md#用-loopx-cli-管理-workbench)
with `--no-service` first.

To open a Goal, run `loopx workbench start --with-core` and follow the private
sign-in link. This reuses a running Core or starts one for this instance.
For Workbench alone, run `loopx workbench start`. Check the connection with
`loopx workbench status`. Once agents are idle, `loopx workbench stop` keeps
your history and stops only the Core it started.

Use `loopx workbench start --autostart` to start at login and
`loopx workbench stop --disable-autostart` to remove that registration.

<a id="research-workbench"></a>

### Research that can continue

<a href="https://github.com/user-attachments/assets/543af0b1-c3d4-4cfb-aedd-a68563a20601"><img src="docs/assets/personal-workspace/research-workbench-hero.webp" alt="LoopX 2.0, the long-horizon research workbench for enterprise teams, research organizations and independent builders; recorded research history with count ribbons redrawn to scale in a labelled App frame" width="960"></a><br>
<sub><a href="https://github.com/user-attachments/assets/543af0b1-c3d4-4cfb-aedd-a68563a20601">Watch the research-workbench film · 86s</a> · <a href="docs/assets/personal-workspace/loopx-research-films.md">transcripts, subtitles and sources</a>. Recorded App excerpts, synthetic examples and illustrations are labelled.</sub>

Open a Goal to inspect its work, responsible Agents and recorded Explore history.
Use **Deep analysis** to inspect a registered trajectory, its citations, native
outcome readback and separately measured costs. Research also shows source-bound
[human attention](docs/reference/trajectory-assessment.md#human-attention-in-research-optional),
with recorded inputs, timing coverage and inspectable optimization points. An Agent prepares the source;
opening a page or reading a result does not start a model call. Explicit analysis
uses the configured host and account.

Keep supported, refuted and unknown findings visible. Inspect why an approach
changed or continued, then carry the evidence into the next attempt.

### Meet the Personal Agent Workspace

Keep long-horizon goals in one local-first workspace. Goals, attention,
conversations, tasks, files, schedules, and recovery stay durable across days,
restarts, and harnesses. Reopen a project, inspect the previous turn’s state
and evidence, and continue the next permitted action.

For a new default Codex Goal, review the task and workspace permission before
confirming **Create Goal and start first run**. The original task continues in
its original conversation when independent checks and allowance are ready;
ordinary messages remain read-only. Follow the [workspace guide](docs/guides/personal-workspace-user-guide.md#在原对话执行已检查的任务--run-the-checked-original-task)
for waiting, result readback and recovery.

LoopX brings these long-horizon control states into the Personal Workspace. It gives you one place to:

- see what needs you, what is running, what is being watched, and what is
  scheduled or stopped;
- configure Goal capabilities, distinguish machine defaults from Goal overrides,
  and preview changes before applying them;
- steer a live turn, queue a message, or use the async inbox from a connected
  Lark conversation with explicit Goal/Agent/session routing;
- inspect deliverable files, periodic reports, and their supporting evidence;
- continue across Codex, Claude Code, direct-model, and other registered Agent
  sessions without losing Goal state or evidence;
- review protected changes through typed preview, explicit confirmation, and
  receipts while LoopX state—not the browser—remains authoritative.

For Manager group conversations, LoopX keeps message visibility separate from
Turn authority; see the bilingual [Lark Manager context and authority
contract](docs/reference/protocols/lark-manager-context-authority-v0.md).

`loopx dashboard` is deprecated and points to `loopx workbench start --with-core`
(pass `--legacy` only as an explicit temporary fallback). You can also download
native desktop previews from the [current release](https://github.com/loopx-project/loopx/releases/latest);
they reuse the same loopback services and Goal state. Apple Silicon macOS supports
signed App updates that pair the shell with its bundled runtime, plus repair and
recovery. Python 3.11+ is required; the App is ad-hoc signed, not notarized.
Windows NSIS preview installers support the same signed update flow on the main
channel, with a separately installed CLI; the stable channel and MSI installs stay
manual, App rollback and repair are unavailable, and the installer carries no
Authenticode certificate (Windows may show a SmartScreen prompt).
[Desktop installation, updates, and source development](apps/desktop/loopx-control-plane/README.md).

<img src="docs/assets/personal-workspace/capability-1.0.webp" alt="Real Workspace recording: configure child-task capacity and allowed responsibility domains" width="960">

<details>
<summary>Capability settings and reproducible workspace scenarios</summary>

From a source checkout, run `python -m demo.workspace serve` to explore a community
event, a home-energy comparison, and a neighborhood website release. Each has four
work roles, 18 tasks, two decisions, and two watches. The screenshot above comes
from this reproducible workspace. [Scenarios and replay instructions](demo/workspace/README.md).

</details>

[Watch the full 32-second walkthrough](docs/assets/personal-workspace/loopx-dashboard-launch.mp4)
· [Read the workspace guide](docs/guides/personal-workspace-user-guide.md)
· [Try the five-minute tour](docs/guides/personal-workspace-trial-guide.md)

## Try LoopX

Choose a walkthrough with a result you can inspect:

| Start with | What you'll do |
| --- | --- |
| [Your first bug-fixing loop](docs/guides/first-bugfix-loop.md) | Reproduce two bugs in a small Python project, let the Agent fix them, then check the tests and patch. |
| [Long-running coding work](docs/guides/long-running-coding-agents.md) | Fix an issue or keep improving your own repository, with review, evidence and recovery across sessions. |
| [Personal Agent Workspace (中文)](docs/guides/personal-workspace-user-guide.md) | Follow the illustrated guide to manage projects, conversations, tasks and delivered results in the App. |

### Start From Your Agent

After the [quick start](#quick-start), use the entry for your host in a
session opened on your project:

| Host | Start and confirm continuation |
| --- | --- |
| Codex App | `$loopx <complex task>`; confirm the [heartbeat automation is saved](docs/guides/first-bugfix-loop.md#confirm-that-it-actually-started). |
| Codex CLI | `$loopx <complex task>`; activate the generated [native `/goal`](docs/product/runtimes/codex-cli/codex-cli-packaged-install.md#current-user-path) in the same session. |
| Claude Code | `/loopx <complex task>`; follow the [loop driver setup](docs/guides/newcomer-command-path.md#choose-the-loop-driver) for recurring work. |
| DeepSeek Harness | Install the [native DSH plugin](packages/dsh-loopx-plugin/README.md), select the `loopx` skill, then describe the task |

LoopX reuses existing project state or connects the project, plans the work as
Todos and guides host activation. Ask your Agent to confirm the active Goal,
next Todo and continuation mechanism; a setup packet alone is not an active loop.
Keep the host available for continued work. `loopx status` shows the Goal,
decisions waiting for you and the next Todo; `loopx doctor` diagnoses the install.

[Installing LoopX](docs/guides/installing-loopx.md) covers native Windows, `pipx`,
upgrades, rollback and uninstall.

**Upgrading from 1.x?** Read the [2.0 migration and recovery guide](docs/product/releases/v2.0.0.md) before continuing existing Goals.

<details>
<summary><b>Other hosts, loop drivers and custom runners</b></summary>

| Host | Recommended start | Loop driver |
| --- | --- | --- |
| Codex App | `$loopx <complex task>`, or choose `loopx` from `/skills`, in a thread opened on the project. | Codex App heartbeat automation, refreshed from `quota should-run.scheduler_hint` |
| Codex App over SSH | `loopx agent-onboard --agent-type codex-app-ssh --project .` | The returned visible `/goal <task_body>` |
| Codex CLI | Start `codex` in the project, then `$loopx <complex task>` or `/skills`. | Visible `/goal <task_body>`; no hidden headless execution by default |
| Claude Code | Install the opt-in adapter, then run `/loopx <task>` followed by `/loop`. | Native Claude Code `/loop` gated by LoopX |
| KunlunCode | Run `loopx-kunluncode connect --project . --goal-id <goal-id> --agent-id <registered-agent-id>`, add a bounded todo, then run `loopx-kunluncode run --project .`. | Native Goal Pro through app-server; LoopX writes completion and quota only after strict verification |
| OpenCode | Install the static command facade; opt in to `--with-goal-bridge` for recurring goals. | OpenCode command facade and explicit goal bridge |
| Pi | Install the opt-in goal extension with `loopx slash-commands --install --surface pi`, then use `/loopx <task>` from a trusted Pi session. | Visible Pi goal extension gated by LoopX quota (`loopx_goal_activate` + `agent_settled` continuation) |
| ZCode | Install the skill facade with `loopx slash-commands --install --surface zcode`, then invoke the `$loopx` skill (or `/loopx <complex task>`) from a ZCode session in the project. | The ZCode session's own turn loop; every continuation enters through `quota should-run` |
| Antigravity CLI (agy) | Install the skill facade with `loopx slash-commands --install --surface agy`, then invoke the `loopx` skill (or `/loopx <complex task>`) from an `agy` session in the project. | The session's native `/goal` loop (audited until `<!-- GOAL_COMPLETE -->`) with `schedule` self-wakes while the session lives; the facade instructs every turn/wake to re-enter through `quota should-run` — advisory pacing, not a host-enforced gate |
| Kiro CLI | Install the skill facade with `loopx slash-commands --install --surface kiro-cli`, then run `/loopx <complex task>` from a `kiro-cli` session in the project. | The session's native `/goal --max <N> <task_body> Done when: <criteria>` loop, with the acceptance criteria stated inside the goal statement because the host derives them from it, bounded by the host's own iteration budget (default 5) and settled through the built-in `goal` completion contract; the facade instructs every turn and iteration to re-enter through `quota should-run` — advisory pacing, not a host-enforced gate |
| DeepSeek Harness (dsh) | Install the [native DSH plugin](packages/dsh-loopx-plugin/README.md), select the `loopx` skill, and describe the task. The [dsh goal-mode adapter](loopx/hosts/dsh/README.md) remains available for headless turns. | Native same-session continuation and GoalBar, or headless dsh segments; both remain gated by LoopX authority |
| Cursor, shell, or custom runner | `loopx start-goal --guided --project . --goal-text "<task>"`, or call LoopX from your runner. | Your shell, scheduler, or runner |

The exact, copy-ready setup messages and host recovery paths live in
[Getting Started](docs/guides/getting-started.md). Host integrations can inspect
the [Codex App host command registry contract](docs/reference/protocols/codex-app-host-command-registry-v0.md),
the [Codex CLI packaged install path](docs/product/runtimes/codex-cli/codex-cli-packaged-install.md),
the [Claude Code adapter](loopx/hosts/claude_goal_mode/README.md), the
[KunlunCode native Goal adapter](loopx/hosts/kunluncode_goal_mode/README.md), the
[Kiro CLI goal-mode adapter](loopx/hosts/kiro_cli/README.md), or the
[DeepSeek Harness turn adapter](loopx/hosts/dsh/README.md).

See the [60-second DSH × LoopX Replan recording and reproducible
fixture](docs/showcases/cases/dsh-loopx-replan-demo.md) for the native path:
install the plugin, select one skill, change a material constraint, and inspect
the preserved decision trail.

For custom runners, start with the
[minimal custom runtime example](docs/guides/minimal-custom-runtime-example.md)
(`python3 examples/custom-runtime-minimal-cli-turn-smoke.py`), then the full
[Embed LoopX in Your Agent Runner](docs/guides/custom-agent-runner-integration.md)
guide and the [worker bridge install contract](docs/integrations/worker-bridge-install-contract.md).
The core tick is deliberately small:

```text
loopx quota should-run      # should this registered agent act now?
loopx todo claim            # who owns this slice?
loopx todo update           # what changed?
loopx refresh-state         # what should the next turn see?
loopx quota spend-slot      # account for a completed, validated slice
```

Clone-based install is only for contributors who want the live canary wrapper:

```bash
git clone https://github.com/loopx-project/loopx ~/loopx
~/loopx/scripts/install-local.sh
loopx doctor
```

</details>

### First-Run Feedback

If LoopX works for you, a one-minute public issue helps us learn what a real
first run looks like. It is optional, contains no telemetry, and should not
include logs, paths, credentials, internal project names, or goal contents:

- [First-run feedback](https://github.com/loopx-project/loopx/issues/new?template=first_run.yml)
- [Usage story for longer runs](https://github.com/loopx-project/loopx/issues/new?template=usage_story.yml)

`loopx first-run-report` prints the same prefilled link locally without
sending anything.

Basic usage statistics default on after first-use disclosure: a daily random-ID
heartbeat for platform support and continued use, plus separate ID-free CLI
counts. No content is collected. Disable both in Settings → Capability Center
or with `loopx usage-ping disable` / `LOOPX_USAGE_PING=0`; inspect payloads with
`loopx usage-ping status`. See [Basic usage statistics](docs/reference/usage-ping.md).

<a id="see-it-in-action"></a>

## Evidence

<a id="lhtb-results"></a>

### LHTB: Higher Mean Reward With the Same Model

**LoopX 1.0.3 Heartbeat reaches 0.4948 mean reward across 46 matched tasks:**
**+17.3% over Plain Codex** and **+10.6% over native Codex Goal**.
All three use GPT-5.6 Sol, max reasoning effort, and disabled Web Search.
[Long-Horizon Terminal-Bench](https://zli12321.github.io/LHTB/index.html) goes beyond coding: these tasks span research
reproduction, scientific simulation, multimodal analysis, professional
workflows, games, and systems work.

| Execution mode | Mean reward ↑ | Strict pass rate (≥0.95) | Pass rate (≥0.80) |
| --- | ---: | ---: | ---: |
| Plain Codex | 0.4218 | 7/46 (15.2%) | 12/46 (26.1%) |
| Native Codex Goal | 0.4475 | 4/46 (8.7%) | 14/46 (30.4%) |
| **LoopX 1.0.3 Heartbeat** | **0.4948** | **7/46 (15.2%)** | **15/46 (32.6%)** |

The ≥0.80 threshold is a supplementary, post-hoc view; ≥0.95 remains the
benchmark's strict solved threshold. No score in this study equals 0.80, so
these counts also match the study brief's >0.80 view.

Against native Goal, task-level rewards improve on **23**, tie on **13**, and
regress on **10** tasks. Strict solves match Plain Codex. Mean reward also credits partial progress.

One effective trial per task and mode; designated replacement trials and
unequal runtime/budgets, including longer budgets for some Heartbeat replacements.
These are observed system results.

[Interactive results, task comparisons and methodology](https://loopx-project.github.io/loopx/benchmarks/lhtb/)
· [Five-arm study and limits](benchmark/LHTB/studies/five-arm-gpt56sol-max/README.md)
· [Public task-level scores](benchmark/LHTB/studies/five-arm-gpt56sol-max/data.json)

Beyond benchmarks, LoopX also has inspectable long-running project evidence.
The public OpenViking contribution sequence spans
**200+ hours of elapsed loop lifetime**, preserving
bounded turns, decisions, and evidence updates. This measures wall-clock project
time, not continuous model execution or unattended production autonomy. Open
the visual to inspect the public-safe task graph, evidence branches, and
cross-turn decisions; the case states its source and reproducibility boundary.

### Open-Source Issue Fix

**200+ hour public contribution arc: PR delivery and reusable fix knowledge
evolve together.**

<a href="docs/assets/long-running-loop-openviking-trajectory.png">
  <img src="docs/assets/long-running-loop-openviking-trajectory.png" alt="Open-source issue-fix trajectory linking focused PR delivery with reusable LoopX capabilities" width="760">
</a>

<details>
<summary>Contribution sources and evidence boundary</summary>

LoopX's creator uses this path as an
[OpenViking contributor](https://github.com/volcengine/OpenViking/pulls?q=is%3Apr+author%3Ahuangruiteng).
The represented public contribution sequence spans more than 200 elapsed hours
from its first PR creation to the latest represented review or update. The
[Issue-Fix capability](loopx/capabilities/issue_fix/README.md) keeps rolling
repository context, revision-stamped fix knowledge, and reviewer-facing
preferences separate; linked PRs plus current checkout source and tests remain
authoritative.

</details>

### Used In Real Projects

- **Independent user · `>13h` C++ accuracy run.** The user reported that a
  multi-stage task stayed aligned, triggered public research, adopted a
  [public code-memory tool](https://github.com/DeusData/codebase-memory-mcp),
  and improved final precision. [Read the evidence boundary](docs/showcases/cases/independent-cpp-accuracy-long-run.md).
- **Independent user · `4d` unattended run.** The user reported four days
  without human intervention, useful ongoing work, and a periodic report
  surface. [Read the redacted case](docs/showcases/cases/independent-four-day-unattended-agent.md).
- **Independent user · `7` merged PRs.** A LoopX-attributed Engine refactor is
  visible in a [public issue](https://github.com/zilliztech/mfs/issues/166) and
  seven merged PRs; attribution and the reported `1B+` token scale remain user
  reports. [Inspect the case](docs/showcases/cases/independent-public-engine-refactor.md).
- **Independent user · vLLM optimization merged upstream.**
  [Zheng Cai](https://x.com/zigzagcai/status/2109952174822408443) reports using
  LoopX as the workflow engine for profiling, research, experiments, and
  correctness checks. [vLLM PR #54951](https://github.com/vllm-project/vllm/pull/54951)
  merged a sparse-indexer optimization; its reported **32.59%** total-token
  throughput gain is for GLM-5.3-Flash at 1M input tokens, 4×H200, TP4, C1.
  [Inspect the workflow, full conditions, and evidence boundary](docs/showcases/cases/independent-vllm-long-context-optimization.md).

These are four featured independent-user cases, not the full inventory. Browse the
[complete Showcase catalog](docs/showcases/README.md) for contributor cases,
creator dogfooding, reproducible demos, and explicit evidence-strength labels.

### Exploratory Benchmark Studies

- **[SWE-Marathon](https://loopx-project.github.io/loopx/benchmarks/swe-marathon/):**
  Five execution modes on 15 matched tasks compare self-verification, scores,
  and cost. More self-verification did not consistently yield higher scores.
- **[LHTB × LoopX](https://loopx-project.github.io/loopx/benchmarks/lhtb/):**
  The [results above](#lhtb-results) lead into five execution mechanisms,
  task-level comparisons, regressions, and exploratory task-type analysis.
- **[DeepSWE behavior analysis](https://loopx-project.github.io/loopx/benchmarks/deepswe/behavior-discovery/)** (Chinese):
  Selected cases examine how domain hints relate to requirement retention and
  verification choices, offering mechanism hypotheses for further testing.

SWE-Marathon and LHTB have one effective trial per task and mode; DeepSWE uses
selected cases and post-hoc analysis.

More inspectable surfaces:

- the [public homepage](https://loopx-project.github.io/loopx/) for the product
  narrative, quick start, and long-running evidence;
- the [complete Showcase catalog](docs/showcases/README.md) and its
  [bilingual hosted index](docs/showcases/index.html);
- the [Agent collaboration guide](docs/product/use-cases/cross-runtime/README.md) for dependent artifacts, independent review and returned results;
- the public [user manual](https://my.feishu.cn/wiki/CaL5wMk9ui17ngkWzeUcMlAYnZg).

<a id="capability-surface"></a>

## Capabilities

Start with the outcome you need. Optional capabilities reuse the same Goal,
work ownership and evidence; check their support and permission boundaries.

### Product Capability Paths

Capabilities turn those generic primitives into outcome-owned work lanes. Start
from the outcome, then inspect the current registered implementation and its
write boundary:

| You need to... | Capability | Start with |
| --- | --- | --- |
| Turn a public issue into a reviewable, evidence-backed change | [Issue Fix](loopx/capabilities/issue_fix/README.md) | `loopx capability show issue-fix --format json` |
| Qualify the exact final diff before delivery | [Change Quality](loopx/capabilities/change_quality/README.md) | `loopx capability show change-quality-qualification --format json` |
| Notice busy-but-off-goal work rounds before the periodic review | [Progress-Review Sentinel](loopx/capabilities/progress_review/README.md) | `loopx capability show progress-review-sentinel --format json` |
| Preserve a changing stack of already reviewed branches | [Integration Branch](loopx/capabilities/integration_branch/README.md) | `loopx capability show integration-branch-reconcile --format json` |
| Explore uncertain research without losing hypotheses and findings | [Explore](loopx/capabilities/explore/README.md) | `loopx capability show explore --format json` |
| Rebase decisions on current evidence and verified outcomes | [Decision Context](loopx/capabilities/decision_context/README.md) | `loopx capability show decision-context --format json` |
| Produce scheduled or progress-triggered reports with receipts | [Periodic Report](loopx/capabilities/periodic_report/README.md) | `loopx capability show periodic-report --format json` |

Run `loopx capability list --format json` for the authoritative catalog in the
installed release. A capability detail reports its user value, maturity,
provider readiness, entry commands, write boundaries, protocols, and durable
validation. Browse the [human-readable capability index](loopx/capabilities/README.md)
to choose by outcome; use [Extensions and Capabilities](docs/reference/extensions.md)
when installing or building a provider.

### Core Control-Plane Promises

The Kernel folds its mechanics into five questions. Each question delivers one
product promise on top of any agent harness: objective → long-horizon state;
next → semantic decisions; human judgment → human-agent collaboration;
evidence → recovery; continuation → governance.

| Question | What LoopX keeps visible |
| --- | --- |
| What is the objective? | The active goal, explicit scope, and current authority. |
| What happens next? | Ordered user and agent todos, ownership, claims, and leases. |
| What needs human judgment? | Concrete user gates instead of a vague "waiting for owner." |
| What evidence changed? | Compact run history, validation, blockers, and accepted writeback. |
| May the loop continue? | Quota, capabilities, safe fallback, scheduler hints, and stop conditions. |

Preview a Goal stop with `loopx goal-lifecycle --goal-id <id> --operation stop`;
use `--operation resume` to restore eligibility. Apply the transition with
`--actor-kind owner --execute`, retaining a fresh `--expected-state-fingerprint`
when supplied by the Goal actions view. The ordinary and standalone
[`loopx-core`](packages/loopx-core/README.md) CLI use the same lifecycle owner.

<details>
<summary>Architecture, control-plane surfaces and runtime responsibilities</summary>

LoopX keeps the architecture explicit so the same governed outcome can survive
a change of agent harness or external provider. The terms describe different
boundaries rather than interchangeable kinds of plugin:

| Boundary | Meaning | Go deeper |
| --- | --- | --- |
| **Kernel** | Owns durable goal, todo, gate, evidence, quota, recovery, and scheduling truth. | [Architecture](docs/architecture.md) |
| **Capability** | Defines a stable, provider-neutral contract for producing one bounded, verifiable caller outcome from LoopX state. | [Capability catalog](loopx/capabilities/README.md) |
| **Provider** | Calls an external system or local implementation and returns bounded observations, effect results, and readback. | [Provider responsibilities](docs/reference/extensions.md#runtime-responsibilities) |
| **Extension** | Packages and operates an optional provider through explicit install, readiness, enable, upgrade, disable, and rollback lifecycle. | [Extension lifecycle](docs/reference/extensions.md#runtime-lifecycle) |

Host declarations such as `--available-capability shell` describe observed
execution support. They are runtime capacities in this product map, not product
capabilities and not permission grants. The effective capability still applies
its own policy and authority checks before proposing a transition.

### Control-Plane Surface

| Surface | What it does | Start with |
| --- | --- | --- |
| Goal state and status | Tracks active state, todos, claims, gates, evidence, run history, and first-screen attention. | `loopx status`, `loopx diagnose`, `loopx review-packet` |
| Quota and interaction contract | Decides whether a turn should deliver, ask, wait, self-repair, or stay quiet. | `loopx quota should-run`, [quota allocation](docs/quota-allocation.md) |
| Agent runtime bridges | Keeps Codex App, Codex CLI, Claude Code, and generic workers aligned with the same guard. | `loopx heartbeat-prompt`, `loopx codex-cli-bootstrap-message`, `loopx worker-bridge` |
| Operator surfaces | Renders compact status without making the browser the state authority. | `loopx workbench start --with-core`, `loopx serve-status`, [legacy dashboard](deprecated/dashboard/README.md) |
| Session dash snapshot | Renders a one-shot self-contained HTML or JSON progress snapshot from Core status projections (`loopx dash` live polling is deprecated for Workbench). | `loopx dash generate`, [session dash design](docs/product/surfaces/session-dash-panel-design.md) |
| External projections | Projects todos and gates into collaboration surfaces while LoopX remains authoritative. | `loopx lark-kanban`, [Lark Kanban adapter](docs/integrations/lark-kanban-control-plane-adapter.md) |
| Domain capabilities | Packages repeatable work lanes such as issue fixing, content operations, value connector planning, ML experiment advice, benchmark evidence, and Explore. | `loopx issue-fix`, `loopx content-ops`, `loopx value-connectors`, `loopx ml-experiment`, `loopx benchmark`, [Explore](loopx/capabilities/explore/README.md) |
| Experimental context learning | Lets named registered agents trial provider-neutral Reward Memory through ignored, default-off project configuration. OpenViking is one provider option. | `loopx reward-memory experiment-status`, [Reward Memory architecture](loopx/capabilities/reward_memory/README.md) |
| Governance patterns | Captures reusable routing, gate, evidence, projection, and planning shapes. | [interaction patterns](docs/concepts/interaction-pattern-catalog.md), [state model](docs/state-interaction-model.md) |

The shipped primitives include lifetime goals, concrete user gates, audited safe
fallbacks, peer todo ownership, quota and steering, compact run history,
evidence-backed handoff, a read-first management surface, project-level value
signals, and public/private boundary checks.

### Runtime Responsibilities

| Role | Responsibility |
| --- | --- |
| **Agent** | Plans, analyzes, uses tools, and performs one bounded action through a host/runtime. |
| **Provider** | Calls external systems and returns observations, effect results, and readback. |
| **Capability** | Defines the caller outcome, normalizes provider output, validates it, and proposes a typed transition. |
| **Kernel** | Owns durable todos, gates, monitors, accepted writeback, quota, recovery, and scheduling. |

The execution path is `Agent -> Capability -> Provider`; the control path
returns `Provider readback -> Capability transition -> Kernel`. An extension is
how an optional provider is packaged and managed. See [Architecture](docs/architecture.md) and
[Extensions and Capabilities](docs/reference/extensions.md).

</details>

<details>
<summary>Personal agents, teams and self-improving workflows</summary>

### Personal Agents, Teams, and Self-Improving Workflows

[Meta Muse](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/),
[Grok Bot](https://x.ai/news/introducing-grok-bot), and
[Anthropic's *Building always-on agents*](https://claude.com/resources/articles/building-always-on-agents)
make persistent personal agents and sleep/wake event-driven runs a familiar product
and architecture model. LoopX approaches that space as an open, provider-neutral
[24/7 control plane](#always-on-agents) for agents you already run.

- **Personal agent:** use the shipped Workspace and connected Lark surfaces to
  inspect goals, steer work and resolve decisions. The
  [persistent steward and semantic handoff RFC](docs/architecture/rfcs/capable-manager-semantic-handoff-v0.md)
  extends this toward one capable front door for a team; the complete journey
  remains under qualification.
- **Agent team:** share goals without erasing worker ownership. Claims, evidence
  and explicit returns keep implementation and review connected. See the
  [three-agent collaboration demo](examples/collaboration-delivery/README.md)
  for a bounded example, including corrections and two review rounds.
- **Self-improving workflows:** connect feedback to the next attempt through
  [Reward Memory](loopx/capabilities/reward_memory/README.md), and evaluate
  candidate changes through [Explore](loopx/capabilities/explore/README.md).
  Both are optional. The link to **recursive self-improvement (RSI)** is the
  engineering loop—propose, test, review, retain.

A personal steward is an interaction role.
Background execution still needs an available host and configured runtime.
The [overall roadmap](docs/architecture/rfcs/loopx-overall-roadmap-v0.md)
separates shipped foundations from the next end-to-end acceptance milestones.

</details>

<a id="loopx-20-1"></a>
<a id="whats-new-in-20"></a>

<details>
<summary>2.0 background and migration</summary>

| A shared control plane | A long-horizon research workbench |
| --- | --- |
| TypeScript owns the migrated transactions, authority and recovery rules. Python retains real host/provider IO and specialized computation. | Follow a research question through delegated work, Explore history, artifacts, trajectory analysis and the next decision. |
| [Two months of engineering, source history and core statistics](https://loopx-project.github.io/loopx/blog/typescript-control-plane-refactor/) | [Watch the 86-second film](https://github.com/user-attachments/assets/543af0b1-c3d4-4cfb-aedd-a68563a20601) · [Read the analysis contract](docs/reference/trajectory-assessment.md) |

**Upgrading from 1.x?** 2.0 retires ordinary writes to unpromoted Markdown Goals.
Review the [migration and recovery guide](docs/product/releases/v2.0.0.md) before
continuing those Goals. Installation does not silently convert existing state.

</details>

## Advanced Paths

The first useful loop does not require every optional surface. Add these only
when the work needs them.

Inspect the current goal's read-only capability catalog before enabling an
advanced path:

```bash
loopx configure-goal --goal-id <goal-id>
```

Without `--execute`, this reports current/default state, fit, boundaries, and
copyable commands without changing project state.

### Recurring Work Presets

Safe presets cover daily triage, changelog drafts, and PR watching. Start with
the [beginner preset guide](docs/product/foundations/beginner-loop-presets.md).

```bash
loopx preset list
loopx preset show daily-triage
```

Preset inspection is read-only. For a connected recurring goal,
`loopx ready-score --goal-id <goal-id> --agent-id <agent-id>` reports whether
the loop is ready to run repeatedly.

### Governed Turns

LoopX can generate one pure, bounded turn decision from a validated receipt,
fresh quota state, and a provider-neutral budget. The current Codex CLI
quickstart and activation contract are documented in
[LoopX Turn for Codex CLI](docs/product/runtimes/codex-cli/loopx-turn-codex-cli-quickstart.md).

### Explore Graph and Harness

Explore is supported, optional, and default-off. It works best when a task has
a measurable offline evaluation, baseline, treatment, and guardrails; it is not
a substitute for production approval. Start with the
[Explore capability](loopx/capabilities/explore/README.md) and its
[Lark presentation mapping](loopx/capabilities/explore/README.md#presentation-sink-lark-mapping).

### Review Agent Work

Use `loopx review-packet` for a compact owner-facing view of decisions,
evidence, validation, and unresolved gates. The
[intelligent management surface](docs/product/surfaces/intelligent-management-surface.md)
describes the operator model; the
[project-level reward model](docs/product/foundations/project-level-reward-model.md)
describes conservative value signals across output quantity, quality, token
cost, and user attention cost.

For a concrete peer workflow, start with the
[Agent collaboration guide](docs/product/use-cases/cross-runtime/README.md):
a builder consumes an analyst's artifact, obtains independent review, handles
an owner correction and returns the checked result. The guide distinguishes
the runnable same-host example from the earlier cross-runtime design sketch.

### App and Projection Paths

- Local read-first UI: [dashboard guide](deprecated/dashboard/README.md)
- Public product overview: [public homepage](https://loopx-project.github.io/loopx/)
- Documentation portal: [hosted docs](https://loopx-project.github.io/loopx/docs/)
- Feishu/Lark projection: [Lark Kanban adapter](docs/integrations/lark-kanban-control-plane-adapter.md)
- Generic host integration: [integration guide](docs/integration.md)
- Custom multi-agent runner:
  [minimal custom runtime example](docs/guides/minimal-custom-runtime-example.md),
  then [custom runner integration](docs/guides/custom-agent-runner-integration.md)

Optional projections make state easier to inspect; they do not become the
source of truth.

### Operating and Recovery

Start daily inspection with:

```bash
loopx status
loopx history --goal-id your-project-goal
loopx quota should-run --goal-id your-project-goal
```

Automatic turns must check quota first and append spend only after validated
writeback. Quiet skips, preflight failures, and dry-run previews do not spend.
When a user gate blocks one lane, a separately audited safe fallback may
continue, but it must not bypass the gate.

Peer agents use `loopx todo claim` before delivery and `loopx todo update`
after validation so ownership and evidence remain visible.

Scheduler cadence follows `quota should-run.scheduler_hint`; installed Codex
App automations acknowledge the current hint through the returned
`ack_hint.cli_args`. Collision recovery, monitor semantics, self-repair, and
the exact operator commands are maintained in
[Getting Started](docs/guides/getting-started.md),
[Quota Allocation](docs/quota-allocation.md), and
[Long-Task Cadence Policy](docs/operations/long-task-cadence-policy.md).

Before publishing public docs or examples:

```bash
loopx check \
  --scan-path README.md \
  --scan-path docs/ \
  --scan-path examples/
```

## Current Technical Directions

LoopX has three active strategic programs plus an architecture and research
incubator. These are direction signals, not delivery promises; `main`, released
artifacts, and stable reference contracts remain the source of shipped truth.

- **Long-Horizon Benchmarks and Evidence:** reproducible capability evidence
  and controlled mechanism research across complementary benchmark
  environments. [Direction tracker](https://github.com/loopx-project/loopx/issues/3243)
- **Operator Surface and IM Integration:** an operator workspace, session
  records, and bounded collaboration surfaces. The Personal Workspace is
  shipped; unified steward, execution, and recovery journeys remain under
  qualification, with `@maxliux5` as implementation lead.
  [Direction tracker](https://github.com/loopx-project/loopx/issues/3244)
- **Shared Goal Authority and Cross-host Coordination:** provider-neutral
  coordination for explicitly shared goals, with NoKV as an unpromoted
  provider candidate rather than a new control-plane authority.
  [Direction tracker](https://github.com/loopx-project/loopx/issues/3245)
- **Architecture and Research Incubator:** Effect Program hardening,
  TypeScript parity migration, hierarchical stride, research exploration,
  human attention, artifact lifecycle, and memory utility work at explicitly
  different maturity levels.
  [Direction tracker](https://github.com/loopx-project/loopx/issues/3246)

Read the canonical
[Technical Directions map](docs/project/technical-directions.md) for stages,
promotion gates, contributor-safe cuts, and ownership boundaries. Use the
pinned [GitHub Discussion](https://github.com/loopx-project/loopx/discussions/2851)
for community discussion. Core control-plane reliability continues as the
shared foundation beneath these programs.

## Advanced Documentation

[Product website](https://loopx-project.github.io/loopx/) · [Blog](https://loopx-project.github.io/loopx/blog/) · [Developer Book](https://loopx-project.github.io/loopx/docs/book/en/)

Start with the path that matches your current task. Use the hosted
[documentation portal](https://loopx-project.github.io/loopx/docs/) for the
published docs site; the [documentation index](docs/README.md) remains the
complete source map. This list stays selective; each category index owns its
deeper documents and versioned protocols.

### Use and Operate

- [Getting Started](docs/guides/getting-started.md): install, connect,
  diagnose, daily workflow, heartbeats, dashboard, development, and commands.
- [User Manual](https://my.feishu.cn/wiki/CaL5wMk9ui17ngkWzeUcMlAYnZg):
  public onboarding, concepts, FAQ, and selected cases.
- [Operations](docs/operations/README.md): goal continuation, todo, cadence,
  attention, and authority workflows.
- [Quota Allocation](docs/quota-allocation.md) and
  [Heartbeat Automation Prompt](docs/heartbeat-automation-prompt.md): scheduler
  eligibility, spend, and scheduled continuation.
- [Dashboard](deprecated/dashboard/README.md) and
  [Status Data Contract](docs/status-data-contract.md): operator-facing state
  and projection contracts.
- [Release Readiness](docs/product/release-readiness.md): install/update paths,
  compatibility gates, release notes, and safe-to-depend-on surfaces.

### Understand the Control Plane

- [Architecture](docs/architecture.md): lifetime-goal invariant and kernel.
- [State Interaction Model](docs/state-interaction-model.md): actors, stores,
  interaction contract, and writeback.
- [Concepts](docs/concepts/README.md): reusable routing, gate, evidence,
  projection, and planning patterns.
- [Product Foundations](docs/product/foundations/README.md): Loop Engineering
  principles, project-level reward, and reward-style replanning.
- [Product Vision](docs/product/vision.md): the broader Loop Agent direction.

### Integrate and Extend

- [Integration Guide](docs/integration.md)
- [Minimal Custom Runtime Example](docs/guides/minimal-custom-runtime-example.md)
- [Custom Agent Runner Integration](docs/guides/custom-agent-runner-integration.md)
- [Integrations](docs/integrations/README.md): runtime, host, collaboration, and
  external-system adapters, including worker bridge and Lark.
- [Extensions and Capabilities](docs/reference/extensions.md)

### Build and Review LoopX

- [Developer Guide](docs/development/README.md): contributor workflows,
  benchmark development, documentation layout, and quality gates.
- [Reference and Protocols](docs/reference/README.md): stable contracts and
  versioned implementation protocols, including host command and reward memory
  architecture.
- [Control-Plane Developer Course](docs/development/control-plane-course/README.md):
  nine Chinese, code-led lectures.
- [Testing and Quality](docs/development/testing-and-quality.md): validation
  layers and risk-based checks.
- [Public/Private Boundary](docs/public-private-boundary.md): safe fixtures,
  examples, evidence, and publication.

### Inspect Outcomes

- [Showcase Catalog](docs/showcases/README.md): public-safe cases and evidence
  labels.
- [Research and Evidence](docs/research/README.md): benchmark investigations
  and source-backed findings.
- [Update Notes](docs/update-notes/README.md): public-safe progress notes.

### Project and Community

- [Current Technical Directions](docs/project/technical-directions.md)
- [Project Governance](.github/GOVERNANCE.md)
- [Contributing](CONTRIBUTING.md) and [Contributor Tasks](docs/development/contributor-tasks.md)
- [Authors and Contributors](docs/project/authors.md)
- [Project History](docs/project/history.md)
- [Name and Marks](docs/project/trademarks.md)
- [Brand Guide for External Use](docs/project/brand-guide.md): how projects and companies may reference LoopX, its integrations, and its artwork
- [ADOPTERS](ADOPTERS.md): voluntary self-attested adoption directory
- [Ecosystem Adoption](docs/community/ecosystem-adoption.md) - integrations,
  sampling, and derivatives we observe and track

## Partner Projects

LoopX welcomes collaboration with other open-source projects to build the
long-running agent ecosystem. Our confirmed partners include:

- [OpenViking](https://github.com/volcengine/OpenViking) - Self-evolving
  context database for AI agents
- [NoKV](https://github.com/NoKV-Lab/NoKV) - AI native distributed file system

## Current Status

LoopX is a usable local control plane for long-running agent work and is
entering broader adoption.

Today LoopX ships a durable state kernel for goals, typed todos and decision
scopes, peer claims and leases, evidence and writeback, quota-aware scheduling,
and cross-turn continuation. Guided start, recurring heartbeat, isolated Codex
CLI turns, evidence-backed Issue-Fix admission, optional Explore and auto
research paths, public validation canaries, and the multi-project Personal
Workspace all build on that shared control state.

Support levels remain explicit. The state and CLI contracts are the stable
center; several host integrations and advanced paths are optional, default-off,
or experimental.

Current investment is organized through the
[Technical Directions map](docs/project/technical-directions.md): long-horizon
benchmark evidence, operator surface and IM integration, shared-goal cross-host
coordination, and an explicitly staged architecture and research incubator.

<a id="contributing"></a>
<a id="community--feedback"></a>

## Community & Contributing

Help shape how long-horizon Agent teams work. Share a workflow, reproduce a
bug, build an integration, or show what your Agents accomplished. Code,
documentation, examples, reviews and carefully bounded evidence studies are
all welcome.

- **Learn:** [Documentation](https://loopx-project.github.io/loopx/docs/) ·
  [Blog](https://loopx-project.github.io/loopx/blog/) ·
  [Technical directions](docs/project/technical-directions.md).
- **Discuss and share:** ask questions, compare workflows and share projects in
  [GitHub Discussions](https://github.com/loopx-project/loopx/discussions).
- **Report a bug or suggest a feature:** open a
  [GitHub Issue](https://github.com/loopx-project/loopx/issues/new/choose) with
  your version, host/runtime, expected behavior and a public-safe reproduction.
- **Make your first contribution:** run the 5-minute neutral Standard Loop Packs
  quickstart (`loopx domain-pack list` · [CONTRIBUTING.md](CONTRIBUTING.md#5-minute-neutral-quickstart-standard-loop-packs))
  with zero Lark or cloud credentials, pick a public task from
  [Contributor Tasks](docs/development/contributor-tasks.md), or bring a
  self-contained fix. The [contribution guide](CONTRIBUTING.md) covers setup,
  validation and the PR process; larger changes start with a discussion.
- [**LoopX-SessionBench**](https://github.com/loopx-project/LoopX-SessionBench) measures session retrieval across long tasks.
  [Contribute a synthetic history or challenge a case](https://github.com/loopx-project/LoopX-SessionBench/blob/main/CONTRIBUTING.md) with your agent. Keep real sessions local.
- **Join the conversation:** [Discord](https://discord.gg/XmGgQyCFZd) ·
  [Lark](docs/assets/loopx-lark-developer-group.png) ·
  [WeChat](docs/assets/loopx-wechat-contact.png).

See [Support](.github/SUPPORT.md) for channel routing and official sources, and
our [Code of Conduct](CODE_OF_CONDUCT.md) for community participation.

<details>
<summary>Before sharing code, logs or examples</summary>

Keep `.loopx/`, legacy `.codex/goals/`, live `ACTIVE_GOAL_STATE.md`, raw Agent
sessions and benchmark traces, credentials, private logs, internal links,
sensitive user/team data and operator artifacts out of public contributions.

</details>

### Contributors

Thank you to everyone contributing code, documentation, bug reports, reviews
and real-world feedback. You help make long-horizon Agent work easier to run,
inspect and trust.

[![LoopX GitHub contributors](https://contrib.rocks/image?repo=loopx-project/loopx&columns=12&max=120)](https://github.com/loopx-project/loopx/graphs/contributors)

[All GitHub contributors](https://github.com/loopx-project/loopx/graphs/contributors) ·
[Authors and contribution records](docs/project/authors.md) ·
[Governance](.github/GOVERNANCE.md) · [Project history](docs/project/history.md) ·
[Name and marks](docs/project/trademarks.md).

### Community chats

<p align="center">
  <a href="docs/assets/loopx-lark-developer-group.png"><img src="docs/assets/loopx-lark-developer-group.png" alt="LoopX Lark developer group QR code" width="280"></a>
  <a href="docs/assets/loopx-wechat-contact.png"><img src="docs/assets/loopx-wechat-contact.png" alt="LoopX WeChat contact QR code" width="220"></a>
</p>
<p align="center">
  <sub><strong>Lark:</strong> scan to join directly<br><strong>WeChat: <code>huangrt00</code></strong> · mention LoopX in the friend request</sub>
</p>

## Star History

<p align="center">
  <a href="https://github.com/loopx-project/loopx/stargazers"><img src="https://loopx-project.github.io/loopx/site-assets/star-history.svg" alt="LoopX GitHub star history from verified snapshots" width="800"></a><br>
  <sub>Generated every six hours from GitHub's official stargazer timestamps using a repository-authorized workflow. A snapshot is published only when the fetched rows match GitHub's current star count; GitHub's image cache may delay refreshes.</sub>
</p>

## License

Copyright 2026 LoopX contributors. Created by
[`@huangruiteng`](https://github.com/huangruiteng); see the public
[creator and contributor record](docs/project/authors.md).

Apache License 2.0 beginning with `v0.4.8`. See [LICENSE](LICENSE) and
[NOTICE](NOTICE). Releases through `v0.4.7` remain under their original MIT
terms; the historical text and notice are preserved in
[LICENSE-MIT](LICENSE-MIT). The [licensing policy](docs/project/licensing.md)
explains the version, contribution, patent-grant, and open-core boundaries.

You must not use AI generation, code rewriting, cross-language translation,
or project renaming as grounds to remove or evade copyright, attribution, or
NOTICE retention requirements under the applicable license. If the distributed
material is a derivative work of LoopX, those obligations still apply. This
clarification does not restrict modifications or redistribution permitted by
the applicable license. See [reuse and attribution](docs/project/licensing.md#reuse-ports-and-attribution)
and [name and marks guidance](docs/project/trademarks.md); a derivative
distribution must not be presented as an official LoopX release.

[osai-verify: eb42dd9cf910399988f0]: #
