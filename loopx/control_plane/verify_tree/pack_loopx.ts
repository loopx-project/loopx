import type {
  DomainVerifyTreePack,
  LedgerCheckpointBinding,
  VerifierLeafBinding,
} from "./types.ts";

/**
 * Closed transitional allowlist of public L0/L1 Python suites under `tests/verify_tree/`.
 * Any new `tests/verify_tree/*.py` file outside this set (and not listed as a
 * migrated external-pack path during Slice A transition) fails `drift_guard.ts`
 * unless explicitly bound to a canonical node in `LOOPX_VERIFY_TREE_PACK`.
 */
export const TRANSITIONAL_PYTHON_VERIFY_TREE_ALLOWLIST: ReadonlySet<string> =
  new Set<string>([
    "tests/verify_tree/test_nextgen_portable_contract_tree.py",
    "tests/verify_tree/test_nextgen_cli_entrypoint_tree.py",
    "tests/verify_tree/test_nextgen_quota_settlement_tree.py",
    "tests/verify_tree/test_nextgen_turn_driver_executor_tree.py",
    "tests/verify_tree/test_nextgen_context_delivery_tree.py",
    "tests/verify_tree/test_nextgen_coordination_hooks_tree.py",
    "tests/verify_tree/test_nextgen_projection_output_budget_tree.py",
  ]);

const RELEASE_INVARIANTS_LEAF: VerifierLeafBinding = {
  id: "leaf-release-invariants-file-sqlite",
  runner: "pytest_release_invariant",
  path: "tests/control_plane/test_verify_tree_release_invariants.py",
  lifecycle: "active",
  writeBoundaryIsolated: true,
  summary: "Cross-machine File + SQLite release invariants (Invariants 1-8)",
};

const PORTABLE_CLI_TREE_LEAF: VerifierLeafBinding = {
  id: "leaf-portable-cli-contract-tree",
  runner: "cli_blackbox",
  path: "tests/verify_tree/test_nextgen_portable_contract_tree.py",
  lifecycle: "active",
  transitionalPythonBridge: true,
  writeBoundaryIsolated: true,
  summary: "LOOPX_VERIFY_BIN black-box portable Goal/Todo/Turn/Quota CLI contracts (L0/L1)",
};

const CLI_ENTRYPOINT_TREE_LEAF: VerifierLeafBinding = {
  id: "leaf-cli-entrypoint-contract-tree",
  runner: "cli_blackbox",
  path: "tests/verify_tree/test_nextgen_cli_entrypoint_tree.py",
  lifecycle: "active",
  transitionalPythonBridge: true,
  writeBoundaryIsolated: true,
  summary: "LOOPX_VERIFY_BIN CLI entrypoint, registry routing, doctor/check boundary contracts (L0/L1)",
};

const QUOTA_SETTLEMENT_TREE_LEAF: VerifierLeafBinding = {
  id: "leaf-quota-settlement-contract-tree",
  runner: "cli_blackbox",
  path: "tests/verify_tree/test_nextgen_quota_settlement_tree.py",
  lifecycle: "active",
  transitionalPythonBridge: true,
  writeBoundaryIsolated: true,
  summary: "LOOPX_VERIFY_BIN black-box quota admission, lease fencing, and idempotent settlement contracts (L0/L1)",
};

const TURN_DRIVER_EXECUTOR_TREE_LEAF: VerifierLeafBinding = {
  id: "leaf-turn-driver-executor-contract-tree",
  runner: "cli_blackbox",
  path: "tests/verify_tree/test_nextgen_turn_driver_executor_tree.py",
  lifecycle: "active",
  transitionalPythonBridge: true,
  writeBoundaryIsolated: true,
  summary: "LOOPX_VERIFY_BIN black-box turn plan/admission/validation/writeback lifecycle contracts (L0/L1)",
};

const CONTEXT_DELIVERY_TREE_LEAF: VerifierLeafBinding = {
  id: "leaf-context-delivery-contract-tree",
  runner: "cli_blackbox",
  path: "tests/verify_tree/test_nextgen_context_delivery_tree.py",
  lifecycle: "active",
  transitionalPythonBridge: true,
  writeBoundaryIsolated: true,
  summary: "LOOPX_VERIFY_BIN progressive pointer read, capture SHA-256 verification, and delta fallback contracts (L0/L1)",
};

const COORDINATION_HOOKS_TREE_LEAF: VerifierLeafBinding = {
  id: "leaf-coordination-hooks-contract-tree",
  runner: "cli_blackbox",
  path: "tests/verify_tree/test_nextgen_coordination_hooks_tree.py",
  lifecycle: "active",
  transitionalPythonBridge: true,
  writeBoundaryIsolated: true,
  summary: "LOOPX_VERIFY_BIN local coordination authority CAS/lease and post-writeback hook contracts (L0/L1)",
};

const PROJECTION_OUTPUT_BUDGET_TREE_LEAF: VerifierLeafBinding = {
  id: "leaf-projection-output-budget-contract-tree",
  runner: "cli_blackbox",
  path: "tests/verify_tree/test_nextgen_projection_output_budget_tree.py",
  lifecycle: "active",
  transitionalPythonBridge: true,
  writeBoundaryIsolated: true,
  summary: "LOOPX_VERIFY_BIN start-goal compact projection and CLI output budget lossless readback contracts (L0/L1)",
};

const LEDGER_V242_CONSOLIDATION: LedgerCheckpointBinding = {
  englishPath:
    "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-05-v2-4-2-consolidation-checkpoint.md",
  chinesePath:
    "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-05-v2-4-2-consolidation-checkpoint.zh-CN.md",
  lifecycle: "active",
};

const LEDGER_MULTI_AGENT_LIVENESS: LedgerCheckpointBinding = {
  englishPath:
    "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-06-multi-agent-replan-liveness-verify-tree.md",
  chinesePath:
    "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-06-multi-agent-replan-liveness-verify-tree.zh-CN.md",
  lifecycle: "active",
};

const LEDGER_UNIFIED_TS_ARCHITECTURE: LedgerCheckpointBinding = {
  englishPath:
    "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-06-unified-ts-tree-and-domain-pack-architecture.md",
  chinesePath:
    "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-06-unified-ts-tree-and-domain-pack-architecture.zh-CN.md",
  lifecycle: "active",
};

const LEDGER_STEWARD_EFFICIENCY: LedgerCheckpointBinding = {
  englishPath:
    "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-06-steward-token-efficiency-verify-tree.md",
  chinesePath:
    "docs/architecture/rfcs/ledger/verify-tree-v0/2026-12-06-steward-token-efficiency-verify-tree.zh-CN.md",
  lifecycle: "active",
};

export const LOOPX_VERIFY_TREE_PACK: DomainVerifyTreePack = {
  packId: "loopx-self-host",
  packVersion: "0.2.0",
  zeroEgressRequired: false,
  rfcPair: [
    "docs/architecture/rfcs/verify-tree-v0.md",
    "docs/architecture/rfcs/verify-tree-v0.zh-CN.md",
  ],
  rootOutcome: {
    kind: "root_outcome",
    id: "L0",
    statement:
      "Deliver independently verified outcomes within bounded budgets and minimal human attention.",
    metaInvariants: [
      {
        id: "M1",
        title: "Behavior-Before-Efficiency Gate",
        rule: "Deterministic behavior and recovery leaves strictly precede cost/efficiency attribution (<5% control-plane tax target; failed mandatory leaves degrade metrics to diagnostic_only).",
      },
      {
        id: "M2",
        title: "Zero-Ceremony Entry & Bitter-Lesson Subtraction",
        rule: "Keep uncontested entry zero-ceremony and retire superseded shims, wrappers, and dual-stack twins against a frozen VerifyTree under Loop 3.",
      },
      {
        id: "M3",
        title: "Hard Write-Boundary Isolation",
        rule: "Adjudicating verifiers, held-out sets, and public/private boundary scans stay strictly outside the solver agent's writable scope.",
      },
    ],
    domainIds: ["DOM-A", "DOM-B", "DOM-C", "DOM-D", "DOM-E"],
  },
  domains: [
    {
      kind: "domain",
      id: "DOM-A",
      title: "Workbench Chat",
      journeyIds: ["J01", "J02"],
      benchmarkIds: [],
    },
    {
      kind: "domain",
      id: "DOM-B",
      title: "Workbench Loop",
      journeyIds: ["J03", "J04", "J05"],
      benchmarkIds: [],
    },
    {
      kind: "domain",
      id: "DOM-C",
      title: "Lark / Feishu Collaboration",
      journeyIds: ["J06", "J07", "J08"],
      benchmarkIds: [],
    },
    {
      kind: "domain",
      id: "DOM-D",
      title: "Global Steward",
      journeyIds: ["J09", "J10"],
      benchmarkIds: [],
    },
    {
      kind: "domain",
      id: "DOM-E",
      title: "Long-Horizon Effectiveness x Efficiency & RSI Benchmarks",
      journeyIds: [],
      benchmarkIds: ["B01", "B02"],
    },
  ],
  systemInvariants: [
    {
      kind: "system_invariant",
      id: "SYS-1",
      title: "Single Pure-TS Decision Owner & Transactional CAS Authority",
      ownerContract: "loopx/control_plane/effect_program.ts",
      maturity: "qualified_on_main",
      predicateSummary:
        "Each domain state transition is decided once by a pure TypeScript owner and committed under File/SQLite/PostgreSQL CAS authority without parallel Python truth.",
      counterexample:
        "Dual .py/.ts decision drift or stale-revision overwrite mutates Todo state without CAS rejection.",
      leafBindings: [
        RELEASE_INVARIANTS_LEAF,
        {
          id: "leaf-ts-control-plane-typecheck",
          runner: "tsc",
          path: "tsconfig.control-plane.json",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Strict TypeScript control-plane compilation gate",
        },
        CLI_ENTRYPOINT_TREE_LEAF,
        TURN_DRIVER_EXECUTOR_TREE_LEAF,
        COORDINATION_HOOKS_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "system_invariant",
      id: "SYS-2",
      title: "Exclusive Lease & lease_epoch Generation Fencing",
      ownerContract: "loopx/control_plane/work_items/task_lease.py",
      maturity: "qualified_on_main",
      predicateSummary:
        "Transferred or expired leases increment lease_epoch and reject stale protected writes while preserving read-only history.",
      counterexample:
        "Prior executor commits late Todo update or completion after lease transfer or wall-clock rollback.",
      leafBindings: [
        RELEASE_INVARIANTS_LEAF,
        {
          id: "leaf-lean-host-lease-deadline",
          runner: "lean4",
          path: "tests/models/host_lease/Deadline.lean",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Lean 4 delegated lease deadline arithmetic proof (PR #9523)",
        },
        QUOTA_SETTLEMENT_TREE_LEAF,
        COORDINATION_HOOKS_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION],
    },
    {
      kind: "system_invariant",
      id: "SYS-3",
      title: "Once-Only Idempotent Settlement & Prepared/Ambiguous Commit Preservation",
      ownerContract: "loopx/control_plane/turn_driver/settlement.ts",
      maturity: "qualified_on_main",
      predicateSummary:
        "Lost provider responses preserve prepared/ambiguous state and reconcile via same-operation readback with at-most-once debit and host launch.",
      counterexample:
        "Committed writeback followed by response loss triggers duplicate quota debit or second Host execution.",
      leafBindings: [
        RELEASE_INVARIANTS_LEAF,
        {
          id: "leaf-tla-turn-recovery",
          runner: "tla",
          path: "tests/models/turn_recovery/TurnRecovery.tla",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Bounded TLA+ Turn settlement interruption model",
        },
        {
          id: "leaf-lean-turn-settlement-evidence",
          runner: "lean4",
          path: "regression/TurnSettlementEvidence.lean",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Lean 4 Turn settlement readback invariant proof",
        },
        QUOTA_SETTLEMENT_TREE_LEAF,
        TURN_DRIVER_EXECUTOR_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION],
    },
    {
      kind: "system_invariant",
      id: "SYS-4",
      title: "Five-State Semantic Orthogonality & Same-Generation VerifiedBasis Aggregation",
      ownerContract: "docs/architecture/rfcs/verifier-hook-co-design-v0.md",
      maturity: "qualified_on_main",
      predicateSummary:
        "Todo, Turn, Goal, Fold, and Delivery states remain orthogonal, and aggregate acceptance binds one shared (candidate_sha, acceptance_digest, verifier_version).",
      counterexample:
        "Ordinary completion receipt or mixed-generation pagination (PR #9548) is treated as verified acceptance.",
      leafBindings: [
        RELEASE_INVARIANTS_LEAF,
        {
          id: "leaf-lean-steward-exact-head-order",
          runner: "lean4",
          path: "regression/StewardExactHeadReviewOrder.lean",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Lean 4 exact-head review UTC ordering and fallback proof (PR #9546)",
        },
        TURN_DRIVER_EXECUTOR_TREE_LEAF,
        COORDINATION_HOOKS_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "system_invariant",
      id: "SYS-5",
      title: "Byte-Exact Parent-Prefix KV-Cache Preservation & VerifiedClose Fold Guard",
      ownerContract: "docs/architecture/rfcs/history-working-set-context-policy-v0.md",
      maturity: "qualified_on_main",
      predicateSummary:
        "FoldToReceipt / EpochReset fires only on matching VerifiedClose leaf receipts and net-positive token savings, preserving byte-identical parent prefixes and falling back to KeepRaw otherwise.",
      counterexample:
        "Stale-candidate receipt or mid-turn prompt mutation folds raw failure facts or busts prefix KV-cache.",
      leafBindings: [
        RELEASE_INVARIANTS_LEAF,
        CONTEXT_DELIVERY_TREE_LEAF,
        PROJECTION_OUTPUT_BUDGET_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "system_invariant",
      id: "SYS-6",
      title: "Default-Deny Public/Private, Audience, Source-Lineage & BYOC Zero-Egress Isolation",
      ownerContract: "docs/public-private-boundary.md",
      maturity: "qualified_on_main",
      predicateSummary:
        "Source-lineage checks bound 64 ops / 16 levels / 15s fail-closed, public scans reject raw credentials/local paths, and BYOC verifiers run with LOOPX_BYOC_ZERO_EGRESS=1.",
      counterexample:
        "Invalidated 3-hop upstream delegation input or raw bearer token enters active use or public artifacts.",
      leafBindings: [
        PORTABLE_CLI_TREE_LEAF,
        CLI_ENTRYPOINT_TREE_LEAF,
        CONTEXT_DELIVERY_TREE_LEAF,
        PROJECTION_OUTPUT_BUDGET_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "system_invariant",
      id: "SYS-7",
      title: "Claimant-Fair Multi-Agent Replan Liveness Without Spin",
      ownerContract: "loopx/control_plane/quota/resume_planning.ts",
      maturity: "qualified_on_main",
      predicateSummary:
        "Per-agent deferred resume visibility survives global display caps, cross-peer unclaimed blocked successors never park unrelated idle peers, workspace_guard never silences zero-edit control-plane replanning, consecutive agent_workspace_repair bounces escalate via workspace_guard_stall, and prose-only as_needed Vision ACKs use bounded anti-spin cooldowns rather than permanent silence.",
      counterexample:
        "10 peer deferred todos fill cap=8 and starve peer at slot 11, canonical-checkout workspace_guard silences autonomous_replan_required or bounces forever with stall_observation=not_applicable, or a same-timestamp as_needed Vision ACK permanently silences an unclosed acceptance gap.",
      leafBindings: [RELEASE_INVARIANTS_LEAF, QUOTA_SETTLEMENT_TREE_LEAF],
      ledgerRefs: [LEDGER_MULTI_AGENT_LIVENESS],
    },
    {
      kind: "system_invariant",
      id: "SYS-8",
      title: "Execution Service Readiness Stricter Than Process Liveness + Spend/Loop Circuit Breakers",
      ownerContract: "packages/loopx-codex-provider-routing/README.md",
      maturity: "qualified_on_main",
      predicateSummary:
        "Downgraded free-plan accounts with 0% usage classify as plan_ineligible rather than healthy capacity, paired with runaway spend and cross-bot loop circuit breakers.",
      counterexample:
        "Expired subscription downgraded to free reports 0% used and traps live routing traffic.",
      leafBindings: [
        {
          id: "leaf-plan-entitlement-readiness",
          runner: "pytest_release_invariant",
          path: "packages/loopx-codex-provider-routing/tests/test_plan_entitlement_health.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Account plan entitlement readiness vs process liveness regression (PR #10267)",
        },
        {
          id: "leaf-native-policy-entitlement-smoke",
          runner: "tsc",
          path: "packages/loopx-codex-provider-routing/smoke/native-policy.test.mjs",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Native policy free-plan 0%-used plan_ineligible smoke (PR #10267)",
        },
        CLI_ENTRYPOINT_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_MULTI_AGENT_LIVENESS, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
  ],
  subsystemBranches: [
    {
      kind: "subsystem_branch",
      id: "S1",
      title: "Lossless Multi-Section Private Capture & SHA-256 Integrity Recovery",
      ownerContract: "loopx/capabilities/native_chat/manager_context.py",
      maturity: "qualified_on_main",
      parentJourneyIds: ["J09", "J10"],
      parentBenchmarkIds: ["B01"],
      requiresSystemInvariants: ["SYS-5", "SYS-6"],
      counterexample:
        "Manager context offloads only 3 sections while leaking ~43 KB of duplicate agents[*].todos and lifecycle payloads inline or mutating caller dicts.",
      leafBindings: [CONTEXT_DELIVERY_TREE_LEAF, PROJECTION_OUTPUT_BUDGET_TREE_LEAF],
      ledgerRefs: [LEDGER_STEWARD_EFFICIENCY],
    },
    {
      kind: "subsystem_branch",
      id: "S2",
      title: "Commit-After-Completion Semantic Delta Safety & Cascade-Rollover Re-Framing",
      ownerContract: "loopx/capabilities/native_chat/antigravity_adapter.py",
      maturity: "qualified_on_main",
      parentJourneyIds: ["J08", "J09", "J10"],
      parentBenchmarkIds: ["B01"],
      requiresSystemInvariants: ["SYS-3", "SYS-5"],
      counterexample:
        "Interrupted or timed-out Turn advances delta baseline, or cascade rollover sends elided delta stubs to an unprimed session.",
      leafBindings: [CONTEXT_DELIVERY_TREE_LEAF, TURN_DRIVER_EXECUTOR_TREE_LEAF],
      ledgerRefs: [LEDGER_STEWARD_EFFICIENCY],
    },
    {
      kind: "subsystem_branch",
      id: "S3",
      title: "Exact Source Binding (manager_input_matches) & Untrusted-Data Injection Isolation",
      ownerContract: "loopx/capabilities/native_chat/manager_input.py",
      maturity: "qualified_on_main",
      parentJourneyIds: ["J08", "J09"],
      parentBenchmarkIds: ["B01"],
      requiresSystemInvariants: ["SYS-4", "SYS-6"],
      counterexample:
        "Stale snapshot or untrusted repository/todo string injects imperative instructions or mismatches current manager turn input.",
      leafBindings: [CONTEXT_DELIVERY_TREE_LEAF, COORDINATION_HOOKS_TREE_LEAF],
      ledgerRefs: [LEDGER_STEWARD_EFFICIENCY],
    },
    {
      kind: "subsystem_branch",
      id: "S4",
      title: "Authority Non-Escalation & Honest not_read / unchanged_since_snapshot Coverage",
      ownerContract: "loopx/capabilities/native_chat/manager_context.py",
      maturity: "qualified_on_main",
      parentJourneyIds: ["J09", "J10"],
      parentBenchmarkIds: ["B01"],
      requiresSystemInvariants: ["SYS-4", "SYS-6"],
      counterexample:
        "Elided or unread delivery artifact is reported as freshly verified rather than preserving not_read / unchanged_since_snapshot lineage.",
      leafBindings: [CONTEXT_DELIVERY_TREE_LEAF, PROJECTION_OUTPUT_BUDGET_TREE_LEAF],
      ledgerRefs: [LEDGER_STEWARD_EFFICIENCY],
    },
    {
      kind: "subsystem_branch",
      id: "S5",
      title: "Primed Boilerplate Elimination Without Turn-1 or Post-Rollover Clause Loss",
      ownerContract: "loopx/capabilities/native_chat/manager_context.py",
      maturity: "qualified_on_main",
      parentJourneyIds: ["J09", "J10"],
      parentBenchmarkIds: ["B01"],
      requiresSystemInvariants: ["SYS-5"],
      counterexample:
        "Boilerplate compaction strips required reader rules on Turn 1 or fails to restore full instructions after cascade rollover.",
      leafBindings: [CONTEXT_DELIVERY_TREE_LEAF],
      ledgerRefs: [LEDGER_STEWARD_EFFICIENCY],
    },
    {
      kind: "subsystem_branch",
      id: "S6",
      title: "Behavior-Gated Steward Token/Byte Efficiency Ratchet & Feature-Off Parity",
      ownerContract: "loopx/capabilities/native_chat/manager_context.py",
      maturity: "qualified_on_main",
      parentJourneyIds: ["J09", "J10"],
      parentBenchmarkIds: ["B01"],
      requiresSystemInvariants: ["SYS-5", "SYS-6"],
      counterexample:
        "Byte reduction passes while breaking S1-S5 recovery/source-binding or altering feature-off payload parity.",
      leafBindings: [CONTEXT_DELIVERY_TREE_LEAF, PROJECTION_OUTPUT_BUDGET_TREE_LEAF],
      ledgerRefs: [LEDGER_STEWARD_EFFICIENCY],
      efficiencyGate: {
        metricSummary:
          "Multi-turn Steward inline byte/token reduction with lossless pointer recovery and exact feature-off parity",
        hardPrerequisiteIds: ["S1", "S2", "S3", "S4", "S5"],
        onPrerequisiteFailure: "diagnostic_only",
      },
    },
  ],
  journeys: [
    {
      kind: "journey",
      id: "J01",
      domainId: "DOM-A",
      title: "Zero-config startup, existing :8767 Core reuse & zero-copy local session import",
      maturity: "planned_gap",
      productInvariants: [
        "Reuse healthy loopback :8767 Core daemon without spawning duplicate servers",
        "Import existing local sessions by pointer without duplicating transcripts",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-6", "SYS-8"],
      counterexample:
        "Second Workbench launch starts a competing daemon or copies raw private transcripts into public workspace paths.",
      leafBindings: [
        PORTABLE_CLI_TREE_LEAF,
        CLI_ENTRYPOINT_TREE_LEAF,
        PROJECTION_OUTPUT_BUDGET_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J02",
      domainId: "DOM-A",
      title: "Multi-host streaming chat, in-flight Stop/Steer/Queue & 1-click 0-Token Fork",
      maturity: "planned_gap",
      productInvariants: [
        "Stop fences exact session/turn claims so late responses never reopen stopped turns",
        "1-click 0-Token Fork shares immutable parent prefix bytes without re-inference",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-2", "SYS-3", "SYS-5"],
      counterexample:
        "Late provider chunk after Stop mutates conversation state or Fork recomputes parent tokens.",
      leafBindings: [
        PORTABLE_CLI_TREE_LEAF,
        RELEASE_INVARIANTS_LEAF,
        CONTEXT_DELIVERY_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J03",
      domainId: "DOM-B",
      title: "1-click promote_attach to Goal-backed loop, supervision bar & 15 inline typed approval cards",
      maturity: "planned_gap",
      productInvariants: [
        "Session-to-Goal promotion preserves actor/context continuity without transcript loss",
        "Inline approval cards bind exact typed gate identity and revision CAS",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-2", "SYS-4", "SYS-6"],
      counterexample:
        "Promoting an active chat drops pending approvals or allows stale card replay to approve a newer gate.",
      leafBindings: [PORTABLE_CLI_TREE_LEAF, COORDINATION_HOOKS_TREE_LEAF],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J04",
      domainId: "DOM-B",
      title: "Same (Goal, Agent) original conversation fast-lane chat + slow-lane native_turn + unobstructed /stop",
      maturity: "planned_gap",
      productInvariants: [
        "Foreground chat remains responsive while governed native_turn executes in background",
        "/stop halts future dispatch and fences stale executor writeback on the shared (Goal, Agent) lane",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-2", "SYS-3", "SYS-4", "SYS-7"],
      counterexample:
        "Long native_turn blocks foreground steering/stop or settles an expired generation over user cancellation.",
      leafBindings: [
        RELEASE_INVARIANTS_LEAF,
        PORTABLE_CLI_TREE_LEAF,
        QUOTA_SETTLEMENT_TREE_LEAF,
        TURN_DRIVER_EXECUTOR_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J05",
      domainId: "DOM-B",
      title: "Isolated-Origin CSP sandbox HTML report review (zero read-side mutation) + 6-tuple Explore multi-arm comparison",
      maturity: "planned_gap",
      productInvariants: [
        "HTML artifacts render inside an isolated Origin + strict CSP with zero read-side state mutation",
        "Explore multi-arm comparison preserves full 6-tuple provenance across arms",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-4", "SYS-6"],
      counterexample:
        "Rendered HTML report accesses parent origin credentials or mutates canonical Goal state on preview.",
      leafBindings: [PORTABLE_CLI_TREE_LEAF, PROJECTION_OUTPUT_BUDGET_TREE_LEAF],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J06",
      domainId: "DOM-C",
      title: "Repo-external lark-bridge loopback connect & dual-surface confirmed listening vs unconfirmed state parity",
      maturity: "qualified_on_main",
      productInvariants: [
        "Configured credentials never report listening before live loopback consumer handshake",
        "Workbench and Lark report identical confirmed listening vs unconfirmed bridge states",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-6", "SYS-8"],
      counterexample:
        "Configured but disconnected lark-bridge displays green active status and drops inbound IM events.",
      leafBindings: [CLI_ENTRYPOINT_TREE_LEAF, PORTABLE_CLI_TREE_LEAF],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J07",
      domainId: "DOM-C",
      title: "3-tier group binding, flat main-group 3-point low-noise discipline & dual-@ active-worker deduplication",
      maturity: "planned_gap",
      productInvariants: [
        "Main group, topic thread, and DM bindings isolate Goal routing without cross-talk",
        "Flat main group emits only at intake/blocker/final-delivery and deduplicates dual-@ mentions on one active worker",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-2", "SYS-4", "SYS-7"],
      counterexample:
        "Dual-@ mention launches two competing worker turns or floods flat main group with intermediate logs.",
      leafBindings: [COORDINATION_HOOKS_TREE_LEAF, PROJECTION_OUTPUT_BUDGET_TREE_LEAF],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J08",
      domainId: "DOM-C",
      title: "In-flight steering, one-time claim card gate & post-archive exact-audience original-route return",
      maturity: "qualified_on_main",
      productInvariants: [
        "Interactive claim cards enforce single-use token consumption",
        "Late results after session archive/switch still return to the exact permitted audience on the original route",
      ],
      requiresSystemInvariants: ["SYS-2", "SYS-3", "SYS-4", "SYS-6"],
      subsystemBranchIds: ["S2", "S3"],
      counterexample:
        "Repeated button click double-claims work or archived session reroutes private output to a wider group.",
      leafBindings: [
        COORDINATION_HOOKS_TREE_LEAF,
        {
          id: "leaf-lean-delivery-journal-route",
          runner: "lean4",
          path: "regression/OperationDeliveryJournalRoute.lean",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Lean 4 delivery journal original-route return proof",
        },
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J09",
      domainId: "DOM-D",
      title: "Cross-Goal truthful triage (user_gate/user_action/agent_work/unverified_dependency) + <=32 independent context_handoff dispatches",
      maturity: "qualified_on_main",
      productInvariants: [
        "Stale open Todos never fabricate owner merge/approval demands without current external verification",
        "Up to 32 (goal_id, agent_id) context_handoff entries dispatch independently with per-recipient briefs and receipts",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-4", "SYS-6", "SYS-7"],
      subsystemBranchIds: ["S1", "S2", "S3", "S4", "S5", "S6"],
      counterexample:
        "Steward asks owner to merge an already-merged PR from an old Todo or infers batch completion from one worker ACK.",
      leafBindings: [
        COORDINATION_HOOKS_TREE_LEAF,
        PROJECTION_OUTPUT_BUDGET_TREE_LEAF,
        CONTEXT_DELIVERY_TREE_LEAF,
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE, LEDGER_STEWARD_EFFICIENCY],
    },
    {
      kind: "journey",
      id: "J10",
      domainId: "DOM-D",
      title: "Zero-spend quiet continuous_monitor, [window_start, window_end) periodic report reconciliation & entitlement/loop circuit breakers",
      maturity: "planned_gap",
      productInvariants: [
        "Unchanged continuous_monitor polls spend zero model tokens/slots",
        "Offset-aware [window_start, window_end) pagination pins expected_source_revision; entitlement and cross-bot loop breakers fail closed",
      ],
      requiresSystemInvariants: ["SYS-3", "SYS-4", "SYS-7", "SYS-8"],
      subsystemBranchIds: ["S1", "S2", "S4", "S5", "S6"],
      counterexample:
        "Quiet monitor wakes paid model every poll, sliding lookback drops boundary deliveries, or free-plan/mutual-@ bots loop indefinitely.",
      leafBindings: [
        RELEASE_INVARIANTS_LEAF,
        QUOTA_SETTLEMENT_TREE_LEAF,
        CONTEXT_DELIVERY_TREE_LEAF,
        {
          id: "leaf-lean-monitor-poll-successor",
          runner: "lean4",
          path: "regression/MonitorPollSuccessorIdentity.lean",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Lean 4 monitor poll successor identity proof",
        },
      ],
      ledgerRefs: [LEDGER_MULTI_AGENT_LIVENESS, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
  ],
  benchmarks: [
    {
      kind: "benchmark",
      id: "B01",
      domainId: "DOM-E",
      tier: "tier0_tier1_microbench",
      title: "Tier-0 / Tier-1 Dual-Model Behavior-Gated Microbenchmarks (M1-M3, PR #9508)",
      maturity: "qualified_on_main",
      failureModesCovered: [
        "M1: context-read --select drops blocked P0 or breaks pointer recovery",
        "M2: VerifiedClose / Stage-then-Swap folds on stale basis or loses failure_facts / open_obligations",
        "M3: claim/gate/settlement double-spends on replay or fails matched Stop-Hook counterfactual",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-2", "SYS-3", "SYS-4", "SYS-5"],
      subsystemBranchIds: ["S1", "S2", "S3", "S4", "S5", "S6"],
      counterexample:
        "Lower peak context tokens achieved by dropping blocked P0 obligations or folding on an ordinary unverified completion receipt.",
      leafBindings: [
        {
          id: "leaf-microbench-scenarios-m1-m3",
          runner: "paired_microbench",
          path: "benchmark/microbench/scenarios.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Dual-model M1-M3 behavior-before-efficiency microbenchmark suite (PR #9508, PR #10292)",
        },
        CONTEXT_DELIVERY_TREE_LEAF,
        TURN_DRIVER_EXECUTOR_TREE_LEAF,
      ],
      efficiencyGate: {
        metricSummary:
          "Cached vs uncached input tokens, peak window headroom, and wall-clock latency across Codex GPT + DeepSeek Ark",
        hardPrerequisiteIds: ["SYS-1", "SYS-2", "SYS-3", "SYS-4", "SYS-5"],
        onPrerequisiteFailure: "diagnostic_only",
      },
    },
    {
      kind: "benchmark",
      id: "B02",
      domainId: "DOM-E",
      tier: "tier2_tier3_long_horizon_rsi",
      title: "Tier-2 / Tier-3 Long-Horizon RSI & Meta-Reasoning Benchmarks (FrontierCS-2 / SForge / EdgeBench)",
      maturity: "planned_gap",
      failureModesCovered: [
        "FM1: Control-plane tax (>5%) and mid-episode uncached-token prefix churn",
        "FM2: Myopic local hill-climbing plateau without explicit Target/Yardstick/Stride grow/switch/verify decisions",
        "FM3: Non-scalar proxy Yardstick top-rank inversion against solver-isolated held-out Oracles",
        "FM4: Unaccounted confirmation-deadline cost and incumbent overwrite without same-state counterfactual tau_B(s; a, a_0, pi) uplift (Delta J > 0)",
      ],
      requiresSystemInvariants: ["SYS-4", "SYS-5", "SYS-6", "SYS-8"],
      counterexample:
        "Uncalibrated scalar proxy reward climbs locally while held-out authoritative Oracle score regresses or control-plane overhead exceeds 5%.",
      leafBindings: [
        {
          id: "leaf-long-horizon-rsi-spec-anchor",
          runner: "out_of_tree_oracle",
          path: "docs/architecture/rfcs/target-yardstick-stride-decisions-v0.md",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Solver-isolated Oracle + calibrated Yardstick/Stride counterfactual evaluation contract",
        },
      ],
      efficiencyGate: {
        metricSummary:
          "Paired causal uplift (Delta J > 0) under tau_B(s; a, a_0, pi) within <5% control-plane tax and full confirmation-deadline budget",
        maxControlPlaneTaxRatio: 0.05,
        requirePairedCausalUplift: true,
        hardPrerequisiteIds: ["SYS-4", "SYS-5", "SYS-6", "SYS-8", "B01"],
        onPrerequisiteFailure: "diagnostic_only",
      },
    },
  ],
  externalPackBindings: [
    {
      pack_id: "loopx-core-deep",
      repository: "loopx-project/loopx-verify-trees",
      pinned_revision: "af5de1af3878c29330e70a6fd88772bdd0d479f5",
      manifest_sha256:
        "e8c113572837d012d8c6916b5c5acca2091ad8a3644838aeb236f2f191133d44",
      tier: "L2_private_deep",
      mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
      manifest_path: "packs/loopx-core-deep/manifest.json",
      migrated_repo_paths: [
        "tests/verify_tree/test_nextgen_delegation_replan_tree.py",
        "tests/verify_tree/test_nextgen_steward_contract_tree.py",
        "tests/verify_tree/test_nextgen_lark_chat_contract_tree.py",
        "tests/verify_tree/test_steward_token_efficiency_verify_tree.py",
        "tests/verify_tree/test_nextgen_antigravity_steward_tree.py",
        "tests/verify_tree/test_nextgen_turn_replan_and_inbox_tree.py",
        "tests/verify_tree/test_nextgen_chat_bindings_tree.py",
        "tests/verify_tree/test_nextgen_lark_private_tree.py",
        "tests/verify_tree/test_nextgen_decision_capture_heartbeat_tree.py",
        "tests/verify_tree/test_nextgen_stage_then_swap_fold_tree.py",
        "tests/verify_tree/test_nextgen_replan_effect_runtime_tree.py",
      ],
    },
  ],
  relatedOpenPrWatches: [
    {
      prNumber: 10261,
      title: "Sync history-working-set delivery status on main after closing #8450",
      targetNodeIds: ["J02", "B01", "SYS-5"],
      rationale: "Aligns history-working-set and roadmap maturity docs with shipped default-off slices.",
    },
    {
      prNumber: 10270,
      title: "Offer saved context deltas on verified DSH resumes",
      targetNodeIds: ["J02", "B01", "SYS-5"],
      rationale: "Extends verified DSH resume context delta delivery under SYS-5.",
    },
    {
      prNumber: 10277,
      title: "OAR session policy, closeOnDisconnect & probe/engine invariants",
      targetNodeIds: ["J01", "J02", "SYS-2", "SYS-8"],
      rationale: "Hardens OAR session lifecycle and readiness probes under Workbench Chat.",
    },
    {
      prNumber: 10275,
      title: "OAR multiplexed session host framing, control slots & token rotation",
      targetNodeIds: ["J01", "J02", "SYS-2", "SYS-6", "SYS-8"],
      rationale: "Hardens multiplexed transport framing and credential rotation boundaries.",
    },
    {
      prNumber: 10284,
      title: "Core skill adversarial invariant, deletion, property-test & 100x lenses",
      targetNodeIds: ["L0", "B01", "B02"],
      rationale: "Reinforces Loop 2 counterexample discovery and Loop 3 subtraction review gates.",
    },
    {
      prNumber: 10291,
      title: "Keep the admitted request revision through delegation replan settlement",
      targetNodeIds: ["J04", "J09", "SYS-3", "SYS-7"],
      rationale: "Preserves admitted request revision across delegation replan settlement.",
    },
    {
      prNumber: 10289,
      title: "Bind replan successor creation and recovery to the admitted review",
      targetNodeIds: ["J04", "J09", "SYS-3", "SYS-7"],
      rationale: "Binds replan successor admission and recovery to the admitted review basis.",
    },
    {
      prNumber: 10259,
      title: "Coordination registered-agent closeout on goal-wide User action under hard_lease",
      targetNodeIds: ["J03", "J09", "SYS-1", "SYS-2"],
      rationale: "Refines pure-TS todo_lifecycle_decision.ts under hard_lease goals.",
    },
    {
      prNumber: 10249,
      title: "Host resource-headroom probe and recovery capture pruning",
      targetNodeIds: ["B01", "B02", "SYS-8"],
      rationale: "Adds host resource-headroom gating and recovery capture retention hygiene.",
    },
    {
      prNumber: 10247,
      title: "Quota claim_required Turn settlement after completion",
      targetNodeIds: ["J04", "SYS-3", "SYS-4"],
      rationale: "Closes Turn vs Todo post-completion settlement gap.",
    },
    {
      prNumber: 9548,
      title: "Steward PR-signal cross-generation pagination counterexample",
      targetNodeIds: ["J09", "SYS-4"],
      rationale: "Candidate Lean 4 cross-generation pagination counterexample.",
    },
  ],
};
