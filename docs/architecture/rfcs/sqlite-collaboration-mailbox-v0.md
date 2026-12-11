# RFC proposal for a SQLite-backed multi-agent collaboration inbox and outbox

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Shipped on `main`: Core peer mailbox SQLite storage ([#9880](https://github.com/loopx-project/loopx/pull/9880)), atomic local peer return routes ([#9911](https://github.com/loopx-project/loopx/pull/9911)), per-request snapshot caching and prepared SQLite reads ([#10666](https://github.com/loopx-project/loopx/pull/10666)), session directory slimming ([#10255](https://github.com/loopx-project/loopx/pull/10255)), and incomplete-observation Turn-bound inbox recovery ([#10643](https://github.com/loopx-project/loopx/pull/10643)). Candidate slice pending review in open PR [#10807](https://github.com/loopx-project/loopx/pull/10807) (replacing closed [#9924](https://github.com/loopx-project/loopx/pull/9924)): zero-schema 2 ms scan yield + Goal-scoped `SQLITE_BUSY`/`io_busy` retry. Do **not** add Python-side `v1..v3` schema migrations or SQLite `CREATE TRIGGER` state machines; any future open-item index belongs strictly under a single TypeScript Effect runtime read/write owner.
- **Language mirror:** [中文版](sqlite-collaboration-mailbox-v0.zh-CN.md) is the semantic mirror.

The lifecycle header records the design decision. The sections below define the durable contract, failure/migration invariants, and qualification boundaries aligned with `main`.

## Problem

An agent delegates work, restarts, and needs to discover the result and whether it has been consumed. The recipient must also recover its request. As history grows, reading a pending page or discovering a batch of due returns should cost roughly what the current backlog and page size justify.

Core persists this exchange under request locks, writing operation records, frozen return routes, recipient entries, and separate receipts for reads, adoption, results, and consumption. On real runtimes with thousands of historical File artifacts, repeated directory enumeration/hashing and shared Effect-worker starvation dominate latency more than single-host SQLite table scans. This design converges local peer traffic onto SQLite while eliminating dual-runtime Python/SQLite trigger drift. [Peer publication](../../../loopx/control_plane/collaboration/peers.py) · [Inbox pagination](../../../loopx/control_plane/collaboration/inbox_read.ts) · [Return pump](../../../loopx/capabilities/manager_context/roundtrip.py)

Workbench, Goal authority, native child results, and channel-private outboxes retain their respective owners. [Read recovery](../../../tests/control_plane/test_inbox_read_recovery.py) · [Receipt recovery](../../../tests/test_inbox_receipt_recovery.py) · [Workbench store](../../../apps/workbench/packages/daemon/src/store.ts)

## Multi-agent collaboration acceptance

Use a two-agent exchange as the unit of acceptance: A requests an independent review; B adopts the request and returns a revision finding; A restarts, reads the reply under its original request identity, revises, and starts round two; B concludes; A consumes once and reports to the original conversation. Verify distinct request IDs across rounds, idempotent retries, disappearance after duplicate acknowledgement, and single final delivery across client restarts, offline reconnects, concurrent recipients, and competing turn-bound acknowledgements. [Two-round review scenario](../../../tests/test_peer_collaboration.py)

Invariants across Inbox, watchdog, and MCP readers:

- Bounded agenda scans keep requests awaiting assessment discoverable behind adopted work and preserve an open wake receipt whenever scan coverage is incomplete or a committed result is unreadable, clearing only after a complete readable scan finds no wake signal.
- Malformed outgoing peer histories or damaged receipts are isolated as unavailable without blocking verified requests/returns; only verified results receive Turn-bound read tokens.
- Reconnect rechecks adopted peer input digests (skipping digest verification above the 4 MiB preflight limit with explicit unchecked visibility), switching to evidence recovery if stale or out-of-scope while preserving existing claim and acceptance authority. [Restart regression](../../../tests/test_collaboration_mcp.py)

## First Core implementation

[Core implementation and validation, PR #9880](https://github.com/loopx-project/loopx/pull/9880)

A's outbox and B's inbox share one request; B's outbox and A's inbox share one result across CLI (`request`, `read`, `acknowledge`, `report`, `acknowledge-return`) and MCP (`request_peer`, `read_context`, `return_result`, `read_peer_returns`, `consume_peer_result`).

New Core peer messages default to SQLite in the local runtime's private `peer-mailbox-v1` directory independently of the Goal provider (`rollback` journaling and `FULL` synchronization by default). One transaction commits the request body, sender, recipient, and timestamp; `request_id` and `result_key` deduplicate results, and terminal acknowledgement updates consumption together with the unconsumed state. File-backed authorization routes and turn-bound receipts remain readable for existing traffic. On `main`, [#10666](https://github.com/loopx-project/loopx/pull/10666), [#10255](https://github.com/loopx-project/loopx/pull/10255), and [#10643](https://github.com/loopx-project/loopx/pull/10643) resolve hot-path filesystem caching, statement reuse, and incomplete-observation recovery, while open candidate [#10807](https://github.com/loopx-project/loopx/pull/10807) adds 2 ms event-loop yielding and bounded busy retry without introducing Python-side SQLite triggers or multi-version schema matrices.

### Local peer return route

Immutable SQLite requests carry the original sender and recipient fields used to reconstruct local return routes in the same commit without writing separate route files ([PR #9911](https://github.com/loopx-project/loopx/pull/9911)). Cold reverse export reconstructs legacy routes and aborts on conflicting route snapshots. Reporting a local peer result verifies the local peer route and rejects route-kind, channel, or recipient conflicts.

## Default behavior and evolution

- **Single-host teams:** New Core peer mail defaults to the runtime's dedicated SQLite store with short durable transactions guarded by the Goal lifetime fence; agent work, channel I/O, and retry backoff stay outside transactions. Delivery receipts, work leases, and acceptance decisions remain separate facts.
- **Larger local teams:** If real workloads demonstrate mailbox backlog bottlenecks, optimize under the single TypeScript Effect runtime owner using indexed due-work queries, bounded cooperative slices, fairness across recipients, and—only after unifying read/write ownership in TS—any derived open-item index or qualified WAL configuration. Do not add cross-language Python trigger state machines.
- **Multiple hosts:** Process restarts and transient store outages recover locally; multi-host topologies and fleet scaling belong on an explicit shared remote store with replication, writer epochs, and replayable relay receipts rather than extending single-host SQLite file-duplication complexity.

## Proposed transaction boundaries

Keep one dedicated SQLite database in each local runtime's private manager-context directory with foreign keys, rollback journaling, `FULL` synchronization, and existing directory permissions. File, SQLite, and PostgreSQL Goal backends retain Goal scope and authority.

| Durable facts | Keys, indexes and commit points |
|---|---|
| Operation, request and return route | Preserve unique operation address and `request_id`; freeze normalized fingerprint and original route; commit sender publication and receiver visibility together. |
| Inbox and processing | Store addressed requests plus immutable read and decision receipts; order derived pagination by scope, recipient, and cursor key without duplicating bodies. |
| Result and delivery obligation | Key each result by `(request_id, result_key)`; commit result and destination obligation atomically while existing adapters handle cross-store/channel delivery. |
| Delivery, readback and consumption | Persist frozen intent, attempt ID, provider locator, and verification evidence separately from Turn-bound disposition; preserve deferred visibility and token/scope checks. |

Network calls stay outside DB transactions: short write transactions claim due work with a generation fence before external dispatch, reconcile ambiguous timeouts via readback (`verification_required` / `explicit_unverified`), and retry only on explicit pre-write provider rejection. [Delivery contract](../../../loopx/control_plane/collaboration/return_delivery.ts) · [Channel reconciliation](../../../loopx/capabilities/manager_context/README.md)

### Peer lease takeover

Adopted requests retain their original receiver and linked Todo after Todo lease handover. Readback distinguishes open vs. completed work on confirmed handoffs without leaking successor identity or private Todo text; expired Todo leases block stale completion attempts while requiring independent artifact validation from successors. [File and SQLite Goal regression](../../../tests/control_plane/test_peer_lease_handoff.py)

## Evolution of the team runtime

| Sequence | Default behavior to deliver | Evidence required |
|---|---|---|
| R3 · Keep a two-Agent exchange reachable | Ordinary Inbox cursors bind runtime, exact Goal when present, requester, and current Turn; paging continues without confirming prior results. | With >20 queued results, CLI/MCP page to the tail without consuming the head; same Turn resumes after MCP restart while foreign requesters/later Turns cannot reuse cursors. |
| R2/R3 · Adopt, resume and return real work | Separate mailbox delivery, Todo lease ownership, and independent acceptance; wake only registered bound receivers within authority and budget, coalescing duplicate wakes. | Two Agents deliver dependent artifacts across restart, correction, lease contention, stale results, Stop, and deferred returns with zero manual restatement. |
| R7 · Qualify one runtime under load | Advance inbox scans in bounded time slices, keep TS as the sole future index owner, retire duplicate compatibility I/O, and protect Goal locks only around commit-time authority. | Benchmark 2–100 active Agents on fixed and growing backlogs measuring queue/acceptance tail latency, writer waits, duplicate effects, and interventions. |
| R5/R7 · Qualify additional hosts | One authoritative runtime per independent team or Goal domain, moving to a shared remote store with fencing and failover recovery when multi-host limits justify it. | Fault-inject host loss/partition during delegation and return; prove stale claimants are fenced and no duplicate protected side effect occurs. |

Receivers with a known request ID may use `read_context(request_id=<id>)` or `manager-inbox read --request-id <id>` directly without linear pagination, while keeping authorization checks intact. [Core roadmap and milestones](loopx-overall-roadmap-v0.md#r7-hundred-agent-qualification)

## Failure acceptance

Where enabled, the Antigravity watchdog shares CLI registry/runtime resolution (`@host-global`, `source_session_v1`), checks bound idle Agent mailboxes before requesting scheduler admission, keeps at most one in-flight wake reservation per conversation with scoped deduplication keys, and pages trajectories deterministically on ambiguous send acknowledgements. [Antigravity watchdog](../../../loopx/hosts/agy/host_runtime.py)

| Injection | Required observation after restart |
|---|---|
| Exit before publication commits, or lose the response after commit | Pre-commit exit leaves no visible request; post-commit retry with the same operation key returns one ID and one entry. |
| Terminate a reader halfway through a page, or race two decisions | Replaying the cursor preserves committed receipts; conflicting decisions never overwrite the original. |
| Kill worker after result commit, or lose confirmation after channel accept | Unsent obligation stays discoverable; ambiguous external delivery blocks overtaking updates until reconciled. |
| Restart App after message append while peer SQLite is unavailable | Reconcile committed File-owned result against frozen route (never settling on mismatched history); deliver once to the original conversation. |
| Lock or lose peer SQLite during File-owned read/adopt/report | File-owned routes matching authorized Goal/Agent succeed under existing fences; mixed/peer-owned items report unavailability cleanly. |
| Provider delay past lease expiry with concurrent claimant, or explicit pre-write reject | Late stale local commits are fenced out; ambiguous sends wait for readback reconciliation; explicit pre-write rejections allow one safe retry. |
| Missing DB file, missing initialized directory, corrupt page, or uncommitted spill | Keep damaged files intact, block silent replacement until restored (sibling initialization marker guards initialized stores), and let SQLite roll back uncommitted spills cleanly. |
| Lock contention, full disk, damaged read receipt, or revoked route | Bounded retry/failure with no false success or retargeting; isolate unavailable items while returning healthy peers and restoring exact tokens once repaired. |

## Migration and rollback

- Initialization markers record SQLite store activation and must travel with cold backups; both import and reverse-export validate integrity and foreign keys in private staging copies before atomic cutover.
- Cutover inventories all active writers (App, CLI, MCP, pumps), fences old binaries, verifies counts, digests, and local return routes against sender operations, and never runs dual concurrent writer backends.
- Rollback before the first SQLite write simply reverts the backend selector; afterward, fence writers, reverse-export deltas including unverified deliveries, verify legacy cursor resumption, and never overwrite post-cutover messages with stale backups.

## Performance qualification and review

Compare File and SQLite on identical hardware, durability (`FULL` sync), payload distributions, and real-world mixed file/SQLite footprints across cold starts, warm caches, and concurrent writers before promoting schema changes. Required gates: measurable reduction in warm inbox and return-pump p95 without write-regression, zero dropped items or double consumption, and strict preference for keeping hot-path caching and any future open-item index inside the single TypeScript Effect runtime owner.

*(Historical synthetic benchmark tables and dated local rehearsal logs from earlier iterations were pruned from this RFC to keep the architectural specification concise and aligned with `main`; full historical measurements remain preserved in Git history. Heavy multi-process crash-replay and scale stress suites belong in an external black-box verification tier rather than core Python unit tests.)*
