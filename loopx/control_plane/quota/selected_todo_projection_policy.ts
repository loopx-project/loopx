/** Single TypeScript owner for quota selected-Todo projection and write-contract enrichment. */
import {compactScopeActionText} from "../agents/agent_scope_policy.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";
import {projectTodoHandoffContext} from "../todos/handoff_projection.ts";
import {handoffReadSource, id as normalizeTodoId, normalizedTodoTextRevision} from "../todos/read_codec.ts";

export const QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA = "quota_selected_todo_projection_request_v0";
export const QUOTA_SELECTED_TODO_PROJECTION_RESULT_SCHEMA = "quota_selected_todo_projection_result_v0";
export const QUOTA_SELECTED_TODO_SCHEMA_VERSION = "quota_selected_todo_v0";

const SELECTED_TODO_COMPACT_FIELDS = [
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
  "agent_id",
  "selected_by",
  "confidence",
  "claim_required_before_work",
  "selection_binding",
  "selection_reason",
  "delivery_boundary",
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

function compactSelectedTodo(item: JsonObject, source: string): JsonObject | null {
  const todoId = normalizeTodoId(item.todo_id || item.id);
  const text = compactScopeActionText(item.text, 320);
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
  if (!item.content_revision && typeof item.text === "string") {
    const revision = normalizedTodoTextRevision(compactPythonWhitespace(item.text));
    if (revision) selected.content_revision = revision;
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
  monitor?: unknown;
  agentScopeFrontier?: unknown;
}): JsonObject | null {
  const {agentLaneNextAction, monitor, agentScopeFrontier} = params;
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

  if (!isRecord(monitor) || !isRecord(monitor.item) || typeof monitor.source !== "string") return null;
  return compactSelectedTodo(monitor.item, monitor.source);
}

export function resolveSelectedTodoWriteContract(
  selectedTodo: unknown,
  matches: readonly unknown[],
): JsonObject | null {
  if (!isRecord(selectedTodo)) return null;
  const resolved: JsonObject = {...selectedTodo};
  if (Object.hasOwn(resolved, "required_write_scopes")) {
    return resolved;
  }
  const todoId = normalizeTodoId(resolved.todo_id);
  for (const rawMatch of matches) {
    if (!todoId || !isRecord(rawMatch) || normalizeTodoId(rawMatch.todo_id) !== todoId) {
      throw new EffectRuntimeRequestError("write contract row does not match selected Todo");
    }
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
        monitor: params.monitor,
        agentScopeFrontier: params.agent_scope_frontier,
      });
      break;
    case "resolve_write_contract": {
      if (!Array.isArray(params.matches) || !isRecord(params.selected_todo)) {
        throw new EffectRuntimeRequestError("write contract requires selected Todo and matching rows");
      }
      result = resolveSelectedTodoWriteContract(params.selected_todo, params.matches);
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
