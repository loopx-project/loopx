# VerifyTree Checkpoint: Unified Top-Down Tree Spine, Long-Horizon RSI Coupling, and TypeScript `DomainVerifyTreePack` Architecture (2026-12-06)

- **Date:** 2026-12-06
- **RFC:** [Verify Tree: Layered Verification for Semantic State Machines and System Evolution (v0)](../../verify-tree-v0.md)
- **Language mirror:** [中文版](2026-12-06-unified-ts-tree-and-domain-pack-architecture.zh-CN.md)
- **Baseline:** `f9d5c99f23759` (`origin/main`, incorporating [PR #10290](https://github.com/loopx-project/loopx/pull/10290) and [PR #10292](https://github.com/loopx-project/loopx/pull/10292))

## 1. Unified Top-Down VerifyTree (`Tree Spine + Shared Invariant Ref-DAG`)

To prevent product journeys, control-plane kernel rules, and long-horizon Recursive Self-Improvement (RSI) benchmarks from drifting into disconnected test silos, LoopX unifies them into one top-down **Tree Spine + Shared Invariant Ref-DAG**. Product outcomes and journeys form the readable hierarchy (`L0 -> L1 -> L2 -> L3 -> L4`), while cross-cutting system invariants (`SYS-1`–`SYS-8`) live once in a shared registry and attach to journeys via typed DAG `invariant_refs` without copy-paste duplication. Every node carries an explicit delivery maturity tag—`qualified_on_main`, `candidate_in_review`, or `planned_gap`—so unmerged pull requests and proposed packages are never overstated as shipped `main` defaults.

```text
L0 Root North-Star Outcome: Deliver independently verified outcomes within bounded budgets and minimal human attention
├── Global Meta-Invariants
│   ├── M1 [Behavior-Before-Efficiency]: Deterministic safety/recovery gates strictly precede cost/efficiency attribution
│   │                                    (<5% control-plane tax target; failed mandatory leaves degrade metrics to diagnostic_only)
│   ├── M2 [Zero-Ceremony & Subtraction]: git-init-grade entry; Bitter-Lesson subtraction deletes superseded shims/twins under Loop 3
│   └── M3 [Write-Boundary Isolation]: Solver agents cannot mutate adjudicating verifiers, held-out sets, or public/private boundary scans
│
├── L1 Domain 1: Workbench Chat
│   ├── L2 J01: Zero-config startup, single-daemon loopback Core reuse & pointer-based local session import [partial: qualified_on_main + planned_gap]
│   │   ├── L3 Product Invariants: loopback single-daemon reuse; read-only pointer import without transcript duplication
│   │   ├── L3 Shared Refs: -> SYS-1, SYS-6, SYS-8
│   │   └── L4 Leaves: public L0/L1 CLI startup & projection probes [qualified_on_main / planned_gap: full packaged E2E]
│   └── L2 J02: Multi-host streaming chat, in-flight Stop/Steer/Queue & prefix-preserving Fork [partial: qualified_on_main + planned_gap]
│       ├── L3 Product Invariants: exact session/turn fence on Stop; prefix-preserving Fork shares immutable parent prefix without unnecessary re-inference
│       ├── L3 Shared Refs: -> SYS-1, SYS-2, SYS-3, SYS-5
│       └── L4 Leaves: public L0/L1 turn-claim & context-delivery probes [qualified_on_main / planned_gap: live multi-host UI E2E]
│
├── L1 Domain 2: Workbench Loop
│   ├── L2 J03: Session-to-Goal promotion, supervision bar & inline typed approval gates [partial: qualified_on_main + planned_gap]
│   │   ├── L3 Product Invariants: zero-loss session-to-Goal promotion; inline approval gates bind exact action/revision authority
│   │   ├── L3 Shared Refs: -> SYS-1, SYS-2, SYS-4, SYS-6
│   │   └── L4 Leaves: public L0/L1 coordination & typed gate contract probes [qualified_on_main / planned_gap: full inline UI E2E]
│   ├── L2 J04: Dual-lane foreground chat + background governed native_turn with unobstructed /stop [partial: qualified_on_main + planned_gap]
│   │   ├── L3 Product Invariants: foreground chat never deadlocks background native_turn; /stop preempts dispatch and fences stale writeback
│   │   ├── L3 Shared Refs: -> SYS-1, SYS-2, SYS-3, SYS-4, SYS-7
│   │   └── L4 Leaves: Turn recovery TLA+/File/SQLite suites + public L0/L1 turn-driver/quota probes [qualified_on_main / planned_gap: packaged UI replay]
│   └── L2 J05: Sandboxed read-only artifact review (zero read-side mutation) & multi-arm Explore comparison [partial: qualified_on_main + planned_gap]
│       ├── L3 Product Invariants: isolated Origin + strict CSP prevent credential/DOM exfiltration; read-only Explore preserves arm provenance
│       ├── L3 Shared Refs: -> SYS-1, SYS-4, SYS-6
│       └── L4 Leaves: public L0/L1 projection & readback checks [qualified_on_main / planned_gap: browser sandbox visual gate]
│
├── L1 Domain 3: Lark / Feishu Collaboration
│   ├── L2 J06: Repo-external IM bridge loopback connect & dual-surface confirmed listening parity [qualified_on_main / planned_gap: packaged desktop parity]
│   │   ├── L3 Product Invariants: registration != listening; Workbench and IM surfaces report identical confirmed vs. unconfirmed bridge state
│   │   ├── L3 Shared Refs: -> SYS-1, SYS-6, SYS-8
│   │   └── L4 Leaves: public L0/L1 CLI/portable probes + external private L2 pack (loopx-core-deep)
│   ├── L2 J07: Isolated channel/thread routing, low-noise milestone emission & active-worker deduplication [partial: qualified_on_main + planned_gap]
│   │   ├── L3 Product Invariants: isolated channel/thread/DM routing; concise milestone updates; concurrent mention deduplication on active workers
│   │   ├── L3 Shared Refs: -> SYS-1, SYS-2, SYS-4, SYS-7
│   │   └── L4 Leaves: public L0/L1 coordination/projection probes + external private L2 pack (loopx-core-deep)
│   └── L2 J08: In-flight steering, single-use claim gate & post-archive exact-audience original-route return [partial: qualified_on_main + planned_gap]
│       ├── L3 Product Invariants: single-use callback claim token; archived/switched sessions still deliver to exact permitted audience on original route
│       ├── L3 Shared Refs: -> SYS-2, SYS-3, SYS-4, SYS-6
│       └── L4 Leaves: OperationDeliveryJournalRoute.lean + public L0/L1 coordination probes + external private L2 pack (loopx-core-deep)
│
├── L1 Domain 4: Global Steward (DOM-D)
│   ├── L2 J09: Cross-Goal truthful triage (user_gate / user_action / agent_work / unverified_dependency) & scoped handoff dispatches [qualified_on_main]
│   │   ├── L3 Product Invariants: stale todos never fabricate owner merge/approval asks; per-recipient scoped briefs & independent receipts (no batch completion inference)
│   │   ├── L3 Subsystem Branches: -> S1..S6 (Steward capture/delta/source-binding/not_read/boilerplate/token ratchet) [qualified_on_main]
│   │   ├── L3 Shared Refs: -> SYS-1, SYS-4, SYS-6, SYS-7
│   │   └── L4 Leaves: Steward*.lean + public L0/L1 coordination/context/projection probes + external private L2 pack (loopx-core-deep)
│   └── L2 J10: Zero-spend quiet continuous_monitor, bounded-window report reconciliation & entitlement / loop circuit breakers [partial: qualified_on_main + planned_gap]
│       ├── L3 Product Invariants: quiet monitor consumes 0 model slots; bounded-window pagination pins expected_source_revision; entitlement/loop breakers fail closed
│       ├── L3 Subsystem Branches: -> S1, S2, S4, S5, S6 [qualified_on_main]
│       ├── L3 Shared Refs: -> SYS-3, SYS-4, SYS-7, SYS-8
│       └── L4 Leaves: MonitorPollSuccessorIdentity.lean + release/entitlement/quota probes + external private L2 pack (loopx-core-deep) [planned_gap: full USD/hop breaker]
│
└── L1 Domain 5: Long-Horizon Effectiveness × Efficiency & RSI Benchmarks (DOM-E)
    ├── L2 B01 (Tier-0 / Tier-1 Microbenchmarks): benchmark/microbench M1–M3 dual-model behavior-gated probes (PR 9508, PR 10292) + S6 [qualified_on_main]
    │   ├── L3 Shared Refs: -> SYS-1, SYS-2, SYS-3, SYS-4, SYS-5
    │   └── L4 Leaves: M1 (--select demand-read), M2 (VerifiedClose + Stage-then-Swap), M3 (claim/gate/once-only settle + Stop-Hook counterfactual)
    └── L2 B02 (Tier-2 / Tier-3 Long-Horizon RSI): FrontierCS-2 / SForge / EdgeBench & Target-Yardstick-Stride meta-decisions [partial: qualified_on_main + planned_gap]
        ├── L3 Shared Refs: -> SYS-4, SYS-5, SYS-6, SYS-8
        └── L4 Leaves: <5% control-tax audit, grow/switch/verify meta-decisions, held-out Oracle rank-fidelity, tau_B(s; a, a_0, pi) paired uplift (Delta J > 0)
```

### Shared System / Kernel Invariants (`SYS-1`–`SYS-8` Ref-DAG Registry)

| ID | Kernel invariant (referenced via `invariant_refs`) | Primary owner & authority seam | Representative counterexample & deciding evidence | Maturity on `main` |
| --- | --- | --- | --- | --- |
| `SYS-1` | Single pure-TypeScript decision owner & transactional `File`/`SQLite`/`PostgreSQL` CAS authority (zero parallel Python decision truth) | `effect_program.ts`, `AuthorityStore` CAS providers | Dual `.py/.ts` decision drift or stale-revision overwrite; verified by `tests/control_plane_ts` conformance + `test_verify_tree_release_invariants.py` | `qualified_on_main` (`File`/`SQLite`); `planned_gap` (`47` twin deletions & full `PG` matrix) |
| `SYS-2` | Exclusive `claim/lease` ownership & `lease_epoch` generation fencing across wall-clock rollback and takeover | Coordination lease owner + `Deadline.lean` ([PR #9523](https://github.com/loopx-project/loopx/pull/9523)) | Prior executor commits late writeback after lease transfer; rejected by `lease_epoch` fence in `test_verify_tree_release_invariants.py` | `qualified_on_main` (`File`/`SQLite`); `planned_gap` (cross-host `PG` takeover) |
| `SYS-3` | Once-only idempotent effect settlement & explicit `prepared` / `ambiguous_commit` preservation across lost responses | `turn_driver/settlement.ts`, `settlement_provider.ts` | Lost provider ACK triggers duplicate quota debit or second Host launch; caught by `TurnRecovery.tla` + `test_loopx_turn_settlement_recovery.py` | `qualified_on_main` (`Turn` bounded context); `planned_gap` (remote cross-service effects) |
| `SYS-4` | 5-state semantic orthogonality (`Todo != Turn != Goal != Fold != Delivery`) & same-generation `VerifiedBasis` (`candidate_sha`, `acceptance_digest`, `verifier_version`) aggregation | `VerifiedClose` ([PR #9262](https://github.com/loopx-project/loopx/pull/9262)), `Steward*.lean` ([PR #9546](https://github.com/loopx-project/loopx/pull/9546)) | Ordinary completion receipt or mixed-generation pagination ([PR #9548](https://github.com/loopx-project/loopx/pull/9548)) masquerades as verified closeout | `qualified_on_main` (core rules); `candidate_in_review` ([PR #9548](https://github.com/loopx-project/loopx/pull/9548)); `planned_gap` (default live fold cutover) |
| `SYS-5` | Byte-exact parent-prefix KV-cache preservation & `VerifiedClose` + `Stage-then-Swap` fold guard (`KeepRaw` fallback on stale/partial/net-negative fold) | `context_delivery.ts` ([PR #9947](https://github.com/loopx-project/loopx/pull/9947)), `Stage-then-Swap` ([PR #9213](https://github.com/loopx-project/loopx/pull/9213), [PR #9503](https://github.com/loopx-project/loopx/pull/9503)) | Mid-turn prompt mutation busts prefix KV-cache (`+304.7%` uncached tokens) or drops `failure_facts`; verified by M2 microbench + `test_verify_tree_release_invariants.py` | `qualified_on_main` (TS fold owner & M2); `planned_gap` (full P1-1 prompt-stuffing retirement) |
| `SYS-6` | Default-deny public/private boundary, exact audience ACL, bounded source-lineage check (64-op / 16-depth / 15s elapsed fail-closed) & BYOC zero-egress isolation | `delegation_result_use.ts`, `contract.py` ([PR #9848](https://github.com/loopx-project/loopx/pull/9848)), BYOC runner ([PR #9570](https://github.com/loopx-project/loopx/pull/9570)) | Invalidated 3-hop upstream artifact or raw bearer token leaks into active turn/public PR; blocked fail-closed under `LOOPX_BYOC_ZERO_EGRESS=1` and lineage checks | `qualified_on_main` (lineage & boundary gates); `planned_gap` (P2-2 OS-level Turn sandbox) |
| `SYS-7` | Claimant-fair multi-agent replan liveness without spin-loops | `summary_projection.ts`, `resume_planning.ts`, `replan_semantics.ts` | Global display cap `8` starves peer at slot `11`, or unclaimed peer-B wait parks idle peer A; verified on `File` + `SQLite` in `test_verify_tree_release_invariants.py` | `qualified_on_main` (Invariants 5–6); `planned_gap` (decoupling prose `as_needed` Vision ACK silence) |
| `SYS-8` | Execution service readiness stricter than process liveness + runaway spend & cross-bot loop circuit breakers | `native_policy.ts` ([PR #10267](https://github.com/loopx-project/loopx/pull/10267)), quota & delegation circuit breakers ([Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P1-2) | Downgraded `free` plan with `0%` used traps traffic as "available", or mutual `@mention` bots spin unboundedly; `free` without credits classifies as `plan_ineligible` | `qualified_on_main` (entitlement readiness); `planned_gap` (real USD/token ledger & DAG `max_hop_depth` breaker) |

## 2. Fusing Microbenchmarks & Academic Long-Horizon Effectiveness × Efficiency

VerifyTree governs both **deterministic behavioral safety/liveness** and **scientific long-horizon effectiveness × efficiency uplift** under one aggregation law:

1. **Tier-0 / Tier-1 Dual-Model Microbenchmarks ([benchmark/microbench](../../../../../benchmark/microbench/README.md) `M1`–`M3`, [PR #9508](https://github.com/loopx-project/loopx/pull/9508)):**
   - **M1 (`context-read --select` scoped demand-read):** selects runnable work, retains higher-priority blocked `P0` visibility, and recovers exact full text via stable pointers while reducing initial context payload.
   - **M2 (`VerifiedClose` + `Stage-then-Swap` context compaction):** admits `FoldToReceipt` / `EpochReset` only when all required leaf receipts match current `VerifiedBasis` and token savings are net-positive, preserving verbatim `failure_facts`, `open_obligations`, and Todo IDs while falling back to `KeepRaw` otherwise.
   - **M3 (`claim / gate / idempotent settlement` + Stop-Hook counterfactual):** enforces gate refusal before spend, exclusive claim against competing workers, at-most-once settlement debit under replay, and matched comparison against a strong Stop-Hook baseline sharing the exact same independent verifier.
   - **Strict degradation rule:** if any mandatory behavior leaf fails on either `Base` or `Head` across the dual-model matrix (Codex GPT + DeepSeek Ark), all token, latency, and cost deltas automatically degrade to `diagnostic_only` and cannot support an improvement claim.
2. **Tier-2 / Tier-3 Long-Horizon RSI & Meta-Reasoning Benchmarks (`FrontierCS-2 / SForge / EdgeBench` & [Target/Yardstick/Stride decisions](../../target-yardstick-stride-decisions-v0.md)):**
   VerifyTree maps the four recurring long-horizon autonomous failure modes directly into checkable branches:
   - **Failure Mode 1 — Denominator & control-plane tax inflation (`<5%` target):** separates cached vs. uncached input tokens, tool/RPC round trips, and control-plane overhead so harness scaffolding stays below `<5%` of total task budget and eliminates mid-episode prefix-cache churn.
   - **Failure Mode 2 — Myopic local hill-climbing plateaus:** binds explicit `Target / Yardstick / Stride` (`grow | switch | verify`) meta-decisions to stagnation evidence so agents switch structural approaches or step sizes rather than polishing exhausted local optima.
   - **Failure Mode 3 — Proxy Yardstick top-rank inversion:** calibrates non-scalar fast proxy Yardsticks for decision-local neighborhood fidelity against solver-isolated authoritative Oracles on held-out sets ([long-horizon benchmark program](../../long-horizon-harness-benchmark-research-program-v0.md)), demoting proxies back to `advisory` whenever rank correlation drops below the domain floor.
   - **Failure Mode 4 — Unaccounted confirmation cost & destructive incumbent overwrite:** charges full confirmation-deadline verification cost inside the episode budget and evaluates candidate mutations via same-state counterfactual sandbox branching $\tau_B(s; a, a_0, \pi)$, protecting incumbent verified artifacts until paired causal uplift ($\Delta J > 0$) is established.

## 3. Industrialized TypeScript Representation (`loopx/control_plane/verify_tree/`) & Mechanical Anti-Drift Guard

Flat Python `pytest` functions obscure outcome-to-invariant hierarchy, cannot enforce cross-journey `SYS-*` reference integrity at compile time, and allow parallel branches to add orphan VerifyTree files without binding them to canonical outcomes. LoopX therefore ships an **executable TypeScript VerifyTree spine and anti-drift guard in `loopx/control_plane/verify_tree/` (`qualified_on_main`)**, converging toward standalone `@loopx/verify-tree` workspace packaging (`planned_gap`):

```typescript
export type VerifyTreeMaturity =
  | "qualified_on_main"
  | "candidate_in_review"
  | "planned_gap";

export type VerifyVerdict =
  | "passed"
  | "failed"
  | "evidence_unavailable"
  | "not_applicable";

export type LeafRunnerKind =
  | "tsc"
  | "lean4"
  | "tla"
  | "cli_blackbox"      // invokes production CLI via LOOPX_VERIFY_BIN
  | "workbench_e2e"
  | "paired_microbench"
  | "out_of_tree_oracle";

export interface VerifiedBasisSpec {
  readonly candidateSha: string;
  readonly acceptanceDigest: string;
  readonly verifierVersion: string;
}

export interface RootOutcomeNode {
  readonly kind: "root_outcome";
  readonly id: string;
  readonly statement: string;
  readonly metaInvariants: readonly ("M1" | "M2" | "M3")[];
  readonly domainIds: readonly string[];
}

export interface DomainNode {
  readonly kind: "domain";
  readonly id: string;
  readonly title: string;
  readonly journeyIds: readonly string[];
}

export interface ProductJourneyNode {
  readonly kind: "product_journey";
  readonly id: string; // e.g., "J01".."J10" or vertical RSI journey IDs
  readonly domainId: string;
  readonly outcome: string;
  readonly maturity: VerifyTreeMaturity;
  readonly productInvariantIds: readonly string[];
  readonly systemInvariantRefs: readonly string[]; // DAG refs -> "SYS-1".."SYS-8"
}

export interface InvariantNode {
  readonly kind: "invariant";
  readonly id: string; // e.g., "SYS-1".."SYS-8" or domain-specific invariants
  readonly scope: "system_shared" | "journey_local" | "domain_compliance";
  readonly ownerContract: string;
  readonly predicateSummary: string;
  readonly counterexampleTraceRef: string;
  readonly maturity: VerifyTreeMaturity;
  readonly requiredLeafIds: readonly string[];
}

export interface VerifierLeafNode {
  readonly kind: "verifier_leaf";
  readonly id: string;
  readonly runner: LeafRunnerKind;
  readonly entrypoint: string;
  readonly requiredForAcceptance: boolean;
  readonly writeBoundaryIsolated: boolean;
  readonly maturity: VerifyTreeMaturity;
}

export type VerifyTreeNode =
  | RootOutcomeNode
  | DomainNode
  | ProductJourneyNode
  | InvariantNode
  | VerifierLeafNode;

export interface DomainVerifyTreePack {
  readonly packId: string; // "loopx-self-host" for Pack 0, or BYOC vertical pack ID
  readonly packVersion: string;
  readonly zeroEgressRequired: boolean; // enforced via LOOPX_BYOC_ZERO_EGRESS=1
  readonly root: RootOutcomeNode;
  readonly domains: readonly DomainNode[];
  readonly journeys: readonly ProductJourneyNode[];
  readonly invariants: readonly InvariantNode[];
  readonly leaves: readonly VerifierLeafNode[];
}
```

### Compile-Time Integrity & Four Single-Source Projections

1. **Compile-time & graph-load invariants:** `@loopx/verify-tree` validates discriminated-union exhaustiveness, uniqueness of node IDs, resolution of every `systemInvariantRefs` / `requiredLeafIds` edge, acyclicity of the Ref-DAG, `writeBoundaryIsolated === true` on deciding leaves, and 4-valued verdict aggregation (`passed | failed | evidence_unavailable | not_applicable`) bound to a single `VerifiedBasisSpec`.
2. **Four projections from one declarative source (`planned_gap` target surfaces):**
   - **CLI & Two-Tier CI Runner ([Issue #9852](https://github.com/loopx-project/loopx/issues/9852) P0-3):** selects `<5–8m` per-PR deterministic leaves vs. `<40m` Nightly full backends/replays while preserving `wait_for_ci=false` local-first verification.
   - **Auto-Generated Onboarding & Use-Case Docs:** renders human-readable capability matrices, maturity badges, and runnable verification commands directly from `J01`–`J10` and `DomainVerifyTreePack` metadata.
   - **Workbench Interactive VerifyTree View:** projects live leaf receipts, `KeepRaw` vs. `FoldToReceipt` reasons, and counterfactual evidence lineage in `apps/workbench`.
   - **Loop 3 Subtraction Gate:** freezes the required leaf set and paired `M1`–`M3` baseline before authorizing deletion of legacy Python twins, RPC wrappers, or deprecated `dashboard` views.
3. **Honest transitional role of public L0/L1 Python suites:** The 7 L0/L1 suites in [tests/verify_tree/](../../../../../tests/verify_tree/) (`test_nextgen_portable_contract_tree.py`, `test_nextgen_cli_entrypoint_tree.py`, `test_nextgen_quota_settlement_tree.py`, `test_nextgen_turn_driver_executor_tree.py`, `test_nextgen_context_delivery_tree.py`, `test_nextgen_coordination_hooks_tree.py`, `test_nextgen_projection_output_budget_tree.py`) and [test_verify_tree_release_invariants.py](../../../../../tests/control_plane/test_verify_tree_release_invariants.py) are **active public black-box leaf probes** (`qualified_on_main` for their covered File/SQLite/contract slices). High-density L2/L3 suites migrate to private `loopx-project/loopx-verify-trees` (`loopx-core-deep`) via `externalPackBindings` (never a Git submodule).

## 4. Domain-Neutral Engine, 3-Tier Public/Private Split & Pluggable Vertical RSI `DomainVerifyTreePack`

Separating the **domain-neutral VerifyTree engine** from pluggable **`DomainVerifyTreePack`** bundles and optional **`externalPackBindings`** lets LoopX govern its public L0/L1 surface, private L2/L3 deep packs, and customer RSI deployments with identical rigor and zero kernel or submodule pollution:

- **Pack 0 (`loopx-self-host`, public L0/L1):** registers LoopX's 4 product domains, Top-10 journeys (`J01`–`J10`), shared kernel invariants (`SYS-1`–`SYS-8`), `M1`–`M3` microbenchmarks, `FrontierCS-2 / SForge / EdgeBench` harness benchmarks, and the 7 public L0/L1 suites.
- **External Private Packs (`externalPackBindings`, e.g., `loopx-core-deep` at tier `L2_private_deep` in `loopx-project/loopx-verify-trees`, NO Git Submodule):** declares out-of-tree deep L2/L3 acceptance specs and private suites via `pack_id`, `repository`, `tier`, `mount_env_var` (`LOOPX_PRIVATE_VERIFY_TREES_DIR`), and `manifest_path`, with **optional** `pinned_revision` and `manifest_sha256` omitted from default public bindings to decouple daily private-repo iteration from public `loopx` PRs. Unmounted public contributors receive `skipped_unmounted_public_contributor` with `ok: true` (never faking `passed`); mounted checkouts fail closed on invalid Git checkouts, malformed/empty manifests, or missing/corrupted suites (reporting observed `HEAD` and manifest SHA-256), and enforce exact git `HEAD` / manifest SHA-256 matching whenever explicit pins are set.
- **Vertical RSI Customer Domain Packs (BYOC isolated via [PR #9570](https://github.com/loopx-project/loopx/pull/9570), `LOOPX_BYOC_ZERO_EGRESS=1`):** external RSI deployments—such as quantitative signal/strategy research, systems and GPU kernel optimization, EDA/hardware formal verification, and enterprise digital-worker workflows—supply an out-of-tree `DomainVerifyTreePack` declaring:
  1. domain-specific root outcomes and operational journeys;
  2. hard domain, risk, or regulatory compliance invariants (`scope: "domain_compliance"`);
  3. solver-isolated authoritative Oracles (`runner: "out_of_tree_oracle"`) mounted outside the agent's writable workspace; and
  4. fast non-scalar proxy Yardsticks continuously calibrated on held-out sets against those Oracles.

Vertical packs automatically inherit LoopX's `SYS-1`–`SYS-8` substrate, two-layer `Target/Yardstick/Stride` RSI loop, `VerifiedClose` KV-cache-safe context compaction, and Workbench VerifyTree inspection under `LOOPX_BYOC_ZERO_EGRESS=1`, while `loopx-core` embeds zero customer-proprietary scoring rules, datasets, or credentials.

## 5. Explicit Delivery Maturity Boundary

| Surface / Artifact | Maturity Status | Verified Scope / Remaining Exit |
| --- | --- | --- |
| Executable TypeScript VerifyTree spine & mechanical anti-drift guard (`loopx/control_plane/verify_tree/types.ts`, `pack_loopx.ts`, `drift_guard.ts`, `index.ts`, `examples/control_plane/verify-tree-drift-smoke.py`), `SYS-1`–`SYS-8` core File/SQLite release invariants, Steward `S1`–`S6` VerifyTree contracts, Lean 4 `regression/*.lean` proofs, Turn TLA+ model, `B01` M1–M3 microbenchmarks, BYOC verifier isolation, TS fold consolidation, entitlement health, optional `externalPackBindings` mount contract (`loopx-core-deep` in `loopx-project/loopx-verify-trees`), and bound public L0/L1 `tests/verify_tree/*.py` bridges | `qualified_on_main` | Active and reproducible from current `main`; `drift_guard.ts` fails closed on orphan `tests/verify_tree/*.py` or `ledger/verify-tree-v0/*.md` files, conflicting leaf lifecycles, invalid/mismatched mounted `externalPackBindings`, and bilingual RFC node-ID drift |
| In-flight pull requests registering temporary `pending_pr_reservation` leaves or optional open-PR radar watches against canonical VerifyTree nodes | `candidate_in_review` | Only active still-open watches remain tracked in `pack_loopx.ts` (merged/closed PR snapshots are pruned), and unmerged branches are never claimed as shipped `main` behavior |
| Standalone `@loopx/verify-tree` workspace package extraction, single-source auto-generated Onboarding/Use-Case docs, Workbench interactive VerifyTree UI view, Loop 3 automated runner projection, full packaged UI/Lark E2E leaves across `J01`–`J10`, default live `VerifiedClose` fold cutover, PostgreSQL full recovery matrix, and P1-2 USD/hop circuit breakers | `planned_gap` | Target architecture contracts specified in `verify-tree-v0` and this ledger; not claimed as shipped `main` defaults |
