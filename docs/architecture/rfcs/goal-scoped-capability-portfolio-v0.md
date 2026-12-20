# RFC: Goal-scoped Capability Portfolio and Connector Lifecycle (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Read-only inspection and bounded advice shipped. Automatic method discovery and composition proposed
- **Authors / owners:** LoopX capability and control-plane maintainers
- **Created:** 2026-09-21
- **Last normative revision:** 2026-12-20
- **Implementation baseline:** `65afc4872db67d36f74625a9e53ae63da2bc619c`
- **Related contracts:** [overall roadmap](loopx-overall-roadmap-v0.md),
  [research exploration](research-exploration-control-plane-v0.md),
  [agent loop effects](agent-loop-effect-interpreter-v0.md),
  [post-outcome memory utility](post-outcome-memory-utility-attribution-v0.md),
  [extension reference](../../reference/extensions.md), and
  [external-evidence lifecycle PR #4813](https://github.com/loopx-project/loopx/pull/4813)
- **Language mirror:** [中文版](goal-scoped-capability-portfolio-v0.zh-CN.md)

## Document map and maintenance contract

Sections 1–10 are the durable design and acceptance contract. Section 11 is
the normative delivery plan. Section 12 contains unresolved decisions.
Appendices are non-normative evidence and history. RFC maturity and delivery
maturity are independent. The English and Chinese documents are a semantic mirror
and must change together.

---

## 1. Decision summary

Start with [how an Agent finds another way to meet a requirement](#how-an-agent-finds-another-way-to-meet-a-requirement)
for the proposed managed Turn and attached quota journey, including changes
to team responsibilities and the shared Goal.

LoopX will add a **Goal-scoped Capability Portfolio** that lets an Agent reason
about, select, compose, evaluate, degrade and retire capabilities against the
Goal's outcome and acceptance gaps. It owns adoption, composition and lifecycle
transition decisions. It indexes immutable receipts from their existing owners;
it does not own or restate their effects. It does not copy capability
configuration, provider state, evidence, Todo state, authority grants or memory
into another source of truth.

**A domain capability is defined by the outcome and judgments it owns.** Issue
Fix interprets reviews, commits and CI to decide when to repair, wait for
re-review or end follow-up. A fresh session can make that decision from the
domain record and the current PR. The Kernel admits successor work and owns
waiting and recovery. A plugin can deliver the capability or one of its
providers. A built-in implementation can serve the same domain contract.
[Issue Fix state boundaries](../../../loopx/capabilities/issue_fix/docs/state-kernel-domain-state-case-study.zh-CN.md)

The portfolio composes existing owners:

1. the capability catalog describes what can be considered;
2. existing Goal configuration and external-capability bindings select an exact
   operation, provider revision and profile digest;
3. `agent_context` projects a bounded plan at `before_plan`, freezes a selected
   route at `before_delegate`, and returns typed outcomes at
   `after_delegate_result`;
4. the external-evidence lifecycle qualifies repeatable source methods and
   connectors;
5. Decision Context, Explore and reward memory remain downstream consumers
   with their own admission rules.

**Goal enablement is sufficient to activate the capability's supported behavior.**
Once the existing configuration owner resolves a capability as enabled for a
Goal's current Agent/surface scope, its applicable hooks and normal execution
route participate automatically;
there is no second Portfolio switch, manual adoption step or per-Turn reminder.
Activation follows the capability's trigger, budget and authority contract. It
does not mean invoking every enabled capability on every Turn.

Use the least machinery that satisfies the work: no enabled capability adds no
Portfolio work; one capability or several independent capabilities use their
existing direct routes; a material dependency or selection tradeoff introduces
a bounded composition. Durable portfolio state is created only for an explicit
cross-Turn adoption/lifecycle decision that existing configuration cannot express.

Composition advice is fail-open; existing capability obligations are not.
An unavailable portfolio must not suppress enabled direct routes or bypass
Todo admission. Discovery cannot install software, enable a provider, enlarge
scope, change model authorization or approve a protected effect.

This RFC does not approve automatic capability installation, a connector
marketplace, domain-specific ranking in Core, or finance execution authority.

## 2. Problem and motivation

LoopX already has a catalog, extensions, readiness checks, Goal/Todo capability
requirements, three Agent-context hooks, external-evidence planning, Explore,
Decision Context and reward memory. A fresh Agent still has to infer how these
pieces fit together. A domain prompt or local strategy document often supplies
the missing organization, so adoption reasoning disappears across sessions and
another Agent may repeat the same discovery, select redundant sources or treat
provider readiness as evidence quality.

Connectors expose the same gap. The current connector registry is useful
inventory and usage telemetry. Registration, readiness and call counts do not
prove source coverage, freshness, rights, execution, parent admission or
decision value. A stable source should be promoted only after discovery and a
bounded trial, and should later degrade or retire when it becomes stale,
unreliable, costly or unused.

Concrete example: a research Goal needs current primary evidence, independent
counterevidence and a read-heavy worker. The Agent should discover an existing
external-research method, one qualified source connector and an eligible worker
route; explain why each was selected; freeze revisions and budget; record
partial coverage and failures; and tell whether the result changed the
decision. Today those facts live in separate projections and prose.

### Invariants

- Portfolio adoption never creates or enlarges authority.
- Configuration stays with its original owner; the portfolio stores only
  exact references, digests and bounded readback.
- `ready`, `executed`, `read`, `admitted`, `decision-changing` and
  `domain-eligible` remain distinct states.
- One source observed through multiple connectors or workers is not independent
  evidence.
- Unknown, stale, partial and unavailable are explicit; an empty result is not
  complete coverage.
- A model response, tool call, commit or connector invocation is not effect
  evidence by itself.
- Replays are idempotent and revision drift cannot silently reuse an old plan.
- CLI, managed Turn, frontend and Lark read the same public projection.
- Enablement, adoption policy and owner qualification are separate typed facts.
- No Portfolio record is required to use an already enabled capability.
- Feature-off and portfolio-failure paths preserve existing capability routes
  and their obligations, including explicit automation settings.

## 3. Scope and non-goals

### In scope

- a provider-neutral capability descriptor reference and Goal adoption record;
- direct activation first, with a bounded composition DAG only when needed;
- trial, adoption, degradation and retirement decisions, plus typed references
  to owner receipts;
- a connector qualification profile built on the external-evidence lifecycle;
- injection through `before_plan`, `before_delegate` and
  `after_delegate_result`;
- exact effective-configuration and provider-revision readback;
- shared CLI/frontend/Lark inspection and feedback;
- finance and one non-finance journey as qualification consumers.

### Non-goals

- replacing Goal, Todo, quota, claim, lease or shared-authority state;
- copying provider credentials, raw source bodies or private configuration;
- moving Decision Context, Explore or reward-memory state into the portfolio;
- inventing a universal score across unrelated capabilities;
- automatic installation, permission grant, payment, publishing, signing or
  trading;
- treating a portfolio recommendation as a runtime or domain authorization;
- requiring every Turn to scan every installed capability.

## 4. Current-system contract

At the implementation baseline:

- the capability catalog and extension manifests describe installed and enabled
  implementations, declared providers, hooks, permissions and readiness;
- `goal.external_capability_bindings` already owns durable Goal-scoped enablement
  for exact operations, provider revisions and profile digests; direct bound
  invocation admits read-only operations without creating a Turn or spending
  quota, while governed effects remain on their existing execution path;
- capability admission and capability memory expose bounded Goal/provider and
  host observations but do not grant authority;
- Todo capability gates answer whether a known task can execute; they do not
  discover a Goal's missing capability;
- `agent_context` supports `before_plan`, `before_delegate` and
  `after_delegate_result` with bounded guidance-only projections;
- the connector registry stores inventory and simple usage telemetry, not
  source qualification;
- merged PR #4813 ships `external-evidence` discovery, plan, receipt observation,
  parent admission and evidence retirement, with provider execution outside Core;
  it does not ship a durable connector qualification state machine;
- Decision Context owns decision evidence, Explore owns research topology, and
  reward memory owns qualified reusable outcome lessons.

The existing configuration editor and Goal capability settings already share
preview/apply/readback. Periodic-report post-writeback hooks resolve their Goal
subscription at composition; reward-memory hooks preserve owner-defined
surface/automation settings. These are reuse boundaries, not proof that every
capability is already wired into every host. General automatic participation,
Portfolio state and cross-surface readback remain proposed here.

A DSH plugin can supply a single kind of observation.
`dsh-session-events` subscribes to session events.
`reliability-diagnostics` checks stream integrity, interprets signs of stalls,
repetition and recovery, and returns a read-only diagnosis. The catalog declares
the provider. Its runtime readiness needs separate evidence. An author adapting
another host can replace the event source and reuse the diagnostic contract.
An extension that delivers a complete domain outcome can instead register a
capability for that outcome. Both paths use the existing catalog and authority
boundaries. [DSH observer](../../../packages/dsh-loopx-plugin/src/observer.ts) · [Diagnostic capability](../../../loopx/capabilities/reliability_diagnostics/README.md) · [Extension registration](../../reference/extensions.md#registration-model)

## 5. Proposed architecture

### Ownership and authority

**Placement.** Extend the [existing catalog entry](../../../loopx/capabilities/goal_capability_organization/catalog_entry.py)
`goal-capability-organization` (origin `builtin`, provider `loopx-core`) and its
`goal_capability_organization` context contribution. Retire the proposed
`goal-capability-portfolio` registration. The Goal needs to inspect and retain
choices across Agents. This read model belongs with built-in policy because it
must understand existing Goal configuration without installing a domain package.
Catalog, configuration, Decision Context and extension lifecycle remain sufficient
for their own contracts; none owns cross-capability selection history.

Selection, demand detection and lifecycle policy belong to that capability.
Typed normalization, identities and transitions stay in its TypeScript owning
boundary; Python only adapts transport. The generic Kernel reuses registration,
bounded dispatch, schema validation, failure isolation and existing effect/Todo
admission. It must not learn capability names, connector stages, domain ranking
or portfolio adoption states. Registration occurs at the composition root;
shared quota, scheduler and Todo reducers do not import portfolio policy.
Provider execution and independently versioned domain integrations remain in
their existing capabilities/extensions/packages. No new worker, scheduler,
workflow DSL, binding store or generic effect ledger is required.

The portfolio owns only:

- why a Goal considered, trialed, adopted, degraded or retired a capability;
- the selected composition and its exact revision;
- portfolio lifecycle-transition receipts and review triggers.

Existing Goal configuration and external-capability binding remain the sole
runtime enablement owners. Their preview/apply/readback activates supported
behavior without an adoption record; the Portfolio cannot veto that direct
route. Conversely, an adoption record does not enable or invoke a capability:
`adopted` with a missing/stale required binding is visible but not runnable.
Degrade/retire changes Portfolio selection policy only; disabling a capability
still uses its existing configuration owner.

It references, without copying:

- catalog and extension declarations;
- effective configuration and provider readiness;
- Todo requirements and authorization decisions;
- external-evidence call/admission receipts;
- Decision Context, Explore and memory artifact identifiers.

No chat, UI, connector, worker or domain capability may become an alternate
portfolio writer. Mutations pass through one typed reducer and the configured
Goal authority provider.

### Activation and proportional execution

The configuration owner resolves inheritance, explicit disable, Agent/surface
scope and supported operation/profile settings once. An Agent-scoped activation
(such as reward memory) never enables other Agents in the same Goal. Portfolio consumes that exact effective result;
it must not infer enablement from catalog presence or reinterpret each owner's
legacy defaults. Existing explicit manual-only or disabled automation settings
remain effective. New supported automatic surfaces need no Portfolio opt-in;
any change to an existing capability's defaults must be disclosed and qualified
by that owner before release.

| Effective state and current work | Automatic behavior | Additional Portfolio work |
| --- | --- | --- |
| No enabled capability | Existing Agent path | No provider/model calls, hook contribution or durable Portfolio write |
| Enabled but trigger not applicable | Keep capability ready; do not invoke | Empty hot-path contribution; optional inspect reason |
| Enabled and applicable; direct or independent work | Run the existing supported hook/route within its own admission | No trial, DAG, adoption receipt or extra model call required |
| Enabled with a material dependency or tradeoff | Produce the smallest bounded plan; execute through existing owners | Only the selected dependency closure and necessary decision refs |
| Missing binding/readiness/authority/budget | Preserve the owner's unavailable, blocked or deferred result | No implicit repair, provider replacement or grant |

The host must actually dispatch registered applicable hooks, not merely print
that an enabled capability exists. Commands that have no automatic hook remain
available through the normal Agent/tool route; unsupported host integration is
reported as unsupported, not as successful activation. Automatic protected-effect
execution still requires its existing exact admission. Optional ranking advice
cannot turn a machine-enforced capability obligation into a suggestion.

Discovery starts with an observed mistake or a specific acceptance gap. If an
Agent repeatedly edits a PR after addressing review feedback, check whether
Issue Fix already has the judgment, whether it is enabled for this Goal, and
whether the host actually invoked it with current review evidence. Reuse an
existing judgment, repair a missed invocation at the host, or read the missing
source evidence. Consider a capability improvement when the domain rule still
cannot account for the case. An ordinary wake follows its existing route.

Choose the entry point that matches the work. Explore can supply findings at
Turn start when a fresh session resumes research. After a result is written
back, an enabled Periodic Report can check whether a report is due. An Agent
can also start Deep Research directly for a question from the user. A plugin
author uses the appropriate existing entry point and declares the observations
it needs and the effects it may produce.
[Explore Turn entry](../../../loopx/capabilities/explore/catalog_entry.py) · [Report trigger](../../../loopx/capabilities/periodic_report/post_writeback_hook.py) · [Deep Research](../../../loopx/capabilities/deep_research/README.md)

Composition is justified by a typed input/output dependency, a shared limited
resource, a choice of providers or a gap requiring a joint result. Historical
co-occurrence can suggest candidates. A plan must identify the fact this work
depends on and the revision for which it holds. One Issue Fix outcome can feed
both an Explore finding and a Periodic Report. These consumers can run
independently. If report delivery fails, resume the report work and preserve the
completed fix. Reuse such projections directly. Plan only for a real dependency
or tradeoff, including a single operation choosing between costly providers.
Existing native hooks continue if planning fails.
[Explore projection](../../../loopx/capabilities/issue_fix/explore_projection.py) · [Report source](../../../loopx/capabilities/issue_fix/periodic_report.py)

### How an Agent finds another way to meet a requirement

**Proposed behavior.** An Agent should be able to find the next useful action
even when neither the user nor the Agent knows a capability by name. In
[small-team case GQ05](../../product/use-cases/steward/golden-queries.md),
a researcher must deliver an analysis using data an engineer connected.
Two results for the same period differ by a factor of a thousand. The researcher
first needs to distinguish missing source units, a conversion error, a gap in
responsibility and a change in what the user requested. The same failed check
can call for four different actions.

**Current gap on `fb630e2b918`.** The [quota caller](../../../loopx/control_plane/quota/live_decision_replan.py)
supplies only a `before_plan` or `replan` trigger to the improvement observation.
In `bounded` mode the [advisor](../../../loopx/control_plane/capabilities/goal_capability_organization.ts)
returns `no_goal_gap` without a `gap_ref`. This tells us the caller supplied no
method gap. It says nothing about Goal satisfaction. An explicit `agent-context`
read can include a gap and candidates if the caller already knows the entry
point and the facts to supply. [Current tests](../../../tests/capabilities/test_capability_improvement.py)
exercise both paths. Retain the negative case in which a replan signal alone
leaves work on its existing route.

#### Offer callable actions at the decision

1. **Make the choice visible.** When the initial plan involves a real tradeoff,
   a handoff exposes a conflict, a user corrects the work or an existing replan
   requires a choice, use the work contract to show the most relevant unmet
   requirement, the current approach, evidence references and a callable
   inspection route for this host. Keep versioned detail reachable after
   compaction. Offer a known suitable action directly. Keep the options to
   continue or look for alternatives. Replace the corresponding generic
   reminder at that decision and leave ordinary wakes alone.
2. **Identify what is missing.** The Agent can name the check, explain why the
   current approach cannot satisfy it, identify the output needed and cite
   current evidence. A domain capability can also report a typed limitation.
   The work contract validates the Goal, Agent, current Todo or replan obligation,
   requirement revision and source, then resolves a stable `gap_ref`. The Agent
   makes the semantic judgment. The control plane checks references and scope.
   An entry in `acceptance_gaps`, a periodic review, a missing tool, a catalog
   update or a failure count alone cannot initiate exploration. Read missing
   source facts first. Neither a text match nor an obligation ID establishes
   a method gap.
3. **Find candidates by output.** Start with `capability show` for a known
   capability and `capability inspect` for Goal configuration and Agent context.
   For unknown capabilities, read declarations behind `capability list` on
   demand. Owners declare outputs, required inputs and applicability. Eliminate
   incompatible revisions, interfaces and scopes before the Agent compares
   alternatives. Leave missing structured coverage unknown and allow on-demand
   inspection of descriptions. Initially return the preferred action, why it
   fits and a detail route for alternatives. Identify incomplete coverage.
   The current advisor accepts at most eight observations. Keep pagination and
   full listings in detail. Check configuration, readiness, execution, adoption
   and benefit separately. New or revised declarations invalidate only relevant
   choices and trigger no background scan.
4. **Decide whether to try a change.** Ordinary operation guidance, explicit
   inspection and enabled native paths remain independent of improvement mode.
   Automatic candidate gathering and improvement advice require both `bounded`
   mode and an evidenced method gap. Prefer an enabled applicable direct route.
   Otherwise search within the remaining budget or propose a trial with a
   baseline, stop condition and rollback. Zero trials still permits read-only
   discovery. Preserve a viable route when disabled, out of budget, short of
   evidence or already well served. New permissions, installs, paid work,
   child Agents and writes retain their own admission. Keep any unmet mandatory
   check visible.

**Example of what the Agent sees.** “The comparison needs the units for
both results. The import preserved the values but dropped the unit column.
Inspect the source mapping or return the failing row to the importer.”
The host binds those actions to the current input revision and original
request. If the source also lacks units, the Agent can ask what can supply
a versioned source with units. No capability name is required.

The [work contract](../../../loopx/control_plane/work_items/interaction_contract.ts)
owns applicable operations. The [existing TypeScript composition root](../../../loopx/control_plane/goal_agent_context.ts)
routes improvement advice to its capability. Attached quota exposes the
decision through `interaction_contract` and managed Turns carry the same basis
in the [signed envelope](../../../loopx/control_plane/quota/turn_envelope.ts).
Hosts map available operations and disclose unsupported ones with any usable
read-only alternative. Respect the existing `agent_context` limits of 2,048
bytes per contribution and 3,072 bytes overall. Preserve required constraints
and other valid contributions. The [explicit CLI read](../../../loopx/cli_commands/agent_context.py)
sets `todo_id` to null. Its trial digest cannot stand in for a Todo-bound trial.
A replan without a Todo must independently check its original obligation and
current basis. A gap identified after planning uses a scoped, read-only
lookup against the same basis. Never patch a signed envelope in place.
Recheck fresh admission for the chosen effect. Reuse the admitted Turn. Advice cannot schedule a wake, spend
another slot or settle a replan.

#### Who can change what

**After the change, who still owes which result to whom, and has the acceptance
condition changed?**

| Change | Available action or proposed change | When it takes effect and how conflicts resolve |
| --- | --- | --- |
| Change its approach or focus | Revise its own Vision, route and editable Todos within current authority and commitments. Select eligible work | Use ordinary writeback and readback. The shared Goal stays intact. A bound Turn keeps its settlement identity |
| Change a standing routing preference | Propose a diff to its own routing preferences such as `preferred_action_kinds`. We propose self-application through configuration under explicit prior delegation | Preview, compare against the current configuration revision, apply conditionally and read back. Without delegation, propose only. Preferences rank work within a claim bucket. They leave `vision_requirement`, other profiles, grants and obligations intact |
| Change who owes a result | Any member can propose a handoff with affected outcomes, receiver, artifact revision, remaining checks and return route. The coordinator checks overlap, uncovered duties and verifier independence | Switch executors only after receiver acceptance and authoritative ownership and lease transitions. Refusal, timeout or partial failure retains responsibility or an explicit pending transfer. An old lease cannot authorize further writes after transfer |
| Correct what counts as success | Within existing authority, persist a user correction through `goal-acceptance refine` on the matching outcome and link work | Read back cumulative requirements and revalidate affected evidence. A failed approach cannot justify lowering the standard |
| Change the shared purpose or lasting commitments | Any Agent can use `prepare-objective` to prepare or reuse a proposal grounded in recorded direct user intent. With only a team suggestion, send the recommendation and tradeoffs to the owner | The objective owner reviews and applies the same proposal under existing authority. Before new execution each Agent reviews its work and records `adopt-objective` for itself. No unanimity barrier or proxy adoption |

An Agent may volunteer for an uncovered part of the existing Goal. It can
claim eligible unowned work, update its plan and publish the result it now
owes through the work record. This can happen without editing a profile.
Before dropping a standing duty, identify who will cover it or obtain an
authorized release. Reject preference changes that would silently abandon
assigned work or make a producer its own independent verifier.

The team can negotiate plans directly. Commit shared work-graph amendments
only within existing policy templates and scope. Role descriptions, peer
messages and votes confer no shared objective write access. Competing offers
for one duty must check the original revision. The later writer reads the
committed change and rebases. While a proposal is pending, continue independent
authorized work and hold only actions that depend on the unresolved decision.
Recover a lost response from the original receipt. Preserve old artifacts
with their basis and require current acceptance before counting them again.
[Routing](../../../loopx/control_plane/todos/quota_selection.ts) ·
[Governed amendment](shared-goal-alignment-and-governed-amendment-v0.md) ·
[Goal contract evolution](goal-contract-evolution-v0.md) ·
[Objective adoption](../../../loopx/control_plane/goals/goal_objective.ts)

#### From one correction to a reusable method

Return to the unit mismatch. If the source labels resolve it, the researcher
can check them directly. If conversion dropped the units, return the failing
example to the engineer. Compose source verification with conversion checks
only if the source basis is also unclear. The engineer returns a corrected
version with units and period. The researcher recomputes with that version,
an independent reviewer checks sources and result, and the requester gets the
correction and remaining uncertainty. If verification fails, other periods can
proceed with this one marked unverified. The Goal stays intact and a one-time
check need not become a permanent sequential workflow.

At the next comparable decision, consult owner receipts for the previous
choice, input versions, actual use and result. Suppress an unchanged failed
or inconclusive trial. If receipts are missing across Turns, report unknown
and recover before retrying. Success warrants evaluation. Compare the original
method with checking units before conversion on held-out cases covering
consistent units, omitted units, conflicting definitions and corrected sources.
Propose reuse to the original maintainer only after repeatable benefit.
When no existing capability can supply the output, bring the failing example,
inputs, outputs, acceptance check, cost and rollback to its owner. Prefer repair
or another implementation. Propose a new capability under the following
extension contract only for an independently acceptable outcome. After release,
rediscover it through the catalog, enable under existing authority and verify
adoption in a fresh session. On regression restore the last working route and
retain the negative evidence.

### DSH integration and the capability authoring scaffold

Start with the domain judgment to reuse, then choose the delivery path. For
session diagnostics, a DSH adapter can map `session/event` to
`reliability_observer_envelope_v0`, preserving source, session, sequence and
clock. The diagnostic capability checks for gaps and interprets the result.
Executing an operation on behalf of a user uses a separate entry point. LoopX
checks the operation, permission and current binding before dispatch, then
uses the owner’s receipt to reconcile the outcome.
The existing DSH native-operation adapter calls for reconciliation after a lost
response because a retry could repeat a committed effect.
[Observation contract](../../../loopx/capabilities/reliability_diagnostics/envelope.py) · [DSH operation adapter](../../../packages/dsh-loopx-plugin/src/native-operation.ts)

| Author's outcome | Existing declaration and implementation | What a scaffold could supply |
| --- | --- | --- |
| Add a DSH event source to an existing capability | Cordis subscriptions and teardown, the domain observation schema and its validator. The capability catalog declares the npm plugin's provider. | A thin adapter and synthetic events covering duplicates, gaps and detachment while preserving host provenance. |
| Implement an existing capability through a LoopX extension | `[[implements]]` references the capability ID and protocol. The capability resolves the provider, checks permission and consumes the result. | Request and result fixtures for that protocol and a test through the actual domain entry point. [Existing implementation declaration](../../../packages/loopx-media/extension.toml) |
| Provide a distinct domain outcome with its own acceptance criteria | `[[provides]]` declares the capability. For Goal-bound invocation, reference the existing `loopx_external_domain_capability_profile_v0` with operation, effect class, permission, request and result schemas. | A runnable provider, a read-only health check and versioned contract fixtures. The domain author owns acceptance, permission mapping and interpretation of execution receipts. [Goal binding protocol](../../reference/extensions.md#goal-bound-external-capability-providers) |

Today `loopx extension init` generates a standalone Python provider, manifest,
request and response JSON Schemas and a health check. Keep one versioned schema
with its domain owner. A DSH adapter can derive types from that schema or test
its mapping against the same fixtures as the independent consumer. A DSH capability generator
remains an open design choice. Prototype one read-only reference capability
first. Feed equivalent observations through DSH and an independent entry point.
Check for the same domain judgment while preserving each source and revision.
Reject unknown schemas, stop collection when disabled and verify that host
reload cannot settle work twice. An effectful profile also needs revocation and
lost-response reconciliation cases. Extract a standard scaffold once both
authoring paths demonstrably reuse the same conformance cases.
[Existing scaffold boundary](../../reference/extensions.md#starter-and-scaffold)

### State model and schema

These are proposed contract sketches, not five mandatory new stores. Direct
activation reads existing owners and creates none of these durable records.
Materialize adoption/lifecycle state only when an explicit cross-Turn policy
cannot be derived from configuration or existing owner receipts; a plan is
needed only for the composed route. A new field must have a real consumer.

#### `capability_catalog_entry_v1`

This is a normalized reference to an existing capability declaration:

```text
capability_id, capability_revision, owner_ref, declaration_ref, declaration_digest
effective_config_ref?, readiness_ref?
```

The portfolio does not edit or persist a second catalog. Outcome, phase, schema,
authority, privacy and cost declarations are resolved from their original owners
only when selection needs them.

#### `goal_capability_adoption_v1`

```text
goal_id, adoption_id, portfolio_revision
gap_ref, capability_id, capability_revision
status = candidate | trial | adopted | degraded | retired
reason, alternatives[], expected_effects[]
effective_config_ref, effective_config_revision, config_digest
binding_ref?, binding_digest?
trial_budget?, trial_window?, authority_refs[]
owner_observation_refs[], lifecycle_receipt_refs[]
review_after, degradation_conditions[], retirement_conditions[]
created_at, updated_at
```

`gap_ref` points to an outcome or acceptance gap; it does not create a second
Todo. A transition needs an expected current revision. Omitting a field preserves
it; explicit clear semantics are defined per optional field. `binding_ref`
resolves the existing Goal binding when execution requires one; it is not a
portfolio-owned copy of provider configuration. Binding readiness/status is a
read-time owner join. An enabled direct capability may have no adoption record;
inspection reports `adoption_status=null`, not a fabricated `adopted` transition.
The read model separates effective enablement, execution mode
(`disabled | direct | composed`) and optional adoption status, with provenance.

#### `capability_composition_plan_v1`

```text
goal_id, todo_id?, turn_id?, composition_id, portfolio_revision?
gap_refs[], nodes[], edges[], selected_at, expires_at
node: capability/provider/connector/worker/reducer reference,
      phase, input/output schema, exact revision, budget,
      required authority, required read/write scope,
      disposition, reason
```

`composition_id` is a canonical digest of all normalized decision-relevant
fields. The graph must be acyclic. Each considered candidate receives `selected`,
`skipped`, `unavailable` or `incompatible` with a reason. A plan is guidance,
not execution authority.

#### `capability_owner_receipt_observation_v1`

```text
observation_id, composition_id?, node_id?, phase
goal/todo/turn identity
owner_kind, owner_revision
owner_receipt_ref, owner_receipt_digest
observed_at, owner_receipt_status
lineage_digest, review_trigger, next_lifecycle_proposal
```

This is a read-only index over an immutable receipt from the capability,
provider, delegation, Decision Context, external-evidence or outcome owner. It
must not copy provider/model/connector revisions, coverage, source families,
cost, failure details, parent disposition, decision effects or utility. Those
facts remain authoritative only in the referenced owner record.

An owner correction, revocation or retirement creates or selects a new owner
receipt according to that owner's protocol. The portfolio observes the new
reference and marks the old observation superseded at read time; it never
rewrites the owner fact. If owner readback conflicts with the index, the owner
wins and a portfolio lifecycle transition cannot consume the stale observation.

Each successful portfolio mutation returns a
`capability_lifecycle_transition_receipt_v1` containing only the adoption id,
operation id, expected and committed portfolio revisions, previous and next
adoption status, reason, optional composition id, owner-observation references and next
review trigger. `adopted` means the Goal's capability-adoption policy selected
the capability. It never means evidence was admitted, an outcome succeeded or
new authority was granted.

Two examples preserve the boundary:

- **External evidence.** The external-evidence owner alone records provider
  execution observation, parent admission, coverage and retirement. If that
  owner corrects or retires a receipt, the portfolio follows the superseding
  owner reference and may propose `degraded`; it does not retain a competing
  coverage or admission fact.
- **Non-evidence capability.** A delegation owner records worker route and
  result receipts, while the relevant evaluation owner records outcome quality.
  The portfolio references those receipts when reviewing adoption; it does not
  translate them into generic `admitted`, `refuted` or `decision_effects` facts.

### Command and event lifecycle

```text
Existing Goal enablement read back → capability-owned applicability check
  ├─ independent work → native hook/direct route
  └─ material dependency/tradeoff → bounded plan → existing execution owners
Both routes → owner result/readback
  → only if cross-Turn policy is needed: adoption/lifecycle transition
```

Discovery/trial is for a missing method or uncertain selection, not a mandatory
entry gate for already enabled work. Composed delegation freezes its route at
`before_delegate` and observes owner receipts at `after_delegate_result`;
non-delegated work keeps its native execution and result boundary.

The mutation identity is `(goal_id, adoption_id, expected_revision,
operation_id)`. Replay with the same intent returns the original receipt;
identity drift fails closed. Provider/config revision drift invalidates the
plan. Lost responses reconcile through receipt readback before retry.

If a portfolio cannot be read, planning continues without portfolio guidance
and reports Portfolio availability as unknown; it does not invent an evidence
coverage fact. If a Todo explicitly requires the missing capability, normal capability admission blocks that Todo; the portfolio does
not weaken it.

### Connector qualification profile

Connector qualification belongs to `external-evidence-research`, consuming its
existing plan/receipt/admission/retirement references. The following is a proposed
connector-owner profile, not the evidence-retirement state machine shipped by
#4813 and not Portfolio adoption vocabulary:

```text
external-research discovery
  → connector candidate
  → bounded trial
  → parent qualification
  → active
  → degraded | retired
```

A connector descriptor adds source family, supported operations, coverage
domain, publication/observation-time semantics, rights, cost, failure and
fallback declarations. A call receipt binds the exact plan/provider revision,
source references, coverage interval, freshness, rights snapshot, cost,
latency, failure and output digest. Registration and readiness remain
inventory facts. Parent qualification remains distinct from finance evidence
eligibility or another domain's admission.

Portfolio `adopted` describes selection policy only. Connector `active`, if
supported by that qualification owner, is a separately labeled owner-joined fact.
For example, `adoption_status=adopted` and `connector_qualification.status=active`
can coexist with different owner refs; neither maps to the other. An adopted
entry can reference a degraded connector, and an active connector need not have
any Portfolio adoption. Until the connector owner supplies that typed fact,
qualification is unknown; registry readiness or evidence admission cannot mint it.
Installation,
enablement, doctor status, provider revision and rollback continue to come from
the extension runtime and existing Goal binding. Disable, uninstall, doctor
failure or binding revision drift makes the composition stale; the portfolio
must not silently resolve a replacement provider.

### Runtime injection

- **`before_plan`:** read enabled applicable capabilities; emit no Portfolio
  contribution for independent direct work. For composed work, project only the
  current gap, selected dependencies and stale/unavailable nodes.
- **`before_delegate`:** freeze worker/connector/provider revisions, budget,
  schemas, authority references and composition digest. Domain capabilities
  describe the question and acceptance criteria; the generic delegation owner
  controls capacity, route and result receipts.
- **`after_delegate_result`:** index typed owner-receipt references and propose
  a portfolio lifecycle review. Cost, coverage, failure, admission, decision
  effect and utility remain in their owning receipts. Raw worker prose is not
  an adoption or lifecycle receipt.

These phases apply when their corresponding lifecycle event exists. They do
not force delegation or a governed Turn for a bound read-only call. Existing
turn-start/post-writeback hooks and pending-intent execution retain their owners;
Portfolio neither duplicates dispatch nor journals an effect twice.

An optional Turn-start summary contains only a relevant composition reference,
stale/unavailable dependencies and next review trigger. Direct work adds no
Portfolio prompt section. Full catalog/history and owner joins stay behind
on-demand inspect. Cache bounded declarations by their existing revision;
configuration/provider/receipt drift invalidates only affected entries.

### Bounded improvement-intent feedback slice

The existing `goal_capability_organization` provider consumes optional declared
trial feedback through `before_plan`. Its proposal digest binds Goal/Agent/Todo,
gap, candidate revision and original configuration/effect/rollback references.
When matching `failed` or `no_evidence` feedback is supplied, advice must not
suggest that unchanged trial again. Omitted feedback preserves legacy behavior;
this optional consumer cannot enforce a persistent retry prohibition.
Success requests original-owner review; changed inputs make prior feedback stale.
Independent candidates and enabled direct routes remain available; optional
feedback failure stays isolated. The [capability contract](../../../loopx/capabilities/goal_capability_organization/README.md)
defines the bounded wire format and identity semantics.

This backend slice adds no authentication, adoption store, installer, composition
language or authority, and does not fulfill the portfolio lifecycle or connector
milestones. Qualification, useful effects, transfer and total development/evaluation
cost require separate evidence; deterministic tests are not an adoption decision.

Route a proposed improvement to the owner of the change. A new preference for
which method this Goal selects belongs to its adoption policy. When the same
judgment fails across tasks, retain the affected decisions and source revisions
so the capability owner can propose a reversible rule or implementation change.
Propose a new capability when a caller needs a distinct outcome that can be
accepted independently. M4 evaluates the change on held-out cases and records gains,
regressions and full costs. The original owner decides release or rollback.
[Current trial advice](../../../loopx/control_plane/capabilities/goal_capability_organization.ts)

### Long-running responsibility, disclosure and memory evolution

**Decision:** unify when context is disclosed and how an update is verified,
not all storage behind a universal memory database. A durable Agent is a
Goal-scoped identity with responsibilities and recoverable work, not an
infinitely growing host transcript. Managed Codex workers and short-lived
native subagents remain different execution modes; neither gains authority
from a memory entry or functional role.

The following integration is planned; existing owners are not a claim that the
whole journey already works:

| Layer | Existing owner and disclosure boundary | Update and invalidation |
| --- | --- | --- |
| Responsibility and constraints | Goal vision/direction, registered Agent profile and actual grants; small references at planning/resume | Owner-authorized configuration retains its revision; profile is advisory and does not grant permissions |
| Working continuity | Todo, checkpoint, collaboration request/result, explicit continuation; load selected work and unresolved corrections at resume | Re-read task/acceptance/source state; consume a handoff explicitly, never infer acceptance from delivery |
| Facts and episodic evidence | Material/source registry, Explore, Decision Context and Turn Recall; retrieve for the concrete question and evidence gap | Preserve source, known-at time, subject, scope, revision and correction/supersession references; uncertain time remains unknown |
| Reusable lessons and methods | Reward Memory candidate/review/recall/application; skill or capability owner for procedures | Review a scoped lesson, verify write and destination recall; only validated procedure changes become a versioned PR/configuration proposal |

Progressive disclosure is a read policy, not the storage format. Planning gets
bounded responsibility/working references; task-specific retrieval gets only
relevant evidence/lessons; full source is fetched on demand. Do not inject the
entire capability catalog, transcript or all financial/research memories at
every `before_plan`. A negative search result is scoped to the query and source,
not proof that an asset or capability does not exist. Missing/expired/unreadable
context is explicit; ordinary independent work can continue unless its own
required evidence or authority is missing.

Memory updates follow the existing owner's path:

1. A material correction or outcome references the exact source and affected
   work/capability revision; conversational intent is not a completed write.
2. Separate a current fact correction from a reusable lesson. Correct the
   original state through its owner; submit only decision-relevant learning to
   the existing candidate/review seam. Do not overwrite history with a summary.
3. Preserve conflict, scope, provenance, replacement/expiry and deletion policy.
   A provider's asynchronous acceptance is not completion: verify the write,
   read back the exact item, then test destination recall at a fresh boundary.
4. Apply a recalled lesson explicitly to a decision. Record use separately from
   task outcome and utility. Usage count or a model's self-rating is not effect.
5. Repeated, transferable evidence may propose a skill/configuration/capability
   change. Validate against held-out failures and a same-workload baseline;
   route through existing review, version and rollback owners. No self-issued
   authority, silent installation, or universal rule from one successful task.

Capability **composition** uses these scoped inputs to fill an acceptance gap:
prefer a direct call; add only necessary dependencies. Capability **evolution**
uses reviewed outcome evidence to change a version or adoption policy. Facts,
temporary work state, lessons and executable procedures must not be collapsed
into one “memory updated” claim. The proposed Portfolio references owner
receipts; it does not reproduce the learning database or outcome state machine.

OpenViking is an optional context provider behind existing Reward Memory or
Decision Context bindings. Do not make it the Goal/Todo store or an install-time
dependency. Local source-backed recall and existing continuation must remain
usable without it. Hermes and LingTai are design references, not additional
required runtimes. New adapters are justified by a measured retrieval/update
gap, not by the number of integrations offered.

### Product path and first delivery boundary

Start with the user's Goal and the registered Agent's job, not a choice among
memory frameworks. Reuse the existing Goal settings/capability editor, request
timeline, artifact/detail drawer and Lark return path. Normal conversation shows
what changed, the result, and any necessary decision. On-demand details show
which source/version was used, why it applies, what changed and how to correct
or retire it. Silence unchanged background state. A memory service outage must
not be represented as forgetting the Goal or losing execution authority.

The first implementation is the read-only M0 **inspection slice**:
`capability inspect --goal-id ... [--agent-id ... --phase ...]`. It reuses the
Dashboard configuration projection and the existing TS coordinator-context
owner. No new state, lifecycle reducer, enablement switch, provider or automatic
hook is introduced. Reads report coverage and independent-read consistency;
configuration, projected guidance, native readiness, execution, adoption and
utility remain distinct. It does **not** ship all M0 automatic participation or
M1–M5. No additional frontend control is needed for this slice: the existing
settings editor already owns these configurations and their readback. Live
memory/usage/correction controls and Lark evidence returns remain delivery work,
not acceptance supplied by CLI tests.

The explicit Agent preference slice now implements a narrow part of the
correction journey: the existing `semantic-preference` capability owns a
TS lifecycle backed by the shared transactional storage implementation in an
isolated private context namespace. Current explicit preferences have stable
subjects, source references, revisions and retirement/expiry; CLI quota and
native Turn entry points disclose an exact current read. This is not a universal
memory database, an authorization grant or proof of learned-experience utility.
See [operation and boundaries](../../../loopx/capabilities/semantic_preference/README.md#explicit-agent-preferences).
Remaining acceptance includes authenticated external-message ingestion,
Dashboard/Lark inspection, cross-host migration, memory-service provider
qualification (including OpenViking, beyond interchangeable storage drivers),
and measured decision utility
for episodic recall. Reuse the existing semantic-preference extension lifecycle:
project-scoped recall is already available, while explicit Goal/Agent correction,
retirement and provider cutover need their own real-service readback. A top-k
recall response does not qualify as a complete current preference view; service
outages or delayed indexing must not resurrect revoked advice. The
[memory-service acceptance boundary](../../../loopx/capabilities/semantic_preference/README.md#memory-service-providers-and-the-next-integration-boundary)
defines the next independent slice. Do not count this slice as completion of all M0–M5.

Next, qualify one **correction → fresh-session decision** journey before adding
a composition planner: persist an authorized correction, show the affected
source and superseded assertion, resume a different session, retrieve the
correct version, apply it and return evidence to the original request. Test both
an engineering and a research question; no host-session-file copying. The
current continuation and Decision Context contracts own the work; missing
provenance/update fields belong to their owners, not a new continuity store.

The optional [query-ready Reward Memory caller](../../reference/reward-memory-decision-consumption.md)
provides a bounded prerequisite: TS admission/completion, existing Python
provider/applier adaptation, context delivery distinct from semantic assessment,
and exact caller-retained replay. It does not complete the fresh-session journey,
automatically compose capabilities, or establish memory utility; those remain
subject to real caller and held-out outcome qualification.

可选的 query-ready Reward Memory 调用方提供有界前置切片：TS 准入/完成、原
Python provider/applier 适配、上下文交付与语义判断分开、调用方保留的精确复用。
它不宣称已完成跨会话纠正、自动组合或记忆效果；真实调用和留出结果仍须验收。

## 6. Alternatives and design choices

### Domain skills organize capabilities

This is useful for early experiments but loses adoption history across Agents,
duplicates runtime discovery and makes each domain implement failure and
authority rules. Domain capabilities will keep domain semantics and acceptance
criteria, while the portfolio owns generic organization.

### Connector registry becomes the quality authority

Rejected. A registry is inventory and telemetry. Source quality and parent
admission require exact call evidence, time, coverage, rights and domain rules.

### Decision Context owns capability planning

Rejected. Decision Context assembles decision evidence; it must not become a
configuration, provider or authorization owner.

### Mandatory portfolio adoption and a universal planner

Rejected. Existing enablement already answers whether a capability participates.
Requiring another switch, trial, adoption record or graph for independent work
creates a second gate and unnecessary tokens, writes and failure dependencies.
The direct path remains primary; composition is a demand-driven capability
policy, not a Kernel prerequisite for every Goal or Turn.

### Fully automatic self-installation

Rejected for v0. It collapses recommendation, configuration and authority. The
portfolio may propose installation or enablement through existing governed
owners, but cannot perform it implicitly.

## 7. Safety, privacy, and compatibility

- Automatic activation is an integration obligation; composition ranking is
  advice. Existing admission, required validation and authority remain enforced.
  Portfolio stores no secrets or raw private payloads.
- Public projections redact private source, account and paid-data details. They
  may join authorized, bounded coverage or failure fields from owner
  projections at read time, but the portfolio does not persist another copy.
- A readiness observation cannot become a durable grant. Existing authority
  scope and protected-effect confirmation remain authoritative.
- Mixed-version readers preserve unknown fields and reject unsupported semantic
  narrowing. Revision mismatch is visible and blocks reuse.
- A connector with expired rights, stale revision or ambiguous execution moves
  to unknown/degraded; it is never silently active.
- Source-family deduplication prevents multiple wrappers or workers from being
  counted as independent evidence.
- A feature-off installation retains the existing planning, delegation and
  evidence paths.

## 8. Migration and rollback

M0 first qualifies automatic direct participation and read-only inspection over
existing owners. Unconfigured/disabled capabilities retain their defaults;
enabled capabilities need no new Portfolio opt-in or bulk adoption migration.
Adding this integration must preserve each owner's explicit automation settings.
A connector becomes qualified only through its own exact-revision evidence.

Rollout proceeds Goal by Goal using existing capability configuration controls.
Before any durable Portfolio mutation, preflight verifies its typed owner,
authority provider and references. M0 ships without a new storage dependency;
M2 adds state only for irreducible policy. Rollback removes Portfolio planning
and writes while retaining receipts for read-only audit and preserving enabled
native routes. To stop a capability itself, disable it through its original
configuration/binding owner. No destructive registry migration is part of v0.

## 9. Validation and acceptance

For the Section 5 journey, replay the same frozen tasks on managed Turn and
attached quota with the same model, budget and effective permissions. Compare
the current route, action guidance alone and guidance plus bounded discovery.
Give fresh Agents only the request. Include the unit discrepancy and an
unrelated code review, with known direct solutions, genuinely missing methods
and cases where staying the course is correct. Independent reviewers label
which checks require another method before the trial. Report by host and task
how many eligible gaps were missed, how often advice interrupted adequate work,
and how many corrections survived a session change. Retain every failure,
abstention and unknown. Track opportunities, delivery, use, changed decisions
and independently accepted results separately through existing receipts.
Promote only for better accepted results at comparable full cost or equal
results at lower cost or human effort. Require zero authority violations
in either case. Freeze a discovery allowance per Goal and gap revision.
Concurrent Agents share that allowance. A retry, a different session or
another candidate cannot reset it. If remaining usage cannot be established,
defer automatic trials and keep independent work available.

| Claim | Test or evidence | Required result | Boundary / exclusions |
| --- | --- | --- | --- |
| Gaps are discriminated | Same replan with only an open requirement, then with an evidenced method limitation, then a stale reference | Continue, offer a scoped action, then recover the source. No extra wake or spend | Verify both host deliveries including compacted detail |
| Duties stay covered | Competing handoffs, refusal and an in-flight objective revision | At most one current writer. Retain or expose outstanding duty, settle original Turn once and require own adoption before new execution | Include a failed proxy adoption and a rejected self-expansion |
| Improvement survives restart | Lose a trial response, restart, then change the provider revision | Recover original receipt, suppress unchanged failure, reassess changed basis and preserve rollback | No utility inference from successful execution |
| Enabled means usable automatically | enable through existing Goal editor/CLI, then a fresh supported Agent session without Portfolio command or adoption | applicable native hook/route runs and returns owner readback; no second opt-in | required authority and explicit manual-only settings remain enforced |
| Small work stays small | zero, one, two independent capabilities, then one real dependency | direct cases add zero Portfolio model/provider calls, DAGs or durable writes; dependency produces only needed plan | ordinary owner execution cost remains visible |
| Off/failure parity | compare same base/head workload on CLI, managed Turn, context and post-writeback paths; inject Portfolio failure | unchanged native decisions/effects; no duplicated dispatch or new gate | an actual required-capability failure still blocks through its owner |
| State vocabularies keep their owners | adoption `adopted` + connector `active`, then connector degradation and no-adoption cases | separately labeled refs/statuses; no automatic mapping or fabricated adoption | connector qualification profile is not yet shipped |
| Core stays generic | caller/import audit plus unrelated capability execution | policy is capability-owned; no Portfolio branches in Todo/quota/scheduler rules | existing generic admission still applies |
| Portfolio does not grant authority | mutation and adversarial fixtures | requested scope expansion rejected; no grant written | does not qualify each external provider |
| Plan binds exact semantics | mutate gap, config, provider, route, budget and graph fields | digest mismatch fails closed | does not prove live execution |
| Replay is idempotent | lost-response and concurrent retry fixtures | one transition and one receipt | provider side effects remain provider-owned |
| Failure preserves useful work | portfolio/provider unavailable fixture | native route continues with Portfolio availability unknown; hard requirement blocks only that Todo | no availability SLO |
| Connector lifecycle is auditable | discovery→trial→qualification→degrade→retire fixture | every transition has exact revision and typed reason | domain eligibility tested separately |
| Provider binding keeps one owner | existing Goal binding preview/apply/readback plus disable/upgrade/rollback fixtures | portfolio references the exact binding and becomes stale on drift; it writes no parallel binding | extension runtime still proves provider readiness |
| Self-discovery is useful | fresh finance and non-finance Agents receive the same Goal only | both select a minimal defensible composition or explain empty selection | two cases do not prove universal uplift |
| Composition improves outcomes | frozen baseline versus portfolio-assisted trials | better first useful action, coverage or decision quality within declared cost; failures retained | no automatic production promotion |
| Domain judgment survives a session change | Resume held-out open PRs in fresh sessions with the same model and budget. Both groups have passing CI and `CHANGES_REQUESTED`. One has a repair commit newer than the review and a complete read showing all threads resolved. The other has outstanding feedback. | Wait for re-review in the first group and propose follow-up repairs in the second. Compare unnecessary rework and missed repairs against the prior policy, with denominators and run cost for both groups. | [Existing branch tests](../../../tests/capabilities/test_issue_fix_pr_lifecycle_review_response.py) supply the expected decisions. Cross-task benefit needs independent measurement. |
| Independent consumers share one outcome | Project a fix into Explore and a report, fail report delivery and retry in a fresh session | Resume only the failed delivery, keep the Explore finding idempotent and the completed fix closed | Read back the source and both consumers independently |
| Three hooks agree | before-plan/delegate/result contract tests | same composition identity and exact route/result lineage | raw model quality excluded |
| Owner truth is not duplicated | correct and retire one external-evidence receipt and one non-evidence outcome receipt | portfolio follows immutable superseding refs; no copied admission/effect fact survives | each owner still validates its own semantics |
| Product surfaces agree | existing Goal settings preview/apply/readback in CLI, packaged frontend and Lark; new-session, stale, reconnect and repeated-action cases | same effective enablement, direct/composed mode, optional adoption status and owner refs; no second activation control | release each enabled entry point only with its usable readback; owner facts retain provenance |
| Domain boundaries hold | finance and another domain fixtures | Core remains domain-neutral; domain admission remains independent | no trading authorization |

Measure time to first useful action, evidence coverage, stale/duplicate-source
errors, manual intervention, token/monetary cost, decision changes and accepted
outcomes. Number of installed capabilities, calls or generated words is not a
success metric.

## 10. Operational contract

Operators can inspect effective enablement, direct/composed mode, optional
portfolio revision, adopted/trial/degraded
adoptions, exact config/provider revisions, owner-receipt references and next
review triggers. Authorized views may join current failures, cost and coverage
from their owners without persisting them in the portfolio. Alerts are
event-driven for revision drift, rights expiry, repeated failure, budget
exhaustion or a required capability becoming unavailable; routine successful
calls do not create noise.

Reuse the existing capability configuration editor and Goal settings entry.
Show effective behavior and actionable failures first; composition details and
owner receipts are on demand. Do not add an empty Portfolio panel, an adoption
wizard or a second enable button. Lark uses the same configuration/read model.

Capacity is bounded per Goal and relevant event. Candidate enumeration is
paginated on demand and prompt projection is size-limited. Measure same-workload
base/head latency, tokens, reads, writes and calls for off/direct/composed paths.
Off/direct add no Portfolio model or provider calls, durable writes or prompt
section. Any local projection overhead must fit an explicitly measured budget;
M0 records that budget using the repository budget-decision guide. No universal
SLO or performance win is claimed by this proposal. Failure classes distinguish
unavailable, incompatible, unauthorized, stale, rights-expired, budget-exhausted,
provider-failed and result-unqualified. Backup and recovery follow the selected
Goal authority provider; raw provider artifacts follow their original owners.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| M0 · Automatic direct path and inspect | Resolve existing enablement, dispatch supported native hooks and expose shared readback; no new Portfolio store | existing config, hooks, admission and UI owners identified | zero/one/independent-capability cases; no second opt-in; off/failure parity and measured overhead; affected CLI/frontend/Lark journeys | remove integration; existing capability routes/config remain |
| M1 · External evidence and connector trial | Reuse merged #4813 evidence lifecycle; add only missing connector-owner qualification | real connector caller and exact-plan/provider boundary | one real host method and one connector trial with partial/failure receipts; no fabricated connector status | retain inventory/evidence; disable qualification writes |
| M2 · Optional durable adoption | candidate/trial/adopted/degraded/retired reducer and receipts only for irreducible cross-Turn policy | concrete caller needs policy beyond existing config/owner receipts; Goal authority provider selected | replay, concurrency, drift, recovery and no-adoption direct path | disable writer; retain read-only receipts |
| M3 · Demand-driven composition | Small dependency closure through existing planning/delegation/result hooks | M0; M2 only when durable policy needed; M1 only for connector qualification | direct→composed→direct, no-hint finance/non-finance trials, owner correction and same-workload overhead | remove planning; native hooks continue |
| M4 · Effect qualification | external-only, connector-only and hybrid trials; owner-backed review and retirement proposals | frozen metrics, budget and stop rules | retained denominators show benefit or explicit no-uplift without copied effect truth | revert Portfolio selection through its typed owner |
| M5 · Cross-surface consolidation | Common inspect/detail/recovery across CLI, packaged frontend and Lark | shared projection and preceding verticals available | cross-session, stale, reconnect and repeated-action acceptance for the combined journey | hide optional detail/mutation controls; native readback remains |

M0 is a useful outcome on its own and does not wait for connector qualification,
a new authority store or the complete M2–M5 design. Each milestone includes the
entry points it changes; M5 cannot defer a required M0/M2/M3 settings companion.
#4813 is merged evidence infrastructure, not proof of the Portfolio or live
connector qualification. The overall-roadmap owner tracks S8 ordering; canonical
Todos track implementation. The M0 inspection path and bounded advice are
available. The following integration work remains proposed.

### Integration sequence after the inspection slice

1. **M0 remainder / continuity pilot.** Start with a read-only choice at an
   existing planning decision. Carry one evidenced gap through both hosts to
   an enabled operation or justified continuation. Verify correction on resume,
   off parity, bounded context and cross-Goal isolation. Show the result and
   remaining decision in CLI, packaged Workbench and Lark. Keep supporting
   evidence behind the original request and settings readback. Remove the
   optional guidance to roll back. Defer new profile writes and automatic
   trials until their owners can enforce delegation and recover trial usage
   across retries and concurrent Agents within the declared budget.
2. **M1 + M3:** use external evidence plus one connector only when the same
   question needs both. Bind selection to existing responsibilities/context and
   receipt references. Test direct→composed→direct, partial failure, conflicting
   evidence, unavailable worker and return-to-requester. Do not require M2.
3. **M4 before autonomous evolution:** frozen cases, baseline, negative examples,
   correction retention, duplicate/stale-use errors, useful retrieval precision,
   cost/latency and actual decision changes. Then propose one reversible method
   change. “No uplift” is a valid result; keep denominators and failures.
4. **M2 only if necessary, then M5 consolidation:** persist irreducible adoption
   policy only after the caller cannot express it using existing configuration
   and receipts. Publish ready-to-use presets only for journeys proven in two
   domains; installation/configuration preview, source permission, off/uninstall,
   degraded fallback and recovery must work from the existing surfaces.

This order integrates S1/S3 continuity, S6 memory, S8 composition and S11
evaluation in the overall roadmap; it is not a second scheduler or roadmap.
Before implementation, reconcile active continuity, checkpoint, Decision Context
freshness and utility-attribution PRs. Reuse their owners and do not duplicate
their writers. The inspection slice has no dependency on an unmerged PR.

## 12. Open decisions

1. **Portfolio storage profile.** Owner: shared-authority and capability
   maintainers. Recommendation: use the configured Goal authority provider for
   adoption records, reuse existing Goal external-capability bindings for
   runtime enablement, and keep large receipts/artifacts with their owners. Do
   not create a portfolio-specific provider binding. Decide only when M2 has a
   concrete durable-policy caller; M0/direct use needs no new storage.
2. **Cross-capability comparison.** Owner: capability maintainers.
   Recommendation: compare only within a named Goal gap and report multiple
   dimensions; do not create one global score. Validate in M3/M4.
3. **Automatic degradation threshold.** Owner: capability plus domain owner.
   Recommendation: automatic proposal, explicit typed policy to apply; never
   infer retirement from low call count alone. Decide before M4.
4. **Installation proposal UX.** Owner: product and extension maintainers.
   Recommendation: show governed repair/install proposals only after M3 proves
   selection value. It is outside v0 execution authority.
5. **Which DSH integration layer merits standardization?** DSH adapter,
   capability and extension maintainers should compare a documented example,
   shared conformance fixtures and a generator using the Section 5 reference
   implementation proposal. Record what a second author must handwrite, where
   schema copies would diverge and who can verify that the current binding is
   executable. Ship the smallest option that removes observed duplicate work.
   A universal schema or SDK remains a decision for this comparison.

---

## Appendix A: Execution ledger (non-normative)

### 2026-09-21 — research and contract synthesis

- **Baseline:** `0ef7ebd749ec97a698a8fc7f2a29844dd368689b`; PR #4813 inspected at
  `491c0bf3ccd4804091d7611bd85d73f5f466fdd9`.
- **Delivered:** RFC contract only.
- **Evidence:** repository audit of catalog, connector registry, capability
  admission/memory, Agent-context hooks, Decision Context, Explore, reward
  memory and external-evidence proposal; one finance connector inventory/use
  dogfood informed the lifecycle but is not public qualification evidence.
- **Known gaps:** no canonical portfolio reducer, frontend/Lark projection or
  two-domain effect trial.
- **Effect on normative design:** initial proposal.

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Normative sections changed |
| --- | --- | --- | --- | --- |
| 2026-09-21 | Initial proposal; no approval inferred | pending maintainer review | domain-only organization, registry-as-quality-owner, Decision Context owner | all |
| 2026-09-21 | Narrow generic use/effect state to owner-receipt observations and portfolio-only lifecycle receipts | maintainer review request on exact head `1a6b15c6` | duplicate generic effect/admission authority | Sections 1, 3, 5, 7, 9–11 |
| 2026-09-21 | Existing Goal enablement activates supported behavior; direct-first, composition on demand; adoption and connector qualification retain separate vocabularies | revised proposal pending exact-head review | second opt-in, mandatory DAG/adoption, Kernel-owned selection | Sections 1–12 |

## Appendix C: Evidence registry

| Evidence id | Claim | Baseline / environment | Artifact or command | Result | Privacy / validity boundary |
| --- | --- | --- | --- | --- | --- |
| E1 | Three generic hook phases exist | implementation baseline | `agent_context` and subagent-context tests/source | inspected | static inspection, not live uplift |
| E2 | Registry is inventory/telemetry rather than qualification | implementation baseline | connector-registry schema and CLI | inspected | no exhaustive provider audit |
| E3 | External-evidence typed lifecycle is a merged prerequisite | current implementation baseline | `external_research/README.md`, typed external-evidence owner and CLI | merged via #4813; source inspected | not connector qualification or live-provider evidence |
| E4 | Durable Goal binding already owns exact provider operation/revision/profile selection | implementation baseline | extension reference and capability-admission source | inspected | read-only binding contract; does not prove provider execution |
| E5 | Automatic participation and settings should reuse existing owners | current implementation baseline | `agent_context.ts`, `capability_hooks.ts`, periodic-report/reward-memory hooks, configuration editor and Goal settings | source inspected | general Portfolio activation and measured overhead remain unimplemented |

### 2026-09-26 — comparative evidence (source inspection, not live qualification)

- [LingTai kernel molting implementation](https://github.com/Lingtai-AI/lingtai-kernel/blob/5c65c3f9860de0addc0d2bb10d91b7d80a55930c/src/lingtai/tools/context/_molt.py):
  resume notification and explicit acknowledgement around context replacement.
  Transfer the recovery discipline, not character prose as execution authority.
- [Hermes memory documentation](https://github.com/NousResearch/hermes-agent/blob/v2026.9.24/website/docs/user-guide/features/memory.md)
  and [skill ledger](https://github.com/NousResearch/hermes-agent/blob/v2026.9.24/tools/skill_ledger.py):
  bounded session-start memory, on-demand history, versioned mutation evidence.
  A frozen snapshot also explains why a long-lived session may miss updates;
  LoopX should validate a new planning/resume boundary, not merely persistence.
- [OpenViking session lifecycle](https://github.com/volcengine/OpenViking/blob/v0.4.21/docs/en/concepts/08-session.md):
  synchronous archive and asynchronous extraction with change lineage. Reuse
  provider task/readback evidence; an accepted extraction is not usable memory.
- [Muse's product design](https://introducing.muse.ai/) and
  [Grok Bot's product design](https://x.ai/news/designing-grok-bot): vendor-stated
  persistent work, relevant notifications, and progressive detail in a primary
  conversation. These support a product hypothesis, not claims about internal
  implementation, reliability, or outcome uplift. No live accounts were tested.

The proposed LoopX decisions above are inferences from source inspection and
existing local owner boundaries, not reproduced benchmark results. Public
examples must not contain private conversations, account data or raw corpora.

## Appendix D: Rejected or superseded alternatives

The alternatives in Section 6 remain rejected until evidence shows they can
preserve the invariants with less state and equal product clarity.

## Appendix E: Incident and review lessons

- A capability being installed or a worker route being projected did not prove
  that a real call could execute. Exact authority/readiness readback belongs in
  each composition plan.
- Successful persistence or exact memory readback did not prove that an
  experience changed future behavior. Use and effect qualification remain
  separate.
- A portfolio that copies coverage, admission or decision effects would create
  a second truth that can outlive an owner correction. Portfolio state therefore
  records only its own adoption lifecycle and immutable references to owner
  receipts.
