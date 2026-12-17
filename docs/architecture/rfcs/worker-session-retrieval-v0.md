# RFC: Provider-Neutral Worker Session Retrieval (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Partial (M0 contract, scope/redaction guard, `SessionRetrievalProvider` SPI, deterministic fixture provider, and default-off preview-first CLI implemented; M1–M2 remain unimplemented)
- **Authors / owners:** LoopX maintainers; collaboration and capability owners
- **Created:** 2026-12-10
- **Last normative revision:** 2026-12-11
- **Implementation baseline:** `195b69f19`
- **Related contracts:** [Router–Controller–Worker contract](controller-executor-unified-contract-v0.md#worker-session-discovery), [Obelisk session evidence provider](obelisk-session-evidence-provider-v0.md), [SQLite collaboration mailbox](sqlite-collaboration-mailbox-v0.md), [Steward unified entry](steward-unified-entry-v0.md), [Agent turn recall](../../../loopx/capabilities/agent_turn_recall/README.md), [Session runtime projection](../../reference/protocols/session-runtime-loopx-projection-v0.md)
- **Language mirror:** [中文版](worker-session-retrieval-v0.zh-CN.md)

## Document map and maintenance contract

- Sections 1–10 are the normative design and acceptance contract.
- Section 11 is the normative delivery plan.
- Section 12 contains unresolved decisions; proposed answers are not approval.
- Appendices A–E contain the non-normative execution ledger, decision log, evidence registry, rejected alternatives, and generalized review lessons.

This RFC defines the provider-neutral capability contract for **controller/coordinator-to-worker session retrieval** (`worker-session-retrieval`) called for by [Router–Controller–Worker §worker-session-discovery](controller-executor-unified-contract-v0.md#worker-session-discovery). Milestone M0 ships the default-off capability contract, closed enums, `worker_session_scope_v0` validator, budget/redaction guards, `SessionRetrievalProvider` SPI, deterministic fixture provider, and preview-first CLI; it activates no background indexer and changes no default behavior. The English and Chinese documents are semantic mirrors.

---

## 1. Decision summary

1. **Define `worker-session-retrieval` as a caller-agnostic, provider-neutral, read-only capability contract (default-off).** Authorized callers—such as a controller session, task coordinator, peer supervisor, steward/router, or human operator—may locate and pull bounded, redacted slices from a worker's execution session using opaque join keys (`goal_id` or unit scope, `target_agent_id`, `request_id`, `todo_id`, `session_ref`).
2. **Pair bounded pull with compact push surfaces rather than duplicating transcripts.** Compact collaboration mailboxes and progress notices (`sqlite-collaboration-mailbox-v0.md`, Workbench `coordination.ts` silent enqueue) remain the low-noise push path; `worker-session-retrieval` supplies on-demand diagnostic pull so callers do not require `fork session` workspace isolation merely to inspect worker execution.
3. **Preserve existing owners unchanged.** `agent-turn-recall` + [`obelisk-session-evidence-provider-v0.md`](obelisk-session-evidence-provider-v0.md) keep ownership of same-agent Replan cold-path historical recall; `evidence-log` keeps `other_agent_event_stream_expanded=false`; `loop_turn_loop_disposition_v0` stays pure with zero I/O; Core Goal/Todo/quota/M7 settlement remain the sole transition authority.
4. **Enforce strict safety and advisory boundaries.** Every read requires explicit scope binding, `locate`-before-read uncertainty reporting, closed typed enums (no substring denylists), character/item caps, and structured redaction. Retrieved content is strictly `advisory_only=true` and never grants resume, steer, interrupt, write, takeover, or independent-validator authority.
5. **Milestone M0 decisions are resolved in Section 12; M1 provider packaging stays open.** Top-level `worker-session-retrieval` catalog placement (1a), standardized opaque `session_ref` / `binding_ref` handle validation (3a), and transient default receipts (4a) ship in M0; first real local provider packaging (2) remains open before Milestone M1.

## 2. Problem and motivation

Asynchronous multi-agent and controller–worker loops deliberately separate **notification** from **execution context**:

- A worker finishes a round or enters a waiting state and writes a compact progress update into a peer mailbox (`进行中`, `等外部`, or a terse failure summary), keeping the controller's active inbox fast and quiet.
- However, when a controller or coordinator needs to diagnose why a worker stalled, verify which command failed during an idle window, or synthesize a multi-round progress report without waking or forking the worker, a one-line mailbox summary is not enough.

Three common workarounds fail in practice:

1. **Pasting raw session transcripts into the controller context** breaks token budgets, couples callers to host-specific log formats, and leaks credentials, local paths, or private internal reasoning.
2. **Forking the worker session (`fork`)** introduces heavy copy-on-write workspace isolation, lease contention, and settlement reconciliation when the caller only needs read-only visibility.
3. **Overloading `agent-turn-recall` or `evidence-log`** conflates same-agent Replan cold-path memory or Core event ledgers with live/bounded inspection of a delegated worker's session.

As identified in [`controller-executor-unified-contract-v0.md#worker-session-discovery`](controller-executor-unified-contract-v0.md#worker-session-discovery), callers need a shared, host-neutral retrieval seam that turns opaque worker bindings into bounded, provenance-bearing, non-authoritative evidence.

### Invariants

1. **Locate before reading with explicit uncertainty:** Callers resolve active bindings, source class, coverage, and continuation anchors before reading snippets; `multiple_bindings`, missing targets, or unreadable sources are reported explicitly as typed uncertainty rather than guessed from names or timestamps.
2. **Strict unit, goal, and audience isolation:** Every query is fenced to the caller's authorized `(goal_id or unit scope, caller_agent_id, target selector)` boundary. Raw internal reasoning, unrelated goals/sessions, and another audience's private content remain inaccessible.
3. **Separate current host observations from historical indexes:** Active attempts and current worker state come from current host/Core owners (`live_host_observation`); local/external indexes (`local_indexed_history`, `external_historical_recall`) supply indexed history only within independently authorized scope and never block basic work when stale or unavailable.
4. **Retrieved content is strictly advisory:** Discovery and retrieval grant no resume, steer, interrupt, write, takeover, claim, gate, or independent-validator authority.
5. **Zero raw session persistence into LoopX state or public artifacts:** Raw transcripts, raw tool outputs, credentials, and local filesystem paths are never persisted into LoopX canonical state, run history, or public receipts/fixtures.

## 3. Scope and non-goals

### In scope

- A provider-neutral, caller-agnostic `worker-session-retrieval` capability contract (`v0`, default-off).
- Typed scope binding (`worker_session_scope_v0`), closed operation/event/coverage/status/reason/redaction enums, and dual-surface outputs (transient private context vs. public-safe receipt).
- Preview-first CLI contract (`locate`, `timeline`, `search`, `read-slice`) and read-only `SessionRetrievalProvider` Service Provider Interface (SPI).
- Candidate provider profiles covering Workbench daemon history/FTS, host-native session adapters, and optional historical-index providers.

### Non-goals

- Adding I/O, model calls, or session parsing into the pure `loop_turn_loop_disposition_v0` kernel ([`turn-loop-controller-v0.md`](../../reference/protocols/turn-loop-controller-v0.md)).
- Replacing or altering `agent-turn-recall` / [`obelisk-session-evidence-provider-v0.md`](obelisk-session-evidence-provider-v0.md) for same-agent Replan cold-path memory.
- Creating a parallel task store, second session database, or mandatory always-on indexer.
- Absorbing external cross-host session indexers (such as Obelisk): LoopX's built-in baseline provider (`WorkbenchSessionRetrievalProvider`) indexes only LoopX-managed Workbench `events` (teammate threads, live sessions, and open hot-tail turns); it does **not** parse external native JSONL logs (Claude Code, Codex, Kimi, Pi), read external `.obelisk` SQLite files, share Obelisk schemas/AGPL code, or replicate cross-host memory, weekly digests, or CodeAct query surfaces.
- Implementing session `fork`, live message `inject`, `interrupt`, or `takeover` (those remain separate host-capability-gated operations).
- Allowing unauthenticated or cross-goal global transcript search.

## 4. Current-system contract

Audited against `main` baseline `195b69f19`:

| Surface / Contract | Authoritative owner / location | Current baseline behavior on `195b69f19` |
| --- | --- | --- |
| Controller worker-session discovery requirement | [`controller-executor-unified-contract-v0.md#worker-session-discovery`](controller-executor-unified-contract-v0.md#worker-session-discovery) | Accepted design requirement specifying locate-before-read, scoped work inspection, and live-vs-historical separation; no provider-neutral Python/CLI capability SPI has shipped yet. |
| Async peer mailbox & silent progress enqueue | [`sqlite-collaboration-mailbox-v0.md`](sqlite-collaboration-mailbox-v0.md) · [`collaboration.md`](../../../apps/workbench/docs/collaboration.md) | SQLite collaboration inbox/outbox and Workbench daemon store deliver compact progress/result envelopes (`进行中` / `等外部` silent enqueue) without embedding raw worker transcripts. |
| Workbench-local thread history pagination | `apps/workbench/packages/daemon/bin/loopx-context` (`history`, `references`) | Exposes Workbench-specific socket/HTTP commands (`--turn`, `--tool`, `--tools`, `--before`, `--snapshot`) bound to Workbench credentials rather than a LoopX-wide provider-neutral SPI. |
| Same-agent Replan cold-path session evidence | [`obelisk-session-evidence-provider-v0.md`](obelisk-session-evidence-provider-v0.md) · [`agent-turn-recall`](../../../loopx/capabilities/agent_turn_recall/README.md) | Places optional SQLite/FTS5 historical recall (e.g., Obelisk) under `agent-turn-recall` for same-agent, same-project Replan continuity; explicitly does not cover cross-role controller-to-worker inspection. |
| Steward unified session lookup & open-work ledger | [`steward-unified-entry-v0.md`](steward-unified-entry-v0.md) | Proposes SQLite FTS + CJK/ASCII 2/3-gram session lookup for Steward across Workbench threads and local sessions (`Delivery maturity: Proposal`). |
| Core event & run-history ledger | [`agent-scoped-evidence-ledger-v0.md`](../../reference/protocols/agent-scoped-evidence-ledger-v0.md) | `evidence-log` reads Core `rollout-event-log.jsonl` and compact `run_history` with `other_agent_event_stream_expanded=false` and no host-session access. |

## 5. Proposed architecture

### Ownership and authority

```mermaid
flowchart LR
    C["Authorized Caller<br/>(Controller / Coordinator / Supervisor / Peer / Operator)"] -->|"1. Read compact push or projection<br/>(mailbox / status / supervisor-observe)"| P["Compact Projection<br/>(goal_id, target_agent_id, request_id, todo_id, session_ref)"]
    C -->|"2. Preview or --execute<br/>(locate / timeline / search / read-slice)"| CAP["worker-session-retrieval Capability<br/>(scope guard, typed enums, budget, redaction, receipt)"]
    CAP -->|"3. Scoped read-only query"| PROV["SessionRetrievalProvider<br/>(Workbench daemon / host adapter / historical index)"]
    PROV -->|"4. Bounded source-tagged hits"| CAP
    CAP -->|"5a. Transient redacted context (advisory_only=true)"| C
    CAP -->|"5b. Public-safe receipt (refs, coverage, counts only)"| R["Public-Safe Receipt"]
    C -->|"6. Independent Core operations / validation"| K["LoopX Kernel<br/>(todos, leases, gates, quota, M7 settlement)"]
```

| Layer | Owns | Must not own |
| --- | --- | --- |
| Authorized Caller | Deciding when pull is needed, issuing scoped queries, and using transient context for reasoning | Treating retrieved text as validator/gate proof or persisting raw snippets into LoopX state |
| `worker-session-retrieval` Capability | `worker_session_scope_v0` validation, closed operation/coverage/status/reason/redaction enums, budget caps, structured redaction, preview-first gating, public-safe receipt | Host-specific log parsing, canonical Todo/quota/mailbox authority, or writeback transitions |
| `SessionRetrievalProvider` | Resolving scoped worker sessions or indexed records within declared scope, source class, and timeout | Widening LoopX permissions, hiding missing coverage, or mutating worker sessions |
| LoopX Kernel | Goal/todo/claim/lease/gate/quota state, independent validation, and durable settlement receipts | Parsing host session files or owning session index storage |

### State model and schema

#### 1. Scope and work-attempt binding (`worker_session_scope_v0`)

Every request must bind explicitly to one active LoopX unit or Goal lifetime and reuse existing session/binding, request/attempt, and host-observation owners (never creating a second lifecycle store):

- `goal_id` (required when Goal-bound; otherwise explicit `unit_scope_id` in single-unit non-Goal contexts — at least one authoritative scope root is required);
- `caller_agent_id` (required): registered peer, controller lane, or explicit operator caller identity;
- Target selector (at least one required, and all provided selectors must reconcile consistently under the scope root):
  - `target_agent_id`: worker or peer lane identifier;
  - `binding_ref`: verified opaque work-binding handle emitted by `locate`, pinning `(target_agent_id, session_ref, session_generation, request_id, request_revision, turn_id, attempt_id)` across subsequent reads and receipts;
  - `session_ref`: opaque public-safe session handle from a projection or local binding;
  - `session_generation`: integer or opaque generation marker distinguishing native session restarts/handovers for the same logical worker;
  - `request_id` and optional `request_revision`: collaboration request identifier and revision;
  - `turn_id` and optional `attempt_id`: governed LoopX Turn and execution attempt identifiers;
  - `todo_id`: linked LoopX Todo identifier.

Verified binding continuity across `locate`, continuation reads, and receipts:

1. `locate` resolves existing host/Core session and attempt bindings under the exact Goal lifetime and `target_agent_id`, returning one `binding_ref` per distinct `(session_ref, session_generation, request_revision/turn_id/attempt_id)` lineage together with host-observed runtime facts (`provider_id`, `model`, `workspace_ref`, `observed_at`, `host_observed_state`).
2. Subsequent `timeline`, `search`, `read_slice`, and continuation-cursor calls must carry (or resolve uniquely to) that verified `binding_ref` (or matching `session_ref` + `session_generation`), and both `worker_session_retrieval_context_v0` and `worker_session_retrieval_receipt_v0` must echo the same verified work-binding fields so callers and validators can attribute evidence to the exact original `request_revision`, `turn_id`, `attempt_id`, and `session_generation` even after the worker restarts into a newer session generation.
3. When an optional or legacy provider cannot recover full `request_revision` or `attempt_id` lineage for historical records, it must preserve available fields, leave unverified fields null/omitted rather than guessing from names or timestamps, and degrade `coverage_state` (`partial` or `stale_index`) with an explicit `RetrievalReasonCode`.

Typed boundary validation rules (fail closed with `status=scope_rejected`):

- Missing scope root, missing `caller_agent_id`, or empty target selectors fails closed (`reason_code=missing_scope`).
- Cross-goal, cross-unit, or cross-generation mismatch—including a continuation cursor whose embedded `binding_ref` or `session_generation` disagrees with the request scope—fails closed (`reason_code=cross_scope_mismatch`) before invoking any provider.
- Path-shaped or secret-shaped `session_ref` / `binding_ref` inputs (path separators, `..` traversal segments, credential-bearing URLs, or inline secret patterns) are rejected structurally (`reason_code=invalid_session_ref`).

#### 2. Closed typed enums

State classification, source provenance, coverage, and redaction must use closed typed enums and structured schemas—never ad-hoc substring denylists or prose-only heuristics:

- `SessionRetrievalOperation`: `locate | timeline | search | read_slice`
- `SessionEventKind`: `assistant_summary | tool_call | tool_error | state_handoff | status_note`
- `SessionSourceClass`: `live_host_observation | local_indexed_history | external_historical_recall`
- `CoverageState`: `complete | partial | stale_index | provider_unavailable | unauthorized_source`
- `RetrievalStatus`: `preview | completed | empty | degraded | scope_rejected | provider_unavailable`
- `RetrievalReasonCode`: `ok | preview_only | missing_scope | cross_scope_mismatch | invalid_session_ref | multiple_bindings | target_not_found | target_unreadable | provider_not_configured | provider_timeout | provider_error | budget_truncated | no_matches`
- `RedactionCategory`: `credential_secret | absolute_path | raw_env_value | oversized_payload`

#### 3. Progressive operations

| Operation | Purpose | Key inputs | Bounded output shape |
| --- | --- | --- | --- |
| `locate` | Discover verified work bindings, session generation, work lineage, source class, and host-observed liveness before reading bodies | Scope (`goal_id`/`unit_scope_id`, `caller_agent_id`, target selector) | Candidate binding descriptors (`binding_ref`, `session_ref`, `session_generation`, `request_id`, `request_revision`, `turn_id`, `attempt_id`, `role`, `provider_model`, `workspace_ref`, `observed_at`, `source_class`, `host_observed_state`, `coverage_state`, `uncertainty_reason`) |
| `timeline` | Inspect turn/step skeleton for a verified binding before pulling detail | Scope (pinned via `binding_ref` or `session_ref` + `session_generation`) + `limit` (capped) + optional `cursor`/`since`/`until` | Echoed `work_binding` + ordered compact items (`turn_index`, `turn_id`, `event_ref`, `event_kind`, `status`, `duration_ms`, `compact_summary`) + binding-fenced `next_cursor` |
| `search` | Locate matching tool failures, artifacts, or findings within a verified binding or scoped worker | Scope + `query` + optional facets/`event_kinds[]` + `limit` + `max_chars_per_hit` | Echoed `work_binding` + bounded snippets (`binding_ref`, `event_ref`, `turn_index`, `turn_id`, `event_kind`, `source_class`, `snippet`, `score_bucket`) |
| `read_slice` | Expand a bounded window around one located event and page deterministically | Scope (pinned via `binding_ref`) + `event_ref` + `offset`/`cursor` + `max_chars` | Echoed `work_binding` + ordered, redacted slice strictly capped at `max_chars` + binding-fenced continuation cursor (`next_offset` / `next_cursor`) |

#### 4. Dual-surface output contract

Aligned with `ContextProviderRetrieval.public_packet()` in [`loopx/capabilities/context_providers/base.py`](../../../loopx/capabilities/context_providers/base.py) and [`agent-turn-recall`](../../../loopx/capabilities/agent_turn_recall/README.md), every execution separates transient private reasoning context from public-safe receipts:

1. **Transient private context (`worker_session_retrieval_context_v0`)** — returned only to the authorized caller for current-turn reasoning, never written to LoopX state:

```json
{
  "schema_version": "worker_session_retrieval_context_v0",
  "advisory_only": true,
  "grants_new_action_authority": false,
  "replaces_independent_validator": false,
  "operation": "search",
  "source_class": "live_host_observation",
  "coverage_state": "complete",
  "scope": {
    "goal_id": "example-goal",
    "caller_agent_id": "peer-coordinator",
    "target_agent_id": "worker-alpha",
    "todo_id": "todo_123",
    "binding_ref": "bind_opaque_4c1e",
    "session_ref": "sess_opaque_9f2a",
    "session_generation": 2,
    "request_id": "req_07",
    "request_revision": 1,
    "turn_id": "turn_04",
    "attempt_id": "att_02"
  },
  "hits": [
    {
      "binding_ref": "bind_opaque_4c1e",
      "event_ref": "evt_0042",
      "turn_index": 4,
      "turn_id": "turn_04",
      "event_kind": "tool_error",
      "snippet": "Validation command exited with code 2 while parsing fixture header.",
      "truncated": false
    }
  ]
}
```

2. **Public-safe receipt (`worker_session_retrieval_receipt_v0`)** — safe for telemetry, status, and tests without exposing session text:

```json
{
  "schema_version": "worker_session_retrieval_receipt_v0",
  "ok": true,
  "status": "completed",
  "reason_code": "ok",
  "operation": "search",
  "provider_id": "workbench-session-store",
  "source_class": "live_host_observation",
  "coverage_state": "complete",
  "goal_id": "example-goal",
  "caller_agent_id": "peer-coordinator",
  "target_refs": {
    "target_agent_id": "worker-alpha",
    "todo_id": "todo_123",
    "binding_ref": "bind_opaque_4c1e",
    "session_ref": "sess_opaque_9f2a",
    "session_generation": 2,
    "request_id": "req_07",
    "request_revision": 1,
    "turn_id": "turn_04",
    "attempt_id": "att_02"
  },
  "result_count": 1,
  "truncated": false,
  "redaction_categories": [],
  "provider_call_count": 1,
  "latency_ms": 14,
  "boundary": {
    "advisory_only": true,
    "grants_new_action_authority": false,
    "replaces_independent_validator": false,
    "raw_transcript_persisted": false,
    "raw_tool_outputs_persisted": false,
    "credentials_captured": false,
    "local_paths_captured": false,
    "writes_loopx_state": false,
    "spends_quota": false
  }
}
```

### Command or event lifecycle

Machine-enforced obligations vs. advisory semantics are explicit:

| Aspect | Enforcement class | Machine rule / field | Outcome when triggered or ignored |
| --- | --- | --- | --- |
| Preview vs. live read | **Machine-enforced obligation** | `execute_required_for_read: true` (`--execute`) | Default CLI call returns `status=preview`, `reason_code=preview_only`, `provider_call_count=0` |
| Scope, audience & handle check | **Machine-enforced obligation** | `worker_session_scope_v0` validator | Fails closed (`status=scope_rejected`) before any provider invocation |
| Ambiguous or missing target | **Machine-enforced obligation** | `locate` cardinality / readability check | Returns explicit `multiple_bindings`, `target_not_found`, or `target_unreadable` rather than guessing |
| Budget & redaction | **Machine-enforced obligation** | `max_items`, `max_chars`, structured redaction | Deterministic truncation + `redaction_categories[]` recorded |
| Zero mutation / spend | **Machine-enforced obligation** | `writes_loopx_state=false`, `spends_quota=false` | Never modifies todos, leases, gates, mailboxes, or quota |
| Use of retrieved snippets | **Advisory only** | `advisory_only=true`, `grants_new_action_authority=false`, `replaces_independent_validator=false` | Missing or ignored retrieval never blocks valid LoopX transitions or creates a user gate |

Proposed preview-first CLI surface:

```bash
# 1. Default preview (validates scope and provider readiness; provider_call_count=0)
loopx --format json worker-session-retrieval locate \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --target-agent-id <worker-agent-id>

# 2. Execute locate to obtain the verified binding_ref for the target attempt & session generation
loopx --format json worker-session-retrieval locate \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --target-agent-id <worker-agent-id> \
  --execute

# 3. Execute bounded read-only retrieval pinned to the locate-verified --binding-ref
loopx --format json worker-session-retrieval timeline \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --binding-ref <opaque-binding-ref> \
  --limit 20 \
  --execute

loopx --format json worker-session-retrieval search \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --binding-ref <opaque-binding-ref> \
  --query "exit code" \
  --limit 10 \
  --execute

loopx --format json worker-session-retrieval read-slice \
  --goal-id <goal-id> \
  --caller-agent-id <caller-agent-id> \
  --binding-ref <opaque-binding-ref> \
  --event-ref <event-ref> \
  --offset 0 \
  --max-chars 2000 \
  --execute
```

### Provider or extension contract

A backend implements a read-only `SessionRetrievalProvider` SPI receiving a validated `worker_session_scope_v0`, typed operation/budget parameters, and a hard deadline:

- **Scope and authorization failures fail closed** before provider access.
- **Transient provider outage, missing index, or timeout fails open** (`status=degraded` or `provider_unavailable`, `coverage_state=provider_unavailable` or `stale_index`, empty hits) so basic coordination and admitted execution never wait on historical indexing.

Three candidate provider profiles (none privileged in the core contract, and **at most one historical-index provider active per `(scope, source_class)` route** so competing index rules never execute concurrently on one query):

1. **Workbench daemon / SQLite profile**: wraps the daemon's opt-in unit-scoped session store, incremental sequence watermark, and compact turn summaries with Unicode substring matching (`local_indexed_history` + `live_host_observation`), keeping socket credentials out of LoopX state and preserving the baseline SQLite schema untouched until explicitly enabled.
2. **Host session-adapter profile**: resolves host-local `(goal_id, agent_id, todo_id, binding_ref)` session bindings and returns bounded, redacted excerpts (`live_host_observation`) without exposing local filesystem paths.
3. **Out-of-process external historical-index profile (e.g., `packages/loopx-obelisk` / OpenViking, default-off)**: may plug into `SessionRetrievalProvider` for `local_indexed_history` or `external_historical_recall` strictly via an **out-of-process CLI JSON / protocol boundary** (never reading external `.obelisk` SQLite files directly, never sharing SQLite schemas, and never vendoring AGPL-3.0 code into LoopX, per [`obelisk-session-evidence-provider-v0.md`](obelisk-session-evidence-provider-v0.md) §3 and [`openviking_session_memory_adapter_v0`](../../reference/protocols/openviking-session-memory-adapter-v0.md)). Each side owns its own SQLite storage while unifying only the SPI input/output contract. Regardless of which provider answers, the LoopX policy layer uniformly enforces `worker_session_scope_v0` (never widening teammate inspection into full cross-task archive access), preview-first gating, output caps (420 chars/hit, 3.4k chars/search, 8k max `read_slice`), redaction, receipts, `session_ref` deduplication, and single-provider routing per source class.

## 6. Alternatives and design choices

| Option | Assessment against invariants | Disposition |
| --- | --- | --- |
| **A. Dedicated `worker-session-retrieval` capability + SPI** | Cleanly separates caller-agnostic cross-role worker inspection (`locate`/`timeline`/`search`/`read_slice`) from same-agent turn-admission recall and Core event logs; keeps `loop_controller.py` pure. | **Proposed in this RFC** |
| **B. Overload `agent-turn-recall`** | Conflates automatic same-agent Reward Memory injection at Turn admission with interactive, caller-agnostic worker inspection across `request_id`/`session_ref`/`todo_id`. | Rejected for primary owner (retained only for same-agent Replan cold path per `obelisk-session-evidence-provider-v0.md`) |
| **C. Expand `evidence-log`** | Violates `agent_scoped_evidence_ledger_v0`'s `other_agent_event_stream_expanded=false` and mixes Core-owned event logs with external host-session parsing. | Rejected |
| **D. Require `fork session` for inspection** | Adds COW workspace, branch lease, and settlement reconciliation cost when read-only inspection is sufficient. | Rejected for inspection; reserved for actual execution branching |

## 7. Safety, privacy, and compatibility

- **Default-off parity:** When unconfigured or invoked without `--execute`, existing Turn, quota, mailbox, supervisor, and steward paths run identically (`provider_call_count=0`).
- **Authorization and audience boundary:** Callers never inherit archive or cross-goal access merely by holding a role label; raw internal chain-of-thought, unrelated sessions, and other audiences' private threads are excluded at the provider boundary.
- **Public/private boundary:** Public packets (`worker_session_retrieval_receipt_v0`) carry only opaque refs, typed enums, counts, latency, and `redaction_categories`.
- **Fail-closed vs. fail-open split:** Scope/authorization/handle validation fails closed; provider unavailability or timeout fails open to `degraded` with explicit `coverage_state` so active work is never stranded.

## 8. Migration and rollback

This proposal is purely additive and default-off. No existing schema, file store, SQLite table, or CLI default is modified in v0. Rolling back any future Milestone M0/M1 slice requires only disabling the opt-in provider configuration or unregistering the provider extension, leaving zero stale LoopX control-plane state.

## 9. Validation and acceptance

| Claim | Test or evidence | Required result | Boundary / exclusions |
| --- | --- | --- | --- |
| Preview-first guard | CLI/unit test invoking `search` without `--execute` | `status=preview`, `reason_code=preview_only`, `provider_call_count=0` | Does not verify real host daemon formatting |
| Fail-closed scope & handle check | Negative tests with cross-goal `todo_id`, missing scope, and path/secret-shaped `session_ref` / `binding_ref` | `status=scope_rejected` with exact `RetrievalReasonCode`, zero provider calls | Scope membership comes from LoopX/unit registry fixtures |
| Explicit `locate` uncertainty | Negative tests with `multiple_bindings`, missing, or unreadable targets | Exact typed uncertainty (`multiple_bindings` / `target_not_found` / `target_unreadable`), no timestamp guessing | Does not prove host liveness across unintegrated hosts |
| Cross-generation work-binding continuity | Worker restarts from `session_generation=1` (`request_revision=1`, `turn_01`, `att_01`) to `session_generation=2` (`att_02`); caller executes the documented CLI chain (`locate --execute` -> `timeline` / `search` / paginated `read-slice --binding-ref <gen1-binding-ref> --execute`) and checks `receipt.target_refs` | `locate` emits distinct `binding_ref` values preserving `request_revision`/`turn_id`/`attempt_id`/`session_generation`; follow-up CLI reads via `--binding-ref` stay pinned to generation 1; cross-generation cursor or binding mismatch fails closed (`cross_scope_mismatch`); missing legacy lineage degrades to `coverage_state=partial` | Relies on host/Core binding owners recording attempt/generation metadata |
| Fail-open provider outage | Simulated provider timeout / unavailable error | `status=degraded` or `provider_unavailable`, explicit `coverage_state`, `spends_quota=false`, no user gate | Does not measure production tail latency |
| Redaction & budget caps | Mutation/negative tests with oversized payloads, secrets, and absolute paths | Output capped at `max_chars`, sensitive tokens redacted, `redaction_categories` populated, receipt clean | Regex/structured redaction depends on provider honoring raw boundary |
| Non-authoritative advisory guard | Integration test checking `replaces_independent_validator=false` and M7 settlement | Retrieval never satisfies Turn validation or Todo completion | Measured cost/benefit uplift requires §11 M2 qualification |
| RFC governance & public boundary | `python3 scripts/generate_rfc_status_index.py --check`, `python3 scripts/check_rfc_bilingual.py`, `python3 -m loopx.cli check`, `python3 examples/docs-governance-smoke.py` | All checks exit `0`, public boundary scan clean | Verifies RFC docs/metadata only |

## 10. Operational contract

- **Bounded input scan & output budgets:** Retrieval must never scan full raw event history on warm queries or inject unbounded full-message hits (empirical session-recall evaluations such as Obelisk `#39`/`#46` show 25–51k-char full-message search responses degrade retry accuracy to a no-memory baseline). Providers must push `after_seq` watermarks and per-call event budgets down to storage, filter indexed candidates before materializing records, surface `coverage_state=partial` with continuation hints when input scan caps are hit, exclude oversized raw dumps / collapse retry storms, and enforce tight output caps (e.g., ~420 chars/hit, ~3.4k chars/search, 2k default / 8k max `read_slice`).
- **Default-off storage hygiene:** Disabled providers must not create derived index tables, mutate existing host/Workbench SQLite schemas, or inject prompt hints until explicitly opted in.
- **Explicit coverage degradation & uptake measurement:** Stale indexes, unindexed backlogs, or missing lineage fields surface `coverage_state=partial`, `stale_index`, or `unauthorized_source` rather than pretending `no_matches` means no work occurred. Milestone M2 evaluations must track caller **uptake rate** alongside dead-end repetition and token/call cost.
- **Read-only diagnostics:** Future Milestone M1 providers must expose a side-effect-free `doctor` check verifying provider reachability and scope enforcement without modifying sessions or spending quota.

### Workbench manual retrieval candidate

The daemon's built-in `workbench-session-store` serves Controller → Worker and Agent Handoff. Set `LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` on the daemon and restart it. Set it to `0` and restart to disable. With the variable absent, the hub preference applies and defaults off. In an authorized Goal main conversation, run the following commands, substituting the returned references.

```sh
loopx-context session locate --scope workers
loopx-context session locate --scope workers --execute
loopx-context session timeline --binding-ref "$BINDING_REF" --execute
loopx-context session search --binding-ref "$BINDING_REF" --exit-code 1 --execute
loopx-context session read-slice --binding-ref "$BINDING_REF" --event-ref "$EVENT_REF" --offset 0 --max-chars 64 --execute
```

- For a handoff use `--scope handover` on every call. Recheck authorization and the snapshot ceiling on each read. The native `session REF operation` route retains its own credentials. Never retry a denied call on the other route.
- Each timeline row and search hit carries its own target, session and event references. Use the row’s `binding_ref` when present, otherwise its `session_ref`, together with its `event_ref`. Exit-only searches can link directly to a tool. Combined filters apply to the whole turn and may match different tools, so expand the turn to verify the relationship. A zero-result `budget_truncated` receipt is inconclusive. Narrow the scope or resume indexing before concluding that evidence is absent. A tool reference returns only that tool, even when several exits occur in one turn. An unknown tool yields no content. If `read-slice` returns `partial` and `budget_truncated` without a slice, repeat the same authorized request at the same offset to finish scanning. Continue with the returned `next_offset` until null, keeping the reference fixed. For an oversized fixed turn, a partial slice reports the retained prefix length in `total_chars`. When `next_offset` is null but `truncated` is true, narrow to a tool reference to read omitted output. A positive page budget is only capped from above. Restart live reads if the underlying output changes.
- A successful rerun is advisory evidence. Revalidate against the current revision before closing a failure. An active retry, unrelated success or missing numeric exit cannot establish a successful rerun.
- Enabled Workbench dispatches, supervised retries and rework record an opaque binding at launch. The dispatch task is the request. A digest of the task criteria and submitted prompt identifies its revision. The session generation identifies the observed host session at admission, or a fresh launch epoch when no native ID exists. Each admission receives its own attempt ID. These are Workbench identities. They do not certify an external Core attempt or later native resumption.
- Use the selected `binding_ref` from `locate` for every page. A unique `session_ref` plus `session_generation` can also select an attempt. Disambiguate with `--attempt-id` when a generation has multiple attempts. An ambiguous thread read returns `multiple_bindings`. Narrow a truncated discovery with a target or `--request-id`. Mismatched selectors, Goal lifetime changes and out-of-snapshot bindings must fail before reading content.
- The admission table stores identifiers, digests and model metadata locally, with cascading deletion alongside the task or thread. Retrieval never backfills prior launches. Unverified historical threads retain `partial` coverage. Disabling retrieval leaves prior local records in place. Automatic retrieval remains off pending independent evaluation.

#### Same-Goal peer lookup

In Workbench, attach the source conversation as a reference to the receiving Goal conversation. With retrieval enabled, use `loopx-context session locate --scope peers --execute` there. Continue with `session search --scope peers --session-ref "$SESSION_REF" --query TEXT --execute`, keeping the peer scope and any selected binding on every page. A grant in the other direction is independent. No leader or Team collaboration toggle is required.

Both conversations must have a current Workbench or Core binding to the same Goal and nonempty instance ID. The Goal socket authenticates the reader. Only directly referenced sources are eligible, with the existing snapshot ceiling or live pointer semantics. No implicit access to siblings, ancestors, forks, or unrelated workers. A changed lifetime invalidates a prior peer lookup. A quoted message alone grants no thread access.

#### Query costs and coverage

Keep incremental structured indexing for repeated cross-turn queries. Filter authorized summaries by literal terms before limiting candidates. Workbench maintains no separate character postings. Words such as “passed” in assistant prose confer no ranking bonus. A short completed turn beyond the current scan window can be read directly by sequence without advancing the historical watermark. Stream replacements and long turns retain bounded incremental replay. A partial miss does not prove absence.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| M0 | `loopx/capabilities/worker_session_retrieval/` contract module, closed enums, `worker_session_scope_v0` validator, budget/redaction guards, `SessionRetrievalProvider` SPI, deterministic fixture provider, preview-first CLI, catalog entry (default-off) | This RFC accepted; §12 open decisions 1 and 3 resolved | All §9 deterministic conformance and negative tests + thin public smoke pass; `loopx check` clean | Revert additive module and catalog entry; zero state migration |
| M1 | First real local provider profile (Workbench daemon SQLite/FTS adapter or host session adapter) behind explicit opt-in + read-only `doctor` | M0 green; §12 decision 2 resolved | Integration and live-vs-historical coverage tests pass; latency and scan budgets measured | Disable opt-in provider config; zero effect on baseline mailbox/Turn |
| M2 | Optional controller/steward advisory wiring (surfacing `session_ref` discovery hints and retrieval guidance) | M1 green; explicit behavior-change disclosure | End-to-end controller–worker cost/outcome qualification per [`controller-executor-unified-contract-v0.md`](controller-executor-unified-contract-v0.md) §11 | Remove optional prompt/projection hint |

## 12. Open decisions

1. **Capability placement and naming (Resolved for M0 — Option a):** Register as a top-level `worker-session-retrieval` capability under [`loopx/capabilities/worker_session_retrieval/`](../../../loopx/capabilities/worker_session_retrieval/README.md) (`default_enabled=false`) to stay caller-agnostic across controllers, coordinators, supervisors, and operators while keeping `agent-turn-recall` dedicated to same-agent Turn admission.
   - **Decision owner:** Capability & collaboration maintainers.
   - **Options:** (a) New `worker-session-retrieval` capability (adopted in M0); (b) Sub-command/surface under `agent-turn-recall`; (c) Sub-surface under `manager_context`.
   - **Resolution:** Option (a) adopted in Milestone M0.
2. **First real provider packaging (Open before M1):** Should the first real provider live inside `apps/workbench` daemon adapter + bundled LoopX client bridge, or as an independently installable package under `packages/`?
   - **Decision owner:** Workbench & extension maintainers.
   - **Options:** (a) Bundled local adapter + extension profile; (b) Standalone `packages/` extension only.
   - **Evidence needed:** Dependency/packaging review against [`extensions.md`](../../reference/extensions.md); required before **M1**.
3. **Shared opaque `session_ref` locator contract (Resolved for M0 — Option a):** Standardize one shared opaque `session_ref` / `binding_ref` validation helper (`validate_session_ref`, `validate_binding_ref` in `loopx/capabilities/worker_session_retrieval/handles.py`) so callers pass opaque mailbox and runtime-projection handles directly without per-host path translation while rejecting file paths, URLs, traversal segments, whitespace/control characters, and credential shapes fail-closed.
   - **Decision owner:** Collaboration mailbox & session-runtime owners.
   - **Options:** (a) Shared normalized `session_ref` handle across mailbox and projections (adopted in M0); (b) Provider-specific translation map at `locate` time.
   - **Resolution:** Option (a) adopted in Milestone M0.
4. **Read-audit event emission (Resolved for M0 — Option a):** Keep `--execute` retrieval strictly transient in M0, returning `worker_session_retrieval_receipt_v0` to the caller with `writes_loopx_state=false` and `spends_quota=false`; any optional content-free audit event remains deferred to M1 trajectory-hygiene evaluation.
   - **Decision owner:** Control-plane & trajectory-hygiene owners.
   - **Options:** (a) Transient receipt by default, optional audit event only when requested (adopted in M0); (b) Always append `session_retrieval_read`.
   - **Resolution:** Option (a) adopted in Milestone M0.

---

## Appendix A: Execution ledger (non-normative)

Milestone M0 delivered the default-off `worker-session-retrieval` capability contract, scope/handle/cursor guards, budget/redaction guards, `SessionRetrievalProvider` SPI, deterministic fixture provider, and preview-first CLI; M1–M2 remain unimplemented. Future dated checkpoints will live in [`ledger/README.md`](ledger/README.md).

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Normative sections changed |
| --- | --- | --- | --- | --- |
| 2026-12-17 | Resolve §12 M0 choices as (1a) top-level `worker-session-retrieval` capability, (3a) standardized opaque `session_ref` / `binding_ref` validator, and (4a) transient `worker_session_retrieval_receipt_v0` default. | Capability & collaboration maintainers | 1b/1c, 3b, 4b | §1, §11 (M0), §12 |

## Appendix C: Evidence registry

| Evidence id | Claim | Baseline / environment | Artifact or command | Result | Privacy / validity boundary |
| --- | --- | --- | --- | --- | --- |
| — | No implementation evidence recorded yet (`Proposal`). | `195b69f19` | — | — | — |

## Appendix D: Rejected or superseded alternatives

- **Overloading `evidence-log` (`agent_scoped_evidence_ledger_v0`):** Rejected because `evidence-log` guarantees `other_agent_event_stream_expanded=false` and is scoped solely to Core's public-safe rollout/run-history ledger. Reopening would require changing Core ledger privacy guarantees.
- **Requiring `fork session` for worker inspection:** Rejected for read-only diagnostics because COW workspace isolation, branch leases, and settlement reconciliation add disproportionate operational complexity when callers only need bounded readbacks.

## Appendix E: Incident and review lessons

Not applicable: initial proposal on `195b69f19`.
