/**
 * One Goal's own status page, read through the scoped status the core already serves
 * (`/api/loopx/status.json?goal_id=...`). The scoped answer carries the todo rows themselves,
 * not only the counts the sidebar's global read has, so the work page can list them.
 */
import { isTaskDone, parseReviewMaterials, type Task } from './tasks';
import { redactRawPathsInText } from './scope-paths';
import { recordOf, registration, LoopxStatusError, parseGoalActivity, type HostTurnObservation, type GoalSubagentActivity, type GoalHostWorkerObservations, type LoopxTodoCounts } from './status';
import { loopxApiPath } from './host-url';

/** One todo row with its own identity, as the attention queue lists it. */
export interface LoopxTodoItem {
  id: string;
  text: string;
  status: string;
  role?: 'user' | 'agent';
  priority?: string;
  dependsOn?: string[];
  blocks?: string[];
  resumeWhen?: string;
  taskClass?: string;
  note?: string;
  evidence?: string;
  reviewMaterials?: Task['reviewMaterials'];
}

export interface GoalMonitorItem {
  todoId: string;
  title: string;
  status: string;
  owner: string | null;
  cadence: string | null;
  nextDueAt: string | null;
  lastCheckedAt: string | null;
  watchOnly: boolean;
}

/** A role's todos: the counts plus as many rows as the core listed this time. */
export interface LoopxTodoGroup extends LoopxTodoCounts {
  items: LoopxTodoItem[];
  /** False when the core listed fewer rows than it counted; the rest exist but are not here. */
  complete: boolean;
}

export interface GoalChannelSummary {
  configured: boolean;
  enabled: boolean;
  targetRef: string | null;
}

export interface LoopxGoalDetail {
  memberDeliveries?: MemberDelivery[];
  hostTurns: HostTurnObservation | null;
  subagentActivity?: GoalSubagentActivity | null;
  hostWorkerObservations?: GoalHostWorkerObservations | null;
  monitors: GoalMonitorItem[];
  channel: GoalChannelSummary | null;
  goalId: string;
  title: string;
  activationState: string;
  status: string | null;
  waitingOn: string | null;
  nextAction?: string | null;
  recommendedAction: string | null;
  userTodos: LoopxTodoGroup;
  agentTodos: LoopxTodoGroup;
}

interface RawItem {
  goal_id?: string;
  goal_instance_id?: string;
  archive_state?: string;
  created_at?: string;
  superseded_by?: string;
  todo_id?: string;
  text?: string;
  title?: string;
  status?: string;
  role?: string;
  priority?: string;
  depends_on?: unknown;
  blocked_by?: unknown;
  resume_when?: string;
  blocks?: unknown;
  successor_todo_ids?: unknown;
  unblocks_todo_id?: string;
  note?: string;
  evidence?: string;
  review_materials?: unknown;
  done?: boolean;
  task_class?: string;
  claimed_by?: string;
  cadence?: string;
  next_due_at?: string;
  last_checked_at?: string;
  watch_only?: boolean | string;
}

interface RawGroup {
  open_count?: number;
  done_count?: number;
  total_count?: number;
  items?: RawItem[];
}

function readMonitors(raw: unknown): GoalMonitorItem[] {
  const value = (typeof raw === 'object' && raw !== null ? raw : {}) as RawGroup;
  const rows = Array.isArray(value.items) ? value.items : [];
  return rows
    .filter(item => item?.task_class === 'continuous_monitor' && item.done !== true && item.status !== 'done' && typeof item.todo_id === 'string' && item.todo_id)
    .map(item => ({
      todoId: item.todo_id!,
      title: (typeof item.title === 'string' && item.title.trim()) ? item.title.trim() : String(item.text ?? item.todo_id),
      status: typeof item.status === 'string' ? item.status : 'open',
      owner: typeof item.claimed_by === 'string' && item.claimed_by.trim() ? item.claimed_by.trim() : null,
      cadence: typeof item.cadence === 'string' && item.cadence.trim() ? item.cadence.trim() : null,
      nextDueAt: (item.status === 'open' || item.status == null)
        && typeof item.next_due_at === 'string' && Number.isFinite(Date.parse(item.next_due_at)) ? item.next_due_at : null,
      lastCheckedAt: typeof item.last_checked_at === 'string' && Number.isFinite(Date.parse(item.last_checked_at)) ? item.last_checked_at : null,
      watchOnly: item.watch_only === true || item.watch_only === 'true',
    }))
    .sort((a, b) => {
      const aMs = a.nextDueAt ? Date.parse(a.nextDueAt) : Infinity;
      const bMs = b.nextDueAt ? Date.parse(b.nextDueAt) : Infinity;
      return aMs - bMs || a.title.localeCompare(b.title);
    });
}

function readGoalChannel(payload: Record<string, unknown>, goalId: string): GoalChannelSummary | null {
  const proj = payload.goal_channel_notification_projection as { goals?: Array<Record<string, unknown>> } | undefined;
  const rows = Array.isArray(proj?.goals) ? proj.goals : [];
  const row = rows.find(item => item?.goal_id === goalId);
  if (!row) return null;
  return {
    configured: row.configured === true,
    enabled: row.enabled === true,
    targetRef: typeof row.target_ref === 'string' && row.target_ref.trim() ? row.target_ref.trim() : null,
  };
}

interface MemberDelivery {
  agentId: string;
  todoId: string;
  title: string;
  recordedAt: string;
  evidenceCount: number;
}

function timestamp(value: unknown) {
  return typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)
    ? Date.parse(value) : NaN;
}

// Only Core's per-agent evidence slot identifies progress. Never reconstruct
// it from the run window, a session, a task edit or an acceptance owner.
function memberDeliveries(goal: Record<string, unknown>, row: Record<string, unknown>): MemberDelivery[] {
  const source = recordOf(goal.semantic_history);
  if (source.schema_version !== 'goal_semantic_history_v0' || !Array.isArray(source.agents)) return [];
  const contract = recordOf(recordOf(row.agent_todos).goal_acceptance_contract);
  if (recordOf(contract.outcome_requirements).current_lifetime === false) return [];
  const roster = new Set(registration(goal.coordination).registeredAgents);
  const tasks = new Map<string, RawItem | null>();
  for (const lane of [row.agent_todos, row.user_todos]) {
    const items = (lane as RawGroup | undefined)?.items;
    if (!Array.isArray(items)) continue;
    for (const task of items) {
      if (task?.todo_id) tasks.set(task.todo_id, tasks.has(task.todo_id) || lane === row.user_todos ? null : task);
    }
  }
  const agents = source.agents.map(recordOf);
  const counts = new Map<unknown, number>();
  for (const { agent_id } of agents) counts.set(agent_id, (counts.get(agent_id) ?? 0) + 1);
  const now = Date.now();
  const result: MemberDelivery[] = [];
  for (const member of agents) {
    const agentId = member.agent_id;
    if (typeof agentId !== 'string' || !agentId || agentId.trim() !== agentId || !roster.has(agentId)
      || counts.get(agentId) !== 1) continue;
    const run = recordOf(member.latest_evidence_delivery_run);
    const { todo_id: todoId, generated_at: recordedAt } = run;
    if (run.goal_id !== goal.id || run.agent_id !== agentId || typeof todoId !== 'string'
      || !todoId || todoId.trim() !== todoId || typeof recordedAt !== 'string'
      || (run.delivery_outcome !== 'outcome_progress' && run.delivery_outcome !== 'primary_goal_outcome')) continue;
    const task = tasks.get(todoId);
    if (!task || typeof task.text !== 'string' || !task.text.trim()
      || task.role !== 'agent' || task.task_class !== 'advancement_task' || task.claimed_by !== agentId
      || !['open', 'blocked', 'deferred', 'done'].includes(task.status ?? '')
      || task.archive_state !== 'active' || task.superseded_by || (task.goal_id != null && task.goal_id !== goal.id)
      || ![run, row, task].every(item => item.goal_instance_id === undefined || (typeof item.goal_instance_id === 'string'
        && item.goal_instance_id.length > 0 && item.goal_instance_id === goal.goal_instance_id))) continue;
    const at = timestamp(recordedAt);
    if (!(timestamp(task.created_at) <= at && at <= now)) continue;
    const observation = recordOf(run.progress_observation);
    const refs = observation.evidence_ids;
    if (observation.schema_version !== 'typed_progress_observation_v0' || observation.result_class !== 'advanced'
      || observation.work_item_id !== todoId || !Array.isArray(refs) || !refs.length
      || !refs.every(ref => typeof ref === 'string' && ref.trim())) continue;
    const label = task.title ?? task.text;
    if (typeof label !== 'string' || !label.trim()) continue;
    result.push({ agentId, todoId, title: redactRawPathsInText(label.trim()), recordedAt, evidenceCount: new Set(refs).size });
  }
  return result.sort((a, b) => timestamp(b.recordedAt) - timestamp(a.recordedAt));
}

/** Parse the scoped attention row; a foreign or missing row is an error, not a guess. */
export function parseGoalDetail(payload: unknown, goalId: string): LoopxGoalDetail {
  if (typeof payload !== 'object' || payload === null) throw new Error('status is not an object');
  const record = payload as Record<string, unknown>;
  if (record.goal_filter !== goalId) throw new Error('the status answer is not scoped to this Goal');
  const queue = (record.attention_queue ?? {}) as Record<string, unknown>;
  const rows = Array.isArray(queue.items) ? (queue.items as Array<Record<string, unknown>>) : [];
  const row = rows.find(item => item.goal_id === goalId && item.status !== 'status_collection_failed');
  if (!row) throw new Error('this Goal is not in the attention queue');
  const history = recordOf(record.run_history);
  const goals = Array.isArray(history.goals) ? history.goals.filter(item => item?.id === goalId) : [];
  const deliveries = record.ok === true && history.available === true && goals.length === 1
    && rows.filter(item => item.goal_id === goalId).length === 1 ? memberDeliveries(goals[0], row) : [];
  const channel = (row.goal_channel_projection ?? {}) as Record<string, unknown>;
  return {
    goalId,
    ...parseGoalActivity(goals[0]),
    ...(deliveries.length > 0 && { memberDeliveries: deliveries }),
    monitors: readMonitors(row.agent_todos),
    channel: readGoalChannel(record, goalId),
    title: typeof channel.display_name === 'string' && channel.display_name.trim() ? channel.display_name : goalId,
    activationState: typeof row.activation_state === 'string' ? row.activation_state : 'unknown',
    status: typeof row.status === 'string' ? row.status : null,
    waitingOn: typeof row.waiting_on === 'string' ? row.waiting_on : null,
    nextAction: typeof row.active_state_next_action === 'string' ? row.active_state_next_action : null,
    recommendedAction: typeof row.recommended_action === 'string' ? row.recommended_action : null,
    userTodos: group(row.user_todos, 'user'),
    agentTodos: group(row.agent_todos, 'agent'),
  };
}

function stringIds(raw: unknown): string[] {
  return Array.isArray(raw) ? raw.flatMap(item => typeof item === 'string' && item.trim() ? [item.trim()] : []) : [];
}

function uniqueStringIds(values: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const value of values) {
    if (!value || seen.has(value)) continue;
    seen.add(value);
    out.push(value);
  }
  return out;
}

function group(raw: unknown, fallbackRole: 'user' | 'agent'): LoopxTodoGroup {
  const value = (typeof raw === 'object' && raw !== null ? raw : {}) as RawGroup;
  const items = (Array.isArray(value.items) ? value.items : []).flatMap(item => {
    if (typeof item?.todo_id !== 'string' || !item.todo_id || typeof item.text !== 'string') return [];
    const status = item.status === 'deferred'
      ? 'deferred'
      : item.done === true ? 'done'
      : typeof item.status === 'string' ? item.status : 'unknown';
    const role: 'user' | 'agent' = item.role === 'user' || item.role === 'agent' ? item.role : fallbackRole;
    const priority = typeof item.priority === 'string' && /^P[0-4]$/i.test(item.priority.trim())
      ? item.priority.trim().toUpperCase()
      : undefined;
    const resumeWhen = typeof item.resume_when === 'string' && item.resume_when.trim() ? item.resume_when.trim() : undefined;
    const resumeDep = resumeWhen?.startsWith('todo_done:') ? resumeWhen.slice('todo_done:'.length).trim() : '';
    const dependsOn = uniqueStringIds([...stringIds(item.depends_on), ...stringIds(item.blocked_by), ...(resumeDep ? [resumeDep] : [])]);
    const blocks = uniqueStringIds([
      ...stringIds(item.blocks),
      ...stringIds(item.successor_todo_ids),
      ...(typeof item.unblocks_todo_id === 'string' && item.unblocks_todo_id.trim() ? [item.unblocks_todo_id.trim()] : []),
    ]);
    return [{
      id: item.todo_id,
      text: item.text,
      status,
      role,
      ...(priority && { priority }),
      ...(dependsOn.length > 0 && { dependsOn }),
      ...(blocks.length > 0 && { blocks }),
      ...(resumeWhen && { resumeWhen }),
      ...(typeof item.task_class === 'string' && item.task_class.trim() && { taskClass: item.task_class.trim() }),
      ...(Array.isArray(item.review_materials) && { reviewMaterials: parseReviewMaterials(item.review_materials) }),
      note: typeof item.note === 'string' ? item.note.trim() : undefined,
      evidence: typeof item.evidence === 'string' ? item.evidence.trim() : undefined,
    }];
  });
  const counted = (n: unknown, fallback: number) => (typeof n === 'number' && Number.isInteger(n) ? n : fallback);
  const total = counted(value.total_count, items.length);
  const open = counted(value.open_count, items.filter(item => item.status === 'open').length);
  const done = counted(value.done_count, items.filter(item => isTaskDone(item.status)).length);
  return { total, open, done, items, complete: items.length >= total };
}

interface GoalDetailInFlight {
  promise: Promise<LoopxGoalDetail>;
  readonly controller: AbortController;
  activeCallers: number;
}

const goalDetailInFlight = new Map<string, GoalDetailInFlight>();

async function readGoalDetail(url: string, token: string | undefined, goalId: string, signal: AbortSignal): Promise<LoopxGoalDetail> {
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(url, { headers, signal });
  if (response.status === 404) throw new LoopxStatusError('not-connected', 'the LoopX core is not proxied');
  if (response.status === 502) {
    const body = await response.json().catch(() => null);
    throw new LoopxStatusError('unavailable', body && typeof body === 'object' && 'error' in body ? String((body as { error: unknown }).error) : 'the LoopX core service is down');
  }
  if (!response.ok) throw new LoopxStatusError('unavailable', `status answered ${response.status}`);
  try {
    return parseGoalDetail(await response.json(), goalId);
  } catch (error) {
    throw new LoopxStatusError('bad-data', error instanceof Error ? error.message : String(error));
  }
}

export async function fetchGoalDetail(token: string | undefined, goalId: string, options: { hostId?: string | null; signal?: AbortSignal } = {}): Promise<LoopxGoalDetail> {
  const { signal } = options;
  if (signal?.aborted) {
    return Promise.reject(signal.reason ?? new DOMException('Aborted', 'AbortError'));
  }
  const url = loopxApiPath(`/api/loopx/status.json?goal_id=${encodeURIComponent(goalId)}`, options.hostId);
  const key = JSON.stringify([url, token]);
  let entry = goalDetailInFlight.get(key);
  if (!entry) {
    const controller = new AbortController();
    const created: GoalDetailInFlight = {
      controller,
      activeCallers: 0,
      promise: readGoalDetail(url, token, goalId, controller.signal).finally(() => {
        if (goalDetailInFlight.get(key) === created) goalDetailInFlight.delete(key);
      }),
    };
    goalDetailInFlight.set(key, created);
    entry = created;
  }

  entry.activeCallers += 1;
  let released = false;
  const releaseCaller = (aborted: boolean) => {
    if (released) return;
    released = true;
    entry.activeCallers -= 1;
    if (aborted && entry.activeCallers <= 0) {
      if (goalDetailInFlight.get(key) === entry) goalDetailInFlight.delete(key);
      entry.controller.abort();
    }
  };

  if (!signal) {
    return entry.promise.finally(() => releaseCaller(false));
  }
  return new Promise<LoopxGoalDetail>((resolve, reject) => {
    const onAbort = () => {
      releaseCaller(true);
      reject(signal.reason ?? new DOMException('Aborted', 'AbortError'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
    entry.promise.then(
      value => {
        signal.removeEventListener('abort', onAbort);
        releaseCaller(false);
        resolve(value);
      },
      error => {
        signal.removeEventListener('abort', onAbort);
        releaseCaller(false);
        reject(error);
      },
    );
  });
}
