# RFC: TypeScript Control-Plane Migration Direction v0

- Status: Accepted, transaction-payoff phase in progress
- Supersedes / closes: none
- Proposed by: LoopX maintainers
- Date: 2026-08-15
- Last revised: 2026-12-20
- Scope: an incremental, replacement-first migration of the LoopX control-plane
  core from Python to TypeScript without maintaining two semantic
  implementations
- Tracking issue: [#3225](https://github.com/loopx-project/loopx/issues/3225)
- Language note: the
  [Chinese version](./typescript-control-plane-migration-v0.zh-CN.md) and this
  English version are semantic mirrors. A difference between them is a defect.

---

### Todo Markdown confirmation omits repeated rows (2026-12-20)

After durable Markdown readback, the existing canonical snapshot request opts
into `omit_confirmed_todos`. The TypeScript snapshot owner still validates the
complete provider source and reuses `confirmProjectionReadback`; only matching
`delivered`/`current` results omit transported Todo rows. Source identity,
revision, cursor and full read-model population remain. Every `pending` result
retains the complete retry source, including pinned and attempt-bound finishes.
Python validates this explicit proof without adding a confirmation policy.
Ordinary reads, Markdown content, transaction ownership and retry bounds stay
unchanged; no RPC, cache, dependency or persisted format is added. The private
request extension requires matching Python/TS versions and rejects old owners
without fallback. File/SQLite production RPC, CLI replay, concurrent revision
advance and malformed-source tests cover the slice. Provider reads and complete
source validation still run twice; reduced transport does not establish lower
whole-task cost, latency, installed-platform or real-model qualification.

### Primary-action instruction selection converges in TypeScript (2026-10-27)

`work_item.interaction_execution.project` now selects the primary instruction
alongside its existing mode, composing selection recovery before instruction
construction. The three Python decision functions are retired; Python retains
bounded scalar/label compatibility views, monitor text, resolution trace and
final serialization; transported list facts are bounded to the first selectable
row per source. Mode-only preflight, later overrides and persisted formats
are unchanged. Production Python −185 lines, TS +109, net −76. All eight measured
CLI outputs retain equal byte counts and normalized content; crossings remain
1/3/3/75 for both binding counts. No latency improvement is claimed.
The slice moves one `goal_boundary` prose token Python → TypeScript; lexical budgets move 30/2 → 29/3 with migration surfaces unchanged at 16/1, as recorded in the ledger; registry and anchor move together.
Validation is complete for this slice: the final canary reports status:
`passed`, ok: `true`, merge_gate_passed: `true`, manual_holds: `0` and 0 failures;
all eight benchmark commands retain byte parity and unchanged crossings, with
median regressions within the stated 5% rule. Remaining limits are the CI-only
real PostgreSQL server, Node 22.22.3, Windows and browser lanes, plus inherited
main failures tracked by #7433–#7436 and #7389. See the [ownership, economics and validation ledger](ledger/typescript-control-plane-migration-v0/2026-10-27-primary-action-instruction-selection.md)
for negative cases, retained-code deletion conditions and code-only rollback.

### Todo summary-display projection has one TypeScript owner (2026-10-26)

The existing `todo.context.page` owns standalone summary/planning source
selection, display normalization and handoff composition. Quota planning
composes display in process; Python retains JSON/Python-value compatibility,
bounded transport, mutable-row attachment and the text-revision codec.
Notification freshness uses that same bounded batch for expected/current Todo
pairs: the continuation display portion takes one request per byte-bounded batch
instead of two per related Todo. Canonical reads, audience checks and stale-fact
rejection remain; this does not qualify model execution or whole-notice latency.
Completion and display share the registered scoped-decision receipt version;
no persisted format or authority boundary changes. Both planning decisions
remain. The [original source checkpoint](ledger/typescript-control-plane-migration-v0/2026-10-26-todo-summary-display-projection.md)
retains its initial counts and unverified boundaries. The [follow-up qualification](ledger/typescript-control-plane-migration-v0/2026-10-27-todo-summary-qualification.md)
records subsequent schema, recovery, packaging and matched-cost evidence at
separate immutable revisions. Later results do not relabel historical failures
or certify unrelated platform, large-Goal or long-run behavior.

### Goal agent-context delegation projection converges in TypeScript (2026-10-25)

`capability_hook.agent_context.project`
(`loopx/control_plane/goal_agent_context.ts` + `projectDelegationContext` in
`loopx/control_plane/subagent_context.ts`) now composes
`loopx_delegation_context_v0` from Python facts: `configuration_state`,
per-route `readiness`/`runtime_readiness`, six-route cap/truncation,
operation-receipt summary and blocked fallback
`delegation_context_unavailable`.
`loopx/control_plane/collaboration/delegation_context.py` shrinks from 182
rule-owner lines to 84 facts-reader lines: guarded config JSON (symlink/escape),
registered Agent ids, executor probe once per distinct `host_args`, and
operation inventory only in `after_delegate_result`.
`loopx/control_plane/agent_context.py` loses its duplicate enabled gate and
lazy Python join; TS `boundedDelegationContext` re-validation folds into the
single owner.
With N requester bindings, `loopx agent-context` crossings fall `before_plan`
2N+1 → 1; `after_delegate_result` 2N+3 → 3 (inventory retains its existing
two-crossing TS transaction).
The same reduction applies inside `loopx quota should-run`
(`live_decision` planning context).
Packets remain byte-identical, including `context_id`, for 3-/8-binding
fixtures in both phases
(`tests/control_plane_ts/fixtures/goal_agent_context_delegation.json`); CLI
JSON size is unchanged.
Production LOC: Python −99, TypeScript +98. Compact orchestration policy and
executor environment probe (`managed_executor_binding_from_host_args`) remain
Python-supplied facts; `not_configured` remains reachable only through the
replayed-observation decoder.
Delete `loopx/control_plane/collaboration/delegation_context.py` and request
field `delegation_facts` when TS reads the Goal registry, local delegation
configuration and Turn host executor projection in-process, leaving Python
entrypoints (`agent-context`, `quota should-run`, goal inspection) passing only
phase/scope/observations.

### Scheduler hint projection

The complete scheduler hint is projected by `scheduler/hint.ts` in one
`scheduler.hint.project` request, including paused and invalid-context outcomes.
It composes the existing cadence and backoff owners in process, then projects
runtime ownership, monitor/retry waits, reset identities and both App views.
The Python builder and App compatibility composer are retired. Python retains
the existing execution-context decoder, Todo frontier source projection,
timestamp and identity JSON codecs, and final bounded zlib/base64 CLI encoding.
Encoding does not request another native decision. Other quota observations,
interaction arbitration and scheduler-state reads remain separate operations;
this does not claim one request for the whole quota command.

Named Python ACK/failure and continuation imports remain transport facades;
they exit when their compatibility callers migrate. The unchanged reset-token
and follow-up wire contracts, real runtime transport, installed callers and
matched complete SQLite CLI performance must qualify independently before
delivery. Fewer requests alone do not establish a performance gain.

### Global read CLI caller adoption

The existing five global read commands now use the selected parser and shared
dispatcher. `summary_all_registration.py` owns their parser-only registration;
the old registration import remains an alias. Full-parser compatibility callers
use the same handler dispatch, and the old full-CLI branch is removed. Help and
diagnostics retain the existing interface; accepted reads retain registry/runtime
resolution, guards, formatting and typed owners. This adds no domain rule, bridge
operation or data cache. Incremental qualification accounts for pending quota
request-scope adoption separately rather than counting its gain again.

### Agent collaboration CLI caller adoption

`agent-context`, `agent-directory` and `agent-capabilities` now use the existing
selected parser and shared dispatcher. Full-parser compatibility callers use
the same dispatcher; their old handler branches are removed. Each command keeps
its original registration, handler, registry/runtime resolution, native-controller
guard and output. The dispatcher reuses the existing executable-revision request
scope; source and capability observations remain live. No new module, bridge,
semantic owner or state cache is introduced. This is bounded caller adoption;
it does not qualify peer execution, model outcomes or the complete native CLI.

### Lifecycle CLI caller adoption

`refresh-state`, `checkpoint-context`, `read-only-map`, `reward` and
`operator-gate` reuse the selected parser and shared dispatcher. Both CLI
entrypoints use the existing lifecycle registration, handlers and writeback-hook
composition; the old full-CLI dispatch branch is removed. The command set lives
with routing and remains available through its lifecycle-module import. Existing
help, diagnostics, registry/runtime selection and native-controller guards stay
on their established paths. This adds no domain rule, bridge operation or state
cache. Complete command cost and real write/recovery behavior qualify separately
from import timing; installed and live-provider behavior need their own evidence.

### Handoff CLI caller adoption

`handoff` and `handoff-mode` use the existing selected parser and shared
dispatcher. The full compatibility CLI reaches the same unchanged handlers;
its separate continuation and mode dispatch blocks are retired. Each command
joins the existing executable-revision request scope, while registry, provider,
workspace and authority observations remain live. Existing help, diagnostics,
formats, native-controller guards and operation replay identities remain with
their current owners. This adds no module, semantic owner, bridge operation or
data cache. It is bounded Stage 3 caller adoption; complete CLI cost and real
handoff/policy recovery qualify separately from the full native CLI and host
or provider promotion.

### Product conversations and asynchronous inbox

**Chat HTTP POST scope.** `ChatRequestHandler.do_POST` now joins the existing
executable-revision request scope for each complete HTTP dispatch. Session
creation/resume and other POST routes reuse one code revision across their typed
calls; the next request resolves current code again. Session, workspace grant,
provider and authority observations remain live. Background Turn workers retain
their own scope. This adds no bridge operation, semantic owner or state cache.
Real HTTP and runtime regressions qualify source admission and revoked-grant
refusal separately from installed behavior and real-model response latency.

**Public quota read scope.** `quota/should_run.py` now reuses the existing
executable-revision request scope for each complete public quota read. The
compatibility facade and global views share that lifetime instead of resolving
the code tree before every typed decision. Existing outer scopes still compose;
the next independent read resolves current code again. The caller's status
snapshot and existing provider/callback reads are not cached by this scope.
This adds no data cache, bridge operation, semantic owner or provider route, and
does not change scheduling authority.

**Bounded Goal portfolio reads.** `goal_portfolio.py` now joins the existing
executable-revision request scope around the complete portfolio read. CLI,
Chat context and manager inspection callers reuse that scope across status and
per-Agent quota reads. Nested scopes join it; the next portfolio read resolves
the current executable again. Registry, provider and run-history reads remain
live, with their existing scope, limits and change detection. This is bounded
caller adoption: no new bridge, data cache, semantic owner or provider routing.

**Receiver Inbox read transaction (2026-10-19).**
`loopx/control_plane/collaboration/inbox_read.ts` now composes local source scans, pagination,
Goal-instance admission, receiver and peer-return read receipts, and unfinished
delegation context through the existing typed owners. Turn-start observation
uses a read-only request. Receiver reads without a pending Host provider commit
their local read receipts in that request. Actual Core Todo, workspace-input and
operation-ticket providers remain explicit Python IO; finalization reacquires
the Goal lifetime guard and rereads entries under the shared request fence.
Reading still grants neither adoption, consumption nor execution authority.
The old Python scan/composition loops and five fine-grained RPC registrations
are removed. The legacy Inbox read imports and tracking/presentation receipt
views retain thin native facades; their exit is migration of those remaining
Python consumers. Existing return-display file IO retains its Python adapter
and the shared persisted delivery vocabulary. Large pages reuse the shared
private snapshot transport. Normal runtime IPC, installed
HTTP caller parity and complete default-SQLite CLI performance remain separate
qualification gates. This source cutover does not certify R1–R3 or the complete
asynchronous collaboration lifecycle.

**Inbox CLI caller adoption.** The normal `manager-inbox` command family now
uses the existing selected-command parser, shared dispatcher and executable-
revision request scope. The full compatibility CLI reuses that same dispatcher;
its duplicate Inbox branch is retired. Both paths retain the existing parser,
handler, registry/runtime resolution and native-controller guard. A command
resolves executable identity once while source records stay live reads under
their existing locks; the next command resolves the current code again.
Existing TypeScript semantic owners, bridge operations, receipt formats and
Python provider IO are unchanged. This is Stage 3 caller adoption, not another
leaf migration, a new result store or completion of R1–R3.

R1–R3 also consume the typed kernel through the App, not only CLI settlement.
The [App/inbox integration plan](app-conversation-and-async-inbox-v0.md#ts-and-generic-async-inbox-migrate-with-the-user-path)
orders caller fixes, characterization, one complete async lifecycle cutover,
real-adapter recovery and deletion. Reuse Chat ingress, Agent-neutral collaboration
and operator-inbox owners; extract Lark-independent pending/replay/disposition
rules while retaining provider IO, authentication and delivery formatting.
Managed and attached paths preserve one execution driver and existing request
identity. No second inbox store, per-field bridge expansion or full rewrite is
required for the first App outcome. These are planned product consumers of
T0–T4, not additional provider promotion or completed migration claims.

Requester-scoped delegation inventory now composes page readback in
`collaboration/delegation.ts`. Python retains bounded address scanning, requester
registration and fresh `Delegations.read` IO, including canonical acceptance and
artifact checks. TypeScript validates page order and item observations, selects
the next cursor and reports completeness. The per-item projection RPC and Python
page decisions are retired: query admission and final page projection use two
requests per page; provider reads and validation calls remain. The existing
private snapshot transport carries complete pages above the inline wire budget.
CLI, MCP and Goal Chat keep their existing live-page contract. Async lifecycle
cutover and receiver-adoption qualification remain separate.
The same page reduction now seals actual directory/operation read times through
the existing `projection_envelope.ts` owner. Completeness is scoped to
`requester_page`; unreadable operations alert, while shown/available counts
disclose remaining pages. Replay preserves the original observation time.
Each page reuses the existing executable-revision request scope; operation
records remain live reads, and the next page resolves the current code again.


Manager result return now uses the existing `collaboration/return_delivery.ts`
transaction for admission, provider-attempt checkpoints, retry/verification reduction
and atomic delivery receipts. The two Python exact/legacy delivery coordinators
and the private attempt-normalization RPC are retired together. Python retains
original Chat/authority observations, Host fences and real provider IO. Bounded
scan hints are rechecked under the write lock; an accepted provider attempt is
persisted before verification, without a second queue or a Python decision fallback.
Original request/result/route identities, historical codecs and public readback
remain. This implements one R3/T1–T2 return transaction cutover, not Inbox acceptance,
source-grant migration, installed adoption or live-provider qualification.

### Todo read transaction source checkpoint

Todo mutation preparation now reuses the existing
`coordination.local_authority.todo_read` owner for completion/supersession preflight,
validation-revision CAS inputs, create-replay declaration recovery, update publication
recovery and external-wait diagnostics.
Python receives the full selected record instead of all Todo records; TS still
loads and validates the complete provider snapshot. The adapter checks the source,
target and revision envelope, distinguishes a missing target from unavailable
authority, and uses the existing private snapshot transport for large records.
No RPC, business-rule owner or write transaction is added. Revision receipts,
expected digests, lease admission and replay semantics remain with their existing
owners. Complete Markdown delivery and archive revision reads still use full
snapshots. File/SQLite source checks cover selected-record transport and records above
the ordinary 8 MiB response limit; this is a transport reduction, not indexed
provider access, installed qualification or an end-to-end latency claim.

`todo.read` now composes canonical provider reads, full-source resume and
succession evidence, standing decisions, both role summaries, selection and the
public result through `todos/read_projection.ts` and `todos/read_transaction.ts`.
Ordinary canonical queries use one request. Large result continuations retain
one observation and result digest; changed results refuse rather than combining
pages. Dependency and closure decisions still use the complete source.
Python retains registry, document/material IO, independent Vision-wait consumers
and compatibility exports. Its replaced summary, filter and result coordination
is retired. Persisted completion spellings use shared token data and compatibility codecs
without scalar RPCs;
Vision-wait state projection now composes typed resume planning, current-agent
blocker eligibility, causal lineage coverage and result assembly in one TypeScript
effect. Python retains source-snapshot encoding, result validation, historical
wait-state decoding and independent consumers.
`todo.summary.project`, `todo.completion_state.normalize` and
`todo.completion_state.require_metadata` are retired after their production
callers exit. Existing semantic owners execute in process inside the transaction.

Native summary composition now passes rows and succession records directly.
The retired summary RPC's request versions, column codecs and unused handoff
carrier are removed. Full-source succession, field, frontier, lane and closure
checks stay with their existing owners; public read and summary outputs remain
compatible.

CLI query results carry a query-scoped `projection_envelope`. A read grants no
execution, acceptance, lease or mutation authority. The shared wire and private
snapshot budgets are unchanged. Oversized Python facts use an owned temporary
source, not another durable store; complete results use digest-bound pieces.
Envelope coverage counts the complete matching source before display limits.
Hot, limited and thin views report their final displayed count separately;
display truncation alone does not create a source omission or alert. Exact
detail reads count their returned Todo rather than the removed list view.
Remaining historical/source adapters still name their actual IO and crossings.
Python source codecs and transport now share the existing
`todos/goal_todo_projection.py` module. The separate Python `read_projection.py`
is removed; the independent py/ts twin budget stays at 43. Current host oracle
observations remain with the existing acceptance owner.
The unchanged 18-row Todo output matrix adds 783–854 JSON characters for source
freshness and omitted-work coverage; Markdown is unchanged. Only the first
envelope schema transition receives a 896-character allowance on the three
measured Todo query views. Existing absolute ceilings and later growth limits
remain in force. These are controlled-transport output measurements.
Ordinary reads retain main's canonical-authority requirement; unmigrated Goals
receive the existing migration cause instead of a Markdown fallback. Empty
optional metadata bypasses exception-based normalization in the compatibility
reader; supplied values still use the existing validators. Objective-only
acceptance observations remain visible without configured checks.
Canonical summaries prepare recovery history only for role groups that contain
a resume condition. Succession still uses complete active and archived lineage.
Role summaries reuse request-local lineage facts and the succession owner's
existing context fields. That owner validates and indexes the complete graph
before materializing requested evaluations. Source fingerprinting hashes every
admitted byte and rechecks freshness; sequential reads avoid a thread pool. On
POSIX, a private per-user digest keyed by release, interpreter and complete
source metadata lets later processes skip reopening unchanged sources. Only
sources unchanged for two seconds are recorded; a key mismatch or untrusted
record rereads every byte. A different file matching size, mtime and ctime,
such as a retargeted symlink, or a filesystem that does not maintain ctime can
hide a change; other hosts reread in every process.
Healthy read commands use canonical registry/path owners and defer mutation
error imports until needed.
Exact detail queries push selection into the existing source projection after
complete source validation. Queries that report unfiltered counts retain the
complete first projection.
The output measurements above retain their original controlled-transport scope.
[#6874](https://github.com/loopx-project/loopx/pull/6874) records the original
normal-IPC, package and complete-command evidence. Follow-up measurements apply
only to their reported revisions.
Historical performance failures remain failures; neither fewer RPCs nor codec
CPU savings waive the full-CLI gate or establish R3/D2/D3 adoption.
The current warm-request miss remains an owner review hold. A passing full-CLI
comparison does not waive the 2 ms target.


<a id="current-delivery-frontier-2026-10-02"></a>

## Current delivery frontier (post-merge, 2026-10-16)

Contributor-led [#6396](https://github.com/loopx-project/loopx/pull/6396) landed
as `a4483aaece5bc74ec3f969fd067229487022401b`, with final PR head
`404433aee47d6efd92f26202eddbef67831f1036`. Their complete trees match. The
C1/T4 normal-Markdown-writer cutoff includes the fork supplements, the native
Core-version repair and [valuable #6366 obligations](../../reference/local-authority-provider-selection.md#retirement-proposal-reconciliation).
Canonical mutation, creation, team-plan, Monitor and lease consumers reuse
existing typed owners. Ordinary writer and capture-producer deletion is
implemented on main; do not derive another deletion task from older inventories.
The compatible 1.4.2 release preceded this merge. The landed `2.0.0a1` source
boundary is distinct from a released 2.0 cutoff or qualified default.

New execution/configuration targets share `ExecutionHandoffMode`, derived from
`EXECUTION_HANDOFF_MODES` (`soft_claim` / `hard_lease`). Historical `HandoffMode`
and receipt codecs still recognize `legacy`. The typed policy owner refuses
fresh legacy execution, acquire/maintenance and current-proof grants, including
delegation launch/resume; exact original-operation recovery, release and reviewed
backed-up migration remain supported. File is still a canonical provider;
storage conversion, policy migration and Goal-lifetime adoption are different
operations. No active Goal is migrated by this checkpoint.

[The post-merge evidence update](https://github.com/loopx-project/loopx/pull/6396#issuecomment-6208115093)
separates executed revisions from the final combination: native repair source
`bf8372b1e` and incorporated `286624b94` have the same complete tree; later main
synchronizations match their automatic merge results, including #6597's native
preview-recovery repair. Graph/tree equivalence does not execute the final
combination. Prior approvals, real-backend results, installed artifacts and
failed/untested cases retain their original revisions and applicability.

Follow the [existing R5 delivery sequence](loopx-overall-roadmap-v0.md#post-6396-delivery-plan):

The [planned Agent transfer refinement](complete-state-recovery-v0.md#planned-agent-transfer)
sets the proposed product priority: move work and continue it in the destination,
with the necessary installed upgrade/admission companions below. Select TS
changes from actual breaks in that whole journey; do not advance a language or
capture-field series as a substitute. Source-available transfer and unavailable-
source disaster recovery keep distinct qualification. This does not authorize
either activation or claim that a transfer is implemented.

1. Close T4/C1 and D1 adoption on pinned final-main source and normal installed
   CLI/App/affected Host entrypoints: complete data, fresh and stale proofs,
   original-operation retry, interruption, later writes and reversible migration.
   Inspect retained transports by actual caller; native in-process adoption must
   delete its obsolete crossing, rather than adding per-field bridges.
2. Extend complete-recovery M2 capture evidence and M3 controlled adoption with
   the existing Goal/provider/effect owners. Ordinary import and readable inert
   backup are not Goal-lifetime or external-effect reactivation evidence.
3. Continue the existing D2/D3 qualification separately: matched complete-command
   costs, formal volume/elapsed evidence and supported release profiles. New-Goal
   SQLite/hard-lease selection already exists in source; qualify that behavior
   rather than rebuilding the selector or announcing an unqualified default.

Permanent Markdown document/display IO, historical readers and outstanding
receipt/outbox disposition remain obligations. Delete another adapter only with
its last real caller or an explicit compatibility exit and affected real-path
validation. Use the [retirement ledger](ledger/shared-goal-authority-state-provider-v0/2026-09-28-retirement-cadence.md#current-candidate-checkpoint)
for current ownership; the dated evidence below is not a new work queue.

Checkpoint moved to the execution ledger: [1.x prerequisites through 2026-10-12](ledger/typescript-control-plane-migration-v0/2026-10-12-1x-prerequisites.md).

## Native authority qualification and prototype retirement (2026-09-26)

The coverage-only Python coordination executor, head codec, File provider and
bootstrap bridge are retired with their last example/test callers. Stage 0 now
runs complete native File/SQLite conformance rather than the obsolete Python
provider. The existing TS domain owners and shared fixtures are reused; Python
`authority_core.py` remains a live adapter and is not removed. This is an early
bounded T4 deletion slice, not default cutover or all Python retirement.
[Coverage, behavior differences and format boundary](../../../examples/shared-goal-authority-e2e/README.md#native-qualification-and-prototype-retirement).

## Todo event retirement (2026-09-25)

PR #5054 replaces its original event-writer capture proposal with removal of
that experimental Todo source. `events.jsonl` is no longer projected, overlaid,
backfilled or used for completion. Nonempty default/aliased sources are refused
without changing their bytes; empty/absent sources permit the Markdown path.
Promoted Goals continue reading their selected provider even if stale legacy
files remain. The supervisor uses its own local-private experimental log.

This closes the *retired source* branch by deletion, not by claiming event-writer
capture was qualified. Whole-Goal migration/rollback and default onboarding
still require their existing acceptance; this change does not make all Python
writers or PostgreSQL deployment ready. Do not add a replacement event capture
PR to the remaining work. [Decision and exits](ledger/shared-goal-authority-state-provider-v0/2026-09-25-todo-event-retirement.md).

## Observation writer retirement (2026-09-24)

The obsolete Python post-commit observer and TS observation commit path are
removed together. Existing runtime-shadow outbox rules remain the sole capture
owner; source adapters do not resample into a second authority. Old settings
are recognizable, inactive and explicitly clearable. This is deletion of an
obsolete path, not a claim that remaining Python business writers or the
reference executor are retired. [Delivery inventory and transition](ledger/shared-goal-authority-state-provider-v0/2026-09-24-observation-retirement.md).

## Cross-RFC execution priority (2026-09-16)

[Roadmap](loopx-overall-roadmap-v0.md) R1–R5 are current product consumers of T0–T4, not another migration ladder. The team confirmation path now uses `work_items/team_plan.ts` for preview, batch planning and immutable operation identity, plus the existing AuthorityStore receipt/CAS boundary. Python retains public-safety and legacy Markdown IO adaptation; the per-lane writer loop is retired. The R1 checkpoint records the delivered assignment/retry delta and remaining receiver/execution boundaries.

Retain T0 caller/parity inventory, T1/T2 transaction/effect convergence, T3 complete-source consumption and T4 deletion conditions. #4472 is merged; inspect `todos/public_update.ts` and actual callers before rebuilding Todo update. Converge new team domain rules in existing typed work-items/collaboration ownership; Python retains input/IO adaptation. R1 independent counterexamples and real-path verification gate delivery. More leaf RPCs, enums or files are not migration payoff. Shared-authority retains D1–D3.

## Current implementation facts

Long-history closeout now reuses byte-verified TS receipt prefixes and the
single committed-monitor rule. Python retires its duplicate run-log scan and
adapts Todo facts only; lost queries are distinguished from ambiguous writes.
This is bounded retirement within closeout, not complete Python removal.
[Delivery and limits](ledger/shared-goal-authority-state-provider-v0/2026-09-24-default-cutover-reconciliation.md#long-history-closeout-this-repair-and-its-remaining-boundary).

Promotion admission now binds complete sources to a current registry witness
and rechecks it inside the TS lock scope. Saved execution retains the reviewed
handoff policy, and failures report durable fence presence. Recovery of a
committed operation still follows its original fence/receipt instead of requiring
the retired source to become valid again. This repairs demonstrated L7/L8
integration defects; it neither recounts shipped capture nor flips global defaults.
[Operation and boundaries](../../reference/reviewed-coordination-promotion.md).

Canonical collection transport now uses snapshot-bound, byte-bounded TS pages.
The same `canonicalTodoCollection` owner validates both the retained direct list
and paged reads; Python assembles complete pages and preserves the caller shape.
This replaces the one-shot cross-language read without raising its 2 MiB budget
or duplicating Todo/acceptance semantics in Python. Concurrent revisions fail the
whole read; File read opening cannot create a missing authority. See the
[paging contract](../../reference/canonical-snapshot-pagination.md) for limits
and cost. The current shared-authority inventory separates shipped pagination
from open implementation work and D1–D3 qualification.


Canonical command observation now has one typed receipt/head boundary. Team,
Todo creation/edit/claim/terminal/archive, Monitor, lease maintenance and Goal
acceptance recheck receipts after the head read before interpreting new state.
This repairs same-operation races without provider API changes, write retries
or a Python copy of the decision. Standalone and atomic claim acquisition share
current lease proof; renewed proof is returned without rewriting history, while
retired execution and unavailable current authority cannot return stale success.
This closes a concurrency/current-proof slice of L2/L3, not whole-Goal migration,
default onboarding, contributor-owned SQLite D2 or T4 Python retirement. The
[operator contract](../../reference/canonical-lease-renew.md#commit-retry-and-readback)
distinguishes historical results from present execution.

Handoff-mode transition now shares typed ownership facts and an explicit
valid/invalid previous-mode state across legacy and canonical paths. Python's
blocker classification, artificial previous mode and whole-text rewrite are
removed; its retained boundary is source projection/locking and capture IO.
The legacy scan refuses retired nonempty event sources, and canonical mode receipts reuse
command recovery with strict historical decisions. Full-source snapshot and
real-provider validation guard this T1/T2 replacement. This closes a rule and
caller discrepancy, not a whole default-cutover package; use the current
reconciled inventory for remaining work. [Changed behavior and recovery](../../reference/handoff-mode.md).

Terminal review and validation now converge in the existing TS terminal owner.
Agent completion and Monitor stop reuse Chat's canonical receipt-first recovery
and display acknowledgement; v2 binds validation continuation to its source
revision and resolves private declarations only after admission/replay. Python's
separate terminal review selection and eager declaration sequencing are removed.
This closes a T1/T2/L2 terminal caller family, not the remaining leased metadata,
executor fences or T4 retirement. [Semantics, crossings and rollback](../../reference/canonical-terminal-review.md).

Canonical completion now resolves linked-successor role/status in that same
transaction head. Python forwards the declared IDs and registry intent without
copying the full Todo collection or joining an earlier snapshot into the policy.
Existing receipt replay returns its original policy even after linked work
changes. This retires the canonical Python join; the unpromoted writer's actual
source reads, private validation adapter and historical receipt contracts remain.
No crossing or provider/default change is added. [Source and recovery boundary](../../reference/canonical-terminal-review.md#linked-work-source).

The canonical supersede CLI/facade now forwards existing-successor links to that
same terminal owner. One commit links already declared replacement work, retires
the predecessor and releases its original lease, replacing the earlier
link-update then supersede sequence. Receipt recovery, source/actor/lease fences
and one-way display delivery remain with their existing owners. No new Python
decision owner or writer is introduced; unpromoted Markdown's new direct-link
option fails closed. This narrows a T1/T2 recovery cost, not T4 retirement,
default-provider qualification or a new frontend lifecycle journey.

Linked User completion now has one typed owner, `todos/user_completion.ts`.
The terminal transaction commits exact-target scope consumption, reject/cancel
outcomes and conditional resume with its own completion/receipt; the Markdown
adapter invokes the same plan once instead of applying Python rules and making
per-scope RPCs. This repairs a reproduced native-provider omission rather than
assuming a migrated terminal serializer closes the caller. The shared mixed
fixture covers concurrent CAS loss, lost response, replay and a remaining User
blocker across File/SQLite/PostgreSQL. See [semantics, callers and compatibility](../../reference/canonical-todo-completion-update.md#linked-user-completion-effects).
T1/T2's linked User completion slice is closed; the remaining L2–L9 program and
whole-Goal default remain unqualified.

关联 User 完成的决策消解、拒绝/取消和条件恢复统一归属 TS，并与完成回执原子提交；
旧 Markdown 适配器只传一次完整快照并执行计划，删除重复 Python 规则及逐 scope RPC。
这修复了原生 provider 漏掉联动的真实缺口，仅关闭 T1/T2 中这一完整调用链，不能据此
宣布 L2–L9、整 Goal 默认切换或全部 Python 删除完成。

Canonical create/claim/update/Monitor poll/terminal transactions now share
`coordination/authority_source.ts`; Python adapters bracket registration/grant
projection through `authority_registry_source`. The original witness survives
external validation and is checked before new effects/commit. Historical receipts
retain their identities; claim replay separately preserves current acceptance.
See the [versioned witness contract](../../project-agent-todo-contract.md#canonical-registry-source-witnesses).
This closes the registry-fact boundary across these T1/T2 callers, not the whole
migration, local default cutover, task-lease source protocol or shared transport.


The projection-delivery stage now closes the cross-language boundary: typed
TypeScript mutation results and the Python compatibility provider share the
same four-state contract (`pending`, `delivered`, `current`, `not_required`).
Provider readback is validated before acknowledgement decisions, and the
end-to-end causal chain is covered by a shared composition fixture. This is a
completed delivery stage, not a promotion of Markdown or a claim that the
remaining lifecycle writers have migrated.

The same stage also removes duplicated Python read policy around that boundary.
Task-class resolution, title-aware actionability, dependency readiness, agent
eligibility and canonical Todo read records have one Python semantic owner
while TypeScript remains the transaction owner. Priority authoring and ordering
now share `todos/priority.ts`; Python compatibility readers consume its generated
vocabulary and legacy grammar instead of maintaining independent patterns. The old
projection module is an import-only compatibility facade. This keeps the
replacement-first rule intact: compatibility remains available, but it cannot
silently become a second semantic implementation.

The priority-intent slice connects CLI add/update/clear, reviewed Chat edits and
the Dashboard selector to the existing typed Todo transaction. Text-only edits
preserve priority; conflicting declarations fail before writes. P3/P4 ordering,
legacy decorated labels and successor inheritance share the same owner. See the
[caller contract](../../project-agent-todo-contract.md#priority-intent). Real CLI
File/SQLite readback, isolated PostgreSQL and the shared complex fixture qualify
this boundary. It retires duplicate priority knowledge, not the remaining T1/T3
callers, Python compatibility IO or the D1–D3 default-cutover gates.

Native update now composes `todos/public_update.ts` for a bounded nonterminal
planning intent (status, evidence/reason, resume/clear and successor links),
against the same complete canonical head used for authority checks and CAS.
The separate intent namespace preserves raw text/note limits and old receipt
fingerprints. The v2 transport carries lifecycle grants, the authority reason,
a registry source witness and optional reviewed provider revision; v0/v1 requests
retain their established identity and cannot smuggle these new obligations.
`todo_update_admission.ts` composes the existing lifecycle/lease rule owners;
Python projects registry facts, transports intent and drains the display outbox.
Chat Todo and Monitor nonterminal previews execute the same update as apply,
bind canonical revision/registration rather than Markdown, and reuse one operation
ID after response loss. Historical recovery precedes current admission; projection
recovery drains the current head. Failed delivery stays recoverable on a reloaded
Dashboard. Cadence timestamps are derived in the TS transaction, not regenerated
inside Chat retry intent. Monitor preview no longer claims validation without
running it, and Chat does not claim verified display for a pending outbox.
Lease ownership/requirements/status transitions and terminal/observation effects
retain their own owners. This closes a reviewed-edit T1/L5 journey, not all T1,
provider defaults or promotion. Registry witnessing is an optimistic source check,
not an atomic transaction spanning registry configuration and provider storage.

Provider-first text/note updates now accept the active execution key and lease
version through the existing terminal fence, with automatic acquisition and
delegated overrides disabled. The same provider revision guards the edit and
receipt; the lease is never mutated. Explicit `--update-operation-id` supports
CLI retries with unchanged proof and intent, including historical replay after
expiry or transfer. Missing/stale proof and historical inactive leases fail
closed. No-proof receipt fingerprints remain compatible. This is the bounded
#4152 lease-fence slice, not full T1 metadata or T2 effect closure; legacy updates
without these options remain unchanged. See the [Todo contract](../../project-agent-todo-contract.md#lease-fenced-canonical-textnote-updates).

Monitor metadata authoring and poll transitions now share `todos/monitor_metadata.ts`.
Public update composes that owner inside its existing field-plan request; cadence
calculation stays in-process instead of making two additional scheduler RPCs.
The Python observation/replay/counter/scope/boundedness rules are retired. Create
and the low-level Markdown add codec retain a metadata-plan adapter; this is not
the complete T1 transaction or T2 atomic monitor-plus-successor commit.

Intentional corrections: older observations cannot rewind state merely because
either effect ID is absent; issue-fix grouped membership updates use the locked
observation path and advance generation when a material result hash changes.
New counters reject negative or unsafe integers. ISO dates are calendar-checked;
the codec retains Python compact/week-date forms, offset seconds and microsecond
ordering without rewriting history. Lifecycle/ownership admission now precedes poll
diagnostics, so an unauthorized request cannot use malformed metadata to avoid
its authority rejection. Exact replay, same-second unkeyed polls, explicit
clears and legacy boundedness exemptions remain. The plan grants no permission,
receipt or promotion; Monitor planning is not added to native update by this slice.

Public Todo add/update now resolve role, continuation binding, gate scope and
deferred-condition requirements through `todos/authoring_scope.ts`. Python's
`write_policy.py` and duplicated scope selection in `todos.py` are retired;
the Markdown codec keeps only its early class-check adapter. Materialized
terminal successors share the resolved-scope invariant without draft inference.
Intentional corrections: explicit global/lane scope outranks author defaults;
explicit conflicting binding is rejected rather than overwritten; global gates
are never inferred from actor identity or `goal_bound`. Existing omitted scope,
completed-history repair and lifecycle/lease permission boundaries remain.

This closes T1's authoring-scope prerequisite, not the whole update transaction.
Remaining metadata expansion and validation/effect closure are T1/T2 work.
Native update retains its raw text/note allowlist alongside bounded planning intent;
legacy codecs/locks/writers still have active callers and are not retired here.

A checked-in generator validates the language-neutral contract and emits
deeply immutable Python/TypeScript bindings, including the native domain and
projection sections. Both runtimes import these bindings; CI checks source
parity and rejects stale generated files. This removes duplicate contract
loaders without changing Todo semantics or promotion policy.

The coordination path uses one language-neutral
`coordination_state_contract_v0.json`. Its native `TodoDomainRecord` keeps task
semantics, including `archive_state`; `TodoProjectionMetadata` contains
`source_section` and optional `index`. The TypeScript reducer and provider-first
collection reader accept the separately versioned native domain manifest;
native creation, archival, receipt replay, and store reopen are tested without
Markdown metadata. Python only adapts the typed read result to the compatibility
summary. This is a contract checkpoint, not a completed CLI lifecycle cutover.

### Lease acquisition and lifecycle convergence (2026-09-18)

Standalone acquire/takeover and maintenance now share the local provider/source
fence. `task_lease_acquire_decision.ts` owns acquire admission and materialization;
legacy acquire and canonical atomic Todo claim reuse it. `task_lease_state.ts`
provides full canonical facts, including archived-holder exclusion from scope
conflicts. Python sends registration facts through one native request, without
reconstructing the canonical Todo/lease head. Generation exhaustion fails closed.

An acquire receipt alone is not current execution authority: exact create-CAS
retry recovers the original decision and verifies the current owner/key/epoch;
renewal returns current proof while expiry/release/transfer cannot revive it.
Canonical completion can rebuild missing Markdown display through the existing
outbox. Real CLI, scale/native/imported fixtures, process loss and four-arm
read-only rehearsal cover the boundary. See [operation and compatibility](../../reference/canonical-lease-renew.md).
Executor-held external-effect locks, remaining L2/L4/L5 consumers, D2/D3 and
new-Goal defaults remain separate; this is not full L3 or T4 retirement.

### Local provider opening boundary (2026-09-13)

The provider-first runtime now has one typed local opening seam. An absent
selector resolves explicitly to the File profile (`source_authority=file_v0`);
the same handle reports SQLite when the qualified local selector is present and
can report PostgreSQL only through a service-owned factory. Runtime commands no
longer repeat provider construction or infer a PostgreSQL store as File from an
`AuthorityStore` implementation.

The selector carries only provider, goal, tenant, and store-incarnation facts.
It never carries credentials or a database client. Selected-provider failures
retain their provider source and fail closed; they do not silently fall back to
File or Markdown. This is the default provider boundary and TypeScript
ownership refactor, not a SQLite promotion, a whole-Goal cutover, or a
PostgreSQL service claim. Existing promotion, soak, retention, and writer-fence
holds remain unchanged.

Provider-first `todo update --text/--note` preserves claim-neutral correction:
a registered, non-excluded actor may edit an unclaimed active, non-completed
agent Todo, subject to its agent binding. It must not introduce `claimed_by`.
Another claim owner's Todo remains rejected. Only text/note may be patched or
cleared; governance fields and hard-lease execution authority are not granted.
The TS transaction owns eligibility, CAS, and receipt replay; promotion must
not turn a copy correction into a claim. Provider conformance covers both
native and v0 records, and the production CLI is tested without Markdown.

The default Markdown and explicitly promoted `todo claim` paths now share one
TypeScript claim decision for actor, registration, role, status, archive,
exclusion, and existing-owner checks; the Python legacy writer only commits
that decision while holding its lock. After explicit promotion, claim crosses
once into the same TS-owned
transaction for both native and v0 records. New claims require active, open
Todos and the current actor/lease checks. Exact operation retries recover the
original claim receipt before current-state eligibility; observation time and
current registration facts are not request identity. Replaying a receipt does
not renew a lease or assert current ownership. Successful non-preview
`no_change` also persists a terminal receipt under head CAS: storage revision
may advance, but Todo state, `updated_at`, and domain events do not change.
A structurally valid empty registration list permits historical replay, never
a fresh claim; malformed lists still fail. Preview remains zero-write, and
invalid preview booleans fail before provider access. The CLI still creates a
fresh operation id by default. On an already promoted canonical authority,
callers can opt into cross-invocation retry with
`loopx todo claim --goal-id <goal> --todo-id <todo> --claimed-by <agent> --agent-id <agent> --claim-operation-id <public-safe-id>`.
Reuse the same id and intent after a lost response; changed intent under that
id fails closed. A preview does not consume the id. The option rejects legacy
mode without writing or promoting anything; omit it to retain default behavior.
It grants neither a lease nor current ownership on historical replay. Combined
claim/lease acquisition remains follow-up work.

Promoted `todo add` is a native create
transaction on that same authority owner. Python validates the established CLI
arguments and adapts them once into the versioned domain record; TypeScript
owns duplicate identity, replay, actor/owner eligibility, CAS, receipt, and
projection-outbox mutation. Preview and the real subprocess CLI path are tested
after deleting the Markdown state file, so promotion cannot silently regain a
Markdown write path. Completion-validation argv remains typed data rather than
a shell-encoded compatibility field. Default, unpromoted goals retain their
existing Markdown transaction until their explicit promotion boundary.

The terminal-lifecycle stage package extends that boundary to promoted
`complete`, `supersede`, and role-scoped `archive`. TypeScript owns admission,
claim/lease fencing, successor validation, completion-policy reduction, CAS,
receipts, projection intent, and archive selection. Python projects registry
facts, executes an explicitly declared validation effect between typed
reductions, and drains compatibility projections; it no longer recreates the
terminal state machine for promoted goals. The canonical Todo stores only a
validation-required marker and declaration digest. Raw argv remains in a
0600 host-local sidecar and must match that digest on recovery before the
effect may run. Imported v0 Todos retain legacy `index` archive ordering;
provider-native records use durable completion/update time and Todo identity.
Historical lease files absent from the current Todo graph remain audit history
and are not projected back into the canonical live head.

Every non-preview terminal or archive entrypoint acquires the same per-goal
shadow-maintenance mutex used by bootstrap and rollback, then rechecks the
durable management state before opening the canonical provider. A lifecycle
write therefore cannot overlap a bootstrap/rollback transition or bypass its
write hold. After the durable promotion fence is present, a missing canonical
head is reported as a typed canonical-authority outage with an explicit
restore-before-retry recovery action. It is not relabeled as a legacy-writer
fence, and it never authorizes a Markdown fallback.

This stage is qualified with a three-arm rehearsal from one read-only,
production-complex snapshot: an immutable legacy baseline clone, an isolated
file provider, and an isolated real PostgreSQL provider. The provider heads
must match exactly and the legacy arm must match semantically after normalizing
the declared compatibility projection. For archive, that projection excludes
provider-retained archived records and their historical leases from the legacy
hot view, and ignores absolute imported indexes only after proving identical
per-role relative order. It never normalizes domain fields, archive selection,
active leases, or non-target records; the source snapshot remains unchanged.
The versioned rehearsal command lives in
`examples/control_plane/authority-three-arm-rehearsal.py`. A deterministic
public-safe scale fixture exercises
the same status mix, current/retired leases, standing decisions, validation,
successor, replay, concurrency, archive pressure, and hard-lease fences in every provider suite.
That fixture is durable regression coverage, not a substitute for the current
read-only three-arm rehearsal.

From this checkpoint onward, every pull request that claims progress against
this RFC follows the
[production-scale fixture stewardship contract](../../development/testing-and-quality.md#production-scale-fixture-stewardship--生产规模-fixture-维护契约).
It declares fixture impact, exercises every affected provider arm, and keeps
the read-only three-arm rehearsal as a separate promotion gate.

- Checkpoint moved to the execution ledger: [Provider-neutral projection conformance checkpoint (2026-09-12)](ledger/typescript-control-plane-migration-v0/2026-09-12-provider-neutral-projection-conformance.md).
- Checkpoint moved to the execution ledger: [Canonical Todo presentation checkpoint (2026-09-12)](ledger/typescript-control-plane-migration-v0/2026-09-12-canonical-todo-presentation.md).

### Quota Todo source selection (2026-10-21)

Quota source and planning-inventory reads select the preferred available summary
before invoking the existing typed projection owners. Canonical/legacy precedence
and an authoritative empty selection are preserved. Unselected rows no longer
cross the runtime transport; malformed unselected rows cannot block a valid
selected source. A selected-source projection failure still propagates without
adopting the other source.

The duplicated planning adapter and discarded projections are removed. Python
retains compatibility source selection until its quota and planning callers move
in-process. There is no new RPC, data cache or domain-rule implementation. This
bounded caller change requires complete-command SQLite measurements and installed
File/SQLite parity; fewer requests alone do not establish performance payoff.

### Long-goal persistence is part of the migration payoff

The product target is at least ten elapsed days per goal, not a short-lived
transaction demo. The shared-authority RFC's
[Section 7.2](./shared-goal-authority-state-provider-v0.md#72-ten-day-goals-local-storage-qualification-target-proposal)
owns the workload, performance budgets, retention and actual-soak acceptance;
keep changing capacity numbers there rather than duplicating them here.

Start a cohesive local-persistence slice alongside the provider-first Todo
caller: qualify an embedded transactional store (SQLite first candidate),
bounded live head/receipt lookup, crash-safe checkpoints and exact historical
readback. File-v0 remains the conformance/import baseline. Merely replacing
Python with TypeScript, swapping databases while retaining ever-growing heads,
or passing accelerated volume tests is not ten-day continuity evidence.
Local promotion waits for both volume and elapsed-time qualification; it does
not wait for a PostgreSQL service and never expires receipts at day ten.

Bounded caller recovery now has [claim argument guidance](../../reference/source-cli-entrypoint.md#claim-argument-recovery--claim-参数恢复):
one rejected invocation exposes missing/unsupported flags and preserves the
original argv bindings, without inferring executors or changing source/lease
admission. This stays in the existing CLI grammar/formatting adapter; TypeScript
retains claim authority. Real Legacy/File/SQLite retry and negative cases qualify
that boundary. Larger errors versus avoided help, actual model token/retry costs,
source-mode repair and short normal/full replan context remain separate evidence
questions; this does not close long-goal or provider-performance acceptance.
Material-closeout guidance now enters the existing settlement step before writing;
the shared [authoring example](../../reference/protocols/goal-vision-replan-contract-v0.md)
carries a complete evidence-linked continuation. Real CLI write/read negatives
qualify that guidance seam; avoided model retries and sustained cost remain open.

Vision prepare now collects independent numeric budget failures in its existing
TypeScript owner. Optional bounded request-error details cross the shared runtime
transport; Python renders them without duplicating validation. Limits, original
packet contents, first-error compatibility and pre-write refusal remain intact.
File/SQLite CLI rejection, corrected-packet readback and fixed-caller base/head
comparison qualify this recovery seam separately from model adoption, billing,
installed behavior and sustained long-horizon benefit.

### Delivery semantics: correctness before migration

The replan obligation outcome policy now lives in
`work_items/replan_semantics.ts`: required-outcome selection, vision-path and
terminal consistency matching, and the matching refresh input projection share
one owner. `work_items/progress_delta.ts` now derives semantic dimensions,
terminal coverage and evidence/blocker novelty inside that same qualification
request. Python retains shared observation/fingerprint normalization, history
codecs and persistence adapters; its delta and terminal-coverage rules are removed. This is a bounded rule
convergence, not a settlement-writer or store migration. Existing outcome
characterization precedes the move; the intentional correction is executable
authoring for all vision triggers, with real bound CLI closeout/readback and
negative qualification-scope cases. Checkpoint recovery and in-flight rules
remain in their existing owners; no new capability, provider or setting is added.

Known blocker qualification also consumes the host-projected coverage ledger.
Changing a Turn/work-item binding or refreshing evidence cannot make the same
blocker a new replan outcome. Python normalizes the observations; TypeScript
compares the complete normalized window and rejects identity reuse for every
replan source while retaining independently evidenced vision paths. Expanded
qualification inputs use the existing private snapshot transport without
truncating old claims. The qualify request count and input-error order remain
unchanged. Shared codecs retire with refresh writers, replan history/context
readers, external review and Explore evidence consumers. This
corrects false advancement admission; it does not add a blocked-wait settlement
route or certify Goal completion.

The finite refresh/checkpoint CLI and standalone replan qualification reuse the
existing managed-runtime request scope. It pins only the code revision: source
and provider reads, canonical writes, error ordering and Turn receipts remain
live and unchanged. Complete File/SQLite CLI qualification is required alongside
the native request measurements; fewer fingerprint scans alone are not payoff
evidence. Keep earlier tail failures and same-code A/A variability separate from
the current qualification in the PR validation record.

Replan decision context now follows the same boundary: `work_items/replan_context.ts`
owns scoping, chronology, repetition reduction, result/route diversity and bounded
coverage projection. Its Python codec reads the existing Goal and compact index,
normalizes historical observations and reuses the private snapshot transport.
The core Goal, scoped acceptance contract, evidence and uncovered frontier enter
one context; the standalone evidence command is retired. Selection reads beyond
the status display window. The readable view retains up to 24 distinct
observations, while writeback novelty checks retain complete available history.
Real CLI references, file/SQLite receipt reentry, wrong-scope/stale reads and
omitted-old-blocker rejection qualify this S3/S6 slice. Ordinary guard output
remains unchanged; the required-replan information budget increases explicitly.
This does not complete T3, qualify ten-day costs or establish S11 score gains.

The delivery-history boundary now treats `classification`, `health_check`, and
`recommended_action` as narrative. They cannot create or discharge a
follow-through obligation, prove an outcome, or classify delivery scale.
For example, `unblocked after dependency update` is not a blocker receipt and
`implemented network protocol parser` is not preparation-only evidence.

`control_plane/work_items/delivery_history.ts` now owns the complete delivery
history-to-obligation read projection: outcome, turn kind, scale, consecutive
streaks and follow-through. Status selects one bounded history batch before one
`work_item.delivery_history.project` request; quota's latest-run consumer uses
the same projection with one row. This adds a managed-runtime crossing where
Python previously decided locally, not one request per field or historical row.
The Python bridge sends compact typed facts, never narrative or evidence bodies;
display-only classification is attached after the decision. The replaced
`delivery_signals.py`, `outcome_followthrough.py`, turn-kind inference and status
streak wrappers are deleted. Existing TS blocker binding is reused. Python enum
codecs and the settlement writer predicate still have real callers and remain;
this is not a writer/transaction or provider migration.

The acceptance invariant is **narrative non-interference**: holding typed
fields and configuration fixed, rewriting narrative or adding an unvalidated
`compact_evidence` / `case_result` object cannot change delivery semantics or
its follow-through obligation. Classification remains visible as a history
label; no legacy prediction is retained without a concrete display consumer.

- Valid explicit outcome, turn-kind, and scale fields retain their meanings.
  An explicit blocker kind remains readable. A scoped typed blocked observation
  must pass the existing work-item/evidence binding before it resolves a gap
  into blocker writeback. A bare `outcome_gap` is insufficient.
- Missing or unsupported historical delivery fields remain unknown; unknown
  stops consecutive small-scale/outcome-gap evidence streaks and never counts
  as success or as an inferred failure. Missing outcome with no configured
  floor retains the `not_configured` presentation sentinel.
- New delivery claims use explicit enums through the existing writer APIs
  (for example `refresh-state --delivery-outcome ... --delivery-batch-scale ...`).
  State-only refresh remains legal without a delivery claim; this patch does
  not require every status refresh to declare progress. Existing write-time
  enum rejection, settlement evidence, quota, and gate checks remain in force.
- Follow-up claim validation shares one TS diagnosis with historical projection.
  New writes reject progress paired with preparation-only work, primary outcome
  paired with blocker work/typed blocked observation, and primary outcome paired
  with an explicit follow-through requirement. Historical conflicts remain
  readable as `unknown` plus `delivery_claim_conflicts`; persisted records and
  settled receipts are never rewritten. Partial progress and valid blocker
  writebacks remain legal. This is an intentional authoring/readback behavior
  correction, not a change to small-delivery policy or a new evidence validator.
  Refresh validates individual fields in their established order, then checks
  the normalized claim before registry access or lock creation. Invalid input
  therefore takes precedence over store errors, including in dry-run mode;
  state-dependent admission and writeback still share the same runtime lock.
- Delivery response is a separate typed read decision consumed by quota,
  handoff and work-lane projection. A scoped blocked observation exempts the
  historical outcome floor only while its canonical Todo has a positively
  identified pending resume target. Missing/invalid source, another actor's
  claim, exclusions and unbound legacy blocker labels cannot establish that
  exemption. Other runnable work remains selectable by the canonical planner.
  Unknown refreshes interrupt statistics, not Todo/replan obligations; no new
  persistent delivery ledger is added. Surface-only supervision and the
  independent small-delivery rule remain unchanged.
  This exemption requires the parsed target identity and a supported task class;
  monitor baseline, capability and PR repository/number also bind to the current
  Todo. Missing actors or stale/mismatched conditions cannot relax supervision.
  Incomplete legacy conditions remain readable, but are not positive wait proof.
- Legacy outcome-marker/hint configuration remains readable and preserves
  whether an outcome floor is configured. Its words no longer classify runs.
  No persisted history is rewritten and no new default-off flag restores the
  erroneous behavior. This intentionally changes status, handoff/review, and
  quota decisions previously derived from untyped historical labels.

The migration preserves independently characterized legal typed behavior and
validates real refresh/history/status/quota entrypoints, batch cardinality and
narrative non-interference. One intentional correction is separate from parity:
two invalid work-item identifiers must not compare equal merely because both
normalize to a missing value. Such observations cannot infer blocker writeback
or discharge a follow-through obligation. The remaining Python writer predicate
rejects that case too; no active history is rewritten.

The quota work-lane reader now also enforces this boundary. A historical run's
`classification` (or the status label derived from it) cannot select the
`dependency_observation` lane or replace a typed follow-through obligation.
Status compaction retains authored `progress_scope=goal|agent_lane` for its
existing ownership consumers; those values are distinct from the local
work-lane `dependency_observation` mode. An old run without an authored scope
remains readable and follows ordinary advancement unless typed Todo/monitor
facts require monitoring. Explicit local work-lane scope still works; due and
quiet monitor gates retain their typed behavior. This deliberately corrects
quota guidance for old labels, without rewriting run history or adding another
Python delivery-history decision owner.

Next, inventory writers still omitting material-result fields and retire obsolete
marker/hint configuration with an explicit compatibility plan. Exact legacy
lifecycle classification codes, history selection and unrelated cadence policies
remain outside this slice. Do not claim all writers migrated or all prose rules
retired. This read-policy closure does not displace the provider-first Todo
sequence below or wait for a provider cutover.

- Checkpoint moved to the execution ledger: [Legacy field-rule retirement checkpoint](ledger/typescript-control-plane-migration-v0/2026-09-09-legacy-field-rule-retirement.md).

### Next delivery sequence

The destination retains Markdown as a **permanent readable projection**, not a
second database. This RFC owns one typed business-rule/transaction owner and
its deletion payoff; the [shared-authority RFC](shared-goal-authority-state-provider-v0.md#next-delivery-and-parallel-provider-work)
owns durable truth, recovery, cutover, and projection delivery. Neither a fully
TypeScript CLI nor `loopxd` is a prerequisite for removing Python decisions.
An input adapter or external-effect executor may remain Python.

Objective serialization and readback now share the existing Goal metadata and
section owners; legacy registration compares decoded values and exact narrative.
This closes a presentation boundary without adding TS transport or moving business
authority. See the [document boundary](../../reference/protocols/active-state-structured-projection-v0.md#markdown-ownership-boundary).

The lifecycle-admission slice now uses `todo_lifecycle_decision.ts` for legacy
claim/update admission, delegated action/reason checks, ownership-holder routing,
and native complete/supersede. Native text/note edits and terminal transitions
reuse the preauthorized lease fence in-process. `authority_core.py` projects only
the live admission and terminal decisions; there is no standalone Python command
or effect-runtime handler for the fence. Mutation admission cannot complete a
Todo, and the in-process fence cannot grant actor authority or commit a change.
This deletes duplicate rules now, **not** the complete legacy update writer.
Field patches, omission/clear semantics, monitor/resume effects and validation
still need one complete update transaction before the writer can retire. Legacy
callers still cross the runtime boundary for admission and their locked gate;
this slice reduces semantic owners, not crossing count. Native transactions stay
in-process. Fold the remaining crossings into that complete transaction rather
than extending these adapters field by field.

The automatic-wait read model now qualifies all canonical witnesses before
display compaction. `pending_resume_count` extends the existing quiet path only
when it covers every waiting successor; clock-only frontiers use the earliest
deadline. The interaction adapter reuses the scoped notice-only classifier so
an optional user action does not replace that proven wait. Actual gates,
unknown sources, Turn bindings and strict monitor-poll identity checks remain.
File/SQLite CLI initial/replay, preserved state and no-debit checks qualify
this source slice; installed adoption and long-running Host behavior remain
separate acceptance.

The waiting/resume planning slice now uses `todos/resume_planning.ts` for the
complete deferred, resume-blocked, monitor-repair and blocked-successor selection.
Quota composes capacity evaluation with these lanes in one request per source summary, reusing the
existing TS resume evaluator in-process; vision-wait, agent-scope, frontier and
replan consumers use the same projection. The old `deferred_resume.py` rule owner
is removed, not retained behind a second implementation. The Python adapter keeps
the reader compatibility boundary, not claim/exclusion selection or wait routing.
Resume, route-continuation and succession-warning share `compact_projection.py`
for field omission and scope normalization; caller-specific text inference and
succession-only fields remain explicit. Priority rank normalization stays in the
resume adapter. This retires
one read-policy family, not the whole quota reducer or the monitor/lease writers.
Equal public sort keys retain source order; full counts precede display limits;
`monitor_changed` is not the legacy `todo_done:<monitor>` repair path. This
read-only result grants neither execution authority nor a lifecycle receipt.
The adapter exits when its callers consume typed Todo records in-process.

Resume condition diagnosis is now shared by the evaluator and planning owner;
agent-scope consumes the selected repair lane rather than reinterpreting target
type/status. Old compact inputs may recover omitted kind/class from typed
`resume_when` and the same snapshot's monitor records, never from narrative.
This refinement includes explicit behavior corrections: self-dependencies and
`todo_done` dependencies on unfinished monitors are `resume_condition_invalid`,
not ordinary pending waits. Completed historical monitor dependencies remain
satisfied; missing completion targets remain pending because absence in a
partial snapshot is not proof of an invalid dependency. Valid generation fences,
claim/exclusion, capacity and PR waits retain their existing semantics. Invalid
conditions cannot become exact blocked-successor waits. Monitor completion
repair stays visible and selectable only in the permitted executor scope.
No automatic conversion to `monitor_changed`, baseline reset, persisted-state
rewrite or new writer admission is implied. General add/update admission and a
generic repair action for every invalid condition remain separate scopes; this
is not a claim of zero behavior change or full Todo writer closure.

#### Command receipt and recovery ownership

At baseline `bfd1ec8db`, create, claim, update, complete/supersede, archive and
Monitor poll repeated envelope matching, result projection and post-CAS
readback. `coordination/command_receipt.ts` now owns those shared semantics;
command modules retain request normalization/digests, admission, payload
validation and mutations. `coordination/todo_archive.ts` owns retention,
separate from terminal validation and lease release. Internal callers import
that owner directly; the old module does not retain an unused re-export.

Intentional observable changes on these canonical command paths:

- An applied/ambiguous commit followed by unreadable receipt remains
  `ambiguous`, with `recovery.operation_id` and
  `retry_with_same_operation_id=true`. A read failure cannot erase possible
  durable acceptance. A thrown commit response receives one receipt lookup,
  never an automatic second write.
- A conclusive CAS conflict or failed commit remains that result if diagnostic
  readback fails. An exact historical receipt still takes precedence. An
  applied response with a missing receipt remains a protocol failure.
- Malformed create/Monitor result objects and update/terminal/archive change decisions
  fail with `invalid_coordination_command_receipt`; they cannot become successful
  replay/no-op through coercion or escape as an unchecked decoder error. Claim
  retains its existing receipt-error code and historical omitted-change codec.
- Read failures consistently include `changed=false`; this with an `ambiguous`
  status means no proven successful result, **not** proof that nothing was written.
  Identity-conflict and missing-receipt messages use shared coordination wording;
  their existing reason codes remain stable.

Existing request digests, receipt schemas, success payloads, no-op consumption,
lease/grant checks, permanent Markdown delivery and provider defaults remain
compatible. The production-scale fixture now drives all seven command operations
through normal, lost-response, unreadable-readback and thrown-response cases,
including replay after an intervening commit. Real File/SQLite/PostgreSQL and
NoKV transport conformance share that matrix. The three-arm read-only source
rehearsal also loses archive responses on actual File/PostgreSQL commits.

This removes duplicated TS transaction authority, not Python business writers:
no new bridge or RPC is introduced, and cross-runtime calls are unchanged.
T1 metadata/effect closure, T2 retained Monitor leases and D1–D3 qualification
remain separate work; the compatibility editor and other command protocols
retain their distinct receipt contracts. No Goal promotion is implied.

#### Execution cards after the current stack

This is a **conditional execution plan**, not a merged-status declaration.
At the 2026-09-09 checkpoint, #4053, #4117, #4129, #4122
(resume diagnosis/planning), #4134 (delivery history) and #4136 (claim diagnosis)
are merged. The canonical delivery-response follow-up targets that landed main.
Check their actual merge commits before starting. #4121 (SQLite candidate)
and #4101 (projection receipt retention) are independent candidates, not
implicit prerequisites or approved defaults.

Execute the first unclosed card below; do not start all cards or rebuild a
completed transaction. Keep the task ledger in LoopX state; this document is
the shared plan, not another per-agent checklist database.

**T0 — reconcile the landed baseline, inside the next implementation PR.**

- Fetch the intended remote base; record its SHA and each dependency's actual
  merged/not-merged status. Compare code, not just PR titles. If a dependency
  is open, use an explicitly selected stacked base or stop that dependent unit.
- Start from `coordination/todo_update.ts`, `todos/field_update.ts`,
  `todos/provider_update.py`, `todos/native_update_plan.ts`, `todos/line_update.py`,
  `scheduler/monitor_poll_writeback.py` and their public callers. These paths
  are under `loopx/control_plane/`. Re-resolve moved symbols instead of
  restoring removed compatibility wrappers.
- Produce a compact caller matrix: public operation, authority source before/
  after promotion, TS owner, external effects, retained legacy caller, and
  exact deletion condition. Update this section's completion facts with the
  implementation; do not deliver an inventory-only framework PR.
- When #4122 and delivery response meet, reconcile pending/invalid condition
  diagnosis in the existing resume owner. A missing target is not proof of a
  valid wait; readable historical pending state is not permission to relax
  supervision. Retire duplicate checks only after both contracts are tested.

**T1 — close the public Todo update transaction.**

User completion updates now compose the canonical edit planner and terminal
transaction, including original/edited authority, source-bound validation,
lease release and reviewed Chat recovery. The Python transport shares effect
execution and failure projection. This closes one remaining public caller,
not all T1 callers or the legacy writer. See [operation and compatibility](../../reference/canonical-todo-completion-update.md).

The current ownership slice closes promoted claim transfer, claim clearing and
executor-exclusion edits through this typed update planner. Normalization is
part of request identity, so replay cannot restore a superseded claim. A
lease-bearing ownership change remains a lifecycle operation, not metadata
authority; the legacy writer remains for unpromoted Goals. This is a bounded T1
closure, not completion of all Todo fields or Goal promotion.

Bounded prerequisite: `todos/public_update.ts` now composes authoring scope,
external-wait topology and Monitor/field planning over one locked source.
The public Python writer no longer sequences their leaf RPCs or derives the
Monitor wait baseline. Correction (2026-11-02): `update_source.py` had no
remaining caller and is removed; planning still requires complete compact
active/archive facts, never a display-limited inventory. A partial topology edit validates its
retained wait; copy-only edits preserve the original fence without re-arming it.
Explicitly clearing the condition still permits changing its former topology.
Locked completion proof is checked before this pure plan, so a stale proof wins
over unrelated invalid field diagnostics; no write occurs in either case.
This deletes orchestration, not persistence: lifecycle/lease admission, completion
effects, writer lock, capture and provider CAS/replay remain with their existing
owners. The internal terminal/import field codec still has actual callers and
does not acquire the public update policy. Native metadata expansion and T2
atomic follow-up are not fully closed. Lease-edit PR #4152 is merged; bounded
planning updates now reuse that fence and the existing CAS/receipt transaction.
Continue with the remaining field/effect inventory, not another update engine.

Work-requirement editing was first closed for non-Monitor Agent Todos without a
retained lease: `action_kind`, `task_domain`, `task_repository`,
`required_write_scopes`, `required_capabilities`, `target_capabilities` and
`explore_result_node_refs` use the existing v1 planning transaction. Public
legacy edits and native planning share `todos/work_requirements.ts`; Monitor
successor authoring and receipt verification reuse its repository/capability
codecs instead of retaining scheduler-owned copies. No new RPC or store is added.
Omitted/blank scalar input preserves state; explicit empty collections clear
requirements. Deliberate correction: invalid members, unsafe repository routes
and over-capacity Explore references reject the whole public update rather than
silently dropping requirements or truncating references.
SCP-style password-bearing userinfo is rejected too, including Monitor successor
routes; username-only Git transports remain valid. Unrelated historical
fields are not revalidated by a copy edit. Repository/capability aliases retain
one normalized replay identity. Requirements declare needed work, not a grant:
ownership, decision outcomes, generic raw patches, Monitor edits and leased
requirement changes remain fenced. The Python reader/bootstrap codec and legacy
writer still have real callers; this slice does not retire them or complete T1.
Next close ownership/decision metadata with their lifecycle admission and
validation effects, then the remaining leased Monitor transaction in T2.

Declarative decision metadata is now part of the same v1 planning transaction.
`decision_scope` is accepted only on `user_gate` records and
`required_decision_scopes` only on Agent Todos; both are normalized to the
public `decision_scope_v0` shape, deduplicated in first-seen order, and rejected
atomically when malformed or attached to the wrong role. Explicit empty
`required_decision_scopes` clears a stale dependency. `decision_outcome` and
`decision_scope_outcomes` remain effect-owned terminal state and are rejected by
the native planning boundary. The public planner also preserves omitted scope
fields instead of materializing nulls, so an unrelated metadata correction no
longer erases a retained user-gate scope. This closes the declarative metadata
part of T1 without granting approval, lease, completion, or promotion authority.

- Reuse the current provider text/note transaction, lifecycle admission,
  field-plan and completion rules. Enumerate actual public metadata edits and
  explicit-clear behavior before implementation; this is not permission to
  widen `UPDATE_FIELDS` to every stored field or admit terminal transitions
  through a generic patch.
- Deliver one coarse typed transaction covering admitted intent, actor/claim/
  exclusion/lease checks, field semantics, final validation, CAS and replay.
  Keep external execution/checkpointing outside pure reduction. Monitor effects
  that cannot fit safely remain explicitly unsupported until T2; list them.
- Delete replaced Python update decisions and leaf-RPC orchestration in the
  same PR. Keep the legacy codec/lock and compatibility writer while
  unpromoted callers still need them; do not claim full writer deletion.
- Prove omission versus clear, unclaimed copy correction versus privileged
  metadata, other-owner/lease rejection, no-op, invalid-input no-write,
  competing revisions, retry and lost-response recovery through the public
  command and affected real providers.

Monitor configuration now uses the existing native planning transaction as well
as the public legacy planner. A typed authoring codec owns target/cadence/due/
expiry/watch-only fields; observation hashes, timestamps, effect identities and
generations stay with the polling lifecycle. The Python duplicate field allowlist
and blanket native Monitor exclusion are removed. Configuration preserves
observation history and cannot retarget an already observed Monitor. The lower
import/observation codec retains its callers and is not exposed as a raw update.
Ordinary CLI/API edits, explicit clears, receipt recovery and the existing active
lease proof are covered; owner-confirmed Chat delegation and leased Monitor
polling remain separate incomplete paths. No configuration prose grants authority.

The local-default program is maintained once in the shared RFC's
[execution sequence](shared-goal-authority-state-provider-v0.md#execution-handoff-and-integration-order).
L1–L4 close mutation semantics before L5 consumer integration; L6/L7 cover
storage and capture; L8 qualifies whole-Goal migration; L9 changes new-Goal
creation defaults. Each package must remove duplicate decisions with its new
owner. A full TS launcher is not required: a bounded Python input/effect adapter
is acceptable while one coarse TS request owns the transaction. Do not turn
these packages into repeated leaf-RPC additions or bypass a retained caller.

Canonical lease request decoding now separates provider mutations from legacy held-fence requests with a discriminated union. The existing lease lifecycle owner composes explicit claim handover with its proven lease transition and one CAS/receipt; Python transports the opt-in and drains the existing projection. Shared registered-Todo restrictions remain the source and recipient eligibility owner. This removes legacy lock/PID/terminal-release parameters from canonical commands and completes the bounded claimed-work handover; automatic continuation/context delivery and executor-held external-effect fences remain separate. See [lease operation and recovery](../../reference/canonical-lease-renew.md#atomically-hand-over-claimed-work).

**T2 — close monitor writeback and its atomic follow-up.**

Bounded prerequisite delivered: `scheduler/monitor_successor.ts` owns successor
route validation and normalization for quota preflight, legacy writeback and
receipt verification. The Python route guard/resolver and the separate TS
receipt-default/capability interpretation are removed. Invalid capability entries,
malformed successor claims and follow-ups without material change fail before
the observation write; valid action/claim/capability aliases and Git transports
are compared as the same route at readback. The original wire observation still
owns the v0 replay digest; normalization must not silently invalidate pending
receipts. The node-independent repository/bootstrap codec remains separately
characterized, not replaced by a runtime dependency.
The native `coordination.local_authority.monitor_poll` transaction now commits a
lease-free Monitor observation and its requested independent successors against
one canonical revision, with one CAS and durable operation receipt. It composes
the existing generation, successor-route, User authoring-scope and Todo-create
planners. Public create and Monitor batches share create admission/duplicate
planning; target selection is shared by legacy preflight and native commit.
Unpromoted Goals now use the same typed batch planner. Their adapter holds the
existing Todo/promotion locks and atomically replaces the Markdown state with
the observation, both successor roles and an immutable operation receipt;
the three separate Python update/add calls are retired. Exact retry returns
the original identities after later rename, completion, archival or authority
promotion. Python retains parsing, legacy lifecycle admission, storage and
projection delivery. Fresh legacy batches now share canonical semantic-duplicate
admission: conflicting same-text work is rejected instead of silently updated.
The retained legacy registered-peer successor handoff uses an internal typed
policy without replacing the observing actor; canonical Monitor and ordinary
Todo creation remain actor-owned. Unknown owners fail before quota reservation
or business writes; exact committed receipts retain frozen admission after
registration changes without granting new execution authority.

Explicit semantic corrections: completed/archived Monitor targets are rejected;
target-key selection ignores finished history but never guesses between live matches;
successor authoring requires an actually advanced material-change generation,
not merely a repeated `material_change=true` assertion for the same evidence.
Retrying the original operation recovers the original successors instead of
creating new work. A fresh observation with no successor remains valid. User
gates use the existing actor-bound scope, never an inferred global gate.

The leased Monitor path now reuses the current nonterminal lease fence with
Todo metadata updates. Public `quota monitor-poll` carries the execution key and
version through its pending plan, canonical transaction and business receipt.
Observation, generation and independent successors share one CAS; the lease is
unchanged. Canonical due monitors are selectable again, but scheduling does not
grant mutation authority. Runtime time, not the supplied observation timestamp,
determines whether a fresh write's lease is active.

Quota preflight now freezes its admitted decision in a versioned pending receipt.
Recovery settles the original business receipt even after the Monitor becomes
not due or its lease is released; it never substitutes a new lease or re-runs
business effects. Proof-less v0 request identities and completed receipts remain
compatible. Old pending receipts without an admission basis retain current-state
admission and explicitly report when historical recovery cannot be proven.
See [Monitor observation and recovery](../../reference/protocols/quota-monitor-observation-receipt-v0.md).

Boundaries still open: registered-peer legacy assignment does not prove receiver
adoption or grant a lease; canonical cross-owner claims remain rejected;
unpromoted Goals retain their storage adapter and reject explicit lease proof.
New frozen quota plans identify the atomic legacy batch contract. Older pending
legacy effects without an immutable business receipt require reconciliation;
their original task identities cannot safely be inferred from mutable text.
Old canonical business receipts and completed quota receipts remain replayable.
Inline legacy operation receipts are retained with the state, including after
archival; their storage cost is not a claim of legacy persistence retirement.
Quota and business authority remain separate recoverable transactions. Canonical
commit success is independent of pending Markdown delivery. This does not finish
all T2 commands or authorize whole-Goal promotion.

- The retained issue-fix grouped Monitor caller now sends observation intent
  through the existing Todo update transaction (request v4). Observation,
  explicit reactivation, terminal-marker cleanup, generation and
  receipt commit together. Legacy and canonical updates reuse the same field
  and Monitor planners; no new RPC, raw patch authority or polling engine is
  added. A fresh post-completion observation advances the cycle even with an
  equal result hash; historical replay never reopens current work. Display
  retry also runs for unchanged groups, including priority-prefixed native text.
  See [observation updates](../../reference/protocols/quota-monitor-observation-receipt-v0.md#observation-updates-and-reactivation).
  Canonical retained-lease/hard-lease reactivation now retires the old execution
  in that same CAS; already-released history is preserved and a fresh execution
  must be acquired explicitly. `todo_monitor_cycle.ts` owns shared update/poll
  admission, removing their duplicate actor/lease branches and correcting their
  soft-claim disagreement. No new Python transition owner or RPC is introduced.
  Grouped reconciliation now plans the complete bucket set in
  `capabilities/issue_fix_monitor_reconciliation.ts`; Python retains ledger IO,
  public writer calls and display delivery. The caller acquires its own bounded
  execution for hard-lease observations/stops, rechecks the plan after acquisition,
  and releases only that attempt. Retry after an observation commit can clean up
  a surviving lease without repeating the business mutation. Reactivation remains
  a non-execution transition through the existing TS owner.
  Missing/malformed ledger evidence, duplicate active targets and older empty
  observations now reject instead of silently dropping or completing a target.
  Membership hashes preserve the original Python Unicode/ASCII encoding contract.
  Explicit runtime-root routing reaches every affected writer and readback.
  This is a complete issue-fix caller closure, not an atomic transaction over all
  buckets: earlier committed buckets survive a later failure. Unchanged retries
  may release their own interrupted execution and drain display. The remaining
  Python adapter is a real caller, not a removable compatibility wrapper.
  See the [operator contract](../../../loopx/capabilities/issue_fix/README.md#pr-lifecycle-monitor).
  Other lifecycle callers, external-effect execution fences, legacy
  persistence/capture and whole-Goal qualification remain separate.
- Preserve unchanged polling/reschedule behavior, generation fences,
  material-change successor deduplication and accountable settlement.
  A monitor remains non-executable delivery context; its independent
  advancement Todo is not the monitor itself.
- Delete the replaced Python transition decisions. External polling remains
  an effect adapter. Prove duplicate polls, crash between phases, races,
  failed effects, another actor's claim, and no-change no-delivery semantics.
  If a required command effect is still unsupported, hold whole-Goal promotion;
  never fall back to a Markdown business write.

**T3 — close remaining structured consumers, then remove their old reads.**

Periodic-report staging, live editorial fallback and approval retry now share
one canonical-first Todo source. Frontier and progress selection reuse the same
complete evaluated snapshot; missing/stale display cannot invent or hide work.
`capabilities/periodic_report_progress.ts` owns report selection and rejection
retry ordering, retiring Python selection/sorting loops. Offset-aware instants
retain microseconds, canonical archived rejection records remain effective, and
explicit runtime-root applies to both intent and Todo IO. Frozen editorial
requests retain their original basis. See [operation and boundaries](../../../loopx/capabilities/periodic_report/README.md#todo-authority-and-report-retries).
Native Vision-successor milestone staging consumes the existing typed accepted
replan obligation without requiring an optional monitor frontier identity, and
binds its ACK to the successor's persisted run, including same-second writes. Explicit frontier
receipts remain compatible. This qualifies the existing `refresh-state` report
producer; direct Turn hook adoption and historical frontier recovery remain
separate [post-writeback hook boundaries](provider-neutral-post-writeback-capability-hooks-v0.md).
This closes that T3/L5 consumer family, not D1 permanent display freshness,
D2 durability, D3 whole-Goal qualification or default-provider selection. The
remaining work is classified in the current reconciled inventory.

Direct Turn post-writeback composition now uses the original canonical Todo
transaction instead of reconstructing a frontier from the latest Goal state.
Refresh retains a compact planning-source anchor; TypeScript validates lineage,
revision and retained history, and terminal closeout resolves its distinct
operation/completion receipt through the existing owner. Python adapts those
facts into the existing periodic-report policy and drains hooks on first return
and replay without another primary effect or quota spend. File/SQLite public
CLI qualification covers default-off parity, optional-source failure, later
mutation and rejection of a superseded terminal stage. A genuine milestone is
qualified through the existing ordered CLI completion/refresh journey, including
exact recovery after a later Todo without repeating refresh or spend. Direct
Turn milestone delivery remains partial pending native accepted-successor
producer integration and its lawful replanning journey. Real PostgreSQL
qualifies the shared historical read. Large results reuse private snapshot
transport with its unchanged 64 MiB cap. This advances T3 source adoption, not
atomic refresh/Todo persistence or full D1–D3: legacy/unanchored source recovery,
the full PostgreSQL Turn journey and frontend/Lark delivery remain open under
the existing owners. See the [hook source boundary](../../reference/protocols/periodic-report-v0.md#post-writeback-hook-boundary).

Todo summary lanes and pre-limit work counts now share `todos/summary_lanes.ts`.
Python's lane classification and hidden-work inference loops are removed; quota
recomputes counts after scope selection and carries incomplete source knowledge
through compaction/reprojection. Public canonical Todo lists retain the same
revision's acceptance guard. Goal frontier now consumes that same work count
and typed pre-limit deferred readiness count, retiring its display-length
recount and unseen-row-as-blocked inference. File/SQLite CLI readback preserves
counts after Markdown loss; unavailable authority still refuses. Partial source
counts retain unknown coverage. See [count semantics](../../reference/todo-work-counts.md).
This closes the summary-to-work-lane/frontier count consumers, not every T3 source or D1
projection delivery; legacy codecs/renderers and other summary policies remain.


Goal Channel ownership observation now reads a complete canonical Todo/lease revision and shares one TS batch policy with the legacy adapter. It retires display-layer lease time/generation/conflict decisions and local-file reads after promotion. Empty, unavailable and truncated observations remain distinct; see [coordination observation](../../reference/coordination-observation.md). This closes the Goal Channel ownership reader, not other channel panels or whole-Goal promotion.

The D1 document-ownership slice gives readers, editors and projection one visible-region
and Todo-block boundary. It fixes fenced examples becoming real tasks, narrative after
an archive end marker entering history, and sparse imported ordinals or archived
priority labels blocking readback. Projection reuses durable atomic state publication;
an equal-byte retry syncs file and directory before reporting `current`. Narrative and
canonical records stay intact. This converges the retained Python presentation/legacy
input adapter; it adds no RPC or business state machine and does not change TS authority
transactions, provider defaults, SQLite D2 or D3 promotion requirements.
Handoff mode now shares a typed quiescence policy between the legacy adapter and one provider-neutral CAS/receipt transaction. Promoted show/set consume canonical mode and complete Todo/lease facts; the old Python transition decision is removed. Legacy state/lease locks remain until their last writer retires. See [handoff-mode operation and replay](../../reference/handoff-mode.md).

Task-graph topology now shares `work_items/planning_relations.ts` with inventory
and horizon. One pure TS request owns relationship discovery, deterministic
bounded traversal, edge deduplication and missing/truncated completeness; the
Python predecessor indexes, condition parser and traversal are retired. Python
retains status source adaptation and public-safe node/evidence/handoff rendering
for the selected-work graph. The whole-Goal task map now composes its node kinds,
metadata visibility, edges and public map shape inside the same typed topology
request. Python keeps the shared renderable-source, text/state and stable-ID
codecs; metadata is sanitized only for admitted nodes. Those codecs retire when
the remaining selected-work graph and shared source consumers migrate together.
One map still uses one request. Expanded complete inputs use the existing private
snapshot transport instead of truncating the source at the ordinary wire limit.
The HTTP delivery-review composes its existing reads in one managed-runtime code
revision scope; provider reads and freshness checks retain their owners.
The native map now seals actual Todo-read time, unrenderable/display omissions
and unresolved relations through the existing projection envelope owner.
The HTTP wrapper inherits status and map sources in one coarse sealing request;
this adds one runtime crossing to the complete HTTP read, not per-node calls.
The shipped reader discloses stale, unreadable, partial or unknown sources and
preserves their envelope in exports. Original source opening and authorization
owners remain unchanged; metadata is not a new execution or configuration gate.
This intentionally distinguishes successor lineage from completion dependencies,
corrects unblocks direction, includes Monitor generation conditions and preserves
parallel/diamond edges at the node cap. See the [graph contract](../../reference/protocols/task-graph-projection-v0.md#typed-todo-topology).
It does not change lifecycle admission, claim/lease semantics or default provider.
The status source can still be incomplete: this closes one T3 interpretation
boundary, not all graph source delivery or the remaining T1–T4 work.

Lease inspection now consumes one canonical Todo/lease/handoff-mode revision
after promotion; an absent canonical lease does not revive a local lease file,
and provider failure cannot fall back to Markdown. The read reports its provider
revision without repairing display or changing the lease. Both routes now use
`task_lease_inspection.ts` for time and eligibility interpretation; Python only
projects source-bound registration/legacy facts and transports the response.
Diagnostics reuse the TS rejection owner, including archived-Todo eligibility,
strict active expiry and bounded source-change retry. Unpromoted storage stays
unchanged; malformed active expiry intentionally becomes a visible error. See
[inspection semantics](../../reference/canonical-lease-renew.md#what-inspection-proves). The shared `task_lease_eligibility.ts` owner
also replaces the Python authority-core and three TS owner-eligibility copies
used by acquire, lifecycle and terminal fencing. Current-lease effectiveness is
derived inside acquire from the supplied owner/claim/exclusion/registration facts,
not from the old caller-provided `effective` hint. Other-Todo overlap facts still
come from the existing complete execution snapshot; release retains its separate
key/version cleanup fence. This closes one T3 reader and shared rule boundary,
not the remaining T1/T2 transactions or promotion. Goal Channel ownership display closes in the separate ownership-observation slice.

Capability resolution now shares `agents/capability_gate.ts`: missing prerequisites,
repair outputs, owner/agent resolution and blocked-Todo bindings have one typed
owner. Quota planning v1 passes normalized requirements, not Python-computed
missing lists; Monitor partitioning invokes the same rule in-process. The public
gate uses one batch; exact-target recovery callers retain a bounded value-only
cached bridge to that rule, not a second implementation. Python keeps legacy
codecs, candidate source/eligibility and the shared profile/rank adapter.
Disclosed corrections: a shared resolution binding names the highest-priority
blocked Todo, display variants deduplicate by Todo identity, and an authoritative
empty backlog never revives stale first-item diagnostics. Target capabilities
remain repair outputs, not permission or installed capabilities. No new provider,
source inventory, enablement or promotion is introduced; compact candidate-source
limits and the remaining T3 consumers still require their own closure.

Quota's scope/claim consumer now composes selection, bounded visibility and the
existing resume planner in one `todo.quota_planning.project` call per source.
`quota_selection.ts` replaces the Python claim-visibility module and the separate
Agent-scope User gate/action filters. Python retains legacy fact codecs, clock
and capability/profile adapters; the typed owner chooses lanes and ordering.
This deliberately corrects two semantics: explicit User gate applicability is
not cancelled by another Agent's claim or executor exclusion; active-next-action
rows obey the same scope and removed-continuation restrictions as ordinary rows.
User actions use `bound_agent` (legacy claim fallback), not execution ownership.
The User summary no longer presents an Agent execution `claim_scope`. Counts
precede display limits; claim priority, Monitor writeback/capability fences and
resume obligations remain unchanged. These are read decisions, not write grants.
This slice does not replace source adapters, add a second inventory, or claim
full T3 completion. Continue auditing the remaining consumers below; independent
standalone Todo summary display codecs remain until their callers migrate.

The quota batch's co-deployed v4 carrier stores each shared producer record once
and references it from ordered lanes. Python restores independent mutable
records before the existing consumer sees them; the full decision, metadata,
null/absent fields and source completeness remain unchanged. Versions v0–v3 keep
their original response shape. This repairs a valid planning request whose
repeated lane bodies exceed the 2 MiB inline response limit, blocking dispatch
and exact committed-Turn replay after Goal growth. The global frame limit and
unknown-effect policy are unchanged; decoded expansion uses the existing
64 MiB local-snapshot bound before copying records. This is internal transport,
not a new capability, setting, authority source or installed-runtime claim.

The resume-planning input uses a co-deployed v1 record table for repeated source
lanes. It retains every v0 payload fact before typed decisions, rather than a
consumer-specific field allowlist or a second Python restoration pass. Existing
v0 callers remain valid; conflicting same-id facts are not merged. Both quota
planning and its subsequent Vision-wait projection opt into the existing private,
digest-verified local snapshot transport for unique histories beyond 2 MiB;
the 64 MiB snapshot/expanded-response bounds and ordinary RPC limits remain.
File/SQLite qualification must reach the public quota result, preserve the source
and select tail work, not stop after the first oversized request is repaired.

Current bounded delivery: shared-goal alignment and amendment admission use one
`shared_goal_work_source.py` snapshot per decision, reusing the canonical Todo
summary after promotion. The same provider read optionally supplies leases at
that revision; absent/empty/stale display and old lease files are not fallback
authority. `shared_goal_work.ts` owns their open-work, claim and exclusion
selection; the old Python selectors and amendment's second Markdown parse are
removed. Excluded work is not recommended to that Agent, but remains available
as amendment impact context. The source digest binds the canonical revision;
`canonical_todo_snapshot` has event sequence 0, not a fabricated Goal intent
revision, and a changed digest requires proposal rebase even without events.
Active malformed lease expiry now fails through the existing typed lease rule.
This independent consumer slice does not depend on open #4142, close T1/T2,
migrate all T3 consumers or grant amendment commit/whole-Goal promotion authority.

Standing-decision consumer closure: `todos/standing_decision.ts` owns reusable
receipt eligibility and chronology, shared by status/quota reads and archive
selection. Python decodes legacy metadata for the composed `todo.read` batch;
its old receipt selector and the archive-local TS eligibility copy are removed.
The unused `build_standing_decision_authority` wrapper and its standalone
`todo.standing_decision.project` handler/request decoder are now removed; tests
and the example use the composed read, while the shared TS owner remains.
Canonical reads use the complete Todo snapshot, including retained archived decisions, before
assigning display indexes. Later rejection/cancellation is ordered by decision
time, not Todo ID; contradictory unresolved chronology yields a diagnostic and
no active receipt. Explicit user-gate metadata replaces notification heuristics
for this authority surface. These corrections are disclosed in the
[decision-scope contract](../../reference/protocols/decision-scope-v0.md#decision-chronology-not-display-order).
Legacy all-undated source-order compatibility remains; native display order is
not authority.

Decision dependency consumer closure: `todos/decision_scope.ts` now owns scope
coverage, exact-target relations, standing-receipt scoping and consistency
diagnostics. Quota selection shares its explicit gate-recipient predicate:
`global_gate` / `blocks_agent` take precedence over claim attribution. An exact
link to a different Todo cannot silently satisfy a broad scope dependency; it
produces a repair diagnostic, not approval or automatic retargeting. Python keeps
legacy decoding and repair presentation, not a second rule implementation.
Agent fallback, global Todo and summary consumers batch their candidate relations
to avoid one RPC per pair. Legacy completion still uses the shared coverage rule.
Validation covers the production-scale fixture, complete provider reads beyond
display limits, stale/missing display, and isolated real-state snapshot parity.
Scoped fallback selection now shares that TS owner for eligibility, priority,
deduplication and gate relations. The Python action-token gate matcher and
selection loop are retired. Explicit dependencies/global gates take precedence;
equal legacy action labels retain blocking compatibility, not word-overlap
authority. Different or missing labels cannot certify safe independence. This
deliberately removes inferred overlap dependencies and unjustified safe bypass;
see the [fallback contract](../../reference/protocols/decision-scope-v0.md#scoped-fallback-selection).
Python retains lane source adaptation and compact presentation; no new provider
read or resume evaluation is added. Remaining T3 work includes consumers that
reconstruct diagnostics from compact summaries; do not call those migrated.
This does not close T1/T2, all T3 consumers, or any durability/promotion hold.

Runtime capability re-entry now uses that same TS owner for verification-target selection,
owner-authority exclusion, advisory versus bound Turn handling, and the recovery contract
without durable grants. Python removes the former target lookup/filter rules and only adapts
host/scheduler facts, calls one typed reducer, and renders shell argv. One interaction packet
reuses the result; re-entry projection itself adds no runtime call on a healthy path. The intentional correction is that an
eligible fallback recommendation cannot hide a blocked task's real capability check before
explicit selection. Success re-enters the same Turn; failure still allows explicit fallback
selection. A committed receipt's Todo remains bound.

Scheduler arbitration now composes with required-read projection in
`work_items/interaction_contract.ts`. Structural diagnostics, shared consistency
checks and disposition selection use one native owner. Quota consumes the
private `{required_reads, arbitration}` result without adding public contract
fields. The Python selector and standalone consistency RPC are removed. Later
cooldown and recovery builds retain the dict API and discard unused arbitration;
they do not replace the scheduler hint's earlier decision. Complete fact packets
up to 64 KiB of compact ASCII JSON use inline transport. Passthrough reads,
at most three generated reads, shell quoting and bounded diagnostics keep the
reply within `16B + 8 KiB`, where B is the complete compact ASCII JSON byte
count. This stays below 2 MiB for `B <= 64 KiB`. Larger facts use the existing
private snapshot path without truncation. The 2 MiB wire and 64 MiB
snapshot limits stay unchanged. Python retains scalar/Mapping codecs,
the Enum/dataclass result adapter, scheduler cadence and Host IO until those
consumers migrate. This does not close whole-scheduler or installed adoption.

`agents/capability_memory.ts` now owns host-local runtime declarations, validation,
atomic merge and idempotent persistence through the existing mutation lock and durable
JSON writer. `capability_gate.ts` owns Goal/Agent/invocation precedence and local
unavailable overrides; the former Python union is removed. Live quota and executing
Turn entry remember the five explicitly typed runtime capabilities through the admitted
turn-start capability hook; quota core stays read-only and hook failure is isolated. Planning remains
read-only. Quota preparation reads fresh Agent state even when the status projection
is cached; all selection and settlement recomputations share that boundary. Python
retains registry/host adaptation, hook composition and CLI rendering. This adds one availability reducer call per decision, one memory read per
registered scoped decision, and one observation call for an explicit live declaration. No duplicate Python state reducer or new storage framework is added.

The observation scope is host/runtime, registry, Goal and registered Agent; observations
do not become a Goal-wide declaration, grant, capability lease, shared-authority head
or provider write. Inspect/correct/forget through `agent-capabilities`; the generated
`/loopx` skill explains negative observations and recovery. Existing frontend capability
editors govern optional feature configuration, not host tool observations, so their
configuration owner and fields are unchanged. See [operating semantics](../../quota-allocation.md).


Advancement-frontier checkpoint closure: `todos/frontier_revision.ts` owns
agent selection, completeness, material hashing, long-chain thresholds,
checkpoint construction and ACK/rearm classification. Observation, semantic
writeback and runnable-successor receipts now use the same typed checkpoint
constructor. Successor projection resolves the complete source, owned identity
and replacement checkpoint list in one request; Python no longer assembles
receipts or fetches the same frontier separately for each identity field.
Python retains the v0 field manifest, legacy JSON/metadata codecs, successor
eligibility and the existing obligation-id derivation. TS owns timestamp
ordering and reconstructs only a unique fresh successor insertion against the
complete current source; Python verifies its predecessor obligation id.
Compaction preserves the material `done` field, and history retains successor
lineage. Ambiguous, stale, truncated or unrelated material changes cannot close
the current obligation. This closes one T3 rule group, not
the remaining consumers or T1/T2/D1–D3.

Long-chain scope corrections (#4667, #5001): Agent lanes require at least 15 claimed
open advancement Todos. Continuous monitors and shared candidates do not count;
shared candidates remain selectable. The former 20-claimed-open trigger is
retired for new Agent-lane obligations, while historical checkpoints and their
predecessor recovery remain readable. Unscoped Goal observations
retain the selectable-pool thresholds. Full material revisions include terminal advancement rows;
timestamp-only maintenance does not rearm them. A complete agent-owned identity
also keeps an accepted long-chain ACK valid when peers change shared unclaimed
work. Owned material edits still rearm; an entirely unclaimed lane has no
long-chain duty. Historical revision-only ACKs keep exact-revision matching.
Intentional corrections: semantic writeback now preserves the owned identity;
an identity without a revision or an explicitly incomplete checkpoint cannot
suppress replanning. Other trigger kinds cannot borrow long-chain identity
matching. The same TS owner now supplies `obligation_identity_revision` from the
owned basis for the existing Python identity codec and predecessor proof: peer
churn cannot invalidate an open Turn before its ACK. Monitor due selection,
no-change replan rules and write authority remain unchanged. `replan_semantics.ts`
accepts and projects an evidence-linked vision path for long-chain review, preserving existing progress
exits and stricter vision obligations. The real CLI regression follows the
projected binding through durable ACK, satisfied checkpoint, one spend and next
Turn readback; maintenance stays quiet and an owned material edit rearms.
This advances overall-roadmap S2/S3's existing T3 owner, with no new provider,
store migration, frontend setting or claim of broader RFC acceptance.

The canonical index is built before display truncation. Exclusions, duplicate
ids/index lanes, incomplete timestamps and authoritative incomplete indexes
retain fail-closed behavior. Real CLI tests cover both ACK routes through
persisted run/history readback, a peer claim and an owned material edit. The
complex fixture also exercises revision-only and owned ACKs through the real
File provider with stale/missing display. Frontend/Lark configuration is
unchanged: this is the shared quota/recovery checkpoint path, not a new control
or user confirmation. No provider promotion is implied.

Large source facts use lossless deflate/base64 transport above 512 KiB, retaining
the exact v0 material bytes and the shared 2 MiB request boundary. The TS decoder
rejects malformed payloads and inflation beyond 64 MiB; it never truncates rows
or silently falls back to Python decisions. Real completed-history HTTP reads
and complete-checkpoint tail edits guard against transport-size regressions.

The list-filter consumer now uses `compact_evaluated_todo_group` instead of
re-running resume evaluation on active-only rows. Initial parsing/canonical reads
still evaluate against the full source through the TS owner; filtering requires
matching evaluated conditions and cannot make archived prerequisites disappear.
The shared synthetic fixture adds scoped-but-undecided gates and linked approvals;
a separate long-history CLI regression covers thousands of archived records.

Bootstrap and writer-outbox capture now include referenced archived resume targets
and their transitive dependency records. `archive_capture.ts` selects actual records,
rejects duplicate identities and contradictory role/class facts, and never imports
saved readiness as evidence. Legacy archive moves now retain the source role without
reserializing the original receipt. For older role-less rows, only an explicit
agent-only task class permits agent reconstruction; user decision authority requires
a recorded user role. Captured history does not become an active work/lease lane.
Unidentifiable referenced history still needs explicit repair, not a post-promotion
Markdown fallback. This closes the demonstrated dependency omission, not all history
import, provider qualification, soak, or D3 cutover requirements.

Optional Vision fallback advice now composes resume evaluation and positive
pending-target proof in `goal_frontier/fallback_disposition.ts`. Python retains
persisted-input codecs, source I/O and presentation, not a second Monitor-wait or
declaration aggregation rule. Live quota reads one complete canonical/legacy
snapshot and selects at most 16 target/direct-dependency records, including
archive; it no longer performs repeated per-Todo queries. Intentional corrections:
alternatives resolve their own declaration symmetrically, uncertainty is scoped
to unresolved declarations, and invalid/ambiguous wait evidence cannot suppress
advice. This closes one T3 consumer, not all quota snapshot consistency or T1/T2;
fallback declarations remain optional advisory input, never execution authority.

- Audit Turn/quota, Dashboard, standing decisions, shared-goal alignment and
  amendment revision inputs. Reuse #4117's canonical source adapter and pass
  one snapshot through a decision; do not build another Todo inventory.
- For each migrated caller, delete its post-promotion Markdown/event fallback in that
  PR. Prove absent/stale/malformed display, empty canonical state, unavailable
  provider, terminal/archive ordering, claim scope and data beyond UI limits.
  Canonical absence must not revive legacy data or become successful completion.
- Keep outcome history supervision, canonical obligations and settlement
  authority separate. Unknown observations cannot settle Todo/replan work.
  Explicitly disclose any semantic correction; do not label it full parity.

The retained-journal read boundary now shares one TS owner for scan admission,
checkpoint range, contiguous page coverage, lookahead and final-head agreement.
File and NoKV also share retained-history validation and append construction;
provider revision hashes, physical locks/CAS and backend headers remain local.
This retires duplicated storage-protocol knowledge without a new RPC, Python
bridge, capability or provider. The existing coordination internal owner is
sufficient; built-in File and optional NoKV/SQLite/PostgreSQL implementations
retain their deployment boundaries.

Intentional corrections: a positive checkpoint against an empty store is
`scan_cursor_out_of_range`; non-string cursors are `invalid_scan_request`;
a missing/reordered retained row or contradictory final head cannot produce a
successful page. PostgreSQL read operations use one repeatable-read snapshot,
so a concurrent commit appears on the next call instead of mixing newer rows
with an older head. The scan proves its requested interval, not an audit of
history before that checkpoint. Successful schemas, File/NoKV persisted bytes,
request identity and revision algorithms remain compatible. This supports T3/D1
readers but does not finish Todo writers, retention/compaction or promotion.

Continuation readback now shares one typed succession resolver, handoff state
machine and summary closure decision. The legacy adapter no longer owns those
rules. Full-source evaluations survive display selection; nonexistent/self
successors cannot certify closure and archived continuation evidence survives
capture. The existing archive-capture request advances to v1 so older runtimes
cannot silently omit the expanded graph. Query subsets do not emit whole-source
closure proofs, and bounded handoff views preserve their state and exclusions.
See [continuation readback](../../reference/todo-continuation-readback.md).
This closes that T3/L5 consumer family and its bounded L7 dependency, not D1–D3
or every T3 consumer. Python retains codecs, IO and the documented legacy route
prose hint until its remaining writers emit explicit replan flags; no new
capability/provider or parallel business authority is introduced.

The quota admission/settlement consumer now resolves explicit Todo selection
from the complete unified Todo reader before display compaction. It removes the
direct Markdown candidate append while preserving the pre-promotion event
adapter. Post-promotion empty or unavailable authority cannot revive display
rows. Settlement progress is reduced from the existing TS receipt chain;
Python renders identity-complete commands and both JSON/Markdown readbacks.
The existing idempotent writer repairs a missing spend receipt without a second
debit. This closes the demonstrated T3 consumer gap, not D1–D3, provider
promotion, or the remaining Python transaction adapters. See the
[operating contract](../../quota-allocation.md#receipt-backed-settlement-progress).

**Canonical claim contention.** The TS claim command now retries a conclusive
provider revision CAS rejection at most twice, using the same operation and
lease keys. Every attempt rereads the receipt and complete authority and
revalidates source registration, Todo eligibility, acceptance and lease scopes.
An explicit provider revision or transfer grant stays pinned; ambiguous writes
retain existing receipt recovery. Independent claims can both finish while
same-Todo or overlapping-scope claims still admit one owner. This adopts the
shared-authority conflict contract at the canonical writer; it does not reserve
recommendations, change local writer serialization, or qualify sustained
multi-host throughput. CLI claim callers inherit the behavior; no frontend or
Lark action contract changes.

**Scoped gate action readback.** The final quota packet now projects the scoped
User gate/action override through a typed quota rule after selection, capability,
workspace, receipt and notification decisions. Its optional `selected_action`
comes only from the final selected Todo when the interaction allows delivery;
selection-required, repair and settled packets omit it. Admission diagnostics
and receipt identity remain intact. This corrects misleading CLI JSON readback
for peer-scoped gates; it does not migrate the remaining route or primary-action
builders, reserve recommendations, or complete T3/D1–D3.

**Base quota admission composition.** `quota/run_decision.ts` now owns the
ordered capability, workspace, automation, replan, terminal, inbox and coordinator
overlays that produce the base run decision. The Python classifier and its two
action helpers are retired; the existing public adapter makes one coarse native
request. Goal terminal evidence and peer-scope facts retain their existing owners
as a transition. Their exit requires migrating the shared Goal source projection
and all its callers together. The Python public function, dataclass and diagnostic
codec retire when CLI/Host callers use the typed kernel directly. The target is
TypeScript ownership throughout, with no Python rule fallback.
The adapter transports bounded facts and diagnostic strings, then applies the
typed quota patch without round-tripping source numbers or metadata. Receipt-bound
overlays, remaining route/action builders and effect authority retain their owners.
The existing effective-action vocabulary and generated TS binding are reused;
its canonical Python enum remains until a separate contract-owner cutover.
The TypeScript producer witness executes the real typed classifier against shared guard fixtures and rejects a
changed rule or an enum-only substitute. This delivers the implementation and
semantic parity for one base-admission consumer. Full-CLI performance acceptance
is held for owner review after a p95 regression; whole-Goal migration and
provider/default qualification remain open.

The task-scoped `goal_route_hint` override now comes back in that same
`quota.run_decision` response. Python projects the lane count from the existing
task-orchestration source fact. TypeScript owns the ready-state check, route
decision and coordination wording. Python's duplicate `task_goal_route_hint` decision is
deleted, leaving only the bounded merge into the assembled hint. This adds no
request, provider read or authority. Other Goal-route and primary-action
builders remain separate migration work; this does not complete the quota read
transaction or claim a performance gain.

**Long-history transport boundary.** Replan history still has one TS decision
owner. Small requests retain the inline codec; larger complete fact snapshots
travel through a private, digest-bound local file reference. The same reducer
checks all rows, lane-scoped ACKs and retry identities; neither the RPC budget
nor a display window permits history truncation. Missing, altered or malformed
snapshots fail before a decision, and the adapter removes temporary files on
return or rejection. The replan semantic projection also uses the existing
same-UID, digest-bound request/response snapshot channel for complete lifecycle
and receipt-recovery facts. Its callers share one transport adapter; lifecycle,
stride and receipt decisions remain in the same TypeScript owner. Ordinary RPCs
retain their 2 MiB limit and local snapshots retain their 64 MiB bound. File/SQLite
CLI recovery covers full facts above the wire budget, later independent work and
user gates, durable refresh and replay, and exactly one quota debit. This repairs
a T3/S2 settlement blocker and supplies S7/R7
wire-growth evidence; it does not make full-history parsing constant-memory or
qualify installed-host adoption or distributed execution. Cursor/checkpoint
reduction remains a measured follow-up with complete-source parity, not a second
Python policy. See the
[history decision evidence](ledger/typescript-control-plane-migration-v0/2026-09-22-replan-history-policy.md).

Settlement wait adapters now share the existing resume-fact projection over the
complete dependency graph, retaining the bound Todo's resume proof and Monitor
clocks, hash and cadence. They do not retransmit unrelated Todo prose or truncate
canonical records. Blocked writeback, receipt-bound wait recovery and ordinary
`quota.settlement.read` readback explicitly reuse the same-UID, digest-bound
private snapshot channel when needed; the 2 MiB wire and 64 MiB snapshot limits
remain unchanged. The existing TS owner still qualifies dependencies, frozen
observations, original Turn identity, blocked closeout without spending and
once-only accounting. Isolated File/SQLite CLI validation covers a complete
multi-MiB Goal and replay; source validation does not establish installed-host
adoption or whole-Goal qualification.

**Checkpoint read-context transport.** A long-lived Goal can exceed the Effect
runtime's 2 MiB socket limit even when the original Turn receipt is small:
complete shared Goal prose and archived Todo facts are part of the read basis,
and the basis may also exceed the response limit. Checkpoint source, evaluation,
replay inspection and commit explicitly opt into same-UID private request and
response files with byte counts and SHA-256 digests. The 2 MiB socket boundary
and default behavior of other effects remain intact. File/SQLite and legacy
Markdown still use the same TypeScript checkpoint reducer and exact receipt;
the transport neither truncates history nor creates a Python decision or new
authority. Missing, changed, non-private or over-64-MiB files fail closed.
After a handler may have committed, an unverifiable response stays ambiguous
and requires exact receipt readback, never automatic mutation retry.
Both inline and private-file responses apply this rule to invalid encoding,
JSON value limits and excessive nesting. A decoder failure cannot enter the
pre-send startup retry path or erase possible durable acceptance; it reports
`runtime_response_ambiguous` through the existing transport adapter.

Source read and read/check reduction now compose inside one TypeScript request.
Both context reading and commit preflight use one checkpoint request instead of
two; the complete authoritative facts no longer return to Python only to be sent
back for reduction. The existing reducer, full-basis receipt, source locks and
final provider-fenced commit remain the owners. Reduction follows release of
the optimistic read fence; the final commit still rereads under its own fence.
Python retains local source IO and receipt persistence. The unused source-only
and standalone evaluation effects are retired with their adapter calls; commit
and replay retain their existing single-request boundaries.

This removes the intermediate full-fact round trip, not the cost of projecting
and returning a complete multi-megabyte basis. The remaining measured T3 cut is
a versioned manifest with bounded pages for human/Agent inspection.
Every page must bind to the same source head and disclose omitted components;
the receipt must still hash the complete relevant Todo/dependency, User Todo,
Goal prose, acceptance and vision basis. A display limit must never become a
settlement limit. Retain the current complete read until that parity and stale-
head recovery are qualified on legacy, File and SQLite backends.

**Checkpoint repair authoring.** The existing TS vision owner must project only
repair choices the validator accepts: without a persisted vision, a missing
checkpoint requires a vision patch; unchanged reasoning is available only with
that baseline. The authoring contract shares the validator's `todo_delta`
limits: retain the first eight entries, with at most 80 characters per retained
entry. Isolated real CLI recovery must preserve the original settlement identity
and replay fences. This closes a recovery-guidance correctness gap; it does not
qualify lower context, IO or latency costs.

**Recovery boundary (2026-09-22).** The
[authority archive command](../../reference/authority-archive.md) places retained
history validation, delta reconstruction and resumable restore in the existing
TS coordination owner. Python only resolves CLI paths and transports compact
requests/results; it does not reconstruct domain state or duplicate a provider
migration rule. The state-log codec is reused rather than creating independent
File/SQLite/PostgreSQL export formats. This enables an independently verified
recovery copy for D3/L8, while authority adoption, executor fencing and actual
Python writer retirement remain separate exits.

**T4 — collect full-writer retirement after durability cutover.**

- The 2026-09-19 command audit retires two already-typed but unconsumed
  execution surfaces: `coordination.local_authority.todo_compatibility_edit`
  and `coordination.local_authority.mutate`. Shared projection reduction and
  commit preparation remain because live claim, lease, update, archive,
  monitor, and team-plan transactions use them. The same audit retires the
  unused public `todo capture-followups` batch command instead of migrating it;
  ordinary `todo add` remains available but is not claimed to preserve the
  retired command's atomic batch, deduplication, or replay contract. The
  standalone `todo suggest` prompt command is also retired. Candidate analysis
  stays with the current agent and existing Todo read/authoring paths; it does
  not need a renamed command or a new wrapper protocol. See the
  [discovery and compatibility boundary](../../reference/protocols/long-horizon-agent-state-protocol-v0.md#candidate-discovery-and-command-retirement).
- Depends on T1–T3 and the shared RFC's [D1–D3](shared-goal-authority-state-provider-v0.md#durability-execution-cards), including owner approval
  and the explicit legacy migration window. Search remaining imports and
  public command routes before deleting old Markdown business writers,
  capture-only adapters and duplicate reference aggregates.
- Keep permanent Markdown rendering, validated import/export and external
  effect adapters. Every retained bridge names its live caller and exit
  condition. No full TS CLI, daemon or remote service is required.
- Canonical handoff-mode show/set uses the shared runtime-root resolver and
  loads compatibility source locks and Todo capture producers only after
  canonical routing declines. Source-removal CLI validation covers real
  File/SQLite preview, mutation, original-operation replay after a later mode
  change, and provider outage without a Markdown fallback. Unpromoted writers,
  lease capture recovery and the legacy migration window remain separate
  retirement obligations; this closes the canonical setter's import dependency.
- Source task-lease facts now use `todos/list_readback.py` directly instead of
  the historic mutation facade. TypeScript retains acquire/lifecycle decisions;
  Markdown IO, source capture and public compatibility exports remain live.
  The CLI distribution counterfactual removes the facade and disables editable
  install finders, which could otherwise borrow deleted modules from a checkout.
  Source and installed-wheel coverage includes capture off/on, all three handoff
  modes, replay, ownership/version rejection, transfer, release and retained
  history. This removes a reader-to-writer dependency; full writer deletion still
  needs its remaining callers and migration window qualified.

**Validation and stop rules for every card**

Use `tests/fixtures/control_plane/coordination_production_scale_v0.json`,
`tests/control_plane/canonical_authority_fixture.py` and the existing provider
conformance suite when their semantic dimensions are affected. Verify their
current schema before reuse; never silently shrink a complex fixture to pass.
Run `npm run typecheck:control-plane`, `npm run test:control-plane`, the
affected public CLI tests and risk-based canary coverage. Shared transaction
changes require affected File/NoKV arms and an isolated real PostgreSQL run;
new local-store claims require that actual backend, not an in-memory substitute.

Before moving code, assert intended legal and illegal behavior independently.
After moving it, report baseline/head parity, intentional differences,
production versus bridge LOC, and crossings separately from tests/generated
code. Stop on an unknown writer, missing real environment, unexplained
difference, private-data dependency or failed required gate. Do not waive
authority, evidence, fixture or payload budgets to complete a card.
A read-only snapshot or disposable synthetic Goal is allowed; active Goal
promotion, new models/jobs, soak automation, release or merge need their
respective explicit authority.

Stacked schema-identifier cleanup is independent maintenance, not a prerequisite
for this sequence. Absorb a downstream change only when the selected complete
transaction actually needs it; rebase the remaining work after its base merges.

- Checkpoint moved to the execution ledger: [Manager collaboration integration checkpoint (2026-09-13)](ledger/typescript-control-plane-migration-v0/2026-09-13-manager-collaboration-integration.md).

## 0. Decision in one example

During migration, the Python `loopx` CLI sends one coarse typed transaction to
a LoopX-managed TypeScript runtime. For example, Turn settlement first asks
TypeScript to validate the journal and authorize any still-Python providers;
after Python checkpoints those external outcomes, TypeScript performs the final
reduction and returns one typed result. A replay with no pending provider needs
only the reduction call. Python translates the result into the legacy CLI shape.
It does not call a series of TypeScript leaf helpers or retain parallel enums
and reducers.

Explicit `turn run-once --resume-turn-key` now loads the original journal plan
before fresh selection. It retains actor/Goal-lifetime admission, the existing
TypeScript recovery decision and execution path, and current checks for any
remaining effects. It no longer constructs and discards a fresh decision,
TurnEnvelope or Turn-start context/sync/recall sequence. New Turns keep their
shared fresh decision owner. This removes redundant Python composition from
recovery; it does not retire the Python CLI or complete the remaining cutovers.

The same PR must delete the Python semantic path it replaces. A new TypeScript
module is not migration progress by itself: the payoff is fewer semantic
owners, fewer cross-runtime round trips, and a facade with a credible deletion
condition.

After the CLI itself migrates to TypeScript, CLI-only use imports the same
kernel in-process and the Python-to-TypeScript bridge disappears. When the App,
CLI, scheduler, or several hosts need one shared writer, the same kernel may run
inside one optional managed daemon. This is one kernel with two deployment
forms, not one server per control-plane family.

## 1. Problem

LoopX already has TypeScript host and dashboard surfaces. The Effect Program,
Turn-journal effects, several Todo/quota decisions, and scheduler state now
have TypeScript owners, while much of the CLI composition and compatibility
surface remains in Python. A big-bang rewrite is too risky, but continuing to
translate leaf helpers would leave a chatty bridge and duplicate DTO knowledge:
code would move without simplifying the product.

The migration therefore needs intermediate states that satisfy all of these
constraints:

- one semantic owner for every migrated rule;
- no user-visible CLI split and no manual daemon lifecycle;
- real side effects can migrate, not only pure projections;
- correctness is qualified against a pinned pre-migration baseline and
  independently stated invariants;
- latency, packaging, upgrade, rollback, and crash recovery are measured at
  every cutover;
- each PR is a complete, reviewable replacement slice;
- migration economics improve: old semantic code and temporary scaffolding
  leave faster than bridge code accumulates.

## 2. Architecture decision

### 2.1 One TypeScript kernel

`@loopx/control-plane` is the intended semantic kernel. Domain modules own
typed state, interpretation, transition rules, and the internal effects that
belong to those rules. A transport shell must not become a second business
owner.

```text
Python CLI during migration ─┐
LoopX App / scheduler ───────┼─> one typed runtime boundary ─> TS kernel
future TS CLI ───────────────┘
```

The boundary uses coarse, versioned requests such as “settle this Turn” or
“commit this journal”, not chatty property getters. The runtime has a static
typed handler registry. Adding a domain handler does not create another
server.

### 2.2 Two deployment forms, one implementation

| Product topology | Execution form |
| --- | --- |
| CLI-only after the TS CLI cutover | Import and execute the TS kernel in the CLI process; no daemon |
| App-only | Embed the same kernel in the App runtime |
| App + CLI + scheduler, or concurrent clients | One managed local authority daemon; clients connect to the active writer |
| Migration while Python remains the CLI | An idle-exiting loopback runtime bridges Python to the migrated TS kernel by default. On POSIX, an explicit stdio setting uses a child process owned by each CLI invocation. |

If an authority daemon owns a registry/workspace, a CLI process must connect
to it instead of opening a second direct writer. Runtime discovery and startup
are automatic; users do not configure ports or supervise processes.

For the managed loopback runtime, a visible locator is discovery evidence;
request dispatch and successful replies wait until locator publication and its
awaited lock cleanup finish. Otherwise an immediate exit after the first reply
can leave an incomplete cleanup claim and prevent the next retry-safe write
from restarting within the existing lock budget. The real-Node publication
regression covers first ping and typed write, then abrupt exit and receipt
replay. This repair preserves lock reclaim ages, startup deadlines and retry
classification; broader process/storage recovery remains separately qualified.

The stdio bridge lets the Python CLI and its settlement subprocess run when
the host denies local sockets. It shares the typed dispatcher, bounded file
snapshots, authority provider and writer fences with the loopback bridge.
The caller authenticates the child before dispatch. Closing the pipe retires
the child after its current request. An ambiguous response requires reading
the exact durable receipt before any retry.

### 2.3 TypeScript owns migrated effects

The target is not “TypeScript decides, Python always executes”. TypeScript may
own internal LoopX effects such as atomic state checkpoints, event appends,
receipt commits, and idempotent reducer writes. Each effect has a typed request,
stable idempotency identity, typed receipt, and retry policy.

Asynchronous execution does not weaken settlement ordering: an effect receipt
is emitted only after the awaited durability boundary succeeds. It does,
however, permit concurrent requests, so the authority that owns a migrated
write must also own its per-key serialization or compare-and-swap contract.
Caller-side locking is acceptable only as an explicitly transitional guard; a
native TypeScript caller must not bypass the invariant after cutover. Retry
identity is operation-specific: when one Turn effect checkpoints several
successive journal states, the broad Turn effect id alone is not proof that two
write payloads are the same operation.

External authorities remain explicit adapters: model calls, human gates, host
schedulers, credentials, and third-party mutations are not hidden behind a
universal executor. Their receipts return to the Effect Program for
settlement.

### 2.4 Replacement, not production dual-running

Characterization may execute the old and new implementations offline against
the same pinned corpus. Production does not keep two rule engines or dual-write
semantic state. Once a slice passes its gates, callers flip to TypeScript and
the replaced Python rule is removed. A narrow compatibility facade may remain
only for a real public import, persisted schema, or unmigrated callback.

### 2.5 Validate once at every trust boundary

TypeScript types are erased at runtime. Network/RPC payloads, parsed JSON,
persisted state, extension input, and adapter responses therefore enter the
system as `unknown`; a static annotation or `as T` assertion does not prove
that those bytes satisfy the contract. Each migrated domain must decode these
values through a typed decoder or an explicit versioned schema parser before a
domain handler or Effect interpreter consumes them.

After successful decoding, the TypeScript kernel owns the typed value and may
rely on the compiler instead of repeating ad hoc field checks throughout the
domain. Transport checks such as framing, authentication, and size limits stay
separate from schema validation and semantic invariants. An unchecked
`JSON.parse(...) as T` must not establish control-plane authority.

For shipped Todo contracts, the coordination record codec reuses its first
strict-JSON normalization after checking allowed and required fields. That tree
already owns its containers and orders keys by Unicode code point; rebuilding
the same fields and cloning them again adds no authority or isolation. Generic
contracts retain legacy inherited-field selection when reconstruction is needed.
Keep malformed-JSON rejection, schema-error order, canonical bytes and
input/output independence unchanged.
This is a bounded shared-codec cost repair, not a provider-format migration or
qualification of sustained operation, CI capacity or release admission.

Canonical Todo collection reads also share one `GoalAcceptanceRead` within the
loaded provider head. Contract, oracle basis and work guards reuse the validated
authority, Todo index and task decisions. Guard projection stays lazy so source
identity and continuation checks retain their original precedence. Public
standalone helpers start fresh, and returned containers remain independent.
Every new provider head or continuation read creates a new scope. This adds no
Python bridge, RPC, persisted cache or write authority; native-read measurements
do not qualify full CLI latency, installed adoption or PostgreSQL operation.

`as unknown as T` is permitted only as a named migration seam: its exact call
site, upstream validator, negative boundary coverage, and removal owner must be
visible in the cutover PR. A migrated domain cannot pass its promotion gate
while public, persisted, RPC, or extension input still reaches its semantic
core through an unvalidated assertion. TypeScript complements runtime
validation; it does not replace it.

### 2.6 Projection envelope is a kernel read contract

The kernel already binds writes to receipts, fences and CAS. Reads need a
matching contract. A read model such as status, a global summary or a context
packet combines several sources read at different times, and it is often
consumed later from a cache, a saved file or a pasted packet. Without a
machine-checkable statement of what it observed, consumers, agents above all,
treat an old or partial projection as the current whole state. `ok: true`, a
passing check or a healthy host says nothing about that.

Every operator- or agent-facing projection therefore carries one
`projection_envelope` (`loopx_projection_envelope_v0`):

- `observed_at` and `served_at`: when the sources were read and when this copy
  was emitted. A cache hit or replay keeps the first and restamps the second.
- One row per source with `last_read_at`, `read_status`, window, staleness and
  alert reasons. A derived projection inherits its upstream rows, so it cannot
  look fresher than the oldest read it depends on.
- `coverage` of the requested scope: expected and included counts, and named
  omissions. Display truncation is disclosed separately and is not an
  incompleteness alert.

Ownership follows this RFC instead of creating new migration debt.
`projection_envelope.ts` alone decodes the facts and decides staleness, alerts
and completeness, through runtime method `projection.envelope.seal`.
Python-owned projections only pass compact read facts. That is one request per
projection, on paths that already pin a runtime revision and make dozens of TS
calls. It is not a leaf migration: it keeps a new cross-cutting rule from
being born in Python and migrated later. The Python facts adapter exits with
its projection: when status projection moves into the kernel (already a
facade-exit condition in §4), TS gathers the facts directly and the adapter is
deleted.

Rollout. `status` (including `--goal-id` and projection-cache hits),
`global-summary`, `global-gates`, `global-todos`, `global-risks`, and `quota
should-run` now carry the envelope. Every other `collect_status` caller receives
the status envelope in its payload but does not yet emit its own. Next, in
order: `review-packet` and Decision Context packets. A read model added to or
migrated into TypeScript emits the envelope in the same PR; §6 makes this a
promotion gate.

Consumers treat a missing envelope as unknown freshness, and disclose an
alerting one before stating any conclusion that depends on it. Field
semantics and the consumer rule are in the
[projection envelope contract](../../reference/contracts/projection-envelope-contract.md).

### 2.7 Legal domain values and deterministic decisions

Keep external/historical wire values separate from validated internal domain
values. Decode `unknown`, preserve supported omitted/null/clear semantics, then
construct a constrained domain value. Use products for independent dimensions
and discriminated unions for alternatives whose fields depend on one another.
For example, a settlement binding selects either a Todo or a replan obligation;
a required user decision cannot simultaneously be a non-blocking notice. Do
not remove persisted compatibility fields merely because they are redundant in
the internal model. Keep their codec and migration owner explicit.

The pure decision core receives an immutable snapshot, command and explicit
facts supplied by the trusted authority, including time or allocated identity
when required. It must not read a clock, environment, filesystem, network or
mutable global. Local mutation is acceptable when it cannot change observable
inputs or escape through shared aliases. The effect shell retains IO, current
source/permission revalidation, CAS and durable receipts. Decoding once does
not mean authorizing once: temporal validity is checked at the owning commit
or effect-acceptance boundary.

Use the existing runtime decoder/schema owner and exhaustive TypeScript
branches. Brands distinguish identifiers or revision domains only where real
callers confuse them; a brand never proves current authorization. Domain-local
expected rejection should remain a typed result, distinct from malformed input
and unexpected defects. No new FP dependency or universal `Result`/effect layer
is required. Existing `AgentInteractionChannel` and `SettlementResult` provide
bounded patterns to reuse; an open JSON carrier is appropriate at a transport
boundary, not a substitute for known internal state relationships.

A selected replacement must prove compile-time illegal-state rejection, runtime
boundary rejection, supported wire compatibility and production caller readback.
Use the [composition verification contract](verify-tree-v0.md)
for cross-domain recovery. These are acceptance requirements for future slices,
not a claim that all existing TypeScript domains already satisfy them.

### 2.8 Change locality as migration payoff

Extend the existing payoff table for a representative changed rule: identify
semantic owners and callers changed, cross-runtime requests per complete
transaction, remaining compatibility branches and the path from a failure to
its deciding owner. Compare the same base/head workload and record deleted
rules as well as added bridge code. Do not impose arbitrary whole-tree counts
or count more registered types as progress. A cohesive replacement should make
the next rule change easier to localize, test and revert; directory moves alone
do not establish that payoff.

## 3. Current baseline and phase transition

Effect Program moved first because it joins ordered steps, identity,
short-circuit failure, replay, receipts, and settlement. That architectural
choice is now implemented rather than hypothetical.

### 3.1 Shipped baseline

| Slice | Canonical TypeScript ownership now shipped | Remaining migration debt |
| --- | --- | --- |
| Effect runtime and Turn journal ([#3416](https://github.com/loopx-project/loopx/pull/3416)) | Effect algebra, settlement rules, runtime lifecycle, typed Turn-journal interpretation, and durable checkpoint effects | Python settlement facades still expose fine-grained calls and duplicate DTO/enum shapes |
| Todo, quota, and scheduler proof slices ([#3431](https://github.com/loopx-project/loopx/pull/3431)–[#3434](https://github.com/loopx-project/loopx/pull/3434)) | Completion fence/state, workspace causality, and scheduler transitions each have one TS rule owner | The cuts are mostly leaf-shaped; Python still composes several product transactions |
| Scheduler durable state ([#3440](https://github.com/loopx-project/loopx/pull/3440)) | State normalization, persistence, replay, and one coarse transition are TS-owned | The Python compatibility path still pays a cross-runtime transport tax |
| Scheduler heartbeat/state transaction | TypeScript owns receipt freshness, ACK and host-failure validation, state construction, failure-cache transitions, replay/CAS fencing, atomic writes, and the public JSON/Markdown projection | Generated, receipt-bound host follow-up runs through the native TS CLI; Python remains only for unbound/manual compatibility calls and external host mutation |
| Quota spend commit transaction | TypeScript owns final spend-transition validation, typed event construction, effect replay/CAS fencing, crash repair, and the JSON/Markdown/index write set | Python still projects `should-run` and settlement readback facts, and holds the legacy cross-writer index lock until the CLI/index writers move in-process |
| Quota void commit transaction | TypeScript owns spend-target resolution, before/after reduction, canonical correction construction, effect replay/index CAS, prepared-receipt repair, and the JSON/Markdown/index write set | Python retains `should-run` facts, clock/effect identity, the legacy cross-writer index lock, one transport call, and compatibility entry points |
| Quota monitor-poll commit transaction | TypeScript owns monitor admission revalidation, target/event/result construction, effect replay/index CAS, provider intent, and repairable JSON/Markdown/index persistence | Python projects compact `should-run` facts, invokes the real Todo provider between at most two reductions, reloads legacy status, and holds the cross-writer index lock |
| Runtime decoders ([#3443](https://github.com/loopx-project/loopx/pull/3443)) | Stable primitive decoding has one small shared module; domain decoders remain local | No larger schema framework is justified |
| Transaction payoff ([#3464](https://github.com/loopx-project/loopx/pull/3464), [#3481](https://github.com/loopx-project/loopx/pull/3481), and Todo completion) | Turn settlement, quota delivery routing, and Todo completion each cross one coarse TS boundary; the Todo transaction owns identity, replay fencing, validation planning/result reduction, continuation/recovery, and completion metadata | Python still executes explicitly external providers and materializes legacy Markdown results; other domains still need their own bounded cutovers |
| Projection envelope | TypeScript owns decoding of `loopx_projection_envelope_v0` and every freshness, alert, completeness and replay decision | Python gathers read facts for `status`, `global-summary`, `global-gates`, `global-todos`, `global-risks`, and quota `should-run` until those projections migrate |
| Promoted-authority Todo claim | TypeScript owns the provider-head read, lifecycle validation, complete-record update, hard-lease check, CAS, receipt, and readback-safe result for claims after authority promotion | Default local Markdown mode remains on the legacy writer; other Todo mutations and Markdown regeneration remain bounded follow-ups |

The scheduler facade exit now includes its first bounded Stage 3 route. A
versioned `heartbeat_followup_cli.ts` accepts bounded compact host facts from
the generated ACK/failure hint, verifies the originating heartbeat receipt,
and runs state validation, replay/CAS fencing, the locked write, and public
JSON/Markdown projection in one Node process. The Unix, Windows, and installed
console launchers select this route only for exact receipt-bound commands, so
the recurring host path no longer starts Python or pays a Python-to-Node
request/response. The deleted Python ACK rule and adapter-only tests no longer
form a second semantic owner. A decision-free Python compatibility adapter
remains for explicit in-process and manually constructed unbound calls. It can
be deleted after those callers consume generated receipt-bound hints. The host
automation adapter and its TOML/SQLite writes intentionally remain Python and
external to this transaction.

These slices proved correctness, packaging, Windows lifecycle, crash recovery,
real TS-owned writes, and acceptable warm primitive-call latency. They also
revealed the migration boundary: leaf-by-leaf translation grows TypeScript,
facades, parity fixtures, and bridge traffic before enough Python composition
can be deleted.

### 3.2 Payoff-phase decision

The migration therefore enters a **transaction-payoff phase**. New leaf
migrations are rejected unless they directly unlock a complete transaction
cutover and deletion in the same PR or the immediately stated bounded follow-up.
The unit of progress is now an operator-visible transaction, not a helper,
enum, dataclass, or source file.

A transaction cutover must:

1. move validation, state transition, migrated internal effects, and result
   construction behind one domain-owned TS request/response boundary;
2. delete the replaced Python rule composition, fine-grained API, duplicate
   enums/dataclasses, and implementation-specific tests;
3. leave Python as transport, legacy response projection, and explicit adapter
   for still-external authorities only;
4. avoid leaf-level bridge chatter. A transaction whose effect providers have
   migrated to TypeScript, or a replay with no pending provider, uses one
   request/response. While a real provider remains in Python, use at most two:
   one fail-closed preflight that authorizes named effects and one final
   reduction over their checkpointed outcomes. A model call, human gate, or
   third-party mutation starts a new receipt-bearing transaction rather than an
   implicit callback tunnel;
5. name the exact condition under which its Python facade and bridge operation
   can be removed.

Domain invariants remain with their bounded owner. “Coarser” does not mean one
universal control-plane command or one mega-reducer.

## 4. Migration sequence

### Stage 0 — Pin behavior and authority (complete, repeated per transaction)

For each selected transaction, record authoritative schemas and independently
reviewed legal/illegal transitions, production callers and side effects,
matched latency/install baselines, and rollback/state-compatibility boundaries.
Characterization fixtures are temporary migration evidence, not permanent
specification.

### Stage 1 — Effect Program and managed runtime foundation (shipped)

The TypeScript Effect algebra, settlement semantics, Turn-journal
interpretation, durable checkpoint effect, runtime lifecycle, packaging,
upgrade fingerprint, and boundary decoder foundation are on `main`. The Stage 1
settlement-facade cleanup is complete: Python fine-grained settlement readers
are removed, while coarse readback/projection remains bounded Stage 2B work.

### Stage 2A — Bounded rule-owner proofs (shipped; do not repeat as a pattern)

Todo completion, quota workspace causality, scheduler transitions, and
scheduler durable state established that a Python caller can safely switch to
a single TS semantic owner. Their characterization and facade layers were
appropriate migration evidence, but copying the same leaf pattern across more
domains would now increase total complexity.

### Stage 2B — Complete transaction cutovers (active)

Select by deletion leverage and runtime traffic, not by ease of translation.
The shipped Turn settlement, quota delivery-routing, Todo-completion,
scheduler-heartbeat, quota-spend commit, quota-void commit, and task-lease acquire cutovers
establish the pattern.
Subsequent candidates must name a remaining transaction and its deletion
leverage; remaining quota settlement readback is eligible only when it can
retire or materially shrink the facade rather than add another leaf handler.

Prior-host-Turn recovery now composes the canonical exact Todo read and recovery
reduction in TypeScript, replacing the standalone reducer RPC and Python binding
fact conversion. Receipt selection and settlement validation retain their existing
TS owner. The crowded 36-Todo File/SQLite characterization reduces a debt query
from three cross-runtime requests to two; an empty query remains one. Python's
registry/source resolver stays between preflight and native recovery so missing
Goals, strict registries and no-candidate short circuits retain their behavior.
The full coordinator is not retired: source resolution, admission/append fencing,
bounded archival and public projections still have Python callers. Its exit needs
a shared typed source provider and migration of those remaining callers, without
adding another recovery-only registry implementation. Preserve provider failures,
identity conflicts, exact lifecycle reads and same-Turn no-spend recovery in that
follow-up; this bounded composition does not close Stage 2B.

For each completed transaction, replace migration-only characterization workers
and Python implementation fixtures with native TS semantic/invariant tests plus
one durable end-to-end adapter contract. Retain a characterization corpus only
while an old authority remains executable or a versioned compatibility window
requires differential proof; record its deletion trigger when introduced.

Current implementation status: Stage 1, the bounded Stage 2A proofs, and the
shipped Stage 2B cutovers are in place:

- Turn settlement/commit: TypeScript owns preflight authorization,
  ordered-prefix and replay validation, provider failure classification,
  receipt construction, terminal closeout joining, and the canonical result.
  A real Python provider uses two coarse reductions; completed replay uses one.
- Quota delivery routing: TypeScript owns continuity-versus-fallback selection
  and the selected Todo's settlement boundary. The in-flight path moved from
  two cross-runtime calls to one; the empty candidate short circuit remains
  zero.
- Todo completion: TypeScript owns completion identity, terminal replay fence,
  validation declaration/effect planning, validation-receipt reduction,
  continuation/recovery, completion metadata, registered-agent admission,
  successor ownership/exclusion, and existing-successor selection in one
  transaction. Python projects registry and Todo-source facts without deciding
  policy. A Todo without declared validation, including a replay, uses one
  reduction. A real caller-approved validation command remains an explicit
  Python provider between two reductions. Todo and policy-source snapshots are
  compared after the mutation lock so a receipt for one declaration or agent
  registry cannot authorize changed facts. Policy admission failures are
  returned as typed data by that same reduction and consumed only after Python
  actor/lease admission, preserving legacy error priority without a leaf
  runtime call inside the writer critical section. Materialized and
  event-projected writes consume the same typed result.
- Scheduler heartbeat/state: TypeScript owns receipt freshness, ACK and
  host-failure validation, identity-aware progression, failure-cache
  retention/counting, replay and CAS fencing, preview reduction, the locked
  atomic write, and the legacy-compatible JSON/Markdown result. Generated
  receipt-bound ACK/failure hints carry a versioned bounded fact packet and
  enter that transaction directly through the native CLI. Python no longer
  participates in the recurring path. Its decision-free compatibility adapter
  remains only for explicit in-process and unbound manual callers and exits
  when those callers adopt the generated route. Host automation mutation stays
  an external Python effect.
- Quota spend commit: TypeScript revalidates the compact before/after transition,
  constructs the canonical public-safe spend event, fences the effect with a
  locked index CAS, and commits JSON, Markdown, index, and transaction receipt
  as one repairable operation. Same-effect retries are idempotent, cross-effect
  drift conflicts, and a prepared transaction repairs a partial artifact set.
  The receipt binds the pre-append index digest and byte offset, so a retry can
  repair only its own truncated final JSONL row while unrelated corruption
  still fails closed.
  Python retains `should-run`/settlement fact projection plus one coarse
  transport call and the legacy kernel index lock; it no longer constructs or
  writes the spend event.
- Quota void commit: TypeScript finds the referenced spend under the mutation
  lock, reduces the before/after accounting decision, constructs the canonical
  correction, and commits its JSON, Markdown, index row, and prepared receipt
  through the closed spend/void accounting-artifact kernel. Same-effect retry
  replays or repairs one transaction; a fresh CLI invocation remains a fresh
  effect and therefore preserves the existing ability to append another
  correction for the same spend target. Malformed index rows now fail closed
  instead of being skipped. Void artifact names include an effect digest and
  JSONL rows use compact JSON; public payload semantics remain stable. The
  shared kernel also validates persisted receipt/path identity for spend
  recovery. Python retains `should-run` facts, UUID/clock ownership, one coarse
  transport call, and the legacy cross-writer index lock.
- Local task-lease lifecycle: native TypeScript transactions now own acquire,
  renew, transfer, release, terminal verification, holder verification, and
  fence close. They own boundary decode, handoff and owner/Todo eligibility,
  same-Todo and overlapping-write-scope conflicts, compare-and-swap,
  generation/idempotency rules, operation and fence receipts, the per-goal
  mutation lock, atomic lease persistence, and canonical results. Python
  projects compact registry, active-state, event-log, and rollout-log facts
  with before/after source digests, then makes one native transaction call.
  TypeScript revalidates those sources under the lease lock before decisions
  and immediately before writes. Closed fence replay is generation-bound: a
  non-required receipt is reusable only while no lease record exists, a
  committed release must still match the exact retired generation, and an
  aborted close can re-verify only the same active generation under a new lock.
  The provider-neutral coordination executor reaches the same pure TypeScript
  decisions for acquire, renew, transfer, and release through typed Python
  adapters. Shared provider execution, CAS, and authority receipts tracked by
  #3669 remain outside this cutover.
- Quota monitor-poll commit: TypeScript revalidates quiet, due, external, and
  exact-blocked-wait admission; constructs the canonical monitor target and
  event; journals a Todo-provider intent before mutation; and owns effect
  replay, index CAS, artifact-path fencing, and prepared/committed repair. A
  no-Todo poll and every completed replay use one reduction. A real Todo
  writeback remains an explicit idempotent Python provider between one
  preflight and one final reduction. Provider retry is bound to a persisted
  monitor effect identity, and stale older effects cannot overwrite a newer
  observation.
- Task-lease acquire: TypeScript owns identity normalization, settlement-plan
  projection, provider failure classification, ordered receipt construction,
  and the canonical result. Python invokes the existing atomic provider between
  one preflight and one final reduction; the provider retains the per-goal lock,
  owner eligibility, conflict, compare-and-swap, idempotency, and lease-file
  durability checks. Invalid identities stop before the provider, while a
  crash/retry after the provider re-enters its same-key idempotent path.

The quota-accounting cutovers remove the Python spend and void event builders
and their three-file writers. Their bounded facades exit when quota decision
and the top-level CLI execute in-process TypeScript, all run-index writers use
the native lock, and the legacy Python void API compatibility window closes.
Until then Python supplies compact projection facts, clock/effect identity,
result validation, and the shared legacy index lock. The Todo cutover removes
the Python state-evaluation dataclass, local identity
projection, replay helper, and public runtime handlers for those implementation
leaves. The remaining Python Todo facade owns fact projection, transport,
external command execution, source compare-and-swap, legacy response
projection, and the actual Markdown/event write. It exits when those writers
and the CLI move into the native TS transaction. The remaining fine-grained
Turn facade exits after quota and host-adapter callers move to their own coarse
transactions. The
task-lease semantic facade, atomic Python providers, settlement bridge
operation, and lifecycle rule engine are deleted. Python retains compact source
projection, one process transport, context-manager plumbing that carries the
opaque fence token/receipt id, legacy response projection, and compatibility
imports for existing Python callers. Those surfaces exit when the top-level
LoopX CLI, Todo writers, and authority-source adapters call the TypeScript
transactions in-process. The shared Python/TypeScript lock protocol remains for
the Python handoff-mode transition and other cross-runtime holders; it exits
when no Python writer acquires the per-goal lease lock. Vision checkpointing
remains a separate refresh/writeback transaction because it does not share the
delivery-selection lifecycle phase.

Lifecycle receipts recover a completed mutation or a held/closed fence after a
transport response is lost or the owning caller exits. Long-lived fence locks
record the Python caller PID rather than the managed Node server PID, and stale
reclaim uses token claims plus replacement-resistant file identity before
retiring a lock. This is not an exactly-once guarantee for a timed-out handler
that is still executing concurrently inside the same Node process; callers must
not start a second independent operation while that handler may still be live.

#### Quota void commit migration economics

| Field | Receipt |
| --- | --- |
| Canonical owner | Before: Python `slot_accounting.py` owned spend-target lookup, correction reduction, event/result construction, artifact allocation, and JSON/Markdown/index persistence. After: versioned TypeScript `quota.void.commit` owns those semantics plus effect fencing, index CAS, receipts, replay, and repair through the closed spend/void accounting kernel. |
| Legacy semantic code deleted | 212 Python product LOC covering the prior void lookup, transition, event/projection, path-allocation, and JSON/Markdown/index writer path. |
| Bridge code added | 263 Python diff LOC: the 243-line bounded `void_commit.py` transport/compatibility facade plus 20 import, re-export, normalization, and route-wiring lines in `loopx/quota.py` and the legacy `slot_accounting.py` surface. |
| Cross-runtime calls | The public execute and dry-run paths move from zero crossings to one coarse request/response. Exact-effect replay or repair also uses one request/response. Distinct CLI invocations remain distinct effects; the legacy two-step preview-plus-record compatibility surface uses one call per entry point. |
| Product-code net change | Product code is +2,210/−898 LOC, net +1,312. Tests/examples are +1,416/−3, net +1,413; build configuration is +3 and docs are excluded. The production shared kernel is already used by spend and void, replacing 671 lines in `spend_commit.ts` rather than creating a speculative framework. |
| Migration scaffolding | No migration-only worker, parity corpus, or temporary schema framework is added. Native boundary/invariant/replay/CAS/repair tests remain as shipped and persisted contracts; Python bridge tests exit with the compatibility facade. |
| Facade exit | Delete the Python void facade when quota decision and the top-level CLI run in-process TypeScript, all run-index writers use the native lock, and the legacy `build_*void*`/`record_*void*` Python API compatibility window closes. |
| Correctness and performance | Typed-decoder negatives, legacy target compatibility, effect isolation, index CAS, malformed receipts and paths, exact index-row identity, supported duplicate-index repair, concurrent mutation, truncated-tail repair, public CLI behavior, and clean wheel/sdist semantic probes pass. Across 16 cold starts, p50/p95 is 230.88/260.92 ms; 128 warm typed pings are 1.07/1.29 ms and warm void previews are 1.93/2.34 ms. Across 64 durable facade transactions, commit is 30.64/37.49 ms and exact-effect replay is 8.05/9.86 ms. Daemon RSS is 108.38 MiB idle and 109.80 MiB after 256 requests. In 64 interleaved full-CLI pairs, baseline/candidate p50/p95 is 736.51/828.68 versus 779.52/856.49 ms: p95 +27.81 ms (+3.36%). The absolute delta is the measured cost of one new managed-runtime fingerprint/request plus prepared-receipt durability; the percentage stays below the 5% material-regression gate, and Stage 3 removes that crossing. |

#### Task-lease acquire migration economics

| Field | Receipt |
| --- | --- |
| Canonical owner | Before: Python owned the atomic acquire provider and TypeScript reduced settlement around it. After: `task_lease_acquire.ts` owns the complete locked transaction and canonical result. |
| Legacy semantic code deleted | 973 product LOC: the Python provider/acquire composition and conflict path, the Python↔TS settlement bridge/reducer and handler, and legacy CLI settlement projection. |
| Bridge code added | About 641 gross product LOC are bounded compatibility code: compact Python authority projection plus one managed-runtime request, the compatibility import, the shared Python/TypeScript lock protocol, and the typed NoKV/coordination decision adapter. The local projection/import exit with the top-level Node CLI; the dual lock exits with the remaining lease writers and fences; the coordination adapter exits when that executor moves to the native runtime. |
| Cross-runtime calls | Public acquire and replay paths move from two request/response reductions to one native transaction request/response. |
| Product-code net change | Product code is +2,130/−1,122 LOC, net +1,008. Tests and fixtures are reported separately at +898/−1,081; build configuration is +4. |
| Migration scaffolding | The task-lease settlement characterization, fault-matrix, incident-replay, and fixture slices were deleted. Native invariant, crash/retry, direct-CLI, adapter, and cross-runtime lock tests replace them; no migration-only worker remains. |
| Facade exit | The semantic facade, atomic provider, settlement operation, and legacy CLI projection exit in this cutover. Only source/transport compatibility and cross-runtime serialization remain, with the deletion triggers above. |
| Correctness and performance | The public CLI matched the prior implementation in five acquire/replay/failure scenarios; 20 focused native tests, the 207-test Node suite, 4,615 Python tests (12 skipped), crash/retry and packaged-wheel smokes pass. In a matched 16-sample full-CLI run, happy-path p95 moved from 1,593.7 ms to 1,167.8 ms and replay p95 from 513.3 ms to 445.4 ms; medians were 364.6→425.6 ms and 343.3→351.9 ms respectively. |

#### Task-lease lifecycle migration economics

| Field | Receipt |
| --- | --- |
| Canonical owner | Before: Python owned renew, transfer, release, terminal/holder verification, and fence close around the native acquire transaction. After: `task_lease_lifecycle.ts` owns all six operations, their locked persistence, and their canonical receipts/results. |
| Legacy semantic code deleted | The Python lifecycle decision, CAS, lease-write, and in-process fence rule paths are removed; Python keeps only authority/source projection, managed-runtime transport, context-manager adaptation, and legacy public payload projection. |
| Cross-runtime calls | Each lifecycle verb uses one coarse native request/response. A held fence intentionally spans two calls, verify then close, because the caller's Todo mutation occurs between them while the same lock token remains authoritative. |
| Recovery contract | Operation receipts fence retry identity and expected generation. Fence receipts distinguish acquired, held, and closed states; replay revalidates current authority and the current or retired lease generation before returning an idempotent result. |
| Locking debt | PID liveness, token claims, stale reclaim, and replacement-resistant file identity make the shared lock safe across Python and Node. This bounded protocol is deleted after the handoff-mode transition and every remaining Python lease-lock holder move in-process. |
| Out of scope | This cutover shares the ordinary lifecycle decision but does not implement #3669's shared-provider execution, CAS, or authority receipts, and does not promise exactly-once execution for a second request issued while the original Node handler is still running after a client timeout. |

#### Todo terminal lifecycle migration economics

| Field | Receipt |
| --- | --- |
| Canonical owner | Before: Python owned terminal admission, successor derivation, and archive retention, while completion reduction and lease operations crossed narrower TS boundaries. After: `todo_lifecycle_decision.ts`, `todo_successor_derivation.ts`, `todo_terminal_lifecycle.ts`, and `todo_archive_selection.ts` are the typed owners of terminal admission, successor defaults/inheritance/bindings, lease release, completion reduction, CAS, receipt replay, and archive selection. The terminal transaction imports the successor and archive owners directly; legacy Markdown/event writers call their strict wire handlers and only materialize the returned proposal. |
| Legacy semantic code deleted | 284 Python product LOC are removed from semantic ownership: 74 lines for terminal decision plus archive eligibility/order/standing-receipt selection, and 210 lines of duplicated successor priority, capability/binding, exclusion, continuation, and predecessor-link derivation across Markdown complete/supersede and event completion. The remaining Python complete/supersede bodies are unpromoted compatibility writers, not a second terminal decision owner. Other deleted lines are adapter reshaping and moves and are not counted as payoff. |
| Bridge code added | 937 gross product LOC are classified as bounded transport/compatibility: the 538-line `provider_terminal_lifecycle.py`, 135-line successor intent/result adapter, 173-line local TS request decoder/router delta, 33-line legacy archive result adapter, 10 handler-registration lines, 6 projection-settlement lines, and 42 lines that route Turn durable readback to canonical authority after promotion. The 29-line `resolve_todo_state_path` extraction is a move, not payoff. Host-local validation declaration storage/execution is a retained external effect and is not mislabeled as bridge deletion. |
| Successor ownership | The public caller owns requested successor text and options. Python serializes that intent and adapts the typed proposal to the legacy writer. TypeScript alone derives inherited priority, default task class, capability binding, user binding, exclusions, same-agent continuity, and `unblocks_todo_id`; the promoted lifecycle derives and validates these facts inside the same provider transaction before atomically committing the target, successors, lease, and receipt. The legacy and event paths invoke the same pure TS decision through one effect-runtime call. |
| Cross-runtime calls | Measured at the public facade: promoted complete without validation, supersede, and archive use three request/responses (`todo_list`, terminal/archive transaction, projection readback). A validated complete uses four (`todo_list`, terminal preflight, terminal finalization, projection readback) plus one declared host-local validation effect. After an injected post-commit projection crash, the first attempt uses two calls and the receipt replay uses three. The promoted happy path did not exist before this cutover; a legacy terminal call uses the existing TS admission decision and adds one coarse successor-derivation call only when it has generated successor intent. |
| Product-code net change | Final merge-base classification is +4,051/−364 product LOC, net +3,687; tests/fixtures/examples are +3,594/−156, net +3,438; generated contracts are +3/−0 and docs are excluded. The increase delivers a complete provider-neutral transaction, one successor semantic owner, real File/PostgreSQL conformance, public facade parity, and durable mutation gates; it is not counted as deletion payoff. |
| Migration scaffolding | The production-scale fixture, three-arm rehearsal, provider conformance, public legacy/promoted parity matrix, and mutation cases remain because they express durable migration contracts. The compatibility facade and its call-count assertions exit with the facade; provider-neutral transaction and archive-order mutation coverage remain. |
| Facade exit | Retire the legacy successor-derivation/archive-selection crossings and their call-count tests when the last Markdown/event business writer migrates. Remove terminal facade portions as registry/lifecycle inputs and journal consumers converge; a native CLI permits full transport removal but is not required to delete duplicated decisions. Keep only caller-required input, private validation execution and projection-delivery adapters, even if they remain Python. Delete `resolve_todo_state_path` only after its concrete path consumers disappear; keep permanent Markdown rendering and qualified import/export. |
| Correctness evidence | Independent archive-order/standing-receipt semantics kill an oldest-selection mutant; optional `note`/`evidence`/`reason` cover `None`, empty, ordinary, Python-Unicode-whitespace-only, and whitespace compaction before/after promotion. Public-entry tests prove canonical commit followed by Turn-journal crash/retry settles once, logical retry tolerates prose changes but rejects different successor intent, rejected/concurrent/crash-recovered validated create publishes only the accepted digest sidecar, and legacy/promoted illegal actors retain a domain-rejection class. Independent successor tests pin priority, binding, exclusion, continuation, and predecessor-link inheritance. Stage 2C proves provider-first fence routing, live-lease import, orphan-history filtering, management-lock exclusion, replay, and zero-write previews. File and real PostgreSQL providers execute the same terminal conformance, while the independent legacy arm remains mandatory compatibility evidence. |

The monitor-poll cutover removes the Python admission-policy and monitor-target
modules and the Python event/replay/artifact writer. Its bounded facade exits
when quota `should-run`, Todo monitor persistence, status projection, and the
remaining run-index writers execute in the native TypeScript process; until
then it carries compact facts, the named Todo provider, legacy after-projection,
and the shared Python index lock only.

The final merge-base migration economics receipt for this cutover is:

| Field | Evidence |
| --- | --- |
| Canonical owner | Before: Python `monitor_poll.py`, `monitor_poll_policy.py`, and `monitor_target.py`. After: the versioned TypeScript `quota.monitor_poll.commit` transaction owns admission, target/event/result construction, replay/CAS, provider intent, and durable artifacts; Python retains compact fact projection, the named Todo provider, transport, and legacy after-projection only. |
| Legacy semantic code deleted | 826 Python product LOC: 601 replaced lines in `monitor_poll.py`, the 161-line policy module, and the 64-line target module. |
| Bridge code added | 495 Python diff LOC used only by the bounded bridge: 455 lines across `_NativeMonitorPollRejected`, `_mapping`, `_monitor_candidate`, `_due_monitor_candidates`, `_vision_wait_state`, `_registry_due_monitor`, `_decision_packet`, `_observation_packet`, `_index_digest`, `_native_result`, `_request`, `build_quota_monitor_poll_event`, `find_quota_monitor_poll_turn`, `_status_with_monitor_poll`, `_reload_status_after_monitor_writeback`, `_monitor_poll_failure`, `_capability_declaration_retry`, and `record_quota_monitor_poll_for_decision`, plus 40 import/schema wiring lines. The 34-line `_provider_writeback` is excluded because it adapts the retained real provider. |
| Cross-runtime calls | Before: zero because Python owned the whole path. After: one request/response for a no-Todo write, exact replay, or recovery; one preflight plus one final reduction when the real Todo provider runs. |
| Product-code net change | 2,743 added minus 831 deleted product LOC, net +1,912; tests/examples are separately 1,045 added minus 242 deleted, net +803, and docs are excluded. The temporary increase buys one complete transaction and cannot repeat: the next deletion is the 495-line bridge when quota decision, Todo persistence, status projection, and remaining index writers are native. |
| Migration scaffolding | Deleted the 218-line implementation-specific policy smoke and 18 target-helper assertions. No temporary parity harness is committed; typed boundary, public CLI, replay/CAS, malformed-input, provider, and repair tests remain because they express shipped or persisted contracts. |
| Facade exit | The Python facade remains only for compact source facts, the Todo provider, one shared cross-writer lock, transport, and legacy result projection. Delete it when `should-run`, Todo monitor persistence, status projection, and every run-index writer execute in the native TypeScript process. |
| Correctness and performance | Identity/admission, effect isolation, provider fencing, malformed receipts, concurrent CAS, crash repair, packaging, and launcher coverage pass. Managed-runtime cold start is 274.35/450.44 ms p50/p95, warm event 1.13/1.72 ms, durable commit 2.06/2.27 ms, and memory is 126.0 MiB idle/after burst. After replacing the prepared-plus-staged receipt sequence with one conservative prepared WAL that retains the index as commit proof, and skipping Git subprocesses only when a registry is provably outside a worktree, the final 64 interleaved full-CLI pairs report Todo write baseline/candidate p50/p95 of 663.34/971.40 versus 631.96/878.10 ms (candidate p95 -93.31 ms, -9.61%) and replay of 598.23/910.75 versus 580.13/900.69 ms (candidate p95 -10.06 ms, -1.10%). Both p95 deltas stay within the 5% and 25 ms full-CLI limits, resolving the earlier owner-review hold. |

### Stage 3 — CLI and App convergence

Ship a native TS CLI that imports the kernel in-process. Keep one automatically
selected authority path: direct in-process execution for CLI-only use, or the
managed daemon when the App/scheduler already owns the workspace. Remove the
Python bridge and its protocol after no production caller needs them.

The receipt-bound scheduler ACK/failure route is the first bounded native-CLI
slice in this stage. It is an exact launcher dispatch, not a generic Node
router, and leaves `quota should-run`, host automation mutation, and broader
quota policy in their existing owners.

### Stage 4 — Distribution cleanup

Package the kernel for npm and LoopX release artifacts, remove the Python
runtime requirement, and decide whether the optional daemon ships as a normal
Node entry point or a LoopX-built single executable. Do not silently depend on
an unofficial third-party Node wheel.

## 5. Payoff-phase PR contract

Every later migration PR includes a **migration economics receipt** in its
description and validation comment:

| Field | Required evidence |
| --- | --- |
| Canonical owner | Owner before and after the cutover; no ambiguous dual authority |
| Legacy semantic code deleted | Product LOC of replaced Python rules, fine-grained APIs, enums/dataclasses, and implementation-only adapters removed |
| Bridge code added | Product LOC added solely for Python↔TS transport or compatibility |
| Cross-runtime calls | Happy-path and recovery-path request/response counts before and after; target one request/response when effects are TS-owned or no provider is pending, otherwise at most one preflight plus one final reduction while a real Python provider remains |
| Product-code net change | Added minus deleted product LOC, reported separately from tests, fixtures, generated files, and docs |
| Migration scaffolding | Characterization/parity helpers added, retained, or deleted, with a concrete removal trigger |
| Facade exit | Facade deleted now, or the exact remaining caller/compatibility contract and deletion condition |
| Correctness and performance | Invariants, negative cases, matched end-to-end baseline, packaging, crash/retry, and host coverage relevant to the changed transaction |

LOC uses the final merge-base diff and classifies production code separately
from tests, fixtures, generated files, and docs. Moved code counts as deletion
plus addition; bridge LOC must name the functions whose only purpose is
cross-runtime transport or compatibility. Round trips are counted on one named
public happy path and its retry/recovery path, not inferred from handler count.
For a collection projection, exercise the caller with one item and then several
within the same page. Count requests to the migrated projection on both inputs.
If each additional item adds a round trip for the same predicate or formatting
step, move that loop into the TypeScript owner before cutover. Keep pagination
and calls to an external provider visible as separate counts.

A PR that only relocates code, adds a handler, or increases bridge surface
without deleting authority does not pass this phase. A temporary net increase
may be accepted for one cohesive transaction only when the receipt shows why
the bridge is bounded and which next deletion realizes the gain. That exception
cannot be chained across open-ended leaf migrations.

Stable primitive decoders may be shared through the existing small runtime
decoder module. Domain decoders stay in their bounded contexts; this RFC does
not authorize a generic schema framework.

## 6. Correctness and performance gates

### Correctness

- Independently stated algebra properties: identity, associativity where
  applicable, ordering, short-circuit, replay, and effect-id isolation.
- Exact output parity for the pinned characterization corpus.
- Negative cases for malformed state, cross-effect overwrite, partial commit,
  cancellation, permission denial, and budget rejection.
- Boundary decoders reject missing fields, wrong types, unsupported schema
  versions, and oversized or malformed payloads before domain dispatch. The
  cutover inventory lists any remaining `as unknown as T` seam and proves that
  it is guarded; promotion requires removing unvalidated assertions from the
  migrated domain's authority inputs.
- Awaited writes emit receipts only after their declared durability point;
  concurrent same-key mutations are serialized or use a tested CAS contract,
  and retry identity distinguishes successive checkpoints within one Turn.
- Process crash and retry cannot duplicate a committed internal effect.
- An operator- or agent-facing read model that is added or migrated emits
  `projection_envelope` through `projection.envelope.seal`. Its tests cover a
  stale source, an unreadable source, an incomplete scope and a replayed copy.
- Wheel and sdist are installed into fresh environments and execute deep
  semantic probes from packaged files.

#### Caller-observable semantic parity is a promotion gate

Every Python-to-TypeScript cutover inventories the behavior of every production
caller branch before implementation. The inventory covers accepted input and
default normalization; supplied, omitted, empty, and explicit-clear arguments;
eligibility and overlapping-rejection precedence; complete diagnostics and
remediation; dispatch-to-persistence readback; authority, ownership, receipt,
and no-effect outcomes; and replay or concurrent updates when the transaction
supports them. Equal reason codes or successful provider conformance do not
establish parity.

The cutover PR records machine-replayable execution receipts for an immutable
baseline revision and the exact reviewed head. Both runs use the same bounded
script, synthetic fixture fingerprint, public production entrypoint, and real
affected backend unless an intentional delta is declared and independently
approved. Each receipt names the revision, command, backend, exit status,
normalized observation fingerprint, and public-safe evidence pointer or inline
observation. Normalization may remove documented nondeterminism such as a
temporary path or timestamp, but never diagnostics, field presence, precedence,
persisted state, identity, ownership, or effects.

The same harness must demonstrate regression sensitivity: it fails an
independently stated invariant on the historical defect or a deliberate
semantic mutation, such as dropping a field or diagnostic detail or adding a
stronger precondition, and passes on the fixed head. A unit test that bypasses
the production entrypoint, or a suite in which every provider already shares
the candidate rule, is supporting coverage rather than baseline/head proof. If
the real backend or immutable baseline cannot be exercised safely, promotion is
held as `not_yet_proven`; prose cannot waive the gap.

This qualification is offline evidence, not a second authority. Production
does not dual-run Python and TypeScript, derive expected results from the
candidate, or retain the legacy rule after cutover. Intentional behavior changes
are separated from parity rows, justified against the public contract, and
approved explicitly. After promotion, only fixtures that express durable public
or persisted semantics remain.

Characterization output is evidence, not specification. If a pinned behavior
contradicts an independently reviewed invariant, the PR must disclose and
separately approve the behavior change. Once the old authority is removed,
promotion also requires deleting characterization machinery that serves only
that implementation comparison; durable regression fixtures may remain when
they express a public or persisted compatibility contract.

#### Canonical Todo recovery qualification (2026-10-21)

Canonical Todo readback does not make a separately declared Goal source optional.
Quota still refuses automatic work when that declared state file is missing.
Recovery fixtures therefore retain the original Goal prose and remove only its
legacy Todo display after capture. File and SQLite CLI checks exercise monitor
repair, generation waits and capacity recovery without recreating Todo display.
Separate missing-source and restore checks retain the Goal health guard. These
checks qualify the bounded Todo recovery paths; full Goal-source migration
remains separate.

### Performance

Measure cold startup separately from steady-state execution. Every transaction
cutover reports:

- managed runtime cold-start p50/p95;
- warm typed request p50/p95;
- representative complete transaction p50/p95 and cross-runtime round trips;
- full CLI p50/p95 versus the pinned Python baseline;
- daemon memory after idle and under a bounded request burst.

The default acceptance target remains warm, non-durable internal transitions
below 2 ms p95 and no material full-CLI regression (greater than 5% or an
unexplained 25 ms additive p95). Durable transactions are compared with a
matched durability baseline rather than the 2 ms kernel budget. A miss, or a
tail regression hidden by a faster microbenchmark, is an owner review gate and
cannot be silently relaxed.

Default delivery applies these performance gates to the shipped default profile,
currently SQLite for new local Goals. File performance is separate: disclose a
File-only miss without blocking an otherwise qualified default SQLite delivery.
Explicit File performance claims still require File qualification. Correctness,
durability, authority, data integrity and recovery remain required for every
affected supported backend. Declare the profile in existing review evidence;
preserve historical failures and frozen experiment criteria when a maintainer
changes the qualification scope. See the [validation rule](../../development/testing-and-quality.md#default-provider-performance-qualification--默认-provider-性能资格).

## 7. Install, upgrade, and rollback

The migration must not ask users to manage a service. The Python-transition
release requires Node.js 22.18.0 or newer, but installer and `loopx doctor`
must detect it before normal control-plane work and provide exact remediation.
The current source checkout raises that floor to Node.js 22.22.3 because this
release embeds the WAL-reset-fixed SQLite driver.
The wheel and sdist carry the TS source and versioned schemas.

The runtime is healthy while idle-exited: `stopped` means the next
control-plane request will start it automatically, not that the user must run a
daemon command. CLI and App surfaces consume the same lifecycle projection
(`running`, `stopped`, or `unavailable`) and stable diagnostic code. Raw stderr,
tokens, local paths, and private runtime metadata are not projected.

Node launch observation remains in the existing Python transport adapter; it is
not a second control-plane decision owner. Startup and doctor share its bounded
probe and distinguish unknown compatibility after a timeout or launch failure
from a parsed unsupported version. A later cold-start failure during deep doctor
must retain the same diagnosis and recovery, even after its initial probe
succeeded; recovery is verified by retrying the actual request. The
[host diagnostic contract](../../reference/protocols/host-integration-surface-v0.md#managed-node-startup-diagnostics)
defines the budgets, stable codes and recovery. This repairs readiness diagnosis;
sustained runtime and whole-task performance require separate evidence.

The runtime fingerprint includes every executed TS module and contract. An
upgrade starts a runtime for the new fingerprint; an old process can finish
in-flight work and exits on idle. Requests carry stable effect identities, so a
transport retry is safe only for handlers that are explicitly idempotent.

Rollback restores the previous artifact and fingerprint. Persisted state is
not rewritten into a TS-only format until a separately qualified state-schema
cutover.

## 8. Non-goals and stop conditions

- No permanent Python and TS semantic twins.
- No server per domain and no generic arbitrary-command executor.
- No big-bang CLI rewrite.
- No dual-write of production semantic state as a migration strategy.
- No performance claim from microbenchmarks alone.
- No more flat migration of leaf helpers merely because the bridge exists.
- No duplicate Python enum/dataclass retained without a named public import,
  persisted wire contract, or unmigrated caller.
- No permanent characterization harness for an implementation that no longer
  exists.

Stop or replan if the bridge becomes user-managed, a migrated rule still has a
Python semantic owner, the handler boundary becomes chatty, two consecutive PRs
increase bridge/scaffolding without retiring a facade, or a transaction cannot
meet its invariant/recovery/performance gates without weakening existing
behavior.

## Appendix A: Execution ledger

Measured delivery records live in the [per-entry ledger](ledger/typescript-control-plane-migration-v0/).
Each entry names its delivered boundary and remaining acceptance gaps; the T1–T4
checkpoints above remain the current migration plan.

- Checkpoint moved to the execution ledger: [T2 Agent-addressed read checkpoint](ledger/typescript-control-plane-migration-v0/2026-09-21-t2-agent-addressed-read.md).

### T2 canonical read and display confirmation boundary

Canonical single-Todo and full-source reads now have one read-only TypeScript
module, separate from mutation orchestration and sharing the provider opening
boundary. Projection delivery composes a revision confirmation with the existing
full-source read; ordinary callers retain their response shape. Python owns
physical Markdown durability and rendering. TS owns current-head comparison,
latest/pinned intent and bounded retry. Committed refresh and same-Turn recovery
reuse that path, with one complete planning snapshot also owning missing-work
diagnostics. This removes Python retry/admission policy and the promoted record's
second Markdown-based Todo diagnosis;
no new RPC method, durable ACK or provider default. The stronger confirmation
costs one additional read on a stable delivery. Full L5/D1 qualification, D2 and
cutover remain open; see the [projection contract](../../reference/protocols/active-state-structured-projection-v0.md).

### Reviewed coordination cutover ownership

Saved-plan execution and fenced recovery now share the TypeScript promotion
owner. Fresh-source qualification wraps durable lineage qualification; recovery
uses that same lineage rule after exact fence verification. The Python CLI loads
a reviewed JSON carrier and transports fresh observations, without recreating
plan hashes, recovery decisions or receipt proof. Both commit paths share one
receipt/first-transaction readback contract.

This is a migration orchestration checkpoint, not completion of Stage 3 or a
default-provider flip. Integrate claim-preserving migration separately, retain
real-backend and captured-source qualification, and retire Python only where its
actual callers have moved. [Operator contract](../../reference/reviewed-coordination-promotion.md).

### Todo summary decision ownership

S7 due-Monitor fairness uses this same typed planning owner: after eligibility,
claim/profile/priority ranks remain authoritative, while due time now precedes
display index for equally ranked timed work. Selection precedes the one-row
transport cap; general presentation and untimed wire compatibility remain.
Real legacy/File/SQLite CLI journeys cover successive Monitor selection, exact
poll replay and no extra debit. Per-Turn settlement and owner cadence remain;
this closes index-based selection starvation, not multi-duty host capacity or
same-wake continuation. See [the caller contract](../../reference/todo-work-counts.md#due-monitor-selection-before-display-limits).

Adjacent deadline correction: projected Agent/User frontier waits must compare
UTC instants rather than ISO spelling, preserving the pre-compaction evidence
and three live callers (quota compaction, monitor wait, scheduler continuation).
An isolated typed read crossing previously made the measured warm scheduler
consumer slower, despite preserving its semantics. The existing quota-planning
batch now discovers addressed gate and Monitor deadlines before display caps,
correcting earliest-gate loss without an additional crossing. It shares v3
Monitor due/gap selection and the same observation instant, while preserving
older planning wire versions. It removes Python's second gate-list filter.
Keep the remaining Python current-time/raw-summary rule: bounded resume/handoff
sources and scheduler freshness still need a cohesive already-needed batch,
with same-load cost and installed File/SQLite negative cases before retirement.
Do not open a duplicate follow-up or treat rule relocation as optimization.
Release-default SQLite qualification, full T4 and live host wait qualification
remain open; the source new-Goal default is recorded in the current frontier above.

One TS summary batch now owns selected-source counts, display allocation,
recent-completion chronology, orchestration candidate positions and closure
proofs. Python retains decoding, public field allowlists and rendering. The
old Python claimant selector and aggregate branches are retired; the internal
lane and closure RPC entries are replaced without retaining unused wire paths.
Public `todo_summary_v0` and persisted records do not change. Full-source
relationship evaluation is reused before selection, and source completeness is
preserved independently of query matching. See [semantics and rollback](../../reference/todo-work-counts.md).
This advances T3/L5; it does not replace D2/D3 or flip a provider default.

The existing typed frontier owner also classifies claimant/exclusion lanes and
exact diagnostic floors for wait, fallback and replan readers. One Goal-context
reduction shares fresh counts with its nested helpers, while standalone calls
remain fresh. Python retains fact/result codecs and original row identity;
there is no persisted cache, new packet field or changed execution authority.
The same real File/SQLite entrypoints must qualify functional parity; full-CLI
performance follows the default SQLite profile and explicit additional targets
in §6. Fewer crossings alone do not explain a whole-CLI tail regression or
complete writer/backup/default-provider retirement.

Fresh public-boundary scanning retains its specialized Python regex / Host IO
owner. Characterization covers all eleven `splitlines`
separators, Unicode regex folding, casefold expansion false positives, ordered
multi-rule hits, credential references, the public-host exception and literal
metacharacters. These are scanner semantics, not a new decision owner or cache.

A folded-literal union intervention reduced the exact quota scan population's
median wall / CPU cost by 8.5% / 6.9% with complete scanner payload parity.
Its fixed 32 alternating full-CLI pairs per provider still produced File p95
976.33 → 986.84 ms (+10.52 ms / 1.08%) and SQLite p95 936.00 → 962.34 ms
(+26.33 ms / 2.81%). The latter misses the unchanged unexplained 25 ms target,
so the runtime candidate was withdrawn. All samples remain evidence; profiler
observations do not establish the tail cause or waive the qualification.
Further full-payload controls rejected folded-line reuse and literal regex
disjunctions; composing the existing direct-loop and line-union interventions
improved scanner wall time by only 3.6%. An independent fixed 32-pair A/A control
per provider, with identical runtime bytes and the same complete CLI workload,
still differed by -8.20 ms / -0.84% File p95 and -85.95 ms / -9.90% SQLite p95
between checkout contexts. All 128 commands retained the expected selection and
frontier. This identifies a comparison confound, not its cause or an optimizer
qualification; the earlier failed candidate and all observations remain.
A same-checkout cold/warm control then isolated runtime startup: all 32 cold
samples changed the setup PID and were slower than their warm partner; warm
samples retained substantial variability. This explains a startup contribution,
not the historical A/A tail difference.

The next intervention rejects unsupported regular filenames before repeated
canonical resolution in both Git enumeration and directory traversal. Symlinks
still resolve before suffix/local-name eligibility; tracked pruned-directory
files, explicit file roots and fresh retargets retain their original behavior.
On the unchanged package-root workload it removed 602 of 3,281 resolution calls
with full payload parity; eight alternating scan pairs improved median wall
time by 5.1%. Fixed 32-pair full quota CLI comparisons per provider used one
physical checkout and verified warm setup PID reuse in every sample. File
p50/p95 was 708.70/891.78 → 689.04/856.32 ms; SQLite was
758.55/1036.27 → 769.41/1026.34 ms. Both pass the original additive 25 ms and
5% tail budgets, while SQLite's slightly higher median limits the improvement
claim. This qualifies this enumeration intervention, not the withdrawn filter,
the historical frontier/direct-loop holds or a frozen multi-command deadline.
Preserve those separately from new-Goal defaults, recoverable imports, the
developer trial and last-caller retirement.

2026-09-24: [Typed complete-source assembly and remaining delivery packages](ledger/shared-goal-authority-state-provider-v0/2026-09-24-source-capture.md) unify source construction, identity rejection and current-graph membership; L7/D2/D3 and provider defaults remain open.

2026-09-24: [Leased continuation and remaining local-default packages](ledger/shared-goal-authority-state-provider-v0/2026-09-24-leased-continuation.md).

Event replay and the reconciled cutover inventory: [2026-09-25](ledger/shared-goal-authority-state-provider-v0/2026-09-25-event-replay.md).

### Settlement-addressed Turn journal readback

The native query now owns recovery lookup and completion capability evidence,
with shared write/read status-phase checks. See the [2026-10-02 checkpoint](ledger/typescript-control-plane-migration-v0/2026-10-02-turn-journal-readback.md) for compatibility, measured cost, validation boundaries and facade exit.

- Summary-display final-head qualification and preserved tail cohorts: [2026-10-27 follow-up](ledger/typescript-control-plane-migration-v0/2026-10-27-todo-summary-qualification.md).
- Quota summary composition in one `todo.quota_planning.project` crossing with source references: [2026-11-02 cutover](ledger/typescript-control-plane-migration-v0/2026-11-02-quota-summary-transaction.md).
- Complete global summary and gate read transactions: [2026-11-02 checkpoint](ledger/typescript-control-plane-migration-v0/2026-11-02-global-manager-reads.md).
- Complete global-risk read ownership: [2026-11-02](ledger/typescript-control-plane-migration-v0/2026-11-02-global-risks-read.md).
- Complete durable-completion evidence read: [2026-11-02 owner and crossings ledger](ledger/typescript-control-plane-migration-v0/2026-11-02-completion-evidence-read.md).
- Complete status task-graph composition: [2026-11-02 checkpoint](ledger/typescript-control-plane-migration-v0/2026-11-02-status-task-graph.md).
- Complete adaptive child admission decision: [2026-11-02 checkpoint](ledger/typescript-control-plane-migration-v0/2026-11-02-adaptive-child-admission.md).
- Progress-review receipt qualification: [2026-11-02 checkpoint](ledger/typescript-control-plane-migration-v0/2026-11-02-progress-review-qualification.md).
- Global Todo readiness complete owner cutover (both consumers): [2026-11-02 ledger](ledger/typescript-control-plane-migration-v0/2026-11-02-global-todo-readiness.md).
- Selected Todo source read inside the context transaction: [2026-11-04](ledger/typescript-control-plane-migration-v0/2026-11-04-selected-context-source-read.md).
