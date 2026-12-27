# Open evaluation for session retrieval

**Does access to history help an agent choose a better next action and finish more work under the same budget?**

[LoopX-SessionBench](https://github.com/loopx-project/LoopX-SessionBench) owns the public long-history tasks, [author guide](https://github.com/loopx-project/LoopX-SessionBench/blob/main/CONTRIBUTING.md) and [independent review](https://github.com/loopx-project/LoopX-SessionBench/blob/main/REVIEWING.md). LoopX keeps the short M4 provider checks and the paired study protocol.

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

Use the [standalone evaluation guide](https://github.com/loopx-project/LoopX-SessionBench/blob/main/docs/OPEN_EVALUATION.md) for author and challenger roles. For Workbench provider regressions use the [local challenge command](README.md#2-write-one-public-development-pair).

## Evaluate locally and compare carefully

| Question | Evidence to collect | Claim boundary |
| --- | --- | --- |
| Can the provider find the evidence? | Fixed query, top-five evidence presence, removal control, scope denials and response budget | The current offline M4 suite measures this. |
| Does the evidence change the decision? | Independent next actions, justified retries, stale evidence followed or rejected | Reader challenges screen cases. Measuring model behavior requires actual runs. |
| Does retrieval improve delivery? | Independent task verification, failures, timeouts, cache-aware token use, latency and cost | Requires paired execution from the same checkpoint and budget. |

For a future multi-machine pilot, agree on a study plan under section 6 of the [study RFC](../../../docs/architecture/rfcs/session-retrieval-benchmark-study-v0.md) before opening held-out families. Pin the runner, model, prompt mode, provider, primary outcome, budget, stopping rule and exclusion criteria. Each owner reviews the code and runs it in isolation with only the authorized inputs. Disable external access by default. Skip a private run if its provider would receive data outside the approved scope.

Run a shared synthetic calibration case first. Then pair control and retrieval locally, randomize order and reset state between runs. Include all assigned decisions, even zero-query runs. Compare paired differences within each family. Keep public and private panels separate. Report incompatible setups separately. Never average machine-level percentages without their denominators.

Use the [benchmark toolkit](../../../loopx/capabilities/benchmark_toolkit/README.md) for local study records. A proposed public summary includes the study and revision identifiers, settings, family and decision counts, paired outcomes, costs, missing observations, uncertainty and limitations. Label owner-reported results separately from independent reproductions. A digest binds a record to a revision. It cannot certify private evidence or authorize publication.
