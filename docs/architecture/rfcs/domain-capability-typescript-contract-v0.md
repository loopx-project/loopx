# RFC: Unified TypeScript DomainCapability Contract and DSH/Cordis Ecosystem Interoperability over the 10% State Microkernel (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Partial implementation; the unified TypeScript `DomainCapability` contract, `DomainPackManifest` convergence, persistent `effect_runtime` manifest bridge, and migration of core built-in capabilities (`issue_fix`, `pr_review_queue`, `material_lifecycle`, `explore_scientific`, `periodic_report`, and `goal_capability_organization`) ship in this slice, while remaining legacy Python `loopx/capabilities/*` catalog consumers migrate incrementally
- **Authors / owners:** Control-plane architecture maintainers and capability maintainers
- **Created:** 2026-12-12
- **Last normative revision:** 2026-12-12
- **Implementation baseline:** `750cbbb6160f4f0e17df24f4595ec52e2419a8fe`
- **Related contracts:** [Verify Tree](verify-tree-v0.md), [TypeScript Control-Plane Migration](typescript-control-plane-migration-v0.md), [Target/Yardstick/Stride Decisions](target-yardstick-stride-decisions-v0.md), [Long-Horizon Benchmark Program](long-horizon-harness-benchmark-research-program-v0.md), [Overall Roadmap](loopx-overall-roadmap-v0.md), [Domain Capability Packs](../../product/domain-capability-packs.md), [Extensions and Capabilities](../../reference/extensions.md)
- **Language mirror:** [中文版](domain-capability-typescript-contract-v0.zh-CN.md) (semantic mirror)

## Document map and maintenance contract

Sections 1–10 define the durable design and acceptance contract; section 11 defines the normative delivery milestones and section 12 records open decisions. Appendices A–D record the non-normative execution ledger pointer, decision log, evidence registry, and rejected alternatives. Merge accepts this RFC as an active design basis; implementation maturity and default changes remain governed by verified code and acceptance rows. Keep the English and Chinese documents synchronized across all normative sections.

---

## 1. Decision summary

Establish one unified TypeScript **`DomainCapability`** contract inside `loopx/control_plane/domain_pack/` over LoopX's **10% State Microkernel**, closing the gap between outer `DomainPackManifest` security packaging and inner TypeScript capability/operator execution:

1. **Unify `DomainCapability` directly with `domain_pack/manifest.ts` (no fourth layer).** Extend `loopx/control_plane/domain_pack/` so runtime capability definitions (`DomainCapabilityDefinition`) and outer BYOC/distribution manifests (`DomainPackManifest`, `loopx_domain_pack_manifest_v0`) share one canonical TypeScript authority and deterministic `DomainPackCapabilityDecl` synthesis rather than maintaining disconnected Python catalogs, flat opcode tables, and cold-spawned CLI shims.
2. **Standardize four domain-translation facets while keeping 100% of control authority in the 10% State Microkernel.** Every `DomainCapabilityDefinition` expresses up to four typed facets: (a) compact, fingerprint-deduplicated `DomainState` schema boundaries; (b) pure/bounded operations and non-escalating `KernelTransitionProposal` translations into the microkernel's four generic primitives (`advancement_task`, `continuous_monitor`, `user_gate`, `no_followup`); (c) declarative mounting of `AcceptanceTree` (`GateNode` M1 prerequisites + `MetricNode` ratchets) and the four non-neuroscientific methodology operators (`scoped_yardstick_fidelity`, `counterfactual_continuation`, `checkpoint_ratchet` / `trajectory_plateau`, and `evolutionary_population`); and (d) read-only frontstage and bounded `AgentContextProvider` projections.
3. **Adopt declarative IoC metadata and scoped disposal from `@deepseek-ai/cordis` (`dsh-loopx-plugin`), while rejecting shared mutable kernel `Context` and external Core dependencies.** Borrow Cordis's declarative `inject` dependency vector, quiet feature-off activation, deterministic `dispose` scope lifecycle, and `host`/`client` surface separation as pure TypeScript patterns, while strictly forbidding in-process shared mutable `ctx` access to kernel state (`SYS-1`–`SYS-4`) and keeping `@deepseek-ai/*` dependencies isolated inside `packages/dsh-loopx-plugin`.
4. **Keep `DomainCapability` strictly orthogonal to `HostHarnessCapabilities`.** `HostHarnessCapabilities` adapts *where* a session executes (`BoundaryCLI`, `OrchestratedApp`, `InTree` across Codex, Claude Code, Antigravity, Pi, and DSH); `DomainCapability` defines *harness-neutral domain translation* that executes identically across all hosts.
5. **Enforce net glue subtraction via real built-in capability convergence.** Induce and ship the contract over real built-in capabilities (`issue_fix`, `pr_review_queue`, `material_lifecycle`, `explore_scientific`, `periodic_report`, and `goal_capability_organization`), retiring scattered hand-written capability opcodes in `effect_runtime_handlers.ts` and cold-spawn `node manifest.ts --action` subprocess boilerplate in `domain_pack_manifest.py`. This RFC grants no new Goal, merge, external-write, or autonomous-launch authority.

## 2. Problem and motivation

Under LoopX's W1 architecture (`10% State Microkernel × Domain Capability & AcceptanceTree`), `AcceptanceTree` unified static governance invariants, Goal acceptance criteria, and quantitative metric ratchets. However, the **Domain Capability** half remained split across three disconnected surfaces:

1. **Outer manifest shell without runtime semantics (`loopx/control_plane/domain_pack/manifest.ts`).** `DomainPackManifest` (`loopx_domain_pack_manifest_v0`) and `packages/loopx-domain-pack-reference` validate package digests, VerifyTree bindings, and `LOOPX_BYOC_ZERO_EGRESS=1` isolation, yet only expose toy array samples (`[3, 4, 6]`) via Python wheel scaffolding and cold-spawn a fresh Node.js process per manifest validation call in `loopx/control_plane/domain_pack_manifest.py`.
2. **Fifty-nine flat TypeScript modules wired by ad-hoc string opcodes (`loopx/control_plane/capabilities/*.ts` + `effect_runtime_handlers.ts`).** Real built-in capabilities—such as `issue_fix` (`issue_fix_monitor_reconciliation.ts`), `pr_review_queue` (`pr_review_order.ts`, `pr_review_approval_closeout.ts`), `material_lifecycle` (`material_wave_ranking.ts`), and `explore` / `benchmark_toolkit` coupled with the four non-neuroscientific operators (`yardstick_fidelity.ts`, `counterfactual_continuation.ts`, `checkpoint_ratchet.ts` / `trajectory_plateau.ts`, `evolutionary_search.ts` / `stage_methodology_operator.ts`)—were registered one-by-one as raw string literals inside `effect_runtime_handlers.ts`, while capability metadata lived separately in Python (`loopx/capabilities/catalog.py`, `loopx/domain_packs/*.py`). No shared TypeScript contract checked non-escalation, connected domain outputs to `KernelTransitionProposal` primitives, or linked capabilities to `AcceptanceTree` and scientific operators.
3. **Unassessed plugin ecosystem boundary (`packages/dsh-loopx-plugin`).** `dsh-loopx-plugin` integrates LoopX with DeepSeek Harness (DSH) on `@deepseek-ai/cordis` (`inject`, `apply(ctx)`, `ctx.effect` disposal, `cordis.patch.yml`, and `host`/`client` dual exports), plus an L1 shadow observer (`dsh-session-events`). Without an explicit architectural contract comparing Cordis/DSH plugins against LoopX's CAS microkernel, contributors risk either duplicating domain logic inside host plugins or importing mutable in-process plugin patterns that violate LoopX's transactional authority invariants.

### Invariants

- **I1 — Microkernel single authority (`SYS-1`, `SYS-2`, `SYS-3`):** Only the 10% State Microkernel (`AuthorityStore` CAS transactions, `task_lease_v0` with `lease_epoch` fencing, quota admission, `Owner Gate`, and once-only `Turn` settlement) owns `Goal` and `Todo` lifecycle mutations. A `DomainCapability` never mutates kernel stores directly and never mints execution, Goal, or merge authority.
- **I2 — Mechanical non-escalation (`SYS-4`, `SYS-6`):** Every capability operation and transition proposal is validated against a fail-closed non-escalation guard rejecting forbidden authority keys (`should_run`, `normal_delivery_allowed`, `lease_granted`, `gate_override`, `admin_bypass`, `execution_authorized`) and any `grants_goal_authority: true` or `grants_merge_authority: true` claim.
- **I3 — Orthogonal Domain vs. Host axes:** `DomainCapability` definitions import zero host-specific session drivers (`Codex`, `Claude Code`, `Antigravity`, `DSH`), and host adapters (`packages/dsh-loopx-plugin`, `loopx/hosts/*`) embed zero domain-specific scoring or transition truth.
- **I4 — Zero external runtime dependencies in LoopX Core:** `loopx/control_plane/` executes on stock Node.js 24 (`--experimental-strip-types`) with zero `@deepseek-ai/*` or third-party npm runtime dependencies.
- **I5 — Read-only projection purity (`SYS-5`, `SYS-6`):** Frontstage projections declare and enforce `writes_source_state: false`, `creates_parallel_state_machine: false`, and `external_writes_performed: false`, omitting raw logs, credentials, and machine-private local paths.

## 3. Scope and non-goals

### In scope

- Architectural evaluation and boundary rules comparing `@deepseek-ai/cordis` (`dsh-loopx-plugin`) and peer TypeScript plugin models against LoopX's 10% State Microkernel.
- Unified TypeScript `DomainCapability` contract (`loopx/control_plane/domain_pack/capability_contract.ts`) converged with `DomainPackManifest` (`loopx/control_plane/domain_pack/manifest.ts`), `AgentContextProvider` (`agent_context.ts`), `AcceptanceTree`, and the four non-neuroscientific operators.
- Bottom-up convergence of real built-in capabilities (`issue_fix`, `pr_review_queue`, `material_lifecycle`, `explore_scientific`, `periodic_report`, `goal_capability_organization`) in `loopx/control_plane/domain_pack/builtin_capabilities.ts`.
- Replacement of scattered capability/manifest opcodes in `effect_runtime_handlers.ts` and retirement of cold-spawn Node subprocess boilerplate in `loopx/control_plane/domain_pack_manifest.py` and `manifest.ts`.

### Non-goals

- Moving `Todo` claim/lease, quota admission, `Turn` settlement, or `Owner Gate` adjudication out of the 10% State Microkernel into plugins.
- Merging `HostHarnessCapabilities` (`loopx/hosts/*`, `packages/dsh-loopx-plugin` Driver/GoalBar) into `DomainCapability`.
- Adding `@deepseek-ai/cordis` or `@deepseek-ai/dsh` dependencies to root `package.json` or `loopx/control_plane/`.
- Renaming or breaking existing Python CLI entrypoints (`loopx capability list`, `loopx issue-fix`, `loopx pr-review`, `loopx explore`) or existing `effect_runtime` wire method names consumed by Python adapters.

## 4. Current-system contract

On baseline `750cbbb6160f4f0e17df24f4595ec52e2419a8fe`:

- **Outer DomainPack validation (`loopx/control_plane/domain_pack/manifest.ts` & `external_event_ledger.ts`):** Validates `loopx_domain_pack_manifest_v0` manifests (`DomainPackCapabilityDecl` with `operator | verifier | adapter | connector`, `verify_tree_pack`, `external_event_ledger`, `byoc_policy`, and `authority_policy`) and `loopx_domain_pack_qualification_v0` receipts. Python callers in `loopx/control_plane/domain_pack_manifest.py` cold-spawn `node --experimental-strip-types manifest.ts --action validate|qualify` via `subprocess.run` on every call.
- **Control-plane capability policies (`loopx/control_plane/capabilities/*.ts`):** Fifty-nine TypeScript modules implement deterministic domain reducers and scientific operators (including `issue_fix_monitor_reconciliation.ts`, `pr_review_order.ts`, `pr_review_approval_closeout.ts`, `material_wave_ranking.ts`, `periodic_report_progress.ts`, `goal_capability_organization.ts`, `yardstick_fidelity.ts`, `counterfactual_continuation.ts`, `checkpoint_ratchet.ts`, `trajectory_plateau.ts`, `evolutionary_search.ts`, and `stage_methodology_operator.ts`). `loopx/control_plane/effect_runtime_handlers.ts` binds their opcodes individually in a monolithic `Map`.
- **Coordinator context hooks (`loopx/control_plane/agent_context.ts`):** `projectAgentContext` runs in-process `AgentContextProvider` hooks (`before_plan`, `before_delegate`, `after_delegate_result`) under strict `2,048`-byte per-contribution and `3,072`-byte packet budgets (`authority: "guidance_only"`).
- **DSH plugin (`packages/dsh-loopx-plugin`):** Ships an optional Cordis-based host package (`dsh-loopx-plugin`) with four decoupled surfaces (`loopx-goalbar` Host + `./client` Web UI, `loopx-init-command`, `loopx-driver`, and default-off `loopx-shadow-observer` implementing `reliability-diagnostics` provider `dsh-session-events`).

## 5. Proposed architecture

### Ownership and authority

`loopx/control_plane/domain_pack/` is the single TypeScript owner for both **static DomainPack manifest qualification** (`manifest.ts`) and **semantic `DomainCapability` contracts, transition proposal validation, and built-in capability registration** (`capability_contract.ts`, `builtin_capabilities.ts`, `index.ts`).

The four-layer runtime division of responsibility is strictly preserved:

| Layer | Single Owner | Owns | Explicitly Excluded Authority |
| --- | --- | --- | --- |
| **10% State Microkernel** | `AuthorityStore`, `todos/`, `quota/`, `turn_driver/`, `goals/acceptance_authority.ts` | `Goal` / `Todo` state, `task_lease_v0` (`lease_epoch`), quota/spend, `Owner Gate`, once-only `Turn` settlement | Domain-specific GitHub PR, material wave, or ML metric heuristics |
| **`DomainCapability`** | `loopx/control_plane/domain_pack/` + domain modules in `capabilities/` | Compact `DomainState` reduction, typed `KernelTransitionProposal` generation, `AcceptanceTree` & scientific-operator binding, read-only frontstage projection | Direct kernel store writes, lease/gate bypass, credential storage, raw external I/O |
| **Provider / Extension** | `loopx/extensions/*`, `packages/*` | Replaceable external system reads, authenticated writes with remote readback receipts, installation/doctor lifecycle | Domain transition policy, Goal/Todo ownership |
| **Host Harness Adapter** | `loopx/hosts/*`, `packages/dsh-loopx-plugin` | Session transport, turn-boundary wakeups, `KeepRaw` / `FoldToReceipt` host hooks, loopback UI embedding | Domain policy truth, parallel Goal/Todo state |

### State model and schema

`capability_contract.ts` defines `DOMAIN_CAPABILITY_CONTRACT_SCHEMA_VERSION = "loopx_domain_capability_contract_v0"` with four typed facets and Cordis-inspired declarative `inject` metadata:

1. **Identity, `DomainPack` alignment & declarative `inject`:**
   - `capability_id`, `pack_id`, `version`, `title`, `kind` (`DomainPackCapabilityKind`: `"operator" | "verifier" | "adapter" | "connector"`), `entrypoint` (safe repo-relative module path validated by the same rules as `DomainPackCapabilityDecl`), `autonomy_ceiling` (`"suggest_only" | "advisory" | "delivery"`), `side_effect` (`DomainPackSideEffectMode`), `requires_network: boolean`.
   - `inject`: `{ readonly runtime_capabilities: readonly string[]; readonly scientific_operators: readonly ScientificOperatorId[]; readonly context_phases: readonly AgentContextPhase[] }` — pure declarative dependency vector with feature-off silence when prerequisites are absent.
2. **Facet 1 — Compact `DomainState` specification (`domain_state`):**
   - Declares `stream_ids`, `stable_key_fields`, `idempotency_fingerprint_field`, and enforced `forbidden_fields` (always unioned with raw payload, credential, local-path, and kernel-lease field denylists so domain state never duplicates `claimed_by`, `task_lease`, or `quota`).
3. **Facet 2 — Operations & non-escalating `KernelTransitionProposal` translation (`operations` & `propose_transitions`):**
   - Each `DomainCapabilityOperation` binds an `effect_runtime` `opcode`, `side_effect`, and pure/bounded `handler`.
   - `propose_transitions` translates domain outputs into a bounded envelope (`loopx_domain_transition_batch_v0`) of `KernelTransitionProposal` items restricted to the four microkernel primitives:
     - `advancement_task` (proposes a bounded `todo_item_v0` work unit with `action_kind`, `target_key`, `required_write_scopes`, `required_capabilities`);
     - `continuous_monitor` (proposes an idempotent grouped or target-keyed watch with `target_key`, `cadence`, `result_hash`, `material_change`, `monitor_operation: "add" | "observe" | "reactivate" | "complete" | "unchanged"`);
     - `user_gate` (proposes an explicit human decision blocker with `decision_scope`, `blocking_reason`, `verification_check`);
     - `no_followup` (proposes terminal or quiet no-op closeout with `reason_code`, `evidence_summary`).
   - Every operation output and transition batch is checked by `assertNonEscalatingCapabilityOutput`, guaranteeing `grants_goal_authority: false`, `grants_merge_authority: false`, and `grants_execution_authority: false`.
4. **Facet 3 — `AcceptanceTree` & Four Non-Neuroscientific Operators mounting (`scientific_operators` & `acceptance_tree_binding`):**
   - Typed binding to LoopX's four canonical non-neuroscientific operators (plus companion stage operators in `stage_methodology_operator.ts`):
     1. `scoped_yardstick_fidelity` (`yardstick_fidelity.ts`): multi-point Kendall $\tau_b$ / Spearman $\rho$ rank concordance and frontier bias-cliff detection between fast proxy and solver-isolated authoritative Yardsticks;
     2. `counterfactual_continuation` (`counterfactual_continuation.ts`): same-checkpoint isolated counterfactual pair evaluation $\tau_B(s; a, a_0, \pi)$ with future-leakage guards and 5-D marginal cost accounting;
     3. `checkpoint_ratchet` (`checkpoint_ratchet.ts` + `trajectory_plateau.ts`): self-calibrating plateau detection, content-addressed Git-tree incumbent ratchet, and dead-end exclusion ledger;
     4. `evolutionary_population` (`evolutionary_search.ts` + `stage_methodology_operator.ts`): mechanism-island elite selection, orthogonal crossover pairing, and Goodhart proxy quarantine.
   - `acceptance_tree_binding` declares how capability gates and quantitative metrics map onto `AcceptanceTree` (`GateNode` M1 behavior-before-efficiency prerequisites and `MetricNode` ratchets) without bypassing `SYS-9` Asymmetric Turn-0 / `Owner Gate` rules.
5. **Facet 4 — Read-only frontstage & coordinator context projection (`project_frontstage` & `context_providers`):**
   - `project_frontstage` returns `DomainFrontstageProjection` (`loopx_domain_frontstage_projection_v0`) with mandatory literal flags `writes_source_state: false`, `creates_parallel_state_machine: false`, `external_reads_performed: false`, `external_writes_performed: false`.
   - `context_providers` exposes `AgentContextProvider[]` directly consumable by `projectAgentContext` (`agent_context.ts`).

### Command or event lifecycle

1. **Compile-time & registration verification:** `createDomainCapabilityRegistry(capabilities)` validates unique `capability_id` and `opcode` ownership, safe relative `entrypoint` paths, valid scientific-operator references, and exact structural compatibility with `DomainPackCapabilityDecl` (`synthesizeDomainPackCapabilities` round-trips cleanly through `validateDomainPackManifest`).
2. **Guarded `effect_runtime` dispatch:** `createEffectHandlersFromDomainCapabilities(registry)` mounts all capability `operations` plus generic introspection endpoints (`domain_capability.catalog`, `domain_capability.propose_transitions`, `domain_capability.project_frontstage`, `domain_pack.manifest.validate`, `domain_pack.manifest.qualify`). Every invocation passes through `assertNonEscalatingCapabilityOutput` before returning across the RPC boundary.
3. **Scoped lifecycle disposal:** `activateDomainCapabilityScope(registry, { capabilityIds, availableRuntimeCapabilities })` checks declared `inject.runtime_capabilities` fail-closed (returning inactive reason codes without throwing or starting partial work when prerequisites are absent) and returns a deterministic `dispose()` handle that runs registered teardown callbacks in reverse registration order (LIFO).

### Provider or extension contract and DSH interoperability bridge

`packages/dsh-loopx-plugin` interoperates with `DomainCapability` through two strict one-way bridges rather than shared in-process state:

- **Host Event -> Domain Observation (`dsh-session-events` provider):** `dsh-loopx-plugin/observer` consumes read-only Cordis `session/*` events and flushes public-safe `reliability_observer_envelope_v0` NDJSON records (`outbound_endpoints: []`, `observation_entered_worker_context: false`, `observation_entered_scheduler_inputs: false`), which LoopX capabilities ingest as external observations.
- **Domain Projection -> Host Client (`GoalBar` / Workbench):** `dsh-loopx-plugin` reads fixed-argv CLI / loopback projections produced by `DomainCapability` frontstage projectors without embedding a second copy of domain transition rules.

## 6. Alternatives and design choices: DSH / Cordis ecosystem comparison

We audited `@deepseek-ai/cordis` (`4.1.0`, powering `packages/dsh-loopx-plugin` and Koishi-family TypeScript plugin trees) alongside VS Code Extension Host and MCP server patterns against LoopX invariants `I1`–`I5`:

| Mechanism in DSH / `@deepseek-ai/cordis` | Ecosystem strength | LoopX W1 Disposition | Architectural rationale & boundary |
| --- | --- | --- | --- |
| Declarative service dependency array (`export const inject = [...]`) | Prevents plugins from running before prerequisites settle; makes dependency graphs statically inspectable | **Adopt (pure TS metadata)** | Expressed as `inject: { runtime_capabilities, scientific_operators, context_phases }` on `DomainCapabilityDefinition` with quiet feature-off behavior when prerequisites are missing |
| Scoped effect & deterministic teardown (`ctx.effect(() => () => dispose())`) | Guarantees clean hot-disable and module replacement without zombie timers or crashing the host | **Adopt (pure disposable scope)** | Expressed via `activateDomainCapabilityScope()` LIFO `dispose()` handles for ephemeral runtime hooks without mutating persisted Goal authority |
| Declarative multi-row composition (`cordis.patch.yml`) & default-off subpath rows (`./observer`) | Isolates passive L1 observers from active drivers (`observer.ts` cannot call `agent.send`) | **Adopt & Interoperate** | Mirrors `DomainCapability` autonomy ceilings (`suggest_only` / `advisory` / `delivery`) and `DomainPackManifest` capability tables |
| Dual `host` + `client` package exports with separate `tsconfig` and wire allowlist (`goalbar/protocol.ts`) | Ships backend handlers and read-only UI slot views in one versioned unit while preventing Node/credential leaks into browser bundles | **Adopt & Interoperate** | Separates `operations` from browser-safe `project_frontstage` (`writes_source_state: false`) and pure methodology operators (`zero node:* imports`) |
| Shared mutable in-process `Context` (`ctx`) service graph & event-bus mutation | Convenient for single-process chat bots where plugins freely mutate shared state | **Reject for Kernel State (`I1`, `I2`)** | Directly violates `SYS-1`–`SYS-3`: an in-process plugin mutating `ctx` bypasses `AuthorityStore` CAS revisions, `lease_epoch` fencing, and once-only `Turn` settlement |
| Runtime dependency on `@deepseek-ai/cordis` / `@deepseek-ai/dsh` (`0.2.2-rc.*`) inside Core | Zero glue inside DSH-only packages | **Reject in Core (`I4`); Keep in `packages/dsh-loopx-plugin`** | LoopX Core must stay harness-neutral and zero-external-npm-dependency across Codex, Claude Code, Antigravity, Pi, and DSH |
| Fourth "Plugin Framework" directory alongside `capabilities/`, `domain_packs/`, and `extensions/` | Superficially familiar plugin folder | **Reject (Subtraction Gate)** | Creates wrapper bloat; unifying directly inside `loopx/control_plane/domain_pack/` converges outer manifest security with inner TS execution |

## 7. Safety, privacy, and compatibility

- **Default-off and feature-off parity:** Existing `effect_runtime` opcodes (`capabilities.issue_fix.monitor_reconciliation.plan`, `capabilities.pr_review.*`, `material_lifecycle.plan_wave_rerank`, `capabilities.periodic_report.*`, `explore.*.evaluate`, `methodology.operators.*`) preserve 100% identical request/response JSON schemas while gaining automatic non-escalation output verification. Disabled or unconfigured capabilities emit zero context bytes and zero transitions.
- **Authorization and authority ceiling:** `DomainCapability` declarations enforce `grants_goal_authority: false` and `grants_merge_authority: false` at registration time and `grants_execution_authority: false` at runtime output check time. `external_gated` capabilities continue to require `require_explicit_owner_gate_for_external_writes: true` in `DomainPackManifest`.
- **Public/private boundary:** `DomainState` specs and `project_frontstage` guards forbid raw payloads, credentials, and `local_path` fields, aligning with `findForbiddenLocalPathKey` in `manifest.ts` and `FORBIDDEN_PRIVATE_KEYS` in `decision_context_hook.ts`.

## 8. Migration and rollback

1. **Bottom-up convergence (this slice):** Register six real built-in capabilities spanning four heterogeneous families (`issue_fix`, `pr_review_queue`, `material_lifecycle`, `explore_scientific` with the four non-neuroscientific operators, `periodic_report`, and `goal_capability_organization`) in `loopx/control_plane/domain_pack/builtin_capabilities.ts`; mount all their opcodes plus `domain_pack.manifest.{validate,qualify}` through `createBuiltinDomainCapabilityEffectHandlers()` in `effect_runtime_handlers.ts`; and switch `loopx/control_plane/domain_pack_manifest.py` from per-call `subprocess.run(["node", ...])` spawning to persistent `effect_runtime_result` dispatch, deleting the redundant `runCli` block in `manifest.ts`.
2. **Incremental Python catalog convergence (subsequent slices):** Remaining metadata-only entries in `loopx/capabilities/catalog.py` can project from or cross-check against `domain_capability.catalog` without breaking `loopx capability list`.
3. **Rollback:** Pure TypeScript control-plane and adapter refactor with zero persisted `AuthorityStore` schema changes; single-commit revertible without data migration.

## 9. Validation and acceptance

| Claim | Test or evidence | Required result | Boundary / exclusions |
| --- | --- | --- | --- |
| `DomainCapabilityRegistry` enforces unique IDs/opcodes, safe relative entrypoints, and lossless `DomainPackManifest` (`loopx_domain_pack_manifest_v0`) synthesis | `node --experimental-strip-types --test tests/control_plane_ts/domain_capability_contract.test.ts` | All built-in packs synthesize valid `DomainPackManifest` records (`ok: true, violations: []`) and reject duplicate/traversal/escalating specs | Deterministic TS unit conformance |
| Mechanical non-escalation guard rejects capability outputs or transition proposals carrying forbidden kernel authority keys | `tests/control_plane_ts/domain_capability_contract.test.ts` | Smuggled `should_run`, `lease_granted`, `gate_override`, `admin_bypass`, or `execution_authorized` fails closed with `EffectRuntimeRequestError` | Proves `I1`/`I2` boundary at RPC exit |
| Real heterogeneous built-in capabilities (`issue_fix`, `pr_review_queue`, `material_lifecycle`, `explore_scientific` with 4 non-neuroscientific operators) execute and translate into typed `KernelTransitionProposal` & read-only `DomainFrontstageProjection` | `tests/control_plane_ts/domain_capability_contract.test.ts` + `tests/control_plane_ts/material_wave_ranking.test.ts` | 100% wire parity on existing opcodes plus verified `continuous_monitor` / `user_gate` / `advancement_task` / `no_followup` proposals and `writes_source_state: false` projections | Covers 6 real built-in capabilities across 4 families |
| Python `domain_pack_manifest.py` validates and qualifies manifests through persistent `effect_runtime` with zero cold-spawn CLI glue | `uv run --extra test python -m pytest -q tests/control_plane/test_domain_pack_manifest_adapter.py` | 100% pass on roundtrip, live BYOC zero-egress probe, fail-closed OS guard, and `local_path` leak rejection | Local `effect_runtime` daemon path |
| Bilingual RFC & index integrity | `scripts/check_rfc_bilingual.py` & `scripts/generate_rfc_status_index.py --check` | Exit code `0` with synchronized EN/ZH sections and `STATUS.md` / `STATUS.zh-CN.md` | Structural parity; human review verifies prose semantics |

## 10. Operational contract

- **Observability:** `domain_capability.catalog` returns deterministic public-safe descriptors of all registered built-in capabilities, their bound opcodes, mounted scientific operators, `AcceptanceTree` roles, and synthesized `DomainPackManifest` digests.
- **Typed failures:** Malformed inputs, unknown capability IDs, missing injected prerequisites, or non-escalation violations raise typed `EffectRuntimeRequestError` codes without echoing sensitive caller payloads.
- **Capacity limits:** Bounded transition batches (`<= 64` proposals per call), frontstage summaries (`<= 16,384` UTF-8 bytes), and coordinator context contributions (`<= 2,048` UTF-8 bytes via `agent_context.ts`).

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| M0 | Unified TypeScript `DomainCapability` contract in `loopx/control_plane/domain_pack/`, DSH/Cordis ecosystem comparison RFC, convergence of 6 real built-in capabilities (including 4 non-neuroscientific operators), `effect_runtime_handlers.ts` registry mounting, and persistent `effect_runtime` cutover for `domain_pack_manifest.py` | Accepted W1 architecture scope and baseline `750cbbb6160f4` | `domain_capability_contract.test.ts`, `domain_pack_manifest.test.ts`, `test_domain_pack_manifest_adapter.py`, `check_rfc_bilingual.py`, and `loopx canary premerge` pass | Revert M0 commit; zero persisted store migration |
| M1 | Cross-check Python `loopx/capabilities/catalog.py` against `domain_capability.catalog` and migrate remaining `loopx/domain_packs/ml_experiment.py` reducers into TS `DomainCapability` definitions | M0 merged on `main` | Parity smoke across `loopx capability list` and `ml-experiment` CLI commands | Revert M1 adapter cutover |
| M2 | Optional third-party BYOC `DomainPack` TypeScript capability loader under `LOOPX_BYOC_ZERO_EGRESS=1` isolated worker processes | M0 + OS-level zero-egress sandbox profile | Out-of-tree BYOC pack passes `qualifyDomainPackExecution` and `AcceptanceTree` Tier-2 sealed evaluation | Disable external loader flag |

## 12. Open decisions

1. **OD-1 — External third-party TypeScript `DomainCapability` worker sandboxing (Owner: control-plane security maintainers, target: M2):** Should third-party BYOC TypeScript `DomainCapability` modules run inside a dedicated Node.js permission-model child worker (`--permission`) or strictly via container/OS loopback isolation (`LOOPX_BYOC_ZERO_EGRESS=1`)? *Recommendation:* Require OS-level `LOOPX_BYOC_ZERO_EGRESS=1` for untrusted/customer BYOC packs and keep in-process `effect_runtime` registration strictly limited to first-party built-in capabilities until M2 qualification.

---

## Appendix A: Execution ledger (non-normative)

Dated execution checkpoints for this RFC live under [`ledger/domain-capability-typescript-contract-v0/`](ledger/README.md) when recorded.

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Normative sections changed |
| --- | --- | --- | --- | --- |
| 2026-12-12 | Converge TypeScript `DomainCapability` directly with `loopx/control_plane/domain_pack/` over the 10% State Microkernel; borrow Cordis `inject` / scoped `dispose` / dual-surface patterns while rejecting shared mutable `ctx` and Core `@deepseek-ai/*` dependencies | Control-plane architecture maintainers (W1 mainline) | Standalone Cordis kernel rewrite; fourth `plugins/` abstraction layer; status-quo flat opcode table | Sections 1–12 (initial RFC) |

## Appendix C: Evidence registry

| Evidence id | Claim | Baseline / environment | Artifact or command | Result | Privacy / validity boundary |
| --- | --- | --- | --- | --- | --- |
| E1 | Built-in `DomainCapability` registry, non-escalation guard, `DomainPackManifest` synthesis, 4 scientific-operator bindings, and real capability transitions (`issue_fix`, `pr_review_queue`, `material_lifecycle`, `explore_scientific`) | `750cbbb6160f4` / Node.js 24 + Python 3.11+ | `node --experimental-strip-types --test tests/control_plane_ts/domain_capability_contract.test.ts` | pass | Public-safe deterministic fixtures |
| E2 | Persistent `effect_runtime` bridge for `domain_pack_manifest.py` after retiring cold-spawn CLI glue | `750cbbb6160f4` / pytest | `uv run --extra test python -m pytest -q tests/control_plane/test_domain_pack_manifest_adapter.py` | pass | Local loopback `effect_runtime` |

## Appendix D: Rejected or superseded alternatives

1. **Adopting `@deepseek-ai/cordis` directly as LoopX Core's internal capability container:** Rejected because Cordis's primary abstraction is a shared mutable in-process `Context` object (`ctx`) and prerelease `@deepseek-ai/*` peer graph; granting domain plugins direct mutable `ctx` handles would allow bypassing `AuthorityStore` CAS revisions, `task_lease` generation fencing, and `Owner Gate` invariants (`SYS-1`–`SYS-4`).
2. **Adding a fourth `loopx/plugins/` directory beside `capabilities/`, `domain_packs/`, and `extensions/`:** Rejected under LoopX's Bitter-Lesson subtraction gate—`loopx/control_plane/domain_pack/` already owns `DomainPackManifest`, so unifying runtime `DomainCapability` semantics there eliminates an entire layer of duplicate manifest translation.
