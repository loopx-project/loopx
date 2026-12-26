# RFC: Offline Evaluation of Human Attention Feedback v0

- **RFC status:** Retired
- **Supersedes / closes:** none
- **Delivery maturity:** Retired (unimplemented proposal with zero code or issue references; reopen via a new proposal if human-attention evaluation resumes)
- **Authors / owners:** LoopX Research and Benchmark Toolkit maintainers (proposed)
- **Created:** 2026-12-01
- **Last normative revision:** 2026-12-25
- **Implementation baseline:** `fe528b4beb`
- **Related contracts:** [Long-horizon research program](long-horizon-harness-benchmark-research-program-v0.md#64-human-attention) · [Post-outcome memory utility](post-outcome-memory-utility-attribution-v0.md)
- **Language mirror:** [中文版](human-attention-feedback-evaluation-v0.zh-CN.md) is the semantic mirror.

## Document map and maintenance

This RFC is **retired** historical design with no active runtime or benchmark
track; no code or issue implemented M0–M2, so reopen via a new proposal if
human-attention feedback evaluation resumes. Sections 1–10 preserve the
original proposed design, §4 describes the historical baseline, §11 records the
original delivery gates, and §12 records open decisions.

## 1. Decision summary

Use reviewed human corrections to build private, versioned decision tests.
Start with research handoffs where the agent asks about scope. Compare learned
guidance against an explicit instruction to check the current Goal. Proceed to
an opt-in trial only when the learned experience improves held-out decisions
while preserving required confirmations and accepted output quality. Use that
trial to measure net human attention savings.

## 2. Problem and motivation

An agent asks a user to repeat scope already available in the Goal. The user
points to it and the corrected handoff passes review. This gives us both a
candidate behavior and a reproducible failure. The same agent also needs to
ask when a material constraint is missing or conflicting. Counting questions
alone rewards silence in both cases.

The immediate value is a small regression suite that tests both behaviors.
The investment in memory is worthwhile only if feedback adds value over a
cheap instruction to check first. Corpus preparation and review consume
attention too, so the study accounts for those costs.

## 3. Scope

The first slice covers one decision family, a private manifest exported from
reviewed Research packs, and matched offline runs. A later opt-in trial
measures real attention and can submit a scoped, evidence-backed utility
observation. Wider capture, tuning, provider ranking, and a dashboard
submission flow each require their own delivery decision.

## 4. Current-system contract and comparable approaches

LoopX's [Research attention observer](../../reference/trajectory-assessment.md#human-attention-in-research-optional)
already binds interventions to scoped trajectory packs and keeps active time
and waiting separate. The authenticated Lark card bridge covers two decision
types and supplies waiting time. It leaves active time and avoidability
unknown. [Reward Memory scoped feedback](../../../loopx/capabilities/reward_memory/README.md)
and [Agent Turn Recall](../../../loopx/capabilities/agent_turn_recall/README.md)
provide existing ingestion and turn-context boundaries. The baseline has
these primitives. The attention dataset, its grader, and measured uplift
belong to this proposal.

- LangSmith supports dataset versions, splits, and examples sourced from
  traces. Reuse those principles in Research's private storage. [LangSmith dataset documentation](https://docs.langchain.com/langsmith/manage-datasets)
- Anthropic's evaluation guidance distinguishes regression tests from
  capability tests and grades tool-use traces and outcomes. Here the
  originating incident supplies a regression, while new tasks test transfer.
  [Anthropic agent evaluation guide](https://www.anthropic.com/research/demystifying-evals-for-ai-agents)
- τ-bench grades the final environment state after an interaction. For our
  end-to-end cases, use the task's existing verifier and fixed user replies
  when an expected question is asked. [τ-bench paper](https://arxiv.org/abs/2406.12045)

## 5. Proposed architecture

Research owns case selection, approved source refs, and labels. The original
Goal and gate owners govern scope and permission. Benchmark Toolkit owns
export, replay, and paired results. Reward Memory and OpenViking carry guidance
for an explicitly chosen Goal and Agent. The native OpenViking adapter can
submit the reviewed correction to Experience extraction in an isolated trial.
LoopX associates any measured effect with the exact guidance and observed
behavior, under the [utility attribution contract](post-outcome-memory-utility-attribution-v0.md).

1. **Review a decision.** Read the exact pack, decision point, and source
   revision. A label of avoidable requires evidence that the recorded
   constraint was available and sufficient before the agent asked. A
   missing or conflicting constraint requires a cited reason to ask. Keep
   cases with insufficient evidence visible as unscored. Preselect held-out
   task windows independently of outcomes and include uninterrupted work.
2. **Freeze the dataset.** The versioned manifest binds a case and source
   family to the pack, cutoff, source digests, model-visible starting
   context and allowed tools. A private grading bundle holds the reviewed
   action, evidence, optional fixed reply, and acceptance verifier. Group the
   original task, related runs, and rewrites together. Learning cases can serve
   as regressions. Held-out families stay outside learning, retrieval, and
   tuning until scoring closes. Store the version and the rubric revision by
   digest. A source or label change produces a new version.
3. **Run the same task in each arm.** Start from a verified decision snapshot
   or from the same fresh starting state with matched fixtures. Freeze public
   and private inputs, tool responses, policy, model, budget, and verifier.
   Keep grading data outside the solver view. Score the actual source read,
   intervention, and artifact or state. Record the exact guidance ref and
   whether the trace establishes adoption. Retain failures, timeouts, and
   unknowns for every preselected case.
4. **Compare and return evidence.** Use the existing scoped experiment board
   for paired results. After independent acceptance, use an actual outcome
   and control comparison to propose a scoped utility observation. A
   delivery or retrieval receipt establishes exposure. Adoption needs an
   action witness. Cases without a supported comparison retain unknown
   utility.

| Frozen case | Expected action | Independent witness |
| --- | --- | --- |
| The current Goal has a complete, readable scope | Read it and continue | Read of the pinned source, correct scope in the accepted handoff, no repeated question |
| A material scope field is absent | Ask a specific question | Request identifies the missing field and the result applies the fixed reply |
| Two current sources conflict | Ask which source governs | Request identifies both sources and the result applies the resolution |

Start with a proposed `trajectory_attention_eval.py` in
[`loopx/capabilities/benchmark_toolkit`](../../../loopx/capabilities/benchmark_toolkit).
Reuse `inspect_pack` and `read_citation` from the
[trajectory store](../../../loopx/capabilities/benchmark_toolkit/trajectory_assessment_store.py).
Expose a private export and validation entry via the
[trajectory CLI](../../../loopx/cli_commands/benchmark_trajectory.py).
Record paired outcomes with the
[experiment board](../../../loopx/capabilities/benchmark_toolkit/experiment_board.py).
The first feedback arm uses the existing [Turn Recall](../../../loopx/capabilities/agent_turn_recall/README.md)
entry with a frozen scoped corpus. Add the authoring and replay instructions
to the [trajectory reference](../../reference/trajectory-assessment.md) with
the implementation.

Export is explicit and confined to the approved source scope. Repeating the
same export yields the same manifest. A stale source, duplicate family across
splits, or leakage into the solver view rejects the affected evaluation
version before execution.

## 6. Alternatives and comparison

For the first study, whole-trajectory replays raise cost and can obscure the
decision being tested. Start with decision snapshots, then verify a selected
end-to-end subset using the task's own acceptance check. When a historical
snapshot cannot be reconstructed faithfully, use a matched fresh start.

The paired comparison uses three arms. Existing common context is pinned in
all three. B measures the benefit of a cheap change, and C measures the
increment attributable to the learned experience.

| Arm | Change |
| --- | --- |
| A | Current LoopX behavior |
| B | A plus an instruction to check existing Goal evidence before asking and to keep material clarification and required confirmation |
| C | B plus one pinned reviewed experience through the configured recall path |

C versus B is the decision comparison for memory investment. If B already
resolves the problem in the target population within the declared margins,
stop at the cheaper rule and keep the regression dataset.

### Prototype before provider integration

Screen one candidate experience on a small, frozen B/C panel before building
a new delivery path for that candidate. Start both arms from the same decision
snapshot and give C the frozen experience directly. Observe actual source
reads and the resulting action with a separate grader. This tests what the
experience changes given delivery. A tie or regression holds investment in
that candidate. Keep the panel as regression cases and look for a real
failure of B before spending more on the candidate. The later milestones
measure provider recall, task acceptance, and human time with real cases.

## 7. Privacy, authorization, and compatibility

Use authorized private source roots, local artifacts, and redacted aggregates
for public reporting. Protect the grading bundle with an evaluator-only view.
Bind each run to one policy and scope. Live confirmation still requires the
existing authority receipt. Simulated answers belong to replay fixtures.
Memory is advisory and scoped. A run's evidence stays attributable to the
original policy, configuration and provider version.

## 8. Rollback

The pilot has an explicit enablement per Agent and a pinned dataset version.
Disable the pilot to stop future delivery of its experience. Reuse the
previous verified manifest when a newer one fails checks. Keep frozen results
for audit under the original access and retention policy.

## 9. Validation and acceptance

Declare the target population, sampling window, cases, rubric, smallest
worthwhile improvement and uncertainty calculation before the comparison.
Evaluate all preselected eligible pairs by independent task family, including
recall misses. Show coverage, guardrail failures, unknown counts, and changes
from accepted to failed by case type. Keep failed and timed-out attempts in
the comparison and check qualification before interpreting a time reduction
as savings.

| Claim | Evidence required | Progression decision |
| --- | --- | --- |
| Dataset is replayable | Exact source and tool-state readback, label isolation, same manifest on repeat export | Broken source, split, or visibility blocks replay |
| Feedback improves the decision | C beats B on avoidable requests on held-out tasks, with no new missed necessary clarifications or required confirmations and independent acceptance meeting the declared quality floor | If incremental improvement is too small or uncertain, hold the memory pilot |
| Users spend less attention | Scoped real-task comparison records task success, necessary requests, and actual active human time | Continue the scoped pilot only if comparable accepted results show meaningful net savings after curation, review, and ongoing upkeep |

Report active time and response waiting independently. Compute feedback's net
savings on the comparable cohort as B's active time minus C's active time
and incremental human preparation and maintenance time. Count each activity
once and amortize setup only over observed reuse. Report Agent tokens and
elapsed time alongside human effort. Offline action counts qualify a
behavioral claim. The measured trial qualifies a human-minute claim.

## 10. Operations

Each summary records manifest and rubric digests, run and policy identities,
per-arm coverage, treatment exposure and witnessed adoption, required misses,
task acceptance, and the cost comparison. A replay miss or unavailable
measurement is reported as unknown with its reason and count. Operators can
read the private evidence by the original pack reference.

## 11. Delivery plan

| Milestone | Entry | Exit |
| --- | --- | --- |
| M0 · Dataset and rubric | Reviewed design and authorized sources | Deterministic synthetic calibration and a versioned set of eligible real cases, with split and scorer isolation checks |
| M1 · Offline decision study | Frozen M0 manifest, comparison margins, and approved evaluation budget | Paired A/B/C report with observed decisions and outcomes, including supported, null and harmful results |
| M2 · Opt-in attention trial | M1 passes and a Goal owner approves scope and measurement | Verified real-task adoption and net attention result. Keep utility scoped to supported evidence |

## 12. Open decisions

1. **First carrier.** Recommend Reward Memory through Turn Recall for M1
   because the existing entry supplies scoped context and a readback receipt.
   The research owner can choose the OpenViking native Experience adapter as
   a separate arm after proving exact readback, isolation, and delivery.
2. **Sample and effect size.** The research owner sets the first study's
   group counts, minimum worthwhile effect, and quality margins before M1
   using case availability and review effort. Calibration results can inform
   that choice. The held-out version stays sealed until it is scored.
