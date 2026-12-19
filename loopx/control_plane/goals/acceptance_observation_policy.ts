/**
 * TypeScript single-authority policy for read-only Goal acceptance observations
 * (`goal_acceptance_observation_projection_v0`).
 *
 * Python owns public-safety redaction (`validate_public_safe_value` /
 * `public_safe_compact_text`) and supplies bounded sanitized facts; this module
 * owns historical progress assembly, per-agent gap formatting, user/operator
 * guard precedence, AcceptanceTree turn-guidance selection, missing-source
 * accounting, truncation, and batch projection in one O(1) runtime crossing.
 */

import {
  compactPythonWhitespace,
  isPythonWhitespaceCode,
} from "../coordination/python_whitespace.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  requireStringLiteral,
  type JsonObject,
} from "../runtime_decode.ts";

export const GOAL_ACCEPTANCE_OBSERVATION_POLICY_REQUEST_SCHEMA =
  "goal_acceptance_observation_policy_request_v0";
export const GOAL_ACCEPTANCE_OBSERVATION_POLICY_RESULT_SCHEMA =
  "goal_acceptance_observation_policy_result_v0";
export const GOAL_ACCEPTANCE_OBSERVATION_SCHEMA_VERSION =
  "goal_acceptance_observation_projection_v0";
export const OBSERVATION_LIMIT = 12;

// Historical observations, never acceptance milestones or completion authority.
export const OBSERVED_LIFECYCLE_FLAGS = new Set<string>([
  "connected",
  "mapped",
  "refreshed",
  "adapter_inspected",
  "run_recorded",
  "reward_judged",
  "operator_approved",
  "controller_ready",
]);

const INFEASIBLE_BUDGET_STATUSES = new Set<string>([
  "deadline_infeasible",
  "token_infeasible",
  "eval_slot_infeasible",
]);

const VIABLE_ROUTE_DISPOSITIONS = new Set<string>([
  "probe_then_decide",
  "viable_direct_continuation",
  "upside_tail_only",
]);

const ACTION_BRANCH = "branch_counterfactual_architecture_from_best_checkpoint";
const ACTION_PROBE = "probe_counterfactual_mechanism_before_switching";
const ACTION_RETAIN = "retain_verified_checkpoint_budget_exhausted";

const ACTION_RANK: Readonly<Record<string, number>> = {
  [ACTION_BRANCH]: 0,
  [ACTION_PROBE]: 1,
  [ACTION_RETAIN]: 2,
};

const BUDGET_STATUS_RANK: Readonly<Record<string, number>> = {
  feasible: 0,
  feasible_with_unknown_bounds: 1,
  unknown_budget_bounds: 2,
};

const POLICY_OPERATIONS = ["project", "project_batch"] as const;
const PASSTHROUGH_GAP_KEYS = [
  "reason_code",
  "component_checks",
  "resolution_hint",
] as const;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asObject(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function arrayOfObjects(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isPlainObject);
}

function stringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

function rstripPythonWhitespace(value: string): string {
  let end = value.length;
  while (end > 0 && isPythonWhitespaceCode(value.charCodeAt(end - 1))) {
    end -= 1;
  }
  return end === value.length ? value : value.slice(0, end);
}

function compactTextLimit(value: unknown, limit = 420): string | null {
  if (typeof value !== "string") return null;
  const compact = compactPythonWhitespace(value);
  if (!compact) return null;
  const chars = Array.from(compact);
  if (chars.length <= limit) return compact;
  const prefix = rstripPythonWhitespace(
    chars.slice(0, Math.max(0, limit - 1)).join(""),
  );
  return `${prefix}\u2026`;
}

function optionalText(value: unknown): string | null {
  if (typeof value !== "string") return null;
  return value.length > 0 ? value : null;
}

function trimTrailingDecimalZeros(value: string): string {
  if (!value.includes(".")) return value;
  let end = value.length;
  while (end > 0 && value[end - 1] === "0") {
    end -= 1;
  }
  if (end > 0 && value[end - 1] === ".") {
    end -= 1;
  }
  return value.slice(0, end);
}

/** Match Python `{value:g}` general float formatting (6 significant digits). */
export function formatPythonGeneralNumber(value: number): string {
  if (!Number.isFinite(value)) return String(value);
  if (value === 0) return Object.is(value, -0) ? "-0" : "0";
  const sign = value < 0 ? "-" : "";
  const abs = Math.abs(value);
  const expStr = abs.toExponential(5);
  const eIdx = expStr.indexOf("e");
  const mantissaStr = expStr.slice(0, eIdx);
  const exp = Number.parseInt(expStr.slice(eIdx + 1), 10);
  const digits = mantissaStr.replace(".", "");
  if (exp >= -4 && exp < 6) {
    let fixed: string;
    if (exp < 0) {
      fixed = `0.${"0".repeat(-exp - 1)}${digits}`;
    } else if (exp >= digits.length - 1) {
      fixed = `${digits}${"0".repeat(exp - (digits.length - 1))}`;
    } else {
      fixed = `${digits.slice(0, exp + 1)}.${digits.slice(exp + 1)}`;
    }
    return `${sign}${trimTrailingDecimalZeros(fixed)}`;
  }
  const trimmedMantissa = trimTrailingDecimalZeros(mantissaStr);
  const expSign = exp >= 0 ? "+" : "-";
  const expDigits = String(Math.abs(exp)).padStart(2, "0");
  return `${sign}${trimmedMantissa}e${expSign}${expDigits}`;
}

export function resolveMetricBudgetAction(
  budgetFeasibility: JsonObject,
  fallbackAction: string | null = null,
): string {
  const rec = compactTextLimit(budgetFeasibility.recommended_action);
  if (rec === ACTION_BRANCH || rec === ACTION_PROBE || rec === ACTION_RETAIN) {
    return rec;
  }
  const status = compactTextLimit(budgetFeasibility.status);
  const swDisp = compactTextLimit(budgetFeasibility.switch_mechanism_disposition);
  const probeDisp = compactTextLimit(budgetFeasibility.bounded_probe_disposition);
  if (swDisp === "probe_then_decide") {
    return ACTION_PROBE;
  }
  if (
    swDisp === "reject_infeasible" ||
    swDisp === "dominated_by_baseline" ||
    (status !== null && INFEASIBLE_BUDGET_STATUSES.has(status))
  ) {
    if (
      (probeDisp !== null && VIABLE_ROUTE_DISPOSITIONS.has(probeDisp)) ||
      budgetFeasibility.reversible_probe_feasible === true
    ) {
      return ACTION_PROBE;
    }
    return ACTION_RETAIN;
  }
  if (fallbackAction === ACTION_PROBE || fallbackAction === ACTION_RETAIN) {
    return fallbackAction;
  }
  return ACTION_BRANCH;
}

export function selectStalledMetricAndAction(
  guidance: JsonObject,
  stalledRows: JsonObject[],
): { row: JsonObject; action: string } {
  const topRec = compactTextLimit(guidance.recommended_action);
  if (stalledRows.length === 0) {
    return { row: {}, action: resolveMetricBudgetAction({}, topRec) };
  }
  interface ScoredRow {
    actionRank: number;
    primaryRank: number;
    feasRank: number;
    idKey: string;
    row: JsonObject;
    action: string;
  }
  const scored: ScoredRow[] = stalledRows.map((row, idx) => {
    const bf = asObject(row.budget_feasibility);
    const action = resolveMetricBudgetAction(
      bf,
      stalledRows.length === 1 ? topRec : null,
    );
    const st = compactTextLimit(bf.status) ?? "";
    const pst = compactTextLimit(bf.bounded_probe_status) ?? "";
    const feasRank = Object.prototype.hasOwnProperty.call(BUDGET_STATUS_RANK, st)
      ? BUDGET_STATUS_RANK[st]
      : pst === "feasible"
        ? 3
        : pst === "feasible_with_unknown_bounds"
          ? 4
          : 5;
    const idKey =
      compactTextLimit(row.id) ?? `~${String(idx).padStart(4, "0")}`;
    return {
      actionRank: Object.prototype.hasOwnProperty.call(ACTION_RANK, action)
        ? ACTION_RANK[action]
        : 2,
      primaryRank: row.primary === true ? 0 : 1,
      feasRank,
      idKey,
      row,
      action,
    };
  });
  scored.sort(
    (left, right) =>
      left.actionRank - right.actionRank ||
      left.primaryRank - right.primaryRank ||
      left.feasRank - right.feasRank ||
      (left.idKey < right.idKey ? -1 : left.idKey > right.idKey ? 1 : 0),
  );
  const bestAction = scored[0].action;
  const selectedId = compactTextLimit(guidance.selected_metric_id);
  if (selectedId !== null) {
    for (const candidate of scored) {
      if (
        compactTextLimit(candidate.row.id) === selectedId &&
        candidate.action === bestAction
      ) {
        return { row: candidate.row, action: candidate.action };
      }
    }
  }
  return { row: scored[0].row, action: bestAction };
}

function appendTreeGuidanceObservations(
  guidance: JsonObject,
  gaps: JsonObject[],
  guards: JsonObject[],
): void {
  const gKind = guidance.kind;
  if (gKind === "blocked_m1_prerequisite") {
    const reason =
      guidance.failing_gate_ids_unsafe === true
        ? null
        : compactTextLimit(
            `Prerequisite GateNode failed (${
              optionalText(guidance.failing_gate_ids_text) ?? "unverified"
            }); metric ratchet promotion is voided`,
          );
    gaps.push({
      kind: "acceptance_tree_m1_gate_failed",
      owner: null,
      observed_at: null,
      source: "acceptance_tree",
      reason_code: "prerequisite_gate_failed",
      reason,
      evidence_required:
        "Repair failing prerequisite GateNodes and rerun `loopx goal-acceptance run-tree`",
    });
    return;
  }
  if (gKind === "noise_limited_micro_gains") {
    const probeRef =
      compactTextLimit(guidance.first_noise_probe_candidate_ref) ?? "candidate";
    gaps.push({
      kind: "acceptance_tree_noise_limited_gain",
      owner: null,
      observed_at: null,
      source: "acceptance_tree",
      reason_code: "paired_abba_repeat_verification_recommended",
      reason: compactTextLimit(
        `Micro-gain on ${probeRef} fell within empirical noise floor; L4 branching held`,
      ),
      resolution_hint:
        "Re-verify candidate with paired_abba (--baseline-cwd) or repeat measurements before advancing ratchet",
      evidence_required: null,
    });
    return;
  }
  if (gKind === "stalled_l4_branching") {
    const stalledRows = arrayOfObjects(guidance.stalled_metrics);
    const { row: selectedSm, action: l4Action } = selectStalledMetricAndAction(
      guidance,
      stalledRows,
    );
    const bestRef =
      compactTextLimit(selectedSm.best_candidate_ref) ?? "best_checkpoint";
    const plateauReason = compactTextLimit(selectedSm.plateau_reason);
    const deadEnds = stringArray(selectedSm.dead_end_exclusions)
      .map((entry) => compactTextLimit(entry))
      .filter((entry): entry is string => entry !== null);
    const bf = asObject(selectedSm.budget_feasibility);
    const bfStatus = compactTextLimit(bf.status);
    const reasonText =
      plateauReason === "token_roi_collapsed"
        ? "Marginal Token-ROI collapsed below self-calibrated step floor"
        : "Metric trajectory reached a noise-cleared self-calibrated plateau";
    let reasonCode: string;
    const hintParts: string[] = [];
    if (l4Action === ACTION_RETAIN) {
      reasonCode = "l4_branching_budget_infeasible";
      hintParts.push(
        `Retain verified checkpoint ${bestRef} and stop unconfirmable mechanism branching`,
      );
      if (bfStatus !== null && bfStatus !== "unknown_budget_bounds") {
        hintParts.push(`budget feasibility: ${bfStatus}`);
      }
      const workWindow = bf.remaining_work_window_minutes;
      if (typeof workWindow === "number" && Number.isFinite(workWindow)) {
        hintParts.push(
          `remaining work window: ${formatPythonGeneralNumber(workWindow)}m`,
        );
      }
      if (deadEnds.length > 0) {
        hintParts.push(`recorded dead-ends (${deadEnds.slice(0, 4).join(", ")})`);
      }
    } else if (l4Action === ACTION_PROBE) {
      reasonCode = "l4_bounded_probe_recommended";
      if (bfStatus !== null && INFEASIBLE_BUDGET_STATUSES.has(bfStatus)) {
        hintParts.push(
          `Full mechanism switch exceeds remaining budget (${bfStatus}); run a bounded diagnostic probe from verified checkpoint ${bestRef}`,
        );
      } else {
        hintParts.push(
          `Run a reversible diagnostic probe from verified checkpoint ${bestRef} before committing to a counterfactual mechanism switch`,
        );
      }
      if (deadEnds.length > 0) {
        hintParts.push(
          `exclude dead-end candidates (${deadEnds.slice(0, 4).join(", ")})`,
        );
      }
      if (
        bfStatus !== null &&
        bfStatus !== "unknown_budget_bounds" &&
        !INFEASIBLE_BUDGET_STATUSES.has(bfStatus)
      ) {
        hintParts.push(`budget feasibility: ${bfStatus}`);
      }
    } else {
      reasonCode = "l4_counterfactual_branching_recommended";
      hintParts.push(
        `Branch a counterfactual architecture family from verified checkpoint ${bestRef}`,
      );
      if (deadEnds.length > 0) {
        hintParts.push(
          `exclude dead-end candidates (${deadEnds.slice(0, 4).join(", ")})`,
        );
      }
      if (bfStatus !== null && bfStatus !== "unknown_budget_bounds") {
        hintParts.push(`budget feasibility: ${bfStatus}`);
      }
    }
    gaps.push({
      kind: "acceptance_tree_l4_stall",
      owner: null,
      observed_at: null,
      source: "acceptance_tree",
      reason_code: reasonCode,
      reason: compactTextLimit(reasonText),
      resolution_hint: compactTextLimit(hintParts.join("; ")),
      evidence_required: null,
    });
    return;
  }
  if (gKind === "awaiting_owner_gate") {
    const pog = asObject(guidance.pending_owner_gate);
    const reason =
      pog.gate_id_unsafe === true
        ? null
        : compactTextLimit(
            `Pending Owner Gate (${
              optionalText(pog.gate_id_text) ?? "relaxation"
            }) requires local Owner approval`,
          );
    guards.push({
      kind: "acceptance_tree_owner_gate",
      todo_id: null,
      owner: null,
      blocks_agent: compactTextLimit(pog.requested_by_agent_id),
      reason,
      evidence_required:
        "Resolve pending AcceptanceTree Owner Gate via Workbench or `resolve-tree-gate`",
      decision_scope: "acceptance_tree:owner_gate",
    });
  }
}

export function projectGoalAcceptanceObservation(rawFacts: JsonObject): JsonObject {
  const goalId = optionalText(rawFacts.goal_id) ?? "unknown";
  const historicalProgress: JsonObject[] = [];
  const seenFlags = new Set<string>();
  for (const entry of arrayOfObjects(rawFacts.run_lifecycle_entries)) {
    const observedAt = optionalText(entry.observed_at);
    const runId = optionalText(entry.run_id);
    for (const flag of stringArray(entry.lifecycle_flags)) {
      if (!OBSERVED_LIFECYCLE_FLAGS.has(flag) || seenFlags.has(flag)) continue;
      seenFlags.add(flag);
      historicalProgress.push({
        kind: flag,
        observed_at: observedAt,
        source: "run_history",
        evidence_refs: runId !== null ? [runId] : [],
      });
    }
  }
  for (const flag of stringArray(rawFacts.legacy_lifecycle_flags)) {
    if (OBSERVED_LIFECYCLE_FLAGS.has(flag) && !seenFlags.has(flag)) {
      seenFlags.add(flag);
      historicalProgress.push({
        kind: flag,
        observed_at: null,
        source: "legacy_lifecycle_flags",
        evidence_refs: [],
      });
    }
  }

  const gaps: JsonObject[] = [];
  for (const rawGap of arrayOfObjects(rawFacts.agent_gaps)) {
    const isVisionGap = rawGap.raw_kind === "vision_acceptance_gap";
    const reason =
      isVisionGap && rawGap.patch_has_replan_trigger_summary === true
        ? optionalText(rawGap.patch_replan_trigger_summary)
        : optionalText(rawGap.gap_replan_trigger_summary);
    const evidenceRequired = isVisionGap
      ? optionalText(rawGap.patch_acceptance_summary)
      : optionalText(rawGap.gap_acceptance_summary);
    const source =
      typeof rawGap.source === "string" && rawGap.source.length > 0
        ? rawGap.source
        : "latest_agent_vision";
    const gapRecord: JsonObject = {
      kind: optionalText(rawGap.kind) ?? "acceptance_gap",
      owner: optionalText(rawGap.owner),
      reason,
      evidence_required: evidenceRequired,
      observed_at: optionalText(rawGap.observed_at),
      source,
    };
    for (const key of PASSTHROUGH_GAP_KEYS) {
      if (Object.prototype.hasOwnProperty.call(rawGap, key)) {
        gapRecord[key] = rawGap[key];
      }
    }
    gaps.push(gapRecord);
  }

  const guards: JsonObject[] = [];
  for (const todo of arrayOfObjects(rawFacts.user_gate_todos)) {
    const status = Object.prototype.hasOwnProperty.call(todo, "status")
      ? todo.status
      : "open";
    if (status !== "open" && status !== "blocked") continue;
    guards.push({
      kind: "user_gate",
      todo_id: optionalText(todo.todo_id),
      owner: null,
      blocks_agent: optionalText(todo.blocks_agent),
      reason: optionalText(todo.reason),
      evidence_required: optionalText(todo.evidence_required),
      decision_scope: optionalText(todo.decision_scope),
    });
  }
  const opGate = asObject(rawFacts.operator_gate_candidate);
  const waitingOn = opGate.waiting_on;
  if (
    (waitingOn === "controller" || waitingOn === "user_or_controller") &&
    guards.length === 0
  ) {
    guards.push({
      kind: "operator_gate",
      todo_id: null,
      blocks_agent: null,
      owner: optionalText(opGate.owner),
      reason: optionalText(opGate.reason),
      evidence_required: optionalText(opGate.evidence_required),
      decision_scope: null,
    });
  }

  const missingSources: string[] = [];
  if (rawFacts.has_item !== true) missingSources.push("attention_queue");
  if (rawFacts.has_agents !== true) missingSources.push("agent_vision");
  if (rawFacts.todo_projection_gap === true) {
    missingSources.push("todo_projection");
  }
  if (rawFacts.stale_latest_run_warning === true) {
    missingSources.push("current_run");
  }

  if (isPlainObject(rawFacts.turn_guidance)) {
    appendTreeGuidanceObservations(rawFacts.turn_guidance, gaps, guards);
  }

  const hasItem = rawFacts.has_item === true;
  const hasCoverage =
    hasItem ||
    rawFacts.has_runs === true ||
    rawFacts.has_semantic_contexts === true;

  return {
    schema_version: GOAL_ACCEPTANCE_OBSERVATION_SCHEMA_VERSION,
    goal_id: goalId,
    read_only: true,
    acceptance_assessed: false,
    coverage: hasCoverage ? "partial" : "unavailable",
    missing_sources: missingSources,
    truncated:
      gaps.length > OBSERVATION_LIMIT || guards.length > OBSERVATION_LIMIT,
    historical_progress: historicalProgress.slice(0, OBSERVATION_LIMIT),
    acceptance_gaps: gaps.slice(0, OBSERVATION_LIMIT),
    guards: guards.slice(0, OBSERVATION_LIMIT),
    next_action: optionalText(rawFacts.next_action),
    next_action_source: hasItem ? "attention_queue" : null,
  };
}

export function evaluateGoalAcceptanceObservationPolicy(
  rawRequest: unknown,
): JsonObject {
  const request = requireJsonObject(
    rawRequest,
    "goal.acceptance_observation.project params",
  );
  if (
    request.schema_version !== GOAL_ACCEPTANCE_OBSERVATION_POLICY_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      "Goal acceptance observation policy request schema mismatch",
    );
  }
  const operation = requireStringLiteral(
    request.operation,
    POLICY_OPERATIONS,
    "operation",
    "operation must be 'project' or 'project_batch'",
  );
  if (operation === "project") {
    const goal = requireJsonObject(request.goal, "goal");
    return {
      schema_version: GOAL_ACCEPTANCE_OBSERVATION_POLICY_RESULT_SCHEMA,
      operation,
      observation: projectGoalAcceptanceObservation(goal),
    };
  }
  if (!Array.isArray(request.goals)) {
    throw new EffectRuntimeRequestError("goals must be an array");
  }
  const observations = request.goals.map((entry, index) =>
    projectGoalAcceptanceObservation(
      requireJsonObject(entry, `goals[${index}]`),
    ),
  );
  return {
    schema_version: GOAL_ACCEPTANCE_OBSERVATION_POLICY_RESULT_SCHEMA,
    operation,
    observations,
  };
}
