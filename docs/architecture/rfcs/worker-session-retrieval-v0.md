# RFC: Provider-Neutral Worker Session Retrieval (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Partial (opt-in Workbench manual slice `#10814`, decoupled `promptMode` and `--todo-id` / `--event-kind` selectors `#11513`, and CLI hardening `f1d3985a4b` shipped; promoting `promptMode` beyond `off` and external providers deferred)
- **Authors / owners:** LoopX maintainers; collaboration and capability owners
- **Created:** 2026-12-10
- **Last normative revision:** 2026-12-24
- **Implementation baseline:** `fe528b4beb`
- **Related contracts:** [Router–Controller–Worker contract](controller-executor-unified-contract-v0.md#worker-session-discovery), [Monorepo distribution split](monorepo-distribution-split-v0.md), [Obelisk session evidence provider](obelisk-session-evidence-provider-v0.md), [Turn memory](../../../loopx/capabilities/turn_memory/README.md), [SQLite collaboration mailbox](sqlite-collaboration-mailbox-v0.md), [Steward unified entry](steward-unified-entry-v0.md), [Session runtime projection](../../reference/protocols/session-runtime-loopx-projection-v0.md)
- **Language mirror:** [中文版](worker-session-retrieval-v0.zh-CN.md)

## Document map and maintenance contract

- Sections 1–10 are the normative design and acceptance contract.
- Section 11 is the normative delivery plan.
- Section 12 contains narrowed open decisions; proposed answers are not approval.
- Appendices A–E contain the non-normative execution ledger, decision log, evidence registry, rejected alternatives, and review lessons.

This RFC defines the read-only, default-off **session retrieval** contract (`worker-session-retrieval`) satisfying [Router–Controller–Worker §worker-session-discovery](controller-executor-unified-contract-v0.md#worker-session-discovery) across dispatched worker inspection, Agent Handoff continuation, and same-Goal peer lookup. On `main` (`fe528b4beb`), the opt-in TypeScript Workbench slice (`#10814`), decoupled `promptMode` (`off | gated | passive`, default `off`) with `--todo-id` / multi-value `--event-kind` selectors (`#11513`), and `loopx-context` remote CLI hardening (`f1d3985a4b`) are shipped behind `LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` / Hub preference (`default: off`); per [`monorepo-distribution-split-v0.md`](monorepo-distribution-split-v0.md), `v0` adds **no** new built-in Python Core capability module or top-level `loopx` CLI verb. The English and Chinese documents are semantic mirrors.

---

## 1. Decision summary

1. **Scope `worker-session-retrieval` `v0` to a caller-neutral, read-only, default-off contract owned in TypeScript by Workbench (`workbench-session-store`).** Authorized callers—a Goal/Steward main conversation inspecting dispatched `workers`, a successor reading `handover` history, or a same-Goal `peers` reader holding an explicit conversation grant—locate and pull bounded, redacted slices using opaque handles (`binding_ref`, `session_ref`, `request_id`, `todo_id`).
2. **Pair bounded pull with compact push surfaces without requiring a Team Leader.** Compact Goal/Todo projections, collaboration mailboxes (`sqlite-collaboration-mailbox-v0.md`), and handoff summaries remain the low-noise push path; `worker-session-retrieval` supplies on-demand diagnostic pull across `workers`, `handover`, and same-Goal `peers` without `fork session` workspace isolation or a Workbench Team Lead hierarchy.
3. **Respect `loopx-core` subtraction boundaries and preserve existing owners.** Under [`monorepo-distribution-split-v0.md`](monorepo-distribution-split-v0.md), `v0` does not add a built-in Python capability under `loopx/capabilities/` or a new top-level `loopx` CLI verb. [`turn-memory`](../../../loopx/capabilities/turn_memory/README.md) (`#10828`), `agent-turn-recall`, and [`obelisk-session-evidence-provider-v0.md`](obelisk-session-evidence-provider-v0.md) (`packages/loopx-obelisk` under `decision-context`) retain same-agent Turn/Replan recall; `evidence-log` keeps `other_agent_event_stream_expanded=false`; `loop_turn_loop_disposition_v0` stays pure with zero I/O; Core Goal/Todo/quota/M7 settlement remain sole transition authority.
4. **Enforce strict safety, decoupled prompt admission, and advisory boundaries.** Every read requires explicit scope binding, `locate`-before-read uncertainty reporting, closed typed enums, character/item caps, and structured redaction. Enabling the retrieval backend must stay separable from standing or situation-gated prompt injection (`M2`), and retrieved content is strictly `advisory_only=true` (never granting resume, steer, interrupt, write, takeover, or independent-validator authority).

## 2. Problem and motivation

Asynchronous multi-agent execution, worker dispatch, and cross-session handoffs separate **compact state** from **raw execution transcripts**:

- A dispatched worker or predecessor session finishes a round, pauses, or hands off with only a compact task summary or Todo state, keeping active contexts small.
- When a Goal main conversation, successor session, or authorized same-Goal peer needs to verify which command exited non-zero, rule out already-falsified dead ends, or audit a claimed rerun without waking or forking the target session, a one-line status is insufficient.

Three common workarounds fail in practice:

1. **Injecting raw session transcripts** breaks token budgets, degrades retry accuracy (as seen in `25–51k`-char full-message dumps), couples callers to host log formats, and leaks credentials, local paths, or internal reasoning (`reasoning.delta`).
2. **Forking the target session (`fork`)** introduces unnecessary copy-on-write workspace isolation, lease contention, and settlement overhead when read-only inspection is needed.
3. **Overloading `turn-memory` / `agent-turn-recall` or `evidence-log`** conflates same-agent Turn-admission recall or Core public-safe settlement ledgers with interactive cross-session diagnostic reads.

### Invariants

1. **Locate before reading with explicit uncertainty:** Callers resolve verified bindings, source class, coverage, and continuation anchors before reading bodies; `multiple_bindings`, missing targets, or unreadable sources return typed uncertainty rather than guessing by name or timestamp.
2. **Strict unit, Goal, and audience isolation:** Every query is fenced to the caller's authorized `(goal_id / unit_scope_id, caller_agent_id, scope route, target selector)` boundary. Internal reasoning deltas, unrelated Goals/lifetimes, and ungranted conversations remain inaccessible.
3. **Separate live host observations from indexed summaries:** Open in-flight turns surface as `live_host_observation`; incrementally reduced completed turns surface as `local_indexed_history` (or `external_historical_recall` for future out-of-process providers) and never block active work when partial or unavailable.
4. **Retrieved content is strictly advisory:** Retrieval grants no resume, steer, interrupt, write, takeover, claim, gate, or independent-validator authority.
5. **Zero raw session persistence into LoopX state or public artifacts:** Raw transcripts, raw tool outputs, credentials, and local filesystem paths are never written to LoopX canonical state, rollout event logs, or public receipts/fixtures.

## 3. Scope and non-goals

### In scope (`v0`)

- Typed scope binding (`worker_session_scope_v0`), closed operation/event/coverage/status/reason/redaction enums, read-only `SessionRetrievalProvider` SPI, and dual-surface outputs (`worker_session_retrieval_context_v0` vs. `worker_session_retrieval_receipt_v0`).
- Opt-in Workbench TypeScript implementation (`WorkbenchSessionRetrievalProvider` in `apps/workbench/packages/daemon/src/worker-session-retrieval.ts`) and preview-first `loopx-context session` CLI across `workers`, `handover`, and same-Goal `peers`.
- Explicit decoupling between backend provider readiness and prompt-trigger policy (`off | gated | passive`) for paired evaluation.

### Non-goals (`v0`)

- Adding a new built-in Python capability under `loopx/capabilities/`, registering a new top-level `loopx` CLI verb in `loopx-core`, or adding I/O to `loop_turn_loop_disposition_v0`.
- Replacing [`turn-memory`](../../../loopx/capabilities/turn_memory/README.md), `agent-turn-recall`, or [`packages/loopx-obelisk`](../../../packages/loopx-obelisk/README.md) (`decision-context` single-task recall).
- Parsing external third-party native JSONL logs (Claude Code, Codex, Kimi, Pi, Antigravity) inside `WorkbenchSessionRetrievalProvider`, reading external `.obelisk` SQLite files, or vendoring AGPL-3.0 code. Cross-host native log adapters outside Workbench are deferred to optional out-of-process `packages/` providers after `v0` benchmark qualification.
- Requiring a Workbench Team Lead (`coordination.ts`) or enabling unauthenticated / cross-Goal transcript search.
- Session `fork`, live message `inject`, `interrupt`, or `takeover`.

## 4. Current-system contract

Audited against `main` baseline `fe528b4beb`:

| Surface / Contract | Authoritative owner / location | Current baseline behavior on `fe528b4beb` |
| --- | --- | --- |
| Worker-session discovery requirement | [`controller-executor-unified-contract-v0.md#worker-session-discovery`](controller-executor-unified-contract-v0.md#worker-session-discovery) | Accepted contract requiring locate-before-read, scoped inspection, and live-vs-historical separation. |
| Workbench opt-in session retrieval (`#10814`, `#11513`, `f1d3985a4b`) | [`worker-session-retrieval.ts`](../../../apps/workbench/packages/daemon/src/worker-session-retrieval.ts) · [`loopx-context`](../../../apps/workbench/packages/daemon/bin/loopx-context) | Default-off (`LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` or Hub setting); exposes preview-first `locate` / `timeline` / `search` / `read-slice` across `--scope workers`, `handover`, and same-Goal `peers` without creating derived tables while disabled. Tables created by an earlier execution remain on disk. `#11513` decoupled `promptMode` (`off \| gated \| passive`, default `off`) from backend enablement and added `--todo-id` binding plus multi-value `--event-kind` CLI parity; `f1d3985a4b` hardened `loopx-context` remote CLI parsing, coercions, and live revocation. |
| Workbench raw thread history & handover | [`context-references.ts`](../../../apps/workbench/packages/daemon/src/context-references.ts) · `loopx-context history` / `handover` | Thread/snapshot pagination bound to handover chains and human-attached conversation references (`#10990`). |
| Turn memory & Replan cold-path recall | [`turn-memory`](../../../loopx/capabilities/turn_memory/README.md) (`#10828`) · [`packages/loopx-capability-agent-turn-recall`](../../../packages/loopx-capability-agent-turn-recall/README.md) · [`packages/loopx-obelisk`](../../../packages/loopx-obelisk/README.md) | Opt-in out-of-process `turn_memory_provider_v1` (e.g., OpenViking) and `decision-context` single-task Obelisk CLI recall (`host-session:codex:<thread-id>`); scoped to same-agent Turn/Replan context rather than four-step cross-session worker/peer inspection. |
| Core distribution & subtraction boundary | [`monorepo-distribution-split-v0.md`](monorepo-distribution-split-v0.md) | Freezes `loopx-core` expansion; optional capabilities live in `packages/` or TypeScript runtime owners rather than new Python Core modules. |
| Core event & run-history ledger | [`agent-scoped-evidence-ledger-v0.md`](../../reference/protocols/agent-scoped-evidence-ledger-v0.md) | `evidence-log` reads Core rollout/run-history ledgers with `other_agent_event_stream_expanded=false` and zero host-session access. |

## 5. Architecture and wire contract

### Ownership and authority

```mermaid
flowchart LR
    C["Authorized Caller<br/>(Goal Main / Steward / Handover Successor / Same-Goal Peer)"] -->|"1. Read compact state or grant<br/>(Goal state / task list / handover / attached ref)"| P["Scoped Target Handles<br/>(unit_scope_id, goal_id, binding_ref, session_ref, request_id)"]
    C -->|"2. Preview or --execute<br/>(loopx-context session locate|timeline|search|read-slice)"| CAP["WorkerSessionRetrieval Policy Layer<br/>(scope guard, closed enums, caps, redaction, receipt)"]
    CAP -->|"3. Scoped read-only query"| PROV["SessionRetrievalProvider<br/>(workbench-session-store; future out-of-process adapters)"]
    PROV -->|"4. Source-tagged bounded items"| CAP
    CAP -->|"5a. Transient redacted context (advisory_only=true)"| C
    CAP -->|"5b. Public-safe receipt (refs, coverage, counts only)"| R["Public-Safe Receipt"]
    C -->|"6. Independent Core operations & validation"| K["LoopX Kernel<br/>(todos, leases, gates, quota, M7 settlement)"]
```

| Layer | Owns | Must not own |
| --- | --- | --- |
| Authorized Caller | Deciding when pull is needed, issuing scoped queries, and using transient slices for current-turn reasoning | Treating retrieved text as validator/gate proof or persisting raw snippets into LoopX state |
| `WorkerSessionRetrieval` Policy Layer | `worker_session_scope_v0` validation, closed enums, output caps, structured redaction, preview-first gating, public-safe receipt | Canonical Todo/quota/mailbox authority or state mutations |
| `SessionRetrievalProvider` | Resolving authorized threads/bindings and incrementally reduced summaries within declared scope and scan budget | Widening LoopX permissions, hiding partial coverage, or mutating target sessions |
| LoopX Kernel | Goal/todo/claim/lease/gate/quota state, independent validation, and durable settlement receipts | Parsing host session logs or hosting derived transcript index tables |

### State model and schema

#### 1. Scope and work-attempt binding (`worker_session_scope_v0`)

Every request binds to one active unit or Goal lifetime (`unit_scope_id`, plus `goal_id` when Goal-bound) and an authenticated `caller_agent_id`, reusing existing dispatch, handover, or reference-grant owners:

- **Scope selectors (`scope`)**: `unit_scope_id` (required, e.g., `goal:<goal_id>:<thread_id>` or `handover:<thread_id>`), optional `goal_id`, `caller_agent_id` (required), and optional target selectors (`target_agent_id`, `request_id`, `todo_id`, `session_ref`).
- **Verified dispatch lineage (`work_binding` / `DispatchBinding`)**: `binding_ref` (`bind_<uuid>`), `session_generation` (opaque SHA-256 digest of observed host session epoch at launch), `request_id`, `request_revision` (opaque digest of task criteria and prompt), `turn_id`, `attempt_id`, `observed_at`, `workspace_ref` (opaque cwd digest), and `provider_model`.

Binding continuity and fail-closed validation (`status=scope_rejected`):

1. `locate` resolves authorized targets and returns candidate descriptors carrying `session_ref` (`sess_<digest>`) and, when launched via enabled Workbench dispatch/retry/rework, verified `DispatchBinding` fields (`binding_ref`, `session_generation`, `request_revision`, `turn_id`, `attempt_id`).
2. Follow-up `timeline`, `search`, and `read_slice` calls pin to a verified `binding_ref` (or unique `session_ref` + `session_generation`, disambiguated by `--attempt-id` when needed) and echo the verified `work_binding` in both `context` and `receipt.target_refs`. Unverified pre-existing threads omit unrecorded lineage fields rather than guessing and report `coverage_state=partial`.
3. Missing scope/malformed filter inputs fail closed with `missing_scope`; cross-Goal, cross-lifetime, or cross-binding mismatches (including an `event_ref` outside the pinned `binding_ref`'s `turn_id`) fail closed with `cross_scope_mismatch`; path-shaped or credential-shaped `session_ref` / `binding_ref` values fail closed with `invalid_session_ref`.

#### 2. Closed typed enums

- `SessionRetrievalOperation`: `locate | timeline | search | read_slice`
- `SessionEventKind`: `assistant_summary | tool_call | tool_error | state_handoff | status_note`
- `SessionSourceClass`: `live_host_observation | local_indexed_history | external_historical_recall`
- `CoverageState`: `complete | partial | stale_index | provider_unavailable | unauthorized_source`
- `RetrievalStatus`: `preview | completed | empty | degraded | scope_rejected | provider_unavailable`
- `RetrievalReasonCode`: `ok | preview_only | missing_scope | cross_scope_mismatch | invalid_session_ref | multiple_bindings | target_not_found | target_unreadable | provider_not_configured | provider_timeout | provider_error | budget_truncated | no_matches`
- `RedactionCategory`: `credential_secret | absolute_path | raw_env_value | oversized_payload`

#### 3. Progressive read-only operations

| Operation | Purpose | Key inputs | Bounded output shape |
| --- | --- | --- | --- |
| `locate` | Discover authorized bindings, opaque `session_ref` / `binding_ref`, liveness, and coverage before reading content | `--scope workers\|peers\|handover` + optional target / `--request-id` / `--session-ref` / `--binding-ref` | `bindings[]` (`binding_ref`, `session_ref`, `target_agent_id`, `target_name`, `role`, `source_class`, `host_observed_state`, `coverage_state`, `latest_turn_id`, `last_error_ref`, `touched_files`, lineage fields, optional `uncertainty_reason`) |
| `timeline` | Inspect compact turn skeleton before pulling detail | Pinned `--binding-ref` (or `--session-ref`) + `--limit` (default `20`, max `50`) | Echoed `work_binding` + `timeline[]` (`turn_index`, `turn_id`, `event_ref`, `event_kind`, `status`, `source_class`, `compact_summary`, `touched_files`, `has_error`) |
| `search` | Find tool failures, exit codes, touched files, or literal terms with retry-storm collapse | Pinned `--binding-ref` / `--session-ref` + `--query` and/or facets (`--file`, `--tool`, `--exit-code`, `--event-kind`) + `--limit` (default `5`, max `10`) | Echoed `work_binding` + `hits[]` (`binding_ref`, `session_ref`, `event_ref`, `turn_index`, `turn_id`, `event_kind`, `source_class`, `snippet` `<= 420` chars, `score_bucket`, `truncated`, optional `repeat_count`, `superseded_by_turn`; total `<= 3,400` chars) |
| `read_slice` | Expand a redacted window around a matched turn or single tool event and page deterministically | Pinned `--binding-ref` / `--session-ref` + `--event-ref` + `--offset` + `--max-chars` (default `2,000`, hard cap `8,000`) | Echoed `work_binding` + `slice` (`event_ref`, `turn_id`, `session_ref`, `source_class`, `offset`, `next_offset`, `total_chars`, `truncated`, `entries[]`) |

#### 4. Dual-surface output contract

The default response is `{ context, receipt }`. For a completed worker or peer search, `--compact` projects advisory hits with their full `session_ref` and `event_ref` and exposes both receipt flags at the top level. Empty, degraded and rejected searches retain the full response.

1. **Transient private context (`worker_session_retrieval_context_v0`)** — returned only to the authorized caller for current-turn reasoning, never persisted to LoopX state:

```json
{
  "schema_version": "worker_session_retrieval_context_v0",
  "advisory_only": true,
  "grants_new_action_authority": false,
  "replaces_independent_validator": false,
  "operation": "search",
  "source_class": "local_indexed_history",
  "coverage_state": "complete",
  "scope": {
    "unit_scope_id": "goal:example-goal:thread_main",
    "goal_id": "example-goal",
    "caller_agent_id": "thread_main",
    "target_agent_id": "thread_worker"
  },
  "work_binding": {
    "target_agent_id": "thread_worker",
    "session_ref": "sess_9f2a4c1e8b7d",
    "binding_ref": "bind_4c1e9f2a-0000-4000-8000-000000000001",
    "session_generation": "a8c1...e412",
    "request_id": "task_07",
    "request_revision": "d3f9...10ab",
    "turn_id": "turn_04",
    "attempt_id": "att_02"
  },
  "hits": [
    {
      "target_agent_id": "thread_worker",
      "session_ref": "sess_9f2a4c1e8b7d",
      "binding_ref": "bind_4c1e9f2a-0000-4000-8000-000000000001",
      "event_ref": "turn_04:tool:call_2",
      "turn_index": 4,
      "turn_id": "turn_04",
      "event_kind": "tool_error",
      "source_class": "local_indexed_history",
      "snippet": "Validation command exited with code 2 while parsing fixture header.",
      "score_bucket": "high",
      "truncated": false
    }
  ]
}
```

2. **Public-safe receipt (`worker_session_retrieval_receipt_v0`)** — safe for telemetry and tests without exposing session text:

```json
{
  "schema_version": "worker_session_retrieval_receipt_v0",
  "ok": true,
  "status": "completed",
  "reason_code": "ok",
  "operation": "search",
  "provider_id": "workbench-session-store",
  "source_class": "local_indexed_history",
  "coverage_state": "complete",
  "unit_scope_id": "goal:example-goal:thread_main",
  "goal_id": "example-goal",
  "caller_agent_id": "thread_main",
  "target_refs": {
    "target_agent_id": "thread_worker",
    "session_ref": "sess_9f2a4c1e8b7d",
    "binding_ref": "bind_4c1e9f2a-0000-4000-8000-000000000001",
    "session_generation": "a8c1...e412",
    "request_id": "task_07",
    "request_revision": "d3f9...10ab",
    "turn_id": "turn_04",
    "attempt_id": "att_02"
  },
  "result_count": 1,
  "truncated": false,
  "index_truncated": false,
  "page_truncated": false,
  "redaction_categories": [],
  "provider_call_count": 1,
  "latency_ms": 4,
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

The receipt separates two independent budgets. Both can apply to one read.

- `index_truncated` signals a backlog, a candidate scan limit, unfinished slice replay or a bounded source prefix. A page with `next_offset=null` can still have incomplete source coverage.
- `page_truncated` signals omitted bindings or matching rows due to count or character limits, or a slice with a continuation offset. The legacy `truncated` combines both flags except on `locate`, where it still describes only the binding list.
- `hits[].truncated` stays specific to the clipped snippet. Consider a scoped `read-slice` when a relevant snippet was clipped. Neither receipt flag alone implies text loss in that hit. Missing lineage can cause partial coverage with both flags false.

### Command lifecycle and provider boundary

| Aspect | Enforcement class | Machine rule / field | Outcome when triggered or ignored |
| --- | --- | --- | --- |
| Preview vs. live read | **Machine-enforced** | `--execute` required for provider read | When enabled, non-`--execute` calls return `status=preview`, `reason_code=preview_only`, `provider_call_count=0`; when disabled, non-`--execute` calls return `status=preview`, `reason_code=provider_not_configured`, `provider_call_count=0` (and disabled `--execute` returns `status=provider_unavailable`, `reason_code=provider_not_configured`, `provider_call_count=0`) |
| Scope, socket & handle check | **Machine-enforced** | Socket credential + `worker_session_scope_v0` validator | Fails closed (`status=scope_rejected` or HTTP `403`) before any provider read |
| Ambiguous or missing target | **Machine-enforced** | Cardinality / readability check | Returns `multiple_bindings`, `target_not_found`, or `target_unreadable` without guessing |
| Budget & redaction | **Machine-enforced** | `<= 420` chars/hit, `<= 3.4k` chars/search, `<= 8k` `read_slice`, structured redaction | Deterministic truncation + `redaction_categories[]` populated |
| Zero mutation / spend | **Machine-enforced** | `writes_loopx_state=false`, `spends_quota=false` | Never modifies todos, leases, gates, mailboxes, or quota |
| Advisory boundary | **Advisory only** | `advisory_only=true`, `replaces_independent_validator=false` | Never satisfies Turn verification or Todo settlement |

Provider profiles (at most one historical provider active per `(scope, source_class)` route):

1. **Workbench daemon SQLite profile (`workbench-session-store`, shipped in `#10814`)**: incrementally reduces Workbench `events` into watermarked turn summaries (`_watermarks` + `_turns`) plus live open-turn hot-tail folding (`openTools[]` tracked by `toolId`, structured numeric `exitCode` preferred over stdout text heuristics, literal term + facet filtering without a separate character inverted-index table). Zero derived tables are created on a fresh database while disabled; disabling after an earlier `--execute` stops new reads, writes, and table creation while retaining existing tables.
2. **Deferred out-of-process external / host-native profiles (`packages/`, out of `v0` runtime scope)**: cross-host native CLI session adapters (e.g., for external attached sessions or [`packages/loopx-obelisk`](../../../packages/loopx-obelisk/README.md)) remain out-of-process behind the same JSON schema caps and license boundaries, deferred until `v0` paired evaluation demonstrates net value.

## 6. Alternatives and design choices

| Option | Assessment against invariants | Disposition |
| --- | --- | --- |
| **A. Workbench TypeScript `worker-session-retrieval` + SPI (`v0`)** | Delivers `workers`, `handover`, and same-Goal `peers` inspection where Workbench already owns thread events and sockets, while honoring `monorepo-distribution-split-v0` (zero new Python Core modules). | **Adopted for `v0` (`#10814`)** |
| **B. New built-in Python `loopx/capabilities/worker_session_retrieval/` + top-level `loopx` CLI verb** | Collides with `monorepo-distribution-split-v0` subtraction rules by adding Python ↔ TS wrapper duplication and expanding `loopx-core`. | **Dropped from `v0`** (future non-Workbench CLI adapters belong in `packages/`) |
| **C. Overload `turn-memory` / `agent-turn-recall` or `evidence-log`** | Conflates same-agent Turn-admission recall or Core public-safe rollout ledgers (`other_agent_event_stream_expanded=false`) with interactive cross-session inspection. | **Rejected** |
| **D. Require `fork session` for read-only inspection** | Introduces COW workspace, lease, and settlement overhead when bounded read-only slices suffice. | **Rejected for inspection** |

## 7. Safety, privacy, and compatibility

- **Default-off parity & decoupled prompt hygiene:** When disabled or called without `--execute`, `provider_call_count=0` and zero derived SQLite tables are created on a fresh database; re-disabling after a prior execution performs no new reads, writes, or table creation (without dropping already-created tables). Backend provider enablement must also be decoupled from standing prompt injection so normal Goal turns preserve KV-cache prefix parity when prompt hints are set to `off` or `gated`.
- **Audience & lifetime isolation:** Readers never inherit cross-Goal, sibling, fork, or archive access merely from a role name or quoted message; changing a Goal lifetime invalidates prior peer/dispatch lookups.
- **Fail-closed vs. fail-open split:** Scope, credential, and handle mismatches fail closed; provider unavailability or scan-budget exhaustion degrades explicitly (`provider_unavailable` or `coverage_state=partial` / `budget_truncated`) without blocking active tasks.

## 8. Migration and rollback

For daemon configuration, `LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` enables retrieval and `0` disables it, overriding the Hub setting. Restart the daemon after changing its environment. With the variable unset, the daemon reads `workerSessionRetrieval.enabled` from the Hub setting and defaults to off. Switching the effective setting to off stops retrieval and keeps any existing index tables. Core Goal/Todo state is unchanged.

For the proposed `auto_short` mode and its separate rollback, see [Workbench automatic excerpts](#workbench-automatic-excerpts). The default remains `promptMode=off`.

## 9. Validation and acceptance

| Claim | Test or evidence | Required result | Boundary / exclusions |
| --- | --- | --- | --- |
| Default-off & preview-first guard | `worker-session-retrieval.test.ts` fresh-DB disabled, enabled preview, and re-disabled rollback cases | Fresh DB disabled: `0` derived SQLite tables created, non-`--execute` preview returns `status=preview` with `reason_code=provider_not_configured` (`provider_call_count=0`), and `--execute` returns `status=provider_unavailable` with `reason_code=provider_not_configured` (`provider_call_count=0`); Enabled preview without `--execute`: `status=preview`, `reason_code=preview_only`, `provider_call_count=0`; Re-disabled after an earlier `--execute`: existing `2` derived tables remain on disk with `provider_call_count=0` and no new reads, writes, or table creation (`preview` / `provider_unavailable` with `reason_code=provider_not_configured`) | Workbench daemon scope |
| Fail-closed scope & handle check | Cross-Goal, cross-lifetime, malformed filter, and path/secret-shaped `session_ref` / `binding_ref` negative tests | `status=scope_rejected` with exact `RetrievalReasonCode`, zero content leaked | Scope membership from Workbench / LoopX bindings |
| Cross-generation binding & slice continuity | Dispatched retries/rework across `session_generation` epochs + paginated `read-slice` over fixed snapshots and oversized turns | `locate` emits distinct `binding_ref` values; follow-up `timeline` / `search` / `read-slice` stay pinned to authorized snapshot ceiling; cross-turn `event_ref` mismatch fails closed (`cross_scope_mismatch`); missing legacy lineage reports `coverage_state=partial` | Workbench dispatch lineage does not certify external Core attempts |
| Concurrent hot-tail & exit-code fidelity | Interleaved `openTools[]` lifecycle and structured `exitCode: 0` with `"Error"` stdout text | Non-terminal tools do not false-positive as `has_error`; structured exit codes override diagnostic prose heuristics | Relies on host adapter emitting tool lifecycle events |
| Redaction & advisory boundary | Oversized Tier-3 dumps, secrets, env values, and absolute paths | Output capped at `420` / `3,400` / `8,000` chars, `redaction_categories` populated, `replaces_independent_validator=false` | End-to-end prompt utility gated on [`session-retrieval-benchmark-study-v0.md`](session-retrieval-benchmark-study-v0.md) |
| RFC governance & public boundary | `python3 scripts/generate_rfc_status_index.py --check`, `python3 scripts/check_rfc_bilingual.py`, `python3 examples/docs-governance-smoke.py` | Exit `0`, bilingual mirror and public-safety checks clean | RFC docs/metadata |

## 10. Operational contract and Workbench CLI

- **Bounded incremental scan & output caps:** Warm queries must not rescan raw historical events (`syncThread` separates `scan_seq` from `indexed_seq` under a 600-event page budget so multi-page turns make forward progress without livelock, while short closed turns outside the scan window can be read directly by sequence without advancing the historical watermark). Assistant prose words such as "passed" receive no ranking boost.
- **Explicit partial-coverage signaling:** When scan budgets or oversized turn prefixes truncate coverage, receipts report `coverage_state=partial` and/or `reason_code=budget_truncated`—callers must narrow scope or continue paging rather than treating zero hits as proof of absence.

### Workbench CLI workflow (`#10814`)

Enable on the Workbench daemon with `LOOPX_WORKBENCH_SESSION_RETRIEVAL=1` (or `0` to force off; unset defers to Hub `workerSessionRetrieval.enabled`, default `false`).

```sh
# 1. Dispatched worker inspection (from an authorized Goal main conversation or Steward supervisor)
loopx-context session locate --scope workers
loopx-context session locate --scope workers --execute
loopx-context session timeline --binding-ref "$BINDING_REF" --limit 20 --execute
loopx-context session search --binding-ref "$BINDING_REF" --exit-code 1 --execute
loopx-context session read-slice --binding-ref "$BINDING_REF" --event-ref "$EVENT_REF" --offset 0 --max-chars 2000 --execute

# 2. Agent Handoff / ancestor inspection (rechecks authorization and snapshot ceiling on each read)
loopx-context session locate --scope handover --execute
loopx-context session search --scope handover --session-ref "$SESSION_REF" --query "exit code" --execute

# 3. Same-Goal peer lookup (requires human-attached conversation reference + matching Goal & non-empty instance ID; no Team Leader required)
loopx-context session locate --scope peers --execute
loopx-context session search --scope peers --session-ref "$SESSION_REF" --query "$QUERY" --execute
```

Operational rules:

- Never retry a denied call across another socket route.
- Exit-code-only searches link directly to the matching tool (`turn_id:tool:tool_id`); combined filters match at turn granularity and require expanding the turn to verify multi-tool relationships. Tool-scoped `event_ref` reads return only that tool; if `read-slice` returns `partial` + `budget_truncated` without entries, repeat at the same offset to advance bounded replay, then page with `next_offset` until `null`.
- A successful rerun observed in retrieval is advisory only; always revalidate against the current workspace revision before closing a defect or Todo.

## 11. Normative delivery plan (narrowed `v0`)

| Milestone | Shipped behavior | Status / Gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| M1 · Opt-in Workbench retrieval engine & CLI | TypeScript `worker-session-retrieval.ts`, `worker-session-bindings.ts`, `loopx-context session` (`workers`, `handover`, `peers`), default-off parity | **Implemented on `main` (`#10814`, `925eb95a1f`)** | Workbench workspace typechecks + `worker-session-retrieval.test.ts` conformance, concurrency, pagination, and scope-rejection suites green | Set `LOOPX_WORKBENCH_SESSION_RETRIEVAL=0` or disable Hub setting |
| M2 · Prompt-trigger decoupling & selector alignment (implementation) | Separate `promptMode` (`off \| gated \| passive`, default `off`) from backend `enabled` in `worker-session-retrieval.ts`, `adapters/loopx/context.ts`, and `service.ts`; wire Todo IDs into target bindings (`--todo-id`) and multi-value `--event-kind` CLI parity | **Implemented on `main` (`#11513`, `f9c9c022b1`)** | `worker-session-retrieval.test.ts` green covering prompt-mode decoupling, zero-prompt-churn parity, `--todo-id`, and multi-value `--event-kind` | Set `promptMode` / `LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT=off`; backend stays manual-only |
| M2 · Prompt-trigger promotion gate | Promoting `promptMode` beyond `off` (e.g., to `gated`) as a default or recommended mode | **No-Go (2026-12-26) / Held at `promptMode=off`** — gated on [`session-retrieval-benchmark-study-v0.md`](session-retrieval-benchmark-study-v0.md) Stage 1 two-model-family Go/No-Go sign-off | Paired `A0` vs `A1` (`T_gated` / `T_passive`) benchmark report across two independent model families with `<= 5%` sentinel overhead and clean telemetry | Revert prompt mode to `off`; backend stays manual-only |
| Post-`v0` (Deferred) | Policy-authorized unattached same-Goal Peer/Verifier lookup and out-of-process cross-host native CLI session providers under `packages/` | Deferred until `M2` paired evaluation proves net uplift | Dedicated extension/package contract + paired cross-harness handoff evaluation | Uninstall optional package / disable policy grant |

## 12. Open decisions (narrowed)

1. **Prompt trigger decoupling (`off | gated | passive`) in Workbench Goal & Handover contexts — Resolved (`#11513`, `f9c9c022b1`):** Backend enablement and `promptMode` are now orthogonal in `worker-session-retrieval.ts`, `adapters/loopx/context.ts`, and `adapters/loopx/service.ts`, defaulting to `off` (manual/CLI-only) so routine turns keep byte-identical prefixes. Promoting `promptMode` beyond `off` remains gated on Stage 1 two-model-family qualification.
2. **Same-Goal peer authorization in unattended / verifier loops (Post-`v0`):** `v0` requires an explicit human-attached conversation reference for `--scope peers`. Whether unattended same-Goal peers or asynchronous verifier sessions may resolve bindings directly from Core Todo handoff / request lineage without UI attachment is deferred until `M2` evaluation completes.

---

## Appendix A: Execution ledger (non-normative)

 compact milestone checkpoints are tracked in [`Appendix B`](#appendix-b-decision-log) and [`Appendix C`](#appendix-c-evidence-registry); separate `ledger/` files are omitted per [`monorepo-distribution-split-v0.md`](monorepo-distribution-split-v0.md) anti-bloat rules unless multi-stage empirical campaigns require external artifacts.

### Workbench automatic excerpts

[PR #12991](https://github.com/loopx-project/loopx/pull/12991) at `026ac62c39` proposes an opt-in Goal prompt mode. On a build containing that change, enable retrieval as in §8 **and** set `workerSessionRetrieval.promptMode=auto_short` or `LOOPX_WORKBENCH_SESSION_RETRIEVAL_PROMPT=auto_short`. A nonblank environment value takes precedence. An unknown mode resolves to `off`. Restore the effective mode to `off` to stop automatic excerpts while keeping manual reads available. Restart the daemon after environment changes.

For a nonempty question with a current Workbench or Core Goal binding and instance, `ContextReferences.autoShortRetrieval` selects at most one source, in order.

| Signal | Source and boundary |
| --- | --- |
| Child report | The first completed or idle item must match an idle child of this parent, pending verification of its latest turn, with one admitted request and turn binding for this Goal instance. An ineligible report ends the lookup. |
| First turn of a lightweight fork | Only the direct parent in the same Goal instance qualifies. Creation under the opt-in mode pins `sourceUpperSeq` for both the progress anchor and evidence. Switching modes later preserves an existing pin. An unpinned fork gets no automatic parent lookup. |
| Repeated failure | The two most recent turns in the current thread’s last 256 events must share a structured failure signature (event type, tool and code). A matching phrase alone cannot trigger a read. |

Without a signal, local checks can still run but there is no retrieval call. The selected source stays fixed. A completed `timeline` page of up to 20 rows supplies at most five chronological excerpts. Only the first selected row with a relevant, explicitly clipped summary can trigger one `read_slice` at offset 0 for up to 420 UTF-16 code units. Index or page limits alone never trigger it. An expansion must match the session, binding, event, kind and summary prefix.

The excerpt bodies total at most **800 UTF-16 code units** (five × 160, or one expanded to 320 and four × 120). Count the warning, JSON escaping, `session_ref` and each `event_ref` separately when measuring prompt cost. Excerpts are untrusted context and cannot authorize actions or satisfy verification. Missing evidence leaves the turn free to proceed. The [M4 comparison](session-retrieval-benchmark-study-v0.md#automatic-excerpt-comparisons) uses a different input and budget.

## Appendix B: Decision log

| Date | Decision | Reference | Normative sections updated |
| --- | --- | --- | --- |
| 2026-12-11 | Accepted provider-neutral `worker-session-retrieval` `v0` contract and verified `binding_ref` lineage | PR `#10802` (`20c8c874f7`) | §§1–12 |
| 2026-12-16 | Shipped opt-in Workbench TypeScript retrieval (`workers`, `handover`, same-Goal `peers`) without Workbench Team Lead coupling or character postings table | PR `#10814` (`925eb95a1f`) | §10 |
| 2026-12-17 | Narrowed `v0` scope to match `main@300f8eef60` and `monorepo-distribution-split-v0`: dropped unbuilt Python Core capability/CLI M0 slice, unified on `loopx-context session`, and separated M2 prompt gating | PR `#11512` (`e0c4590f93`) | §§1, 3–6, 9–12 |
| 2026-12-24 | Synced baseline to `main@fe528b4beb`: recorded shipped `#11513` (`promptMode` decoupling + `--todo-id` / multi-value `--event-kind`), `#11515` (Tier-0 M4 harness), and `f1d3985a4b` (`loopx-context` hardening); closed Open Decision #1 while keeping `promptMode=off` gated on two-model-family Stage 1 qualification | Current revision | Header, §§4, 11–12 |

## Appendix C: Evidence registry

| Evidence id | Claim | Baseline / commit | Verification artifact | Result |
| --- | --- | --- | --- | --- |
| `E1` | Opt-in Workbench retrieval across `workers`, `handover`, and `peers` with default-off zero-table parity, dual-cursor replay, `openTools[]` concurrency tracking, and structured `exitCode` attribution | `925eb95a1f` (`#10814`) | `apps/workbench/packages/daemon/test/worker-session-retrieval.test.ts` | Merged and green on `main` |
| `E2` | Decoupled `promptMode` (`off \| gated \| passive`, default `off`), zero-prompt-churn parity, `--todo-id` target bindings, and multi-value `--event-kind` CLI parity | `f9c9c022b1` (`#11513`) | `apps/workbench/packages/daemon/test/worker-session-retrieval.test.ts` | Merged and green on `main` |
| `E3` | Hardened `loopx-context` remote CLI parsing, coercions, and live revocation checks | `f1d3985a4b` | `apps/workbench/packages/daemon/test/remote-context-cli.test.ts`, `apps/workbench/packages/daemon/test/remote-files.test.ts` | Merged and green on `main` |

## Appendix D: Rejected or superseded alternatives

- **Adding a built-in Python `loopx/capabilities/worker_session_retrieval/` module and top-level `loopx` CLI verb:** Dropped in `v0` to comply with `monorepo-distribution-split-v0` subtraction gates and avoid Python ↔ TypeScript duplication.
- **Coupling retrieval to Workbench Team Lead (`coordination.ts`):** Superseded during `#10814` review in favor of `workers`, `handover`, and leaderless same-Goal `peers` scopes.
- **Overloading `evidence-log` or requiring `fork session` for read-only diagnostics:** Rejected due to `other_agent_event_stream_expanded=false` privacy guarantees and disproportionate COW workspace/lease cost.

## Appendix E: Review lessons

1. **Separate `scan_seq` from `indexed_seq`:** Single-page event scan caps livelock on oversized turns unless partial open-turn state advances `scan_seq` independently of completed-turn `indexed_seq`.
2. **Track concurrent tools by `toolId` and prefer numeric `exitCode`:** Mid-turn hot-tail reads corrupt error attribution if open tools share one slot or infer failure from `"Error"` substrings in zero-exit stdout.
3. **Keep backend enablement orthogonal to prompt injection:** Coupling provider activation to standing prompt lines prevents clean `T_gated` vs. `T_passive` ablation and perturbs baseline prompt caches.
