# RFC: Automatic Execution Admission (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** M1/M3 and managed Turn candidate delivered; host promotion remains unqualified
- **Owners:** Quota, scheduler and host-runtime maintainers
- **Created / last normative revision:** 2026-09-23
- **Implementation baseline:** `79241d7ef`
- **Language mirror:** [中文版](automatic-execution-admission-v0.zh-CN.md) is the semantic mirror.
- **Related contracts:** [roadmap](loopx-overall-roadmap-v0.md), [quota](../../quota-allocation.md), [cadence hint](../../operations/long-task-cadence-policy.md), [session execution modes](agent-session-execution-modes-v0.md)

Sections 1–12 define the proposal and acceptance contract. The appendix records
implementation boundaries; implementing a milestone does not approve the RFC.

## 1. Decision summary

Put the owner-configured minimum automatic execution interval in the **typed
quota admission boundary**. Scheduler backoff consumes this constraint; it
cannot rewrite it. A quota slot, a timer tick and a model invocation remain
different events. The target design requires every controlled new host invocation to pass temporal
admission as well as the existing budget, permission, binding and work gates.

No configured interval preserves existing behavior. M1 changes Codex App schedule
recommendations, including reset and backoff. M2 adds pre-host admission to managed
`turn run-once`; App timer and other launchers remain separate qualification work.
Every new managed host invocation and failed-result retry passes admission; cached
settlement does not.
This RFC does not authorize changes to existing automations, model selection,
quota allocation, remote services or public publishing.

## 2. Problem and invariants

An owner asks for one automatic run per day. A new Todo or a failed host resets
adaptive backoff to three minutes; a host adapter clips the interval to one
hour. The owner now pays for repeated wakeups despite the daily intent.
Notification cooldown cannot solve this: suppressing a message does not suppress
model execution.

Invariants:

- Owner constraints survive reset, replan, retries, restart and model changes.
- Concurrent ticks share durable admission; missed ticks coalesce, never burst.
- A failed launch consumes its admitted interval. An ambiguous launch is not
  refunded automatically; conservative waiting is preferable to duplicate cost.
- Temporal admission never grants budget, permission, a work claim or settlement.
- Manual execution requires explicit intent and bypasses only the interval.
- A host without a pre-model hook cannot claim to prevent model wakeup charges.

## 3. Scope and non-goals

Scope: single-runtime-root Goal/agent/automation interval policy, controlled
launch admission, scheduler projection and host guarantee/readback. Cheap
source collection remains separate from paid model decisions.

Non-goals: distributed reservations, exact provider token caps, a new daemon,
a second quota ledger, generic workflow redesign or automatic host activation.

## 4. Audited baseline

Quota owns work eligibility and validated spend. Scheduler hints own adaptive
cadence and host ACKs, with a legacy 60-minute App backoff cap. Managed
`loopx turn run-once` owns host dispatch, recovery and settlement. Codex App
owns its timer; an in-model LoopX guard runs after model startup. Runtime hooks
are a separate potential pre-model boundary, investigated below.
Existing compute-budget and replan settings do not represent a minimum
execution interval. Long-task cadence is advisory, not an owner constraint.

## 5. Architecture and state

### One decision owner, separate responsibilities

| Boundary | Responsibility | Does not establish |
| --- | --- | --- |
| Quota configuration | Owner floor and revision; inherited scope | Actual usage or permission |
| Quota admission | Atomic start reservation before controlled invocation | Successful outcome or quota spend |
| Scheduler | Next eligible wake and adaptive backoff | Authority to reduce a floor |
| Turn executor | Launch, bounded invocation, recovery, settlement | Host capabilities it cannot enforce |
| Host adapter | Apply and read back actual timer; report limitations | Zero-cost waking without pre-model admission |
| Usage/notification | Observed spend and attention policy | Execution permission |

Admission is the intersection of existing gates and temporal eligibility.
The floor is start-to-start, not completion-to-start. Goal defaults apply
**per agent**, not as one global daily slot shared by every agent. Agent rules
constrain all its automations; automation rules narrow one identified lane.
The effective floor is the maximum applicable rule. A narrower rule cannot
weaken its parent; lowering requires changing the owning scope explicitly.

The target local admission profile stores policy and starts together under the existing
atomic file mutation machinery. M1 stores configuration only: typed TypeScript owns validation, inheritance and
CAS; Python transports results. M2 adds admission records to the same owner. This is an opt-in quota
subdomain, not a new capability or provider. It must not be copied into separate
App, Turn, frontend or Lark policy stores. A future shared authority provider
must implement equivalent atomic semantics before claiming cross-host limits.

Policy fields: scoped Goal/agent/automation identity, minimum minutes,
configuration revision and owner instruction reference. Configure uses exact
revision CAS. Reducing or disabling requires explicit reduction authorization;
zero removes only that scope's constraint, preserving starts. The local CLI
records caller-asserted owner intent; it is **not** an authenticated boundary
against another process running as the same OS user.

In the App interval editor, selecting the target and explicitly saving the
visible before/after change supplies that intent. A free-text reason is an
optional note, not a prerequisite to saving. The editor records Save provenance
automatically, carries reduction authorization only for the displayed reduction,
and performs exact-revision preview and apply behind the single Save action.
It must not approve a different target/value or retry a conflict automatically.

Admission records retain start time, request identity and trigger time. They
are independent of scheduler reset keys, Todo identity and model identity.
Readback exposes effective floor, contributing scopes/revisions, next eligible
time and reason. Duplicate/stale triggers are denied; a due tick writes the
reservation before launch. Corrupt state fails closed. Clock rollback delays
admission; correctness assumes a trustworthy host clock and does not promise
protection against clock manipulation.

### Host contracts

| Host path | Required contract | Initial boundary |
| --- | --- | --- |
| Managed `turn run-once` | Atomic admission before a new host attempt, including failed-result recovery | M2 candidate; isolated CLI, concurrency and crash-recovery tests, no external host promotion |
| Local legacy scheduler / external launchers | Route launches through admitted Turn or implement the same owner call | Not yet qualified; do not advertise enforcement |
| Codex App automation | Apply floor-compatible timer, read actual schedule, ACK only matching facts | M1 schedule recommendation floor; hook coverage not qualified |
| Attached interactive/manual session | Explicit manual intent; existing authority gates remain | Caller records reason; automatic continuation cannot masquerade as manual |

For App, show desired versus observed schedule and apply failure. Unsupported
intervals require holding the affected automation, not shortening the interval.
Codex App schedule acknowledgement (ACK) commands must re-read the matched heartbeat after the host update.
The requested RRULE and the hint's earlier observation cannot certify that update.
The typed scheduler commit rejects missing or mismatched current observations
before migration, identity reset or persistence. This applies to the console's
native follow-up and the Python compatibility adapter. Unix and PowerShell
launchers route Codex host-match ACKs through that same entrypoint's fresh read;
other generated follow-ups keep their Node fast path. Outer-controlled writes
retain the entrypoint's existing permission guard before native dispatch.
The native decoder binds the host-match flag to the captured ACK fact, so
dropping that flag cannot bypass the launcher's current-readback route.
Other App adapters supply their own neutral current-RRULE argument; an explicit
unavailable observation clears earlier facts, while absence preserves their
bound observation. They never read Codex metadata to fill a missing observation.
Failure commands retain their original target/observed pair. Real App API updates and readback on
disposable File/SQLite Goals qualify this schedule boundary separately from
elapsed timer wakeups, installed-runtime adoption and pre-model admission.
The activation path must be qualified separately before advertising one-click
floor-safe activation. An in-model guard can stop further work after waking;
it cannot recover already consumed model tokens. Merely changing a prompt is
not enforcement. A native `UserPromptSubmit` hook is a candidate; until its automation coverage is
qualified, schedule-only mode must not claim to prevent all premature model starts.

### Bounded work and cheap observation

One admitted unit is one host invocation. Retries and subsequent invocations
in a managed loop re-enter admission; a failed call does not get a free retry
storm. A denial returns wait/next-eligible without host launch or quota spend.
Existing settlement replay is allowed without re-admission. Existing maximum
turn counts and provider/process timeouts remain independently binding. A token
hint is soft unless the provider enforces a limit; arbitrary callback runners
and external App sessions do not gain hard cancellation guarantees here.

Read-only source polling or cached status collection does not consume model
admission. It may queue/coalesce a due trigger. It must never invoke an LLM in
the “cheap collection” path or convert a non-material poll into charged work.
Notification policy remains independent of both paths.

## 6. Alternatives

Only increasing scheduler backoff fails after resets and does not serialize
concurrent launches. Notification cooldown saves attention but not execution.
A separate App-only setting duplicates authority and misses managed Turn.
A generic distributed budget framework would delay the real local fix.
The chosen bounded subdomain reuses existing locks and effect transport; later
provider adoption is a separate qualified milestone.

## 7. Safety and compatibility

Opt-in only. No-rule read/admission creates no cadence state and keeps existing
host/retry behavior. Do not claim a configured policy covers an executor that
has not integrated admission. Automations must use stable identity; omitting an
automation id does not inherit automation-specific rules. Use an agent or Goal
rule for coverage across launch mechanisms. Rules grant no credentials or
remote authority. Owner references should be short, non-sensitive identifiers.

## 8. Migration and rollback

Pause the affected automatic launcher before initial configuration. Read policy,
preview an exact-revision change, apply it, read it back, then verify the chosen
executor/host capability before resuming. Preserve the policy and starts during
upgrades. Older versions ignore the policy: pause before downgrade; do not
silently resume them. Disable via explicit owner-authorized zero at each active
scope; do not delete the state file as routine rollback.

## 9. Acceptance

| Claim | Decisive evidence | Exclusion |
| --- | --- | --- |
| Daily interval | Fake clock: 24h minus 1ms denied; exactly 24h admitted | Wall-clock manipulation |
| Durable one-start | Concurrent callers and process restart using real temporary files | Distributed/shared filesystem guarantees |
| Owner control | Inheritance, exact-revision conflict, reduction rejection, explicit disable | Same-UID authentication |
| No reset bypass | Scheduler replan/reset/model changes retain floor | Unintegrated launchers |
| No retry storm | Managed host failure/invalid-result retries denied; no spend on denial | Internal provider tool-call limits |
| Compatible off | Existing executor suite; absent policy creates no cadence files | Configured lanes intentionally change |
| App honesty | Desired schedule and guarantee readback; mismatched ACK rejected | No zero-token wakeup claim |
| M3 readback parity | Quota, settings, CLI and selected-Agent Lark render the same owner eligibility and exact next time | Host activation and timer-to-hook qualification remain separate |

## 10. Operations

Inspect policy revision, source rules, next eligibility and the admission reason
before diagnosing “stuck” work. Distinguish interval wait, exhausted quota,
unavailable host and awaiting owner. Do not solve wait by resetting scheduler
history. Backup the policy and starts together; recovering an older snapshot
can permit an early launch and requires a conservative hold. Future retention
must preserve the latest start for every active scope.

## 11. Delivery plan aligned with the roadmap

| Milestone | Outcome | Exit / rollback |
| --- | --- | --- |
| M1 · S7/S2/S4 | Codex App first: owner CLI, durable inherited floor, reset/backoff-safe recommendations, activation guidance and compact readback | Real file/CLI and App projection negative tests; opt-in, pause before rollback |
| M2 · S4/R2 | Managed Turn atomic admission plus scoped App hook qualification; actual timer apply/readback and legacy launcher coverage | Isolated host acceptance, manual/automatic identity, hook trust/failure coverage, unsupported schedule holds and bounded continuation |
| M3 · S5/S7 | Delivered: existing settings editor exposes inherited floor and next eligibility; quota/frontend/Lark/CLI share typed wait feedback | Packaged interaction/readback parity; no duplicate policy owner |
| M4 · S7/R6 | Cross-host reservations only when a real shared-runtime caller requires them | Provider concurrency/fence/recovery evidence; explicit promotion |

M1 and M3 are useful for App schedule management and truthful readback, not
completion of the multi-host product journey. The broader product goal remains
open until M2 host qualification is accepted.

## 12. Open decisions

1. Host maintainers: verify App heartbeat coverage of `UserPromptSubmit`, hook
   failure/trust and automatic/manual identity before any zero-token wake guarantee.
2. Quota/runtime maintainers: bounded episode admission versus per-invocation
   admission. Keep the conservative per-invocation unit until real continuation
   evidence justifies explicit time/step limits for an episode.

## Appendix: implementation ledger

Baseline audit at `23edcb19c`: no durable owner minimum interval. M1 merged in
[#4921](https://github.com/loopx-project/loopx/pull/4921), and managed Turn
admission merged in [#4929](https://github.com/loopx-project/loopx/pull/4929).
The M2 candidate reserves a managed Turn start in the same quota
policy file and lock before host invocation. Denial returns the next eligible
time without a host call, writeback or quota spend; a failed host consumes its
start, and settlement replay skips admission. Goal floors apply per agent;
automation floors require an explicit stable `--automation-id`. A manual start
requires `--manual-interval-bypass-reason`, records a start, and bypasses only
the interval. The local CLI remains a same-UID trust boundary.

A managed start is two-phase in the same store: admission reserves the interval
slot, and the Turn executor confirms that reservation only after the host
attempt is durable in its journal. A crash between the two leaves the
reservation immediately resumable by the same Turn identity without moving the
original interval anchor, so a reserved-but-unstarted start never strands a
Turn. A confirmed start stays fail-closed for the same identity, and an explicit
manual reason cannot bypass that. A store record written without the phase field
is read as an attempted start, so an older or hand-edited file fails closed
rather than resuming.

The M3 settings companion presents the quota-owned Goal/agent/automation policy
through one explicit Save backed by revision-locked preview, apply and readback,
and reports stale configuration intent as a typed conflict instead of parsing
error text. A single target selector lists the Goal and its projected Agents;
automation-specific targeting and optional notes stay in disclosure controls.
Switching the target discards the draft. Save records target/value provenance
without requiring a free-text reason or a second reduction checkbox. The editor
shows effective inheritance before saving; stale intent and unverified readback
require refresh instead of silently retrying or reporting verified success.
Per-Agent overrides preserve peer and Goal defaults.

M3 now consumes the owner's nested eligibility union across quota, the settings
API, human CLI, Dashboard and selected-Agent Lark `/status`. Only an otherwise
runnable hosted App automation is demoted to a quiet wait; generic CLI
inspection and stronger pause, health, gate, recovery, repair or settlement
states retain their existing decision. Every surface shows the owner-produced
state and exact next-eligible timestamp without computing its own countdown.
`eligible` means only that the minimum-interval condition has elapsed. Session
health, quota, permissions and work availability remain separate gates.
Lark reads only for an exact selected attached Agent, at Agent-wide scope with
no automation id, and persists the validated public-safe observation in the
existing status snapshot. Missing roots, read failures and malformed or
mismatched owner results become unavailable, never eligible; delivery replay
uses the frozen snapshot without another owner read.

M3 does not edit existing Codex App timers. The App timer-to-hook path, non-Turn
launchers and live model-host promotion remain unqualified; M4 remains a design
option. No existing automation is activated or rebound by this proposal. Tests
and PR validation must distinguish deterministic evidence from host promotion.

M1 policy files are read as v1 and upgraded in place to v2 on the first
configuration write or admitted start. The path stays stable; older binaries
reject the v2 schema rather than silently discarding start records. Pause the
launcher before downgrade.

### Hook research — 2026-09-23

[Official hooks documentation](https://learn.chatgpt.com/docs/hooks) documents
`UserPromptSubmit` blocking and review/trust of hook definitions. Its documented
input includes prompt and turn/session ids, not a structured automation id or
trigger origin. [Scheduled tasks documentation](https://learn.chatgpt.com/docs/automations)
describes minute intervals and daily/weekly schedules. Neither page establishes
complete heartbeat coverage of the hook or an automation-specific launch SLA.

An isolated experiment using the App-bundled runtime `0.155.0-alpha.9`, a
synthetic heartbeat prompt, disposable config and a local HTTP counting endpoint
observed zero provider requests and zero token usage when the hook blocked.
The allow control reached the local endpoint (six requests including retries).
No real model service or credential was used. The reviewed fixture hook used
invocation-local trust bypass only in this disposable test. This qualifies the
runtime hook mechanism, **not** the App timer-to-hook path, installed hook trust,
reconnect/resume, or reliable automatic/manual classification. No production
hook was installed. A raw prompt marker is not an authenticated trigger identity.

### Provider-capacity pre-wake investigation — 2026-12-30 (proposed follow-up)

A subscription limit is not the Core Goal budget or the owner minimum interval.
The failure is user-visible even when Core spends nothing: a native App timer
can append a heartbeat and encounter an exhausted plan before the bootstrap
ever runs. Repeating that turn is not a useful retry. Notification filtering,
a larger context, and a guard inside the prompt are not pre-wake admission.

**Evidence and existing owners (baseline `4476c4318b`).**

- A disposable Codex CLI `0.180.0-alpha.5.1` app-server successfully answered
  `account/rateLimits/read` after initialization: the selected Codex bucket
  contained a usage window with both used percent and reset time. No
  `turn/start` was sent; no credential, account identifier, or allowance value
  is needed in the public evidence. The generated experimental protocol also
  contains `account/rateLimits/updated` notifications and `turn/start`, but no
  automation management request. This establishes a quota observation path,
  not a native timer interception or notification-delivery guarantee.
- The optional Codex provider-routing package already implements
  `app_server_usage` and the typed `native_policy.account` interpretation
  (selected product bucket, reset, freshness and credits).
  The Workbench Codex adapter also exposes `fetchQuota` through
  `account/rateLimits/read`; its existing `QuotaResume` groups due watches,
  rechecks fresh capacity, and resumes a parked turn. Its Antigravity, Claude
  and other adapters can expose the same quota capability where supported.
  Managed Goal continuation already observes post-failure executor cooldown.
  Do not implement a third subscription observer or a second retry ledger.
- The native Codex App activation contract requires its host's
  `automation_update` tool and declares that CLI cannot directly mutate the
  timer. The bounded `loopx-apply-rrule` repair fallback is deliberately not
  the routine path. A prompt-submit hook can be investigated as a mitigation
  but must not be advertised as preventing an App-created heartbeat message.

**Recommended boundary.** First qualify an opt-in LoopX-controlled scheduler
using its existing managed Turn dispatcher and the exact bound host/account
quota observation, with no additional model calls and no new daemon. Reuse
the existing quota-capable adapter/observer, retry receipt identity and
temporal admission owner. A provider observation is availability evidence,
not an execution grant or a Core quota debit. This is proposed, not a
modification of accepted M1–M4 policy.

The dispatcher checks capacity *before* reserving a new automatic invocation
or writing a model-facing message. Known exhaustion parks only the affected
executor/plan/model scope until the last binding window resets, or a newer
authoritative observation proves recovery. Coalesce ticks and retain the
original pending work identity; expose one wait transition and one recovery
transition rather than appending messages each tick. Recheck after a reset
(no assumption that reset means allowance), including early resets, and
use bounded, cheap read-only probing when reset time is absent. A stale or
unavailable observation is unknown, not new allowance or exhaustion. For
a previously verified exhausted scope, retain a bounded hold until
fresh evidence permits recovery; manual owner intent and already-admitted
settlement retain their existing contracts. No silent account/model change,
credit purchase, or bypass of explicit permission, interval, budget or claim.
Other harnesses adopt only the adapter capability with actual evidence;
unsupported hosts retain their current behavior and disclose the limitation.

**Exit tests for product delivery (not passed by this investigation):**

- On the actual controlled entrypoint, simulate ten three-minute timer ticks
  with a fresh exhausted Codex window; count **zero** host invocations,
  **zero** new model-visible heartbeat messages, no duplicate spend, and exactly
  one durable wait transition. Restart, concurrent ticks and a second Goal
  using the same bound account must not reopen the fence.
- Supply a newer positive capacity observation (including one before the
  previously reported reset); verify exactly one admitted continuation per
  eligible pending work identity (assuming other gates pass) and normal settlement. Test two binding windows,
  unknown reset, stale/failed observations, account/model changes and a
  peer on another account. No model invocation should result from mere polling.
- For native Codex App, either qualify a supported pre-dispatch host seam
  that suppresses messages as well as provider requests, or explicitly
  transfer only selected LoopX-owned lanes through a user-authorized
  timer pause/readback to the existing managed launcher; never run both
  owners simultaneously. Test an isolated native App timer, restart and
  rollback with no live-provider generation before promotion. If no supported
  seam or migration exists, report native App as unqualified; align with
  the host maintainers instead of patching private scheduler storage.

A focused transport regression pins the read-only Codex source with synthetic
RPC responses. This PR records the qualified observation and the dispatch
proposal; it does not change runtime behavior, pause installed automations,
or claim the native App heartbeat defect has been fixed.
