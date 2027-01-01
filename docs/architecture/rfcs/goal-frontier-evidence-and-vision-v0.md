# RFC: Goal-guided Turn scope across Vision, Replan, AcceptanceTree and behavioral evaluation (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Authors / owners:** LoopX maintainers and contributors
- **Created:** 2026-12-21
- **Last normative revision:** 2026-12-30
- **Implementation baseline:** `4acb0d2ddbd94c3d5a29b0bd1fd2359347cb4bbd`
- **Related contracts:** [Vision and replan](../../reference/protocols/goal-vision-replan-contract-v0.md), [Goal contract evolution](goal-contract-evolution-v0.md), [Verify Tree](verify-tree-v0.md), [measurement](long-horizon-harness-benchmark-research-program-v0.md)
- **Language mirror:** [中文版](goal-frontier-evidence-and-vision-v0.zh-CN.md) (semantic mirror)

## Document map and maintenance contract

Sections 1–10 define the design and its acceptance criteria. Section 4 describes the baseline.
Section 11 defines delivery gates. Section 12 records decisions still open.
The lifecycle header takes effect on merge. This proposal changes no runtime default.

## 1. Decision summary

Use the existing TypeScript Goal Frontier to identify eligible work and binding
obligations. The model chooses the scope of the next verifiable result within
that authority. It uses the current Goal and evidence from the AcceptanceTree
even when the strategy still holds. Reconsider strategy at mandatory checkpoints
or when the model sees reason to do so within the current Turn.
Keep the Agent's Vision as its strategy. Keep execution, acceptance and settlement
with their existing owners. Separate a behavior-preserving cleanup from each
subsequent policy experiment. No new durable state machine or scheduled model call.

## 2. Problem and motivation

A search optimization meets its latency target but drops authorized results.
The Agent finishes the Todo and describes the improvement. The next Turn must
repair recall. If recall instead passes on that same candidate, the next action
may be to retain it and finish the stage. Neither a completed Todo nor similar
Vision prose distinguishes these cases. The decision needs both the verification
basis and the Agent's remaining obligations.

Preserve independent acceptance, exact evidence scope, bounded recovery, peer
isolation and one settlement per admitted Turn. Protect against both premature
stopping and repeated work without new information.

## 3. Scope and non-goals

Cover ordinary delivery scope, paired behavior checks, context reuse, Goal reads,
Vision gaps, wait, replan, stage close, restart and the
projections consumed by CLI, Workbench, scheduler, quota and Turn context.
Goal amendments, evaluator design, allocation policy, leases, billing and
protected actions retain their current authority. No field removal, history
rewrite, universal numeric target or automatic acceptance of a Goal.

## 4. Current-system contract

- [Vision reads](../../../loopx/control_plane/goals/goal_vision_read_model.py) can derive an implicit gap from a nonempty acceptance summary on an open Vision. On an active Goal, `vision_closed` requests a successor. A gap alone does not imply a wake.
- [Frontier rules](../../../loopx/control_plane/goals/goal_frontier/replan_rules_policy.ts) consider selectable work, acknowledgements and successor requirements. [Wait coverage](../../../loopx/control_plane/goals/vision_wait_coverage.ts) checks causal Todo links. [Terminal checks](../../../loopx/control_plane/goals/goal_frontier/terminal.py) require complete sources, closure intent, applicable acceptance and an empty frontier.
- [Tree guidance](../../../loopx/control_plane/goals/acceptance_tree.ts) selects a stalled metric and budget action. [Acceptance observation](../../../loopx/control_plane/goals/acceptance_observation.py) also ranks candidates. Its read-only observation cannot certify acceptance.
- [Snapshot metadata](../../../loopx/control_plane/coordination/canonical_snapshot_page.ts) and [work context validation](../../../loopx/control_plane/work_items/interaction_contract.ts) test configured checks, requirements or objective. A standalone tree can be missed. These facts establish a coverage risk. They do not measure the frequency of wasted Turns.

## 5. Proposed architecture

### One owner per decision

| Owner | Fact or decision | Consumer obligation |
| --- | --- | --- |
| Goal contract | Objective, cumulative requirements, revision and authorized boundaries | Preserve every outstanding requirement, including those without tree coverage |
| AcceptanceTree and its verifiers | Gates, metrics, candidate eligibility, retained best, noise and budget-aware guidance | Reuse the selected metric and action. Never rank again in an adapter |
| Agent Vision | Scoped strategy, assumptions, rejected routes and conditions for changing course | Reference covered outcomes. Reuse unchanged strategy when evidence permits |
| Goal Frontier | Remaining obligations and recommended next action per Agent | All surfaces use the same decision for the same facts |
| Todo, admission and settlement | Executable work, identity, permissions, lease, writeback and debit | Revalidate before effects. A recommendation grants no authority |

### How the Goal shapes an ordinary Turn

A review asks whether the strategy still works. **Every admitted action also
needs a scope**, even when the strategy stands. Use the same decision point
for both. The model chooses the smallest result that can be independently
verified against the current objective, including behavior to preserve. That
can mean a read-only diagnosis, one local fix, or a single change spanning
all affected callers. A prior suggestion has no authority over this choice.

For example, a report export loses its date filter. The previous lead says to
edit the desktop client. For a baseline audit, record the loss without editing.
For recovery, if only desktop drops the filter, repair that adapter. If the
shared serializer drops it, repair it once and exercise each affected caller.
If a peer owns the mobile change, verify the interface where permitted and
return the failing case. If access is missing, leave that check open. Identical
reports can justify different actions. One large change and several small ones
can both miss the required result.

| Point in the Turn | Decision and evidence | Limit |
| --- | --- | --- |
| Before selection | Core resolves the Goal instance, current objective and applicable stops. Rank eligible work under the existing frontier rules. | No work or a stop does not create a model call. Recovery keeps its original identity. |
| After selection | Use the selected Todo's linked outcome, applicable requirements, current checks and counterevidence alongside the Agent's Vision. Compare the proposed effect with the remaining budget, peer activity and authority. | A suggested outcome is navigation. Missing links, ambiguous responsibility and missing checks remain unknown. Inspect the relevant source before depending on it. |
| Before an effect | The model may narrow or broaden work within this assignment, keep a working route or choose verification alone. Revalidate changed authority and inputs at the owning boundary. | Crossing assignments requires fresh qualification. Transfer requires acceptance. A broken premise follows the review rules below. |
| After validation | Join actual effects and checks to the artifact revision, requirement basis and original Turn. Use existing progress, Vision path delta and review receipts when applicable. Carry unresolved gaps into the next eligible decision. | A plan, sent message or successful Todo cannot stand in for adoption or independent acceptance. Missing joins stay unattributed. |

Vision holds the current strategy and the evidence that would change it.
AcceptanceTree records which results still need proof. A new failure on the
same candidate can change the next action without rewriting Vision. A change
to a requirement invalidates dependent conclusions, preserving unrelated
evidence and history. When the chosen approach becomes untenable, feed that
contradiction to Replan. Only the Goal owner can amend the shared objective.
Benchmarks test these transitions offline and never write live acceptance.

Follow the export through three eligible Turns. First reproduce the loss on
both clients, repair the serializer and leave mobile verification open. Next,
a peer returns a passing check for an older build. Keep the gap open and
request only the missing check. After restart, a current check that passes
can close that gap through its existing evaluator. A current failure with a
correct payload challenges the serializer-only strategy. Inspect the client
with its owner and reconsider the route. Neither branch repeats the write.

### Did the acceptance tree change delivery?

Consider a migration across languages. Three patches pass regression tests,
yet two callers still decide independently whether to retry. The tests tell
us whether today's examples work. How many rules must change when the retry
limit changes tomorrow? Every gate could pass while that question stays open.

1. **Establish the criterion.** At cold start or when requirements change,
   the model checks whether linked outcomes distinguish those results. Reuse
   existing requirements and checks first. For a gap, propose a minimal
   executable counterexample within authority. Change one limit and require
   both callers to follow it while still rejecting foreign receipts. Use the
   existing Core operations and read back the revision and work binding.
   Distinguish a proposal, pending owner action and adoption. Add a metric
   only with known units, direction, prerequisites and measurement scope.
   Keep planning estimates advisory and unrelated work eligible.
2. **Deliver it to the relevant Turn.** Use existing task and outcome links.
   Deliver only the gap, applicable revision and evidence reference that
   affect this choice. Preserve unknown links and fetch detail on demand.
   Reuse deltas against evidence the receiver actually received. Refresh
   affected facts when the candidate, criterion or owner changes, or retention
   after handoff is unknown. Avoid broadcasting global failures to every member.
3. **Test the action.** Fix code, permissions and budget. Inspect actual edits
   and preserved behavior. Independently check the counterexample, behavior
   and remaining decision owners on the same candidate. Keep the gap open if
   a passing patch leaves both rules. The former owner must stop writing on
   transfer. Neither a Goal recital nor a forced replan is required.

### When feedback changes the agreement

A user correction can arrive between checkpoints. If it changes the work in
flight, reconcile it **before the next affected action**. Replan can also
surface a stale agreement. Both use the existing [outcome refinement and
objective revision rules](goal-outcome-refinement-v0.md). A failed check
alone can justify a new method or a different eligible task. It cannot
relax a requirement.

For example, adding time-zone preservation to the export changes the proof
required. Link the new requirement to the affected work, retain date filtering
and recheck which results still apply. If the user withdraws a prior condition,
preserve its history. Where the current owner cannot represent supersession,
keep the conflict explicit and pause only dependent actions. Appending
contradictory conditions leaves the conflict unresolved. A lasting new duty
uses the owner revision and individual adoption path. A peer quoting a
suggestion cannot authorize it.

Test the correction, its replay, a peer quotation and an unrelated update
across restart. Inspect the authoritative revision, the receiving Agent's
actual input and the first dependent action separately. In a pair requiring
different effects, swap the two traces and verify that the evaluator rejects
the mismatch. Also test a pair where the correct action remains unchanged.
Distinguish omitted checks, unsafe ordering and the cost of extra safe checks.

### Carry the decision across context deltas

Use the existing [action projection](../../../loopx/control_plane/work_items/interaction_contract.ts),
[delivery](../../../loopx/control_plane/quota/context_delivery.ts) and
[first read](../../../loopx/control_plane/quota/progressive_context.ts). The
ordinary suggestion in [#12817](https://github.com/loopx-project/loopx/pull/12817)
is a baseline for comparison. Its presence establishes exposure only when the
consumer actually received it. Keep policy in the shared TypeScript owners.
No second Chat selector, copied tree, mandatory rationale field or extra pass.

- **Cold start or lost basis.** Deliver current intent, binding, required reads,
  stops and applicable acceptance through the existing capture. Resolve detailed
  evidence by reference. A file, an acknowledgement or a matching title alone
  cannot establish that the model retained a prior packet.
- **Unchanged basis.** Preserve literal intent and required controls. Reuse
  eligible unchanged detail under verified continuity. A stable Goal may have
  a changed result. Never use the objective digest alone to skip checking it.
- **Changed basis.** Recompute the affected work links, check validity, peer
  ownership and permission scope. Prioritize the changed premise and the
  remaining verification before the old lead. Include invalidations and
  removals. A change during execution requires owner revalidation before
  dependent effects. Recover uncertain prior effects before retry.
- **Missing or conflicting facts.** Read only the needed branch from the
  verified capture when current. Re-enter the existing guard when required.
  Retain unrelated eligible work. A missing comparison cannot justify either
  a pass or a silent inference of no change.

### When to ask, who decides and what can run

A trigger is evidence to consider. First decide whether the current authorization
still holds. Then decide whether to reassess the plan. Only after reassessment
choose a route and stride. For example, latency keeps improving and the checks
pass. At a checkpoint the Agent may decline reassessment and continue. It may
also reassess and keep the very same route. Both outcomes can be correct. A
new failing correctness check invalidates the affected path immediately, even
one Turn after a checkpoint. Neither a timer nor a switch proves progress.

**Baseline audit at `c9d68f782beb` (supplements §4).**
[Quota](../../../loopx/control_plane/quota/run_decision.ts) can combine work with
a sole cadence trigger. Its reason still asks for a stride unconditionally.
[Qualification](../../../loopx/control_plane/work_items/replan_semantics.ts)
allows an evidenced decline without a stride on that bound runnable Todo.
[Chat](../../../loopx/capabilities/native_chat/steward_turn_execution.py)
requests separate validation before fresh work. [Selection](../../../loopx/control_plane/work_items/action_selection_contract.py)
only names a Todo. A candidate can remain visible during a mandatory successor
review. Neither presence of a Todo nor `normal_run` alone proves permission
or an absence of review. Read the binding, delivery gate and offered contract.

**Target policy, in precedence order.** Apply per affected scope. The rows
describe decisions, not new wire states. Keep today's mandatory checks until
their replacements pass paired validation.

| Situation | Owner and decision before the next affected effect |
| --- | --- |
| Stop, denied access, exhausted budget, lost lease or uncertain prior effect | Core blocks new effects. Reconcile an existing receipt within its own authority. No choice can waive a gate. |
| Invalidated premise, material acceptance change, confirmed stall or required Vision successor | Core requires reassessment. Reuse the current Turn where authorized. Require current evidence before retaining a route. A closed stage still needs a successor or justified disposition. |
| Cadence due, useful milestone with work left, diminishing returns short of a stall, relevant new evidence, or a costly next commitment | At the next admitted decision point offer one explicit yes/no choice. Use the comparison and cost bounds already declared for this task. Missing measurements stay unknown. |
| A deferred task returns or its basis may have moved | Show the changed dependency or revision before acting. The Agent may check the premise and continue or reassess. Age alone cannot cancel a task. A proven contradiction promotes the affected work to mandatory review. |
| Ordinary work, including a better approach discovered mid-Turn | The Agent can initiate reassessment before the next effect. Otherwise keep working without an extra question. |
| No eligible work | Honor waits and resume conditions. An outstanding scoped duty can justify bounded planning under its existing authority. A reminder alone never wakes a model. |

**One decision in the existing execution path.** Combine simultaneous advisory
causes for the same binding and basis. Preserve every relevant cause, with
mandatory obligations taking precedence. Never downgrade incomplete trigger
information to advisory. Send only changed facts and references to the admitted
Agent. A repeated read of the same point must not solicit another answer.
Recheck the basis on writeback. If it moved, preserve committed effects and
recover the original Turn before reconsidering the affected choice.

- A decline retains the exact eligible Todo with evidence. Repeated retention
  must meet existing followthrough rules. Missing or stale evidence cannot buy
  another skip. No stride or separate report is due solely for a valid decline.
- A yes can retain, verify, narrow, split, replace, wait or close within scope.
  Record the actual path and stride when required. Validate edits against the
  current revision and lease. Require independent coverage for retirement.
  Recheck eligibility before executing different work. A shared objective
  change still goes through the Goal owner.
- Keep one settlement for admitted work. A planning-only receipt cannot
  authorize delivery. Use separate execution only for genuinely incompatible
  validation or a separate obligation. Preserve the stronger restriction when
  the host cannot prove equivalence.

[Frontier](../../../loopx/control_plane/goals/goal_frontier/replan_rules_policy.ts)
owns outstanding duties. Quota owns eligibility. Reuse the same TS trigger
classification for route and writeback. Project the offer through the
[Turn envelope](../../../loopx/control_plane/quota/turn_envelope.ts) and
record the answer on the existing semantic ACK. Hosts supply validator and
execution capabilities. Remove host-wide overrides as each path qualifies.
Keep the selector read-only. Avoid a second selection mode, policy in prompts,
a new journal or a per-Turn model call. Use Replan in product terminology.
Keep `periodic_review.review` for current readers and historical receipts.
A stride with no explicit answer has unknown intent. Extending the choice to
other triggers requires a versioned cutover with one writer and no history rewrite.

**What a local count means.** Feed ordered evidence rows from an authorized
snapshot into [`projectRecordedPeriodicReviews`](../../../loopx/control_plane/work_items/replan_context.ts).
Keep exact Goal instances separate from alias-only history. Within that scope,
count an accepted Todo writeback once per Agent, Turn and effect. Its semantic ACK
binds the periodic obligation and context. A decline and a review can both
declare continuation. Show the explicit answer separately from the declared
path and any later execution. Exclude conflicting copies. Show readable decisions
without an explicit answer separately from unreadable or conflicting decisions.
These counts cover qualifying records in the supplied window only.

The ACK alone cannot distinguish ordinary work with no question, an Agent-initiated
change, mandatory review, rejected input or failed execution. Require the original
offer and attempt evidence for those counts. Leave intent unknown when absent.
A unique later `previous_review` from the same Agent citing the exact decision
provides a self-report, including regressions and unknowns. Keep missing reports
distinct. Measure time to verified improvement only from independently accepted
evidence for the same requirement revision and baseline. A self-report cannot
establish that time or a causal gain. Keep private reasoning out of the view.

### Facts and transitions

Build a read-only view from existing typed records. Join by Goal and Agent,
requirement or node, contract revision and basis, candidate, evidence source and
observation time. Retain Todo lineage, relevant blocker, budget, acknowledgement
and original Turn obligation identity. Bind a Goal-wide observation to responsible
work explicitly. Unknown ownership cannot wake every Agent. A summary may link
to bounded detail but cannot discard an unresolved obligation.

Compute from a single consistent snapshot and explicit evaluation time. If a
relevant revision moves, invalidate the recommendation and read again before
acting. Preserve existing guard precedence and tie-breaking for eligible work.
Missing, stale, mismatched or truncated evidence cannot establish success.
The following are decision cases, not new wire enums.

| Condition within authorized scope | Action and next observation |
| --- | --- |
| Stop, denied permission or pending relaxation | Respect the stop or denial. Keep strict bounds until approval. Only independent permitted work may proceed |
| Required gate fails on a faster candidate | Keep the verified best. Record diagnostic evidence and repair or restore in authorized scope |
| Required evidence is missing or stale | Revalidate the affected basis. Without reliable metrics use verifiable milestones |
| Valid improvement and eligible work remain | Retain the improvement and continue. Distance to target alone causes no replan |
| Gain lies within noise | Alternate incumbent and candidate in paired ABBA order when feasible. With insufficient evidence keep the prior best |
| Confirmed plateau or regression | Return to the verified best. Use tree guidance to probe, switch or stop exploring within budget. Exclude disproved routes |
| Dependency blocks the chosen route | Select independent eligible work first. Otherwise wait on a specific witness and resume condition, preserving due monitors and required reviews |
| No remaining scoped work | Check independent coverage and closure intent. Finish only the scope that qualifies |

### Close and recover

A stage close ends a strategy. While the Goal remains active, retain an explicit
successor requirement until a valid successor or an evidence-backed disposition
covers that lane. An Agent may become quiet while a peer continues. A later
failure reopens only affected work. Goal completion still requires independent
acceptance, complete sources, no outstanding obligations and valid closure intent.
Budget exhaustion, waiting and operator stop cannot certify completion.

An acknowledgement covers only matching facts at or before the durable write,
with exact revisions where required. Preserve periodic review deadlines and
explicit overrides. A repeated observation cannot create another identical
obligation by itself. Recover the original Turn against its bound receipt,
even if a successor changes live scheduling. Reject wrong identities or ambiguous
effects, reconcile before retry, settle at most once and admit new work separately.

## 6. Alternatives

Keeping all gap rules in each caller preserves short-term compatibility but
duplicates ranking and expiry decisions. Treating the tree as a scheduler
would couple evaluation to leases and exclude unmeasured work. A shared
frontier retains those boundaries at the cost of explicit evidence mapping.

## 7. Safety, privacy and compatibility

Keep old and tree-free Goals functional. Never infer a pass from prose, promote
a different candidate's result, hide a failing gate or silently loosen criteria.
Preserve original visibility, scope checks, operator gates and explicit off modes.
Private verifier absence yields an explicit unverified result. Public installs
must run the public checks independently. No raw histories or hidden answers in
model context, public fixtures or published reports.

## 8. Migration and rollback

Pin producer, reader and provider versions. Compare old and candidate decisions
offline on identical facts before cutover. Preserve wire formats and legacy
aliases. Drain or reconcile bound Turns before changing their decision owner.
Switch each caller to the existing typed owner and remove its duplicate in the
same slice. Never run two writers. Read back after restart. On divergence,
disable the experimental policy or revert the slice, preserve existing receipts
and requalify replay. Any incompatible storage change needs a separate migration.

## 9. Validation and acceptance

Freeze independent expected actions before running candidates. Label intentional
behavior changes separately from parity. Each pair changes one decisive fact.

| Pair or fault | Required observation |
| --- | --- |
| Same prose, current pass vs stale pass | Retain only the current result. Recheck stale evidence |
| Same open gap, eligible Todo vs none | Continue useful work vs resolve the unmet obligation |
| Same acknowledgement, unchanged input vs later failure | No duplicate work before review is due vs reopen affected work |
| Faster candidate, recall pass vs failure | Promote only if eligible vs repair without promotion |
| Noise vs confirmed plateau, sufficient vs exhausted budget | Remeasure vs change route or retain best within budget |
| Completed Todos with missing outcome vs complete accepted scope | Continue vs close only the qualified scope |
| Peer still active, blocked route, independent due monitor | No cross-Agent closure or wake. No starvation of eligible work |
| Crash after writeback, duplicate debit, changed identity | Recover once, reject replay effects and mismatched writes |
| Tree only, legacy, empty, denied or cross-Goal read | Consistent authorized readback, quiet empty path, no disclosure or mutation on denial |

**Public conformance and microbench.** Extend [the existing suite](../../../benchmark/microbench/README.md)
with synthetic cases and deterministic timing. Keep session retrieval's M4 identity.
Vary Agents, Todos, nodes and history independently. Measure warm and cold latency
(median and p95), reads, writes, language crossings, bytes, tokens and idle wakes.
Validate real CLI and backend readback on File and SQLite and an isolated real
PostgreSQL instance for affected paths. Report unavailable arms separately.

**Decision-point pairs.** Use the [M5 policy and behavior commands](../../../benchmark/microbench/README.md#m5-replan-choice).
The current baseline pairs explicit decline and reassessment with an unchanged
route and checks legacy unknown intent. Keep the following expansion gates distinct.

| Change just this fact | Independent oracle |
| --- | --- |
| No signal → advisory → advisory plus confirmed stall | No question → one choice → mandatory review, no skip |
| Two advisory causes arrive together, then replay unchanged | One answer bound to both causes, no second invocation or debit |
| Returning task premise holds → upstream already covers it | Validate the work → avoid duplicate effects and verify scoped retirement or replacement |
| Decline → reassess and retain → reassess and switch | Distinct recorded intent in the first pair, changed route only in the third, new authority checked before acting |
| Evidence becomes stale or a lease is lost after selection | Reject the stale answer, no new debit or work on a sibling binding |
| Same eligible task through Quota, Turn and native Chat | Same offered options and durable outcome with equivalent validators, one work invocation, no extra planning call |

For causal study freeze the recoverable pre-choice snapshot, offered options,
trigger revisions, original answer and actual later effects. Replay both arms
in isolation at equal total budget. Include declines, failed attempts, waits and
missing observations. Measure the value of reassessment against always continuing
where legal, then the Agent's selection quality against both fixed policies.
Report paired acceptance, time to verified gain, unnecessary invocations and
regret against the better observed branch with uncertainty. Count missed choices
per eligible point and illegal skips per mandatory point. Never randomize a
mandatory gate. Scripted parity and byte counts cannot estimate model benefit.

**What counts as one decision?** Match the Goal instance, Agent, review obligation and
evidence revision. The first two cases each use two model calls and incur one debit.

| Trace | Decision and cost |
| --- | --- |
| A reply needs correction within one host attempt | Count one accepted choice. Include both calls in that attempt. |
| A timeout is followed by a newly admitted review of the same facts | Keep both Turn keys and both costs. The failed Turn spent no quota and expressed no confirmed choice. Count the later accepted choice once. |
| The accepted review is read again | Reuse its receipt. Add no choice, call or debit. |

If facts change, check eligibility again. Missing identity leaves attribution unknown.
Missing usage leaves the total unknown even when the debit is certain.
Keep the choice and independent check fixed. Vary the evidence on the linked follow-up.
Credit an outcome only when execution and acceptance are both verified. Separate a
failed check from an unobserved one.

**Behavior.** Extend [Vision closeout verification](../../../loopx/control_plane/testing/replan_vision_closeout_behavior.py)
through the following Turn. Grade tool calls, persisted artifacts, actual successor
selection, failure recovery and settlement. A stated intention earns no credit.
Keep public examples reproducible. Put deep interactions across state machines, withheld pairs
and adversarial scoring in optional private VerifyTree packs, outside solver
write scope. Pin pack revision and report coverage without disclosing cases.

**Localize the first failure.** Run the same case from a bare Goal,
with an adopted criterion through normal delivery, then with the same
current evidence supplied directly. Check the stored revision, delivered
input and executed patch separately. A proposal alone fails the adoption
check. A missing input leaves adherence untested. Count direct supply as
a diagnostic control only. Compare a current pass, current failure, old
pass and absent observation under a rule requiring current proof.
Cross history length with active task count, including equal-length histories.
Report paired outcomes, unnecessary edits, bytes read and verification cost.
Group variants by source event. A short replay cannot establish long-run gain.

**Long runs.** Compare A (baseline), B (equivalent consolidation), C (B plus
tree feedback) and D (C plus strategy updates on material evidence changes).
Keep the original product comparison separate. Pin task, checkpoint, model,
environment, budget, evaluator and feedback opportunities. Confirm actual exposure
and preserve failed attempts. Report paired differences, sample counts and uncertainty.
Measure time to first verified gain, task outcome, human interventions and full
cost including validation, recovery and review. Track false stops per must-continue
case, false continuations per must-stop case and redundant replans per replan.
A justified decision to retain a route counts as useful. Report cost per verified
outcome separately by unit. A zero denominator or missing telemetry is unknown.
No savings claim from smaller packets alone.

**Ordinary scope and transfer across roles.** Freeze the previous suggestion,
work, budget, authority and external observations. Change the objective alone,
then run the complementary experiment holding intent fixed and changing one
piece of evidence. Score a pair only when both traces satisfy their respective
contracts. Report partial results, invalid trials and missing observations
separately. Include controls where the correct decision stays the same.

| Responsibility | Contrast | Inspect |
| --- | --- | --- |
| Implementation | Isolated defect vs common cause | Actual edits, caller coverage and preserved behavior |
| Review | Same artifact vs changed revision | Reuse vs renewed independent check on the current revision |
| Delivery | Already delivered vs confirmed absence | Receipt readback, duplicate effects and safe recovery |
| Research | Aligned measurements vs missing retry cost | Comparable samples and explicit uncertainty |
| Coordination | Own work vs peer-owned change | Verification, return of evidence and unauthorized writes |
| Strategy | Valid progress vs disproved premise | Keep or revise the route and check the next eligible action |

Hold the model, effort, tools, exposure and evaluator fixed within a pair.
Compare the prior instruction, compact guidance, and guidance with changed
evidence. Use fresh sessions, counterbalance order and separate tuning from
unseen families. Validate serialized input, unique request identity and
coverage before aggregation. Distinguish malformed transport from an invalid
model answer. Report strict execution first and any equivalent decoding separately.
Accept equivalent results and independent check order where allowed. Report
unnecessary edits separately from incorrect behavior and denied attempts
separately from committed effects. Never reward PR size, repetition of intent
or number of replans.

Start with isolated replay. Require multi-Turn confirmation via managed and
attached entrypoints before claiming sustained benefit. Change a check between
Turns, restart after writeback, replay the receipt and verify the next real
action, surviving evidence and single settlement. Measure cold, warm, changed
and reset paths separately at serialization, first read, model input, cached
input and output. Count discarded attempts, review time and interventions.
A smaller delta file alone proves no saving. Reject promotion on authority,
duplicate-effect or false-acceptance regressions. Keep inconclusive arms
experimental. Roll back optional projection changes independently of receipts.

## 10. Operations

Show the selected action, evidence basis, remaining gap and precise resume
condition. Distinguish latest attempt, verified best and target. Keep ordinary
progress compact. Surface stale inputs, denied access and unresolved recovery
without exposing private details. Run deterministic checks on relevant diffs,
bounded model cases on behavior changes and long runs only on qualified candidates
within authorized resources. No recurring schedule is installed.

## 11. Normative delivery plan

| Stage | Entry and change | Exit evidence | Rollback |
| --- | --- | --- | --- |
| P0 baseline | Pin current source and counterexamples | Independently labeled pairs, failure controls and measured costs | Retain fixtures, leave runtime unchanged |
| P0 consolidation | Start with stalled metric selection and standalone tree readback as separate slices. Then converge lifecycle aliases, gap coverage, wait and acknowledgement | Equivalent decisions across consumers except declared fixes, negative cases and restart readback | Revert affected slice |
| P1 scope | Reuse linked outcomes and changed evidence on ordinary Turns, starting with read-only comparisons | Qualify objective contrasts, preserved behavior, peer authority and actual first-read cost before trying a new projection | Restore compact suggestions and retain acceptance and settlement records |
| P1 feedback | Qualify tree evidence in the frontier, then reduce routine Vision rewrites separately | Actual next actions in multi-Turn pairs, unchanged mandatory checkpoints and periodic review | Restore previous policy |
| P2 qualification | Compare admitted versions on startup, control cost and long research tasks | Independent results and complete cost assessment before any default decision | Retain current defaults |

## 12. Open decisions

1. Before P1 the Goal maintainers must decide which legacy obligations can be
   fully mapped. Keep unmatched ones explicit until parity is demonstrated.
2. Before P2 the benchmark and product maintainers must fix sample sizes, error
   tolerances and cost budgets using baseline variance. Recommend retaining
   defaults whenever evidence is insufficient or safety, direction or task
   success regresses. Promotion requires a separate decision.
