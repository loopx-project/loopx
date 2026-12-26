# RFC proposal for a SQLite-backed multi-agent collaboration inbox and outbox

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Implemented (`v0` closed on `main`: default SQLite peer mailbox [#9880](https://github.com/loopx-project/loopx/pull/9880) in `peer-mailbox-v1/messages.sqlite3`, atomic local peer return routes [#9911](https://github.com/loopx-project/loopx/pull/9911), and recovery/routing fixes `#9991`, `#10426`, `#10432`, `#10466`; optional WAL concurrency qualification, historical bulk migration, admission throttling, and multi-runtime scaling deferred to separate future proposals).
- **Language mirror:** [中文版](sqlite-collaboration-mailbox-v0.zh-CN.md) is the semantic mirror.

The lifecycle header records the design decision. The implementation and qualification sections record what has shipped and which measurements remain open.

## Problem

An agent delegates work, restarts, and needs to discover the result and whether it has been consumed. The recipient must also be able to recover its request. As history grows, reading a pending page or discovering a batch of due returns should cost roughly what the current backlog and page size justify.

Core already persists this exchange. Under a request lock, peer publication writes an operation, frozen return route and recipient entry in sequence and verifies publication by readback. Reads, adoption, results and consumption have separate receipts. Atomic file replacement and stable identities support recovery, but a single publication spans files. The inbox enumerates and sorts names before filtering visibility. The return pump discovers candidates under replies and applies cache, route and lock checks. This proposal targets these two discovery paths and atomic local publication. Exact-key reads already exist and need independent measurement. [Peer publication](../../../loopx/control_plane/collaboration/peers.py) · [Inbox pagination](../../../loopx/control_plane/collaboration/inbox_read.ts) · [Return pump](../../../loopx/capabilities/manager_context/roundtrip.py)

Existing tests cover lost read responses, process termination during a page, damaged receipts and recovery of one return into the original App conversation. Inbox recovery works with File and SQLite Goal providers because collaboration receipts have their own storage. Workbench free collaboration already saves team snapshots by root thread in a SQLite coordination table. The scope here is Core peer requests and result returns. Workbench, Goal authority, native child results and channel-private outboxes retain their respective owners. [Read recovery](../../../tests/control_plane/test_inbox_read_recovery.py) · [Receipt recovery](../../../tests/test_inbox_receipt_recovery.py) · [Workbench store](../../../apps/workbench/packages/daemon/src/store.ts)

## Multi-agent collaboration acceptance

Use a two-agent exchange as the unit of acceptance. A requests an independent review. B adopts the request and returns a finding that requires revision. A opens a new client process, reads the reply with its original request identity, revises the work and starts a second review. B returns its conclusion. A consumes it and reports to the original conversation. Verify distinct request IDs across rounds, a stable ID on retry, disappearance of the consumed result after duplicate acknowledgement, and one final delivery to the original conversation. Restart clients after publication, after result creation and before acknowledgement, verifying the addressed agent at each step. Also exercise B reconnecting after absence, two recipients with concurrent work, and competing turn-bound acknowledgements. Count and explain any manual status checks, resends or context restatements.

An enabled local Host watchdog checks for work requiring assessment and unconsumed results before waking the bound Agent conversation. Within the bounded agenda scan, requests awaiting assessment stay discoverable behind already adopted work. When no wake signal is observed and coverage is incomplete, the watchdog preserves the previous wake receipt and checks again on a later tick. This covers a scan that reaches the end while a committed native child result has unreadable content. Restoring the content preserves the existing wake identity. The watchdog clears the receipt only after a complete, readable scan finds no wake signal.

The scheduler routing candidate keeps the explicitly selected mailbox runtime when the local project registry has no runtime declaration. Linked source registries continue to supply their own runtime. In a Core 2.4.2 loopback rehearsal, current and legacy machine defaults both contained registries. The preceding wheel stopped at scheduler admission with committed mail pending. The repaired wheel woke the original conversation once with a confirmed response and once in a separate case with a lost response. Each original request reached one terminal SQLite receipt, and all three registries retained their bytes. [Selected runtime recovery](https://github.com/loopx-project/loopx/pull/10436)

The watchdog, Goal Inbox and Turn-bound return list isolate a malformed outgoing peer request or result history from other requests. They report affected histories as unavailable and keep verified incoming requests and results on independent requests actionable. Only verified results receive a Turn-bound read token. After repairing a history, start a fresh result scan. Exact disposition checks still validate the original result and its receipt.

The existing two-round review uses real CLI subprocesses and local conversation storage with scripted review responses. It qualifies transport semantics. Agent decision quality, automatic wake after absence and end-to-end latency require separate measurements. [Two-round review scenario](../../../tests/test_peer_collaboration.py)

An installed Core 2.4.2 candidate ran two scripted review rounds with two Agents in linked Git worktrees. Inbox identified the stale artifact in the receiver's worktree in both rounds. The receiver returned one result through the CLI and one through MCP. After restarting the requester process, MCP returned the original Turn's read tokens and rejected both attempts to acknowledge from another Turn. SQLite retained one terminal receipt per result and passed integrity and foreign-key checks. [Installed comparison and worktree fix](https://github.com/loopx-project/loopx/pull/10430)

The current combined installation verified the receiver's worktree while the Goal workspace held a matching copy. Changing only the receiver's file reported `changed` with the worktree as the source. Restoring the worktree file cleared the failure and the same request completed. This check depends on selecting the authorized receiver workspace before hashing the input. [Worktree selection](https://github.com/loopx-project/loopx/pull/10430)

Two installed Core runs used a SQLite mailbox with File and SQLite Goal providers respectively. The original receiver adopted the request, acquired a 12-second lease, then its MCP process was killed. Takeover before expiry failed. After expiry, a replacement claimed the same Todo with a new lease and checked the original artifact. The old lease could no longer complete the Todo, and the replacement had to pass the artifact validator. The original receiver could report the handoff after reconnecting. The requester consumed the handoff and the replacement's finding in the original Turn, with one SQLite terminal receipt per result. [Lease takeover contract](https://github.com/loopx-project/loopx/pull/9918)

The installed Antigravity watchdog also ran against a loopback Language Server with a registry declaring its isolated runtime. The request remained pending while the endpoint was offline. After the endpoint became available, the watchdog sent one wake to the bound conversation. With a lost send response, it waited for the original host receipt and issued no duplicate. In both cases, the original request was adopted and its result consumed once. A signed-in desktop Host and live model still need qualification. [Watchdog recovery proposal](https://github.com/loopx-project/loopx/pull/9920)

A combined Core 2.4.2 installation used two stdio MCP sessions to publish, adopt, return and consume a request with a verified receiver-worktree artifact. The requester process was killed after SQLite committed the first terminal receipt and before the compatibility File projection. Reconnecting in the original Turn rebuilt the projection and replayed that receipt. A second result returned through the CLI. File export and SQLite reimport preserved its original read token and both terminal receipts. In a separate run, a damaged SQLite delivery receipt remained recoverable while a healthy result and incoming request stayed readable. Restoring the damaged receipt allowed the same Turn to consume the original result once.

The composed Core source check offered 23 peer results through bound stdio MCP, with one SQLite mailbox and each Goal provider in turn. After the twentieth result's saved delivery receipt was damaged, a fresh MCP process showed 19 results and one unavailable receipt on the opening page. Both the ordinary Inbox and the dedicated result reader preserved the continuation and returned the three results on the next page. Restoring the saved receipt recovered the same result and read token in the original Turn. [Pagination](https://github.com/loopx-project/loopx/pull/9915) · [SQLite receipts](https://github.com/loopx-project/loopx/pull/9924) · [Receipt isolation](https://github.com/loopx-project/loopx/pull/9979)

The same installation reconciled a malformed wake response by finding the exact receipt at step 290 in a growing loopback Antigravity trajectory. The next request triggered one further wake. A separate run of the installed watchdog verified scheduler admission through the real CLI and an explicit runtime. Desktop and model acceptance remains open. [Combined installation evidence](https://github.com/loopx-project/loopx/pull/10432)

After reconnect, the ordinary Core CLI and MCP inbox recheck the input versions for outstanding adopted peer requests. A changed, unavailable or out-of-scope input switches the next action to evidence recovery. Inputs above the 4 MiB preflight limit remain visible as unchecked and keep the original work review action. The expected digest remains available for verification outside the inbox read. The original decision and work linkage remain visible. Restoring the expected input resumes review of that same commitment. For a new input version, the requester revises the request or sends a new request on profiles without revisions. This is a recovery prompt. Execution, claims and acceptance retain their existing authority rules. [Restart regression](../../../tests/test_collaboration_mcp.py)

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

An installed macOS App rehearsal used the existing hard-lease Todo entry points
with each of the File and SQLite Goal providers and a SQLite peer mailbox. The
bound receiver accepted the request, linked the existing Todo and was terminated.
The replacement's claim was rejected before the 18-second lease expired. After
expiry, it took the same Todo at the next lease epoch. The old witness failed
completion against a valid artifact while the new lease and open Todo remained
intact. The replacement's own completion required the independent artifact
validator to pass.

On restart, the former receiver read the handoff on the original request and
returned it through its own route. The replacement returned the verified artifact
digest through its separately addressed request. The requester checked the
artifact and consumed both results with the matching Turn tokens. It then reported
to the original App Turn while the peer SQLite directory was suspended. The App
was terminated between transcript append and receipt settlement. Both runs
recovered one original message and two terminal peer receipts. The fixture used
real CLI, Codex app-server, MCP and the App HTTP surface with synthetic local
inference and a registry that supports the hard-lease commands.

## Evolution of the team runtime

The default local team uses SQLite for new Core peer mail. A peer exchange starts with an explicitly addressed request. Registered identity, current Goal authority and the original return destination govern the exchange. An idle Agent can pick up its pending request after reconnect. Work that needs an exclusive claim uses the existing Todo and lease owner. A result is evidence for the requester's acceptance decision. Reading, deferring or receiving it leaves that decision open.

| Sequence | Default behavior to deliver | Evidence required |
|---|---|---|
| R3 · Keep a two-Agent exchange reachable | Page outstanding results from the ordinary Inbox. The cursor binds the runtime, exact Goal when present, requester, and current Turn when known. Continue without confirming earlier results. A new Turn starts a fresh scan so deferrals remain eligible. | With more than 20 results in the live backlog, the CLI and MCP can read the tail without consuming the head. The same Turn resumes its original cursor after the MCP process restarts. A foreign requester or a later Turn cannot reuse the old cursor. |
| R2/R3 · Adopt, resume and return real work | Keep mailbox delivery, Todo ownership and independent acceptance separate. Bind adoption to the approved request revision and actual dependency artifacts. Continue the same commitment after reconnect. Recover an expired claim through the existing lease owner, with a stale holder fenced out. Wake only the registered bound receiver when its execution authority and scheduler budget permit. Coalesce duplicate wake signals and reconcile missed signals by readback. | Two Agents deliver dependent artifacts across a restart and a correction. Exercise a competing claim, a stale result, Stop, rejected or deferred work and original-route return. Show who independently accepted the artifact and whether manual restatement was needed. |
| R7 · Qualify one runtime under load | Make both inbox queries advance in bounded batches, using the recipient and live work state to avoid scanning completed history. Remove compatibility I/O from hot paths once the corresponding read and restore paths qualify. Retain short SQLite transactions and meter wake and work admission at the existing scheduler. Shrink the Goal lock only where commit-time authority remains fenced. | Compare 2, 10, 30 and 100 active Agents under fixed and growing backlog. Record pending-to-adoption latency, result-to-acceptance latency, Goal-lock and SQLite writer waits, throughput, backlog growth, duplicate effects and human interventions. Keep limits per target device and workload. |
| R5/R7 · Qualify additional hosts | Give each independent team or Goal ownership domain one authoritative runtime. Hosts submit to that authority using the original operation key. Bound retry during disconnect. Introduce shared storage or partition independent teams when the measured write or availability limit justifies it. Require fencing and an explicit recovery procedure before enabling failover. | Lose and restore a host during delegation and return. Prove that a stale claimant cannot write, the recovered owner can resume and a reconnect cannot produce a second protected side effect. Keep external delivery verification against the original frozen route. |

The ordinary Core CLI and MCP use the existing adoption and consumption rules when paging. An ordinary read in a bound Turn records the receipt for `consume_peer_result`. If the focused result reader has already issued a read token for that result and Turn, an ordinary read returns the same token. Automatic work acceptance, broader backlog queries, host wake and fleet capacity have separate acceptance criteria. Packaged App and Lark journeys need their own readback and recovery evidence before promotion. [Core roadmap and milestones](loopx-overall-roadmap-v0.md#r7-hundred-agent-qualification)

A receiver resuming a known request uses `read_context(request_id=<id>)` or
the CLI's `manager-inbox read --request-id <id>`. Both select the same addressed
entry and receipts after rechecking the current Goal and Agent. Use cursors to
discover pending work. A known request can be read after an MCP restart even
when it falls beyond the first page.

In a local installed build with 120 pending SQLite requests, selecting the
last request took one MCP call, with a 21.2 ms median across five warm reads.
Reaching that same request through ordinary pagination took six calls and a
276.6 ms median over five interleaved runs. The receiver recovered its original
adoption after restarting the MCP process. A different Agent was denied that read.

### Requester Inbox at 100,000 results

A local rehearsal used the same 100,000 results and 99,900 terminal consumption receipts across File and SQLite. The 100 pending results followed the history in operation order. Both layouts retained the original routing and compatibility records. The ordinary requester Inbox on File reached its response deadline on three independent CLI reads. No File latency percentile was available. On SQLite, six warm CLI reads completed at 1.72/3.25 s p50/p95. Five pages returned all 100 expected result identities in order.

On that SQLite store, three successive bound MCP stdio processes exercised restart and acknowledgement. The replayed read in the same Turn returned the original read token. A terminal acknowledgement added exactly one SQLite consumption receipt. After restarting again, the repeated acknowledgement replayed and the next page returned the first 20 remaining results in order.

## Failure acceptance

The standalone Core distribution ships the Antigravity Language Server RPC, trajectory paging and host error contract used by the watchdog. Workspace uses the same transport and keeps the existing error import available.

Where a bound Antigravity watchdog is active, it checks the addressed Agent's mailbox when the conversation is idle and asks Core for scheduler admission. With pending mail, a Language Server restart and an inbox wake use the same durable reservation. One wake may be in flight per conversation. A successful send response or an exact Host receipt resolves it against the original Goal and Agent. A lost or malformed response, an empty trajectory, and changes to pending mail leave the attempt open for verification. A connection refused before the request reaches the Host releases the reservation for a later admitted attempt. The ordinary Inbox remains readable on reconnect. [Antigravity watchdog](../../../loopx/hosts/agy/host_runtime.py)

The watchdog resolves its registry and runtime through the same rules as the CLI, including `@host-global`. It uses the same project registry reader as Core collaboration, including `source_session_v1`. Every new wake, including restart and idle recovery, requires a current conversation binding to a registered Agent whose Goal permits continuation. Once admitted, re-read the Inbox under the conversation wake lock and recheck the binding before reserving the send. Pending mail that arrived during admission is covered by the same reservation. Existing in-flight attempts can still be reconciled against their saved scope after a binding changes.

An ambiguous wake checks the latest Host steps and advances one historical page per tick. It saves the scan position with the original reservation and applies the observation only if that reservation is still current. Read failures leave the position unchanged. This lets the watchdog find an exact original receipt outside the latest 128 steps while the trajectory grows. The provider's lack of a matching receipt leaves the original attempt pending. A loopback Host test recovers a receipt behind multiple pages and sends the next wake once.

A failed or unreadable scheduler observation leaves new mail pending and creates no wake reservation. A later tick can retry admission against the same Inbox. The `source_session_v1` registry supports lifecycle readback. Its generic governed scheduler continues to refuse execution for that profile.

Two installed Core rehearsals used a real SQLite mailbox and scheduler with a loopback Antigravity Language Server. A committed the request while B's host was offline. Once the bound conversation was idle and reachable, the next watchdog tick woke it without a resend. One run received the send acknowledgement. In the other, a malformed acknowledgement left a pending wake until a new watchdog process read the exact Host receipt. Each run sent one wake, carried the original request through adoption and return, and recorded one terminal consumption in A's original Turn. The loopback exercises the Host protocol and scheduler. A live Antigravity client and model-driven follow-through still need qualification.

The watchdog saves opaque, scoped signal keys with the original wake attempt and promotes them only on confirmed delivery. An Inbox observation covered by the retained wake receipts adds no new Inbox wake, even when some previously visible results are temporarily absent. Newly observed mail can still wake the Agent while another result is unavailable. A confirmed empty Inbox clears the matching deduplication keys, and older receipts without keys use the existing page digest. The existing eight-delivery history bounds this suppression window.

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
| The SQLite database file disappears while its mailbox directory remains | Inbox reports that it cannot open the database and creates no replacement. Restore the database and resume the same request and result identities. |
| The whole mailbox directory disappears after SQLite publication | The runtime retains a sibling initialization marker. Inbox, publication and cold conversion require recovery of the existing mailbox before proceeding. After restoration, retry using the same identities. |
| The existing mailbox file is unreadable as SQLite or a database page is corrupt | Inbox and publication give an explicit storage recovery error and preserve the damaged file. Cold conversion fails before publishing a destination, even if the snapshot has no compatibility records. After restoring the original mailbox, the same operation recovers the existing request ID. |
| A writer exits after spilling uncommitted changes to the database | The next read lets SQLite roll back the interrupted transaction on the existing database. The Inbox reads the previous committed state and retains the original identities. |
| Contend for a write lock, fill the disk, damage a receipt or revoke the original route | Bound the wait or return an explicit failure. No false success, silently empty inbox or retargeting. Use the same key to recover the local transaction or verify an in-flight attempt after storage recovers. |
| Damage the prior read receipt of one ordinary peer result on a bound page | Both Inbox and the focused result reader report the unavailable result and return only results whose delivery could be recorded. Preserve the damaged receipt. After restoring its original bytes, reopen the result list and read it under the same request and result keys. |

Inbox opens the existing SQLite database even when recording a read receipt. Peer publication initializes a new mailbox. Restore the original database before retrying an unreadable mailbox.

When the database opens and SQLite fails during Inbox storage operations, the error directs the caller to check space and storage access. An installed Core rehearsal filled a disposable local volume containing only the mailbox database. Publication, result submission, recording two result-read receipts and terminal acknowledgement all failed without changing their durable rows. Freeing space let the same bound MCP session record both receipts. Replaying the original acknowledgement preserved its read token and produced one terminal receipt. Integrity and foreign-key checks passed.

An installed Core 2.4.2 rehearsal gave two Goals separate SQLite mailbox directories on one host. The affected runtime had one committed result and a saved read token. With its entire mailbox directory parked and the initialization marker still present, fresh CLI publication and bound MCP read both required recovery. They created no replacement database. The other runtime completed publication, adoption, result return and terminal acknowledgement during the outage. Restoring the original directory let the affected requester reopen the same Turn, recover the same read token and acknowledge the original result once. Each database passed integrity and foreign-key checks and held one terminal receipt.

## Migration and rollback

SQLite publication records the initialization marker before committing a request. The first Python write through the upgraded runtime also records it for existing SQLite stores, including a result returned for an already published request. Include that marker with a cold manager-context backup. A successful reverse export removes it from the File output. Recovery after loss of the entire runtime requires an independent backup that includes the database and its companion state.

Both conversion directions verify the SQLite mailbox tables, integrity and foreign keys in the private staging copy before exposing an output. A healthy SQLite-only snapshot can be copied even when there are no File records to migrate.

Replay identical inputs in isolated File and SQLite runtimes. Compare what both agents observe per request, including full text, order, page boundaries, decisions, results and delivery state. Inventory every direct reader and writer, including App, CLI, MCP, pumps and older processes. Quiesce admissions and pumps, drain in-flight calls and install a version fence covering every writer. Defer cutover where an old writer cannot be excluded. Keep a cold backup, import all historical identities and receipts into a staging database, then verify counts, canonical digests, references and continuation from old cursors. Unexplained partial records or conflicts block cutover and retain their originals. Atomically publish the backend selector before reopening admissions. Enable one writer backend at a time.

Each identifiable local return route must match a sender operation in the converted snapshot. If both the sender operation and receiver entry are lost while their route remains, the cold import fails and keeps the original snapshot available for recovery.
Routes owned by an original conversation keep their File records when the persisted sender operation has the same conversation recipient.

An offline macOS rehearsal of the composed local mailbox converted 10,140 synthetic requests and 10,040 results, including 40 unconsumed results. Import took 291 seconds and reverse export took 132 seconds. The upgraded reader resumed the File cursor, then recorded a new terminal consumption. The earlier File reader resumed the SQLite cursor after restoring the export. Canonical comparison covered 80,580 original File records and verified the new consumption and updated read receipts. Both source snapshots retained their original contents. A separate 268-request rehearsal exercised the new route audit in the composed converter.

The SQLite cold-copy candidate restored 100,000 completed requests and 100 pending requests from a 509 MB synthetic database on a local memory-backed volume in 62.4 seconds. All 100,100 request rows, 100,000 results and their terminal receipts matched the source. The source database digest was unchanged. SQLite integrity and foreign-key checks passed. Five ordinary Core CLI invocations returned the original 100 pending IDs in order, at 335–422 ms per invocation. An exact read still returned a settled historical request. The fixture held most historical records only in SQLite. Disk-backed backup and production cutover still need qualification. [Cold-copy candidate](https://github.com/loopx-project/loopx/commit/15a2d62004d23d07c05c45bb70298cba4e1bdf02)

On the restored copy, the receiver adopted one original pending request and returned a conclusion through the Core CLI. The requester read it over bound MCP, restarted the client, and recovered the same token in the original Turn. Another Turn could not consume the result. Acceptance and its replay left one terminal SQLite receipt, and the next pending-result read was empty.

Four alternating cold copies of the same synthetic snapshot took 67.9 and 84.0 seconds before validating every request and retained receipt, and 75.4 and 95.1 seconds with that validation. All copies produced identical canonical rows and receipts. The median rose from 75.9 to 85.2 seconds in this two-pair test. These timings cover offline copy and reconstruction on the memory-backed volume. [Previous converter](https://github.com/loopx-project/loopx/commit/dc40e39772a4aec17ee56ed7eeb4ec41c10512b6)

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

### Goal lifetime lock under team load

The lifetime fence validates all operation participants against one current Goal roster. Ordered, hash-based deduplication preserves the original source precedence and skips repeated list scans. The fence still covers the same authority check and protected commit. The two-participant roster check on a local source fixture with 1,000 registered Agents took 8.16 ms p95 before and 0.33 ms after, across 41 calls per version. This measurement isolates membership validation.

Three alternating installed-Core pairs on the same local volume used a 1,000-Agent roster, eight active hot pairs and a quiet pair sharing the SQLite mailbox. Each trial offered 88 hot exchanges at 11 per second and eight quiet exchanges. Hot offered-to-consumed p95 fell from 3.18 to 0.33, 1.64 to 0.18, and 2.38 to 0.17 seconds. Hot publication p95 across those trials moved from 377–541 to 36–49 ms. Quiet end-to-end p95 was 109–145 ms before and 109–162 ms after. Every exchange reached its original requester with one Turn-bound terminal receipt. SQLite integrity, foreign keys and rollback journal mode checked out. The trial varies the roster check on a fixed number of active pairs over an eight-second arrival window.

A single local source-session Goal used SQLite for new peer messages. In each isolated run, every registered Agent sent one request to the next Agent and read its addressed inbox. The workload reused a warm Effect runtime and started a fresh CLI process per call. At 2, 10, 30 and 100 Agents with at most eight concurrent calls, every request had one SQLite row and appeared in exactly the expected inbox.

The controlled comparison varied only the lifetime-lock polling interval. There were two trials per interval and concurrency, alternating the order, with 100 Agents each. The table reports the median of per-trial p95 values in milliseconds. The SQLite column covers the publishing connection through commit. The first-page wall time includes CLI process startup.

| Concurrent calls | Poll interval | Goal lock acquisition during send | SQLite publication | Send wall time | First-page wall time |
|---:|---:|---:|---:|---:|---:|
| 8 | 50 ms | 383 | 3.6 | 755 | 725 |
| 8 | 5 ms | 175 | 3.6 | 617 | 715 |
| 24 | 50 ms | 1,259 | 3.1 | 1,812 | 2,800 |
| 24 | 5 ms | 974 | 3.9 | 1,514 | 2,013 |

The collaboration lifetime guard now retries every 5 ms, with the same lock order and acquisition deadline. A separate 24-caller comparison ran the real CLI through send, inbox read, adopt, return and requester readback. Both runs completed all 100 exchanges. The wave took 24.8 s with 50 ms polling and 21.2 s with 5 ms. User plus system time for the local harness and its subprocesses increased from 92 to 110 CPU-seconds in that comparison. End-to-end read latency varied with host load. These measurements used one Mac and a local temporary volume. They leave sustained backlog, larger simultaneous bursts and live Agent or Host acceptance open.

While waiting for the collaboration lifetime guard, acquisition still retries every 5 ms. Stale-marker recovery checks run on the first collision, then at 50 ms intervals, and once more at the deadline. The existing token, process liveness and file identity checks still determine when a marker can be retired. An installed Core test killed a lock owner after the sender had begun waiting. The sender committed the original request, a replay returned the same request ID, and independent SQLite readback found one row.

An instrumented installed comparison used 15 hot Agent pairs and one quiet pair on the same local SSD, with up to eight concurrently offered hot tool calls. Each build completed 88 hot and eight quiet exchanges. For 676 successful hot Goal acquisitions per build, stale-marker probes fell from 8,306 to 1,391. Across those acquisitions, measured wall time in the probes fell from 4.71 to 1.13 seconds. In the two uninstrumented pairs, hot end-to-end p95 was 2.14 and 2.85 seconds on the reference, and 2.67 and 1.83 seconds with spaced probes. The measurements establish less repeated holder checking under contention. They leave the mailbox admission limit and sustained latency target open.

Two further paired installed runs used 50 hot Agent pairs and one quiet pair on the same SSD. The test driver allowed eight hot calls in flight. All four trials completed 800 hot and 75 quiet exchanges with one terminal receipt per request. Hot p95 from offer to consumption fell from 96.4 to 77.2 seconds and from 82.5 to 28.3 seconds. Hot drain time fell from 88.2 to 64.9 seconds and from 75.7 to 14.4 seconds. Quiet p95 rose from 423 to 1,590 ms in one pair and fell from 539 to 171 ms in the other. The measurements leave sustained quiet-Goal isolation and a production admission limit open.

In a follow-up with the atomic local return route, an experimental sender released the Goal guard immediately after the SQLite commit, with the existing request fences still covering the receiver file and its readback. One instrumented pair measured median Goal lock hold of 24.6 ms before and 9.4 ms after. Across three alternating uninstrumented trials per version with 100 Agents and 24 callers, the median send p95 was 1.57 s and 1.59 s respectively. All requests reached their addressed inboxes. The experiment shortened the measured critical section, and the end-to-end measurements did not support changing the release order.

Another change resolves the Effect runtime revision once before acquiring the Goal guard for an Inbox read. Selection and receipt recording share that revision. Each stage still checks current Goal authority inside its existing guard. Across three alternating uninstrumented trials per version with the same 100 Agents and 24 callers, median first-page p95 fell from 1.95 s to 1.62 s. One instrumented pair reduced median per-acquisition Inbox lock hold from 17.1 ms to 9.4 ms. All addressed requests remained visible. The read and receipt phases still preserve their existing recovery rules.

A second rehearsal used independent Goal instances and one runtime database. The 100-Agent Goal started with 100 pending requests. In two busy trials, 24 producers added 542 and 572 pending requests while a two-Agent Goal completed ten exchanges per trial through the real CLI and bound MCP, including consume. Two control trials used the same initial backlog and the same ten exchanges with producers idle. The smaller team's per-trial round-trip p95 was 1.42 s and 2.31 s in the control, and 2.53 s and 2.62 s under contention. All 40 exchanges reached their own requester and had exactly one terminal SQLite consumption. The trials lasted seconds and establish coexistence with an increasing backlog on this local fixture. Longer runs with arrival and service rates, the oldest pending age and a drain phase are needed to set team capacity.

Bound requester result reads also resolve the runtime revision before entering the Goal guard. Admission and the write of the Turn-bound receipt occur under that guard. In a local Core composition with both SQLite drivers at 3.54.1 and WAL, 12 hot pairs ran beside a low-load pair on the same historical snapshot. Only the placement of the revision lookup differed. Both short runs completed 24 exchanges, with p95 of 443 ms before and 393 ms after. In the reverse-order long pair, the change completed 120 exchanges at 414 ms p95. The reference stopped after 108 when the hot Goal timed out acquiring its lifetime lock. Separate instrumented runs found no version lookup under the guard in 61 guarded bound-result read attempts after the change. These samples establish the shorter critical section on the tested path. Sustained shared-store capacity still requires repeated qualification.

#### Bound write-path experiments

Follow-up comparisons used bound MCP exchanges against the same 100,000 closed and 100 pending requests. The installed compositions used SQLite 3.54.1 in both drivers, FULL synchronization and a 5 ms Goal lock polling interval. The test driver added no retries.

Preparing the runtime revision before the Goal guard for assessment, return and consumption reduced the instrumented hold p95 for those three operations from 48, 59 and 82 ms to 24, 33 and 44 ms. Two short rollback-journal pairs with six busy Agent pairs completed 24 quieter exchanges each. Quieter round-trip p95 went from 291 to 243 ms and from 246 to 258 ms. At 12 busy pairs, both rollback-journal arms completed 120 quieter exchanges, with p95 rising from 263 to 429 ms and hot-team completions falling from 7.66 to 5.92 per second during the quiet window. In the first WAL pair both arms completed 120, at 297 and 470 ms p95. In reverse order the preparation arm completed 120 at 481 ms p95 and the reference stopped at 50 on a hot Goal lock timeout. Assessment and result submission resolve the runtime revision on demand within the logical request.

For a peer result consumed through bound MCP in an exact Goal, prepare that revision before the Goal guard. The guarded path still checks the current Goal, result identity and Turn read token before recording consumption. Two alternating source comparisons on the indexed-receipt composition used 30 active Agents in one Goal, a quiet pair on the same SQLite database, and the same 23-second schedule with a peak of 14 hot requests per second. Moving only consumption preparation brought hot offer-to-consumption p95 from 7.45 to 4.01 seconds and from 6.78 to 3.70 seconds. Both variants completed all 182 hot and 23 quiet exchanges per trial with one verified terminal receipt per request.

An instrumented Core 2.4.2 run used one SQLite v3 database with 100 parked requests, a 1,000-Agent hot Goal with 15 active pairs, and a second Goal with one quiet pair. Two independent callers completed all 182 hot and 23 quiet exchanges. Hot Goal acquisition p95 was 1,057 ms for publication, 847 ms for Inbox reads and 1,093 ms for result reporting. Marker-file sync was at most 0.07 ms p95. Inbox used two guarded calls per hot exchange, with 47.5 ms p95 per native call inside the guard. Result reporting resolved the runtime revision inside the guard at 29.6 ms p95.

Four alternating trials on that snapshot moved only result reporting's revision lookup before the guard. The two paired hold p95 values fell from 69.9 to 65.4 ms and from 94.8 to 84.5 ms. The first pair completed every exchange, and hot offer-to-consume p95 rose from 25.60 to 29.31 seconds. In the reverse-order pair the baseline completed 182 hot exchanges. The prototype completed 173 after a Goal lock timeout on consumption stopped one lane. Quiet p95 rose from 615 to 681 ms and from 737 to 1,726 ms. A fresh bound client consumed the one committed outstanding result with its original request ID and Turn token. SQLite retained the preceding 212 terminal receipts and passed integrity and foreign-key checks in every trial. Qualify a repeatable full-cycle gain before enabling report preflight by default.

A separate prototype skipped the synchronous receiver File view for newly published SQLite requests. The control and prototype completed all 24 quieter exchanges at six active pairs and all 120 at twelve pairs. The prototype created zero receiver File views for new requests and the completed runs verified the original pending IDs, history digest, foreign keys and one terminal consumption per result. Round-trip p95 went from 828 to 851 ms in the short pair and from 756 to 819 ms in the long pair. These runs qualify the exercised SQLite send, read, adopt, return and consume path with database-only receiver entries. The prototype needs an end-to-end capacity gain and compatibility coverage for request revision and cold downgrade before a default change.

### Sustained arrival and backlog drain

Two isolated trials on one Mac exercised the composed Core path with a local SQLite mailbox in rollback journal and FULL mode. Each started with 100 pending requests, used 100 registered Agent identities and processed the mailbox on ten concurrent lanes. Fresh CLI processes published, read the receiver Inbox, adopted and returned synthetic findings. Bound MCP processes read and consumed the original result. The oldest outstanding age and the backlog of published requests without terminal consumption were sampled every ten seconds.

In a three-minute trial the offered rate was 1, 5 and 1.5 requests per second in successive one-minute stages. During the middle minute 217 results reached terminal consumption, about 3.6 per second. Sampled backlog grew from 1 to 83. Thirty seconds after reducing the arrival rate, two requests were outstanding. All 550 requests eventually completed.

In a separate trial the producer offered five requests per second for one minute, then stopped. At stop there were 172 outstanding requests. They drained in 35.0 seconds, and the oldest outstanding age observed in that trial was 37.4 seconds. Across this trial, publish CLI p95 was 1.18 seconds and commit-to-adopt p95 was 36.1 seconds, which includes time in the backlog. All 400 requests completed. Across both trials, six MCP processes restarted between result read and consumption and recovered the same read token for each original result. An independent SQLite read confirmed one settled request and one accepted result per request, with zero outstanding items and valid integrity and foreign keys. These trials measure local transport and processing capacity for this synthetic workload. Real Host and model service time, longer running stability and cross-host failover require separate acceptance.

### An independent quiet Goal during a sustained burst

An installed Core composition on one Mac placed both Goals on the same fresh SQLite mailbox with rollback journaling and FULL synchronization. The hot Goal had 100 registered Agents and eight active sender–receiver pairs. Producers offered 5, 14 and 3 requests per second over successive stages of 15, 45 and 15 seconds. One quiet pair offered one request per second throughout. Publishers and consumers ran independently. Receivers followed the ordinary MCP Inbox cursor, and each requester consumed its result with the original Turn token.

The shared-runtime reference stopped during the peak after hot-Goal publication and result reporting hit the five-second Goal lifetime fence deadline. Its persisted mailbox passed an integrity check. The candidate with the shorter poll interval and runtime revision reuse finished all 750 hot and 75 quiet exchanges. By the end of arrivals, the hot Goal had finished 393 and had 357 committed requests outstanding. It drained them in 40.5 seconds. The oldest committed item reached 53.3 seconds in ten-second samples. The quiet pair finished all 75 before arrivals stopped, at 338 ms offered-to-consumed p95. Of the hot requests, 157 required an Inbox continuation page. The candidate recorded one matching Turn read token and terminal acceptance per result, and passed SQLite integrity and foreign-key checks.

A separate short instrumented run on the same candidate measured hot-Goal wait p95 at 444 ms, hold p95 at 21.5 ms and Python SQLite write transaction p95 at 2.7 ms. The Python timing covers publication, result writes and consumption. The TypeScript result-read receipt uses its own path. The fence wait is the first observed bottleneck under this fixture. The accumulating backlog records the cost of offering 14 requests per second in this local two-Goal load.

One further run moved the quiet Goal to its own runtime database and replayed the same arrivals. All 825 results reached terminal consumption. Quiet end-to-end p95 was 384 ms and p99 was 545 ms, compared with 338 ms and 1.30 s on the shared store. Hot-Goal drain after arrivals stopped took 98.7 seconds in the split run. These are individual runs for each layout. Use repeated interleaved trials before assigning a capacity target or changing default placement.

### Larger hot Goals and replay after contention

The installed macOS composition from the SQLite Inbox and recovery proposals used one local SSD mailbox with rollback journaling and FULL synchronization. One hot Goal registered 100 Agents. Two trials each used 15 or 50 sender–receiver pairs, with a separate quiet pair on the same runtime. The schedule from the preceding experiment added a 50-request burst at the start of the 14-per-second stage. It offered up to 800 hot and 75 quiet requests. Receivers used the ordinary MCP Inbox, and requesters read and consumed results in their original Turns.

All four uncapped trials ended early after a five-second hot Goal lifetime fence deadline. The lane failures occurred in request publication or Inbox read. One 50-pair trial stopped before the scheduled burst. At the final caller sample the 15-pair runs had 74 and 221 terminal hot results, and the 50-pair runs had 20 and 39. Each run recorded the `collaboration_goal_lifetime` incident. The test driver observed zero SQLite busy replies. These trials leave a no-timeout capacity qualification open at the tested arrival pattern.

A separate RAM-volume rehearsal used 50 hot pairs and the original schedule without the extra burst. It stopped on the same Goal lifetime deadline during result consumption. Independent readback found 754 unique committed requests, including 20 whose publication reply the driver had not observed. Fresh bound MCP processes replayed all 66 outstanding operations with the original IDs, reused four existing Turn read tokens and completed the remaining work. SQLite recorded one terminal consumption per request across all 754 requests and passed integrity and foreign-key checks.

Two further SSD trials used the same 50-pair arrival schedule and capped the hot Goal at eight concurrent MCP mailbox calls in the test caller. All 800 hot and 75 quiet exchanges completed in each trial. Both quiet pairs finished by the end of arrivals. Hot end-to-end p95, including caller queueing, was 28.3 and 29.8 seconds. Quiet p95 was 174–183 ms. The 214 and 224 committed hot requests outstanding when arrivals stopped drained in 14.4 and 15.8 seconds. Every request retained its original identity and one terminal receipt, and integrity and foreign-key checks passed. Neither trial recorded a Goal lifetime timeout. This caller-side prototype establishes a repeatable completion result under this workload. A production admission policy still needs queue-age and fairness qualification across independent callers before choosing a default.

A later installed Core composition retained the 75-second arrival schedule, 50 hot pairs and one quiet pair, with 1,000 registered Agents in the hot Goal. All four runs shared one local memory-backed volume per trial, with a SQLite rollback journal and FULL synchronization. The two uncapped runs stopped at a Goal lifetime fence deadline after 23.1 and 10.2 seconds. The harness received no SQLite busy responses. The stores retained 239 and 49 committed requests. New bound MCP clients replayed the remaining 91 and 29 original operation keys, reused 12 already-issued read tokens and completed both backlogs. Independent SQLite readback found one terminal disposition per original request and preserved every previously completed receipt.

Capping the hot caller at eight in-flight calls completed all 800 hot and 75 quiet exchanges in both runs. The quiet Goal finished by the end of arrivals, at 421–677 ms end-to-end p95. Hot p95 including queueing was 82.8 and 22.1 seconds. The 523 and 124 committed items outstanding at the end drained in 73.5 and 9.2 seconds. The oldest sampled committed item reached 77.7 and 21.8 seconds. The observed completion rate and queue age vary enough that production admission still requires a shared policy across independent callers and a workload-specific latency budget.

### Reserve capacity for existing work

Four alternating installed Core trials kept the same mailbox, roster, arrival schedule and limit of eight hot calls in flight. The candidate allowed at most two of those calls to publish new requests. The other places were available for reads, adoption, results and consumption. All waiting time, including before publication, counted toward hot end-to-end latency.

| Measurement | Shared eight places, completed trial | At most two new publications, two trials |
|---|---:|---:|
| Oldest sampled unconsumed committed request | 12.0 s | 1.7 / 2.3 s |
| Oldest sampled offered item, including prepublication waiting | 12.9 s | 8.3 / 15.3 s |
| Hot queue p95, publication / existing work | 0.97 / 0.94 s | 4.51 / 0.12 s and 5.92 / 0.18 s |
| Hot offer-to-consumption p95 | 12.9 s | 8.4 / 13.4 s |
| Quiet offer-to-consumption p95 | 178 ms | 157 / 199 ms |

The three completed trials each accepted and consumed all 800 hot and 75 quiet exchanges with one terminal receipt per request. The other shared-places trial stopped at a five-second Goal lifetime fence deadline in result consumption after 44.4 seconds of offered load. Its SQLite store retained 426 unique requests and 309 terminal receipts, with valid integrity and foreign keys. Fresh bound MCP clients resumed the remaining 117 requests under their original operation keys in 40.0 seconds, reused one stored read token, and confirmed one terminal disposition per original request.

The prototype shortened the queue for existing work and the age of committed backlog. The complete end-to-end comparison has one shared-places sample. Before adopting a default, a shared local admission owner needs to account for queued work across independent callers and qualify old-item age including prepublication waits. Waiting for admission occurs before the Goal fence. A sender receives confirmation only after the existing authorized SQLite commit.

### Experiment with one Goal fence for peer-only reads

A local candidate recorded reads for exact peer pages with no input files, linked Todos or result deliveries in one guarded operation. In an instrumented installed comparison with 88 hot and eight quiet requests, both builds completed every exchange with verified tokens and terminal receipts. The candidate removed 88 separate read-receipt calls and reduced hot Goal fence acquisitions from 676 to 588.

Four uninstrumented local SSD trials alternated the existing read path and the candidate, using 50 hot pairs, eight concurrent hot mailbox calls, and 800 hot plus 75 quiet requests per trial. Every trial completed with one terminal receipt per request. Hot offered-to-consumed p95 was 27.3 and 79.4 seconds on the reference, and 42.1 and 48.8 seconds on the candidate. The hot drain took 13.2 and 71.8 seconds on the reference, and 30.6 and 36.9 seconds on the candidate. Keep the current read path pending a repeatable latency gain. The trace establishes the reduction in fence acquisitions for the tested request shape.

### Runtime layout with concurrent Goals

The installed Core composition ran eight independent Goals, each with two active Agents, on the same 14-logical-CPU Mac and local SSD. Through bound MCP, each pair sent a request, read the Inbox, adopted, reported a result, read the result in the requester Turn, and consumed it. Both layouts used rollback journaling, FULL synchronization, the same isolated Goal registry and fresh mailbox history. Each trial warmed up one exchange per Goal before 32 timed exchanges per Goal. Three interleaved trials per layout compared one shared runtime against eight runtimes with one mailbox database each. The test caller retried a transient busy response with the original operation identity.

| Measurement | One shared runtime | Eight isolated runtimes |
|---|---:|---:|
| Completed exchanges per second | 28.94 | 34.52 |
| End-to-end p95 / p99 | 489 / 681 ms | 258 / 318 ms |
| Receiver Inbox read p99 | 309 ms | 112 ms |
| Requester bound result read p99 | 435 ms | 58 ms |
| Python SQLite write transaction p99 | 33 ms | 34 ms |
| Goal lifetime fence entry p99 | 13 ms | 21 ms |
| Transient SQLite busy responses / terminal failures | 9 / 0 | 0 / 0 |

Rates and percentiles are medians of the three trial summaries. Retry and failure counts cover all timed exchanges. Each layout completed 768 exchanges, with one result and terminal consumption per request. Every database passed integrity and foreign-key checks. The bound result read includes writing its receipt. The Python transaction timing covers publish, result write and consumption. The largest gains are in the Inbox and result-read tails, while the measured Python transaction tails are similar. These short trials establish the effect of runtime placement for this load. They leave single-Goal capacity, large-history contention and live Host capacity open.

### Shared and separate SQLite files under a short two-Goal load

The installed Core composition used the same Mac and local SSD for four interleaved runs in shared, separate, separate, shared order. Each run used a fresh SQLite v3 mailbox with rollback journaling and FULL synchronization, one Goal with a 1,000-Agent roster and 12 active pairs, and a second Goal with one active pair. The hot Goal offered 96 exchanges over 15.2 seconds. The quiet Goal offered 12 over 6.6 seconds. The driver opened bound MCP sessions before timing and added no retries. Latency runs from the scheduled offer through request, Inbox read, adoption, return, result read and terminal consumption.

| Database layout | Hot Goal p95 by run | Quiet Goal p95 by run | Hot drain after the final offer |
|---|---:|---:|---:|
| Shared | 4.03 s, 0.40 s | 556 ms, 199 ms | 3.11 s, 0.18 s |
| Separate | 19.51 s, 3.42 s | 628 ms, 777 ms | 18.08 s, 0.70 s |

All 432 exchanges completed with one matching Turn token and terminal receipt per request. The quiet Goal finished before hot arrivals stopped in every run. Integrity and foreign-key checks passed. The split layout showed no latency gain in this workload, and the large variation across runs leaves the layout decision open. These short tests use fresh history and establish neither a sustained capacity limit nor the share of latency due to Goal fences and SQLite writers.

Four follow-up trials kept the same layout order, teams, installed runtime, and SQLite settings. The hot Goal offered 288 staggered exchanges at five per second over 57.4 seconds. The quiet Goal offered 48 at one per second. All 1,344 exchanges completed with matching Turn tokens, one terminal receipt each, and clean integrity and foreign-key checks. Shared runs had quiet p95 of 173 and 163 ms, versus 225 and 326 ms with separate stores. Hot p95 was 167 and 152 ms shared, versus 222 and 1,088 ms separate. The hot Goal had one exchange outstanding at its final offer and drained it within 180 ms in each run. This fresh-store workload leaves little sustained backlog.

A separate paired workload offered 120 hot exchanges and 13 quiet exchanges per layout. The hot Goal began with three waves in which all 12 pairs were scheduled together, then staggered the remaining arrivals. Both runs completed every exchange with the same receipt checks. Hot end-to-end p95 was 1.17 seconds shared and 1.13 seconds separate. Quiet p95 was 182 and 199 ms. These measurements support keeping the current default for the tested workload.

The two instrumented burst runs also completed all 266 exchanges. Hot Goal fence admission p95 was 226 ms shared and 236 ms separate. Protected work p95 was 17 ms in both. The Python SQLite write path measured `BEGIN` p95 of 0.01 ms and `INSERT` and commit p95 below 0.8 ms in both runs. The SQLite measurements cover the timed Python writer calls. The TypeScript receipt writer was outside these probes. The measured tail points to Goal admission for this burst, and separating independent mailbox files leaves that Goal fence in place.

### Several peer pairs in one Goal

A second placement comparison kept one SQLite database in each trial, with the same rollback journal, FULL synchronization, installed Core and local SSD. Eight pairs of Agents ran 24 timed bound MCP exchanges each after one warm exchange per pair. The same registry contained both layouts. The callers worked either within one Goal or across eight independent Goals. Each layout completed 576 timed exchanges in three interleaved trials, with one terminal consumption per request and clean integrity and foreign-key checks.

| Measurement | One Goal | Eight Goals |
|---|---:|---:|
| Completed exchanges per second | 9.32 | 26.91 |
| End-to-end p95 / p99 | 1,517 / 1,957 ms | 577 / 727 ms |
| Transient SQLite busy responses / terminal failures | 0 / 0 | 9 / 0 |

Rates and percentiles are medians of the three trial summaries. The nine busy responses occurred during bound result reads and were recovered by retrying the same operation. In a separate instrumented pair of trials, Goal fence entry p95 was 367 ms inside one Goal and 11 ms across eight Goals. Time inside the fence was 18 and 55 ms. Python SQLite write transaction p95 was 1.9 and 26.3 ms. For the hot Goal, the measurements identify time waiting for its lifetime fence as a priority for optimization. The timed Python writes cover publish, result write and consumption. The bound result read uses a separate receipt path.

A separate caller-side experiment admitted at most four of the eight pairs at once within a single Goal. Each run completed 128 exchanges. At eight active pairs, throughput was 7.59 and 8.12 exchanges per second. With the four-pair limit it was 6.53 and 7.33. End-to-end p99 including caller queue time moved from 1.95 to 2.92 seconds in the first comparison and from 2.39 to 1.60 seconds in reverse order. Every run verified one terminal consumption per original request. Keep the current default concurrency until an admission policy shows a repeatable benefit with queue time and total completion rate included.

### Burst and drain with receipt-writer timing

The same installed Core 2.4.2 candidate and SQLite snapshot backed one uninstrumented run and one run with timing probes. A Goal with 1,000 registered Agents used 15 active pairs, with a separate quiet pair on the shared SQLite file. Both retained 100 unrelated pending requests, rollback journaling and FULL synchronization. The hot arrival rate was 6 exchanges per second for 25 seconds and 14 per second for 15 seconds. The quiet pair offered one per second. Both runs completed all 360 hot and 40 quiet exchanges, with one matched terminal receipt per result and clean SQLite integrity and foreign-key checks.

In the uninstrumented run the hot and quiet end-to-end p95 values were 28.7 seconds and 411 milliseconds. At the end of arrivals 169 hot exchanges remained outstanding, 15 of them already published. The backlog drained in 28.9 seconds. In the run with probes, hot Goal fence admission and protected work measured 1,193 and 42 milliseconds p95. The Python writer measured 0.01 milliseconds p95 for `BEGIN` and 4.01 for commit. The TypeScript result receipt writer measured 0.01 milliseconds p95 for `BEGIN IMMEDIATE`, 0.56 for commit, and 0.97 from successful begin through transaction end. One TypeScript commit returned SQLite busy, rolled back and was retried successfully. Under this load, the priority is caller queueing and Goal fence admission. Retain FULL synchronization while qualifying shared admission with end-to-end backlog age and drain time.

An earlier diagnostic attempt recorded 13 Goal fence admission failures and lacked a usable end-to-end timing summary. Its database retained 109 committed requests beyond the 100-request seed, including 105 terminal receipts. Fresh installed MCP clients completed the four pending requests without publishing them again, reused the one previously issued read token and verified that all 105 earlier receipts stayed intact.

### Admission across independent callers

Two independent caller processes drove 12 and 3 active pairs in the same hot Goal. Each run used the same installed Core, SQLite snapshot, arrival schedule and separate quiet Goal as above. In the alternating comparison, each caller had four places with at most one publication, or both shared eight places with at most two publications. Two later trials admitted one hot mailbox call at a time. The permits covered individual mailbox calls, leaving Agent work outside admission.

| Hot admission | Hot completions out of 360 per run | Hot p95 / drain, complete runs | Quiet p95 |
|---|---:|---:|---:|
| Four places per caller | 360 / 360 | 29.8–52.5 s / 30.5–54.3 s | 426–456 ms |
| Eight shared places | 314 / 348 | — | 853–1,747 ms |
| One shared place | 360 / 360 | 23.2–33.4 s / 24.0–33.9 s | 213–363 ms |

All six runs completed the 40 quiet exchanges. Each terminal receipt matched its original Turn. The two eight-place runs hit two and three Goal fence deadlines. Fresh clients inspected the released holders and completed all five committed requests on their original identities, retaining one existing read token and every earlier receipt. Another 53 scheduled exchanges remained queued before publication.

One shared place is a candidate for qualification. The two follow-up runs took place after the alternating comparison, and the hot latency ranges overlap. In a separate failure probe, killing the caller disconnected its socket and let the test gate issue a second permit while the original Core guard was still live. A production admission owner must keep the place until it can reconcile that underlying operation, including after restart. Qualification covers this failure case and the end-to-end latency budget.

The receipt-writer candidate hands the Goal fence to the last native Inbox effect before it can write a read receipt. If the caller stops waiting, a live native claimant keeps the fence through its transaction. If the native writer dies before commit, the next owner can recover the abandoned fence and SQLite rolls back the incomplete receipt. Recovery must reuse the original Turn and leave exactly one terminal receipt. This change covers the fence inside Core. Shared admission across independent callers still requires end-to-end qualification.

A rebuilt Core 2.4.2 candidate passed these fault checks over the real MCP entrypoint. The next Goal owner waited until commit when the caller was killed or timed out, and a fresh client reused the original Turn's read token. Killing the native writer at COMMIT left no partial receipt. A fresh client recovered the same request while the old MCP process remained alive. All three cases ended with one terminal receipt and clean SQLite integrity and foreign-key checks.

One repeat of the same two-caller load with the rebuilt candidate and the experimental single place completed all 360 hot and 40 quiet exchanges. Hot p95 was 26.7 seconds, quiet p95 was 283 milliseconds, and the hot backlog drained in 27.4 seconds. Each completion had a matching terminal receipt, and all 100 unrelated pending requests remained intact.

Another paired run held the installed Core and load schedule fixed, comparing ordinary Goal fence acquisition with a prototype kernel queue immediately before the same fence. Both arms called Core directly and completed 360 hot and 40 quiet exchanges. With the queue, hot p95 rose from 16.6 to 19.2 seconds, hot drain from 16.9 to 19.3 seconds, and quiet p95 from 303 to 340 milliseconds. The prototype also passed the caller-exit fence probe. With higher latency in this sequential pair, the added queue remains experimental.

### Publication and acknowledgement across process exit

A Core 2.4.2 wheel combining the receiver index, cold conversion and native receipt-fence candidates repeated the three receipt-fence fault checks. Two additional MCP trials stopped the sender before publication committed and after commit before its response. The receiver saw zero and one requests respectively after restart. Retrying with the original operation key left one request and one terminal receipt in each trial.

Another trial stopped the requester after SQLite committed consumption, before it wrote the File view. A fresh MCP process in the original Turn replayed the acknowledgement and restored the File receipt. A different Turn and a wrong read token were each rejected. The worker returned its first finding through MCP and a later update through the CLI. The pending update kept its read token through a cold File rollback. After consuming it in File and importing back into SQLite, both acknowledgements replayed, the Inbox showed no pending returns, and both terminal receipts matched the original Turn. The cold export preserved the source SQLite bytes, and the upgraded mailbox passed integrity and foreign-key checks.

### Acknowledging an addressed local result

The local acknowledgement candidate opens the supplied request and result key directly. It checks the result identity, current Goal authority, requester, Turn and read token before acknowledging. Result updates still verify their publication chain. Terminal replay preserves the original receipt. [Addressed acknowledgement](https://github.com/loopx-project/loopx/pull/10466)

Two alternating comparisons exercised bound stdio MCP against one local SQLite mailbox with rollback journaling and FULL synchronization. In each run, two agents published, adopted, returned and read one result before the test seeded the sibling keys. With 25,000 synthetic sibling keys in the same request, first consumption took 178–203 ms on the reference and 19–21 ms with the candidate. Warm replay p95 over 25 samples per run changed from 184–200 ms to 14–20 ms. With zero siblings, warm p95 was 12–16 ms on the reference and 13–19 ms with the candidate. Each run rejected a wrong token and preserved one byte-stable terminal receipt, with SQLite integrity and foreign-key checks passing. The timing covers acknowledgement of the first conclusion for one request. Sustained shared-store capacity requires its own comparison.

### Recovery after a local mailbox lock deadline

The CLI and collaboration MCP tools surface the existing `lock_acquire_timeout` code and the lock owner's recovery mode. The local CLI includes the operator incident. The agent-facing MCP error carries the recovery action and retry mode. In a real CLI and stdio MCP run, a held Goal lifetime guard made both publication calls time out before any request was recorded. After release, the original operation key published one SQLite request and replayed the same ID.


### Shared admission with 50 active pairs

One installed Core 2.4.2 build included the receiver indexes, cold conversion, native receipt fence and [single-snapshot publication preflight](https://github.com/loopx-project/loopx/pull/10459). Two independent callers drove 40 and 10 active pairs in one hot Goal with 1,000 registered Agents. A separate quiet Goal shared the SQLite mailbox. Both trials scheduled 800 hot and 75 quiet exchanges over 75 seconds, with rollback journaling and FULL synchronization. The test-only shared policy allowed eight simultaneous hot mailbox calls and at most two new publications.

| Hot admission | Hot consumed before recovery | Hot committed and pending | Quiet consumed |
|---|---:|---:|---:|
| Uncapped | 392 / 800 | 27 | 75 / 75 |
| Eight shared places | 723 / 800 | 39 | 75 / 75 |

Counts exclude warmup and 100 independently seeded pending requests. In the uncapped trial, 34 calls hit a Goal lifetime fence deadline. The affected pairs stopped offering further work. The shared-places trial reached the harness deadline while both callers were still waiting for admission. Its counts come from SQLite after shutdown. Both stores passed integrity and foreign-key checks. Fresh bound MCP clients recovered all 27 and 39 pending requests with their original operation keys. They reused three and five existing Turn read tokens and preserved all 518 and 849 earlier terminal receipts, including warmup. Each recovered request had one terminal receipt. The 100 independent pending requests remained intact in each store.

In a later instrumented eight-place trial, startup and warmup finished before the arrival timer began. All 800 hot and 75 quiet exchanges completed with matching terminal receipts, and the 100 independently seeded requests remained intact. Hot offer-to-consumption p95 was 30.2 seconds and the backlog drained 29.4 seconds after arrivals ended. Quiet p95 was 235 milliseconds. Hot admission wait p95 was 1.31 seconds for new publication calls and 1.15 seconds for existing work. Inside Core, hot Goal fence acquisition p95 was 417 milliseconds, time holding the fence was 24.7 milliseconds, and the observed Python SQLite commit p95 was 0.88 milliseconds. That commit span does not cover the native read-receipt transaction.

A later trial with runtime instrumentation disabled completed all 800 hot and 75 quiet exchanges. Hot p95 was 96.3 seconds, drain took 96.3 seconds, and quiet p95 was 1611 milliseconds. Both completed trials used the same wheel and arrival schedule.

Prioritize queuing and the number of hot Goal fence acquisitions in the next comparison. Repeat without runtime instrumentation, track oldest work including prepublication waits, and retain the earlier incomplete trial. Keep eight shared places experimental and preserve the current SQLite durability profile and Goal fence while qualifying the next candidate.

### One versus two shared admission places

Two independent caller processes drove 15 active pairs in one 1,000-Agent Goal. A separate low-load Goal shared the same local SQLite mailbox. Four alternating runs used one installed Core 2.4.2 wheel, rollback journaling, FULL synchronization and the same 100 parked requests. Hot offers ran at six per second for 25 seconds, then 14 per second for 15 seconds. The quiet Goal offered one per second. The caller-side prototype allowed either one or two hot mailbox calls in flight across both callers. Both settings allowed at most one hot publication at a time.

| Run order | Shared places | Hot end-to-end p95 | Quiet end-to-end p95 | Hot drain after arrivals | Hot offers pending before commit at arrival stop |
|---|---:|---:|---:|---:|---:|
| 1 | 1 | 22.0 s | 211 ms | 22.4 s | 115 of 127 outstanding |
| 2 | 2 | 32.7 s | 1,018 ms | 33.2 s | 173 of 183 outstanding |
| 3 | 2 | 13.5 s | 321 ms | 13.4 s | 102 of 114 outstanding |
| 4 | 1 | 13.6 s | 199 ms | 14.7 s | 97 of 110 outstanding |

Each run completed all 360 hot and 40 quiet exchanges without timeouts. The independent SQLite audit matched 416 unique terminal receipts including warmup, preserved all 100 parked requests, and passed integrity and foreign-key checks. Most unfinished hot offers had yet to commit when arrivals stopped. Two places gave similar hot latency in the reversed comparison and worse hot latency in the first. Quiet p95 rose in both comparisons. Keep shared admission experimental. Qualification still needs a production owner that reconciles in-flight operations after caller exit and a sustained workload that meets the quiet team's latency budget.

### Growth beyond a single runtime

Use one SQLite mailbox per local runtime by default, with rollback journaling and FULL synchronization. Publication, result creation and terminal consumption each require a short atomic commit. The Goal lifetime fence protects admission from racing with a stop or rebind. Bound work per pass with indexed pages and retry transient contention with the original identity. Queue order and a return receipt establish what was visible or consumed. Work ownership and takeover continue to use the canonical Todo lease. When the owning mailbox is unavailable, pause its new admissions and recover it before confirming delivery.

When independent Goals repeatedly interfere on one runtime, place them in separate runtime stores and measure the same workload before and after. Keep each request, result and receipt on the same owning runtime throughout its lifetime. Several runtime stores on one machine isolate a database lock and the effect of an unreadable database. They share the host and disk failure domain. Recovery starts from a consistent offline backup and verifies request identities, pending results and receipts before resuming.

For a single hot Goal, compare the arrival rate with terminal completions and track the age of the oldest pending item. Measure Goal fence wait, time inside the fence, and Inbox, result read and write latency separately. Keep authority checks and the commits they protect together. Move work that can be repeated safely out of the fence when the same workload shows a gain. Qualify a capacity change with a sustained run, a burst and drain, and a lower-load Goal running alongside the busy Goal. Verify the same request identities and terminal receipts after restart.

Cross-runtime or cross-host delivery is a later stage. Persist the handoff under its original operation identity, fence the current owner and deduplicate at the destination. A sender separated from the owning store can save its intent locally and confirm delivery after the owning store commits. Qualify takeover by cutting the network while a write or acknowledgement is in flight, exercising the old and new owners, and then reconnecting both. Read back one authorized recipient and one terminal decision per result under the original route. Establish the recovery time and the fate of acknowledged data when the entire owning host fails before enabling the path by default.
