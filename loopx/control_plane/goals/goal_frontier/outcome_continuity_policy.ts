import {compactPythonWhitespace} from "../../coordination/python_whitespace.ts";
import type {JsonObject} from "../../effect_program.ts";
import {EffectRuntimeRequestError} from "../../effect_runtime_errors.ts";
import lifecycle from "../../goal_vision_lifecycle.json" with {type: "json"};
import {requireJsonObject} from "../../runtime_decode.ts";
import {parseIsoTimestamp} from "../../runtime_timestamp.ts";

export const VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER = "vision_outcome_checkpoint_required";
export const VISION_CHECKPOINT_MISSING_TRIGGER = "vision_checkpoint_missing";
export const VISION_OUTCOME_CHECKPOINT_MATERIAL_OUTCOMES = new Set<string>([
  "outcome_gap",
  "outcome_progress",
  "primary_goal_outcome",
]);
export const VISION_OUTCOME_CHECKPOINT_CONTINUATION_OUTCOMES = new Set<string>([
  "continue",
  "no_change",
  "replan",
]);

export const OUTCOME_CHECKPOINT_REASON_CLAIM_MISSING = "final_outcome_claim_missing";
export const OUTCOME_CHECKPOINT_REASON_INCOMPLETE = "final_outcome_checkpoint_incomplete";

const GOAL_VISION_STATE_ALIASES: Readonly<Record<string, string>> = {
  closed: "vision_closed",
  satisfied: "vision_closed",
  vision_satisfied: "vision_closed",
  vision_retired: "retired",
  vision_superseded: "superseded",
  vision_no_followup: "no_followup",
  closed_no_followup: "no_followup",
  no_follow_up: "no_followup",
};
const CLOSED_STATES = new Set<string>(lifecycle.closed_states);
const TODO_AGENT_CLAIM_PATTERN = /^[a-z][a-z0-9_.:@-]{0,79}$/u;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") return false;
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (Array.isArray(value)) return value.length > 0;
  if (isPlainObject(value)) return Object.keys(value).length > 0;
  return true;
}

function pythonStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function compactText(value: unknown, limit: number): string | null {
  const text = compactPythonWhitespace(pythonStrOrEmpty(value));
  if (!text) return null;
  const chars = Array.from(text);
  return chars.length <= limit ? text : chars.slice(0, limit).join("");
}

function dictField(value: JsonObject, key: string): JsonObject {
  const field = value[key];
  return isPlainObject(field) ? field : {};
}

function goalVisionStateIsClosed(value: unknown): boolean {
  const raw = compactPythonWhitespace(pythonStrOrEmpty(value) || "vision_patch_proposed")
    .toLowerCase()
    .replaceAll("-", "_");
  if (!/^[a-z][a-z0-9_]{0,79}$/u.test(raw)) return false;
  const normalized = GOAL_VISION_STATE_ALIASES[raw] ?? raw;
  return CLOSED_STATES.has(normalized);
}

function agentScopeItemClaimedBy(item: JsonObject): string | null {
  const candidate = compactPythonWhitespace(pythonStrOrEmpty(item.claimed_by))
    .toLowerCase()
    .replaceAll(" ", "-");
  return candidate && TODO_AGENT_CLAIM_PATTERN.test(candidate) ? candidate : null;
}

function isoTimestampSeconds(value: unknown): number | null {
  const text = pythonStrOrEmpty(value).trim();
  if (!text) return null;
  const parsed = parseIsoTimestamp(text);
  return parsed !== null ? parsed.getTime() / 1000 : null;
}

export function outcomeVisionCheckpointFromRun(
  run: JsonObject,
  goalId: string,
  agentId: string | null,
): JsonObject | null {
  const checkpoint = run.vision_checkpoint;
  if (!isPlainObject(checkpoint)) return null;
  const checkpointAgentId = pythonStrOrEmpty(
    isPythonTruthy(checkpoint.agent_id) ? checkpoint.agent_id : run.agent_id,
  ).trim();
  if (agentId && checkpointAgentId !== agentId) return null;
  if (!agentId && checkpointAgentId) return null;

  const rawTriggers = Array.isArray(checkpoint.triggers) ? checkpoint.triggers : [];
  const triggerKinds = new Set<string>();
  for (const trigger of rawTriggers) {
    if (!isPlainObject(trigger)) continue;
    const kind = pythonStrOrEmpty(trigger.kind).trim();
    if (kind) triggerKinds.add(kind);
  }
  if (!triggerKinds.has("material_delivery_outcome")) return null;

  const result: JsonObject = {
    schema_version: checkpoint.schema_version ?? null,
    goal_id: goalId,
    agent_id: checkpointAgentId || agentId || null,
    required: checkpoint.required === true,
    satisfied: checkpoint.satisfied === true,
    decision: checkpoint.decision ?? null,
    triggers: Array.isArray(checkpoint.triggers) ? [...checkpoint.triggers] : [],
    generated_at: run.generated_at ?? null,
  };
  if (isPlainObject(checkpoint.continuity_basis)) {
    result.continuity_basis = {...checkpoint.continuity_basis};
  }
  if (isPlainObject(run.agent_vision)) {
    const runVision = run.agent_vision;
    result.qualification_agent_vision = {
      agent_id: isPythonTruthy(runVision.agent_id) ? runVision.agent_id! : checkpointAgentId,
      state: runVision.state ?? null,
      vision_patch: dictField(runVision, "vision_patch"),
      path_delta: dictField(runVision, "path_delta"),
      generated_at: run.generated_at ?? null,
    };
  }
  return result;
}

export function latestOutcomeVisionCheckpointFromRuns(
  runs: readonly unknown[],
  goalId: string,
  agentId: string | null,
): JsonObject | null {
  for (const rawRun of runs) {
    if (!isPlainObject(rawRun)) continue;
    const checkpoint = outcomeVisionCheckpointFromRun(rawRun, goalId, agentId);
    if (checkpoint !== null) return checkpoint;
  }
  return null;
}

export function acceptanceGapsFromVisionCheckpoint(checkpoint: unknown): JsonObject[] {
  if (!isPlainObject(checkpoint)) return [];
  const rawTriggers = Array.isArray(checkpoint.triggers) ? checkpoint.triggers : [];
  const triggerKinds: string[] = [];
  for (const trigger of rawTriggers) {
    if (!isPlainObject(trigger)) continue;
    const kind = pythonStrOrEmpty(trigger.kind).trim();
    if (kind) triggerKinds.push(kind);
  }
  const triggerText = triggerKinds.slice(0, 3).join(", ") || "required vision checkpoint";
  const missingBaseline = checkpoint.missing_baseline === true;
  const gap: JsonObject = {
    kind: VISION_CHECKPOINT_MISSING_TRIGGER,
    source: "latest_vision_checkpoint",
    agent_id: checkpoint.agent_id ?? null,
    decision: checkpoint.decision ?? null,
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
  agentVision: unknown,
  checkpoint: unknown,
): JsonObject[] {
  if (!isPlainObject(agentVision) || !isPlainObject(checkpoint)) return [];
  if (goalVisionStateIsClosed(agentVision.state)) return [];

  const qualificationVision = isPlainObject(checkpoint.qualification_agent_vision)
    ? checkpoint.qualification_agent_vision
    : agentVision;
  const visionAgentId = pythonStrOrEmpty(qualificationVision.agent_id).trim();
  const checkpointAgentId = pythonStrOrEmpty(checkpoint.agent_id).trim();
  if (visionAgentId && checkpointAgentId && visionAgentId !== checkpointAgentId) {
    return [];
  }

  const rawTriggers = Array.isArray(checkpoint.triggers) ? checkpoint.triggers : [];
  const deliveryOutcomes: string[] = [];
  for (const trigger of rawTriggers) {
    if (!isPlainObject(trigger)) continue;
    if (trigger.kind === "material_delivery_outcome") {
      const outcome = compactText(trigger.delivery_outcome, 32);
      if (outcome && VISION_OUTCOME_CHECKPOINT_MATERIAL_OUTCOMES.has(outcome)) {
        deliveryOutcomes.push(outcome);
      }
    }
  }
  if (deliveryOutcomes.length === 0) return [];

  const patch = dictField(qualificationVision, "vision_patch");
  const currentPatch = dictField(agentVision, "vision_patch");
  const claim = compactText(patch.acceptance_summary, 420);
  const pathDelta = dictField(qualificationVision, "path_delta");
  const pathOutcome = compactText(pathDelta.outcome, 32);
  const rawEvidenceRefs = Array.isArray(pathDelta.evidence_refs) ? pathDelta.evidence_refs : [];
  const evidenceRefs: string[] = [];
  for (const value of rawEvidenceRefs) {
    const ref = compactText(value, 140);
    if (ref) evidenceRefs.push(ref);
    if (evidenceRefs.length >= 4) break;
  }

  const freshVisionPatch = Boolean(
    checkpoint.decision === "patched"
    && isPythonTruthy(checkpoint.generated_at)
    && checkpoint.generated_at === qualificationVision.generated_at,
  );
  const continuityBasis = dictField(checkpoint, "continuity_basis");
  const unchangedVisionRevision = Boolean(
    checkpoint.decision === "unchanged_with_reason"
    && continuityBasis.kind === "existing_vision_unchanged"
    && continuityBasis.vision_generated_at === qualificationVision.generated_at,
  );
  const outcomeGapReported = deliveryOutcomes.includes("outcome_gap");

  const componentChecks: Record<string, boolean> = {
    checkpoint_satisfied: checkpoint.satisfied === true,
    checkpoint_fresh: freshVisionPatch || unchangedVisionRevision,
    path_outcome_valid: pathOutcome !== null && VISION_OUTCOME_CHECKPOINT_CONTINUATION_OUTCOMES.has(pathOutcome),
    evidence_refs_present: evidenceRefs.length > 0,
    final_outcome_claim_present: claim !== null,
    no_reported_outcome_gap: !outcomeGapReported,
  };
  const failedComponents = Object.entries(componentChecks)
    .filter(([, passed]) => !passed)
    .map(([key]) => key);
  if (failedComponents.length === 0) return [];

  const claimOnlyMissing = failedComponents.length === 1 && failedComponents[0] === "final_outcome_claim_present";
  const reasonCode = claimOnlyMissing
    ? OUTCOME_CHECKPOINT_REASON_CLAIM_MISSING
    : OUTCOME_CHECKPOINT_REASON_INCOMPLETE;

  const gap: JsonObject = {
    kind: VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER,
    source: "latest_vision_checkpoint",
    agent_id: isPythonTruthy(checkpoint.agent_id) ? checkpoint.agent_id! : (agentVision.agent_id ?? null),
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
      ?? claim
      ?? "Name the active final-outcome claim and its authoritative evidence.",
    advancement_policy: currentPatch.advancement_policy ?? null,
    checkpoint_decision: checkpoint.decision ?? null,
    delivery_outcomes: deliveryOutcomes.slice(0, 3),
    fresh_vision_patch: freshVisionPatch,
    unchanged_vision_revision: unchangedVisionRevision,
    path_outcome: pathOutcome,
    evidence_ref_count: evidenceRefs.length,
    required_path_outcomes: ["continue", "no_change", "replan"],
  };
  const generatedAt = compactText(checkpoint.generated_at, 80);
  if (generatedAt) {
    gap.generated_at = generatedAt;
  }
  return [gap];
}

function checkpointCoversCompletedTodo(agentVision: JsonObject, checkpoint: JsonObject): boolean {
  if (checkpoint.satisfied !== true) return false;
  const rawTriggers = Array.isArray(checkpoint.triggers) ? checkpoint.triggers : [];
  const materialCheckpoint = rawTriggers.some(
    (trigger) =>
      isPlainObject(trigger)
      && trigger.kind === "material_delivery_outcome"
      && VISION_OUTCOME_CHECKPOINT_MATERIAL_OUTCOMES.has(
        pythonStrOrEmpty(trigger.delivery_outcome).trim(),
      ),
  );
  if (materialCheckpoint) {
    return acceptanceGapsFromOutcomeCheckpoint(agentVision, checkpoint).length === 0;
  }
  return false;
}

export function acceptanceGapsFromTodoCompletionCheckpoint(
  agentVision: unknown,
  checkpoint: unknown,
  agentTodoSummary: unknown,
  agentId: string | null,
  completedTodoThreshold: number,
): JsonObject[] {
  const visionPresent = isPlainObject(agentVision);
  if (visionPresent && goalVisionStateIsClosed(agentVision.state)) return [];
  if (!agentId) return [];

  const summary = isPlainObject(agentTodoSummary) ? agentTodoSummary : {};
  const rawRecent = Array.isArray(summary.recent_completed_advancement_items)
    ? summary.recent_completed_advancement_items
    : [];
  const completedWithTs: Array<{item: JsonObject; ts: number}> = [];
  for (const rawItem of rawRecent) {
    if (!isPlainObject(rawItem)) continue;
    if (agentScopeItemClaimedBy(rawItem) !== agentId) continue;
    const ts = isoTimestampSeconds(rawItem.completed_at);
    if (ts !== null) {
      completedWithTs.push({item: rawItem, ts});
    }
  }
  completedWithTs.sort((a, b) => b.ts - a.ts);
  if (completedWithTs.length === 0) return [];
  const latest = completedWithTs[0]!;

  const checkpointObj = isPlainObject(checkpoint) ? checkpoint : null;
  const checkpointGeneratedAt = checkpointObj !== null ? isoTimestampSeconds(checkpointObj.generated_at) : null;
  const visionObj: JsonObject = visionPresent ? agentVision : {};
  if (
    checkpointObj !== null
    && checkpointGeneratedAt !== null
    && checkpointGeneratedAt >= latest.ts
    && checkpointCoversCompletedTodo(visionObj, checkpointObj)
  ) {
    return [];
  }

  const qualifiedCheckpointAt =
    checkpointObj !== null
    && checkpointGeneratedAt !== null
    && checkpointCoversCompletedTodo(visionObj, checkpointObj)
      ? checkpointGeneratedAt
      : null;

  const uncheckpointed = completedWithTs.filter(
    (entry) => qualifiedCheckpointAt === null || entry.ts > qualifiedCheckpointAt,
  );
  const threshold = Math.max(1, Math.trunc(completedTodoThreshold));
  if (uncheckpointed.length < threshold) return [];

  const patch = visionPresent ? dictField(agentVision, "vision_patch") : {};
  const completedTodoIds: JsonObject[string][] = [];
  for (const entry of uncheckpointed.slice(0, threshold)) {
    if (isPythonTruthy(entry.item.todo_id)) {
      completedTodoIds.push(entry.item.todo_id!);
    }
  }

  return [
    {
      kind: VISION_OUTCOME_CHECKPOINT_REQUIRED_TRIGGER,
      source: "recent_completed_advancement_todo",
      agent_id: agentId,
      replan_trigger_summary: "a completed advancement Todo chain has no later final-outcome checkpoint",
      acceptance_summary:
        compactText(patch.acceptance_summary, 420)
        ?? (
          !visionPresent
            ? "Write a bounded agent vision patch, then name the active final-outcome claim and its authoritative evidence."
            : "Name the active final-outcome claim and its authoritative evidence."
        ),
      advancement_policy: patch.advancement_policy ?? null,
      completed_todo_id: latest.item.todo_id ?? null,
      completed_at: latest.item.completed_at ?? null,
      completed_todo_count: uncheckpointed.length,
      completed_todo_threshold: threshold,
      completed_todo_ids: completedTodoIds,
      checkpoint_generated_at: checkpointObj !== null ? (checkpointObj.generated_at ?? null) : null,
      required_path_outcomes: ["continue", "no_change", "replan"],
    },
  ];
}

export function evaluateOutcomeContinuity(value: unknown): JsonObject {
  const request = requireJsonObject(value, "goal outcome continuity request");
  const operation = typeof request.operation === "string" ? request.operation : "";
  const agentId = typeof request.agent_id === "string" && request.agent_id ? request.agent_id : null;
  switch (operation) {
    case "latest_outcome_vision_checkpoint":
      return {
        checkpoint: latestOutcomeVisionCheckpointFromRuns(
          Array.isArray(request.runs) ? request.runs : [],
          pythonStrOrEmpty(request.goal_id),
          agentId,
        ),
      };
    case "outcome_vision_checkpoint_from_run":
      return {
        checkpoint: outcomeVisionCheckpointFromRun(
          requireJsonObject(request.run, "run"),
          pythonStrOrEmpty(request.goal_id),
          agentId,
        ),
      };
    case "acceptance_gaps_from_vision_checkpoint":
      return {gaps: acceptanceGapsFromVisionCheckpoint(request.checkpoint)};
    case "acceptance_gaps_from_outcome_checkpoint":
      return {gaps: acceptanceGapsFromOutcomeCheckpoint(request.agent_vision, request.checkpoint)};
    case "acceptance_gaps_from_todo_completion_checkpoint":
      return {
        gaps: acceptanceGapsFromTodoCompletionCheckpoint(
          request.agent_vision,
          request.checkpoint,
          request.agent_todo_summary,
          agentId,
          typeof request.completed_todo_threshold === "number" ? request.completed_todo_threshold : 1,
        ),
      };
    default:
      throw new EffectRuntimeRequestError(`unsupported goal.outcome_continuity.evaluate operation: ${operation}`);
  }
}
