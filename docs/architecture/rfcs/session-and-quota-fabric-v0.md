# RFC: Session and Quota Fabric for Single-Workbench Convergence (v0)

- **RFC status:** Superseded
- **Supersedes / closes:** none
- **Superseded by:** [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) — P0-1 Single-Workbench Convergence
- **Delivery maturity:** Partial; the M0 L0 contract increment shipped and remains reusable, while the frontend convergence direction is superseded by Issue #9852 P0-1 Single-Workbench Convergence.
- **Authors / owners:** Architecture convergence workgroup; control-plane ownership, package boundaries, and merge authorization belong to LoopX maintainers
- **Created:** 2026-11-17
- **Last normative revision:** 2026-12-02
- **Implementation baseline:** `45c015ffd9` for the shipped M0 L0 contract increment; `a49c9a084` for the P0-1 supersession record
- **Related contracts:**
  [Steward unified entry](steward-unified-entry-v0.md),
  [Agent session execution modes](agent-session-execution-modes-v0.md),
  [Desktop execution frontends](desktop-execution-frontends-v0.md),
  [Single-owner local daemon](single-owner-local-daemon-v0.md),
  [Monorepo distribution split](monorepo-distribution-split-v0.md),
  [Overall roadmap](loopx-overall-roadmap-v0.md),
  [Status data contract](../../status-data-contract.md),
  [Compute quota](../../quota-allocation.md),
  [Design system](../../development/design.md)
- **Language mirror:** [中文版](session-and-quota-fabric-v0.zh-CN.md)

## Document map and maintenance contract

This RFC is **Superseded** by [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1 Single-Workbench Convergence. The Supersession Disposition section below records the retained L0 contract boundary, the superseded frontend-shell decision, and the P0-1 single-stack convergence plan with V1 acceptance criteria. Sections 1–10 preserve the retained L0 contract and safety invariants alongside historical frontend-shell clauses that no longer govern. Sections 11–12 record historical delivery milestones and open decisions. No dated log headings appear above appendices; historical checkpoints belong in [`ledger/`](ledger/README.md). This English specification and its [Chinese mirror](./session-and-quota-fabric-v0.zh-CN.md) are semantic mirrors and stay synchronized for all normative rules.

## Supersession disposition and P0-1 convergence scope

### Superseded direction versus retained L0 contracts

1. **Superseded frontend convergence direction.** This RFC's original frontend convergence decision designating `apps/presentation/dashboard` as the sole frontend entry point and rejecting `apps/workbench` is superseded by **[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1 Single-Workbench Convergence**. Under P0-1, `apps/workbench` — combining a persistent TypeScript Daemon and a unified React Web frontend — is the sole local interaction and control-plane host.
2. **Retained L0 contracts and safety invariants.** All shipped M0 L0 control-plane primitives and safety invariants remain active and reusable under `apps/workbench`:
   - **L0 contract modules:** Typed L0 codecs, projections, and handover evaluators in [`session_quota_fabric_contract.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric_contract.ts) and [`session_quota_fabric.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric.ts), together with `effect_runtime_handlers.ts` registrations, optional `ssh_host_catalog_v0` observation pass-through, and `vocabulary_v0.json` entries.
   - **I1 — Single Core authority and fail-closed SSH catalog validation:** Fail-closed SSH catalog validation against authoritative `ssh_host_catalog_v0` aliases and single Core write authority over Goal, Todo, claim, lease, quota, Turn, and Gate state.
   - **I2 — Opaque `profile_id` privacy boundary:** Opaque `profile_id` identifiers and public-safe text validation via `assertPublicSafeFabricText`.
   - **I3–I5 — Shared Gate, Turn/lease fencing, and feature-off parity:** Shared Gate confirmation, Turn and lease fencing across handover prohibiting implicit `attached_host` <-> `managed_runtime` mode switching, and feature-off byte parity with `unknown` quota protection.

### P0-1 Single-Workbench Convergence phased scope and V1 acceptance criteria

| Phase | Priority | Convergence scope |
| --- | --- | --- |
| **V1 Foundation Must-Converge** | P0 | 1. **Complete Todo read/write and governance:** create, claim, edit, and blocked recovery, Todo Inspector, completed-history search, and `DeliveryWorkMap`.<br>2. **Unified `TypedActions` approval cards:** integrate all 15 `TypedActions` types into single-column `StewardInlineCards`, including HTTP `409` stale-revision regeneration.<br>3. **Control-plane transport, lifecycle, and Goal creation alignment:** align proxy ports and wire the 4 exclusive `status_server` API groups, coordinate `loopx workbench start` with Core lifecycle, remove the hardcoded `1.4.2` version lock in `ext-loopx`, and lift the `--scan-path` and 4-agent restrictions on Goal creation.<br>4. **Dual-track ledger unification and single-owner promotion:** build on Steward S1–S3 to present `steward_tasks` and Core `Goals/Todos` in one unified view with explicit one-way promotion adhering to the single-owner fence in [`steward-unified-entry-v0.md` §5.6](steward-unified-entry-v0.md#56-progressive-promotion-to-long-horizon-loopx-goals). |
| **Phase 2** | P1 | Research, Explore, and trajectory deep-dive; delivery review and periodic reports; Goal-level governance settings; consolidation of the three Lark channel paths. |
| **Follow-on** | P2 | Benchmark and Frontstage tools; C2 retirement of the four Python `ThreadingHTTPServer` instances; C4 slimming of the Tauri Desktop wrapper. |

**V1 acceptance criteria:** Running `apps/workbench` alone completes the daily Goal lifecycle end to end: create, inspect, approve, and modify. Module-level `F1`–`F6` convergence tracking from `apps/presentation/dashboard` into `apps/workbench`, the three retired legacy surface classes, and the five digital-worker product paths and six human–agent interaction scenarios are maintained in the [digital-worker Workbench, frontend convergence, and Feishu collaboration roadmap](../../product/roadmaps/digital-worker-workbench-feishu-paths.md) (strictly separating merged baselines such as [#9891](https://github.com/loopx-project/loopx/pull/9891), [#9892](https://github.com/loopx-project/loopx/pull/9892), [#9955](https://github.com/loopx-project/loopx/pull/9955), [#10045](https://github.com/loopx-project/loopx/pull/10045), and [#10072](https://github.com/loopx-project/loopx/pull/10072) from open candidate slices).

---

## 1. Decision summary

1. **What becomes authoritative or changes.** LoopX extracts multi-host SSH
   readiness (`session_fabric_ssh_observation_v0`), opaque-profile quota-window
   observations (`session_quota_window_observation_v0`), and fence-bound handover
   evaluation (`governed_session_handover_proposal_v0`) into a standalone L0
   control-plane contract implemented in
   [`session_quota_fabric.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric.ts),
   independently deliverable and reusable across hosts.
2. **What stays unchanged.** `loopx-core` remains the sole writer of Goal, Todo,
   claim, lease, quota, Turn, and Gate state, and `ssh_host_catalog_v0` remains the
   authoritative SSH alias catalog. The original clause keeping
   `apps/presentation/dashboard` as the sole presentation entry point is
   superseded by Issue #9852 P0-1 Single-Workbench Convergence onto
   `apps/workbench`.
3. **Default and opt-in boundary.** Feature-off behavior is byte-for-byte
   identical to baseline: when L0 observations are absent,
   `ssh_host_catalog_v0` emits `{ alias }` entries only, and governed handover
   never executes without explicit Turn/lease fencing or shared Gate confirmation
   when enabled.
4. **Principal safety and UI convergence constraint.** The original rule
   rejecting `apps/workbench` in favor of embedding into
   `apps/presentation/dashboard` is superseded by Issue #9852 P0-1
   Single-Workbench Convergence, which converges local interaction onto the
   `apps/workbench` persistent TypeScript Daemon and unified React Web frontend.
   The authority constraint remains intact: no parallel daemon may duplicate
   Core's Goal/Todo write authority, and promotion from `steward_tasks` to Core
   `Goals/Todos` follows the single-owner fence in
   [`steward-unified-entry-v0.md` §5.6](steward-unified-entry-v0.md#56-progressive-promotion-to-long-horizon-loopx-goals).
5. **What this RFC does not approve.** Automatic credential migration, silent
   `attached_host` <-> `managed_runtime` mode switching, parallel Node Todo
   write authority over Core state, or automatic quota spend on failed/unknown
   windows remain rejected.

## 2. Problem and motivation

Multi-host, multi-CLI workbench proposals (#8778, #8782–#8784, #8843) demonstrated
strong demand for unifying local and SSH-remote agent sessions alongside quota-aware
profile switching. The original M0 slice decoupled L0 host, session, and quota
primitives from frontend chrome so the substrate contract could land independently
before frontend-shell convergence was finalized. The original frontend-shell
recommendation targeting `apps/presentation/dashboard` is superseded by
[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1
Single-Workbench Convergence onto `apps/workbench`, while the five L0 invariants
below remain binding.

### Invariants

- **I1 Single host and work authority.** Goal/Todo/lease/Gate state stays owned
  by `loopx-core`; SSH host identity stays owned by `ssh_host_catalog_v0`. L0
  observations targeting aliases absent from `ssh_host_catalog_v0` fail closed.
- **I2 Opaque quota privacy boundary.** Quota observations carry opaque
  `profile_id` tokens, never emails, secrets, bearer tokens, or home paths.
- **I3 Shared Gate confirmation.** When `ask_before_switch=true`, handover resolves
  to `user_gate_required` on the existing Inbox/Gate projection rather than a
  custom modal authority.
- **I4 Turn and lease fencing across handover.** Handover cannot implicitly flip
  `attached_host` <-> `managed_runtime` modes and remains `await_turn_fence`
  until both `current_turn_fenced=true` and `previous_lease_released=true`.
- **I5 Feature-off parity.** Absent L0 observations yield byte-identical
  `ssh_host_catalog_v0` output; `"unknown"` quota availability never triggers
  handover (`no_handover_needed`).

## 3. Scope and non-goals

### In scope

- Retained: Typed TypeScript L0 codecs and evaluators for additive SSH readiness
  observations (`session_fabric_ssh_observation_v0`), opaque quota windows
  (`session_quota_window_observation_v0`), and fenced handover proposals
  (`governed_session_handover_proposal_v0`) in `loopx/control_plane/collaboration/session_quota_fabric.ts`.
- Superseded: The original rule confining multi-host, session, and triage UI
  surfaces to `apps/presentation/dashboard` is superseded by
  [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1
  Single-Workbench Convergence onto `apps/workbench`.

### Non-goals

- Superseded: The original exclusion of `apps/workbench/` is superseded by
  Issue #9852 P0-1 Single-Workbench Convergence, which adopts `apps/workbench`
  as the sole local interaction and control-plane host while preserving Core's
  single write authority over `Goals/Todos`.
- Retained: Bypassing `loopx/presentation/codex_attached_api.py` ownership
  boundaries or shipping concrete OpenSSH child-process supervisors inside the
  M0 L0 contract slice remains out of scope.

## 4. Current-system contract (baseline `45c015ffd9`) and M0 increment

- **Pre-PR baseline (`45c015ffd9`):**
  - [`ssh_host_catalog.py`](../../../loopx/control_plane/status/ssh_host_catalog.py)
    serves `/ssh-hosts` with `{ ok: true, schema_version: "ssh_host_catalog_v0", hosts: [{ alias }] }`.
  - [`ssh-host-catalog.ts`](../../../apps/presentation/dashboard/src/data/ssh-host-catalog.ts)
    parses `ssh_host_catalog_v0` safe aliases (`^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$`)
    and calls `/api/ssh-source/ensure` and `/api/ssh-source/goal-lifecycle`.
  - [`codex_attached_api.py`](../../../loopx/presentation/codex_attached_api.py)
    filters `row["host_surface"] == "codex-app"` in `bound_conversations()`,
    while [`attached-agent-conversations.tsx`](../../../apps/presentation/dashboard/src/features/personal-workspace/attached-agent-conversations.tsx)
    and [`goal-agent-work-page.tsx`](../../../apps/presentation/dashboard/src/features/personal-workspace/goal-agent-work-page.tsx)
    render bound attached and managed conversations inside one Goal view.
  - [`chat_store.py`](../../../loopx/chat_store.py) owns the canonical
    `managed_runtime` and `attached_host` session modes.
- **M0 L0 contract increment (introduced in this RFC slice):**
  - Adds [`session_quota_fabric_contract.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric_contract.ts)
    and [`session_quota_fabric.ts`](../../../loopx/control_plane/collaboration/session_quota_fabric.ts)
    for zero-I/O validated projections and handover state transitions
    registered under `effect_runtime_handlers.ts`
    (`collaboration.session_fabric.project_ssh_host_catalog`,
    `collaboration.session_fabric.evaluate_governed_session_handover`) and
    converged in [`vocabulary_v0.json`](../../../loopx/semantics/vocabulary_v0.json)
    (reusing canonical `CHAT_SESSION_MODES` owned by `loopx/chat_store.py`).
  - Extends [`ssh_host_catalog.py`](../../../loopx/control_plane/status/ssh_host_catalog.py)
    (`project_ssh_host_catalog` / opt-in `observations`) and
    [`ssh-host-catalog.ts`](../../../apps/presentation/dashboard/src/data/ssh-host-catalog.ts)
    (`isSafeHostAlias`, `decodeSshHostObservationWith`) to preserve optional
    validated `observation` metadata when present while leaving default
    no-observation `/ssh-hosts` output and safe alias acceptance byte-identical
    to baseline `45c015ffd9`.

## 5. Proposed architecture

### Ownership and authority

| Layer | Owner | Contract / Surface |
| --- | --- | --- |
| L0 SSH & quota observation | Optional host provider implementing `session_quota_fabric.ts` | Emits `session_fabric_ssh_observation_v0` & `session_quota_window_observation_v0` |
| L1 Work, quota & handover fence | `loopx-core` (`control_plane/collaboration/`, `quota/`) | Validates handover via `evaluateGovernedSessionHandover`, enforces lease/Turn fence |
| L1/L2 Attached API generalization | [`codex_attached_api.py`](../../../loopx/presentation/codex_attached_api.py) follow-on | Broadens `host_surface` filter by registered capability rather than hardcoding `"codex-app"` |
| L3 Single-Workbench Host | `apps/workbench` under Issue #9852 P0-1, superseding `apps/presentation/dashboard` | Persistent TypeScript Daemon and unified React Web frontend hosting host selector, session timeline, quota indicator, `StewardInlineCards`, and Todo/Goal governance surfaces |

### State model and schema

1. `session_fabric_ssh_observation_v0`: validates `alias`,
   `connection_state` (`connected | degraded | disconnected | unknown`),
   `failure_code` (strictly the seven codes `no_ssh | host_key | auth | unreachable | ssh_failed | daemon_missing | forward_denied`,
   required when `degraded | disconnected` and forbidden otherwise),
   `checked_at`, and `tunnel_latency_ms`. `projectSshHostCatalogPayload` validates
   authoritative `configured_aliases` strictly under `isSafeHostAlias`
   (`SAFE_HOST_ALIAS`), attaches validated observations strictly to known
   `ssh_host_catalog_v0` aliases, and leaves un-observed catalog hosts as bare
   `{ alias }`.
2. `session_quota_window_observation_v0`: validates opaque `profile_id`
   (forbidding `@`, `/`, private paths, and boundary-anchored credential prefixes
   such as `sk-...`, `ghp_...`, `github_pat_...`, `Bearer ...`), `availability`
   (`available | near_limit | exhausted | unknown`), `used_ratio` (`[0, 1]` or
   strictly `null` when `unknown`), `resets_at`, and `eligible_models`, deriving
   `handover_eligible` strictly for `near_limit` and `exhausted`.
3. `governed_session_handover_proposal_v0`: rejects cross-mode switches
   (`from_session_mode !== to_session_mode`), rejects `from_profile_id === to_profile_id`,
   returns `no_handover_needed` when `!observation.handover_eligible` (`unknown`
   or `available`) or when `availability === "near_limit"` below `threshold_ratio`,
   evaluates `exhausted` regardless of `used_ratio`, returns `user_gate_required`
   when `ask_before_switch=true`, `await_turn_fence` when fencing/release is
   incomplete, and `ready_for_lease_reacquisition` only when all preconditions hold.

## 6. Alternatives and design choices

Historical M0 decision matrix across #8778, #8782–#8784, and #8843:

| Option | Historical M0 verdict | Current disposition | Architectural trade-off |
| --- | --- | --- | --- |
| A. Ad-hoc per-CLI patches inside existing views | Rejected | Rejected | Repeats SSH error handling and quota logic across frontend hooks with no shared contract |
| B. Independent L0 Session & Quota Fabric + `apps/presentation/dashboard` embedding | Chosen | L0 fabric retained; `apps/presentation/dashboard` embedding superseded by Issue #9852 P0-1 | Delivers validated SSH/quota/handover contracts independently and remains reusable across hosts |
| C. Single-stack convergence on `apps/workbench` persistent TypeScript Daemon + unified React Web frontend | Rejected in M0 | Adopted under Issue #9852 P0-1 with Core single-owner authority | Converges daily Goal and session workflows onto one local host while enforcing Core Goal/Todo write authority and the `steward-unified-entry-v0` §5.6 single-owner promotion fence |

## 7. Safety, privacy, and compatibility

- **Default-off parity:** Absence of L0 observation payloads keeps `ssh_host_catalog_v0`
  output identical to `loopx/control_plane/status/ssh_host_catalog.py`.
- **Credential & path fail-closed:** `session_quota_fabric_contract.ts` /
  `session_quota_fabric.ts` preserves authoritative `ssh_host_catalog_v0`
  catalog entries validated by `isSafeHostAlias` (`SAFE_HOST_ALIAS`) and applies
  `assertPublicSafeFabricText` to new observation, quota, and handover fields,
  rejecting private home/SSH paths (`/Users/`, `/home/`, `/private/`, `~/`,
  `.ssh/`) and identifier-boundary-anchored credential prefixes (`sk-proj-...`,
  `sk-ant-...`, `sk_live_...`, `ghp_...`, `github_pat_...`, `Bearer ...`)
  without falsely rejecting valid OpenSSH host aliases or identifiers such as
  `desk-box`, `task-worker`, `disk-01`, `kiosk-2`, `lab.sk-integration`, or
  `sk-integration`.
- **Unknown and available window safety:** Missing/unknown and `available`
  quota observations force `handover_eligible=false` and
  `disposition="no_handover_needed"`, while `exhausted` remains handover-eligible
  even if `used_ratio < threshold_ratio`.

## 8. Migration and rollback

Each L0 contract slice — `session_quota_fabric.ts` and optional `ssh_host_catalog_v0` observation pass-through — remains purely additive and reversible via standard commit revert with no persisted schema migration required. Frontend convergence and legacy server retirement proceed under [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-1 phased delivery across V1 P0, P1, and P2 rather than adding panels to `apps/presentation/dashboard`.

## 9. Validation and acceptance

| Claim | Evidence / Command | Required result | Exclusions / Boundary |
| --- | --- | --- | --- |
| Bilingual & RFC index integrity | `python3 scripts/check_rfc_bilingual.py` and `python3 scripts/generate_rfc_status_index.py --check` | Exit `0` | Does not verify runtime behavior |
| L0 TS type safety & digest boundary | `npm run typecheck:control-plane` and `node --test tests/control_plane_ts/content_digest_single_owner.test.ts` | Exit `0`, all pass | Static contract check only |
| L0 codecs, feature-off parity, handover fencing & privacy fail-closed | `node --test tests/control_plane_ts/session_quota_fabric.test.ts` | All cases pass | Unit-level fixtures; live SSH tunnel process remains M1/M2 |
| Vocabulary convergence & public scan | `python3 examples/semantic-vocabulary-drift-smoke.py` and `loopx check` | `ok` | Does not cover downstream packages |

## 10. Operational contract

Unknown SSH or quota state never elevates privileges or triggers background
handover. Surfacing remains read-only through `ssh_host_catalog_v0` and
Goal-scoped projections; failures emit deterministic typed errors.

## 11. Normative delivery plan

Historical M0–M2 plan and P0-1 supersession mapping:

| Milestone | Shipped or planned behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| **M0 Convergence RFC + L0 Contract** | Shipped and retained: bilingual RFC (`session-and-quota-fabric-v0`) + `session_quota_fabric_contract.ts` / `session_quota_fabric.ts` + `effect_runtime_handlers.ts` wiring + `ssh_host_catalog.py` / `ssh-host-catalog.ts` pass-through + `vocabulary_v0.json` registration | Accepted M0 RFC + pre-PR baseline `45c015ffd9` | `session_quota_fabric.test.ts`, `status-source-catalog-smoke.ts`, `test_status_server_ssh_hosts.py`, `docs-governance-smoke.py`, `test_semantic_vocabulary_drift.py` | Revert registration & L0 handlers |
| **M1 Attached API & Host Provider** | Retained follow-on reusing L0 contract: generalize `codex_attached_api.py` `host_surface` routing + opt-in SSH probe wiring into `ssh_host_catalog_v0` | M0 merged | Feature-off parity test + seven SSH failure-code fixture tests | Disable provider flag |
| **M2 UI Convergence & Handover Wire-up** | Superseded by Issue #9852 P0-1 Single-Workbench Convergence: `apps/presentation/dashboard` embedding is replaced by `apps/workbench` V1 P0 foundation convergence, P1 follow-on, and P2 retirement slices defined above | Issue #9852 P0-1 V1 P0 scope | Running `apps/workbench` alone completes the daily Goal create, inspect, approve, and modify loop | Revert individual P0-1 slices |

## 12. Open decisions

| Id | Question | Owner | Recommendation | Dependent milestone |
| --- | --- | --- | --- | --- |
| D1 | Exact generalization list for non-Codex `host_surface` names in `codex_attached_api.py` | Maintainers | Resolve dynamically from registered `agent_capabilities` host surfaces | M1 |
| D2 | Default `ask_before_switch` policy for quota handover | Maintainers | Default `true`, routing to `user_gate_required` via shared Gate and `StewardInlineCards`, until operator explicitly opts into fenced auto-switch | Issue #9852 P0-1 follow-on |
