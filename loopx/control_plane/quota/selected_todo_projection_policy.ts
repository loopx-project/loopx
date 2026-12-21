/** Single TypeScript owner for quota selected-Todo projection and write-contract enrichment. */
import {createHash} from "node:crypto";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {compactPythonWhitespace, stripPythonWhitespace} from "../coordination/python_whitespace.ts";
import {projectTodoHandoffContext} from "../todos/handoff_projection.ts";
import {handoffReadSource, id as normalizeTodoId} from "../todos/read_codec.ts";

export const QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA = "quota_selected_todo_projection_request_v0";
export const QUOTA_SELECTED_TODO_PROJECTION_RESULT_SCHEMA = "quota_selected_todo_projection_result_v0";
export const QUOTA_SELECTED_TODO_SCHEMA_VERSION = "quota_selected_todo_v0";

export const SELECTED_TODO_COMPACT_FIELDS = [
  "todo_id",
  "index",
  "role",
  "priority",
  "status",
  "task_class",
  "action_kind",
  "task_domain",
  "capability_binding_ref",
  "task_repository",
  "continuation_policy",
  "required_capabilities",
  "claimed_by",
  "bound_agent",
  "goal_bound",
  "blocks_agent",
  "excluded_agents",
  "unblocks_todo_id",
  "resume_when",
  "resume_ready",
  "resume_condition",
  "target_key",
  "next_due_at",
  "expires_at",
  "content_revision",
] as const;

export const SELECTED_TODO_AGENT_FIELDS = [
  "agent_id",
  "selected_by",
  "confidence",
  "claim_required_before_work",
  "selection_binding",
  "selection_reason",
  "delivery_boundary",
] as const;

export const WORK_LANE_SELECTED_TODO_ITEM_FIELDS = [
  "monitor_due_items",
  "monitor_schedule_gap_items",
  "resume_blocked_by_monitor_items",
] as const;

const WRITE_CONTRACT_FIELDS = [
  "required_write_scopes",
  "task_repository",
  "required_capabilities",
  "continuation_policy",
] as const;

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pyScalarStr(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  if (value === null || value === undefined) return "None";
  return String(value);
}

function rstripPythonWhitespace(value: string): string {
  let end = value.length;
  while (end > 0 && stripPythonWhitespace(value[end - 1]) === "") {
    end -= 1;
  }
  return value.slice(0, end);
}

function protocolActionText(value: unknown, limit = 320): string | null {
  if (value === null || value === undefined) return null;
  const text = compactPythonWhitespace(pyScalarStr(value));
  if (!text) return null;
  const points = Array.from(text);
  if (points.length <= limit) return text;
  const prefix = points.slice(0, Math.max(0, limit - 3)).join("");
  return rstripPythonWhitespace(prefix) + "...";
}

function todoTextContentRevision(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const normalized = compactPythonWhitespace(value);
  if (!normalized) return null;
  return "sha256:" + createHash("sha256").update(normalized, "utf8").digest("hex");
}

function compactSelectedTodo(item: JsonObject, source: string): JsonObject | null {
  const todoId = normalizeTodoId(item.todo_id ?? item.id);
  const text = protocolActionText(item.text, 320);
  if (todoId === null && text === null) return null;
  const selected: JsonObject = {
    schema_version: QUOTA_SELECTED_TODO_SCHEMA_VERSION,
    source,
  };
  for (const key of SELECTED_TODO_COMPACT_FIELDS) {
    const value = item[key];
    if (value !== undefined && value !== null) {
      selected[key] = value;
    }
  }
  if (todoId !== null) {
    selected.todo_id = todoId;
  }
  if (text !== null) {
    selected.text = text;
    selected._context_text_display_only = true;
  }
  if (typeof item._context_text_sha256 === "string") {
    selected._context_text_sha256 = item._context_text_sha256;
  }
  for (const key of SELECTED_TODO_AGENT_FIELDS) {
    const value = item[key];
    if (value !== undefined && value !== null) {
      selected[key] = value;
    }
  }
  let contentRevision = item.content_revision;
  if (!contentRevision) {
    contentRevision = todoTextContentRevision(item.text);
  }
  if (contentRevision) {
    selected.content_revision = contentRevision as JsonValue;
  }
  if (item.task_class === "advancement_task" && item.status === "open") {
    const projected = projectTodoHandoffContext([handoffReadSource({record: item})])[0];
    if (typeof projected?.continuation_hint === "string" && projected.continuation_hint.length > 0) {
      selected.continuation_hint = projected.continuation_hint;
    }
  }
  return selected;
}

export function projectSelectedTodo(params: {
  agentLaneNextAction: unknown;
  workLaneContract: unknown;
  agentScopeFrontier?: unknown;
}): JsonObject | null {
  const {agentLaneNextAction, workLaneContract, agentScopeFrontier} = params;
  if (
    isRecord(agentScopeFrontier) &&
    agentScopeFrontier.action === "successor_replan_required"
  ) {
    const candidates = agentScopeFrontier.deferred_resume_candidates;
    if (Array.isArray(candidates) && candidates.length > 0 && isRecord(candidates[0])) {
      const selected = compactSelectedTodo(
        candidates[0],
        "agent_scope_frontier.deferred_resume_candidates",
      );
      if (selected !== null) return selected;
    }
  }

  if (isRecord(agentLaneNextAction)) {
    const rawSource = agentLaneNextAction.source;
    const source =
      typeof rawSource === "string" && rawSource.length > 0
        ? rawSource
        : "agent_lane_next_action";
    const selected = compactSelectedTodo(agentLaneNextAction, source);
    if (selected !== null) return selected;
  }

  if (!isRecord(workLaneContract)) return null;
  const selectedTodoId = normalizeTodoId(workLaneContract.selected_todo_id);
  if (selectedTodoId === null) return null;
  for (const key of WORK_LANE_SELECTED_TODO_ITEM_FIELDS) {
    const items = workLaneContract[key];
    if (!Array.isArray(items)) continue;
    for (const item of items) {
      if (!isRecord(item)) continue;
      const itemTodoId = normalizeTodoId(item.todo_id ?? item.id);
      if (itemTodoId !== selectedTodoId) continue;
      const selected = compactSelectedTodo(item, `work_lane_contract.${key}`);
      if (selected !== null) return selected;
    }
  }
  return {
    schema_version: QUOTA_SELECTED_TODO_SCHEMA_VERSION,
    source: "work_lane_contract.selected_todo_id",
    todo_id: selectedTodoId,
  };
}

export function lookupRawTodo(rawSummary: unknown, todoId: unknown): JsonObject | null {
  const normalizedTarget = normalizeTodoId(todoId);
  if (!isRecord(rawSummary) || normalizedTarget === null) return null;
  for (const value of Object.values(rawSummary)) {
    if (!Array.isArray(value)) continue;
    for (const item of value) {
      if (isRecord(item) && normalizeTodoId(item.todo_id) === normalizedTarget) {
        return item;
      }
    }
  }
  const authority = rawSummary.task_orchestration_authority;
  if (isRecord(authority) && Array.isArray(authority.candidate_items)) {
    for (const item of authority.candidate_items) {
      if (isRecord(item) && normalizeTodoId(item.todo_id) === normalizedTarget) {
        return item;
      }
    }
  }
  return null;
}

export function resolveSelectedTodoWriteContract(
  selectedTodo: unknown,
  rawSummaries: readonly unknown[],
): JsonObject | null {
  if (!isRecord(selectedTodo)) return null;
  const resolved: JsonObject = {...selectedTodo};
  if (Object.hasOwn(resolved, "required_write_scopes")) {
    return resolved;
  }
  const todoId = resolved.todo_id;
  for (const rawSummary of rawSummaries) {
    const rawMatch = lookupRawTodo(rawSummary, todoId);
    if (rawMatch === null) continue;
    for (const field of WRITE_CONTRACT_FIELDS) {
      if (!Object.hasOwn(resolved, field) && Object.hasOwn(rawMatch, field)) {
        resolved[field] = rawMatch[field];
      }
    }
    if (Object.hasOwn(resolved, "required_write_scopes")) {
      break;
    }
  }
  return resolved;
}

export function evaluateSelectedTodoProjectionPolicy(params: JsonObject): JsonObject {
  if (!isRecord(params) || params.schema_version !== QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `quota.selected_todo.project requires schema_version=${QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (typeof operation !== "string") {
    throw new EffectRuntimeRequestError("quota.selected_todo.project requires string operation");
  }
  let result: JsonValue = null;
  switch (operation) {
    case "project":
      result = projectSelectedTodo({
        agentLaneNextAction: params.agent_lane_next_action,
        workLaneContract: params.work_lane_contract,
        agentScopeFrontier: params.agent_scope_frontier,
      });
      break;
    case "lookup_raw":
      result = lookupRawTodo(params.raw_summary, params.todo_id);
      break;
    case "resolve_write_contract": {
      const summaries = Array.isArray(params.raw_summaries) ? params.raw_summaries : [];
      result = resolveSelectedTodoWriteContract(params.selected_todo, summaries);
      break;
    }
    default:
      throw new EffectRuntimeRequestError(`unsupported quota.selected_todo.project operation: ${operation}`);
  }
  return {
    schema_version: QUOTA_SELECTED_TODO_PROJECTION_RESULT_SCHEMA,
    result,
  };
}
