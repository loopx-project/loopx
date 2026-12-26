import {COORDINATION_STATE_CONTRACT} from "../coordination/coordination_state_contract.generated.ts";
import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {publicSafeCompactText} from "../goals/vision_checkpoint.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {parseIsoTimestamp} from "../runtime_timestamp.ts";
import {readTodoPriority, TODO_PRIORITIES} from "../todos/priority.ts";

export const AGENT_MANAGEMENT_PROJECTION_SCHEMA_VERSION = "agent_management_projection_v0";
export const TODO_ROW_SCHEMA_VERSION = "todo_row_v0";
export const AGENT_MANAGEMENT_MODE = "read_only";
export const MAX_AGENT_ROWS = 24;
export const MAX_AGENT_TODOS = 8;
export const MAX_REFS = 1;
export const MAX_SESSION_BINDING_CANDIDATES = 3;
export const MAX_WORKSPACE_SCOPES = 4;
export const STALE_CLAIM_THRESHOLD_HOURS = 36;
export const MATERIAL_LIFECYCLE_CAPABILITY = "material_lifecycle";
export const LEASE_STATUS_UNAVAILABLE = "unavailable";

export const WORKER_LIFECYCLE_STATE_REGISTERED = "registered";
export const WORKER_LIFECYCLE_STATE_ADDRESSABLE = "addressable";
export const WORKER_LIFECYCLE_STATE_BOUND = "bound";
export const WORKER_LIFECYCLE_STATE_LAUNCHABLE = "launchable";
export const WORKER_LIFECYCLE_STATE_EXECUTING = "executing";
export const WORKER_LIFECYCLE_STATE_BLOCKED = "blocked";
export const WORKER_LIFECYCLE_STATE_UNKNOWN = "unknown";

export const EXECUTION_LANE_LIVE = "live";
export const EXECUTION_LANE_UNKNOWN_STATES = new Set<string>(["foreign_host", "unreadable"]);

export const AGENT_MATERIAL_FRONTIER_SCHEMA_VERSION = "agent_material_frontier_v0";
export const MATERIAL_HANDOFF_NOTE_SCHEMA_VERSION = "handoff_note_v1";
export const MATERIAL_HANDOFF_PROJECTION_SCHEMA_VERSION = "agent_material_handoff_projection_v0";
export const MAX_MATERIAL_HANDOFF_REFS = 4;

const FRONTIER_STATES = new Set<string>([
  "current",
  "inaccessible",
  "missing",
  "required_unread",
  "stale",
]);

const HANDOFF_NOTE_FIELDS = [
  "handoff_id",
  "todo_id",
  "goal_id",
  "from_agent",
  "to_agent",
  "intent",
  "summary",
  "evidence_refs",
  "unresolved_decisions",
  "blocked_on",
  "suggested_next_action",
  "source",
  "successor_todo_ids",
  "unblocks_todo_id",
  "excluded_agents",
] as const;

const TODO_GROUP_LIST_KEYS = [
  "items",
  "active_next_action_items",
  "active_next_action_executable_items",
  "first_open_items",
  "backlog_items",
  "unclaimed_priority_open_items",
  "claimed_open_items",
  "claimed_advancement_open_items",
  "claimed_monitor_open_items",
  "monitor_open_items",
  "current_agent_claimed_open_items",
  "current_agent_claimed_advancement_items",
  "current_agent_claimed_monitor_items",
  "blocker_items",
  "resume_blocked_items",
  "monitor_blocked_resume_candidates",
  "current_agent_monitor_blocked_resume_candidates",
  "unclaimed_monitor_blocked_resume_candidates",
  "executable_backlog_items",
  "deferred_items",
  "deferred_resume_candidates",
] as const;

const TODO_ROW_PASSTHROUGH_KEYS = [
  "required_capabilities",
  "required_write_scopes",
  "target_capabilities",
  "blocks_agent",
  "excluded_agents",
  "unblocks_todo_id",
  "successor_todo_ids",
  "resume_when",
  "updated_at",
] as const;

const TODO_ID_PATTERN = /^todo_[a-z0-9_-]{3,64}$/u;
const TODO_AGENT_CLAIM_PATTERN = /^[a-z][a-z0-9_.:@-]{0,79}$/u;
const MISSING_PRIORITY_RANK = COORDINATION_STATE_CONTRACT.todo_priority.missing_rank;

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asDict(value: unknown): JsonObject {
  return isPlainObject(value) ? {...value} : {};
}

function asList(value: unknown): JsonValue[] {
  return Array.isArray(value) ? [...value] : [];
}

function isEmptyJsonValue(value: unknown): boolean {
  if (value === null || value === undefined || value === "") return true;
  if (Array.isArray(value)) return value.length === 0;
  if (isPlainObject(value)) return Object.keys(value).length === 0;
  return false;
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

function nonemptyDict(values: Record<string, JsonValue | undefined>): JsonObject {
  const result: JsonObject = {};
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && !isEmptyJsonValue(value)) {
      result[key] = value;
    }
  }
  return result;
}

function appendUnique(target: string[], value: string | null): void {
  if (value && !target.includes(value)) {
    target.push(value);
  }
}

function compareCodePoint(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function compact(value: unknown, limit = 220): string | null {
  return publicSafeCompactText(value, limit);
}

function normalizeTodoClaimedBy(value: unknown): string | null {
  const candidate = compactPythonWhitespace(pythonStrOrEmpty(value))
    .toLowerCase()
    .replaceAll(" ", "-");
  return candidate && TODO_AGENT_CLAIM_PATTERN.test(candidate) ? candidate : null;
}

function normalizeTodoId(value: unknown): string | null {
  const candidate = pythonStrOrEmpty(value).trim().toLowerCase();
  if (!candidate) return null;
  return TODO_ID_PATTERN.test(candidate) ? candidate : null;
}

function stringList(value: unknown, limit = MAX_WORKSPACE_SCOPES): string[] {
  const items = Array.isArray(value)
    ? value
    : value !== null && value !== undefined && value !== ""
      ? [value]
      : [];
  const result: string[] = [];
  for (const item of items) {
    appendUnique(result, compact(item, 140));
    if (result.length >= limit) break;
  }
  return result;
}

function todoStatus(todo: JsonObject): string {
  const status = pythonStrOrEmpty(todo.status).trim().toLowerCase();
  return status || (isPythonTruthy(todo.done) ? "done" : "open");
}

function isDone(todo: JsonObject): boolean {
  const status = todoStatus(todo);
  return status === "done" || status === "archive" || status === "archived";
}

function indexRank(todo: JsonObject): number {
  const raw = todo.index;
  if (typeof raw === "boolean") return raw ? 1 : 0;
  if (typeof raw === "number" && Number.isFinite(raw)) return Math.trunc(raw);
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (/^[+-]?\d+$/u.test(trimmed)) {
      const parsed = Number.parseInt(trimmed, 10);
      if (Number.isSafeInteger(parsed)) return parsed;
    }
  }
  return 999_999;
}

function todoPriorityRankForRow(todo: JsonObject): number {
  const priority = readTodoPriority(todo);
  return priority === null ? MISSING_PRIORITY_RANK : TODO_PRIORITIES.indexOf(priority);
}

function isMonitorTodo(todo: JsonObject): boolean {
  return (
    todo.task_class === "continuous_monitor"
    || pythonStrOrEmpty(todo.action_kind).toLowerCase().includes("monitor")
  );
}

function isAgentLaneNextAction(todo: JsonObject): boolean {
  return (
    todo.schema_version === "agent_lane_next_action_v0"
    || pythonStrOrEmpty(todo.source).endsWith("agent_lane_next_action")
    || isPythonTruthy(todo.selected_by)
  );
}

function isRunnableAdvancementTodo(todo: JsonObject): boolean {
  return (
    todoStatus(todo) === "open"
    && todo.task_class !== "blocker"
    && !isMonitorTodo(todo)
  );
}

function currentTodoExecutionRank(todo: JsonObject): number {
  const status = todoStatus(todo);
  if (status === "open") {
    if (todo.task_class === "blocker") return 0;
    return isMonitorTodo(todo) ? 3 : 1;
  }
  if (status === "blocked") return 2;
  return 4;
}

function compareTodoSort(a: JsonObject, b: JsonObject): number {
  const doneDiff = (isDone(a) ? 1 : 0) - (isDone(b) ? 1 : 0);
  if (doneDiff !== 0) return doneDiff;
  const prioDiff = todoPriorityRankForRow(a) - todoPriorityRankForRow(b);
  if (prioDiff !== 0) return prioDiff;
  const idxDiff = indexRank(a) - indexRank(b);
  if (idxDiff !== 0) return idxDiff;
  return compareCodePoint(pythonStrOrEmpty(a.todo_id), pythonStrOrEmpty(b.todo_id));
}

function compareCurrentTodoSort(a: JsonObject, b: JsonObject): number {
  const runnableDiff = (isRunnableAdvancementTodo(a) ? 0 : 1) - (isRunnableAdvancementTodo(b) ? 0 : 1);
  if (runnableDiff !== 0) return runnableDiff;
  const activeStatusDiff =
    (todoStatus(a) === "open" || todoStatus(a) === "blocked" ? 0 : 1)
    - (todoStatus(b) === "open" || todoStatus(b) === "blocked" ? 0 : 1);
  if (activeStatusDiff !== 0) return activeStatusDiff;
  const nextActionDiff = (isAgentLaneNextAction(a) ? 0 : 1) - (isAgentLaneNextAction(b) ? 0 : 1);
  if (nextActionDiff !== 0) return nextActionDiff;
  const execDiff = currentTodoExecutionRank(a) - currentTodoExecutionRank(b);
  if (execDiff !== 0) return execDiff;
  const prioDiff = todoPriorityRankForRow(a) - todoPriorityRankForRow(b);
  if (prioDiff !== 0) return prioDiff;
  const idxDiff = indexRank(a) - indexRank(b);
  if (idxDiff !== 0) return idxDiff;
  return compareCodePoint(pythonStrOrEmpty(a.todo_id), pythonStrOrEmpty(b.todo_id));
}

function selectCurrentTodo(todos: readonly JsonObject[]): JsonObject | null {
  const openTodos = todos.filter((todo) => !isDone(todo));
  if (openTodos.length === 0) return null;
  openTodos.sort(compareCurrentTodoSort);
  return openTodos[0]!;
}

function selectBlockedTodo(todos: readonly JsonObject[]): JsonObject | null {
  const blockedTodos = todos.filter(
    (todo) => !isDone(todo) && (todoStatus(todo) === "blocked" || todo.task_class === "blocker"),
  );
  if (blockedTodos.length === 0) return null;
  blockedTodos.sort(compareTodoSort);
  return blockedTodos[0]!;
}

function todoAgentId(todo: JsonObject): string | null {
  return normalizeTodoClaimedBy(todo.claimed_by) ?? normalizeTodoClaimedBy(todo.agent_id);
}

function todoIdentityKey(todo: JsonObject): string {
  const todoId = pythonStrOrEmpty(todo.todo_id).trim();
  const goalId = pythonStrOrEmpty(todo.goal_id);
  const indexPart = todoId ? "" : pythonStrOrEmpty(todo.index);
  const textSource = isPythonTruthy(todo.text) ? todo.text : todo.title;
  const textPart = todoId ? "" : pythonStrOrEmpty(textSource);
  return JSON.stringify([goalId, todoId, indexPart, textPart]);
}

interface RawAgentBucket {
  agent_id: string;
  agent_model?: string;
  role?: string;
  goal_ids: string[];
  todos: JsonObject[];
}

function collectRegisteredAgents(statusPayload: JsonObject): Map<string, RawAgentBucket> {
  const rows = new Map<string, RawAgentBucket>();
  const runHistory = asDict(statusPayload.run_history);
  for (const goal of asList(runHistory.goals)) {
    if (!isPlainObject(goal)) continue;
    const goalId = compact(goal.id, 180);
    const coordination = asDict(goal.coordination);
    for (const rawAgent of asList(coordination.registered_agents)) {
      const agentId = normalizeTodoClaimedBy(rawAgent);
      if (!agentId) continue;
      let row = rows.get(agentId);
      if (!row) {
        row = {agent_id: agentId, agent_model: "peer_v1", goal_ids: [], todos: []};
        rows.set(agentId, row);
      }
      appendUnique(row.goal_ids, goalId);
    }
  }
  return rows;
}

function iterTodoGroupItems(group: JsonObject, goalId: string | null, source: string): JsonObject[] {
  const out: JsonObject[] = [];
  for (const key of TODO_GROUP_LIST_KEYS) {
    for (const todo of asList(group[key])) {
      if (!isPlainObject(todo)) continue;
      const row: JsonObject = {...todo};
      if (!Object.hasOwn(row, "goal_id")) row.goal_id = goalId;
      if (!Object.hasOwn(row, "source")) row.source = key === "items" ? source : `${source}.${key}`;
      out.push(row);
    }
  }
  return out;
}

function iterNextActionTodo(owner: JsonObject, goalId: string | null, source: string): JsonObject[] {
  const todo = owner.agent_lane_next_action;
  if (!isPlainObject(todo)) return [];
  const row: JsonObject = {...todo};
  if (!Object.hasOwn(row, "goal_id")) row.goal_id = goalId;
  if (!Object.hasOwn(row, "source")) row.source = source;
  return [row];
}

function collectStatusTodos(statusPayload: JsonObject): JsonObject[] {
  const queue = asDict(statusPayload.attention_queue);
  const todoIndex = asDict(statusPayload.todo_index);
  const unavailableGoals = new Set<JsonValue>(asList(todoIndex.unavailable_goal_ids));
  for (const item of asList(queue.items)) {
    if (isPlainObject(item) && item.todo_source === "unavailable") {
      unavailableGoals.add(item.goal_id ?? null);
    }
  }

  const candidates: JsonObject[] = [];
  const hints: JsonObject[] = [];
  for (const item of asList(queue.items)) {
    if (!isPlainObject(item)) continue;
    const goalId = compact(item.goal_id, 180);
    const containers: Array<[string, JsonObject]> = [
      ["attention_queue", item],
      ["project_asset", asDict(item.project_asset)],
    ];
    for (const [sourcePrefix, container] of containers) {
      hints.push(...iterNextActionTodo(container, goalId, `${sourcePrefix}.agent_lane_next_action`));
      candidates.push(...iterTodoGroupItems(asDict(container.agent_todos), goalId, `${sourcePrefix}.agent_todos`));
    }
  }

  for (const todo of asList(todoIndex.items)) {
    if (
      isPlainObject(todo)
      && pythonStrOrEmpty(todo.role) === "agent"
      && pythonStrOrEmpty(todo.source) !== "rollout_event_log"
    ) {
      const row: JsonObject = {...todo};
      if (!Object.hasOwn(row, "source")) row.source = "todo_index";
      candidates.push(row);
    }
  }

  const selected = new Map<string, JsonObject>();
  for (const hint of hints) {
    selected.set(todoIdentityKey(hint), hint);
  }
  const seen = new Set<string>();
  const result: JsonObject[] = [];
  for (const candidate of [...candidates, ...hints]) {
    if (unavailableGoals.has(candidate.goal_id ?? null)) continue;
    const identity = todoIdentityKey(candidate);
    if (seen.has(identity)) continue;
    seen.add(identity);
    let row = candidate;
    const hint = selected.get(identity);
    if (hint && isPythonTruthy(hint.selected_by)) {
      row = {...row};
      if (!Object.hasOwn(row, "selected_by")) row.selected_by = hint.selected_by;
    }
    result.push(row);
  }
  return result;
}

function safeMaterialText(value: unknown, field: string, limit = 220): string | null {
  const text = compactPythonWhitespace(pythonStrOrEmpty(value));
  if (!text) return null;
  if (Array.from(text).length > limit) {
    throw new EffectRuntimeRequestError(`${field} must be at most ${limit} characters`);
  }
  if (publicSafeCompactText(text, limit) !== text) {
    throw new EffectRuntimeRequestError(`${field} must be public-safe`);
  }
  return text;
}

function requiredMaterialText(value: unknown, field: string, limit = 220): string {
  const text = safeMaterialText(value, field, limit);
  if (!text) {
    throw new EffectRuntimeRequestError(`${field} is required`);
  }
  return text;
}

export function projectMaterialFrontierForHandoff(frontier: JsonObject): JsonObject {
  if (pythonStrOrEmpty(frontier.schema_version) !== AGENT_MATERIAL_FRONTIER_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(
      "material handoff requires an agent_material_frontier_v0 packet",
    );
  }
  const rawItems = frontier.items;
  if (!Array.isArray(rawItems) || rawItems.some((item) => !isPlainObject(item))) {
    throw new EffectRuntimeRequestError("agent material frontier items must be a list of objects");
  }

  const counts: Record<string, number> = {
    current: 0,
    inaccessible: 0,
    missing: 0,
    required_unread: 0,
    stale: 0,
  };
  const materialRefs: JsonObject[] = [];
  const seenIds = new Set<string>();

  for (const rawItem of rawItems as JsonObject[]) {
    const materialId = requiredMaterialText(
      rawItem.material_id,
      "material handoff material_id",
      180,
    );
    if (seenIds.has(materialId)) continue;
    seenIds.add(materialId);
    const state = requiredMaterialText(
      rawItem.state,
      `material handoff state for ${materialId}`,
      40,
    );
    if (!FRONTIER_STATES.has(state)) {
      throw new EffectRuntimeRequestError(`unsupported material frontier state: ${state}`);
    }
    counts[state] = (counts[state] ?? 0) + 1;

    if (materialRefs.length >= MAX_MATERIAL_HANDOFF_REFS) continue;
    const materialRef: JsonObject = {material_id: materialId};
    const relation = safeMaterialText(
      rawItem.relation,
      `material handoff relation for ${materialId}`,
      80,
    );
    const purpose = safeMaterialText(
      rawItem.purpose,
      `material handoff purpose for ${materialId}`,
      220,
    );
    if (relation) materialRef.relation = relation;
    if (purpose) materialRef.purpose = purpose;
    materialRefs.push(materialRef);
  }

  return {
    schema_version: MATERIAL_HANDOFF_PROJECTION_SCHEMA_VERSION,
    summary: {
      required_count: seenIds.size,
      current_count: counts.current!,
      stale_count: counts.stale!,
      missing_count: counts.missing!,
      inaccessible_count: counts.inaccessible!,
      required_unread_count: counts.required_unread!,
    },
    material_ref_count: seenIds.size,
    material_refs: materialRefs,
    material_refs_truncated: seenIds.size > materialRefs.length,
  };
}

export function buildMaterialHandoffNoteV1(handoffNote: JsonObject, frontier: JsonObject): JsonObject {
  const schemaVersion = pythonStrOrEmpty(handoffNote.schema_version);
  if (schemaVersion !== "handoff_note_v0" && schemaVersion !== MATERIAL_HANDOFF_NOTE_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError("material handoff requires a typed handoff_note_v0 or v1");
  }
  const projection = projectMaterialFrontierForHandoff(frontier);
  const payload: JsonObject = {};
  for (const key of HANDOFF_NOTE_FIELDS) {
    const val = handoffNote[key];
    if (val !== undefined && !isEmptyJsonValue(val)) {
      payload[key] = val;
    }
  }
  payload.schema_version = MATERIAL_HANDOFF_NOTE_SCHEMA_VERSION;
  payload.material_frontier_summary = projection.summary!;
  payload.material_ref_count = projection.material_ref_count!;
  payload.material_refs = projection.material_refs!;
  payload.material_refs_truncated = projection.material_refs_truncated!;
  return payload;
}

function collectAgentMaterialFrontiers(statusPayload: JsonObject): Map<string, JsonObject> {
  const rawFrontiers = statusPayload.agent_material_frontiers;
  const candidates = isPlainObject(rawFrontiers)
    ? Object.values(rawFrontiers)
    : asList(rawFrontiers);
  const frontiers = new Map<string, JsonObject>();
  for (const raw of candidates) {
    if (!isPlainObject(raw)) continue;
    if (pythonStrOrEmpty(raw.schema_version) !== AGENT_MATERIAL_FRONTIER_SCHEMA_VERSION) continue;
    const goalId = compact(raw.goal_id, 180);
    const agentId = normalizeTodoClaimedBy(raw.agent_id);
    if (goalId && agentId) {
      frontiers.set(JSON.stringify([goalId, agentId]), {...raw});
    }
  }
  return frontiers;
}

function agentMaterialFrontierKey(
  rawRow: RawAgentBucket,
  current: JsonObject | null,
  agentId: string,
  goalFilter: string | null,
): string | null {
  const rowGoalIds: string[] = [];
  for (const rawGoalId of rawRow.goal_ids) {
    appendUnique(rowGoalIds, compact(rawGoalId, 180));
  }
  const currentGoalId = current ? compact(current.goal_id, 180) : null;

  if (goalFilter) {
    if (
      (currentGoalId && currentGoalId !== goalFilter)
      || (rowGoalIds.length > 0 && !rowGoalIds.includes(goalFilter))
    ) {
      return null;
    }
    return JSON.stringify([goalFilter, agentId]);
  }
  if (currentGoalId) {
    return rowGoalIds.length > 0 && !rowGoalIds.includes(currentGoalId)
      ? null
      : JSON.stringify([currentGoalId, agentId]);
  }
  return rowGoalIds.length === 1 ? JSON.stringify([rowGoalIds[0], agentId]) : null;
}

function buildTodoRow(todo: JsonObject): JsonObject {
  const titleSource = isPythonTruthy(todo.title) ? todo.title : todo.text;
  const row: Record<string, JsonValue | undefined> = {
    schema_version: TODO_ROW_SCHEMA_VERSION,
    todo_id: normalizeTodoId(todo.todo_id),
    goal_id: compact(todo.goal_id, 180),
    role: "agent",
    status: todoStatus(todo),
    priority: compact(todo.priority, 40),
    title: compact(titleSource, 96),
    task_class: compact(todo.task_class, 80),
    action_kind: compact(todo.action_kind, 100),
    task_domain: compact(todo.task_domain, 100),
    claimed_by: normalizeTodoClaimedBy(todo.claimed_by),
  };
  const refs = todoRecordRefs(todo, normalizeTodoId(todo.todo_id));
  if (refs.length) row.record_refs = refs.slice(0, MAX_REFS);
  for (const key of TODO_ROW_PASSTHROUGH_KEYS) {
    const val = todo[key];
    if (val !== undefined && !isEmptyJsonValue(val)) {
      row[key] = val;
    }
  }
  return nonemptyDict(row);
}

function workspaceRefFromTodo(todo: JsonObject | null): JsonObject | null {
  if (!todo) return null;
  const raw = asDict(todo.workspace_ref);
  const scopeSource = isPythonTruthy(raw.write_scope)
    ? raw.write_scope
    : isPythonTruthy(todo.required_write_scopes)
      ? todo.required_write_scopes
      : todo.required_write_scope;
  const scopes = stringList(scopeSource);
  if (Object.keys(raw).length > 0) {
    const labelSource = isPythonTruthy(raw.label)
      ? raw.label
      : isPythonTruthy(raw.branch)
        ? raw.branch
        : raw.kind;
    const workspace: Record<string, JsonValue | undefined> = {
      kind: compact(isPythonTruthy(raw.kind) ? raw.kind : "unknown", 80),
      label: compact(labelSource, 140),
      path_safe: raw.path_safe === true,
    };
    const branch = compact(raw.branch, 120);
    if (branch) workspace.branch = branch;
    if (scopes.length > 0) workspace.write_scope = scopes;
    return nonemptyDict(workspace);
  }

  const policySource = isPythonTruthy(todo.worktree_policy)
    ? todo.worktree_policy
    : isPythonTruthy(todo.workspace_policy)
      ? todo.workspace_policy
      : todo.workspace_kind;
  const policy = compact(policySource, 120);
  if (!policy && scopes.length === 0) return null;
  const kind = (policy ?? "").toLowerCase().includes("worktree") ? "worktree" : "unknown";
  return nonemptyDict({
    kind,
    label: policy ?? "workspace not projected",
    path_safe: false,
    write_scope: scopes,
  });
}

function staleClaimHint(
  todo: JsonObject | null,
  agentId: string,
  nowUtcMs: number,
  currentGoalActive: boolean,
): JsonObject | null {
  if (!todo || isDone(todo) || todo.task_class === "continuous_monitor") return null;
  // Working on a different Goal is not evidence of progress on this claim.
  if (currentGoalActive) return null;
  const claimedBy = todoAgentId(todo) ?? agentId;
  if (!claimedBy) return null;
  const activitySource = isPythonTruthy(todo.updated_at) ? todo.updated_at : todo.latest_event_at;
  const lastActivity = compact(activitySource, 80);
  if (!lastActivity) {
    return {
      state: "activity_missing",
      claimed_by: claimedBy,
      reason: "claimed open todo has no projected activity timestamp",
      recommended_operator_action: "inspect evidence before considering reassignment",
    };
  }
  const parsed = parseIsoTimestamp(lastActivity);
  if (parsed === null) {
    return {
      state: "activity_unparsed",
      claimed_by: claimedBy,
      last_activity_at: lastActivity,
      reason: "projected activity timestamp could not be parsed",
      recommended_operator_action: "inspect status/evidence before considering reassignment",
    };
  }
  if ((nowUtcMs - parsed.getTime()) / 3_600_000 <= STALE_CLAIM_THRESHOLD_HOURS) {
    return null;
  }
  return {
    state: "suspected_stale",
    claimed_by: claimedBy,
    last_activity_at: lastActivity,
    threshold_hours: STALE_CLAIM_THRESHOLD_HOURS,
    reason: "last projected activity is older than the stale-claim warning threshold",
    recommended_operator_action: "ask the same agent to resume or inspect evidence before manual handoff",
  };
}

function todoRecordRefs(todo: JsonObject, todoId: string | null): string[] {
  const evidenceRefs: string[] = [];
  if (isPythonTruthy(todo.evidence) && todoId) {
    evidenceRefs.push(`todo:${todoId}:evidence`);
  }
  if (isPythonTruthy(todo.note) && todoId) {
    evidenceRefs.push(`todo:${todoId}:note`);
  }
  return evidenceRefs;
}

function refsFromTodo(todo: JsonObject): [string[], string[]] {
  const evidenceRefs: string[] = [];
  const handoffRefs: string[] = [];
  const handoff = asDict(todo.handoff_note);
  appendUnique(handoffRefs, compact(handoff.handoff_id, 140));
  for (const rawRef of asList(handoff.evidence_refs)) {
    appendUnique(evidenceRefs, compact(rawRef, 180));
  }
  const todoId = normalizeTodoId(todo.todo_id);
  evidenceRefs.push(...todoRecordRefs(todo, todoId));
  const latestEventKind = compact(todo.latest_event_kind, 80);
  if (latestEventKind && todoId) {
    evidenceRefs.push(`rollout_event:${latestEventKind}:${todoId}`);
  }
  for (const material of asList(todo.review_materials)) {
    if (isPlainObject(material)) {
      const refSource = isPythonTruthy(material.label) ? material.label : material.path;
      const ref = compact(refSource, 180);
      if (ref) evidenceRefs.push(ref);
    }
  }
  return [evidenceRefs.slice(0, MAX_REFS), handoffRefs.slice(0, MAX_REFS)];
}

function deriveAgentState(
  todos: readonly JsonObject[],
  current: JsonObject | null,
  hasSessionBinding: boolean,
  execution: JsonObject | null,
): string {
  const openTodos = todos.filter((todo) => !isDone(todo));
  const currentStatus = current && !isDone(current) ? todoStatus(current) : null;
  if (current && currentStatus !== null) {
    if (currentStatus === "blocked" || (currentStatus === "open" && current.task_class === "blocker")) {
      return WORKER_LIFECYCLE_STATE_BLOCKED;
    }
    if (currentStatus === "open" && isMonitorTodo(current)) {
      return "monitoring";
    }
  }

  const facts = execution ?? {};
  const lane = pythonStrOrEmpty(facts.lane);
  if (
    lane === EXECUTION_LANE_LIVE
    || facts.delegation_worker_active === true
    || facts.managed_session_active === true
  ) {
    return WORKER_LIFECYCLE_STATE_EXECUTING;
  }
  const lease = asDict(facts.lease);
  if (
    EXECUTION_LANE_UNKNOWN_STATES.has(lane)
    || lease.status === LEASE_STATUS_UNAVAILABLE
    || (lease.status === "active" && lease.expired === true)
  ) {
    return WORKER_LIFECYCLE_STATE_UNKNOWN;
  }

  if (current && currentStatus !== null && currentStatus !== "open") {
    return "waiting";
  }
  if (current && !isDone(current) && hasSessionBinding) {
    return WORKER_LIFECYCLE_STATE_BOUND;
  }
  if (openTodos.length > 0) {
    return WORKER_LIFECYCLE_STATE_LAUNCHABLE;
  }
  if (hasSessionBinding) {
    return WORKER_LIFECYCLE_STATE_ADDRESSABLE;
  }
  return WORKER_LIFECYCLE_STATE_REGISTERED;
}

function buildExecutionRow(facts: unknown, current: JsonObject | null): JsonObject | null {
  if (!isPlainObject(facts)) return null;
  const row: JsonObject = {};
  const lane = compact(facts.lane, 40);
  if (lane) row.lane = lane;
  const holder = asDict(facts.lane_holder);
  if (Object.keys(holder).length > 0) {
    const filteredHolder: JsonObject = {};
    for (const key of ["host", "pid", "acquired_at"] as const) {
      const value = holder[key];
      if (value !== undefined && value !== null && value !== "") {
        filteredHolder[key] = value;
      }
    }
    row.lane_holder = filteredHolder;
  }
  if (facts.delegation_worker_active === true) {
    row.delegation_worker_active = true;
  }
  const activeGoals = asList(facts.managed_session_active_goal_ids)
    .filter((id): id is string => typeof id === "string" && id.trim().length > 0);
  if (activeGoals.length > 0 || facts.managed_session_active === true) {
    row.managed_session_active = true;
    // The directory reuses this row. Carry only the current Todo's visible
    // Goal through that round trip. Aggregate activity alone cannot clear a claim.
    if (typeof current?.goal_id === "string" && activeGoals.includes(current.goal_id)) {
      row.managed_session_active_goal_ids = [current.goal_id];
    }
  }
  const managedSessionId = compact(facts.managed_session_id, 80);
  if (managedSessionId) {
    row.managed_session_id = managedSessionId;
  }
  const managedActivity = compact(facts.managed_session_activity_at, 80);
  if (managedActivity) {
    row.managed_session_activity_at = managedActivity;
  }
  const lease = asDict(facts.lease);
  const leaseStatus = compact(lease.status, 40);
  if (leaseStatus) {
    const leaseRow: JsonObject = {status: leaseStatus};
    if (typeof lease.expired === "boolean") {
      leaseRow.expired = lease.expired;
    }
    row.lease = leaseRow;
  }
  return Object.keys(row).length > 0 ? row : null;
}

function lastActivityAt(todos: readonly JsonObject[], execution: JsonObject | null = null): string | null {
  let best: string | null = null;
  for (const todo of todos) {
    const source = isPythonTruthy(todo.updated_at) ? todo.updated_at : todo.latest_event_at;
    const item = compact(source, 80);
    if (item && (best === null || item > best)) {
      best = item;
    }
  }
  if (execution) {
    const candidates = [
      compact(execution.managed_session_activity_at, 80),
      compact(asDict(execution.lane_holder).acquired_at, 80),
    ];
    for (const item of candidates) {
      if (item && (best === null || item > best)) {
        best = item;
      }
    }
  }
  return best;
}

function safeNextAction(todo: JsonObject | null): string {
  if (!todo) return "Inspect status projection before taking work.";
  const todoId = normalizeTodoId(todo.todo_id);
  if (todoStatus(todo) === "deferred") {
    return todoId ? `Wait for deferred todo ${todoId} resume condition.` : "Wait for deferred todo resume condition.";
  }
  return todoId ? `Continue projected todo ${todoId}.` : "Inspect projected todo.";
}

function groupSessionBindingCandidates(
  acceptedBindings: readonly JsonValue[],
): Map<string, JsonObject[]> {
  const candidates = new Map<string, JsonObject[]>();
  for (const rawBinding of acceptedBindings) {
    if (!isPlainObject(rawBinding)) continue;
    const agentId = typeof rawBinding.agent_id === "string" ? rawBinding.agent_id : "";
    if (!agentId) continue;
    let bucket = candidates.get(agentId);
    if (!bucket) {
      bucket = [];
      candidates.set(agentId, bucket);
    }
    bucket.push({
      thread_id: compact(rawBinding.thread_id, 120),
      host_surface: compact(rawBinding.host_surface, 60),
    });
  }
  return candidates;
}

function buildAgentRow(
  agentId: string,
  rawRow: RawAgentBucket,
  sessionBindingCandidates: Map<string, JsonObject[]>,
  factsByAgent: JsonObject,
  materialFrontiers: Map<string, JsonObject>,
  goalFilter: string | null,
  nowUtcMs: number,
): JsonObject {
  const allTodos = rawRow.todos.map((todo) => ({...todo}));
  const current = selectCurrentTodo(allTodos);
  const blocked = selectBlockedTodo(allTodos);
  let todos = [...allTodos].sort(compareTodoSort);
  if (current) {
    const currentIdentity = todoIdentityKey(current);
    todos = [current, ...todos.filter((todo) => todoIdentityKey(todo) !== currentIdentity)];
  }
  todos = todos.slice(0, MAX_AGENT_TODOS);

  const evidenceRefs: string[] = [];
  const handoffRefs: string[] = [];
  for (const todo of todos) {
    const [todoEvidence, todoHandoffs] = refsFromTodo(todo);
    for (const ref of todoEvidence) appendUnique(evidenceRefs, ref);
    for (const ref of todoHandoffs) appendUnique(handoffRefs, ref);
  }

  const execution = buildExecutionRow(factsByAgent[agentId], current);
  const bindingCandidates = sessionBindingCandidates.get(agentId);
  const agentRow: Record<string, JsonValue | undefined> = {
    agent_id: agentId,
    agent_model: rawRow.agent_model ?? "unregistered",
    state: deriveAgentState(allTodos, current, Boolean(bindingCandidates && bindingCandidates.length > 0), execution),
    current_todo: current ? buildTodoRow(current) : null,
    next_action: safeNextAction(current),
    last_activity_at: lastActivityAt(todos, execution),
    execution,
    evidence_refs: evidenceRefs.slice(0, MAX_REFS),
    handoff_refs: handoffRefs.slice(0, MAX_REFS),
    goal_ids: rawRow.goal_ids.slice(0, MAX_REFS),
  };

  if (bindingCandidates && bindingCandidates.length > 0) {
    agentRow.session_binding_candidates = bindingCandidates.slice(0, MAX_SESSION_BINDING_CANDIDATES);
    agentRow.session_binding_count = bindingCandidates.length;
  }

  const frontierKey = agentMaterialFrontierKey(rawRow, current, agentId, goalFilter);
  const materialFrontier = frontierKey ? materialFrontiers.get(frontierKey) : undefined;
  if (materialFrontier) {
    agentRow.material_frontier = projectMaterialFrontierForHandoff(materialFrontier);
    const handoffNote = current ? asDict(current.handoff_note) : {};
    if (Object.keys(handoffNote).length > 0) {
      agentRow.handoff_note = buildMaterialHandoffNoteV1(handoffNote, materialFrontier);
    }
  }

  const workspaceRef = workspaceRefFromTodo(current);
  if (workspaceRef) agentRow.workspace_ref = workspaceRef;

  if (blocked && (!current || todoIdentityKey(blocked) !== todoIdentityKey(current))) {
    agentRow.blocked_on = buildTodoRow(blocked);
  }

  const staleHint = staleClaimHint(
    current, agentId, nowUtcMs, asList(execution?.managed_session_active_goal_ids).length > 0,
  );
  if (staleHint) agentRow.stale_claim_hint = staleHint;

  return nonemptyDict(agentRow);
}

export function projectAgentManagement(value: unknown): JsonObject {
  const request = requireJsonObject(value, "agent management projection request");
  const statusPayload = asDict(request.status_payload);
  const materialProjectionEnabled = request.material_projection_enabled === true;
  const executionFacts = asDict(request.execution_facts);
  const executionFactsCollected = request.execution_facts_collected === true;
  const acceptedBindings = asList(request.accepted_bindings);
  const generatedAt = typeof request.generated_at === "string" && request.generated_at
    ? request.generated_at
    : new Date().toISOString().replace(/\.\d{3}Z$/u, "Z");
  const nowParsed = typeof request.now_utc_iso === "string"
    ? parseIsoTimestamp(request.now_utc_iso)
    : null;
  const nowUtcMs = nowParsed !== null ? nowParsed.getTime() : Date.now();

  const rowsByAgent = collectRegisteredAgents(statusPayload);
  const registeredIds = new Set<string>(rowsByAgent.keys());
  const materialFrontiers = materialProjectionEnabled
    ? collectAgentMaterialFrontiers(statusPayload)
    : new Map<string, JsonObject>();
  const goalFilter = compact(statusPayload.goal_filter, 180);
  const sessionBindingCandidates = groupSessionBindingCandidates(acceptedBindings);

  for (const todo of collectStatusTodos(statusPayload)) {
    const agentId = todoAgentId(todo);
    if (!agentId) continue;
    let row = rowsByAgent.get(agentId);
    if (!row) {
      row = {agent_id: agentId, role: "agent", goal_ids: [], todos: []};
      rowsByAgent.set(agentId, row);
    }
    appendUnique(row.goal_ids, compact(todo.goal_id, 180));
    row.todos.push(todo);
  }

  const afterAgentRaw = request.after_agent_id;
  const pageCursor = isPythonTruthy(afterAgentRaw) ? pythonStrOrEmpty(afterAgentRaw).trim() : null;
  const sortedAgentIds = [...rowsByAgent.keys()].sort(compareCodePoint);
  const agents: JsonObject[] = [];
  let selectedAgentCount = 0;

  for (const agentId of sortedAgentIds) {
    if (pageCursor !== null && agentId <= pageCursor) continue;
    selectedAgentCount += 1;
    if (agents.length >= MAX_AGENT_ROWS) {
      if (pageCursor === null) break;
      continue;
    }
    agents.push(buildAgentRow(
      agentId,
      rowsByAgent.get(agentId)!,
      sessionBindingCandidates,
      executionFacts,
      materialFrontiers,
      goalFilter,
      nowUtcMs,
    ));
  }

  const sourceSummary: JsonObject = {
    registered_agent_count: registeredIds.size,
    projected_agent_count: agents.length,
    todo_source:
      "status.attention_queue + authoritative status.todo_index rows; "
      + "event-only rollout receipts are evidence, not runtime work",
  };
  const diagnosticAgentCount = rowsByAgent.size - registeredIds.size;
  if (diagnosticAgentCount > 0) {
    sourceSummary.diagnostic_agent_count = diagnosticAgentCount;
  }
  if (pageCursor !== null) {
    sourceSummary.selected_agent_count = selectedAgentCount;
  }
  if (materialFrontiers.size > 0) {
    sourceSummary.material_frontier_count = materialFrontiers.size;
  }
  if (executionFactsCollected) {
    sourceSummary.execution_facts_collected = true;
  }

  return nonemptyDict({
    schema_version: AGENT_MANAGEMENT_PROJECTION_SCHEMA_VERSION,
    mode: AGENT_MANAGEMENT_MODE,
    goal_id: goalFilter,
    generated_at: generatedAt,
    truth_contract: {
      todo_is_runtime_work_item: true,
      projection_is_writable: false,
      introduces_task_runtime: false,
      write_api: false,
    },
    source_summary: sourceSummary,
    agents,
  });
}

export function projectAgentGoals(value: unknown): JsonObject {
  const request = requireJsonObject(value, "projected agent goals request");
  const statusPayload = asDict(request.status_payload);
  const goals: Record<string, Record<string, {spellings: string[]; open_todo_ids: string[]}>> = {};

  const add = (goalIdRaw: unknown, rawAgent: unknown, todoId: string | null = null): void => {
    const goal = pythonStrOrEmpty(goalIdRaw).trim();
    const agentId = normalizeTodoClaimedBy(rawAgent);
    if (!goal || !agentId) return;
    const goalBucket = goals[goal] ?? (goals[goal] = {});
    const work = goalBucket[agentId] ?? (goalBucket[agentId] = {spellings: [agentId], open_todo_ids: []});
    const rawSpelling = pythonStrOrEmpty(rawAgent).trim();
    appendUnique(work.spellings, rawSpelling || null);
    appendUnique(work.open_todo_ids, todoId);
  };

  const runHistory = asDict(statusPayload.run_history);
  for (const goal of asList(runHistory.goals)) {
    if (!isPlainObject(goal)) continue;
    for (const rawAgent of asList(asDict(goal.coordination).registered_agents)) {
      add(goal.id, rawAgent);
    }
  }
  for (const todo of collectStatusTodos(statusPayload)) {
    if (!isDone(todo)) {
      add(todo.goal_id, todoAgentId(todo), normalizeTodoId(todo.todo_id));
    }
  }
  return {goals: goals as unknown as JsonObject};
}

export function projectRegisteredAgentIds(value: unknown): JsonObject {
  const request = requireJsonObject(value, "registered agent ids request");
  const statusPayload = asDict(request.status_payload);
  const rows = collectRegisteredAgents(statusPayload);
  return {agent_ids: [...rows.keys()].sort(compareCodePoint)};
}

export function handleProjectMaterialFrontierForHandoff(value: unknown): JsonObject {
  const request = requireJsonObject(value, "material handoff frontier request");
  const frontier = requireJsonObject(request.frontier, "frontier");
  return projectMaterialFrontierForHandoff(frontier);
}

export function handleBuildMaterialHandoffNoteV1(value: unknown): JsonObject {
  const request = requireJsonObject(value, "material handoff note request");
  const handoffNote = requireJsonObject(request.handoff_note, "handoff_note");
  const frontier = requireJsonObject(request.frontier, "frontier");
  return buildMaterialHandoffNoteV1(handoffNote, frontier);
}
