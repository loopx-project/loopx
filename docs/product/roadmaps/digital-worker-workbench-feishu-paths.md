# LoopX product journeys

[中文版](digital-worker-workbench-feishu-paths.zh-CN.md) · [Getting started](../../guides/getting-started.md#open-workbench) · [Overall roadmap](../../architecture/rfcs/loopx-overall-roadmap-v0.md)

**Give an Agent a goal, leave, then come back to inspect the result, request a revision and accept it.**
Start with one Loop and a steward that can handle questions and corrections while work continues. Then ask two or three Agents to deliver one result together. Expand to multiple Loops, Feishu and multiple hosts.

Start directly in [Workbench](../../guides/getting-started.md#open-workbench), continue in [an existing session](../../guides/newcomer-command-path.md) or ask the steward to coordinate. The entry point determines where the user speaks. [Execution mode](../../guides/getting-started.md#choose-how-work-continues) determines who continues the work. The original host drives Attached sessions. LoopX supervises Managed sessions. Preserve the goal, permission limits and return destination in both modes.

## Journeys in test order

The **five paths** from the [original roadmap](https://github.com/loopx-project/loopx/pull/10137) define where to verify behavior. The **eight tasks** below tell us which user problem to tackle first. One path can exercise several tasks and one task can span several paths. Keep the original path order and SP labels. Local migration and same-identity execution both involve SP2.

[Path key](#five-end-to-end-verification-paths) · **1** Feishu setup · **2** Group collaboration across goals · **3** Chat and ongoing work · **4** Reports and research comparisons · **5** Local session migration

Use these criteria to choose the next improvement. G0–G5 refer to milestones in section 3 of the overall roadmap. Each row provides only part of the evidence for a milestone.

| Priority | User task and acceptance check | Failure signal | Paths to repeat |
| --- | --- | --- | --- |
| P0 · G0 | **1 Open for the first time.** Ask a question, then request ongoing work. Distinguish installation, Core connectivity, Agent readiness and actual execution. | A question creates a task, or a missing login or permission leaves no way to fix or decline in place. | 3, 5 |
| P0 · G0 | **2 Start one Loop.** Try a new Managed task and an existing Attached session separately. Identify who acts next, when, with what budget and stop scope. Open the first useful result. | Only a running badge appears, failure loses the draft or the mode changes silently. | 3, 5 |
| P0 · G0 | **3 Return and review.** Correct work in flight, pause, restart and resume. Inspect the revision, request changes and accept from the original conversation. Reopen to verify the decision. | Work repeats, the new constraint disappears or opening a report counts as acceptance. | 3, 4, 5 |
| P0 · G0–G1 | **4 Ask the steward and reach the owner.** Compare the same Goal in Workbench and Core. Ask, correct and stop while work continues. Bring the conclusion back to the request. | Missing observations appear as zero progress, pending decisions disappear or existing work starts again. | 2, 3 |
| P0 · G1 | **5 Deliver as a small team.** The steward coordinates two or three workers through parallel work, handoff and independent review. Add counterevidence in round two and verify downstream use of the revision. Keep direct contact available. | Delivery counts as adoption, or a failed branch hides a gap or blocks unrelated work. | 2, 3, 4 |
| P1 · G2 | **6 Switch between Loops and Feishu.** Pick the right project, bot, session and audience despite similar names. Reconnect and verify one reply and one approval effect. Check monitor due times, quiet periods, pause and recovery. | Private context reaches a group, approval repeats or unchanged work keeps interrupting the user. | 1, 2, 3 |
| P1 · G2/G5 | **7 Continue across days.** Preserve results and unfinished work through upgrades, executor changes or quota exhaustion. Use an accepted upstream revision once and recheck conclusions when it changes. | Replay starts duplicate work, revocation fails or rollback is unavailable. | 2, 3, 5 |
| P2 · G3–G5 | **8 Expand to specialist work and more hosts.** Compare an engineering patch and a sourced research brief. Disable optional capabilities and repeat the basic path. Compare accepted outcomes at equal budget before and after scaling. | An old executor can write after disconnect or revocation, or registrations count as output. | 3, 4, 5 |

Basic revision and acceptance belong at P0 even without visual reports. Multi-group coordination is P1. Anyone using Feishu still needs path 1 first. Stop the affected test at any stage if access exceeds the grant or data leaks.

### Improve one journey per Loop

Try “Find the slowest test, try to speed it up and compare timings.” While it runs, add “Only change test setup.” After a restart, request review from the original conversation. Inspect the patch scope, timings on identical inputs and review findings. Send back a faster patch if it changed production code. Keep attempts that failed to improve timing.

1. Choose an intent from the [steward golden queries](../use-cases/steward/golden-queries.md). Use GQ01, GQ02 and GQ07–09 for continuity, GQ03, GQ05 and GQ11–13 for collaboration. Keep a direct-start comparison. Fix the initial state, permissions, budget, version and acceptance criteria.
2. Ask someone outside the implementation team to try the installed build. Record where they first needed help and what they expected. Change that step alone. Repeat the ordinary case and a denial, disconnect or correction. Compare the original conversation, artifact and Core record.
3. Record time to first useful result, human interventions, repeated actions, final acceptance and full cost by version, including models, tools and human effort. Keep failures, untested cases and unknown costs visible. Add the counterexample to its case and update the guide. If someone still had to intervene, start there next time.

## Five end-to-end verification paths

For each run record the revision, host, mode and environment. Report source, packaged, installed and live-channel results separately. The [historical PR matrix](https://github.com/loopx-project/loopx/blob/cbe742b842f7af8c45cf10725f827da02a0dc3b4/docs/product/roadmaps/digital-worker-workbench-feishu-paths.md) describes its own snapshot. Separate merged capabilities, review candidates and plans in every new assessment.

### Path 1 (`SP1`): Fast Feishu/Lark Onboarding & Bridge Operations (`6.6`)

Follow the [bridge guide](../../integrations/feishu-native-bridge.md) outside a repository. Preview, connect, check and disconnect a test app. Compare the same binding revision in the CLI and Workbench. Distinguish a confirmed listener from unknown status. Keep preview read-only and management on loopback. Deny writes with read access. Allow one event consumer. After a disconnect during submission, reconcile before retrying. A stale revision cannot revoke a newer binding.

### Path 2 (`SP3`): Multi-Goal Workspaces, Low-Noise Feishu Group Collaboration & Replay Recovery (`6.6`)

Run two goals in one repository. Bind the global steward, Goal steward and individual worker separately. Check that assignments, approvals and replies stay in scope. In ordinary groups send only acknowledgement, blockers or approvals, and milestones or completion. Preserve native topics and explicit reply threads. When both roles are mentioned, an active eligible worker answers once. The steward covers an unavailable worker. Replay subscription events and verify sender, audience and unique delivery. Keep ambiguous outcomes pending reconciliation.

### Path 3 (`SP1` / `SP2`): Unified Chat + Governed LoopX Turn + Periodic Monitor + `/stop` (`6.5`, `4.4`)

Alternate questions, claimed tasks and periodic checks in the same Goal, Agent and original session. Keep chat responsive during execution. Reject another worker’s receipt and allow reselection when the executor is unavailable. Refresh and archive recovery must not restart old work. Check last run, next wake and stop scope. Ordinary local chat should survive a Core outage.

### Path 4 (`SP4`): Controller Async HTML Reports & Multi-Arm Explore/Benchmark Comparison (`6.5`, `S5/S11`)

Trace a [periodic report](../periodic-reports.md) to its time window, evidence and underlying result. Offer the review link only to the original Feishu audience. Open HTML on an isolated origin with scoped short-lived access and a restrictive content security policy. Never execute HTML in chat. Keep preview read-only. Change review state only on explicit acceptance or a request for changes.

Compare Explore arms only when metric, unit, direction, comparison scope, input revision and evaluation reference match. Show ties, blocked arms and superseded revisions. Distinguish zero from unmeasured.

### Path 5 (`SP2`): Zero-Copy Migration of Local Sessions & Attached LoopX Goals (`6.5`, `5.1`)

Follow the [local setup guide](../../../apps/workbench/docs/install-agent.md) on supported hosts. Test ordinary session import, attaching an existing thread and joining with a new member separately. Preserve native files, history and worktrees. Disable local scans and check that background discovery stops. Verify active Goal, registered root, host capabilities and permission ceiling. Reject out-of-scope attachments. Leave busy sessions alone and never silently expand scan roots or write access.

When starting a new Core with `--with-core`, check the effective `workdirs.json`. An external Core needs `--scan-roots-file` pointing to the same file or `--scan-path` covering the directory. Test with and without coverage. Workbench import alone cannot establish Core discovery. Stopping Workbench should leave the external Core and active tasks running.

## Six interaction scenarios

Inject these situations into the indicated paths and verify the effect of the user’s instruction.

1. **Concurrent chat and work (3).** A question takes no second execution lease. A periodic check with no change stays quiet.
2. **Intervention (3).** Stop ends the selected work and settles the lease. Steer adds a constraint to current work. Queue delivers to the next eligible Turn after settlement. Inbox still requires an explicit coordinator read.
3. **Group roles (1, 2).** Exercise three binding levels, group and topic replies, dual mentions and reconnect replay separately.
4. **Busy worker in another group (2, 3).** Automatic fork and merge remain a design to qualify. Compare with manual `0-Token Fork`, isolate worktrees and audiences, and bring back only permitted conclusions. Keep the original task running.
5. **Asynchronous review (1, 4).** Follow the summary to the correct report. Deny unauthorized access, verify that viewing causes no writes and send revisions to the right version.
6. **Continue local work (5).** Check original thread and mode after explicit attachment. Keep private domain verifiers local and return only authorized structured results or counterexamples.

## Workbench migration exit criteria

Apply the [single Workbench decision](https://github.com/loopx-project/loopx/issues/9852) and [session and quota contract](../../architecture/rfcs/session-and-quota-fabric-v0.md). Only `loopx-core` writes Goal, Todo, claim, lease, quota, Turn and Gate state. Workbench and Feishu share those facts.

| Module and original migration priority | Operation to complete in Workbench alone | Paths to repeat |
| --- | --- | --- |
| F1 · P0 | Create a Goal, dispatch, claim, approve and edit. Verify the delivery map and scope. | 2, 3 |
| F2 · P0 | Inspect host steps, original sessions and monitors. Switch local and SSH sources. Keep unknown distinct from zero. | 3, 5 |
| F3 · P1 | Schedule a report window, open isolated preview from a summary and accept or return it. | 1, 4 |
| F4 · P1 | Compare experiments read-only. Verify cross-Goal studies, revisions and cost breakdowns. | 4 |
| F5 · P1 | Check Goal policies, cadence, storage boundaries and unified Feishu settings. | 1, 2, 3 |
| F6 · P2 | Trace revisions, compare backups and restored state, then check retirement criteria. | 3, 4, 5 |

Use merged [Workbench governance](https://github.com/loopx-project/loopx/pull/9891) and [original session history](https://github.com/loopx-project/loopx/pull/10045) as regression baselines. Run Web and Feishu integration tests on the integrated revision. Then test desktop and narrow views with the packaged daemon and isolated SQLite Core. Try clean installation and an existing Core separately, then verify live reply delivery with a test Feishu app.

Only assess retirement of redundant HTTP services (C2) and desktop shell fallbacks (C4) once daily work, research, governance and recovery all work without the old Dashboard. Leave behind the custom chat composer, queue bar and model picker, redirect and demo shells, and legacy HTTP polling. See the [historical design](dashboard-frontend-selection.md).
