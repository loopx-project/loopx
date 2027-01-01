import type {
  DomainVerifyTreePack,
  KernelBindingClass,
  KernelCheck,
  LedgerCheckpointBinding,
  VerifierLeafBinding,
} from "./types.ts";

/**
 * Closed transitional allowlist of public L0/L1 Python suites under `tests/verify_tree/`.
 * Any new `tests/verify_tree/*.py` file outside this set fails `drift_guard.ts`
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

// The same active system leaves drive both the drift guard and public CI.
// A proof alone says nothing about the storage implementation.
function proof(name: string, checks: readonly KernelCheck[] = [], id = `leaf-lean-${name}`): VerifierLeafBinding {
  return {
    id, path: `regression/${name}.lean`, runner: "lean4", lifecycle: "active",
    writeBoundaryIsolated: true, summary: `Lean 4 specification: ${name}`,
    kernel: { bindingClass: "spec_prototype", checks },
  };
}

function adapter(
  file: string, bindingClass: KernelBindingClass, ...models: [string, ...string[]]
): VerifierLeafBinding {
  return {
    id: `leaf-parity-${file}`, path: `regression/${file}`, runner: "lean4", lifecycle: "active",
    writeBoundaryIsolated: true, summary: `${bindingClass}: ${models.join(", ")}`,
    kernel: { bindingClass, models: models.map(name => `regression/${name}.lean`) },
  };
}

const nativeLean = { LOOPX_TEST_NATIVE_LEAN: "1" };
const py = "tests/control_plane/";
const ts = "tests/control_plane_ts/";

function pytest(files: string[], filter?: string, env?: KernelCheck["env"]): KernelCheck {
  return {
    argv: ["python", "-m", "pytest", "-q", ...files.map(file => py + file), ...(filter ? ["-k", filter] : [])],
    env,
  };
}

function nodeTest(files: string[], filter?: string, env?: KernelCheck["env"]): KernelCheck {
  return {
    argv: ["node", "--test", ...(filter ? [`--test-name-pattern=${filter}`] : []), ...files.map(file => ts + file)],
    env,
  };
}

const deliveryRoute = proof("OperationDeliveryJournalRoute", [], "leaf-lean-delivery-journal-route");
const monitorSuccessor = proof("MonitorPollSuccessorIdentity", [], "leaf-lean-monitor-poll-successor");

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
  summary:
    "LOOPX_VERIFY_BIN local coordination authority CAS/lease, post-writeback hook, and Steward inbox/channel idempotency & public-boundary contracts (L0/L1)",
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
        proof("Lifetime", [
          pytest(["test_goal_activation.py::test_delete_stopped_goal_recovers_interrupted_registry_commit"]),
        ]),
        adapter("LifetimeParity.mjs", "spec_prototype", "Lifetime"),
        proof("MutationWait"),
        adapter("MutationWaitParity.mjs", "production_parity", "MutationWait"),
        proof("ClaimRecovery", [
          nodeTest(["effect_runtime_io.test.ts", "task_lease_lifecycle.test.ts"]),
          { argv: ["python", "-m", "pytest", "-q", "tests/test_file_lock.py"] },
        ]),
        proof("WriterFence"),
        adapter("WriterFenceParity.py", "production_parity", "WriterFence"),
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
        proof("RecoveryParity", [
          nodeTest(["leased_continuation.test.ts"], "revision-bound adoption", nativeLean),
        ]),
        adapter("RecoveryParity.mjs", "production_parity", "RecoveryParity"),
        proof("TodoGateGeneration", [
          pytest([
            "test_canonical_handoff_invariants.py::test_gate_auto_acquire_replaces_released_generation",
            "test_canonical_lease_acquire.py::test_public_acquire_renew_complete_and_retired_retry",
            "test_todo_lifecycle_authority_config.py::test_todo_cli_emits_delegated_override_receipt",
          ], undefined, { LOOPX_TEST_LEAN: "lean" }),
        ]),
        proof("DelegationContendedResume"),
        proof("DelegationRevision"),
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
        "Lost responses preserve prepared or ambiguous state. Same-operation readback repairs missing receipts with at most one debit and one host launch.",
      counterexample:
        "A lost writeback response or failed receipt repair after debit triggers a second debit or host launch.",
      leafBindings: [
        proof("TurnSettlementEvidence", [
          pytest(["test_verify_tree_release_invariants.py"], "turn_settlement_and_quota_spend_idempotent_replay"),
          pytest(["test_project_registry_codec.py", "test_first_party_host_runtime.py"], undefined, nativeLean),
          pytest(["test_settlement_receipt_race.py"], undefined, nativeLean),
        ], "leaf-lean-turn-settlement-evidence"),
        proof("SettlementReplay", [
          nodeTest(["quota_spend_commit.test.ts", "quota_void_commit.test.ts"], undefined, nativeLean),
          pytest(["test_quota_ledger_integrity.py"]),
          pytest(["test_quota_spend_source_route.py"]),
          pytest(["test_quota_authority_settlement_journey.py"],
            "spend_index_conflict or duplicate_indexed_debit or prepared_turn_retry_after_index_refresh or " +
            "two_turns_share_last_slot or spend_receipt_publication or " +
            "heartbeat_rechecks_lease or spend_preview_after_agent_rejoin or " +
            "direct_spend_uses_the_preview_authority or quota_policy_writer_waits_for_the_debit or " +
            "refresh_cannot_relabel_observed_usage or default_refresh_spend_conflict or " +
            "returned_command_settles_and_repairs_receipts_without_another_debit or " +
            "spend_cli_exit_at_receipt or refresh_retry_cannot or recreated_goal_has_its_own", nativeLean),
        ]),
        proof("QuotaDurability"),
        proof("RolloutDurability", [
          pytest(["test_quota_rollout_sync.py"], undefined, nativeLean),
          { ...pytest(["test_quota_sync_replay.py"], undefined, nativeLean), whenPresent: py + "test_quota_sync_replay.py" },
        ]),
        proof("DebitClaims"),
        adapter("DebitParity.mjs", "production_parity", "DebitClaims"),
        proof("CrashRecovery", [
          pytest(["test_turn_interruption_recovery.py"],
            "before_effect or spend_native or spend_run_only or retired or revoked or normal_export or spend_preview_rejects_recreation",
            { ...nativeLean, LOOPX_VERIFY_RECOVERY_LEAN: "1" }),
        ]),
        RELEASE_INVARIANTS_LEAF,
        {
          id: "leaf-tla-turn-recovery",
          runner: "tla",
          path: "tests/models/turn_recovery/TurnRecovery.tla",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Bounded TLA+ Turn settlement interruption model",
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
        proof("StewardExactHeadReviewOrder", [], "leaf-lean-steward-exact-head-order"),
        proof("StewardChatRootReadback"),
        proof("StewardReviewEvidenceTimestamp"),
        proof("StewardReviewLinkCorrelation"),
        proof("StewardReviewLinkPagination"),
        proof("StewardReturnIdentity"),
        proof("StewardReturnPublisher"),
        proof("StewardReturnRecovery"),
        proof("ChatCompletionChronology"),
        proof("ChatIngressReceiptOrder"),
        proof("ChatQueuedTurnOrder"),
        proof("ChatReconnectTerminal"),
        proof("ChatSessionRecency"),
        proof("WorkbenchWorkerDelivery"),
        proof("PeriodicReportCadenceArchive"),
        proof("PeriodicReportChronology"),
        proof("PeriodicReportDisplayWindow"),
        proof("PeriodicReportWindow"),
        RELEASE_INVARIANTS_LEAF,
        {
          id: "leaf-verifier-gate-same-ref-fold",
          runner: "pytest_release_invariant",
          path: "tests/control_plane/test_semantic_unit_fold_hooks.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Same-ref verifier-gate semantic unit fold regression with fail-closed R1-to-R2 acceptance digest replay",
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
        proof("FoldParity"),
        adapter("FoldParity.mjs", "production_parity", "FoldParity"),
        proof("HandoffBudget", [
          pytest(["test_native_compaction_fold_handoff.py"]),
          { ...pytest(["test_semantic_unit_fold_hooks.py"],
            "constrains_fold_to_covered or carries_pending_obligations or emits_consumes_and_replays_once", nativeLean),
            whenPresent: "regression/FoldParity.mjs" },
          { ...pytest(["test_context_read_reference.py"], "capture_cursor or missing_terminal_cursor"),
            whenPresent: "regression/CaptureCursorParity.py" },
        ]),
        proof("HandoffReset"),
        adapter("HandoffResetParity.mjs", "production_parity", "HandoffReset"),
        proof("HandoffParity"),
        proof("HandoffRotation"),
        adapter("HandoffRotationParity.mjs", "production_parity", "HandoffRotation"),
        adapter("HandoffBudgetParity.mjs", "production_parity", "HandoffBudget"),
        RELEASE_INVARIANTS_LEAF,
        proof("CaptureCursor"),
        adapter("CaptureCursorParity.py", "production_parity", "CaptureCursor"),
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
        deliveryRoute,
        proof("AcpPermissionLifetime"),
        proof("BoundChatSessionOrder"),
        proof("LarkRouterAdmission"),
        PORTABLE_CLI_TREE_LEAF,
        CLI_ENTRYPOINT_TREE_LEAF,
        CONTEXT_DELIVERY_TREE_LEAF,
        COORDINATION_HOOKS_TREE_LEAF,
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
        "Deferred work remains visible to its claimant beyond display caps. Unclaimed blocked successors do not park other peers. workspace_guard allows zero-edit replanning and repeated agent_workspace_repair bounces escalate via workspace_guard_stall. Replay keeps the original one-hour deadline and ACK identity for an unbound Vision with as_needed or omitted policy. Linked waits and newer evidence take precedence. Idle lanes review stale unconditioned blockers once per qualified frontier revision.",
      counterexample:
        "Peer Todos crowd out a candidate, workspace_guard suppresses replan, replay moves a deadline or masks new evidence, or an unchanged blocker stalls or wakes the lane on every check.",
      leafBindings: [
        monitorSuccessor,
        proof("CheckpointParity"),
        adapter("CheckpointParity.mjs", "production_parity", "CheckpointParity"),
        proof("ReplanParity", [
          nodeTest(["authority_store.test.ts", "sqlite_authority_store.test.ts"],
            "supersede links existing work|completion resolves linked work|terminal review and validation|successor triangle"),
          nodeTest(["replan_dependency_race.test.ts"]),
          pytest(["test_canonical_dependency_execution.py"], undefined, { LOOPX_VERIFY_REPLAN_LEAN: "1" }),
        ]),
        proof("ReplanObligations"),
        adapter("PlanParity.mjs", "production_parity", "AcceptanceDeadlines", "ReplanObligations"),
        adapter("ReplanGuardParity.mjs", "production_parity", "ReplanObligations"),
        adapter("ReplanParity.mjs", "production_parity", "ReplanParity"),
        proof("StewardDueMonitorOrder"),
        proof("StewardFollowupOrder"),
        proof("StewardStalledAgePrecision"),
        RELEASE_INVARIANTS_LEAF, QUOTA_SETTLEMENT_TREE_LEAF,
      ],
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
        proof("PeriodicReportAggregationLimit"),
        proof("PeriodicReportCooldown"),
        proof("StewardCoreMonitorCooldown"),
        proof("StewardIdleMonitorBackoff"),
        proof("StewardRetainedCompletionCooldown"),
        proof("StewardRetryCooldownPrecision"),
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
    {
      kind: "system_invariant",
      id: "SYS-9",
      title: "Zero-Regex Deterministic AcceptanceTree Construction, Turn-0 Draft Finalization & Meta-VerifyTree Self-Governance",
      ownerContract: "loopx/control_plane/goals/acceptance_tree.ts",
      maturity: "qualified_on_main",
      predicateSummary:
        "Goal AcceptanceTree initializes a deterministic correctness skeleton without natural-language regex guessing, permits autonomous Turn-0 structured gate/metric construction and unpinned zero-reading draft refinement while locking Owner-pinned or post-measurement metric switches and any gate relaxation behind an Owner Gate, degrades multi-gate M1 violations to diagnostic_only, and surfaces non-echoing field-level validation diagnostics.",
      counterexample:
        "Regex cold-start mis-extracts task bounds (e.g. '<=4 hops') or hijacks maximize-recall objectives with latency caps, an Agent switches an Owner-pinned or already-measured primary metric without an Owner Gate, or a 2nd parallel hard-gate failure advances the primary metric ratchet.",
      leafBindings: [
        proof("AcceptanceDeadlines", [
          nodeTest(["acceptance_deadlines.test.ts", "native_compaction_fold_handoff.test.ts"]),
        ]),
        proof("AcceptanceGateFiles", [nodeTest(["verify_tree_drift_guard.test.ts"])]),
        proof("TreeRunParity"),
        adapter("TreeRunParity.mjs", "production_parity", "TreeRunParity"),
        proof("AcceptanceParity", [
          pytest(["test_goal_acceptance_tree_cli.py"], "missing_sealed_sample or high_jitter_baseline or run_tree_tolerates"),
          pytest(["test_goal_acceptance_cli.py"], "run_tree or replanning_does_not"),
          { ...nodeTest(["goal_acceptance_authority.test.ts"], "run commit pins"), whenPresent: "regression/TreeRunParity.mjs" },
        ]),
        adapter("AcceptanceParity.mjs", "production_parity", "AcceptanceParity"),
        proof("EvolutionParity", [
          nodeTest(["goal_acceptance_tree.test.ts"], "retained gate evidence|evolution preserves"),
        ]),
        adapter("EvolutionParity.mjs", "production_parity", "EvolutionParity"),
        proof("HoldoutParity"),
        adapter("HoldoutParity.mjs", "production_parity", "HoldoutParity"),
        proof("MeasurementParity", [
          nodeTest(["goal_acceptance_tree_runner.test.ts"], "sealed leaf|paired measurement|single-arm measurement|two-arm baseline"),
        ]),
        adapter("MeasurementParity.mjs", "production_parity", "MeasurementParity"),
        {
          id: "leaf-ts-acceptance-tree-meta-verify-tree",
          runner: "tsc",
          path: "tests/control_plane_ts/acceptance_tree_meta_verify_tree.test.ts",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Zero-regex AcceptanceTree, multi-gate M1 & asymmetric Turn-0 vs post-measurement Owner Gate meta-VerifyTree suite",
        },
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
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
        "Manager context leaks duplicate inline sections or mutates caller dicts instead of offloading losslessly.",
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
      title: "Zero-config startup, single-daemon loopback Core reuse & pointer-based local session import",
      maturity: "planned_gap",
      productInvariants: [
        "Reuse healthy loopback Core daemon without spawning duplicate servers",
        "Import existing local sessions by pointer without duplicating transcripts",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-6", "SYS-8"],
      counterexample:
        "Second Workbench launch starts a competing daemon or copies raw private transcripts into public workspace paths.",
      leafBindings: [
        PORTABLE_CLI_TREE_LEAF,
        CLI_ENTRYPOINT_TREE_LEAF,
        PROJECTION_OUTPUT_BUDGET_TREE_LEAF,
        {
          id: "leaf-dashboard-loopback-daemon-reuse-probe",
          runner: "pytest_release_invariant",
          path: "tests/test_dashboard_command.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Loopback dashboard daemon reuse regression: 127.0.0.1 exact-fingerprint probe acceptance",
        },
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J02",
      domainId: "DOM-A",
      title: "Multi-host streaming chat, in-flight Stop/Steer/Queue & prefix-preserving Fork",
      maturity: "planned_gap",
      productInvariants: [
        "Stop fences exact session/turn claims so late responses never reopen stopped turns",
        "Prefix-preserving Fork shares immutable parent prefix bytes without unnecessary re-inference",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-2", "SYS-3", "SYS-5"],
      counterexample:
        "Late provider chunk after Stop mutates conversation state or Fork invalidates immutable parent prefix continuity.",
      leafBindings: [
        PORTABLE_CLI_TREE_LEAF,
        RELEASE_INVARIANTS_LEAF,
        CONTEXT_DELIVERY_TREE_LEAF,
        {
          id: "leaf-chat-stop-fence-preparation",
          runner: "pytest_release_invariant",
          path: "tests/test_chat_queue_preparation.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Chat queue preparation Stop fence regression against late preparation failure and worker acknowledgement",
        },
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J03",
      domainId: "DOM-B",
      title: "Session-to-Goal promotion, supervision bar & inline typed approval gates",
      maturity: "planned_gap",
      productInvariants: [
        "Session-to-Goal promotion preserves actor/context continuity without transcript loss",
        "Inline approval gates bind exact typed gate identity and revision CAS",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-2", "SYS-4", "SYS-6", "SYS-9"],
      counterexample:
        "Promoting an active chat drops pending approvals or allows stale gate replay to approve a newer gate.",
      leafBindings: [PORTABLE_CLI_TREE_LEAF, COORDINATION_HOOKS_TREE_LEAF],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J04",
      domainId: "DOM-B",
      title: "Dual-lane foreground chat + background governed Turn with unobstructed /stop",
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
        {
          id: "leaf-j04-chat-conversation-stop-bindings",
          runner: "pytest_release_invariant",
          path: "tests/test_chat_conversation_bindings.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Background-listener /stop freeze+fence regression for chat conversation bindings",
        },
        {
          id: "leaf-steward-fast-slow-lane-isolation",
          runner: "pytest_release_invariant",
          path: "tests/test_steward_topic_lanes.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Steward fast/slow topic lane isolation regression preserving foreground responsiveness",
        },
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J05",
      domainId: "DOM-B",
      title: "Sandboxed read-only artifact review (zero read-side mutation) & multi-arm Explore comparison",
      maturity: "planned_gap",
      productInvariants: [
        "HTML artifacts render inside an isolated Origin + strict CSP with zero read-side state mutation",
        "Explore multi-arm comparison preserves verified provenance across arms without mutating canonical state",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-4", "SYS-6"],
      counterexample:
        "Rendered HTML report accesses parent origin credentials or mutates canonical Goal state on preview.",
      leafBindings: [
        PORTABLE_CLI_TREE_LEAF,
        PROJECTION_OUTPUT_BUDGET_TREE_LEAF,
        {
          id: "leaf-explore-comparison-provenance",
          runner: "pytest_release_invariant",
          path: "tests/control_plane/test_explore_measurements.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Explore comparison measurement provenance isolation across candidate arms and feedback",
        },
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J06",
      domainId: "DOM-C",
      title: "Repo-external IM bridge loopback connect & dual-surface confirmed listening parity",
      maturity: "qualified_on_main",
      productInvariants: [
        "Configured credentials never report listening before live loopback consumer handshake",
        "Workbench and IM channel surfaces report identical confirmed listening vs unconfirmed bridge states",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-6", "SYS-8"],
      counterexample:
        "Configured but disconnected IM bridge displays active listening status and drops inbound events.",
      leafBindings: [CLI_ENTRYPOINT_TREE_LEAF, PORTABLE_CLI_TREE_LEAF],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J07",
      domainId: "DOM-C",
      title: "Isolated channel/thread routing, low-noise milestone emission & active-worker deduplication",
      maturity: "planned_gap",
      productInvariants: [
        "Channel, thread, and DM bindings isolate Goal routing without cross-talk",
        "Shared channels emit concise milestone updates and deduplicate concurrent mentions targeting one active worker",
      ],
      requiresSystemInvariants: ["SYS-1", "SYS-2", "SYS-4", "SYS-7"],
      counterexample:
        "Duplicate mention launches competing worker turns or floods a shared channel with intermediate logs.",
      leafBindings: [
        COORDINATION_HOOKS_TREE_LEAF,
        PROJECTION_OUTPUT_BUDGET_TREE_LEAF,
        {
          id: "leaf-lark-group-coaddress-dedup",
          runner: "pytest_release_invariant",
          path: "tests/extensions/test_lark_group_coaddress.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Lark group dual-mention co-address dedup regression: single worker answer and group return",
        },
      ],
      ledgerRefs: [LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J08",
      domainId: "DOM-C",
      title: "In-flight steering, single-use claim gate & post-archive exact-audience original-route return",
      maturity: "qualified_on_main",
      productInvariants: [
        "Interactive claim gates enforce single-use token consumption",
        "Late results after session archive/switch still return to the exact permitted audience on the original route",
      ],
      requiresSystemInvariants: ["SYS-2", "SYS-3", "SYS-4", "SYS-6"],
      subsystemBranchIds: ["S2", "S3"],
      counterexample:
        "Repeated callback double-claims work or archived session reroutes private output to a wider audience.",
      leafBindings: [
        COORDINATION_HOOKS_TREE_LEAF,
        deliveryRoute,
      ],
      ledgerRefs: [LEDGER_V242_CONSOLIDATION, LEDGER_UNIFIED_TS_ARCHITECTURE],
    },
    {
      kind: "journey",
      id: "J09",
      domainId: "DOM-D",
      title: "Cross-Goal truthful triage (user_gate/user_action/agent_work/unverified_dependency) & scoped handoff dispatches",
      maturity: "qualified_on_main",
      productInvariants: [
        "Stale open Todos never fabricate owner merge/approval demands without current external verification",
        "Independent scoped handoffs dispatch per recipient with isolated briefs and receipts (no batch completion inference)",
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
      title: "Zero-spend quiet continuous_monitor, bounded-window report reconciliation & entitlement/loop circuit breakers",
      maturity: "planned_gap",
      productInvariants: [
        "Unchanged continuous_monitor polls spend zero model tokens/slots",
        "Bounded-window pagination pins expected_source_revision; entitlement and loop circuit breakers fail closed",
      ],
      requiresSystemInvariants: ["SYS-3", "SYS-4", "SYS-7", "SYS-8"],
      subsystemBranchIds: ["S1", "S2", "S4", "S5", "S6"],
      counterexample:
        "Quiet monitor wakes paid model every poll, sliding lookback drops boundary deliveries, or ineligible/looping executors run unboundedly.",
      leafBindings: [
        RELEASE_INVARIANTS_LEAF,
        QUOTA_SETTLEMENT_TREE_LEAF,
        CONTEXT_DELIVERY_TREE_LEAF,
        monitorSuccessor,
        {
          id: "leaf-j10-continuous-monitor-zero-spend",
          runner: "pytest_release_invariant",
          path: "tests/control_plane/test_monitor_observation_admission.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Auxiliary monitor polls inside advancement Turns replay idempotently with zero extra quota spend slots",
        },
        {
          id: "leaf-j10-bounded-window-revision-pinned-chat",
          runner: "pytest_release_invariant",
          path: "tests/test_chat_manager_inspection.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Chat inspection bounded-window pagination pinned to expected_source_revision across resumed reads",
        },
        {
          id: "leaf-j10-bounded-window-revision-pinned-report",
          runner: "pytest_release_invariant",
          path: "tests/test_manager_report_source.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Frozen report_source pagination pinned to expected_source_revision with revocation precedence",
        },
        {
          id: "leaf-j10-circuit-breaker-fail-closed",
          runner: "pytest_release_invariant",
          path: "tests/control_plane/test_delegation_dag_circuit_breaker.py",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Delegation DAG cycle and max_hop_depth circuit-breaker fail-closed regression with idempotent replay",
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
      requiresSystemInvariants: ["SYS-4", "SYS-5", "SYS-6", "SYS-8", "SYS-9"],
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
        {
          id: "leaf-b02-quantitative-research-operators",
          runner: "tsc",
          path: "tests/control_plane_ts/quantitative_research_operators.test.ts",
          lifecycle: "active",
          writeBoundaryIsolated: true,
          summary: "Quantitative research operators unit tests: FM2 plateau/BudgetedContinuationPlan switch-route p* and deadlines, FM3 ScopedYardstickFidelity Goodhart frontier_bias_cliff inversion, FM4 CounterfactualContinuations non-interference/tau_B and checkpoint_ratchet guard",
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
      tier: "L2_private_deep",
      mount_env_var: "LOOPX_PRIVATE_VERIFY_TREES_DIR",
      manifest_path: "packs/loopx-core-deep/manifest.json",
    },
  ],
  relatedOpenPrWatches: [],
};
