/**
 * Canonical TypeScript single authority for Goal-scoped `AcceptanceTree`
 * (`GateNode` boolean invariant gates + `MetricNode` quantitative ratchets).
 *
 * Unifies static repository VerifyTree invariants, GoalAcceptance checks, and
 * quantitative metric trajectories into one cold-start-ready Goal contract:
 * 1. Deterministic Zero-Regex Cold-Start & Turn-0 Structured Construction
 *    (`bootstrapAcceptanceTree` / Turn-0 `evolveAcceptanceTree`): initializes a
 *    clean correctness invariant skeleton (`gate.correctness_invariants` +
 *    optional `gate.tier2_sealed_holdout`, `metrics: []`) without guessing from
 *    natural-language prose, and accepts structured `gates[]` + `metrics[]` JSON.
 * 2. Meta-Invariant M1 (`evaluateAcceptanceTree`): any failing or unverified
 *    prerequisite `GateNode` deterministically degrades `MetricNode` readings
 *    to `diagnostic_only` and refuses to advance the `L1` ratchet.
 * 3. Asymmetric Autonomous Evolution Law (`evolveAcceptanceTree`):
 *    - Rightward monotonic tightening (appending counterexample `GateNode`s,
 *      tightening thresholds, finalizing unpinned Turn-0 draft `MetricNode`s
 *      before any baseline/reading exists, freezing an out-of-tree holdout seal,
 *      or escalating `single_shot` -> `paired_abba`) commits automatically for Agents.
 *    - Leftward relaxation or redefinition (deleting a `GateNode`, relaxing a
 *      threshold, mutating `check_argv`, unsealing/replacing a frozen holdout,
 *      or redefining/pruning an Owner-pinned or already-measured `MetricNode`) is
 *      deterministically intercepted for Agents and escalated into an `Owner Gate`.
 * 4. Three-Tier Progressive Capability Profile (`default_on` / `auto_escalated` /
 *    `owner_gated`): exposes `first_screen_mode` (`climbing_curve` whenever a
 *    `MetricNode` exists; `compact_gates` otherwise), retiring manual
 *    "Research Mode" toggles.
 */

import { createRequire } from "node:module";
import type { JsonObject } from "../effect_program.ts";
import {
  evaluateBudgetedContinuationPlan,
  type RouteDisposition,
  type RouteFeasibilityStatus,
} from "../capabilities/budgeted_continuation.ts";
import { leafFiles, type LeafFiles } from "./acceptance_fields.ts";
import { isExploreEvidenceRef } from "../capabilities/explore_evidence_ref.ts";
import type { TrajectoryPlateauEvaluation } from "../capabilities/trajectory_plateau.ts";
import {
  AuthorityStoreProtocolError,
  authorityUnicodeCompare,
  canonicalAuthorityObject,
  canonicalAuthoritySha256,
} from "../coordination/authority_store_codec.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import {
  parseWireExactGoalRef,
  readGoalAcceptanceLifecycle,
  sameExactGoalRef,
  type WireExactGoalRef,
} from "./acceptance_lifecycle.ts";

export const GOAL_ACCEPTANCE_TREE_SCHEMA = "loopx_goal_acceptance_tree_v0" as const;

export const ACCEPTANCE_TREE_TIERS = [
  "default_on",
  "auto_escalated",
  "owner_gated",
] as const;
export type AcceptanceTreeTier = (typeof ACCEPTANCE_TREE_TIERS)[number];

export const GATE_THRESHOLD_OPERATORS = ["<", "<=", ">", ">=", "=="] as const;
export type GateThresholdOperator = (typeof GATE_THRESHOLD_OPERATORS)[number];

export const GATE_NODE_VERDICTS = ["unverified", "passed", "failed"] as const;
export type GateNodeVerdict = (typeof GATE_NODE_VERDICTS)[number];

export const GATE_NODE_ORIGINS = ["cold_start", "agent_tightening", "owner"] as const;
export type GateNodeOrigin = (typeof GATE_NODE_ORIGINS)[number];

export const METRIC_RUNNER_STRATEGIES = ["single_shot", "paired_abba"] as const;
export type MetricRunnerStrategy = (typeof METRIC_RUNNER_STRATEGIES)[number];

export const METRIC_POINT_STATUSES = [
  "promoted",
  "regressed",
  "diagnostic_only",
] as const;
export type MetricPointStatus = (typeof METRIC_POINT_STATUSES)[number];

/** Relative jitter > 1% auto-escalates `single_shot` to `paired_abba`. */
export const PAIRED_ABBA_VARIANCE_THRESHOLD = 0.01;
/** Minimum consecutive self-calibrated stall steps (`distinct_candidates >= 3`) before L4 branching. */
export const L4_CONSECUTIVE_STALL_TRIGGER = 2;
export const MAX_METRIC_HISTORY_POINTS = 64;

export interface GateThreshold extends JsonObject {
  operator: GateThresholdOperator;
  value: number;
  unit: string;
}

export interface GateNode extends LeafFiles {
  id: string;
  kind: "gate";
  title: string;
  tier: AcceptanceTreeTier;
  check_argv: string[] | null;
  timeout_seconds: number;
  threshold: GateThreshold | null;
  verdict: GateNodeVerdict;
  counterexample_ref: string | null;
  sealed_holdout_ref: string | null;
  external_pack_id: string | null;
  added_by: GateNodeOrigin;
  verified_candidate_ref: string | null;
  verified_candidate_refs?: string[];
  verified_basis_digest: string | null;
  observed_basis_digest?: string | null;
}

export const HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA =
  "held_out_verify_tree_attestation_v0" as const;

export interface HeldOutVerifyTreeAttestationReceipt extends JsonObject {
  schema_version: typeof HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA;
  pack_id: string;
  tier: string;
  candidate_core_sha: string;
  pinned_tree_sha: string;
  manifest_sha256: string;
  passed_count: number;
  failed_count: number;
  skipped_count: number;
  exit_code: number;
  generated_at: string;
  attestation_sha256: string;
}

export interface MetricTrajectoryPoint extends JsonObject {
  turn_index: number;
  candidate_ref: string;
  value: number;
  status: MetricPointStatus;
  relative_variance: number | null;
  runner_strategy: MetricRunnerStrategy;
  recorded_at: string;
  failing_gate_ids: string[];
  basis_digest?: string | null;
  token_cost?: number | null;
}

export type MetricPlateauReason =
  | "step_decay_or_non_advancing"
  | "token_roi_collapsed";

export interface MetricRatchetState extends JsonObject {
  baseline_value: number | null;
  best_value: number | null;
  best_candidate_ref: string | null;
  best_turn_index: number | null;
  best_basis_digest?: string | null;
  window_start_best_value?: number | null;
  consecutive_stall_count: number;
  l4_counterfactual_escalated: boolean;
  noise_limited_candidate_ref?: string | null;
  plateau_reason?: MetricPlateauReason | null;
  historical_best_value?: number | null;
  historical_best_candidate_ref?: string | null;
  historical_best_turn_index?: number | null;
  historical_best_basis_digest?: string | null;
}

/** Numeric parents are derived locally. External reducers own their matched observations. */
export type MetricComposition =
  | { kind: "sum"; metric_ids: string[] }
  | { kind: "weighted_mean"; metric_ids: string[]; weights: number[] }
  | { kind: "external"; metric_ids: string[]; rule: string };

export interface SupersededMetricRevision extends JsonObject {
  composition?: MetricComposition;
  revision: number;
  title: string;
  metric: string;
  unit: string;
  higher_is_better: boolean;
  theoretical_bound?: number | null;
  ratchet: MetricRatchetState;
  history: MetricTrajectoryPoint[];
}

export interface MetricNode extends LeafFiles {
  composition?: MetricComposition;
  id: string;
  kind: "metric";
  title: string;
  metric: string;
  unit: string;
  higher_is_better: boolean;
  theoretical_bound?: number | null;
  primary: boolean;
  prerequisite_gate_ids: string[];
  runner_strategy: MetricRunnerStrategy;
  measure_argv?: string[] | null;
  timeout_seconds?: number;
  sealed_holdout_ref: string | null;
  added_by?: GateNodeOrigin;
  ratchet: MetricRatchetState;
  history: MetricTrajectoryPoint[];
  superseded_revisions?: SupersededMetricRevision[];
}

export interface AcceptanceTreeRelaxationViolation extends JsonObject {
  code:
    | "gate_deleted"
    | "gate_threshold_relaxed"
    | "gate_check_rewritten"
    | "holdout_seal_broken"
    | "primary_metric_redefined"
    | "metric_measure_rewritten"
    | "metric_prerequisite_dropped"
    | "metric_ratchet_lowered"
    | "runner_strategy_downgraded";
  subject: string;
  detail: string;
}

export interface AcceptanceTreeOwnerGateRequest extends JsonObject {
  gate_id: string;
  requested_by_agent_id: string;
  requested_at: string;
  reason: string;
  violations: AcceptanceTreeRelaxationViolation[];
  proposed_patch: JsonObject;
}

export interface AcceptanceTreeCapabilityProfile extends JsonObject {
  active_tier: AcceptanceTreeTier;
  first_screen_mode: "climbing_curve" | "compact_gates";
  paired_abba_active: boolean;
  out_of_tree_seal_active: boolean;
  l4_stall_branching_active: boolean;
  workspace_provider: "local_git_worktree" | "explicit_opt_in_sandbox";
}

export type AcceptanceTreeMilestoneStatus =
  | "cold_start_ready"
  | "gates_verified"
  | "ratchet_promoted"
  | "blocked_m1_prerequisite"
  | "stalled_l4_branching"
  | "awaiting_owner_gate";

export interface AcceptanceTreeBudgetEnvelope extends JsonObject {
  wall_minutes: number;
  token_budget: number | null;
  authoritative_eval_slots: number | null;
  eval_duration_minutes?: number | null;
  cooldown_minutes?: number | null;
  eval_tokens?: number | null;
}

export interface AcceptanceTreeState extends JsonObject {
  schema_version: typeof GOAL_ACCEPTANCE_TREE_SCHEMA;
  goal_id: string;
  owner_goal_ref: WireExactGoalRef | null;
  revision: number;
  digest: string;
  objective: string;
  gates: GateNode[];
  metrics: MetricNode[];
  capability_profile: AcceptanceTreeCapabilityProfile;
  milestone_status: AcceptanceTreeMilestoneStatus;
  pending_owner_gate: AcceptanceTreeOwnerGateRequest | null;
  remaining_budget?: AcceptanceTreeBudgetEnvelope;
}

export class AcceptanceTreeValidationError extends AuthorityStoreProtocolError {
  constructor(message: string) {
    super(message);
    this.name = "AcceptanceTreeValidationError";
  }
}

function treeRequire(condition: unknown, message: string): asserts condition {
  if (!condition) throw new AcceptanceTreeValidationError(message);
}

function treeObject(value: unknown, label: string): JsonObject {
  treeRequire(
    value !== null && typeof value === "object" && !Array.isArray(value),
    `${label} must be a JSON object`,
  );
  return canonicalAuthorityObject(value, label);
}

function boundedText(value: unknown, label: string, max = 512): string {
  treeRequire(
    typeof value === "string" &&
      value.trim().length > 0 &&
      value.length <= max &&
      !value.includes("\0"),
    `${label} must be nonempty bounded text`,
  );
  return value.trim();
}

function nodeId(value: unknown, label: string): string {
  const token = boundedText(value, label, 128);
  treeRequire(
    token === value && /^[A-Za-z0-9][A-Za-z0-9_.:-]*$/.test(token),
    `${label} must be an opaque safe identifier`,
  );
  return token;
}

function normalizeSealRef(value: unknown, label: string): string | null {
  if (value === undefined || value === null || value === "") return null;
  const text = boundedText(value, label, 160);
  const stripped = text.startsWith("sha256:") ? text.slice("sha256:".length) : text;
  treeRequire(
    BARE_SHA256_PATTERN.test(stripped),
    `${label} must be a sha256 content digest`,
  );
  return `sha256:${stripped.toLowerCase()}`;
}

function normalizeThreshold(value: unknown): GateThreshold | null {
  if (value === undefined || value === null) return null;
  const obj = treeObject(value, "gate threshold");
  const op = obj.operator;
  treeRequire(
    typeof op === "string" &&
      (GATE_THRESHOLD_OPERATORS as readonly string[]).includes(op),
    "gate threshold operator must be <, <=, >, >=, or ==",
  );
  treeRequire(
    typeof obj.value === "number" && Number.isFinite(obj.value),
    "gate threshold value must be a finite number",
  );
  const unit =
    obj.unit === undefined || obj.unit === null || obj.unit === ""
      ? ""
      : boundedText(obj.unit, "gate threshold unit", 32);
  return {
    operator: op as GateThresholdOperator,
    value: obj.value,
    unit,
  };
}

function normalizeCheckArgv(value: unknown): string[] | null {
  if (value === undefined || value === null) return null;
  treeRequire(
    Array.isArray(value) && value.length >= 1 && value.length <= 64,
    "gate check_argv must contain 1..64 arguments",
  );
  return value.map((arg, index) => {
    treeRequire(
      typeof arg === "string" &&
        arg.length > 0 &&
        arg.length <= 4096 &&
        !arg.includes("\0") &&
        (index > 0 || arg.trim().length > 0),
      "gate check_argv contains an invalid argument",
    );
    return arg;
  });
}

export function normalizeGateNode(
  rawValue: unknown,
  defaultOrigin: GateNodeOrigin = "cold_start",
): GateNode {
  const raw = treeObject(rawValue, "GateNode");
  const id = nodeId(raw.id, "GateNode id");
  const title = boundedText(raw.title ?? raw.description, "GateNode title", 512);
  const checkArgv = normalizeCheckArgv(raw.check_argv ?? raw.validation_argv);
  const files = leafFiles(raw);
  treeRequire(!files.validation_files || checkArgv !== null, "validation_files require an executable gate");
  const timeoutRaw = raw.timeout_seconds ?? raw.validation_timeout_seconds ?? 15;
  treeRequire(
    typeof timeoutRaw === "number" &&
      Number.isSafeInteger(timeoutRaw) &&
      timeoutRaw >= 1 &&
      timeoutRaw <= 300,
    "GateNode timeout_seconds must be an integer in 1..300",
  );
  const threshold = normalizeThreshold(raw.threshold);
  const verdictRaw = raw.verdict ?? "unverified";
  treeRequire(
    typeof verdictRaw === "string" &&
      (GATE_NODE_VERDICTS as readonly string[]).includes(verdictRaw),
    "invalid GateNode verdict",
  );
  const originRaw = raw.added_by ?? defaultOrigin;
  treeRequire(
    typeof originRaw === "string" &&
      (GATE_NODE_ORIGINS as readonly string[]).includes(originRaw),
    "invalid GateNode added_by origin",
  );
  const sealRef = normalizeSealRef(raw.sealed_holdout_ref, "GateNode sealed_holdout_ref");
  const externalPackId =
    raw.external_pack_id === undefined ||
    raw.external_pack_id === null ||
    raw.external_pack_id === ""
      ? null
      : nodeId(raw.external_pack_id, "GateNode external_pack_id");
  const tierRaw =
    raw.tier ??
    (externalPackId !== null
      ? "owner_gated"
      : sealRef !== null
        ? "auto_escalated"
        : "default_on");
  treeRequire(
    typeof tierRaw === "string" &&
      (ACCEPTANCE_TREE_TIERS as readonly string[]).includes(tierRaw),
    "invalid GateNode tier",
  );
  const counterexample =
    raw.counterexample_ref === undefined ||
    raw.counterexample_ref === null ||
    raw.counterexample_ref === ""
      ? null
      : boundedText(raw.counterexample_ref, "GateNode counterexample_ref", 512);
  const verifiedCandidateRef =
    raw.verified_candidate_ref === undefined ||
    raw.verified_candidate_ref === null ||
    raw.verified_candidate_ref === ""
      ? null
      : boundedText(raw.verified_candidate_ref, "GateNode verified_candidate_ref", 160);
  const verifiedBasisDigest =
    raw.verified_basis_digest === undefined ||
    raw.verified_basis_digest === null ||
    raw.verified_basis_digest === ""
      ? null
      : boundedText(raw.verified_basis_digest, "GateNode verified_basis_digest", 128);
  const observedBasisDigest =
    raw.observed_basis_digest === undefined ||
    raw.observed_basis_digest === null ||
    raw.observed_basis_digest === ""
      ? null
      : boundedText(raw.observed_basis_digest, "GateNode observed_basis_digest", 128);
  const rawCandidateRefs = Array.isArray(raw.verified_candidate_refs)
    ? raw.verified_candidate_refs
        .filter((item): item is string => typeof item === "string" && item.trim().length > 0)
        .map((item) => boundedText(item, "GateNode verified_candidate_refs", 160))
    : [];
  const mergedCandidateRefs =
    verifiedBasisDigest !== null
      ? [
          ...new Set([
            ...rawCandidateRefs,
            ...(verdictRaw === "passed" && verifiedCandidateRef !== null
              ? [verifiedCandidateRef]
              : []),
          ]),
        ].slice(-64)
      : [];
  return {
    id,
    kind: "gate",
    title,
    tier: tierRaw as AcceptanceTreeTier,
    check_argv: checkArgv,
    ...files,
    timeout_seconds: timeoutRaw,
    threshold,
    verdict: verdictRaw as GateNodeVerdict,
    counterexample_ref: counterexample,
    sealed_holdout_ref: sealRef,
    external_pack_id: externalPackId,
    added_by: originRaw as GateNodeOrigin,
    verified_candidate_ref: verdictRaw === "passed" ? verifiedCandidateRef : null,
    verified_candidate_refs: mergedCandidateRefs,
    verified_basis_digest:
      verdictRaw === "passed" || mergedCandidateRefs.length > 0
        ? verifiedBasisDigest
        : null,
    observed_basis_digest:
      verdictRaw !== "unverified"
        ? (observedBasisDigest ?? verifiedBasisDigest)
        : null,
  };
}

function normalizeRatchet(rawValue: unknown): MetricRatchetState {
  if (rawValue === undefined || rawValue === null) {
    return {
      baseline_value: null,
      best_value: null,
      best_candidate_ref: null,
      best_turn_index: null,
      best_basis_digest: null,
      window_start_best_value: null,
      consecutive_stall_count: 0,
      l4_counterfactual_escalated: false,
    };
  }
  const raw = treeObject(rawValue, "MetricNode ratchet");
  const finiteOrNull = (val: unknown, label: string): number | null => {
    if (val === null || val === undefined) return null;
    treeRequire(typeof val === "number" && Number.isFinite(val), `${label} must be finite`);
    return val;
  };
  const stallCount = raw.consecutive_stall_count ?? 0;
  treeRequire(
    typeof stallCount === "number" && Number.isSafeInteger(stallCount) && stallCount >= 0,
    "consecutive_stall_count must be a non-negative integer",
  );
  const turnIdx = raw.best_turn_index ?? null;
  treeRequire(
    turnIdx === null ||
      (typeof turnIdx === "number" && Number.isSafeInteger(turnIdx) && turnIdx >= 0),
    "best_turn_index must be null or a non-negative integer",
  );
  const histBestVal = finiteOrNull(raw.historical_best_value, "historical_best_value");
  const histBestCand =
    raw.historical_best_candidate_ref == null || raw.historical_best_candidate_ref === ""
      ? null
      : boundedText(raw.historical_best_candidate_ref, "historical_best_candidate_ref", 160);
  const histTurnIdx = raw.historical_best_turn_index ?? null;
  treeRequire(
    histTurnIdx === null ||
      (typeof histTurnIdx === "number" && Number.isSafeInteger(histTurnIdx) && histTurnIdx >= 0),
    "historical_best_turn_index must be null or a non-negative integer",
  );
  const histBasis =
    raw.historical_best_basis_digest == null || raw.historical_best_basis_digest === ""
      ? null
      : boundedText(raw.historical_best_basis_digest, "historical_best_basis_digest", 128);
  const hasHistoricalBest =
    histBestVal !== null || histBestCand !== null || histTurnIdx !== null || histBasis !== null;
  const noiseLimitedCand =
    raw.noise_limited_candidate_ref == null || raw.noise_limited_candidate_ref === ""
      ? null
      : boundedText(raw.noise_limited_candidate_ref, "noise_limited_candidate_ref", 160);
  const plateauReasonRaw = raw.plateau_reason;
  const plateauReason: MetricPlateauReason | null =
    plateauReasonRaw === "step_decay_or_non_advancing" ||
    plateauReasonRaw === "token_roi_collapsed"
      ? plateauReasonRaw
      : null;
  return {
    baseline_value: finiteOrNull(raw.baseline_value, "baseline_value"),
    best_value: finiteOrNull(raw.best_value, "best_value"),
    best_candidate_ref:
      raw.best_candidate_ref == null || raw.best_candidate_ref === ""
        ? null
        : boundedText(raw.best_candidate_ref, "best_candidate_ref", 160),
    best_turn_index: turnIdx,
    best_basis_digest:
      raw.best_basis_digest == null || raw.best_basis_digest === ""
        ? null
        : boundedText(raw.best_basis_digest, "best_basis_digest", 128),
    window_start_best_value: finiteOrNull(
      raw.window_start_best_value,
      "window_start_best_value",
    ),
    consecutive_stall_count: stallCount,
    l4_counterfactual_escalated: raw.l4_counterfactual_escalated === true,
    ...(noiseLimitedCand !== null
      ? { noise_limited_candidate_ref: noiseLimitedCand }
      : {}),
    ...(plateauReason !== null ? { plateau_reason: plateauReason } : {}),
    ...(hasHistoricalBest
      ? {
          historical_best_value: histBestVal,
          historical_best_candidate_ref: histBestCand,
          historical_best_turn_index: histTurnIdx,
          historical_best_basis_digest: histBasis,
        }
      : {}),
  };
}

function normalizeHistoryPoint(rawValue: unknown): MetricTrajectoryPoint {
  const raw = treeObject(rawValue, "MetricTrajectoryPoint");
  treeRequire(
    typeof raw.turn_index === "number" &&
      Number.isSafeInteger(raw.turn_index) &&
      raw.turn_index >= 0,
    "MetricTrajectoryPoint turn_index must be a non-negative integer",
  );
  treeRequire(
    typeof raw.value === "number" && Number.isFinite(raw.value),
    "MetricTrajectoryPoint value must be finite",
  );
  treeRequire(
    typeof raw.status === "string" &&
      (METRIC_POINT_STATUSES as readonly string[]).includes(raw.status),
    "invalid MetricTrajectoryPoint status",
  );
  const strategy = raw.runner_strategy ?? "single_shot";
  treeRequire(
    typeof strategy === "string" &&
      (METRIC_RUNNER_STRATEGIES as readonly string[]).includes(strategy),
    "invalid MetricTrajectoryPoint runner_strategy",
  );
  const variance =
    raw.relative_variance === undefined || raw.relative_variance === null
      ? null
      : Number(raw.relative_variance);
  treeRequire(
    variance === null || (Number.isFinite(variance) && variance >= 0),
    "MetricTrajectoryPoint relative_variance must be non-negative finite or null",
  );
  const failingGates = Array.isArray(raw.failing_gate_ids)
    ? raw.failing_gate_ids.map((id) => nodeId(id, "failing_gate_id"))
    : [];
  const basisDigest =
    raw.basis_digest === undefined || raw.basis_digest === null || raw.basis_digest === ""
      ? null
      : boundedText(raw.basis_digest, "basis_digest", 128);
  const tokenCost =
    raw.token_cost === undefined || raw.token_cost === null
      ? null
      : Number(raw.token_cost);
  treeRequire(
    tokenCost === null || (Number.isFinite(tokenCost) && tokenCost >= 0),
    "MetricTrajectoryPoint token_cost must be non-negative finite or null",
  );
  return {
    turn_index: raw.turn_index,
    candidate_ref: boundedText(raw.candidate_ref, "candidate_ref", 160),
    value: raw.value,
    status: raw.status as MetricPointStatus,
    relative_variance: variance,
    runner_strategy: strategy as MetricRunnerStrategy,
    recorded_at: boundedText(raw.recorded_at ?? new Date().toISOString(), "recorded_at", 64),
    failing_gate_ids: [...new Set(failingGates)].sort(authorityUnicodeCompare),
    ...(basisDigest !== null ? { basis_digest: basisDigest } : {}),
    ...(tokenCost !== null ? { token_cost: tokenCost } : {}),
  };
}

function normalizeBudgetEnvelope(rawValue: unknown): AcceptanceTreeBudgetEnvelope | null {
  if (rawValue === undefined || rawValue === null) return null;
  const raw = treeObject(rawValue, "AcceptanceTree remaining_budget");
  const wallMinutes = Number(raw.wall_minutes);
  treeRequire(
    Number.isFinite(wallMinutes) && wallMinutes > 0,
    "remaining_budget.wall_minutes must be a positive finite number",
  );
  const optNonNeg = (v: unknown, label: string): number | null => {
    if (v === undefined || v === null) return null;
    const n = Number(v);
    treeRequire(Number.isFinite(n) && n >= 0, `${label} must be non-negative finite or null`);
    return n;
  };
  const tokenBudget = optNonNeg(raw.token_budget, "remaining_budget.token_budget");
  const slotsRaw = raw.authoritative_eval_slots;
  let evalSlots: number | null = null;
  if (slotsRaw !== undefined && slotsRaw !== null) {
    treeRequire(
      typeof slotsRaw === "number" && Number.isSafeInteger(slotsRaw) && slotsRaw >= 0,
      "remaining_budget.authoritative_eval_slots must be a non-negative integer or null",
    );
    evalSlots = slotsRaw;
  }
  const evalDur = optNonNeg(raw.eval_duration_minutes, "remaining_budget.eval_duration_minutes");
  const cooldown = optNonNeg(raw.cooldown_minutes, "remaining_budget.cooldown_minutes");
  const evalTokens = optNonNeg(raw.eval_tokens, "remaining_budget.eval_tokens");
  return {
    wall_minutes: wallMinutes,
    token_budget: tokenBudget,
    authoritative_eval_slots: evalSlots,
    ...(evalDur !== null ? { eval_duration_minutes: evalDur } : {}),
    ...(cooldown !== null ? { cooldown_minutes: cooldown } : {}),
    ...(evalTokens !== null ? { eval_tokens: evalTokens } : {}),
  };
}

function compositionFields(value: unknown): { composition?: MetricComposition } {
  if (value == null) return {};
  const raw = treeObject(value, "metric composition");
  const { kind, metric_ids: ids, weights } = raw;
  treeRequire(Array.isArray(ids) && ids.length >= 2 && ids.length < 16,
    "composition requires 2..15 metric ids");
  const metric_ids = ids.map((id) => nodeId(id, "component metric_id"));
  treeRequire(new Set(metric_ids).size === ids.length, "duplicate composition component");
  const keys = Object.keys(raw);
  if (kind === "sum" && keys.length === 2) return { composition: { kind, metric_ids } };
  if (kind === "external" && keys.length === 3) {
    return { composition: { kind, metric_ids, rule: boundedText(raw.rule, "composition rule") } };
  }
  treeRequire(kind === "weighted_mean" && keys.length === 3 && Array.isArray(weights) &&
    weights.length === ids.length && weights.every((w) => typeof w === "number" && Number.isFinite(w) && w > 0) &&
    Number.isFinite(weights.reduce((a, b) => a + b, 0)), "invalid metric composition or weights");
  return { composition: { kind, metric_ids, weights } };
}

/** Validate the graph on bootstrap, durable readback and evolution. */
function componentOrder(metrics: readonly MetricNode[]): Map<string, number> {
  const order = new Map<string, number>();
  const visiting = new Set<string>();
  function visit(parent: MetricNode): void {
    if (order.has(parent.id)) return;
    treeRequire(!visiting.has(parent.id), "cyclic metric composition");
    visiting.add(parent.id);
    for (const id of parent.composition?.metric_ids ?? []) {
      const child = metrics.find((m) => m.id === id);
      treeRequire(child !== undefined, "unknown component metric");
      if (parent.composition?.kind !== "external") {
        treeRequire(child.unit === parent.unit && child.higher_is_better === parent.higher_is_better,
          "arithmetic composition requires matching units and directions");
      }
      visit(child);
    }
    visiting.delete(parent.id);
    order.set(parent.id, order.size);
  }
  metrics.forEach(visit);
  return order;
}

function normalizeSupersededRevision(rawValue: unknown): SupersededMetricRevision {
  const raw = treeObject(rawValue, "SupersededMetricRevision");
  const revision = raw.revision;
  treeRequire(
    typeof revision === "number" && Number.isSafeInteger(revision) && revision >= 1,
    "SupersededMetricRevision revision must be a positive integer",
  );
  const metric = boundedText(raw.metric, "SupersededMetricRevision metric", 80);
  const title = boundedText(raw.title ?? metric, "SupersededMetricRevision title", 256);
  const unit =
    raw.unit === undefined || raw.unit === null || raw.unit === ""
      ? ""
      : boundedText(raw.unit, "SupersededMetricRevision unit", 32);
  treeRequire(
    typeof raw.higher_is_better === "boolean",
    "SupersededMetricRevision higher_is_better must be boolean",
  );
  const theoreticalBound =
    raw.theoretical_bound === undefined || raw.theoretical_bound === null
      ? null
      : Number(raw.theoretical_bound);
  treeRequire(
    theoreticalBound === null || Number.isFinite(theoreticalBound),
    "SupersededMetricRevision theoretical_bound must be finite or null",
  );
  const historyRaw = Array.isArray(raw.history) ? raw.history : [];
  return {
    revision,
    title,
    metric,
    unit,
    higher_is_better: raw.higher_is_better,
    ...compositionFields(raw.composition),
    ...(theoreticalBound !== null ? { theoretical_bound: theoreticalBound } : {}),
    ratchet: normalizeRatchet(raw.ratchet),
    history: historyRaw
      .slice(-MAX_METRIC_HISTORY_POINTS)
      .map((entry) => normalizeHistoryPoint(entry)),
  };
}

export function normalizeMetricNode(
  rawValue: unknown,
  knownGateIds: ReadonlySet<string>,
  defaultOrigin: GateNodeOrigin = "cold_start",
): MetricNode {
  const raw = treeObject(rawValue, "MetricNode");
  const id = nodeId(raw.id, "MetricNode id");
  const metric = boundedText(raw.metric ?? raw.id, "MetricNode metric", 80);
  const title = boundedText(raw.title ?? metric, "MetricNode title", 256);
  const unit =
    raw.unit === undefined || raw.unit === null || raw.unit === ""
      ? ""
      : boundedText(raw.unit, "MetricNode unit", 32);
  treeRequire(
    typeof raw.higher_is_better === "boolean",
    "MetricNode higher_is_better must be boolean",
  );
  const theoreticalBound =
    raw.theoretical_bound === undefined || raw.theoretical_bound === null
      ? null
      : Number(raw.theoretical_bound);
  treeRequire(
    theoreticalBound === null || Number.isFinite(theoreticalBound),
    "MetricNode theoretical_bound must be a finite number or null",
  );
  const originRaw = raw.added_by ?? defaultOrigin;
  treeRequire(
    typeof originRaw === "string" &&
      (GATE_NODE_ORIGINS as readonly string[]).includes(originRaw),
    "invalid MetricNode added_by origin",
  );
  const prereqRaw =
    raw.prerequisite_gate_ids === undefined
      ? [...knownGateIds]
      : Array.isArray(raw.prerequisite_gate_ids)
        ? raw.prerequisite_gate_ids.map((gid) => nodeId(gid, "prerequisite_gate_id"))
        : (() => {
            throw new AcceptanceTreeValidationError(
              "MetricNode prerequisite_gate_ids must be an array",
            );
          })();
  const prereqSet = [...new Set(prereqRaw)].sort(authorityUnicodeCompare);
  for (const gid of prereqSet) {
    treeRequire(
      knownGateIds.has(gid),
      "MetricNode references an unknown prerequisite GateNode id",
    );
  }
  if (knownGateIds.size > 0) {
    treeRequire(
      prereqSet.length > 0,
      "MetricNode must depend on at least one prerequisite GateNode (M1 invariant)",
    );
  }
  const strategy = raw.runner_strategy ?? "single_shot";
  treeRequire(
    typeof strategy === "string" &&
      (METRIC_RUNNER_STRATEGIES as readonly string[]).includes(strategy),
    "invalid MetricNode runner_strategy",
  );
  const measureArgv = normalizeCheckArgv(raw.measure_argv);
  const files = leafFiles(raw);
  treeRequire(!files.validation_files || measureArgv !== null, "validation_files require an executable metric");
  const timeoutRaw = raw.timeout_seconds ?? 30;
  treeRequire(
    typeof timeoutRaw === "number" &&
      Number.isSafeInteger(timeoutRaw) &&
      timeoutRaw >= 1 &&
      timeoutRaw <= 300,
    "MetricNode timeout_seconds must be an integer in 1..300",
  );
  const sealRef = normalizeSealRef(raw.sealed_holdout_ref, "MetricNode sealed_holdout_ref");
  const historyRaw = Array.isArray(raw.history) ? raw.history : [];
  const history = historyRaw
    .slice(-MAX_METRIC_HISTORY_POINTS)
    .map((entry) => normalizeHistoryPoint(entry));
  const supersededRaw = Array.isArray(raw.superseded_revisions)
    ? raw.superseded_revisions
        .slice(-16)
        .map((entry) => normalizeSupersededRevision(entry))
    : [];
  const ratchet = normalizeRatchet(raw.ratchet);
  if (theoreticalBound !== null) {
    for (const [, observedVal] of [
      ["best_value", ratchet.best_value],
      ["baseline_value", ratchet.baseline_value],
    ] as const) {
      if (observedVal !== null) {
        treeRequire(
          raw.higher_is_better
            ? observedVal <= theoreticalBound
            : observedVal >= theoreticalBound,
          "MetricNode ratchet value violates declared theoretical_bound",
        );
      }
    }
  }
  return {
    id,
    kind: "metric",
    title,
    metric,
    unit,
    higher_is_better: raw.higher_is_better,
    ...compositionFields(raw.composition),
    ...(theoreticalBound !== null ? { theoretical_bound: theoreticalBound } : {}),
    primary: raw.primary !== false,
    prerequisite_gate_ids: prereqSet,
    runner_strategy: strategy as MetricRunnerStrategy,
    ...files,
    ...(measureArgv !== null
      ? { measure_argv: measureArgv, timeout_seconds: timeoutRaw }
      : {}),
    sealed_holdout_ref: sealRef,
    ...(originRaw !== "cold_start" ? { added_by: originRaw as GateNodeOrigin } : {}),
    ratchet,
    history,
    ...(supersededRaw.length > 0 ? { superseded_revisions: supersededRaw } : {}),
  };
}

function computeCapabilityProfile(
  gates: readonly GateNode[],
  metrics: readonly MetricNode[],
  pendingOwnerGate: AcceptanceTreeOwnerGateRequest | null,
  workspaceProvider: "local_git_worktree" | "explicit_opt_in_sandbox" = "local_git_worktree",
): AcceptanceTreeCapabilityProfile {
  const pairedAbba = metrics.some((m) => m.runner_strategy === "paired_abba");
  const sealed =
    gates.some((g) => g.sealed_holdout_ref !== null) ||
    metrics.some((m) => m.sealed_holdout_ref !== null);
  const l4Active = metrics.some((m) => m.ratchet.l4_counterfactual_escalated);
  const ownerGated =
    pendingOwnerGate !== null ||
    workspaceProvider === "explicit_opt_in_sandbox" ||
    gates.some((g) => g.tier === "owner_gated");
  const autoEscalated = pairedAbba || sealed || l4Active;
  return {
    active_tier: ownerGated
      ? "owner_gated"
      : autoEscalated
        ? "auto_escalated"
        : "default_on",
    first_screen_mode: metrics.length > 0 ? "climbing_curve" : "compact_gates",
    paired_abba_active: pairedAbba,
    out_of_tree_seal_active: sealed,
    l4_stall_branching_active: l4Active,
    workspace_provider: workspaceProvider,
  };
}

function isCurrentBasisGateObservation(
  gate: GateNode,
  currentBasisDigest: string,
): boolean {
  const basis = gate.observed_basis_digest ?? gate.verified_basis_digest ?? null;
  return basis === null || basis === currentBasisDigest;
}

function computeMilestoneStatus(
  gates: readonly GateNode[],
  metrics: readonly MetricNode[],
  pendingOwnerGate: AcceptanceTreeOwnerGateRequest | null,
  currentBasisDigest: string,
): AcceptanceTreeMilestoneStatus {
  if (pendingOwnerGate !== null) return "awaiting_owner_gate";
  const latestPoints = metrics
    .map((m) => m.history.at(-1))
    .filter(
      (pt): pt is MetricTrajectoryPoint =>
        pt !== undefined && (!pt.basis_digest || pt.basis_digest === currentBasisDigest),
    );
  if (
    gates.some(
      (g) =>
        g.verdict === "failed" &&
        isCurrentBasisGateObservation(g, currentBasisDigest),
    ) ||
    latestPoints.some(
      (pt) => pt.status === "diagnostic_only" && pt.failing_gate_ids.length > 0,
    )
  ) {
    return "blocked_m1_prerequisite";
  }
  const hasCurrentBasisBest = (m: MetricNode): boolean =>
    m.ratchet.best_value !== null &&
    (m.ratchet.best_basis_digest == null || m.ratchet.best_basis_digest === currentBasisDigest);
  if (metrics.some((m) => hasCurrentBasisBest(m) && m.ratchet.l4_counterfactual_escalated)) {
    return "stalled_l4_branching";
  }
  if (metrics.some((m) => hasCurrentBasisBest(m))) {
    return "ratchet_promoted";
  }
  if (
    gates.length > 0 &&
    gates.every(
      (g) =>
        g.verdict === "passed" &&
        isCurrentBasisGateObservation(g, currentBasisDigest),
    )
  ) {
    return "gates_verified";
  }
  return "cold_start_ready";
}

function metricBasis(m: MetricNode) {
  return {
    id: m.id,
    metric: m.metric,
    unit: m.unit,
    higher_is_better: m.higher_is_better,
    primary: m.primary,
    ...(m.composition ? { composition: m.composition } : {}),
    prerequisite_gate_ids: m.prerequisite_gate_ids,
    sealed_holdout_ref: m.sealed_holdout_ref,
    ...(m.added_by !== undefined && m.added_by !== "cold_start"
      ? { added_by: m.added_by }
      : {}),
    ...(m.measure_argv ? {measure_argv: m.measure_argv, timeout_seconds: m.timeout_seconds ?? 30} : {}),
    ...leafFiles(m),
  };
}

function gateBasis(g: GateNode) {
  return {id: g.id, check_argv: g.check_argv, timeout_seconds: g.timeout_seconds, threshold: g.threshold,
    sealed_holdout_ref: g.sealed_holdout_ref, external_pack_id: g.external_pack_id,
    ...leafFiles(g)};
}

function acceptanceBasisDigest(fields: {
  goal_id: string;
  gates: readonly GateNode[];
  metrics: readonly MetricNode[];
}): string {
  return canonicalAuthoritySha256({
    schema_version: GOAL_ACCEPTANCE_TREE_SCHEMA,
    goal_id: fields.goal_id,
    gates: fields.gates.map(gateBasis),
    metrics: fields.metrics.map(metricBasis),
  });
}

function treeContentDigest(fields: {
  goal_id: string;
  objective: string;
  gates: readonly GateNode[];
  metrics: readonly MetricNode[];
  workspace_provider: "local_git_worktree" | "explicit_opt_in_sandbox";
  remaining_budget?: AcceptanceTreeBudgetEnvelope | null;
}): string {
  return canonicalAuthoritySha256({
    schema_version: GOAL_ACCEPTANCE_TREE_SCHEMA,
    goal_id: fields.goal_id,
    objective: fields.objective,
    workspace_provider: fields.workspace_provider,
    ...(fields.remaining_budget !== undefined && fields.remaining_budget !== null
      ? { remaining_budget: fields.remaining_budget }
      : {}),
    gates: fields.gates.map(g => ({...gateBasis(g), title: g.title, tier: g.tier, added_by: g.added_by})),
    metrics: fields.metrics.map((m) => ({
      ...metricBasis(m),
      title: m.title,
      runner_strategy: m.runner_strategy,
      ...(m.theoretical_bound !== undefined && m.theoretical_bound !== null
        ? { theoretical_bound: m.theoretical_bound }
        : {}),
    })),
  });
}

function buildAcceptanceTreeState(params: {
  goal_id: string;
  owner_goal_ref: WireExactGoalRef | null;
  revision: number;
  objective: string;
  gates: readonly GateNode[];
  metrics: readonly MetricNode[];
  pending_owner_gate: AcceptanceTreeOwnerGateRequest | null;
  workspace_provider?: "local_git_worktree" | "explicit_opt_in_sandbox";
  remaining_budget?: AcceptanceTreeBudgetEnvelope | null;
}): AcceptanceTreeState {
  const sortedGates = [...params.gates];
  const gateIds = sortedGates.map((g) => g.id);
  treeRequire(
    new Set(gateIds).size === gateIds.length,
    "AcceptanceTree contains duplicate GateNode ids",
  );
  treeRequire(sortedGates.length >= 1 && sortedGates.length <= 64, "AcceptanceTree requires 1..64 GateNodes");

  const sortedMetrics = [...params.metrics];
  const metricIds = sortedMetrics.map((m) => m.id);
  treeRequire(
    new Set(metricIds).size === metricIds.length,
    "AcceptanceTree contains duplicate MetricNode ids",
  );
  treeRequire(sortedMetrics.length <= 16, "AcceptanceTree supports at most 16 MetricNodes");
  componentOrder(sortedMetrics);
  const primaryCount = sortedMetrics.filter((m) => m.primary).length;
  treeRequire(
    sortedMetrics.length === 0 || primaryCount === 1,
    "AcceptanceTree with MetricNodes must designate exactly one primary MetricNode",
  );

  const workspaceProvider = params.workspace_provider ?? "local_git_worktree";
  const currentBasisDigest = acceptanceBasisDigest({
    goal_id: params.goal_id,
    gates: sortedGates,
    metrics: sortedMetrics,
  });
  const basisAlignedGates = sortedGates.map((g) => {
    if (isCurrentBasisGateObservation(g, currentBasisDigest)) {
      return g;
    }
    return {
      ...g,
      verdict: "unverified" as const,
      counterexample_ref: null,
      verified_candidate_ref: null,
      verified_candidate_refs: [],
      verified_basis_digest: null,
      observed_basis_digest: null,
    };
  });
  const capabilityProfile = computeCapabilityProfile(
    basisAlignedGates,
    sortedMetrics,
    params.pending_owner_gate,
    workspaceProvider,
  );
  const milestoneStatus = computeMilestoneStatus(
    basisAlignedGates,
    sortedMetrics,
    params.pending_owner_gate,
    currentBasisDigest,
  );
  const remainingBudget = params.remaining_budget ?? null;
  const digest = treeContentDigest({
    goal_id: params.goal_id,
    objective: params.objective,
    gates: basisAlignedGates,
    metrics: sortedMetrics,
    workspace_provider: workspaceProvider,
    ...(remainingBudget !== null ? { remaining_budget: remainingBudget } : {}),
  });

  return {
    schema_version: GOAL_ACCEPTANCE_TREE_SCHEMA,
    goal_id: params.goal_id,
    owner_goal_ref: params.owner_goal_ref,
    revision: params.revision,
    digest,
    objective: params.objective,
    gates: basisAlignedGates,
    metrics: sortedMetrics,
    capability_profile: capabilityProfile,
    milestone_status: milestoneStatus,
    pending_owner_gate: params.pending_owner_gate,
    ...(remainingBudget !== null ? { remaining_budget: remainingBudget } : {}),
  };
}

/**
 * Builds the deterministic zero-regex cold-start GateNode skeleton.
 * Never scrapes or guesses thresholds/metrics from natural-language objective prose;
 * callers declare quantitative constraints and primary `MetricNode`s structurally
 * via `bootstrap-tree --document` or Turn-0 `evolve-tree`.
 */
function buildColdStartSkeletonGates(
  sealedHoldoutRef: string | null = null,
  defaultOrigin: GateNodeOrigin = "cold_start",
): GateNode[] {
  const gates: GateNode[] = [
    normalizeGateNode(
      {
        id: "gate.correctness_invariants",
        title: "Functional & regression invariants pass without counterexample",
        tier: "default_on",
        check_argv: null,
        timeout_seconds: 30,
        threshold: null,
      },
      defaultOrigin,
    ),
  ];
  if (sealedHoldoutRef !== null) {
    gates.push(
      normalizeGateNode(
        {
          id: "gate.tier2_sealed_holdout",
          title: "Out-of-tree read-only Tier-2 holdout integrity holds",
          tier: "auto_escalated",
          check_argv: null,
          timeout_seconds: 30,
          threshold: null,
          sealed_holdout_ref: sealedHoldoutRef,
        },
        defaultOrigin,
      ),
    );
  }
  return gates;
}

export interface BootstrapAcceptanceTreeInput {
  readonly goal_id: string;
  readonly objective: string;
  readonly owner_goal_ref?: WireExactGoalRef | null;
  readonly gates?: readonly unknown[];
  readonly metrics?: readonly unknown[];
  readonly sealed_holdout_ref?: string | null;
  readonly workspace_provider?: "local_git_worktree" | "explicit_opt_in_sandbox";
  readonly default_origin?: GateNodeOrigin;
}

export function bootstrapAcceptanceTree(
  input: BootstrapAcceptanceTreeInput,
): AcceptanceTreeState {
  const goalId = nodeId(input.goal_id, "goal_id");
  const objective = boundedText(input.objective, "objective", 4096);
  const sealRef = normalizeSealRef(input.sealed_holdout_ref, "sealed_holdout_ref");
  const defaultOrigin: GateNodeOrigin = input.default_origin ?? "cold_start";
  if (input.gates !== undefined) {
    treeRequire(Array.isArray(input.gates), "bootstrap-tree 'gates' must be an array");
  }
  if (input.metrics !== undefined) {
    treeRequire(Array.isArray(input.metrics), "bootstrap-tree 'metrics' must be an array");
  }

  const gates =
    input.gates && input.gates.length > 0
      ? input.gates.map((g) => normalizeGateNode(g, defaultOrigin))
      : buildColdStartSkeletonGates(sealRef, defaultOrigin);
  const knownGateIds = new Set(gates.map((g) => g.id));

  const rawMetrics = input.metrics ?? [];
  const metrics = rawMetrics.map((m, idx) => {
    const mObj = treeObject(m, "MetricNode");
    return normalizeMetricNode(
      {
        ...mObj,
        primary: mObj.primary !== undefined ? mObj.primary : idx === 0,
        prerequisite_gate_ids: mObj.prerequisite_gate_ids ?? [...knownGateIds],
        sealed_holdout_ref: mObj.sealed_holdout_ref ?? sealRef,
      },
      knownGateIds,
      defaultOrigin,
    );
  });

  return buildAcceptanceTreeState({
    goal_id: goalId,
    owner_goal_ref: input.owner_goal_ref ?? null,
    revision: 1,
    objective,
    gates,
    metrics,
    pending_owner_gate: null,
    workspace_provider: input.workspace_provider ?? "local_git_worktree",
  });
}

function evaluateGateThresholdValue(
  threshold: GateThreshold,
  observedValue: number,
): boolean {
  switch (threshold.operator) {
    case "<":
      return observedValue < threshold.value;
    case "<=":
      return observedValue <= threshold.value;
    case ">":
      return observedValue > threshold.value;
    case ">=":
      return observedValue >= threshold.value;
    case "==":
      return Object.is(observedValue, threshold.value);
  }
}

function isThresholdTightening(
  previous: GateThreshold | null,
  next: GateThreshold | null,
): boolean {
  if (previous === null) return true;
  if (next === null) return false;
  if (previous.unit !== next.unit) return false;
  if (next.operator === "==") {
    return evaluateGateThresholdValue(previous, next.value);
  }
  if (previous.operator === "<=") {
    if (next.operator === "<=" || next.operator === "<") {
      return next.value <= previous.value;
    }
    return false;
  }
  if (previous.operator === "<") {
    if (next.operator === "<") return next.value <= previous.value;
    if (next.operator === "<=") return next.value < previous.value;
    return false;
  }
  if (previous.operator === ">=") {
    if (next.operator === ">=" || next.operator === ">") {
      return next.value >= previous.value;
    }
    return false;
  }
  if (previous.operator === ">") {
    if (next.operator === ">") return next.value >= previous.value;
    if (next.operator === ">=") return next.value > previous.value;
    return false;
  }
  return false;
}

function isMetricImprovement(
  higherIsBetter: boolean,
  candidateValue: number,
  bestValue: number | null,
): boolean {
  if (bestValue === null) return true;
  return higherIsBetter ? candidateValue > bestValue : candidateValue < bestValue;
}

export interface AcceptanceTreeEvolutionPatch {
  readonly append_gates?: readonly unknown[];
  readonly update_gates?: readonly unknown[];
  readonly remove_gate_ids?: readonly string[];
  readonly upsert_metrics?: readonly unknown[];
  readonly remove_metric_ids?: readonly string[];
  readonly sealed_holdout_ref?: string | null;
  readonly reason?: string;
  readonly requested_at?: string;
}

export type AcceptanceTreeEvolutionOutcome =
  | {
      readonly status: "applied";
      readonly tree: AcceptanceTreeState;
      readonly violations: readonly [];
    }
  | {
      readonly status: "owner_gate_required";
      readonly reason_code: "acceptance_tree_relaxation_requires_owner_gate";
      readonly violations: readonly AcceptanceTreeRelaxationViolation[];
      readonly tree: AcceptanceTreeState;
    };

const ALLOWED_EVOLUTION_PATCH_KEYS = new Set([
  "append_gates",
  "update_gates",
  "remove_gate_ids",
  "upsert_metrics",
  "remove_metric_ids",
  "sealed_holdout_ref",
  "reason",
  "requested_at",
]);

function isTreeCompletelyUnmeasured(tree: AcceptanceTreeState): boolean {
  return tree.metrics.every(
    (m) =>
      m.history.length === 0 &&
      m.ratchet.best_value === null &&
      m.ratchet.baseline_value === null &&
      (m.ratchet.historical_best_value ?? null) === null &&
      (m.superseded_revisions?.length ?? 0) === 0,
  );
}

/**
 * Enforces the Asymmetric Autonomous Evolution Law:
 * - Rightward monotonic tightening (including Turn-0 draft `MetricNode`
 *   finalization when zero baselines/readings exist and the metric was not
 *   pinned by the Owner) commits automatically for any registered Agent.
 * - Leftward relaxation / Owner-pinned or post-measurement primary metric
 *   redefinition / holdout unsealing is deterministically intercepted when
 *   `actorAgentId !== null` and recorded as `pending_owner_gate` on the tree.
 */
export function evolveAcceptanceTree(
  current: AcceptanceTreeState,
  patchRaw: AcceptanceTreeEvolutionPatch,
  actorAgentId: string | null,
): AcceptanceTreeEvolutionOutcome {
  const patch = treeObject(patchRaw, "evolve-tree document");
  for (const key of Object.keys(patch)) {
    treeRequire(
      ALLOWED_EVOLUTION_PATCH_KEYS.has(key),
      "evolve-tree document contains an unsupported top-level field; allowed fields: append_gates, update_gates, remove_gate_ids, upsert_metrics, remove_metric_ids, sealed_holdout_ref, reason, requested_at",
    );
  }
  for (const arrayField of [
    "append_gates",
    "update_gates",
    "remove_gate_ids",
    "upsert_metrics",
    "remove_metric_ids",
  ] as const) {
    if (patch[arrayField] !== undefined) {
      treeRequire(
        Array.isArray(patch[arrayField]),
        `evolve-tree '${arrayField}' must be an array`,
      );
    }
  }
  const isOwner = actorAgentId === null;
  const origin: GateNodeOrigin = isOwner ? "owner" : "agent_tightening";
  const treeUnmeasured = isTreeCompletelyUnmeasured(current);
  const isUnpinnedTurnZeroDraftMetric = (m: MetricNode): boolean =>
    treeUnmeasured && !m.validation_files?.length && (m.added_by ?? "cold_start") !== "owner";
  const violations: AcceptanceTreeRelaxationViolation[] = [];

  const gateMap = new Map<string, GateNode>(current.gates.map((g) => [g.id, g]));

  const removeGateIds = Array.isArray(patch.remove_gate_ids)
    ? patch.remove_gate_ids.map((gid) => nodeId(gid, "remove_gate_id"))
    : [];
  for (const gid of removeGateIds) {
    if (gateMap.has(gid)) {
      violations.push({
        code: "gate_deleted",
        subject: gid,
        detail: `Deleting existing GateNode '${gid}' relaxes acceptance coverage and requires an Owner Gate.`,
      });
      gateMap.delete(gid);
    }
  }

  const appendGates = Array.isArray(patch.append_gates) ? patch.append_gates : [];
  for (const rawGate of appendGates) {
    const normalizedGate = normalizeGateNode(rawGate, origin);
    const gate: GateNode = {
      ...normalizedGate,
      verdict: "unverified",
      counterexample_ref: null,
      verified_candidate_ref: null,
      verified_candidate_refs: [],
      verified_basis_digest: null,
      observed_basis_digest: null,
    };
    treeRequire(
      !gateMap.has(gate.id),
      "append_gates cannot overwrite an existing GateNode id; use update_gates",
    );
    gateMap.set(gate.id, gate);
  }

  const updateGates = Array.isArray(patch.update_gates) ? patch.update_gates : [];
  for (const rawUpdate of updateGates) {
    const incoming = treeObject(rawUpdate, "GateNode update");
    const gid = nodeId(incoming.id, "GateNode id");
    const existing = gateMap.get(gid);
    treeRequire(existing !== undefined, "update_gates references an unknown GateNode id");
    const mergedRaw = normalizeGateNode(
      {
        ...existing,
        ...incoming,
        verdict: existing.verdict,
        added_by: existing.added_by,
      },
      origin,
    );
    const pinsChanged = canonicalAuthoritySha256(leafFiles(existing)) !==
      canonicalAuthoritySha256(leafFiles(mergedRaw));
    const contractChanged = pinsChanged ||
      canonicalAuthoritySha256(existing.threshold) !==
        canonicalAuthoritySha256(mergedRaw.threshold) ||
      canonicalAuthoritySha256(existing.check_argv) !==
        canonicalAuthoritySha256(mergedRaw.check_argv) ||
      existing.sealed_holdout_ref !== mergedRaw.sealed_holdout_ref ||
      existing.external_pack_id !== mergedRaw.external_pack_id;
      const merged: GateNode = contractChanged
      ? {
          ...mergedRaw,
          verdict: "unverified",
          counterexample_ref: null,
          verified_candidate_ref: null,
          verified_candidate_refs: [],
          verified_basis_digest: null,
          observed_basis_digest: null,
        }
      : mergedRaw;
    if (!isThresholdTightening(existing.threshold, merged.threshold)) {
      violations.push({
        code: "gate_threshold_relaxed",
        subject: gid,
        detail: `GateNode '${gid}' threshold changed in a non-tightening direction.`,
      });
    }
    // Either deadline change rebases measurements. Extending it may turn a timeout into a pass.
    const rewritten = existing.check_argv !== null &&
      canonicalAuthoritySha256(existing.check_argv) !== canonicalAuthoritySha256(merged.check_argv);
    if (pinsChanged || rewritten || existing.timeout_seconds !== merged.timeout_seconds) {
      violations.push({
        code: "gate_check_rewritten",
        subject: gid,
        detail: `Changing check_argv, declared files or timeout_seconds on GateNode '${gid}' requires an Owner Gate.`,
      });
    }
    if (
      existing.sealed_holdout_ref !== null &&
      merged.sealed_holdout_ref !== existing.sealed_holdout_ref
    ) {
      violations.push({
        code: "holdout_seal_broken",
        subject: gid,
        detail: `Unsealing or replacing frozen holdout '${existing.sealed_holdout_ref}' on GateNode '${gid}' requires an Owner Gate.`,
      });
    }
    if (
      existing.external_pack_id !== null &&
      merged.external_pack_id !== existing.external_pack_id
    ) {
      violations.push({
        code: "holdout_seal_broken",
        subject: gid,
        detail: `Unbinding or replacing external private VerifyTree pack '${existing.external_pack_id}' on GateNode '${gid}' requires an Owner Gate.`,
      });
    }
    gateMap.set(gid, merged);
  }

  // Optional tree-level Turn-0 holdout seal attachment
  if (patch.sealed_holdout_ref !== undefined) {
    const nextSeal = normalizeSealRef(patch.sealed_holdout_ref, "sealed_holdout_ref");
    for (const [gid, g] of gateMap) {
      if (g.sealed_holdout_ref !== null && nextSeal !== g.sealed_holdout_ref) {
        violations.push({
          code: "holdout_seal_broken",
          subject: gid,
          detail: `Unsealing or replacing frozen holdout on GateNode '${gid}' requires an Owner Gate.`,
        });
      }
    }
    if (nextSeal !== null && ! [...gateMap.values()].some((g) => g.sealed_holdout_ref === nextSeal)) {
      const sealGateId = "gate.tier2_sealed_holdout";
      const existingSealGate = gateMap.get(sealGateId);
      if (!existingSealGate) {
        gateMap.set(sealGateId, {
          id: sealGateId,
          kind: "gate",
          title: "Out-of-tree read-only Tier-2 holdout integrity holds",
          tier: "auto_escalated",
          check_argv: null,
          timeout_seconds: 30,
          threshold: null,
          verdict: "unverified",
          counterexample_ref: null,
          sealed_holdout_ref: nextSeal,
          external_pack_id: null,
          added_by: origin,
          verified_candidate_ref: null,
          verified_basis_digest: null,
        });
      } else if (existingSealGate.sealed_holdout_ref === null) {
        gateMap.set(sealGateId, {
          ...existingSealGate,
          tier: "auto_escalated",
          verdict: "unverified",
          counterexample_ref: null,
          sealed_holdout_ref: nextSeal,
          verified_candidate_ref: null,
          verified_basis_digest: null,
        });
      }
    }
  }

  const nextGates = [...gateMap.values()];
  const knownGateIds = new Set(nextGates.map((g) => g.id));
  const newAppendedGateIds = appendGates.map((g) =>
    nodeId(canonicalAuthorityObject(g, "GateNode").id, "GateNode id"),
  );

  // Automatically propagate newly appended counterexample GateNodes into existing MetricNode prerequisites (M1)!
  const metricMap = new Map<string, MetricNode>(
    current.metrics.map((m) => {
      const survivingPrereqs = m.prerequisite_gate_ids.filter((id) =>
        knownGateIds.has(id),
      );
      const expandedPrereqs = [
        ...new Set([...survivingPrereqs, ...newAppendedGateIds]),
      ].sort(authorityUnicodeCompare);
      return [
        m.id,
        {
          ...m,
          prerequisite_gate_ids: expandedPrereqs,
          sealed_holdout_ref:
            patch.sealed_holdout_ref !== undefined && m.sealed_holdout_ref === null
              ? normalizeSealRef(patch.sealed_holdout_ref, "sealed_holdout_ref")
              : m.sealed_holdout_ref,
        },
      ];
    }),
  );

  const removeMetricIds = Array.isArray(patch.remove_metric_ids)
    ? patch.remove_metric_ids.map((mid) => nodeId(mid, "remove_metric_id"))
    : [];
  for (const mid of removeMetricIds) {
    const existing = metricMap.get(mid);
    if (existing) {
      if (!isUnpinnedTurnZeroDraftMetric(existing)) {
        violations.push({
          code: "primary_metric_redefined",
          subject: mid,
          detail: `Removing MetricNode '${mid}' alters the Goal's optimization yardstick and requires an Owner Gate.`,
        });
      }
      metricMap.delete(mid);
    }
  }

  const upsertMetrics = Array.isArray(patch.upsert_metrics) ? patch.upsert_metrics : [];
  for (const rawMetric of upsertMetrics) {
    const incomingObj = treeObject(rawMetric, "MetricNode upsert");
    const mid = nodeId(incomingObj.id, "MetricNode id");
    const existing = metricMap.get(mid);
    if (!existing) {
      const normalized = normalizeMetricNode(
        {
          ...incomingObj,
          added_by: origin,
          primary:
            incomingObj.primary !== undefined
              ? incomingObj.primary
              : metricMap.size === 0,
        },
        knownGateIds,
        origin,
      );
      const displacedPrimary = [...metricMap.values()].filter((m) => m.primary);
      if (normalized.primary && displacedPrimary.length > 0) {
        if (displacedPrimary.some((m) => !isUnpinnedTurnZeroDraftMetric(m))) {
          violations.push({
            code: "primary_metric_redefined",
            subject: mid,
            detail: `Replacing the existing primary MetricNode with '${mid}' requires an Owner Gate.`,
          });
        }
        for (const [otherId, other] of metricMap) {
          if (other.primary) metricMap.set(otherId, { ...other, primary: false });
        }
      }
      metricMap.set(mid, normalized);
    } else {
      const preservedOrigin: GateNodeOrigin = isOwner
        ? "owner"
        : existing.added_by === "owner"
          ? "owner"
          : (existing.added_by ?? "cold_start");
      const probeMerged = normalizeMetricNode(
        {
          ...existing,
          ...incomingObj,
          added_by: preservedOrigin,
          history: existing.history,
          ratchet: incomingObj.ratchet ?? existing.ratchet,
          ...(existing.superseded_revisions !== undefined
            ? { superseded_revisions: existing.superseded_revisions }
            : {}),
        },
        knownGateIds,
        preservedOrigin,
      );
      const pinsChanged = canonicalAuthoritySha256(leafFiles(existing)) !==
        canonicalAuthoritySha256(leafFiles(probeMerged));
      const definitionChanged =
        pinsChanged ||
        JSON.stringify(probeMerged.composition) !== JSON.stringify(existing.composition) ||
        probeMerged.metric !== existing.metric ||
        probeMerged.unit !== existing.unit ||
        probeMerged.higher_is_better !== existing.higher_is_better;
      const priorHadMeasurements =
        existing.history.length > 0 ||
        existing.ratchet.best_value !== null ||
        existing.ratchet.baseline_value !== null;
      const nextSupersededRevisions: SupersededMetricRevision[] = [
        ...(existing.superseded_revisions ?? []),
        ...(definitionChanged && priorHadMeasurements
          ? [
              {
                revision: current.revision,
                title: existing.title,
                metric: existing.metric,
                ...(existing.composition ? { composition: existing.composition } : {}),
                unit: existing.unit,
                higher_is_better: existing.higher_is_better,
                ...(existing.theoretical_bound !== undefined &&
                existing.theoretical_bound !== null
                  ? { theoretical_bound: existing.theoretical_bound }
                  : {}),
                ratchet: existing.ratchet,
                history: existing.history,
              },
            ]
          : []),
      ].slice(-16);
      const merged = definitionChanged
        ? normalizeMetricNode(
            {
              ...existing,
              ...incomingObj,
              added_by: isOwner ? "owner" : preservedOrigin,
              runner_strategy:
                incomingObj.runner_strategy ??
                (priorHadMeasurements ? "single_shot" : existing.runner_strategy),
              history: [],
              ratchet: incomingObj.ratchet ?? null,
              superseded_revisions: nextSupersededRevisions,
            },
            knownGateIds,
            isOwner ? "owner" : preservedOrigin,
          )
        : probeMerged;
      if (
        (definitionChanged || merged.primary !== existing.primary) &&
        !isUnpinnedTurnZeroDraftMetric(existing)
      ) {
        violations.push({
          code: "primary_metric_redefined",
          subject: mid,
          detail: `Redefining metric formula, files, unit, direction, or primary status on '${mid}' requires an Owner Gate.`,
        });
      }
      if (
        (!definitionChanged || isUnpinnedTurnZeroDraftMetric(existing)) &&
        existing.theoretical_bound !== undefined &&
        existing.theoretical_bound !== null &&
        (merged.theoretical_bound ?? null) !== existing.theoretical_bound
      ) {
        violations.push({
          code: "primary_metric_redefined",
          subject: mid,
          detail: `Modifying or clearing declared theoretical_bound on MetricNode '${mid}' alters plateau gap calibration and requires an Owner Gate.`,
        });
      }
      if (
        (!definitionChanged || isUnpinnedTurnZeroDraftMetric(existing)) &&
        existing.measure_argv != null &&
        (pinsChanged || existing.timeout_seconds !== merged.timeout_seconds ||
          canonicalAuthoritySha256(existing.measure_argv) !==
            canonicalAuthoritySha256(merged.measure_argv ?? null))
      ) {
        violations.push({
          code: "metric_measure_rewritten",
          subject: mid,
          detail: `Changing measure_argv, declared files or timeout_seconds on MetricNode '${mid}' requires an Owner Gate.`,
        });
      }
      if (
        existing.prerequisite_gate_ids.some(
          (gid) => knownGateIds.has(gid) && !merged.prerequisite_gate_ids.includes(gid),
        )
      ) {
        violations.push({
          code: "metric_prerequisite_dropped",
          subject: mid,
          detail: `Dropping prerequisite GateNode from MetricNode '${mid}' weakens M1 protection and requires an Owner Gate.`,
        });
      }
      if (
        (!definitionChanged || isUnpinnedTurnZeroDraftMetric(existing)) &&
        existing.runner_strategy === "paired_abba" &&
        merged.runner_strategy === "single_shot"
      ) {
        violations.push({
          code: "runner_strategy_downgraded",
          subject: mid,
          detail: `Downgrading anti-noise 'paired_abba' runner on '${mid}' to 'single_shot' requires an Owner Gate.`,
        });
      }
      if (
        existing.sealed_holdout_ref !== null &&
        merged.sealed_holdout_ref !== existing.sealed_holdout_ref
      ) {
        violations.push({
          code: "holdout_seal_broken",
          subject: mid,
          detail: `Unsealing or replacing frozen holdout '${existing.sealed_holdout_ref}' on MetricNode '${mid}' requires an Owner Gate.`,
        });
      }
      if (
        !definitionChanged &&
        existing.ratchet.best_value !== null &&
        (merged.ratchet.best_value === null ||
          (!Object.is(merged.ratchet.best_value, existing.ratchet.best_value) &&
            !isMetricImprovement(
              existing.higher_is_better,
              merged.ratchet.best_value,
              existing.ratchet.best_value,
            )))
      ) {
        violations.push({
          code: "metric_ratchet_lowered",
          subject: mid,
          detail: `Lowering or resetting the verified ratchet best_value on '${mid}' requires an Owner Gate.`,
        });
      }
      metricMap.set(mid, merged);
    }
  }

  if (violations.length > 0 && !isOwner) {
    const requestedAt =
      typeof patch.requested_at === "string" && patch.requested_at.trim()
        ? boundedText(patch.requested_at, "requested_at", 64)
        : new Date().toISOString();
    const reason =
      typeof patch.reason === "string" && patch.reason.trim()
        ? boundedText(patch.reason, "reason", 512)
        : "Agent requested AcceptanceTree relaxation or primary metric redefinition.";
    const sanitizedPatch = Object.fromEntries(
      Object.entries(patch).filter(
        ([k]) =>
          [
            "append_gates",
            "update_gates",
            "remove_gate_ids",
            "upsert_metrics",
            "remove_metric_ids",
            "sealed_holdout_ref",
          ].includes(k),
      ),
    );
    const gateRequest: AcceptanceTreeOwnerGateRequest = {
      gate_id: `owner_gate_${canonicalAuthoritySha256({
        revision: current.revision,
        actor: actorAgentId,
        patch: sanitizedPatch,
      }).slice(0, 16)}`,
      requested_by_agent_id: boundedText(actorAgentId, "actor_agent_id", 128),
      requested_at: requestedAt,
      reason,
      violations,
      proposed_patch: sanitizedPatch,
    };
    const heldTree = buildAcceptanceTreeState({
      goal_id: current.goal_id,
      owner_goal_ref: current.owner_goal_ref,
      revision: current.revision + 1,
      objective: current.objective,
      gates: current.gates,
      metrics: current.metrics,
      pending_owner_gate: gateRequest,
      workspace_provider: current.capability_profile.workspace_provider,
      remaining_budget: current.remaining_budget ?? null,
    });
    return {
      status: "owner_gate_required",
      reason_code: "acceptance_tree_relaxation_requires_owner_gate",
      violations,
      tree: heldTree,
    };
  }

  const priorBasisDigest = acceptanceBasisDigest({
    goal_id: current.goal_id,
    gates: current.gates,
    metrics: current.metrics,
  });
  const candidateMetrics = [...metricMap.values()];
  const nextBasisDigest = acceptanceBasisDigest({
    goal_id: current.goal_id,
    gates: nextGates,
    metrics: candidateMetrics,
  });
  const rebasedGates =
    nextBasisDigest !== priorBasisDigest
      ? nextGates.map((g) => {
          const activeGateBasis =
            g.observed_basis_digest ?? g.verified_basis_digest ?? priorBasisDigest;
          if (activeGateBasis === nextBasisDigest) {
            return g;
          }
          return {
            ...g,
            verdict: "unverified" as const,
            counterexample_ref: null,
            verified_candidate_ref: null,
            verified_candidate_refs: [],
            verified_basis_digest: null,
            observed_basis_digest: null,
          };
        })
      : nextGates;

  const rebasedMetrics =
    nextBasisDigest !== priorBasisDigest
      ? candidateMetrics.map((m) => {
          const activeBest = m.ratchet.best_value;
          const activeBestBasis = m.ratchet.best_basis_digest ?? priorBasisDigest;
          if (activeBestBasis === nextBasisDigest) {
            return m;
          }
          if (activeBest === null) {
            return m.ratchet.best_basis_digest != null
              ? { ...m, ratchet: { ...m.ratchet, best_basis_digest: nextBasisDigest } }
              : m;
          }
          return {
            ...m,
            ratchet: {
              baseline_value: null,
              best_value: null,
              best_candidate_ref: null,
              best_turn_index: null,
              best_basis_digest: nextBasisDigest,
              window_start_best_value: null,
              consecutive_stall_count: 0,
              l4_counterfactual_escalated: false,
              historical_best_value: activeBest,
              historical_best_candidate_ref: m.ratchet.best_candidate_ref,
              historical_best_turn_index: m.ratchet.best_turn_index,
              historical_best_basis_digest: activeBestBasis,
            },
          };
        })
      : candidateMetrics;

  const nextTree = buildAcceptanceTreeState({
    goal_id: current.goal_id,
    owner_goal_ref: current.owner_goal_ref,
    revision: current.revision + 1,
    objective: current.objective,
    gates: rebasedGates,
    metrics: rebasedMetrics,
    pending_owner_gate: isOwner ? null : current.pending_owner_gate,
    workspace_provider: current.capability_profile.workspace_provider,
    remaining_budget: current.remaining_budget ?? null,
  });

  return {
    status: "applied",
    tree: nextTree,
    violations: [],
  };
}

export function resolveAcceptanceTreeOwnerGate(
  current: AcceptanceTreeState,
  decision: "approve" | "reject",
): AcceptanceTreeState {
  treeRequire(
    current.pending_owner_gate !== null,
    "No pending AcceptanceTree Owner Gate to resolve",
  );
  if (decision === "reject") {
    return buildAcceptanceTreeState({
      goal_id: current.goal_id,
      owner_goal_ref: current.owner_goal_ref,
      revision: current.revision + 1,
      objective: current.objective,
      gates: current.gates,
      metrics: current.metrics,
      pending_owner_gate: null,
      workspace_provider: current.capability_profile.workspace_provider,
      remaining_budget: current.remaining_budget ?? null,
    });
  }
  const applied = evolveAcceptanceTree(
    { ...current, pending_owner_gate: null },
    current.pending_owner_gate.proposed_patch as AcceptanceTreeEvolutionPatch,
    null,
  );
  treeRequire(applied.status === "applied", "Owner approval failed to apply proposed patch");
  return applied.tree;
}

export interface GateEvaluationInput {
  readonly snapshot_sha256?: string;
  readonly gate_id: string;
  readonly passed: boolean;
  readonly observed_value?: number | null;
  readonly counterexample_ref?: string | null;
}

function gateResultPassed(gate: GateNode, passed: boolean, value: unknown): boolean {
  if (gate.threshold === null || value == null) return passed;
  treeRequire(typeof value === "number" && Number.isFinite(value),
    "GateEvaluationInput observed_value must be finite");
  return passed && evaluateGateThresholdValue(gate.threshold, value);
}

/** Suppress only redundant automatic diagnostics. A fresh gate failure is
 * required even if the previous tree already recommended repair. Pack verdicts
 * arrive after local execution and can supersede a local result. */
export function repeatedBlockedMetrics(
  tree: AcceptanceTreeState, candidate: string, results: readonly (GateEvaluationInput & {candidate_ref: string})[],
): Set<string> {
  const blocked = new Set<string>();
  if (tree.milestone_status !== "blocked_m1_prerequisite") return blocked;
  const basis = acceptanceBasisDigest(tree);
  const repeated = new Set<string>();
  for (const gate of tree.gates) {
    if (gate.external_pack_id || gate.verdict !== "failed" || gate.observed_basis_digest !== basis) continue;
    const result = results.find(row => row.gate_id === gate.id && row.candidate_ref === candidate);
    if (result && !gateResultPassed(gate, result.passed, result.observed_value) &&
        (result.counterexample_ref ?? `counterexample:${gate.id}`) === gate.counterexample_ref) {
      repeated.add(gate.id);
    }
  }
  for (const metric of tree.metrics) {
    const last = metric.history.at(-1);
    if (last?.status === "diagnostic_only" && last.candidate_ref === candidate && last.basis_digest === basis &&
        last.failing_gate_ids.some(id => repeated.has(id) && metric.prerequisite_gate_ids.includes(id))) {
      blocked.add(metric.id);
    }
  }
  return blocked;
}

export interface MetricEvaluationInput {
  readonly snapshot_sha256?: string;
  readonly metric_id: string;
  /** Omit for a derived arithmetic parent. */
  readonly value?: number;
  readonly candidate_ref: string;
  readonly turn_index?: number;
  readonly relative_variance?: number | null;
  readonly runner_strategy?: MetricRunnerStrategy;
  readonly token_cost?: number | null;
  readonly recorded_at?: string;
}

export interface AcceptanceTreeEvaluationInput {
  readonly candidate_ref?: string;
  readonly gate_results?: readonly (GateEvaluationInput & { readonly candidate_ref?: string })[];
  readonly external_attestations?: readonly unknown[];
  readonly metric_readings?: readonly MetricEvaluationInput[];
  readonly remaining_budget?: AcceptanceTreeBudgetEnvelope | null;
  readonly recorded_at?: string;
}

const LOCAL_PATH_LEAK_PATTERN = /(\/Users\/|\/home\/|\/tmp\/|file:\/\/|[A-Za-z]:\\)/;

/**
 * Cryptographically validates a public-safe `held_out_verify_tree_attestation_v0`
 * receipt emitted by private `loopx-verify-trees/scripts/run_verify_tree_pack.py`.
 * Refuses dry-run (`verified_only: true`) receipts, undeclared keys, private local
 * paths, and SHA-256 attestation digest mismatches.
 */
export function verifyHeldOutVerifyTreeAttestation(
  rawValue: unknown,
): HeldOutVerifyTreeAttestationReceipt {
  const raw = canonicalAuthorityObject(
    rawValue,
    "held_out_verify_tree_attestation_v0 receipt",
  );
  treeRequire(
    !LOCAL_PATH_LEAK_PATTERN.test(JSON.stringify(raw)),
    "External VerifyTree attestation receipt must not contain private local paths",
  );
  treeRequire(
    raw.verified_only !== true,
    "verify-only dry-run attestation cannot satisfy live AcceptanceTree gate evaluation",
  );
  const expectedKeys = [
    "attestation_sha256",
    "candidate_core_sha",
    "exit_code",
    "failed_count",
    "generated_at",
    "manifest_sha256",
    "pack_id",
    "passed_count",
    "pinned_tree_sha",
    "schema_version",
    "skipped_count",
    "tier",
  ];
  const actualKeys = Object.keys(raw).sort();
  treeRequire(
    actualKeys.length === expectedKeys.length &&
      actualKeys.every((k, idx) => k === expectedKeys[idx]),
    "External VerifyTree attestation receipt contains missing or undeclared fields",
  );
  treeRequire(
    raw.schema_version === HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA,
    "Unsupported external VerifyTree attestation schema_version",
  );
  const packId = nodeId(raw.pack_id, "attestation pack_id");
  const tier = boundedText(raw.tier, "attestation tier", 64);
  treeRequire(
    ["L2_private_deep", "L3_held_out", "L3_private_eval"].includes(tier),
    "Unsupported external VerifyTree attestation tier",
  );
  for (const hex40 of ["candidate_core_sha", "pinned_tree_sha"] as const) {
    treeRequire(
      typeof raw[hex40] === "string" && /^[0-9a-f]{40}$/.test(raw[hex40]),
      `attestation ${hex40} must be 40-char lowercase hex`,
    );
  }
  for (const hex64 of ["manifest_sha256", "attestation_sha256"] as const) {
    treeRequire(
      typeof raw[hex64] === "string" && BARE_SHA256_PATTERN.test(raw[hex64]) && raw[hex64] === raw[hex64].toLowerCase(),
      `attestation ${hex64} must be 64-char lowercase hex`,
    );
  }
  for (const countKey of ["passed_count", "failed_count", "skipped_count", "exit_code"] as const) {
    treeRequire(
      typeof raw[countKey] === "number" &&
        Number.isSafeInteger(raw[countKey]) &&
        raw[countKey] >= 0,
      `attestation ${countKey} must be a non-negative integer`,
    );
  }
  const generatedAt = boundedText(raw.generated_at, "attestation generated_at", 64);
  treeRequire(
    Number.isFinite(Date.parse(generatedAt)),
    "attestation generated_at must be valid ISO-8601",
  );

  // Recompute exact canonical SHA-256 over sorted payload without attestation_sha256
  const unsignedEntries = expectedKeys
    .filter((k) => k !== "attestation_sha256")
    .map((k) => `${JSON.stringify(k)}:${JSON.stringify(raw[k])}`);
  const canonicalJson = `{${unsignedEntries.join(",")}}`;
  const expectedAttestationSha = canonicalAuthoritySha256(
    JSON.parse(canonicalJson) as JsonObject,
  );
  treeRequire(
    expectedAttestationSha === raw.attestation_sha256,
    "External VerifyTree attestation_sha256 digest mismatch",
  );

  return {
    schema_version: HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA,
    pack_id: packId,
    tier,
    candidate_core_sha: String(raw.candidate_core_sha),
    pinned_tree_sha: String(raw.pinned_tree_sha),
    manifest_sha256: String(raw.manifest_sha256),
    passed_count: Number(raw.passed_count),
    failed_count: Number(raw.failed_count),
    skipped_count: Number(raw.skipped_count),
    exit_code: Number(raw.exit_code),
    generated_at: generatedAt,
    attestation_sha256: String(raw.attestation_sha256),
  };
}

function toSafeOpaqueMethodologyRef(rawRef: string, prefix = "cand"): string {
  const trimmed = rawRef.trim();
  if (
    trimmed.length > 0 &&
    trimmed.length <= 120 &&
    isExploreEvidenceRef(trimmed) &&
    !trimmed.toLowerCase().startsWith("file:") &&
    !trimmed.split("/").includes("..")
  ) {
    return trimmed;
  }
  return `${prefix}:${canonicalAuthoritySha256({ ref: trimmed }).slice(0, 24)}`;
}

function medianNumbers(values: readonly number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1
    ? sorted[mid]!
    : (sorted[mid - 1]! + sorted[mid]!) / 2;
}

/** Deferred trajectory-plateau operator (`../capabilities/trajectory_plateau.ts`).
 *
 * Placement rationale (measurement-contract routing): the plateau operator
 * transitively loads the Explore measurement stack (`explore_measurements.ts`
 * via `trajectory_plateau.ts` and `yardstick_fidelity.ts`), while this module
 * sits on the Effect-runtime cold-start path (`effect_program.ts` ->
 * `interaction_contract.ts` -> `acceptance_contract.ts` -> here). A static
 * import therefore pulled the Explore measurement stack into every ordinary
 * turn. The operator is advisory-only and runs exclusively where L4 stall
 * detection consumes it (`evaluateMetricPlateauForBasis`, reached from
 * metric-trajectory evaluation and stalled-guidance projection), so the load
 * owner is that consumption site. ESM has no synchronous dynamic import and
 * both consumers are synchronous, so the module resolves there on first use
 * via require(esm) (Node >= 22.12, type-stripped `.ts`; CI runs Node 24) and
 * memoizes. `import type` keeps the plateau result type erased at runtime.
 */
type TrajectoryPlateauOperatorModule = typeof import("../capabilities/trajectory_plateau.ts");

const requireTrajectoryPlateauOperator = createRequire(import.meta.url);

let trajectoryPlateauOperator: TrajectoryPlateauOperatorModule | null = null;

function trajectoryPlateauOperatorModule(): TrajectoryPlateauOperatorModule {
  trajectoryPlateauOperator ??= requireTrajectoryPlateauOperator(
    "../capabilities/trajectory_plateau.ts",
  ) as TrajectoryPlateauOperatorModule;
  return trajectoryPlateauOperator;
}

function evaluateMetricPlateauForBasis(params: {
  readonly goalId: string;
  readonly basisDigest: string;
  readonly metric: MetricNode;
  readonly qualifiedPoints: readonly MetricTrajectoryPoint[];
}): {
  readonly plateau: TrajectoryPlateauEvaluation;
  readonly opaqueToRawCandidateRef: ReadonlyMap<string, string>;
} {
  const { goalId, basisDigest, metric, qualifiedPoints } = params;
  const nodeKey = toSafeOpaqueMethodologyRef(metric.id, "metric");
  const authoritative = {
    metric: metric.metric,
    unit: metric.unit || "unit",
    higher_is_better: metric.higher_is_better,
    comparison_scope: toSafeOpaqueMethodologyRef(goalId, "goal"),
    input_revision: basisDigest,
    evaluation_ref: `metric:${nodeKey}`,
  };
  const opaqueToRawCandidateRef = new Map<string, string>();
  const tokenCostsByCandidate: Record<string, number> = {};
  const findings: JsonObject[] = qualifiedPoints.map((pt, idx) => {
    const candKey = toSafeOpaqueMethodologyRef(pt.candidate_ref, "cand");
    opaqueToRawCandidateRef.set(candKey, pt.candidate_ref);
    if (pt.token_cost !== undefined && pt.token_cost !== null && pt.token_cost > 0) {
      tokenCostsByCandidate[candKey] = (tokenCostsByCandidate[candKey] ?? 0) + pt.token_cost;
    }
    return {
      finding_id: `pt-${String(idx)}`,
      node_id: nodeKey,
      status: "confirmed",
      recorded_order: idx,
      measurements: [
        {
          ...authoritative,
          candidate_ref: candKey,
          evidence_ref: `ev:${String(idx)}`,
          value: pt.value,
        },
      ],
    };
  });

  // Derive empirical noise floor from paired_abba / probe relative_variance when present.
  const strategyPoints = qualifiedPoints.filter(
    (pt) => pt.runner_strategy === metric.runner_strategy,
  );
  const varianceCarrierPool = strategyPoints.length > 0 ? strategyPoints : qualifiedPoints;
  const latestPt = qualifiedPoints.at(-1);
  let unitSigma: number | null = null;
  if (latestPt && latestPt.relative_variance !== null) {
    const mag = Math.abs(latestPt.value);
    unitSigma = mag > 0 ? latestPt.relative_variance * mag : null;
  } else {
    const reportedSigmas = varianceCarrierPool
      .filter((pt) => pt.relative_variance !== null && Math.abs(pt.value) > 0)
      .map((pt) => (pt.relative_variance ?? 0) * Math.abs(pt.value));
    if (reportedSigmas.length > 0) {
      unitSigma = medianNumbers(reportedSigmas);
    }
  }
  let calibrationRepeats: number[] | undefined;
  if (unitSigma !== null && unitSigma > 0 && latestPt) {
    const sameCandCount = varianceCarrierPool.filter(
      (pt) => pt.candidate_ref === latestPt.candidate_ref,
    ).length;
    const effectiveSigma =
      sameCandCount >= 2 ? unitSigma / Math.sqrt(sameCandCount) : unitSigma;
    calibrationRepeats = [0, effectiveSigma * Math.SQRT2];
  }

  const { evaluateTrajectoryPlateau } = trajectoryPlateauOperatorModule();
  const plateau = evaluateTrajectoryPlateau({
    node_id: nodeKey,
    authoritative,
    min_stall_steps: L4_CONSECUTIVE_STALL_TRIGGER,
    theoretical_bound: metric.theoretical_bound ?? null,
    ...(calibrationRepeats !== undefined
      ? { calibration_repeats: calibrationRepeats }
      : {}),
    ...(Object.keys(tokenCostsByCandidate).length > 0
      ? { token_costs_by_candidate: tokenCostsByCandidate }
      : {}),
    findings,
  });
  return { plateau, opaqueToRawCandidateRef };
}

/**
 * Evaluates `GateNode` verdicts and `MetricNode` readings in strict M1 order:
 * 1. Applies `gate_results` (checking optional numeric thresholds automatically).
 * 2. For every `MetricNode` reading, verifies that EVERY prerequisite `GateNode`
 *    has `verdict === "passed"`. If any prerequisite gate failed or remains
 *    unverified, the metric reading is recorded as `diagnostic_only` and NEVER
 *    promotes `ratchet.best_value`.
 * 3. Integrates `evaluateTrajectoryPlateau` over same-`basis_digest` M1-verified
 *    points, empirical `paired_abba` / repeat noise floor, optional `theoretical_bound`,
 *    and optional candidate `token_cost`:
 *    - Micro-gains inside `2 * noise_sigma` (`noise_limited_micro_gains`) auto-escalate
 *      or guide repeat `paired_abba` verification without triggering `stalled_l4_branching`;
 *    - Noise-cleared self-calibrated step decay, non-advancing plateaus, or Token-ROI
 *      collapse (`distinct_candidates >= 3`) trigger `stalled_l4_branching`.
 */
export function evaluateAcceptanceTree(
  current: AcceptanceTreeState,
  inputRaw: AcceptanceTreeEvaluationInput,
): AcceptanceTreeState {
  const input = treeObject(inputRaw, "evaluate-tree document");
  for (const arrayField of [
    "gate_results",
    "metric_readings",
    "external_attestations",
  ] as const) {
    if (input[arrayField] !== undefined) {
      treeRequire(
        Array.isArray(input[arrayField]),
        `evaluate-tree '${arrayField}' must be an array`,
      );
    }
  }
  const nowIso =
    typeof input.recorded_at === "string" && input.recorded_at.trim()
      ? boundedText(input.recorded_at, "recorded_at", 64)
      : new Date().toISOString();
  const topCandidateRef =
    typeof input.candidate_ref === "string" && input.candidate_ref.trim()
      ? boundedText(input.candidate_ref, "candidate_ref", 160)
      : null;
  const metricReadings = Array.isArray(input.metric_readings) ? [...input.metric_readings] : [];
  const hasComposition = current.metrics.some((m) => m.composition);
  if (hasComposition) {
    const order = componentOrder(current.metrics);
    metricReadings.sort((a, b) => (order.get(a?.metric_id) ?? 0) - (order.get(b?.metric_id) ?? 0));
  }
  const metricBatchCandidateRefs = new Set<string>();
  for (const rawReading of metricReadings) {
    const mr = treeObject(rawReading, "MetricEvaluationInput");
    metricBatchCandidateRefs.add(boundedText(mr.candidate_ref, "candidate_ref", 160));
  }
  const defaultGateCandidateRef =
    topCandidateRef ??
    (metricBatchCandidateRefs.size === 1 ? [...metricBatchCandidateRefs][0]! : null);
  const basisDigest = acceptanceBasisDigest(current);

  // A reused candidate name alone cannot identify the inputs of a new snapshot.
  const batchPasses = new Set<string>();
  const sampleKey = (id: string, ref: string, turn?: unknown) => JSON.stringify([id, ref, turn ?? null]);
  const gateMap = new Map<string, GateNode>(current.gates.map((g) => [g.id, g]));
  // Track per-candidate passed gate sets under `basisDigest` so mixed-candidate evaluation batches
  // never overwrite an earlier candidate's passing gate evidence when a later candidate updates the same gate_id.
  const candidatePassedGates = new Map<string, Set<string>>();
  const recordCandidateGateOutcome = (
    candRef: string | null,
    gid: string,
    passed: boolean,
  ): void => {
    if (!candRef) return;
    let passedSet = candidatePassedGates.get(candRef);
    if (!passedSet) {
      passedSet = new Set<string>();
      candidatePassedGates.set(candRef, passedSet);
    }
    if (passed) {
      passedSet.add(gid);
    } else {
      passedSet.delete(gid);
    }
  };
  for (const g of current.gates) {
    if (g.verified_basis_digest === basisDigest) {
      for (const candRef of g.verified_candidate_refs ?? []) {
        recordCandidateGateOutcome(candRef, g.id, true);
      }
      if (g.verdict === "passed" && g.verified_candidate_ref !== null) {
        recordCandidateGateOutcome(g.verified_candidate_ref, g.id, true);
      }
    }
  }

  const gateResults = Array.isArray(input.gate_results) ? input.gate_results : [];
  for (const rawGateResult of gateResults) {
    const gr = treeObject(rawGateResult, "GateEvaluationInput");
    const gid = nodeId(gr.gate_id, "gate_id");
    const gate = gateMap.get(gid);
    treeRequire(gate !== undefined, "gate_results references an unknown GateNode id");
    treeRequire(typeof gr.passed === "boolean", "GateEvaluationInput passed must be boolean");

    const effectivePassed = gateResultPassed(gate, gr.passed, gr.observed_value);
    const priorSameBasisCounterexample =
      (gate.observed_basis_digest ?? gate.verified_basis_digest) === basisDigest
        ? gate.counterexample_ref
        : null;
    const counterexample = effectivePassed
      ? null
      : gr.counterexample_ref === undefined || gr.counterexample_ref === null || gr.counterexample_ref === ""
        ? priorSameBasisCounterexample ?? `counterexample:${gid}`
        : boundedText(gr.counterexample_ref, "counterexample_ref", 512);
    const gateCandidateRef =
      typeof gr.candidate_ref === "string" && gr.candidate_ref.trim()
        ? boundedText(gr.candidate_ref, "candidate_ref", 160)
        : defaultGateCandidateRef;
    treeRequire(
      gateCandidateRef !== null || metricBatchCandidateRefs.size <= 1,
      "Mixed-candidate evaluation batch requires explicit candidate_ref on gate_results entries",
    );
    recordCandidateGateOutcome(gateCandidateRef, gid, effectivePassed);
    const priorRefs =
      gate.verified_basis_digest === basisDigest
        ? [...(gate.verified_candidate_refs ?? [])]
        : [];
    const nextVerifiedRefs =
      gateCandidateRef === null
        ? effectivePassed
          ? priorRefs
          : []
        : effectivePassed
          ? [...new Set([...priorRefs, gateCandidateRef])].slice(-64)
          : priorRefs.filter((ref) => ref !== gateCandidateRef);
    if (effectivePassed && gateCandidateRef) batchPasses.add(sampleKey(gid, gateCandidateRef));
    gateMap.set(gid, {
      ...gate,
      verdict: effectivePassed ? "passed" : "failed",
      counterexample_ref: counterexample,
      verified_candidate_ref: effectivePassed ? gateCandidateRef : null,
      verified_candidate_refs: nextVerifiedRefs,
      verified_basis_digest:
        effectivePassed || nextVerifiedRefs.length > 0 ? basisDigest : null,
      observed_basis_digest: basisDigest,
    });
  }

  const externalAttestations = Array.isArray(input.external_attestations)
    ? input.external_attestations
    : [];
  for (const rawAttestation of externalAttestations) {
    const verified = verifyHeldOutVerifyTreeAttestation(rawAttestation);
    const matchingGates = [...gateMap.values()].filter(
      (g) => g.external_pack_id === verified.pack_id,
    );
    treeRequire(
      matchingGates.length > 0,
      "external_attestations pack_id is not bound to any GateNode",
    );
    treeRequire(matchingGates.every(g => !g.validation_files),
      "Use run-tree for pinned gates; bind external attestations separately");
    const passed =
      verified.exit_code === 0 &&
      verified.failed_count === 0 &&
      verified.passed_count > 0;
    const attestedCandidateRef = defaultGateCandidateRef ?? verified.candidate_core_sha;
    for (const gate of matchingGates) {
      recordCandidateGateOutcome(attestedCandidateRef, gate.id, passed);
      const priorRefs =
        gate.verified_basis_digest === basisDigest
          ? [...(gate.verified_candidate_refs ?? [])]
          : [];
      const nextVerifiedRefs = passed
        ? [...new Set([...priorRefs, attestedCandidateRef])].slice(-64)
        : priorRefs.filter((ref) => ref !== attestedCandidateRef);
      if (passed) batchPasses.add(sampleKey(gate.id, attestedCandidateRef));
      gateMap.set(gate.id, {
        ...gate,
        verdict: passed ? "passed" : "failed",
        counterexample_ref: passed
          ? null
          : `attestation:${verified.pack_id}:${verified.attestation_sha256.slice(0, 16)}`,
        verified_candidate_ref: passed ? attestedCandidateRef : null,
        verified_candidate_refs: nextVerifiedRefs,
        verified_basis_digest:
          passed || nextVerifiedRefs.length > 0 ? basisDigest : null,
        observed_basis_digest: basisDigest,
      });
    }
  }

  const nextGates = [...gateMap.values()];
  const metricMap = new Map<string, MetricNode>(current.metrics.map((m) => [m.id, m]));
  // Only this batch can supply components. Historical bests may belong to different candidates.
  const batch = new Map<string, MetricTrajectoryPoint[]>();

  for (const rawReading of metricReadings) {
    const mr = treeObject(rawReading, "MetricEvaluationInput");
    const mid = nodeId(mr.metric_id, "metric_id");
    const metric = metricMap.get(mid);
    treeRequire(metric !== undefined, "metric_readings references an unknown MetricNode id");
    const candidateRef = boundedText(mr.candidate_ref, "candidate_ref", 160);
    const formula = metric.composition;
    const components = formula?.metric_ids.map((id) => {
      const points = batch.get(sampleKey(id, candidateRef, mr.turn_index));
      treeRequire(points?.length === 1, "expected one matching component per candidate and turn");
      return points[0]!;
    }) ?? [];
    if (formula && formula.kind !== "external") {
      treeRequire(mr.value === undefined, "omit value for arithmetic parent");
      const weights = formula.kind === "weighted_mean" ? formula.weights : null;
      const divisor = weights?.reduce((sum, w) => sum + w, 0) ?? 1;
      mr.value = components.reduce((sum, p, i) => sum + p.value * ((weights?.[i] ?? 1) / divisor), 0);
    }
    treeRequire(
      typeof mr.value === "number" && Number.isFinite(mr.value),
      "Metric reading value must be a finite number",
    );
    const turnIndex =
      mr.turn_index === undefined || mr.turn_index === null
        ? metric.history.length
        : Number(mr.turn_index);
    treeRequire(
      Number.isSafeInteger(turnIndex) && turnIndex >= 0,
      "turn_index must be a non-negative integer",
    );
    const variance =
      mr.relative_variance === undefined || mr.relative_variance === null
        ? null
        : Number(mr.relative_variance);
    treeRequire(
      variance === null || (Number.isFinite(variance) && variance >= 0),
      "relative_variance must be non-negative finite or null",
    );
    const tokenCost =
      mr.token_cost === undefined || mr.token_cost === null
        ? null
        : Number(mr.token_cost);
    treeRequire(
      tokenCost === null || (Number.isFinite(tokenCost) && tokenCost >= 0),
      "token_cost must be non-negative finite or null",
    );

    if (mr.runner_strategy !== undefined && mr.runner_strategy !== null) {
      treeRequire(
        typeof mr.runner_strategy === "string" &&
          (METRIC_RUNNER_STRATEGIES as readonly string[]).includes(mr.runner_strategy),
        "invalid MetricEvaluationInput runner_strategy",
      );
    }
    const observedStrategy: MetricRunnerStrategy =
      mr.runner_strategy === "paired_abba" ? "paired_abba" : "single_shot";
    const highJitterObserved =
      variance !== null && variance > PAIRED_ABBA_VARIANCE_THRESHOLD;
    // Escalate future metric evaluations to paired_abba when observed jitter exceeds 1%
    // (or when a micro-gain falls inside the empirical noise floor below),
    // while keeping THIS trajectory point's runner_strategy truthful to what actually ran.
    let nextMetricStrategy: MetricRunnerStrategy =
      metric.runner_strategy === "paired_abba" ||
      observedStrategy === "paired_abba" ||
      highJitterObserved
        ? "paired_abba"
        : "single_shot";
    const requiresPairedEvidence =
      nextMetricStrategy === "paired_abba" && observedStrategy !== "paired_abba";

    // Meta-Invariant M1 check: EVERY prerequisite GateNode must be "passed"
    // FOR THIS EXACT CANDIDATE AND CURRENT ACCEPTANCE BASIS (same candidate & acceptance basis).
    const requiredGateIds =
      metric.prerequisite_gate_ids.length > 0
        ? metric.prerequisite_gate_ids
        : nextGates.map((g) => g.id);
    const passedForCandidate = candidatePassedGates.get(candidateRef);
    const failingGateIds = requiredGateIds.filter(
      (gid) => !passedForCandidate?.has(gid),
    );

    const pointRecordedAt =
      typeof mr.recorded_at === "string" && mr.recorded_at.trim()
        ? boundedText(mr.recorded_at, "recorded_at", 64)
        : nowIso;

    let pointStatus: MetricPointStatus;
    let nextRatchet = metric.ratchet;

    for (const gid of requiredGateIds) {
      if (!metric.snapshot_inputs && !gateMap.get(gid)?.snapshot_inputs) continue;
      if (!batchPasses.has(sampleKey(gid, candidateRef)) && !failingGateIds.includes(gid)) {
        failingGateIds.push(gid);
      }
    }
    for (const child of components) {
      for (const id of child.failing_gate_ids) if (!failingGateIds.includes(id)) failingGateIds.push(id);
    }
    if (failingGateIds.length > 0 || requiresPairedEvidence ||
        components.some((p) => p.status === "diagnostic_only")) {
      // M1 enforced or single-shot reading lacks required paired_abba cancellation -> diagnostic_only
      pointStatus = "diagnostic_only";
    } else {
      if (metric.theoretical_bound !== undefined && metric.theoretical_bound !== null) {
        treeRequire(
          metric.higher_is_better
            ? mr.value <= metric.theoretical_bound
            : mr.value >= metric.theoretical_bound,
          "Metric reading violates declared theoretical_bound",
        );
      }

      // Only compare against an incumbent verified under the SAME acceptance basis digest;
      // when acceptance rules tighten (new `basisDigest`), the first candidate passing all new gates
      // establishes the current-basis best while `history` retains earlier readings.
      const sameBasisBest =
        metric.ratchet.best_basis_digest === basisDigest
          ? metric.ratchet.best_value
          : null;
      const sameBasisBaseline =
        metric.ratchet.best_basis_digest == null ||
        metric.ratchet.best_basis_digest === basisDigest
          ? metric.ratchet.baseline_value
          : null;
      const baseline = sameBasisBaseline ?? mr.value;

      if (sameBasisBest === null) {
        pointStatus = "promoted";
        nextRatchet = normalizeRatchet({
          ...metric.ratchet,
          baseline_value: baseline,
          best_value: mr.value,
          best_candidate_ref: candidateRef,
          best_turn_index: turnIndex,
          best_basis_digest: basisDigest,
          consecutive_stall_count: 0,
          l4_counterfactual_escalated: false,
          noise_limited_candidate_ref: null,
          plateau_reason: null,
        });
      } else {
        const priorQualified = metric.history.filter(
          (pt) =>
            pt.failing_gate_ids.length === 0 &&
            (!pt.basis_digest || pt.basis_digest === basisDigest) &&
            (nextMetricStrategy !== "paired_abba" || pt.runner_strategy === "paired_abba") &&
            (metric.theoretical_bound === undefined ||
              metric.theoretical_bound === null ||
              (metric.higher_is_better
                ? pt.value <= metric.theoretical_bound
                : pt.value >= metric.theoretical_bound)),
        );
        const previewPt: MetricTrajectoryPoint = {
          turn_index: turnIndex,
          candidate_ref: candidateRef,
          value: mr.value,
          status: "promoted",
          relative_variance: variance,
          runner_strategy: observedStrategy,
          recorded_at: pointRecordedAt,
          failing_gate_ids: [],
          basis_digest: basisDigest,
          ...(tokenCost !== null ? { token_cost: tokenCost } : {}),
        };
        const { plateau } = evaluateMetricPlateauForBasis({
          goalId: current.goal_id,
          basisDigest,
          metric: { ...metric, runner_strategy: nextMetricStrategy },
          qualifiedPoints: [...priorQualified, previewPt],
        });
        const rawImproved = isMetricImprovement(metric.higher_is_better, mr.value, sameBasisBest);
        const latestStep = plateau.recent_steps.at(-1);
        const microGainInsideNoise =
          rawImproved &&
          (plateau.plateau_status === "noise_limited_micro_gains" ||
            (latestStep !== undefined &&
              !latestStep.advanced_incumbent &&
              plateau.calibration.noise_clearance > 0));

        if (microGainInsideNoise) {
          // Micro-gain fell inside 2 * noise_sigma: auto-escalate/guide paired_abba repeat de-noising,
          // keep verified ratchet at incumbent, and NEVER trigger stalled_l4_branching!
          nextMetricStrategy = "paired_abba";
          pointStatus = "diagnostic_only";
          nextRatchet = normalizeRatchet({
            ...metric.ratchet,
            baseline_value: baseline,
            l4_counterfactual_escalated: false,
            noise_limited_candidate_ref: candidateRef,
            plateau_reason: null,
          });
        } else if (rawImproved) {
          pointStatus = "promoted";
          const isPlateau = plateau.plateau_status === "self_calibrated_plateau";
          const stallCount = isPlateau
            ? Math.max(L4_CONSECUTIVE_STALL_TRIGGER, plateau.counts.effective_stall_steps)
            : plateau.counts.distinct_candidates >= 3
              ? plateau.counts.effective_stall_steps
              : 0;
          const plateauReason: MetricPlateauReason | null = isPlateau
            ? plateau.calibration.token_roi_collapsed === true
              ? "token_roi_collapsed"
              : "step_decay_or_non_advancing"
            : null;
          nextRatchet = normalizeRatchet({
            ...metric.ratchet,
            baseline_value: baseline,
            best_value: mr.value,
            best_candidate_ref: candidateRef,
            best_turn_index: turnIndex,
            best_basis_digest: basisDigest,
            consecutive_stall_count: stallCount,
            l4_counterfactual_escalated: isPlateau,
            noise_limited_candidate_ref: null,
            plateau_reason: plateauReason,
          });
        } else {
          pointStatus = "regressed";
          const isPlateau = plateau.plateau_status === "self_calibrated_plateau";
          const stallCount = isPlateau
            ? Math.max(L4_CONSECUTIVE_STALL_TRIGGER, plateau.counts.effective_stall_steps)
            : Math.max(1, plateau.counts.consecutive_non_advancing_steps);
          const plateauReason: MetricPlateauReason | null = isPlateau
            ? plateau.calibration.token_roi_collapsed === true
              ? "token_roi_collapsed"
              : "step_decay_or_non_advancing"
            : null;
          nextRatchet = normalizeRatchet({
            ...metric.ratchet,
            baseline_value: baseline,
            consecutive_stall_count: stallCount,
            l4_counterfactual_escalated: isPlateau,
            noise_limited_candidate_ref: null,
            plateau_reason: plateauReason,
          });
        }
      }
    }

    const point: MetricTrajectoryPoint = {
      turn_index: turnIndex,
      candidate_ref: candidateRef,
      value: mr.value,
      status: pointStatus,
      relative_variance: variance,
      runner_strategy: observedStrategy,
      recorded_at: pointRecordedAt,
      failing_gate_ids: failingGateIds,
      basis_digest: basisDigest,
      ...(tokenCost !== null ? { token_cost: tokenCost } : {}),
    };

    if (hasComposition) {
      const key = sampleKey(mid, candidateRef, mr.turn_index);
      const samples = batch.get(key) ?? [];
      treeRequire(!formula || !samples.length, "duplicate parent reading for candidate and turn");
      samples.push(point);
      batch.set(key, samples);
    }
    const basisReanchored =
      pointStatus === "promoted" &&
      metric.ratchet.best_basis_digest !== undefined &&
      metric.ratchet.best_basis_digest !== null &&
      metric.ratchet.best_basis_digest !== basisDigest;
    const fullHistory = [...metric.history, point];
    let windowStartBest = basisReanchored
      ? null
      : (metric.ratchet.window_start_best_value ?? null);
    if (fullHistory.length > MAX_METRIC_HISTORY_POINTS) {
      const dropped = fullHistory.slice(0, fullHistory.length - MAX_METRIC_HISTORY_POINTS);
      for (const droppedPt of dropped) {
        if (
          droppedPt.status === "promoted" &&
          (!droppedPt.basis_digest ||
            !nextRatchet.best_basis_digest ||
            droppedPt.basis_digest === nextRatchet.best_basis_digest)
        ) {
          windowStartBest = droppedPt.value;
        }
      }
    }

    metricMap.set(mid, {
      ...metric,
      runner_strategy: nextMetricStrategy,
      ratchet: {
        ...nextRatchet,
        window_start_best_value: windowStartBest,
      },
      history: fullHistory.slice(-MAX_METRIC_HISTORY_POINTS),
    });
  }

  const nextRemainingBudget = Object.hasOwn(input, "remaining_budget")
    ? normalizeBudgetEnvelope(input.remaining_budget)
    : (current.remaining_budget ?? null);

  return buildAcceptanceTreeState({
    goal_id: current.goal_id,
    owner_goal_ref: current.owner_goal_ref,
    revision: current.revision + 1,
    objective: current.objective,
    gates: nextGates,
    metrics: [...metricMap.values()],
    pending_owner_gate: current.pending_owner_gate,
    workspace_provider: current.capability_profile.workspace_provider,
    remaining_budget: nextRemainingBudget,
  });
}

export function bindGoalAcceptanceTreeOwner(
  state: AcceptanceTreeState,
  ownerGoalRef: WireExactGoalRef,
): AcceptanceTreeState {
  if (state.owner_goal_ref !== null) {
    treeRequire(
      sameExactGoalRef(state.owner_goal_ref, ownerGoalRef),
      "goal acceptance tree belongs to another Goal instance",
    );
    return { ...state, owner_goal_ref: ownerGoalRef };
  }
  return {
    ...state,
    owner_goal_ref: ownerGoalRef,
  };
}

export function readGoalAcceptanceTree(
  head: JsonObject,
  goalId: string,
): AcceptanceTreeState | null {
  if (!Object.hasOwn(head, "goal_acceptance_tree") || head.goal_acceptance_tree === null) {
    return null;
  }
  const lifecycle = readGoalAcceptanceLifecycle(head, goalId);
  const raw = canonicalAuthorityObject(head.goal_acceptance_tree, "goal_acceptance_tree");
  treeRequire(
    raw.schema_version === GOAL_ACCEPTANCE_TREE_SCHEMA,
    "unsupported goal_acceptance_tree schema_version",
  );
  treeRequire(raw.goal_id === goalId, "goal_acceptance_tree Goal identity mismatch");
  const ownerGoalRef =
    raw.owner_goal_ref === null || raw.owner_goal_ref === undefined
      ? null
      : parseWireExactGoalRef(raw.owner_goal_ref, "goal_acceptance_tree owner_goal_ref");
  if (lifecycle !== null) {
    if (
      lifecycle.state !== "active" ||
      ownerGoalRef === null ||
      !sameExactGoalRef(lifecycle.goal_ref, ownerGoalRef)
    ) {
      return null;
    }
  }
  treeRequire(
    typeof raw.revision === "number" && Number.isSafeInteger(raw.revision) && raw.revision > 0,
    "invalid goal_acceptance_tree revision",
  );
  const gates = (Array.isArray(raw.gates) ? raw.gates : []).map((g) =>
    normalizeGateNode(g, "cold_start"),
  );
  const knownGateIds = new Set(gates.map((g) => g.id));
  const metrics = (Array.isArray(raw.metrics) ? raw.metrics : []).map((m) =>
    normalizeMetricNode(m, knownGateIds),
  );

  let pendingOwnerGate: AcceptanceTreeOwnerGateRequest | null = null;
  if (raw.pending_owner_gate !== null && raw.pending_owner_gate !== undefined) {
    const pog = canonicalAuthorityObject(raw.pending_owner_gate, "pending_owner_gate");
    pendingOwnerGate = {
      gate_id: nodeId(pog.gate_id, "pending_owner_gate gate_id"),
      requested_by_agent_id: boundedText(pog.requested_by_agent_id, "requested_by_agent_id", 128),
      requested_at: boundedText(pog.requested_at, "requested_at", 64),
      reason: boundedText(pog.reason, "reason", 512),
      violations: (Array.isArray(pog.violations) ? pog.violations : []) as AcceptanceTreeRelaxationViolation[],
      proposed_patch: canonicalAuthorityObject(pog.proposed_patch, "proposed_patch"),
    };
  }

  const profileRaw =
    raw.capability_profile && typeof raw.capability_profile === "object"
      ? (raw.capability_profile as Record<string, unknown>)
      : {};
  const workspaceProvider =
    profileRaw.workspace_provider === "explicit_opt_in_sandbox"
      ? "explicit_opt_in_sandbox"
      : "local_git_worktree";

  const remainingBudget =
    raw.remaining_budget !== undefined && raw.remaining_budget !== null
      ? normalizeBudgetEnvelope(raw.remaining_budget)
      : null;

  const rebuilt = buildAcceptanceTreeState({
    goal_id: goalId,
    owner_goal_ref: ownerGoalRef,
    revision: raw.revision,
    objective: boundedText(raw.objective, "objective", 4096),
    gates,
    metrics,
    pending_owner_gate: pendingOwnerGate,
    workspace_provider: workspaceProvider,
    remaining_budget: remainingBudget,
  });
  treeRequire(
    typeof raw.digest === "string" && raw.digest === rebuilt.digest,
    "goal_acceptance_tree digest mismatch",
  );
  return rebuilt;
}

export const ACCEPTANCE_TREE_TURN_GUIDANCE_SCHEMA =
  "acceptance_tree_turn_guidance_v0" as const;

export type StalledL4RecommendedAction =
  | "branch_counterfactual_architecture_from_best_checkpoint"
  | "probe_counterfactual_mechanism_before_switching"
  | "retain_verified_checkpoint_budget_exhausted";

export interface StalledMetricBudgetFeasibility extends JsonObject {
  status: RouteFeasibilityStatus | "unknown_budget_bounds";
  remaining_work_window_minutes: number | null;
  switch_mechanism_disposition: RouteDisposition | null;
  bounded_probe_status: RouteFeasibilityStatus | "unknown_budget_bounds";
  bounded_probe_disposition: RouteDisposition | null;
  reversible_probe_feasible: boolean | null;
  recommended_action: StalledL4RecommendedAction;
}

export interface StalledMetricGuidanceEntry extends JsonObject {
  id: string;
  metric: string;
  unit: string;
  primary?: boolean;
  best_value: number | null;
  best_candidate_ref: string | null;
  consecutive_stall_count: number;
  plateau_reason?: MetricPlateauReason;
  dead_end_exclusions: string[];
  budget_feasibility: StalledMetricBudgetFeasibility;
}

export interface AcceptanceTreeTurnGuidance extends JsonObject {
  schema_version: typeof ACCEPTANCE_TREE_TURN_GUIDANCE_SCHEMA;
  kind:
    | "blocked_m1_prerequisite"
    | "noise_limited_micro_gains"
    | "stalled_l4_branching"
    | "awaiting_owner_gate";
  recommended_action:
    | "repair_prerequisite_gates_before_metric_optimization"
    | "verify_micro_gain_with_paired_abba"
    | StalledL4RecommendedAction
    | "continue_within_strict_bounds_pending_owner_gate";
  selected_metric_id?: string | null;
  failing_gates: Array<{
    id: string;
    title: string;
    counterexample_ref: string | null;
  }>;
  stalled_metrics: StalledMetricGuidanceEntry[];
  noise_limited_metrics?: Array<{
    id: string;
    metric: string;
    unit: string;
    incumbent_value: number | null;
    incumbent_candidate_ref: string | null;
    probe_candidate_ref: string;
    runner_strategy: MetricRunnerStrategy;
  }>;
  pending_owner_gate: {
    gate_id: string;
    requested_by_agent_id: string;
    violation_codes: string[];
  } | null;
}

const DEAD_END_EXCLUSION_CAP = 8;

function collectPostCheckpointDeadEnds(
  metric: MetricNode,
  currentBasis: string,
  goalId: string,
): {
  readonly deadEnds: string[];
  readonly medianGain: number | null;
  readonly latestPositiveStalledGain: number;
  readonly observedEvalTokens: number | null;
} {
  const bestRef = metric.ratchet.best_candidate_ref;
  const sameBasisHistory = metric.history.filter(
    (pt) => !pt.basis_digest || pt.basis_digest === currentBasis,
  );
  let bestIdx = -1;
  for (let i = sameBasisHistory.length - 1; i >= 0; i--) {
    if (
      sameBasisHistory[i]!.status === "promoted" &&
      sameBasisHistory[i]!.candidate_ref === bestRef
    ) {
      bestIdx = i;
      break;
    }
  }
  const exclusions: string[] = [];
  const pushUnique = (ref: string): void => {
    if (ref && ref !== bestRef && !exclusions.includes(ref)) {
      exclusions.push(ref);
    }
  };
  // 1. All candidates attempted after the best verified checkpoint that failed to beat it.
  if (bestIdx >= 0) {
    for (let i = bestIdx + 1; i < sameBasisHistory.length; i++) {
      pushUnique(sameBasisHistory[i]!.candidate_ref);
    }
  }
  // 2. Earlier regressed or M1-failed candidates on the current basis.
  for (const pt of sameBasisHistory) {
    if (
      pt.status === "regressed" ||
      (pt.status === "diagnostic_only" && pt.failing_gate_ids.length > 0)
    ) {
      pushUnique(pt.candidate_ref);
    }
  }

  const qualified = sameBasisHistory.filter(
    (pt) =>
      pt.failing_gate_ids.length === 0 &&
      (metric.runner_strategy !== "paired_abba" || pt.runner_strategy === "paired_abba") &&
      (metric.theoretical_bound === undefined ||
        metric.theoretical_bound === null ||
        (metric.higher_is_better
          ? pt.value <= metric.theoretical_bound
          : pt.value >= metric.theoretical_bound)),
  );
  let medianGain: number | null = null;
  let latestPositiveStalledGain = 0;
  if (qualified.length >= 2) {
    const { plateau, opaqueToRawCandidateRef } = evaluateMetricPlateauForBasis({
      goalId,
      basisDigest: currentBasis,
      metric,
      qualifiedPoints: qualified,
    });
    medianGain = plateau.calibration.median_productive_gain;
    const lastStep = plateau.recent_steps.at(-1);
    if (
      lastStep &&
      lastStep.utility_delta_vs_incumbent !== null &&
      lastStep.utility_delta_vs_incumbent > 0
    ) {
      latestPositiveStalledGain = lastStep.utility_delta_vs_incumbent;
    }
    // 3. On a tail-decay plateau where tiny steps bumped bestRef, exclude intermediate tail-stalled tweaks.
    const stallWindow = Math.max(0, plateau.counts.effective_stall_steps);
    if (stallWindow > 0 && plateau.recent_steps.length >= stallWindow) {
      const tailSlice = plateau.recent_steps.slice(-stallWindow);
      for (const step of tailSlice) {
        const rawRef = opaqueToRawCandidateRef.get(step.candidate_ref) ?? step.candidate_ref;
        pushUnique(rawRef);
      }
    }
  }

  const positiveTokenSamples = sameBasisHistory
    .map((pt) => pt.token_cost)
    .filter((cost): cost is number => typeof cost === "number" && Number.isFinite(cost) && cost > 0);
  const observedEvalTokens =
    positiveTokenSamples.length > 0 ? medianNumbers(positiveTokenSamples) : null;

  return {
    deadEnds: exclusions.slice(-DEAD_END_EXCLUSION_CAP),
    medianGain,
    latestPositiveStalledGain,
    observedEvalTokens,
  };
}

const VIABLE_ROUTE_DISPOSITIONS: ReadonlySet<RouteDisposition> = new Set([
  "probe_then_decide",
  "viable_direct_continuation",
  "upside_tail_only",
]);

function resolveStalledMetricBudgetAction(params: {
  readonly status: RouteFeasibilityStatus | "unknown_budget_bounds";
  readonly switchDisposition: RouteDisposition | null;
  readonly boundedProbeDisposition: RouteDisposition | null;
}): StalledL4RecommendedAction {
  if (params.status === "unknown_budget_bounds" || params.switchDisposition === null) {
    return "branch_counterfactual_architecture_from_best_checkpoint";
  }
  if (
    params.switchDisposition === "viable_direct_continuation" ||
    params.switchDisposition === "upside_tail_only"
  ) {
    return "branch_counterfactual_architecture_from_best_checkpoint";
  }
  if (params.switchDisposition === "probe_then_decide") {
    return "probe_counterfactual_mechanism_before_switching";
  }
  if (
    params.boundedProbeDisposition !== null &&
    VIABLE_ROUTE_DISPOSITIONS.has(params.boundedProbeDisposition)
  ) {
    return "probe_counterfactual_mechanism_before_switching";
  }
  return "retain_verified_checkpoint_budget_exhausted";
}

function projectMetricBudgetFeasibility(
  metric: MetricNode,
  envelope: AcceptanceTreeBudgetEnvelope | null,
  stats: {
    readonly medianGain: number | null;
    readonly latestPositiveStalledGain: number;
    readonly observedEvalTokens: number | null;
  },
): StalledMetricBudgetFeasibility {
  if (envelope === null) {
    return {
      status: "unknown_budget_bounds",
      remaining_work_window_minutes: null,
      switch_mechanism_disposition: null,
      bounded_probe_status: "unknown_budget_bounds",
      bounded_probe_disposition: null,
      reversible_probe_feasible: null,
      recommended_action: "branch_counterfactual_architecture_from_best_checkpoint",
    };
  }
  const evalDurationMinutes =
    envelope.eval_duration_minutes ??
    Math.max(
      0.5,
      ((metric.timeout_seconds ?? 30) * (metric.runner_strategy === "paired_abba" ? 4 : 1)) / 60,
    );
  const evalTokens =
    envelope.eval_tokens !== undefined ? envelope.eval_tokens : stats.observedEvalTokens;
  const probeMinutes = Math.max(0.5, evalDurationMinutes);
  const probeImplMinutes = Math.max(0.5, evalDurationMinutes * 0.5);
  const switchImplMinutes = Math.max(1, 2 * evalDurationMinutes);
  const stalledGain = Math.max(0, stats.latestPositiveStalledGain);
  const targetGain =
    stats.medianGain !== null && stats.medianGain > stalledGain ? stats.medianGain : null;

  const plan = evaluateBudgetedContinuationPlan({
    remaining_budget: {
      wall_minutes: envelope.wall_minutes,
      token_budget: envelope.token_budget ?? null,
      authoritative_eval_slots: envelope.authoritative_eval_slots ?? null,
    },
    confirmation: {
      eval_duration_minutes: evalDurationMinutes,
      cooldown_minutes: envelope.cooldown_minutes ?? 0,
      eval_tokens: evalTokens ?? null,
    },
    incumbent: {
      candidate_ref:
        metric.ratchet.best_candidate_ref === null
          ? null
          : toSafeOpaqueMethodologyRef(metric.ratchet.best_candidate_ref, "cand"),
      value: metric.ratchet.best_value,
      higher_is_better: metric.higher_is_better,
      metric: metric.metric,
      unit: metric.unit || "unit",
    },
    baseline_route: {
      route_id: "continue_stalled_mechanism",
      summary: "Continue local micro-tweaks on stalled mechanism",
      kind: "continue_current",
      probe_minutes: 0,
      implementation_minutes: evalDurationMinutes,
      expected_tokens: stats.observedEvalTokens,
      requires_authoritative_eval: true,
      expected_gain_min: 0,
      expected_gain_expected: stalledGain,
      expected_gain_max: stalledGain,
    },
    candidate_routes: [
      {
        route_id: "fork_counterfactual_mechanism",
        summary: "Fork counterfactual architecture from verified incumbent checkpoint",
        kind: "switch_mechanism",
        probe_minutes: probeMinutes,
        implementation_minutes: switchImplMinutes,
        expected_tokens: stats.observedEvalTokens !== null ? stats.observedEvalTokens * 2 : null,
        requires_authoritative_eval: true,
        expected_gain_min: 0,
        expected_gain_expected: targetGain,
        expected_gain_max: targetGain !== null ? targetGain * 2 : null,
      },
      {
        route_id: "bounded_diagnostic_probe",
        summary: "Run bounded reversible mechanism probe before full switch",
        kind: "bounded_probe",
        probe_minutes: probeMinutes,
        implementation_minutes: probeImplMinutes,
        expected_tokens: stats.observedEvalTokens,
        requires_authoritative_eval: true,
        expected_gain_min: 0,
        expected_gain_expected: targetGain,
        expected_gain_max: targetGain,
      },
    ],
  });
  const switchRoute = plan.candidate_routes[0]!;
  const probeRoute = plan.candidate_routes[1]!;
  const recommendedAction = resolveStalledMetricBudgetAction({
    status: switchRoute.feasibility_status,
    switchDisposition: switchRoute.recommended_disposition,
    boundedProbeDisposition: probeRoute.recommended_disposition,
  });
  return {
    status: switchRoute.feasibility_status,
    remaining_work_window_minutes: plan.confirmation.remaining_work_window_minutes,
    switch_mechanism_disposition: switchRoute.recommended_disposition,
    bounded_probe_status: probeRoute.feasibility_status,
    bounded_probe_disposition: probeRoute.recommended_disposition,
    reversible_probe_feasible:
      switchRoute.reversible_probe_window_feasible || probeRoute.reversible_probe_window_feasible,
    recommended_action: recommendedAction,
  };
}

/**
 * No-Harm Gate Turn Guidance Projection:
 * - Returns `null` (zero prompt tokens / zero control-plane tax) whenever the Goal
 *   is in healthy progress (`cold_start_ready`, `gates_verified`, `ratchet_promoted`
 *   without noise-submerged micro-gains).
 * - Emits compact, domain-neutral guidance ONLY on actionable states:
 *   `awaiting_owner_gate`, `blocked_m1_prerequisite`, `stalled_l4_branching`,
 *   or `noise_limited_micro_gains` (`paired_abba` repeat de-noising).
 */
export function projectAcceptanceTreeTurnGuidance(
  tree: AcceptanceTreeState,
  options?: { readonly remaining_budget?: AcceptanceTreeBudgetEnvelope | null },
): AcceptanceTreeTurnGuidance | null {
  if (tree.pending_owner_gate !== null) {
    return {
      schema_version: ACCEPTANCE_TREE_TURN_GUIDANCE_SCHEMA,
      kind: "awaiting_owner_gate",
      recommended_action: "continue_within_strict_bounds_pending_owner_gate",
      failing_gates: [],
      stalled_metrics: [],
      pending_owner_gate: {
        gate_id: tree.pending_owner_gate.gate_id,
        requested_by_agent_id: tree.pending_owner_gate.requested_by_agent_id,
        violation_codes: tree.pending_owner_gate.violations.map((v) => v.code),
      },
    };
  }

  if (tree.milestone_status === "blocked_m1_prerequisite") {
    const currentBasis = acceptanceBasisDigest({
      goal_id: tree.goal_id,
      gates: tree.gates,
      metrics: tree.metrics,
    });
    const latestFailingIds = new Set<string>();
    for (const g of tree.gates) {
      if (g.verdict === "failed" && isCurrentBasisGateObservation(g, currentBasis)) {
        latestFailingIds.add(g.id);
      }
    }
    for (const m of tree.metrics) {
      const last = m.history.at(-1);
      if (
        last?.status === "diagnostic_only" &&
        (!last.basis_digest || last.basis_digest === currentBasis)
      ) {
        for (const gid of last.failing_gate_ids) latestFailingIds.add(gid);
      }
    }
    const failingGates = tree.gates
      .filter((g) => latestFailingIds.has(g.id))
      .map((g) => ({
        id: g.id,
        title: g.title,
        counterexample_ref: g.counterexample_ref,
      }));
    return {
      schema_version: ACCEPTANCE_TREE_TURN_GUIDANCE_SCHEMA,
      kind: "blocked_m1_prerequisite",
      recommended_action: "repair_prerequisite_gates_before_metric_optimization",
      failing_gates: failingGates,
      stalled_metrics: [],
      pending_owner_gate: null,
    };
  }

  if (tree.milestone_status === "stalled_l4_branching") {
    const currentBasis = acceptanceBasisDigest({
      goal_id: tree.goal_id,
      gates: tree.gates,
      metrics: tree.metrics,
    });
    const budgetEnvelope =
      options?.remaining_budget !== undefined
        ? normalizeBudgetEnvelope(options.remaining_budget)
        : (tree.remaining_budget ?? null);
function stalledActionPriorityRank(action: StalledL4RecommendedAction): number {
  if (action === "branch_counterfactual_architecture_from_best_checkpoint") return 0;
  if (action === "probe_counterfactual_mechanism_before_switching") return 1;
  return 2;
}

function stalledFeasibilityRank(bf: StalledMetricBudgetFeasibility): number {
  if (bf.status === "feasible") return 0;
  if (bf.status === "feasible_with_unknown_bounds") return 1;
  if (bf.status === "unknown_budget_bounds") return 2;
  if (bf.bounded_probe_status === "feasible") return 3;
  if (bf.bounded_probe_status === "feasible_with_unknown_bounds") return 4;
  return 5;
}

function compareStalledMetricGuidanceEntries(
  a: StalledMetricGuidanceEntry,
  b: StalledMetricGuidanceEntry,
): number {
  const actionDiff =
    stalledActionPriorityRank(a.budget_feasibility.recommended_action) -
    stalledActionPriorityRank(b.budget_feasibility.recommended_action);
  if (actionDiff !== 0) return actionDiff;
  const primaryDiff = (a.primary ? 0 : 1) - (b.primary ? 0 : 1);
  if (primaryDiff !== 0) return primaryDiff;
  const feasDiff =
    stalledFeasibilityRank(a.budget_feasibility) -
    stalledFeasibilityRank(b.budget_feasibility);
  if (feasDiff !== 0) return feasDiff;
  return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
}

    const stalledMetrics = tree.metrics
      .filter((m) => m.ratchet.l4_counterfactual_escalated)
      .map((m): StalledMetricGuidanceEntry => {
        const stats = collectPostCheckpointDeadEnds(m, currentBasis, tree.goal_id);
        return {
          id: m.id,
          metric: m.metric,
          unit: m.unit,
          primary: m.primary,
          best_value: m.ratchet.best_value,
          best_candidate_ref: m.ratchet.best_candidate_ref,
          consecutive_stall_count: m.ratchet.consecutive_stall_count,
          ...(m.ratchet.plateau_reason ? { plateau_reason: m.ratchet.plateau_reason } : {}),
          dead_end_exclusions: stats.deadEnds,
          budget_feasibility: projectMetricBudgetFeasibility(m, budgetEnvelope, stats),
        };
      })
      .sort(compareStalledMetricGuidanceEntries);
    const selectedMetric = stalledMetrics[0] ?? null;
    const recommendedAction: StalledL4RecommendedAction =
      selectedMetric?.budget_feasibility.recommended_action ??
      "branch_counterfactual_architecture_from_best_checkpoint";
    return {
      schema_version: ACCEPTANCE_TREE_TURN_GUIDANCE_SCHEMA,
      kind: "stalled_l4_branching",
      recommended_action: recommendedAction,
      selected_metric_id: selectedMetric?.id ?? null,
      failing_gates: [],
      stalled_metrics: stalledMetrics,
      pending_owner_gate: null,
    };
  }

  const noiseLimited = tree.metrics.filter((m) =>
    Boolean(m.ratchet.noise_limited_candidate_ref),
  );
  if (noiseLimited.length > 0) {
    return {
      schema_version: ACCEPTANCE_TREE_TURN_GUIDANCE_SCHEMA,
      kind: "noise_limited_micro_gains",
      recommended_action: "verify_micro_gain_with_paired_abba",
      failing_gates: [],
      stalled_metrics: [],
      noise_limited_metrics: noiseLimited.map((m) => ({
        id: m.id,
        metric: m.metric,
        unit: m.unit,
        incumbent_value: m.ratchet.best_value,
        incumbent_candidate_ref: m.ratchet.best_candidate_ref,
        probe_candidate_ref: m.ratchet.noise_limited_candidate_ref!,
        runner_strategy: m.runner_strategy,
      })),
      pending_owner_gate: null,
    };
  }

  return null;
}

export function projectGoalAcceptanceTree(
  head: JsonObject,
  goalId: string,
): JsonObject | null {
  const tree = readGoalAcceptanceTree(head, goalId);
  if (tree === null) return null;
  const { owner_goal_ref: _ownerRef, ...publicProjection } = tree;
  const guidance = projectAcceptanceTreeTurnGuidance(tree);
  return structuredClone({
    ...publicProjection,
    ...(guidance !== null ? { turn_guidance: guidance } : {}),
  });
}
