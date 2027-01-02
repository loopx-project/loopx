# RFC: Verify Tree: Layered Verification for Semantic State Machines and System Evolution (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Partial implementation; bounded Turn settlement recovery is implemented, while full M2 cross-domain composition and Verify Tree runtime gating remain staged proposals
- **Authors / owners:** Control-plane domain maintainers and testing maintainers
- **Created:** 2026-10-01
- **Last normative revision:** 2026-12-30
- **Implementation baseline:** `82edec25e82fbf50781721f9334918117e578a99`
- **Related contracts:** [Effect Interpreter](agent-loop-effect-interpreter-v0.md), [Verifier Hook](verifier-hook-co-design-v0.md), [History Working Set](history-working-set-context-policy-v0.md), [Mechanism Convergence](mechanism-convergence-and-learning-loop-v0.md), [Target/Yardstick/Stride](target-yardstick-stride-decisions-v0.md), [Long-Horizon Benchmark Program](long-horizon-harness-benchmark-research-program-v0.md), [TS migration](typescript-control-plane-migration-v0.md), [shared authority](shared-goal-authority-state-provider-v0.md), [quality layers](../../development/testing-and-quality.md), [overall roadmap](loopx-overall-roadmap-v0.md)
- **Language mirror:** [中文版](verify-tree-v0.zh-CN.md)

## Document map and maintenance contract

Sections 1–10 define the design and acceptance contract; section 11 defines
delivery and section 12 records open decisions. Acceptance of this design does
not qualify an implementation, change defaults or authorize promotion. Keep
both language versions synchronized; the Chinese document is a semantic mirror.
The `verify-tree-v0` filename identifies this RFC as the overarching
verification framework. Add dated evidence to the existing domain RFC ledgers
when a slice ships; do not create a second task ledger.

## 1. Decision summary

[Atomic kernel verification](atomic-kernel-verification-v0.md) §5 defines the four
command observations. Verify Tree binds those observations to executable checks.
The target is a single registry in
[`pack_loopx.ts`](../../../loopx/control_plane/verify_tree/pack_loopx.ts).
Register every `regression/*.lean` and `regression/*Parity.mjs` leaf against its
applicable SYS-1 through SYS-9 obligation. CI must select checks from this registry.
Require `drift_guard.ts` to reject any unregistered file.

Reserve `production_parity` for comparisons that exercise the actual production
path. Classify an isolated model as `spec_prototype`. Even real SQLite in such a
fixture cannot qualify the production implementation. Keep coverage gaps and
subsequent phase timings in the [execution ledger](ledger/atomic-kernel-verification-v0/2026-12-30-kernel-registration.md).


Establish **Verify Tree** as LoopX's living verification and evolution contract
across cooperating semantic state machines and domain capabilities:

1. **Retain outcomes, constraints, insights and counterexamples in one tree.**
   Root nodes name the user outcome and protected tradeoffs; interior nodes bind
   each semantic state transition and budget to a single owner; leaf nodes pin
   versioned deciding evidence across types, bounded models, proofs, production
   replay, domain verifiers and matched measurements.
2. **Qualify cross-domain semantic state transitions and recovery without a
   second runtime.** Pure TypeScript decisions, typed effects and durable
   receipts remain the production seams across `Todo`, `Turn`, `Lease`,
   `Steward` observation and `Context Folding`. Executable models and formal
   proofs supply independent expectations for tests and reviews; they never
   become a second production scheduler or state writer.
3. **Drive task execution, verifier hardening and subtractive refactoring
   through three coupled loops.** Loop 1 improves work within a task against a
   fixed tree and requires behavior checks to pass before claiming efficiency
   gains; Loop 2 evolves the tree and its verifiers from recurring edge cases
   and held-out controls; Loop 3 slims or rewrites implementations (such as
   [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) dual-stack
   and RPC subtraction) against a frozen tree, starting with LoopX self-hosting
   and transferring the structure to external domains.

Reuse existing conformance fixtures, quality catalog and PR evidence. This RFC
adds no product daemon, provider, wire schema, runtime switch or approval flow.

## 2. Problem and motivation

Three failure modes recur as LoopX and its managed agents evolve rapidly:

1. **Cross-machine semantic handoffs and recovery gaps.** An individually valid
   `Todo` transition can leave an unsettled `Turn`. A committed writeback
   followed by a lost response can invite a duplicate debit or external effect.
   A cleared gate can leave its successor permanently quiet. Paginated `Steward`
   reads can report matching totals and distinct IDs while mixing two
   generations. An ordinary completion receipt can trigger context folding after
   the acceptance basis has already changed. Local unit tests of each owner do
   not establish causal safety across these handoffs.
2. **Valid syntax and hashes around semantic or ancestry failures.** A well-formed
   Host packet or zero-exit command can still carry an incorrect calculation or
   depend on invalidated upstream inputs. Failure evidence must reach the owning
   admission and recovery path before downstream work or context folding relies
   on it. A resumed process, advanced journal phase or accepted handover alone
   does not prove that the business error was corrected.
3. **Architectural drift during autonomous iteration and refactoring.** Without
   a durable structure that links user outcomes to invariants, insights and
   minimal counterexamples, fast iteration accumulates defensive wrappers and
   dual-language duplication, while local micro-optimizations can reduce peak
   context yet regress uncached input tokens, latency or recovery safety.
   Maintainers need a stable verification contract that survives aggressive
   code subtraction and system rewriting.

### Invariants

- One owner decides each domain transition; projections and receipts cannot
  manufacture new authority.
- Todo completion, Turn settlement, Goal completion, context folding and result
  delivery retain distinct meanings. An in-flight writeback may settle a Turn
  without completing its Todo; monitor closeout may require no quota debit; an
  ordinary completion receipt does not establish independent verifier acceptance.
- A retry preserves its logical operation and payload binding. A new intent
  does not inherit a historical receipt's authority.
- An expired or transferred executor cannot commit new protected work. Historical
  readback remains distinguishable from current permission to execute.
- Commit uncertainty remains explicit until the owning readback resolves it.
- A projection failure cannot undo a committed fact or authorize repeating its
  external effect.
- Aggregate acceptance requires admissible evidence on every applicable required
  child for the shared current candidate or source generation and acceptance
  basis; verified child evidence remains usable within its own scope when
  sibling branches fail or are unavailable, and optional diagnostics or speedups
  never satisfy a failed required behavior.
- Deciding verifiers and held-out evidence stay outside the solver's write scope;
  weakening a check or copying production logic into an oracle is not repair.

## 3. Scope and non-goals

In scope: the Verify Tree structure and aggregation rules, composable domain
state-transition and recovery contracts, layered formalization and
production-entrypoint refinement checks, behavior-gated efficiency comparison,
and the three-loop evolution workflow across LoopX self-hosting and external
domains (roadmap S2/S3/S10, R1–R5, and
[#9852](https://github.com/loopx-project/loopx/issues/9852) convergence).

Out of scope: one monolithic global state enum, a universal workflow DSL, a
generic effect monad, mandatory whole-repository theorem proving, full-model
hidden-reasoning verification, global event sourcing, a new authority store,
live Goal migration, automatic provider activation and unconditional liveness.

## 4. Current-system contract

`effect_program.ts` owns settlement identity, ordered reduction and receipts;
`turn_driver/settlement.ts` owns Turn settlement interpretation. Coordination
owns Todo/lease transactions; quota, scheduler, Steward observation, context
delivery and external channels keep their own ledgers. The shared-authority RFC
distinguishes their composition from a single coordination aggregate.

Existing verification assets already cover parts of this space:
`tests/control_plane_ts` conformance families exercise replay and real backends;
`tests/models/turn_recovery` models single-step Turn settlement under bounded
interruptions in TLA+; `tests/models/host_lease` and `regression/Steward*.lean`
prove selected pure arithmetic, ordering, link-correlation and pagination rules
in Lean 4; [VerifiedClose](verifier-hook-co-design-v0.md#3-verifiedclose) and
[Stage-then-Swap](history-working-set-context-policy-v0.md) define verifier and
working-set seams; and `benchmark/microbench` pairs deterministic checks with
dual-model efficiency probes. Each asset is reusable evidence within its own
boundary, not proof that cross-machine interleavings, live fold gates or
end-to-end liveness have been qualified together. The semantic vocabulary
registry checks bounded source properties; declaring an invariant there is not
an executed temporal proof.

## 5. Proposed architecture

### Verify Tree for semantic transitions

A Verify Tree records why a user outcome is acceptable, which semantic state
transitions and invariants protect it, and what versioned evidence establishes
each claim. It gives maintainers and agents a durable contract that preserves
high-value outcomes, constraints, design insights and replayable counterexamples
while implementations are refactored or rewritten. The tree is a structured view
over the owning contracts, types, models, proofs, tests and measurements rather
than a second task ledger. Shared rules can be referenced from several branches
at the same pinned revision, and every branch names its owner and deciding
evidence.

- **Outcome:** State the user-visible result and the product or architectural
  tradeoff the project is protecting.
- **Constraint:** Name the single owner, scope, triggering command or event,
  and expected state or effect. Mark required checks, conditional applicability
  and performance budgets in terms a maintainer can review directly.
- **Insight and counterexample:** Retain empirical observations, boundary
  conditions, counterevidence and a minimal replayable failure alongside a
  positive control. Promote an insight into a required rule through the owning
  contract's review rather than ad-hoc folklore.
- **Evidence:** Link to the authoritative source and pin the relevant criterion,
  candidate commit or artifact, verifier version, work scope and run conditions.
  Version changed rules, keep historical results readable as history, and
  re-evaluate consumers affected when an underlying basis changes.

An aggregate claim passes only when every applicable required child carries
admissible evidence bound to the **same current candidate or source generation**
and the **same acceptance basis**, under its declared verifier and scope.
Alternative checks discharge a requirement only where its owner declares them
equivalent. A verified child remains usable within its own bounded scope even
when a sibling branch fails or is unavailable. Claims of uniqueness, absence or
complete coverage require positive completeness evidence rather than the mere
lack of observed errors. Record confirmed failure, unavailable evidence and
explicitly inapplicable requirements as distinct states. Optional diagnostics or
favorable speedups never offset a violated required behavior.

### Unified tree spine and shared invariant Ref-DAG

Verify Tree unifies product journeys, kernel state-machine invariants, and
long-horizon Recursive Self-Improvement (RSI) benchmarks into one top-down
**Tree Spine + Shared Invariant Ref-DAG** (`L0 -> L1 -> L2 -> L3 -> L4`),
tagging every node's delivery maturity explicitly as `qualified_on_main`,
`candidate_in_review`, or `planned_gap` (unmerged PRs and target packages are
never claimed as shipped `main` defaults):

- **`L0` Root North-Star Outcome & Global Meta-Invariants:** Deliver
  independently verified outcomes within bounded budgets and minimal human
  attention, governed by three global meta-invariants: **(M1)** deterministic
  behavior and recovery gates strictly precede efficiency/cost attribution
  (`<5%` control-plane tax target; if any mandatory behavior leaf fails on Base
  or Head, efficiency metrics degrade to `diagnostic_only`); **(M2)**
  zero-ceremony progressive entry and Bitter-Lesson subtraction discipline; and
  **(M3)** hard write-boundary isolation between solver agents and adjudicating
  verifiers, held-out sets, and public/private boundary scans.
- **`L1` Product Domains -> `L2` Canonical Journeys (`J01`–`J10`) & Benchmarks:**
  High-level public product domain contracts live in `pack_loopx.ts`, while
  deep L2/L3 acceptance specifications and private suites live out-of-tree in
  private `DomainVerifyTreePack` repositories such as
  `loopx-project/loopx-verify-trees`:
  1. *Workbench Chat:* `J01` zero-config startup, single-daemon loopback Core
     reuse & pointer-based local session import; `J02` multi-host streaming
     chat, in-flight `Stop/Steer/Queue` & prefix-preserving Fork.
  2. *Workbench Loop:* `J03` session-to-Goal promotion, supervision bar & inline
     typed approval gates; `J04` dual-lane foreground chat + background governed
     `native_turn` with unobstructed `/stop`; `J05` sandboxed read-only artifact
     review (zero read-side mutation) & multi-arm `Explore` provenance
     comparison.
  3. *Lark / Feishu Collaboration:* `J06` repo-external IM bridge loopback
     connect & dual-surface confirmed `listening` vs. unconfirmed state parity;
     `J07` isolated channel/thread routing, low-noise milestone emission &
     active-worker deduplication; `J08` in-flight steering, single-use claim
     gate & post-archive exact-audience original-route return.
  4. *Global Steward (`DOM-D`):* `J09` cross-Goal truthful triage distinguishing
     `user_gate` / `user_action` / `agent_work` / unverified dependencies &
     independent scoped handoff dispatches; `J10` zero-spend quiet
     `continuous_monitor`, bounded-window report reconciliation & entitlement /
     loop circuit breakers—composed with the Steward context-continuity
     subsystem branches (`S1` lossless multi-section capture, `S2`
     commit-after-completion delta & rollover re-framing, `S3`
     `manager_input_matches` source binding, `S4` `not_read` honesty, `S5`
     primed boilerplate preservation, and `S6` behavior-gated token-efficiency
     ratchets).
  5. *Long-Horizon RSI & Effectiveness×Efficiency Benchmarks (`DOM-E`):* `B01`
     Tier-0/1 `M1`–`M3` dual-model microbenchmarks and `B02` Tier-2/3
     `FrontierCS-2 / SForge / EdgeBench` long-horizon meta-reasoning evaluations.
- **`L3` Product Invariants × Shared System Invariants (`SYS-1`–`SYS-9` Ref-DAG) -> `L4` Counterexamples & Multi-Modal Leaf Verifiers:**
  Journeys declare local product invariants alongside typed DAG references
  (`systemInvariantRefs`, zero copy-paste duplication) into nine shared kernel
  invariants: **`SYS-1`** single pure-TS decision owner & File/SQLite/PG CAS
  authority; **`SYS-2`** exclusive lease & `lease_epoch` generation fencing;
  **`SYS-3`** once-only idempotent settlement & `prepared`/ambiguous commit
  preservation; **`SYS-4`** 5-state semantic orthogonality (`Todo != Turn != Goal != Fold != Delivery`)
  & same-generation `VerifiedBasis` (`candidate_sha`, `acceptance_digest`,
  `verifier_version`) aggregation; **`SYS-5`** byte-exact parent-prefix KV-cache
  preservation & `VerifiedClose` fold guard (`KeepRaw` fallback); **`SYS-6`**
  default-deny public/private, audience, source-lineage (64-op/16-depth/15s
  fail-closed) & BYOC zero-egress isolation; **`SYS-7`** claimant-fair
  multi-agent replan liveness without spin; **`SYS-8`** execution service
  readiness stricter than process liveness (`free` plan 0%-used still
  `plan_ineligible`) + spend/loop circuit breakers; and **`SYS-9`** zero-regex
  deterministic `AcceptanceTree` construction, Turn-0 unpinned draft
  finalization vs. Owner-pinned/post-measurement `Owner Gate` protection, and
  compound multi-gate `M1` self-governance (*VerifyTree of VerifyTree*).

### Industrialized TypeScript representation and pluggable domain packs

Rather than scattering tree semantics across flat Python `pytest` functions that
cannot type-check cross-journey `SYS-*` references or project non-test surfaces,
Verify Tree anchors its canonical declarative spine in TypeScript
(`loopx/control_plane/verify_tree/` — `qualified_on_main`, converging toward a
standalone `@loopx/verify-tree` workspace package as `planned_gap`):

- **Typed node, verdict & anti-drift contract (`loopx/control_plane/verify_tree/`):**
  Discriminated-union nodes (`OutcomeNode`, `DomainNode`, `JourneyNode`,
  `BenchmarkNode`, `SubsystemBranchNode`, `SystemInvariantNode`) and
  `VerifierLeafBinding` (`active` vs. `pending_pr_reservation`) enforce
  compile-time and load-time Ref-DAG integrity, `M1` `EfficiencyGateSpec`
  prerequisite floors, `M3` write-boundary isolation, 4-valued verdicts
  (`passed | failed | evidence_unavailable | not_applicable`), and
  language-neutral leaf runners (`tsc`, `lean4`, `tla`, `cli_blackbox` via
  `LOOPX_VERIFY_BIN`, `pytest_release_invariant`, `workbench_e2e`,
  `paired_microbench`, `out_of_tree_oracle`). `drift_guard.ts` fails closed on
  any orphan `tests/verify_tree/*.py` or `ledger/verify-tree-v0/*.md` file,
  unallowlisted flat Python bridges, conflicting shared-leaf lifecycles
  (always preserving `active` obligations regardless of traversal order), or
  bilingual RFC node-ID drift while auto-promoting pre-registered
  `pending_pr_reservation` leaves upon merge.
- **Four single-source projections (`planned_gap` beyond the anti-drift smoke):**
  One declarative registry drives (1) the CLI and two-tier CI runner (fast PR
  gate vs. Nightly full qualification), (2) auto-generated Onboarding & Use-Case
  documentation, (3) the `apps/workbench` interactive VerifyTree view, and (4)
  the Loop 3 subtraction gate. The 7 public L0/L1 black-box suites in
  `tests/verify_tree/*.py` (`test_nextgen_portable_contract_tree.py`,
  `test_nextgen_cli_entrypoint_tree.py`, `test_nextgen_quota_settlement_tree.py`,
  `test_nextgen_turn_driver_executor_tree.py`,
  `test_nextgen_context_delivery_tree.py`,
  `test_nextgen_coordination_hooks_tree.py`,
  `test_nextgen_projection_output_budget_tree.py`) and
  `tests/control_plane/test_verify_tree_release_invariants.py` are bound as
  explicit `active` leaf probes in `pack_loopx.ts` rather than forming a second
  Python tree DSL.
- **3-tier public/private pack split via `externalPackBindings` (no Git Submodule):**
  - *Public L0/L1 (`loopx-project/loopx` — `loopx-self-host`, `pack_loopx.ts`):*
    registers LoopX's Top-10 journeys (`J01`–`J10`), `SYS-1`–`SYS-9`, `S1`–`S6`,
    `B01`–`B02`, and the 7 public L0/L1 suites so any open-source contributor can
    clone and verify `loopx` without private credentials or submodules.
  - *Private L2/L3 (`loopx-project/loopx-verify-trees` — `loopx-core-deep` at tier `L2_private_deep`, optional `L3_private_eval`):*
    holds deep L2 acceptance specs, high-density black-box/cross-state-machine
    suites, and private held-out evaluations, declared in `pack_loopx.ts` and
    `tests/verify_tree/external_pack_bindings.json` via `externalPackBindings`
    (`pack_id`, `repository`, `tier`, `mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR"`,
    `manifest_path`, with optional `pinned_revision` and `manifest_sha256`).
    Default public bindings omit `pinned_revision` and `manifest_sha256` so
    routine iteration in `loopx-project/loopx-verify-trees` does not require
    lockstep public PRs. When `LOOPX_PRIVATE_VERIFY_TREES_DIR` is unset or
    empty (unmounted contributor mode), `drift_guard.ts` emits explicit status
    `skipped_unmounted_public_contributor` and public verification passes
    `ok: true` without faking `passed` for the unmounted private pack. When
    `LOOPX_PRIVATE_VERIFY_TREES_DIR` points to a local checkout (mounted mode),
    `drift_guard.ts` verifies the Git checkout, manifest JSON/metadata, and
    non-empty declared suite files/checksums (reporting observed `HEAD` and
    manifest SHA-256), and enforces exact `git rev-parse HEAD == pinned_revision`
    and/or `sha256(manifest) == manifest_sha256` fail-closed whenever explicit
    pins are supplied (e.g., in a release lockfile). Never bind private
    VerifyTree repositories as Git submodules.
  - *Vertical RSI Customer Domain Packs (out-of-tree / BYOC isolated via
    [PR #9570](https://github.com/loopx-project/loopx/pull/9570)
    `LOOPX_BYOC_ZERO_EGRESS=1`):* allow vertical RSI deployments (quantitative
    research, systems/kernel optimization, EDA/hardware verification, enterprise
    digital-worker workflows) to register domain outcomes, hard
    domain/compliance invariants, solver-isolated out-of-tree authoritative
    Oracles, and calibrated fast proxy Yardsticks while reusing LoopX's
    two-layer RSI loop, `VerifiedClose` context compaction, and Workbench
    VerifyTree inspection without embedding vertical business rules into
    `loopx-core`.

### Goal-scoped AcceptanceTree fusion, asymmetric autonomous evolution, and three-tier progressive activation

A Goal records gates and metrics in one **`AcceptanceTree`**. Stage 1 provides
`bootstrap-tree` and `run-tree`. The negative control below is a Stage 2
qualification requirement. Automatic enforcement remains a `planned_gap`.

- **Single Goal-scoped object (`AcceptanceTree = GateNode + MetricNode`):**
  Every Goal owns one live `AcceptanceTree` built from two orthogonal node
  primitives:
  1. **`GateNode` (boolean invariant / floor):** deterministic pass/fail checks
     with counterexample receipts (compilation, reference-oracle equivalence
     such as `assert_close`, crash-recovery consistency, latency/memory ceilings,
     or diff-complexity bounds).
  2. **`MetricNode` (quantitative scalar / Pareto ratchet):** a measured numeric
     objective, optimization direction (`maximize` / `minimize`), measurement
     protocol (`single_run` | `paired_abba` | `held_out_seal`), and single-way
     best-so-far ratchet pointer. Per global meta-invariant **`M1`**, every
     `MetricNode` declares its prerequisite `GateNode` set; if any prerequisite
     `GateNode` fails, the turn's quantitative reading automatically degrades to
     `diagnostic_only` and cannot advance the ratchet.
- **Qualitative goals and composite measures.** Keep a broad objective in
  natural language and start with evidence gates alone. Add metrics when a
  reproducible rule exists. One primary metric guides optimization. It can
  reference several independently measured children through `composition`.
  For example, `{"kind":"weighted_mean","metric_ids":["quality","coverage"],"weights":[3,1]}`
  assigns three quarters of the score to quality. For `sum` omit weights.
  Both require matching units and directions. Request an arithmetic parent
  reading without a value. For `external`, supply a bounded `rule` and the
  verifier's value, e.g. the fraction of cases passing both checks. The
  operator verifies the underlying case alignment. LoopX never executes rule
  text or estimates an intersection from marginal rates.
  Each parent needs exactly one reading per child in the same batch for the
  same candidate and turn (or all indices omitted). A diagnostic child
  makes its ancestors diagnostic. Keep non-negotiable requirements as gates.
  Changing a measured composition follows the metric redefinition rules.
  Existing trees without composition keep their digests. Read and write
  composed trees only with clients that support this contract.
- **Asymmetric autonomous evolution law (preventing exam self-relaxation):**
  When an agent evolves its Goal `AcceptanceTree` autonomously from a clean
  session:
  - **Monotonic tightening (`Append-Only Tightening`) and Turn-0 draft finalization are autonomous by default:**
    bare `bootstrap-tree` never guesses thresholds or metrics via natural-language
    regexes (initializing only the deterministic `gate.correctness_invariants`
    skeleton with `metrics: []`); in Turn-0 (before any baseline or reading exists),
    an agent may declare parallel structured `GateNode`s and primary `MetricNode`s
    (or refine an unpinned Turn-0 draft metric), and during execution may append
    new counterexample `GateNode`s or stricter sub-cases without human pauses.
  - **Relaxation or Owner-pinned / post-measurement metric redefinition (`Tree Relaxation`) requires a mandatory
    `Owner Gate`:** deleting an existing `GateNode`, lowering a verified floor,
    rewriting executable `check_argv` / `measure_argv`, unsealing a held-out
    `Tier-2` split, or changing an Owner-pinned or already-measured primary
    `MetricNode` is blocked deterministically at the control-plane authority
    boundary until approved by the human owner.
- **Three-tier progressive capability activation (zero Day-1 ceremony with
  automatic deep-water escalation):**

| Activation tier | Included capabilities | Trigger & product surface behavior |
| --- | --- | --- |
| **1. `Default-On`**<br/>*(Zero-config baseline for every Goal)* | • Deterministic zero-regex `bootstrap-tree` correctness skeleton (`gate.correctness_invariants`, `metrics: []`) plus structured Turn-0 `GateNode[]` / `MetricNode[]` construction (`SYS-9`, zero background LLM or regex guessing)<br/>• Single-way best-so-far ratchet (`L1`) and autonomous append-only counterexample tightening<br/>• **Adaptive first-screen Workbench surface** (retiring manual "Research Mode" toggles: Goals with a `MetricNode`—including external CLI/host-driven Goals—automatically render the ratchet climbing curve on Overview; Goals with only `GateNode`s render a compact gate checklist)<br/>• `L2` high-watermark memory-tax-free context governance and semantic-milestone progress reports (promotion, stall, or blocker events) | Any `/loopx <goal>` starts immediately without pack files or internal lease/settlement jargon; simple bug-fix goals pay zero benchmark overhead while quantitative goals automatically surface climbing trajectories. |
| **2. `Auto-Escalated`**<br/>*(Activated by observed objective or variance signals)* | • **Turn-0 verifier-owned `Tier-2` immutable holdout sealing (`L3 out_of_tree_seal`):** when multi-turn `MetricNode` optimization begins, materializes a verifier-owned read-only snapshot outside the solver's write scope (using an independent `0444` inode copy for solver-writable workspace files and permitting `os.link` only for inputs already independently write-protected), verifying write isolation and SHA-256 integrity before admitting held-out readings; if write isolation cannot be established or verified, the verifier fails closed (or downgrades readings to `diagnostic_only`) and must never advance the ratchet<br/>• **`ABBA` same-parent paired runner:** auto-enabled when dual baseline probes show measurement noise variance `> 1%` (e.g., wall-clock latency/throughput), while deterministic metrics keep single-run speed<br/>• **`L4` self-calibrated plateau counterfactual branching (`evaluateTrajectoryPlateau`):** silent during healthy slope (`No-Harm Gate`), guiding repeat `paired_abba` de-noising when micro-gains fall inside the empirical noise floor and activating 5-tuple quiescent branching with dead-end exclusions and remaining-budget feasibility checks only after noise-cleared self-calibrated step decay or marginal Token-ROI collapse (honoring optional `theoretical_bound` remaining-gap relief) | Avoids double-run benchmark tax and branching overhead on routine tasks while automatically arming anti-overfitting, noise cancellation, and cross-family search on hard optimization plateaus. |
| **3. `Explicit Opt-In / Owner-Gated`**<br/>*(Human-approved or pluggable heavy capabilities)* | • Gate relaxation or primary metric redefinition (mandatory `Owner Gate`)<br/>• Heavy isolated or remote-compute `WorkspaceProvider`s (local unprivileged Git worktrees remain first-class `L0/L1` by default; Docker `--network none` zero-egress qualification, locked-clock remote GPU queues, or cluster runners are opt-in plugins)<br/>• Heavy formal-proof leaves (`Lean 4 / TLA+ / Quint`) and independent dual-session `Verifier-Critic` seats | Keeps high-authority exam changes under human control and keeps heavy IaaS/formal toolchains decoupled from core startup. |

- **Temporal holdout exposure accounting (Contamination Ledger) and three-tier verification funnel (`planned_gap`, extending [PR #10775](https://github.com/loopx-project/loopx/pull/10775)):**
  Spatial out-of-tree physical sealing (`sealed_holdout_ref` + `SHA-256` tamper-proof integrity verification in [PR #10775](https://github.com/loopx-project/loopx/pull/10775)) blocks solver writes to held-out splits, yet repeated read-only candidate filtering across concurrent branches still degrades a static holdout through multiple-hypothesis selection bias (*Winner's Curse*, where the candidate with the largest positive noise fluctuation systematically wins and inflates observed generalization). LoopX therefore complements spatial sealing with temporal and query-frequency exposure accounting (`planned_gap`):
  1. **Monotonic `exposure_count` in `sealed_holdout_ref` metadata:** Maintain an append-only, monotonically non-decreasing `exposure_count` tracking the cumulative number of times a sealed holdout split has been queried for candidate screening or ratchet promotion decisions; `exposure_count` cannot be reset or decremented without rotating to a fresh unexposed sealed split or clearing an explicit human `Owner Gate`.
  2. **Productized three-tier verification funnel & Workbench high-exposure warning:** Gate held-out queries behind a progressive **"second-scale zero-call controlled replay → minute-scale localized paired probe → hour-scale frozen Tier-2 holdout"** funnel—routine branch iteration executes only the first two tiers (Tier-0 deterministic replay against recorded baseline outputs/traces to isolate changed cases, followed by Tier-1 `paired_abba` probes on impacted cases and boundary counterexamples), and only candidates clearing a statistically significant uplift threshold may consume one Tier-2 frozen-holdout exposure budget. Once `exposure_count` exceeds the configured exposure ceiling, Workbench directly surfaces a **"Holdout High-Exposure Warning"** (`留出集高暴露预警`) so over-queried yardsticks never silently certify overfitted gains.
- **Progressive Verification Ladder for semi-open general engineering and research tasks:**
  Unlike closed finite-domain tasks whose complete state coordinates can be enumerated into an upfront ground-truth state machine, general software engineering and open-ended systems research (such as `<15ms` composable CLI retrieval over large trajectory corpora, inference kernel/scheduler tuning, or architectural refactoring) lack a closed global truth table—demanding a heavy formal specification at `Turn-0` would create a prohibitive cold-start barrier. LoopX resolves this boundary through a **Progressive Verification Ladder**: tasks start at `Turn-0` with zero-toggle lightweight executable `GateNode`s plus out-of-tree physical sealing (`out_of_tree_seal`); whenever an agent hits a concrete failure mode in flight (for example, adding a preflight input-bound guard after an oversized-input OOM, or adding a single-worker vs. multi-worker zero-differential check after reduction denominator drift) or enters an `L4` plateau, the newly discovered invariant is hardened via monotonic rightward tightening (`Append-Only Tightening`) into the Goal's `AcceptanceTree / VerifyTree`—allowing open tasks to organically grow their own compact, verifiable iron yardsticks supervising high-throughput generative exploration.

### Learning from successful repairs

A local fix can pass every check and leave the next failure predictable.
For example, an importer learns a separate spelling for each ambiguous unit.
Each ticket closes. The missing abstraction may be an explicit unit on the
input, while the suite tests only known spellings. Waiting for an existing
metric to fall misses this failure mode.

**One Goal owns the outcome and its AcceptanceTree.** A Loop owns work under
its current claim. A session supplies execution context. Reviewing the
mechanism is a choice at the existing replan point, including after successful
delivery. It needs no permanent reviewer session, extra quota lane or timer.
A second Loop is useful for independent verification or different permissions.
It receives a scoped request and returns evidence to the same Goal. A worker
cannot inspect a peer's private history by virtue of sharing the Goal.

| Question | Evidence and decision |
| --- | --- |
| What broke? | Fix the case, record a reproducer and close the met Todo. Do not keep it open to fund research. |
| What keeps producing these cases? | Compare recent repairs, including successes. Reconstruct the decision each patch made. Contrast a missing invariant with independent local defects. Find a new case on which the explanations disagree and a control the proposed change could hurt. Keep the local approach if the cases are unrelated or the experiment has little value. |
| Would acceptance detect the difference? | Replay both implementations on the original suite and a separate challenge set. Check that the intended path ran. Split discovery examples from unseen variants before tuning. Record route coverage, failures, cost and uncertainty separately. Missing access or a path never exercised leaves transfer unknown. |
| What changes next? | Use the existing stride decision for the predicted difference, minimum evidence and cost bound. If warranted, add a counterexample to the shared tree under the rules above. Reusable verification belongs in the domain Verify Tree. Read back the new basis and compare the next intervention against a remeasured incumbent. Keep the original suite as a regression control. |

**Periodic review.** A managed Turn already records what the agent changed
and tested. Keep its journal key with the work record. Do not ask for another
summary or interpret the next action as a description of the repair.

Compare up to six distinct work Turns from the acting agent's bounded evidence
view. Start with the current window, including intermediate work even when
several actions say “await review”. A short window can draw on another Todo
and earlier work on the same Todo. The newest example must be in this window.
Resolve only those keys against committed journals with matching Goal lifetime,
agent, Todo and settlement. Show whole work and validation items with omission
counts. The same evidence reference opens the longer report and original
summary. Missing locators or mismatched records leave references alone.
Never scan all journals or rewrite old receipts to infer a match.

Reports are leads. They cannot prove recurrence, independent validation or
delivery on another Todo. Test a plausible common rule on an unseen variant
and a negative control. The agent can decline, wait, retain or change course.
Review cadence, completion, evaluator authority and tree writes are unchanged.

**Review example.** After a decision to continue A, a repair on B may expose a
shared blind spot in the test suite. Use it to propose a discriminating case.
To claim progress on A, cite A's own subsequent work record. A reused artifact
name or a note beside the plan cannot establish that link. If a decision
explicitly redirected work to B, review B against that decision. Test any
claim of broader improvement on unseen variants that reach the target path.

**Qualification and next slice.** Replay matched histories of repeated patches
and unrelated successes with identical green results. Include duplicates,
accounting, missing attribution and blocked reads. First verify which evidence
the Agent receives. Then compare decisions with and without the review under
the same budget. Measure discovery before a human prompt, false regrouping,
held-out outcomes, regressions and human interventions. A larger test set or
more proposals alone earns no credit. Before automating any further step,
show that a subsequent Loop reads the changed criterion and improves on an
unseen variant. Roll back the advice independently of recorded decisions.

### Ownership and authority

Each cooperating state machine names its state/decision owner, accepted commands
or observations, preconditions, effects, commit point, receipt and downstream
consumer in its owning contract and validation matrix. Never copy production
transition code into a test model as expected truth.

Production state transitions separate three responsibilities:

1. Decode external and historical inputs into legal domain values.
2. Decide purely from an immutable snapshot, command and explicit
   authority-supplied facts, returning a typed decision or effect description
   without performing IO.
3. Execute inside the existing authority boundary, revalidate current
   preconditions, commit durably and pass receipts to the next consumer.

Schema validity and a pure decision never prove that a snapshot is still
current. Locks, CAS, lease generations, source witnesses and provider acceptance
remain owned by their execution boundaries.

### State model and schema

Follow the [state taxonomy](../../product/core-control-plane/state-definitions.md):
persistent domain state, derived decisions, execution/settlement phase and read
projection. Represent independent dimensions as product types and mutually
exclusive branches as sum types. Do not persist a derivable flag merely to
simplify a test or UI badge.

A formal or stateful test model abstracts only the identities, states and
cross-owner dependencies needed by the selected invariants, declaring finite
actor/resource bounds, trace depth, injected faults and omitted details. Bind
model actions to public commands or production transaction entrypoints and read
back durable state independently after each transition. This RFC requires no new
persisted production fields.

### Qualifying a gate

At Turn 0 record the promise and its exclusions. For each new or changed
critical `GateNode`, hold inputs fixed except for a violation of that promise.
Require a valid sample to pass and a known violation to fail consistently for
the expected reason. For example, compare one charge after Turn recovery with
a duplicate charge for that Turn. Only the duplicate must trip the duplicate
charge assertion. Timeouts, missing dependencies and two passes are inconclusive.
Reuse the pair while the check and input basis stay fixed. This example makes
no concurrency claim across storage backends.

For stateful cutovers, enumerate bounded interleavings, inject a fault between
commit and acknowledgement, then replay through the production entrypoint with
independent readback. Bind all three layers to the same trace. Keep one production
decision owner and remove the superseded implementation and bridge tests in
the cutover. A handwritten model or pure proof alone cannot establish runtime
equivalence.

### Where formalization fits

Formalization makes high-leverage rules precise enough to check by machine
without demanding theorem proving everywhere. Start from the user outcome and
concrete counterexamples. Formalize rules where event interleaving, lease or
snapshot generations, time arithmetic or cross-owner handoffs make example tests
too weak; keep open-ended qualitative judgments with their authorized reviewer
and declared inputs. Choose the smallest model capable of expressing the
counterexample, and always evaluate a formal result alongside the fidelity of
its model-to-code mapping.

| Question | Method and evidence boundary |
| --- | --- |
| Can values represent an invalid state? | Types and boundary decoder tests reject malformed states and incompatible wire representations. Current authority is still rechecked at the effect boundary. |
| Can individually valid events interleave into a bad state or leave work stuck? | Bounded enumeration or TLA+/TLC explores critical orderings and checks safety on every prefix. Progress checks state availability, scheduling fairness and gate assumptions; bounded runs qualify only the modeled scope. |
| Does a stable pure rule hold across all inputs? | Small Lean 4 proofs establish pure predicates across their full domain (such as lease deadline arithmetic, UTC review ordering or pagination invariants). Adapters supplying clocks, identities and IO still require implementation tests. |
| Does the production code honor the modeled rule? | Stateful generation, deterministic replay and fault injection map model events onto real commands and durable state owners, reading back effects and retained state on each claimed backend or host. |
| Is an open-ended deliverable acceptable or an optimization net-positive? | Domain-independent verifiers or declared human review decide acceptance; matched A/B and base/head runs measure full cost and effectiveness only after required behaviors pass. |

Wherever irreversible commit, receipt observation and downstream publication can
interleave, model them as separate transitions rather than one atomic step. An
atomic model clarifies a pure rule, whereas crash and concurrency qualification
require exposing the intermediate gap and injecting faults at the matching
implementation seam. Retain both the minimal failing trace and the positive
control, and use targeted semantic mutations to confirm that regressions fail
when a safeguard is removed. The
[Resonate specification](https://github.com/resonatehq/resonate-specification/blob/6b120adc47a45f5b2e796fede1ae6b245e1a6d66/README.md#layout)
illustrates how an abstract rule model, an interleaving model and an
implementation trace checker complement one another.

For instance, the formal invariant for Verify Tree-gated context folding requires
every applied fold to hold passing receipts for all applicable required leaves
at the shared current candidate and acceptance basis. Changing one receipt's
candidate or acceptance digest while holding all other leaves fixed must force
`KeepRaw` in the reference model; real-host replay then verifies the actual swap
decision, retained prefix bytes and durable readback. Cite the model, mapping and
runtime replay as distinct evidence items.

Run cheap checks on every affected change, reserving deeper state-space search
and real-host replay for consequential transitions and declared fault seams.
Weigh acquisition, maintenance and recurring execution cost before promoting a
new verifier. Runtime invocation continues to require existing capability and
acceptance authority.

**System mutation testing (`planned_gap`).** In addition to individual gate controls, assess fault detection across the **five sovereign control-plane state machines**—(1) **`Todo / Lease`** exclusive claiming and `lease_epoch` generation fencing, (2) **`Turn`** admission and once-only idempotent settlement/recovery, (3) **`Steward`** cross-Goal observation and scoped handoff delivery, (4) **`Context Folding`** receipt-gated `VerifiedClose` (`KeepRaw` fallback) and prefix preservation, and (5) **External Channel** idempotency and default-deny public/private boundary isolation—systematic single-point logic mutants (such as dropping an epoch comparison, admitting a stale-basis fold receipt, bypassing `CommitUnknown` authoritative readback, or relaxing audience redaction) are injected into the pure decision owners: every non-equivalent mutant must be deterministically caught by the owning `VerifyTree` leaves, and any surviving mutant must either be proven mathematically/semantically equivalent or closed as an exposed verification gap via a new counterexample `GateNode` (never equating green test counts or line coverage with verifier quality).

### Command and recovery lifecycle

Where a journey crosses state machines, exercise at least: rejection before
dispatch; interruption before commit; commit followed by a lost response; exact
same-operation retry; conflicting retry; lease transfer or expiry; cancellation
during an in-flight effect; process restart; and delayed projection delivery.

Cancellation halts future authorized dispatch under its domain contract without
erasing external effects that may already have committed. Recovery always reuses
the original operation identity. Unknown outcomes require authoritative
reconciliation rather than a fresh identity or blind retry. Pure decision
replay, receipt recovery and counterfactual simulation follow the
[Effect Interpreter](agent-loop-effect-interpreter-v0.md) contracts.

### Detection, containment and recovery evidence

The table below defines cross-owner composition cases rather than a new shared
error enum or incident ledger. Optional drift assessment follows the
[bounded detection contract](optional-semantic-assistance-jev-v0.md#detection-result-and-handoff-to-the-owning-rule);
invalidation of downstream consumers follows
[alignment §3.8](shared-goal-alignment-and-governed-amendment-v0.md#38-invalid-evidence-and-affected-consumers).

| Observation and owning evidence | Permitted containment | Required recovery evidence |
| --- | --- | --- |
| Identity, permission or lease check fails | Refuse new protected execution/commit; stop an owned process only under its qualified Host contract | Current authorized owner and valid preconditions; old output grants no new authority |
| Typed transient Host failure | Existing bounded retry policy, same logical intent and checked attempt budget | Current admission and resolved effect uncertainty; backoff alone proves no repair |
| Independent task/acceptance check fails for a named criterion | Block successful acceptance/settlement in that scope; retain the failed candidate and original identities | Actual repair or permitted replan, then a current check of the criterion and declared inputs |
| Validator unavailable, inconclusive or necessary input unreadable | Preserve lack of evidence and the existing fail-closed gate | Obtain usable evidence; inability to check does not prove content false |
| Observer/model suspects drift | Advisory or an explicitly enabled existing replan path | Domain investigation/current verification; confidence or a non-triggering signal cannot clear a confirmed failure |
| Explicit consumer basis becomes invalid/unavailable | Refuse new current use at its dependency/acceptance boundary; preserve history and unrelated work | Current permitted source and consumer eligibility; confirmed semantic failure also requires criterion revalidation |
| Provider outcome is unknown | Retain intent and hold later effects | Same-operation authoritative readback; no replacement identity |

Each recovery trace preserves the challenged criterion or precondition, source
and validator basis, affected Goal/Todo/Turn/artifact/effect identities,
committed or unknown effects, permitted next action and the check that lifts the
hold. Reuse existing domain records; necessary field extensions belong to their
real producer and consumer rather than a universal wire packet.

Valid JSON and matching hashes around a wrong calculation still fail a criterion
that checks the calculation; file existence never qualifies a semantic claim.
Pin declared verifiers to their version, scope and current source basis. Check
before consequential acceptance, context folding or downstream reuse and after
any basis change, with explicit cost and coverage bounds. Late detection
separates prevented, committed and unknown effects; local state recovery never
silently compensates another provider's external effect.

```text
observation + declared criterion/source basis
  → owning check: failure, insufficient evidence, or bounded concern
  → scoped admission/acceptance decision with original identities
  → authorized repair, replan, takeover or same-operation reconciliation
  → current verification + unresolved-effect readback
  → resume eligible work, or retain a visible scoped restriction
```

These arrows compose existing owners rather than a global state machine. Taking
over unfinished repair work requires current ownership, honest failed/unknown
state and existing execution admission—not passing the completion validator in
advance—and recovery is claimed only after independently satisfying the affected
criterion.

The last trusted recovery point is a **named verified basis**: identities,
pinned artifact/source versions, applicable validation and effect receipts. When
only the phase journal survives, claim phase recovery only; missing artifacts,
versions or verification scope require explicit bounds and authorized
revalidation rather than silent workspace rollback. Replan acceptance, context
delivery, process continuation and business recovery remain distinct.

### Safety and conditional progress

Safety invariants hold on every explored prefix. Progress claims explicitly name
their enabling assumptions: eventual provider availability, a current authorized
owner, sufficient budget, eventual delivery and fair scheduling opportunity. An
open user gate or permanently unavailable provider invalidates those progress
assumptions and must remain visibly held rather than be reported as a completed
run. Bounded exploration qualifies its declared schedule or finds a
counterexample; unbounded liveness requires a fairness-annotated proof and an
explicit implementation-refinement argument.

**Workspace repair replay (SYS-3, SYS-4).** The [four-step trace](verify-tree-workspace-replay.json)
starts with one claimed implementation Todo in a shared repository's canonical
checkout. Keep the Goal, agent and Todo fixed. Request admission with
`quota should-run --codex-app` for Turn IDs A, A, B, C without moving the
checkout or committing progress. Each row gives the expected action, repair
permission, heartbeat observation and distinct prior repair Turns, newest first.

The retry of A must leave B with one prior Turn. Counting requests would
escalate B too early. Given another eligible wake and two durable repair
receipts, C must request replanning with both IDs and close repair and recovery
delivery. Normal delivery stays closed throughout. Read the decision receipt
after every step and verify zero quota debits. The trace ends before settlement.

Run `uv run --extra test python -m pytest -q tests/control_plane/test_verify_tree_release_invariants.py -k workspace_guard_replan`
on File and SQLite. A replacement adapter can use its own setup and receipt
reader. Preserve the fresh-process retry and final readback. Keep the trace (`rewrite_invariant`)
separate from the 2.x checkout setup and CLI spelling (`2x_transitional`).

### Provider contract

Execute the same semantic scenarios against each claimed backend across its real
durability boundary. Crash and ambiguity injection may vary by provider, but an
in-memory double never qualifies PostgreSQL, SQLite or File stores. External
effect guarantees remain owned by
[provider acceptance](provider-effect-acceptance-v0.md), and domain verifiers
run outside the solver's write boundary.

## 6. Alternatives and design choices

- **Scattered example tests and ad-hoc patches alone:** miss cross-owner
  interleavings and allow fast autonomous iteration to accumulate redundant
  defensive layers without recording which user outcome or counterexample each
  guard protects.
- **One monolithic global state machine or mandatory universal theorem proving:**
  explodes state space, blurs single-owner authority boundaries and stalls
  practical product delivery.
- **Chosen design — Verify Tree over single-owner semantic state machines with
  layered verification:** keeps domain authority modular, formalizes only
  high-risk pure rules and interleaving seams, anchors replayable
  counterexamples to real entrypoints, and gives subtractive refactoring a
  frozen acceptance contract. Adopt external model-checking or proof tools only
  where they lower validation risk or cost for a concrete slice.

## 7. Safety, privacy and compatibility

Qualification runs use synthetic isolated Goals, disposable stores and
controlled providers without mutating active Goals, emitting live external
notifications or requiring paid model calls unless an explicit benchmark tier
opts in. Public counterexamples and Verify Tree fixtures contain bounded
synthetic facts, never private user transcripts or local host paths, and
cross-domain transfer carries only permitted receipts and references. Wire
versions, `omitted`/`null`/clear distinctions, receipt identities and
feature-off behavior remain unchanged unless separately approved by their owning
contract.

## 8. Three-loop evolution, migration and rollback

### Evolution across three loops

Verify Tree turns verification from a post-hoc gate into a three-loop evolution
engine:

1. **Loop 1 — Improve work within the task.** Hold the Verify Tree version and
   deciding verifier fixed during task execution and candidate comparison. Use
   fast local checks and existing counterexamples to guide the next repair, and
   invoke stronger checks when their evidence can change admission, acceptance,
   context folding or continuation.
2. **Loop 2 — Improve the tree.** Promote recurring production incidents, Steward
   review findings or design insights into explicit rules backed by a
   reproducible old failure, expected decision and held-out positive control.
   Replay old and new rules over matched traces to surface missed failures,
   false rejections and added verification cost for owner review. Domains
   lacking a fast exact verifier may introduce a cheap diagnostic proxy,
   calibrated on held-out cases against a stronger solver-isolated check; if
   correlation weakens, demote the proxy back to advisory status until
   recalibrated.
3. **Loop 3 — Subtractive refactoring and rewrite against the tree.** Freeze the
   Verify Tree, counterexample corpus and matched measurement protocol, then
   replace or delete redundant layers—such as
   [Issue #9852](https://github.com/loopx-project/loopx/issues/9852) Python/TS
   twin duplication, per-RPC short-lived IPC wrappers or legacy frontend
   stacks—one reversible slice at a time through real entrypoints. Mandatory
   behavior and recovery leaves must pass before comparing independently
   accepted outcomes, latency, full token/USD cost and human attention against a
   strong Stop-Hook control sharing the same independent check. Track one-time
   verifier authoring cost separately from recurring execution overhead.

LoopX self-hosting is the first proving ground. External domains reuse the same
outcome-to-evidence tree semantics, versioned basis rules and three-loop
protocol while supplying domain-owned state schemas, solver-isolated verifiers
and authorized fixtures.

### Cutover and rollback

Establish independent invariants and minimal counterexamples before replacing an
implementation, verify pinned `base`/`head` equivalence through the same
production entrypoint, cut over one cohesive owner and delete the superseded
code path. Retain only bounded compatibility readers with explicit retirement
conditions, and remove temporary comparison harnesses once cutover completes.
Roll back any slice through its owning protocol while preserving committed
receipts and unresolved recovery obligations; this RFC authorizes no silent data
migration.

## 9. Validation and acceptance

| Claim | Evidence | Required result | Boundary |
| --- | --- | --- | --- |
| Legal internal states | Typecheck negative cases and boundary decoder tests | Invalid combinations rejected; supported wire input preserved | Types are not authorization |
| Deterministic decision | Same trusted facts and command; input isolation check | Equal decisions and unchanged observable inputs | No IO or clock read in the selected pure core |
| Composition safety | Independently specified model over bounded action/fault sequences | No stale commit, repeated debit, mixed-generation read or invented receipt | State the explored domain and omitted cases |
| Recovery progress | Named fair schedules with available dependencies | Same work resumes or reaches its contractually visible gate | No unbounded liveness claim |
| Implementation agreement | Pinned base/head production-entrypoint traces and independent durable readback | Intended semantics preserved; disclosed changes independently justified | Real affected backend required |
| Test sensitivity | A historical defect or deliberate semantic mutation | The relevant invariant fails before/faulted and passes after repair | Do not derive expectations from candidate output |
| User-visible continuity | Affected CLI and packaged App/Lark journeys | Truthful state, next action and original-context result | Omitted entrypoints explicitly unqualified |
| Business error containment | Valid identity/hash with content violating the declared criterion | Independent failure blocks new successful acceptance/use in that scope | Malformed-packet detection alone is insufficient |
| Recovery and fold basis | Artifact, verifier, criterion or source changes between check and use | Old success cannot qualify a new basis or fold raw context; unknown effects require readback | No arbitrary filesystem/external-effect rollback claim |

Record the random seed or deterministic enumeration bound, normalized
observations, failure/skipped counts and minimal counterexample in PR evidence.
Shrink failing traces without dropping the causal prerequisite that triggered
the bug, and retain only counterexamples that protect durable behavior.

### Efficiency evidence follows the behavior claim

The [behavior-and-efficiency microbenchmark suite](https://github.com/loopx-project/loopx/blob/5b72966c4d42631a605a9bfd95f144df22aff977/benchmark/microbench/README.md)
illustrates how efficiency claims attach to Verify Tree behavior nodes across
three bounded subclaims: recovering decision-critical context, preserving
failure facts and open obligations across working-set changes, and maintaining
replay-safe settlement authority. Deterministic Tier-0 checks and live
model-consumption probes substantiate distinct leaves; real-host end-to-end
composition is qualified separately. Whenever either arm fails a required
behavior check, retain the numbers for diagnosis and withhold any efficiency
claim.

For context-capacity work, report peak window occupancy and minimum headroom
when the effective window is known, labeling per-request input proxies and
keeping unobserved denominators unknown. Report cumulative input, cached versus
uncached input, output, wall time, model/tool round trips and verification or
recovery overhead separately: a smaller initial packet can trigger extra follow-up
reads, and lower peak tokens can coexist with higher uncached input or wall-clock
latency. Compare identical accepted work from matched start states, hosts,
models and budgets—using same-version A/B for runtime switches, fixed-setting
`base`/`head` for code changes and repeated A/A runs to bound noise—while keeping
historical measurements tied to their original conditions.

Verify Tree fuses both **Tier-0 / Tier-1 microbenchmarks** and **Tier-2 / Tier-3
academic long-horizon effectiveness × efficiency benchmarks** into its leaf
acceptance hierarchy:

- **`B01` — Tier-0 / Tier-1 Dual-Model Microbenchmarks (`benchmark/microbench` M1–M3,
  [PR #9508](https://github.com/loopx-project/loopx/pull/9508),
  [PR #10292](https://github.com/loopx-project/loopx/pull/10292)):** **M1**
  verifies scoped demand-read (`context-read --select`, preserving runnable
  selection, blocked `P0` visibility, and pointer recovery); **M2** verifies
  `VerifiedClose` + `Stage-then-Swap` (`FoldToReceipt` / `EpochReset` preserving
  verbatim `failure_facts` & `open_obligations` and net-positive token savings,
  otherwise falling back to `KeepRaw`); and **M3** verifies
  claim/gate/once-only idempotent settlement plus a matched Stop-Hook
  counterfactual. If any mandatory behavior leaf fails on Base or Head,
  efficiency metrics degrade strictly to `diagnostic_only`.
- **`B02` — Tier-2 / Tier-3 Long-Horizon RSI & Meta-Reasoning Benchmarks
  (`FrontierCS-2 / SForge / EdgeBench` &
  [Target/Yardstick/Stride decisions](target-yardstick-stride-decisions-v0.md)):**
  maps the four recurring long-horizon autonomous failure modes directly into
  verifiable branches: (1) denominator / control-tax (`<5%` target) and
  uncached-token churn elimination; (2) myopic local hill-climbing plateau
  escape via explicit `Target / Yardstick / Stride` (`grow / switch / verify`)
  meta-decisions; (3) non-scalar proxy Yardstick local-neighborhood fidelity
  calibration against solver-isolated authoritative Oracles on held-out sets
  (preventing top-rank inversion); and (4) confirmation-deadline accounting plus
  same-state counterfactual sandbox branching $\tau_B(s; a, a_0, \pi)$
  protecting incumbent verified artifacts—requiring paired causal uplift
  ($\Delta J > 0$).

### Self-hosting branches and transfer

LoopX bootstraps the Verify Tree across three self-hosting branches before
widening host and external-domain coverage:

**Trustworthy PR review evidence.** Maintainers and Steward monitors need
current-head evidence before acting on a PR. In
[PR #9546](https://github.com/loopx-project/loopx/pull/9546), the
[ordering proof](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardExactHeadReviewOrder.lean#L39)
verifies record preservation, UTC timestamp ordering, tie-breaking and fallback
when actionable timestamps are unreadable; the
[link-correlation proof](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardReviewLinkCorrelation.lean#L35)
separates unique node-ID matching from completeness-gated fallback; and the
[pagination proof](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardReviewLinkPagination.lean#L50)
plus [implementation tests](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/tests/test_steward_pr_merge_and_review_signal.py#L470)
bind bounded reads to real review payloads while keeping exact single-item
matches usable when full collection fails. The open pagination candidate
[PR #9548](https://github.com/loopx-project/loopx/pull/9548) contributes a
decisive [cross-generation counterexample](https://github.com/loopx-project/loopx/blob/973f8178c2a3309071880d7c8c9f16ae8c8973ee/regression/StewardPrSignalPagination.lean#L1496):
pages reporting equal total counts and disjoint IDs can still mix two repository
generations, requiring the consumer to retain the last confirmed snapshot rather
than overwrite it (distinct from a verified empty list), and remains marked as
candidate evidence until owner merge.

**Safe context folding.** Transferring that same basis-consistency rule to
working-set compression exposes a critical boundary: all required leaves may show
passing receipts while one receipt is bound to an older candidate or acceptance
digest. Under [VerifiedClose](verifier-hook-co-design-v0.md#3-verifiedclose),
current candidate, acceptance digest, verifier version, Goal/Todo identity,
parent epoch and child scope must agree where applicable; partial, stale, failed
or unreadable evidence must force `KeepRaw` with a scoped reason, and an
ordinary Todo completion receipt alone never proves independent verifier
acceptance. Even after current verification passes, no-open-obligation and
low-overlap preconditions still apply before
[Stage-then-Swap](history-working-set-context-policy-v0.md#atomic-fold-and-prefetch-stage-then-swap-next_command-hydration)
evaluates bounded prefetch and beneficial replacement. Host replay must verify
acceptance, fold eligibility and actual swap independently, preserving a
byte-identical parent prefix for KV-cache reuse and isolating private evidence.
Models may propose a folding strategy; the host and owning contracts admit and
execute it.

**Turn recovery and successor admission.** Cross-machine handoffs preserve
original operation and lease generations, durable commits, receipt readback,
successor publication/admission and result delivery across four checks:

| Check | Sequence and expected observation |
| --- | --- |
| Original effect recovery | The provider commits, its response is lost, and the process restarts. Read back the same operation: return the original receipt without re-debiting when committed, retry under the same identity and current authority when authoritatively absent, or hold pending reconciliation when unknown. |
| Stale lease generation | A newer lease generation becomes active before the prior executor's first writeback arrives. Reject new protected effects from the stale generation while keeping historical readback under its own permission rules. |
| Stale successor evidence | A successor Todo is recorded, then reassigned or deferred before a late ACK closes the prior replan Turn. Reject stale successor readiness as current closeout evidence, preserve the original Turn recovery identity, and require independent admission for the successor Turn. |
| Conditional progress | When durable state is readable, applicable gates clear, current authority and budget hold, and scheduling is fair, verify that recovery leaves the eligible successor runnable and record both assumptions and observed outcome. |

The [bounded Turn TLA+ model](../../../tests/models/turn_recovery/README.md)
(single-step settlement),
[stateful recovery tests](../../../tests/control_plane/test_turn_recovery_state_machine.py)
and [lease deadline Lean proofs](../../../tests/models/host_lease/README.md)
anchor individual seams; shared counterexamples must also replay through
production Turn and native `quota` entrypoints, including quiet-turn versus
mandatory-replan versus already-durable writeback comparisons tracking host
starts, Turn bindings and debit counts.

## 10. Operational contract

This RFC introduces no background service or manual operator ritual. Existing
status and attention projections surface pending work, unknown effects, held
gates and delivery gaps. Qualification receipts bind to the exact commit and
storage backend; passing formal models or synthetic replays never auto-promote a
runtime profile or flip a default flag.

## 11. Normative delivery plan

| Milestone | Delivery | Entry | Exit | Rollback |
| --- | --- | --- | --- | --- |
| M1 | One typed decision/settlement boundary rejecting illegal states | Real caller and independent invariant | Types, decoder compatibility and public-path evidence; no full-composition claim | Revert bounded replacement |
| M2 | `ownership → writeback → settlement` recovery sequence and initial Verify Tree self-hosting pilot (PR review + stale-receipt fold replay) | M1 plus named real backends, fault seams and pinned counterexamples | Bounded traces, mutation sensitivity, lease/crash readback and real-entrypoint `KeepRaw` / `FoldToReceipt` verification | Retain durable counterexamples; revert rule or adapter change |
| M3 | Successor scheduling, original-context delivery and Loop 3 subtractive slice gates | Real scheduler/delivery callers and M2 contract | Conditional progress, matched behavior-first cost evidence and packaged UI/CLI/Lark readback | Existing slice/delivery rollback |

Execution tracks existing domain tasks and roadmap checkpoints without blocking
bounded repairs on unrelated migrations. The
[quiet-to-due Monitor checkpoint](ledger/typescript-control-plane-migration-v0/2026-10-02-monitor-quiet-due-recovery.md)
records bounded CLI replay/successor evidence and its explicit M2/M3 limits.

### Turn settlement qualification boundary

Within the Turn bounded context (`98acf52e7e41c193959bd45db622c65298273714`
initial baseline), TypeScript (`settlement_provider.ts`) admits provider returns
and readback before Python checkpoints, aborts a rejected attempt or retries an
authoritatively absent effect, while Python retains callback invocation and
journal IO—replacing duplicated classification wrappers without adding a
universal effect executor.

Bounded exploration covers three ordered effects (`writeback`, `quota` spend,
terminal closeout), single-fault interruption around commit or checkpoint,
unresolved readback hold, explicit failed-turn retry and idempotent replay.
`tests/test_loopx_turn_settlement_recovery.py` drives the production Turn
entrypoint and File journal against a durable **synthetic** provider ledger
(verifying single commit per logical effect, ordered phases, retained prepared
intent, zero duplicate host runs and conditional progress, with four pre-fix
identity/completion regressions), while `tests/test_loopx_turn_driver.py`
exercises real CLI writeback and quota providers over disposable File state.
Process-exception injection does not claim power-loss durability, and lease
transfer, stale-owner races, PostgreSQL authority, successor scheduling and
App/Lark delivery remain open under M2/M3.

### Source-grounded implementation sequence

The table below tracks independent M2/M3 and roadmap R2/R3/R4 composition slices
(source baseline `233cc76fd22760947d73e1501032b8b77e28148b`); candidate
checkpoints do not imply full M2 completion.

| Bounded outcome | Existing entry and owner | Current checkpoint and decisive exit |
| --- | --- | --- |
| Unavailable declared ancestry prevents current use | `Delegations.read/start`, `delegation_results.py`, `delegation_result_use.ts` | `current_use` separates historical completion from present eligibility. New dispatch, adoption and settlement share ancestry checks; same-operation replay only reads back. Real File/SQLite three-level counterexamples and the packaged team reader cover withdrawal, cause/input references and restored readback. |
| Independent failure can recheck the original task | `executor`, `task_validation_failure.ts`, canonical controller JSON, `Delegations.revalidate` | Qualified postcondition failures retain repair/replan; legacy detail still routes to generic repair. Explicit CLI/MCP/App revalidation uses the original Turn's cached result: unchanged failure remains rejected, repaired artifacts continue original settlement without repeating Host work. A retained recheck intent and original committed receipts recover response loss through the same operation; replay produces no new Host or quota effects. |
| Shadow review explains criteria and coverage | progress-review receipt/context, `progress_review_evidence.ts`, canonical acceptance inspect | Select current canonical task criteria; exact GoalRef preserves instance identity, while changed tasks or recreated instances withdraw old judgments. Independent older cores retain only the legacy manual-study shape; canonical scope never downgrades. Show separate dimensions, declared-file net change, missing evidence and unreadable storage. Default off and existing assist trigger rules retain their semantics. |

`validation_failed` extensions flow through canonical JSON, code generation and
vocabulary definitions rather than hand-edited bindings; malformed Host output
is never misclassified as a postcondition failure. `revalidate` is an explicit
effectful recovery operation that continues settlement once repaired artifacts
pass, without editing code, rerunning models, switching Agents or erasing
unresolved journal effects. Failed-Turn retry at
`validation_stage=task_postcondition` reuses cached Host output to rerun
validation only, whereas actual artifact repair requires current bounded
execution admission followed by pinned criterion revalidation; a generic
zero-exit command without a retained verification basis never creates a durable
business checkpoint.

Ancestry admission reads at most 64 operations across 16 levels, deduplicating
repeated operation reads under a 15-second elapsed budget for starting new
checks (already running validators keep their configured timeouts; budget
exhaustion fails closed as unavailable rather than cached success, and multiple
local delegation inputs do not form an atomic cross-source snapshot). Optional
`acceptance_scope` stays within workspace registry/runtime paths and excludes
private commands or host paths from model prompts; CLI, MCP, packaged App and
affected Lark surfaces share the same owner without Lark-specific wire
protocols, while live correction, remote exactly-once, takeover, observer
quality and intervention retain their dedicated RFC owners.

- **Cross-machine release invariant consolidation:** Executable release checks across File and SQLite backends (`tests/control_plane/test_verify_tree_release_invariants.py`) are consolidated alongside existing Lean 4 proofs (`regression/`) and bounded host-lease/turn-recovery models (`tests/models/`); see [the VerifyTree consolidation checkpoint ledger](ledger/verify-tree-v0/2026-12-05-v2-4-2-consolidation-checkpoint.md) for exact baselines and retained M2/M3 open items.
- **Multi-agent replan liveness and execution readiness:** Presentation-budget-independent deferred-resume fairness, peer-lane isolation for unclaimed cross-peer blocked successors, the Vision ACK anti-spin vs. liveness rewrite contract, and executor plan-entitlement readiness are pinned in [the multi-agent replan liveness VerifyTree checkpoint](ledger/verify-tree-v0/2026-12-06-multi-agent-replan-liveness-verify-tree.md) and enforced on real File + SQLite backends in `tests/control_plane/test_verify_tree_release_invariants.py`.
- **Steward token efficiency and context continuity (`S1`–`S6`):** Lossless multi-section private-capture offload, commit-after-completion semantic delta delivery with cascade-rollover re-framing, source binding (`manager_input_matches`), `not_read` authority honesty, primed boilerplate elimination without Turn-1 clause loss, and behavior-gated token-efficiency ratchets are pinned in [the Steward token efficiency VerifyTree checkpoint](ledger/verify-tree-v0/2026-12-06-steward-token-efficiency-verify-tree.md); public L0/L1 context-delivery checks run in `loopx`, while deep L2 Steward suites live in the external private pack (`loopx-core-deep` in `loopx-project/loopx-verify-trees`).
- **Unified TypeScript VerifyTree spine, anti-drift guard, and `externalPackBindings` public/private split:** The executable TypeScript spine and mechanical anti-drift guard (`loopx/control_plane/verify_tree/`, `examples/control_plane/verify-tree-drift-smoke.py`) encoding `J01`–`J10`, `B01`–`B02`, `SYS-1`–`SYS-9`, `S1`–`S6`, the 7 public L0/L1 suites, BYOC vertical RSI `DomainVerifyTreePack` schemas, `externalPackBindings` (`loopx-core-deep` in `loopx-project/loopx-verify-trees` with `LOOPX_PRIVATE_VERIFY_TREES_DIR` unmounted `skipped_unmounted_public_contributor` vs. mounted checkout/manifest/suite validation and optional pinned-revision/SHA-256 enforcement, zero Git submodules), and `qualified_on_main` vs. `candidate_in_review` vs. `planned_gap` boundaries are recorded in [the unified TypeScript tree and domain-pack checkpoint](ledger/verify-tree-v0/2026-12-06-unified-ts-tree-and-domain-pack-architecture.md).

## 12. Open decisions

1. **Smallest sufficient M2 exploration bounds:** Domain and testing maintainers
   select the minimal actor/fault bounds per cross-owner slice, preferring
   existing fixtures and deterministic enumeration before adding external
   checkers.
2. **Production `VerifiedClose` fold-gate cutover:** Confirm the exact durable
   receipt index and latency budget required before switching live context
   folding from ordinary completion receipts to strict Verify Tree leaf-receipt
   enforcement by default.
3. **External-domain proxy calibration:** Define the minimum held-out sample
   size and rank-agreement floor for keeping cheap proxy verifiers active in
   non-LoopX domains.
4. **`@loopx/verify-tree` package & projection cutover:** Sequence the landing
   of the declarative TypeScript `@loopx/verify-tree` registry and
   `DomainVerifyTreePack` loader so transitional `tests/verify_tree/*.py`
   black-box probes are absorbed cleanly via `LOOPX_VERIFY_BIN` without
   creating duplicate CI maintenance.
5. **Two-stage `AcceptanceTree` cutover, temporal holdout exposure accounting, sovereign Mutation-Score qualification, and clean-slate zero-session qualification:**
   Complete **Stage-1** foundational convergence first—fusing `GoalAcceptance`,
   autonomous `AcceptanceTree` evolution (`GateNode` + `MetricNode`), adaptive
   first-screen metric rendering, zero-ceremony turn recovery, and domain-neutral
   `paired_abba` / `out_of_tree_seal` leaf runners ([PR #10775](https://github.com/loopx-project/loopx/pull/10775)),
   followed by temporal holdout exposure accounting (`sealed_holdout_ref`
   monotonic `exposure_count`, the Tier-0 controlled-replay → Tier-1 localized
   paired-probe → Tier-2 frozen-holdout funnel, and Workbench high-exposure
   warnings) and single-point Mutation-Score qualification across LoopX's five
   sovereign control-plane state machines (complementing [PR #10865](https://github.com/loopx-project/loopx/pull/10865))—before
   or alongside **Stage-2** external domain validation from brand-new zero-state
   sessions (without pre-baking task-specific VerifyTree scripts in maintenance
   branches), using frontier reasoning models and the **Progressive Verification
   Ladder** on multi-hop CLI retrieval and systems/kernel workloads while feeding
   exposed friction back into general LoopX primitives.

## Appendix A: Execution ledger

Source checkpoints and subsequent delivery evidence live in
[`ledger/verify-tree-v0/`](ledger/verify-tree-v0/).
The directory is the index. Keep historical entries append-only and refine
the current normative plan here rather than treating a dated checkpoint as a
permanent execution queue.
