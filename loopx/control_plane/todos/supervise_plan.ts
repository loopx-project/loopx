/**
 * Single TypeScript authority for Goal User Todo supervision planning.
 *
 * Classifies active user todos strictly from typed Core fields (`task_class`,
 * `action_kind`, `decision_scope`, `supervise_recommendation`, dependency links)
 * with fail-closed defaults — never prose/title/regex scraping.
 */
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { compactPythonWhitespace } from "../coordination/todo_agents.ts";
import {
  normalizeTodoDecisionScope,
  normalizeTodoRequiredDecisionScopes,
} from "./decision_metadata.ts";

export const TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION = "todo_supervise_recommendation_v0";
export const TODO_SUPERVISE_PLAN_SCHEMA_VERSION = "todo_supervise_plan_v0";

export const TODO_SUPERVISE_RECOMMENDATION_ACTIONS = ["complete", "delegate"] as const;
export type TodoSuperviseRecommendationAction = typeof TODO_SUPERVISE_RECOMMENDATION_ACTIONS[number];

export const TODO_SUPERVISE_LANES = [
  "direct_typed_resolve",
  "agent_supervise",
  "hard_gate_hold",
  "deferred_or_blocked",
] as const;
export type TodoSuperviseLane = typeof TODO_SUPERVISE_LANES[number];

/**
 * Only explicitly reversible decision_scope kinds may bypass hard_gate_hold.
 * Everything else (production, public_claim, private_read, write_scope, resource,
 * other, unknown/future kinds, or malformed decision_scope) fails closed.
 */
export const AUTO_SUPERVISE_ALLOWED_DECISION_SCOPE_KINDS: ReadonlySet<string> = new Set([
  "direction",
]);

/**
 * Mirrors Core `USER_GATE_ACTION_KIND_HINTS` in `loopx/control_plane/todos/user_gate.py`.
 */
export const USER_GATE_ACTION_KIND_HINTS: readonly string[] = [
  "approval",
  "approve",
  "boundary",
  "gate",
  "blocker",
  "credential",
  "private",
  "production",
  "leaderboard",
  "submission",
  "public_claim",
];

/**
 * Additional irreversible action kinds held exclusively by Goal todo supervision
 * (even when `task_class: "user_action"` is explicit). Does not alter shared
 * `user_gate.py` / `quota_selection.ts` / `agent_scope_policy.ts` classification.
 */
export const SUPERVISE_IRREVERSIBLE_ACTION_KIND_HINTS: readonly string[] = [
  "merge",
  "publish",
  "release",
  "deploy",
  "send",
  "delete",
];

/**
 * Token/delimiter-boundary pattern covering `USER_GATE_ACTION_KIND_HINTS`,
 * `SUPERVISE_IRREVERSIBLE_ACTION_KIND_HINTS`, compound tokens (e.g. `public_claim`),
 * and common inflections (`approved`, `gated`, `merged`, `published`, `released`,
 * `deployed`, `sent`, `deleted`). Prevents false positives on unrelated words such
 * as `investigate`, `delegate`, `mitigate`, `aggregate`, `emerge`, `ascend`, `descend`.
 */
const SUPERVISE_HARD_GATE_ACTION_KIND_RE = new RegExp(
  "(?:^|[^a-z0-9])(?:" + [
    "approv(?:al|als|e|ed|es|ing)",
    "boundar(?:y|ies)",
    "gat(?:e|ed|es|ing)",
    "blockers?",
    "credentials?",
    "private",
    "production",
    "leaderboards?",
    "submissions?",
    "public[_-]claim(?:s|ed)?",
    "merg(?:e|ed|es|ing)",
    "publish(?:ed|es|ing)?",
    "releas(?:e|ed|es|ing)",
    "deploy(?:ed|s|ing|ments?)?",
    "(?:send(?:s|ing)?|sent)",
    "delet(?:e|ed|es|ing|ions?)",
  ].join("|") + ")(?:$|[^a-z0-9])",
  "u",
);

export function matchesSuperviseHardGateActionKind(actionKind: string): boolean {
  const normalized = actionKind.trim().toLowerCase();
  if (!normalized) return false;
  return SUPERVISE_HARD_GATE_ACTION_KIND_RE.test(normalized);
}

const RECOMMENDATION_FIELDS = new Set([
  "schema_version",
  "action",
  "summary",
  "reversible",
  "note",
]);
const RECOMMENDATION_ACTION_SET: ReadonlySet<string> = new Set(TODO_SUPERVISE_RECOMMENDATION_ACTIONS);
const PRIVATE_PATH_PATTERNS: readonly RegExp[] = [
  /(?:^|[\s"'`])\/(?:Users|home|data\d+|root|private\/var)\//u,
  /(?:^|[\s"'`])[A-Za-z]:\\/u,
  /\\\\[A-Za-z0-9._-]+\\/u,
];
const TODO_DONE_PREFIX = "todo_done:";
const DONE_STATUSES = new Set(["done", "completed", "verified"]);

export interface TodoSuperviseRecommendation extends JsonObject {
  readonly schema_version: typeof TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION;
  readonly action: TodoSuperviseRecommendationAction;
  readonly summary: string;
  readonly reversible: boolean;
  readonly note?: string;
}

export interface TodoSupervisePlanItem extends JsonObject {
  readonly todo_id: string;
  readonly title: string;
  readonly priority: string | null;
  readonly status: string;
  readonly lane: TodoSuperviseLane;
  readonly eligible: boolean;
  readonly blocking_downstream: boolean;
  readonly task_class: string | null;
  readonly bound_agent: string | null;
  readonly blocks_agent: string | null;
  readonly supervise_recommendation?: TodoSuperviseRecommendation;
}

export interface TodoSupervisePlan extends JsonObject {
  readonly schema_version: typeof TODO_SUPERVISE_PLAN_SCHEMA_VERSION;
  readonly goal_id: string;
  readonly open_count: number;
  readonly total: number;
  readonly truncated: boolean;
  readonly blocking_count: number;
  readonly direct_resolve_ids: string[];
  readonly agent_supervise_ids: string[];
  readonly hard_gate_hold_ids: string[];
  readonly deferred_or_blocked_ids: string[];
  readonly items: TodoSupervisePlanItem[];
}

function fail(message: string): never {
  throw new EffectRuntimeRequestError(message);
}

function hasPrivateAbsolutePath(value: string): boolean {
  return PRIVATE_PATH_PATTERNS.some(pattern => pattern.test(value));
}

function hasRawDecisionScope(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === "string") return value.trim().length > 0;
  return true;
}

function hasRawRequiredDecisionScopes(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "string") return value.trim().length > 0;
  return true;
}

/** Validate and normalize one structured `supervise_recommendation` object or JSON string. */
export function normalizeTodoSuperviseRecommendation(
  value: unknown,
  label = "supervise_recommendation",
): TodoSuperviseRecommendation | null {
  if (value === null || value === undefined) return null;
  let candidate: unknown = value;
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) return null;
    try {
      candidate = JSON.parse(trimmed);
    } catch {
      fail(`${label} must be a valid JSON object`);
    }
  }
  const raw = requireJsonObject(candidate, label);
  const unknown = Object.keys(raw).filter(key => !RECOMMENDATION_FIELDS.has(key));
  if (unknown.length > 0) {
    unknown.sort((left, right) => left.localeCompare(right));
    fail(`${label} has unsupported fields: ${unknown.join(", ")}`);
  }
  if (
    raw.schema_version !== undefined
    && raw.schema_version !== TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION
  ) {
    fail(`${label}.schema_version must be ${TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION}`);
  }
  const action = typeof raw.action === "string" ? raw.action.trim().toLowerCase() : "";
  if (!RECOMMENDATION_ACTION_SET.has(action)) {
    fail(`${label}.action must be one of: ${TODO_SUPERVISE_RECOMMENDATION_ACTIONS.join(", ")}`);
  }
  if (typeof raw.reversible !== "boolean") {
    fail(`${label}.reversible must be a boolean`);
  }
  if (typeof raw.summary !== "string") {
    fail(`${label}.summary must be a non-empty string`);
  }
  const summary = compactPythonWhitespace(raw.summary);
  if (!summary || summary.length > 240) {
    fail(`${label}.summary must be 1..240 characters`);
  }
  if (hasPrivateAbsolutePath(summary)) {
    fail(`${label}.summary must not contain private absolute paths`);
  }

  let note: string | undefined;
  if (raw.note !== undefined && raw.note !== null) {
    if (typeof raw.note !== "string") {
      fail(`${label}.note must be a string`);
    }
    const compactedNote = compactPythonWhitespace(raw.note);
    if (compactedNote.length > 400) {
      fail(`${label}.note must be at most 400 characters`);
    }
    if (compactedNote && hasPrivateAbsolutePath(compactedNote)) {
      fail(`${label}.note must not contain private absolute paths`);
    }
    if (compactedNote) note = compactedNote;
  }

  return {
    schema_version: TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
    action: action as TodoSuperviseRecommendationAction,
    summary,
    reversible: raw.reversible,
    ...(note !== undefined ? { note } : {}),
  };
}

function asString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap(entry => {
    const item = asString(entry);
    return item ? [item] : [];
  });
}

function isArchived(todo: JsonObject): boolean {
  const archiveState = asString(todo.archive_state).toLowerCase();
  return archiveState !== "" && archiveState !== "active";
}

function isDone(todo: JsonObject): boolean {
  if (todo.done === true) return true;
  return DONE_STATUSES.has(asString(todo.status).toLowerCase());
}

function normalizedStatus(todo: JsonObject): string {
  const raw = asString(todo.status).toLowerCase();
  if (isDone(todo)) return "done";
  if (raw === "blocked" || raw === "deferred") return raw;
  return "open";
}

function extractPriority(todo: JsonObject): string | null {
  const explicit = asString(todo.priority).toUpperCase();
  if (/^P[0-4]$/u.test(explicit)) return explicit;
  const text = asString(todo.text) || asString(todo.title);
  const match = /^\[(P[0-4])\]\s*/u.exec(text);
  return match ? match[1] : null;
}

function priorityRank(priority: string | null): number {
  switch (priority) {
    case "P0": return 0;
    case "P1": return 1;
    case "P2": return 2;
    case "P3": return 3;
    case "P4": return 4;
    default: return 5;
  }
}

function extractTitle(todo: JsonObject): string {
  const explicit = asString(todo.title);
  if (explicit) return explicit;
  return asString(todo.text).replace(/^\[(P[0-4])\]\s*/u, "").trim();
}

function isHardGateHold(todo: JsonObject): boolean {
  const normalizedClass = asString(todo.task_class).toLowerCase();
  if (normalizedClass === "user_gate") return true;

  if (hasRawDecisionScope(todo.decision_scope)) {
    try {
      const scope = normalizeTodoDecisionScope(todo.decision_scope);
      if (!scope || !AUTO_SUPERVISE_ALLOWED_DECISION_SCOPE_KINDS.has(scope.kind)) {
        return true;
      }
    } catch {
      return true;
    }
  }

  if (hasRawRequiredDecisionScopes(todo.required_decision_scopes)) {
    try {
      const scopes = normalizeTodoRequiredDecisionScopes(todo.required_decision_scopes);
      if (
        !scopes
        || scopes.length === 0
        || scopes.some(scope => !AUTO_SUPERVISE_ALLOWED_DECISION_SCOPE_KINDS.has(scope.kind))
      ) {
        return true;
      }
    } catch {
      return true;
    }
  }

  const actionKind = asString(todo.action_kind);
  if (actionKind && matchesSuperviseHardGateActionKind(actionKind)) {
    return true;
  }
  return false;
}

type RecommendationParseState =
  | { readonly kind: "absent" }
  | { readonly kind: "invalid" }
  | { readonly kind: "valid"; readonly value: TodoSuperviseRecommendation };

function parseRecommendationState(value: unknown): RecommendationParseState {
  if (value === null || value === undefined) return { kind: "absent" };
  if (typeof value === "string" && !value.trim()) return { kind: "absent" };
  try {
    const normalized = normalizeTodoSuperviseRecommendation(value);
    return normalized ? { kind: "valid", value: normalized } : { kind: "absent" };
  } catch {
    return { kind: "invalid" };
  }
}

function isBlockingDownstream(
  todo: JsonObject,
  todoId: string,
  agentTodos: readonly JsonObject[],
  agentById: ReadonlyMap<string, JsonObject>,
): boolean {
  if (isDone(todo) || isArchived(todo)) return false;
  if (asString(todo.task_class).toLowerCase() === "user_gate") return true;

  const targetIds = new Set<string>([
    ...asStringList(todo.blocks),
    ...asStringList(todo.successor_todo_ids),
  ]);
  const unblocksId = asString(todo.unblocks_todo_id);
  if (unblocksId) targetIds.add(unblocksId);

  for (const targetId of targetIds) {
    const target = agentById.get(targetId);
    if (!target || (!isDone(target) && !isArchived(target))) {
      return true;
    }
  }

  const resumeToken = `${TODO_DONE_PREFIX}${todoId}`;
  return agentTodos.some(agentTodo => {
    if (isDone(agentTodo) || isArchived(agentTodo)) return false;
    const blockedBy = asStringList(agentTodo.blocked_by);
    const dependsOn = asStringList(agentTodo.depends_on);
    return blockedBy.includes(todoId)
      || dependsOn.includes(todoId)
      || asString(agentTodo.resume_when) === resumeToken;
  });
}

/** Effect runtime handler `todo.supervise.plan`. */
export function evaluateTodoSupervisionPlan(params: JsonObject): TodoSupervisePlan {
  const goalId = requireNonEmptyString(params.goal_id, "goal_id");
  if (!Array.isArray(params.todos)) {
    fail("todos must be an array");
  }
  const todos = params.todos.map((entry, idx) => requireJsonObject(entry, `todos[${idx}]`));
  const agentTodos = todos.filter(todo => asString(todo.role).toLowerCase() === "agent");
  const agentById = new Map<string, JsonObject>();
  for (const agentTodo of agentTodos) {
    const aid = asString(agentTodo.todo_id);
    if (aid) agentById.set(aid, agentTodo);
  }

  const ranked: Array<{ index: number; item: TodoSupervisePlanItem }> = [];
  todos.forEach((todo, index) => {
    if (asString(todo.role).toLowerCase() !== "user") return;
    if (isArchived(todo) || isDone(todo)) return;
    if (asString(todo.superseded_by)) return;
    const todoId = asString(todo.todo_id);
    if (!todoId) return;

    const status = normalizedStatus(todo);
    const priority = extractPriority(todo);
    const title = extractTitle(todo);
    const taskClass = asString(todo.task_class) || null;
    const boundAgent = asString(todo.bound_agent) || null;
    const blocksAgent = asString(todo.blocks_agent) || null;
    const blocking = isBlockingDownstream(todo, todoId, agentTodos, agentById);
    const recState = parseRecommendationState(todo.supervise_recommendation);
    const recommendation = recState.kind === "valid" ? recState.value : null;

    let lane: TodoSuperviseLane;
    if (status === "deferred" || status === "blocked") {
      lane = "deferred_or_blocked";
    } else if (
      isHardGateHold(todo)
      || recState.kind === "invalid"
      || (recommendation && recommendation.reversible === false)
    ) {
      lane = "hard_gate_hold";
    } else if (recommendation && recommendation.reversible === true && recommendation.action === "complete") {
      lane = "direct_typed_resolve";
    } else {
      lane = "agent_supervise";
    }

    ranked.push({
      index,
      item: {
        todo_id: todoId,
        title,
        priority,
        status,
        lane,
        eligible: lane === "direct_typed_resolve" || lane === "agent_supervise",
        blocking_downstream: blocking,
        task_class: taskClass,
        bound_agent: boundAgent,
        blocks_agent: blocksAgent,
        ...(recommendation ? { supervise_recommendation: recommendation } : {}),
      },
    });
  });

  ranked.sort((a, b) => {
    if (a.item.blocking_downstream !== b.item.blocking_downstream) {
      return a.item.blocking_downstream ? -1 : 1;
    }
    const rankDiff = priorityRank(a.item.priority) - priorityRank(b.item.priority);
    if (rankDiff !== 0) return rankDiff;
    return a.index - b.index;
  });

  const items = ranked.map(entry => entry.item);
  let sourceOpenCount: number | null = null;
  if (params.source_open_count !== undefined && params.source_open_count !== null) {
    if (
      typeof params.source_open_count !== "number"
      || !Number.isSafeInteger(params.source_open_count)
      || params.source_open_count < 0
    ) {
      fail("source_open_count must be a non-negative integer");
    }
    sourceOpenCount = params.source_open_count;
  }
  let sourceTruncated = false;
  if (params.source_truncated !== undefined && params.source_truncated !== null) {
    if (typeof params.source_truncated !== "boolean") {
      fail("source_truncated must be a boolean");
    }
    sourceTruncated = params.source_truncated;
  }
  // Active-only counts computed strictly after done/archived/superseded filtering.
  const openCount = Math.max(items.length, sourceOpenCount ?? items.length);
  const total = openCount;
  const truncated = sourceTruncated || openCount > items.length;
  const directResolveIds = items.filter(i => i.lane === "direct_typed_resolve").map(i => i.todo_id);
  const agentSuperviseIds = items.filter(i => i.lane === "agent_supervise").map(i => i.todo_id);
  const hardGateHoldIds = items.filter(i => i.lane === "hard_gate_hold").map(i => i.todo_id);
  const deferredOrBlockedIds = items.filter(i => i.lane === "deferred_or_blocked").map(i => i.todo_id);

  return {
    schema_version: TODO_SUPERVISE_PLAN_SCHEMA_VERSION,
    goal_id: goalId,
    open_count: openCount,
    total,
    truncated,
    blocking_count: items.filter(i => i.blocking_downstream).length,
    direct_resolve_ids: directResolveIds,
    agent_supervise_ids: agentSuperviseIds,
    hard_gate_hold_ids: hardGateHoldIds,
    deferred_or_blocked_ids: deferredOrBlockedIds,
    items,
  };
}
