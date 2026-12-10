# RFC: Mechanism Convergence and the Experience Reuse Loop (v0)

- **RFC status:** Accepted (effective upon merge; a discussion proposal before merge)
- **Supersedes / closes:** none
- **Delivery maturity:** Partial on `main`: C1 work/Turn contracts (`#8956`, `#9176`), unified Workbench/CLI C1 configuration (`#10535`, `#10599`, `#10606`), scoped C9 lease/Explore readback (`#10024`), and Verify Tree architecture (`#9664`) are landed; shift focus from C1 peripheral micro-patches to physical retirement of legacy C9 producers/readers and external VerifyTree black-box invariants. Matched-budget policy benefit remains unqualified.
- **Authors / owners:** LoopX maintainers; source facts have code references, while the target architecture and trade-offs are AI-assisted proposals pending maintainer review and confirmation.
- **Created / last normative revision:** 2026-11-14 / 2026-11-30
- **Implementation baseline:** Mainline C1/C4/C9 convergence baseline (`main` aligned after `#10535` / `#10606`; original baseline `8d7d234c6f55fa45fa5db0ad5a156dcaaf726d32`).
- **Semantic mirror:** [中文版](mechanism-convergence-and-learning-loop-v0.zh-CN.md)
- **Related:** [roadmap](loopx-overall-roadmap-v0.md), [small kernel](monorepo-distribution-split-v0.md), [Controller/unified contract](controller-executor-unified-contract-v0.md), [Target/Yardstick/Stride](target-yardstick-stride-decisions-v0.md), [research exploration](research-exploration-control-plane-v0.md), [memory utility](post-outcome-memory-utility-attribution-v0.md), [Goal contract evolution](goal-contract-evolution-v0.md).

## Document map and maintenance contract

Section 4 summarizes the responsibility boundaries, existing paths, and defaults/convergence baseline. Sections 5–11 specify the converged structure, calls, migration, and composition acceptance. This RFC owns cross-mechanism composition; individual schemas, authority, defaults, and promotion gates remain in their owning specifications. Dated single-run rehearsal diaries and synthetic measurement logs from earlier drafts are omitted to keep this spec bounded; historical logs remain in Git history, while black-box recovery/invariant suites live in Verify Tree (`verify-tree-v0.md`).

## 1. Decision summary

Mechanism refactoring should deliver **better accepted outcomes within comparable complete budgets, or equivalent outcomes at lower complete cost**. This design follows task state and remaining budget → method choice and prior expectations → execution → feedback testing those expectations → revised continuation. The small kernel addresses loading and runtime boundaries; mechanism convergence makes that infrastructure support more effective method choices.

1. **One governed execution path.** Quota retains policy/admission, a unified Turn lifecycle owns execution, validation, settlement, and recovery, heartbeat supplies wake/continuation, and products retain Host adapters. Converge normal paths through C1/C4/C9, retire duplicate C9 producers and legacy readers directly (`git rm`, no `deprecated/` staging), and keep Workbench/research settings on `#10535`'s unified effective-config pipeline rather than layering parallel config planes.
2. **One current method chooser per admitted work item.** The Agent judges in a single session; the Controller judges in an explicitly selected dual-role profile. It compares feasible conditional continuations within the remaining budget. Stride defines work scale/review, Yardstick/Explore supply measurements and candidates, Decision Context qualifies relevant facts, and Core checks legality.
3. **Connect feedback through decision episodes.** At meaningful judgment boundaries, relate the then-visible state, expectation, actual method, cost, observation, and next choice. Feedback must revise expectations, candidates, or continuation, or support justified continuation; artifacts, messages, and receipts alone are not method benefit.
4. **Improve policy through the same decision ownership.** First qualify feedback adoption by the current model, then calibrate forecasts, and use evidence to decide whether to learn value estimates or allocation. Reward Memory carries scoped experience, Skills carry qualified procedures, and application receipts verify adoption; they serve this decision path.

This document delivers a target design without starting experiments, training models, publishing Skills, activating capabilities, or changing production defaults.

## 2. Problem, objective and decision model

Consider improving proxy scores without improving authoritative results. Continued search, proxy calibration, a method change, and direct authoritative evaluation have different prerequisites, durations, and later opportunities. The right choice depends on current evidence and remaining resources; an action has no fixed value across stages.

**Compare feasible conditional continuations.** Each candidate explains the first action, expected observations, continuation under important results, and whether acceptance can finish in time. Accepted artifacts, pending work, evaluation resources, and confirmation time belong in the state. Numerical tasks compare expected outcomes under frozen terminal rules against a strong continuing baseline; non-numerical tasks compare deliverable outcomes and risks under their original acceptance without inventing a universal score. Wall time, tokens, and tool/evaluation resources remain separate constraints, including preparation, reads, failures, and final confirmation.

Compose the existing [budgeted-planning](target-yardstick-stride-decisions-v0.md#budgeted-planning) and [action-value evidence](../../research/budgeted-research-planning.md#action-value-evidence) contracts rather than creating another optimization theory or decision specification. Without reliable benefit estimates, retain uncertainty and use bounded discriminating checks.

## 3. Scope and invariants

Cover execution, method feedback, and cross-task reuse in engineering and budgeted research. Preserve original Goal/Agent/Todo/Turn/effect identities, claim/lease, Stop, once-only settlement, and acceptance authority. Execution legality, accepted outcomes, method quality, and experience utility remain distinct; retain unknown, failed, rejected, cancelled, and negative outcomes.

Hold authorized inputs, accepted outcomes, and failure/recovery boundaries stable while changing internal modules and interfaces for convergence. Convergence requires migrating real callers and deleting replaced normal producers; historical readers remain only for named active consumers. Add no universal orchestrator, workflow DSL, global score, universal episode store, or Python decision owner.

## 4. Current architecture: responsibilities and real paths

### 4.1 Seven responsibility boundaries

| Responsibility | Current mechanisms and actual ownership | Excluded responsibility |
| --- | --- | --- |
| Goals and execution authority | Goal/Vision/acceptance/Todo; [acceptance authority](../../../loopx/control_plane/goals/acceptance_authority.ts), [quota decision](../../../loopx/control_plane/quota/run_decision.ts), [lease](../../../loopx/control_plane/work_items/task_lease_acquire_decision.ts), [effect](../../../loopx/control_plane/effect_program.ts). | Experience, scores, and model suggestions grant no execution authority. |
| Runtime and recovery | Heartbeat/scheduler, [public Turn](../../../loopx/cli_commands/turn_run_once.py), [executor](../../../loopx/control_plane/turn_driver/executor.py), [settlement](../../../loopx/control_plane/turn_driver/settlement.ts), [pure continuation controller](../../../loopx/control_plane/turn_driver/loop_controller.ts); [requests/steering](../../../loopx/control_plane/collaboration/request_control.ts) and [return](../../../loopx/control_plane/collaboration/return_delivery.ts) retain original identities. | Wakeup is not admission, process exit is not acceptance, and continuation control does not select methods for the model. |
| Context composition and delivery | [Quota emitter](../../../loopx/cli_commands/quota.py), [TurnEnvelope](../../../loopx/control_plane/quota/turn_envelope.ts), Capture/Progressive/Delta/[native lifecycle](../../../loopx/control_plane/quota/native_context_lifecycle.ts); [capability hooks](../../../loopx/control_plane/capability_hooks.py) and [contribution validation](../../../loopx/control_plane/turn_driver/capability_context.ts) bind selected work. | Content selection, encoding, and recovery differ; a projection is neither a new fact store nor a method chooser. |
| Method choice and its specification | The hosted Agent judges; [Stride](../../../loopx/control_plane/work_items/stride_policy.ts) specifies work shape/review, [Yardstick](../../../loopx/control_plane/work_items/yardstick_decision.ts) specifies local target/measurement/next method, and [replan semantics](../../../loopx/control_plane/work_items/replan_semantics.ts) qualifies existing obligations. | A TypeScript codec does no research; structured declarations prove neither execution nor goal gain. |
| Evidence, triggers and fact qualification | [Explore context](../../../loopx/control_plane/capabilities/explore_turn_context.ts) and [result writeback](../../../loopx/capabilities/explore/result_writeback.py) manage findings/measurements; [repeat/cadence triggers](../../../loopx/control_plane/work_items/replan_history.ts) and [external review policy](../../../loopx/control_plane/work_items/progress_review_policy.py) form scoped signals; [Decision Context](../../../loopx/capabilities/decision_context/README.md) and [Material Lifecycle](../../../loopx/capabilities/material_lifecycle/README.md) manage sources and qualification. | Do not normalize every signal into one score. Enabled assist policy can form an obligation; not all external assessments are ignorable advice. |
| Experience and procedural reuse | [Turn Recall](../../../loopx/capabilities/agent_turn_recall/core.py), [Reward Memory application](../../../loopx/capabilities/reward_memory/application.py), [procedural experience](../../../loopx/capabilities/reward_memory/experience_quality.py), [utility](../../../loopx/capabilities/reward_memory/memory_utility.py)/[reducer](../../../loopx/capabilities/reward_memory/utility_reducer.py), and [Skill delivery](../../../loopx/capabilities/project_skill_delivery/README.md). | Context construction, method adoption, benefit, and procedural publication are different facts; no automatic provider-ranking update. |
| Independent validation and quality | Original task validators/acceptance, [change-quality](../../../loopx/capabilities/change_quality/README.md), and specialized [Anti-Entropy](../../../loopx/capabilities/anti_entropy/README.md) oracles. | Quality qualification proves neither task success nor useful experience; Anti-Entropy owns no separate delivery-receipt store. |

### 4.2 Five existing paths

1. **Admission to execution.** [`build_quota_should_run`](../../../loopx/control_plane/quota/should_run.py) prepares sources, composes routes/guards, and builds the payload; [`live_decision.py`](../../../loopx/control_plane/quota/live_decision.py) handles original receipts and re-entry. `turn_run_once.py` consumes that decision and calls `run_loopx_turn_once`. Legacy projections inside quota CLI and historical contract branches in [`build_loopx_turn_plan`](../../../loopx/control_plane/turn_driver/driver.py) are targets for active C9 retirement once real callers finish migrating.
2. **Replan to subsequent observation.** [`autonomous_replan_obligation_from_runs`](../../../loopx/control_plane/work_items/autonomous_replan_obligation.py) prioritizes typed repetition, pinned assist-policy assessment, then ordinary triggers. `replan_semantics.ts` and [`progress_delta.ts`](../../../loopx/control_plane/work_items/progress_delta.ts) qualify Stride and recorded semantic change. [`decisionFollowthrough`](../../../loopx/control_plane/work_items/replan_context.ts) links choice, planned Todos, and later records while preserving `execution_and_goal_gain: unknown`.
3. **Local method to execution record.** `normalizeWorkYardstickDecision` holds `next_action.method_id/reason/cost_bound` and `prior_finding_id`; `projectWorkYardstickCue` compares planned vs. executed methods. Explore's [`execution_observation`](../../../loopx/control_plane/capabilities/explore_execution_observation.ts) holds candidate digest, actual method, deviation reason, costs, and result references.
4. **External facts to a scoped decision.** Decision Context's [`runtime`](../../../loopx/capabilities/decision_context/runtime.py) assembles sources/recall; [`review_settlement`](../../../loopx/capabilities/decision_context/review_settlement.py) distinguishes formal proposals from lawful `no_change`; [`outcome_feedback`](../../../loopx/capabilities/decision_context/outcome_feedback.py) links later results without turning review into a mandatory gate for ordinary Turns.
5. **Memory to current context.** `run_agent_turn_recall::apply_guidance` inserts context artifacts (`outcome=applied`), leaving applicability to the Agent without claiming host reading or method adoption. Generic `apply_reward_memory_recall` supports caller-owned application; [`turn_hooks.py`](../../../loopx/capabilities/reward_memory/turn_hooks.py) emits experience reflections rather than generic method-adoption proof.

### 4.3 Defaults and convergence baseline

[`machine_defaults.py`](../../../loopx/capabilities/todo_replan_cadence/machine_defaults.py) defaults unconfigured Goals to review every **6 effective work Turns** and `evidence_conditioned_v1` Stride; Yardstick defaults to false, and Explore is off without explicit/machine configuration.

- **Shipped execution replacements:** Default C1 work contract ([#8956](https://github.com/loopx-project/loopx/pull/8956)), Complete Turn default & legacy selector retirement ([#9176](https://github.com/loopx-project/loopx/pull/9176)), selected-scope native replay ([#8942](https://github.com/loopx-project/loopx/pull/8942)), batch planning ([#9090](https://github.com/loopx-project/loopx/pull/9090)), managed Codex Worker writeback isolation ([#9129](https://github.com/loopx-project/loopx/pull/9129)), Todo meta-goal & verifier hooks ([#9209](https://github.com/loopx-project/loopx/pull/9209), [#9214](https://github.com/loopx-project/loopx/pull/9214), [#9262](https://github.com/loopx-project/loopx/pull/9262), [#9213](https://github.com/loopx-project/loopx/pull/9213)), unified C1 effective configuration ([#10535](https://github.com/loopx-project/loopx/pull/10535)), observed context preservation ([#10599](https://github.com/loopx-project/loopx/pull/10599)), Todo-scoped settlement guidance ([#10606](https://github.com/loopx-project/loopx/pull/10606)), and C9 planning source convergence ([#10024](https://github.com/loopx-project/loopx/pull/10024)).
- **Remaining qualification & retirement:** Finish retiring replaced C9 legacy producers and historical envelope readers directly on `main`, keep Workbench/research profile toggles on `#10535`'s single config pipeline, and qualify opt-in dual-role Controller/Worker outcomes under matched complete budgets.

### 4.4 Composition this design adds

Inspect real callers to establish whether prior expectations inform work, feedback tests them, the next decision consumes the result, and duplicate rules still span modules. Linking context application to an actual decision is one verification seam, not a unified decision model or mandatory infrastructure.

## 5. Converged target design: AI proposal pending maintainer confirmation

### 5.1 Execution, method feedback and experience reuse

```mermaid
flowchart TD
    ENTRY[Products / heartbeat / benchmark] --> CORE[Core: admission, original identity, obligations and budget]
    CORE --> CONTEXT[Bind then-visible state, evidence and remaining resources]
    SOURCES[Explore / authority sources / enabled experience] --> CONTEXT
    CONTEXT -->|Judgment needed| CHOOSE[Current Agent or selected Controller: compare continuations and record expectations]
    CONTEXT -->|No new judgment needed| WORK[Execute within original authority]
    CHOOSE --> CHECK[Original typed owner: qualify decision, scope and current authority]
    CHECK -->|Local method| WORK
    CHECK -->|Full replan writes its plan| SETTLE[Original identity: validate, write back and settle once]
    WORK --> OBS[Actual method, artifact, cost and independent outcome]
    OBS -->|Feedback becomes available| REVIEW[Test the prior expectation: continue, revise or retain uncertainty]
    REVIEW -->|Next local judgment| CONTEXT
    OBS --> SETTLE
    SETTLE -->|New work requires fresh admission| CORE
    REVIEW -.Qualified reusable evidence.-> REUSE[Existing experience and evaluation owners: candidates / forecast calibration]
    REUSE -.Use within later authorized scope.-> SOURCES
```

Original work/evidence records retain task state; current feedback does not detour through long-term memory. The current judgment uses the existing model response without a fixed extra evaluator session, and local feedback creates no duplicate Turn or quota charge while still counting against the original resource budget. In dual roles, Worker observations return to the original Controller without granting an uncoordinated second writer.

### 5.2 What one method judgment needs

| Content | Ownership, record and consumer |
| --- | --- |
| Objective and executable scope | Original Goal acceptance, work source/capture, Todo, lease, budget, and stop conditions. |
| Then-visible state | Explore candidates/valid artifacts, measurement scope, counterevidence, pending results, remaining resources, and confirmation windows with missing coverage preserved. |
| Feasible continuations | Current chooser compares concrete methods, prerequisites, observations, branches, and terminal confirmation (continuing the incumbent route stays a candidate). |
| Pre-choice expectations | Original Stride `next_probe` or findings hold key predictions, bounds, and what would change the next step without hindsight backfilling. |
| Choice | `work_yardstick_decision.next_action` when Yardstick is enabled; otherwise task/path records. Full review uses Stride/Vision without parallel plans. |
| Actual work and feedback | `execution_observation`, measurements, and independent validators record actual methods, deviations, costs, outcomes, and availability timestamps. |
| Next decision and outcome | `previous_review`, followthrough, and findings explain supported/refuted expectations and actual continuation under frozen rules. |

Context composition deduplicates by identity/revision while keeping distinct owners; existing TypeScript typed owners validate structure/authority while Python keeps minimal I/O adapters.

### 5.3 Complete order from trigger to feedback

1. **Resolve work and obligations.** Core handles admission, refusal, wait, Stop, and recovery under the original identity.
2. **Assemble then-available evidence.** Explore owns measurement provenance; Decision Context qualifies configured facts without gating ordinary Turns.
3. **Compare complete continuations and record expectations.** Consider prerequisites, information value, improvement, and terminal confirmation time; unconfirmable candidates cannot count as accepted outcomes.
4. **Qualify and execute the first coherent slice.** Recheck references/authority on effects; record deviations honestly rather than ignoring counterevidence.
5. **Test prior expectations with results.** Match exact candidate, workload, evaluator, and horizon; keep late/pending/failed results explicit (pending is not zero).
6. **Separate settlement from policy evaluation.** Original acceptance owns once-only settlement; matched counterfactual comparisons belong to the evaluation owner.

### 5.4 Two feedback timescales and policy evolution

| Stage | How it affects the next choice | Cost and qualification |
| --- | --- | --- |
| Current model uses feedback | Revise candidates, validation order, or investment using existing response and decision records. | First qualify subsequent-work adoption, then matched-budget outcomes; no new model or field prerequisite. |
| Calibrate verifiable forecasts | Correct duration, probe results, and confirmation feasibility from prior forecasts vs. matched outcomes. | Needs coverage, missingness handling, and held-out task/run splits; better calibration alone does not prove better choice. |
| Learn value estimates or allocation | Optional Meta Model estimates terminal value conditional on state, remaining budget, and continuation policy. | Adds training/inference and drift costs; requires matched comparisons and frozen-policy transfer evidence before use. |

**Experience and procedures are carriers.** Reward Memory uses `procedural_experience_contract_v0` for applicability and `future_behavior`; Skills remain separately governed candidates. First trace experience use through existing decision/outcome records; only if a concrete caller still lacks a link, consider an optional namespaced application receipt in `reward_memory/turn_hooks.py` without making it a first-loop blocker.

### 5.5 Structural convergence, code placement and retirement

| Change | Existing placement and target responsibility | Evidence of completed convergence |
| --- | --- | --- |
| Ordinary execution and recovery | `quota_result_delivery.py::_publish_quota_result`, `quota/cli_projection.py`, `turn_driver/driver.py::build_loopx_turn_plan`, and heartbeat callers enter one lifecycle via C1/C4/C9. | One owner maintains post-admission rules/writeback; callers migrate, duplicate normal C9 writers and failure interpreters are deleted via `git rm`, and historical readers keep named active consumers only. |
| Input for one method judgment | `explore/turn_context.py`, `work_items/replan_context.ts`, `yardstick_decision.ts`, and capability hooks read then-visible sources. | Duplicate scope interpretation moves to one TS typed owner; no capability chain generates competing next actions. |
| Expectations, execution and next choice | `stride_policy.ts`, `explore/result_writeback.py`, `explore_execution_observation.ts`, `projectWorkYardstickCue`, and `decisionFollowthrough`. | Real callers trace expectations through outcomes and delete replaced summary reconstruction rather than only appending fields. |
| Cross-task knowledge and calibration | Reward Memory (`experience_quality.py`, `turn_hooks.py`, `application.py`, `memory_utility.py`) and research/Target/Stride evaluation owners. | Calibration, adoption, and policy benefit stay distinct without turning recall or Core into another scheduler. |
| Product readback | Existing Goal workspace, work details, research history, and CLI. | Original records show basis, expectations, feedback, next actual work, and unknowns across changed journeys. |

**Route A and C1 context readback.** [Route A](monorepo-distribution-split-v0.md#product-and-benchmark-execution) places heavy Explore orchestration and replay in the Research wheel while the small kernel retains `explore turn-context` readback with source Goal/Agent checks and revision-bound paging across package install/removal/reinstallation.

**C9 lease and Subtraction Gate compliance.** The TypeScript [lease lifecycle owner](../../../loopx/control_plane/work_items/task_lease_lifecycle.ts) preserves exact-source receipt replay, expiry recovery, and generation fencing across File and SQLite (`task_lease_acquire_adapter.py` remains a thin I/O caller). Follow the [Controller Subtraction Gate](controller-executor-unified-contract-v0.md#subtraction-gate) and [small-kernel rules](monorepo-distribution-split-v0.md#subtraction-gate): accept Complete Turn sources alone (`#10024`), preserve `--context-delivery off` only where named recovery consumers (`codex_execution_preparation.py`) still depend on it, name exit milestones for any temporary `v0`/`legacy_fallback` path, and physically delete superseded C9 producers/readers once migrated while preserving exclusive leases, default-deny authority, once-only settlement, counterfactual checkpoints, and failure counterexamples.

### 5.6 Complete example: budget changes should change the method

Using fixed synthetic times (90 minutes left, 25 minutes needed for confirmation, 20 minutes overhead): Plan A spends 45 minutes tuning against a drifting proxy, whereas Plan B first runs a 15-minute discriminating check leaving 30 minutes for conditional repair/switching. Before execution, Stride `next_probe` records what tail counterexample refutes scaling Plan A. When the check finds the counterexample, actual subsequent work switches to repairing the constraint and updates proxy applicability (whereas with only 20 minutes remaining initially, even Plan B is skipped because confirmation cannot finish). Whether the policy improves across tasks still requires matched from-start/checkpoint comparison under identical frozen rules and full costs.

## 6. Alternatives, references and principal costs

| Option | Trade-off and selection |
| --- | --- |
| Unify execution entries only, or only add memory/receipts | Improves consistency/traceability, but alone does not connect feedback to revised expectations. |
| Method feedback in the current session, followed by staged calibration | **Recommended.** Reuses authorized sessions, model responses, and original records to validate real choice changes at minimal extra cost. |
| Immediately add a separate Controller, Meta Model or training store | Adds calls, data/model maintenance, and deployment cost; defer until matched-budget evidence justifies it. |
| Preserve old paths behind a new abstraction facade | Indefinitely compounds duplicate rules, Mixin glue, and combinatorial tests; reject except for exit-gated transitions. |

Refer to [budgeted-research-planning](../../research/budgeted-research-planning.md) for decision theory and [Controller RFC](controller-executor-unified-contract-v0.md) for execution convergence. Account separately for latency, tokens, provider calls, storage, and human effort, using revision-bound reads without eager capability loading or new persistent services.

## 7. Safety, privacy and compatibility

Public projections retain necessary facts, opaque references, and scope; raw trajectories, credentials, private paths, and provider payloads stay within original boundaries. Existing context-application receipts keep their artifact semantics without retroactive backfilling; optional fields only register for qualified opt-in callers. Optional advice remains fail-open without bypassing hard authority gates or replan obligations.

## 8. Migration and rollback

Select one real feedback need on the single-session path, connect expectation → execution → feedback → next decision, and drive C1/C4/C9 execution convergence by migrating real callers and deleting old normal C9 producers/readers. Pending attempts recover under their original identity, Host, and receipt rather than opening new sessions to mask uncertainty. Disabling optional calibration/reuse consumers halts new relations cleanly without altering prior outcomes, negative results, or billing.

## 9. Composition validation and acceptance

Qualify real cross-owner behavior while keeping Verify Tree invariants outside heavyweight Python permutation tests (`verify-tree-v0.md`). First establish that feedback changes actual choices, then evaluate calibration and matched-budget policy benefit separately.

| Scenario | Required composition evidence |
| --- | --- |
| Same work across entries | Ordinary, wait, replan, Stop, interruption/replay retain obligations, identity, once-only settlement, and zero duplicate Host dispatch; native/plain controls stay intact. |
| Globally linked Goal | Resolve the Goal's source before admission, Turn commands, and Turn-bound writeback; honor explicit overrides and reject missing sources before guarded work. |
| Changed budget or evidence | Reconsider method/confirmation under changed remaining budget; refuted expectations alter actual work rather than prose. |
| Multiple signals and optional capabilities | Preserve trigger/discharge rules; full review absorbs local evidence without mandatory extra Controllers or per-tool reflection. |
| Stale, conflicting, late and unknown evidence | Reject wrong scopes/revisions; keep forecasts prior to outcomes, retain pending/unknown rather than zero, and avoid hindsight backfill. |
| Decisions and real execution | Choice, method/candidate, cost, independent outcome, and next decision correspond; context injection does not substitute for adoption. |
| Cross-task reuse and learning | Reject revoked/expired/wrong-scope experience, preserve counterexamples, keep evaluation isolated by run, and never infer training authority from logs. |
| Research wheel removal during C1 work | Under [`test_core_research_distribution.py`](../../../tests/test_core_research_distribution.py), saved and new Turn context reads retain scoped evidence/paging and cleanly reject companion-only commands across removal and reinstallation. |
| Off, failure, older Hosts and recovery | Preserve lawful work without new required fields or evaluation calls; replay never rewrites forecasts or double-spends. |
| Utility and procedural publication | Report forecast calibration, adoption, and matched-budget policy benefit separately; Skill verification/publication/activation retain distinct readbacks. |

Effect evaluation reuses [action-value-episode acceptance](long-horizon-harness-benchmark-research-program-v0.md#action-value-episode), keeping frozen conditions, continuing controls, failed arms, and complete costs separate from single-success anecdotes.

### Local matched acceptance for engineering workflows

Compare the current method policy against budgeted method planning through the native Codex CLI Turn entrypoint on an isolated backend, matching EdgeBench separately for broader Host coverage. Before execution, freeze product/Host revisions, model, reasoning effort, visible evidence, tool scope, independent validator, and total Turn/time/token ceilings across arms (retaining identical execution topology and memory settings, plus independent state-equivalence proof for checkpoint comparisons). Capture pre-action forecasts, actual methods, independent outcomes, complete costs (usage, elapsed seconds, validation, human effort), and retained failed/incomplete arms; evaluate calibration on held-out episodes separately from frozen-policy transfer.

*(Note: Historical dated C1/C3/C4/DSH/DeepSeek rehearsal logs, raw latency transcripts, and `mechanism-c3-c4-recovery-observations-2026-12-04.json` from earlier drafts were retired to keep this specification concise; earlier checkpoints remain in Git history and `tests/`, while heavy multi-turn/process invariant harnesses move to Verify Tree.)*

## 10. Success criteria

**Structure:** shared rules have one owner, real callers have migrated, and duplicate normal C9 producers/readers retire physically. **Behavior:** prior expectations, execution, feedback, and next work correspond without breaking original identity during recovery. **Outcomes:** better accepted results within comparable complete budgets, or equivalent results at lower complete cost.

## 11. Smallest complete delivery and evolution order

| Slice | Concrete delivery / existing ownership | Exit evidence |
| --- | --- | --- |
| This RFC | Center convergence, responsibilities, and learning around budgeted method feedback aligned with `main`. | Distinct source/proposal/in-flight boundaries; clear decision → feedback → continuation contract. |
| First real method-feedback loop | Target/Stride/Explore owners connect state, expectation, execution, outcome, and next judgment on a named task. | Record readback of actual adoption including counterevidence or justified continuation; fix real missing links rather than adding frameworks. |
| Matched outcomes and forecast calibration | Compare complete-budget outcomes under matched pilot conditions; calibrate forecasts on held-out episodes separately. | Frozen conditions, missingness handling, and held-out splits; do not equate better calibration with better allocation. |
| Evidence-supported cross-task improvement | Reward Memory carries scoped conditional experience while the policy owner decides on usage; Skills qualify separately. | New-task execution and outcome attribution with counterexamples/revocation and complete costs. |
| Execution convergence | Continue C1/C4/C9 retirement from `#8956`, `#9176`, `#9246`, `#10535`, `#10599`, `#10606` to physically remove legacy C9 producers/readers. | Matched single-session semantics, costs, and recovery; duplicate normal paths deleted rather than wrapped. |

## 12. Pending confirmation choices

| Choice | Recommendation and rationale | Decision gate |
| --- | --- | --- |
| Phase-1 task and policy | Run current-model closed-loop method feedback (§5) on real evidence-tradeoff tasks under existing pilot rules. | Confirm real caller, acceptance, and budget before implementation; no Meta Model first. |
| Internal convergence and compatibility | Reshape internal APIs, unify Workbench/CLI config via `#10535`, and delete duplicate C9 paths directly (`git rm`). | Confirm active consumers per slice; never treat permanent dual paths or `deprecated/` copies as end state. |
| Further learning and adoption seams | Gate forecast calibration and policy learning on observed outcome/cost evidence; add optional application fields only for concrete unlinked callers. | Amend owning specs together with independent validation and promotion gates. |
