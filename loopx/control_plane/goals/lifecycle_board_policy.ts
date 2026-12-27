/**
 * TypeScript single-authority policy for the read-only cross-Goal lifecycle
 * board (`global_goal_lifecycle_board_v0`).
 *
 * Python owns public-safety text/identity validation and registry roster
 * extraction; this module owns membership filtering, schema-gap accounting,
 * per-Goal row normalization/dedup, operator phase ranking, cross-Goal phase /
 * guard / milestone rollups, agent/phase page filtering, and pagination in one
 * O(1) runtime crossing.
 */

import { stripPythonWhitespace } from "../coordination/python_whitespace.ts";
import { DELIVERY_OUTCOMES, isMaterialDeliveryOutcome, isProgressDeliveryOutcome } from "../work_items/delivery_outcome.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  type JsonObject,
} from "../runtime_decode.ts";

export const GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA =
  "goal_lifecycle_board_policy_request_v0";
export const GOAL_LIFECYCLE_BOARD_POLICY_RESULT_SCHEMA =
  "goal_lifecycle_board_policy_result_v0";

export const GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION =
  "global_goal_lifecycle_board_v0";
export const GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION =
  "global_goal_lifecycle_gap_v0";
export const GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION =
  "goal_artifact_lifecycle_projection_v0";

export const PHASE_WAITING_OWNER = "waiting_owner";
export const PHASE_QUALIFYING = "qualifying";
export const PHASE_STARTING = "starting";
export const PHASE_CLOSING = "closing";
export const PHASE_CLOSED = "closed";
export const UNKNOWN_PHASE = "unknown";
export const GAP_PROJECTION_NOT_DERIVED = "projection_not_derived";

// Display order only; a Goal moves between phases without a durable transition.
export const PHASE_ORDER = [
  PHASE_WAITING_OWNER,
  PHASE_QUALIFYING,
  PHASE_STARTING,
  PHASE_CLOSING,
  PHASE_CLOSED,
] as const;

const PHASE_ORDER_SET = new Set<string>(PHASE_ORDER);
const PHASE_RANK = new Map<string, number>(
  PHASE_ORDER.map((phase, index) => [phase, index]),
);

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function arrayOfObjects(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isPlainObject);
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter(
    (item): item is string => typeof item === "string" && item.length > 0,
  );
}

function unicodeCompare(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function isValidProjection(value: unknown): value is JsonObject {
  if (!isPlainObject(value)) return false;
  return (
    value.schema_version === GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION &&
    Array.isArray(value.milestones)
  );
}

function buildGapRow(goalId: string, reason: string): JsonObject {
  return {
    schema_version: GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION,
    goal_id: goalId,
    projection_status: "unavailable",
    reason,
  };
}

function buildGoalRow(
  goalId: string,
  projection: JsonObject,
  goalEntry: JsonObject,
): JsonObject {
  const guards = arrayOfObjects(projection.guards);
  const openGuards = guards.filter((guard) => guard.blocked === true);
  const milestones = arrayOfObjects(projection.milestones);
  const reached = milestones.filter((milestone) => milestone.reached === true);
  const transitions = arrayOfObjects(projection.next_transitions);

  const seenGuards = new Set<string>();
  const openGuardRows: JsonObject[] = [];
  for (const guard of openGuards) {
    const id = nonEmptyString(guard.id) ?? "unnamed_guard";
    const kind = nonEmptyString(guard.kind) ?? "unknown";
    const owner = nonEmptyString(guard.owner) ?? "unowned";
    const key = JSON.stringify([id, kind, owner]);
    if (seenGuards.has(key)) continue;
    seenGuards.add(key);
    openGuardRows.push({ id, kind, owner });
  }

  const phase = nonEmptyString(projection.lifecycle_phase) ?? UNKNOWN_PHASE;
  const reachedIds: string[] = [];
  const seenReached = new Set<string>();
  for (const item of reached) {
    const label = nonEmptyString(item.id);
    if (label !== null && !seenReached.has(label)) {
      seenReached.add(label);
      reachedIds.push(label);
    }
  }

  let nextTransition: JsonObject | null = null;
  if (transitions.length > 0) {
    const first = transitions[0];
    nextTransition = {
      target_phase: nonEmptyString(first.target_phase) ?? UNKNOWN_PHASE,
      precondition: nonEmptyString(first.precondition),
      reason_codes: stringList(first.reason_codes),
    };
  }

  return {
    goal_id: goalId,
    goal_status: nonEmptyString(goalEntry.goal_status),
    activation_state: nonEmptyString(goalEntry.activation_state),
    lifecycle_phase: phase,
    projection_status: "derived",
    milestones_reached_count: reachedIds.length,
    milestones_total_count: milestones.length,
    milestones_reached: reachedIds,
    guards_open_count: openGuardRows.length,
    guards_open: openGuardRows,
    next_transition: nextTransition,
  };
}

export function projectGlobalGoalLifecycleBoard(rawParams: JsonObject): JsonObject {
  const rawLimit = rawParams.limit;
  if (
    typeof rawLimit !== "number" ||
    !Number.isInteger(rawLimit)
  ) {
    throw new EffectRuntimeRequestError("limit must be an integer");
  }
  const boundedLimit = Math.max(1, rawLimit);

  if (!Array.isArray(rawParams.goals)) {
    throw new EffectRuntimeRequestError("goals must be an array");
  }
  let goals = rawParams.goals.map((entry, index) =>
    requireJsonObject(entry, `goals[${index}]`),
  );

  if (rawParams.member_goal_ids !== null && rawParams.member_goal_ids !== undefined) {
    if (!Array.isArray(rawParams.member_goal_ids)) {
      throw new EffectRuntimeRequestError("member_goal_ids must be an array or null");
    }
    const memberSet = new Set(
      rawParams.member_goal_ids.filter(
        (item): item is string => typeof item === "string",
      ),
    );
    goals = goals.filter((goal) => {
      const goalId = nonEmptyString(goal.goal_id);
      if (goalId === null) return true;
      const rawId = typeof goal.raw_goal_id === "string" ? goal.raw_goal_id : goalId;
      return memberSet.has(rawId);
    });
  }

  const agentScopeRequested = rawParams.agent_scope_requested === true;
  const requestedAgents = stringList(rawParams.requested_agents);

  const rows: JsonObject[] = [];
  const gaps: JsonObject[] = [];
  const scopedGoalIds = new Set<string>();
  let unidentified = 0;

  for (const goal of goals) {
    const goalId = nonEmptyString(goal.goal_id);
    if (goalId !== null) {
      const roster = new Set(stringList(goal.registered_agents));
      if (
        !agentScopeRequested ||
        requestedAgents.some((agent) => roster.has(agent))
      ) {
        scopedGoalIds.add(goalId);
      }
    }
    if (goalId === null) {
      unidentified += 1;
      continue;
    }
    if (!isValidProjection(goal.projection)) {
      gaps.push(buildGapRow(goalId, GAP_PROJECTION_NOT_DERIVED));
      continue;
    }
    rows.push(buildGoalRow(goalId, goal.projection, goal));
  }

  rows.sort((left, right) => {
    const leftPhase = String(left.lifecycle_phase ?? "");
    const rightPhase = String(right.lifecycle_phase ?? "");
    const leftRank = PHASE_RANK.get(leftPhase) ?? PHASE_ORDER.length;
    const rightRank = PHASE_RANK.get(rightPhase) ?? PHASE_ORDER.length;
    if (leftRank !== rightRank) return leftRank - rightRank;
    return unicodeCompare(String(left.goal_id ?? ""), String(right.goal_id ?? ""));
  });

  const phaseCountsMap = new Map<string, number>();
  for (const row of rows) {
    const phase = String(row.lifecycle_phase);
    phaseCountsMap.set(phase, (phaseCountsMap.get(phase) ?? 0) + 1);
  }
  const extraPhases = Array.from(phaseCountsMap.keys())
    .filter((phase) => !PHASE_ORDER_SET.has(phase))
    .sort(unicodeCompare);
  const rollupPhases = [
    ...PHASE_ORDER.filter((phase) => (phaseCountsMap.get(phase) ?? 0) > 0),
    ...extraPhases,
  ];
  const phasesSummary = rollupPhases.map((phase) => ({
    lifecycle_phase: phase,
    goal_count: phaseCountsMap.get(phase) ?? 0,
    goal_ids: rows
      .filter((row) => row.lifecycle_phase === phase)
      .map((row) => String(row.goal_id)),
  }));

  const guardRollup = new Map<string, { kind: string; owner: string; goals: Set<string> }>();
  const milestoneRollup = new Map<string, Set<string>>();
  for (const row of rows) {
    const goalId = String(row.goal_id);
    for (const guard of arrayOfObjects(row.guards_open)) {
      const kind = String(guard.kind);
      const owner = String(guard.owner);
      const key = JSON.stringify([kind, owner]);
      let entry = guardRollup.get(key);
      if (!entry) {
        entry = { kind, owner, goals: new Set<string>() };
        guardRollup.set(key, entry);
      }
      entry.goals.add(goalId);
    }
    for (const milestone of stringList(row.milestones_reached)) {
      let reachedGoals = milestoneRollup.get(milestone);
      if (!reachedGoals) {
        reachedGoals = new Set<string>();
        milestoneRollup.set(milestone, reachedGoals);
      }
      reachedGoals.add(goalId);
    }
  }

  const guardsSummary = Array.from(guardRollup.values())
    .sort(
      (left, right) =>
        right.goals.size - left.goals.size ||
        unicodeCompare(left.kind, right.kind) ||
        unicodeCompare(left.owner, right.owner),
    )
    .map((entry) => ({
      kind: entry.kind,
      owner: entry.owner,
      blocked_goal_count: entry.goals.size,
      blocked_goal_ids: Array.from(entry.goals).sort(unicodeCompare),
    }));

  const milestonesSummary = Array.from(milestoneRollup.entries())
    .sort((left, right) => unicodeCompare(left[0], right[0]))
    .map(([milestoneId, reachedGoals]) => ({
      milestone_id: milestoneId,
      reached_goal_count: reachedGoals.size,
      reached_goal_ids: Array.from(reachedGoals).sort(unicodeCompare),
    }));

  const wantedSet = new Set(stringList(rawParams.phases));
  const pageRows = rows.filter(
    (row) =>
      (!agentScopeRequested || scopedGoalIds.has(String(row.goal_id))) &&
      (wantedSet.size === 0 || wantedSet.has(String(row.lifecycle_phase))),
  );
  const pageGaps = gaps.filter(
    (gap) => !agentScopeRequested || scopedGoalIds.has(String(gap.goal_id)),
  );
  const returnedRows = pageRows.slice(0, boundedLimit);

  const phaseCountsObj: JsonObject = {};
  for (const [phase, count] of phaseCountsMap.entries()) {
    phaseCountsObj[phase] = count;
  }

  return {
    schema_version: GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION,
    summary: {
      goals_inspected: rows.length + gaps.length + unidentified,
      goals_with_projection: rows.length,
      goals_without_projection: gaps.length,
      goals_without_identity: unidentified,
      agent_scope_goal_count: agentScopeRequested
        ? scopedGoalIds.size
        : rows.length + gaps.length,
      filtered_goal_count: pageRows.length,
      returned_goal_count: returnedRows.length,
      blocked_goal_count: rows.filter(
        (row) => typeof row.guards_open_count === "number" && row.guards_open_count > 0,
      ).length,
      phase_counts: phaseCountsObj,
      truncated: pageRows.length > returnedRows.length,
      phase_filter: wantedSet.size > 0 ? Array.from(wantedSet).sort(unicodeCompare) : [],
      agent_filter: requestedAgents,
      agent_scope_requested: agentScopeRequested,
    },
    phases: phasesSummary,
    guards: guardsSummary,
    milestones: milestonesSummary,
    goals: returnedRows,
    gaps: pageGaps,
    complete: gaps.length === 0 && unidentified === 0,
  };
}

export const GUARD_KIND_OWNER_DECISION = "owner_decision";
export const GUARD_KIND_EVIDENCE = "evidence_precondition";

const TERMINAL_GOAL_STATUSES = new Set<string>([
  "closed",
  "retired",
  "archived",
  "done",
  "complete",
]);

function isNonEmptyObject(value: unknown): value is JsonObject {
  return isPlainObject(value) && Object.keys(value).length > 0;
}

function arrayOfNonEmptyObjects(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isNonEmptyObject);
}

function isClosedGoalStatus(status: unknown): boolean {
  if (typeof status !== "string") return false;
  return TERMINAL_GOAL_STATUSES.has(stripPythonWhitespace(status).toLowerCase());
}

export function projectEvidenceMilestones(runs: JsonObject[]): JsonObject[] {
  const milestones: JsonObject[] = [];
  const seen = new Set<string>();
  for (const record of runs) {
    const token = typeof record.delivery_outcome === "string"
      ? stripPythonWhitespace(record.delivery_outcome) : null;
    const outcome = DELIVERY_OUTCOMES.find(value => value === token) ?? null;
    if (!isMaterialDeliveryOutcome(outcome)) {
      continue;
    }
    const milestoneId = outcome;
    if (seen.has(milestoneId)) {
      continue;
    }
    seen.add(milestoneId);
    const reference = nonEmptyString(record.evidence_ref);
    milestones.push({
      id: milestoneId,
      label: nonEmptyString(record.recommended_action) ?? milestoneId,
      reached: isProgressDeliveryOutcome(outcome),
      reached_evidence_refs: reference !== null ? [reference] : [],
      source: "evidence",
    });
  }
  return milestones;
}

export function projectLifecycleGuards(
  observation: JsonObject,
  explicitGaps: JsonObject[] | null,
  defaultAgentId: string | null,
): JsonObject[] {
  const guards: JsonObject[] = [];
  for (const record of arrayOfNonEmptyObjects(observation.guards)) {
    guards.push({
      id: nonEmptyString(record.todo_id) ?? "operator_gate",
      kind: GUARD_KIND_OWNER_DECISION,
      blocked: true,
      owner:
        nonEmptyString(record.owner) ??
        (record.kind === "user_gate" ? "user" : "controller"),
      decision_scope: nonEmptyString(record.decision_scope),
      evidence_required: record.evidence_required === true,
      blocks_agent: nonEmptyString(record.blocks_agent),
    });
  }
  const gapRows =
    explicitGaps !== null
      ? explicitGaps.filter(isNonEmptyObject)
      : arrayOfNonEmptyObjects(observation.acceptance_gaps);
  for (const record of gapRows) {
    const gapAgentId = nonEmptyString(record.resolved_agent_id);
    guards.push({
      id: nonEmptyString(record.kind) ?? "acceptance_gap",
      kind: GUARD_KIND_EVIDENCE,
      blocked: true,
      owner: "agent",
      decision_scope: null,
      evidence_required: true,
      agent_id: gapAgentId ?? defaultAgentId,
    });
  }
  return guards;
}

export function projectLifecyclePhase(
  goalStatus: unknown,
  guards: JsonObject[],
  milestones: JsonObject[],
  agentOpenCount: unknown,
  workMustAttempt: boolean,
): string {
  if (isClosedGoalStatus(goalStatus)) {
    return PHASE_CLOSED;
  }
  if (guards.some((guard) => guard.kind === GUARD_KIND_OWNER_DECISION)) {
    return PHASE_WAITING_OWNER;
  }
  if (guards.length > 0 || workMustAttempt) {
    return PHASE_QUALIFYING;
  }
  if (typeof agentOpenCount !== "number" || !Number.isInteger(agentOpenCount)) {
    return milestones.length > 0 || guards.length > 0
      ? PHASE_QUALIFYING
      : PHASE_STARTING;
  }
  if (milestones.length === 0 && agentOpenCount === 0) {
    return PHASE_STARTING;
  }
  const unreached = milestones.some((milestone) => milestone.reached !== true);
  if (agentOpenCount === 0 && !unreached) {
    return PHASE_CLOSING;
  }
  return PHASE_QUALIFYING;
}

export function projectNextTransitions(
  goalStatus: unknown,
  phase: string,
  guards: JsonObject[],
  milestones: JsonObject[],
  workLane: string | null,
  workNextAction: string | null,
  observation: JsonObject,
): JsonObject[] {
  const blocking = guards.filter((guard) => guard.blocked === true);
  if (isClosedGoalStatus(goalStatus)) {
    return [];
  }
  if (blocking.length > 0) {
    return [
      {
        target_phase: phase,
        precondition: blocking.some(
          (guard) => guard.kind === GUARD_KIND_OWNER_DECISION,
        )
          ? "resolve the open owner decision"
          : "produce the required evidence",
        reason_codes: ["guard_open"],
      },
    ];
  }
  if (workLane !== null) {
    return [
      {
        target_phase: PHASE_QUALIFYING,
        precondition: workNextAction ?? "advance the selected lane",
        reason_codes: ["work_lane_selected"],
      },
    ];
  }
  if (milestones.some((milestone) => milestone.reached !== true)) {
    return [
      {
        target_phase: PHASE_QUALIFYING,
        precondition: "reach the unreached acceptance milestones with evidence",
        reason_codes: ["milestone_unreached"],
      },
    ];
  }
  if (phase === PHASE_CLOSING) {
    // v0 readout never recommends a terminal transition, even if a future
    // producer marks acceptance_assessed=true or coverage="complete".
    const rawMissing = Array.isArray(observation.missing_sources)
      ? observation.missing_sources
      : [];
    const unobserved = rawMissing
      .map((source) => nonEmptyString(source))
      .filter((source): source is string => source !== null);
    let precondition = "verify the declared acceptance with its existing owner";
    if (unobserved.length > 0) {
      precondition += `; this readout could not observe ${unobserved.join(", ")}`;
    }
    return [
      {
        target_phase: PHASE_CLOSING,
        precondition,
        reason_codes: ["no_open_agent_work", "acceptance_unverified"],
      },
    ];
  }
  return [];
}

export function projectGoalArtifactLifecycle(rawFacts: JsonObject): JsonObject {
  const observation = requireJsonObject(rawFacts.observation, "lifecycle observation");
  const explicitGaps = Array.isArray(rawFacts.explicit_acceptance_gaps)
    ? arrayOfObjects(rawFacts.explicit_acceptance_gaps)
    : null;
  const defaultAgentId = nonEmptyString(rawFacts.agent_id);
  const milestones = projectEvidenceMilestones(
    arrayOfObjects(rawFacts.milestone_runs),
  );
  const guards = projectLifecycleGuards(observation, explicitGaps, defaultAgentId);
  const workMustAttempt = rawFacts.work_must_attempt === true;
  const workLane = nonEmptyString(rawFacts.work_lane);
  const workNextAction = nonEmptyString(rawFacts.work_next_action);
  const phase = projectLifecyclePhase(
    rawFacts.goal_status,
    guards,
    milestones,
    rawFacts.agent_open_count,
    workMustAttempt,
  );

  return {
    schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
    goal_id: nonEmptyString(rawFacts.goal_id) ?? "unknown",
    lifecycle_phase: phase,
    milestones,
    guards,
    next_transitions: projectNextTransitions(
      rawFacts.goal_status,
      phase,
      guards,
      milestones,
      workLane,
      workNextAction,
      observation,
    ),
  };
}

export function evaluateGoalLifecycleBoardPolicy(rawRequest: unknown): JsonObject {
  const request = requireJsonObject(
    rawRequest,
    "goal.lifecycle_board.project params",
  );
  if (request.schema_version !== GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "Goal lifecycle board policy request schema mismatch",
    );
  }
  if ("artifact_inputs" in request) {
    if (!Array.isArray(request.artifact_inputs) || "goals" in request) {
      throw new EffectRuntimeRequestError("Expected an unambiguous lifecycle batch");
    }
    return {
      schema_version: GOAL_LIFECYCLE_BOARD_POLICY_RESULT_SCHEMA,
      projections: request.artifact_inputs.map(input =>
        projectGoalArtifactLifecycle(requireJsonObject(input, "lifecycle input"))),
    };
  }
  return {
    schema_version: GOAL_LIFECYCLE_BOARD_POLICY_RESULT_SCHEMA,
    board: projectGlobalGoalLifecycleBoard(request),
  };
}
