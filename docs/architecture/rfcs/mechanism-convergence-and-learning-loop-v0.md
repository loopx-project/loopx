# RFC: Mechanism Convergence and the Experience Reuse Loop (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Phase 1 delivered TypeScript ownership of stateless reads, heartbeat and session binding plus optional steward follow-up `#11625`. Turn evidence covers the C1 Codex role preview through journal readback and original-session recovery. C1/C4/C9 cutover remains open. Qualify both production composition sites and all supported readers through final Host input before removing format selection. Retain historical Turn decoders until admitted work and its recovery window are reconciled ([exit criteria](controller-executor-unified-contract-v0/contract-and-context.md)). Active Goal Frontier and verification tracks continue under [goal-frontier-evidence-and-vision-v0](goal-frontier-evidence-and-vision-v0.md) (`#11976`) and [verify-tree-v0](verify-tree-v0.md); unactivated forecast calibration and policy learning deferred to future focused RFCs.
- **Authors / owners:** LoopX maintainers; source facts have code references, while the target architecture and trade-offs are AI-assisted proposals pending maintainer review and confirmation.
- **Created / last normative revision:** 2026-11-14 / 2026-12-12
- **Implementation baseline:** `8d7d234c6f55fa45fa5db0ad5a156dcaaf726d32`; references to `main` in section 4 mean this revision.
- **Semantic mirror:** [中文版](mechanism-convergence-and-learning-loop-v0.zh-CN.md)
- **Related:** [roadmap](loopx-overall-roadmap-v0.md), [small kernel](monorepo-distribution-split-v0.md), [Controller/unified contract](controller-executor-unified-contract-v0.md), [Target/Yardstick/Stride](target-yardstick-stride-decisions-v0.md), [research exploration](research-exploration-control-plane-v0.md), [memory utility](post-outcome-memory-utility-attribution-v0.md), [Goal contract evolution](goal-contract-evolution-v0.md).

## Document map and maintenance contract

Section 4 describes the pinned implementation; 4.3 separates unmerged work. Sections 5–11 propose the converged structure, calls, migration and composition acceptance; only the explicit implementation checkpoint qualifies source behavior. This RFC owns cross-mechanism composition; individual schemas, authority, defaults and promotion gates remain in their owning specifications. Amend those specifications together when changing them rather than overriding them here. Implementation evidence stays in existing RFCs/tasks and ledgers, without a parallel roadmap or execution queue. Maintainers must verify and confirm consequential design choices; this document assumes neither a human contribution ratio nor ownership of unconfirmed ideas.

## 1. Decision summary

Mechanism refactoring should deliver **better accepted outcomes within comparable complete budgets, or equivalent outcomes at lower complete cost**. This design follows task state and remaining budget → method choice and prior expectations → execution → feedback testing those expectations → revised continuation. The small kernel addresses loading and runtime boundaries; mechanism convergence makes that infrastructure support more effective method choices.

Propose the following structure:

1. **One governed execution path.** Quota retains policy/admission, a unified Turn lifecycle owns execution, validation, settlement and recovery, heartbeat supplies wake/continuation, and products retain Host adapters. Converge normal paths through C1/C4/C9 and retire duplicates, allowing internal API changes with coordinated caller migration.
2. **One current method chooser per admitted work item.** The Agent judges in a single session; the Controller judges in an explicitly selected dual-role profile. It compares feasible conditional continuations within the remaining budget. Stride defines work scale/review, Yardstick/Explore supply measurements and candidates, Decision Context qualifies relevant facts, and Core checks legality.
3. **Connect feedback through decision episodes.** At meaningful judgment boundaries, relate the then-visible state, expectation, actual method, cost, observation and next choice. Feedback must revise expectations, candidates or continuation, or support justified continuation; artifacts, messages and receipts alone are not method benefit.
4. **Improve policy through the same decision ownership.** First qualify feedback adoption by the current model, then calibrate forecasts, and use evidence to decide whether to learn value estimates or allocation. Reward Memory carries scoped experience, Skills carry qualified procedures, and application receipts verify adoption; they serve this decision path.
5. **Make follow-up optional.** A global or Goal steward checks the work it delegated. Agents can advance autonomously and return results with follow-up disabled (see §5.7).

This document delivers a target design without starting experiments, training models, publishing Skills, activating capabilities or changing production defaults. Consequential choices are AI-assisted proposals pending maintainer confirmation.

## 2. Problem, objective and decision model

Consider improving proxy scores without improving authoritative results. Continued search, proxy calibration, a method change and direct authoritative evaluation have different prerequisites, durations and later opportunities. The right choice depends on current evidence and remaining resources; an action has no fixed value across stages.

**Compare feasible conditional continuations.** Each candidate explains the first action, expected observations, continuation under important results, and whether acceptance can finish in time. Accepted artifacts, pending work, evaluation resources and confirmation time belong in the state. Numerical tasks compare expected outcomes under frozen terminal rules against a strong continuing baseline; non-numerical tasks compare deliverable outcomes and risks under their original acceptance without inventing a universal score. Wall time, tokens and tool/evaluation resources remain separate constraints, including preparation, reads, failures and final confirmation.

Refactoring must therefore explain who judges from what evidence, which testable expectation supports a choice, what feedback supports or refutes, how subsequent real work responds, and whether it beats the original continuation at the same budget. Unifying entries alone cannot answer this; building a new model or receipt first cannot substitute for it.

Compose the existing [budgeted-planning](target-yardstick-stride-decisions-v0.md#budgeted-planning) and [action-value evidence](../../research/budgeted-research-planning.md#action-value-evidence) contracts rather than creating another optimization theory or decision specification. Without reliable benefit estimates, retain uncertainty and use bounded discriminating checks. Confident probabilities or immediate gain/cost ratios do not constitute optimal planning.

## 3. Scope and invariants

Cover execution, method feedback and cross-task reuse in engineering and budgeted research. Preserve original Goal/Agent/Todo/Turn/effect identities, claim/lease, Stop, once-only settlement and acceptance authority. Execution legality, accepted outcomes, method quality and experience utility remain distinct; retain unknown, failed, rejected, cancelled and negative outcomes.

Hold authorized inputs, accepted outcomes and failure/recovery boundaries stable while changing internal modules and interfaces for convergence. Reuse correct rule ownership rather than freezing the current code shape. Convergence requires migrating real callers and retiring replaced normal producers. Public contracts and durable state need explicit migration; historical readers remain only for actual consumers.

Add no universal orchestrator, workflow DSL, global score, universal episode store or Python decision owner. Full TypeScript migration, dual models, a separate Meta Model and a particular memory provider are not prerequisites for the first useful feedback loop.

## 4. Current architecture: responsibilities and real paths

### 4.1 Seven responsibility boundaries

These are implementation roles, not a new capability catalog or seven services to build. A file may expose several adapters; consolidation depends on duplicate ownership of a fact or rule.

| Responsibility | Current mechanisms and actual ownership | Excluded responsibility |
| --- | --- | --- |
| Goals and execution authority | Goal/Vision/acceptance/Todo; [acceptance authority](../../../loopx/control_plane/goals/acceptance_authority.ts), [quota decision](../../../loopx/control_plane/quota/run_decision.ts), [lease](../../../loopx/control_plane/work_items/task_lease_acquire_decision.ts), [effect](../../../loopx/control_plane/effect_program.ts). | Experience, scores and model suggestions grant no execution authority. |
| Runtime and recovery | Heartbeat/scheduler, [public Turn](../../../loopx/cli_commands/turn_run_once.py), [executor](../../../loopx/control_plane/turn_driver/executor.py), [settlement](../../../loopx/control_plane/turn_driver/settlement.ts), [pure continuation controller](../../../loopx/control_plane/turn_driver/loop_controller.ts); [requests/steering](../../../loopx/control_plane/collaboration/request_control.ts) and [return](../../../loopx/control_plane/collaboration/return_delivery.ts) retain original identities. | Wakeup is not admission, process exit is not acceptance, and continuation control does not select methods for the model. |
| Context composition and delivery | [Quota emitter](../../../loopx/cli_commands/quota.py), [TurnEnvelope](../../../loopx/control_plane/quota/turn_envelope.ts), Capture/Progressive/Delta/[native lifecycle](../../../loopx/control_plane/quota/native_context_lifecycle.ts); [capability hooks](../../../loopx/control_plane/capability_hooks.py) and [contribution validation](../../../loopx/control_plane/turn_driver/capability_context.ts) bind selected work. | Content selection, encoding and recovery differ; a projection is neither a new fact store nor a method chooser. |
| Method choice and its specification | The hosted Agent judges; [Stride](../../../loopx/control_plane/work_items/stride_policy.ts) specifies work shape/review, [Yardstick](../../../loopx/control_plane/work_items/yardstick_decision.ts) specifies local target/measurement/next method, and [replan semantics](../../../loopx/control_plane/work_items/replan_semantics.ts) qualifies existing obligations. | A TypeScript codec does no research; structured declarations prove neither execution nor goal gain. |
| Evidence, triggers and fact qualification | [Explore context](../../../loopx/control_plane/capabilities/explore_turn_context.ts) and [result writeback](../../../loopx/capabilities/explore/result_writeback.py) manage findings/measurements; [repeat/cadence triggers](../../../loopx/control_plane/work_items/replan_history.ts) and [external review policy](../../../loopx/control_plane/work_items/progress_review_policy.py) form scoped signals; [Decision Context](../../../loopx/capabilities/decision_context/README.md) and [Material Lifecycle](../../../loopx/capabilities/material_lifecycle/README.md) manage sources and qualification. | Do not normalize every signal into one score. Enabled assist policy can form an obligation; not all external assessments are ignorable advice. |
| Experience and procedural reuse | [Turn Recall](../../../loopx/capabilities/agent_turn_recall/core.py), [Reward Memory application](../../../loopx/capabilities/reward_memory/application.py), [procedural experience](../../../loopx/capabilities/reward_memory/experience_quality.py), [utility](../../../loopx/capabilities/reward_memory/memory_utility.py)/[reducer](../../../loopx/capabilities/reward_memory/utility_reducer.py), and [Skill delivery](../../../loopx/capabilities/project_skill_delivery/README.md). | Context construction, method adoption, benefit and procedural publication are different facts; no automatic provider-ranking update. |
| Independent validation and quality | Original task validators/acceptance, [change-quality](../../../loopx/capabilities/change_quality/README.md), and specialized [Anti-Entropy](../../../loopx/capabilities/anti_entropy/README.md) oracles. | Quality qualification proves neither task success nor useful experience; Anti-Entropy owns no separate delivery-receipt store. |

### 4.2 Five existing paths

1. **Admission to execution.** [`build_quota_should_run`](../../../loopx/control_plane/quota/should_run.py) prepares sources, composes routes/guards and builds the payload; [`live_decision.py`](../../../loopx/control_plane/quota/live_decision.py) handles original receipts and re-entry. `turn_run_once.py` consumes that decision and calls `run_loopx_turn_once`. Quota CLI still projects after capture; [`build_loopx_turn_plan`](../../../loopx/control_plane/turn_driver/driver.py) retains current/historical contract branches. Shared admission exists; ordinary output and execution orchestration are not fully converged.
2. **Replan to subsequent observation.** [`autonomous_replan_obligation_from_runs`](../../../loopx/control_plane/work_items/autonomous_replan_obligation.py) prioritizes typed repetition, then a pinned assist-policy assessment, then the ordinary trigger. Staged reads and ACK belong to that obligation; `replan_semantics.ts` and [`progress_delta.ts`](../../../loopx/control_plane/work_items/progress_delta.ts) qualify Stride and recorded semantic change, not independent outcome quality. [`decisionFollowthrough`](../../../loopx/control_plane/work_items/replan_context.ts) links the original choice, planned Todos and later records while retaining `execution_and_goal_gain: unknown`.
3. **Local method to execution record.** `normalizeWorkYardstickDecision` already has `next_action.method_id/reason/cost_bound` and `prior_finding_id`; `projectWorkYardstickCue` has `previous_decision_followthrough`, comparing planned and executed methods. Explore's [`execution_observation`](../../../loopx/control_plane/capabilities/explore_execution_observation.ts) carries candidate digest, actual method, deviation reason, costs and result references. These are validated record relations; independent acceptance still belongs to the original evaluator.
4. **External facts to a scoped decision.** Decision Context's [`runtime`](../../../loopx/capabilities/decision_context/runtime.py) assembles sources/recall; [`review_settlement`](../../../loopx/capabilities/decision_context/review_settlement.py) requires the original user-gate event for a proposal and has a separate lawful `no_change` route without a proposal; [`outcome_feedback`](../../../loopx/capabilities/decision_context/outcome_feedback.py) links later results. Its complete review lifecycle must not become mandatory for ordinary Turns.
5. **Memory to current context.** `run_agent_turn_recall::apply_guidance` uses `outcome=applied` to insert experience into private context; its `artifact_ref` is the situation fingerprint. Applicability is explicitly left to the Agent. This application concerns a context artifact and alone proves neither host reading, method adoption nor execution. Generic `apply_reward_memory_recall` already supports caller-owned application, but a Boolean assertion cannot replace independent artifact inspection. [`turn_hooks.py`](../../../loopx/capabilities/reward_memory/turn_hooks.py) has recall and post-outcome ingestion; its current automatic result field is an experience reflection, not generic method-adoption proof.

### 4.3 Defaults and in-flight boundaries

[`machine_defaults.py`](../../../loopx/capabilities/todo_replan_cadence/machine_defaults.py) gives Goals without an explicit cadence override review every **6 effective work Turns** and `evidence_conditioned_v1` Stride when machine configuration has not overridden them. Explicit off, machine settings and legacy configuration retain their meanings; the underlying schema's off is not the complete product default. Yardstick independently defaults to false; Explore is off without explicit/machine configuration. Progress-review, Reward Memory, Decision Context and Material Lifecycle retain their activation boundaries.

The replacement inventory was verified against [`6b12a4906eccdc9151de117e13abff69564fdf99`](https://github.com/loopx-project/loopx/commit/6b12a4906eccdc9151de117e13abff69564fdf99).

| Original proposal / final head | Replacements at this checkpoint | Remaining qualification |
| --- | --- | --- |
| [C1 #8266, closed](https://github.com/loopx-project/loopx/pull/8266#issuecomment-7077914025) · `eb21cab8e2f2` | [Default C1 work contract](https://github.com/loopx-project/loopx/pull/8956), [Complete Turn default and legacy selector retirement](https://github.com/loopx-project/loopx/pull/9176) and [selected-scope native replay across epochs](https://github.com/loopx-project/loopx/pull/8942). | Finish ordinary caller migration and retire replaced writers with named history readers. |
| [Turn #8484, closed](https://github.com/loopx-project/loopx/pull/8484#issuecomment-7077914928) · `b7e4e01cc423` | [Batch planning](https://github.com/loopx-project/loopx/pull/9090) and [managed Codex Worker writeback isolation](https://github.com/loopx-project/loopx/pull/9129) support the single-Worker path. | Qualify the opt-in Controller/Worker session lifecycle through its actual callers and compare same-budget outcomes before promotion. |
| [Method operators #8516, closed](https://github.com/loopx-project/loopx/pull/8516#issuecomment-7077915849) · `92c3d38d7adc` | [Todo meta-goal specification](https://github.com/loopx-project/loopx/pull/9209) and [persistence](https://github.com/loopx-project/loopx/pull/9214), the [verifier hook contract](https://github.com/loopx-project/loopx/pull/9262) and [opt-in staged prefetch](https://github.com/loopx-project/loopx/pull/9213) landed under their respective owners. | Qualify adoption and outcomes through each real caller. The Turn lifecycle keeps execution authority. |

The [opt-in Codex CLI preview](https://github.com/loopx-project/loopx/pull/9941)
uses two native sessions inside one C1 Turn. After Core exits before recording
the result, the preview can recover a matching native Controller completion and
continue independent validation and settlement on the same attempt. An open or
ambiguous native attempt stays unresolved.

The CLI continuation candidate validates the Goal's original canonical creation
receipt and the latest completed native input in each role before reusing the
pair in a new admitted Turn. File and SQLite runs with fixed responses verified
that the new Turn settled once, attributed only its new requests to each role,
and left the predecessor unchanged. Stale predecessors were refused before
launch. File and SQLite recovery checks also interrupt Core after the Controller
completes and before final usage is saved. The original Turn settles with usage
unobserved, then the next Turn can still qualify the original role pair.
Installed Workbench use and same-budget product qualification remain open.

The [existing benchmark worker](../../../benchmark/README.md#c1-controllerworker-conformance)
can select the same C1 preview and carry its original Turn identity through
recovery. A local Codex run with fixed model responses on File and SQLite
verified independent rejection, one debit on success, and receipt replay
without new model requests. On SQLite, after Core exited before recording the
result, the worker found the original Turn by its instance ID and resumed at
validation without a new model request. This qualifies the shared entrypoint.
The same Turn retains each role's reported cumulative tokens as a stable
measurement. Success, independent rejection, and recovery preserve the
attribution. Incomplete reports stay unobserved.
Matched accepted outcomes and complete costs remain to be measured.

### 4.4 Composition this design adds

Execution convergence belongs to C1/C4/C9. Stride already has `next_probe` predictions/adoption conditions and `previous_review`; local choices, execution observations and followthrough also exist. The gap cannot simply be described as having no loop. Inspect real callers to establish whether prior expectations inform work, feedback tests them, the next decision consumes the result, and multiple modules still interpret the same rule.

This proposal centers method-decision feedback, specifying composition order, structural migration and policy evolution. Linking context application to an actual decision is one verification seam, not a unified decision model or mandatory new infrastructure. Source availability, actual model adoption and matched-budget benefit require separate evidence.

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

These are target calls, not shipped unified-entry or calibration-model claims. Original work/evidence records hold current task state; current feedback does not detour through long-term memory. Reusable evidence still requires original outcome qualification, enablement and authority; dotted edges trigger neither automatic training nor publication.

The current judgment uses the existing model response without a fixed extra evaluator session. Local feedback creates no second Turn or work-quota charge; model/tool usage still counts against its original budget. Full replan writes its plan and settles the original work; subsequent work needs fresh admission. Without relevant change, continue the original work while preserving due obligations.

Session/attempt binding identifies the current chooser. In dual roles, Worker observations return to the original Controller; multiple Agents retain request, receiver-adoption and result-return contracts. Inspect artifacts through the same authorized environment and original tools when needed. A Worker summary alone cannot establish adoption, and a shared workspace grants no uncoordinated second writer.

### 5.2 What one method judgment needs

This relates existing records, not a universal packet or per-Turn form. Detailed planning and causal-evidence rules remain in the joint RFC.

| Content | Ownership, record and consumer |
| --- | --- |
| Objective and executable scope | Original Goal acceptance, work source/capture, Todo, lease, budget and stop conditions. Core determines admissible work; method advice cannot override it. |
| Then-visible state | Explore candidates/valid artifacts, measurement scope, prerequisites/counterevidence, pending results, remaining resources and confirmation windows; bind revisions and availability times, preserving missing coverage. |
| A few feasible continuations | The current chooser compares concrete methods, prerequisites, observations, important branches and terminal confirmation. Continuing the original route is a candidate; `grow/switch/verify` labels alone do not define a treatment. |
| Pre-choice expectations | Original Stride `next_probe` or local reasoning/findings hold key predictions, basis/ranges, cost bounds and what would change the next step. Read details through references rather than overfilling bounded short fields or inventing precise probabilities. |
| Choice | When enabled, Yardstick uses `work_yardstick_decision.next_action`; otherwise use original task/path records. Full review uses Stride/Vision and absorbs the same evidence without a competing local plan or implicit Yardstick activation. |
| Actual work and feedback | Original `execution_observation`, measurements and independent validators record actual methods, candidates, deviations, costs, outcomes and availability times. Followthrough compares prior expectations; a plan cannot manufacture execution. |
| Next decision and terminal outcome | Original `previous_review`, followthrough and findings explain the supported/refuted expectation and actual continuation. Relate outcomes under frozen horizons/rules without crediting all delayed gains to the last action. |

Context composition deduplicates by original identity/revision while retaining distinct evidence meanings. Existing typed owners qualify structure and ownership; the current model judges methods. Python retains necessary IO/adapters without copying semantic rules. Missing historical forecasts stay missing rather than being backfilled from hindsight.

### 5.3 Complete order from trigger to feedback

1. **Resolve work and obligations.** Core handles admission, refusal, wait, Stop and recovery under the original identity. Relevant findings, refuted expectations, resource/source changes or probe boundaries may trigger local reconsideration; local choice does not discharge full replan obligations.
2. **Assemble then-available evidence.** Explore owns measurement/candidate provenance. Decision Context qualifies configured facts and retains its own formal-proposal review. Compare authoritative/proxy measurements and experience by their questions, separate incomparable scopes, and handle operations missing authority facts through their original gates.
3. **Compare complete continuations and record expectations.** The current chooser considers prerequisites, information value, candidate improvement and final confirmation, selecting a feasible first slice and subsequent conditions. A probe without immediate score gain may be worthwhile, but must explain which later judgment it could change. A candidate whose confirmation cannot finish is not an accepted outcome.
4. **Qualify and execute the first coherent slice.** Original owners check references/scope; effectful operations recheck current authority. Invalid methods/data require rereading or reconsideration, and actual deviations require a reason. Preserve valid artifacts and complete cost rather than ignoring counterevidence to keep the plan.
5. **Test prior expectations with results.** Match the exact candidate, workload, evaluator and horizon. Supporting evidence can justify continuation; counterevidence changes candidates, applicability, validation order or investment. Late results belong to their original experiment; pending/failure/cancellation does not become zero gain. The next choice uses only evidence available then.
6. **Separate settlement from policy evaluation.** Original acceptance governs outcomes and once-only settlement. Improvement after switching does not prove an advantage over continuing. Matched continuation and new-task evaluations belong to the original experiment owner. Failed evaluation retains uncertainty without blocking completed outcomes or reopening execution; replay restores original records/relations without new work or spend.

Out-of-scope changes to objectives, acceptance or budgets still use original Goal/Vision/authority operations. Feedback supplies reasons for amendment, not permission.

### 5.4 Two feedback timescales and policy evolution

Current-task feedback directly informs the next method choice. Cross-task improvement turns conditions, expectations, observations and limitations into reusable knowledge. Follow the existing [action-value evidence](../../research/budgeted-research-planning.md#action-value-evidence) stages:

| Stage | How it affects the next choice | Cost and qualification |
| --- | --- | --- |
| Current model uses feedback | Revise candidates, validation order or investment, or continue with evidence; reuse the existing response and decision records. | First qualify actual subsequent-work adoption, then matched-budget outcomes; a new model/field is not a prerequisite. |
| Calibrate verifiable forecasts | Use prior forecasts and matching outcomes to correct duration, probe results, confirmation feasibility and benefit ranges; retain unknown for mismatched scopes. | Needs coverage, missingness handling and holdouts separated by task/source run. Better calibration does not automatically improve choice. |
| Learn value estimates or allocation | An optional Meta Model estimates terminal value conditional on state, remaining budget, concrete action and continuation policy for the original chooser. | Adds data, training/inference, version maintenance and distribution-shift costs. Requires behavior coverage, matched comparisons and frozen-policy new-task evaluation; authority/acceptance stay with Core. |

One trajectory is not a counterfactual label for unchosen actions; adjacent episodes and shared prefixes are not independent samples. Future outcomes cannot enter decision-time features. Evaluate the inexpensive current-model approach first, then use observed prediction errors and outcome/cost evidence to decide whether later stages justify investment. Diagnostic records do not authorize training.

**Experience and procedures are carriers.** Reward Memory uses `procedural_experience_contract_v0` for applicability, observations, attribution limits and `future_behavior.trigger/action/validation/stop_condition`. Original validators qualify the exact reflection/evidence before enabled ingestion. Later recall checks current applicability before adoption, ignoring or refutation. Stable procedures may become Skill candidates, with separate publication/installation/activation authority. Experience neither stores current work state nor automatically changes provider ranking.

**Adoption verification is an optional seam.** First inspect experience use through existing decision, execution and outcome references. Only if a concrete caller cannot relate original recall to its decision, consider optional `reward_memory_application_json` in `reward_memory/turn_hooks.py`: reference the original recall set, actual decision revision and judgment; the original application owner independently inspects the artifact and creates a distinctly namespaced receipt idempotent on original recall/decision revision. Typed boundaries qualify identity/structure, Python remains IO/adaptation, and the original Turn journal retains results without another queue.

Old context-applied receipts still describe context artifacts only. Missing original recall, wrong work/revision, revoked sources or self-asserted verification cannot become adoption; a new query cannot impersonate original recall. Registration retains original budgets; strict hosts return an empty string without relevant judgment, while older hosts/unregistered fields require no fabricated value. A receipt covers only the inspected decision revision, proving neither internal causality, execution nor helpfulness; those require subsequent work and attribution evidence. The concrete caller and owning specifications confirm field name/version, **without making this extension a mandatory first-loop deliverable**.

### 5.5 Structural convergence, code placement and retirement

| Change | Existing placement and target responsibility | Evidence of completed convergence |
| --- | --- | --- |
| Ordinary execution and recovery | `quota_result_delivery.py::_publish_quota_result`, `quota/cli_projection.py`, `turn_driver/driver.py::build_loopx_turn_plan` and heartbeat callers enter one lifecycle through C1/C4/C9. | One owner maintains common post-admission rules/result writeback; callers migrate, duplicate normal writers/failure interpreters retire, and historical readers have explicit consumers. |
| Input for one method judgment | `explore/turn_context.py`, `work_items/replan_context.ts`, `yardstick_decision.ts` and capability hooks deliver evidence from the same then-visible sources. | Duplicate reading/scope interpretation has one typed owner; no capability chain produces competing next actions or makes Decision Context a mandatory global entry. |
| Expectations, execution and the next choice | `stride_policy.ts`, `explore/result_writeback.py`, `explore_execution_observation.ts`, `projectWorkYardstickCue` and `decisionFollowthrough`. | A real caller traces expectations, actual methods, results and next work. Repair missing producers/consumers and retire replaced summary reconstruction or parallel judgments rather than only adding fields. |
| Cross-task knowledge and calibration | Reward Memory's `experience_quality.py`, `turn_hooks.py`, `application.py` and `memory_utility.py`; forecast evaluation remains with research experiments and Target/Stride ownership. | Experience references, forecast calibration and policy benefit have separate consumers/evidence. Add needed relations without making recall, the utility reducer or Core another policy scheduler. |
| Product readback | Existing Goal workspace, work details, research history and CLI. | Original records explain then-visible basis, expectations, feedback, next actual work and unknowns. Qualify changed journeys within the product and adapter boundaries in §9. |

Reshape internal APIs for this target and migrate real callers together rather than indefinitely adding adapters to preserve old code. Independently evolving rules keep separate owners. Temporary coexistence must name callers, exit conditions and recovery purposes; a common rule has one owner at completion. Reuse the scope and owners of the focused replacements for #8516 in §4.3.

**Route A and C1 context readback.** [Route A](monorepo-distribution-split-v0.md#product-and-benchmark-execution) ships Explore orchestration, branch planning and replay in the matching Research wheel. The small kernel owns the existing `explore turn-context` read, including the bounded evidence projection, source Goal and Agent checks, and revision-bound paging. Both new [C1](controller-executor-unified-contract-v0.md#9-validation-and-acceptance) Turns and saved Turn commands use this reader across installation, removal and reinstallation. Without a ready Research wheel, the reader returns existing scoped evidence and its read commands. Optional planning, full summaries and direct Explore recording remain gated on the matching wheel. Page continuations still check the result revision and restart at the first page when the projection changes. The original capture, admission, authorized settlement and evidence ledger retain their existing owners.

**C9 lease lifecycle requests.** The [Python lifecycle adapter](../../../loopx/control_plane/work_items/task_lease_acquire_adapter.py) sends renew, transfer and release. A promoted Goal continues to select its canonical provider even during provider loss. The [TypeScript lifecycle owner](../../../loopx/control_plane/work_items/task_lease_lifecycle.ts) still replays the original source-backed receipt, releases the exact retained lease and closes a verified historical fence. Those operations preserve the original operation identity and lease generation.

An isolated Goal using the Core 2.4.1 wheel completed File → SQLite → File
through `task-lease` and `authority-archive`. Transfer, renewal and release
replayed their original receipts and lease generations on both providers. An
isolated archive restore passed the history and receipt-index audit. An active
lease and an incorrect plan digest blocked migration. A stale version or a
missing selected SQLite store blocked the lease command. Restoring SQLite made
the original release receipt readable again. A new lease acquired and released
on SQLite kept its release receipt after returning to File. Historical receipt
replay, expired lease release and verified fence close passed their existing checks.
[Tested source](https://github.com/loopx-project/loopx/tree/66ab11110755cc3c5901b6a79025840232d1c956) ·
[Reviewed provider cutover](../../reference/file-authority-state-log.md#reviewed-filesqlite-cutover)

The `task-lease` CLI resolves a globally linked Goal's registered source before
using that lifecycle. An explicit runtime still takes precedence. Source loss
refuses readback and release until the link can be resolved. The File and SQLite
regression switches providers after settlement and replays the original
lifecycle receipts while a later lease retains its own generation.
[Linked lease recovery](../../../tests/control_plane/test_task_lease_argument_recovery.py)

**Subtraction Gate compliance.** Follow the
[Subtraction Gate & Anti-Context-Gravity Rules](controller-executor-unified-contract-v0.md#subtraction-gate)
and the [small-kernel rules](monorepo-distribution-split-v0.md#subtraction-gate).
Retire duplicate producers of normal work, including any `v0` projection
that still creates decisions alongside its replacement, and consolidate
duplicate Python/TypeScript wrappers in the same slice.
[C9 planning](https://github.com/loopx-project/loopx/pull/10024) accepts the
Complete Turn source alone on the current path. Saved attempts and supported
rollback still use the historical envelope reader.

`--context-delivery off` selects full inline presentation from the same
decision source. Keep it for ordinary machine consumers and for
[Codex recovery of an original prepared capture](../../../loopx/control_plane/turn_driver/codex_execution_preparation.py),
which uses `quota context-project` with both delivery layers off.
For each transitional adapter, mode, or `legacy_fallback` path, name its
active consumer and retirement milestone. Use observed usage, replay and
rollback evidence to qualify its replacement before removal.

The verification matrix should share invariant checks across modes and keep
ledgers bounded (see the audit of `main@f15ebdd16b` and PR `#8266`).
Retirement must preserve exclusive leases and fencing, default-deny authority
and ACL isolation, exactly-once settlement, same-origin counterfactual
checkpoints, and the existing failure counterexamples.

### 5.6 Complete example: budget changes should change the method

The following times are **synthetic design assumptions**, not measured costs. A valid incumbent exists; a new candidate improves the proxy but not authoritative results. Ninety minutes remain, final confirmation is expected to take 25 minutes, and another 20 minutes is reserved for reading/control/recovery.

| Boundary | Judgment, execution and original record |
| --- | --- |
| State and candidates | Preserve matching candidate/workload/revision measurements and the valid incumbent. Plan A spends 45 minutes tuning; plan B first spends 15 minutes on a discriminating check, leaving 30 for conditional repair or switching. Both also reserve confirmation and other costs. |
| Prior expectation | B justifies its cost only if the check can affect continuation: a tail-constraint counterexample stops expansion of search against that proxy; absence of that counterexample retains the route while narrowing uncertainty. Preserve expectations/conditions in original `next_probe`/findings before results. |
| Choice and execution | The example selects B within original authority, recording actual method, candidate, duration and deviations. An overrun triggers reconsideration against the remaining confirmation window rather than a new Turn extending the deadline. |
| Feedback changes next work | Suppose the check finds a tail counterexample, refuting the premise that tuning can simply expand. The next real work repairs that constraint and revises proxy applicability. Merely recording that reflection occurred is insufficient. |
| Confirmation and terminal outcome | Suppose the repaired artifact passes checks but matches the incumbent's authoritative score. Retain a valid outcome under frozen rules, full costs and the lack of improvement. This does not prove B beats A; A's counterfactual remains unknown. |
| Same state, different budget | With only 20 minutes initially, expected 25-minute confirmation cannot finish. Do not copy B or substitute an unconfirmed candidate as the outcome. Retain the accepted artifact and perform only feasible authorized work, or end under original stop conditions. |
| Next task and calibration | Qualified experience carries the tail condition/counterexample; an applicable new task can validate earlier. Corresponding prior duration/result forecasts support scoped calibration, while choices still compare remaining budget and alternatives. Neither a Skill nor a Meta Model is a prerequisite. |
| Whether policy improved | Use the original pilot for matched continuations from equivalent recoverable states, then frozen-policy new-task evaluation. Compare terminal outcomes and complete costs, retaining failures; this example only explains how feedback changes work. |

### 5.7 Optional supervision of delegated work

A steward checks whether the work it delegated meets the original request and
whether the result reached the original conversation. **Enable supervision per
Goal or globally.** One steward can check several requests together without
assigning a supervision task to each LoopX Agent. An existing coordinating Agent
can act as the Goal steward for delegations within that Goal. The global steward
can follow its own requests across authorized Goals. Either scope works on its
own and neither grants additional access.

**The steward's operating mode determines when it checks.** Either trigger
works at either scope.

| Operating mode | When to check |
| --- | --- |
| A long-running Personal Agent acts as steward | During autonomous execution, the steward checks open requests as part of its existing planning or review. No extra timer is required. |
| An ordinary steward | The user can enable a [Monitor Todo](../../reference/protocols/quota-monitor-observation-receipt-v0.md) (`continuous_monitor`). It checks requests in batches when due and involves the steward only for material changes that need judgment. |

Both paths use the same helpers to read authorized receipts for the current
request revision, linked progress, acceptance evidence and remaining work.
A Monitor Todo can name the capabilities it needs. Listing them grants no
authority. For example, if a partial reply identifies outstanding verification,
keep that work open. Fresh evidence on the linked task can justify waiting even
without a new message. Missing evidence leaves progress unknown. When a reminder
is warranted, follow up on the original request and reuse reminder receipts by
request revision and stall phase to avoid duplicate reminders across triggers.
Recheck authority, stops and relevant owner decisions before acting.

**Migration and acceptance**

First let Goal continuation read work state directly, independently of monitor
settings and failure backoff. Preserve the existing delegation follow-up preset
and user settings. Exercise both triggers on the same requests before
retiring duplicate decisions.
[Workbench](steward-unified-entry-v0.md) retains session grants and Host
operations. Only the original execution path drives Goal-bound sessions.
This design adds no supervision scheduler or mandatory steward model call per Turn.

With supervision off or monitor reads failing, Agents with autonomous execution
enabled must still advance, validate, replan and settle under the original budget,
authority and stop conditions. The delegation protocol still owns delivery,
return to the original conversation and recovery from delivery failures.
Disabling supervision must also suppress queued reminders. Compare actual
deliveries, missed follow-ups, duplicate reminders, extra model calls and human
intervention costs with supervision on and off.

#### 5.7.1 Workbench responsibilities and code retirement

After [#10982](https://github.com/loopx-project/loopx/pull/10982), the
[Workbench supervision service](../../../apps/workbench/packages/daemon/src/steward-supervision.ts)
handles ordinary session recovery. **The steward decides whether a delegation
needs follow-up. Workbench checks Host grants and acts.** The table tracks current responsibilities.

| Shipped responsibility | Boundary to retain or verify |
| --- | --- |
| Scope changes, dispatch and startup reconciliation share `applyStandingGrant`. The [web client](../../../apps/workbench/packages/web/src/loopx/supervision.ts) no longer issues bulk grants or infers authority from browser storage. | Keep per-task grants and skip reasons. Re-enabling a scope can restore a grant revoked by disabling that scope. It must respect an individual owner revocation. |
| [Dispatch](../../../apps/workbench/packages/daemon/src/steward-dispatch.ts) calls `StewardDispatchSupervisionHooks` (`onTaskDispatched`, `isTransientRetryEligible`) for standing-grant binding and transient-retry plan stop-loss protection. Automatic `MainConversationWakeRelay` (`steward-main-wake.ts`) parent wake turns have retired; child task progress stays quiet in SQLite, `StewardInbox`, and `loopx-context main-tasks` (retaining read-only timeline rendering for historical `child-task-report` entries). | Recheck live Host grant and parent Goal instance before an automatic retry. Idle 30s local supervision ticks short-circuit in O(1) when SQLite state and due retry deadlines are unchanged. |
| Periodic summaries per parent conversation have retired. Ordinary sessions still use `inspectTurn`, `detectNoProgressLoop` and `parseWorkerCloseout`. | Compare both steward triggers on the same verified delegations against [delegation observation](../../../loopx/control_plane/collaboration/steward_monitor_presets.ts) via `evaluateDelegationObservation`. Measure missed follow-ups, duplicate reminders and extra calls. |
| Goal-managed threads retain their original driver. Local recovery ticks never run Git or create reviews. For ordinary tasks, `steward_task_list` reads current reports even with recovery off. Only explicit review requests without a verdict use `observeReport`. Worker claims, missing items, empty replies and Git status remain evidence pending verification. Existing decisions remain readable in the [inbox](../../../apps/workbench/packages/daemon/src/steward-inbox.ts). | Only an explicit owner or authorized steward decision lets `reviewTask` accept or request rework. Keep the two-round cap and explicit owner override. Rework accounting and its receipt commit with Turn start. Use the original request and current revision to read linked work. |

**Cutover boundary.** Keep the steward's observation scope separate from Host
grants. Enabling a monitor cannot authorize retry or rework. Check the request ID,
revision, task, Turn and return destination against the original dispatch record.
Expose only the necessary status and evidence references to the steward. Keep
the full transcript local. If both triggers request rework for the same task,
Turn and review round, admit it once. Resolve unknown outcomes from the original
receipt. Preserve Workbench retry pauses for expired authentication and exhausted
quota.

**Original conversation.** For registered receivers, use Core `context_handoff`,
the receiver Inbox and the original return outbox. The private owner can request
one separate local support task per revision via `steward_session_handoff`
with `mode=spawn`, `delegation_goal_id`, `delegation_request_id` and
`delegation_revision`. Core verifies the source conversation and current receipt.
Use the same three fields with `steward_task_list` to read the local Turn beside
Core delivery and return receipts. After a lost response, the bridge reads the
same task once. An unavailable read leaves the outcome unknown. Only Core can
record delivery of the receiver's result. Support evidence neither accepts
the work nor changes the return audience. Unlinked sessions need no Goal.

**Earlier checks of individual paths.**

| Question | Observation | Limit |
| --- | --- | --- |
| Can two triggers review the same report twice? | In [#11175](https://github.com/loopx-project/loopx/pull/11175) at `703547e451`, two concurrent HTTP reviews of one report returned one pending verdict and stored one record. The baseline stored two. | The daemon shares an in-flight assessment within one process. A restart loses it. |
| Does the original conversation receive a deferred notice after restart? | In [#11177](https://github.com/loopx-project/loopx/pull/11177) at `a30dced58f`, the compiled macOS daemon with SQLite and synthetic adapters delivered once on the unchanged route. Removing the binding, changing the Goal, replacing its instance or adding an instance to a legacy binding kept the notice pending without delivery. | Two unversioned bindings cannot distinguish a recreated Goal with the same name. The earlier Linux run covered `a4d34eacc3`. |
| When is a corrected request overdue? | In [#11200](https://github.com/loopx-project/loopx/pull/11200) at `de8b40c939`, a request delivered at 00:00 was revised at 09:00. Both Core readers stayed quiet through 12:59:59. At 13:00 the receiver inbox showed one reminder for revision two. Replay and both readers suppressed duplicates. | Debian ARM64, File and SQLite, controlled clock and local inbox. Missing, retiring or conflicting Goal bindings prevented a new receipt. No external delivery was tested. |

At `c54fda9fac` in #11177, rebinding the parent to another Goal instance
blocked both concurrent and stored retries of the same client request.
Restoring the original binding returned the original task. A change during
agent selection left the request key unused. The client key alone cannot
identify a Core delegation. At `eab38c22db` in #11200, Chat kept the answer
when the reminder lacked a binding. After binding, the receiver saw one
reminder. Reading that history in Workbench does not prove daemon delivery.

Two subsequent checks distinguish the Host task from the Core return.

- **Host approval.** At `5ff19b4fdd` in #11177, replacing the parent Goal
  instance blocked approval (HTTP 409) and prevented queued workspace and
  thread work from starting. Across four daemon processes with SQLite and
  synthetic adapters, restoring the original binding allowed one Turn.
  Approving the same plan again returned 404.
- **Core return.** At `74620eeebe` in #11200 with
  [#11257](https://github.com/loopx-project/loopx/pull/11257) at `8fa5630850`,
  a receiver adopted revision two and linked its leased Todo. On File and
  SQLite the conclusion waited for the original Turn to complete. After
  the return worker exited just after appending the message, recovery
  rejected a different Turn and reconciled the original without a second
  append. The Web client read one return through the local proxy and Chat
  HTTP server. An unrelated open Host Turn supplied no request identity.

**Recovery across a pause and a history page.** We combined
[#11300](https://github.com/loopx-project/loopx/pull/11300) on main at
`5541212279` with [#11313](https://github.com/loopx-project/loopx/pull/11313)
at `3227b49666` locally. On File and SQLite, a partial reply followed by
29 messages left the original card outside the latest page. After cancellation,
loading earlier messages kept one cancelled card, no active assignment and
no pending refresh for that delivered reply. The test used Chat HTTP and the
Workbench proxy. It did not establish a Host-to-Core dispatch binding.

In a separate monitor check on the same backend code, pausing after a refused
poll prevented a wake. After reactivation only the new deadline opened a new
Turn. The original record stayed unchanged, with no extra spend or outbound
message. Recovery on the original deadline instead reused the original Turn.

**Acceptance examples.** Enable supervision with no child tasks, explicitly
authorize future tasks, close the page, dispatch a task, restart the daemon
and reopen the page.
Expect one effective grant. Revoke it and verify that neither reopening the page
nor daemon reconciliation restores it. On a separate task with a retry grant,
simulate a transient failure, a successful retry and a result awaiting
verification. `StewardInbox` and `loopx-context main-tasks` should record one
`pending_verification` state without injecting an unsolicited wake Turn into the
main conversation. If supervision is disabled
before retry, suppress the old retry and keep the original failure visible.

Compare both decisions read-only on the same authorized records, checking
omissions, false alarms and extra calls. Switch one action in one scope at a
time, reconcile in-flight operations before switching and retain receipts on
rollback. Keep the local path for standalone Workbench and ordinary sessions
without a verified delegation link. Remove a timer, storage access or
compatibility branch only after its last consumer migrates. Extend the
[web conversation](../../../apps/workbench/packages/web/test/main-conversations.test.ts),
[daemon supervision](../../../apps/workbench/packages/daemon/test/steward-supervision.test.ts)
and [handoff instance isolation](../../../apps/workbench/packages/daemon/test/steward-handoff-instance-isolation.test.ts)
tests to cover these cases and reject unauthorized reads, rework on read-only
tasks and cross-instance operations outside the authorized scope.

## 6. Alternatives, references and principal costs

| Option | Trade-off and selection |
| --- | --- |
| Unify execution entries only, or only add memory/receipts | Improves runtime consistency or traceability respectively, but alone does not explain how feedback corrects expectations. Implement these specific seams when needed. |
| Method feedback in the current session, followed by staged calibration | **Recommended.** Reuses the authorized session, model response and records to first qualify changed real choices; extra cost is bounded reading, judgment, validation and relation maintenance. |
| Immediately add a separate Controller, Meta Model or full training store | Can study independent judgment/value prediction, but adds calls, data/model maintenance, deployment and recovery costs. Proceed only with evidence from prior stages and original authority. |
| Preserve all old paths behind one facade | Cheap initial migration leaves duplicate rules, tests and compatibility costs growing. Allow only a transition with exit conditions, not the target. |

Initial scale is one Agent doing engineering or budgeted research, followed by receiver-adoption qualification under the existing peer contract. Without a new relevant judgment, add no model call, mandatory record or remote evaluation relative to existing configuration; original recall keeps its activation policy. Judge feedback in the existing response rather than reflecting after every tool call. Reconsideration after source changes or arriving evidence still consumes the original budget.

Account separately for admission/delivery, judgment, execution/validation and subsequent experience/calibration: latency, tokens, tool/provider calls, storage and human intervention, including p50/p95 and complete coverage. Unknown is not zero. Reuse revision-bound sources, bounded views and deduplication rather than rereading full histories, adding per-field RPCs or eagerly loading every capability. Before introducing a predictor, establish whether gains cover training/inference, evaluation, distribution-shift maintenance and deployment requirements. This design requires no new service or model dependency.

The [budgeted-research rationale](../../research/budgeted-research-planning.md) owns objectives, theoretical conditions and staged learning; the [Controller RFC](controller-executor-unified-contract-v0.md) owns execution convergence. External references include [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) for separating recovery state from cross-task experience, and [Voyager](https://voyager.minedojo.org/) for environmental feedback and qualified procedural reuse. These mappings are design inferences, not LoopX benefit evidence. Cloud isolation, metering and operations retain original authority/quota contracts. No new performance or benefit measurements are reported here.

## 7. Safety, privacy and compatibility

Public projections retain necessary facts, opaque references and scope. Raw chat, trajectories, credentials, provider bodies and private paths stay within original boundaries. No automatic merge across Goal/Agent/corpus/revision; revoked, expired and counterexample-bearing experience remains inspectable.

Existing context application receipts retain their artifact meaning. A concrete caller adding decision relations cannot backfill or reinterpret old records. Register optional fields only for qualified opt-in callers; absence proves neither non-adoption nor failure. Older hosts cannot claim evidence for an unsupported relation. Existing effectful operations, strict schemas and independently deployed consumers retain their compatibility requirements.

Optional advice failures retain original fail-open behavior without swallowing authority, hard gates, acceptance or original replan obligations. Missing evidence for an authority-dependent operation follows its original owner rather than being bypassed as provider unavailability.

## 8. Migration and rollback

Pin base/head, real callers, old obligations and evidence, reusing matching-condition results. First select a real feedback need on the existing single-session path and connect prior expectation, actual work, feedback and next judgment, identifying duplicate rules and missing consumers. C1/C4/C9 migrate execution producers, consumers and recovery before retiring old normal branches. Sequence these paths by actual dependencies rather than waiting for each to finish completely.

Migrate callers with interface changes and retain explicit public/durable-format compatibility. Select a qualified profile for new admissions; pending attempts recover under their original identity, Host and receipt instead of changing sessions to hide uncertainty. Optional memory/calibration failure preserves original lawful judgment. Disabling a new consumer stops future adoption relations without reversing outcomes, rewriting predictions/negative results or repeating work/spend. Later model versions use original evaluation/promotion, never automatic promotion from a recalled success.

## 9. Composition validation and acceptance

Qualify real cross-owner behavior while retaining individual specifications. First show that feedback affects actual work, then separately qualify forecast quality and policy benefit.

| Scenario | Required composition evidence |
| --- | --- |
| Same work across entries | Ordinary, wait, replan, Stop, interruption/replay retain obligations, original identity, once-only settlement and no duplicate Host work. Common rules change in one place after migration; native/plain controls remain. |
| Globally linked Goal | With separate shared and source runtimes, resolve the Goal's source before quota admission, a Turn command or Turn-bound writeback. Stop checks, execution preparation, pending recovery and original receipt and journal reads use that source. Honor an explicit runtime override and reject a missing linked source before any guarded work. |
| Changed budget or evidence | Reconsider choice/confirmation for the same state with a different remaining budget. Refuted key expectations affect real work; supporting evidence may justify continuation. |
| Multiple signals and optional capabilities | Preserve original trigger/discharge rules; full review absorbs local evidence without another mandatory Controller, global user gate or per-tool reflection. |
| Stale, conflicting, late and unknown evidence | Reject wrong scopes/revisions. Forecasts precede results and revisions retain history; late evidence belongs to the original experiment, pending is not zero, and future facts are not backfilled. |
| Decisions and real execution | Original choice, method/candidate, cost, independent outcome and next decision correspond. Declarations, renaming and context injection do not replace adoption. Any application extension separately qualifies original recall and actual decision revision. |
| Cross-task reuse and learning | Trace evidence/applicability; reject revoked/expired/wrong-scope sources and retain counterexamples. Separate evaluation by task/source run, preserve unknown unchosen outcomes, and do not infer training authority from records. |
| Research wheel removal during C1 work | In the [shared installed regression](../../../tests/test_core_research_distribution.py), record evidence on an enabled Goal with matching Core and Research wheels. After removal, execute both the saved Turn’s original read command and the newly emitted command against the same Goal. Check scoped evidence, revision paging, read-only behavior and rejection of companion-only commands. Reinstall the matching wheel and verify the original read and normal Research workflow. This evidence applies to C1 context continuity and small-kernel installation and rollback. |
| Off, failure, older Hosts and recovery | Preserve lawful work and obligations without new mandatory fields/evaluation calls. Replay neither rewrites old forecasts nor double-writes/spends; old context-applied retains unknown method adoption. |
| Utility and procedural publication | Report forecast calibration, experience adoption and matched-budget policy benefit separately. Success is not automatically helpful; Skill qualification/publication/installation/activation each has readback. |

**Linux coverage at the frozen revision.** At
[`d402bc22b7`](https://github.com/loopx-project/loopx/commit/d402bc22b761aad7d1e59d189b847e053b819ce3),
the [original Linux run](https://github.com/loopx-project/loopx/actions/runs/47184913271)
recorded outcomes for 41,061 of 44,321 collected cases. The
[supplemental run](https://github.com/loopx-project/loopx/actions/runs/47269218908)
completed successfully on Linux x86_64 with Python 3.11.18 and reported all
3,260 cases missing from the first run. The selected and reported case IDs
had the same digest, with zero overlap with the first run and zero cases left
without an outcome. This checkpoint qualifies native test coverage for that
fixed checkout. Later revisions need separate qualification.

**Installed Workbench recovery on Linux.** At
[`c5b76b3d23`](https://github.com/loopx-project/loopx/tree/c5b76b3d23e96b516ea724abf11530a8cd7be316),
the Workbench installer ran with `--no-service` on Debian 12 ARM64. The daemon
used the installed Core 2.4.3 CLI. Native Codex 0.177.4 ran with bubblewrap
0.8.0 and a deterministic local provider. On both File and SQLite, a missing
`.codex` directory prevented the Worker command from starting. The independent
validator rejected the missing artifact. Explicit retry repeated validation
without invoking the Host or debiting quota.

After the fixture owner restored the directory, a fresh Turn completed the
same Todo. A revision continued with the new role sessions. Each store recorded
two debits. Replaying both successes added none. After restart the daemon
returned all three receipts to their respective Controllers, rejected the
other Controller and the Worker, and preserved journals, transcripts and
debits byte for byte. This covers the daemon API and CLI. Browser, Core HTTP
and automatic recovery remain outside this check.

A later Debian ARM64 check used [#11172](https://github.com/loopx-project/loopx/pull/11172)
at `8eea01935a` with Workbench `a4d34eacc3`. On File and SQLite,
Chromium showed the failed and committed Turns at widths of 1280 and
390 pixels after restart. With the CLI unavailable, the daemon returned
409 and the page disabled sending. Restoring the CLI recovered the same
Turn key without changing journals, transcripts or debits.

A separate SQLite control with all protected directories present failed to
start the sandbox launcher with `CODEX_HOME` under `/tmp`. Moving the binary
alone to `/usr/bin` did not help. A session home under the user's home
directory succeeded with the workspace still under `/tmp`. The Worker
permission profile stayed unchanged.

The installed Core and Research 2.4.1 composition passed the shared regression
on File and SQLite. After removal, the saved Turn command and a newly captured
command paged the same Goal's confirmed and refuted evidence. A stale cursor
required a restart at the first page, and a companion-only write was refused.
Matching reinstallation restored the summary and recording commands. The
original capture, registry and result log remained byte-identical, with zero
quota debit. This qualifies the local installation and readback boundary.
[Installed regression](../../../tests/test_core_research_distribution.py#L628)

A local C1 composition also ran the native Codex CLI with fixed loopback
responses on File and SQLite. The first Turn settled with both wheels
installed. After Research removal, a newly admitted Turn reused the same
Controller and Worker sessions and settled independently. Both saved execution
captures paged the same four findings, and the old cursor refused the new
revision. Matching reinstallation restored the summary and recording template.
Readback and reinstallation added zero model requests or debits and preserved
both captures, the Goal registry and the Explore result log byte for byte.

For an original managed App Session opened through a local global registry, the
native command transport resolves the registered Goal to its source registry and
runtime. Todo selection, lease preparation, declared validation and settlement
use that source. Replay returns the original Turn and a missing source refuses
a new Turn before reservation. [Managed App regression](../../../tests/test_native_steward_turn_host.py)

The same Goal source holds the managed Session's calendar and result receipts.
With File and SQLite, an unavailable source prevents a calendar Task from
starting. Restoring the source admits the original schedule. After a lost
completion acknowledgement and a restart, App reads back the same Task result
with one Host execution and one debit. A scheduled Session report also reuses
its original message and publication cursor after restart.
[Calendar Task regression](../../../tests/test_managed_session_calendar_tasks.py) ·
[Session report regression](../../../tests/test_native_steward_reports.py)

For an existing Todo-bound Turn, `turn plan` and `turn run-once` read the original heartbeat receipt through the same selection owner as `quota should-run`. A pending dependency keeps the original Todo's closeout command and blocks Host dispatch. An admitted attached heartbeat without a Host journal retains its original quota recovery command. An explicit replacement Todo produces `heartbeat_receipt_identity_conflict`. After closeout, the original Turn stays closed and a fresh Turn can select the successor. [File and SQLite regression](../../../tests/test_quota_bound_wait_recovery.py)

`refresh-state` uses the same source resolution before settlement admission
and post-writeback hook selection. File and SQLite close the linked heartbeat
at the original guard and replay it through the existing source command with
zero debit. The shared runtime receives the configured projection while the
source retains the Turn guard. A missing source refuses writeback, and an
explicit runtime override retains its existing precedence.
[Linked closeout regression](../../../tests/test_quota_bound_wait_recovery.py)
Direct execution-loss closeout can use the default runtime from its lifecycle
registry. [Lifecycle closeout regression](../../../tests/control_plane/test_execution_loss_closeout_cli.py)

Turn-scoped Todo completion, supersession, and replan successor creation use
the same source for the original receipt and mutation. Completion also uses
that source for its writeback hooks. File and SQLite reject missing sources and
honor explicit runtime overrides for completion and supersession. Replan
successor creation keeps the original obligation and requires a still-open
replan. [Todo receipt regression](../../../tests/control_plane/test_quota_settlement_cli.py) ·
[Replan successor regression](../../../tests/control_plane/test_replan_successor_guard_reentry.py)

The linked `todo receipt` and `todo result-read` entries also resolve that
source. Once it is reachable again, the commands return the original operation
receipt and accepted result bytes through their read-only contracts. A missing
source returns a diagnostic in both Markdown and JSON. Explicit runtime
selection takes precedence. [File and SQLite readback](../../../tests/control_plane/test_todo_completion_result_projection.py)

App and Lark use the existing Core receipt validator before returning a native report or scheduled result. The material receipt must match the original Goal, Agent, Todo and Turn settlement identity, including the existing saved-candidate recovery for the same frozen report. When a no-host recovery completes the remaining effects, the original journal supplies the durable writeback and spend evidence. The first App calendar reply stays reserved until its verified Core receipt and single original result event support publication. A temporary receipt-read failure leaves the calendar configuration readable. Restored proof finalizes the reserved reply on the original Turn using the existing Host result. Lark can read the original committed event after the Chat response is lost. The existing body and original-audience checks govern publication.

Qualify implementation through isolated File/SQLite real entrypoints, retaining original required qualification for other affected backends. Product readback covers current basis, prior expectations, negative feedback, next work and unknowns through App and CLI. For this RFC, Lark coverage ends at the local adapter. Its File and SQLite cases exercise original-receipt checks, loss of the Chat response and recovery from the original result event. Live Lark delivery and provider recovery are unverified. [Local Lark regression](../../../tests/test_lark_steward_reports.py#L107)

Effect evaluation reuses the [existing pilot and decision-episode acceptance](long-horizon-harness-benchmark-research-program-v0.md#action-value-episode), freezing task/model, budget/start state, visible information, horizon, arms and analysis. Change execution topology, feedback guidance or learned policy separately, retaining strong continuing controls, failures and complete costs. Distinguish forecast calibration, same-checkpoint continuation contrasts and frozen-policy new-task gains. Single successes, token reduction or receipt growth establish none of these. The from-start evidence below covers the selected local engineering tasks.

### Local matched acceptance for engineering workflows

Use the local matched comparison below as this RFC's workflow evaluation. EdgeBench remains a separate benchmark for broader Host and workload coverage. Report the measured pairs, failed arms and missing cost components together. Claims about comparative benefit still require accepted outcomes and complete costs under the matched conditions.

Use the native Codex CLI through the existing LoopX Turn entry point and an
isolated local backend. Compare the current method policy with the same entry
point plus budgeted method planning. Both arms start from identical frozen
inputs. Pin the product and Host revisions, model, reasoning effort, visible
evidence, tool scope, validator, and full resource ceiling before starting.
Keep execution topology and memory settings fixed. Use the existing pilot's
from-start comparison and report it with that scope. A checkpoint comparison
also needs independent proof that both arms restore the same research state.

Use one paired case to qualify the runner and independent evaluator. Preselect
two cases each for receipt recovery, bounded readback, and task continuation
before the outcome comparison. Freeze the permitted Turns and time for every
pair, including planning and evaluation. Capture the forecast before action
and record the method actually used, independent outcome, and response to new
evidence. Include model usage, elapsed time, validation work, and human effort
in costs. Retain failed and incomplete arms with their observed costs and
unknown results. Evaluate forecast calibration on prespecified held-out
episodes and measure transfer separately after freezing the policy.

**Local comparison checkpoint (2026-11-30).** On the source tree subsequently
merged in [#9631](https://github.com/loopx-project/loopx/pull/9631), six from-start
pairs used isolated SQLite, the same native Codex CLI profile and one 180-second
Host Turn per arm. Both methods passed 115/115 independent artifact checks. The
current-method arm committed five of six Turns. One Host result lacked the
required `next_action` field. The budgeted-planning arm committed all six. Observed
execution and validation took about 510 and 651 seconds respectively, with about
26 seconds of shared setup. Planning also used more uncached input and output
tokens. Billing and shared human effort remain unmeasured.

**Sensitivity to the settlement failure.** In the five pairs that settled in
both arms, each arm passed all 98 independent checks. Planning added 128.903
seconds of execution and independent validation. Removing any one pair from the
six scheduled pairs still leaves 65.490–148.036 additional seconds for planning.
The registered comparison retains all six pairs and the failed Turn.

Across the five jointly settled pairs, the original usage records also show
40,040 additional uncached input tokens, 81,024 additional cached input tokens,
and 3,941 additional output tokens for planning. Removing any one of these five
pairs leaves all three token differences and the measured time difference
positive. At common nonnegative rates for the recorded token categories, any
positive rate yields higher usage-based cost for planning on these pairs.
Actual billing and shared human effort remain unmeasured.

The original Host events show about 143 more native seconds for the planning
arm across the six pairs. About 51 seconds accumulated before the first
visible check, 22 from that check to the first visible pass, and 70 after it.
All 12 runs wrote forecasts before that check. Five method descriptions exceeded the collector's
290-character limit, which the shared task had omitted. The frozen forecast
analysis retains those five exclusions.

With the same frozen policy, the two held-out pairs scored 26/26 and 46/48 in
both arms. All four Turns committed through their visible task validator. The
second task failed the separate held-out acceptance in both arms. The evaluator
supplies `successor-ready` evidence. Both original artifacts looked for
`successor_ready` and returned wait on the same two successor transitions. The
visible example exercised only resuming the original Turn. With the event name
corrected, the planning artifact passed all 48 checks. The current-method
artifact also required a `successor` field on the evidence row. The task
supplies that identity in the request. With both corrections, the current-method
artifact passed all 48 in a separate diagnostic replay. The registered analysis
uses the original 46/48 scores. This readback uses the repeat after machine
sleep interrupted the first run. Three of its
four prior forecasts were usable. One forecast gave 90% probability to an
all-pass result that did not occur. The two completed outcomes with recorded
duration forecasts took 159–234 seconds less than predicted. These observations
leave calibration stability, transfer improvement and policy benefit open.
[Recompute the timing, forecast exclusions and frozen evaluator scores](https://github.com/loopx-project/loopx/pull/9668#issuecomment-7287223827).

For the all-pass forecasts, the current method's mean Brier score over both
tasks is 0.4148. Planning's one eligible forecast scores 0.0324. If the missing
forecast can take any probability from 0 to 1, planning's mean over both tasks
ranges from 0.0162 to 0.5162. This range includes the current-method score,
leaving the calibration ranking unresolved.

**Checking the excluded forecast.** In all four native sessions the forecast
file was written once, before the first visible check and implementation
edit. Three files matched the saved forecast digests. The fourth, for
planning on the resume task, had a 383-character method description against
a 290-character limit. It predicted an 86% chance of passing all checks.
The original 46/48 result gives a squared error of 0.7396. Including this
value only for sensitivity analysis gives planning a mean of 0.3860 across
both tasks. Each arm predicted one task more accurately. Two tasks cannot
establish a calibration advantage. The registered exclusion stands.

For the next local comparison, keep the current method as the control. Declare
the forecast limits and exact input vocabulary in the shared task. Freeze a
visible check that can distinguish feasible actions and retain separate
held-out checks. Reserve terminal validation first. Compare methods when fresh
evidence could change which route fits the remaining budget or can reach
acceptance. Where the task reaches replan, capture the prediction, decisive
evidence and cost bound through the existing Stride `next_probe`.

A separately frozen local feasibility pair used one native Codex Turn per arm
with a 180-second limit. The current method ran first in the fixed order.
Both arms passed all 26 independent checks and settled the original Turn.
Execution and independent validation took 86.927 and 92.409 seconds, with
6.341 seconds of shared setup. The selective method used 13,366 fewer uncached
input tokens, 14,720 more cached input tokens, and 378 more output tokens.
This fixed-order pair documents local feasibility. Complete cost and cross-task
benefit remain open.

**Selective planning on new tasks (2026-11-30).** The same selective
instruction was frozen before four new paired tasks. Two tasks had a valid
starter. The other two exposed a pagination defect and a missing confirmation
reserve. Both arms used isolated SQLite, Codex CLI 0.172.0, GPT-5.6-Sol at
medium effort and one Host Turn per task with a 180-second limit. Arm order was balanced
within each task type. Both arms passed all 134 independent checks, settled all
four original Turns, kept both validated starters and repaired both defects.
[LoopX source revision](https://github.com/loopx-project/loopx/tree/f2bd35df8ec4cd09119260bb8849db3d4c685f48)

Preparation, execution and independent validation took 281.981 seconds for the
current method and 313.480 seconds for selective planning. Selective planning
ran six explicit visible checks versus nine and used 27,056 more uncached
input tokens, 87,168 more cached input tokens and 1,852 more output tokens.
All eight forecasts preceded the first visible check. Mean absolute duration
error was 97.9 and 68.6 seconds, respectively. Each arm had four accepted
outcomes, so the sample gives no calibration evidence for failures.
Both arms ran without external human intervention. Account billing and
experiment design effort remain unmeasured. These tasks provide no evidence
of an outcome or measured cost advantage from selective planning.
[Recompute settlement, independent checks, forecast order and timing error for each Turn](https://github.com/loopx-project/loopx/pull/9681#issuecomment-7292653898).

**Fixed duration reference.** A retrospective calculation used the median of
the four earlier current-method Turns that settled and had a recorded forecast.
Remaining time runs from the first observed forecast to Host completion. The
same 61.7-second estimate had mean absolute errors of 17.1 and 21.7 seconds on
the four later current-method and four selective-planning Turns, respectively.
The reference retained lower errors after excluding any one case from the
earlier fit. The cohorts ran on different revisions, and the later Turns all
passed. A future prospective comparison can freeze this reference in advance.

**Artifact checks and original Turn settlement (2026-12-17).** On
[6060a05466](https://github.com/loopx-project/loopx/tree/6060a05466a15ae4e35aa003cab5aeb493fd1fd2),
a separate SQLite pilot passed 103/103 checks and committed in both arms.
Six earlier engineering tasks then ran in alternating arm order with Codex
CLI 0.172.0, GPT-5.6-Sol, one 180-second Host allowance per arm and no retries.
All 165 recorded responses across the pilot and six pairs reconciled with
the native Turn counters. The table excludes the pilot and retains failures.

| Six tasks | Checks | Original Turns committed | Work (s) | Uncached input | Cached input | Output |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Current | 115/115 | 3/6 | 753.342 | 168,182 | 1,920,847 | 30,640 |
| Selective | 115/115 | 5/6 | 632.535 | 132,678 | 1,440,993 | 26,913 |

Only two pairs committed in both arms. Both ran the current method first.
Four writebacks found the Todo completed under another key. Each had a
durable spend event despite a zero spend count on the original Turn. Two
of those Hosts also wrote temporary files outside the allowed scope.
Through the second visible check call, uncached inputs totaled 87,082 and
87,281 tokens respectively. Later work included edits and settlement.
The aggregate difference cannot be attributed to planning alone.

All eight forecasts on committed Turns overestimated remaining time.
Mean absolute errors were 143.1 and 116.4 seconds respectively. Applying
the earlier 61.7-second reference retrospectively gave 15.2 and 27.3 seconds.
The four failed Turns have no observed time to validated completion.
Reused tasks, unequal completion sets, overlapping local validation and
missing billing and human effort leave calibration, transfer to new tasks
and complete-cost benefit open. [Per-task results and accounting](https://github.com/loopx-project/loopx/pull/11393).

**Request usage in the saved sessions.** The request records reconciled with
the native cumulative counters in all 24 sessions from the three comparisons
below. The counts deduplicate model responses. The saved sessions contained
no compaction requests, so the ordinary and all-request counter bases coincide.

| Registered comparison | Sessions checked | Current-method requests | Planning requests |
| --- | ---: | ---: | ---: |
| Six from-start pairs | 12/12 | 50 | 54 |
| Two held-out pairs | 4/4 | 17 | 21 |
| Four selective-planning pairs | 8/8 | 27 | 30 |

The counts retain the from-start Turn that did not commit and both arms that
failed the held-out task. Planning used more recorded requests in each
comparison. Billing and study effort remain open.
[Per-session reconciliation receipt](https://github.com/loopx-project/loopx/pull/9716#discussion_r4750685001) and
[request reconciliation contract](../../reference/trajectory-assessment.md#reconcile-request-and-compaction-coverage).

**When did the extra requests occur?** We matched all 175 tool calls to
their returns in the same 24 sessions. We counted the request that launched
the first passing visible check through its tool return. All 51 visible
checks and 45 file changes matched the saved task traces. Each session
ended with one further model response after its last tool return.

| Pairs | Requests through first pass, current / planning | Later requests including final response, current / planning | Later uncached input / cached input / output, planning minus current (tokens) |
| --- | ---: | ---: | ---: |
| Six from-start | 36 / 36 | 14 / 18 | +875 / +152,704 / +2,381 |
| Two held-out | 13 / 12 | 4 / 9 | +1,430 / +176,768 / +484 |
| Four selective | 20 / 21 | 7 / 9 | +162 / +77,568 / +742 |

The later requests included four repeat visible checks under the current
method and three under planning. Only one implementation edit followed a
first pass. In the dependency and budget task, replaying the versions on
either side of that edit gave 25/25 on both with the registered evaluator.
Two additional probes exposed a difference. The earlier version selected a
Todo when both Goal identifiers were absent and raised a type error on a
nested list in the dependencies. The revision returned no selection in both
cases. A visible pass alone would have missed that repair. The probes do
not change the registered scores, and token counts do not establish charges.

**How much time followed the first visible pass?** Planning took longer
from that tool return to native completion in 9 of 12 pairs (4/6, 2/2 and
3/4). In the two held-out pairs it reached that return 16.213 seconds
earlier in total, then used 15.105 seconds more before native completion.
Both arms still failed the same held-out task.

| Planning minus current, summed seconds | To first token | First token to visible pass | Pass to native completion | Other execution time | Independent check | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Six from-start | +8.361 | +64.732 | +69.918 | −1.330 | +0.051 | +141.732 |
| Two held-out | −0.619 | −15.594 | +15.105 | +3.001 | +0.205 | +2.098 |
| Four selective | +3.451 | +15.728 | +15.848 | −1.375 | −0.016 | +33.636 |

The native completion record supplies duration and first-token latency.
We subtracted the interval from tool return to completion from that duration.
The logged start event trails the implied start by 35–106 ms. Other execution
time is the remaining outer command time, including launch and return.
All attempts count, including the unsettled one.

| Execution plus independent check, seconds | Current p50 / p95 | Planning p50 / p95 |
| --- | ---: | ---: |
| Six from-start | 86.375 / 89.204 | 97.392 / 164.971 |
| Two held-out | 96.079 / 103.091 | 89.897 / 111.371 |
| Four selective | 61.635 / 86.920 | 64.083 / 109.609 |

Nearest ranks make p95 the maximum in each small sample. Both tables exclude
setup. The first two cohorts recorded 25.836 and 10.298 seconds jointly for
both arms. Selective setup took 13.521 and 11.384 seconds respectively,
plus 0.002 seconds shared. These elapsed times cannot establish CPU or charges.

**Did both arms see the same tools at the same time?** All 24 sessions
ended with the same tool list. In 19 sessions one deferred namespace appeared
between the first and second tool calls. In the other five it was present
at startup. Three pairs differed, always with later discovery in the planning
arm. No call named that namespace. All user-role inputs preceded the first
tool call. This leaves setup, supervision and review effort unmeasured.

Restricting the comparison to pairs with matching discovery timing leaves
four from-start pairs, both held-out pairs and three selective-planning pairs.
Planning used 2, 4 and 3 additional model requests respectively. It retained
one extra committed Turn in the first group. The other two groups tied on
settlement. This retrospective check retains the original failures and does
not change the registered scores or isolate the effect of discovery timing.

**Budget and counterevidence (2026-11-30).** Two native Codex Turns began with
the same synthetic task and accepted incumbent on isolated SQLite. Each Host
had a 180-second cap. The fixture varied only the remaining evaluator credits.
With three credits, the Host kept the incumbent unchanged and used zero credits.
With seven, the probe found four tail violations against a screening prediction
of zero. The Host repaired the candidate after reading that result. Confirmation
checked the exact repaired artifact, preserving tail values and improving the
ordinary rows. The probe and confirmation used six credits.

Both Turns passed all 12 independent checks in the original task postcondition
and settled once. Replaying either Turn performed no new Host work, writeback,
or spend. This fixed-order case qualifies the local behavior under changed
constraints. Policy benefit requires matched budgets and complete costs.
[LoopX source revision](https://github.com/loopx-project/loopx/tree/1af849a8a45aebe62fa447ae6f73accf21a4ed6c)
[Trace the forecast, counterevidence, artifact and settlement for each original Turn](https://github.com/loopx-project/loopx/pull/9683#issuecomment-7294469329).

**Handoff to independent validation under a Host limit (2026-12-01).** Two
frozen local tasks compared current guidance and guidance to hand off earlier
to the same mandatory postcondition. Each arm used isolated SQLite and native Codex CLI
0.172.0 with GPT-5.6-Sol at medium effort. Each task used one Host attempt per arm.
The arm order in the table is the execution order for that task.

| Task and Host limit | Assigned guidance | Prior probability of original Turn acceptance | Original postcondition | Quota debits |
| --- | --- | --- | --- | --- |
| Receipt recovery, 75 s | Current | 90% | Host stop unconfirmed, check unrun | 0 |
| Receipt recovery, 75 s | Earlier handoff | 88% | 80/80, committed | 1 |
| Research page readback, 120 s | Earlier handoff | 92% | 51/51, committed | 1 |
| Research page readback, 120 s | Current | 97% | 51/51, committed | 1 |

The first run wrote no durable work or debit. Its exact saved artifact passed
80/80 in a separate diagnostic rerun after termination. The original
postcondition remained unrun. All three committed Turns replayed without new
Host work, writeback or debit. On the page task, the structured final result
appeared at 55.320 seconds with earlier-handoff guidance and 48.669 with current
guidance, measured from native start. Preparation through validation took 68.365
and 62.202 seconds, respectively.
Final model usage was unavailable for the failed run. Account billing and study
design effort remain unmeasured. The observed difference in original acceptance
covers one tight-budget pair. Matched policy benefit and forecast calibration
remain open. [Read back observed handoff, original validation and replay for each Turn](https://github.com/loopx-project/loopx/pull/9688#issuecomment-7296065904).
[LoopX source revision](https://github.com/loopx-project/loopx/tree/21c6ddf4782617b2eec4f733010bf8c79ed7e3d2)

**Cross-task Recall comparison.** At
[`e3973d33ea`](https://github.com/loopx-project/loopx/tree/e3973d33eaa652fa945ca3d7bb43d168e260930e),
four SQLite task pairs used GPT-5.6-Sol at medium effort, one Turn per arm,
a 150 s Host limit and 12 s for validation. Each cohort ran both orders.
Cells show totals with Recall on / off. Elapsed time includes setup, execution,
independent evaluation and journal verification. The on arm also pays the
cold provider and seed costs once per cohort.

| Cohort | Independent checks passed | Original settlements | Observed requests | Elapsed (s) | Child CPU (s) |
| --- | --- | --- | --- | --- | --- |
| Notification | 26 / 26 | 2 / 1 | 16 / 26 | 195.44 / 209.43 | 9.80 / 7.74 |
| Retry predicate | 28 / 28 | 2 / 2 | 17 / 22 | 197.40 / 217.70 | 9.13 / 8.72 |

All 73 native tool calls matched returns by call ID across the eight runs.
Notification used 14 / 24 calls and retry used 15 / 20. Through the decision
receipt the differences were −10 and −6 calls. Afterward they were 0 and +1.
Turn journals grew by 49,579 and 45,082 logical bytes respectively. These
sizes exclude shared storage and peak usage.

The failed notification control remains in the totals. A separate pilot
stopped on disk exhaustion before a pair completed. In the retry cohort,
native time with Recall fell by 47.78 s before the decision receipt and
rose by 4.37 s afterward. The recorded Host time forecasts had mean absolute
errors of 18.10 / 45.31 s. A retrospective baseline using the earlier
notification mean for each arm scored 2.48 / 1.59 s. The recorder contracts
differed. Artifact Brier scores tied and settlement Brier was worse with
Recall (0.00820 / 0.00745). These observations leave calibration and stable
transfer open. Billing, human effort and operating costs remain incomplete.

**Could the forecasts still hold when submitted?** All eight estimates fell
short of total Host time. The archived notification and reservation release
controls each predicted 45 seconds. By the call that recorded the prediction,
49.955 and 51.120 seconds respectively had elapsed since native task start.
The call tells us when the estimate was submitted, not when it was formed.

For a retrospective comparison without arm labels, subtract native time to
that call from Host time for each earlier notification, including the failed
control. The mean difference of 45.438 seconds includes overhead outside the
native session. Adding it to native elapsed time at each retry submission
gave mean absolute errors of 6.52 / 4.82 seconds. Using the earlier pooled
Host mean alone gave 9.07 / 13.14 seconds. Both estimates beat the submitted
forecasts on these two cases per arm. Neither was selected prospectively.

**Does elapsed time help across task families?** In a second retrospective
check, both receipt-reader rounds below preceded all notification and retry
tasks. We kept all eight earlier attempts and all eight later attempts,
including failures. The native binary, model, reasoning effort, storage and
150-second cap matched. Source revisions and decision recording differed.
At the call that wrote the decision, the earlier mean of Host duration minus
native elapsed time was 54.095 seconds.

| Later Host duration MAE (seconds) | Submitted | Earlier pooled Host mean | Native elapsed plus 54.095 seconds |
| --- | ---: | ---: | ---: |
| Notification (4) | 23.42 | 15.86 | 9.02 |
| Retry (4) | 31.70 | 12.01 | 3.31 |
| Combined (8) | 27.56 | 13.94 | 6.17 |

The elapsed-time estimate overpredicted six durations. Its combined error
was 6.65 or 5.75 seconds using each earlier round alone. In one repeat
control, a single patch contained both the decision and the first reader edit.
Omitting it from the earlier pool gave 6.30 seconds. On the two notification
tasks with Recall, submitted estimates were slightly closer (8.12 versus
8.44 seconds). Retain the elapsed-time comparison for prospective evaluation.
These observations do not qualify a scheduling rule or a cost saving.

**What changes when both original Turns must settle?** Keep the failed
control in the registered results above. In the three pairs where both Turns
settled, Recall used 8 fewer requests, 4,559 fewer uncached input tokens,
371,328 fewer cached input tokens and 1,322 fewer output tokens. Child CPU
rose by 1.86 s. Allocating startup and seeding evenly across registered pairs
makes this subset 9.70 s faster. Charging it both cohorts’ full startup and
seeding makes it 3.03 s slower. Excluding the sealed-release pair also
reverses the uncached input difference to 2,211 extra tokens. This subset
was selected after observing outcomes.

In a separate transfer check at
[`5635f4e66f`](https://github.com/loopx-project/loopx/tree/5635f4e66f87c80b5df2c7ae4f993e66df1fcbbb),
each arm passed 24 independent checks and settled one of two tasks. Recall
settled the current receipt task. The control settled the legacy omission
task. Recall used 10,726 more uncached input tokens, 592,256 fewer cached
input tokens and 1,624 fewer output tokens in the observed records. One
aborted control attempt lacked complete usage. Equal counts conceal
different outcomes, so these runs do not establish lower total cost for
equivalent work.

Across these two transfer tasks, Recall took 81.98 s less measured wall
time and 0.73 s more child CPU time. Charging Recall the 23.36 s cold start
and each arm its measured preflight setup reduces the time difference to
52.06 s. Another 262.43 s between service readiness and the trials remains
unallocated, including checks and possible idle time. Charging more than
52.06 s of extra overhead to Recall would reverse the comparison. The
aborted control recorded 17 distinct responses. Its repeated final token
count adds no usage and cannot rule out an unmetered request.

**What changes when both tasks settle?** After the
[final-answer transport fix](https://github.com/loopx-project/loopx/pull/10518),
both arms settled both tasks and passed 24 frozen checks each. The tasks,
order, model and Host binary were unchanged. This was a repeat on changed
code, so the two first-round failures still count.

| Second round, both tasks | Recall on | Recall off |
| --- | ---: | ---: |
| Execution including setup, evaluation and receipt verification | 148.25 s | 243.90 s |
| Measured preflight setup | 15.98 s | 6.81 s |
| Recorded model requests | 17 | 26 |

The second round spanned 496.99 s from creation of the first provider PID
file through the last shutdown log write. The first launch failed during
seeding. It took 23.47 s, followed by 32.02 s before restart. Assigning all
82.04 s outside the two timed rows to Recall leaves it **4.44 s faster**
in this window. That allocation includes the failed launch, the gap, the
successful startup and audit overhead. Adding them again would double count.

**First delivery across both rounds gives a different answer.** Count six
attempts through each arm's first settlement of each task. Before shared
setup and preflight, Recall was 170.11 s faster on current receipts and
53.10 s slower on legacy omissions. Charge Recall the first cold start,
the 38.08 s seed window and the second round's entire residual above.
With preflight setup for those six attempts, Recall was **38.02 s slower**.
Including all eight preflight setups makes it **42.21 s slower**. These
retrospective allocations leave 224.35 s of first-round time unassigned.
The aborted request tail, service CPU, repair effort, labor and billing
remain unknown. Neither comparison establishes a full-cost advantage.

**Opening cache hits changed the comparison.** We matched 89 recorded
requests to native token checkpoints. In round one, Recall sent 5,068
more input tokens on opening requests and had 25,856 fewer cached
input tokens. Across all requests in that round it used 10,726 more uncached
input tokens. In round two the opening cache difference reversed to
12,928 more cached tokens and Recall used 34,276 fewer uncached tokens.

Holding later requests fixed and assigning equal opening cache hits to
both arms would give Recall 15,130 fewer uncached input tokens in round
one and 21,348 fewer in round two. This sensitivity check changes the
sign in round one. It cannot recover the aborted tail or price a new run.
Record opening cache hits separately in future matched trials.

**A missing lease exposes a transfer limit.** We replayed the four saved
second-round readers on all 48 frozen checks, then removed both lease
fields from an otherwise eligible record. The current-schema Recall reader
retried while the control held. With both fields null, both current readers
retried. Both legacy readers held in either case. Without evidence of the
same lease, a retry is unsupported. These extra probes do not change the
frozen scores. The legacy Recall judgment also included an explanation in
the enum field, so it cannot count as an exact adoption decision.

**Which checks required a new retry decision?** In the second round, eight
of the 48 checks repeated visible examples, counting both arms. These
included every positive case. The other 40 all expected a hold. A lookup
that returned the visible answer for an exact typed JSON match and held
otherwise passed all 48. Always holding passed 44.

We then changed both lease IDs on each eligible record to a new matching
pair and changed only the active ID to create a mismatch. All four saved
readers retried the match and held the mismatch. The lookup missed all
four retries. This retrospective check distinguishes the readers from
the lookup. Both arms passed, so it gives no evidence of a Recall advantage.
Future comparisons should reserve unseen matches and mismatches before
execution and score them separately from visible examples.

**Did the readers pass each other's checks?** We recovered eight saved
probes and 48 cases from seven successful inline checks. We excluded a
rejected command and counted its successful retry once. Each final reader
passed its own checks. After deduplicating inputs by JSON type and value,
we replayed 11 current and 12 legacy cases per round with the original
validator. Both arms passed 43 of 46 checks over two rounds. Each arm
failed on two of its four readers, including one reader that had settled.

The first current-schema Recall run held a record with lease ID `1` and
active ID `true`. Its second reader retried that record and one with both
IDs absent. The second control also retried the mixed types but held the
missing IDs. The mixed-type case goes beyond the original string examples.
These retrospective checks leave the frozen scores unchanged. In future
trials, freeze the same identity cases for both arms before execution and
report whether a later reader retains earlier correct decisions.

**Where does CPU accounting stop?** In a separate Debian arm64 check of
[the Codex CLI suite](https://github.com/loopx-project/loopx/blob/abffdabf9722244f4ac8962e594a65598c76f324/tests/test_loopx_turn_codex_cli.py)
with a scripted Host, 125 tests passed. From test launch to process exit,
the Linux cgroup recorded 30.115 CPU seconds. Counting only children the
runner had waited for gave 20.051 seconds. The OAR server still running at
exit and children it had reaped accounted for about 10.01 seconds. Measure
the entire process group through shutdown in future trials and record
shared services separately. This check cannot reconstruct historical costs.

**Do the source checks transfer?** In a separate Debian arm64 exercise on
[the validation revision](https://github.com/loopx-project/loopx/commit/e4c7b9ddb8976645a6ce8508d97a0093a0ed119d),
a local Qwen2.5 Coder 3B model selected one of four guards for each of four new lease
contracts, once with Recall and once without. Each arm settled 2/4 tasks and
passed 44/48 cases. The two arms differed only on decimal keys. Across the four
tasks, the enabled arm incorrectly allowed 1/40 prohibited inputs and withheld
3/8 permitted inputs. The control allowed 3/40 and withheld 1/8 respectively.
The independent validator rejected both decimal guards before settlement.

In a retrospective replay, the source example accepted two equal strings
(`"a"`, `"a"`). All four receiving contracts reject that pair. The only selected
guard to reproduce all four source answers was the enabled decimal guard.
Reuse the probes, but derive expected decisions from the receiving contract.
This replay leaves the original scores unchanged and cannot establish why the
model chose a guard.

Counting through shutdown, the four enabled units consumed 60.174 guest CPU
seconds versus 38.710 for the controls. The source unit used another 4.590.
Each enabled prompt added 174 input tokens. Host, provisioning and human costs
are incomplete. These choices within one task family do not establish a net gain.

**Does a relevant first result change the implementation?** We fixed three
new tasks within known topics (typed duplicate IDs, ASCII key collisions and
a daily window across midnight) and an unrelated checksum before retrieval.
Each had four executable alternatives. We rotated their order so each position
held the correct answer once. Each pair shared its order and full requirement.
Passing required every input to match an independent reference.

At `691a6e7625`, local OpenViking returned the relevant experience first on
all three related tasks. We reused each Turn Recall result across rotations.
Debian replayed the same prompts and Qwen2.5 Coder 3B weights with a different
runtime. The rows cover 12 paired orders per runtime, not 12 independent tasks.

| CPU runtime | Passes out of 12 (off / on) | Input tokens off / on | Inference process CPU seconds off / on |
| --- | ---: | ---: | ---: |
| macOS, Ollama | 6 / 6 | 2,188 / 6,496 | 79.94 / 194.31 |
| Debian arm64, node-llama-cpp | 5 / 5 | 2,176 / 6,484 | 83.72 / 201.01 |

No related pair changed pass status. On macOS two choices changed within
failing pairs, adding 122 duplicate-ID errors and removing 552 window errors.
On Debian all related pairs chose identical code. Only the unrelated control
gained a passing order on Debian (0/4 to 1/4, versus 0/4 in both macOS arms).
The table excludes retrieval, validation, setup and human effort. These
local choices establish neither live Turn settlement nor a net benefit.
Verify changes against the receiving task before attributing gains to recall.

### C1 cold full-context comparison on the native Host

On 2026-12-01, the original quota packet and current Complete Turn ran the same
final Todo and immutable proof on isolated File storage. Both used Codex CLI
0.172.0, GPT-5.6-Sol at medium effort, and one cold attempt capped at 180 seconds.
The original-quota arm ran first. Tool calls ran in a network-restricted workspace
and explicitly selected the executable from the pinned checkout. The original
source used a local port of the shipped stdio Effect transport. The stock TCP
source and the stdio port produced the same settlement-plan digest. In the
existing scripted 12,000- and 64,000-byte terminal fixtures, they emitted the
same request byte counts and reached the same debit and closeout states.
Earlier native attempts failed before admission under the workspace's TCP
restriction or when the shell picked a different installed LoopX.
[Original source](https://github.com/loopx-project/loopx/tree/513b6f168a405d5c071c79ae23fb18d2b4f5ae5d)
[Shipped stdio transport](https://github.com/loopx-project/loopx/pull/9140)
[Current source](https://github.com/loopx-project/loopx/tree/1bdf851e9447bc7c22ab29d10948a674bf4687c4)

| Contract | Guard output bytes | Host tool calls | Uncached input tokens | Cached input tokens | Output tokens | Setup through receipt check |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original quota packet | 55,307 | 11 | 47,345 | 499,072 | 4,332 | 119.957 s |
| Complete Turn | 48,610 | 12 | 53,753 | 573,312 | 4,828 | 134.535 s |

Both Hosts read the original proof. Each original Turn admitted once, debited
once, and returned a terminal receipt that a separate read verified. Complete
Turn performed runtime-owned spend and made an additional capture read that
returned 52,018 bytes. The observed time and model token counts increased in this
pair. Billing and study design effort remain unmeasured.

A scripted CLI replay used the same Complete Turn source and fixture proof.
With `--context-delivery off`, the inline JSON and original capture decoded to
the same object, including the settlement plan. Both arms verified the proof,
admitted and debited once, and independently verified the original terminal
receipt. The added full reread returned 53,445 bytes and took the tool-call count
from five to six. To attribute the extra read in a native follow-up, observe
whether the tool output was truncated and what context the model retained.

[C1 adoption](controller-executor-unified-contract-v0.md#default-adoption-and-retirement-qualification)
uses the recovery and warm-continuation observations below within their stated scope.

[Recompute both native Turns and reconstruct the historical transport tree](https://github.com/loopx-project/loopx/pull/9695#issuecomment-7298924474).

### C1 recovery after native interruption

On 2026-12-01, a separate File pair used the same proof and full projection
through the Codex native App server 0.172.0 with GPT-5.6-Sol at medium effort.
Complete Turn ran first. Each arm had one attempt, with 45 seconds for admission
and 180 seconds for recovery. App server interrupted the native Turn immediately
after the original guard returned. A second native Turn in the same session
read the original capture and continued its LoopX Turn. The original capture
stayed byte-for-byte unchanged. Each arm admitted once, entered interruption
with zero debits, and reached an independently verified original closeout with
one debit. Each recovered from one rejected detail read during continuation.

| Contract | Recovery capture read attempts | Uncached input tokens | Cached input tokens | Output tokens | Setup through receipt check |
| --- | ---: | ---: | ---: | ---: | ---: |
| Complete Turn | 3 | 72,308 | 552,576 | 4,649 | 125.920 s |
| Original quota packet | 6 | 81,232 | 767,488 | 5,495 | 148.501 s |

Complete Turn used less measured time and fewer model tokens in this recovery
pair. The cold pair above measured higher time and token use. These are
fixed-order observations. Interruption after writeback remains a separate case.
[Recompute both interrupted runs, original receipts and usage](https://github.com/loopx-project/loopx/pull/9695#issuecomment-7299508121).

**Retry after a rejected result.** In [#11170](https://github.com/loopx-project/loopx/pull/11170)
at `193ed3c434`, Codex CLI 0.172.0 used fixed local responses on File and
SQLite. The first result omitted a required successor. After session
replacement, two retries per store left the journal unchanged and made no
provider request. Restoring the original binding allowed the same Turn to
commit one successor with one debit. Preview and terminal replay changed
neither the transcript nor the debit count. This checks recovery with a
supplied correction. It does not measure whether a model follows the guidance.

### C3/C4 native role recovery within one C1 Turn

File and SQLite each ran one isolated `turn run-once` through the existing
`generic-cli` seam with a Complete Turn v1 Host request. The trial used two
real Codex app-server 0.172.0 sessions and scripted model responses on loopback.
The source tree included the [native binding persistence change](https://github.com/loopx-project/loopx/pull/9914)
at `7ba31aaacd`. The Controller read the complete context. The Worker received
only the scoped instruction, wrote a provisional artifact with its ordinary
workspace tool, and reported the measured value. The Controller then issued
a correction based on the observed artifact.

The trial disconnected the Controller and interrupted an in-flight Worker
Turn. Native readback confirmed the interruption, and the delayed reply had
no effect on the artifact or the returned result. Both sessions reopened
under their original IDs. The Worker applied the correction, and the original
Controller returned a typed result. The Worker had workspace-only permission.
Its native tool was able to write the allowed artifact and was denied read and
write access to a synthetic Core file outside the allowed directory. The trial
pinned the native executable so the restricted environment did not depend on
the package manager's Node launcher.

Both Core validators accepted the corrected artifact and the same admitted
Turn settled once per backend. Replay used the original receipt and invoked
neither Host nor another debit.

A follow-up trial closed both native sessions after the confirmed interruption
and exited the adapter. File and SQLite each recorded one failed attempt with
zero debit. Plain replay returned that failure without launching a Host.
On explicit retry a new adapter checked the recorded Turn, the original C1
input and the provisional artifact digest. It verified the old interruption
from native history and resumed both original native sessions. The independent
validator accepted the corrected artifact under the same Turn and settlement
identity. Each backend recorded two Host attempts and one debit. A changed
provisional artifact on File and a mismatched Turn on SQLite were refused
before either native session reopened, with zero debit.

A separate crash trial terminated the Core CLI after dispatch and before
it recorded a Host outcome. On both backends the original journal returned
`host_outcome_unknown` on explicit retry and preserved the original attempt
and settlement identity. No new Host started and no quota was spent. This
qualifies the exercised source CLI, native transport and recovery boundaries
with a trial adapter. Durable product role generations, product adapter
recovery, Workbench integration, and comparable outcome and full-cost
evidence remain open.

The headless variant ran Codex CLI 0.172.0 `exec` and `exec resume` through the
same `generic-cli` trial boundary. Each File and SQLite case used five native
processes, with separate Controller and Worker session IDs and three resumes.
The Controller received the C1 input, read the provisional artifact, requested
a correction, and read the revised artifact. The Worker used the same working
directory with workspace-only permissions. Its tools could update the artifact
and were denied read and write access to a synthetic file outside that directory.
An independent Core validator accepted the corrected artifact with one debit
per backend. Replay returned the original receipt without launching a Host.
A counterfactual validator rejected the same artifact on both backends with
zero debit. The native processes used deterministic loopback model responses.
The [trial receipt summary](#c3c4-trial-receipt-summary) records the evidence
for the app-server and headless observations. The product adapter still needs
to own role selection, durable binding, and recovery.

#### C3/C4 trial receipt summary

These synthetic-source trials used Codex 0.172.0 and deterministic loopback
responses. The initial app-server confirmation records repository revision
`7ba31aaacdcb98e604e7b0bd733f644c9a199775` and request contract
`loopx_turn_host_request_v1`. The input exercised provisional work, an
artifact-based correction and a scoped workspace write. The headless runner
also asserted the same Turn key before and after replay and checked that
replay did not invoke a Host.

| Trial | Observation per backend | File observation SHA-256 | SQLite observation SHA-256 |
| --- | --- | --- | --- |
| App-server recovery | Both roles reopened under their original bindings. Independent validation passed. Replay kept quota at 1 with zero new Host invocations. | `f2237734e077ea4de6af723766dc53009dacf28def07bfc795bc334c31bc14cc` | `e38c27915517f4ddb09d24752ba85f4cd796a6e0ada0c5c879d848d07447205c` |
| Adapter exit and explicit retry | The first attempt spent 0. Explicit retry reused the same Turn and effect and reopened both sessions. Independent validation passed. Two attempts and 1 total debit after replay. | `6f420d2ab9822d6f1cd3c66c24290d63f788be5247ea4c0886c54489267efcf9` | `baca03171f607aae42bd4c1a76d9e64dbc4f7827b115cae7c6ed298532cc9f09` |
| Core crashes before recording Host outcome | Explicit retry returned `host_outcome_unknown`. The effect identity stayed the same. Zero new Host calls and zero debit. | `c1d7cf69229a30875f07db17f11d03c3724e71dfcdef61809177def681e39e65` | `f0e68c854e7c4d773f3fb6fe2b83210f942c4a62aafd039a258785e05f0b2353` |
| Headless C1 trial | Independent validation passed. Two fresh and three resume processes. Replay used the original Turn with zero new Hosts and 1 total debit. | `fa250d6cdb4361d9776e258b7daf00e21601b58460e737826b9efcc91c2e979c` | `89c1d85eb4f91f714468b3620693f78e4676eb68b6e1ebce5fea86e39ac07084` |
| Headless validation rejection | Independent validation rejected the trial. Zero debit. | `42a81e73697d0285f3d536374caa27a0231cfbfde43e2e8667c2bcadbbf0c892` | `ab7bbd9af10bb03f9b400748a9de92cc42d17d03d82aea51ddf2cebe83c3ea79` |

The table identifies historical local observations. The [December 4 rerun
records](mechanism-c3-c4-recovery-observations-2026-12-04.json) give one row per
case and backend. The input record pins the checked-in fixture and commits the
initial Goal and registry after normalizing the disposable root. Each row binds
the scenario and provider to those inputs and records an anonymized original
Turn key, the validation or recovery decision, the artifact digest and the
applicable retry, replay and quota counts. The rerun used deterministic
loopback responses on the recorded Core revision. Independent reproduction
still requires the full fixture inputs and portable runners. Product adapter
acceptance remains open in the C3/C4 acceptance ledger.

Four follow-up trials on the same pinned source recorded the counts
immediately before and after replay. On File and SQLite, explicit adapter
retry kept two Host attempts and headless recovery kept one. Each replay
read back its original Turn with zero new Host invocations and quota spent
unchanged at one. The follow-up rows in the same evidence file record the
input and artifact digests, validation and counts for each trial.

### C1 same-session warm continuation

Four File arms used the native Codex App server 0.172.0 with GPT-5.6-Sol at
medium effort. Each attempt admitted two original wakes in one session. The
per-wake cap was 150 seconds, and each wake used the same synthetic input
across arms. The fixture initialized lifecycle state by calling the production
handler with the actual App session ID.
Independent checks required the second proof to use the first proof's label
and verified each original receipt and debit. Capture read bytes count returned
UTF-8 output from successful reader calls.

| Arm | Wake 2 delivery | Wakes with reader digest and EOF | Accepted and settled original wakes | Wake 2 capture read bytes | Wake 2 native time |
| --- | --- | --- | ---: | ---: | ---: |
| Original quota packet | Inline | N/A | 2/2 | 0 | 57.439 s |
| Complete Turn, baseline retained | Delta | Wake 2 | 2/2 | 41,745 | 80.718 s |
| Complete Turn, delta off | Full | Neither | 2/2 | 25,836 | 69.875 s |
| Complete Turn, baseline removed (retry) | Full | Wake 2 | 2/2 | 31,693 | 83.894 s |

In the missing-baseline arm, the fixture removed the verified rendered baseline
after wake 1 settled. The first attempt emitted a full reference on wake 2
before the runner disconnected. It stopped with only the first proof and debit.
A separate retry observed the full reader's digest and EOF on wake 2 and
verified both original outcomes. All completed arms preserved the original
captures and previously accepted proof, with one admission and debit per
original wake.

The three Complete Turn arms each lacked the assigned digest and EOF on at
least one wake, so the preregistered strict wire comparison had no eligible
pair. This fixed-order sample records the observed reads, usage and outcomes.
[Source-bound counts and retry readback](https://github.com/loopx-project/loopx/pull/9699#issuecomment-7300347733).

### C1 same-session constraint change

A separate fixed-order pair ran Complete Turn first, followed by the original
quota control using the qualified historical stdio port. Both arms used File,
Codex App server 0.172.0 and GPT-5.6-Sol at medium effort, with two wakes capped
at 140 seconds each. After the first settlement, the canonical Todo update
changed a required output value. Neither the next prompt nor the input file
contained that value. In both arms the second proof used the new value and kept
the first proof intact. Each original wake admitted and settled once.
[Complete Turn source](https://github.com/loopx-project/loopx/tree/8af533a8dca3b04ac5678d0cda18198ebf6ce6f8)
· [Pinned control tree](https://github.com/loopx-project/loopx/pull/9695#issuecomment-7298924474)
· [Receipt for this paired run](https://github.com/loopx-project/loopx/pull/9716#discussion_r4750427603).

The Complete Turn arm made two capture reads on the first wake to obtain the
required value. On the second, its five reads supplied the updated value and
reconstructed the assigned 19,707-byte Delta from results at the App tool
boundary, with contiguous byte offsets and matching SHA-256. The first wake
qualifies the facts needed for that proof.

| Arm | Uncached input tokens | Cached input tokens | Output tokens | Capture reads | Setup through receipt checks |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original quota packet | 72,420 | 1,055,104 | 5,250 | 0 | 159.555 s |
| Complete Turn | 53,715 | 820,736 | 6,523 | 7 | 190.770 s |

The App's last and cumulative usage figures reconciled across 24 observed
updates in the control and 22 in Complete Turn. In this pair Complete Turn used
less input and more output, with longer elapsed time. Provider-side request
coverage, billing and study effort remain unmeasured. The single pair does not
qualify default adoption or complete-cost benefit.

### C1 staged replan on the native App

The earlier File attempt used an explicit capture directory with Progressive
on and Delta off. It exercised stateless full presentation. A CLI diagnostic
reproduced three first-read pages on that route. The native attempt reached
its 180-second limit before durable writeback, with no debit.
[Original timeout observation](https://github.com/loopx-project/loopx/pull/9702#issuecomment-7300798469).

The staged fixture initialized the production lifecycle handler with the
actual App session ID. Delta was enabled and the session had no predecessor,
so the guard emitted a full reference. File and SQLite CLI checks followed
one initial page, the pinned review, and the writeback view. Both rejected
an incorrect capture digest, settled the original once through the combined
command, and returned the same settlement on replay.

One native File attempt used Codex App server 0.172.0 with GPT-5.6-Sol at
medium effort. The model read the staged review and writer and executed the
combined command. After observing durable writeback and one debit, the
experiment runner requested interruption through App server. The first native
phase took 119.958 seconds. In the same session, a second native Turn
read the original settlement through a fixture wrapper for the typed readback
owner, completing in 13.427 seconds. The original capture and Vision stayed
unchanged. The next guard kept the future monitor quiet. This observation
covers the direct replan path in File. Paired costs and DeepSeek qualification
remain open. [Staged route and readback evidence](https://github.com/loopx-project/loopx/pull/9702#issuecomment-7301065257).

### C1 read-only DeepSeek observation

The M1 trial reports one read-only pair at source `affb2967c1` using
`deepseek-v4-1-flash-260910` through Ark. With scoped delivery off and on,
both arms passed 12/12 checks. Input tokens fell from 41,679 to 20,223
(uncached input from 20,943 to 6,783). Output tokens rose from 279 to 705,
model requests from two to three, and runner time from 2.859 to 6.030 seconds.
[Reported results](https://github.com/loopx-project/loopx/pull/9508).

The runner gives the model a packet prepared by the CLI and names the runnable
and blocked Todo IDs in the prompt. The grader combines separate deterministic
CLI checks with a read-only model verdict and can pass without a model call to
the capture reader. The original-quota and Complete Turn comparison still needs
ordinary admission, changed constraints in the same session, interrupted
recovery, once-only settlement, and complete costs on the declared profile.
[M1 prompt and evaluator](https://github.com/loopx-project/loopx/blob/affb2967c16113ae0410364d1fcc38e151049248/benchmark/microbench/tier1.py#L71-L179).

### C1 DSH session restoration across processes

A SQLite check ran the same ordinary Todo in two independent `loopx turn
run-once --host dsh` processes. The canonical Todo update changed the required
artifact value after the first settlement. With the released SDK and runtime
`0.1.5rc1`, the second `resume` Turn reused the native session ID and the
runtime refused it as already existing, before a model request or debit. The
`fresh` control used separate session IDs and settled both Turns once.
[LoopX source](https://github.com/loopx-project/loopx/tree/2d47ab9efad0654dc37dbb4994663bb08637b3df).

The pre-fix adapter also failed on `0.2.2rc2`. When the test called the SDK's
public `resume_session` before sending the second prompt, the fixed local
provider received both the original response and the revised requirement.
Both Turns settled once. The original capture, journal and artifact remained
byte-identical, and replay added no Host call or debit. Removing the native
session history caused explicit restoration to refuse before another model
request, replacement session or debit. The older run used Chat Completions and
the newer run used Messages.
[Released SDK documentation](https://pypi.org/project/deepseek-harness-sdk/0.2.2rc2/).

Restoring a `0.1.5rc1` session with the bundled `0.2.2rc2` runtime failed when
the native persistence worker could not load. The original v3 history survived
without additional model calls or debits. The same SDK explicitly restored
`0.1.5rc1` sessions when tested with the official npm `0.2.2-rc.2` runtime via
`--dsh-runtime-bin` and Node 26.0.0 on macOS arm64. Both File and SQLite kept the
original v3 archive byte-identical, published v4 for the same session, and
delivered the previous response and revised requirement in the second request.
Each original Turn settled once, and replay added no Host call or debit.
Removing the v3 archive in the SQLite negative case blocked the second request,
v4 publication and the second debit.
[DSH runtime release](https://github.com/deepseek-ai/deepseek-harness/releases/tag/dsh-v0.2.2-rc.2).

[The built-in restoration path](https://github.com/loopx-project/loopx/pull/9730)
is on `main`. With the matching `0.2.2rc2` SDK and bundled runtime, it checks
the original Goal, Agent, Todo and launch profile through the existing Host
Session contract. On File and SQLite, separate CLI processes continued the
same native session with the prior response and the revised requirement. The
ordinary and operation-tool bindings remained independently selectable. On an
already bound session, a pre-input transport failure retried on the original
Turn. Committed replay added zero model requests or quota debits. These runs
used fixed local model responses.

On the merged source, a separate check terminated the native process after it
acknowledged an initial session ID and before it received its first prompt.
No history or managed binding had been written. On File and SQLite, explicit
retry on the original Turn kept its capture and native ID, initialized the
session, and settled once. A later Turn resumed that session with the revised
requirement. Replaying either settled Turn added no model request or quota
debit.

A new built-in DSH dispatch for a Todo or autonomous replan checks prior work
inside the execution lane. Before sending input, it binds its journal to the
existing settlement receipt. On File and SQLite, interrupting the installed
CLI after the native response and before the typed result preserved the original
Turn and blocked a new Turn with zero additional model requests or debits. If the
result, validation and writeback intent were durable, recovery settled the original
Turn once. The blocked Turn exposes the prior settlement for readback. A stale
plan refused inside the execution lane returns the original instance for
`--resume-turn-instance-id` and reports zero Host and quota effects for the
refused invocation. A typed iteration stop with no settlement effects permits
a new decision. The installed checks used fixed local model responses. Older
direct dispatch receipts without the journal binding keep their existing admission.

An SDK-only check of the published macOS arm64 wheel reproduced the v3 worker
load failure. The v3 file remained byte-identical, with zero model requests and
no v4 publication. The same wheel reopened persisted v4 in a new process
without a model request. [The upstream fix](https://github.com/deepseek-ai/deepseek-harness/commit/bebb3fb7d3c7241aa635e50257ad1dd707e28ed9)
makes the migration worker's path usable by the embedded filesystem and adds a
v3 restore and packaged restart regression. The published `0.2.2rc2` wheels
predate that fix. LoopX still pins `0.1.5rc1`.

An installed Core 2.4.1 wheel built from `main` ran the first Turn with
`0.1.5rc1` on File and SQLite. It left native v3 history and no ordinary
profile binding. After installing `0.2.2rc2`, the
ordinary second Turn tried the existing native ID and was refused as a
duplicate. Explicit SDK restoration reached the separate worker load
failure. Both paths kept the v3 history and original journal byte-identical,
issued zero additional model requests and debits, and allowed replay of the
settled first Turn without launching the Host. The same-version `0.2.2rc2`
control continued one native session and settled both Turns once on each
backend. These checks used fixed model responses on a local endpoint.
[Tested LoopX source](https://github.com/loopx-project/loopx/tree/250932eee1eafd0c926cd2d498f5a11870c78432).

**The released migration worker can now read v3.** With the same Core 2.4.1
source as above, the first CLI process used `0.1.5rc1` to write native v3
history. A second process used the [SDK](https://pypi.org/project/deepseek-harness-sdk/0.2.3a3/)
and [bundled runtime](https://pypi.org/project/deepseek-harness-runtime-bin/0.2.3a3/)
at `0.2.3a3`. On File and SQLite the ordinary path still tried to create
the existing session. The refusal left one debit, no second model request
and no v4 history. In a separate diagnostic the fixture explicitly called
`resume_session` before sending the second prompt. It preserved the v3 bytes
at the original path, wrote v4 for the same ID and delivered the prior
response and revised requirement. Each Turn settled once. Replay added no
Host call or debit. The fixture supplied the restore decision.

**Current ordinary dispatch uses OAR.** [Installed Core 2.4.3](https://github.com/loopx-project/loopx/tree/3e3754651b828079a1adf634c111536c99b71bef)
used OAR `0.145.0` and DSH CLI `0.3.0-rc.1`. Five cases ran on each store.
Resume retained the previous response across processes. A fresh session
excluded it. Explicit retry after an injected pre-dispatch failure recovered
the original Turn. A changed model or missing history blocked continuation
without another model request or debit. These checks started with new
bindings. Both comparisons used a local provider that returned fixed
responses and wrote the fixture artifacts.

**Legacy identity check.** Twelve installed Core 2.4.1 launches on File and
SQLite varied the endpoint or output limit independently for each SDK.
Changing the endpoint alone preserved the Turn key, native session ID and
managed executor settings. SDK `0.1.5rc1` left no endpoint binding. With
`0.2.2rc2`, the stored profile digest distinguished both changes. The
[OAR profile](../../../loopx/hosts/dsh/session_profile.py) includes the
execution engine. A matching historical SDK profile alone cannot authorize
a change of engine.

**Registration cannot recover missing ownership.** At `0094ab49fe` in
[#11160](https://github.com/loopx-project/loopx/pull/11160), the full CLI
registered isolated `source_session_v1` Goals on File and SQLite. Core
2.4.1 and 2.4.3 read the same instance on each store. The lifecycle profile
refused all four DSH launches before any provider request or debit. The
full CLI also refused Todo creation on both stores. A new registration
therefore supplies no evidence tying an older session to that instance.

Before default adoption, verify that the installed OAR path can bind a
legacy session to its original Goal, Agent, Todo and launch profile from
authoritative records, reject ambiguous ownership and resume across processes
with an unchanged original journal and one settlement per Turn. Admission,
recovery, matched outcomes and complete costs still need real-model evidence.

The [published Runtime round trip](controller-executor-unified-contract-v0.md#runtime-release-roundtrip)
qualifies cross-version CLI readback and local activation on File and SQLite.

## 10. Success criteria

**Structure:** common rules have one owner, real callers have migrated, and duplicate normal producers retire. **Behavior:** prior expectations, execution, feedback and next work correspond; supporting and refuting evidence are used without recovery breaking original identity. **Outcomes:** better accepted results at comparable complete budgets, or lower complete cost for equivalent results. Correct structure, complete evidence and more accurate predictions do not individually establish policy benefit.

## 11. Smallest complete delivery and evolution order

| Slice | Concrete delivery / existing ownership | Exit evidence |
| --- | --- | --- |
| This RFC | Organize objectives, responsibilities, calls, convergence and learning around budgeted method feedback. | Distinct source/proposal/in-flight facts; the complete example explains both choice and feedback's effect on continuation. |
| First real method-feedback loop | Target/Stride/Explore owners connect state, expectations, first-slice execution, results and next judgment on a named task. | Existing-model/record readback of actual adoption, including counterevidence or justified continuation. Repair real missing producers/consumers together without requiring a new model, receipt or framework. |
| Matched outcomes and forecast calibration | Original research experiments first compare complete-budget outcomes under the existing pilot; qualifying prior forecasts separately test duration/results and other subpredictions. | Frozen conditions, missingness handling and holdout boundaries. Without benefit evidence, improve the design rather than labeling more accurate forecasts better allocation. |
| Evidence-supported cross-task improvement | Reward Memory carries conditional experience; the original policy owner decides whether to use calibrated/learned values; Skills qualify separately. | Real choices, execution and outcomes in new tasks, including mismatch/counterexamples/revocation and complete cost. Extend application only for callers missing the needed relation. |
| Execution convergence | Continue C1/C4/C9 caller migration from the shipped [C1 work contract](https://github.com/loopx-project/loopx/pull/8956), [Complete Turn default](https://github.com/loopx-project/loopx/pull/9176) and [original-Turn execution-loss closeout](https://github.com/loopx-project/loopx/pull/9246). | Preserve single-session semantics, outcomes, costs and recovery. Retire duplicate normal paths and qualify dual roles separately. |

The opt-in [native role preview](../../reference/protocols/loopx-turn-v0.md#repeatable-codex-cli-qualification)
now uses the built-in C1 Codex entry. It binds both roles to the original
attempt in the existing Turn journal and exposes scoped inspection. Independent
validation and replay use the original result and debit. A failed or unknown
Host attempt retains its source observations for reconciliation. The CLI
continuation candidate exercises a new admission with the original role pair on
canonical Goals. The local Workbench build, with matching Core and Workspace
wheels, attaches to that native Controller on File and SQLite. In the
[C1 product regression](controller-executor-unified-contract-v0.md#9-validation-and-acceptance),
the Owner sent five follow-ups before the original Worker returned. The
accepted order survived daemon restart, and the next Controller decision
used the correction to produce an independently validated artifact. Automatic
reconnection of a lost attempt, release adoption, and complete-cost
qualification remain open.

The installed Core regression also reads the original Worker return while a
Controller reply is still pending. Both local providers record the return and
then finish the accepted follow-ups before assessing the original artifact.
This qualifies the direct owner's interaction boundary. Router revision
delivery still needs a running Goal profile with the existing exact source
authority. The current exact source-session profile is lifecycle-only.

**Source checkpoint: ordinary execution linkage (2026-11-15).** The existing
[`work Yardstick reader`](../../../loopx/control_plane/work_items/yardstick_decision.ts)
consumes confirmed ordinary execution findings without requiring a repeated
decision. It reuses canonical history ordering and the existing measurement
work-window rule, retains the original choice and links prior execution after
the next choice. The existing Explore adapter supplies missing source ordinals
only to the opted-in work reader; public history and disabled behavior retain
their wire. [File/SQLite CLI regression](../../../tests/control_plane/test_work_yardstick_cli.py)
covers the original omission failure, independent candidate readback, a later
choice, replay and disable; typed checks reject foreign, tentative, stale and
late-visible attribution. This qualifies source transport and record linkage,
not current-model adoption, prediction calibration, cross-task benefit or
matched-budget gains. Those requirements and C1/C4/C9 integration remain open;
there is no new decision owner, execution entry, schema or default activation.

The ordinary [`Turn consumer`](../../../loopx/cli_commands/turn_run_once.py)
also retains the existing inline `explore_result` in its decoded Vision packet
and delegates parsing and delivery to the original Explore owner. File/SQLite
[public Turn checks](../../../tests/control_plane/test_explore_settlement_attachment.py)
cover independently validated artifacts, off/omitted and rejected inputs,
committed replay, and interrupted delivery recovered from the original Run.
Recovery preserves that Run, invokes the Host once, and debits once only after
the requested delivery finishes. Terminal and successor completion are covered;
the original attachment preflight runs before completing a Todo. Inputs rejected
by that preflight leave it open without primary writeback or debit. These checks qualify the caller boundary;
native model adoption, complete-budget benefit, other backend qualification
and integration of the in-flight execution proposals remain open.

The same source checkpoint also rejects public quota CLI spending while a
requested attachment is pending. Both ordinary Turn and `refresh-state` receipt
writers finish attachment delivery first; ordinary and combined refresh recovery
deliver the verified original Run before repairing its receipt. File/SQLite
failure controls cover progress, completion, terminal and successor Runs, plus
interrupted first CLI delivery. Failure leaves no writeback receipt or debit;
recovery preserves the original Run, invokes the Host once and debits once.
Receipt repair retains committed replay semantics after Yardstick is disabled;
the original delivery and settlement finish before the next Turn starts.
The opted-in reader honors the verified successor history prefix during a
wall-clock rollback while retaining the original work window and strict fallback
for captures without a prefix. File/SQLite regressions cover both rejected early
spend and retained candidate/finding readback; these are correctness boundaries,
not evidence of model adoption or benefit.

The existing [released-feedback consumer](../../../tests/control_plane/test_material_feedback_checkpoint.py)
now follows the ordinary selection route's captured review, Explore evidence
and writeback readers instead of expecting raw guard fields. The same
File/SQLite checks cover Stride off/enabled, soft claims/hard leases and
historical feedback as context. They retain the independently checked cost-two
route, use released evidence for a prospective comparison, execute a cost-one
route and reject terminal closeout without the original completion validation.
Readers preserve the original settlement identity and perform no debit. The
unchanged runtime at the pinned base and author/composition sources supports
this path; the obsolete test consumer failed before its reader migration.
This scripted exercise qualifies the local caller path.

**C1 settlement readback for DSH context folding (author source check).** [The DSH fold](https://github.com/loopx-project/loopx/pull/9503) reads the original Turn with `quota receipt --include-settlement`. On File and SQLite, ordinary CLI calls through a registered global link returned the same verified completion as direct source calls. The read rejected an unavailable source and returned the original receipt after restoration. The same checks exercised a different Turn ID, the default read without settlement detail and unchanged source log bytes.

**Author readback of native feedback on one installed Todo (2026-11-30).** Two native Codex CLI
0.172.0 Turns with GPT-6.2-Sol ran on SQLite at the [recorded source revision](https://github.com/loopx-project/loopx/commit/d57f9a75243ba3c18dbc473eb52885bc2208569b).
After the first independent six-case check, a confirmed Explore finding was
released. The second Host received the finding inline, cited it in its saved
decision and kept the original classifier before using it on seven new records.
The program bytes match those written by the first Host. Both original Turns
committed with one debit each. Five model requests per Turn reconcile to the
native counters.

Offline checks with the original validator reject an unrelated reference and
modified output. The validator also accepts a contradictory plan carrying the
genuine reference. The ordered native tool record establishes the observed
method use, and the validator establishes the artifact result.
[Run observations and validator replay](https://github.com/loopx-project/loopx/pull/9810#issuecomment-7325640359)

**Author observation of captured feedback in the native Codex App route.** The route-comparison fixture
started from one settled result in isolated SQLite with a hard lease. Two native
Turns used Codex App server 0.172.0 and GPT-5.6-Sol at medium effort, with 180
seconds per Turn. The first Host followed the selected Turn's captured review,
Explore and writeback commands. It saved a decision naming the original finding
and revision before settling the review with one debit. The next Host read the
new Turn capture and ran the recorded comparison on the same Todo. The original
captures and released result were preserved. Independent enumeration checked all
three allowed routes and accepted cost one. It also verified that the proposed
route matched the executed candidate.

The two native Turns took 153.904 and 50.350 seconds. The fixture stopped at
independent artifact acceptance for the second Turn, before its terminal
writeback. The single example establishes captured-reader use and subsequent
work on this route. Comparable complete costs, matched benefit, forecast
calibration and transfer remain open.
[LoopX source revision](https://github.com/loopx-project/loopx/commit/27ff8373a06a6ecc07c25a5070025d2df7528205) ·
[Ordered capture and acceptance observations](https://github.com/loopx-project/loopx/pull/9810#issuecomment-7325640359)

Direct `run-once` recovery now carries that committed replay through both the
ordinary writeback callback and its resolver. A verified original receipt repair
can finish after Yardstick is disabled; a new typed capture remains refused.
The focused File/SQLite regression preserves the original Run and Host, writes
one finding and receipt, spends once, and checks effect-free replay plus rejected
new capture. This repairs the existing recovery contract without a new owner or
activation; installed Hosts, other backends and benefit retain their own gates.

Native failure allocation and the external worker's Host observation now share
the existing [`typed failure owner`](../../../loopx/control_plane/turn_driver/host_failure.ts).
The Python retry table and worker success/same-session/failure selection are
retired. Native error construction, Mapping refusal order, exact integer IO,
session-ID decoding, polling clocks and the pending-intent witness remain with
their existing adapters. An observed Host success is transport confirmation,
not Turn completion, an ACK or permission to spend. Automatic eligibility stays
narrower than explicit repaired retry; the invocation-only query marker adds no
setting or activation, and omission/false retains the existing explicit query.
The guarded wake validates the existing Host attempt echo through the same typed
owner. Session adoption and retry eligibility require the matching attempt ID.
A receipt with an absent or mismatched ID leaves the original attempt pending.
The guarded replan uses this same observation for worker state and status
readback. A successful receipt also confirms the original digest when a
recovery handoff is pending. A zero exit with an unconfirmed attempt or handoff
keeps the original replan outcome unknown and holds the wake across restart.
If the runtime fails to start, reports a typed request error, or returns no
usable observation, the worker keeps the original Host attempt pending and
publishes the unknown replan outcome for recovery.
Original settlement still owns acknowledgement and spend.
[Worker and status readback regression](../../../tests/control_plane/test_external_worker_replan_cli.py)
The [original worker](../../../tests/test_external_scheduler_worker.py),
[boundary checks](../../../tests/control_plane/test_host_failure_policy_transport.py)
and [File/SQLite managed CLI](../../../tests/test_loopx_turn_managed_step.py)
preserve original-session retry, unknown/foreign/malformed outcomes, refusal
precedence, lost-response recovery and once-only replay. A changed retry ceiling
fails the independent SQLite CLI observation. This source checkpoint does not
qualify installed worker adoption, the remaining C1/C4/C9 cutover, product
composition or accepted outcomes and full cost.

The replay and new-capture assertions execute inside the recovery fixture.
An earlier test update put that block in the no-evidence test: the recovery
cases skipped those assertions, while ordinary settlement failed on undefined
fixture names. Moving the existing block to its owning scope restores both
checks without changing runtime logic. File/SQLite recovery, effect-free replay,
new disabled capture refusal and ordinary no-evidence settlement now run through
the public CLI; earlier results retain their original narrower coverage.

With the same state file, the ordinary single-worker path verifies the registered Goal
source before resuming across the project registry and its global link. The
[File/SQLite worker regression](../../../tests/control_plane/test_worker_observation_recovery_cli.py)
keeps the original unknown attempt in both restart directions, holds on a missing
or changed source, and honors Core Stop. The
[original-receipt check](../../../tests/control_plane/test_external_worker_replan_cli.py)
admits successor work only after verifying the exact original settlement and its
single debit. For a settled Turn, the worker reads its exact identity and verified
settlement result. The settlement reader supplies original records while recovery
is pending.

The prepared C1 capture also survives a quiescent File/SQLite provider cutover
in either direction. On the isolated soft-claim Goal, the linked C4 worker and
Turn adapter exposed the original pending effect and prevented a fresh Host
start. The readback used the original capture bytes. Settlement appended one
debit, replay appended none, and a fresh Turn selected the successor.

**Installed C1/C4/C9 recovery.** On main at `afa833a7d8`, the installed Core
2.4.1 worker recovered the original Turn through the linked Goal on File and
SQLite, then selected the same successor Todo as the CLI. A later capture
held new work while the prepared Turn was unsettled. Addressing that Turn
replayed its original proof with no extra debit. The C9 host request used the
C1 capture decision directly, with the legacy paired input absent. This
qualifies local installed selection and recovery for the exercised workflow.
At `82d0bdef8c`, the installed C9 host prompt also retained the same successor
and C1 decision digest, with the retired packet absent.
[Verified host prompt revision](https://github.com/loopx-project/loopx/commit/82d0bdef8cda3abd306ecc542518ce1779ecb58f).
Matched outcome and complete-cost comparisons remain open.
[Exact main revision](https://github.com/loopx-project/loopx/commit/afa833a7d868f91a05742c7e97e99e11d8a8e634) ·
[C1 readback](https://github.com/loopx-project/loopx/pull/10011) ·
[C4 settlement](https://github.com/loopx-project/loopx/pull/10001) ·
[C9 planning](https://github.com/loopx-project/loopx/pull/10024)

Backend names also need actual provider evidence. The shared
[local authority fixture](../../../tests/control_plane/canonical_authority_fixture.py)
now rejects unsupported providers before storage or writer-fence effects;
[CLI controls](../../../tests/control_plane/test_canonical_authority_fixture.py)
verify actual File/SQLite readback and preserve state on rejection. Previously,
a PostgreSQL label silently initialized File authority. The existing
[outbound `RemoteAuthority` client contract](../../../loopx/control_plane/coordination/remote_authority_contract.ts)
(and the [`v2.4.0` PostgreSQL remote task candidate](https://github.com/loopx-project/loopx/blob/v2.4.0/docs/reference/remote-authority-task-service-v0.md), whose server-side authority now lives in `loopx-project/loopx-cloud`)
is separately qualified through real TLS, restricted roles, task lifecycle and
read-only quota observation. It admits no ordinary host Turn. These service
checks therefore do not qualify an ordinary PostgreSQL feedback Turn or justify
adding another execution profile to this slice.

Todo-bound planning closeout also reuses the existing typed receipt admission.
A positively admitted non-delivery review does not require a business execution
lease that its guard deliberately never prepares. Explicit or previously
prepared execution still requires the original proof; Goal Stop, source locks,
semantic review and settlement checks remain in force. Isolated
[File/SQLite CLI controls](../../../tests/control_plane/test_replan_writeback_lease_scope.py)
cover enabled/off reviews, foreign identity, explicit/prepared execution, Stop,
unchanged Todo/lease state and once-only replay. This repairs the planning-to-
writeback composition; installed cutover, actual model adoption and outcome/
full-cost qualification remain open.

The existing feedback qualification consumer reads a deferred Run path through the settled result's immutable `result_details` reader rather than assuming diagnostics remain inline. The public read selects only the original path and preserves the Vision, feedback, validation and once-only settlement assertions. Ordinary combined settlement verifies its runtime-owned debit; the planning checkpoint follows its returned agent-owned spend command. File/SQLite source and composed-path controls qualify the reader migration; scripted execution remains distinct from model adoption and benefit.

**Source checkpoint: product execution-observation readback (2026-11-19).** Saved
findings reuse Explore's execution-observation codec and retain the planned and
actual methods, deviation reason, candidate revision, costs and result reference.
The findings and history readers share one expandable view; the existing Lark
finding Summary presents the same recorded facts, keeping missing measurements
unknown. Findings without observations retain their existing display and
projection. Wrong-candidate result references are rejected, failed reads withhold
old contents, and valid sources recover in place. Isolated File/SQLite HTTP and
packaged desktop/narrow-browser checks qualify these paths without source-state
or execution-authority mutations. This delivers product transport and readback,
with an [illustrated App reading guide](../../../loopx/capabilities/explore/README.md#read-execution-evidence-in-the-app)
and separate default desktop/narrow and expanded-detail captures from populated
synthetic records. The guide also identifies the older saved-reader omission;
installed-client upgrade/readback remains unqualified. This source checkpoint is
not model adoption or method benefit. Execution convergence, cross-task adoption,
prediction calibration and matched-budget outcomes remain open. Formal evaluation
does not block independent implementation or migration.

**Installed Workbench follow-up.** A local CLI installation from the v2.4.2
tag received an execution observation but omitted the method from a saved
revision. Upgrading through the first timeline fix to the
[review candidate](https://github.com/loopx-project/loopx/pull/11398/commits/26ab731182fb64c64622d369a23ae9a2522c1370)
restored the same facts in the decision trail and saved revisions. With the
same six synthetic events on File and SQLite, Chrome retained login across
restarts. Both 1280 and 390 px views distinguished zero elapsed seconds from an
unknown limit. A mismatched digest injected into the response hid stale data in
both views. Retry recovered the original decision. The Explore log and Goal
document stayed byte-identical. This covers the locally installed Web client
and managed Core. Native desktop packaging and a published upgrade remain open.

**Source checkpoint: stateless read ownership (2026-11-20).** The stateless capture
adapter delegates its normal-work initial navigation to the existing TypeScript
Progressive owner through `context_select`; Python retains publication, byte
budgets and fallback. The invocation-only option leaves generic selection and
its validation order unchanged. Captured File/SQLite sources preserve their
original preparation and settlement facts after a later claim; selected display,
off and digest-refusal paths have immutable-base/current-candidate controls.
Existing wide-scope and note-reuse test callers carry the original captured lease
proof into their manual writeback, retaining pagination, recovery and once-only
settlement assertions. This retires a duplicate read classifier; full C1/C4/C9
cutover, installed/native adoption and method/outcome benefit remain open.

**Source checkpoint: heartbeat binding ownership (2026-11-21).** Python receipt
readers and locked binders now reuse the existing TypeScript heartbeat binding
and effective-receipt rules. Their file/GoalRef filtering and append-only IO stay
local. One pure batch projection returns an index and binding; Python returns
the original record, retaining unknown details and exact numbers. Repeated
binding-fact projections may be cached, while files, lease readiness, admission
and settlement are read under their original owners. This retires Python's
parallel binding-conflict and effective-receipt reductions. The prior reader
accepted noncanonical Todo ids that the existing settlement owner rejected;
the reader now reports that same identity conflict without changing the log.
File/SQLite public CLI controls retain selection, obligations, state bytes,
original identity and zero extra spend. These source controls do not qualify
C1 default-channel adoption, installed behavior or model/outcome benefit.
The visible-Goal hard-lease control carries the same guard's proof into manual
writeback and retains rejection of unproven writeback without changing the log.

Ordinary Turn planning and failed-Turn recovery now use one
[`TypeScript conversation policy`](../../../loopx/control_plane/turn_driver/session_binding.ts)
through the existing Turn RPC boundary. The Python start/resume/reject producer
is retired; the existing session store and public binding/context schemas stay
in place. Both callers retain fresh binding omission, schema/identity refusal
precedence, Agent versus Todo conversation scope, request-bound fresh execution
and the original recovery transaction. The retained Python adapter encodes
historical `str(value or "")` identities for existing callers and recorded
journals; remove that codec with their C1 historical-reader retirement, rather
than keeping a second normal decision path. The persisted session-key helper
remains an IO namespace contract. [Boundary checks](../../../tests/control_plane/test_turn_session_policy.py)
and existing [File/SQLite CLI and retry checks](../../../tests/control_plane/test_complete_session_binding.py)
cover readback, refusal without effects and once-only original-source recovery.
This is a source migration checkpoint; installed Host adoption, the remaining
C1/C4/C9 cutover, product composition and outcome/full-cost benefit stay open.
If the session-policy transport response is unavailable, recovery remains a
structured Host Session refusal with the original journal and identity intact;
it does not become an unrelated execution ambiguity.

**Source checkpoint: Host retry and settlement recovery (2026-11-21).** A failed
Host result that requires another model attempt now uses the existing TypeScript
heartbeat work-requalification owner through the
[launch adapter](../../../loopx/cli_commands/turn_decision.py). The
[Turn adapter](../../../loopx/cli_commands/turn_run_once.py) retains the recorded
preparation before launch and resolves a recovery lease only for a validated
settlement effect. This removes pre-launch lease replacement rather than adding
another generation rule. The
[File/SQLite controls](../../../tests/test_codex_turn_completion.py) distinguish
same-generation Host retry, replaced-generation refusal, failed task validation,
frozen-result completion, interruption after lease retirement and once-only
replay. On `main@3d15059fef14`, the replaced-generation counterexample reruns the
Host and settles; the candidate refuses it while retaining the other controls.
Full execution cutover, installed adoption, other-backend qualification and
independent method/outcome benefit remain open.

**Steward follow-up retry checkpoint (2026-11-30).** The existing
[Steward retry reader](../../../loopx/capabilities/native_chat/steward_monitor_turns.py)
requires a saved execution result in the current format to record no state
write, quota debit or scheduler acknowledgement before starting a bounded retry.
Unversioned Chat results retain their historical interpretation. Unknown versions
require verification before retry. The
[store-backed check](../../../tests/capabilities/test_steward_monitor_contract.py)
covers retry with complete zero-write evidence and refusal when an effect is
missing, unknown or already recorded. The managed-mode module uses one import
of the existing timestamp parser, so both monitor and conversation entrypoints
can load the typed owner.

The first task needs an actual feedback or method-choice requirement. Reuse complete existing paths; real consumers must demonstrate gaps before repairing them rather than manufacturing a failure for the example. Experiments, training and procedural publication retain original authority. This document allocates neither another lane's quota nor a prescribed PR count.

## 12. Consequential choices to confirm

Recommend current-session method feedback and real structural convergence. Details remain in owning specifications and maintainers must verify consequential choices; AI additions are not attributed as someone's prior views.

| Choice | Recommendation and reason | Decision point |
| --- | --- | --- |
| First-stage policy and task | Use the current model on an actual evidence disagreement or budget trade-off, completing section 5 through the existing pilot. | Confirm real caller, acceptance and budget before implementation, without first building a Meta Model. |
| Internal convergence and compatibility | Permit necessary internal API reshaping with coordinated callers, explicit producer retirement and public/durable-state migration. | Confirm actual consumers/recovery for each slice; permanent dual paths are not the target. |
| Further learning and adoption protocol | Inspect behavior, outcomes and data coverage before deciding whether calibration/learning justify cost. Specify application fields/versions only if original records are insufficient. | Update original policy/Reward Memory specifications together and confirm independent validation, training/inference budgets and promotion conditions. |
