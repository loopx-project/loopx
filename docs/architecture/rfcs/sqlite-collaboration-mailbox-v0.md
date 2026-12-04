# RFC proposal for a SQLite-backed multi-agent collaboration inbox and outbox

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Core peer mailbox storage merged in [#9880](https://github.com/loopx-project/loopx/pull/9880). Atomic local peer return routes merged in [#9911](https://github.com/loopx-project/loopx/pull/9911). Read receipt indexing and team-load improvements are tracked separately.
- **Language mirror:** [中文版](sqlite-collaboration-mailbox-v0.zh-CN.md) is the semantic mirror.

The lifecycle header records the design decision. The implementation and qualification sections record what has shipped and which measurements remain open.

## Problem

An agent delegates work, restarts, and needs to discover the result and whether it has been consumed. The recipient must also be able to recover its request. As history grows, reading a pending page or discovering a batch of due returns should cost roughly what the current backlog and page size justify.

Core already persists this exchange. Under a request lock, peer publication writes an operation, frozen return route and recipient entry in sequence and verifies publication by readback. Reads, adoption, results and consumption have separate receipts. Atomic file replacement and stable identities support recovery, but a single publication spans files. The inbox enumerates and sorts names before filtering visibility. The return pump discovers candidates under replies and applies cache, route and lock checks. This proposal targets these two discovery paths and atomic local publication. Exact-key reads already exist and need independent measurement. [Peer publication](../../../loopx/control_plane/collaboration/peers.py) · [Inbox pagination](../../../loopx/control_plane/collaboration/inbox_read.ts) · [Return pump](../../../loopx/capabilities/manager_context/roundtrip.py)

Existing tests cover lost read responses, process termination during a page, damaged receipts and recovery of one return into the original App conversation. Inbox recovery works with File and SQLite Goal providers because collaboration receipts have their own storage. Workbench free collaboration already saves team snapshots by root thread in a SQLite coordination table. The scope here is Core peer requests and result returns. Workbench, Goal authority, native child results and channel-private outboxes retain their respective owners. [Read recovery](../../../tests/control_plane/test_inbox_read_recovery.py) · [Receipt recovery](../../../tests/test_inbox_receipt_recovery.py) · [Workbench store](../../../apps/workbench/packages/daemon/src/store.ts)

## Multi-agent collaboration acceptance

Use a two-agent exchange as the unit of acceptance. A requests an independent review. B adopts the request and returns a finding that requires revision. A opens a new client process, reads the reply with its original request identity, revises the work and starts a second review. B returns its conclusion. A consumes it and reports to the original conversation. Verify distinct request IDs across rounds, a stable ID on retry, disappearance of the consumed result after duplicate acknowledgement, and one final delivery to the original conversation. Restart clients after publication, after result creation and before acknowledgement, verifying the addressed agent at each step. Also exercise B reconnecting after absence, two recipients with concurrent work, and competing turn-bound acknowledgements. Count and explain any manual status checks, resends or context restatements.

The existing two-round review uses real CLI subprocesses and local conversation storage with scripted review responses. It qualifies transport semantics. Agent decision quality, automatic wake after absence and end-to-end latency require separate measurements. [Two-round review scenario](../../../tests/test_peer_collaboration.py)

## First Core implementation

[Core implementation and validation, PR #9880](https://github.com/loopx-project/loopx/pull/9880)

A's outbox and B's inbox share one request. B's outbox and A's inbox share one result. The CLI retains request, read, acknowledge, report and acknowledge-return. MCP retains request_peer, read_context, return_result, read_peer_returns and consume_peer_result. B can send subsequent updates with distinct update IDs. A acknowledges each result individually and may defer it to another turn.

New Core peer messages use SQLite by default in the local runtime's private peer-mailbox-v1 directory, independently of the Goal provider. After validating the frozen return route, one transaction commits the request body, sender, recipient and timestamp. The receiver can read the committed message even if the publisher exits before materializing its file view. Controlled changes update the receiver view of the same row. B's result takes its recipient from the original request. The request ID and result key identify a single result. A terminal acknowledgement and removal from the unconsumed-result index commit together. The delegated executor checks the same result store on reconnect before attempting to publish a conclusion.

The first implementation retains file-backed authorization routes, adoption decisions and turn-bound read receipts, and materializes a receiver entry for compatibility. Existing file operations can replay and finish under their original IDs. Upgrade all CLI, MCP and hosted processes sharing a runtime together. Older binaries require a reverse export to read new traffic. Production-scale historical migration remains unqualified. External-channel delivery and wake retain their existing mechanisms. The default uses rollback journaling and FULL synchronization. Enabling WAL requires qualifying the SQLite versions used by every participating process under concurrent recovery.

### Local peer return route

The immutable SQLite request now carries the original sender and recipient fields used to reconstruct its local return route. The request and its route become readable in the same commit. New local peer requests need no separate route file. File-backed requests and external destinations keep their route records. Cold reverse export reconstructs the matching legacy route from the immutable request and rejects conflicting route files in the snapshot. Adoption and Turn read receipts continue through their existing owners.

When the stored request identifies a local peer, the report entry point requires a local peer route before writing a result. A legacy route with a different route kind, channel or conversation recipient is a conflict. Restore the original route before retrying the same result.

A process-kill rehearsal used the ordinary CLI with a local rollback-journal database. On the mainline comparison, interrupting a request before commit left one route file. The candidate left zero. After a kill immediately following commit, the receiver reported a result before the compatibility entry had been materialized. Retrying publication and reporting preserved the same request and one result. An installed composition with v3 receipts also verified rollback before the consumption commit and replay of the original receipt after it.

## Default behavior and evolution

**Single-host teams.** New Core peer mail uses the runtime's dedicated SQLite database regardless of the Goal provider. Finish existing File operations by their original identities. Publication, result writes and terminal consumption use short, durable transactions by default. The Goal lifetime fence keeps authorization valid through its protected commit. Agent work, channel calls and retry delays happen outside the transaction. Use the same key after contention or response loss. Reads may observe a later committed page, and wake signals may coalesce. On restart, reconstruct pending work from committed state. A wake prompts the receiver to read and adopt the request under its own scope. A delivery receipt, a work lease and an acceptance decision each establish a distinct fact.

**Larger local teams.** Qualify both quiet teams with large history and hot teams with many concurrent writers against the same durable SQLite profile. Measure oldest actionable item age, discovery and end-to-end tail latency, writer wait by owner, retry rate and backlog drain after restart. Use indexed due work, bounded batches and fairness across active recipients to keep one busy lane from starving others. Use oldest pending age and the gap between arrival and completion rates to decide whether to limit per-Goal admission. Qualify that limit with independent callers and a quiet team sharing the runtime. If the Goal fence is the first bottleneck, shorten its protected work where commit-time authority still holds. If reader–writer interference dominates, qualify WAL with every packaged SQLite runtime and restart recovery. If sustained contention remains at the database writer across independent teams, compare separate runtime stores under the same workload. Preserve one owner for each request and its return route through a move.

**Multiple hosts.** Treat a process restart or a temporary store outage as local recovery. Host loss and network partitions need an explicit remote owner with durable replication, a writer epoch and replayable relay receipts across owners. Test owner loss and reconnect with competing claimants before making this a default. Preserve original addressing, per-request result order, receiver authorization and independent acceptance through any transport change. Hundred-Agent and multi-host qualification remain separate from the local default.

## Proposed transaction boundaries

Keep a dedicated database in each local runtime's private manager-context directory, with foreign keys, rollback journaling, FULL synchronization and the existing directory permissions. Place a storage adapter alongside the TypeScript collaboration owner. Python peers and roundtrip callers use the same transaction entry point. Reuse the identity checks, planners, public states, cursor formats and command contracts. File, SQLite and PostgreSQL Goal backends supply the existing scope and authority. This design covers a single-host runtime.

| Durable facts | Keys, indexes and commit points |
|---|---|
| Operation, request and return route | Preserve uniqueness of the operation address and request ID. Freeze the normalized request fingerprint and original route. Commit sender publication and receiver visibility together. A retry returns the original ID and conflicting content follows existing error semantics. |
| Inbox and processing | Store the addressed request and immutable read and decision receipts. Maintain a derived pending index in the same transaction, ordered by scope, recipient and existing cursor key. Store one copy of the body. Reads, adoption and completion are independently observable. |
| Result and delivery obligation | Key each result by request ID and result key. Commit the result and its original destination's obligation together. A local peer can gain visibility in that transaction. Existing adapters perform cross-store or channel effects. Index eligibility, next attempt time and stable key, preserving per-request result order. |
| Delivery, readback and consumption | Persist frozen intent, attempt ID, provider locator and verification evidence separately from the disposition bound to the original result, recipient and turn. Deferred results remain visible. Preserve existing read-token and scope checks. |

Keep network calls outside transactions. A short write transaction claims due work and records a generation before a worker calls the channel. Reject local commits by a superseded claimant. An already-started channel call can still take effect after its lease expires. The new claimant reconciles the original attempt against its frozen route. If readback confirms delivery, record that delivery against the original obligation. If the outcome remains ambiguous, including when readback finds nothing or local confirmation was lost, retain `verification_required` or the existing `explicit_unverified` state. After dispatch, retry the same delivery only when the provider explicitly confirms that the original attempt was rejected before any external write. Recheck authority, scope and original route before sending. Recovery cannot rerun agent work. [Delivery contract](../../../loopx/control_plane/collaboration/return_delivery.ts) · [Channel reconciliation](../../../loopx/capabilities/manager_context/README.md)

Trusted Chat registration and original-conversation route readback use their File owner. They remain available while an unrelated peer database is locked or missing. Local peer return actions resolve the route from their request row and reject a conflicting legacy copy.

### Peer lease takeover

An adopted request keeps its original receiver and linked Todo after the Todo changes owners. Readback identifies confirmed handoffs on the linked Todo IDs and distinguishes open work from completed work without exposing the successor or private Todo text. When other linked work remains with the original receiver, the handoff action calls for a progress result with remaining work. Unavailable evidence keeps the recovery action. The original return obligation stays open until the receiver reports the final conclusion. The current assignee can take a newly addressed request linked to the same Todo. The Todo owner grants takeover after expiry and rejects the old lease's completion attempt. The successor validates the actual artifact before completion, while the requester reviews the result before consuming it. [File and SQLite Goal regression](../../../tests/control_plane/test_peer_lease_handoff.py)

## Failure acceptance

| Injection | Required observation after restart |
|---|---|
| Exit before publication commits, or lose the response after commit | The former leaves no visible request. Retrying the latter with the same operation returns one ID and one recipient entry. |
| Terminate a reader halfway through a page, or race two decisions | Replaying the same cursor preserves committed receipts. A conflicting decision cannot overwrite the original. |
| Kill the worker after result commit, or lose local confirmation after the channel accepts | The first obligation remains discoverable. Reconcile the second against its frozen intent. Unknown delivery blocks later updates from overtaking it. |
| Restart App after the original conversation message was appended, with the peer SQLite mailbox unavailable | Reconcile the committed File-owned result against its frozen route and show the delivered receipt on the same message. For an owner-only conversation, matching the committed message and Turn can settle the receipt on the first drain even while the original admission is active. Missing or mismatched history does not settle it. The original conversation contains one return and other conversations receive none. |
| Read and adopt a registered File-owned request by its original ID while peer SQLite is locked or unavailable | Match the entry and frozen chat route to the authorized Goal and Agent. Read, adopt and return using File, including the deferred read receipt after linked-work lookup. Mixed Inbox pages and peer-owned requests still require the peer store. |
| Report a result for an already-adopted File-owned request while peer SQLite is unavailable | Verify the original entry, assessment and route under their existing fences. Reporting the same update twice yields one result on the original conversation. A peer result still requires its SQLite owner. |
| Delay the original provider call until its lease expires and the new claimant's first readback finds nothing, then let the original call succeed | Observe one external send. Reject a late local commit by the old claimant. Keep the original delivery unverified until the new claimant reconciles it, and preserve the order of later obligations. |
| The provider explicitly rejects the original call before any external write | Permit a new send attempt for the same delivery and original route after rechecking scope and authority. Confirm a single delivered result. |
| Contend for a write lock, fill the disk, damage a receipt or revoke the original route | Bound the wait or return an explicit failure. No false success, silently empty inbox or retargeting. Use the same key to recover the local transaction or verify an in-flight attempt after storage recovers. |

## Migration and rollback

Replay identical inputs in isolated File and SQLite runtimes. Compare what both agents observe per request, including full text, order, page boundaries, decisions, results and delivery state. Inventory every direct reader and writer, including App, CLI, MCP, pumps and older processes. Quiesce admissions and pumps, drain in-flight calls and install a version fence covering every writer. Defer cutover where an old writer cannot be excluded. Keep a cold backup, import all historical identities and receipts into a staging database, then verify counts, canonical digests, references and continuation from old cursors. Unexplained partial records or conflicts block cutover and retain their originals. Atomically publish the backend selector before reopening admissions. Enable one writer backend at a time.

Each identifiable local return route must match a sender operation in the converted snapshot. If both the sender operation and receiver entry are lost while their route remains, the cold import fails and keeps the original snapshot available for recovery.
Routes owned by an original conversation keep their File records when the persisted sender operation has the same conversation recipient.

An offline macOS rehearsal of the composed local mailbox converted 10,140 synthetic requests and 10,040 results, including 40 unconsumed results. Import took 291 seconds and reverse export took 132 seconds. The upgraded reader resumed the File cursor, then recorded a new terminal consumption. The earlier File reader resumed the SQLite cursor after restoring the export. Canonical comparison covered 80,580 original File records and verified the new consumption and updated read receipts. Both source snapshots retained their original contents. A separate 268-request rehearsal exercised the new route audit in the composed converter.

Before the first SQLite write, revert the selector directly. Afterwards, fence writers again and reverse-export changes, including unverified send attempts. Verify that the old reader can resume from those exact states before switching back. If export cannot represent a state or parity fails, stay paused and recover from the database. Restoring a stale backup would discard new mail.

## Performance qualification and review

Compare the current file backend and candidate on the same machine with equivalent durability, payload distributions and backlog. Generate 1k, 10k and 100k historical records with 100 pending and pages of 20, then vary backlog separately. Measure cold start, warm cache, one writer and eight concurrent writers for at least three runs. Record p50/p95/p99 for inbox first page, exact lookup, send commit, idle and backlogged pump, and end-to-end result visibility. Record throughput, CPU, storage including WAL, lock waits and recovery time. Exercise the real CLI and local App return path. Report controlled external-channel fault injection separately.

Suggested gates to agree before measurement: at 100k history and fixed backlog, reduce warm p95 for both first-page reads and due-batch discovery by at least 30%. Limit eight-writer commit p99 regression to 10%. Require zero missing items, duplicate consumption or unreported failures at equal operation count. Retain failed trials and hold default promotion on failure. Review a dedicated database versus reusing the Goal database. The recommendation is a dedicated database because collaboration spans conversations and has an independent lifecycle. Qualify a complete isolated send, adoption, return and consumption before deciding whether to migrate existing runtimes. See the implementation PR for measurements on bounded workloads.

### Core peer mailbox measurements

The production return-inbox reader was exercised against the File baseline and the SQLite candidate on the same local disk. Both fixtures included a retained lock filename per sender operation, as observed after real publication. Each history had 100 pending results at the end of operation order. Each warm read requested 20 and checked the exact returned IDs. Values are milliseconds over three runs of five reads per backend and size.

| Historical requests | File p50 / p95 | SQLite p50 / p95 |
|---|---:|---:|
| 1,000 | 377.04 / 421.88 | 4.83 / 6.62 |
| 10,000 | 7,465.62 / 25,133.61 | 15.72 / 35.33 |

With lock filenames omitted from both fixtures, the 10k p95 values were 8,143.18 ms and 4.49 ms. The compatibility directory still contributes enumeration cost. Host load varied between runs and each p95 is the largest of 15 observations.

Eight concurrent callers sent 128 requests per trial to one Goal in three trials. The median of the three successful-send p99 values was 3.08 s for File and 2.46 s for SQLite. Each backend had one Goal-lock timeout in 384 sends. Retrying that operation with its original key produced 384 distinct requests on both backends. This measures local send and warm return-page costs. The 100k history, cold reads, provider dispatch and model-driven end-to-end latency remain open.

The implementation includes an offline conversion command, `uv run --extra test python scripts/convert_peer_mailbox.py --source-snapshot SNAPSHOT --output NEW_DIRECTORY --to sqlite`. Supply a quiesced manager-context directory. Use `--to file` to reverse-export. Both directions write a new directory, keep the input, and preserve file-owned routes, assessments and turn receipts. Restore to the original runtime path when resuming path-bound cursors. The regression converts a conversation containing an acknowledged result and a pending update in both directions, reads it through the CLI, and rejects a conflicting return route. A separate CLI process from the pre-refactor checkout read exactly the pending update after reverse export. Production admission fencing and live cutover remain operator steps.

### Original conversation return discovery

The original-conversation pump still enumerates top-level reply directory names. It uses indexed SQLite lookups in bounded batches to identify addresses owned by the local peer mailbox before opening each directory. Local peer results remain visible to their original requester. The typed return owner continues to check original routes, predecessor delivery and eligibility for other candidates. If the ownership read is busy or unavailable, discovery uses the existing file scan and original route checks. This read acquires no mailbox write transaction.

On one local disk, six alternating warm samples used the same SQLite snapshot, 100,000 peer result sidecar directories and one due original-conversation result. Every scan returned that same result. Discovery p50/p95 changed from 56.30/97.07 s to 1.85/2.28 s. Each sample used a fresh in-process scan cache. Some samples overlapped local validation. This comparison measures discovery with peer history and a fixed due result.

The original File scanner also found its only due Chat result on a local volume with 100,000 historical File peer results and their delivery receipts. Its first scan took 98.48 s, and three warm scans reusing the terminal receipt cache gave 61.19/94.88 s p50/p95. The scheduled path delivered the result once to the original turn and the following scan produced zero deliveries.

A separate local Chat rehearsal added 145 original turns and 147 results to the SQLite history. The first scan found 145 eligible initial results across the discovery batch boundary. Each delivery tick processed at most 20 results. A fresh pump process resumed after the first 60 durable deliveries. All 147 results arrived at their original turns, including two ordered follow-ups. Two final scans recorded zero extra deliveries. The rehearsal verified ordering, restart and readback with the shipped local Chat store. Live provider dispatch requires separate measurement.

The installed local App plus the Codex app-server completed two review rounds with scripted loopback responses. One reviewer process was terminated after adoption and resumed its original thread. With App offline, the final result remained queued. Normal App startup discovered and returned it to the original turn without a manual read or drain. A separate process-kill rehearsal stopped App after the transcript write and before delivery settlement. Before the local admission change, the restarted App took 62.6 seconds to settle, with one original message and no delivery to a sibling conversation.

The owner-only replay in [#9911](https://github.com/loopx-project/loopx/pull/9911) revalidates the original route and authorization and reads the message already committed on the original Turn. A matching readback settles the original admission without appending again. A mismatched readback leaves the admission pending. External or ambiguous dispatch keeps its admission grace and verification rules. The installed rehearsal in that PR settled in 1.7 seconds with the peer database offline and left one original message.

The original-conversation pump considers only results with registered File route addresses, including when SQLite is busy or unavailable. Typed route, source and predecessor checks still decide delivery. The pump skips opening the result directories of route-less peer compatibility history during a peer-store outage.

An installed macOS composition parked an initialized peer database beside 50,000 synthetic route-less compatibility directories. Three interleaved runs per discovery version reduced median enumeration time from 12.11 s to 0.13 s. With the database still parked, the hosted pump delivered 81 results to 41 original Turns, preserving per-request order without duplicates. The restored database passed integrity and foreign-key checks. The timings cover directory discovery on this fixture.

When a hosted tick reaches its 20-delivery budget, the next tick starts after the last serviced request and wraps around to the earlier requests. Readiness checks still enforce result order within each request. At the end of a full batch, the hosted pump saves the position for its Chat host and mailbox scope. On restart it resumes from that position when available. The position controls fairness. Persisted obligations and receipts determine eligibility. The regression replenishes the first 20 requests after one tick and checks that request 21 gets its first result next, including after restarting the service.

An installed App rehearsal used 41 original turns and added two rounds of updates to the first 20 requests. With the old scan order, the other 21 requests began receiving results on tick 4 and finished on tick 5. With rotation they began on tick 2 and finished on tick 3. Both variants delivered all 81 results in the correct per-request order, with no duplicates. The rehearsal gated ticks between rounds to keep backlog timing equal across variants.

In a separate installed App rehearsal with the same 41 Turns, the process was killed and relaunched between delivery ticks while the peer database was unavailable. The first restart advanced to 20 of the 21 waiting Turns, and the next reached the last waiting Turn. App HTTP readback found all 81 updates on their original Turns in request order and no delivery to a sibling conversation.

### SQLite return-page follow-up

The original SQLite candidate left a kernel-lock filename in the legacy sender directory for every operation. A V8 profile at 10k history placed synchronous directory enumeration first by self time. The revised publisher takes the sender-operation fence in a separate directory. The reader filters legacy sidecars before sorting. Offline conversion drops identifiable obsolete lock files from the new snapshot and preserves the source. Upgrade every writer before resuming publication.

The table compares the original SQLite candidate with the revised reader on the same local disk. Each synthetic history held 100 pending results at the tail. All three layouts returned the same 20 request IDs in order. Four alternating trials contributed ten warm reads per configuration each. Times are p50 / p95 milliseconds.

| SQLite history | Before | Revised reader, old lock files retained | Revised reader, locks outside index |
|---|---:|---:|---:|
| 10,000 | 14.36 / 15.92 | 11.68 / 12.62 | 3.76 / 4.67 |
| 100,000 | 107.61 / 120.78 | 86.18 / 94.63 | 3.49 / 4.41 |

At eight concurrent senders, three trials of 128 requests gave median successful-send p99 of 4.05 s before and 4.31 s after. Timeout counts were 0 and 2 respectively. Same-key retries recovered both requests and both versions produced 384 distinct requests. These trials support a warm read improvement. Write latency varied across trials. The 100k File baseline, cold cache, external dispatch and model-driven latency remain open.

**Transaction and synchronization policy.** Keep one short transaction for the two views of a message and for terminal consumption. The result page may lag concurrent publication and the receiver's file view may be materialized after commit. Both are recoverable. Turning off the Goal lifetime fence could instead admit a request after its Goal was stopped or rebound. That changes who may receive work.

An isolated A/B varied only SQLite's synchronous mode for the publishing connection. Under eight concurrent senders, each mode completed 384/384 requests across three trials, with zero timeouts. The median of the three end-to-end successful-send p99 values was 1.70 s with FULL and 1.34 s with NORMAL. The median of the three p95 values for SQLite publication was 3.70 ms and 3.79 ms respectively. Entering the Goal lifetime scope took 849 ms and 843 ms by the same measure. The end-to-end improvement did not reproduce in the timed SQLite operation. Retain FULL as the shipped policy. A selectable weaker durability mode would need a demonstrated gain on the intended storage device and an explicit recovery contract for acknowledged messages.
