/**
 * TypeScript single-authority policy for goal-vision read-model projection:
 * `todo_delta` parsing, newest active agent-vision lookup from compact run
 * records, vision acceptance/successor gap synthesis, and CLI vision-audit view.
 */

import {
  compactPythonWhitespace,
  stripPythonWhitespace,
} from "../coordination/python_whitespace.ts";
import type { JsonObject, JsonValue } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  jsonObject,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";
import {
  goalVisionStateIsClosed,
  goalVisionStateRequiresSuccessor,
} from "./vision_checkpoint.ts";

export const GOAL_VISION_READ_MODEL_REQUEST_SCHEMA =
  "goal_vision_read_model_policy_request_v0";
export const GOAL_VISION_READ_MODEL_RESULT_SCHEMA =
  "goal_vision_read_model_policy_result_v0";

export const VISION_TODO_DELTA_ID_LIMIT = 120;
export const VISION_ACCEPTANCE_GAP_TRIGGER = "vision_acceptance_gap";
export const VISION_SUCCESSOR_GAP_TRIGGER = "vision_successor_required";

const VISION_FRONTIER_TODO_DELTA_ACTIONS: ReadonlySet<string> = new Set([
  "activate",
  "create",
  "reopen",
  "resume",
  "retain",
]);

const CLI_VISION_GAP_JUDGE_FIELDS = [
  "done",
  "decision",
  "reason",
  "agent_judge_instruction",
  "evidence_read_instruction",
  "registry_read_instruction",
] as const;

function pythonTruthyString(value: unknown): string {
  if (
    value === null ||
    value === undefined ||
    value === false ||
    value === 0 ||
    value === ""
  ) {
    return "";
  }
  if (Array.isArray(value) && value.length === 0) return "";
  if (
    typeof value === "object" &&
    Object.keys(value as Record<string, unknown>).length === 0
  ) {
    return "";
  }
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "";
  return String(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (
    value === null ||
    value === undefined ||
    value === false ||
    value === 0 ||
    value === ""
  ) {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") {
    return Object.keys(value as Record<string, unknown>).length > 0;
  }
  return true;
}

function codePointLength(text: string): number {
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdfff) {
      return Array.from(text).length;
    }
  }
  return text.length;
}

function sliceCodePoints(text: string, limit: number): string {
  if (text.length <= limit) return text;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdfff) {
      return Array.from(text).slice(0, limit).join("");
    }
  }
  return text.slice(0, limit);
}

function compactProjectionText(value: unknown, limit = 360): string | null {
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

export function parseVisionTodoDeltaEntries(
  entries: unknown,
): [string, string][] {
  if (!Array.isArray(entries)) return [];
  const parsed: [string, string][] = [];
  for (const value of entries) {
    if (typeof value !== "string") continue;
    const trimmed = stripPythonWhitespace(value);
    const colonIdx = trimmed.indexOf(":");
    if (colonIdx < 0) continue;
    const action = trimmed.slice(0, colonIdx);
    const rawTodoId = trimmed.slice(colonIdx + 1);
    if (codePointLength(stripPythonWhitespace(rawTodoId)) > VISION_TODO_DELTA_ID_LIMIT) {
      continue;
    }
    const todoId = compactProjectionText(rawTodoId, VISION_TODO_DELTA_ID_LIMIT) ?? "";
    const normalizedAction = stripPythonWhitespace(action).toLowerCase();
    if (todoId && VISION_FRONTIER_TODO_DELTA_ACTIONS.has(normalizedAction)) {
      parsed.push([normalizedAction, todoId]);
    }
  }
  return parsed;
}

export function latestAgentVisionFromRuns(
  runs: readonly unknown[],
  goalId: string,
  agentId: string | null,
): JsonObject | null {
  for (const rawRun of runs) {
    const run = jsonObject(rawRun);
    if (run === null) continue;
    const vision = jsonObject(run.agent_vision);
    if (vision === null) continue;
    const visionAgentId = strippedText(
      isPythonTruthy(vision.agent_id) ? vision.agent_id : run.agent_id,
    );
    if (agentId && visionAgentId && visionAgentId !== agentId) {
      continue;
    }
    const patch = jsonObject(vision.vision_patch);
    if (patch === null || Object.keys(patch).length === 0) {
      continue;
    }
    const result: JsonObject = {
      schema_version: (vision.schema_version ?? null) as JsonValue,
      goal_id: goalId,
      agent_id: (visionAgentId || agentId) as JsonValue,
      state: (vision.state ?? null) as JsonValue,
      vision_patch: patch,
      todo_delta: (Array.isArray(vision.todo_delta) ? vision.todo_delta : []) as JsonValue,
      vision_budget: (jsonObject(vision.vision_budget) ?? null) as JsonValue,
      generated_at: (run.generated_at ?? null) as JsonValue,
    };
    const strideDecision = jsonObject(vision.stride_decision);
    if (strideDecision !== null) {
      result.stride_decision = strideDecision;
    }
    const pathDelta = jsonObject(vision.path_delta);
    if (pathDelta !== null) {
      result.path_delta = pathDelta;
    }
    if (Array.isArray(vision.fallback_declarations)) {
      result.fallback_declarations = vision.fallback_declarations as JsonValue;
    }
    return result;
  }
  return null;
}

export function acceptanceGapsFromAgentVision(
  agentVision: JsonObject | null,
  goalStatus: string | null = null,
): JsonObject[] {
  if (agentVision === null) return [];
  const patch = jsonObject(agentVision.vision_patch) ?? {};
  const state = strippedText(agentVision.state);
  // Reject tokens carrying JS-only trimmable characters (e.g. U+FEFF BOM) that
  // Python str.strip() preserves, before delegating to shared vision_checkpoint.ts.
  const isPythonValidStateToken = state.length > 0 && state === state.trim();
  if (isPythonValidStateToken && goalVisionStateIsClosed(state)) {
    const normalizedGoalStatus = strippedText(goalStatus).toLowerCase();
    const activeGoal =
      normalizedGoalStatus === "active" ||
      normalizedGoalStatus.startsWith("active-");
    if (goalVisionStateRequiresSuccessor(state) && activeGoal) {
      return [
        {
          kind: VISION_SUCCESSOR_GAP_TRIGGER,
          source: "latest_agent_vision",
          agent_id: (agentVision.agent_id ?? null) as JsonValue,
          state: (agentVision.state ?? null) as JsonValue,
          goal_status: normalizedGoalStatus,
          replan_trigger_summary:
            "the current stage vision is closed while the registry goal remains active; establish a successor vision before continuing",
          acceptance_summary:
            "Write the next bounded agent vision. For a continuing goal, consider independent authorized work while a dependency is pending. Retire, supersede, or close the lane with no_followup only when that disposition covers the lane.",
          advancement_policy: "repeat_until_closed",
          generated_at: (agentVision.generated_at ?? null) as JsonValue,
        },
      ];
    }
    return [];
  }

  const acceptance = compactProjectionText(patch.acceptance_summary, 420);
  const explicitTrigger = compactProjectionText(patch.replan_trigger_summary, 240);
  const trigger =
    explicitTrigger ??
    (acceptance
      ? "active agent vision remains open with acceptance evidence still required"
      : null);
  if (!trigger) return [];

  const gap: JsonObject = {
    kind: VISION_ACCEPTANCE_GAP_TRIGGER,
    source: "latest_agent_vision",
    agent_id: (agentVision.agent_id ?? null) as JsonValue,
    state: (agentVision.state ?? null) as JsonValue,
    replan_trigger_summary: trigger,
    replan_trigger_source: explicitTrigger
      ? "explicit_vision_trigger"
      : "implicit_open_acceptance",
  };
  if (acceptance) {
    gap.acceptance_summary = acceptance;
  }
  const seenIds = new Set<string>();
  const visionTodoIds: string[] = [];
  for (const [, todoId] of parseVisionTodoDeltaEntries(agentVision.todo_delta)) {
    if (!seenIds.has(todoId)) {
      seenIds.add(todoId);
      visionTodoIds.push(todoId);
    }
  }
  if (visionTodoIds.length > 0) {
    gap.vision_todo_ids = visionTodoIds;
  }
  const advancementPolicy = compactProjectionText(patch.advancement_policy, 32);
  if (advancementPolicy) {
    gap.advancement_policy = advancementPolicy;
  }
  const generatedAt = compactProjectionText(agentVision.generated_at, 80);
  if (generatedAt) {
    gap.generated_at = generatedAt;
  }
  return [gap];
}

export function cliVisionAuditView(
  visionContinuationAudit: JsonObject,
): JsonObject {
  const requiredBeforeCloseout = visionContinuationAudit.required_before_closeout;
  const cliAudit: JsonObject = {
    required: true,
    required_before_closeout: (isPythonTruthy(requiredBeforeCloseout)
      ? requiredBeforeCloseout
      : []) as JsonValue,
    recommended_action: (visionContinuationAudit.recommended_action ?? null) as JsonValue,
  };
  const judge = jsonObject(visionContinuationAudit.vision_gap_judge);
  if (judge !== null && Object.keys(judge).length > 0) {
    const projectedJudge: JsonObject = {};
    for (const key of CLI_VISION_GAP_JUDGE_FIELDS) {
      projectedJudge[key] = (judge[key] ?? null) as JsonValue;
    }
    projectedJudge.done_only_when = (isPythonTruthy(judge.done_only_when)
      ? judge.done_only_when
      : []) as JsonValue;
    projectedJudge.continue_when = (isPythonTruthy(judge.continue_when)
      ? judge.continue_when
      : []) as JsonValue;
    projectedJudge.otherwise = (judge.otherwise ?? null) as JsonValue;
    cliAudit.vision_gap_judge = projectedJudge;
  }
  return cliAudit;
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

export function evaluateGoalVisionReadModelPolicy(
  rawParams: JsonObject,
): JsonObject {
  const params = requireJsonObject(rawParams, "goal vision read-model request");
  const schemaVersion = requireNonEmptyString(
    params.schema_version,
    "schema_version",
  );
  if (schemaVersion !== GOAL_VISION_READ_MODEL_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `unsupported schema_version for goal.vision_read_model.project: ${schemaVersion}`,
    );
  }
  const operation = requireNonEmptyString(params.operation, "operation");

  switch (operation) {
    case "parse_vision_todo_delta_entries": {
      return {
        schema_version: GOAL_VISION_READ_MODEL_RESULT_SCHEMA,
        operation,
        entries: parseVisionTodoDeltaEntries(params.entries),
      };
    }
    case "latest_agent_vision_from_runs": {
      if (!Array.isArray(params.runs)) {
        throw new EffectRuntimeRequestError("runs must be an array");
      }
      if (typeof params.goal_id !== "string") {
        throw new EffectRuntimeRequestError("goal_id must be a string");
      }
      const agentId = optionalNullableString(params.agent_id, "agent_id");
      return {
        schema_version: GOAL_VISION_READ_MODEL_RESULT_SCHEMA,
        operation,
        agent_vision: latestAgentVisionFromRuns(params.runs, params.goal_id, agentId),
      };
    }
    case "acceptance_gaps_from_agent_vision": {
      const agentVision = optionalJsonObject(params.agent_vision, "agent_vision");
      const goalStatus = optionalNullableString(params.goal_status, "goal_status");
      return {
        schema_version: GOAL_VISION_READ_MODEL_RESULT_SCHEMA,
        operation,
        gaps: acceptanceGapsFromAgentVision(agentVision, goalStatus),
      };
    }
    case "cli_vision_audit_view": {
      const audit = requireJsonObject(
        params.vision_continuation_audit,
        "vision_continuation_audit",
      );
      return {
        schema_version: GOAL_VISION_READ_MODEL_RESULT_SCHEMA,
        operation,
        cli_audit: cliVisionAuditView(audit),
      };
    }
    default:
      throw new EffectRuntimeRequestError(
        `unsupported operation for goal.vision_read_model.project: ${operation}`,
      );
  }
}
