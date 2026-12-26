# Agent collaboration boundary

Any registered Agent can be a requester, worker or coordinator for a particular
exchange. These are relationships between requests, not privileged Agent types
or fixed hierarchy levels. A coordinator may request several peers; a receiver
may create another request using its received request as parent. Each conclusion
returns to its immediate requester. Only the original Chat request uses the
manager's conversation return adapter.

| Responsibility | Existing owner | This delivery |
| --- | --- | --- |
| Create/onboard an identity | `agent_onboarding.py`, `agent_registry.py`, registration CLI | Reuse registration; a request never creates an Agent |
| Connect a runtime and admit execution | Existing executor/binding, Turn and Goal/Todo/lease owners | Host explicitly binds Goal/Agent/workspace; requests do not launch workers or grant execution |
| Discover collaborators | `control_plane/agents/directory.py`, `agent-directory` | Existing same-Goal directory remains the discovery contract; registration is not presence |
| Validate semantic requests | `semantic_request.ts` | One typed validator for manager and peer callers |
| Retain requests, decisions and results | `inbox.py`, `peers.py` | Immutable identity, parent lineage, artifact versions, explicit result consumption |
| Classify pending receiver receipts and followthrough | `inbox_receipts.ts`, `links.py` | One bounded typed read model; explicit request links read current Core work, not worker presence or copied progress |
| Sandboxed Agent access | `loopx/collaboration_mcp.py` | Same tools and identity binding at every coordination level |
| Source context authorization | `source_grants.ts`, `source_grant_observation.py`, `peer_context.ts` | Typed sender/Goal/recipient rules, provider observations and peer admission; no execution authority |
| Owner conversation and external audience | `capabilities/manager_context` | Intent extraction, Chat/Lark routing and display; no peer scheduling |

### Goal steward squad reports and rechecks

The local owner selects a saved squad and confirms a recheck. `squad_library.ts`
validates immutable revisions, paused lessons and the current roster. The Python
adapter reads and atomically writes the existing private library under its file
lock. `squad_run.ts` projects one execution from bound receipts and observed lead
settings. `squad_performance.ts` pairs runs and returns both token views and
lesson recommendations. The browser renders those projections. Recommendations
never write to the library.

`artifact_flow.ts` supplies the version graph and candidate reviewer check.
`artifact_recheck.ts` rebuilds the plan from current evidence and restricts tool
calls to the confirmed operation. Host adapters still verify file availability,
session ownership, journal provenance and Codex counters. An unavailable Core
cannot fall back to a local decision.

### Goal session execution acceptance

A local owner can configure a coordinator and inspect its bound members before
starting a run. The Workbench proxy must reject remote session controls before
forwarding them to Core. If collaboration guidance exceeds the native objective
limit, deliver it once to the first bound Turn. Keep the operator’s objective
in the native Goal. A returning member whose exact Todo completion is already
committed must pass the original journal, binding and artifact checks without a
second writeback. A mismatched receipt cannot establish completion.

Verify the session controls with the [local delegation tests](../../../tests/test_local_delegation.py)
and [proxy checks](../../../apps/workbench/packages/daemon/test/managed-handoff.test.ts).
In Workbench, requesting evidence must preserve the ordinary draft and its
attachments. Cancelling or confirming the request restores that draft. A
changed recipient or stale delivery prevents submission.

### Selective artifact recheck acceptance

The existing session tool accepts a preview from a local owner on a completed
or blocked run. The following cases are exercised in
[the recheck suite](../../../tests/test_chat_artifact_recheck.py).

| Owner action | Required observation |
| --- | --- |
| Preview a revision | Resolve one accepted source, its distinct revision and a direct consumer from this session. Bind the reviewed inputs, prior report, original reviewer and fresh Todo to one operation ID. Preview dispatches nothing. |
| Confirm after evidence or bindings change | Rebuild the plan. Reject stale inputs, reused tasks, cross-session records and an operation ID from another preview. |
| Confirm twice | Start once on a completed lead or resume a blocked lead under its existing settings. Return the same Turn on replay. Restrict dispatch to the confirmed binding and replace model-supplied inputs with the verified set. |
| Lose a report | Historical links remain visible without stale file contents. Preserve unrelated results. The owner must select and confirm any further downstream check separately. |

The session stores the confirmed selection and plan with the original request.
A wake resumes that scope. A fresh ordinary start clears it. Existing authority,
file access, independent validation and adoption checks still govern each result.
Before rolling back, finish or pause affected runs and keep their receipts.

### Squad library and lesson governance acceptance

The local owner reviews the text before saving a reusable template. The
[session tests](../../../tests/test_chat_loopx_mode.py) cover the following
state transitions through the existing chat operation.

| Action | Acceptance |
| --- | --- |
| Save and reload | Store the name, source Goal, coordinator, budget and reviewed member roles and methods as an immutable revision. Identical saves reuse its ID. Reject duplicate agents, unknown fields, corrupted revisions and writes beyond 20 templates. |
| Apply to another Goal | Check the current coordinator, roster and reviewed binding digest. A changed task requires reconfiguration even when every agent ID matches. Loading or configuring launches nothing. Only an explicit start binds the snapshot to a Turn. The target Goal supplies its own workspace, commands, permissions and validation. |
| Pause or restore | Require an owner operation for a particular revision and member. Match the squad name, agent, role and exact lesson text across versions. Omit paused text on new starts. Preserve other members, changed methods and historical requests. Reject a stale preview until the owner reloads it. |
| Replay or delete | Repeating an operation returns its original Turn even after template deletion. Reject a different selection under the same operation ID. Deleting the last reference drops its pause key. |

The private library uses an exclusive lock and atomic replacement. Preserve
version 1 identities, including non-ASCII text. Persist version 2 while pause
keys exist. Before downgrading to a version 1 reader, restore all paused
lessons and verify the version 1 readback. Run statistics grant no permission
to pause, restore, start a team or mark evidence accepted.

### Matched runs and lesson recommendation acceptance

A local owner opens a named squad’s report on demand. Read at most twelve
recent completed runs. The [usage tests](../../../tests/test_squad_performance.py)
and [pairing examples](../../../tests/control_plane_ts/squad_performance.test.ts)
exercise these decisions.

* Pair accepted runs one to one using the recorded lead settings, launch
  message, coordinator, member roles and check identities. Require observed
  forwarding of the exact methods and a baseline with empty lessons. Show
  unmatched runs separately. Later model changes cannot alter an earlier pair.
* Attribute total and uncached tokens only to a single verified task interval.
  Late counters, conflicting identities or missing readings make the relevant
  total unknown. Keep attributable member readings.
* Count distinct objectives. Fewer than three yield insufficient evidence.
  At least two improvements across distinct objectives and no decline support
  keeping a method. The reverse supports recommending a pause. Mixed results,
  including reversals on repeated tasks, require observation. Token savings
  alone cannot decide. Coverage differences describe association only.
* Reading the report never edits the library. Changing future use requires
  the separate owner confirmation above. Removing the report can leave
  prior run receipts and template revisions intact.

The existing `manager-context` capability lifecycle, `manager-inbox` CLI and
`.local/manager-context` record address are retained for compatibility. They do
not make the manager an execution authority. Old Python entrypoints re-export
the moved shared functions for current callers. New peer/MCP callers import this
neutral boundary directly. No parallel task database, manager-only Agent factory,
new capability registration or speculative workflow engine is introduced.

Parent lineage retains root semantic context without recursively copying the
entire ancestor transcript. Immediate request ids keep each return unambiguous;
brief authors must preserve decision-relevant intermediate constraints. A parent
reference proves which request was received, not authority inheritance.
External-source context may be forwarded only to recipients already allowed by
that source's current sender-bound grant. Each hop follows immutable parent
references back to the original provider ingress and Chat route, then the shared
TypeScript admission rule checks source identity and every recipient in that
lineage. Missing provenance or revoked grants reject the send before a peer
operation is stored. Private owner conversations retain their existing scope;
independent local peer requests do not gain an external audience or work rights.

`peer_context_observation.py` reads parent records and trusted source routes;
`peer_context.ts` decides peer context admission. The existing provider-specific
ingress and policy reader lives in `source_grant_observation.py`; the Chat
capability retains its public `authority` API and supplies its own instruction.
This removes a dependency from shared coordination to a product adapter without
introducing a second policy writer or migrating existing records. The typed
`source_grants.ts` owner resolves exact recipients and managed Goal targets.
Authorized sender-bound sources default to all currently registered local
recipients, across Goals and future registrations. Explicit `selected` scope
retains enrollment; exact and whole-Goal exclusions override the default, including
parent forwarding and replay. Provider observations contain only this host's
active registrations; neither scope admits remote execution. The existing operator configuration path delegates changes to
that same owner. Read grants and executor permissions do not imply delegation.

`inbox.py` adapts the existing private file stores; typed request validation stays
in TypeScript. This does not promote a canonical shared-authority backend. General
request amendment/cancellation, cross-Goal/host delegation, dynamic Agent creation
and lifecycle supervision remain owned by their existing roadmap contracts.
The nested-coordinator regression and the [managed delivery demo](../../../examples/collaboration-delivery/README.md)
exercise this boundary without imposing a maximum tree depth or a manager hop.

Pending request pagination also belongs to `inbox.py`. Its stateless cursor
binds the resolved runtime root, Goal and receiving Agent to a request-id
position. CLI and MCP use the same live 20-request pages. Invalid cursors and
unreadable entry directories fail before request read receipts are written.
No scan index, receipt migration or additional authority store is required.
See [receiver pagination](../../capabilities/manager_context/README.md#a-delegation-returns-automatically)
for restart and concurrent-arrival behavior.

An ACK and a result file's existence do not clear an owed return. The shared
typed read model checks request/Goal/Agent identity, exact Goal instance when
present, source, phase, nonempty bounded text and receiver disposition. A
damaged or conflicting receipt remains visible as `receipt_unavailable` with
warnings; observing it never rewrites the record or repeats receiver work.
Recover the original receipt before continuing. Valid terminal receipts keep
the existing pagination behavior. File observations travel in bounded batches
of at most 128 requests, split by encoded bytes within the existing bridge limit.

App readback retains the collaboration card when a reply or delivery record
cannot be read, displaying delivery as unverified. Restoring the original
record lets the existing pump return once to the original conversation; it does
not grant permission to reassign work or send to a different audience. Native
file/CLI and real HTTP tests qualify this recovery boundary. Model routing,
receiver adoption and live external-provider delivery require their own evidence.

Receiver reads retain the recorded decision and `receiver_followthrough` advice:
assess an undecided request, review accepted linked work, return an answer, or
recover unavailable evidence. This is advisory context, not scheduler admission
or a second task lifecycle. `links.py` adapts existing receipts and Core reads;
`inbox_receipts.ts` owns the shared rule. One page reads each linked Goal once.
The sender's inspection uses that same link reader. Missing work and damaged
links remain unknown. When a linked peer task changes hands, the original
receiver still owes the reply. Report the confirmed handoff on that request.
If other work remains, include `remaining_work` and continue it. A child
request returns only to its immediate requester. To receive a checked output
from the new producer, use a request addressed to that producer. The original
receiver can summarize verified work without claiming the producer's check.

A committed Goal amendment records the task it created. The request becomes
searchable by task through a separate work link. For an adopted request,
`receiver_followthrough.work_link_guidance` may identify an unlinked task
from the current revision. Verify current ownership and permission before
linking. Managed `inbox_actions` can return the result for that revision.
Omit link fields there because a versioned request rejects the combined action.

A scoped MCP worker can use `link_work(request_id, todo_ids, evidence_ids)` to
associate its existing work, just as the trusted CLI uses `manager-inbox link`.
The host-bound identity, live registration and exact Goal instance remain in
force. A foreign Todo is rejected; retries preserve the receipt. Linking creates
no Todo, claim, execution grant or priority override. A short factual answer can
use assessment and return without a task. An active worker doing unrelated work
is not evidence that this request has advanced. A done Todo does not certify the
request's overall outcome; check the actual result before returning it.

Native CLI tests cover both File and SQLite authority; real stdio tests cover
assessment, fresh linked work, replay, foreign ownership, revocation and direct
answers. These qualify the tools and context, not autonomous receiver adoption,
live original-channel delivery, installed App behavior or complete golden queries.

Explicit result files extend the existing `result_publication.ts` owner. Its
bounded relative refs and content descriptors participate in immutable publication
and replay identity; they grant no filesystem or audience authority.
`result_files.py` performs host IO against the registered workspace under the
current Goal-instance guard, with no-follow directory opens and private content
snapshots. Result observations carry metadata rather than bytes through the typed
bridge. The original return adapter supplies these descriptors only to a transport
that advertises file support; it retains the existing result chain, delivery
attempt and verification recovery. Lark owns App-bound resource upload and
download, not a second result or scheduling ledger. The public producer currently
admits only verified bound-owner App returns on supported POSIX hosts; other
audiences and frontend file presentation require their own qualification.
