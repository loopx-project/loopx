# RFC: Goal-Oriented Multi-Agent Peer Coordination (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Partial (M0 read-only peer frontier and collaboration opportunity projection with opt-in `--include-titles` pull + M1 conditional default-on Turn-envelope digest + M1.5 multi-ingress steering micro-summary and collaboration signal-triggered pull shipped; M2–M3 remain follow-up slices)
- **Authors / owners:** existing control-plane alignment, collaboration, and directory owners
- **Created:** 2026-11-27
- **Last normative revision:** 2026-12-11
- **Implementation baseline:** `50b4cc9de4`
- **Related contracts:** [Shared Goal Alignment and Governed Amendment Protocol](shared-goal-alignment-and-governed-amendment-v0.md), [Peer Agent Directory and Observation](../../reference/protocols/peer-agent-directory-and-observation-v0.md), [Capable Agent Manager and Semantic Work Handoff](capable-manager-semantic-handoff-v0.md), [Live Team Workspace](live-team-workspace-v0.md)
- **Language mirror:** [中文版](goal-oriented-multi-agent-coordination-v0.zh-CN.md)

## Document map and maintenance contract

Sections 1–10 define the durable design, safety, and acceptance contract.
Section 11 defines the normative delivery plan (starting from the M0 slice
shipped against `50b4cc9de4`). Section 12 lists unresolved design decisions for
M1–M3. Appendices record non-normative execution lineage and evidence. The English document and its [Chinese mirror](goal-oriented-multi-agent-coordination-v0.zh-CN.md)
are semantic mirrors; any discrepancy between the two is a defect.

---

## 1. Decision summary

1. **Make same-Goal peer frontiers discoverable without adding a new database or authority.** Extend `shared_goal_alignment_v0` additively with bounded `peer_frontiers` and `collaboration_opportunities` derived deterministically in a single TypeScript owner (`loopx/control_plane/goals/peer_coordination.ts`) from existing canonical Todos and task leases.
2. **Preserve zero-authority read projections (`grants_authority: false`).** Discovering a collision risk, an independent verification need, an unleased high-priority peer lane, or shared-domain synergy never transfers claims, overrides leases, edits Todos, or triggers auto-delivery on its own.
3. **Shift from human-relayed pull to a three-tier Multi-LoopX push-signal and optional-pull architecture.** Keep explicit claim/lease/inbox owners unchanged (`shared_goal_alignment_v0`, `peer_agent_directory_v0`, `manager-inbox`), while layering peer awareness by ingress blind spot and invocation frequency: (a) **on-demand pull** (`loopx shared-goal-alignment [--include-titles]`, M0) for full structured opportunities and path-redacted sibling task titles (`0 B` default CLI overhead when `--include-titles` is omitted); (b) **cursor-deduplicated heartbeat micro-digest** (`peer_coordination_digest`, `<=300 B` serialized delta including field key, omitted at `0 B` when inactive or unchanged, M1) on recurring `loopx quota should-run` Turns; and (c) **channel-neutral ad-hoc steering micro-summary (`<=600 B`) plus collaboration inbox 1-line signal (`<=240 B`)** (`shared_goal_sibling_peer_work_v0`, M1.5) for unstructured operator steering that bypasses `should-run` (Lark `@mention` steering and bound Goal Topic worker sessions) and structured peer/steward `manager-inbox read` handoffs.
4. **Separate shipped M0+M1+M1.5 read-only discovery from future M2–M3 write/host extensions.** M0 (`loopx shared-goal-alignment` / `goal-alignment`), M1 conditional default-on Turn-envelope digests (`loopx quota should-run` -> `TurnEnvelope`), and M1.5 TypeScript-owned steering/inbox sibling peer awareness (with explicit `off` opt-out retained for frozen benchmark baselines) require zero manual opt-in on normal multi-agent product paths while keeping single-agent Goals at `0 B`; cooldown-gated bilateral inbox handshakes (M2) and host-neutral Antigravity/non-Codex observer adapters (M3) remain follow-up slices gated by their own acceptance evidence. Note that `0 B` serialized omission delta when inactive is distinct from live runtime context-tax measurement against the `<5%` budget.
5. **This RFC does not approve** autonomous multi-agent self-merging, automatic Todo reassignment across owners, or unconditional Turn-envelope size growth.

## 2. Problem and motivation

When multiple specialist Agents share one LoopX Goal (for example, a microkernel/code-simplification Agent opening focused PRs while a benchmark/verification Agent validates efficiency gains and catches subtle regressions), today's coordination still falls back on a human operator to bridge the two sessions:

- A user frequently has to tell Agent B: *"Agent A has some simplification PRs; go coordinate, verify, and polish them together."*
- Meanwhile, peers lack a pull-side view of which peer lanes already overlap in target/write-scope, need independent verification, or sit unleased on a high-priority lane.

Five concrete structural gaps explain why spontaneous peer-to-peer coordination fails today:

1. **Opaque scalar peer counts:** `shared_goal_alignment_v0` currently exposes only `other_agent_claimed_advancement_count` (an integer) and `peer_claimed_bound_todo_ids` (`bound_agent === caller`). Peer priorities, domains, repositories, `target_key`s, write scopes, and `completion_validation_required` flags stay hidden.
2. **Push-only inbox delivery without pull-side synergy matching:** `manager-inbox` works well once Sender A already knows exact Peer B and crafts a bespoke brief, yet neither agent can deterministically ask *"which active peer lane needs independent verification or touches my current domain right now?"*
3. **Collision blind spots prior to lease conflicts:** Two peers working on overlapping `required_write_scopes` or identical `target_key` only discover contention at hard lease/worktree failure time rather than via an advisory pre-edit signal.
4. **Context-budget hazard for peer awareness:** Naively dumping full peer work trees into Turn envelopes violates the `<5%` control-plane context tax invariant; discovery must be pull-first and tightly bounded (`MAX_PEER_FRONTIER_ITEMS = 12`, `MAX_COLLABORATION_OPPORTUNITIES = 8`), with deterministic cursor/ID deduplication.
5. **Asymmetric host reachability:** `resolve-peer-route` reports `unavailable (host_observer_unavailable)` for hosts without an implemented observer adapter (such as Antigravity desktop sessions vs. Codex app-server threads), forcing senders to degrade to unrouted inbox writes or manual prompt copy-paste.
6. **Pre-Todo semantic blind spot on direct steering & collaboration ingress:** Direct operator steering routes (such as Lark `@mention` steering and bound Goal Topic worker sessions) bypass `loopx quota should-run` altogether, and structured `peer_frontiers` omit Todo titles by default. When an operator or peer sends a natural-language task before the receiver creates a Todo with a `target_key` or `required_write_scopes`, structured overlap matching alone cannot flag that a sibling peer already holds an active lease on the same deliverable.

### Invariants

- **Single state authority:** Peer coordination introduces zero parallel Todo tables, shadow claim files, or secondary intent stores; every field projects from canonical Todo/lease snapshots (`file_v0` / `sqlite_v0`).
- **Single semantic reducer:** One TypeScript module (`peer_coordination.ts`) defines eligibility, overlap matching, priority ordering, deduplication, and caps; Python/CLI callers are pure transport/formatting adapters.
- **Deterministic & authority-free outputs:** Identical input snapshots yield byte-identical sorted outputs and deterministic `opportunity_id`s, always carrying `grants_authority: false` and `read_only: true`.
- **Fail closed for caller authority, fail bounded for corrupt peer metadata:** Unreadable caller lease metadata continues to reject alignment projection; unreadable peer lease metadata yields `lease_active: null` rather than breaking the caller's read-only view.
- **Public-safe boundaries:** No private local paths, raw chat transcripts, or credentials appear in `peer_frontiers` or `collaboration_opportunities`.

## 3. Scope and non-goals

### In scope

- Additive M0 extension of `shared_goal_alignment_v0` (`peer_frontiers`, `collaboration_opportunities`, plus opt-in `--include-titles` / `compact_title` for pre-Todo semantic deconfliction) computed by TypeScript and exposed via `loopx shared-goal-alignment` / `goal-alignment`.
- Normative protocol specification for pull-side matching, deterministic `opportunity_id` deduplication, conditional default-on bounded Turn-envelope digest injection (M1, `<=300 B`), TypeScript-owned multi-ingress steering micro-summaries (`<=600 B`) and `manager-inbox read` 1-line signal-triggered optional pull (`<=240 B`) (M1.5, `shared_goal_sibling_peer_work_v0`), cooldown-gated bilateral `manager-inbox` handshake (M2), and host-neutral route observation profiles (M3).

### Non-goals

- Replacing `shared_goal_intent_v0`, `goal_amendment_proposal_v0`, `task_lease`, or `peer_agent_directory_v0`.
- Granting agents unilateral claim-stealing, priority mutation, or self-merge permission.
- Adding host-specific chat polling loops or scraping desktop transcripts outside registered public-safe bindings.

## 4. Current-system contract

At baseline `50b4cc9de4`:

- **Goal membership & directory (`loopx/control_plane/agents/directory.py`, `agent-directory`):** Projects registered agents, current Todo summary (`todo_id`, `status`, `claimed_by`, `title`), `stale_claim_hint`, and `peer_route`, without computing pair-wise work synergy, write-scope collisions, or verification requests.
- **Shared Goal alignment (`loopx/control_plane/goals/shared_goal_alignment.ts`, `shared_goal_work.ts`, `shared_goal_work_source.py`):** Reads one canonical snapshot (`canonical_todo_snapshot`), counts `current_agent_claimed_advancement_count`, `unclaimed_advancement_count`, and `other_agent_claimed_advancement_count`, checks caller leases and `peer_claimed_bound_todo_ids`, and returns `read_only: true`. It currently discards peer `task_domain`, `task_repository`, `target_key`, `required_write_scopes`, `completion_validation_required`, `priority`, and `lease_active`.
- **Execution orchestration (`loopx/control_plane/quota/peer_orchestration.ts`):** Handles task-scoped coordinator activation of `peer_agent_activation` lanes (`bound` / `executing`) when the caller holds coordinator capability, not equal-rank `peer_v1` horizontal discovery.
- **Write-scope overlap & repository identity (`work_items/task_lease_acquire_decision.ts`, `work_items/task_lease_repository.ts`, `todos/work_requirements.ts`):** Existing TS owners already normalize `task_repository`, normalize `required_write_scopes`, and test overlap (`evaluateQuotaSchedulingWriteScopesOverlap`, `repositoryScopesMayOverlap`).

## 5. Proposed architecture

### Ownership and authority

`loopx/control_plane/goals/peer_coordination.ts` is the sole semantic owner of multi-agent goal-oriented matching projections. `shared_goal_work.ts` and `shared_goal_alignment.ts` compose it cleanly without re-implementing matching heuristics in Python. All writeback, lease acquisition, and inbox acceptance continue to run strictly through their existing owners (`todo claim`, `task-lease`, `manager-inbox`).

### State model and schema

`shared_goal_alignment_v0` retains all existing top-level fields identically and adds two read-only arrays (defaulting to `[]` when callers supply legacy preselected inputs):

1. **`peer_frontiers`** (sorted by priority rank `P0..P4`, `agent_id`, `todo_id`; capped at `12`):
   - `todo_id`, `agent_id`, `priority`, `action_kind`, `task_domain`, `task_repository`, `target_key`, `required_write_scopes`, `completion_validation_required`, `lease_active` (`true | false | null`), plus opt-in `compact_title` (`string | null`, `<=80` code points, single-line with local filesystem paths redacted to `<path>`, included only when `include_titles: true` / `--include-titles` is requested so default output adds `0 B`).
2. **`collaboration_opportunities`** (sorted by severity rank -> peer priority -> `peer_todo_id` -> `caller_todo_id` -> `opportunity_id`; capped at `8`):
   - `opportunity_id`: `"opp_" + sha256(canonical_json([kind, peer_agent_id, peer_todo_id, caller_todo_id ?? "", ...matched_on]))[0..16]`
   - `kind`: one of:
     - `shared_target_collision_risk` (`advisory_action: "deconflict_before_edit"`) — shared non-null `target_key` or overlapping `required_write_scopes` on compatible repositories.
     - `peer_verification_needed` (`advisory_action: "offer_independent_verification"`) — `completion_validation_required === true` matching verifier `action_kind`, shared domain/repository, or an idle caller discovering verification demand.
     - `peer_unleased_lane_attention` (`advisory_action: "inspect_peer_status_before_duplicating"`) — `lease_active === false` on high-priority (`P0`/`P1`) peer work matching the caller's domain/target (or idle caller discovery).
     - `shared_domain_synergy` (`advisory_action: "align_with_peer_deliverable"`) — matching non-null `task_domain` across compatible repositories (suppressed on pairs already flagged as collision risks).
   - `peer_agent_id`, `peer_todo_id`, `caller_todo_id` (`string | null`), `matched_on` (`string[]`), `advisory_action`, `grants_authority: false`.

### Command and handshake lifecycle

- **M0 (Shipped):** On-demand or pre-amendment pull via `loopx shared-goal-alignment --goal-id <g> --agent-id <a> [--include-titles]` recomputes full `peer_frontiers` (with opt-in path-redacted `compact_title` when `--include-titles` is passed) and `collaboration_opportunities` (including `shared_domain_synergy`) over canonical `file_v0`/`sqlite_v0` snapshots in a single TypeScript read.
- **M1 (Shipped — conditional default-on):** Normal `loopx quota should-run` Turns automatically invoke TS `peer_coordination_digest.ts` without manual opt-in. When the Goal has `>= 2` registered agents AND unseen qualifying `opportunity_id`s relative to the recipient's live Turn cursor (`peer-coordination-cursors/<agent_id>.json`), `TurnEnvelope` (`v0` / `v1`) embeds `peer_coordination_digest` (`schema: "peer_digest_v0"`, `read_only: true`, `grants_authority: false`) capped strictly at `<=300 B` serialized JSON delta (including `,"peer_coordination_digest":` field key overhead). Busy Turns surface only `shared_target_collision_risk` (`"collision"`) and `peer_verification_needed` (`"verify"`); idle Turns (`caller_lanes == []`) surface `peer_verification_needed` (`"verify"`) and high-priority `peer_unleased_lane_attention` (`"unleased"`). Read-only `--dry-run` previews may display `peer_coordination_digest` without creating or advancing the persistent cursor. Single-agent Goals, empty qualifying sets, unchanged cursors, scheduler-suppressed skip/observation states, and explicit `off` overrides (`coordination.peer_coordination_digest: "off"` or `LOOPX_PEER_COORDINATION_DIGEST=off`) omit the field (`0 B` serialized delta). Live non-preview non-skipped Turns record only actually surfaced item IDs plus still-active previously seen IDs in the cursor (so truncated `omitted > 0` items remain unseen for subsequent Turns while resolved IDs are pruned).
- **M1.5 (Shipped — layered Multi-LoopX steering summary & collaboration signal-triggered pull):** Executed in-process inside TypeScript (`goal.shared_goal_sibling_peer_work.project` -> `shared_goal_sibling_peer_work_v0`, `read_only: true`, `grants_authority: false`, short-circuiting with zero Todo I/O on single-agent Goals and degrading fail-open to `null` if canonical Todo authority is temporarily unavailable):
  1. *Unstructured direct steering ingress bypassing `quota should-run`* (Lark Managed Inbox `@mention` idle/live steering and bound Lark Goal Topic worker sessions): injects an O(1)-bounded Top-4 active-leased/high-priority sibling work summary (`<=600 B` UTF-8 ceiling, excluding standing `continuous_monitor` watches, deduplicated by `basis_digest` across consecutive live steers on the same active Turn so unchanged follow-ups add `0 B`, and appending `loopx shared-goal-alignment --goal-id <g> --agent-id <a> --include-titles` whenever items are omitted).
  2. *Wide peer/steward collaboration handoffs (`manager-inbox read` / MCP inbox)*: omits inline title dumps to protect KV-cache stability and inbox page budgets, attaching instead a compact read-only `sibling_peer_signal` metadata block and a 1-line `<=240 B` signpost (`total_sibling_open_todos`, `leased_sibling_todo_count`, `pull_command`) when sibling peers hold open work so receivers pull `--include-titles` on demand before claiming or creating overlapping Todos.
- **M2 (Future opt-in):** Structured `offer` / `accept` / `decline` handshake over `manager-inbox` keyed by `(opportunity_id, basis_digest)` with sender cooldown after decline or unreachable host route.

Cursor updates for one Goal and Agent are serialized after delivery, including
concurrent reads of different captures. A cursor write that times out leaves
the delivered response usable. An unrecorded cue can surface on a later Turn.

### Provider or extension contract

Logical alignment projection stays 100% provider-neutral. Host observers (Codex app-server, Antigravity desktop/daemon, IDE sidecars) expose live presence and submission handles through optional adapter profiles; absence of a live host observer only leaves `peer_route` in `host_observer_unavailable` while durable Todo/lease coordination and `manager-inbox` persistence continue uninterrupted.

## 6. Alternatives and design choices

1. **Rejected: Storing a separate "team coordination board" file or SQLite table.** Creates split-brain drift vs. canonical Todos/leases and requires dual-write synchronization. *Reopen only if* cross-Goal ephemeral rendezvous proves unrepresentable in canonical Todo metadata.
2. **Chosen: Additive fields on existing `shared_goal_alignment_v0` over existing TS scope/repo codecs.** Avoids creating a redundant CLI surface or duplicating glob/repository normalization, stays backwards-compatible with legacy callers, and preserves zero-cost read-only invariants.
3. **Rejected: Automatic peer interruption or full-title dumps on every Turn and inbox read.** Unconditional broadcasts or un-deduplicated `600 B` title blocks across recurring heartbeats and inbox pages cause prompt noise, KV-cache churn, and `<5%` context-budget erosion. Layering Top-4 summaries only on `should-run`-bypassing steering ingress (with same-Turn `basis_digest` deduplication) while keeping wide peer collaboration on 1-line signals + opt-in `--include-titles` pull balances pre-Todo collision prevention against recurring token/I/O cost.

## 7. Safety, privacy, and compatibility

- **Default parity:** Existing `shared_goal_alignment` JSON callers receive identical top-level fields with `peer_frontiers` and `collaboration_opportunities` appended; legacy requests omitting `caller_lanes`/`peer_frontiers` receive `[]` safely.
- **Authority & write isolation:** Read projections enforce `read_only: true` and `grants_authority: false`; host prompts still require explicit lease/inbox gates before external writes or PR merges.
- **Public-safe filtering:** Only validated public identifiers (`todo_id`, `agent_id`, `task_domain`, `task_repository`, `target_key`, normalized relative write scopes) enter the projection; free-text prose notes and private paths remain excluded.
- **Downgrade/mixed versions:** Older Python/CLI readers ignore unknown additive keys cleanly; TS decoder checks `caller_lanes` and `peer_frontiers` strictly when supplied and falls back to `[]` when absent.

## 8. Migration and rollback

Not applicable for M0 beyond additive code rollback: M0 adds read-only fields with zero persistent schema migration or disk format change. Reverting the commit cleanly restores exact prior output.

## 9. Validation and acceptance

| Claim | Test or evidence | Required result | Boundary / exclusions |
| --- | --- | --- | --- |
| TS coordinator deterministically detects all 4 opportunity kinds, collision suppression, idle caller discovery, scope/repo boundaries, and caps | `node --experimental-strip-types --test tests/control_plane_ts/shared_goal_alignment.test.ts` | All TS unit assertions pass; zero regressions on 28 existing tests | Synthetic typed payloads; does not test SQLite I/O |
| Canonical `file_v0` and `sqlite_v0` snapshots project matching `peer_frontiers` (incl. opt-in `--include-titles`), `collaboration_opportunities`, M1 Turn digests, and M1.5 steering/inbox peer signals without single-agent bloat | `uv run --extra test python -m pytest tests/control_plane/test_shared_goal_alignment.py tests/control_plane/test_shared_goal_alignment_cli.py tests/control_plane/test_peer_coordination_digest.py tests/control_plane/test_multi_loopx_peer_coordination.py tests/control_plane/test_cli_output_budget.py` | All parametrized File+SQLite, CLI, TurnEnvelope, steering fail-open/dedup, inbox signal, and `0 B` baseline output-budget assertions pass | Single-host canonical snapshots; live model pull-adoption rates and extreme-backlog scan P99 latency remain separate S11 runtime benchmarks |
| Bilingual RFC index & governance stay valid | `python3 scripts/generate_rfc_status_index.py --check` & `python3 scripts/check_rfc_bilingual.py --base origin/main --head HEAD` | Exit `0` | Structural mirror parity only, not automated translation grading |

## 10. Operational contract

- **Bounded output:** At most `12` `peer_frontiers` and `8` `collaboration_opportunities` per call; CLI markdown renders compact tables/bullets sorted by severity.
- **Diagnosable failure:** Caller lease corruption continues failing closed (`EffectRuntimeRequestError`), while malformed peer lease records degrade locally to `lease_active: null` so peer errors never DoS unrelated agents.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| **M0** | TS `peer_coordination.ts`, canonical `shared_goal_work_source.py` field forwarding, additive `shared_goal_alignment_v0` & CLI Markdown/JSON | Clean `origin/main` alignment baseline | TS + File/SQLite pytest + CLI + premerge canaries pass | Revert additive PR |
| **M1** | Conditional default-on Turn-envelope `peer_coordination_digest` (`<=300 B` incl. key, `0 B` omitted when inactive/unchanged, busy/idle filtering, live cursor commit & prune, explicit `off` override) | Canonical `file_v0`/`sqlite_v0` snapshot + `TurnEnvelope` v0/v1 integration | TS `peer_coordination_digest.test.ts` + File/SQLite `test_peer_coordination_digest.py` + zero baseline `cli-output-budget` regression (`canary premerge`) | Set `coordination.peer_coordination_digest="off"` or revert M1 wiring |
| **M1.5** | TS-owned `shared_goal_sibling_peer_work_v0` (`<=600 B` steering summary with active-Turn `basis_digest` dedup & fail-open outage handling across Lark `@mention` and Goal Topic worker routes; `<=240 B` 1-line `sibling_peer_signal` on `manager-inbox read`; opt-in `--include-titles` on `shared-goal-alignment`) | M0+M1 single-authority TS runtime | TS `shared_goal_alignment.test.ts` + File/SQLite `test_multi_loopx_peer_coordination.py` + `canary premerge` | Set `coordination.peer_coordination_digest="off"` or revert M1.5 adapter wiring |
| **M2** | Bilateral `manager-inbox` offer/decline handshake keyed by `(opportunity_id, basis_digest)` with cooldown | M1 + exact-idempotency review | Multi-agent inbox handshake integration suite passes | Disable opt-in auto-offer |
| **M3** | Host-neutral observer profile (Antigravity/desktop alongside Codex) + multi-agent efficiency telemetry | M2 + host-adapter opt-in | Live dual-agent qualification without human intermediary | Retain `host_observer_unavailable` fallback |

## 12. Open decisions

1. **D1 (Resolved — 2026-11-27, Turn-envelope default path & filtering — M1):** M1 requires **no manual opt-in** on normal product paths (`loopx quota should-run` -> `TurnEnvelope`). When `>= 2` registered agents share a Goal and unseen qualifying `opportunity_id`s exist relative to the cursor, emit `peer_coordination_digest` (`<=300 B` serialized delta including field key): busy Turns include only `shared_target_collision_risk` + `peer_verification_needed`; idle Turns include `peer_verification_needed` + high-priority `peer_unleased_lane_attention`. Read-only `--dry-run` previews may display the digest without mutating the cursor, whereas live non-preview non-skipped Turns record only actually surfaced item IDs plus still-active previously seen IDs (leaving omitted items unseen). Single-agent Goals, zero new qualifying opportunities, unchanged cursors, skipped/scheduler-observation modes, and explicit `off` settings omit the field (`0 B`). `shared_domain_synergy` remains pull-only via `shared-goal-alignment` / `goal-alignment`. Live runtime `<5%` control-plane tax remains verified explicitly (serialized `0 B` omission does not waive benchmark runtime verification).
2. **D2 (Decline cooldown window — M2):** What default cooldown duration/epoch binding prevents repeated bilateral inbox offers on unchanged frontiers? **Owner:** `manager-inbox` maintainer.
3. **D3 (Antigravity route observer protocol — M3):** Should host presence come from a signed local daemon endpoint or per-app file lease projection? **Owner:** desktop/host maintainers.

---

## Appendix A: Execution ledger (non-normative)

- M0+M1 shipped cleanly on the updated PR branch (`peer_coordination.ts` + `peer_coordination_digest.ts` + `TurnEnvelope` v0/v1 wiring; subsequent M2–M3 checkpoint ledgers may open under `ledger/`).

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Normative sections changed |
| --- | --- | --- | --- | --- |
| 2026-11-27 | Adopt M0 additive projection over `shared_goal_alignment_v0` reusing `evaluateQuotaSchedulingWriteScopesOverlap` | Pending maintainer PR review | Dedicated standalone `peer-synergy` table/RPC | §§1–11 |
| 2026-11-27 | Resolve D1 & ship M1 conditional default-on `peer_coordination_digest` (`<=300 B`, `0 B` omitted when inactive, busy/idle filtering, cursor auto-prune, explicit `off` escape hatch) | User-approved direction ("为啥仍需要主动调用…路径能足够自动和智能么") + maintainer PR review | Require manual per-Goal opt-in flag (`opt-in` default-off) or pull-only CLI | §§1, 3, 5, 9, 11, 12 |
| 2026-12-11 | Consolidate M1.5 Multi-LoopX layered peer awareness in TypeScript: `<=600 B` steering summary on `should-run`-bypassing ingress, `<=240 B` 1-line signal on `manager-inbox read`, and opt-in `--include-titles` pull on `shared-goal-alignment` | Owner architectural direction (unify beyond single-channel Lark `@mention` with optional pull) | Lark-only Python heuristic or unconditional 600 B push on every peer Turn/inbox read | §§1, 2, 3, 5, 6, 9, 11 |

## Appendix C: Evidence registry

| Evidence id | Claim | Baseline / environment | Artifact or command | Result | Privacy / validity boundary |
| --- | --- | --- | --- | --- | --- |
| E1 | TS + File/SQLite alignment parity and M0 peer coordination unit coverage | Clean PR worktree | `tests/control_plane_ts/shared_goal_alignment.test.ts` & `tests/control_plane/test_shared_goal_alignment*.py` | Pass in local worktree | Synthetic temp fixtures |
| E2 | M1 automatic Turn-envelope digest (`<=300 B`), cursor dedup/prune, explicit opt-out, and zero baseline CLI output regression across `file_v0`/`sqlite_v0` | Clean PR worktree | `tests/control_plane_ts/peer_coordination_digest.test.ts`, `tests/control_plane/test_peer_coordination_digest.py`, & `test_cli_output_budget.py` | Pass in local worktree | Synthetic temp fixtures; live `<5%` multi-agent benchmark telemetry stays scoped separately |
| E3 | M1.5 TypeScript-owned `shared_goal_sibling_peer_work_v0`, opt-in `--include-titles` pull, Lark `@mention` & Goal Topic steering fail-open/dedup, and `manager-inbox read` 1-line signal across `file_v0`/`sqlite_v0` | Clean PR worktree | `tests/control_plane_ts/shared_goal_alignment.test.ts` & `tests/control_plane/test_multi_loopx_peer_coordination.py` | Pass in local worktree | Synthetic temp fixtures; model pull-adoption rates and large-table scan P99 latency remain open S11 measurements |

## Appendix D: Rejected or superseded alternatives

- **Python-side matching heuristics:** Rejected because `shared_goal_alignment.ts` and `task_lease_acquire_decision.ts` already own alignment and scope-overlap normalization in TypeScript; splitting matching rules into Python would reintroduce py/ts semantic drift.

## Appendix E: Incident and review lessons

- Multi-agent coordination failures in practice stem less from lack of raw inbox transport and more from invisible per-lane state (`other_agent_claimed_advancement_count` integer blindness) plus high host-route unavailability between heterogeneous agents, requiring manual human relays until made queryable and bounded.
