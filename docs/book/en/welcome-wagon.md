# Welcome Wagon: From Reader to Participant in 30 Minutes

<!-- welcome-wagon:small-first-outcome -->

Run one test, then check the result from the same Goal. Or [pick another route](#choose-finish-line).

!!! tip "Highlights · v2.4.5 → v2.4.9"

    **[For Agent](#for-agent)** · After a managed handoff, check the working directory and reuse verified results.

    **[For Human](#for-human)** · Find Steward chats in their own sidebar section, reorder queued requests and inspect Antigravity subagents.

    **[Review changes](#review-changes)** · Compare the turn’s diff in Loop or Goal with the test report. [Upgrading an existing project?](#install-cli)

<!-- welcome-wagon:four-routes -->

<div class="grid cards" markdown>

-   :material-play-circle-outline: **Run it once**

    Install LoopX, connect your own project, and inspect the first state.

    **About 15 minutes · Outcome: a recoverable Goal**

-   :material-message-text-outline: **Share feedback**

    Submit a sanitized first-run report, question, or longer usage story.

    **About 10 minutes · Outcome: actionable public feedback**

-   :material-source-pull: **Make a contribution**

    Choose one bounded task and complete the smallest change and validation.

    **About 45–60 minutes · Outcome: a reviewable PR**

-   :material-comment-check-outline: **Review something**

    Comment on an RFC, Issue, or PR with evidence before writing code.

    **About 30 minutes · Outcome: a review that advances a decision**

</div>

## Choose Your Finish Line {#choose-finish-line}

| What you want to do | Completion evidence | Start here |
| --- | --- | --- |
| Decide whether LoopX fits your project | `doctor` passes, project state is readable, and local state stays out of Git | [Route A](#run-once) |
| Tell maintainers what worked or blocked you | A minimal, public-safe, reproducible report | [Route B](#share-feedback) |
| Submit your first code or documentation change | Clear outcome, bounded diff, validation, and DCO sign-off | [Route C](#first-contribution) |
| Participate in architecture or direction | Separate shipped facts from proposals and identify evidence, risk, or a smallest slice | [Route D](#review-path) |

The routes are independent. A user does not have to become a code contributor, and contributions are not
limited to Kernel changes. Reproductions, documentation, deterministic fixtures, community answers, and
design reviews all count.

## Shared Starting Point: Inspect Before Writing {#inspect-first}

<!-- welcome-wagon:inspect-before-write -->

New to the CLI? Start with [installation](#install-cli). Already using the desktop app?
Go to [Workbench](#for-human). For an existing CLI install, run these in the project root:

```bash
loopx --version
node --version
loopx doctor
git status --short --branch
```

The CLI requires Python 3.11+ and Node.js 24.21.0+. If `doctor` fails, repair the installation
through [Installing LoopX](/loopx/docs/guides/installing-loopx/) before writing project state in a broken
environment.

<!-- welcome-wagon:public-private-boundary -->

Never put credentials, private project names, internal links, absolute machine paths, raw transcripts,
`.loopx/`, `.loopx/goals/`, or unsanitized logs in public feedback or contributions.

## A. Run LoopX Once {#run-once}

<!-- welcome-wagon:run-first-goal -->

### 1. Install or upgrade the CLI {#install-cli}

```bash
python3 -m pip install --upgrade loopx
loopx workflow-skills --install
loopx --version
loopx doctor --deep --installation-only
```

Restart your host to reload the skills. The installation check covers the package and toolchain.
If `doctor` flags overlapping standard and Core installs, resolve that conflict before connecting.

**Upgrading from v2.4.5 to v2.4.9?** You can upgrade directly. In your existing project,
run `loopx doctor` and `loopx status`. If your Goal and Todos are present, continue there.
If they are missing, check the project directory and CLI version before creating anything.
The optional Node.js Chat gateway can stay off.

### 2. Connect a project for the first time

```bash
cd /path/to/your-project
loopx connect --dry-run
```

Review the proposed writes. If the target and changes are correct, continue:

```bash
loopx connect
loopx status
```

If the project has no Goal to continue, ask your current Agent to run:

```text
$loopx <a cross-session task with a verifiable finish condition>
```

Use `$loopx` in Codex and `/loopx` in Claude Code. For other hosts, see the
[Newcomer Command Path](/loopx/docs/guides/newcomer-command-path/).

<!-- welcome-wagon:verify-first-goal -->

### 3. Verify the outcome, not only the exit code

A successful first run should prove at least:

- `loopx doctor` checks the release, skills, and Effect runtime; for
  Host-specific checks, first use `loopx agent-onboard --list-agent-types` to
  select the exact type, then run `loopx doctor --agent-type <agent-type>`;
- `loopx status` shows the exact Goal, progress, and next action if any;
- `.loopx/`, `.loopx/goals/`, and `.local/` remain outside Git;
- the current Host loop driver is active, or the output gives an explicit manual start step;
- Goal selection, identity takeover, credentials, and external writes stop at a Gate.

See [Connect an existing Git project](chapters/05-connect-existing-project.md) for the complete Agent
onboarding contract.

### For Agent · Record a result someone can check {#for-agent}

Use the Goal from route A. For a first task, try this in your host:

> Find a documented way to run one test. Run it from the project root
> and report which test ran. Leave the source and dependencies unchanged.

Check the active Goal with `loopx status`. In the Todo delivery report, include
the working directory relative to the project, the exact command, the test name
and the observed result. If the runner selected zero tests, report that gap even
if it exited successfully. If a dependency is missing, name it and ask before installing.

If you take over a managed session after a [v2.4.9](https://github.com/loopx-project/loopx/releases/tag/v2.4.9)
handoff, check the active checkout and the last verified turn first. If the test
already ran and only its name is missing, recover it from the output before rerunning.

### For Human · Review the same Goal in Workbench {#for-human}

**Desktop:** Open **LoopX.app**.

**CLI on macOS or Linux:** [Install Workbench separately](https://github.com/loopx-project/loopx/blob/main/apps/workbench/docs/install-agent.md)
with `--no-service` if needed. Run `loopx workbench start --with-core` and open
the private sign-in link locally. Keep it out of screenshots and feedback.

1. Select the project and Goal from route A. If the Goal is missing, compare
   `loopx status` in the project with the project open in Workbench before creating another Goal.
2. In the main conversation, check any pending approval against the task.
   A request to install dependencies goes beyond this exercise.
3. Open the Todo’s delivery report. Can you identify the test and rerun it?
   If all you see is “passed”, reply in the same conversation:
   “Please add the exact command, test name and number of tests run.” Check the updated report.

#### Review changes against the report {#review-changes}

Since [v2.4.8](https://github.com/loopx-project/loopx/releases/tag/v2.4.8),
both Loop and Goal views show the turn’s Git or worktree diff. For this exercise,
check for unexpected source or dependency edits. An empty diff alone cannot prove the test ran.

**Follow up while the Agent works.** In [v2.4.9](https://github.com/loopx-project/loopx/releases/tag/v2.4.9),
the sidebar separates Steward chats from regular sessions. Queued messages enter the conversation history when they leave the queue. Return to the original
thread. If two requests are queued, drag “Check which test ran” above “Summarize
the result”. With Antigravity, you can also inspect a subagent in the Loop view.

**Review screenshots together.** If the test fails only in the UI, send the expected and actual
screenshots together and ask the Steward to identify the first visible difference. Since
[v2.4.6](https://github.com/loopx-project/loopx/releases/tag/v2.4.6), Steward, Core chat and Lark
support up to 20 images totaling 40 MiB per message. Redact private details first.

Workbench is experimental. Opening it keeps the current host in charge of its session.
You can continue in that host if the UI gets stuck.

## B. Share One Real Experience {#share-feedback}

<!-- welcome-wagon:share-feedback -->

You do not need to fix code first. High-quality feedback is a contribution.

```bash
loopx first-run-report
```

The command prints a local environment summary and a prefilled Issue link. It sends **no telemetry**.
Review the draft and remove anything that should not be public before submitting it.

<!-- welcome-wagon:route-community-channel -->

| Your situation | Use this route | Include |
| --- | --- | --- |
| First installation or connection | [First-run feedback](https://github.com/loopx-project/loopx/issues/new?template=first_run.yml) | Version, OS, Host, and completed steps |
| A run lasting hours or days | [Usage story](https://github.com/loopx-project/loopx/issues/new?template=usage_story.yml) | Duration, capabilities, recovery, and outcome |
| Reproducible incorrect behavior | [Bug report](https://github.com/loopx-project/loopx/issues/new?template=bug_report.yml) | Minimal reproduction, expected/actual behavior, sanitized diagnostics |
| Usage or design question | [GitHub Q&A](https://github.com/loopx-project/loopx/discussions/categories/q-a) | Goal, current version, and attempted route |
| A public workflow or outcome | [Show and tell](https://github.com/loopx-project/loopx/discussions/categories/show-and-tell) | What ran, evidence, and limitations |

For informal conversation, join [Discord](https://discord.gg/XmGgQyCFZd). Chat is useful for exploration;
final bugs, decisions, and reproducible conclusions should return to an Issue, Discussion, PR, or
versioned document.

## C. Make Your First Contribution {#first-contribution}

<!-- welcome-wagon:find-current-work -->

### 1. Start from current work

A self-contained fix for a reproduced bug, an agreed request or a concrete maintenance task
can go straight to a PR. Describe who is affected, the gap, the result and how you verified it.
For a large change or a change in behavior with no agreed outcome, coordinate in an Issue first.

Looking for work? Start here:

1. [Current Technical Directions](/loopx/docs/project/technical-directions/) to identify whether a
   direction is shipped, in qualification, under research, accepted but awaiting implementation, or held;
2. the [Contributor Task Board](/loopx/docs/development/contributor-tasks/) to choose an
   `Available` task. Discuss `Needs design` items before implementation.
3. [CONTRIBUTING](https://github.com/loopx-project/loopx/blob/main/CONTRIBUTING.md) for setup, DCO,
   public/private boundaries, and validation.

For a board claim, use the linked Issue. If there is none, use the
[Contributor task form](https://github.com/loopx-project/loopx/issues/new?template=contributor-task.yml)
to establish a public coordination boundary.

<!-- welcome-wagon:claim-bounded-slice -->

### 2. Claim a board task

A useful claim says:

```text
I plan to handle:
- Smallest outcome:
- Non-goals:
- Expected files or owner:
- Validation:
- Target base branch:
```

Do not duplicate a `Maintainer-owned` task. Ask whether it can expose an independent fixture,
documentation, accessibility, or public-safe replay slice.

<!-- welcome-wagon:deliver-clean-loop -->

### 3. Complete one clean loop

```text
problem
  -> canonical owner
  -> invariant
  -> smallest coherent change
  -> focused validation
  -> signed commit
  -> pull request
```

Good first contributions often include:

- documentation navigation, terminology, or locale parity;
- one missing negative case in an existing smoke;
- a public-safe synthetic fixture;
- CLI error or output consistency;
- a narrow parity check for an existing Capability or Host.

Do not confuse “easy to edit” with “safe to change.” Even a few lines should state the user outcome they
change and the evidence that proves it.

## D. Review An RFC Or Change {#review-path}

<!-- welcome-wagon:review-by-maturity -->

Use the [RFC Index](/loopx/docs/architecture/rfcs/) to find the design owner.
Check **Delivery on `main`** and **Current boundary** separately for implementation evidence
and remaining work. Check the release notes before describing a feature as shipped.

| Material | What to review |
| --- | --- |
| Unmerged proposal (draft or in review) | Clarify the problem, scope and validation before implementation. |
| Accepted active RFC | Compare the design with the implementation. Identify a missing case or test. |
| Superseded, Retired or Rejected RFC | Use it for history. Find the current design before claiming work. |

A first review can answer only six questions:

1. Which user or maintainer problem does it solve?
2. Where is the current canonical authority?
3. Which statements describe shipped behavior, and which are proposals?
4. Does it change defaults, permissions, or the public/private boundary?
5. What is the smallest verifiable slice and the strongest counterexample?
6. After failure or rollback, which state remains trustworthy?

Cross-direction questions may enter an
[Open Strategy Review](/loopx/docs/community/open-strategy-reviews/). It produces a disposition, owner,
next artifact, and review trigger.

## Ask For Help Without Losing The Signal {#ask-for-help}

<!-- welcome-wagon:ask-with-signal -->

Include:

- `loopx --version`;
- the Host or runtime surface;
- the outcome you want;
- the smallest public reproduction;
- expected and actual behavior;
- the sanitized result of any read-only diagnostics you ran.

Do not paste a large log without context or say only that something “does not work.” A good question lets
another person reproduce the problem, locate the owner, and propose a next action. See
[LoopX Support](https://github.com/loopx-project/loopx/blob/main/.github/SUPPORT.md) for channel and
response boundaries.

## Where To Go Next {#next-stop}

<!-- welcome-wagon:choose-next-depth -->

- To understand why a control plane helps, read
  [From one session to long-running work](chapters/01-from-session-to-loop.md).
- To connect your own project, read
  [Connect an existing Git project](chapters/05-connect-existing-project.md).
- To change LoopX, read the [Developer contribution map](chapters/source-protocol-map.md).
- To enter the Kernel, follow the [Control-Plane Developer Course](chapters/12-control-plane-course.md).

Complete one route before choosing the next. The Welcome Wagon is not meant to teach everything at once;
it makes the first real action safe, verifiable, and easy for the community to receive.
