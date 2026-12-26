/**
 * TypeScript single-authority policy for read-only Goal artifact lifecycle
 * projections (`goal_artifact_lifecycle_projection_v0`).
 *
 * Composes `projectGoalAcceptanceObservation` in-process so multi-goal status
 * attachment runs in a single O(1) runtime crossing without duplicating
 * acceptance-observation or delivery-outcome policy.
 */

import { stripPythonWhitespace } from "../coordination/python_whitespace.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  requireStringLiteral,
  type JsonObject,
} from "../runtime_decode.ts";
import {
  DELIVERY_OUTCOMES,
  isMaterialDeliveryOutcome,
  isProgressDeliveryOutcome,
  type DeliveryOutcome,
} from "../work_items/delivery_outcome.ts";
import { projectGoalAcceptanceObservation } from "./acceptance_observation_policy.ts";
import {
  GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
  PHASE_CLOSED,
  PHASE_CLOSING,
  PHASE_QUALIFYING,
  PHASE_STARTING,
  PHASE_WAITING_OWNER,
} from "./lifecycle_board_policy.ts";

export {
  GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
  PHASE_CLOSED,
  PHASE_CLOSING,
  PHASE_QUALIFYING,
  PHASE_STARTING,
  PHASE_WAITING_OWNER,
};

export const GOAL_ARTIFACT_LIFECYCLE_POLICY_REQUEST_SCHEMA =
  "goal_artifact_lifecycle_policy_request_v0";
export const GOAL_ARTIFACT_LIFECYCLE_POLICY_RESULT_SCHEMA =
  "goal_artifact_lifecycle_policy_result_v0";

export const GUARD_KIND_OWNER_DECISION = "owner_decision";
export const GUARD_KIND_EVIDENCE = "evidence_precondition";

const TERMINAL_GOAL_STATUSES = new Set<string>([
  "closed",
  "retired",
  "archived",
  "done",
  "complete",
]);

const POLICY_OPERATIONS = ["project", "project_batch"] as const;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isNonEmptyObject(value: unknown): value is JsonObject {
  return isPlainObject(value) && Object.keys(value).length > 0;
}

function arrayOfObjects(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isPlainObject);
}

function arrayOfNonEmptyObjects(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isNonEmptyObject);
}

function optionalText(value: unknown): string | null {
  if (typeof value !== "string") return null;
  return value.length > 0 ? value : null;
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") {
    return value !== 0 && !Number.isNaN(value);
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (isPlainObject(value)) {
    return Object.keys(value).length > 0;
  }
  return true;
}

function isClosedGoalStatus(status: unknown): boolean {
  if (typeof status !== "string") return false;
  return TERMINAL_GOAL_STATUSES.has(stripPythonWhitespace(status).toLowerCase());
}

function normalizeDeliveryOutcome(value: unknown): DeliveryOutcome | null {
  if (typeof value !== "string") return null;
  const trimmed = stripPythonWhitespace(value);
  if (!trimmed) return null;
  return (DELIVERY_OUTCOMES as readonly string[]).includes(trimmed)
    ? (trimmed as DeliveryOutcome)
    : null;
}

export function projectEvidenceMilestones(runs: JsonObject[]): JsonObject[] {
  const milestones: JsonObject[] = [];
  const seen = new Set<string>();
  for (const record of runs) {
    const outcome = normalizeDeliveryOutcome(record.delivery_outcome);
    if (outcome === null || !isMaterialDeliveryOutcome(outcome)) {
      continue;
    }
    const milestoneId = outcome;
    if (seen.has(milestoneId)) {
      continue;
    }
    seen.add(milestoneId);
    const reference = optionalText(record.evidence_ref);
    milestones.push({
      id: milestoneId,
      label: optionalText(record.recommended_action) ?? milestoneId,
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
      id: optionalText(record.todo_id) ?? "operator_gate",
      kind: GUARD_KIND_OWNER_DECISION,
      blocked: true,
      owner:
        optionalText(record.owner) ??
        (record.kind === "user_gate" ? "user" : "controller"),
      decision_scope: optionalText(record.decision_scope),
      evidence_required: isPythonTruthy(record.evidence_required),
      blocks_agent: optionalText(record.blocks_agent),
    });
  }
  const gapRows =
    explicitGaps !== null
      ? explicitGaps.filter(isNonEmptyObject)
      : arrayOfNonEmptyObjects(observation.acceptance_gaps);
  for (const record of gapRows) {
    const gapAgentId = Object.prototype.hasOwnProperty.call(
      record,
      "resolved_agent_id",
    )
      ? optionalText(record.resolved_agent_id)
      : optionalText(record.agent_id) ?? optionalText(record.owner);
    guards.push({
      id: optionalText(record.kind) ?? "acceptance_gap",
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
      .map((source) => optionalText(source))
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
  let observation: JsonObject;
  if (isPlainObject(rawFacts.precomputed_observation)) {
    observation = rawFacts.precomputed_observation;
  } else if (isPlainObject(rawFacts.acceptance_facts)) {
    observation = projectGoalAcceptanceObservation(rawFacts.acceptance_facts);
  } else {
    throw new EffectRuntimeRequestError(
      "goal must include acceptance_facts or precomputed_observation",
    );
  }

  const explicitGaps = Array.isArray(rawFacts.explicit_acceptance_gaps)
    ? arrayOfObjects(rawFacts.explicit_acceptance_gaps)
    : null;
  const defaultAgentId = optionalText(rawFacts.agent_id);
  const milestones = projectEvidenceMilestones(
    arrayOfObjects(rawFacts.milestone_runs),
  );
  const guards = projectLifecycleGuards(observation, explicitGaps, defaultAgentId);
  const workMustAttempt = rawFacts.work_must_attempt === true;
  const workLane = optionalText(rawFacts.work_lane);
  const workNextAction = optionalText(rawFacts.work_next_action);
  const phase = projectLifecyclePhase(
    rawFacts.goal_status,
    guards,
    milestones,
    rawFacts.agent_open_count,
    workMustAttempt,
  );

  return {
    schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
    goal_id: optionalText(rawFacts.goal_id) ?? "unknown",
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

export function evaluateGoalArtifactLifecyclePolicy(
  rawRequest: unknown,
): JsonObject {
  const request = requireJsonObject(
    rawRequest,
    "goal.artifact_lifecycle.project params",
  );
  if (
    request.schema_version !== GOAL_ARTIFACT_LIFECYCLE_POLICY_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      "Goal artifact lifecycle policy request schema mismatch",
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
      schema_version: GOAL_ARTIFACT_LIFECYCLE_POLICY_RESULT_SCHEMA,
      operation,
      projection: projectGoalArtifactLifecycle(goal),
    };
  }
  if (!Array.isArray(request.goals)) {
    throw new EffectRuntimeRequestError("goals must be an array");
  }
  const projections = request.goals.map((entry, index) =>
    projectGoalArtifactLifecycle(requireJsonObject(entry, `goals[${index}]`)),
  );
  return {
    schema_version: GOAL_ARTIFACT_LIFECYCLE_POLICY_RESULT_SCHEMA,
    operation,
    projections,
  };
}
