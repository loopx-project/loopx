/**
 * Canonical TypeScript schema for LoopX VerifyTree (`Tree Spine + Shared Invariant Ref-DAG`)
 * and pluggable `DomainVerifyTreePack` bundles (Pack 0 self-hosting + BYOC vertical RSI packs).
 */

export type VerifyTreeMaturity =
  | "qualified_on_main"
  | "candidate_in_review"
  | "planned_gap";

export type VerifyVerdict =
  | "passed"
  | "failed"
  | "evidence_unavailable"
  | "not_applicable";

export const LEAF_RUNNER_KINDS = [
  "tsc",
  "lean4",
  "tla",
  "cli_blackbox",
  "pytest_release_invariant",
  "workbench_e2e",
  "paired_microbench",
  "paired_abba",
  "out_of_tree_oracle",
  "out_of_tree_seal",
] as const;

export type LeafRunnerKind = (typeof LEAF_RUNNER_KINDS)[number];

export type LeafBindingLifecycle = "active" | "pending_pr_reservation";

export type KernelBindingClass = "production_parity" | "spec_prototype";

export interface KernelCheck {
  readonly argv: readonly ["lean" | "node" | "python", ...string[]];
  readonly env?: Readonly<Record<string, string>>;
  readonly bindingClass?: KernelBindingClass;
  readonly whenPresent?: string;
}

export interface VerifierLeafBinding {
  readonly kernel?: {
    readonly bindingClass: KernelBindingClass;
    readonly models?: readonly string[];
    readonly checks?: readonly KernelCheck[];
  };
  readonly id: string;
  readonly runner: LeafRunnerKind;
  readonly path: string;
  readonly lifecycle: LeafBindingLifecycle;
  readonly reservedByPr?: number;
  readonly transitionalPythonBridge?: boolean;
  readonly writeBoundaryIsolated: boolean;
  readonly summary: string;
}

export interface LedgerCheckpointBinding {
  readonly englishPath: string;
  readonly chinesePath: string;
  readonly lifecycle: LeafBindingLifecycle;
  readonly reservedByPr?: number;
}

/**
 * Enforces Global Meta-Invariant M1: deterministic behavior & recovery leaves
 * strictly precede efficiency/cost attribution; failed prerequisites degrade
 * efficiency metrics to `diagnostic_only`.
 */
export interface EfficiencyGateSpec {
  readonly metricSummary: string;
  readonly maxControlPlaneTaxRatio?: number;
  readonly requirePairedCausalUplift?: boolean;
  /** IDs of nodes whose checks can reach qualified_on_main. */
  readonly hardPrerequisiteIds: readonly string[];
  readonly onPrerequisiteFailure: "diagnostic_only";
}

export interface MetaInvariantSpec {
  readonly id: "M1" | "M2" | "M3";
  readonly title: string;
  readonly rule: string;
}

export interface OutcomeNode {
  readonly kind: "root_outcome";
  readonly id: string;
  readonly statement: string;
  readonly metaInvariants: readonly MetaInvariantSpec[];
  readonly domainIds: readonly string[];
}

export interface DomainNode {
  readonly kind: "domain";
  readonly id: string;
  readonly title: string;
  readonly journeyIds: readonly string[];
  readonly benchmarkIds: readonly string[];
}

export interface SystemInvariantNode {
  readonly kind: "system_invariant";
  readonly id: string;
  readonly title: string;
  readonly ownerContract: string;
  readonly maturity: VerifyTreeMaturity;
  readonly predicateSummary: string;
  readonly counterexample: string;
  readonly leafBindings: readonly VerifierLeafBinding[];
  readonly ledgerRefs?: readonly LedgerCheckpointBinding[];
}

export interface SubsystemBranchNode {
  readonly kind: "subsystem_branch";
  readonly id: string;
  readonly title: string;
  readonly ownerContract: string;
  readonly maturity: VerifyTreeMaturity;
  readonly parentJourneyIds: readonly string[];
  readonly parentBenchmarkIds: readonly string[];
  readonly requiresSystemInvariants: readonly string[];
  readonly counterexample: string;
  readonly leafBindings: readonly VerifierLeafBinding[];
  readonly ledgerRefs?: readonly LedgerCheckpointBinding[];
  readonly efficiencyGate?: EfficiencyGateSpec;
}

export interface JourneyNode {
  readonly kind: "journey";
  readonly id: string;
  readonly domainId: string;
  readonly title: string;
  readonly maturity: VerifyTreeMaturity;
  readonly productInvariants: readonly string[];
  readonly requiresSystemInvariants: readonly string[];
  readonly subsystemBranchIds?: readonly string[];
  readonly counterexample: string;
  readonly leafBindings: readonly VerifierLeafBinding[];
  readonly ledgerRefs?: readonly LedgerCheckpointBinding[];
  readonly efficiencyGate?: EfficiencyGateSpec;
}

export interface BenchmarkNode {
  readonly kind: "benchmark";
  readonly id: string;
  readonly domainId: string;
  readonly tier: "tier0_tier1_microbench" | "tier2_tier3_long_horizon_rsi";
  readonly title: string;
  readonly maturity: VerifyTreeMaturity;
  readonly failureModesCovered: readonly string[];
  readonly requiresSystemInvariants: readonly string[];
  readonly subsystemBranchIds?: readonly string[];
  readonly counterexample: string;
  readonly leafBindings: readonly VerifierLeafBinding[];
  readonly efficiencyGate: EfficiencyGateSpec;
}

export interface RelatedOpenPrWatch {
  readonly prNumber: number;
  readonly title: string;
  readonly targetNodeIds: readonly string[];
  readonly rationale: string;
}

export type ExternalVerifyTreeTier = "L2_private_deep" | "L3_private_eval";

export type ExternalPackBindingStatus =
  | "passed"
  | "skipped_unmounted_public_contributor"
  | "failed";

export interface ExternalPackBinding {
  readonly pack_id: string;
  readonly repository: string;
  readonly pinned_revision?: string;
  readonly manifest_sha256?: string;
  readonly tier: ExternalVerifyTreeTier;
  readonly mount_env_var: string;
  readonly manifest_path?: string;
}

export interface ExternalPackBindingResult {
  readonly pack_id: string;
  readonly repository: string;
  readonly tier: ExternalVerifyTreeTier;
  readonly mount_env_var: string;
  readonly pinned_revision?: string;
  readonly manifest_sha256?: string;
  readonly status: ExternalPackBindingStatus;
  readonly actual_revision?: string;
  readonly actual_manifest_sha256?: string;
  readonly suite_count?: number;
  readonly detail: string;
}

export interface DomainVerifyTreePack {
  readonly packId: string;
  readonly packVersion: string;
  readonly zeroEgressRequired: boolean;
  readonly rfcPair: readonly [string, string];
  readonly rootOutcome: OutcomeNode;
  readonly domains: readonly DomainNode[];
  readonly systemInvariants: readonly SystemInvariantNode[];
  readonly subsystemBranches: readonly SubsystemBranchNode[];
  readonly journeys: readonly JourneyNode[];
  readonly benchmarks: readonly BenchmarkNode[];
  readonly externalPackBindings?: readonly ExternalPackBinding[];
  readonly relatedOpenPrWatches?: readonly RelatedOpenPrWatch[];
}

export type VerifyTreeCheckNode = SystemInvariantNode | SubsystemBranchNode | JourneyNode | BenchmarkNode;

export function verifyTreeCheckNodes(pack: DomainVerifyTreePack): readonly VerifyTreeCheckNode[] {
  return [...pack.systemInvariants, ...pack.subsystemBranches, ...pack.journeys, ...pack.benchmarks];
}

export type DriftFindingCode =
  | "BROKEN_NODE_REF"
  | "DAG_CYCLE"
  | "DUPLICATE_ID"
  | "MISSING_COUNTEREXAMPLE"
  | "MISSING_LEAF_BINDING"
  | "WRITE_BOUNDARY_VIOLATION"
  | "INVALID_EFFICIENCY_GATE"
  | "MISSING_ACTIVE_FILE"
  | "CONFLICTING_LEAF_LIFECYCLE"
  | "ORPHAN_VERIFY_TREE_TEST"
  | "UNALLOWLISTED_PYTHON_BRIDGE"
  | "ORPHAN_LEDGER_FILE"
  | "LEDGER_MIRROR_MISMATCH"
  | "RFC_CANONICAL_ID_DRIFT"
  | "UNMAPPED_OPEN_PR_VERIFY_TREE"
  | "EXTERNAL_PACK_MOUNT_ERROR"
  | "EXTERNAL_PACK_REVISION_MISMATCH"
  | "EXTERNAL_PACK_MANIFEST_MISMATCH";

export const VERIFY_TREE_FRONTIER_SCHEMA_VERSION = "loopx_verify_tree_frontier_v0" as const;
export const INCIDENT_VERIFY_TREE_OBLIGATION_SCHEMA_VERSION =
  "loopx_incident_verify_tree_obligation_v0" as const;

export const VERIFY_TREE_AUTHORITY_MODES = [
  "adjudicated_consumer",
  "pack_maintainer",
] as const;
export type VerifyTreeAuthorityMode = typeof VERIFY_TREE_AUTHORITY_MODES[number];

export const VERIFY_TREE_GUIDANCE_TRIGGERS = [
  "autonomous_replan",
  "self_repair",
  "workspace_guard_stall",
  "empty_runnable_frontier",
  "explicit_query",
] as const;
export type VerifyTreeGuidanceTrigger = typeof VERIFY_TREE_GUIDANCE_TRIGGERS[number];

export interface VerifyTreeFrontierItem {
  readonly node_id: string;
  readonly kind: "system_invariant" | "subsystem_branch" | "journey" | "benchmark";
  readonly title: string;
  readonly maturity: VerifyTreeMaturity;
  readonly owner_contract: string | null;
  readonly counterexample: string;
  readonly m1_priority_rank: number;
  readonly m1_unblocked: boolean;
  readonly blocking_prerequisite_ids: readonly string[];
  readonly dependent_journey_count: number;
}

export interface ExternalPackFrontierHealth {
  readonly pack_id: string;
  readonly tier: ExternalVerifyTreeTier;
  readonly status: ExternalPackBindingStatus;
  readonly suite_count: number | null;
  readonly empty_pack_gap: boolean;
  readonly maintainer_action_eligible: boolean;
}

export interface IncidentVerifyTreeObligation {
  readonly schema_version: typeof INCIDENT_VERIFY_TREE_OBLIGATION_SCHEMA_VERSION;
  readonly trigger: Exclude<VerifyTreeGuidanceTrigger, "explicit_query">;
  readonly diagnose_layer_first: "control_plane_before_agent_prose";
  readonly write_boundary_mode: VerifyTreeAuthorityMode;
  readonly can_mutate_adjudicating_packs: boolean;
  readonly candidate_invariant_ids: readonly string[];
  readonly required_closure_steps: readonly string[];
}

export interface VerifyTreeFrontierSnapshot {
  readonly schema_version: typeof VERIFY_TREE_FRONTIER_SCHEMA_VERSION;
  readonly pack_id: string;
  readonly pack_version: string;
  readonly zero_egress_required: boolean;
  readonly authority_mode: VerifyTreeAuthorityMode;
  readonly trigger: VerifyTreeGuidanceTrigger;
  readonly m1_behavior_before_efficiency_active: boolean;
  readonly total_gap_count: number;
  readonly returned_gap_count: number;
  readonly gap_frontier: readonly VerifyTreeFrontierItem[];
  readonly external_pack_health: readonly ExternalPackFrontierHealth[];
  readonly incident_obligation: IncidentVerifyTreeObligation | null;
}

export type DriftSeverity = "error" | "warning";

export interface DriftFinding {
  readonly code: DriftFindingCode;
  readonly severity: DriftSeverity;
  readonly subject: string;
  readonly message: string;
}

export interface ExternalPullRequestSummary {
  readonly number: number;
  readonly title: string;
  readonly files: readonly (string | { readonly path: string })[];
}

export interface OpenPrRadarEntry {
  readonly prNumber: number;
  readonly title: string;
  readonly touchedVerifyTreePaths: readonly string[];
  readonly classification:
    | "mapped_reservation"
    | "mapped_watch"
    | "unmapped_drift_risk";
  readonly mappedTargetIds: readonly string[];
}

export interface DriftReport {
  readonly ok: boolean;
  readonly packId: string;
  readonly activeLeafCount: number;
  readonly pendingReservationCount: number;
  readonly autoPromotedReservationPaths: readonly string[];
  readonly externalPackBindings: readonly ExternalPackBindingResult[];
  readonly findings: readonly DriftFinding[];
  readonly openPrRadar: readonly OpenPrRadarEntry[];
}
