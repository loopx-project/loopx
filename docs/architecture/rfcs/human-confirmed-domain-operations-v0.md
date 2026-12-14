# RFC: Human-confirmed domain operations (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Authors / owners:** LoopX maintainers and optional domain-provider maintainers
- **Created:** 2026-09-12
- **Last normative revision:** 2026-09-30
- **Implementation baseline:** `72e557586`
- **Related contracts:** [Extensions](../../reference/extensions.md),
  [Effect interpreter](agent-loop-effect-interpreter-v0.md)
- **Language mirror:** [中文版](human-confirmed-domain-operations-v0.zh-CN.md)

The English and Chinese versions are semantic mirrors. Update both when changing
the contract; a difference in their requirements or boundaries is a defect.

Sections 1–11 define the proposed contract, not shipped commands. Section 12
records unresolved implementation choices. This document changes no runtime,
default permission, configuration or user entry point.
Section 13 describes the source-context/admitted-executor continuation slice;
its deployment and live acceptance remain separate from local validation.

## 1. Decision summary

Use three semantic layers, without requiring three repositories:

| Layer | Responsibility | Proposed code owner |
| --- | --- | --- |
| LoopX interaction | Authenticated human action, immutable request binding, execution claim, original-conversation return and shared presentation | Existing public typed-action, chat and Lark owners |
| Financial domain | Order intent, financial validation, aggregate exposure reservation, order/fill accounting and financial presentation | Optional public finance execution package |
| Venue adapter | Venue products, precision, account modes, API authentication, order submission and venue reconciliation | Independently installed Aqua/Hyperliquid, Futu or other adapter |

Research methods remain in research providers. A strategy proposes an order;
it does not gain execution authority by passing a research gate. Enabling a
research capability must not install credentials or enable trading.

The public finance execution package is a proposed sibling distribution under
`packages/`, not an addition to the existing value-discovery evaluator's
permissions. No new built-in finance capability or package name is registered
by this RFC. Implement the first real consumer before extracting a general
plugin framework.

## 2. Problem and invariants

An operator should receive an exact operation card, click once, and receive the
outcome in that conversation. “Forwarded to an agent” does not establish human
confirmation, execution, or a venue fill.

Invariants:

- Only the trusted interaction ingress can attest to the human click. An agent
  cannot synthesize confirmation through tool arguments or model output.
- The confirmed digest binds all effect-bearing terms, their version, the
  displayed projection, executor revision and destination account reference.
- Changing a material term creates a new request. Execution may select only
  values explicitly permitted by the confirmed bounds.
- Delivery retries cannot submit operations. Submission ambiguity requires
  reconciliation, not a fresh request or blind retry.
- Frontend and Lark read the same request and outcome projection.
- Core remains authoritative for Goal/Todo state; venue evidence remains
  authoritative for orders and fills. Neither chat prose nor a local claim
  proves a financial effect.

## 3. Scope and non-goals

First scope: one immutable, explicitly user-confirmed operation, one registered
executor, automatic receipt and terminal/ambiguous result delivery. Demonstrate
with a simulated financial adapter before real credentials are configured.

This does not turn ordinary Goal steering into a confirmation workflow. Existing
persistent permissions for reading, coordination and reporting remain separate.
No arbitrary tool-name/kwargs execution, shell command in a card, global workflow
DAG, autonomous trading loop, transfer service or cross-venue portfolio engine.

## 4. Audited current owners

| Current code | Verified boundary |
| --- | --- |
| `loopx/control_plane/collaboration/action_store.py` | Request digest, idempotency, state-checked proposals; built-in Goal/Todo actions only; `failed` is currently retryable |
| `loopx/chat/actions.py` | Validates and applies built-in actions; local API invocation does not prove a human financial confirmation |
| `loopx/extensions/lark/event_collector.py` | Collector currently selects `im.message.receive_v1`; text readiness is not card-callback readiness |
| `loopx/capabilities/manager_context/roundtrip.py` | Original-conversation return, receipt persistence and transport retry; context delegation is not transaction authority |
| `deprecated/dashboard/src/data/chat.ts` | Typed-action schema paired with existing chat action details and controls |
| `packages/loopx-finance-value-discovery/extension.toml` | Optional public research evaluator, permissions empty; research presentation surface, no execution contract |

Reuse these owners through explicit typed extensions. Do not silently append a
financial `apply` case to a generic local HTTP endpoint, or inherit retryable
`failed` behavior for an unknown external submission.

## 5. Architecture and single ownership

### LoopX interaction layer

Core owns the operation envelope: operation ID, schema version, domain/adapter
binding, immutable payload reference and digest, projection digest, expiry,
authorized audience, source session/message/request, verified confirmation
receipt, dispatch claim and outcome reference. Financial payload semantics are
opaque to Core; a hash is binding metadata, not a replacement for displayed
terms.

Extend the typed-action owner rather than creating a second proposal database.
If its authority has migrated by implementation time, use that canonical owner;
do not introduce another Python authority beside it. Reuse envelope, identity
and journal primitives where their lifecycle fits. Goal quota/Todo admission
must never mint permission to execute a financial operation.

Core validates the registered domain contract and invokes only an admitted
executor with a fixed operation kind and schema revision. Models may prepare
proposals and read receipts. The effectful entry point accepts a consumed,
server-issued confirmation receipt; no `confirmed: true` escape hatch.

For Lark, prefer the existing bot transport with `card.action.trigger`. Verify
app/tenant provenance at the transport owner, then operator, chat, original
message, action, digest and expiry. For web, use authenticated owner identity
and origin/CSRF protection against the same authority. An opaque ID, loopback
address, forwarded card or matching display name alone is insufficient.

### Financial domain layer

The optional finance package owns the canonical financial payload and financial
outcome reducer. It does not own a competing confirmation ledger. Domain records
are keyed by the Core operation ID and immutable financial payload digest.

Order terms include venue/product/asset identity, account reference, side,
quantity and units, order type, price bounds, time-in-force, reduce-only,
margin/leverage settings, fee caps and units, optional protective orders,
expiry and evidence time. Decimal quantities must preserve precision.

Account-wide constraints require one reservation authority for all operations
using that account. Checking each card independently is insufficient: concurrent
confirmations could exceed the same remaining budget. The domain reserves
capacity atomically after a Core claim and before submission, accounts for
existing positions/open orders and rejects stale or incomplete account coverage.
Unknown submissions retain their reservation until reconciliation. A process
restart cannot reset the budget. External trades require refreshed account
observations; a local ledger cannot prevent activity through another client.

Preflight checks financial invariants against fresh venue observations. If
precision adjustment, fees, account mode or other material terms would change
outside confirmed bounds, it rejects the operation and requests a new card.
It does not silently edit the confirmed payload. Quantities are not increased
to meet a venue minimum without a new confirmation.

Domain outcomes distinguish accepted, resting, partial fill, full fill,
rejected, cancelled and unknown. Entry and protective orders have separate
results. Fees, funding, capital flows, rebates and PnL remain separate; missing
fee evidence is unknown, not zero. Research evidence can explain a proposed
order, but never substitutes for execution evidence.

### Venue adapter layer

Each adapter declares supported products/order types, minimums/precision,
fee semantics, account modes, authentication requirements, client-ID support
and reconciliation limits. It implements bounded discovery/read/preflight,
submission and reconciliation operations using the platform's official API or
SDK. It never performs a silent fallback to another venue or product.

An Aqua-facing adapter must distinguish Aqua product/builder policy from the
underlying venue protocol; “Hyperliquid supports it” does not establish Aqua
terms, fee attribution or account initialization. A Futu adapter must distinguish
quote access from trading permission, security lot rules, trading sessions,
account region and OpenD unlock requirements. Sharing a normalized contract does
not make these products interchangeable.

The adapter stores credentials in a separately configured private credential
facility. It returns normalized evidence plus bounded references to raw venue
receipts. It cannot change Core grants, user budgets or strategy decisions.
Withdrawals, deposits, key grants and leverage/account-mode changes are not
implicit side effects of an order adapter.

## 6. Lifecycle and failure semantics

Proposed interaction lifecycle:

`prepared → awaiting_confirmation → claimed → outcome_observed`

Cancellation and expiry may terminate an unclaimed request. After claim, Core
tracks dispatch and delivery separately from the domain's execution state.
The executor durably records a stable client order ID and attempt before network
submission. Timeout/crash after dispatch yields `submission_unknown`; reconcile
that original ID before any further effect. A local lock cannot promise exactly
one venue fill. If the venue cannot resolve ambiguity, retain unknown and report
it automatically.

The receipt contains operation ID, domain/adapter revision, confirmed digest,
attempt/client/venue IDs, evidence time, coverage and normalized outcome. The
frontend and Lark consume one versioned projection; they do not independently
recompute fill state. Intermediate updates may update the same operation card.
Return one bounded final conclusion through existing manager roundtrip; do not
overwrite its immutable conclusion for each fill. Subsequent monitoring is a
separate linked workflow.

### M1 implementation map

The first implementation must be reviewed as one cross-entrypoint slice:

- extend the canonical typed-action owner behind `loopx/control_plane/collaboration/action_store.py`
  and `loopx/chat/actions.py` only with a provider-neutral operation envelope;
- add a separate authenticated `card.action.trigger` consumer beside the
  text-only path in `loopx/extensions/lark/event_collector.py`, preserving the
  existing WebSocket supervision and callback acknowledgement contract;
- add the operation projection to the existing chat data/details path in
  `deprecated/dashboard/src/data/chat.ts` and its owning view, rather
  than a second order store or a local-only page;
- put the simulated financial consumer and its order/result schemas in the
  optional finance execution distribution, with no exchange or signer calls;
- use `manager_context` only for the original-conversation result return and
  delivery retry. It must not become the confirmation or financial ledger.

M1 is incomplete if any of the frontend, Lark, simulated consumer, or receipt
recovery parts is missing. A backend-only PR must be labelled partial.

## 7. Alternatives and privacy

- A parameterized tool alone is insufficient: it lacks durable human identity,
  request binding, ambiguous-submission recovery and transport-independent
  receipts. A tool can be the proposal/readback interface to this contract.
- A venue-specific bot containing confirmation, risk and API logic duplicates
  the next platform's infrastructure. Keep transport and finance semantics apart.
- A universal Core finance engine places exchange rules and financial authority
  in the wrong owner. Generic cards consume domain-owned fields and validators.
- A separate domain database may store payloads, reservations and receipts, but
  must not store its own writable Goal progress or independent confirmation.

Reusable protocol, checks, methods and adapters can be public. Repository
visibility is independent from semantic layer. Account IDs, actual orders,
limits, personal strategies, group bindings, credentials and raw private data
remain in ignored local storage. Sharing code never grants access to an account.

## 8. Migration and rollback

Feature off by default. Existing Goal/Todo actions and read-only finance
installations retain their behavior and permissions. Mixed-version hosts reject
unsupported operation/schema revisions explicitly. Disabling an adapter blocks
new proposals/submissions while retaining readable receipts and reconciliation
for claimed operations. Uninstallation must not discard outstanding-order or
unknown-submission records. Revoke credentials only through explicit user setup;
removing a package does not cancel venue orders.

## 9. Validation and user entry points

| Claim | Required evidence | Boundary |
| --- | --- | --- |
| Exact operation | Alter each effect-bearing field, digest, expiry and executor revision | Changed requests cannot reuse confirmation |
| Authenticated click | Wrong app/tenant/operator/chat/message; forwarded card; forged local request | No execution; actionable feedback |
| One claim | Concurrent web/Lark clicks and restart replay | One claim; one original client ID |
| Aggregate limit | Two simultaneous orders both fit alone but exceed shared capacity | At most valid reserved capacity submits |
| Ambiguous submission | Venue accepts, response lost, process restarts | Read-only reconciliation, no blind resubmit |
| Financial outcome | Partial fill, protection failure, currency mismatch, duplicated fills, missing history | Explicit uncertainty and correct accounting |
| Automatic return | Lost delivery then restart | Same request receives outcome; no new execution |
| Product completeness | Existing chat detail and Lark card against same backend, desktop/mobile, packaged frontend | Status, terms, disabled controls and failures agree |
| Feature off | Existing actions and both research providers | No behavior or permission change |

Simulated results must be visibly marked on every surface. Passing simulation
does not establish platform callback configuration, credential readiness or live
trade acceptance. Live acceptance requires an actual human click and matched
venue evidence; the development agent must not manufacture either.

## 10. Operations

Expose callback health separately from text-listener health. Distinguish pending
confirmation, expired, dispatch unknown, receipt pending and delivery failed.
Do not expose callback tokens, signer data or raw sensitive errors in groups.
Surface unsupported product/mode and incomplete account coverage before offering
an executable confirmation. Keep a bounded reconciliation and delivery worker;
reuse existing supervision instead of a dedicated business automation prompt.

## 11. Delivery plan

| Milestone | Cohesive delivery | Exit evidence |
| --- | --- | --- |
| M1 | Extend generic typed-action owner, authenticated Lark callback and existing frontend details with one simulated finance consumer | Same request confirmed once across both entries; result auto-return; feature-off parity |
| M2 | Public finance contract/reducer/reservation owner plus isolated Aqua adapter; live still disabled | Precision/cost/mode and concurrent-budget checks; installed conformance and read-only account qualification |
| M3 | User configures credentials and confirms one exact order | Matched real submission/fill/reconciliation/return evidence; no mock claimed as live |
| M4 | Second venue adapter only when a real caller needs it | Same conformance contract, documented unsupported features and platform-specific checks |

M1 spans UI and backend; do not split it into a completed backend PR and forgotten
frontend work. Keep draft cross-repository PR dependencies explicit. First
extract the actual shared seam, not a speculative adapter framework.

## 12. Open implementation decisions

1. **Canonical action owner:** re-audit typed authority at implementation time;
   extend its existing storage/transaction owner. Maintainer-owned M1 decision.
2. **Public finance package identity:** recommend a separate optional execution
   distribution to keep research installation read-only. Confirm naming and
   admission only with the M1/M2 real caller; no registry entry in this RFC.
3. **Venue distribution:** a collaboration repository may host adapters in
   independent packages. Verify license, permission isolation and installation;
   do not append signing to an existing quote collector. Adapter maintainer M2.
4. **Deployment qualification:** verify the actual Lark app callback and
   authenticated web-owner mechanism. A healthy event process alone is not
   evidence that either user path works. Required before M1 acceptance.

## 13. Human-confirmed Agent execution: source and executor are separate

An original conversation supplies context and a result-return audience. It need
not be the process that executes an operation. The long-term contract is
**human approval → admitted execution → one-shot consumption → original-system
evidence → verified return**, not “a Desktop thread ID is an execution token”.
An existing domain Agent may reuse its authorized workflow, or an explicitly
configured delegation may use a LoopX-owned managed Turn. Neither route grants
new account access, trading permission or broad write authority.

### Single owners and immutable execution subjects

- The original `operation.execute` in `chat/actions/actions.json` remains the
  sole confirmation, claim, consumption, outcome and reconciliation store.
- The existing attached subject stays
  `{kind: "agent_session", host_surface, thread_id, revision: "agent-session-handoff-v0"}`.
  Its public CLI authentication gate remains closed.
- The new opt-in subject is
  `{kind: "managed_turn", todo_id, session_id, profile_digest, model, reasoning_effort, revision: "managed-turn-handoff-v0"}`.
  It refers to the existing Codex Turn session owner, not a second runtime
  directory. Preparation verifies the registered Goal/Agent, exact Todo/session,
  current Goal instance when applicable, transport and pinned profile.
- `source_route` is an optional projection of the existing registered
  conversation binding. It is immutable context/return information, not caller
  identity, an execution grant or proof that a message was delivered.
- TypeScript owns executor normalization, binding judgments, transport
  configuration readback, one-shot admission, recovery and presentation.
  Python is the native subprocess, session/storage-lock and Lark IO adapter.
  No parallel Python approval or domain-neutral policy owner is introduced.
- An old attached approval is never converted to a managed approval. Changing
  session, Todo, model, effort, sandbox, workspace, home, executable or
  invocation-scoped MCP configuration requires an explicit fresh iteration and
  fresh approval. No trajectories, SQLite rows or credentials are copied.

Lifecycle-only `source_session_v1` registries still reject business-operation
preparation. This slice does not enable a replacement Goal instance, change
provider authority, or transplant an old operation into another runtime.

### Existing delegation and Turn entry

The original operator-owned delegation configuration remains the launch grant.
A Codex binding can opt in through its existing `host_args`:

```text
--host codex-cli --codex-operation-tools
--codex-model MODEL --codex-reasoning-effort EFFORT
--codex-sandbox read-only
```

The same options are available on `turn run-once`. Existing delegation
inspect/preflight, start, admission, lease, session continuation, result
validation and acceptance are reused. The profile is read back by the existing
host owner; no new frontend configuration store or hidden default is added.
Preflight reports an unpinned/unsupported configuration as unavailable. A valid
argv is still runtime-unverified, not proof that a host or an operation ran.
The typed operation transport readback lists `supported_hosts` and
`supported_sandboxes`. An unsupported host returns
`select_supported_operation_host`; an unsupported sandbox returns
`select_supported_operation_sandbox`; missing model/effort returns
`correct_execution_profile`. Transport refusals do not suggest model-credential
environment variables. These are explicit recovery choices, not automatic host
selection or an execution grant. Ordinary host availability remains independent:
a launchable DSH model does not qualify the Codex-only operation connection.
Use `workspace-write` only when the existing work grant requires it;
`danger-full-access` is not accepted by this transport.

The admitted host launches the existing `CodexChatAgentSession` app-server
adapter, persists its opaque thread under the existing Goal/Agent/Todo session
owner, and installs a non-exporting `loopx_operation` dynamic tool. The owned
stdio connection checks native thread and active Turn metadata before dispatch.
The tool arguments cannot supply an actor, a verification flag, trust key,
signature or bearer token. Receipts return on that same native connection.
A registered source Desktop thread is neither resumed nor impersonated.

`context` exposes the exact managed subject without an execution permit;
`prepare` previews immutable terms in the canonical action store;
`pending` reads a bounded Inbox; `inspect`, `consume` and `report` use the
same locked operation seam. The invocation-scoped collaboration MCP server is
preserved for ordinary delegation work; it is not an operation-identity issuer.
The host result uses the existing typed Turn result contract and validation.
Final-answer prose does not count as an operation outcome.

This first transport is Codex-specific IO, not a new Codex-specific approval
model. Other managed hosts can implement the same contract only after their
native identity producer, effective-profile readback, revocation and response
route are qualified. Attached Desktop support remains an independent optional
adapter; it is **not a prerequisite for the managed route**. A future remote
boundary may require owner-enrolled authenticated invocation verification, but
an unused signer or locally minted credential is not a prerequisite for an
owned in-process dispatch seam.

### Confirmation, one-shot consumption and recovery

Existing authenticated Lark callbacks record the exact human confirmation and
claim the proposal; they never launch a browser or domain adapter. Replay,
simulation and card-delivery recovery do not execute a domain effect.
The Dashboard remains read-only for human operation confirmation.

Only the first successful atomic consumption returns `execution_allowed: true`.
It checks authenticated confirmation, immutable terms, current execution
binding, active Goal and expiry, then persists consumption before the Agent's
domain work. Every retry, including the same attempt after response loss or a
restart, returns no execution permission. This fences **authorization
consumption**, not every possible tool call by a trusted Agent, and does not
promise exactly-once venue execution.

The lock order is Goal lifetime → registry → existing Turn session (managed
route only) → action store. Session replacement/discard uses the same lock as
consumption. Revocation committed first prevents consumption; a later
revocation cannot erase a committed receipt. No lock is held across domain work.

The bound host reports `loopx_operation_outcome_v0`: exact operation/payload/
confirmation digests, claim, executor revision, consumption ID, verified
projection, `simulation: false`, bounded original-system evidence references
and separate `external_write_performed`. Outcomes are `executed`,
`not_executed` or `submission_unknown`; unknown conservatively discloses a
possible external effect. A native transport success is not venue evidence.
Core does not interpret prices, venues, fees, positions or protection orders.

Consumed/unknown obligations survive expiry and session withdrawal. A current
same-Goal/Agent replacement may inspect/report historical evidence only after
the original binding is withdrawn. It cannot consume an unused ticket or
rewrite its executor. The original outcome is immutable; reconciliation binds
`reconciles_outcome_digest` and appends actual reporter/route provenance.
Readback retains both original and reconciled evidence. A stopped/historical
Goal uses the existing evidence-only lifecycle guards, not a new execution grant.

### Shared Inbox, frontend, Lark and truthful return

The existing Inbox projects canonical locators directly, with recovery first,
20-item pages, total/typed overflow and an independent operation cursor.
`loopx_operation pending` accepts its bound cursor; the CLI projection uses
`manager-inbox read --operation-cursor CURSOR`. New/changed work restarts
without a cursor. Reading or exhausting a page does not resolve obligations.
The owned native tool applies the same exact execution-subject filter as Turn
startup before pagination. Current approvals for another Todo/session/profile
of the same Agent cannot appear on that task's page or starve its continuations;
its cursor cannot be reused by another execution subject. The existing TS inbox
owner makes these decisions; this is not a separate host-owned inbox.

The shared TypeScript operation frame shows executor, pinned model/effort,
Goal/Agent/Todo scope, optional source context, and distinct states: confirmed
but attached authentication unavailable; confirmed and awaiting the bound
managed Turn; consumed awaiting evidence; unknown requiring reconciliation;
and independently verified result delivery. CLI, Dashboard and the original
Lark card consume the same frame. Result readback must match the current
`initial` or `reconciled` stage; an older unknown-result delivery cannot certify
a reconciled result. Existing delivery recovery updates the original card,
never resubmits the operation. Delegation result acceptance and requester
adoption remain separate receipts, not an automatic new chat protocol.

### Qualification and remaining delivery

This slice qualifies owned-process native tool dispatch (including bounded
real Codex context calls on a new Turn and a same-thread resumed Turn, both
accepted by the existing typed result validator), canonical approval/consumption/result fixtures,
profile/session revocation, original-route isolation, delegation preflight,
and packaged presentation. The live context probe creates a new managed GPT
session in its owning home; it performs no proposals, group clicks or financial
effects. Synthetic approval fixtures are not genuine user approval.

The optional [DSH native context module](../../../packages/dsh-loopx-plugin/README.md#optional-native-operation-context-sdk-prerequisite)
adds a separately loaded, read-only SDK prerequisite. A real SDK/bundled runtime
`0.1.5rc1` tool call returned its calling session, open native Turn and whitelisted
agent options. This observation is neither a Core actor nor effective wire-profile
attestation; the read-only module always reports `execution_allowed: false`.

The separate optional `native-operation` module and internal
`OwnedDshOperationHost` now connect the real SDK/bundled runtime `0.1.5rc1`
to the existing Core handler. Two separately admitted Turns on one retained
SDK connection qualify native session/Turn/call pairing, observed profile,
canonical preparation, refusal before confirmation, fixture confirmation,
one-shot consumption, rejected repetition and canonical `not_executed` outcome.
File/SQLite Goal authority consumers retain the original action-store owner.
Kernel peer PID and exact SDK-native tool arguments must match the private
bounded Unix connection; there is no bearer, caller actor, second approval store
or effect retry. Legacy Codex executor encoding and default/off behavior remain.

This stage is a backend integration with a scripted loopback provider, not
genuine user approval, original-card delivery or financial utility. SDK
`0.1.5rc1` still refuses cross-process resume before launch; its observed
`session already exists` failure is retained. An isolated Python SDK `0.2.1a3`
wheel built from upstream `2fbf4359`, with explicit npm runtime
`@deepseek-ai/dsh@0.2.1-alpha.3`, uses public `resume_session` instead of
replacing identity. SDK files, Node/entry bytes and the entire npm closure join
the frozen profile. File/SQLite restart cases recover the original operation;
missing/unreadable history refuses without provider input or a reusable failed
client. This is candidate-source qualification, not a published Python runtime
or whole-plugin compatibility claim.

The explicit `turn run-once --host dsh --dsh-operation-module /absolute/native-operation.js`
entry now shares this owner, the existing Todo session planner and the
operator-granted delegation callback. The module flag is default-off and
cannot be combined with `--dsh-runner` or another host. An absolute module path selects `owned_native_sdk` and loads that module and any
`--dsh-cordis` patch on each process start. Select `--dsh-operation-module oar`
for the built-in MCP tools. This route reports `owned_oar_mcp`, rejects custom
Cordis patches and refuses bounded operations before opening a session because the pinned bridge cannot forward the output limit. Both report `runtime_qualified: false` at inspection.
File/SQLite qualification uses the actual CLI, SDK and detached callback to
resume the original persisted session/profile, consume once, reject repetition
and record `not_executed`; the typed wait remains a rejected delegation rather
than validated domain completion. Provider endpoint bytes join the immutable
profile without serializing credentials. The generic `--confirmed-operation-id`
and `--operation-source-route-json` flags retain their Codex aliases.
The CLI fixture does not certify original-card delivery or genuine approval.

A subsequent bounded live qualification used the real model, an actual Lark
card and authenticated human confirmation. Normal native CLI continuation
restored the original DSH session/profile, consumed once, recorded canonical
`not_executed` and patched the same original card; independent provider
readback verified the result. This involved zero financial action. The
continuation was manually invoked after the callback: unattended wakeup was
not configured, and the approximately 246-second confirmation-to-host-start
observation does not meet the 60-second healthy automatic-path target below.
Other runtimes, global installation, account effects and financial utility
remain unqualified. An older globally installed Core rejects the new DSH
executor during inbox projection; the candidate-source entry reads it, so
rollback must retain those pins rather than assume old-reader compatibility.

Public `goal-channel inspect-operation/consume-operation/report-operation`
remain fail-closed before private reads or writes, even with matching
`CODEX_THREAD_ID`, route flags, self-signed proof or an older runtime's actor
success. No proof-import shortcut is exposed.

An admitted operation-enabled Turn now automatically includes canonical
confirmed-operation locators for its exact Goal/Agent/Todo/session/profile,
filtered before inbox pagination. After the native `turn/start` response is
accepted, the existing action store records immutable first-start evidence:
confirmation event/time, claim, LoopX Turn key, native Turn and acceptance time.
`host_delivery: "native_start_accepted"` means that observation only; it grants
no consumption or effect authority and does not claim the Turn is still live.
Receipt failure aborts before operation-tool dispatch; later Turns preserve the
first observation. CLI/Inbox, Dashboard and Lark distinguish accepted native
continuation from consumed authorization and an actual outcome.

An authenticated confirmation callback may now request one continuation through
the existing delegation owner, **only with a separate, default-off operator
launch grant**. The grant selects one existing requester/binding, not a model,
workspace or executor supplied by the card. The operation owner checks exact
Goal/Agent/Todo/session/profile, confirmation lifetime and unconsumed state.
The ordinary Turn still owns quota, lease, validation and native startup; its
native adapter rechecks the complete effective profile before resuming the
original session. A new/replacement session is refused. Confirmation does not
grant launch configuration or domain execution authority.

The canonical operation id determines one durable delegation identity. Callback
replays read its locator without another spawn or artifact validation. A lost
launch acknowledgement remains an original-journal recovery case; callbacks
do not auto-resume an uncertain worker. Removing the operator grant is read at
the next callback boundary. Already started work is not retroactively cancelled.
`delegation_requested` does not prove native start, validated completion or
source delivery; `host_delivery` remains `"not_attempted"` until native acceptance.
See [operator activation](../../reference/local-delegation.md#confirmed-operation-callback-continuation).

File/SQLite qualification uses authenticated synthetic confirmation fixtures,
the real detached delegation worker and CLI/Turn path, and a synthetic native
transport. It proves original-session startup without consumption or a domain
effect; deliberate waiting is not accepted Todo completion. Genuine Lark/model
and financial probes have not been run for this increment. Frontend grant
editing and authenticated result return to the original source audience remain
separate, **partial-delivery** obligations; current grant activation is through
the operator-owned collector configuration, not a new UI authority.
Before claiming the investment minimum loop, still prove installation,
genuine human approval, bound native consumption, domain preflight and
original-system evidence, accepted result and original-card/audience readback.
The core PR requires owner review and is not self-installed before merge.

### Preparation and canonical return-audience readback

Proposal preparation is not domain execution. An admitted task with supplied
immutable terms may call `prepare` before confirmation or consumption;
`execution_allowed: false` is expected. `context/pending/inspect` also require
no consumption. Reconcile existing preparations first; neither preparation,
waiting nor final-answer prose proves task completion. Domain effects still
require the first successful consumption on the original native tool connection.

For a managed executor, one distinct registered Goal/Agent return audience is
selected automatically. Multiple historical audiences require an explicit host
option, `--codex-operation-source-route-json
'{"host_surface":"codex-app","thread_id":"REGISTERED_THREAD"}'`.
The selector is registered-audience routing, not authentication, a session
replacement or an execution permit; the model cannot retarget it. Managed duplicate
bindings collapse. No registered audience retains the historical null route;
non-managed adapters retain their previous no-source-route projection and do not
invoke this managed resolver. Store
preparation freezes the selected audience in the original confirmation digest.

Source-audience selection and the preparation prompt form a bounded backend
slice, not a completed product delivery. The companion personal-workspace
change below remains a separate first-screen-reviewed delivery in the same plan.
It reads the canonical action list while visible, with
scope-keyed cancellation, a bounded request timeout and no background interval
reads. The existing Manager brief links known-Goal pending operations to their
original drawer; overflow remains reachable through the existing conversation.
The drawer follows the same proposal ID through delivery, confirmation,
consumption, outcome and cancellation. A prepared request without a transport
receipt does not claim that a group card exists. Cancellation is administrative,
not an execution result. Failed readback marks cached state as potentially stale
and provides retry; browsing never confirms or executes an operation.

Companion UI qualification uses isolated canonical backend snapshots through a loopback
HTTP fixture and the packaged EN/ZH desktop/mobile workspace. These synthetic
receipts do not establish genuine approval, live delivery or confirmation-to-host
wakeup latency. Actual click-to-original-session dispatch remains a separate
required acceptance condition using the existing scheduling/session owner.
The backend slice's focused native/normalization tests do not certify that the
companion UI ships in its commit or that source delivery is connected.

### Automatic continuation and original-audience return: qualification frontier

The default-off callback continuation described above can request the original
managed Codex host through an operator-granted delegation. Its synthetic
File/SQLite qualification does not establish a genuine confirmation, installed
host acceptance or financial execution. Without that grant, confirmation only
records the claim and projects the managed handoff. Native `report`
commits an outcome and returns on the tool connection, while delivery recovery
updates the original Lark card. Neither is delivery to a selected source
conversation. An `outcome_observed` operation is absent from the pending-work
Inbox, so exhausting that Inbox cannot certify original-audience return.

The existing implementation Todo and capability owner retain the live
continuation and source-return acceptance gaps. The next bounded deliveries
must prove the following in order; the synthetic continuation slice above
does not satisfy these live acceptance conditions:

| Delivery | Reused owner and required boundary | Exit evidence |
| --- | --- | --- |
| Confirmation-triggered continuation | The original Turn/session owner and an explicit operator-owned launch binding; the callback passes only an operation locator, never private terms or a new execution grant | Automatic bounded start of the same native session/profile after normal Goal, Todo, quota, lease and expiry checks; duplicate callbacks produce at most one active continuation |
| Restart recovery | The existing Turn journal and kernel single-flight lock; a terminal waiting Turn is not blindly resumed as a new invocation | Crash before/after launch and lost-response tests recover the original attempt; consumed/unknown work reconciles evidence without another submission; stop, session replacement and profile drift deny new launch |
| Source-audience return | The canonical operation/outcome and existing return-delivery semantics, with a qualified adapter for the selected audience | A durable attempt followed by actual readback of the same operation ID, outcome stage and digest at the original audience; unknown delivery is not blindly re-sent; Lark-card and source-conversation receipts remain distinct |
| Original-consumer qualification | The installed, pinned runtime and a real non-financial confirmation on the original test Todo | Actual confirmation, host-start, consumption, outcome and source-delivery timestamps; one consumption; healthy confirmation-to-host-start at most 60 seconds for the initial qualification |

The 60-second threshold is an initial acceptance target, not a proven latency or
a scheduler guarantee. Host-start evidence must come from the native provider's
accepted Turn and matching connection metadata, not just process creation or a
locally stamped `started_at`. The adjacent [delegation lead-wake work](https://github.com/loopx-project/loopx/pull/5304)
targets an originating internal Goal Chat conversation; its planner/recovery
boundary is a reuse candidate, not proof of managed-operation confirmation wake
or external source-audience delivery. Frontend refresh intervals, a later heartbeat, manual
resume and engineering relay messages do not satisfy automatic continuation or
source return. A registered route alone is not a qualified delivery adapter;
an unrelated BotMux binding or attached Desktop identity is not a substitute.
Any new automatic launch configuration must reuse the existing configuration
owner and expose its effective state in the affected product entry points.
Keep the original consumer Todo open until these receipts are observed; do not
convert a cancelled test card or synthetic receipt into genuine approval.

### DSH model availability and operation transport are separate

The current [`projectManagedOperationTransport`](../../../loopx/control_plane/work_items/operation_agent_handoff.ts)
accepts only `codex-cli`. A configured `dsh` executor can pass the existing
runtime, credential and model-profile checks while a request for operation
tools returns `operation_transport_host_unsupported`. The
[`DSH Turn adapter`](../../../loopx/hosts/dsh/turn_host_adapter.py) runs the
model through the SDK; it does not install the owned `loopx_operation`
connection described above. SDK built-in tools, a successful model response,
`unrestricted` permission mode, or a registered source thread cannot replace
that identity producer. Enabling more shell tools does not supply it.

The current binding's generic `correct_execution_profile` remediation for this
transport refusal is insufficient: changing a supported model or configuring
the same credential again cannot make an unsupported host transport supported.
The shared typed transport owner must expose that distinction; the requested
host remains selected and must not silently fall back to Codex.

The DSH transport delivery must reuse the existing operation and Turn owners:

1. Read back transport support independently of ordinary DSH launchability.
   Keep operation tools opt-in and public CLI consumption fail-closed.
2. Qualify an owned DSH connection's real session/Turn metadata and effective
   profile, including source audience selection and revocation. A caller's
   session string or injected actor is not native identity evidence.
3. Carry prepare, confirmation, first consumption and outcome on that bound
   connection, retaining the canonical action store and existing locks. Prove
   duplicate, profile/session drift, disabled transport and lost-response cases.
4. Qualify genuine non-financial confirmation and native consumer adoption
   before a financial probe. Original-card recovery and source-audience return
   need their own authenticated readbacks; a tool response proves neither.

This is a required adapter frontier, not a shipped DSH execution grant. Finance
continues to own financial preflight and venue evidence; its read-only checkers
do not authenticate an operation actor, reserve funds or submit an order.

The optional [frozen request preparation transport](../../reference/local-delegation.md#freeze-an-operator-authored-operation-request)
removes model-authored copying of operator-frozen terms. An invocation-bound
locator resolves only after native call authentication, then reuses the existing
prepare admission, executor/audience injection and canonical proposal owner.
Strict SDK JSON parsing and DSH original-argument pairing remain unchanged.
This bounded CLI/adapter implementation is not genuine human confirmation,
automatic callback qualification, an original-card result receipt or financial
utility; frontend grant/file editing remains open.
