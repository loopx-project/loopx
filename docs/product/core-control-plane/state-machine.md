# State Machines

LoopX does not have one giant state machine. It has a small set of
cooperating machines that are projected from the same canonical state bodies:
registry entries, active state, todo metadata, run history, quota events,
operator gates, scheduler acknowledgements, and projection sinks.

It is a
public-safe map over the current repository contracts, especially:

- [`state-definitions.md`](state-definitions.md) for source state bodies and
  derived runtime names;
- [`interaction-catalog.md`](interaction-catalog.md) for reusable interaction
  patterns;
- [`loopx/control_plane/todos/contract.py`](https://github.com/loopx-project/loopx/blob/main/loopx/control_plane/todos/contract.py) for todo status,
  task class, decision scope, resume, claim, and monitor metadata fields;
- [`loopx/quota.py`](https://github.com/loopx-project/loopx/blob/main/loopx/quota.py) for `quota should-run`, runtime
  states, `effective_action`, `interaction_contract`, spend, and monitor poll
  contracts;
- [`loopx/control_plane/scheduler/scheduler_hint.py`](https://github.com/loopx-project/loopx/blob/main/loopx/control_plane/scheduler/scheduler_hint.py)
  for cadence/backoff/reset-token behavior;
- [`goal_vision_replan_contract_v0`](../../reference/protocols/goal-vision-replan-contract-v0.md)
  for bounded per-agent vision, replan transitions, and goal-route projection;
- cross-agent handoff gate states in
  [`loopx/control_plane/todos/handoff_gate.py`](https://github.com/loopx-project/loopx/blob/main/loopx/control_plane/todos/handoff_gate.py);
- [`loopx/project_map.py`](https://github.com/loopx-project/loopx/blob/main/loopx/project_map.py) and
  [`loopx/bootstrap.py`](https://github.com/loopx-project/loopx/blob/main/loopx/bootstrap.py) for project registration,
  read-only-map opt-in, global sync, and host-loop activation.

## Composition Contract

The diagrams below are explanatory views over cooperating owners, not one
executable global state enum. A transition in one machine is input evidence to
another only through its declared command, observation or receipt boundary.
Keep domain state, derived decisions, settlement phase and projection conditions
separate as defined in [the taxonomy](state-definitions.md#state-taxonomy-and-ownership).

A pure decision selects a legal transition from explicit facts; the owning
authority still revalidates current scope and commits it. Completing a Todo,
settling a Turn and delivering its result have different commit points. A lost
response or delayed display must not repeat an already committed effect.

For changes crossing these machines, use the
[Verify Tree and semantic state verification contract](../../architecture/rfcs/verify-tree-v0.md):
name the user outcome, causal receipts, safety invariants, conditional progress
assumptions, fault sequences and affected real entrypoints. Preserve independent
user and agent channels: a scoped user gate can coexist with runnable unrelated
work.

The [Verify Tree architecture](../../architecture/rfcs/verify-tree-v0.md#verify-tree-for-semantic-transitions)
records the user outcome, required behavior, deciding evidence, and replayable
counterexamples together across task execution, verifier evolution, and
subtractive refactoring. Use types for legal representations, model checking
for relevant event orderings, and small proofs for stable pure rules. Affected
entrypoints qualify the implementation through independent readback. The
[PR review and context-folding branches](../../architecture/rfcs/verify-tree-v0.md#self-hosting-branches-and-transfer)
show how usable local evidence can coexist with an unavailable aggregate result.

### Example: Turn recovery and the next Todo

A Turn can have a committed debit while the next Todo is still awaiting
publication. After a restart, look up the original effect using its operation
identity. Recover the committed receipt, retry an authoritatively absent effect
under current authority, or keep an unknown result pending. The scheduler
evaluates the next Todo from its current owner, dependencies, and gates. A later
assignment, deferral, or lease change may invalidate earlier readiness evidence.
Result delivery and receiver adoption have their own evidence.

The [Verify Tree example](../../architecture/rfcs/verify-tree-v0.md#verify-tree-for-semantic-transitions)
connects these transitions to behavior checks, the recovery model, and replay
evidence. A local performance result belongs alongside the behavior it measures.
Use production replay to qualify behavior and matched end-to-end measurement
to substantiate cost claims.

## How The Machines Compose

```mermaid
flowchart LR
  Registry["Registry / active state"] --> Todo["Todo lifecycle"]
  Todo --> Quota["Quota runtime"]
  Gate["Gate scope"] --> Quota
  Owner["Owner route / handoff"] --> Quota
  Evidence["Evidence / rollout"] --> Todo
  Quota --> Scheduler["Scheduler / heartbeat"]
  Quota --> Vision["Agent vision / replan"]
  Vision --> Todo
  Quota --> Projection["Projection sinks"]
  Projection --> WriteAPI["LoopX write APIs"]
  WriteAPI --> Registry
  Onboard["Agent onboarding"] --> Registry
```

The top-level loop is simple:

1. Resolve registry and active state.
2. Project todos, gates, evidence, and current agent identity.
3. Ask `quota should-run`.
4. Either run exactly one bounded segment, ask a concrete gate, observe a
   waiting handle, repair the control plane, or quiet no-op according to the
   projected machine state.
5. State changes return through LoopX write APIs, not through dashboard text or
   chat memory.

## State Machine As Effect Interpretation Table

Every state machine below can be read through the same lens:

```text
input effect -> interpreter -> decision -> observation -> next effect
```

This is the model described in the
[Agent Loop Effect Interpreter RFC](../../architecture/rfcs/agent-loop-effect-interpreter-v0.md).
The agent loop is the loop. The harness is the effectful program. The state
machine is not the product; it is the decision table inside that effect
interpreter. This framing follows the public lecture
[主线一：Agent Loop 是 effectful program(1)](https://www.xiaohongshu.com/discovery/item/6a01d501000000003700c5de?source=webshare&xhsshare=pc_web&xsec_token=ABqpNuladcxhev099wLKw8M3ilhKBua0BQXNpxnBZEGkc=&xsec_source=pc_share).

| State family | Input effect | Interpreter | Decision | Observation | Next effect |
|---|---|---|---|---|---|
| Todo lifecycle | Agent proposes work, claim, completion, or blocker | Todo projection and authority rules | `open` / `claimed` / `deferred` / `blocked` / `done` / `superseded` | Todo summary and frontier | Next runnable todo or successor |
| Quota runtime | Agent proposes a bounded turn | `quota should-run` | `run` / `gate` / `wait` / `repair` / `quiet` | Quota packet + `interaction_contract` | Execute, ask owner, observe, repair, or no-op |
| Scheduler / heartbeat | Host asks when to wake again | Scheduler hint and ACK rules | Host RRULE / initial interval / backoff | `scheduler_hint` packet | Next heartbeat or monitor poll |
| Gate and capability | Agent requests an effect with external authority | Capability and user gate rules | `repair_bridge` / `ask_owner` / allow / block | Gate packet and primary action | Repair, ask, execute, or stop |
| Vision and replan | Agent closes or continues a bounded stage | Replan and vision rules | Continue / replan / watch / close | `goal_frontier_projection` + `vision_continuation_audit` | Next advancement or successor |
| Monitor | Host polls a target | Monitor scheduler and evidence rules | Due / future / quiet / external observe | Monitor poll event and scheduler hint | Next poll or material transition |

Each table row should answer: who owns the source state, who may interpret the
effect, what decision is legal, what observation is returned, and what effect
should come next.

## 1. Todo Lifecycle Machine

Todo is the smallest executable or waiting unit. Current source fields include
`status`, `task_class`, `action_kind`, `claimed_by`, `blocks_agent`,
`global_gate`, `decision_scope`, `required_decision_scopes`,
`required_capabilities`, `unblocks_todo_id`, `resume_when`, `no_followup`,
`superseded_by`, monitor metadata, and evidence/reason fields.

```mermaid
stateDiagram-v2
  [*] --> Suggested
  Suggested --> Open: promoted / todo add
  Open --> Claimed: claimed_by set
  Claimed --> Running: quota selects this todo
  Running --> Done: terminal outcome accepted
  Running --> Open: in-flight writeback accepted
  Running --> Blocked: blocker recorded
  Done --> SuccessorOpen: successor or unblock relation exists
  Done --> Archived: no follow-up or archive policy
  Open --> Blocked: status=blocked / blocker reason
  Open --> Deferred: status=deferred or resume_when
  Deferred --> ResumeReady: resume condition satisfied
  ResumeReady --> SuccessorReplan: no stable successor yet
  Open --> Superseded: superseded_by
  Superseded --> ReplacementOpen
```

| State | Source Fields | Runtime Meaning | Legal Exit |
| --- | --- | --- | --- |
| `Suggested` | Suggestion output or planning prompt | Candidate work that has not entered the durable todo list. | Promote to `Open` or drop it. |
| `Open` | `status=open` or unchecked Markdown item | Durable backlog item. | Claim, block, defer, supersede, or complete. |
| `Claimed` | `claimed_by=<agent_id>` | Soft ownership/routing signal. It is not a lock. | Run if quota selects it, reassign, block, or complete. |
| `Running` | Derived from `quota should-run` plus run history | A bounded turn is currently attempting this item. | Write back progress or blocker; complete only when the Todo terminal contract is satisfied. |
| `Done` | `status=done` or checked item plus evidence | The item has a terminal outcome. | Archive, create successor, or expose handoff clearance. |
| `Blocked` | `status=blocked`, `reason`, capability/gate fields | Known blocker, not vague waiting. | Repair, ask owner, supersede, or reopen. |
| `Deferred` | `status=deferred`, `resume_when` | Waiting for a concrete condition. | `ResumeReady` when the condition is satisfied. |
| `Superseded` | `superseded_by` | Replaced without deleting history. | Follow `ReplacementOpen`. |

`Running` is deliberately derived. Adding a persistent todo status for it would
duplicate quota/run-history truth.

## 2. Quota / Runtime Machine

`quota should-run` is the compute gate. It decides whether the next automatic
tick should spend compute, but it does not grant protected permissions. The
current state order in `loopx/quota.py` is:

```text
blocked_health -> operator_gate -> focus_wait -> eligible -> waiting -> throttled -> paused
```

Additional fields such as `effective_action`, `safe_bypass_allowed`,
`capability_gate`, `workspace_guard`, `agent_scope_frontier`,
`heartbeat_recommendation`, `execution_obligation`, and
`interaction_contract` refine what the agent and host must do next.

```mermaid
stateDiagram-v2
  [*] --> QuotaCheck
  QuotaCheck --> Eligible: healthy + runnable or repairable
  QuotaCheck --> OperatorGate: gate covers selected action
  QuotaCheck --> FocusWait: outcome or fresh-evidence floor
  QuotaCheck --> Waiting: external evidence or monitor handle pending
  QuotaCheck --> BlockedHealth: registry/projection/boundary health broken
  QuotaCheck --> Throttled: quota exhausted
  QuotaCheck --> Paused: explicit pause

  Eligible --> BoundedRun: effective_action=run or repair
  Eligible --> ScopedFallback: scoped user gate + independent todo
  Eligible --> MonitorQuiet: effective_action=monitor_quiet_skip
  Eligible --> AgentScopeWait: no current-agent candidate
  Eligible --> SuccessorReplan: cleared handoff lacks successor/no-follow-up

  BoundedRun --> WritebackSpend: validated output
  ScopedFallback --> WritebackSpend: independent fallback validated
  SuccessorReplan --> WritebackSpend: successor/reopen/no-follow-up recorded
  MonitorQuiet --> NoSpend
  AgentScopeWait --> NoSpend
  OperatorGate --> NoSpend
  FocusWait --> WritebackSpend: recovery evidence validated
  FocusWait --> NoSpend: no safe recovery
  Waiting --> NoSpend: unchanged observation
  BlockedHealth --> WritebackSpend: repair validated
  BlockedHealth --> NoSpend: unsafe to repair
  Throttled --> NoSpend
  Paused --> NoSpend
```

| Runtime State / Action | Agent Behavior | Spend Rule |
| --- | --- | --- |
| `eligible` + runnable action | Attempt one bounded delivery, recovery, or repair. | Spend only after validated writeback. |
| `operator_gate` / user gate | Ask or surface the concrete payload. | No spend for asking. |
| `scoped_user_gate_fallback` | Surface the gate and run only an independent fallback. | Spend after fallback writeback. |
| `focus_wait` | Produce the named outcome/fresh-evidence recovery or write a blocker. | Recovery can spend after validation; passive waiting cannot. |
| `waiting` / `external_evidence_observe` | Observe a public-safe handle or write a compact blocker. | Follow the observation contract; unchanged waiting is usually no-spend. |
| `monitor_quiet_skip` | Preserve liveness, optionally append one no-spend monitor poll. | No spend. |
| `agent_scope_wait` | Stay active but quiet until reassignment, unblock, or scoped todo appears. | No spend. |
| `blocked_health` | Repair registry/projection/boundary/workspace/capability if allowed. | Spend only after validated repair writeback. |
| `throttled` / `paused` | Do not deliver. | No spend. |

## 3. Gate Decision Scope Machine

Gates are scoped authority, not a universal boolean. A gate blocks a selected
action only when its scope covers that action or agent. Current source fields
include `task_class=user_gate`, `global_gate`, `blocks_agent`,
`decision_scope`, `required_decision_scopes`, `operator_gate`, and
`interaction_contract.user_channel`.

```mermaid
flowchart TD
  Open["Gate open"] --> Scope{"scope covers selected action?"}
  Scope -->|"yes"| Ask["ask concrete user/controller question"]
  Scope -->|"no"| Fallback["keep gate visible; run independent fallback"]
  Scope -->|"ambiguous"| Repair["repair projection or ask controller"]
  Ask -->|"approve"| Consume["consume covered required scopes"]
  Consume --> Unblock["unblock gated todo when otherwise ready"]
  Ask -->|"reject"| Supersede["supersede or compensation todo"]
  Ask -->|"defer"| Defer["deferred resume_when"]
  Fallback --> Write["write fallback evidence"]
  Repair --> Recheck["rerun quota"]
```

| Transition | Required Evidence |
| --- | --- |
| Open gate -> Ask | Concrete payload todo/question, not only "owner gate". |
| Open gate -> Fallback | Proof that selected fallback is independent of the gate scope. |
| Open gate -> Repair | Explanation of missing or contradictory scope fields. |
| Approve | Completed, exactly linked `user_gate`; consume only covered target scopes and preserve the rest. |
| Reject | Supersede or compensation record; never consume decision authority. |
| Defer | Decision event with a supported `resume_when`. |
| Fallback complete | Artifact/blocker/evidence linked to the independent todo. |

This machine is why user and agent channels can intentionally disagree:

```text
user_channel.action_required = true
agent_channel.must_attempt = true
selected_action = independent_fallback
```

## 4. Owner Route / Multi-Agent Handoff Machine

Multi-agent routing is modeled with todo ownership and handoff gates. Review is
not a separate kernel state. It is a todo/gate relation that can block a named
agent until an owner route completes, reassigns, or records no follow-up.

`loopx/control_plane/todos/handoff_gate.py` currently projects `blocks_agent`
todos into:
`blocking`, `cleared_without_successor`, `cleared_with_successor`,
`cleared_no_followup`, `superseded`, and `deferred`.

```mermaid
stateDiagram-v2
  [*] --> OpenWork
  OpenWork --> ClaimedByAgent: claimed_by
  ClaimedByAgent --> WorkspaceGuard: quota --agent-id
  WorkspaceGuard --> AgentDelivery: correct worktree / capability
  WorkspaceGuard --> Reassigned: wrong owner or workspace
  AgentDelivery --> SelfMerged: small validated eligible change
  AgentDelivery --> OwnerRouteWait: broad / high-risk / owner-held change
  OwnerRouteWait --> Blocking: gate_state=blocking
  Blocking --> ClearedWithSuccessor: owner todo done + successor
  Blocking --> ClearedWithoutSuccessor: owner todo done + no successor
  Blocking --> ClearedNoFollowup: no_followup=true
  Blocking --> Superseded: superseded_by
  Blocking --> Deferred: resume_when
  ClearedWithoutSuccessor --> SuccessorReplan
  ClearedWithSuccessor --> SuccessorRun
  ClearedNoFollowup --> Done
  Superseded --> SuccessorRun
  Deferred --> OwnerRouteWait
  SelfMerged --> Done
```

| Handoff State | Meaning | Next Legal Action |
| --- | --- | --- |
| `blocking` | Another owner route blocks this agent. | Wait quietly or surface concrete gate. |
| `cleared_with_successor` | The blocker is done and a successor exists. | Route to successor. |
| `cleared_without_successor` | The blocker is done but no successor/no-follow-up is projected. | Enter successor replan before ordinary delivery. |
| `cleared_no_followup` | Owner explicitly says no follow-up. | Archive or continue unrelated work. |
| `superseded` | A replacement todo exists. | Follow replacement. |
| `deferred` | Resume condition is not yet satisfied. | Wait or observe condition. |

## 5. Evidence / Rollout / Rollback Machine

Evidence determines whether a state transition is trustworthy. Agent-declared
"done" is not enough. A transition should be backed by artifact refs, source
refs, validation results, blocker evidence, commit/PR/doc revision anchors, or
compact external observations.

```mermaid
flowchart LR
  Hypothesis["Hypothesis / intended action"] --> Evidence["Evidence bundle"]
  Evidence -->|"validation passed"| Snapshot["Validated run snapshot"]
  Evidence -->|"validation failed"| Blocker["Blocker evidence"]
  Snapshot -->|"state changed"| Event["Rollout event"]
  Event --> Anchor["Mutation anchor"]
  Anchor -->|"needs compensation"| Rollback["Rollback / compensation event"]
  Blocker --> Successor["Successor todo"]
  Rollback --> Successor
```

| Evidence State | Can Change Control-Plane State? | Notes |
| --- | --- | --- |
| Hypothesis | No | Explains direction only. |
| Evidence bundle | Maybe | Must include enough refs and validation shape. |
| Validated run snapshot | Yes | Can drive todo completion, spend, or status projection. |
| Blocker evidence | Yes | Can justify blocked/deferred/successor states. |
| Rollout event | Yes | Append-only lifecycle fact. |
| Mutation anchor | Yes | Commit, PR, doc revision, Base row, automation version, or equivalent. |
| Rollback / compensation | Yes | Fix-forward and rollback remain part of history. |

Rollback should never mean deleting the evidence chain. It appends a new
compensating fact and usually creates or unblocks a successor todo.

## 6. Scheduler / Heartbeat Machine

`scheduler_hint` is waiting policy, not execution permission. It is derived
from quota payload fields such as `should_run`, `effective_action`,
`heartbeat_recommendation`, `execution_obligation`,
`automation_liveness`, and `interaction_contract`.

```mermaid
stateDiagram-v2
  [*] --> Tick
  Tick --> RunNow: action=run_now
  Tick --> WaitUser: action=backoff_waiting_for_user
  Tick --> WaitReassign: action=backoff_until_reassigned
  Tick --> WaitMaterial: action=backoff_until_material_transition
  Tick --> WaitEvidence: action=backoff_until_fresh_evidence
  Tick --> QuietWait: action=backoff_until_state_change
  Tick --> TerminalStop: action=stop_until_explicit_resume
  Tick --> DefaultCadence: action=keep_default_cadence

  RunNow --> ActiveCadence
  WaitUser --> WiderCadence
  WaitReassign --> ConservativeWiden
  WaitMaterial --> MonitorCadence
  WaitEvidence --> EvidenceCadence
  QuietWait --> WiderCadence
  TerminalStop --> [*]
  DefaultCadence --> Tick

  WiderCadence --> FinalCheck: unchanged limit reached
  ConservativeWiden --> FinalCheck: unchanged limit reached
  MonitorCadence --> FinalCheck: unchanged limit reached
  EvidenceCadence --> FinalCheck: unchanged limit reached
  FinalCheck --> RunNow: quota changed
  FinalCheck --> StopOrKeepAlive: unchanged

  Tick --> ResetToInitial: reset_token changed
  ResetToInitial --> ActiveCadence
```

| Scheduler Action | Current Cadence Class | Typical Codex App Initial / Max | Meaning |
| --- | --- | --- | --- |
| `run_now` | `active_work` | 3 / 10 minutes | Work or repair must be attempted. |
| `backoff_waiting_for_user` | `human_gate` | 30 / 120 minutes | Concrete user/controller action is next. |
| `backoff_until_reassigned` | `agent_scope_wait` or `peer_coordination_wait` | 10 / 60 minutes, progression 10/20/30/60 | Handoff owner, peer readiness, coordinator configuration, reassignment, or new local work may unblock this agent. |
| `backoff_until_material_transition` | `monitor_wait` | 15 / 60 minutes | Monitor-only liveness without compute spend. |
| `backoff_until_fresh_evidence` | `unchanged_noop` | 60 / 240 minutes | Wait for fresh mapped or post-handoff evidence. |
| `backoff_until_state_change` | `quiet_wait` | 30 / 120 minutes | No specific user/monitor path is projected. |
| `stop_until_explicit_resume` | `terminal_no_followup` | stopped | LoopX-derived closure from complete todo sources, no-follow-up evidence, and an empty frontier stops recurring automation until resume or new work. |
| `keep_default_cadence` | `default` | 3 / 30 minutes | No backoff condition is projected. |

The reset token is part of the machine. When identity, selected action,
recommended mode, user feedback, gate resolution, reassignment, material
evidence, or active work changes the token, hosts should return to the profile
initial cadence and acknowledge the scheduler state. Cadence changes do not
spend quota.

## 7. Projection Sink Machine

Status, review packet, frontstage, manager summary, Lark Kanban, and dashboard
rows are projection sinks. They make state readable; they do not own state.

```mermaid
flowchart LR
  Source["Canonical stores"] --> Builder["Projection builder"]
  Builder -->|"complete + fresh"| View["Read-only view"]
  Builder -->|"missing / stale / conflicting"| Gap["Projection gap"]
  Gap --> Repair["repair source or builder"]
  Repair --> Builder
  View -->|"user action"| WriteAPI["LoopX write API"]
  WriteAPI --> Source
```

| Projection State | Meaning | Required Behavior |
| --- | --- | --- |
| `Read-only view` | The sink matches current source fields closely enough to display. | It may guide a user/agent, but writes go through LoopX APIs. |
| `Projection gap` | Missing concrete todo, stale route, conflicting source, or collapsed user/agent channel. | Repair the source or projection builder before relying on it. |
| `Write API` | Todo update, gate decision, refresh-state, monitor poll, spend, scheduler ack, or event append. | Append durable facts; do not mutate the sink as truth. |

Build operator-facing sinks from LoopX's public-safe state and projection
surfaces: todo projections, quota/status contracts, frontstage projections,
compact run-history events, public-safe evidence pointers and redacted source
warnings. A generic sink must not depend on the shape of a project-private
document, planning file, non-public wiki, raw transcript, local path, benchmark
logs or connector payload. First convert a valuable source into a bounded
projection with stable ids, source labels, evidence and explicit gates; then
render that projection.

Public or multi-user sinks consume redacted public-safe evidence. An explicitly
owner-only operator board may synchronize private planning evidence when the
user authorizes that boundary, but should still scope rows by `agent_id` and avoid
credentials or secrets unless the user explicitly requests a credential-handling
workflow. A display sink does not gain write or publication authority from the
data it can read.

Projection sinks should preserve row lineage as data rather than ad hoc prose.
When rows supersede, migrate or retire earlier display rows, use fields such as
`row_lifecycle`, `supersedes`, `superseded_by`, `source_id` and compact migration
audit evidence. The sink may render lineage in existing evidence/history fields;
understanding a row's change must not require reading a project-private document.

### Checking the boundary between a view and an action

Workbench, chat and CLI can offer the same Goal controls. Core owns shared
admission, Turn and quota decisions. A host can protect a workspace, track an
in-flight command and wait for confirmation. Keep those guards scoped to the
resource they protect. Two agents in one Goal may have independent work.
A local record of the last visible agent cannot grant or revoke a shared lease.

Trace a changed path to the owner that accepts the operation. Use the
comparison that could falsify the claim, including the failure path.

| Claim | Comparison | Evidence at the owner |
| --- | --- | --- |
| Viewing progress is read-only | Hold source state, time and permissions fixed. Try the same dispatch before and after opening the timeline. Then stop via another client and restart the viewer. | Admission agrees for identical inputs. A stale cache cannot override the stop. If authority is unavailable, keep the operation pending or deny it safely. |
| The control does what it says | Compare running and queued work for pause, then each approval and input kind for defer. | Check the actual receipt and resulting state. Cancellation and rejection require explicit choices. Omit unsupported actions. A lost reply calls for readback before retry. |
| Refresh can start authorized work | Compare identical requests with changes to subject, executor, model or opt-in. Revoke permission before a queued run and restart within a budget window. | Only equivalent requests share results. Recheck scope and spend at execution. A process-local throttle cannot guarantee a durable allowance. An unrelated open page supplies no authorization. |

A cache may reduce reads while preserving decisions. A view may show an
unavailable result while preserving access controls and redaction. Exercise
mutating examples only on isolated fixtures or authorized test targets.
Record which conclusions follow from source, which were observed and which
still need a real cross-client test.

## 8. Agent Onboarding / Automation Enablement Machine

Connecting a project is not the same as enabling long-running automation. The
current code separates project registration, global sync, quota visibility,
heartbeat opt-in, host-loop installation, and first tick verification.

```mermaid
stateDiagram-v2
  [*] --> Unregistered
  Unregistered --> ProjectRegistered: bootstrap / connect
  ProjectRegistered --> GlobalSyncPending: sync-global requested
  GlobalSyncPending --> GlobalRegistered: global sync wrote
  GlobalSyncPending --> GlobalWriteBlocked: registry write failed
  GlobalWriteBlocked --> RepairNeeded
  ProjectRegistered --> QuotaVisible: project registry mode
  GlobalRegistered --> QuotaVisible: global quota recognizes goal/agent
  QuotaVisible --> HeartbeatConsentRequired: codex_app_heartbeat=ask
  QuotaVisible --> HeartbeatPreauthorized: codex_app_heartbeat=yes
  QuotaVisible --> ManualLoopOnly: codex_app_heartbeat=no or unsupported host
  HeartbeatConsentRequired --> HeartbeatEnabled: user confirms + host installed
  HeartbeatPreauthorized --> HeartbeatEnabled: host installed
  HeartbeatEnabled --> FirstTickVerified: heartbeat fires + quota checked
  ManualLoopOnly --> FirstTickVerified: manual/TUI/Claude tick checked quota
  RepairNeeded --> ProjectRegistered: repair validated
  FirstTickVerified --> [*]
```

| State | Source Fields / Commands | Product Meaning |
| --- | --- | --- |
| `ProjectRegistered` | Registry goal, adapter kind/status, active state path | LoopX knows the project. Automation is not implied. |
| `GlobalSyncPending` / `GlobalRegistered` | `global_sync` payload | Shared status/quota can discover the goal. |
| `GlobalWriteBlocked` / `RepairNeeded` | Registry writability probe or sync error | Produce a concrete repair/gate; do not silently downgrade. |
| `QuotaVisible` | `quota should-run` can resolve goal and agent | The scheduler can reason about the target. |
| `HeartbeatConsentRequired` | `codex_app_heartbeat=ask` | Ask before installing a recurring Codex App automation. |
| `HeartbeatPreauthorized` | `codex_app_heartbeat=yes` | Install/update the host loop before claiming automation is active. |
| `ManualLoopOnly` | `codex_app_heartbeat=no` or host unsupported | Manual, TUI, Claude, or on-demand loops remain valid. |
| `FirstTickVerified` | Run history or quota evidence from a real tick | The operating loop has actually been exercised. |

For read-only project maps, `adapter.status=planned` permits only a dry-run
preview until the `read_only_map_opt_in` operator gate approves it. Connected
read-only states such as `connected`, `connected-read-only`, and
`read-only-map-ready` can append a real read-only map.

## 9. Agent Vision / Replan Machine

Agent vision is compact executable routing state, not a scratchpad. Each agent
may have a bounded vision packet that describes its current role direction,
scope, acceptance summary, replan trigger, dreaming policy, and latest patch.
The CLI/write API must enforce those budgets before quota or status consumes
the projection.

Vision is per `agent_id`, including closeout checks. A material
`refresh-state` emits `vision_checkpoint_v0` for the current agent: patched,
unchanged with reason, retired/superseded, missing required, or not required.
Missing required checkpoints are preserved in compact run history, filtered by
the current agent, and can become goal-frontier acceptance gaps before local
quiet/wait decisions.

```mermaid
stateDiagram-v2
  [*] --> Unset
  Unset --> DraftVision: goal configured or preset seeded
  DraftVision --> ActiveVision: budget + acceptance validated
  ActiveVision --> VisionDriftDetected: frontier exhausted or objective shifted
  ActiveVision --> DreamProposal: advisory patch proposed
  VisionDriftDetected --> ReplanRequired: goal-level trigger accepted
  DreamProposal --> ReplanRequired: delivery route needed
  ReplanRequired --> ReplanDrafted: bounded plan + todo delta
  ReplanDrafted --> VisionPatchProposed: bounded vision patch
  VisionPatchProposed --> ActiveVision: write correctness validated
  ActiveVision --> Superseded: successor route replaces it
  ActiveVision --> Retired: acceptance or no-follow-up recorded
```

| State | Product Meaning | Legal Exit |
| --- | --- | --- |
| `DraftVision` | A compact packet is being seeded or rewritten. | Validate budget and acceptance. |
| `ActiveVision` | The role may use the packet for lane-local work. | Evidence, drift, dreaming proposal, supersession, or retirement. |
| `ReplanRequired` | Goal-level progress requires replan before quiet/wait. | Write a bounded vision/todo/acceptance delta. |
| `VisionPatchProposed` | Replan produced a bounded patch. | Apply through LoopX write APIs or reject as over budget. |

The important ordering is goal-level first: required replan is evaluated before
monitor quiet skip, scoped gate wait, or an individual agent's no-candidate
state. Those local states may remain visible, but they cannot clear a required
replan. An acknowledgement without a vision, todo, acceptance, or no-follow-up
delta is `replan_noop`. A future monitor `next_due_at` is scheduler metadata,
not a frontier delta, and cannot by itself suppress a monitor-only empty-frontier
replan.

The same ordering applies when an agent records a bounded
`replan_trigger_summary` in its vision packet. Status/quota exposes that trigger
as a goal-frontier `acceptance_gaps[]` entry. If no advancement frontier remains,
the gap becomes a replan trigger before the lane can quietly back off.

Long runnable lanes also pass through this machine. When the current agent owns
at least 15 open advancement todos, quota should trigger a bounded vision replan
before continuing linearly. The replan reads the agent-scoped evidence log, uses bounded public
research when local evidence is insufficient for a public claim, then groups,
prunes, or reprioritizes the chain into the next high-value runnable slice.
Shared unclaimed candidates remain selectable but do not count toward this lane
threshold. Continuous monitors also do not count: their due schedules and
no-change review rules remain independent, and the former 20-claimed-open
threshold no longer creates new Agent-lane obligations. Historical checkpoints
remain readable. A valid evidence-linked vision path can retain existing runnable
work and settle the projected Turn without adding another planning Todo. Shared-pool
churn preserves its obligation identity; owned material changes rearm it.

The same ordering also applies to `vision_checkpoint_v0`: if a role records
material progress but omits both a vision patch and an unchanged/no-follow-up
decision, quota should project that role's `vision_checkpoint_missing` gap and
route that role back through replan.

See
[`goal_vision_replan_contract_v0`](../../reference/protocols/goal-vision-replan-contract-v0.md)
for the field budgets and projection contract.

## Catalog Linkage

| Machine | Representative Patterns |
| --- | --- |
| Todo lifecycle | IP-001 Bounded Delivery, IP-029 Handoff Todo Gate State |
| Quota / runtime | IP-001, IP-007 Outcome Floor Recovery, IP-008 Monitor Quiet Skip |
| Gate decision scope | IP-002 Blocked Priority With Safe Fallback, IP-003 Scoped Gate With Safe Fallback, IP-004 Concrete User Todo Projection |
| Owner route / handoff | IP-026 Agent-Scoped No-Candidate Gap, IP-029 Handoff Todo Gate State |
| Evidence / rollout | IP-001 Bounded Delivery, IP-007 Outcome Floor Recovery |
| Scheduler / heartbeat | IP-008 Monitor Quiet Skip, IP-026 Agent-Scoped No-Candidate Gap |
| Projection sink | IP-005 State Projection Gap |
| Agent onboarding | Project bootstrap/connect and read-only-map opt-in flows |
| Agent vision / replan | Autonomous replan, dreaming proposal promotion, successor replan |

If a new interaction pattern cannot be placed in one of these machines, first
check whether it is a UI variant, wording variant, or private incident label.
Only add a new machine when a source field, legal transition, owner, and
validation path are all observable from public-safe LoopX state.
