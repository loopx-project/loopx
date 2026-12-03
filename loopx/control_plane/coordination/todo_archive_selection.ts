import type { JsonObject } from "../effect_program.ts";
import {isStandingDecisionReceipt} from "../todos/standing_decision.ts";
import {
  canonicalAuthorityObject,
  requireAuthorityStoreId,
} from "./authority_store_codec.ts";
import {compareTodoPresentation} from "./todo_presentation.ts";

export const COORDINATION_TODO_ARCHIVE_SELECTION_SCHEMA =
  "loopx_coordination_todo_archive_selection_v0";

const TODO_ROLES = ["agent", "user"] as const;

export type CoordinationTodoArchiveRole = typeof TODO_ROLES[number];

export interface CoordinationTodoArchiveSelectionInput {
  readonly role: CoordinationTodoArchiveRole;
  readonly max_active_done: number;
  readonly todos: readonly JsonObject[];
  readonly todo_id?: string;
}

export type CoordinationTodoArchiveSelectionResult = JsonObject & {
  readonly schema_version: typeof COORDINATION_TODO_ARCHIVE_SELECTION_SCHEMA;
  readonly role: CoordinationTodoArchiveRole;
  readonly active_done_before: number;
  readonly active_done_after: number;
  readonly max_active_done: number;
  readonly moved_count: number;
  readonly moved_todo_ids: readonly string[];
  readonly retained_standing_decision_count: number;
};

function archiveRole(value: unknown): CoordinationTodoArchiveRole {
  if (value !== "agent" && value !== "user") {
    throw new TypeError("archive role must be one of: agent, user");
  }
  return value;
}

function archiveLimit(value: unknown): number {
  if (!Number.isSafeInteger(value) || Number(value) < 0) {
    throw new TypeError("max_active_done must be a non-negative safe integer");
  }
  return Number(value);
}

function archiveOrder(left: JsonObject, right: JsonObject): number {
  return compareTodoPresentation(left, right);
}

/** Select completed Todo ids without owning storage or applying mutations. */
export function selectCoordinationTodoArchive(
  input: CoordinationTodoArchiveSelectionInput,
): CoordinationTodoArchiveSelectionResult {
  const role = archiveRole(input.role);
  const maxActiveDone = archiveLimit(input.max_active_done);
  const targetTodoId = input.todo_id === undefined
    ? undefined
    : requireAuthorityStoreId(input.todo_id, "archive Todo id");
  const completed = input.todos
    .filter((todo) => todo.role === role && todo.archive_state === "active" &&
      todo.status === "done")
    .map((todo) => ({
      ...todo,
      todo_id: requireAuthorityStoreId(todo.todo_id, "completed Todo id"),
    }))
    .sort(archiveOrder);
  const completedIds = completed.map((todo) => String(todo.todo_id));
  if (new Set(completedIds).size !== completedIds.length) {
    throw new TypeError("completed Todo ids must be unique");
  }
  const retainedStanding = role === "user"
    ? completed.filter(isStandingDecisionReceipt) : [];
  const retainedIds = new Set(retainedStanding.map((todo) => String(todo.todo_id)));
  const movable = completed.filter((todo) => !retainedIds.has(String(todo.todo_id)));
  const movedTodoIds = targetTodoId !== undefined
    ? (movable.some((todo) => String(todo.todo_id) === targetTodoId) ? [targetTodoId] : [])
    : movable.slice(0, Math.min(movable.length, Math.max(0, completed.length - maxActiveDone)))
      .map((todo) => String(todo.todo_id));
  return {
    schema_version: COORDINATION_TODO_ARCHIVE_SELECTION_SCHEMA,
    role,
    active_done_before: completed.length,
    active_done_after: completed.length - movedTodoIds.length,
    max_active_done: maxActiveDone,
    moved_count: movedTodoIds.length,
    moved_todo_ids: movedTodoIds,
    retained_standing_decision_count: retainedStanding.length,
  };
}

/** Strict wire decoder used by the transitional Python compatibility writer. */
export function evaluateCoordinationTodoArchiveSelection(
  value: JsonObject,
): CoordinationTodoArchiveSelectionResult {
  const request = canonicalAuthorityObject(value, "Todo archive selection request");
  if (!Array.isArray(request.todos)) {
    throw new TypeError("todos must be an array");
  }
  return selectCoordinationTodoArchive({
    role: archiveRole(request.role),
    max_active_done: archiveLimit(request.max_active_done),
    ...(request.todo_id === undefined ? {} : {
      todo_id: requireAuthorityStoreId(request.todo_id, "archive Todo id"),
    }),
    todos: request.todos.map((todo, index) =>
      canonicalAuthorityObject(todo, `todos[${index}]`)),
  });
}
