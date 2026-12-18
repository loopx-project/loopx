# Open evaluation for session retrieval

**Does access to history help an agent choose a better next action and finish more work under the same budget?**

M4 starts inside LoopX. Anyone can run the [public examples](README.md), write one synthetic pair with their agent, or challenge a pair independently. This proposal describes what to share as the study grows. Distributed evaluation, a leaderboard and a separate repository are future options.

**中文摘要**　公开评测协议、运行器、合成开发题和复现步骤。原始轨迹与盲测题留在贡献者本机。先按任务家族划分用途，再让 Agent 出题。作者和挑战者轮换，分别检查能否找到证据、证据是否改变决策、最终交付是否改善。公开题不计入盲测，跨机器汇总前先复核可比性与披露范围。

## Decide what can leave the machine

| Material | Handling |
| --- | --- |
| Protocol, runner, scoring rules and provider adapters | Publish reviewable code, versioned instructions and synthetic controls. Document defaults, dependencies and known limitations. |
| Public development families | Submit one invented [evidence-removal pair](README.md#2-write-one-public-development-pair) and its rubric. The owner reviews the complete diff for disclosure rights and re-identification risk. |
| Real sessions and local evaluation | Keep source traces, mappings, case selection notes, private checkpoints, hidden verifiers, answers and raw outputs on the owner's machine. Never put them in a PR, shared CI, hosted agent transcript or issue attachment. |
| Study results | Share only owner-approved aggregates after review. Include negative results, uncertainty and coverage. Suppress small groups or distinctive combinations that could identify a contributor or project. |

**Assign a family before deriving examples.** A fix, its retries, sibling PRs and rewritten variants stay together. If one variant becomes public, informs tuning or leaks a hidden answer, retire the entire family from blind evaluation. Record the change locally, flag affected comparisons and reserve a new family for future confirmation. Count uncertain overlap as development only.

For example, [the route-switch pair](route_switch.json) is public. Renaming its launcher or translating its handoff gives another development exercise. A private replication needs a separately selected problem.

## Rotate the work

1. **Author and agent.** Choose an authorized source or invent an example. Freeze the prefix before the next action. Explain the plausible wrong turn, what would change the decision and what would make the evidence stale. Use the [agent brief](README.md#give-this-brief-to-your-agent).
2. **Independent challenger.** Give fresh readers one synthetic view each. Record their proposed checks before revealing the key. Look for an equally good alternative, a wording shortcut or a missing precondition. Return a short public-safe assessment. Switch roles on the next family.
3. **Maintainer.** Check for family overlap, disclosure risk and reproducibility. Record the panel revision, provider revision and review status. Keep a failed discrimination test as a documented limitation or a candidate for a separate no-benefit panel. Never count it as a positive example.

A useful first batch covers handoff, repeated dead ends, superseded decisions, evidence scattered across sessions and histories that should be ignored. The current JSON format tests one handoff with one decisive observation. Multi-session synthesis and tasks where retrieval should make no difference need separate checks before inclusion.

## Evaluate locally and compare carefully

| Question | Evidence to collect | Claim boundary |
| --- | --- | --- |
| Can the provider find the evidence? | Fixed query, top-five evidence presence, removal control, scope denials and response budget | The current offline M4 suite measures this. |
| Does the evidence change the decision? | Independent next actions, justified retries, stale evidence followed or rejected | Reader challenges screen cases. Measuring model behavior requires actual runs. |
| Does retrieval improve delivery? | Independent task verification, failures, timeouts, cache-aware token use, latency and cost | Requires paired execution from the same checkpoint and budget. |

For a future multi-machine pilot, agree on a [study plan](../../../docs/architecture/rfcs/session-retrieval-benchmark-study-v0.md#6-validation-funnel-and-trajectory-grounded-task-panels) before opening held-out families. Pin the runner, model, prompt mode, provider, primary outcome, budget, stopping rule and exclusion criteria. Each owner reviews the code and runs it in isolation with only the authorized inputs. Disable external access by default. Skip a private run if its provider would receive data outside the approved scope.

Run a shared synthetic calibration case first. Then pair control and retrieval locally, randomize order and reset state between runs. Include all assigned decisions, even zero-query runs. Compare paired differences within each family. Keep public and private panels separate. Report incompatible setups separately. Never average machine-level percentages without their denominators.

Use the [benchmark toolkit](../../../loopx/capabilities/benchmark_toolkit/README.md) for local study records. A proposed public summary includes the study and revision identifiers, settings, family and decision counts, paired outcomes, costs, missing observations, uncertainty and limitations. Label owner-reported results separately from independent reproductions. A digest binds a record to a revision. It cannot certify private evidence or authorize publication.

## When to revisit a standalone project

Start with two contributors exchanging cases and reproduce each other's public examples from clean checkouts. Aim for 10–20 distinct families to refine the protocol. Then invite other providers and try a broader pilot across two model families and three retrieval approaches. A working target of 50–100 families helps plan curation. Determine the confirmatory sample size separately from pilot uncertainty and the effect worth detecting.

Consider a separate repository once an external maintainer can add a provider, reproduce a versioned report and review a contribution without relying on LoopX internals. Agree on maintainership, licensing, private-case rotation and release ownership first. These milestones are proposals. The [study's promotion rules](../../../docs/architecture/rfcs/session-retrieval-benchmark-study-v0.md#9-metrics-statistics-and-go--no-go-gates) remain independent.
