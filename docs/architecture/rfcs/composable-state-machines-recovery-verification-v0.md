# RFC: Composable State Machines and Recovery Verification (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Verify Tree extension:** Proposed, see [validation and acceptance](#verify-tree-for-semantic-transitions)
- **Delivery maturity:** Partial implementation; bounded Turn recovery coverage, full M2 remains open
- **Authors / owners:** Control-plane domain maintainers and testing maintainers
- **Created:** 2026-10-01
- **Last normative revision:** 2026-10-08
- **Implementation baseline:** `98acf52e7e41c193959bd45db622c65298273714`
- **Related contracts:** [Effect Interpreter](agent-loop-effect-interpreter-v0.md), [TS migration](typescript-control-plane-migration-v0.md), [shared authority](shared-goal-authority-state-provider-v0.md), [quality layers](../../development/testing-and-quality.md), [overall roadmap](loopx-overall-roadmap-v0.md)
- **Language mirror:** [中文版](composable-state-machines-recovery-verification-v0.zh-CN.md)

## Document map and maintenance contract

Sections 1–10 define the design and acceptance contract; section 11 defines
delivery and section 12 records open decisions. Acceptance of this design does
not qualify an implementation, change defaults or authorize promotion. Keep
both language versions synchronized; the Chinese document is a semantic mirror.
Add dated evidence to the existing
domain RFC ledgers when a slice ships; do not create a second task ledger.

## 1. Decision summary

Qualify one complete recovery journey across existing domain owners. Pure
TypeScript decisions, typed effects and durable receipts are the implementation
seams; a bounded executable model supplies independent expectations. The model
is test-only and never becomes a second production scheduler or state writer.

Start with one work item's ownership, execution, writeback and settlement.
Expand to successor scheduling and result delivery only with their real callers.
The proposed Verify Tree extension describes how to retain and evolve the
rules and evidence across this work and other domains.
Reuse existing conformance fixtures, quality catalog and PR evidence. This RFC
adds no product capability, provider, wire schema, runtime switch or approval flow.

## 2. Problem and motivation

An individually valid Todo transition can leave an unsettled Turn. A committed
writeback followed by a lost response can invite a duplicate effect. A cleared
gate can leave its successor permanently quiet. Local tests of each owner do
not establish the causal relationship across these boundaries.

A valid Host result can contain an incorrect artifact. Its failure evidence must
reach the owning admission and recovery path before more work relies on it.
A resumed process, advanced journal phase or accepted handover alone does not
prove that the business error was corrected.

### Invariants

- One owner decides each domain transition; projections and receipts cannot
  manufacture new authority.
- Todo completion, Turn settlement, Goal completion and result delivery retain
  distinct meanings. An in-flight writeback may settle a Turn without completing
  its Todo; monitor closeout may require no quota debit.
- A retry preserves its logical operation and payload binding. A new intent
  does not inherit a historical receipt's authority.
- An expired or transferred executor cannot commit new protected work. Historical
  readback remains distinguishable from current permission to execute.
- Commit uncertainty remains explicit until the owning readback resolves it.
- A projection failure cannot undo a committed fact or authorize repeating its
  external effect.

## 3. Scope and non-goals

In scope: domain composition contracts, bounded sequence exploration, fault
injection, independent oracles and production-entrypoint refinement checks.
This is a quality contract for roadmap S2/S3/S10 and existing R1 recovery work.

Out of scope: a global state enum, universal workflow DSL, generic effect monad,
full-model reasoning verification, global event sourcing, a new authority store,
live Goal migration, automatic provider activation and unconditional liveness.

## 4. Current-system contract

`effect_program.ts` owns settlement identity, ordered reduction and receipts;
`turn_driver/settlement.ts` owns Turn settlement interpretation. Coordination
owns Todo/lease transactions; quota, scheduler and delivery keep their own
ledgers. The shared-authority RFC already distinguishes their composition from
a single coordination aggregate.

Existing `tests/control_plane_ts` conformance families and the quality guide
cover meaningful failures, replay and real backends. They are reusable evidence,
not proof that all interleavings or end-to-end liveness have been checked. The
semantic vocabulary registry checks bounded source properties; its declaration
of an invariant is not an executed temporal proof.

## 5. Proposed architecture

### Ownership and authority

Each selected domain names its current state/decision owner, accepted commands
or observations, preconditions, effects, commit point, receipt and next consumer.
Record these in the owning contract and existing validation matrix. Do not copy
the production transition implementation into the model as expected truth.

The implementation separates three responsibilities:

1. Decode external and historical data into legal domain values.
2. Decide from an immutable snapshot, command and explicit authority-supplied
   facts; return a typed decision or effect description without performing IO.
3. Execute in the existing authority boundary, revalidate relevant preconditions,
   commit durably and return receipts to the next decision.

Schema validity and a pure decision do not establish that a snapshot is current.
Locks, CAS, source witnesses and provider acceptance remain owned by their
existing execution boundaries.

### State model and schema

Use the [state taxonomy](../../product/core-control-plane/state-definitions.md):
persistent domain state, derived decisions, execution/settlement phase and read
projection. Model independent dimensions as products and constrained alternatives
as sums. Do not persist a derivable flag to simplify a test.

A test model abstracts only the identities, states and dependencies needed by
the chosen invariants. It states the finite actor/resource counts, trace bound,
faults and omitted behavior. Bind model actions to public commands or the
production transaction entrypoint, with independent readback after transitions.
No new production record or persisted field is required by this RFC.

### Command and recovery lifecycle

Exercise at least these orderings where the selected journey supports them:
reject before dispatch; interruption before commit; commit then lost response;
exact retry; conflicting retry; lease transfer/expiry; cancellation during an
in-flight effect; restart; and delayed projection delivery.

Cancellation stops future authorized dispatch as its domain contract specifies;
it does not erase a possibly committed external result. Recover from the same
operation identity. Unknown outcomes require reconciliation, not a fresh identity
or blind retry. Pure decision replay, receipt recovery and counterfactual
simulation follow the separate [Effect Interpreter](agent-loop-effect-interpreter-v0.md)
contracts.

### Detection, containment and recovery evidence

These are composition cases, not a new shared error enum or production incident
ledger. Optional assessment follows the
[bounded detection contract](optional-semantic-assistance-jev-v0.md#detection-result-and-handoff-to-the-owning-rule);
current use of affected evidence follows
[alignment §3.8](shared-goal-alignment-and-governed-amendment-v0.md#38-invalid-evidence-and-affected-consumers).

| Observation and owning evidence | Permitted containment | Required recovery evidence |
| --- | --- | --- |
| Identity, permission or lease check fails | Refuse new protected execution/commit; stop an owned process only under its qualified Host contract | Current authorized owner and valid preconditions; old output grants no new authority |
| Typed transient Host failure | Existing bounded retry policy, same logical intent and checked attempt budget | Current admission and resolved effect uncertainty; backoff alone proves no repair |
| Independent task/acceptance check fails for a named criterion | Block successful acceptance/settlement in that scope; retain the failed candidate and original identities | Actual repair or permitted replan, then a current check of the criterion and declared inputs |
| Validator unavailable, inconclusive or necessary input unreadable | Preserve lack of evidence and the existing fail-closed gate | Obtain usable evidence; inability to check does not prove content false |
| Observer/model suspects drift | Advisory or an explicitly enabled existing replan path | Domain investigation/current verification; confidence or a non-triggering signal cannot clear a confirmed failure |
| Explicit consumer basis becomes invalid/unavailable | Refuse new current use at its dependency/acceptance boundary; preserve history and unrelated work | Current permitted source and consumer eligibility; confirmed semantic failure also requires criterion revalidation |
| Provider outcome is unknown | Retain intent and hold later effects | Same-operation authoritative readback; no replacement identity |

Each recovery trace retains the challenged criterion/precondition, source and
validator basis, affected Goal/Todo/Turn/artifact/effect identities, committed or
unknown effects, permitted next action and the check that releases the
restriction. Reuse existing records and fields. This is not a universal wire
packet; a necessary extension belongs to its real producer and consumer.

Correct JSON and hashes around a wrong calculation still fail a criterion that
checks the calculation. File existence cannot qualify that stronger claim. Bind
the declared verifier to its version, scope and current source basis; silently
weakening it is not repair. Non-executable criteria name the authorized review
and deciding evidence, rather than treating another model's confidence as proof.
Check before consequential acceptance/use and after relevant basis changes,
with explicit cost and coverage limits; per-step hidden-reasoning verification
is not required. Late detection distinguishes prevented, committed and unknown
effects. Local recovery cannot silently compensate another provider's effect.

```text
observation + declared criterion/source basis
  → owning check: failure, insufficient evidence, or bounded concern
  → scoped admission/acceptance decision with original identities
  → authorized repair, replan, takeover or same-operation reconciliation
  → current verification + unresolved-effect readback
  → resume eligible work, or retain a visible scoped restriction
```

These arrows compose existing owners, not a global state machine. Taking over
unfinished repair work does not require its completion validator to pass first.
It requires current ownership, honest failed/unknown facts and existing execution
admission. Before claiming recovery, the receiver independently satisfies the
affected completion/use condition.

The last trusted recovery point is a **named verified basis**: identities,
declared artifact/source versions, applicable validation and effect receipts.
If only the phase journal survives, claim phase recovery only. Missing artifacts,
versions or verification scope require an explicit limit and authorized
reconstruction/revalidation. This is not automatic workspace rollback or
arbitrary external-state restoration. Replan acceptance, context delivery,
process progress and business recovery remain distinct.

### Safety and conditional progress

Safety assertions hold for every explored prefix. Progress assertions explicitly
name assumptions: an eventually available provider, a current authorized owner,
sufficient budget, eventual delivery and a fair opportunity to run, as applicable.
A user-held gate or permanently unavailable provider invalidates those progress
assumptions; it must remain observable rather than be declared a successful run.

Bounded exploration can demonstrate completion within its declared schedule or
find a counterexample. It does not prove unbounded eventual progress. A formal
liveness claim requires a model and proof with stated fairness assumptions plus
an explicit implementation-refinement argument.

### Provider contract

Run the same semantic scenarios against each affected, claimed backend, using
its real durability boundary. Provider-specific crash and ambiguity behavior
may need different injection mechanisms. Follow the real-backend gate; an
in-memory store does not qualify PostgreSQL, SQLite or File. External effect
guarantees remain with [provider acceptance](provider-effect-acceptance-v0.md).

## 6. Alternatives and design choices

Keep example-based regressions and add sequence exploration around an evidenced
gap. A universal model would multiply state space and ownership; separate local
tests alone miss cross-domain obligations. A small model with a production
adapter provides a reviewable middle boundary. Adopt a model-testing library or
formal checker only when it reduces the selected slice's validation cost.

## 7. Safety, privacy and compatibility

Use synthetic isolated Goals, disposable stores and controlled providers. No
active Goal mutation, real external notification or paid model call is needed.
Public counterexamples contain bounded synthetic facts, not user transcripts.
Preserve wire versions, omitted/null/clear distinctions, receipt identity and
feature-off behavior. Changes to these semantics require their existing owner
review; the test model cannot authorize them.

## 8. Migration and rollback

Introduce independent invariants before replacement, compare pinned base/head
through the same real entrypoint, then cut over one cohesive owner and delete
its redundant rule. Preserve only required compatibility readers. Roll back the
slice through its existing protocol; this RFC authorizes no data migration.

## 9. Validation and acceptance

| Claim | Evidence | Required result | Boundary |
| --- | --- | --- | --- |
| Legal internal states | Typecheck negative cases and boundary decoder tests | Invalid combinations rejected; supported wire input preserved | Types are not authorization |
| Deterministic decision | Same trusted facts and command; input isolation check | Equal decisions and unchanged observable inputs | No IO or clock read in the selected pure core |
| Composition safety | Independently specified model over bounded action/fault sequences | No stale commit, repeated debit or invented receipt | State the explored domain and omitted cases |
| Recovery progress | Named fair schedules with available dependencies | Same work resumes or reaches its contractually visible gate | No unbounded liveness claim |
| Implementation agreement | Pinned base/head production-entrypoint traces and independent durable readback | Intended semantics preserved; disclosed changes independently justified | Real affected backend required |
| Test sensitivity | A historical defect or deliberate semantic mutation | The relevant invariant fails before/faulted and passes after repair | Do not derive expectations from candidate output |
| User-visible continuity | Affected CLI and packaged App/Lark journeys | Truthful state, next action and original-context result | Omitted entrypoints explicitly unqualified |
| Business error containment | Valid identity/hash with content violating the declared criterion | Independent failure blocks new successful acceptance/use in that scope | Malformed-packet detection alone is insufficient |
| Recovery basis | Artifact, verifier, criterion or source changes between check and recovery | Old success cannot qualify a new basis; unknown effects still require readback | No arbitrary filesystem/external-effect rollback claim |

Record seed or deterministic enumeration, trace bound, normalized observations,
failure/skipped counts and a minimal counterexample in existing PR evidence.
Shrink failures without dropping the causal prerequisite that made them fail.
Persist only counterexamples protecting durable behavior. Avoid keeping a
one-off base/head comparison framework after its compatibility purpose expires.

### Verify Tree for semantic transitions

A Verify Tree records why a user outcome is acceptable, which behaviors protect
it, and what evidence can establish each behavior. It gives maintainers a durable
place to retain goals, constraints, design insights, and counterexamples while
the implementation changes. The tree is a view over the owning contracts,
tests, proofs, and measurements. Shared rules can be referenced from several
branches at the same revision. Each branch names its owner and its deciding
evidence.

- **Outcome:** State the user result and the tradeoff the project is protecting.
- **Constraint:** Name its owner, scope, triggering event, and expected state
  or effect. Mark required checks, conditional applicability, and performance
  budgets. Explain the rule in terms a maintainer can review.
- **Insight and counterexample:** Keep the observation, its conditions and
  counterevidence, and a small replayable case. Turn an insight into a required
  rule through the owning contract's review. Keep positive controls as well.
- **Evidence:** Link to the source and pin the relevant criterion, code or
  artifact, verifier, scope, and run conditions. Version a changed rule and
  keep prior results readable as history. Re-evaluate the consumers affected
  by a change in basis.

An aggregate passes when each applicable required child has admissible
evidence for the shared current candidate or source generation and the
acceptance basis, with its own declared verifier and scope. Alternative checks
discharge a requirement only where its owner declares them equivalent.
A verified child may remain
usable within its scope when another child fails or is unavailable. Claims of
uniqueness, absence, or complete coverage need positive evidence of
completeness. Record failure, unavailable evidence, and an explicitly
inapplicable requirement distinctly. Optional diagnostics or good performance
cannot satisfy a required behavior.

### Where formalization fits

Formalization makes a selected rule precise enough to check by machine. Start
with the user result and reviewable examples. Formalize a high-impact rule
when event ordering, identity, time, or combinations of states make examples
alone too weak. Keep qualitative judgment with its deciding reviewer and
declared inputs. Express a formal rule using the smallest model that can
represent its counterexample: name the state, permitted events, guards,
effects, and assumptions. Read a model result together with the coverage of
its implementation mapping.

| Question | Method and evidence boundary |
| --- | --- |
| Can values represent an invalid state? | Types and decoder tests reject malformed states and incompatible wire representations. Current authority is rechecked at the effect boundary. |
| Can valid events combine into a bad state, or leave work waiting forever? | Use bounded enumeration or TLA+/TLC for the orderings that matter. Check safety against each explored prefix. For progress, name availability, scheduling fairness, and other enabling conditions. A bounded run qualifies the selected model and assumptions. |
| Does a stable pure rule hold across its entire input domain? | Use a small Lean proof when the predicate and inputs are clear, for example the lease deadline arithmetic. The proof establishes the modeled property. The adapter that supplies times, identities, and other facts still needs implementation evidence. |
| Does the candidate implement the rule? | Map model events and observations to the real command and durable state owner. Use stateful generation, deterministic replay, and fault injection with an independent expectation. Read back effects and preserved state in each claimed backend or host. |
| Is an open-ended result acceptable or an optimization worthwhile? | Use the domain's independent verifier or a declared human decision for acceptance. Use matched measurements for cost and effectiveness within their observed scope. |

Keep irreversible commit, observed receipt, and downstream publication as
separate transitions wherever they can interleave. An atomic model may be useful
for the rule itself. A crash or concurrency claim needs a model that exposes
the relevant gap, and replay that places the fault at the corresponding
implementation boundary. Preserve the smallest failing sequence and the normal
control. A targeted mutation can check whether a regression actually detects
the missing safeguard. The [Resonate specification](https://github.com/resonatehq/resonate-specification/blob/6b120adc47a45f5b2e796fede1ae6b245e1a6d66/README.md#layout)
illustrates the roles of an abstract model, a model that exposes interleavings,
and a checker for implementation traces.

For example, a formal invariant for a tree-backed fold is that every applied
fold has a passing receipt for each applicable required leaf at the same
current basis. Model a change in one receipt's candidate or acceptance basis
with all other leaves held fixed. The reference should retain raw context.
A real-host replay then checks the actual swap decision, retained bytes and
readback. Record the model, mapping, and runtime evidence as separate sources.

Run cheap checks on affected changes. Scope deeper exploration and real-host
replay to consequential transitions and declared fault boundaries. Reuse the
existing test runners and document tool versions, model-to-code mapping, and
coverage limits. Consider acquisition, review, maintenance, and repeated
execution cost before promoting a new verifier. This is a development and
acceptance design. Runtime calls need their existing capability and acceptance
authority.

### Self-hosting branches and transfer

**Trustworthy PR review evidence.** The user should be able to decide what to do
on the current PR revision. In [the merged exact-head review change](https://github.com/loopx-project/loopx/pull/9546),
the [ordering proof](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardExactHeadReviewOrder.lean#L39)
checks record preservation, UTC ordering and ties, and fallback when an
actionable time is unreadable. The [link proof](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardReviewLinkCorrelation.lean#L35)
distinguishes a unique direct match by node ID from a fallback that requires
read completeness and uniqueness. The [pagination proof](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardReviewLinkPagination.lean#L50)
and [implementation tests](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/tests/test_steward_pr_merge_and_review_signal.py#L470)
supply separate evidence for the bounded read and its mapping to review records.
An exact match can remain usable when the full collection is unavailable.

The [pagination candidate](https://github.com/loopx-project/loopx/pull/9548)
adds an important [counterexample](https://github.com/loopx-project/loopx/blob/973f8178c2a3309071880d7c8c9f16ae8c8973ee/regression/StewardPrSignalPagination.lean#L1496):
pages can report the same count and contain distinct IDs, yet mix two
generations. Retain the last confirmed observation when the reads cannot
establish agreement. A confirmed complete empty list is a distinct result.
Treat this as candidate evidence until qualified by the owner. GitHub
pagination and review semantics belong to the Steward branch.

**Safe context folding.** Transfer the composition rule, then provide evidence
for this domain. Give the consumer every required passing receipt, with one
receipt bound to a previous candidate or acceptance revision. Under
[VerifiedClose](verifier-hook-co-design-v0.md#3-verifiedclose) the current
candidate, acceptance basis, verifier version, Goal/Todo, parent epoch, and
child scope must match as applicable. Partial, stale, failed, or unreadable
evidence yields `KeepRaw` and a scoped reason or readable counterexample.
An ordinary completion receipt does not establish independent acceptance.
A current pass still needs the existing no-open-obligation and low-overlap
conditions. [Stage-then-Swap](history-working-set-context-policy-v0.md#atomic-fold-and-prefetch-stage-then-swap-next_command-hydration)
separately checks bounded prefetch and safe, beneficial replacement. Observe
acceptance, fold eligibility, and the actual host swap independently. Include
a current positive control, a byte-identical parent prefix, and the private
evidence boundary in host replay. A model can propose a context strategy.
The host and owning contracts admit and carry it out.

**Turn recovery and successor admission.** Preserve the original operation and
lease generation, durable commit, receipt observation, successor publication
and admission, and result delivery. These evidence boundaries support the
following checks.

| Check | Sequence and expected observation |
| --- | --- |
| Original effect recovery | The provider commits, its response is lost, and the process restarts. Read back the same operation. A committed result returns the original receipt without another debit. A known absent effect may retry with the same identity and current authority. An unknown effect remains pending reconciliation. |
| Stale lease generation | A new lease generation becomes current before the old executor's first writeback arrives. Reject new protected effects from the old generation. Historical readback still follows its own authorization. |
| Stale successor evidence | A successor is recorded and then reassigned or deferred before a late acknowledgement is used. In a replan that relies on successor evidence to close the original Turn, reject that evidence as current, retain the original recovery identity, and require independent admission for the successor. |
| Conditional progress | With durable state readable, the applicable gate clear, current authority and budget available, and a fair opportunity to schedule, check that recovery makes the eligible successor runnable. Record the assumptions and actual result. |

The [bounded Turn model](../../../tests/models/turn_recovery/README.md)
abstracts settlement as one step. The
[stateful recovery tests](../../../tests/control_plane/test_turn_recovery_state_machine.py)
exercise generated sequences and durable readback. The
[lease deadline model](../../../tests/models/host_lease/README.md) proves
selected pure rules. These are starting points for the composition check.
Replay the shared counterexamples through the affected production entrypoints
and backends before qualifying their combined behavior.
For the related quiet-turn and replan boundary, reuse the shared work
contract. Compare unchanged-and-allowed-to-wait, unchanged-but-must-replan,
and writeback-already-durable cases at both the managed Turn and native quota
entrypoints. Keep host starts, original Turn binding, and debit count visible
in the comparison.

### Efficiency evidence follows the behavior claim

Use the existing [behavior-and-efficiency microbenchmark candidate](https://github.com/loopx-project/loopx/blob/5b72966c4d42631a605a9bfd95f144df22aff977/benchmark/microbench/README.md)
as an example of three bounded subclaims: recover decision-critical context,
retain failure facts and open obligations when changing the working set, and
preserve execution authority and replay-safe settlement. Its deterministic
checks and model-consumption probes support different claims. Qualify the
composed real-host journey separately. If either arm fails a required behavior,
retain the metrics for diagnosis and withhold the efficiency conclusion.

For a context-capacity objective, report peak occupancy and minimum headroom
where the effective window is known. Label a per-request input proxy and keep
unobserved denominators or incomplete whole-run telemetry unknown. Report
cumulative input, cached and uncached input, output, wall time, tool and model
round trips, and recovery or verification cost separately. A smaller first
packet can incur more reads. A smaller peak can coexist with higher latency.
Compare the same accepted work at matched start state, host, model, and budget.
Use same-version A/B for a setting, fixed-setting base/head for a code change,
and repeated A/A for noise. Keep earlier measurements and failures tied to
their original conditions.

### Evolution across three loops

1. **Improve work within the task.** Keep the tree and deciding verifier fixed
   during an acceptance comparison. Use cheap checks and counterexamples to
   select the next useful repair. Run the stronger check when its evidence can
   change admission, acceptance, or continuation.
2. **Improve the tree.** Promote a recurring edge case or insight with a
   reproducible old failure, expected decision, and a held-out control. Replay
   old and new rules on matched traces, record missed failures, false rejections,
   and added cost, and have the owning reviewer assess the change. A domain
   without an adequate verifier can develop a diagnostic or cheap proxy, then
   calibrate it on held-out cases against an independent stronger check.
   Keep that check and its evidence outside the solver's write scope. Weakened
   correspondence limits the proxy to advisory use until revalidated.
3. **Rewrite against the tree.** Freeze the tree, cases, and measurement
   treatment. Compare a reversible replacement with the original through real
   entrypoints. Require the mandatory behavior and recovery checks first.
   Judge usefulness by independently accepted outcomes and full cost. When
   testing control-plane or verifier improvements, use a strong Stop-Hook
   control with the same available independent check, and disclose any
   differences in verifier capability. Track verifier-development effort
   separately from recurring execution cost.

LoopX is the first domain. A new domain can reuse the claim, version,
composition, and evidence rules. Its owner supplies the domain-specific state,
verifier and authorized fixtures. Retain only permitted receipts and references
across domains. For the first pilot, attach the two review-evidence examples
and replay one stale receipt against a real context-folding entrypoint. Extend
to wider host and task coverage when those mappings yield reviewable evidence.

## 10. Operational contract

No new service or operator action. Existing state/projection contracts expose
pending work, unknown effects and delivery failures. Qualification reports name
the exact implementation and backend; a passing model never changes a runtime
profile's promotion status.

## 11. Normative delivery plan

| Milestone | Delivery | Entry | Exit | Rollback |
| --- | --- | --- | --- | --- |
| M1 | One typed decision/settlement boundary with illegal-state rejection | Real caller and independent invariant | Types, decoder compatibility and public-path evidence; no claim of full composition | Revert bounded replacement |
| M2 | Work ownership → writeback → settlement recovery sequence | M1 plus named real backend and fault seams | Bounded traces, sensitivity, replay/transfer/crash readback | Retain durable regression; revert changed rule |
| M3 | Successor scheduling and original-context delivery | Real scheduler/delivery callers and M2 contract | Conditional progress and affected packaged UI/CLI/Lark evidence | Existing delivery rollback |

Use existing domain tasks and roadmap checkpoints for execution; this plan does
not require unrelated migrations before a bounded repair can ship.

The [quiet-to-due Monitor checkpoint](ledger/typescript-control-plane-migration-v0/2026-10-02-monitor-quiet-due-recovery.md)
records bounded CLI replay/successor evidence and its explicit M2/M3 limits.

### Turn settlement qualification boundary

The Turn owner now admits provider returns and readback in TypeScript before
Python may checkpoint, abort a rejected attempt, or retry an absent effect.
`settlement_provider.ts` owns these pure rules within the existing Turn bounded
context. Python retains callback invocation and journal IO. This replaces its
commit/readback classification and completion-result wrappers; it does not add a capability, provider or
universal effect executor.

The bounded exploration covers three ordered effects (writeback, quota spend,
terminal closeout), one interruption before/after effect commit or checkpoint,
one unresolved readback hold, explicit failed-turn retry, resolution and exact
replay. `tests/test_loopx_turn_settlement_recovery.py` drives the production Turn
entrypoint and real File journal with a durable **synthetic** provider ledger.
The independent oracle requires one commit per logical effect, ordered phases,
retained prepared intent during uncertainty, no repeated host execution and
conditional progress after readback clears. Four invalid-completion/identity
cases fail on the pinned pre-change implementation before checkpoint admission.

`tests/test_loopx_turn_driver.py` also exercises actual CLI writeback and quota
providers against disposable File state, including lost journal checkpoints and
independent run-index readback. The TypeScript tests enumerate legal/illegal
provider evidence for each step. Exceptions model process interruption, not
power-loss durability. These checks qualify the Turn/provider/journal slice;
lease transfer, stale-owner races, PostgreSQL authority, successor scheduling
and App/Lark delivery remain outside it. M2 therefore remains open. Its next
owning work is the existing ownership-to-settlement acceptance with a real
lease/GoalRef fence, followed by M3's actual delivery callers.

### Source-grounded implementation sequence

The table tracks independent composition boundaries within M2/M3 and roadmap R2/R3/R4. Candidate checkpoints do not establish installed behavior or full M2 acceptance. The source baseline is `233cc76fd22760947d73e1501032b8b77e28148b`.

| Bounded outcome | Existing entry and owner | Current checkpoint and decisive exit |
| --- | --- | --- |
| Unavailable declared ancestry prevents current use | `Delegations.read/start`, `delegation_results.py`, `delegation_result_use.ts` | `current_use` separates historical completion from present eligibility. New dispatch, adoption and settlement share ancestry checks; same-operation replay only reads back. Real File/SQLite three-level counterexamples and the packaged team reader cover withdrawal, cause/input references and restored readback. |
| Independent failure can recheck the original task | `executor`, `task_validation_failure.ts`, canonical controller JSON, `Delegations.revalidate` | Qualified postcondition failures retain repair/replan; legacy detail still routes to generic repair. Explicit CLI/MCP/App revalidation uses the original Turn's cached result: unchanged failure remains rejected, repaired artifacts continue original settlement without repeating Host work. A retained recheck intent and original committed receipts recover response loss through the same operation; replay produces no new Host or quota effects. |
| Shadow review explains criteria and coverage | progress-review receipt/context, `progress_review_evidence.ts`, canonical acceptance inspect | Select current canonical task criteria; exact GoalRef preserves instance identity, while changed tasks or recreated instances withdraw old judgments. Independent older cores retain only the legacy manual-study shape; canonical scope never downgrades. Show separate dimensions, declared-file net change, missing evidence and unreadable storage. Default off and existing assist trigger rules retain their semantics. |

`validation_failed` extension updates canonical JSON, the generator and
existing vocabulary definitions; generated bindings are regenerated. Conflicting
independent detail is rejected and a Host format error is not a postcondition
failure. `revalidate` is an explicit effectful recovery operation: success may
continue existing settlement. Actual code repair still requires current execution
authority; this operation does not edit code, rerun a model or switch Agents.
Unknown effects remain subject to the original journal's reconciliation rule.
A replacement validator cannot erase them.

Failed-Turn retry at `validation_stage=task_postcondition` already reuses the
cached Host result and reruns validation without invoking the Host again.
**Doing repair work** needs its own current bounded execution admission, followed
by revalidation. Reuse criterion/verifier pins where the acceptance owner supplies
them. A generic command without retained verification basis cannot become a
durable business checkpoint because its exit code was zero. A replacement check
cannot erase an old unknown effect.

Start with independent counterexamples in existing fixtures, then production
entrypoints with real validator commands and a disposable supported backend.
Cover missing evidence, stale verifier/source, same-operation replay, failure
during repair, stop/takeover and lost effect response. The Todo/Turn view must
expose the failed check and scope, support authorized repair/recheck, and read
back success or continued failure in the packaged App; CLI and affected Lark
entries share the owner. A command-copy button or backend receipt alone does not
complete the journey. Bound repeated verification and source-chain traversal
using measured workloads. Roll back code through its owner while retaining
receipts, completed effects and unresolved recovery obligations.

One ancestry admission reads at most 64 operations and 16 levels, merging
repeated source reads by operation. The 15-second elapsed budget stops starting
further checks; an already running validator retains its configured timeout.
This is not a 15-second HTTP deadline. Exhaustion is unavailable, never saved
success. Coverage is explicit local delegation inputs, not undeclared memory or
arbitrary reasoning; multiple sources are not an atomic snapshot.

An optional `acceptance_scope` refers only to registry/runtime paths inside the
selected workspace. Criteria come from the current owner; private commands and
paths stay out of model questions. Hashes, versions and declared coverage are
observations, not proof of model correctness, a durable business checkpoint or
whole-task completion. Existing team evidence and capability settings carry App
readback, and CLI/MCP share the owner; no Lark-specific protocol is introduced.
Live correction, remote exactly-once, takeover, observer quality and intervention
retain their existing RFC acceptance owners.

## 12. Open decisions

The first M2 implementation must choose its smallest sufficient exploration
technique and bounds with the testing and domain maintainers. Prefer existing
fixtures and deterministic enumeration; justify a new dependency with replayable
counterexamples and measured cost. No universal tool or mandatory whole-tree
state-space budget is selected here.
