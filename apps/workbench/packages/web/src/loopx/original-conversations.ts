import {
  buildManagerTurnEventsPath,
  parseManagerActiveTurn,
  parseManagerHistory,
  type ChatImage,
  type ManagerActiveTurn,
} from './manager';
import { loopxApiPath } from './host-url';
import type { HostTurnObservation } from './status';

export interface OriginalConversation {
  sessionId: string;
  goalId: string;
  agentId: string;
  instance: string | null;
  createdAt?: string;
  updatedAt: string | null;
  transcriptRevision?: string | null;
  activeTurnId?: string | null;
  status?: string | null;
  executorId?: string | null;
}

export interface ManagedExecutorOption {
  id: string;
  label: string;
  available: boolean;
  steering: boolean;
  managedUnrestrictedAvailable: boolean;
  reason: string | null;
}

export function canLaunchManagedExecutor(item: ManagedExecutorOption): boolean {
  return item.available || item.managedUnrestrictedAvailable;
}

export function selectPreferredManagedExecutor(options: readonly ManagedExecutorOption[], selectedId?: string): ManagedExecutorOption | undefined {
  return options.find(item => item.id === selectedId && canLaunchManagedExecutor(item))
    ?? options.find(item => item.available)
    ?? options.find(canLaunchManagedExecutor);
}

export interface ManagedTurnControlState {
  available: boolean;
  reason: string | null;
  continueGoal: boolean;
  canPrepare?: boolean;
  messageReadOnly?: boolean;
  continuation?: { state: string; nextAt: number | null; checkedAt: number | null; worktree: boolean; action: string | null; loginPending?: boolean; taskReadOnly?: boolean; maxTurns?: number };
  replyRoute: string | null;
  replyRoutes: string[];
}

export class OriginalSessionUnavailableError extends Error {}

export class OriginalConversationReadError extends Error {
  constructor(readonly status: number) {
    super('Core conversation read failed');
  }
}

const base = '/api/loopx/api/chat/sessions';
const capabilitiesPath = '/api/loopx/api/chat/capabilities';
const goalAgentsPath = '/api/loopx/api/chat/goals/agents';

export const AGENT_ID_PATTERN = /^[a-z][a-z0-9_.:@-]{0,79}$/;

/** Normalize a drafted agent_id to match Core's canonical `normalize_todo_claimed_by` rule. */
export function normalizeAgentIdDraft(raw: string): string | null {
  const candidate = raw.trim().replace(/\s+/g, ' ').toLowerCase().replace(/ /g, '-');
  return candidate && AGENT_ID_PATTERN.test(candidate) ? candidate : null;
}

export interface RegisterGoalAgentResult {
  goalId: string;
  agentId: string;
  registeredAgents: string[];
  changed: boolean;
  written: boolean;
}

export class RegisterGoalAgentError extends Error {
  readonly status: number;
  readonly errorKind: string | null;

  constructor(message: string, status: number, errorKind: string | null = null) {
    super(message);
    this.name = 'RegisterGoalAgentError';
    this.status = status;
    this.errorKind = errorKind;
  }
}
type Row = Record<string, unknown>;

function object(value: unknown): value is Row {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function parseTranscriptRevision(value: unknown): string | null {
  return typeof value === 'string' && value.trim().length > 0 ? value : null;
}

function normalizeRouteList(single: unknown, multi: unknown): string[] {
  const routes: string[] = [];
  const seen = new Set<string>();
  if (Array.isArray(multi)) {
    for (const item of multi) {
      if (typeof item === 'string' && item.trim() && !seen.has(item.trim())) {
        const clean = item.trim();
        seen.add(clean);
        routes.push(clean);
      }
    }
  }
  if (typeof single === 'string' && single.trim() && !seen.has(single.trim())) {
    routes.unshift(single.trim());
  }
  return routes;
}

function parseOriginalRow(row: Row, goalId: string, agentId: string, instance: string | null): OriginalConversation {
  if (typeof row.session_id !== 'string' || !row.session_id) throw new Error('Invalid session identity');
  return {
    goalId,
    agentId,
    instance,
    sessionId: row.session_id,
    ...(typeof row.created_at === 'string' && Number.isFinite(Date.parse(row.created_at)) ? { createdAt: row.created_at } : {}),
    updatedAt: typeof row.updated_at === 'string' ? row.updated_at : null,
    transcriptRevision: parseTranscriptRevision(row.transcript_revision),
    activeTurnId: typeof row.active_turn_id === 'string' && row.active_turn_id.trim() ? row.active_turn_id.trim() : null,
    status: typeof row.status === 'string' ? row.status : null,
    executorId: typeof row.executor_endpoint_id === 'string' && row.executor_endpoint_id.trim()
      ? row.executor_endpoint_id.trim()
      : typeof row.agent_id === 'string' && row.agent_id.trim()
        ? row.agent_id.trim()
        : null,
  };
}

async function get(path: string, token: string | undefined, signal: AbortSignal, hostId?: string | null, priority?: RequestInit['priority'], legacyPath?: string): Promise<Row> {
  const response = await fetch(loopxApiPath(path, hostId), { priority, headers: { Authorization: `Bearer ${token ?? ''}` }, signal });
  if (response.status === 400 && legacyPath && !signal.aborted) return get(legacyPath, token, signal, hostId, priority);
  if (!response.ok) throw new OriginalConversationReadError(response.status);
  const result: unknown = await response.json();
  if (!object(result) || result.ok !== true) throw new Error('Invalid Core reply');
  return result;
}

function matches(row: unknown, goalId: string, agentId: string, instance: string | null): row is Row {
  return object(row) && row.goal_id === goalId && row.managed_agent_id === agentId
    && row.goal_instance_id === instance && row.channel_id === `agent.${agentId}`
    && row.session_mode === 'managed_runtime' && row.status !== 'closed';
}

export async function originalConversations(
  goalId: string, agentId: string, token: string | undefined, signal: AbortSignal,
  hostId?: string | null, sessionId?: string,
) {
  const query = new URLSearchParams({ goal_id: goalId, managed_agent_id: agentId });
  const directory = `${base}?${query}`;
  if (sessionId) query.set('session_id', sessionId);
  const result = await get(`${base}?${query}`, token, signal, hostId, 'high', sessionId ? directory : undefined);
  const instance = result.goal_instance_id;
  if (result.schema_version !== 'loopx_chat_session_list_v1' || result.goal_id !== goalId || result.managed_agent_id !== agentId
    || !(instance === null || typeof instance === 'string' && instance.length > 0) || !Array.isArray(result.sessions)) {
    throw new Error('Unverified conversation directory');
  }
  return result.sessions.map((row: unknown): OriginalConversation => {
    if (!matches(row, goalId, agentId, instance)) throw new Error('Invalid session identity');
    return parseOriginalRow(row, goalId, agentId, instance);
  });
}

export type OriginalConversationsProbe = 'available' | 'empty' | 'error';

/** Lightweight read-only probe distinguishing active Core sessions, confirmed empty, and read failure. */
/** True when a registered agent has an observed external host thread, so External runs has real read-only rows without any Core session. */
export function hasRegisteredExternalThreads(
  agents: readonly string[] | undefined,
  hostTurns: HostTurnObservation | null | undefined,
): boolean {
  if (!agents?.length || !hostTurns?.threads.length) return false;
  const registered = new Set(agents.map((id) => id.trim()).filter(Boolean));
  return hostTurns.threads.some((row) => registered.has(row.agent));
}

export async function probeOriginalConversations(
  goalId: string,
  agents: readonly string[] | undefined,
  token: string | undefined,
  signal: AbortSignal,
): Promise<OriginalConversationsProbe> {
  if (!agents?.length) return 'empty';
  const unique = [...new Set(agents.map((id) => id.trim()).filter(Boolean))];
  if (!unique.length) return 'empty';
  let failed = false;
  for (const agentId of unique) {
    if (signal.aborted) return 'error';
    try {
      const rows = await originalConversations(goalId, agentId, token, signal);
      if (rows.length > 0) return 'available';
    } catch {
      if (signal.aborted) return 'error';
      failed = true;
    }
  }
  return failed ? 'error' : 'empty';
}

export async function originalHistory(target: OriginalConversation, token: string | undefined, signal: AbortSignal) {
  const current = await readOriginalHistory(target, token, signal);
  return current!.messages;
}

/** A visible reader checks the small directory before downloading a changed transcript. */
export async function readOriginalHistory(target: OriginalConversation, token: string | undefined, signal: AbortSignal, previousRevision?: string | null) {
  // Registration or the Goal lifetime can change between opening the list and selecting a row.
  const current = await originalConversations(target.goalId, target.agentId, token, signal, undefined, target.sessionId);
  const row = current.find(row => row.sessionId === target.sessionId && row.instance === target.instance);
  if (!row) throw new OriginalSessionUnavailableError('Session no longer registered');
  const rowRevision = row.transcriptRevision ?? null;
  if (rowRevision !== null && previousRevision != null && rowRevision === previousRevision && !row.activeTurnId) return null;
  const snapshot = await get(`${base}/${encodeURIComponent(target.sessionId)}`, token, signal, undefined, 'high');
  if (snapshot.schema_version !== 'loopx_chat_store_v1' || !matches(snapshot.session, target.goalId, target.agentId, target.instance)
    || snapshot.session.session_id !== target.sessionId || !Array.isArray(snapshot.messages)) throw new OriginalSessionUnavailableError('Unverified conversation history');
  const snapshotRevision = parseTranscriptRevision(snapshot.session.transcript_revision);
  const activeTurn: ManagerActiveTurn | null = parseManagerActiveTurn(target.sessionId, snapshot);
  return {
    imagesEnabled: snapshot.session.steering_images === true,
    messages: parseManagerHistory(snapshot.messages, { goalId: target.goalId, includeImages: snapshot.session.steering_images === true }),
    transcriptRevision: snapshotRevision ?? rowRevision,
    updatedAt: row.updatedAt,
    activeTurn,
  };
}

/** Discover available Core executors (`codex`, `agy-cli`, etc.) from `/api/chat/capabilities`. */
export async function fetchManagedExecutors(
  token: string | undefined,
  signal: AbortSignal,
): Promise<ManagedExecutorOption[]> {
  const result = await get(capabilitiesPath, token, signal);
  const rawAdapters = result.adapters;
  const rows: Row[] = Array.isArray(rawAdapters)
    ? rawAdapters.filter(object)
    : object(rawAdapters)
      ? Object.entries(rawAdapters).flatMap(([id, value]) => (object(value) ? [{ agent_id: id, ...value }] : []))
      : [];
  const options: ManagedExecutorOption[] = [];
  const seen = new Set<string>();
  for (const row of rows) {
    const id = typeof row.agent_id === 'string' && row.agent_id.trim()
      ? row.agent_id.trim()
      : typeof row.id === 'string' && row.id.trim()
        ? row.id.trim()
        : '';
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const label = typeof row.display_name === 'string' && row.display_name.trim()
      ? row.display_name.trim()
      : typeof row.label === 'string' && row.label.trim()
        ? row.label.trim()
        : id;
    const reason = typeof row.unavailable_reason === 'string' && row.unavailable_reason.trim()
      ? row.unavailable_reason.trim()
      : typeof row.reason === 'string' && row.reason.trim()
        ? row.reason.trim()
        : null;
    options.push({
      id,
      label,
      available: row.available !== false,
      steering: row.steering === true,
      managedUnrestrictedAvailable: row.managed_unrestricted_available === true,
      reason,
    });
  }
  return options;
}

/** Register a new named `agent_id` onto an existing Goal via Core's canonical registry owner. */
export async function registerGoalAgent(params: {
  goalId: string;
  agentId: string;
  requireNew?: boolean;
  token?: string;
  signal: AbortSignal;
}): Promise<RegisterGoalAgentResult> {
  const res = await fetch(loopxApiPath(goalAgentsPath), {
    method: 'POST',
    signal: params.signal,
    headers: {
      Authorization: `Bearer ${params.token ?? ''}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      goal_id: params.goalId,
      agent_id: params.agentId,
      require_new: params.requireNew ?? true,
    }),
  });
  const payload: unknown = await res.json().catch(() => null);
  if (!res.ok || !object(payload) || payload.ok !== true) {
    const errorKind = object(payload) && typeof payload.error_kind === 'string' && payload.error_kind.trim()
      ? payload.error_kind.trim()
      : null;
    const message = object(payload) && typeof payload.error === 'string' && payload.error.trim()
      ? payload.error.trim()
      : 'Could not register agent';
    throw new RegisterGoalAgentError(message, res.status, errorKind);
  }
  if (
    payload.schema_version !== 'loopx_chat_goal_agent_register_v1'
    || payload.goal_id !== params.goalId
    || typeof payload.agent_id !== 'string'
    || payload.agent_id !== normalizeAgentIdDraft(params.agentId)
    || !Array.isArray(payload.registered_agents)
    || !payload.registered_agents.every((id): id is string => typeof id === 'string' && AGENT_ID_PATTERN.test(id))
    || new Set(payload.registered_agents).size !== payload.registered_agents.length
    || !payload.registered_agents.includes(payload.agent_id)
    || !(res.status === 201 && payload.changed === true && payload.written === true
      || params.requireNew === false && res.status === 200 && payload.changed === false && payload.written === false)
  ) {
    throw new RegisterGoalAgentError('Unverified agent registration response', res.status, 'unverified_response');
  }
  return {
    goalId: params.goalId,
    agentId: payload.agent_id,
    registeredAgents: payload.registered_agents,
    changed: payload.changed === true,
    written: payload.written === true,
  };
}

/** Open or resume a Core `managed_runtime` session for a registered Goal employee. */
export async function startManagedSession(params: {
  goalId: string;
  managedAgentId: string;
  executorId?: string;
  token?: string;
  signal: AbortSignal;
}): Promise<OriginalConversation> {
  const body: Record<string, unknown> = {
    goal_id: params.goalId,
    managed_agent_id: params.managedAgentId,
    mode: 'resume_latest',
  };
  if (params.executorId && params.executorId.trim()) body.agent_id = params.executorId.trim();
  const res = await fetch(loopxApiPath(base), {
    method: 'POST',
    signal: params.signal,
    headers: {
      Authorization: `Bearer ${params.token ?? ''}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
  });
  const payload: unknown = await res.json().catch(() => null);
  if (!res.ok || !object(payload) || payload.ok !== true || !object(payload.session)) {
    const message = object(payload) && typeof payload.error === 'string' && payload.error.trim()
      ? payload.error.trim()
      : 'Could not start managed session';
    throw new Error(message);
  }
  const session = payload.session;
  const instance = session.goal_instance_id === null || typeof session.goal_instance_id === 'string'
    ? session.goal_instance_id
    : null;
  if (!matches(session, params.goalId, params.managedAgentId, instance)) {
    throw new Error('Unverified managed session');
  }
  return parseOriginalRow(session, params.goalId, params.managedAgentId, instance);
}

/** Inspect governed `loopx turn` availability and continuation settings for one Core session. */
export async function inspectManagedTurn(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
): Promise<ManagedTurnControlState | null> {
  const path = `${base}/${encodeURIComponent(target.sessionId)}/native-turn?${new URLSearchParams({ agent_id: target.agentId })}`;
  const res = await get(path, token, signal);
  if (res.session_id !== target.sessionId || typeof res.available !== 'boolean') return null;
  const replyRoutes = normalizeRouteList(res.reply_route, res.reply_routes);
  const observed = res.continuation;
  const timestamp = (v: unknown) => typeof v === 'number' && Number.isSafeInteger(v) && v > 0 && v < 8.64e15 ? v : null;
  const continuation = res.continue_goal === true && res.managed_agent_id === target.agentId
    && object(observed) && typeof observed.state === 'string' ? {
      state: observed.state,
      nextAt: timestamp(observed.next_eligible_at_ms),
      checkedAt: timestamp(observed.checked_at_ms),
      worktree: observed.independent_worktree === true,
      ...(observed.state === 'turn_limit' && typeof observed.max_turns === 'number'
        && Number.isSafeInteger(observed.max_turns) && observed.max_turns > 0 ? { maxTurns: observed.max_turns } : {}),
      ...(observed.state === 'retained_wait' && observed.task_read_only === true ? { taskReadOnly: true } : {}),
      ...(observed.state === 'waiting' && observed.reason === 'model_auth_unavailable' ? { loginPending: true } : {}),
      action: typeof observed.action === 'string' ? observed.action : null,
    } : null;
  return {
    available: res.available,
    reason: typeof res.reason === 'string' && res.reason.trim() ? res.reason.trim() : null,
    continueGoal: res.continue_goal === true,
    ...(res.message_read_only === true && res.managed_agent_id === target.agentId ? { messageReadOnly: true } : {}),
    ...(res.can_prepare_continuation === true && res.managed_agent_id === target.agentId ? { canPrepare: true } : {}),
    ...(continuation ? { continuation } : {}),
    replyRoute: replyRoutes[0] ?? null,
    replyRoutes,
  };
}

/** Submit one governed `loopx turn` on a managed Core session. */
export async function runManagedTurn(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
  operationId: string,
): Promise<{ turnId: string; status: string; eventsPath: string }> {
  const path = `${base}/${encodeURIComponent(target.sessionId)}/native-turn`;
  const res = await fetch(loopxApiPath(path), {
    method: 'POST',
    signal,
    headers: {
      Authorization: `Bearer ${token ?? ''}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ agent_id: target.agentId, operation_id: operationId }),
  });
  const payload: unknown = await res.json().catch(() => null);
  if (!res.ok || !object(payload) || payload.ok !== true || !object(payload.turn)) {
    if (res.status === 409 && object(payload) && payload.error_code === 'managed_turn_unavailable') {
      throw new OriginalTaskDeclined(
        typeof payload.error === 'string' && payload.error.trim() ? payload.error.trim() : 'Managed turn declined',
      );
    }
    const message = object(payload) && typeof payload.error === 'string' && payload.error.trim()
      ? payload.error.trim()
      : 'Managed turn submission failed';
    throw new Error(message);
  }
  const turn = payload.turn;
  const turnId = typeof turn.turn_id === 'string' ? turn.turn_id.trim() : '';
  if (!turnId || turn.session_id !== target.sessionId) throw new Error('Invalid managed turn acknowledgement');
  return {
    turnId,
    status: typeof turn.status === 'string' ? turn.status : 'queued',
    eventsPath: buildManagerTurnEventsPath(target.sessionId, turnId),
  };
}

/** Toggle autonomous continuation (`continue_goal`) while preserving configured Lark reply routes. */
export async function configureManagedContinuation(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
  opts: { continueGoal: boolean; replyRoute?: string | null; replyRoutes?: string[] },
): Promise<ManagedTurnControlState> {
  const path = `${base}/${encodeURIComponent(target.sessionId)}/native-turn`;
  const routes = normalizeRouteList(opts.replyRoute, opts.replyRoutes);
  const endpoint = loopxApiPath(path);
  const post = async (body: Record<string, unknown>) => fetch(endpoint, {
    method: 'POST',
    signal,
    headers: {
      Authorization: `Bearer ${token ?? ''}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(body),
  });

  const primaryBody: Record<string, unknown> = {
    agent_id: target.agentId,
    continue_goal: opts.continueGoal,
  };
  if (opts.continueGoal && routes.length > 1) {
    primaryBody.reply_routes = routes;
  } else if (opts.continueGoal && routes.length === 1) {
    primaryBody.reply_route = routes[0];
  }

  let res = await post(primaryBody);
  // Gracefully fall back to singular reply_route when talking to a pre-#10631 Core server.
  if (res.status === 409 && opts.continueGoal && routes.length > 1) {
    res = await post({
      agent_id: target.agentId,
      continue_goal: true,
      reply_route: routes[0],
    });
  }
  const payload: unknown = await res.json().catch(() => null);
  if (!res.ok || !object(payload) || payload.ok !== true) {
    const message = object(payload) && typeof payload.error === 'string' && payload.error.trim()
      ? payload.error.trim()
      : 'Could not update continuation settings';
    throw new Error(message);
  }
  const savedRoutes = normalizeRouteList(payload.reply_route, payload.reply_routes);
  return {
    available: true,
    reason: null,
    continueGoal: payload.continue_goal === true,
    replyRoute: savedRoutes[0] ?? null,
    replyRoutes: savedRoutes,
  };
}

export class OriginalSteerRefused extends Error {}

/** Steer an active Core turn in place via `POST /api/chat/sessions/:sid/turns/:tid/steer`. */
export async function steerOriginalTurn(
  target: OriginalConversation,
  token: string | undefined,
  turnId: string,
  message: string,
  clientIngressId: string,
  signal: AbortSignal,
  attachments?: ChatImage[],
): Promise<{ turnId: string; status: string; created: boolean }> {
  const path = `${base}/${encodeURIComponent(target.sessionId)}/turns/${encodeURIComponent(turnId)}/steer`;
  const res = await fetch(loopxApiPath(path), {
    method: 'POST',
    signal,
    headers: {
      Authorization: `Bearer ${token ?? ''}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ message, client_ingress_id: clientIngressId, ...(attachments?.length ? { attachments } : {}) }),
  });
  const payload: unknown = await res.json().catch(() => null);
  if (!res.ok || !object(payload) || payload.ok !== true) {
    const err = object(payload) && typeof payload.error === 'string' && payload.error.trim()
      ? payload.error.trim()
      : 'Could not steer active turn';
    if (object(payload) && payload.delivery_state === 'not_delivered') throw new OriginalSteerRefused(err);
    throw new Error(err);
  }
  if (payload.session_id !== target.sessionId || payload.turn_id !== turnId ||
      payload.client_ingress_id !== clientIngressId || payload.status !== 'delivered') {
    throw new Error('Unconfirmed steering receipt');
  }
  return { turnId, status: payload.status, created: payload.created !== false };
}

export interface OriginalOarStatus {
  kind: 'idle' | 'running';
  phase?: 'waiting_model' | 'thinking' | 'responding' | 'compacting' | 'tool';
  lastOutcome?: 'completed' | 'aborted' | 'failed';
  contextPercent?: number;
  persistenceDegraded?: true;
  failedRecordCount?: number;
  model?: string;
  effort?: string;
}

export function parseOarObservation(raw: unknown, source: 'core' | 'thread', id: string): OriginalOarStatus | null {
  if (!object(raw) || raw.ok !== true || raw[source === 'core' ? 'session_id' : 'thread_id'] !== id ||
    !('observation' in raw)) throw new Error('OAR status session identity mismatch');
  const observation = raw.observation;
  if (observation === null) return null;
  if (!object(observation) ||
    (observation.kind !== 'running' && observation.kind !== 'idle')) throw new Error('Invalid OAR status');
  const result: OriginalOarStatus = { kind: observation.kind };
  if ('phase' in observation) {
    const phase = observation.phase;
    if (phase !== 'waiting_model' && phase !== 'thinking' && phase !== 'responding' && phase !== 'compacting' && phase !== 'tool') throw new Error('Invalid OAR phase');
    result.phase = phase;
  }
  if ('last_outcome' in observation) {
    const outcome = observation.last_outcome;
    if (outcome !== 'completed' && outcome !== 'aborted' && outcome !== 'failed') throw new Error('Invalid OAR outcome');
    result.lastOutcome = outcome;
  }
  if ('context_percent' in observation) {
    const pct = observation.context_percent;
    if (typeof pct !== 'number' || !Number.isFinite(pct) || pct < 0 || pct > 100) throw new Error('Invalid OAR context usage');
    result.contextPercent = pct;
  }
  if ('persistence_degraded' in observation && observation.persistence_degraded === true) {
    result.persistenceDegraded = true;
    if ('failed_record_count' in observation && typeof observation.failed_record_count === 'number' &&
      Number.isSafeInteger(observation.failed_record_count) && observation.failed_record_count > 0) {
      result.failedRecordCount = observation.failed_record_count;
    }
  }
  for (const field of ['model', 'effort'] as const) {
    const value = observation[field];
    if (typeof value === 'string' && value.length <= 160 && value.trim() && !/[\p{C}\p{Zl}\p{Zp}]/u.test(value)) result[field] = value;
  }
  return result;
}

/** Read Core OAR status strictly via the verified bound Core session ID. */
export async function originalOarStatus(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
): Promise<OriginalOarStatus | null> {
  if (!target.sessionId) return null;
  const reply = await get(`${base}/${encodeURIComponent(target.sessionId)}/oar-status`, token, signal);
  if (reply.goal_id !== target.goalId || reply.managed_agent_id !== target.agentId || reply.goal_instance_id !== target.instance) {
    throw new Error('OAR status managed session identity mismatch');
  }
  return parseOarObservation(reply, 'core', target.sessionId);
}

export interface OriginalTaskAttempt { todo: string; operation: string; declined?: true }

export class OriginalTaskDeclined extends Error {}

export async function originalTaskTurn(target: OriginalConversation, token: string | undefined, signal: AbortSignal,
  attempt: OriginalTaskAttempt, submit = false, beforePost?: () => void) {
  await originalHistory(target, token, signal);
  const path = base + '/' + encodeURIComponent(target.sessionId) + '/native-turn';
  const query = new URLSearchParams({ agent_id: target.agentId, operation_id: attempt.operation });
  const before = await get(path + '?' + query, token, signal);
  if (before.session_id !== target.sessionId || before.managed_agent_id !== target.agentId ||
    !Array.isArray(before.registered_agents) || !before.registered_agents.includes(target.agentId)) throw new Error('Unverified native session');
  let turn = before.turn;
  if (turn === null && submit) {
    if (before.available !== true) throw new Error('Managed turn unavailable');
    beforePost?.();
    const res = await fetch(loopxApiPath(path), { method: 'POST', signal, headers: { Authorization: 'Bearer ' + (token ?? ''), 'Content-Type': 'application/json' },
      body: JSON.stringify({ agent_id: target.agentId, todo_id: attempt.todo, operation_id: attempt.operation }) });
    if (!res.ok) {
      const error: unknown = res.status === 409 ? await res.json() : null;
      if (object(error) && error.ok === false && error.error_code === 'managed_turn_unavailable') {
        throw new OriginalTaskDeclined('Managed turn declined');
      }
      throw new Error('Managed submission unconfirmed');
    }
    const ack: unknown = await res.json();
    if (!object(ack) || ack.ok !== true || ack.session_id !== target.sessionId || typeof ack.created !== 'boolean') throw new Error('Invalid managed acknowledgement');
    turn = ack.turn;
  }
  if (turn === null) return null;
  if (!object(turn) || turn.session_id !== target.sessionId || turn.origin !== 'native_loopx' || turn.loopx_execution !== true
    || turn.client_turn_id !== 'managed.' + attempt.operation || typeof turn.turn_id !== 'string' || !turn.turn_id
    || typeof turn.status !== 'string' || !object(turn.loopx_request)) throw new Error('Invalid managed turn');
  const {actor, operation, todo_id} = turn.loopx_request;
  if (!object(actor) || actor.goal_id !== target.goalId || actor.session_id !== target.sessionId || actor.agent_id !== target.agentId
    || actor.goal_instance_id !== target.instance || operation !== 'native_turn' || todo_id !== attempt.todo) throw new Error('Managed identity mismatch');
  const native = object(turn.response) && turn.response.native_loopx;
  const validation = object(native) && object(native.validation) && native.validation;
  const lineage = object(native) && object(native.receipt) && native.receipt.lineage;
  const validated = turn.status === 'completed' && object(native) && native.status === 'committed'
    && object(lineage) && lineage.goal_id === target.goalId && lineage.agent_id === target.agentId && lineage.todo_id === attempt.todo
    && validation && validation.status === 'passed' && validation.ok === true;
  return { turnId: turn.turn_id, status: turn.status, validated: Boolean(validated) };
}
