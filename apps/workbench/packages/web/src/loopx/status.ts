/**
 * The LoopX core status, read through the workbench proxy (`/api/loopx/*` → the Python service).
 * Batch A keeps a deliberately narrow model: the goal tree, the attention queue and todo counts.
 * The full dashboard projection is much larger; grow this only when a shipped page needs more.
 */

import type { GoalActivity } from '../../../daemon/src/adapters/loopx/goal-progress';
import { t } from '../i18n';
import { parseObservation, type Observation } from './acceptance';
import { loopxApiPath } from './host-url';

export interface HostTurnThread {
  agent: string;
  host: string;
  state: 'turn_open' | 'idle' | 'archived' | 'unknown';
  lastEventAt: string | null;
  reason?: string | null;
  turnStartedAt?: string | null;
  lastTurnEndedAt?: string | null;
}

export interface HostTurnObservation {
  observedAt: string;
  /** All bindings were observed, even if a retained binding has an unknown Turn state. */
  bindingsComplete?: boolean;
  complete: boolean;
  threads: HostTurnThread[];
}

export function countHostTurnStates(hostTurns: HostTurnObservation | null | undefined): { live: number; idle: number } {
  if (!hostTurns) return { live: 0, idle: 0 };
  return {
    live: hostTurns.threads.filter(row => row.state === 'turn_open').length,
    idle: hostTurns.threads.filter(row => row.state === 'idle').length,
  };
}

export interface GoalSubagentRunItem {
  runId: string | null;
  goalId: string | null;
  parentRunId: string | null;
  spawnedByGoalId: string | null;
  agentRole: string | null;
  state: string | null;
  claimId: string | null;
  approvalState: string | null;
  handoffSummary: string | null;
  quotaSpendSlots: number;
}

export interface GoalSubagentActivity {
  source: string;
  parentGoalId: string;
  childCount: number;
  visibleChildCount: number;
  completedCount: number;
  activeCount: number;
  quotaSpendSlots: number;
  items: GoalSubagentRunItem[];
}

export interface GoalHostWorkerObservationRow {
  agentId: string;
  status: 'replan_paused' | 'replan_outcome_unknown';
  obligationId: string;
  turnInstanceId: string | null;
  observedAt: string;
}

export interface GoalHostWorkerObservations {
  goalId: string;
  readStatus: 'read' | 'stale' | 'unreadable';
  rows: GoalHostWorkerObservationRow[];
}

export interface MonitorQueueSummary {
  count: number;
  dueCount: number;
  nextDueAt: string | null;
  cadence: string | null;
}

/** One goal as the sidebar and the work page's overview show it. */
export interface LoopxGoal extends GoalActivity {
  goalInstanceId?: string;
  goalId: string;
  parentId: string | null;
  title: string;
  objective: string | null;
  status: string;
  activationState: string;
  lifecyclePhase: string | null;
  updatedAt: string | null;
  latestOutcome?: string | null;
  activeRun?: boolean;
  /** The agents the core says may work this Goal, when it says any. */
  agents: string[];
  /** Registration in Core, independent of host eligibility. */
  registeredAgents?: string[];
  /** The core's read-only acceptance observation: gaps, guards, next action. Null when it sent none. */
  acceptance?: Observation | null;
  /** Observed host turns attached by Core (`host_thread_activity`). */
  hostTurns?: HostTurnObservation | null;
  subagentActivity?: GoalSubagentActivity | null;
  hostWorkerObservations?: GoalHostWorkerObservations | null;
}

/** One attention-queue row: what the core says is waiting, and on whom. */
export interface LoopxAttention {
  goalId: string;
  status: string | null;
  waitingOn: string | null;
  severity: string | null;
  recommendedAction: string | null;
  /** The core's own words for what the active state should do next, when it says. */
  nextAction: string | null;
  /** The first open todo the projection carries (the user's own first, else the agent's). */
  topTodo: { text: string; priority: string | null; claimedBy: string | null; updatedAt: string | null } | null;
  /** The newest todo touch among what the summary carried; null when it carried none. */
  lastActivityAt: string | null;
  /** The projection carries per-role todo summaries (counts), not the todo rows themselves. */
  userTodos: LoopxTodoCounts;
  agentTodos: LoopxTodoCounts;
  /** Open continuous_monitor summary when Core carried monitor rows. */
  monitorSummary?: MonitorQueueSummary | null;
}

export interface LoopxTodoCounts {
  open: number;
  done: number;
  total: number;
}

export interface LoopxTodo {
  id: string;
  text: string;
  done: boolean;
}

/** Where a Goal's Lark group stands: bound or not, and which of the automatic notices are on. */
export interface LoopxNotification {
  goalId: string;
  configured: boolean;
  enabled: boolean;
  humanGateAutoNotify: boolean;
  blockedNoticeAutoNotify: boolean;
  targetRef: string | null;
  receiptCount: number;
  lastNotifiedAt: string | null;
}

export interface LoopxStatus {
  goals: LoopxGoal[];
  attention: LoopxAttention[];
  notifications: LoopxNotification[];
  observedAt: string;
}

/** Why no status is shown. The three states a person can tell apart. */
export type LoopxStatusFailure = { kind: 'not-connected' } | { kind: 'unavailable'; detail: string; retryable?: boolean } | { kind: 'bad-data'; detail: string };

export type LoopxStatusState =
  | { state: 'loading' }
  | { state: 'ready'; status: LoopxStatus }
  | { state: 'failed'; failure: LoopxStatusFailure };

/** The goal list sorted the way the sidebar shows it: tree order, then title. */
export function sortGoalTree(goals: LoopxGoal[]): LoopxGoal[] {
  const byParent = new Map<string | null, LoopxGoal[]>();
  for (const goal of goals) {
    const key = goals.some(g => g.goalId === goal.parentId) ? goal.parentId : null;
    byParent.set(key, [...(byParent.get(key) ?? []), goal]);
  }
  const out: LoopxGoal[] = [];
  const walk = (parent: string | null) => {
    for (const goal of (byParent.get(parent) ?? []).sort((a, b) => a.title.localeCompare(b.title, 'zh-CN'))) {
      out.push(goal);
      walk(goal.goalId);
    }
  };
  walk(null);
  return out;
}

/** A missing or stopped bound Goal cannot authorize a different steward's monitors. */
export function resolveStewardMonitorGoal(
  goals: LoopxGoal[],
  boundGoalId?: string | null,
): LoopxGoal | null {
  if (boundGoalId === null) return null;
  const matching = goals.filter(goal => goal.activationState !== 'stopped'
    && (boundGoalId === undefined ? goal.goalId.startsWith('steward-agent-') : goal.goalId === boundGoalId));
  return matching.length === 1 ? matching[0] : null;
}

/** The goals whose attention rows wait on the person, not on an agent or the outside. */
export function needsYouGoalIds(attention: LoopxAttention[]): Set<string> {
  const ids = new Set<string>();
  for (const item of attention) {
    if (item.userTodos.open > 0 || item.waitingOn === 'user' || item.waitingOn === 'owner') ids.add(item.goalId);
  }
  return ids;
}

interface RawTodoSummary {
  open_count?: number;
  done_count?: number;
  total_count?: number;
  first_open_items?: RawTodoItem[];
  items?: RawTodoItem[];
}

interface RawTodoItem {
  text?: string;
  title?: string;
  done?: boolean;
  status?: string;
  priority?: string;
  claimed_by?: string;
  updated_at?: string;
  task_class?: string;
  cadence?: string;
  next_due_at?: string;
}

interface RawAttention {
  goal_id?: string;
  status?: string;
  waiting_on?: string;
  severity?: string;
  recommended_action?: string;
  active_state_next_action?: string;
  user_todos?: RawTodoSummary;
  agent_todos?: RawTodoSummary;
}

interface RawNotification {
  goal_id?: string;
  configured?: boolean;
  enabled?: boolean;
  human_gate_auto_notify_enabled?: boolean;
  blocked_notice_auto_notify_enabled?: boolean;
  target_ref?: string | null;
  receipt_count?: number;
  last_notified_at?: string | null;
}

interface RawRun {
  goal_id?: string;
  generated_at?: string;
  failure_summary?: string;
  evidence_summary?: string;
  progress_observation?: string;
  merge_decision?: string;
  pr_url?: string;
  result_status?: string;
}

function latestOutcome(goal: RawGoal): Pick<LoopxGoal, 'updatedAt' | 'latestOutcome'> {
  const run = goal.latest_status_run ?? (Array.isArray(goal.latest_runs) ? goal.latest_runs[0] : null);
  if (!run || run.goal_id && run.goal_id !== goal.id) return { updatedAt: text(goal.updated_at) };
  const outcome = text(run.failure_summary) ?? text(run.merge_decision) ?? text(run.evidence_summary)
    ?? text(run.pr_url) ?? text(run.progress_observation) ?? (run.result_status === 'failed' ? t('turns.failed') : null);
  return { updatedAt: text(goal.updated_at) ?? text(run.generated_at), latestOutcome: outcome };
}

interface RawGoal {
  goal_instance_id?: unknown;
  active_run?: RawRun;
  latest_status_run?: RawRun;
  latest_runs?: RawRun[];
  id?: string;
  parent_goal_id?: string | null;
  display_name?: string;
  title?: string;
  goal_objective?: string;
  status?: string;
  activation_state?: string;
  lifecycle_phase?: string;
  updated_at?: string;
  coordination?: { registered_agents?: unknown } | null;
  zcode_goal_eligible_agent_ids?: unknown;
  acceptance_observation?: unknown;
  host_thread_activity?: unknown;
  subagent_activity?: unknown;
  host_worker_observations?: unknown;
}

function recordOf(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function count(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function timestamp(value: unknown): string | null {
  return typeof value === 'string' && Number.isFinite(Date.parse(value)) ? value : null;
}

export function parseSubagentActivity(value: unknown): GoalSubagentActivity | null {
  const { source, parent_goal_id, child_count, visible_child_count, completed_count, active_count, quota_spend_slots, items } = recordOf(value);
  const parentGoalId = text(parent_goal_id);
  if (source !== 'run_history' || !parentGoalId || !Array.isArray(items) || !items.length ||
      !count(child_count) || !count(visible_child_count) || !count(completed_count) || !count(active_count) ||
      !count(quota_spend_slots) || visible_child_count !== items.length || child_count < visible_child_count ||
      active_count + completed_count > child_count) return null;
  const runs: GoalSubagentRunItem[] = [];
  for (const raw of items) {
    const row = recordOf(raw);
    const runId = text(row.run_id), agentRole = text(row.agent_role), state = text(row.state);
    const slots = row.quota_spend_slots ?? 0;
    if ((!runId && !agentRole && !state) || !count(slots)) return null;
    runs.push({ runId, agentRole, state, goalId: text(row.goal_id), parentRunId: text(row.parent_run_id),
      spawnedByGoalId: text(row.spawned_by_goal_id), claimId: text(row.claim_id), approvalState: text(row.approval_state),
      handoffSummary: text(row.handoff_summary), quotaSpendSlots: slots });
  }
  return { source, parentGoalId, childCount: child_count, visibleChildCount: visible_child_count,
    completedCount: completed_count, activeCount: active_count, quotaSpendSlots: quota_spend_slots, items: runs };
}

export function parseHostWorkerObservations(value: unknown): GoalHostWorkerObservations | null {
  const raw = recordOf(value);
  const goalId = text(raw.goal_id), readStatus = raw.read_status;
  if (!goalId || !Array.isArray(raw.rows) ||
      (readStatus !== 'read' && readStatus !== 'stale' && readStatus !== 'unreadable')) return null;
  const rows: GoalHostWorkerObservationRow[] = [];
  for (const item of raw.rows) {
    const row = recordOf(item);
    const agentId = text(row.agent_id), obligationId = text(row.obligation_id), observedAt = timestamp(row.observed_at);
    if (!agentId || !obligationId || !observedAt || (row.turn_instance_id != null && typeof row.turn_instance_id !== 'string') ||
        (row.status !== 'replan_paused' && row.status !== 'replan_outcome_unknown')) return null;
    rows.push({ agentId, obligationId, observedAt, status: row.status, turnInstanceId: text(row.turn_instance_id) });
  }
  return { goalId, readStatus, rows };
}

export function parseGoalActivity(goal?: RawGoal) {
  const children = parseSubagentActivity(goal?.subagent_activity);
  const workers = parseHostWorkerObservations(goal?.host_worker_observations);
  return {
    hostTurns: parseHostTurns(goal?.host_thread_activity),
    subagentActivity: children?.parentGoalId === goal?.id ? children : null,
    hostWorkerObservations: workers?.goalId === goal?.id ? workers : null,
  };
}

export function parseHostTurns(activityRaw: unknown): HostTurnObservation | null {
  if (!activityRaw || typeof activityRaw !== 'object') return null;
  const activity = activityRaw as {
    schema_version?: unknown;
    threads?: unknown;
    observed_at?: unknown;
    completeness?: unknown;
  };
  if (
    activity.schema_version !== 'loopx_host_thread_activity_v0' ||
    !Array.isArray(activity.threads) ||
    activity.threads.length === 0 ||
    typeof activity.observed_at !== 'string' ||
    !Number.isFinite(Date.parse(activity.observed_at))
  ) {
    return null;
  }
  const threads: HostTurnThread[] = [];
  for (const row of activity.threads as Array<Record<string, unknown>>) {
    if (typeof row?.agent_id !== 'string' || !row.agent_id || typeof row.host_surface !== 'string' || !row.host_surface) continue;
    const state = row.state === 'turn_open' || row.state === 'idle' || row.state === 'archived' ? row.state : 'unknown';
    threads.push({
      agent: row.agent_id,
      host: row.host_surface,
      state,
      lastEventAt: timestamp(row.last_event_at),
      ...('reason' in row && { reason: text(row.reason) }),
      ...('turn_started_at' in row && { turnStartedAt: timestamp(row.turn_started_at) }),
      ...('last_turn_ended_at' in row && { lastTurnEndedAt: timestamp(row.last_turn_ended_at) }),
    });
  }
  const bindingsComplete = activity.completeness === 'complete' && threads.length === activity.threads.length;
  return {
    observedAt: activity.observed_at,
    threads,
    bindingsComplete,
    complete: bindingsComplete && threads.every(row => row.state !== 'unknown'),
  };
}

function summarizeMonitors(raw: RawTodoSummary | undefined, nowMs = Date.now()): MonitorQueueSummary | null {
  const items = (raw?.items ?? []).filter(
    item => item.task_class === 'continuous_monitor' && item.done !== true && (item.status === 'open' || item.status == null),
  );
  if (items.length === 0) return null;
  const dated = items
    .map(item => ({
      item,
      dueMs: typeof item.next_due_at === 'string' ? Date.parse(item.next_due_at) : NaN,
    }))
    .sort((a, b) => {
      const aValid = Number.isFinite(a.dueMs);
      const bValid = Number.isFinite(b.dueMs);
      if (aValid && bValid) return a.dueMs - b.dueMs;
      if (aValid) return -1;
      if (bValid) return 1;
      return 0;
    });
  const soonest = dated[0]!;
  return {
    count: items.length,
    dueCount: dated.filter(entry => Number.isFinite(entry.dueMs) && entry.dueMs <= nowMs).length,
    nextDueAt: Number.isFinite(soonest.dueMs) ? soonest.item.next_due_at! : null,
    cadence: typeof soonest.item.cadence === 'string' && soonest.item.cadence.trim() ? soonest.item.cadence.trim() : null,
  };
}

function todoCounts(raw: RawTodoSummary | undefined): LoopxTodoCounts {
  return { open: Number(raw?.open_count ?? 0), done: Number(raw?.done_count ?? 0), total: Number(raw?.total_count ?? 0) };
}

/** The first todo of a summary, as one honest line: what the core carried, nothing invented. */
function topTodoOf(...summaries: (RawTodoSummary | undefined)[]): LoopxAttention['topTodo'] {
  for (const raw of summaries) {
    const item = raw?.first_open_items?.[0] ?? raw?.items?.find(i => i.done !== true);
    const text = typeof item?.text === 'string' && item.text.trim() ? item.text.trim()
      : typeof item?.title === 'string' && item.title.trim() ? item.title.trim() : null;
    if (text) return {
      text,
      priority: typeof item?.priority === 'string' ? item.priority : null,
      claimedBy: typeof item?.claimed_by === 'string' ? item.claimed_by : null,
      updatedAt: typeof item?.updated_at === 'string' ? item.updated_at : null,
    };
  }
  return null;
}

/** The newest `updated_at` among the todo items the summaries carried. */
function lastActivityOf(...summaries: (RawTodoSummary | undefined)[]): string | null {
  const stamps: number[] = [];
  for (const raw of summaries) for (const item of [...(raw?.items ?? []), ...(raw?.first_open_items ?? [])]) {
    const at = typeof item?.updated_at === 'string' ? Date.parse(item.updated_at) : NaN;
    if (Number.isFinite(at)) stamps.push(at);
  }
  return stamps.length ? new Date(Math.max(...stamps)).toISOString() : null;
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null;
}

function registration(coordination: RawGoal['coordination']): Pick<LoopxGoal, 'registeredAgents'> {
  if (!coordination || typeof coordination !== 'object' || Array.isArray(coordination)) return {};
  // Bootstrap omits the roster until the first registration. A missing
  // coordination record or an invalid roster cannot establish that fact.
  if (!Object.hasOwn(coordination, 'registered_agents')) return { registeredAgents: [] };
  const roster = coordination.registered_agents;
  return Array.isArray(roster) && roster.every((id): id is string => typeof id === 'string' && !!id.trim())
    ? { registeredAgents: roster } : {};
}

/** Parse the narrow slice; anything unexpected says so instead of guessing. */
export function parseLoopxStatus(payload: unknown): LoopxStatus {
  if (typeof payload !== 'object' || payload === null) throw new Error('status is not an object');
  const record = payload as Record<string, unknown>;
  const runHistory = (record.run_history ?? {}) as Record<string, unknown>;
  const rawGoals = Array.isArray(runHistory.goals) ? (runHistory.goals as RawGoal[]) : [];
  if (!Array.isArray(runHistory.goals)) throw new Error('run_history.goals is missing');
  // A deleted Goal leaves run-history rows the core still shows ("legacy-runtime": runs without a
  // registry entry). Those are ghosts of the deletion, not Goals the person can work — leave them out.
  const goals: LoopxGoal[] = rawGoals.map(goal => ({
    goalId: String(goal.id ?? ''),
    ...(text(goal.goal_instance_id) ? { goalInstanceId: String(goal.goal_instance_id).trim() } : {}),
    parentId: goal.parent_goal_id != null && rawGoals.some(g => g.id === goal.parent_goal_id) ? String(goal.parent_goal_id) : null,
    title: String(goal.display_name ?? goal.title ?? goal.id ?? '').trim(),
    objective: text(goal.goal_objective),
    status: String(goal.status ?? goal.activation_state ?? 'unknown'),
    activationState: String(goal.activation_state ?? 'unknown'),
    lifecyclePhase: text(goal.lifecycle_phase),
    ...latestOutcome(goal),
    ...(goal.active_run?.result_status === 'running' && (!goal.active_run.goal_id || goal.active_run.goal_id === goal.id)
      ? { activeRun: true } : {}),
    ...registration(goal.coordination),
    agents: Array.isArray(goal.zcode_goal_eligible_agent_ids)
      ? goal.zcode_goal_eligible_agent_ids.filter((id): id is string => typeof id === 'string' && id.trim() !== '')
      : [],
    acceptance: parseObservation(goal.acceptance_observation),
    ...parseGoalActivity(goal),
  })).filter(goal => goal.goalId && goal.status !== 'legacy-runtime');
  const attentionQueue = (record.attention_queue ?? {}) as Record<string, unknown>;
  const rawAttention = Array.isArray(attentionQueue.items) ? (attentionQueue.items as RawAttention[]) : [];
  const attention: LoopxAttention[] = rawAttention.map(item => ({
    goalId: String(item.goal_id ?? ''),
    status: text(item.status),
    waitingOn: text(item.waiting_on),
    severity: text(item.severity),
    recommendedAction: text(item.recommended_action),
    nextAction: text(item.active_state_next_action),
    topTodo: topTodoOf(item.user_todos, item.agent_todos),
    lastActivityAt: lastActivityOf(item.user_todos, item.agent_todos),
    userTodos: todoCounts(item.user_todos),
    agentTodos: todoCounts(item.agent_todos),
    monitorSummary: summarizeMonitors(item.agent_todos),
  })).filter(item => item.goalId);
  const projection = (record.goal_channel_notification_projection ?? {}) as { goals?: RawNotification[] };
  const notifications: LoopxNotification[] = (Array.isArray(projection.goals) ? projection.goals : []).map(row => ({
    goalId: String(row.goal_id ?? ''),
    configured: row.configured === true,
    enabled: row.enabled === true,
    humanGateAutoNotify: row.human_gate_auto_notify_enabled === true,
    blockedNoticeAutoNotify: row.blocked_notice_auto_notify_enabled === true,
    targetRef: text(row.target_ref),
    receiptCount: Number(row.receipt_count ?? 0),
    lastNotifiedAt: text(row.last_notified_at),
  })).filter(row => row.goalId);
  return { goals, attention, notifications, observedAt: text(record.served_at) ?? new Date().toISOString() };
}

/** Local dispatch summaries never alter the Core proxy or the Core status contract. */
async function addGoalActivity(goals: LoopxGoal[], host: string, headers: Record<string, string>, signal?: AbortSignal) {
  for (let offset = 0; offset < goals.length; offset += 40) {
    const batch = goals.slice(offset, offset + 40);
    const query = new URLSearchParams(batch.map(goal => ['goal_id', goal.goalId]));
    const timeout = AbortSignal.timeout(2500);
    const response = await fetch(host + '?' + query, { headers, signal: signal ? AbortSignal.any([signal, timeout]) : timeout });
    if (!response.ok) return;
    const { goals: rows } = await response.json();
    if (!Array.isArray(rows)) return;
    for (const goal of batch) {
      const row = rows.find(item => item?.goalId === goal.goalId);
      const counts = row?.executionTasks;
      if (counts && [counts.total, counts.running, counts.awaitingReview, counts.failed, counts.completed]
        .every(n => Number.isSafeInteger(n) && n >= 0) && counts.total > 0 && typeof counts.updatedAt === 'string'
        && counts.total >= counts.running + counts.awaitingReview + counts.failed + counts.completed) {
        goal.executionTasks = counts;
      }
      if (typeof row?.latestProgress === 'string' && !/\/data\d+\//.test(row.latestProgress)) {
        goal.latestProgress = row.latestProgress.slice(0, 220);
        if (typeof row.progressAt === 'string') goal.progressAt = row.progressAt;
      }
    }
  }
}

/** Fetch and classify. 404 means the proxy is not serving the core yet; that is a state, not an error. */
export async function fetchLoopxStatus(options: {
  url?: string; token?: string; hostId?: string | null; signal?: AbortSignal;
  directoryRead?: string;
  onDirectory?: (status: LoopxStatus) => void;
} = {}): Promise<LoopxStatus> {
  const headers: Record<string, string> = {};
  if (options.token) headers.Authorization = `Bearer ${options.token}`;
  const activityPath = loopxApiPath('/api/loopx/goal-surfaces', options.hostId);
  // Fetch can fail before headers or while consuming the body. Keep this
  // classification local to I/O so malformed data never enables recovery.
  const readFailed = (error: unknown): never => {
    options.signal?.throwIfAborted();
    if (error instanceof TypeError) throw new LoopxStatusError('unavailable', error.message, true);
    throw error;
  };
  const directoryUrl = options.url ?? loopxApiPath('/api/loopx/status.json', options.hostId);
  const readDirectory = () => fetch(directoryUrl, {
    headers: options.directoryRead ? { ...headers, 'X-LoopX-Directory-Read': options.directoryRead } : headers,
    signal: options.signal, priority: 'low',
  });
  // A hub restart can drop a live directory GET before it has headers.
  // Reconnect once to the same local endpoint. Never replay a write,
  // an HTTP refusal, a user cancellation or a request for a different host.
  const response = await readDirectory().catch(error => {
    options.signal?.throwIfAborted();
    if (error instanceof TypeError && options.directoryRead && directoryUrl === '/api/loopx/status.json' && !options.url) {
      return readDirectory().catch(readFailed);
    }
    return readFailed(error);
  });
  if (response.status === 404) throw new LoopxStatusError('not-connected', 'the LoopX core is not proxied');
  if (response.status === 401) throw new LoopxStatusError('unavailable', 'the LoopX core rejected the token');
  if (response.status === 502) {
    // The proxy's own word for "the Python service is down"; keep it, it says more than the status code.
    const body = await response.json().catch(() => null);
    const detail = body && typeof body === 'object' && 'error' in body
      ? String((body as { error: unknown }).error) : 'the LoopX core service is down';
    throw new LoopxStatusError('unavailable', detail, true);
  }
  if (!response.ok) throw new LoopxStatusError('unavailable', `status answered ${response.status}`, response.status >= 500);
  let status: LoopxStatus;
  try {
    status = parseLoopxStatus(await response.json().catch(readFailed));
  } catch (error) {
    options.signal?.throwIfAborted();
    if (error instanceof LoopxStatusError) throw error;
    throw new LoopxStatusError('bad-data', error instanceof Error ? error.message : String(error));
  }
  if (!options.url && status.goals.length) {
    options.signal?.throwIfAborted();
    if (options.onDirectory) {
      options.onDirectory(status);
      // Activity enriches rows in place. Never mutate the snapshot already shown.
      status = { ...status, goals: status.goals.map(goal => ({ ...goal })) };
    }
    // Older hubs may not serve local activity. The scoped Core rows remain usable.
    await addGoalActivity(status.goals, activityPath, headers, options.signal).catch(() => {});
    options.signal?.throwIfAborted();
  }
  return status;
}

export class LoopxStatusError extends Error {
  constructor(readonly kind: LoopxStatusFailure['kind'], detail: string, readonly retryable?: boolean) {
    super(detail);
  }
}

export function loopxFailureOf(error: unknown): LoopxStatusFailure {
  if (error instanceof LoopxStatusError) {
    if (error.kind === 'unavailable' && error.retryable) {
      return { kind: error.kind, detail: error.message, retryable: true };
    }
    return { kind: error.kind, detail: error.message };
  }
  return { kind: 'unavailable', detail: error instanceof Error ? error.message : String(error) };
}

/** Shared status-reader error copy; a failed read never establishes Goal absence. */
export function failureLabel(failure: LoopxStatusFailure | null): string {
  if (!failure) return '';
  if (failure.kind === 'not-connected') return t('loopx.notConnected');
  if (failure.kind === 'bad-data') return t('loopx.badData', failure.detail);
  if (failure.detail === 'loopx_core_unavailable') return t('loopx.coreDown');
  return t('loopx.unavailable', failure.detail);
}
