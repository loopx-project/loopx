/**
 * A Goal's tasks as the scoped status lists them (`/api/loopx/status.json?goal_id=`): each role's todo rows
 * with their own status, priority, owner, dependencies and class, plus the Core Todo read/write APIs
 * (dry-run/apply creation, exact detail inspection, completed history pagination, delivery map and typed updates).
 */
import type { GoalInlineTurnArtifact } from './goal-loop-turn';
import { taskHandoffBasis } from './launch';
import { LoopxStatusError } from './status';
import { getLoopxHostId, loopxApiPath } from './host-url';
import {
  buildTodoMutationPayload,
  classifyTodoScopeError,
  defaultTodoActorAgent,
  isUserGateTask,
  nextMorningResumeWhen,
  type GateDecisionOutcome,
  type TaskRole,
  type TodoMutationKind,
  type TodoMutationRequest,
} from './mutation-payload';

export {
  buildTodoMutationPayload,
  classifyTodoScopeError,
  defaultTodoActorAgent,
  isUserGateTask,
  nextMorningResumeWhen,
  type GateDecisionOutcome,
  type TaskRole,
  type TodoMutationKind,
  type TodoMutationRequest,
};

export type TaskState = 'open' | 'blocked' | 'deferred' | 'done';

export interface DecisionScope {
  kind: string;
  granularity: string;
  scopeKey: string;
}

export type CoreTodoSuperviseLane =
  | 'direct_typed_resolve'
  | 'agent_supervise'
  | 'hard_gate_hold'
  | 'deferred_or_blocked';

export interface CoreTodoSuperviseRecommendation {
  schemaVersion: string;
  action: 'complete' | 'delegate';
  summary: string;
  reversible: boolean;
  note?: string;
}

export interface CoreTodoSupervisePlanItem {
  todoId: string;
  title: string;
  priority: string | null;
  status: string;
  lane: CoreTodoSuperviseLane;
  eligible: boolean;
  blocking: boolean;
  taskClass: string | null;
  boundAgent: string | null;
  blocksAgent: string | null;
  superviseRecommendation?: CoreTodoSuperviseRecommendation;
}

export interface CoreTodoSupervisePlan {
  schemaVersion: string;
  goalId: string;
  openCount: number;
  total: number;
  truncated: boolean;
  blockingCount: number;
  directResolveIds: string[];
  agentSuperviseIds: string[];
  hardGateHoldIds: string[];
  deferredOrBlockedIds: string[];
  items: CoreTodoSupervisePlanItem[];
}

export interface GoalSuperviseExecuteReceipt {
  ok: boolean;
  goalId: string;
  executed: boolean;
  completedTodoIds: string[];
  unblockedTodoIds: string[];
  failedTodos: Array<{ todoId: string; error: string }>;
  agentSuperviseIds: string[];
  hardGateHoldIds: string[];
  deferredOrBlockedIds: string[];
}

export interface Task {
  id: string;
  role: TaskRole;
  /** The title when the core sent one, else the text without its `[P1]` prefix. */
  title: string;
  /** Full text when available, falling back to title. */
  text: string;
  state: TaskState;
  /** P0..P4, or null when unprioritised. */
  priority: string | null;
  owner: string | null;
  boundAgent: string | null;
  blocksAgent: string | null;
  taskClass: string | null;
  actionKind: string | null;
  taskDomain: string | null;
  decisionScope?: DecisionScope | null;
  decisionScopeMalformed?: boolean;
  archived: boolean;
  updatedAt: string | null;
  completedAt: string | null;
  blockedReason: string | null;
  resumeWhen: string | null;
  resumeReady: boolean | null;
  note: string | null;
  evidence: string | null;
  reviewMaterials?: GoalInlineTurnArtifact[];
  status?: string;
  /** Prerequisite task ids (normalized from depends_on, blocked_by and todo_done:<id> resume_when). */
  dependsOn: string[];
  blockedBy: string[];
  /** Downstream task ids unblocked or continued by this task. */
  blocks: string[];
  successorTodoIds: string[];
  unblocksTodoId: string | null;
  supersededBy: string | null;
  targetKey?: string | null;
  cadence?: string | null;
  nextDueAt?: string | null;
  expiresAt?: string | null;
  lastCheckedAt?: string | null;
  watchOnly?: boolean | null;
}

export interface TaskGroup {
  role: TaskRole;
  tasks: Task[];
  total: number;
  open: number;
  done: number;
  /** Open and done rows the core counted but did not list this time. */
  hiddenOpen: number;
  hiddenDone: number;
}

/** One Core-owned `task.<todo_id>` conversation discovered for a Goal. */
export interface GoalTaskSession {
  sessionId: string;
  todoId: string;
  goalId: string;
  agentId: string | null;
  status: string | null;
  activeTurnId: string | null;
  updatedAt: string | null;
  channelId: string;
  /** The last session read failed; activeTurnId is previous observations only. */
  stale?: boolean;
}

export interface TaskConversationMessage {
  id: string;
  role: 'user' | 'agent' | 'error';
  text: string;
  createdAt: string | null;
  turnId: string | null;
}

export interface TaskConversationSnapshot {
  session: GoalTaskSession;
  messages: TaskConversationMessage[];
}

export interface TaskSessionOpenTarget {
  goalId: string;
  todoId: string;
  sessionId: string;
  title: string;
  agentId: string | null;
}

/** A handoff changes task ownership, never the identity of an existing conversation. */
export function taskSessionTarget(session: GoalTaskSession, title: string): TaskSessionOpenTarget {
  const { goalId, todoId, sessionId, agentId } = session;
  return { goalId, todoId, sessionId, agentId, title };
}

export interface TaskDispatchReceipt {
  proposalId: string;
  goalId: string;
  todoId: string;
  sessionId: string;
  turnId: string;
  outcome: string | null;
  turnStatus: string | null;
  proposalStatus: string;
}

export interface TaskDispatchInput {
  goalId: string;
  text: string;
  agentId: string;
  priority?: string | null;
}

export interface TaskDispatchScope {
  signal?: AbortSignal;
  /** Fail closed when the Workbench active host changes during preview/apply. */
  isCurrentGoal: () => boolean;
}

export interface GoalTasks {
  goalId: string;
  user: TaskGroup;
  agent: TaskGroup;
  observedAt: string;
  /** Exact registered agents declared on this Goal when provided by status.json (`run_history.goals`). */
  registeredAgents?: string[];
}

export interface TodoActionGate {
  kind: string | null;
  summary: string | null;
  nextAction: string | null;
}

export class TodoApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly gate: TodoActionGate | null = null,
  ) {
    super(message);
  }
}

type Raw = Record<string, unknown>;
const rec = (v: unknown): Raw => (typeof v === 'object' && v !== null && !Array.isArray(v) ? v as Raw : {});
const str = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v : null);
const bool = (v: unknown): boolean | null => (typeof v === 'boolean' ? v : null);
const int = (v: unknown): number | null => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : null);
const strList = (v: unknown): string[] => (Array.isArray(v) ? v.flatMap(item => { const s = str(item); return s ? [s] : []; }) : []);

const PRIORITY_PREFIX = /^\s*\[(P[0-4])\]\s*/;

/** Edit the full request, not the possibly abbreviated display title. */
export function editableTaskText(text: string): string {
  return text.replace(PRIORITY_PREFIX, '');
}
const TODO_DONE_PREFIX = 'todo_done:';

function uniqueIds(values: readonly (string | null | undefined)[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const value of values) {
    if (!value) continue;
    const trimmed = value.trim();
    if (trimmed && !seen.has(trimmed)) {
      seen.add(trimmed);
      out.push(trimmed);
    }
  }
  return out;
}

function resumeTodoDependency(resumeWhen: string | null): string | null {
  if (!resumeWhen || !resumeWhen.startsWith(TODO_DONE_PREFIX)) return null;
  const id = resumeWhen.slice(TODO_DONE_PREFIX.length).trim();
  return id || null;
}

function hasRawDecisionScope(raw: unknown): boolean {
  if (raw === null || raw === undefined) return false;
  if (typeof raw === 'string') return raw.trim().length > 0;
  return true;
}

export function parseDecisionScope(raw: unknown): DecisionScope | null {
  if (typeof raw === 'string') {
    const parts = raw.trim().toLowerCase().split(':', 3);
    if (parts.length !== 3) return null;
    const [kind, granularity, scopeKey] = parts;
    if (!kind || !granularity || !scopeKey) return null;
    return { kind, granularity, scopeKey };
  }
  const obj = rec(raw);
  const kind = str(obj.kind)?.trim().toLowerCase() ?? null;
  const granularity = str(obj.granularity)?.trim().toLowerCase() ?? null;
  const scopeKey = str(obj.scope_key ?? obj.scopeKey)?.trim().toLowerCase() ?? null;
  if (!kind || !granularity || !scopeKey) return null;
  return { kind, granularity, scopeKey };
}

export function isTaskDone(status: string | null) {
  return status === 'done' || status === 'completed' || status === 'verified';
}

function taskState(status: string | null, done: unknown): TaskState {
  if (done === true || isTaskDone(status)) return 'done';
  return status === 'blocked' || status === 'deferred' ? status : 'open';
}

function parseTask(raw: unknown, fallbackRole: TaskRole): Task | null {
  const r = rec(raw), id = str(r.todo_id), rawText = str(r.text) ?? str(r.title);
  if (!id || !rawText) return null;
  const role: TaskRole = r.role === 'user' || r.role === 'agent' ? r.role : fallbackRole;
  const status = str(r.status);
  const state = taskState(status, r.done);
  const prefix = PRIORITY_PREFIX.exec(rawText)?.[1] ?? null;
  const priority = str(r.priority) ?? prefix;
  const resumeWhen = str(r.resume_when);
  const depFromResume = resumeTodoDependency(resumeWhen);
  const successorTodoIds = uniqueIds(strList(r.successor_todo_ids));
  const unblocksTodoId = str(r.unblocks_todo_id);
  const dependsOn = uniqueIds([...strList(r.depends_on), ...strList(r.blocked_by), depFromResume]);
  const blockedBy = uniqueIds([...strList(r.blocked_by), depFromResume]);
  const blocks = uniqueIds([...strList(r.blocks), ...successorTodoIds, unblocksTodoId]);
  const archiveState = str(r.archive_state);
  const decisionScope = parseDecisionScope(r.decision_scope);
  const decisionScopeMalformed = !decisionScope && hasRawDecisionScope(r.decision_scope);
  return {
    id, role, state, priority, status: status ?? undefined,
    reviewMaterials: parseReviewMaterials(r.review_materials),
    title: str(r.title) ?? rawText.replace(PRIORITY_PREFIX, ''),
    text: rawText,
    owner: str(r.claimed_by),
    boundAgent: str(r.bound_agent),
    blocksAgent: str(r.blocks_agent),
    taskClass: str(r.task_class),
    actionKind: str(r.action_kind),
    taskDomain: str(r.task_domain),
    ...(decisionScope ? { decisionScope } : {}),
    ...(decisionScopeMalformed ? { decisionScopeMalformed: true } : {}),
    archived: archiveState !== null && archiveState !== 'active',
    updatedAt: str(r.updated_at),
    completedAt: str(r.completed_at),
    blockedReason: str(r.blocked_reason) ?? (state === 'blocked' ? str(r.reason) : null),
    resumeWhen,
    resumeReady: bool(r.resume_ready),
    note: str(r.note),
    evidence: str(r.evidence),
    dependsOn,
    blockedBy,
    blocks,
    successorTodoIds,
    unblocksTodoId,
    supersededBy: str(r.superseded_by),
    targetKey: str(r.target_key),
    cadence: str(r.cadence),
    nextDueAt: str(r.next_due_at),
    expiresAt: str(r.expires_at),
    lastCheckedAt: str(r.last_checked_at),
    watchOnly: r.watch_only === true || r.watch_only === 'true' ? true : r.watch_only === false || r.watch_only === 'false' ? false : null,
  };
}

function parseGroup(raw: unknown, role: TaskRole): TaskGroup {
  const g = rec(raw);
  const tasks = (Array.isArray(g.items) ? g.items : []).flatMap(item => { const t = parseTask(item, role); return t ? [t] : []; });
  const total = int(g.total_count) ?? tasks.length;
  const done = int(g.done_count) ?? tasks.filter(t => t.state === 'done').length;
  const open = int(g.open_count) ?? Math.max(0, total - done);
  const listedDone = tasks.filter(t => t.state === 'done').length;
  return { role, tasks, total, open, done, hiddenOpen: Math.max(0, open - (tasks.length - listedDone)), hiddenDone: Math.max(0, done - listedDone) };
}

function goalRegisteredAgents(sources: readonly (Raw | null | undefined)[]): string[] | undefined {
  let hasExplicitSurface = false;
  const collected: string[] = [];
  for (const src of sources) {
    if (!src) continue;
    if (
      Object.hasOwn(src, 'coordination') ||
      Object.hasOwn(src, 'registered_agents') ||
      Object.hasOwn(src, 'spawn_policy')
    ) {
      hasExplicitSurface = true;
    }
    const coord = rec(src.coordination);
    const spawn = rec(src.spawn_policy);
    collected.push(
      ...strList(coord.registered_agents),
      ...strList(src.registered_agents),
      ...strList(spawn.registered_agents),
    );
  }
  return hasExplicitSurface ? uniqueIds(collected) : undefined;
}

/** A scoped answer for another Goal, or one with no row for this Goal, is an error, never a guess. */
export function parseGoalTasks(payload: unknown, goalId: string): GoalTasks {
  const p = rec(payload);
  if (p.goal_filter !== goalId) throw new Error('the status answer is not scoped to this Goal');
  const rows = Array.isArray(rec(p.attention_queue).items) ? rec(p.attention_queue).items as unknown[] : [];
  const row = rows.map(rec).find(item => item.goal_id === goalId && item.status !== 'status_collection_failed');
  if (!row) throw new Error('this Goal is not in the attention queue');
  const rawGoals = Array.isArray(rec(p.run_history).goals) ? rec(p.run_history).goals as unknown[] : [];
  const rawGoalRow = rawGoals.find(g => rec(g).id === goalId);
  const goalRow = rawGoalRow ? rec(rawGoalRow) : null;
  const registeredAgents = goalRegisteredAgents([goalRow, row]);
  return {
    goalId,
    user: parseGroup(row.user_todos, 'user'),
    agent: parseGroup(row.agent_todos, 'agent'),
    observedAt: str(p.served_at) ?? new Date().toISOString(),
    ...(registeredAgents !== undefined ? { registeredAgents } : {}),
  };
}

export function taskAccessDenied(error: unknown): boolean {
  return error instanceof TodoApiError && (error.status === 401 || error.status === 403);
}

export async function fetchGoalTasks(token: string | undefined, goalId: string, signal?: AbortSignal, hostId?: string | null): Promise<GoalTasks> {
  const res = await fetch(loopxApiPath(`/api/loopx/status.json?goal_id=${encodeURIComponent(goalId)}`, hostId), { signal, headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (res.status === 404) throw new LoopxStatusError('not-connected', 'the LoopX core is not proxied');
  if (res.status === 502) {
    const body = await res.json().catch(() => null);
    throw new LoopxStatusError('unavailable', body && typeof body === 'object' && 'error' in body ? String((body as { error: unknown }).error) : 'the LoopX core service is down');
  }
  if (res.status === 401 || res.status === 403) {
    throw new TodoApiError(res.status, `http_${res.status}`, `status answered ${res.status}`);
  }
  if (!res.ok) throw new LoopxStatusError('unavailable', `status answered ${res.status}`);
  try { return parseGoalTasks(await res.json(), goalId); }
  catch (error) { throw new LoopxStatusError('bad-data', error instanceof Error ? error.message : String(error)); }
}

const CORE_SUPERVISE_LANES = new Set<CoreTodoSuperviseLane>([
  'direct_typed_resolve',
  'agent_supervise',
  'hard_gate_hold',
  'deferred_or_blocked',
]);

function requirePlanIdList(raw: unknown, field: string): string[] {
  if (!Array.isArray(raw)) {
    throw new Error(`Core todo supervise plan payload is missing a valid ${field} array`);
  }
  const seen = new Set<string>();
  const out: string[] = [];
  for (let i = 0; i < raw.length; i += 1) {
    const entry = raw[i];
    if (typeof entry !== 'string' || !entry.trim()) {
      throw new Error(`Core todo supervise plan ${field}[${i}] must be a non-empty string`);
    }
    const id = entry.trim();
    if (seen.has(id)) {
      throw new Error(`Core todo supervise plan ${field} contains duplicate todo_id ${id}`);
    }
    seen.add(id);
    out.push(id);
  }
  return out;
}

function isPlainRecord(value: unknown): value is Raw {
  return Boolean(value && typeof value === 'object' && !Array.isArray(value));
}

function parsePlanRecommendation(raw: unknown, index: number): CoreTodoSuperviseRecommendation | undefined {
  if (raw === undefined || raw === null) return undefined;
  if (!isPlainRecord(raw)) {
    throw new Error(`Core todo supervise plan items[${index}].supervise_recommendation must be a JSON object`);
  }
  const recAction = str(raw.action)?.trim();
  const summary = str(raw.summary)?.trim();
  if ((recAction !== 'complete' && recAction !== 'delegate') || typeof raw.reversible !== 'boolean' || !summary) {
    throw new Error(`Core todo supervise plan items[${index}].supervise_recommendation is invalid`);
  }
  if (raw.note !== undefined && raw.note !== null && typeof raw.note !== 'string') {
    throw new Error(`Core todo supervise plan items[${index}].supervise_recommendation.note must be a string`);
  }
  const note = str(raw.note)?.trim();
  return {
    schemaVersion: str(raw.schema_version) ?? 'todo_supervise_recommendation_v0',
    action: recAction,
    summary,
    reversible: raw.reversible,
    ...(note ? { note } : {}),
  };
}

function validateLaneIds(
  ids: readonly string[],
  field: string,
  expectedLane: CoreTodoSuperviseLane,
  itemById: ReadonlyMap<string, CoreTodoSupervisePlanItem>,
): void {
  const expectedCount = [...itemById.values()].filter(item => item.lane === expectedLane).length;
  for (const id of ids) {
    const item = itemById.get(id);
    if (!item || item.lane !== expectedLane) {
      throw new Error(`Core todo supervise plan ${field} disagrees with items for ${id}`);
    }
  }
  if (ids.length !== expectedCount) {
    throw new Error(`Core todo supervise plan ${field} count (${ids.length}) disagrees with items (${expectedCount})`);
  }
}

function parseCoreSupervisePlan(raw: unknown, fallbackGoalId: string): CoreTodoSupervisePlan {
  if (!isPlainRecord(raw)) {
    throw new Error('Core todo supervise plan response must be a JSON object');
  }
  const envelope = raw;
  const rawPlan = Object.hasOwn(envelope, 'plan') ? envelope.plan : envelope;
  if (!isPlainRecord(rawPlan)) {
    throw new Error('Core todo supervise plan payload is missing a plan object');
  }
  const p = rawPlan;
  if (envelope.goal_id !== undefined && (typeof envelope.goal_id !== 'string' || !envelope.goal_id.trim())) {
    throw new Error('Core todo supervise plan envelope has an invalid goal_id');
  }
  if (p.goal_id !== undefined && (typeof p.goal_id !== 'string' || !p.goal_id.trim())) {
    throw new Error('Core todo supervise plan payload has an invalid goal_id');
  }
  if (
    typeof p.goal_id === 'string'
    && typeof envelope.goal_id === 'string'
    && p.goal_id.trim() !== envelope.goal_id.trim()
  ) {
    throw new Error('Core todo supervise plan envelope goal_id disagrees with plan goal_id');
  }
  const resolvedPlanGoalId = typeof p.goal_id === 'string'
    ? p.goal_id.trim()
    : typeof envelope.goal_id === 'string'
      ? envelope.goal_id.trim()
      : undefined;
  if (resolvedPlanGoalId !== undefined && resolvedPlanGoalId !== fallbackGoalId) {
    throw new Error(`Core todo supervise plan payload goal_id (${resolvedPlanGoalId}) does not match ${fallbackGoalId}`);
  }
  if (!Array.isArray(p.items)) {
    throw new Error('Core todo supervise plan payload is missing an items array');
  }
  if (typeof p.open_count !== 'number' || !Number.isInteger(p.open_count) || p.open_count < 0) {
    throw new Error('Core todo supervise plan payload is missing a valid open_count');
  }
  if (p.total !== undefined && (typeof p.total !== 'number' || !Number.isInteger(p.total) || p.total < p.open_count)) {
    throw new Error('Core todo supervise plan payload has an invalid total');
  }
  if (p.truncated !== undefined && typeof p.truncated !== 'boolean') {
    throw new Error('Core todo supervise plan payload has an invalid truncated flag');
  }
  if (p.blocking_count !== undefined && (typeof p.blocking_count !== 'number' || !Number.isInteger(p.blocking_count) || p.blocking_count < 0)) {
    throw new Error('Core todo supervise plan payload has an invalid blocking_count');
  }
  const items: CoreTodoSupervisePlanItem[] = [];
  const itemById = new Map<string, CoreTodoSupervisePlanItem>();
  for (let i = 0; i < p.items.length; i += 1) {
    const entry = p.items[i];
    if (!isPlainRecord(entry)) {
      throw new Error(`Core todo supervise plan items[${i}] must be a JSON object`);
    }
    const todoId = str(entry.todo_id)?.trim();
    if (!todoId) {
      throw new Error(`Core todo supervise plan items[${i}] is missing a valid todo_id`);
    }
    if (itemById.has(todoId)) {
      throw new Error(`Core todo supervise plan items contains duplicate todo_id ${todoId}`);
    }
    const rawLane = str(entry.lane)?.trim() as CoreTodoSuperviseLane | undefined;
    if (!rawLane || !CORE_SUPERVISE_LANES.has(rawLane)) {
      throw new Error(`Core todo supervise plan items[${i}] has invalid lane`);
    }
    if (typeof entry.eligible !== 'boolean') {
      throw new Error(`Core todo supervise plan items[${i}].eligible must be a boolean`);
    }
    const expectedEligible = rawLane === 'direct_typed_resolve' || rawLane === 'agent_supervise';
    if (entry.eligible !== expectedEligible) {
      throw new Error(`Core todo supervise plan items[${i}].eligible (${String(entry.eligible)}) disagrees with lane ${rawLane}`);
    }
    if (typeof entry.blocking_downstream !== 'boolean') {
      throw new Error(`Core todo supervise plan items[${i}].blocking_downstream must be a boolean`);
    }
    const superviseRecommendation = parsePlanRecommendation(entry.supervise_recommendation, i);
    const parsedItem: CoreTodoSupervisePlanItem = {
      todoId,
      title: str(entry.title) ?? todoId,
      priority: str(entry.priority),
      status: str(entry.status) ?? 'open',
      lane: rawLane,
      eligible: entry.eligible,
      blocking: entry.blocking_downstream,
      taskClass: str(entry.task_class),
      boundAgent: str(entry.bound_agent),
      blocksAgent: str(entry.blocks_agent),
      ...(superviseRecommendation ? { superviseRecommendation } : {}),
    };
    items.push(parsedItem);
    itemById.set(todoId, parsedItem);
  }
  if (p.open_count < items.length) {
    throw new Error(`Core todo supervise plan open_count (${p.open_count}) is smaller than items length (${items.length})`);
  }
  if (p.truncated === false && p.open_count !== items.length) {
    throw new Error(`Core todo supervise plan open_count (${p.open_count}) disagrees with untruncated items length (${items.length})`);
  }
  const directResolveIds = requirePlanIdList(p.direct_resolve_ids, 'direct_resolve_ids');
  const agentSuperviseIds = requirePlanIdList(p.agent_supervise_ids, 'agent_supervise_ids');
  const hardGateHoldIds = requirePlanIdList(p.hard_gate_hold_ids, 'hard_gate_hold_ids');
  const deferredOrBlockedIds = requirePlanIdList(p.deferred_or_blocked_ids, 'deferred_or_blocked_ids');
  validateLaneIds(directResolveIds, 'direct_resolve_ids', 'direct_typed_resolve', itemById);
  validateLaneIds(agentSuperviseIds, 'agent_supervise_ids', 'agent_supervise', itemById);
  validateLaneIds(hardGateHoldIds, 'hard_gate_hold_ids', 'hard_gate_hold', itemById);
  validateLaneIds(deferredOrBlockedIds, 'deferred_or_blocked_ids', 'deferred_or_blocked', itemById);
  const total = typeof p.total === 'number' ? p.total : p.open_count;
  const truncated = p.truncated === true || p.open_count > items.length;
  return {
    schemaVersion: str(p.schema_version) ?? 'todo_supervise_plan_v0',
    goalId: resolvedPlanGoalId ?? fallbackGoalId,
    openCount: p.open_count,
    total,
    truncated,
    blockingCount: int(p.blocking_count) ?? items.filter(i => i.blocking).length,
    directResolveIds,
    agentSuperviseIds,
    hardGateHoldIds,
    deferredOrBlockedIds,
    items,
  };
}

/** Read the single Core-owned Goal User Todo supervision plan without fetching full `status.json`. */
export async function fetchGoalSupervisePlan(
  token: string | undefined,
  goalId: string,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<CoreTodoSupervisePlan> {
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  const path = `/api/loopx/api/chat/goals/${encodeURIComponent(goalId)}/todo-supervise`;
  const res = await fetch(loopxApiPath(path, hostId), { method: 'GET', signal, headers });
  if (res.status === 404) throw new LoopxStatusError('not-connected', 'the LoopX core is not proxied');
  if (res.status === 502) {
    const json = await res.json().catch(() => null);
    const msg = json && typeof json === 'object' && 'error' in json ? String((json as { error: unknown }).error) : 'the LoopX core service is down';
    throw new LoopxStatusError('unavailable', msg);
  }
  if (!res.ok) {
    const json = await res.json().catch(() => null);
    const obj = rec(json);
    const code = str(obj.error_code) ?? `http_${res.status}`;
    const message = str(obj.error) ?? `HTTP ${res.status}`;
    throw new TodoApiError(res.status, code, message);
  }
  let json: unknown;
  try {
    json = await res.json();
  } catch (error) {
    throw new LoopxStatusError(
      'bad-data',
      error instanceof Error && error.message.trim() ? error.message.trim() : 'invalid JSON in todo supervise plan response',
    );
  }
  try {
    return parseCoreSupervisePlan(json, goalId);
  } catch (error) {
    throw new LoopxStatusError('bad-data', error instanceof Error ? error.message : String(error));
  }
}

function parseGoalSuperviseReceipt(raw: Raw, fallbackGoalId: string): GoalSuperviseExecuteReceipt {
  const failedRaw = Array.isArray(raw.failed_todos) ? raw.failed_todos : [];
  return {
    ok: raw.ok === true,
    goalId: str(raw.goal_id) ?? fallbackGoalId,
    executed: raw.executed === true,
    completedTodoIds: strList(raw.completed_todo_ids),
    unblockedTodoIds: strList(raw.unblocked_todo_ids),
    failedTodos: failedRaw.flatMap(entry => {
      const item = rec(entry);
      const todoId = str(item.todo_id);
      const error = str(item.error);
      return todoId && error ? [{ todoId, error }] : [];
    }),
    agentSuperviseIds: strList(raw.agent_supervise_ids),
    hardGateHoldIds: strList(raw.hard_gate_hold_ids),
    deferredOrBlockedIds: strList(raw.deferred_or_blocked_ids),
  };
}

/** Execute ONLY Core-approved deterministic `direct_typed_resolve` user todos. */
export async function executeGoalSuperviseCore(
  token: string | undefined,
  goalId: string,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<GoalSuperviseExecuteReceipt> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (token) headers.Authorization = `Bearer ${token}`;
  const path = `/api/loopx/api/chat/goals/${encodeURIComponent(goalId)}/todo-supervise`;
  const res = await fetch(loopxApiPath(path, hostId), { method: 'POST', signal, headers, body: '{}' });
  const json = await res.json().catch(() => ({})) as Raw;
  if (res.status === 409 && Array.isArray(json.completed_todo_ids) && Array.isArray(json.failed_todos)) {
    return parseGoalSuperviseReceipt(json, goalId);
  }
  if (!res.ok) {
    const code = str(json.error_code) ?? `http_${res.status}`;
    const message = str(json.error) ?? `HTTP ${res.status}`;
    throw new TodoApiError(res.status, code, message);
  }
  return parseGoalSuperviseReceipt(json, goalId);
}

// ---------------------------------------------------------------- todo APIs

function normalizeExplicitHostId(hostId: string | null | undefined): string | null {
  if (typeof hostId !== 'string') return null;
  const trimmed = hostId.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function isMutationCancelled(
  signal: AbortSignal | undefined,
  capturedHostId: string | null,
  bindToActiveHost: boolean,
): boolean {
  if (signal?.aborted) return true;
  if (bindToActiveHost && getLoopxHostId() !== capturedHostId) return true;
  return false;
}

async function requestJson<T>(
  token: string | undefined,
  path: string,
  init: RequestInit = {},
  hostId?: string | null,
): Promise<T> {
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (init.body) headers['Content-Type'] = 'application/json';
  const res = await fetch(loopxApiPath(path, hostId), { ...init, headers: { ...headers, ...(init.headers as Record<string, string> | undefined) } });
  const json = await res.json().catch(() => ({})) as Raw;
  if (!res.ok) {
    const code = str(json.error_code) ?? (str(json.error) === 'history_cursor_expired' ? 'history_cursor_expired' : `http_${res.status}`);
    const message = str(json.error) ?? `HTTP ${res.status}`;
    const rawGate = rec(json.gate);
    const gate: TodoActionGate | null = str(rawGate.summary) || str(rawGate.next_action) || str(rawGate.kind)
      ? { kind: str(rawGate.kind), summary: str(rawGate.summary), nextAction: str(rawGate.next_action) }
      : null;
    throw new TodoApiError(res.status, code, message, gate);
  }
  return json as T;
}

function compactKey(): string {
  const raw = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return `wb-${raw.replaceAll('-', '').slice(0, 24)}`;
}

export interface TodoDraftInput {
  goalId: string;
  text: string;
  role?: TaskRole;
  priority?: string | null;
  claimedBy?: string | null;
  resumeWhen?: string | null;
  unblocksTodoId?: string | null;
}

export interface TodoPreviewItem {
  goalId: string;
  todoId: string;
  text: string;
  status: string;
  role: TaskRole;
  priority: string | null;
  claimedBy: string | null;
  taskClass: string | null;
  actionKind: string | null;
  resumeWhen: string | null;
  unblocksTodoId: string | null;
}

export interface TodoCreateResult {
  ok: boolean;
  dryRun: boolean;
  applied: boolean;
  added: boolean;
  alreadyExists: boolean;
  previewId: string | null;
  todo: TodoPreviewItem | null;
  receipt: Raw | null;
}

function buildTodoDraftBody(input: TodoDraftInput, previewId?: string): Raw {
  const body: Raw = { goal_id: input.goalId, text: input.text };
  if (input.role) body.role = input.role;
  if (input.priority) body.priority = input.priority;
  if (input.claimedBy) body.claimed_by = input.claimedBy;
  if (input.resumeWhen) body.resume_when = input.resumeWhen;
  if (input.unblocksTodoId) body.unblocks_todo_id = input.unblocksTodoId;
  if (previewId !== undefined) body.preview_id = previewId;
  return body;
}

function parseTodoCreateResult(payload: unknown): TodoCreateResult {
  const p = rec(payload);
  const t = rec(p.todo);
  const todoId = str(t.todo_id);
  const text = str(t.text);
  const todo: TodoPreviewItem | null = todoId && text ? {
    goalId: str(t.goal_id) ?? '',
    todoId,
    text,
    status: str(t.status) ?? 'open',
    role: t.role === 'user' ? 'user' : 'agent',
    priority: str(t.priority),
    claimedBy: str(t.claimed_by),
    taskClass: str(t.task_class),
    actionKind: str(t.action_kind),
    resumeWhen: str(t.resume_when),
    unblocksTodoId: str(t.unblocks_todo_id),
  } : null;
  return {
    ok: p.ok === true,
    dryRun: p.dry_run === true,
    applied: p.applied === true,
    added: p.added === true,
    alreadyExists: p.already_exists === true,
    previewId: str(p.preview_id),
    todo,
    receipt: typeof p.receipt === 'object' && p.receipt !== null && !Array.isArray(p.receipt) ? p.receipt as Raw : null,
  };
}

/** Preview a new Todo via `/api/loopx/api/chat/todo/dry-run`. Nothing is written until `applyGoalTodo`. */
export async function dryRunGoalTodo(
  token: string | undefined,
  input: TodoDraftInput,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<TodoCreateResult> {
  const raw = await requestJson<unknown>(token, '/api/loopx/api/chat/todo/dry-run', {
    method: 'POST', signal, body: JSON.stringify(buildTodoDraftBody(input)),
  }, hostId);
  return parseTodoCreateResult(raw);
}

/** Commit a reviewed Todo via `/api/loopx/api/chat/todo/apply` with the matching `previewId`. */
export async function applyGoalTodo(
  token: string | undefined,
  input: TodoDraftInput & { previewId: string },
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<TodoCreateResult> {
  const raw = await requestJson<unknown>(token, '/api/loopx/api/chat/todo/apply', {
    method: 'POST', signal, body: JSON.stringify(buildTodoDraftBody(input, input.previewId)),
  }, hostId);
  return parseTodoCreateResult(raw);
}

/**
 * Single-interaction Todo creation: runs Core dry-run first, stops cleanly if an identical
 * task already exists, and otherwise applies immediately (retrying once on 409 stale on the
 * same initiating machine while the caller remains active).
 */
export async function createGoalTodoOneClick(
  token: string | undefined,
  input: TodoDraftInput,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<TodoCreateResult> {
  const bindToActiveHost = hostId === undefined;
  const targetHostId = bindToActiveHost ? getLoopxHostId() : normalizeExplicitHostId(hostId);
  for (let attempt = 0; attempt < 2; attempt++) {
    if (isMutationCancelled(signal, targetHostId, bindToActiveHost)) {
      throw new TodoApiError(409, 'action_cancelled', 'Active machine or view changed before creating task');
    }
    const preview = await dryRunGoalTodo(token, input, signal, targetHostId);
    if (preview.alreadyExists || !preview.previewId) {
      return preview;
    }
    if (isMutationCancelled(signal, targetHostId, bindToActiveHost)) {
      throw new TodoApiError(409, 'action_cancelled', 'Active machine or view changed before creating task');
    }
    try {
      return await applyGoalTodo(token, { ...input, previewId: preview.previewId }, signal, targetHostId);
    } catch (cause) {
      if (
        attempt === 0
        && cause instanceof TodoApiError
        && cause.status === 409
        && !isMutationCancelled(signal, targetHostId, bindToActiveHost)
      ) {
        continue;
      }
      throw cause;
    }
  }
  throw new TodoApiError(409, 'action_stale', 'Goal state changed while creating task');
}

export interface DispatchGoalTodoResult {
  proposal: TodoActionProposal;
  /** Present only after Core read back the exact task execution resource ids. */
  receipt: TaskDispatchReceipt | null;
}

function dispatchScopeError(reason: 'host_changed' | 'goal_changed' | 'cancelled') {
  const message = reason === 'host_changed'
    ? 'Active LoopX host changed before dispatch; no further request was sent'
    : reason === 'goal_changed'
      ? 'The selected Goal changed before dispatch; no further request was sent'
      : 'Dispatch was cancelled';
  return new TodoApiError(409, reason === 'host_changed' ? 'host_changed' : reason === 'goal_changed' ? 'goal_changed' : 'action_cancelled', message);
}

/**
 * Create and immediately start one independent `task.<todo_id>` Core session.
 *
 * This deliberately uses the typed action preview/apply contract rather than the
 * legacy Todo dry-run route. The host is captured at entry and the caller supplies
 * a live Goal predicate; both are rechecked after preview and before apply so a
 * switched machine or Goal can never receive the confirmed write.
 */
export async function dispatchGoalTodoOneClick(
  token: string | undefined,
  input: TaskDispatchInput,
  scope: TaskDispatchScope,
): Promise<DispatchGoalTodoResult> {
  const goalId = input.goalId;
  const text = input.text.trim();
  const agentId = input.agentId.trim();
  if (!text || !agentId) throw new TodoApiError(400, 'invalid_dispatch', 'A task and assigned member are required');
  const targetHostId = getLoopxHostId();
  const assertScope = () => {
    if (scope.signal?.aborted) throw dispatchScopeError('cancelled');
    if (getLoopxHostId() !== targetHostId) throw dispatchScopeError('host_changed');
    if (!scope.isCurrentGoal()) throw dispatchScopeError('goal_changed');
  };

  for (let attempt = 0; attempt < 2; attempt++) {
    assertScope();
    const { proposal } = await requestJson<{ proposal?: unknown }>(token, '/api/loopx/api/actions/preview', {
      method: 'POST',
      signal: scope.signal,
      body: JSON.stringify({
        action_kind: 'todo.create',
        summary: `Dispatch task to ${agentId}`,
        context: { kind: 'goal', goal_id: goalId },
        normalized_parameters: {
          goal_id: goalId,
          text,
          agent_id: agentId,
          start_execution: true,
          ...(input.priority ? { priority: input.priority } : {}),
        },
        idempotency_key: compactKey(),
      }),
    }, targetHostId);
    const preview = parseTodoActionProposal(proposal);
    if (preview.actionKind !== 'todo.create' || preview.goalId !== goalId) {
      throw new TodoApiError(502, 'invalid_preview', 'Core did not confirm this exact Goal task dispatch');
    }
    if (preview.error || preview.status === 'failed' || preview.status === 'gated' || preview.stale) {
      return { proposal: preview, receipt: null };
    }

    // Critical fence: the preview belongs to this host + Goal. A switch while it
    // was in flight must cancel before the apply POST is constructed.
    assertScope();
    try {
      const envelope = await requestJson<{ proposal?: unknown; turn?: unknown }>(
        token,
        `/api/loopx/api/actions/${encodeURIComponent(preview.proposalId)}/apply`,
        { method: 'POST', signal: scope.signal, body: '{}' },
        targetHostId,
      );
      const applied = parseTodoActionProposal(envelope.proposal, envelope.turn);
      if (applied.goalId && applied.goalId !== goalId) {
        throw new TodoApiError(502, 'invalid_receipt', 'Core returned a dispatch for another Goal');
      }
      if (applied.stale && attempt === 0) {
        assertScope();
        continue;
      }
      let receipt: TaskDispatchReceipt | null = null;
      if (applied.status === 'applied' && applied.receiptOutcome === 'task_execution_started') {
        if (!applied.todoId || !applied.sessionId || !applied.turnId) {
          throw new TodoApiError(502, 'invalid_receipt', 'Core did not return complete task session receipts');
        }
        receipt = {
          proposalId: applied.proposalId,
          goalId,
          todoId: applied.todoId,
          sessionId: applied.sessionId,
          turnId: applied.turnId,
          outcome: applied.receiptOutcome,
          turnStatus: applied.turnStatus ?? null,
          proposalStatus: applied.status,
        };
      }
      return { proposal: applied, receipt };
    } catch (cause) {
      if (attempt === 0 && cause instanceof TodoApiError && cause.status === 409
        && (cause.code === 'action_stale' || cause.code === 'stale')) {
        assertScope();
        continue;
      }
      throw cause;
    }
  }
  throw new TodoApiError(409, 'action_stale', 'Goal state changed while dispatching task');
}

export type TodoDispatchFailureKind =
  | 'quota'
  | 'goal_stopped'
  | 'stale'
  | 'host_changed'
  | 'goal_changed'
  | 'cancelled'
  | 'agent_scope'
  | 'lease'
  | 'unknown';

export function classifyTodoDispatchError(cause: unknown): TodoDispatchFailureKind {
  if (!(cause instanceof TodoApiError)) return 'unknown';
  if (cause.code === 'host_changed') return 'host_changed';
  if (cause.code === 'goal_changed') return 'goal_changed';
  if (cause.code === 'action_cancelled') return 'cancelled';
  if (cause.status === 409 && (cause.code === 'action_stale' || cause.code === 'stale')) return 'stale';
  if (/quota|rate.?limit|insufficient.*(?:credit|balance)/i.test(`${cause.code} ${cause.message}`)) return 'quota';
  if (/goal.*(?:no longer active|stopped|paused)|goal_stopped|lifecycle.*stop/i.test(`${cause.code} ${cause.message}`)) return 'goal_stopped';
  const scope = classifyTodoScopeError(cause.message);
  if (scope === 'actor_scope') return 'agent_scope';
  if (scope === 'lease_required') return 'lease';
  return 'unknown';
}

export interface TodoValidationRevision {
  revision: string | null;
  sha256: string | null;
  actorAgentId: string | null;
  at: string | null;
}

export interface TodoDetail {
  goalId: string;
  todoId: string;
  role: TaskRole;
  title: string;
  text: string;
  status: string;
  state: TaskState;
  archiveState: string;
  priority: string | null;
  owner: string | null;
  boundAgent: string | null;
  blocksAgent: string | null;
  taskClass: string | null;
  actionKind: string | null;
  taskDomain: string | null;
  note: string | null;
  evidence: string | null;
  reason: string | null;
  blockedReason: string | null;
  resumeWhen: string | null;
  resumeReady: boolean | null;
  resumeCondition: string | null;
  updatedAt: string | null;
  completedAt: string | null;
  dependsOn: string[];
  blockedBy: string[];
  blocks: string[];
  successorTodoIds: string[];
  unblocksTodoId: string | null;
  supersededBy: string | null;
  completionValidationRequired: boolean | null;
  completionValidationSha256: string | null;
  completionValidationRevision: string | null;
  completionValidationHistory: TodoValidationRevision[];
  reviewMaterials: GoalInlineTurnArtifact[];
  reviewBasis: Raw | null;
  targetKey?: string | null;
  cadence?: string | null;
  nextDueAt?: string | null;
  expiresAt?: string | null;
  lastCheckedAt?: string | null;
  watchOnly?: boolean | null;
  consecutiveNoChange?: number | null;
  materialChange?: boolean | null;
}

function parseResumeCondition(raw: unknown): string | null {
  if (typeof raw === 'string' && raw.trim()) return raw;
  const obj = rec(raw);
  return str(obj.summary) ?? str(obj.description) ?? str(obj.condition) ?? str(obj.kind) ?? null;
}

export function parseReviewMaterials(raw: unknown): GoalInlineTurnArtifact[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap<GoalInlineTurnArtifact>(entry => {
    const obj = rec(entry);
    const value = str(entry);
    const path = str(obj.path) ?? (value && /\/|\.\w+$/.test(value) ? value : null);
    const href = str(obj.href) ?? str(obj.url) ?? path ?? undefined;
    const label = str(obj.title) ?? str(obj.label) ?? value ?? href ?? str(obj.kind);
    const file = obj.kind === 'file' || obj.kind === 'screenshot' || (path && href === path);
    return label ? [{ label, href, kind: file ? 'file' : 'link' }] : [];
  });
}

// Core numbers the initial rule 0. Older detail payloads used text labels.
function validationRevision(value: unknown): string | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? String(value) : str(value);
}

function parseValidationHistory(raw: unknown): TodoValidationRevision[] {
  if (!Array.isArray(raw)) return [];
  return raw.map(entry => {
    const obj = rec(entry);
    return {
      revision: validationRevision(obj.revision) ?? validationRevision(obj.completion_validation_revision),
      sha256: str(obj.declaration_sha256) ?? str(obj.sha256) ?? str(obj.completion_validation_sha256),
      actorAgentId: str(obj.actor_agent_id),
      at: str(obj.revised_at) ?? str(obj.at) ?? str(obj.updated_at) ?? str(obj.recorded_at),
    };
  });
}

export function parseGoalTodoDetail(payload: unknown, fallbackRole: TaskRole = 'agent'): TodoDetail {
  const p = rec(payload);
  const todoId = str(p.todo_id);
  const text = str(p.text);
  if (!todoId || !text) throw new TodoApiError(502, 'bad_detail', 'the core returned an incomplete task detail');
  const status = str(p.status) ?? 'open';
  const state = taskState(status, p.done);
  const role: TaskRole = p.role === 'user' || p.role === 'agent' ? p.role : fallbackRole;
  const resumeWhen = str(p.resume_when);
  const depFromResume = resumeTodoDependency(resumeWhen);
  const successorTodoIds = uniqueIds(strList(p.successor_todo_ids));
  const unblocksTodoId = str(p.unblocks_todo_id);
  const prefix = PRIORITY_PREFIX.exec(text)?.[1] ?? null;
  const rawBasis = p.review_basis;
  return {
    goalId: str(p.goal_id) ?? '',
    todoId,
    role,
    title: str(p.title) ?? text.replace(PRIORITY_PREFIX, ''),
    text,
    status,
    state,
    archiveState: str(p.archive_state) ?? 'active',
    priority: str(p.priority) ?? prefix,
    owner: str(p.claimed_by),
    boundAgent: str(p.bound_agent),
    blocksAgent: str(p.blocks_agent),
    taskClass: str(p.task_class),
    actionKind: str(p.action_kind),
    taskDomain: str(p.task_domain),
    note: str(p.note),
    evidence: str(p.evidence),
    reason: str(p.reason),
    blockedReason: str(p.blocked_reason) ?? (state === 'blocked' ? str(p.reason) : null),
    resumeWhen,
    resumeReady: bool(p.resume_ready),
    resumeCondition: parseResumeCondition(p.resume_condition),
    updatedAt: str(p.updated_at),
    completedAt: str(p.completed_at),
    dependsOn: uniqueIds([...strList(p.depends_on), ...strList(p.blocked_by), depFromResume]),
    blockedBy: uniqueIds([...strList(p.blocked_by), depFromResume]),
    blocks: uniqueIds([...strList(p.blocks), ...successorTodoIds, unblocksTodoId]),
    successorTodoIds,
    unblocksTodoId,
    supersededBy: str(p.superseded_by),
    completionValidationRequired: bool(p.completion_validation_required),
    completionValidationSha256: str(p.completion_validation_sha256),
    completionValidationRevision: validationRevision(p.completion_validation_revision),
    completionValidationHistory: parseValidationHistory(p.completion_validation_revision_history),
    reviewMaterials: parseReviewMaterials(p.review_materials),
    reviewBasis: typeof rawBasis === 'object' && rawBasis !== null && !Array.isArray(rawBasis) ? rawBasis as Raw : null,
    targetKey: str(p.target_key),
    cadence: str(p.cadence),
    nextDueAt: str(p.next_due_at),
    expiresAt: str(p.expires_at),
    lastCheckedAt: str(p.last_checked_at),
    watchOnly: p.watch_only === true || p.watch_only === 'true' ? true : p.watch_only === false || p.watch_only === 'false' ? false : null,
    consecutiveNoChange: int(p.consecutive_no_change),
    materialChange: bool(p.material_change),
  };
}

/** Read full canonical detail for one Todo via `/api/loopx/api/chat/todo/detail`. */
export async function fetchGoalTodoDetail(
  token: string | undefined,
  goalId: string,
  todoId: string,
  options: { role?: TaskRole; signal?: AbortSignal; hostId?: string | null } = {},
): Promise<TodoDetail> {
  const query = new URLSearchParams({ goal_id: goalId, todo_id: todoId });
  if (options.role) query.set('role', options.role);
  const raw = await requestJson<unknown>(token, `/api/loopx/api/chat/todo/detail?${query}`, { signal: options.signal }, options.hostId);
  return parseGoalTodoDetail(raw, options.role ?? 'agent');
}

// Only display a complete observation from the selected reply. Missing is normal
// on older replies. Malformed evidence must not erase an independent disposition.
function returnCheck(input: unknown) {
  if (input === undefined) return undefined;
  const { state, ref, sha256, criterion_id, checked_at } = rec(input);
  if ((state !== 'current' && state !== 'stale' && state !== 'unavailable')
    || typeof ref !== 'string' || ref.length > 512 || ref !== ref.trim() || /[\\:\x00-\x1f]/.test(ref)
    || ref.split('/').some(part => !part || part === '.' || part === '..')
    || typeof criterion_id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$/.test(criterion_id)
    || typeof sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(sha256)
    || typeof checked_at !== 'string' || checked_at.length > 32 || !Number.isFinite(Date.parse(checked_at))) return null;
  return { state, ref, sha256, criterion: criterion_id, checkedAt: checked_at };
}

function returnRequest(input: unknown) {
  const row = rec(input);
  const id = str(row.request_id);
  const receiver = str(row.agent_id);
  const total = row.return_count;
  const replies = row.return_replies;
  if (!id || !receiver || typeof total !== 'number' || !Number.isSafeInteger(total) || total < 0
    || !Array.isArray(replies) || replies.length !== Math.min(total, 16)) throw new Error('Incomplete request');
  const seen = new Set<string>();
  const results = replies.map((entry: unknown) => {
    const reply = rec(entry);
    const phase = reply.phase;
    const key = str(reply.result_key ?? phase);
    if ((phase !== 'decision' && phase !== 'conclusion') || !key || seen.has(key)
      || !new RegExp('^' + phase + '(-[0-9]{8})?$').test(key)) throw new Error('Invalid result identity');
    seen.add(key);
    return {
      key, decision: phase === 'decision', revision: positiveCount(reply.request_revision),
      check: phase === 'conclusion' ? returnCheck(reply.checked_output) : undefined,
      created: str(reply.created_at), status: str(reply.status), disposition: str(reply.requester_disposition),
    };
  });
  return {
    id, receiver, requester: str(row.source_agent_id), revision: positiveCount(row.request_revision),
    delivery: str(rec(row.delivery).status), read: str(rec(row.read).status), decision: str(rec(row.decision).status),
    evidence: positiveCount(row.evidence_count), warning: row.has_warnings !== false, total, results,
  };
}

function positiveCount(value: unknown) {
  return typeof value === 'number' && Number.isSafeInteger(value) && value > 0 ? value : null;
}

/** One snapshot of the selected task's linked requests. Each verdict belongs to a single reply. */
export async function fetchTaskReturns(token: string, task: TodoDetail, offset: number, signal: AbortSignal) {
  const basis = taskHandoffBasis(task.reviewBasis);
  if (getLoopxHostId() || !basis || task.role !== 'agent' || !token || !task.todoId || !task.goalId
    || !Number.isSafeInteger(offset) || offset < 0) throw new Error('Invalid task');
  const query = new URLSearchParams({ goal_id: task.goalId, todo_id: task.todoId, ...basis, offset: String(offset) });
  const page = rec(await requestJson<unknown>(token, `/api/loopx/api/chat/todo/returns?${query}`,
    { signal, cache: 'no-store' }, null));
  const { rows, matched } = page;
  if (signal.aborted || getLoopxHostId() || page.ok !== true || page.goal_id !== task.goalId
    || page.todo_id !== task.todoId || page.offset !== offset
    || Object.entries(basis).some(([key, value]) => rec(page.review_basis)[key] !== value)
    || typeof matched !== 'number' || !Number.isSafeInteger(matched) || matched < 0
    || !Array.isArray(rows) || rows.length !== Math.min(8, Math.max(0, matched - offset))) {
    throw new Error('Invalid return page');
  }
  const requests = rows.map(returnRequest);
  if (new Set(requests.map(row => row.id)).size !== requests.length) throw new Error('Repeated request');
  const coverage = rec(page.coverage);
  return {
    requests, matched, offset,
    partial: coverage.scan_complete !== true || coverage.legacy_audience_scan_complete !== true || coverage.unreadable !== 0,
  };
}


export interface CompletedTodosPage {
  items: Task[];
  total: number;
  nextCursor: string | null;
}

export function parseCompletedTodosPage(payload: unknown): CompletedTodosPage {
  const p = rec(payload);
  const items = (Array.isArray(p.items) ? p.items : []).flatMap(item => {
    const parsed = parseTask(item, 'agent');
    return parsed ? [parsed] : [];
  });
  return {
    items,
    total: int(p.total) ?? items.length,
    nextCursor: str(p.next_cursor),
  };
}

/** Search and paginate completed Todos via `/api/loopx/api/chat/completed-todos`. */
export async function fetchCompletedGoalTodos(
  token: string | undefined,
  goalId: string,
  options: { query?: string; agentId?: string; cursor?: string | null; signal?: AbortSignal } = {},
): Promise<CompletedTodosPage> {
  const params = new URLSearchParams({ goal_id: goalId });
  if (options.query?.trim()) params.set('q', options.query.trim());
  if (options.agentId && options.agentId !== 'all') params.set('agent_id', options.agentId);
  if (options.cursor) params.set('cursor', options.cursor);
  const raw = await requestJson<unknown>(token, `/api/loopx/api/chat/completed-todos?${params}`, { signal: options.signal });
  return parseCompletedTodosPage(raw);
}

// ---------------------------------------------------------------- todo mutations

/** Registered agent actors when provided by Goal status, otherwise inferred from task owners/bindings. */
export function knownAgents(goal: GoalTasks): string[] {
  if (goal.registeredAgents !== undefined) return [...goal.registeredAgents];
  const ids = new Set<string>();
  for (const task of [...goal.agent.tasks, ...goal.user.tasks]) {
    if (task.owner) ids.add(task.owner);
    if (task.boundAgent) ids.add(task.boundAgent);
    if (task.blocksAgent) ids.add(task.blocksAgent);
  }
  return [...ids].sort();
}

export interface TodoActionProposal {
  proposalId: string;
  actionKind: string;
  summary: string;
  status: string;
  evidence: string[];
  stale: boolean;
  error: string | null;
  goalId?: string | null;
  receiptOutcome?: string | null;
  todoId?: string | null;
  sessionId?: string | null;
  turnId?: string | null;
  turnStatus?: string | null;
  dispatchPending?: boolean;
  gate?: TodoActionGate | null;
}

function parseTodoActionProposal(raw: unknown, rawTurn?: unknown): TodoActionProposal {
  const p = rec(raw);
  const proposalId = str(p.proposal_id);
  if (!proposalId) throw new TodoApiError(502, 'bad_proposal', 'the core did not return a proposal');
  const errObj = rec(p.error);
  const failureObj = rec(p.failure);
  const receipt = rec(p.receipt);
  const resourceIds = rec(receipt.resource_ids);
  const context = rec(p.context);
  const parameters = rec(p.normalized_parameters ?? p.parameters);
  const turn = rec(rawTurn);
  const receiptOutcome = str(receipt.outcome);
  const todoId = str(resourceIds.todo_id);
  const sessionId = str(resourceIds.session_id);
  const turnId = str(turn.turn_id) ?? str(resourceIds.turn_id);
  const turnStatus = str(turn.status);
  const goalId = str(parameters.goal_id) ?? str(context.goal_id) ?? str(resourceIds.goal_id);
  const rawGate = rec(p.gate);
  const gate: TodoActionGate | null = str(rawGate.summary) || str(rawGate.next_action) || str(rawGate.kind)
    ? { kind: str(rawGate.kind), summary: str(rawGate.summary), nextAction: str(rawGate.next_action) }
    : null;
  return {
    proposalId,
    actionKind: str(p.action_kind) ?? 'todo.update',
    summary: str(p.summary) ?? '',
    status: str(p.status) ?? 'unknown',
    evidence: strList(p.validation_evidence),
    stale: p.status === 'stale',
    error: str(errObj.message) ?? str(failureObj.message) ?? str(p.error),
    ...(goalId ? { goalId } : {}),
    ...(receiptOutcome ? { receiptOutcome } : {}),
    ...(todoId ? { todoId } : {}),
    ...(sessionId ? { sessionId } : {}),
    ...(turnId ? { turnId } : {}),
    ...(turnStatus ? { turnStatus } : {}),
    ...(p.task_execution_dispatch_pending === true ? { dispatchPending: true } : {}),
    ...(gate ? { gate } : {}),
  };
}

/** Preview a Todo mutation through `/api/loopx/api/actions/preview`. */
export async function previewTodoMutation(
  token: string | undefined,
  request: TodoMutationRequest,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<TodoActionProposal> {
  const { action_kind, normalized_parameters } = buildTodoMutationPayload(request);
  const envelope = await requestJson<{ proposal?: unknown }>(token, '/api/loopx/api/actions/preview', {
    method: 'POST',
    signal,
    body: JSON.stringify({
      action_kind,
      summary: request.summary,
      context: { kind: 'goal', goal_id: request.goalId },
      normalized_parameters,
      idempotency_key: compactKey(),
    }),
  }, hostId);
  return parseTodoActionProposal(envelope.proposal);
}

/** Apply a previewed Todo mutation through `/api/loopx/api/actions/:id/apply`. */
export async function applyTodoMutation(
  token: string | undefined,
  proposalId: string,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<TodoActionProposal> {
  const envelope = await requestJson<{ proposal?: unknown; turn?: unknown }>(token, `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/apply`, {
    method: 'POST',
    signal,
    body: '{}',
  }, hostId);
  return parseTodoActionProposal(envelope.proposal, envelope.turn);
}

/**
 * Single-interaction Todo/monitor mutation: runs Core preview first to enforce server-side
 * authority and validation gates, then applies immediately (retrying once on 409 stale).
 *
 * Captures the initiating machine scope at entry so preview, apply, and stale retries never
 * cross onto another machine after a host switch, and cancels unsent follow-up requests if
 * the active machine changed or the initiating view aborted/unmounted.
 */
export async function executeTodoMutationOneClick(
  token: string | undefined,
  request: TodoMutationRequest,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<TodoActionProposal> {
  const bindToActiveHost = hostId === undefined;
  const targetHostId = bindToActiveHost ? getLoopxHostId() : normalizeExplicitHostId(hostId);
  for (let attempt = 0; attempt < 2; attempt++) {
    if (isMutationCancelled(signal, targetHostId, bindToActiveHost)) {
      throw new TodoApiError(409, 'action_cancelled', 'Active machine or view changed before applying');
    }
    const preview = await previewTodoMutation(token, request, signal, targetHostId);
    if (preview.error || preview.status === 'failed' || preview.status === 'gated') {
      return preview;
    }
    if (isMutationCancelled(signal, targetHostId, bindToActiveHost)) {
      throw new TodoApiError(409, 'action_cancelled', 'Active machine or view changed before applying');
    }
    try {
      const applied = await applyTodoMutation(token, preview.proposalId, signal, targetHostId);
      if (applied.stale) {
        if (attempt === 0 && !isMutationCancelled(signal, targetHostId, bindToActiveHost)) continue;
        return applied;
      }
      return applied;
    } catch (cause) {
      if (
        attempt === 0
        && cause instanceof TodoApiError
        && cause.code === 'action_stale'
        && !isMutationCancelled(signal, targetHostId, bindToActiveHost)
      ) {
        continue;
      }
      throw cause;
    }
  }
  throw new TodoApiError(409, 'action_stale', 'Task state changed before applying');
}

// ---------------------------------------------------------------- task sessions

export const taskChannelId = (todoId: string) => `task.${todoId}`;

function parseGoalTaskSessionRow(raw: unknown, goalId: string): GoalTaskSession | null {
  const row = rec(raw);
  const channelId = str(row.channel_id);
  if (!channelId || !channelId.startsWith('task.')) return null;
  const sessionId = str(row.session_id);
  const rowGoalId = str(row.goal_id);
  const todoId = channelId.slice('task.'.length).trim();
  if (!sessionId || !todoId || rowGoalId !== goalId) {
    throw new TodoApiError(502, 'bad_task_session', 'Core returned an unverified task session identity');
  }
  return {
    sessionId,
    todoId,
    goalId,
    agentId: str(row.managed_agent_id) ?? str(row.executor_endpoint_id) ?? str(row.agent_id),
    status: str(row.status),
    activeTurnId: str(row.active_turn_id),
    updatedAt: str(row.updated_at) ?? str(row.last_activity_at),
    channelId,
  };
}

export function parseGoalTaskSessions(payload: unknown, goalId: string): GoalTaskSession[] {
  const p = rec(payload);
  if (p.ok !== true || !Array.isArray(p.sessions)) {
    throw new TodoApiError(502, 'bad_task_sessions', 'Core returned an invalid task session index');
  }
  const byId = new Map<string, GoalTaskSession>();
  for (const row of p.sessions) {
    const parsed = parseGoalTaskSessionRow(row, goalId);
    if (parsed) byId.set(parsed.sessionId, parsed);
  }
  return [...byId.values()].sort((a, b) => (Date.parse(b.updatedAt ?? '') || 0) - (Date.parse(a.updatedAt ?? '') || 0));
}

/** Read only this Goal's independent `task.<todo_id>` sessions from Core's ordinary session index. */
export async function fetchGoalTaskSessions(
  token: string | undefined,
  goalId: string,
  options: { signal?: AbortSignal; hostId?: string | null } = {},
): Promise<GoalTaskSession[]> {
  const hostId = options.hostId === undefined ? getLoopxHostId() : normalizeExplicitHostId(options.hostId);
  const query = new URLSearchParams({ goal_id: goalId });
  const raw = await requestJson<unknown>(token, `/api/loopx/api/chat/sessions?${query}`, {
    signal: options.signal,
  }, hostId);
  return parseGoalTaskSessions(raw, goalId);
}

export async function fetchTaskConversation(
  token: string | undefined,
  target: Pick<GoalTaskSession, 'goalId' | 'todoId' | 'sessionId'>,
  options: { signal?: AbortSignal; hostId?: string | null } = {},
): Promise<TaskConversationSnapshot> {
  const hostId = options.hostId === undefined ? getLoopxHostId() : normalizeExplicitHostId(options.hostId);
  const raw = await requestJson<unknown>(
    token,
    `/api/loopx/api/chat/sessions/${encodeURIComponent(target.sessionId)}`,
    { signal: options.signal },
    hostId,
  );
  const p = rec(raw);
  const session = parseGoalTaskSessionRow(p.session, target.goalId);
  if (p.ok !== true || !session || session.sessionId !== target.sessionId || session.todoId !== target.todoId) {
    throw new TodoApiError(409, 'wrong_task_session', 'The original task conversation is unavailable');
  }
  const messages = (Array.isArray(p.messages) ? p.messages : []).flatMap<TaskConversationMessage>(item => {
    const row = rec(item);
    const id = str(row.message_id);
    const role = row.role === 'user' || row.role === 'agent' || row.role === 'error' ? row.role : null;
    const text = str(row.text);
    return id && role && text ? [{
      id,
      role,
      text,
      createdAt: str(row.created_at),
      turnId: str(row.turn_id),
    }] : [];
  });
  return { session, messages };
}

/** Queue a follow-up on the exact task Session. Core owns Turn admission and queueing. */
export async function sendTaskConversationFollowUp(
  token: string | undefined,
  target: Pick<GoalTaskSession, 'sessionId'>,
  text: string,
  options: { signal?: AbortSignal; hostId?: string | null; clientTurnId?: string } = {},
): Promise<{ turnId: string; status: string | null }> {
  const hostId = options.hostId === undefined ? getLoopxHostId() : normalizeExplicitHostId(options.hostId);
  if (getLoopxHostId() !== hostId) throw dispatchScopeError('host_changed');
  const message = text.trim();
  if (!message) throw new TodoApiError(400, 'message_required', 'A follow-up message is required');
  const clientTurnId = options.clientTurnId ?? compactKey();
  const raw = await requestJson<unknown>(
    token,
    `/api/loopx/api/chat/sessions/${encodeURIComponent(target.sessionId)}/turns`,
    {
      method: 'POST',
      signal: options.signal,
      body: JSON.stringify({ message, client_turn_id: clientTurnId, delivery: 'queue' }),
    },
    hostId,
  );
  const p = rec(raw);
  const turnId = str(p.turn_id);
  if (p.ok !== true || p.session_id !== target.sessionId || !turnId) {
    throw new TodoApiError(502, 'bad_turn_receipt', 'Core did not confirm the follow-up turn');
  }
  return { turnId, status: str(p.status) };
}

// ---------------------------------------------------------------- delivery work map

export type WorkMapNodeState = 'open' | 'ready' | 'blocked' | 'waiting' | 'done' | 'unknown';
export type WorkMapNodeKind = 'deliverable' | 'gate' | 'monitor';

export interface WorkMapNode {
  nodeId: string;
  todoId: string | null;
  role: TaskRole;
  kind: WorkMapNodeKind;
  title: string;
  state: WorkMapNodeState;
  depth: number;
  owner: string | null;
  taskDomain: string | null;
}

export interface WorkMapEdge {
  edgeId: string;
  /** Downstream node that depends on `toNodeId`. */
  fromNodeId: string;
  /** Prerequisite node. */
  toNodeId: string;
  relation: 'depends_on' | 'continues' | 'supersedes';
  enforcement: 'typed_lifecycle' | 'typed_condition' | 'lineage_only';
  reason: string;
}

export interface DeliveryWorkMapData {
  goalId: string;
  source: 'core' | 'tasks';
  observedAt: string | null;
  complete: boolean;
  nodes: WorkMapNode[];
  edges: WorkMapEdge[];
}

function parseWorkMapNode(raw: unknown): WorkMapNode | null {
  const r = rec(raw);
  const nodeId = str(r.node_id);
  const title = str(r.title);
  if (!nodeId || !title) return null;
  const kind: WorkMapNodeKind = r.kind === 'gate' || r.kind === 'monitor' ? r.kind : 'deliverable';
  const rawState = str(r.state);
  const state: WorkMapNodeState =
    rawState === 'open' || rawState === 'ready' || rawState === 'blocked' || rawState === 'waiting' || rawState === 'done'
      ? rawState
      : 'unknown';
  const refs = rec(r.refs);
  const todoIds = strList(refs.todo_ids);
  const gateIds = strList(refs.gate_ids);
  return {
    nodeId,
    todoId: todoIds[0] ?? gateIds[0] ?? null,
    role: kind === 'gate' ? 'user' : 'agent',
    kind,
    title,
    state,
    depth: int(r.depth) ?? 0,
    owner: str(r.owner_agent),
    taskDomain: str(r.task_domain),
  };
}

function parseWorkMapEdge(raw: unknown): WorkMapEdge | null {
  const r = rec(raw);
  const edgeId = str(r.edge_id);
  const fromNodeId = str(r.from_node_id);
  const toNodeId = str(r.to_node_id);
  if (!edgeId || !fromNodeId || !toNodeId) return null;
  const relation = r.relation === 'continues' || r.relation === 'supersedes' ? r.relation : 'depends_on';
  const enforcement = r.enforcement === 'typed_lifecycle' || r.enforcement === 'typed_condition' ? r.enforcement : 'lineage_only';
  return {
    edgeId,
    fromNodeId,
    toNodeId,
    relation,
    enforcement,
    reason: str(r.reason) ?? '',
  };
}

export function parseDeliveryWorkMap(payload: unknown, goalId: string): DeliveryWorkMapData | null {
  const p = rec(payload);
  if (str(p.goal_id) !== goalId) return null;
  const map = rec(p.goal_map);
  if (!Array.isArray(map.nodes)) return null;
  const nodes = map.nodes.flatMap(item => { const n = parseWorkMapNode(item); return n ? [n] : []; });
  const nodeIds = new Set(nodes.map(n => n.nodeId));
  const edges = (Array.isArray(map.edges) ? map.edges : [])
    .flatMap(item => { const e = parseWorkMapEdge(item); return e && nodeIds.has(e.fromNodeId) && nodeIds.has(e.toNodeId) ? [e] : []; });
  const limits = rec(map.limits);
  const complete = limits.topology_complete === true
    && (int(limits.omitted_node_count) ?? 0) === 0
    && limits.source_truncated !== true
    && (int(limits.missing_endpoint_count) ?? 0) === 0
    && (int(limits.cycle_edge_count) ?? 0) === 0;
  return {
    goalId,
    source: 'core',
    observedAt: str(p.observed_at),
    complete,
    nodes,
    edges,
  };
}

/** Derive a deterministic dependency work map directly from the Goal's task list when Core does not emit `goal_map`. */
export function buildFallbackWorkMap(goal: GoalTasks): DeliveryWorkMapData {
  const all = [...goal.user.tasks, ...goal.agent.tasks].filter(isWork);
  const idToNode = new Map<string, string>();
  for (const task of all) {
    if (!idToNode.has(task.id)) idToNode.set(task.id, `${task.role}:${task.id}`);
  }
  const edgeKeys = new Set<string>();
  const edges: WorkMapEdge[] = [];
  const pushEdge = (fromTodo: string, toTodo: string, relation: WorkMapEdge['relation'], enforcement: WorkMapEdge['enforcement'], reason: string) => {
    const fromNodeId = idToNode.get(fromTodo);
    const toNodeId = idToNode.get(toTodo);
    if (!fromNodeId || !toNodeId || fromNodeId === toNodeId) return;
    const key = `${fromNodeId}->${toNodeId}:${relation}`;
    if (edgeKeys.has(key)) return;
    edgeKeys.add(key);
    edges.push({ edgeId: key, fromNodeId, toNodeId, relation, enforcement, reason });
  };
  for (const task of all) {
    for (const prereq of task.dependsOn) {
      pushEdge(task.id, prereq, 'depends_on', task.resumeWhen === `${TODO_DONE_PREFIX}${prereq}` ? 'typed_condition' : 'lineage_only', task.resumeWhen ?? 'depends_on');
    }
    for (const target of task.blocks) {
      pushEdge(target, task.id, task.unblocksTodoId === target ? 'depends_on' : 'continues', 'typed_lifecycle', 'unblocks');
    }
    if (task.supersededBy) {
      pushEdge(task.supersededBy, task.id, 'supersedes', 'lineage_only', 'supersedes');
    }
  }
  const prereqsByNode = new Map<string, string[]>();
  for (const edge of edges) {
    prereqsByNode.set(edge.fromNodeId, [...(prereqsByNode.get(edge.fromNodeId) ?? []), edge.toNodeId]);
  }
  const memo = new Map<string, number>();
  const depthOf = (nodeId: string, stack = new Set<string>()): number => {
    if (memo.has(nodeId)) return memo.get(nodeId)!;
    if (stack.has(nodeId)) return 0;
    stack.add(nodeId);
    const deps = prereqsByNode.get(nodeId) ?? [];
    const depth = deps.length ? Math.max(...deps.map(dep => depthOf(dep, stack) + 1)) : 0;
    stack.delete(nodeId);
    memo.set(nodeId, depth);
    return depth;
  };
  const nodes: WorkMapNode[] = all.map(task => {
    const nodeId = `${task.role}:${task.id}`;
    return {
      nodeId,
      todoId: task.id,
      role: task.role,
      kind: task.role === 'user' ? 'gate' : 'deliverable',
      title: task.title,
      state: task.state === 'deferred' ? 'waiting' : task.state,
      depth: depthOf(nodeId),
      owner: task.owner,
      taskDomain: task.taskDomain,
    };
  });
  return {
    goalId: goal.goalId,
    source: 'tasks',
    observedAt: goal.observedAt,
    complete: goal.agent.hiddenOpen === 0 && goal.user.hiddenOpen === 0,
    nodes,
    edges,
  };
}

/** Fetch the Core Goal delivery work map (`/api/loopx/api/chat/delivery-review?goal_id=`). */
export async function fetchGoalDeliveryMap(
  token: string | undefined,
  goalId: string,
  signal?: AbortSignal,
): Promise<DeliveryWorkMapData | null> {
  const raw = await requestJson<unknown>(token, `/api/loopx/api/chat/delivery-review?goal_id=${encodeURIComponent(goalId)}`, { signal });
  return parseDeliveryWorkMap(raw, goalId);
}

// ---------------------------------------------------------------- browsing

export type TaskFilter = 'all' | 'needsYou' | 'open' | 'blocked' | 'monitors' | 'done';
export const TASK_FILTERS: TaskFilter[] = ['all', 'needsYou', 'open', 'blocked', 'monitors', 'done'];
export type TaskView = 'board' | 'list';

export interface Browse { view: TaskView; query: string; filter: TaskFilter; /** 'all', '' for unassigned, or an agent id. */ owner: string }

export const DEFAULT_BROWSE: Browse = { view: 'board', query: '', filter: 'all', owner: 'all' };

const PRIORITY_RANK: Record<string, number> = { P0: 0, P1: 1, P2: 2, P3: 3, P4: 4 };
const rank = (task: Task) => PRIORITY_RANK[task.priority ?? ''] ?? 50;

/** Standing monitors are not work to finish; the board lists everything else (the dashboard does the same). */
export const isWork = (task: Task): boolean => task.taskClass !== 'continuous_monitor' && !task.archived;

/** Active F2 continuous_monitor tasks sorted by soonest `nextDueAt` wakeup. */
export function monitorTasks(goal: GoalTasks): Task[] {
  return [...goal.agent.tasks, ...goal.user.tasks]
    .filter(task => task.taskClass === 'continuous_monitor' && !task.archived && task.state !== 'done')
    .sort((a, b) => {
      const aMs = a.nextDueAt && Number.isFinite(Date.parse(a.nextDueAt)) ? Date.parse(a.nextDueAt) : Infinity;
      const bMs = b.nextDueAt && Number.isFinite(Date.parse(b.nextDueAt)) ? Date.parse(b.nextDueAt) : Infinity;
      return aMs - bMs || rank(a) - rank(b) || a.title.localeCompare(b.title);
    });
}

export function matchesQuery(task: Task, query: string): boolean {
  const q = query.trim().toLocaleLowerCase();
  return !q || task.title.toLocaleLowerCase().includes(q) || task.id.toLocaleLowerCase().includes(q) || (task.owner ?? '').toLocaleLowerCase().includes(q);
}

const ownerMatches = (task: Task, owner: string) => owner === 'all' || (task.owner ?? '') === owner;

export interface TaskLanes {
  /** The person's own tasks that are open: what waits on them. */
  needsYou: Task[];
  /** Agent work not yet done, most urgent first; blocked and deferred ones stay in it with their state. */
  todo: Task[];
  /** Done, most recently updated first. */
  done: Task[];
}

/** The three lanes after the owner, state and search filters. */
export function laneTasks(goal: GoalTasks, browse: Browse): TaskLanes {
  const { filter, owner, query } = browse;
  const byUrgency = (a: Task, b: Task) => rank(a) - rank(b) || (a.updatedAt ?? '').localeCompare(b.updatedAt ?? '') * -1;
  const user = goal.user.tasks.filter(t => isWork(t) && t.state !== 'done' && matchesQuery(t, query));
  const agent = goal.agent.tasks.filter(t => isWork(t) && ownerMatches(t, owner) && matchesQuery(t, query));
  const done = (list: Task[]) => list.filter(t => t.state === 'done').sort((a, b) => (b.updatedAt ?? '').localeCompare(a.updatedAt ?? ''));
  const open = agent.filter(t => t.state !== 'done');
  return {
    needsYou: filter === 'all' || filter === 'needsYou' ? user.sort(byUrgency) : [],
    todo: (filter === 'all' ? open : filter === 'open' ? open.filter(t => t.state === 'open') : filter === 'blocked' ? open.filter(t => t.state === 'blocked' || t.state === 'deferred') : []).sort(byUrgency),
    done: filter === 'all' || filter === 'done' ? done([...agent, ...goal.user.tasks.filter(t => isWork(t) && matchesQuery(t, query))]) : [],
  };
}

/** The agents that own agent tasks, for the owner filter, and whether any agent task has none. */
export function owners(goal: GoalTasks): { ids: string[]; unassigned: boolean } {
  const work = goal.agent.tasks.filter(isWork);
  return { ids: [...new Set(work.flatMap(t => t.owner ? [t.owner] : []))].sort(), unassigned: work.some(t => !t.owner) };
}
