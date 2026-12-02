# RFC proposal for a SQLite-backed multi-agent collaboration inbox and outbox

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** SQLite is the default for new same-runtime Core peer mail on `main` ([#9880](https://github.com/loopx-project/loopx/pull/9880)). The receiver index and snapshot validation are proposed in [#9924](https://github.com/loopx-project/loopx/pull/9924).
- **Language mirror:** [中文版](sqlite-collaboration-mailbox-v0.zh-CN.md) is the semantic mirror.

The implementation sections record observed behavior. The remaining rollout and performance thresholds are proposals for review.

## Problem

An agent delegates work, restarts, and needs to discover the result and whether it has been consumed. The recipient must also be able to recover its request. As history grows, reading a pending page or discovering a batch of due returns should cost roughly what the current backlog and page size justify.

Core already persists this exchange. Under a request lock, peer publication writes an operation, frozen return route and recipient entry in sequence and verifies publication by readback. Reads, adoption, results and consumption have separate receipts. Atomic file replacement and stable identities support recovery, but a single publication spans files. The inbox enumerates and sorts names before filtering visibility. The return pump discovers candidates under replies and applies cache, route and lock checks. This proposal targets these two discovery paths and atomic local publication. Exact-key reads already exist and need independent measurement. [Peer publication](../../../loopx/control_plane/collaboration/peers.py) · [Inbox pagination](../../../loopx/control_plane/collaboration/inbox_read.ts) · [Return pump](../../../loopx/capabilities/manager_context/roundtrip.py)

Existing tests cover lost read responses, process termination during a page, damaged receipts and recovery of one return into the original App conversation. Inbox recovery works with File and SQLite Goal providers because collaboration receipts have their own storage. Workbench free collaboration already saves team snapshots by root thread in a SQLite coordination table. The scope here is Core peer requests and result returns. Workbench, Goal authority, native child results and channel-private outboxes retain their respective owners. [Read recovery](../../../tests/control_plane/test_inbox_read_recovery.py) · [Receipt recovery](../../../tests/test_inbox_receipt_recovery.py) · [Workbench store](../../../apps/workbench/packages/daemon/src/store.ts)

## Multi-agent collaboration acceptance

Use a two-agent exchange as the unit of acceptance. A requests an independent review. B adopts the request and returns a finding that requires revision. A opens a new client process, reads the reply with its original request identity, revises the work and starts a second review. B returns its conclusion. A consumes it and reports to the original conversation. Verify distinct request IDs across rounds, a stable ID on retry, disappearance of the consumed result after duplicate acknowledgement, and one final delivery to the original conversation. Restart clients after publication, after result creation and before acknowledgement, verifying the addressed agent at each step. Also exercise B reconnecting after absence, two recipients with concurrent work, and competing turn-bound acknowledgements. Count and explain any manual status checks, resends or context restatements.

The existing two-round review uses real CLI subprocesses and local conversation storage with scripted review responses. It qualifies transport semantics. Agent decision quality, automatic wake after absence and end-to-end latency require separate measurements. [Two-round review scenario](../../../tests/test_peer_collaboration.py)

Three installed-host rehearsals used the combined candidate and real Codex CLI app-server processes with a scripted loopback model. Both Agents used the ordinary bound collaboration MCP tools. After the reviewer adopted the first request, each rehearsal killed its Host process and then resumed the same thread. The Inbox recovered the original adoption and artifact digests. The requester consumed the first finding, requested review of a revised artifact and consumed the second result. Each rehearsal found two distinct requests and two terminal consumption receipts in SQLite. Repeating the first send and acknowledgement preserved their identities.

The return pump delivered one final message per rehearsal. The third rehearsal used the installed App HTTP route to verify delivery on the original Turn and an empty return view in a sibling conversation. The rehearsal controller started the resumed processes and supplied the scripted model responses. Automatic wake and live model decisions remain open.

## First Core implementation

[Core implementation and validation, PR #9880](https://github.com/loopx-project/loopx/pull/9880)

A's outbox and B's inbox share one request. B's outbox and A's inbox share one result. The CLI retains request, read, acknowledge, report and acknowledge-return. MCP retains request_peer, read_context, return_result, read_peer_returns and consume_peer_result. B can send subsequent updates with distinct update IDs. A acknowledges each result individually and may defer it to another turn.

Core stores new peer mail in the local runtime's private peer-mailbox-v1 directory. After validating the frozen return route, one transaction commits the request body, sender, recipient and timestamp. The receiver can read the committed message even if the publisher exits before materializing its file view. Controlled changes update the receiver view of the same row. B's result takes its recipient from the original request. The request ID and result key identify a single result. A terminal acknowledgement and removal from the unconsumed-result index commit together. The delegated executor checks the same result store on reconnect before attempting to publish a conclusion.

The first implementation retains file-backed authorization routes, adoption decisions and turn-bound read receipts, and materializes a receiver entry for compatibility. Existing file operations can replay and finish under their original IDs. Upgrade all CLI, MCP and hosted processes sharing a runtime together. Older binaries require a reverse export to read new traffic. External-channel delivery and wake retain their existing mechanisms. Core uses rollback journaling and FULL synchronization. Enabling WAL requires qualifying the SQLite versions used by every participating process under concurrent recovery.

## Default behavior as teams grow

Keep SQLite as the default for new Core peer mail. Acknowledged mailbox writes always require a durable transaction. Goal fences protect authority at admission and commit. Agent execution, wake notifications and channel calls run outside the database transaction. Keep existing File messages readable so an upgrade can finish in-flight work under its original identity.

The table defines the default for one local runtime and the proposed criteria for expanding beyond it. Team headcount alone does not determine when to change storage.

| Deployment | Behavior and acceptance |
|---|---|
| One local runtime | A retry keeps its operation or result ID. The receiver adopts eligible work and the requester acknowledges each result in its own turn. Keep mailbox writes short and use indexed, bounded pages. A client may refresh a page after concurrent changes. |
| Many active Agents on one runtime | Measure oldest pending age, write contention and latency per workspace alongside completed send–adopt–return–consume cycles. Exercise simultaneous fan-out and fan-in, a busy team beside a quiet team, and reconnects under backlog. Bound discovery and retry work, coalesce wake notifications, and qualify any per-team admission limit against backlog drain and quiet-team latency. A database file allows one concurrent writer. Qualify WAL only if measurements attribute the bottleneck to read/write interference, including checkpoint and restart behavior. [SQLite transactions](https://www.sqlite.org/lang_transaction.html) · [SQLite WAL](https://www.sqlite.org/wal.html) |
| Independent teams outgrow one writer | Consider one mailbox owner per independent workspace when sustained load exceeds its agreed backlog-age or write-latency budget and the data shows writer contention. Keep a request and its return stream with one authority. Partitioning helps independent teams and leaves one busy team subject to its own capacity limit. |
| Multi-host work or host-loss failover | Use a service with one fenced authority per mailbox scope and durable relay records. During a partition, a client that cannot reach the current authority can durably queue intent under its original key. A send is confirmed only after that authority commits it. Reject local commits with a superseded authority generation and reconcile previously started external calls against their original attempts. Qualify partition, stale-owner, duplicate reconnect and failover behavior before enabling this deployment. SQLite WAL requires all participating processes on the same host. [SQLite WAL limits](https://www.sqlite.org/wal.html) |

The target collaboration contract follows the request across transports. Adoption checks that the request and required artifacts are usable. Lease takeover fences stale local writes. A verified result returns to its original requester for acceptance, rejection or deferral in the requesting turn. After reconnect, use durable pending entries to recover eligible work and wake the bound conversation. A wake is a hint to read authorized work. Delivery and completion each have a receipt. [Result continuation](https://github.com/loopx-project/loopx/pull/9915) · [Artifact recovery](https://github.com/loopx-project/loopx/pull/9916) · [Lease takeover](https://github.com/loopx-project/loopx/pull/9918) · [Bound conversation wake](https://github.com/loopx-project/loopx/pull/9920)

Before expanding the deployment model, run the two-round review through an installed Host. Let the reviewer disconnect after adoption and resume or transfer the authorized lease. On takeover, verify that the replacement uses the original artifacts and the superseded lease cannot commit canonical work completion. The original request still permits its addressed receiver to report the handoff. Verify that the requester receives and consumes the result in the bound conversation without resending the request. Measure operator interventions and the full cycle time alongside mailbox timings.

The next local scaling step is to bound Turn agenda discovery by unresolved work and receipts that need recovery. Qualify that projection against the exact request history, including an outstanding revision, an unconsumed result, and a damaged receipt. Keep a paged path to inspect a specific request and its durable history. Measure shared-store latency and oldest pending age again before qualifying workspace isolation as a default.

## Proposed transaction boundaries

Keep a dedicated database in each local runtime's private manager-context directory, with foreign keys, FULL synchronization and the existing directory permissions. The TypeScript collaboration owner and Python peer adapters share message identities, queries and transaction invariants. Reuse the planners, public states, cursor formats and command contracts. File, SQLite and PostgreSQL Goal backends supply the existing scope and authority.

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

Suggested gates to agree before measurement: at 100k history and fixed backlog, reduce warm p95 for both first-page reads and due-batch discovery by at least 30%. Limit eight-writer commit p99 regression to 10%. Require zero missing items, duplicate consumption or unreported failures at equal operation count. Retain failed trials and hold default promotion on failure. Review a dedicated database versus reusing the Goal database. The recommendation is a dedicated database because collaboration spans conversations and has an independent lifecycle. Qualify a complete isolated send, adoption, return and consumption before deciding whether to migrate existing runtimes. See the implementation PR for measurements on bounded workloads.

### Pending receiver index

For an ordinary local peer request, publication of a validated SQLite conclusion also stores the immutable receiver decision and the receiver's settled state in the same transaction. A conclusion with remaining work clears settlement. A change to the addressed revision or saved result reopens the candidate for normal receipt checks. Work acceptance, requester consumption and the Turn agenda retain their own rules.

The normal Inbox page selects SQLite candidates in bounded batches by receiver and existing request cursor. It merges legacy file entries in the same order and avoids loading receipt bodies for requests whose SQLite transaction already established settlement. The exact request read still includes the archived decision and result. Controlled requests, mixed file result chains and unverified history use the existing receipt inspection.

An older SQLite store is readable before the index is installed. A new eligible result installs the schema on write. To qualify historical entries, run the existing offline converter with `--to sqlite` on a cold File or SQLite snapshot and a fresh output directory. It checks the original route and existing typed receipt state before indexing a historical request, then checks SQLite integrity and foreign keys before publishing the copy. A missing database in an existing SQLite mailbox directory blocks conversion. The source stays intact. Reverse export materializes the stored decision as well as the existing request and result records. Reverse export validates the receiver entry and the result against their original request and binds terminal consumption to the original requester and result key. A valid SQLite receipt can rebuild a missing compatibility file. Mismatched identities block publication even when the database passes integrity checks. Upgrade every reader and writer for the runtime before using the indexed snapshot.

A separate cold File-to-SQLite-to-File rehearsal used real CLI and bound MCP processes from both versions. It preserved three pending results and their read tokens. The pre-SQLite version then completed a request that had existed only in SQLite and ran a new exchange. The source database digest matched before and after export.

A disk-exhaustion rehearsal with installed Core put only the mailbox database on a disposable 40 MiB volume. After the volume reported no free space, sending a request, reporting a result and acknowledging a return all failed with SQLite's `SQLITE_CANTOPEN` in this setup. After freeing space, the durable request and result rows matched the pre-failure snapshot and a fresh bound MCP session read the original token. Replaying all three operations preserved one row per message and one terminal consumption. A separate regression caps the database page count, verifies the `SQLITE_FULL` error name and checks that the partial write rolls back.

The same failure handling applies to the first request in an empty runtime. SQLite initializes the database in a staging directory. A schema write failure leaves no published database or visible request, and the caller receives the SQLite error name. A CLI regression exhausts the database page budget during initialization, restores it, and retries the original operation. The receiver sees one request with a stable ID.

Under writer contention, Python mailbox connections wait at most 250 ms for each SQLite lock attempt. This bounds the time a competing writer holds the Goal and request fences while waiting for SQLite. The synchronous Inbox connection on the shared Effect runtime returns a retryable `io_busy` diagnostic with `SQLITE_BUSY` without waiting on the event loop. A contended Inbox request can be repeated after release. Request identity, the rollback journal and FULL synchronization still govern the commits.

If SQLite returns `BUSY` while preparing or writing the local peer request, publication retries up to four times with the original operation key. Each attempt releases its Goal, source policy and request fences before waiting to retry. The next attempt rechecks current authority and keeps its original Goal instance. Stop or a change of instance prevents publication. The writer verifies the addressed request inside the transaction and confirms it after commit. If the retry budget expires, the caller receives the SQLite diagnostic and can repeat the original key.

The ordinary CLI and MCP paths for returning a local peer conclusion and acknowledging it use the same bounded retry for SQLite contention. Every attempt keeps the original request, result and Turn inputs, rechecks the Goal lifetime and caller registration, and releases its Goal and request fences before backoff. The requester still needs the original read token when one was issued. Exhausted retries return the SQLite diagnostic. Other storage errors and external delivery attempts follow their existing recovery rules.

The shared Effect worker reports mailbox contention immediately as `io_busy`. Normal CLI and bound MCP Inbox reads retry that typed failure outside the Goal guard within the same bounded retry policy. Retrying receipt recording uses the already selected page and its original Turn inputs. Response loss or an unknown outcome still follows the existing reconciliation path.

Once the selected Inbox page and its read receipts have completed, return that page even when SQLite contention interrupts the supplementary Turn agenda. The agenda reports incomplete coverage and keeps the observations already verified; the caller can reread it after the writer releases the database. A busy error in page selection, receipt recording or a standalone agenda read still surfaces through that operation's contention path. The agenda scan periodically yields to other Effect calls based on elapsed work.

With a real 160 ms exclusive SQLite lock, the previous installed Core returned busy for both Inbox read calls. The candidate succeeded on both first calls and kept the same read token when the requester reread and consumed the result.

One host then exercised eight active reviewer pairs in a 100-Agent Goal alongside a two-Agent Goal. Each database started with 100,000 settled requests and 100 pending requests. Both teams published, adopted, returned and consumed results through bound MCP. The smaller Goal completed 12 exchanges when run alone (round-trip p95 0.77 s). It also completed all 12 in each of three trials using separate mailbox databases on the same host (p95 0.76–1.10 s). With one database, both previous-build trials with test-client retries and both candidate trials with Core retries stopped on exhausted Inbox retries after zero to two quiet-team exchanges. The instrumented candidate trial recorded ten busy attempts in the quiet Goal's receipt-recording stage, which also builds the Turn agenda. Short interruption recovery is verified. Sustained shared-writer qualification requires reducing that stage's exposure to writer contention and rerunning the mixed workload.

With recorded pages separated from agenda coverage, three more shared-database trials completed all 12 quiet-team exchanges each. The eight active pairs completed 42–48 exchanges per trial, including 20–24 during the quiet team's active window. Quiet-team round-trip p95 ranged from 0.86 to 2.49 s across the three trials. The agenda explicitly reported SQLite contention on 33 of 36 quiet-team reads. External client retries were disabled. SQLite integrity, foreign keys, the initial backlog and historical row digest all checked out. Each new result had one terminal consumption receipt. The exchange path recovered under this workload; agenda coverage and the sustained shared-store latency gate remain open.

An isolated local comparison used installed Core and eight bound MCP writers from independent Goals sharing one SQLite database. Three alternating trials per revision sent 384 requests each with FULL synchronization and a rollback journal. Every request committed once and receiver readback and integrity checks passed. Timing covered the actual SQL calls. The write window ran from the start of `INSERT` through `COMMIT`, including any lock wait inside `INSERT`.

| Timing, p99 in ms | Median across trials, before → after | All 1,152 requests per revision, before → after |
|---|---:|---:|
| SQLite `COMMIT` | 6.92 → 6.55 | 6.24 → 8.49 |
| SQLite write window | 62.70 → 89.81 | 66.05 → 69.18 |

Two further trials with one installed build interleaved 250 ms and 5 s waits at random across eight writers. Each configuration committed all 256 requests per trial. The shorter wait had a lower commit p99 in one trial and a higher p99 in the other. When both groups used 250 ms, the write-window p99 also differed between them. This small, closed-loop workload leaves the write-tail gate open.

The large-history writer rehearsal used cold copies of one SQLite snapshot containing 100,000 settled requests and 100 pending requests. Three trials per revision sent 384 requests each through eight bound MCP writers. With the original 5 s wait, all 1,152 calls committed. With 250 ms waits before publication retries, 22 calls returned `SQLITE_BUSY`. A second three-run comparison reproduced 17 busy failures on that revision. The snapshot contains SQLite historical rows and measures the local write path.

With bounded publication retry and verification inside the transaction, another three runs acknowledged all 1,152 requests. Twenty requests retried a failed write statement. Independent readback found one row per acknowledged request and the historical row digest and initial pending IDs matched. Per-run MCP p99 ranged from 614 to 942 ms. In a separate run holding a real SQLite writer lock for 700 ms from the first attempted write, the retrying build completed 32/32 calls. The prior 250 ms build returned busy for 20/32 calls. A retried request then passed receiver adoption, result return, and idempotent requester consumption through CLI and bound MCP.

The paired File and SQLite write comparison used the same 100,000 closed requests, 100 pending requests, eight Goal identities and receiver projections. The installed File reference used the pre-SQLite request path. The installed candidate used SQLite with its receiver projections. Each implementation ran three alternating trials with 384 sends per trial. All 1,152 sends per implementation were confirmed on the first call. Each paired trial produced identical request IDs.

| MCP publication confirmation, pooled milliseconds | File | SQLite candidate |
|---|---:|---:|
| p50 | 49.70 | 41.34 |
| p95 | 72.55 | 100.87 |
| p99 | 278.23 | 308.98 |

The pooled MCP p99 was 11.1% higher for the SQLite candidate. This timing includes the authority checks, storage and confirmation path. The independent commit-tail and rollout gates remain open. The File history digest, SQLite source snapshot and shared receiver projections matched before and after the paired trials.

One return journey per implementation adopted the same newly published request and wrote its result. The File requester reached its roughly 10 s read budget and received an uncertain-delivery response. A separate File rehearsal returned the same outcome on two reads in one Turn. Its result was still on disk and no terminal consumption receipt existed. The SQLite requester read the result in 47 ms and recorded one terminal consumption across two acknowledgements.

Stage timings on the installed SQLite candidate used the same history of 100,000 settled requests and 100 pending requests. With one writer, `INSERT` p95 was 2.42 ms. Two eight-writer trials with the same disk-copy procedure measured 13.27 and 22.62 ms, with `COMMIT` p95 of 2.69 and 2.40 ms. `INSERT` includes the native wait for the writer lock. Two further eight-writer trials using filesystem clones found the same separation between `INSERT` and `COMMIT`. First calls also spent 217–537 ms in the request normalization stage across the instrumented runs. Keep cold starts visible in end-to-end reporting and measure them separately when tuning write contention.

Four longer eight-writer trials alternated the existing native wait with a prototype that polled `BEGIN IMMEDIATE` every 2–5 ms, within the same 250 ms admission budget. The trials used the same rollback journal and FULL synchronization. All 3,072 requests per trial were acknowledged on the first call, and each trial passed receiver readback and historical digest checks. Native-wait MCP p99 was 163 and 328 ms. Prototype MCP p99 was 144 and 196 ms. The combined p99 for write admission, SQL statements and commit was 93–143 ms with native waiting and 54–66 ms with the prototype, including its polling time. End-to-end p95 and p99 varied across adjacent trials. Retain the native wait. The eight-writer performance gate against File remains open.

A paired CLI comparison kept 100 pending requests at the tail of the same settled history and verified identical first-page IDs before and after offline indexing. The table reports p50 and nearest-rank p95 in milliseconds across six warm reads per layout on one local temporary volume. Each call started a fresh CLI and reused a running Effect worker.

| Settled requests before 100 pending | Without index p50 / p95 | With index p50 / p95 |
|---:|---:|---:|
| 0 | 384 / 412 | 404 / 470 |
| 1,000 | 809 / 990 | 577 / 765 |
| 10,000 | 2,542 / 2,738 | 754 / 830 |

The first compatibility query repeatedly scanned the receiver's history for each batch of file names. The measured implementation uses one indexed point lookup per supplied file name. Directory enumeration and the separate Turn agenda still contribute to wall time.

A 100k rehearsal used identical synthetic evidence and 100 outstanding requests on one local disk. On a dedicated Effect worker, the indexed layout completed all six warm CLI reads with p50/p95 of 1.36/1.53 s. It returned the same 100 expected request IDs over five pages. The pre-index SQLite layout exhausted the existing 10 s response budget on both isolated attempts. No baseline p95 was available.

A second comparison materialized the same requests, decisions and conclusions as File records, with the same 100 pending IDs. With concurrent fixture generation on the local disk, the File layout exhausted the response budget on all three attempts. Indexed SQLite completed all six warm attempts at 4.44/4.53 s p50/p95 and returned the same 100 IDs over five pages. Three further File attempts, each with a fresh Effect worker and after fixture generation stopped, timed out during `receiver_read` at 11.58–11.75 s of CLI wall time. No File p95 was available.

A shared-worker rehearsal with separate Goal registries reproduced a coupled failure. The pre-index receiver scan timed out, and the indexed reader timed out while recording reads and projecting the Turn agenda. Direct Node attribution completed the indexed pending lookup in about 0.27 s and the agenda in about 0.62 s. A separate trace of the pre-index scan spent most sampled self time opening and reading legacy files. The incoming scan now yields according to elapsed work time. In three repeat rehearsals, the indexed reader completed in 3.40–4.30 s while the pre-index reader still exhausted its response budget. The original cursor order, receipt writes and response deadline apply in both layouts. Alternating six warm single-reader trials per cadence on the same indexed store returned identical pages. The measured p50/p95 was 1.98/4.01 s with count-based yielding and 1.87/2.46 s with elapsed-time yielding.

In a separate sustained exchange, 100 registered Agents ran three waves at eight concurrent calls. All 300 requests were adopted and returned to their original requester. The receiver backlog returned to the same 100 parked requests after each wave. Exchange p95 ranged from 3.78 to 4.64 s. A further wave used a fresh CLI process per operation and a bound MCP stdio session for each requester. All 100 results had one durable terminal consumption receipt, a repeated acknowledgement replayed, and the following read was empty. The 100 parked requests were still pending. The p95 across 100 exchanges was 8.82 s, including MCP startup, read, two acknowledgements and final readback while local validation ran. Live Host delivery requires separate evidence.

A 1k pre-index cold copy and validation rehearsal took 18 s on the local disk. The capture was dominated by copy and validation work. The converter with the final integrity gate took 25.88 s in a separate run alongside other local validation. The source database digest and all original request and result columns matched, 1,000 validated decisions were indexed, and the CLI returned all 100 pending IDs over five pages and a settled item by its original ID.

The 100k synthetic pre-index SQLite snapshot converted in 22 min 4 s on local disk alongside other validation. This run used the converter before the built-in integrity gate, with an independent post-conversion check. SQLite integrity and foreign keys passed. All 100,100 original request rows and 100,000 result rows matched column for column, and the source database digest was unchanged. The output indexed 100,000 decisions. Five CLI pages returned the 100 expected pending IDs in order, and an exact request read returned an archived settlement. The measured elapsed time includes copying the legacy sidecars. The due-pump gate and production cutover qualification remain open.

### Core peer mailbox measurements

The production return-inbox reader was exercised against the File baseline and the SQLite candidate on the same local disk. Both fixtures included a retained lock filename per sender operation, as observed after real publication. Each history had 100 pending results at the end of operation order. Each warm read requested 20 and checked the exact returned IDs. Values are milliseconds over three runs of five reads per backend and size.

| Historical requests | File p50 / p95 | SQLite p50 / p95 |
|---|---:|---:|
| 1,000 | 377.04 / 421.88 | 4.83 / 6.62 |
| 10,000 | 7,465.62 / 25,133.61 | 15.72 / 35.33 |

With lock filenames omitted from both fixtures, the 10k p95 values were 8,143.18 ms and 4.49 ms. The compatibility directory still contributes enumeration cost. Host load varied between runs and each p95 is the largest of 15 observations.

Eight concurrent callers sent 128 requests per trial to one Goal in three trials. The median of the three successful-send p99 values was 3.08 s for File and 2.46 s for SQLite. Each backend had one Goal-lock timeout in 384 sends. Retrying that operation with its original key produced 384 distinct requests on both backends. This measures local send and warm return-page costs. The 100k history, cold reads, provider dispatch and model-driven end-to-end latency remain open.

The implementation includes an offline conversion command, `uv run --extra test python scripts/convert_peer_mailbox.py --source-snapshot SNAPSHOT --output NEW_DIRECTORY --to sqlite`. Supply a quiesced manager-context directory. Use `--to file` to reverse-export. Both directions write a new directory, keep the input, and preserve file-owned routes, assessments and turn receipts. Restore to the original runtime path when resuming path-bound cursors. The regression converts a conversation containing an acknowledged result and a pending update in both directions, reads it through the CLI, and rejects a conflicting return route. A separate CLI process from the pre-refactor checkout read exactly the pending update after reverse export. Production admission fencing and live cutover remain operator steps.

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
