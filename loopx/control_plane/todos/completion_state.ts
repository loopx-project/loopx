import type { JsonObject } from "../effect_program.ts";
import type { TodoStatus } from "./completion_fence.ts";
import valueCodec from "./completion_value_codec.json" with {type: "json"};
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireBoolean as requiredBoolean,
  requireJsonObject as requiredObject,
  requireStringArray as stringArray,
  requireStringLiteral,
} from "../runtime_decode.ts";

export const TODO_COMPLETION_STATE_REQUEST_SCHEMA =
  "loopx_todo_completion_state_request_v0";
export const TODO_COMPLETION_STATE_RESULT_SCHEMA =
  "loopx_todo_completion_state_result_v0";

export const TODO_COMPLETION_CONTINUATIONS = [
  "active_goal",
  "successor",
  "no_followup",
] as const;
export const TODO_COMPLETION_RECOVERIES = [
  "same_turn_terminal_closeout",
  "lifecycle_reentry_terminal_closeout",
] as const;

export type TodoCompletionContinuation =
  (typeof TODO_COMPLETION_CONTINUATIONS)[number];
export type TodoCompletionRecovery =
  (typeof TODO_COMPLETION_RECOVERIES)[number];
export type TodoCompletionNormalizationKind =
  | "no_followup"
  | "continuation"
  | "recovery";

export interface TodoCompletionStateResult extends JsonObject {
  schema_version: typeof TODO_COMPLETION_STATE_RESULT_SCHEMA;
  continuation: TodoCompletionContinuation;
  recovery: TodoCompletionRecovery | null;
}

function optionalBoolean(value: unknown, label: string): boolean | null {
  if (value === null || value === undefined) return null;
  return requiredBoolean(value, label);
}

function optionalString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string or null`);
  }
  return value;
}

function requestObject(value: unknown, operation: string): JsonObject {
  const request = requiredObject(value, `todo.completion_state.${operation} params`);
  if (request.schema_version !== TODO_COMPLETION_STATE_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError("Todo completion state request schema mismatch");
  }
  return request;
}

export function normalizeTodoNoFollowup(value: unknown): boolean | null {
  if (typeof value === "boolean") return value;
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError("no_followup must be a boolean, string, or null");
  }
  const candidate = value.trim().toLowerCase();
  if (valueCodec.true_tokens.includes(candidate)) {
    return true;
  }
  if (valueCodec.false_tokens.includes(candidate)) return false;
  return null;
}

export function normalizeTodoCompletionContinuation(
  value: unknown,
): TodoCompletionContinuation | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError("completion_continuation must be a string or null");
  }
  const candidate = value.trim().toLowerCase();
  return TODO_COMPLETION_CONTINUATIONS.some((item) => item === candidate)
    ? candidate as TodoCompletionContinuation
    : null;
}

export function requireTodoCompletionContinuation(
  value: unknown,
): TodoCompletionContinuation {
  const normalized = normalizeTodoCompletionContinuation(value);
  if (normalized !== null) return normalized;
  throw new EffectRuntimeRequestError(
    "completion_continuation must be one of: active_goal, successor, no_followup",
  );
}

export function normalizeTodoCompletionRecovery(
  value: unknown,
): TodoCompletionRecovery | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError("completion_recovery must be a string or null");
  }
  const candidate = value.trim().toLowerCase();
  return TODO_COMPLETION_RECOVERIES.some((item) => item === candidate)
    ? candidate as TodoCompletionRecovery
    : null;
}

export function requireTodoCompletionMetadata(
  key: string,
  value: unknown,
): TodoCompletionContinuation | TodoCompletionRecovery | null {
  if (key === "completion_continuation") {
    return requireTodoCompletionContinuation(value);
  }
  const normalized = normalizeTodoCompletionRecovery(value);
  if (normalized !== null || value === null || value === undefined || value === "") {
    return normalized;
  }
  throw new EffectRuntimeRequestError(
    "completion_recovery must be same_turn_terminal_closeout or " +
      "lifecycle_reentry_terminal_closeout",
  );
}

export interface TodoCompletionStateObservation {
  status: TodoStatus;
  storedNoFollowup: boolean;
  storedContinuation: TodoCompletionContinuation | null;
  hasSuccessor: boolean;
  requestedNoFollowup: boolean;
  lifecycle: boolean;
}

const rejectionMessages = {
  contradictory: "durable completion_continuation contradicts no_followup",
  both: "todo completion cannot record both no_followup and a successor",
  lifecycle: "Todo lifecycle reentry requires terminal closeout of a completed active_goal Todo",
};

export type TodoCompletionStateDecision =
  | { kind: "reject"; code: keyof typeof rejectionMessages }
  | { kind: "accept"; continuation: TodoCompletionContinuation; recovery: TodoCompletionRecovery | null };

function continuationForIntent(noFollowup: boolean, hasSuccessor: boolean): TodoCompletionContinuation | null {
  if (noFollowup) return hasSuccessor ? null : "no_followup";
  return hasSuccessor ? "successor" : "active_goal";
}

export function completionContinuationForWrite(
  noFollowup: boolean,
  hasSuccessor: boolean,
): TodoCompletionContinuation {
  const continuation = continuationForIntent(noFollowup, hasSuccessor);
  if (continuation === null) throw new EffectRuntimeRequestError(rejectionMessages.both);
  return continuation;
}

export function classifyTodoCompletionState(
  observation: TodoCompletionStateObservation,
): TodoCompletionStateDecision {
  const {status, storedNoFollowup, storedContinuation, requestedNoFollowup, hasSuccessor, lifecycle} = observation;
  if (status === "done" && storedContinuation !== null &&
      storedNoFollowup !== (storedContinuation === "no_followup")) {
    return {kind: "reject", code: "contradictory"};
  }
  const continuation = continuationForIntent(requestedNoFollowup || storedNoFollowup, hasSuccessor);
  if (continuation === null) return {kind: "reject", code: "both"};
  const closeout = status === "done" && requestedNoFollowup && storedContinuation === "active_goal";
  if (lifecycle && !closeout) return {kind: "reject", code: "lifecycle"};
  const recovery = !closeout ? null : lifecycle
    ? "lifecycle_reentry_terminal_closeout" : "same_turn_terminal_closeout";
  return {kind: "accept", continuation, recovery};
}

export function selectTodoCompletionState(value: unknown): TodoCompletionStateResult {
  const request = requestObject(value, "evaluate");
  const todo = requiredObject(request.todo, "todo");
  const source = request.completion_identity_source == null ? null : requireStringLiteral(
    request.completion_identity_source,
    ["turn_settlement", "unscoped_completion", "lifecycle_reentry"],
    "completion_identity_source",
  );
  const decision = classifyTodoCompletionState({
    status: requireStringLiteral(optionalString(todo.status, "todo.status")?.trim().toLowerCase(),
      ["open", "done", "blocked", "deferred"], "todo.status"),
    storedNoFollowup: normalizeTodoNoFollowup(todo.no_followup) === true,
    storedContinuation: normalizeTodoCompletionContinuation(todo.completion_continuation),
    requestedNoFollowup: requiredBoolean(request.requested_no_followup, "requested_no_followup"),
    hasSuccessor: requiredBoolean(request.has_successor, "has_successor"),
    lifecycle: source === "lifecycle_reentry",
  });
  if (decision.kind === "reject") throw new EffectRuntimeRequestError(rejectionMessages[decision.code]);
  return {
    schema_version: TODO_COMPLETION_STATE_RESULT_SCHEMA,
    continuation: decision.continuation,
    recovery: decision.recovery,
  };
}

export function buildTodoCompletionMetadataUpdates(value: unknown): JsonObject {
  const request = requestObject(value, "metadata_updates");
  const block = requiredObject(request.block, "block");
  const explicit = request.completion_continuation == null ? null
    : requireTodoCompletionContinuation(request.completion_continuation);
  const recovery = requireTodoCompletionMetadata("completion_recovery", request.completion_recovery);
  const target = optionalString(request.target_status, "target_status");
  const normalized = optionalString(request.normalized_status, "normalized_status");
  const finalizing = target === "done" && normalized === "done";
  const updates: JsonObject = {};
  if (finalizing || explicit !== null || recovery !== null) {
    const stored = normalizeTodoCompletionContinuation(block.completion_continuation);
    const requested = optionalBoolean(request.no_followup, "no_followup");
    // Selection preserves a durable flag. A plain field edit can explicitly clear it.
    const storedNoFollowup = normalizeTodoNoFollowup(block.no_followup) === true;
    const noFollowup = explicit === null ? requested ?? storedNoFollowup : requested || storedNoFollowup;
    const ids = request.successor_todo_ids == null
      ? stringArray(block.successor_todo_ids ?? [], "block.successor_todo_ids")
      : stringArray(request.successor_todo_ids, "successor_todo_ids");
    // A transaction can select a new successor before its ids are allocated.
    const hasSuccessor = ids.length > 0 || (request.successor_todo_ids == null && explicit === "successor");
    const expected = completionContinuationForWrite(noFollowup, hasSuccessor);
    const continuation = explicit ?? stored ?? (finalizing ? expected : null);
    if (continuation !== expected) {
      throw new EffectRuntimeRequestError("completion_continuation contradicts no_followup or successor_todo_ids");
    }
    const effectiveRecovery = recovery ?? requireTodoCompletionMetadata("completion_recovery", block.completion_recovery);
    if (effectiveRecovery !== null && continuation !== "no_followup") {
      throw new EffectRuntimeRequestError("completion_recovery requires a no_followup continuation");
    }
    if (explicit !== null || stored === null) updates.completion_continuation = continuation;
    if (recovery !== null) updates.completion_recovery = recovery;
  }
  return {schema_version: TODO_COMPLETION_STATE_RESULT_SCHEMA, updates};
}
