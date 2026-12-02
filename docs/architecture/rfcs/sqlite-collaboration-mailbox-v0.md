# RFC proposal for a SQLite-backed multi-agent collaboration inbox and outbox

Proposed for maintainer review. The schema, rollout and performance thresholds below are design choices awaiting agreement.

## Problem

An agent delegates work, restarts, and needs to discover the result and whether it has been consumed. The recipient must also be able to recover its request. As history grows, reading a pending page or discovering a batch of due returns should cost roughly what the current backlog and page size justify.

Core already persists this exchange. Under a request lock, peer publication writes an operation, frozen return route and recipient entry in sequence and verifies publication by readback. Reads, adoption, results and consumption have separate receipts. Atomic file replacement and stable identities support recovery, but a single publication spans files. The inbox enumerates and sorts names before filtering visibility. The return pump discovers candidates under replies and applies cache, route and lock checks. This proposal targets these two discovery paths and atomic local publication. Exact-key reads already exist and need independent measurement. [Peer publication](../../../loopx/control_plane/collaboration/peers.py) · [Inbox pagination](../../../loopx/control_plane/collaboration/inbox_read.ts) · [Return pump](../../../loopx/capabilities/manager_context/roundtrip.py)

Existing tests cover lost read responses, process termination during a page, damaged receipts and recovery of one return into the original App conversation. Inbox recovery works with File and SQLite Goal providers because collaboration receipts have their own storage. Workbench free collaboration already saves team snapshots by root thread in a SQLite coordination table. The scope here is Core peer requests and result returns. Workbench, Goal authority, native child results and channel-private outboxes retain their respective owners. [Read recovery](../../../tests/control_plane/test_inbox_read_recovery.py) · [Receipt recovery](../../../tests/test_inbox_receipt_recovery.py) · [Workbench store](../../../apps/workbench/packages/daemon/src/store.ts)

## Multi-agent collaboration acceptance

Use a two-agent exchange as the unit of acceptance. A requests an independent review. B adopts the request and returns a finding that requires revision. A opens a new client process, reads the reply with its original request identity, revises the work and starts a second review. B returns its conclusion. A consumes it and reports to the original conversation. Verify distinct request IDs across rounds, a stable ID on retry, disappearance of the consumed result after duplicate acknowledgement, and one final delivery to the original conversation. Restart clients after publication, after result creation and before acknowledgement, verifying the addressed agent at each step. Also exercise B reconnecting after absence, two recipients with concurrent work, and competing turn-bound acknowledgements. Count and explain any manual status checks, resends or context restatements.

The existing two-round review uses real CLI subprocesses and local conversation storage with scripted review responses. It qualifies transport semantics. Agent decision quality, automatic wake after absence and end-to-end latency require separate measurements. [Two-round review scenario](../../../tests/test_peer_collaboration.py)

## Proposed transaction boundaries

Keep a dedicated database in each local runtime's private manager-context directory, with foreign keys, WAL, FULL synchronization and the existing directory permissions. Place a storage adapter alongside the TypeScript collaboration owner. Python peers and roundtrip callers use the same transaction entry point. Reuse the identity checks, planners, public states, cursor formats and command contracts. File, SQLite and PostgreSQL Goal backends supply the existing scope and authority. This design covers a single-host runtime.

| Durable facts | Keys, indexes and commit points |
|---|---|
| Operation, request and return route | Preserve uniqueness of the operation address and request ID. Freeze the normalized request fingerprint and original route. Commit sender publication and receiver visibility together. A retry returns the original ID and conflicting content follows existing error semantics. |
| Inbox and processing | Store the addressed request and immutable read and decision receipts. Maintain a derived pending index in the same transaction, ordered by scope, recipient and existing cursor key. Store one copy of the body. Reads, adoption and completion are independently observable. |
| Result and delivery obligation | Key each result by request ID and result key. Commit the result and its original destination's obligation together. A local peer can gain visibility in that transaction. Existing adapters perform cross-store or channel effects. Index eligibility, next attempt time and stable key, preserving per-request result order. |
| Delivery, readback and consumption | Persist frozen intent, attempt ID, provider locator and verification evidence separately from the disposition bound to the original result, recipient and turn. Deferred results remain visible. Preserve existing read-token and scope checks. |

Keep network calls outside transactions. A short write transaction claims due work and records a generation before a worker calls the channel. Reject local commits by a superseded claimant. An already-started channel call can still take effect after its lease expires. The new claimant reconciles the original attempt against its frozen route. If readback confirms delivery, record that delivery against the original obligation. If the outcome remains ambiguous, including when readback finds nothing or local confirmation was lost, retain `verification_required` or the existing `explicit_unverified` state. After dispatch, retry the same delivery only when the provider explicitly confirms that the original attempt was rejected before any external write. Recheck authority, scope and original route before sending. Recovery cannot rerun agent work. [Delivery contract](../../../loopx/control_plane/collaboration/return_delivery.ts) · [Channel reconciliation](../../../loopx/capabilities/manager_context/README.md)

## Failure acceptance

| Injection | Required observation after restart |
|---|---|
| Exit before publication commits, or lose the response after commit | The former leaves no visible request. Retrying the latter with the same operation returns one ID and one recipient entry. |
| Terminate a reader halfway through a page, or race two decisions | Replaying the same cursor preserves committed receipts. A conflicting decision cannot overwrite the original. |
| Kill the worker after result commit, or lose local confirmation after the channel accepts | The first obligation remains discoverable. Reconcile the second against its frozen intent. Unknown delivery blocks later updates from overtaking it. |
| Delay the original provider call until its lease expires and the new claimant's first readback finds nothing, then let the original call succeed | Observe one external send. Reject a late local commit by the old claimant. Keep the original delivery unverified until the new claimant reconciles it, and preserve the order of later obligations. |
| The provider explicitly rejects the original call before any external write | Permit a new send attempt for the same delivery and original route after rechecking scope and authority. Confirm a single delivered result. |
| Contend for a write lock, fill the disk, damage a receipt or revoke the original route | Bound the wait or return an explicit failure. No false success, silently empty inbox or retargeting. Use the same key to recover the local transaction or verify an in-flight attempt after storage recovers. |

## Migration and rollback

Replay identical inputs in isolated File and SQLite runtimes. Compare what both agents observe per request, including full text, order, page boundaries, decisions, results and delivery state. Inventory every direct reader and writer, including App, CLI, MCP, pumps and older processes. Quiesce admissions and pumps, drain in-flight calls and install a version fence covering every writer. Defer cutover where an old writer cannot be excluded. Keep a cold backup, import all historical identities and receipts into a staging database, then verify counts, canonical digests, references and continuation from old cursors. Unexplained partial records or conflicts block cutover and retain their originals. Atomically publish the backend selector before reopening admissions. Enable one writer backend at a time.

Before the first SQLite write, revert the selector directly. Afterwards, fence writers again and reverse-export changes, including unverified send attempts. Verify that the old reader can resume from those exact states before switching back. If export cannot represent a state or parity fails, stay paused and recover from the database. Restoring a stale backup would discard new mail.

## Performance qualification and review

Compare the current file backend and candidate on the same machine with equivalent durability, payload distributions and backlog. Generate 1k, 10k and 100k historical records with 100 pending and pages of 20, then vary backlog separately. Measure cold start, warm cache, one writer and eight concurrent writers for at least three runs. Record p50/p95/p99 for inbox first page, exact lookup, send commit, idle and backlogged pump, and end-to-end result visibility. Record throughput, CPU, storage including WAL, lock waits and recovery time. Exercise the real CLI and local App return path. Report controlled external-channel fault injection separately.

Suggested gates to agree before measurement: at 100k history and fixed backlog, reduce warm p95 for both first-page reads and due-batch discovery by at least 30%. Limit eight-writer commit p99 regression to 10%. Require zero missing items, duplicate consumption or unreported failures at equal operation count. Retain failed trials and hold default promotion on failure. Review a dedicated database versus reusing the Goal database. The recommendation is a dedicated database because collaboration spans conversations and has an independent lifecycle. Qualify a complete isolated send, adoption, return and consumption before deciding whether to migrate existing runtimes. No candidate-backend measurements are available yet.
