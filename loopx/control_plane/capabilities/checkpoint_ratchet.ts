/** Self-calibrating H2 checkpoint ratchet, dead-end exclusion ledger, and
 * counterfactual session-fork decision operator.
 * Fuses the 5-stage methodology kernel (`evaluateTrajectoryPlateau`,
 * `evaluateScopedYardstickFidelity`, and `evaluateEvolutionaryPopulation`)
 * with settled-Todo verification gates and content-addressed Git-tree
 * checkpoint lineage—eliminating fixed 1.5% magic thresholds and single-file
 * rollback hacks. Pure, deterministic, browser-safe, and advisory-only:
 * zero node:* imports and zero direct filesystem/store mutation. */
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {type JsonObject} from "../runtime_decode.ts";
import {
  normalizeExploreMetricProfile,
  type ExploreMetricProfile,
} from "./explore_measurements.ts";
import {evaluateEvolutionaryPopulation} from "./evolutionary_search.ts";
import {
  assertMethodologyOperatorOutput,
  formatScalePreservingMetric as fmtMetric,
  isValidContentSha256,
  optionalFiniteNumber,
  projectBoundedMethodologyItems,
  requireBoundedSingleLine,
  requireExactFields,
  requireOpaqueMethodologyRef,
} from "./stage_methodology_operator.ts";
import {
  evaluateTrajectoryPlateau,
  type TrajectoryMetaAction,
  type TrajectoryPlateauEvaluation,
  type TrajectoryPlateauStatus,
} from "./trajectory_plateau.ts";

export const CHECKPOINT_RATCHET_DECISION_SCHEMA = "checkpoint_ratchet_decision_v0";

export const CHECKPOINT_RATCHET_TRIGGERS = [
  "none",
  "awaiting_authoritative_score",
  "initial_verification_failed",
  "noise_limited_micro_gains",
  "verification_gate_failed",
  "yardstick_cliff_or_reversal",
  "self_calibrated_plateau",
  "self_calibrated_tail_plateau",
  "incumbent_regression",
  "terminal_incumbent_ratchet_guard",
  "terminal_unscored_restore_incumbent",
] as const;
export type CheckpointRatchetTrigger = (typeof CHECKPOINT_RATCHET_TRIGGERS)[number];

export const CHECKPOINT_RATCHET_DISPOSITIONS = [
  "continue_without_incumbent",
  "capture_new_incumbent",
  "continue_probing",
  "verify_micro_gain",
  "restore_incumbent_only",
  "capture_incumbent_and_fork_session",
  "restore_incumbent_and_fork_session",
] as const;
export type CheckpointRatchetDisposition = (typeof CHECKPOINT_RATCHET_DISPOSITIONS)[number];

const GIT_TREE_OID_PATTERN = /^[0-9a-f]{40}$/;
const DEAD_END_LEDGER_VISIBLE_CAP = 12;

export interface DeadEndLedgerEntry {
  checkpoint_id: string;
  candidate_ref: string;
  todo_id: string | null;
  trigger: CheckpointRatchetTrigger;
  verification_passed: boolean;
  candidate_authoritative_value: number | null;
  candidate_proxy_value: number | null;
  restored_checkpoint_id: string;
  restored_tree_oid: string | null;
  restored_source_state_sha256: string;
  restored_authoritative_value: number;
  mechanism_family: string | null;
  summary: string | null;
}

export interface CounterfactualForkBrief {
  trigger: CheckpointRatchetTrigger;
  anchor_checkpoint_id: string;
  anchor_todo_id: string | null;
  anchor_tree_oid: string | null;
  anchor_source_state_sha256: string;
  anchor_authoritative_value: number;
  anchor_proxy_value: number | null;
  quarantined_proxy_candidates: string[];
  confirmed_elite_candidates: string[];
  dead_end_count: number;
  mandate: string;
  prompt_markdown: string;
}

export interface CheckpointRatchetDecision {
  schema_version: typeof CHECKPOINT_RATCHET_DECISION_SCHEMA;
  node_id: string;
  authoritative: ExploreMetricProfile;
  proxy: ExploreMetricProfile | null;
  ratchet_trigger: CheckpointRatchetTrigger;
  ratchet_disposition: CheckpointRatchetDisposition;
  should_capture_incumbent: boolean;
  should_restore_incumbent: boolean;
  should_fork_session: boolean;
  is_terminal_boundary: boolean;
  open_todos_remaining: number;
  plateau_status: TrajectoryPlateauStatus;
  recommended_meta_action: TrajectoryMetaAction;
  incumbent_checkpoint: {
    checkpoint_id: string | null;
    candidate_ref: string | null;
    todo_id: string | null;
    tree_oid: string | null;
    source_state_sha256: string | null;
    authoritative_value: number | null;
    proxy_value: number | null;
    mechanism_family: string | null;
  };
  latest_checkpoint: {
    checkpoint_id: string;
    candidate_ref: string;
    todo_id: string | null;
    tree_oid: string | null;
    source_state_sha256: string;
    verification_passed: boolean;
    authoritative_value: number | null;
    proxy_value: number | null;
    mechanism_family: string | null;
  };
  plateau_evaluation: TrajectoryPlateauEvaluation;
  new_dead_end_entry: DeadEndLedgerEntry | null;
  dead_end_ledger: {
    entries: DeadEndLedgerEntry[];
    omitted_entries: number;
  };
  counterfactual_fork_brief: CounterfactualForkBrief | null;
  scope_bound: true;
  advisory_only: true;
  grants_execution_authority: false;
}

interface NormalizedCheckpointObservation {
  checkpoint_id: string;
  candidate_ref: string;
  todo_id: string | null;
  tree_oid: string | null;
  source_state_sha256: string;
  verification_passed: boolean;
  authoritative_value: number | null;
  repeat_authoritative_values: number[];
  proxy_value: number | null;
  token_cost: number | null;
  mechanism_family: string | null;
  summary: string | null;
}

function optionalGitTreeOid(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null;
  const text = requireBoundedSingleLine(value, label, 40);
  if (!GIT_TREE_OID_PATTERN.test(text)) {
    throw new EffectRuntimeRequestError(`${label} requires a 40-character lowercase hex Git tree OID or null`);
  }
  return text;
}

function requiredStateSha256(value: unknown, label: string): string {
  const text = requireBoundedSingleLine(value, label, 64);
  if (!isValidContentSha256(text)) {
    throw new EffectRuntimeRequestError(`${label} requires a 64-character lowercase hex SHA-256 digest`);
  }
  return text;
}

function normalizeCheckpointObservation(value: unknown, index: number): NormalizedCheckpointObservation {
  const label = `checkpoints[${index}]`;
  const row = requireExactFields(
    value,
    [
      "checkpoint_id",
      "candidate_ref",
      "todo_id",
      "tree_oid",
      "source_state_sha256",
      "verification_passed",
      "authoritative_value",
      "repeat_authoritative_values",
      "proxy_value",
      "token_cost",
      "mechanism_family",
      "summary",
    ],
    ["checkpoint_id", "source_state_sha256", "verification_passed"],
    label,
  );
  if (typeof row.verification_passed !== "boolean") {
    throw new EffectRuntimeRequestError(`${label}.verification_passed requires a boolean`);
  }
  const checkpointId = requireOpaqueMethodologyRef(row.checkpoint_id, `${label}.checkpoint_id`);
  const candidateRef = row.candidate_ref === undefined || row.candidate_ref === null
    ? checkpointId
    : requireOpaqueMethodologyRef(row.candidate_ref, `${label}.candidate_ref`);
  const todoId = row.todo_id === undefined || row.todo_id === null
    ? null
    : requireOpaqueMethodologyRef(row.todo_id, `${label}.todo_id`);
  const repeatsRaw = row.repeat_authoritative_values;
  let repeats: number[] = [];
  if (repeatsRaw !== undefined && repeatsRaw !== null) {
    if (!Array.isArray(repeatsRaw) || repeatsRaw.length > 16) {
      throw new EffectRuntimeRequestError(`${label}.repeat_authoritative_values requires at most 16 finite numbers`);
    }
    repeats = repeatsRaw.map((v, rIdx) => {
      if (typeof v !== "number" || !Number.isFinite(v)) {
        throw new EffectRuntimeRequestError(`${label}.repeat_authoritative_values[${rIdx}] requires a finite number`);
      }
      return v;
    });
  }
  return {
    checkpoint_id: checkpointId,
    candidate_ref: candidateRef,
    todo_id: todoId,
    tree_oid: optionalGitTreeOid(row.tree_oid, `${label}.tree_oid`),
    source_state_sha256: requiredStateSha256(row.source_state_sha256, `${label}.source_state_sha256`),
    verification_passed: row.verification_passed,
    authoritative_value: optionalFiniteNumber(row.authoritative_value, `${label}.authoritative_value`),
    repeat_authoritative_values: repeats,
    proxy_value: optionalFiniteNumber(row.proxy_value, `${label}.proxy_value`),
    token_cost: optionalFiniteNumber(row.token_cost, `${label}.token_cost`, {nonNegative: true}),
    mechanism_family: row.mechanism_family === undefined || row.mechanism_family === null
      ? null
      : requireOpaqueMethodologyRef(row.mechanism_family, `${label}.mechanism_family`, 80),
    summary: row.summary === undefined || row.summary === null
      ? null
      : requireBoundedSingleLine(row.summary, `${label}.summary`, 240),
  };
}

function normalizePriorDeadEnds(value: unknown): DeadEndLedgerEntry[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > 64) {
    throw new EffectRuntimeRequestError("prior_dead_ends requires an array of at most 64 entries");
  }
  return value.map((item, idx) => {
    const label = `prior_dead_ends[${idx}]`;
    const row = requireExactFields(
      item,
      [
        "checkpoint_id",
        "candidate_ref",
        "todo_id",
        "trigger",
        "verification_passed",
        "candidate_authoritative_value",
        "candidate_proxy_value",
        "restored_checkpoint_id",
        "restored_tree_oid",
        "restored_source_state_sha256",
        "restored_authoritative_value",
        "mechanism_family",
        "summary",
      ],
      [
        "checkpoint_id",
        "candidate_ref",
        "trigger",
        "verification_passed",
        "restored_checkpoint_id",
        "restored_source_state_sha256",
        "restored_authoritative_value",
      ],
      label,
    );
    const triggerStr = String(row.trigger ?? "");
    if (!(CHECKPOINT_RATCHET_TRIGGERS as readonly string[]).includes(triggerStr)) {
      throw new EffectRuntimeRequestError(`${label}.trigger is unsupported`);
    }
    if (typeof row.verification_passed !== "boolean") {
      throw new EffectRuntimeRequestError(`${label}.verification_passed requires a boolean`);
    }
    const restoredVal = optionalFiniteNumber(row.restored_authoritative_value, `${label}.restored_authoritative_value`);
    if (restoredVal === null) {
      throw new EffectRuntimeRequestError(`${label}.restored_authoritative_value requires a finite number`);
    }
    return {
      checkpoint_id: requireOpaqueMethodologyRef(row.checkpoint_id, `${label}.checkpoint_id`),
      candidate_ref: requireOpaqueMethodologyRef(row.candidate_ref, `${label}.candidate_ref`),
      todo_id: row.todo_id === null || row.todo_id === undefined
        ? null
        : requireOpaqueMethodologyRef(row.todo_id, `${label}.todo_id`),
      trigger: triggerStr as CheckpointRatchetTrigger,
      verification_passed: row.verification_passed,
      candidate_authoritative_value: optionalFiniteNumber(
        row.candidate_authoritative_value,
        `${label}.candidate_authoritative_value`,
      ),
      candidate_proxy_value: optionalFiniteNumber(row.candidate_proxy_value, `${label}.candidate_proxy_value`),
      restored_checkpoint_id: requireOpaqueMethodologyRef(
        row.restored_checkpoint_id,
        `${label}.restored_checkpoint_id`,
      ),
      restored_tree_oid: optionalGitTreeOid(row.restored_tree_oid, `${label}.restored_tree_oid`),
      restored_source_state_sha256: requiredStateSha256(
        row.restored_source_state_sha256,
        `${label}.restored_source_state_sha256`,
      ),
      restored_authoritative_value: fmtMetric(restoredVal),
      mechanism_family: row.mechanism_family === null || row.mechanism_family === undefined
        ? null
        : requireOpaqueMethodologyRef(row.mechanism_family, `${label}.mechanism_family`, 80),
      summary: row.summary === null || row.summary === undefined
        ? null
        : requireBoundedSingleLine(row.summary, `${label}.summary`, 240),
    };
  });
}

function synthesizeFindingsFromCheckpoints(
  nodeId: string,
  authoritative: ExploreMetricProfile,
  proxy: ExploreMetricProfile | null,
  checkpoints: readonly NormalizedCheckpointObservation[],
): {
  findings: JsonObject[];
  tokenCosts: Record<string, number>;
  mechanismByCandidate: Record<string, string>;
} {
  const findings: JsonObject[] = [];
  const tokenCosts: Record<string, number> = {};
  const mechanismByCandidate: Record<string, string> = {};

  for (let i = 0; i < checkpoints.length; i++) {
    const cp = checkpoints[i]!;
    if (!cp.verification_passed) continue;
    if (cp.token_cost !== null && cp.token_cost > 0) {
      tokenCosts[cp.candidate_ref] = (tokenCosts[cp.candidate_ref] ?? 0) + cp.token_cost;
    }
    if (cp.mechanism_family !== null) {
      mechanismByCandidate[cp.candidate_ref] = cp.mechanism_family;
    }

    const measurements: JsonObject[] = [];
    const evidenceRef = `sha256:${cp.source_state_sha256}`;
    if (proxy !== null && cp.proxy_value !== null) {
      measurements.push({
        candidate_ref: cp.candidate_ref,
        metric: proxy.metric,
        value: cp.proxy_value,
        unit: proxy.unit,
        higher_is_better: proxy.higher_is_better,
        comparison_scope: proxy.comparison_scope,
        input_revision: proxy.input_revision,
        evaluation_ref: proxy.evaluation_ref,
        evidence_ref: evidenceRef,
      });
    }
    const authSamples =
      cp.repeat_authoritative_values.length > 0
        ? cp.repeat_authoritative_values
        : [cp.authoritative_value];
    for (const sample of authSamples) {
      measurements.push({
        candidate_ref: cp.candidate_ref,
        metric: authoritative.metric,
        value: sample,
        unit: authoritative.unit,
        higher_is_better: authoritative.higher_is_better,
        comparison_scope: authoritative.comparison_scope,
        input_revision: authoritative.input_revision,
        evaluation_ref: authoritative.evaluation_ref,
        evidence_ref: evidenceRef,
      });
    }
    if (measurements.length > 0) {
      findings.push({
        finding_id: `finding:${cp.checkpoint_id}:${i}`,
        node_id: nodeId,
        status: "confirmed",
        recorded_order: i,
        evidence_refs: [evidenceRef],
        measurements,
      });
    }
  }
  return {findings, tokenCosts, mechanismByCandidate};
}

function buildCounterfactualForkBrief(params: {
  trigger: CheckpointRatchetTrigger;
  anchor: NormalizedCheckpointObservation;
  authoritative: ExploreMetricProfile;
  proxy: ExploreMetricProfile | null;
  deadEnds: readonly DeadEndLedgerEntry[];
  quarantinedProxyCandidates: readonly string[];
  confirmedEliteCandidates: readonly string[];
}): CounterfactualForkBrief {
  const {
    trigger,
    anchor,
    authoritative,
    proxy,
    deadEnds,
    quarantinedProxyCandidates,
    confirmedEliteCandidates,
  } = params;
  const authVal = fmtMetric(anchor.authoritative_value!);
  const proxyVal = anchor.proxy_value === null ? null : fmtMetric(anchor.proxy_value);
  const mandate =
    trigger === "yardstick_cliff_or_reversal"
      ? "Proxy ranking diverged from authoritative validation (Goodhart/Yardstick cliff). Switch to a structurally distinct algorithmic or numerical mechanism and verify improvements on the authoritative validation profile—not only the fast proxy—before settling the next Todo."
      : "Local parameter or heuristic tweaks reached a self-calibrated trajectory plateau/regression. Switch to a structurally distinct algorithmic, combinatorial, or numerical mechanism family not listed in the dead-end exclusion ledger, and verify both correctness tests and authoritative metrics before settling each remaining Todo.";

  const ledgerLines = deadEnds.map((entry, idx) => {
    const authText = entry.candidate_authoritative_value === null
      ? "unscored"
      : `${authoritative.metric}=${entry.candidate_authoritative_value}`;
    const proxyText = proxy !== null && entry.candidate_proxy_value !== null
      ? `, ${proxy.metric}=${entry.candidate_proxy_value}`
      : "";
    const mechText = entry.mechanism_family ? ` [mechanism=${entry.mechanism_family}]` : "";
    const todoText = entry.todo_id ? ` (${entry.todo_id})` : "";
    return `${idx + 1}. ${entry.checkpoint_id}${todoText}${mechText}: trigger=${entry.trigger}, verification_passed=${entry.verification_passed}, ${authText}${proxyText} -> restored ${entry.restored_checkpoint_id} (${authoritative.metric}=${entry.restored_authoritative_value})`;
  });

  const promptParts = [
    `[LoopX 5-Stage Methodology Counterfactual Checkpoint Fork]`,
    `Trigger: ${trigger}`,
    `Active workspace pinned to verified incumbent checkpoint ${anchor.checkpoint_id}`
      + (anchor.todo_id ? ` (from ${anchor.todo_id})` : "")
      + `: ${authoritative.metric}=${authVal} ${authoritative.unit}`
      + (proxy !== null && proxyVal !== null ? `, ${proxy.metric}=${proxyVal} ${proxy.unit}` : "")
      + (anchor.tree_oid ? ` [tree=${anchor.tree_oid.slice(0, 12)}]` : "")
      + ".",
  ];
  if (quarantinedProxyCandidates.length > 0) {
    promptParts.push(
      `Quarantined proxy-overfit candidates: ${quarantinedProxyCandidates.join(", ")}.`,
    );
  }
  if (ledgerLines.length > 0) {
    promptParts.push("Empirical dead-end / plateau exclusion ledger:");
    for (const line of ledgerLines) promptParts.push(`  ${line}`);
  }
  promptParts.push(`Mandate: ${mandate}`);

  return {
    trigger,
    anchor_checkpoint_id: anchor.checkpoint_id,
    anchor_todo_id: anchor.todo_id,
    anchor_tree_oid: anchor.tree_oid,
    anchor_source_state_sha256: anchor.source_state_sha256,
    anchor_authoritative_value: authVal,
    anchor_proxy_value: proxyVal,
    quarantined_proxy_candidates: [...quarantinedProxyCandidates],
    confirmed_elite_candidates: [...confirmedEliteCandidates],
    dead_end_count: deadEnds.length,
    mandate,
    prompt_markdown: promptParts.join("\n"),
  };
}

export function evaluateCheckpointRatchetDecision(params: JsonObject): CheckpointRatchetDecision {
  const root = requireExactFields(
    params,
    [
      "schema_version",
      "node_id",
      "authoritative",
      "proxy",
      "checkpoints",
      "open_todos_remaining",
      "is_terminal_boundary",
      "min_stall_steps",
      "theoretical_bound",
      "calibration_repeats",
      "fork_on_verification_failure",
      "fork_on_incumbent_regression",
      "prior_dead_ends",
    ],
    ["node_id", "authoritative", "checkpoints"],
    "checkpoint ratchet evaluation request",
  );
  if (root.schema_version !== undefined && root.schema_version !== CHECKPOINT_RATCHET_DECISION_SCHEMA) {
    throw new EffectRuntimeRequestError("unsupported checkpoint ratchet decision schema");
  }
  const nodeId = requireOpaqueMethodologyRef(root.node_id, "node_id");
  const authoritative = normalizeExploreMetricProfile(root.authoritative, "authoritative profile");
  const proxy = root.proxy === null || root.proxy === undefined
    ? null
    : normalizeExploreMetricProfile(root.proxy, "proxy profile");

  if (!Array.isArray(root.checkpoints) || root.checkpoints.length < 1 || root.checkpoints.length > 256) {
    throw new EffectRuntimeRequestError("checkpoints requires 1 to 256 settled checkpoint observations");
  }
  const checkpoints = root.checkpoints.map((item, idx) => normalizeCheckpointObservation(item, idx));
  const seenCpIds = new Set<string>();
  for (const cp of checkpoints) {
    if (seenCpIds.has(cp.checkpoint_id)) {
      throw new EffectRuntimeRequestError(`duplicate checkpoint_id: ${cp.checkpoint_id}`);
    }
    seenCpIds.add(cp.checkpoint_id);
  }

  const openTodosRemaining = root.open_todos_remaining === undefined || root.open_todos_remaining === null
    ? 0
    : Number(root.open_todos_remaining);
  if (!Number.isSafeInteger(openTodosRemaining) || openTodosRemaining < 0) {
    throw new EffectRuntimeRequestError("open_todos_remaining requires a non-negative integer");
  }
  if (root.is_terminal_boundary !== undefined && typeof root.is_terminal_boundary !== "boolean") {
    throw new EffectRuntimeRequestError("is_terminal_boundary requires a boolean");
  }
  const isTerminal = root.is_terminal_boundary !== undefined
    ? root.is_terminal_boundary
    : openTodosRemaining === 0;
  const minStallSteps = root.min_stall_steps === undefined || root.min_stall_steps === null
    ? 2
    : Number(root.min_stall_steps);
  if (!Number.isSafeInteger(minStallSteps) || minStallSteps < 2 || minStallSteps > 16) {
    throw new EffectRuntimeRequestError("min_stall_steps requires an integer in 2..16");
  }
  if (root.fork_on_verification_failure !== undefined && typeof root.fork_on_verification_failure !== "boolean") {
    throw new EffectRuntimeRequestError("fork_on_verification_failure requires a boolean");
  }
  if (root.fork_on_incumbent_regression !== undefined && typeof root.fork_on_incumbent_regression !== "boolean") {
    throw new EffectRuntimeRequestError("fork_on_incumbent_regression requires a boolean");
  }
  const forkOnVerificationFailure = root.fork_on_verification_failure ?? true;
  const forkOnIncumbentRegression = root.fork_on_incumbent_regression ?? false;
  const priorDeadEnds = normalizePriorDeadEnds(root.prior_dead_ends);

  const {findings, tokenCosts, mechanismByCandidate} = synthesizeFindingsFromCheckpoints(
    nodeId,
    authoritative,
    proxy,
    checkpoints,
  );

  const plateauEval = evaluateTrajectoryPlateau({
    node_id: nodeId,
    authoritative: authoritative as unknown as JsonObject,
    proxy: proxy as unknown as JsonObject | null,
    findings,
    min_stall_steps: minStallSteps,
    ...(root.theoretical_bound !== undefined ? {theoretical_bound: root.theoretical_bound} : {}),
    ...(root.calibration_repeats !== undefined ? {calibration_repeats: root.calibration_repeats} : {}),
    ...(Object.keys(tokenCosts).length > 0 ? {token_costs_by_candidate: tokenCosts} : {}),
  });

  // Compute unrounded noise clearance directly from plateau calibration or exact deterministic 0.
  const noiseClearance = plateauEval.calibration.noise_clearance;
  const util = (v: number) => (authoritative.higher_is_better ? v : -v);
  const proxyUtil = proxy ? (v: number) => (proxy.higher_is_better ? v : -v) : null;

  // Walk checkpoints in chronological order to identify the exact verified incumbent checkpoint
  // and consecutive non-advancing turns (including broken/unscored attempts after an incumbent).
  let incumbent: NormalizedCheckpointObservation | null = null;
  let nonAdvancingSinceIncumbent = 0;
  for (const cp of checkpoints) {
    if (!cp.verification_passed || cp.authoritative_value === null) {
      if (incumbent !== null) nonAdvancingSinceIncumbent += 1;
      continue;
    }
    if (incumbent === null) {
      incumbent = cp;
      nonAdvancingSinceIncumbent = 0;
      continue;
    }
    const deltaU = util(cp.authoritative_value) - util(incumbent.authoritative_value!);
    const advances = noiseClearance > 0 ? deltaU > noiseClearance : deltaU > 0;
    if (advances) {
      incumbent = cp;
      nonAdvancingSinceIncumbent = 0;
    } else {
      nonAdvancingSinceIncumbent += 1;
    }
  }

  const latest = checkpoints[checkpoints.length - 1]!;
  let trigger: CheckpointRatchetTrigger = "none";
  let disposition: CheckpointRatchetDisposition = "continue_probing";
  let shouldCaptureIncumbent = false;
  let shouldRestoreIncumbent = false;
  let shouldForkSession = false;

  if (incumbent === null) {
    trigger = latest.verification_passed ? "awaiting_authoritative_score" : "initial_verification_failed";
    disposition = "continue_without_incumbent";
  } else if (latest.checkpoint_id === incumbent.checkpoint_id) {
    shouldCaptureIncumbent = true;
    // Check if this latest micro-advance triggered self-calibrated tail plateau decay.
    if (plateauEval.plateau_status === "self_calibrated_plateau" && !isTerminal) {
      trigger = "self_calibrated_tail_plateau";
      shouldForkSession = true;
      disposition = "capture_incumbent_and_fork_session";
    } else if (plateauEval.plateau_status === "yardstick_cliff_or_reversal" && !isTerminal) {
      trigger = "yardstick_cliff_or_reversal";
      shouldForkSession = true;
      disposition = "capture_incumbent_and_fork_session";
    } else {
      trigger = "none";
      disposition = "capture_new_incumbent";
    }
  } else if (!latest.verification_passed) {
    trigger = "verification_gate_failed";
    shouldRestoreIncumbent = true;
    shouldForkSession = !isTerminal && forkOnVerificationFailure;
    disposition = shouldForkSession ? "restore_incumbent_and_fork_session" : "restore_incumbent_only";
  } else if (latest.authoritative_value === null) {
    if (isTerminal) {
      trigger = "terminal_unscored_restore_incumbent";
      shouldRestoreIncumbent = true;
      disposition = "restore_incumbent_only";
    } else if (nonAdvancingSinceIncumbent >= minStallSteps) {
      trigger = "self_calibrated_plateau";
      shouldRestoreIncumbent = true;
      shouldForkSession = true;
      disposition = "restore_incumbent_and_fork_session";
    } else {
      trigger = "awaiting_authoritative_score";
      disposition = "continue_probing";
    }
  } else {
    const authDrop = util(incumbent.authoritative_value!) - util(latest.authoritative_value);
    const regressedBeyondNoise = noiseClearance > 0 ? authDrop > noiseClearance : authDrop > 0;
    const regressedAny = authDrop > 0;
    const twoPointProxyCliff =
      proxyUtil !== null &&
      incumbent.proxy_value !== null &&
      latest.proxy_value !== null &&
      proxyUtil(latest.proxy_value) >= proxyUtil(incumbent.proxy_value) &&
      regressedBeyondNoise;

    if (plateauEval.plateau_status === "yardstick_cliff_or_reversal" || twoPointProxyCliff) {
      trigger = "yardstick_cliff_or_reversal";
      shouldRestoreIncumbent = true;
      shouldForkSession = !isTerminal;
      disposition = shouldForkSession ? "restore_incumbent_and_fork_session" : "restore_incumbent_only";
    } else if (
      plateauEval.plateau_status === "self_calibrated_plateau" ||
      (nonAdvancingSinceIncumbent >= minStallSteps && plateauEval.plateau_status !== "noise_limited_micro_gains")
    ) {
      trigger = "self_calibrated_plateau";
      shouldRestoreIncumbent = true;
      shouldForkSession = !isTerminal;
      disposition = shouldForkSession ? "restore_incumbent_and_fork_session" : "restore_incumbent_only";
    } else if (isTerminal && regressedAny) {
      trigger = "terminal_incumbent_ratchet_guard";
      shouldRestoreIncumbent = true;
      shouldForkSession = false;
      disposition = "restore_incumbent_only";
    } else if (plateauEval.plateau_status === "incumbent_regression") {
      trigger = "incumbent_regression";
      shouldRestoreIncumbent = true;
      shouldForkSession = !isTerminal && forkOnIncumbentRegression;
      disposition = shouldForkSession ? "restore_incumbent_and_fork_session" : "restore_incumbent_only";
    } else if (plateauEval.plateau_status === "noise_limited_micro_gains") {
      trigger = "noise_limited_micro_gains";
      disposition = "verify_micro_gain";
    } else {
      trigger = "none";
      disposition = "continue_probing";
    }
  }

  let newDeadEnd: DeadEndLedgerEntry | null = null;
  if (
    incumbent !== null &&
    (shouldRestoreIncumbent || shouldForkSession) &&
    trigger !== "none"
  ) {
    newDeadEnd = {
      checkpoint_id: latest.checkpoint_id,
      candidate_ref: latest.candidate_ref,
      todo_id: latest.todo_id,
      trigger,
      verification_passed: latest.verification_passed,
      candidate_authoritative_value:
        latest.authoritative_value === null ? null : fmtMetric(latest.authoritative_value),
      candidate_proxy_value:
        latest.proxy_value === null ? null : fmtMetric(latest.proxy_value),
      restored_checkpoint_id: incumbent.checkpoint_id,
      restored_tree_oid: incumbent.tree_oid,
      restored_source_state_sha256: incumbent.source_state_sha256,
      restored_authoritative_value: fmtMetric(incumbent.authoritative_value!),
      mechanism_family: latest.mechanism_family,
      summary: latest.summary,
    };
  }

  const mergedLedgerMap = new Map<string, DeadEndLedgerEntry>();
  for (const entry of priorDeadEnds) {
    mergedLedgerMap.set(entry.checkpoint_id, entry);
  }
  if (newDeadEnd !== null) {
    mergedLedgerMap.set(newDeadEnd.checkpoint_id, newDeadEnd);
  }
  const allDeadEnds = [...mergedLedgerMap.values()];
  const boundedDeadEnds = projectBoundedMethodologyItems(
    [...allDeadEnds].reverse(),
    DEAD_END_LEDGER_VISIBLE_CAP,
  );
  const visibleDeadEnds = boundedDeadEnds.visible.reverse();

  let quarantinedProxyCandidates: string[] = [];
  let confirmedEliteCandidates: string[] = [];
  if (shouldForkSession && findings.length >= 2) {
    try {
      const evo = evaluateEvolutionaryPopulation({
        node_id: nodeId,
        authoritative: authoritative as unknown as JsonObject,
        proxy: proxy as unknown as JsonObject | null,
        findings,
        ...(Object.keys(mechanismByCandidate).length > 0
          ? {mechanism_by_candidate: mechanismByCandidate}
          : {}),
      });
      quarantinedProxyCandidates = evo.proxy_quarantine.map(q => q.candidate_ref);
      confirmedEliteCandidates = evo.elites.map(e => e.candidate_ref);
    } catch {
      // Evolutionary population enrichment is optional when fewer than 2 confirmed elites exist.
    }
  }

  const forkBrief =
    shouldForkSession && incumbent !== null
      ? buildCounterfactualForkBrief({
          trigger,
          anchor: incumbent,
          authoritative,
          proxy,
          deadEnds: visibleDeadEnds,
          quarantinedProxyCandidates,
          confirmedEliteCandidates,
        })
      : null;

  return assertMethodologyOperatorOutput("checkpoint_ratchet", {
    schema_version: CHECKPOINT_RATCHET_DECISION_SCHEMA,
    node_id: nodeId,
    authoritative,
    proxy,
    ratchet_trigger: trigger,
    ratchet_disposition: disposition,
    should_capture_incumbent: shouldCaptureIncumbent,
    should_restore_incumbent: shouldRestoreIncumbent,
    should_fork_session: shouldForkSession,
    is_terminal_boundary: isTerminal,
    open_todos_remaining: openTodosRemaining,
    plateau_status: plateauEval.plateau_status,
    recommended_meta_action: plateauEval.recommended_meta_action,
    incumbent_checkpoint: {
      checkpoint_id: incumbent?.checkpoint_id ?? null,
      candidate_ref: incumbent?.candidate_ref ?? null,
      todo_id: incumbent?.todo_id ?? null,
      tree_oid: incumbent?.tree_oid ?? null,
      source_state_sha256: incumbent?.source_state_sha256 ?? null,
      authoritative_value:
        incumbent === null || incumbent.authoritative_value === null
          ? null
          : fmtMetric(incumbent.authoritative_value),
      proxy_value:
        incumbent === null || incumbent.proxy_value === null
          ? null
          : fmtMetric(incumbent.proxy_value),
      mechanism_family: incumbent?.mechanism_family ?? null,
    },
    latest_checkpoint: {
      checkpoint_id: latest.checkpoint_id,
      candidate_ref: latest.candidate_ref,
      todo_id: latest.todo_id,
      tree_oid: latest.tree_oid,
      source_state_sha256: latest.source_state_sha256,
      verification_passed: latest.verification_passed,
      authoritative_value:
        latest.authoritative_value === null ? null : fmtMetric(latest.authoritative_value),
      proxy_value: latest.proxy_value === null ? null : fmtMetric(latest.proxy_value),
      mechanism_family: latest.mechanism_family,
    },
    plateau_evaluation: plateauEval,
    new_dead_end_entry: newDeadEnd,
    dead_end_ledger: {
      entries: visibleDeadEnds,
      omitted_entries: boundedDeadEnds.omitted_count,
    },
    counterfactual_fork_brief: forkBrief,
    scope_bound: true,
    advisory_only: true,
    grants_execution_authority: false,
  } as unknown as JsonObject) as unknown as CheckpointRatchetDecision;
}
