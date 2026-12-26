/**
 * TypeScript single-authority policy for goal-frontier outcome continuity:
 * per-agent material-outcome vision checkpoint lookup, missing-checkpoint and
 * outcome-checkpoint acceptance-gap evaluation, and completed-Todo chain
 * checkpoint cadence.
 */

import {
  compactPythonWhitespace,
  stripPythonWhitespace,
} from "../../coordination/python_whitespace.ts";
import type { JsonObject, JsonValue } from "../../effect_program.ts";
import { EffectRuntimeRequestError } from "../../effect_runtime_errors.ts";
import { qualifySettlementHistory } from "../../quota/settlement_phase.ts";
import {
  jsonObject,
  requireJsonObject,
  requireNonEmptyString,
} from "../../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../../runtime_timestamp.ts";
import { MATERIAL_DELIVERY_OUTCOMES } from "../../work_items/delivery_outcome.ts";
import { goalVisionStateIsClosed } from "../vision_checkpoint.ts";

export const GOAL_OUTCOME_CONTINUITY_REQUEST_SCHEMA =
  "goal_outcome_continuity_policy_request_v0";
export const GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA =
  "goal_outcome_continuity_policy_result_v0";

export const VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER =
  "vision_outcome_checkpoint_required";
export const VISION_CHECKPOINT_MISSING_TRIGGER = "vision_checkpoint_missing";
export const DEFAULT_COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD = 5;

const OUTCOME_CHECKPOINT_REASON_CLAIM_MISSING = "final_outcome_claim_missing";
const OUTCOME_CHECKPOINT_REASON_INCOMPLETE =
  "final_outcome_checkpoint_incomplete";

const MATERIAL_OUTCOME_SET: ReadonlySet<string> = new Set(
  MATERIAL_DELIVERY_OUTCOMES,
);
const CONTINUATION_OUTCOMES: ReadonlySet<string> = new Set([
  "continue",
  "no_change",
  "replan",
]);
const REQUIRED_PATH_OUTCOMES: readonly string[] = [
  "continue",
  "no_change",
  "replan",
];
const TODO_AGENT_CLAIM_PATTERN = /^[a-z][a-z0-9_.:@-]{0,79}$/;

function pythonTruthyString(value: unknown): string {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return "";
  }
  if (Array.isArray(value) && value.length === 0) return "";
  if (typeof value === "object" && Object.keys(value as Record<string, unknown>).length === 0) {
    return "";
  }
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "";
  if (typeof value === "number") return String(value);
  return String(value);
}

function sliceCodePoints(text: string, limit: number): string {
  if (text.length <= limit) return text;
  let hasSurrogate = false;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdfff) {
      hasSurrogate = true;
      break;
    }
  }
  if (!hasSurrogate) return text.slice(0, limit);
  return Array.from(text).slice(0, limit).join("");
}

function compactText(value: unknown, limit: number): string | null {
  const raw = pythonTruthyString(value);
  if (!raw) return null;
  const compacted = compactPythonWhitespace(raw);
  if (!compacted) return null;
  return sliceCodePoints(compacted, limit);
}

function strippedText(value: unknown): string {
  const raw = pythonTruthyString(value);
  return raw ? stripPythonWhitespace(raw) : "";
}

function dictField(value: JsonObject, key: string): JsonObject {
  return jsonObject(value[key]) ?? {};
}

function normalizeTodoClaimedBy(value: unknown): string | null {
  const raw = pythonTruthyString(value);
  if (!raw) return null;
  const candidate = compactPythonWhitespace(raw).toLowerCase().replaceAll(" ", "-");
  return candidate && TODO_AGENT_CLAIM_PATTERN.test(candidate) ? candidate : null;
}

function isoTimestampMicros(value: unknown): bigint | null {
  const text = strippedText(value);
  if (!text) return null;
  return parseTodoTimestampMicros(text, false);
}

function runHistoryGoal(
  statusPayload: JsonObject,
  goalId: string,
): JsonObject | null {
  const runHistory = dictField(statusPayload, "run_history");
  const goals = Array.isArray(runHistory.goals) ? runHistory.goals : [];
  for (const item of goals) {
    const entry = jsonObject(item);
    if (entry !== null && pythonTruthyString(entry.id) === goalId) {
      return entry;
    }
  }
  return null;
}

function latestRunsForGoal(
  statusPayload: JsonObject,
  goalId: string,
): JsonObject[] {
  const goal = runHistoryGoal(statusPayload, goalId);
  const latestRuns = goal !== null && Array.isArray(goal.latest_runs)
    ? goal.latest_runs
    : [];
  const out: JsonObject[] = [];
  for (const item of latestRuns) {
    const run = jsonObject(item);
    if (run !== null) out.push(run);
  }
  return out;
}

function outcomeCheckpointRunsForGoal(
  statusPayload: JsonObject,
  goalId: string,
  agentId: string | null,
): JsonObject[] {
  const goal = runHistoryGoal(statusPayload, goalId);
  const semanticHistory = goal !== null ? jsonObject(goal.semantic_history) : null;
  if (agentId && semanticHistory !== null) {
    const contexts = Array.isArray(semanticHistory.agents)
      ? semanticHistory.agents
      : [];
    let matchedContext: JsonObject | null = null;
    for (const item of contexts) {
      const entry = jsonObject(item);
      if (entry !== null && strippedText(entry.agent_id) === agentId) {
        matchedContext = entry;
        break;
      }
    }
    const checkpointRun = matchedContext !== null
      ? jsonObject(matchedContext.latest_outcome_vision_checkpoint_run)
      : null;
    return checkpointRun !== null ? [checkpointRun] : [];
  }
  const runs = latestRunsForGoal(statusPayload, goalId);
  const administrative = new Set(
    qualifySettlementHistory(runs, null).accepted_indexes,
  );
  return runs.filter((_, index) => !administrative.has(index));
}

export function outcomeVisionCheckpointFromRun(
  run: JsonObject,
  goalId: string,
  agentId: string | null,
): JsonObject | null {
  const checkpoint = jsonObject(run.vision_checkpoint);
  if (checkpoint === null) return null;
  const checkpointAgentId = strippedText(
    checkpoint.agent_id || run.agent_id || "",
  );
  if (agentId && checkpointAgentId !== agentId) return null;
  if (!agentId && checkpointAgentId) return null;

  const rawTriggers = Array.isArray(checkpoint.triggers)
    ? checkpoint.triggers
    : [];
  let hasMaterialOutcome = false;
  for (const trigger of rawTriggers) {
    const entry = jsonObject(trigger);
    if (entry !== null && strippedText(entry.kind) === "material_delivery_outcome") {
      hasMaterialOutcome = true;
      break;
    }
  }
  if (!hasMaterialOutcome) return null;

  const result: JsonObject = {
    schema_version: (checkpoint.schema_version ?? null) as JsonValue,
    goal_id: goalId,
    agent_id: (checkpointAgentId || agentId) as JsonValue,
    required: checkpoint.required === true,
    satisfied: checkpoint.satisfied === true,
    decision: (checkpoint.decision ?? null) as JsonValue,
    triggers: (Array.isArray(checkpoint.triggers) ? checkpoint.triggers : []) as JsonValue,
    generated_at: (run.generated_at ?? null) as JsonValue,
  };
  const continuityBasis = jsonObject(checkpoint.continuity_basis);
  if (continuityBasis !== null) {
    result.continuity_basis = { ...continuityBasis };
  }
  const runVision = jsonObject(run.agent_vision);
  if (runVision !== null) {
    result.qualification_agent_vision = {
      agent_id: (runVision.agent_id || checkpointAgentId) as JsonValue,
      state: (runVision.state ?? null) as JsonValue,
      vision_patch: dictField(runVision, "vision_patch"),
      path_delta: dictField(runVision, "path_delta"),
      generated_at: (run.generated_at ?? null) as JsonValue,
    };
  }
  return result;
}

export function latestOutcomeVisionCheckpointFromStatusPayload(
  statusPayload: JsonObject,
  goalId: string,
  agentId: string | null,
): JsonObject | null {
  for (const run of outcomeCheckpointRunsForGoal(statusPayload, goalId, agentId)) {
    const checkpoint = outcomeVisionCheckpointFromRun(run, goalId, agentId);
    if (checkpoint !== null) return checkpoint;
  }
  return null;
}

export function acceptanceGapsFromVisionCheckpoint(
  checkpoint: JsonObject | null,
): JsonObject[] {
  if (checkpoint === null) return [];
  const rawTriggers = Array.isArray(checkpoint.triggers)
    ? checkpoint.triggers
    : [];
  const triggerKinds: string[] = [];
  for (const trigger of rawTriggers) {
    const entry = jsonObject(trigger);
    const kind = entry !== null ? strippedText(entry.kind) : "";
    if (kind) triggerKinds.push(kind);
  }
  const triggerText = triggerKinds.slice(0, 3).join(", ") || "required vision checkpoint";
  const missingBaseline = checkpoint.missing_baseline === true;
  const gap: JsonObject = {
    kind: VISION_CHECKPOINT_MISSING_TRIGGER,
    source: "latest_vision_checkpoint",
    agent_id: (checkpoint.agent_id ?? null) as JsonValue,
    decision: (checkpoint.decision ?? null) as JsonValue,
    replan_trigger_summary: missingBaseline
      ? `refresh-state tried to keep vision unchanged without a persisted per-agent baseline; triggers=${triggerText}`
      : `refresh-state closed a material segment without a per-agent vision decision; triggers=${triggerText}`,
    acceptance_summary: missingBaseline
      ? "Write a bounded agent vision patch, or retire/supersede the frontier with an explicit rationale."
      : "Write a bounded agent vision patch, record an unchanged reason, or retire/supersede the frontier with an explicit rationale.",
  };
  if (missingBaseline) {
    gap.missing_baseline = true;
  }
  const generatedAt = compactText(checkpoint.generated_at, 80);
  if (generatedAt) {
    gap.generated_at = generatedAt;
  }
  return [gap];
}

export function acceptanceGapsFromOutcomeCheckpoint(
  agentVision: JsonObject | null,
  checkpoint: JsonObject | null,
): JsonObject[] {
  if (agentVision === null || checkpoint === null) return [];
  if (goalVisionStateIsClosed(pythonTruthyString(agentVision.state))) {
    return [];
  }
  const qualificationVision =
    jsonObject(checkpoint.qualification_agent_vision) ?? agentVision;
  const visionAgentId = strippedText(qualificationVision.agent_id);
  const checkpointAgentId = strippedText(checkpoint.agent_id);
  if (visionAgentId && checkpointAgentId && visionAgentId !== checkpointAgentId) {
    return [];
  }

  const rawTriggers = Array.isArray(checkpoint.triggers)
    ? checkpoint.triggers
    : [];
  const deliveryOutcomes: string[] = [];
  for (const trigger of rawTriggers) {
    const entry = jsonObject(trigger);
    if (entry === null || entry.kind !== "material_delivery_outcome") continue;
    const outcome = compactText(entry.delivery_outcome, 32);
    if (outcome !== null && MATERIAL_OUTCOME_SET.has(outcome)) {
      deliveryOutcomes.push(outcome);
    }
  }
  if (deliveryOutcomes.length === 0) return [];

  const patch = dictField(qualificationVision, "vision_patch");
  const currentPatch = dictField(agentVision, "vision_patch");
  const claim = compactText(patch.acceptance_summary, 420);
  const pathDelta = dictField(qualificationVision, "path_delta");
  const pathOutcome = compactText(pathDelta.outcome, 32);
  const rawEvidenceRefs = Array.isArray(pathDelta.evidence_refs)
    ? pathDelta.evidence_refs
    : [];
  const evidenceRefs: string[] = [];
  for (const value of rawEvidenceRefs) {
    const compacted = compactText(value, 140);
    if (compacted) {
      evidenceRefs.push(compacted);
      if (evidenceRefs.length >= 4) break;
    }
  }

  const checkpointGeneratedAt = checkpoint.generated_at ?? null;
  const qualVisionGeneratedAt = qualificationVision.generated_at ?? null;
  const freshVisionPatch = Boolean(
    checkpoint.decision === "patched"
    && pythonTruthyString(checkpointGeneratedAt)
    && checkpointGeneratedAt === qualVisionGeneratedAt,
  );
  const continuityBasis = dictField(checkpoint, "continuity_basis");
  const unchangedVisionRevision = Boolean(
    checkpoint.decision === "unchanged_with_reason"
    && continuityBasis.kind === "existing_vision_unchanged"
    && (continuityBasis.vision_generated_at ?? null) === qualVisionGeneratedAt,
  );
  const outcomeGapReported = deliveryOutcomes.includes("outcome_gap");

  const componentChecks: Record<string, boolean> = {
    checkpoint_satisfied: checkpoint.satisfied === true,
    checkpoint_fresh: freshVisionPatch || unchangedVisionRevision,
    path_outcome_valid: pathOutcome !== null && CONTINUATION_OUTCOMES.has(pathOutcome),
    evidence_refs_present: evidenceRefs.length > 0,
    final_outcome_claim_present: Boolean(claim),
    no_reported_outcome_gap: !outcomeGapReported,
  };
  const failedComponents = Object.entries(componentChecks)
    .filter(([, passed]) => !passed)
    .map(([key]) => key);
  if (failedComponents.length === 0) return [];

  const claimOnlyMissing =
    failedComponents.length === 1
    && failedComponents[0] === "final_outcome_claim_present";
  const reasonCode = claimOnlyMissing
    ? OUTCOME_CHECKPOINT_REASON_CLAIM_MISSING
    : OUTCOME_CHECKPOINT_REASON_INCOMPLETE;

  const gap: JsonObject = {
    kind: VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER,
    source: "latest_vision_checkpoint",
    agent_id: (checkpoint.agent_id || agentVision.agent_id || null) as JsonValue,
    reason_code: reasonCode,
    component_checks: componentChecks,
    resolution_hint: claimOnlyMissing
      ? "Add or restore a bounded vision_patch.acceptance_summary stating the final outcome supported by the existing evidence. Retain that route and its refs in the required path_delta.outcome=replan correction. A learning milestone alone is not completion."
      : "Repair the failed checkpoint components with a fresh evidence-linked final-outcome claim and a valid continuation path decision.",
    replan_trigger_summary: claimOnlyMissing
      ? "the checkpoint, path decision, and evidence are valid, but the final-outcome claim (vision_patch.acceptance_summary) is missing"
      : "a material milestone closed without a fresh evidence-linked final-outcome path decision",
    acceptance_summary:
      compactText(currentPatch.acceptance_summary, 420)
      || claim
      || "Name the active final-outcome claim and its authoritative evidence.",
    advancement_policy: (currentPatch.advancement_policy ?? null) as JsonValue,
    checkpoint_decision: (checkpoint.decision ?? null) as JsonValue,
    delivery_outcomes: deliveryOutcomes.slice(0, 3),
    fresh_vision_patch: freshVisionPatch,
    unchanged_vision_revision: unchangedVisionRevision,
    path_outcome: pathOutcome,
    evidence_ref_count: evidenceRefs.length,
    required_path_outcomes: [...REQUIRED_PATH_OUTCOMES],
  };
  const generatedAt = compactText(checkpoint.generated_at, 80);
  if (generatedAt) {
    gap.generated_at = generatedAt;
  }
  return [gap];
}

function checkpointCoversCompletedTodo(
  agentVision: JsonObject,
  checkpoint: JsonObject,
): boolean {
  if (checkpoint.satisfied !== true) return false;
  const rawTriggers = Array.isArray(checkpoint.triggers)
    ? checkpoint.triggers
    : [];
  const materialCheckpoint = rawTriggers.some((trigger) => {
    const entry = jsonObject(trigger);
    if (entry === null || entry.kind !== "material_delivery_outcome") {
      return false;
    }
    return MATERIAL_OUTCOME_SET.has(strippedText(entry.delivery_outcome));
  });
  if (!materialCheckpoint) return false;
  return acceptanceGapsFromOutcomeCheckpoint(agentVision, checkpoint).length === 0;
}

export function acceptanceGapsFromTodoCompletionCheckpoint(
  agentVision: JsonObject | null,
  checkpoint: JsonObject | null,
  agentTodoSummary: JsonObject | null,
  agentId: string | null,
  completedTodoThreshold: number = DEFAULT_COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD,
): JsonObject[] {
  const visionPresent = agentVision !== null;
  if (visionPresent && goalVisionStateIsClosed(pythonTruthyString(agentVision.state))) {
    return [];
  }
  if (!agentId) return [];

  const summary = agentTodoSummary ?? {};
  const rawCompleted = Array.isArray(summary.recent_completed_advancement_items)
    ? summary.recent_completed_advancement_items
    : [];
  const completedWithTs: Array<{ item: JsonObject; ts: bigint }> = [];
  for (const raw of rawCompleted) {
    const item = jsonObject(raw);
    if (item === null) continue;
    if (normalizeTodoClaimedBy(item.claimed_by) !== agentId) continue;
    const ts = isoTimestampMicros(item.completed_at);
    if (ts === null) continue;
    completedWithTs.push({ item, ts });
  }
  completedWithTs.sort((a, b) => (b.ts > a.ts ? 1 : b.ts < a.ts ? -1 : 0));
  const latest = completedWithTs[0];
  if (!latest) return [];

  const checkpointGeneratedAt = checkpoint !== null
    ? isoTimestampMicros(checkpoint.generated_at)
    : null;
  const effectiveVision = agentVision ?? {};
  const coversCompleted = checkpoint !== null
    && checkpointGeneratedAt !== null
    && checkpointCoversCompletedTodo(effectiveVision, checkpoint);
  if (coversCompleted && checkpointGeneratedAt >= latest.ts) {
    return [];
  }

  const qualifiedCheckpointAt = coversCompleted ? checkpointGeneratedAt : null;
  const uncheckpointedItems = completedWithTs
    .filter(({ ts }) => qualifiedCheckpointAt === null || ts > qualifiedCheckpointAt)
    .map(({ item }) => item);

  const threshold = Math.max(1, Math.trunc(completedTodoThreshold));
  if (uncheckpointedItems.length < threshold) return [];

  const patch = visionPresent ? dictField(agentVision, "vision_patch") : {};
  const completedTodoIds: JsonValue[] = [];
  for (const item of uncheckpointedItems.slice(0, threshold)) {
    const todoId = item.todo_id;
    if (pythonTruthyString(todoId)) {
      completedTodoIds.push(todoId as JsonValue);
    }
  }
  return [
    {
      kind: VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER,
      source: "recent_completed_advancement_todo",
      agent_id: (agentId || (visionPresent ? agentVision.agent_id : null) || null) as JsonValue,
      replan_trigger_summary:
        "a completed advancement Todo chain has no later final-outcome checkpoint",
      acceptance_summary:
        compactText(patch.acceptance_summary, 420)
        || (
          !visionPresent
            ? "Write a bounded agent vision patch, then name the active final-outcome claim and its authoritative evidence."
            : "Name the active final-outcome claim and its authoritative evidence."
        ),
      advancement_policy: (patch.advancement_policy ?? null) as JsonValue,
      completed_todo_id: (latest.item.todo_id ?? null) as JsonValue,
      completed_at: (latest.item.completed_at ?? null) as JsonValue,
      completed_todo_count: uncheckpointedItems.length,
      completed_todo_threshold: threshold,
      completed_todo_ids: completedTodoIds,
      checkpoint_generated_at: (checkpoint !== null ? (checkpoint.generated_at ?? null) : null) as JsonValue,
      required_path_outcomes: [...REQUIRED_PATH_OUTCOMES],
    },
  ];
}

function optionalNullableString(value: unknown, field: string): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${field} must be a string or null`);
  }
  return value;
}

function optionalJsonObject(value: unknown, field: string): JsonObject | null {
  if (value === null || value === undefined) return null;
  const obj = jsonObject(value);
  if (obj === null) {
    throw new EffectRuntimeRequestError(`${field} must be an object or null`);
  }
  return obj;
}

function optionalInteger(value: unknown, fallback: number, field: string): number {
  if (value === null || value === undefined) return fallback;
  if (typeof value !== "number" || !Number.isInteger(value)) {
    throw new EffectRuntimeRequestError(`${field} must be an integer`);
  }
  return value;
}

export function evaluateGoalOutcomeContinuityPolicy(
  rawParams: JsonObject,
): JsonObject {
  const params = requireJsonObject(rawParams, "goal outcome continuity policy request");
  const schemaVersion = requireNonEmptyString(params.schema_version, "schema_version");
  if (schemaVersion !== GOAL_OUTCOME_CONTINUITY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `unsupported schema_version for goal.outcome_continuity.evaluate: ${schemaVersion}`,
    );
  }
  const operation = requireNonEmptyString(params.operation, "operation");

  switch (operation) {
    case "latest_outcome_vision_checkpoint": {
      const statusPayload = optionalJsonObject(params.status_payload, "status_payload") ?? {};
      const goalId = typeof params.goal_id === "string"
        ? params.goal_id
        : (() => { throw new EffectRuntimeRequestError("goal_id must be a string"); })();
      const agentId = optionalNullableString(params.agent_id, "agent_id");
      return {
        schema_version: GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA,
        operation,
        checkpoint: latestOutcomeVisionCheckpointFromStatusPayload(
          statusPayload,
          goalId,
          agentId,
        ),
      };
    }
    case "outcome_vision_checkpoint_from_run": {
      const run = optionalJsonObject(params.run, "run");
      if (run === null) {
        throw new EffectRuntimeRequestError("run must be an object");
      }
      const goalId = typeof params.goal_id === "string"
        ? params.goal_id
        : (() => { throw new EffectRuntimeRequestError("goal_id must be a string"); })();
      const agentId = optionalNullableString(params.agent_id, "agent_id");
      return {
        schema_version: GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA,
        operation,
        checkpoint: outcomeVisionCheckpointFromRun(run, goalId, agentId),
      };
    }
    case "acceptance_gaps_from_vision_checkpoint": {
      const checkpoint = optionalJsonObject(params.checkpoint, "checkpoint");
      return {
        schema_version: GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA,
        operation,
        gaps: acceptanceGapsFromVisionCheckpoint(checkpoint),
      };
    }
    case "acceptance_gaps_from_outcome_checkpoint": {
      const agentVision = optionalJsonObject(params.agent_vision, "agent_vision");
      const checkpoint = optionalJsonObject(params.checkpoint, "checkpoint");
      return {
        schema_version: GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA,
        operation,
        gaps: acceptanceGapsFromOutcomeCheckpoint(agentVision, checkpoint),
      };
    }
    case "acceptance_gaps_from_todo_completion_checkpoint": {
      const agentVision = optionalJsonObject(params.agent_vision, "agent_vision");
      const checkpoint = optionalJsonObject(params.checkpoint, "checkpoint");
      const agentTodoSummary = optionalJsonObject(
        params.agent_todo_summary,
        "agent_todo_summary",
      );
      const agentId = optionalNullableString(params.agent_id, "agent_id");
      const threshold = optionalInteger(
        params.completed_todo_threshold,
        DEFAULT_COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD,
        "completed_todo_threshold",
      );
      return {
        schema_version: GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA,
        operation,
        gaps: acceptanceGapsFromTodoCompletionCheckpoint(
          agentVision,
          checkpoint,
          agentTodoSummary,
          agentId,
          threshold,
        ),
      };
    }
    case "collect_outcome_continuity_gaps": {
      const statusPayload = optionalJsonObject(params.status_payload, "status_payload") ?? {};
      const goalId = typeof params.goal_id === "string"
        ? params.goal_id
        : (() => { throw new EffectRuntimeRequestError("goal_id must be a string"); })();
      const agentId = optionalNullableString(params.agent_id, "agent_id");
      const agentVision = optionalJsonObject(params.agent_vision, "agent_vision");
      const missingCheckpoint = optionalJsonObject(
        params.missing_checkpoint,
        "missing_checkpoint",
      );
      const agentTodoSummary = optionalJsonObject(
        params.agent_todo_summary,
        "agent_todo_summary",
      );
      const includeTodoCompletion = params.include_todo_completion === true;
      const threshold = optionalInteger(
        params.completed_todo_threshold,
        DEFAULT_COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD,
        "completed_todo_threshold",
      );
      const latestCheckpoint = latestOutcomeVisionCheckpointFromStatusPayload(
        statusPayload,
        goalId,
        agentId,
      );
      const visionCheckpointGaps = acceptanceGapsFromVisionCheckpoint(
        missingCheckpoint,
      );
      const outcomeCheckpointGaps = acceptanceGapsFromOutcomeCheckpoint(
        agentVision,
        latestCheckpoint,
      );
      const todoCompletionGaps = includeTodoCompletion
        ? acceptanceGapsFromTodoCompletionCheckpoint(
            agentVision,
            latestCheckpoint,
            agentTodoSummary,
            agentId,
            threshold,
          )
        : [];
      return {
        schema_version: GOAL_OUTCOME_CONTINUITY_RESULT_SCHEMA,
        operation,
        latest_vision_checkpoint: latestCheckpoint,
        vision_checkpoint_gaps: visionCheckpointGaps,
        outcome_checkpoint_gaps: outcomeCheckpointGaps,
        todo_completion_gaps: todoCompletionGaps,
      };
    }
    default:
      throw new EffectRuntimeRequestError(
        `unsupported operation for goal.outcome_continuity.evaluate: ${operation}`,
      );
  }
}
