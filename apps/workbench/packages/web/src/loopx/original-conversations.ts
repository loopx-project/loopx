import { handoffDestinations, permissionRequest, knownPermission, modelValue, preparedContinuationState, transferRequest, type HandoffDestination, type PermissionMode } from '../../../daemon/src/adapters/loopx/handoff-destination';
export type { HandoffDestination } from '../../../daemon/src/adapters/loopx/handoff-destination';
import {
  buildManagerTurnEventsPath,
  parseManagerActiveTurn,
  parseManagerHistory,
  parseManagerHistoryPage,
  sessionSteering,
  managerHistoryQuery,
  type ChatImage,
  type ManagerActiveTurn,
} from './manager';
import { getLoopxHostId, loopxApiPath } from './host-url';
import { fetchGoalCapabilities } from './launch';
import { parseContextUsage, type ContextUsageSnapshot } from './context-usage';
import type { HostTurnObservation } from './status';
import type { AgentMarkInfo } from '../thread-cache';
import { t } from '../i18n';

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
  modelId?: string;
  effort?: string;
  requestedModelId?: string;
  requestedEffort?: string;
  modelSettingsSupported?: boolean;
  subscriptionSlot?: string;
  unrestricted?: { confirmed: boolean };
  requiredMode?: PermissionMode | null;
  continueGoal?: boolean;
  /** Latest provider-reported context/cache reading; null until Core reports one. */
  contextUsage?: ContextUsageSnapshot | null;
}

const GENERIC_MANAGED_AGENTS = new Set([
  'antigravity', 'agy', 'codex', 'claude', 'claude-code', 'pi', 'gemini', 'default', 'agent',
]);

const MANAGED_EXECUTOR_LABELS: Readonly<Record<string, string>> = {
  antigravity: 'Antigravity',
  agy: 'Antigravity',
  codex: 'Codex',
  claude: 'Claude Code',
  'claude-code': 'Claude Code',
  pi: 'Pi',
  gemini: 'Gemini',
};

function managedIdLabel(id: string | null | undefined, agents?: readonly AgentMarkInfo[] | null): string | undefined {
  if (!id) return undefined;
  return agents?.find(agent => agent.id === id)?.label || MANAGED_EXECUTOR_LABELS[id.toLowerCase()];
}

export function formatManagedOriginalLabel(
  row: Pick<OriginalConversation, 'agentId' | 'executorId'>,
  agents?: readonly AgentMarkInfo[] | null,
): string {
  const agentLabel = managedIdLabel(row.agentId, agents);
  const executorLabel = managedIdLabel(row.executorId, agents);
  if (GENERIC_MANAGED_AGENTS.has(row.agentId.toLowerCase())) {
    return t('loopx.original.managedSessionNamed', executorLabel ?? agentLabel ?? row.agentId);
  }
  return executorLabel ? `${row.agentId} · ${executorLabel}` : row.agentId;
}

export interface ManagedExecutorOption {
  id: string;
  label: string;
  available: boolean;
  steering: boolean;
  managedUnrestrictedAvailable: boolean;
  subscriptionSupported?: boolean;
  reason: string | null;
}

export function canLaunchManagedExecutor(item: ManagedExecutorOption): boolean {
  return item.available || item.managedUnrestrictedAvailable;
}

export function selectPreferredManagedExecutor(options: readonly ManagedExecutorOption[], selectedId?: string): ManagedExecutorOption | undefined {
  if (selectedId) return options.find(item => item.id === selectedId && canLaunchManagedExecutor(item));
  return options.find(item => item.available)
    ?? options.find(canLaunchManagedExecutor);
}

export interface ManagedTurnControlState {
  available: boolean;
  reason: string | null;
  continueGoal: boolean;
  canPrepare?: boolean;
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

function observedPermission(row: Row) {
  const data = row.managed_permission;
  if (data == null) return undefined;
  if (!object(data) || !knownPermission(data.required_mode)
    || (data.adapter_mode != null && data.adapter_mode !== data.required_mode)) return null;
  return data.required_mode;
}

function parseOriginalRow(row: Row, goalId: string, agentId: string, instance: string | null): OriginalConversation {
  if (typeof row.session_id !== 'string' || !row.session_id) throw new Error('Invalid session identity');
  if (row.executor_endpoint_id != null && row.agent_id != null && row.executor_endpoint_id !== row.agent_id) {
    throw new OriginalSessionUnavailableError('Conflicting conversation executor');
  }
  const contextUsage = parseContextUsage(row.context_usage);
  return {
    goalId,
    agentId,
    instance,
    sessionId: row.session_id,
    ...(typeof row.created_at === 'string' && Number.isFinite(Date.parse(row.created_at)) ? { createdAt: row.created_at } : {}),
    updatedAt: typeof row.updated_at === 'string' ? row.updated_at : null,
    transcriptRevision: parseTranscriptRevision(row.transcript_revision),
    ...(row.managed_permission != null && { requiredMode: observedPermission(row) }),
    activeTurnId: typeof row.active_turn_id === 'string' && row.active_turn_id.trim() ? row.active_turn_id.trim() : null,
    status: typeof row.status === 'string' ? row.status : null,
    ...(modelValue(row.agent_model_id) ? { modelId: row.agent_model_id } : {}),
    ...(modelValue(row.agent_reasoning_effort) ? { effort: row.agent_reasoning_effort } : {}),
    ...(modelValue(row.requested_agent_model_id) ? { requestedModelId: row.requested_agent_model_id } : {}),
    ...(modelValue(row.requested_agent_reasoning_effort) ? { requestedEffort: row.requested_agent_reasoning_effort } : {}),
    ...(row.model_settings_supported === true
      ? { modelSettingsSupported: true }
      : row.model_settings_supported === false
        ? { modelSettingsSupported: false }
        : {}),
    ...(validSubscriptionSlot(row.subscription_slot)
      ? { subscriptionSlot: row.subscription_slot } : {}),
    executorId: typeof row.executor_endpoint_id === 'string' && row.executor_endpoint_id.trim()
      ? row.executor_endpoint_id.trim()
      : typeof row.agent_id === 'string' && row.agent_id.trim()
        ? row.agent_id.trim()
        : null,
    ...(contextUsage ? { contextUsage } : {}),
  };
}

async function get(path: string, token: string | undefined, signal: AbortSignal, hostId?: string | null, priority?: RequestInit['priority'], legacyPath?: string, openingInstance?: string | null, limit?: number): Promise<Row> {
  const headers: Record<string, string> = { Authorization: `Bearer ${token ?? ''}` };
  // Older Core versions ignore this preference and return the same verified directory.
  if (openingInstance !== undefined) {
    headers['X-LoopX-Managed-History'] = JSON.stringify(openingInstance);
    if (limit) headers['X-LoopX-Managed-History-Limit'] = String(limit);
  }
  const response = await fetch(loopxApiPath(path, hostId), { priority, headers, signal });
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
  return (await readManagedDirectory(goalId, agentId, token, signal, hostId, sessionId)).rows;
}

export async function readManagedDirectory(
  goalId: string, agentId: string, token: string | undefined, signal: AbortSignal,
  hostId?: string | null, sessionId?: string, openingInstance?: string | null, limit?: number,
) {
  const query = new URLSearchParams({ goal_id: goalId, managed_agent_id: agentId });
  const directory = `${base}?${query}`;
  if (sessionId) query.set('session_id', sessionId);
  const result = await get(`${base}?${query}`, token, signal, hostId, 'high', sessionId ? directory : undefined, openingInstance, limit);
  const instance = result.goal_instance_id;
  if (result.schema_version !== 'loopx_chat_session_list_v1' || result.goal_id !== goalId || result.managed_agent_id !== agentId
    || !(instance === null || typeof instance === 'string' && instance.length > 0) || !Array.isArray(result.sessions)) {
    throw new Error('Unverified conversation directory');
  }
  const rows = result.sessions.map((row: unknown): OriginalConversation => {
    if (!matches(row, goalId, agentId, instance)) throw new Error('Invalid session identity');
    const parsed = parseOriginalRow(row, goalId, agentId, instance);
    if (row.continue_goal === true) parsed.continueGoal = true;
    const permission = row.managed_permission;
    if (sessionId && sessionId === parsed.sessionId && object(permission)
      && permission.required_mode === 'unrestricted_explicit') {
      if (!parsed.executorId || row.agent_id !== parsed.executorId || row.executor_endpoint_id !== parsed.executorId) {
        throw new OriginalSessionUnavailableError('Unverified permission binding');
      }
      if (parsed.executorId !== 'codex') parsed.unrestricted = { confirmed: permission.adapter_mode === permission.required_mode };
    }
    return parsed;
  });
  return { rows, instance, history: result.history };
}

/** Registry metadata supplies names and local scope only, never access or execution state. */
export async function managedSidebarGoals(token: string, signal: AbortSignal) {
  const index = await get('/api/loopx/status.json?view=workspace-directory', token, signal, null, 'low');
  if (index.schema_version !== 'loopx_workspace_directory_v1' || !Array.isArray(index.goals)) return [];
  return index.goals.flatMap(goal => object(goal) && goal.registry_member === true && !('source_access' in goal)
    && goal.activation_state === 'active' && typeof goal.id === 'string' && goal.id.trim()
    && typeof goal.display_name === 'string'
    ? [{ goalId: goal.id, title: goal.display_name, registeredAgents: undefined }] : []);
}

interface SidebarIndexFlight {
  controller: AbortController;
  promise: Promise<Row>;
  waiters: number;
}

const sidebarIndexInflight = new Map<string, SidebarIndexFlight>();

function fetchSidebarIndex(goalId: string, token: string, signal: AbortSignal): Promise<Row> {
  if (signal.aborted) {
    return Promise.reject(signal.reason ?? new DOMException('The operation was aborted.', 'AbortError'));
  }
  const key = JSON.stringify([token, goalId]);
  let entry = sidebarIndexInflight.get(key);
  if (!entry) {
    const controller = new AbortController();
    const promise = get(`${base}?${new URLSearchParams({ goal_id: goalId })}`, token, controller.signal, null, 'low');
    entry = { controller, promise, waiters: 0 };
    sidebarIndexInflight.set(key, entry);
    const created = entry;
    promise.finally(() => {
      if (sidebarIndexInflight.get(key) === created) sidebarIndexInflight.delete(key);
    }).catch(() => undefined);
  }
  const active = entry;
  active.waiters += 1;
  let settled = false;
  return new Promise<Row>((resolve, reject) => {
    const onAbort = () => {
      if (settled) return;
      settled = true;
      active.waiters -= 1;
      if (active.waiters <= 0) {
        if (sidebarIndexInflight.get(key) === active) sidebarIndexInflight.delete(key);
        active.controller.abort(signal.reason);
      }
      reject(signal.reason ?? new DOMException('The operation was aborted.', 'AbortError'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
    active.promise.then(
      value => {
        if (settled) return;
        settled = true;
        signal.removeEventListener('abort', onAbort);
        active.waiters -= 1;
        resolve(value);
      },
      err => {
        if (settled) return;
        settled = true;
        signal.removeEventListener('abort', onAbort);
        active.waiters -= 1;
        reject(err);
      },
    );
  });
}

/** A general list is a hint only. The registered directory owns membership and incarnation. */
export async function managedSidebarSessions(
  goalId: string, members: readonly string[] | undefined, token: string, signal: AbortSignal,
  onVerified?: (sessions: OriginalConversation[]) => void,
) {
  // A member can exhaust its own request, never the time budget of a sibling.
  const requestSignal = () => AbortSignal.any([signal, AbortSignal.timeout(10_000)]);
  const index = await fetchSidebarIndex(goalId, token, requestSignal());
  if (index.schema_version !== 'loopx_chat_session_list_v1' || !Array.isArray(index.sessions)) {
    throw new Error('Invalid session index');
  }
  const candidates = new Map<string, Set<string>>();
  for (const item of index.sessions) {
    if (!object(item) || typeof item.managed_agent_id !== 'string' || !item.managed_agent_id.trim()
        || (members && !members.includes(item.managed_agent_id))
        || typeof item.session_id !== 'string' || !item.session_id
        || item.goal_id !== goalId || item.session_mode !== 'managed_runtime' || item.status === 'closed') continue;
    const ids = candidates.get(item.managed_agent_id) ?? new Set<string>();
    ids.add(item.session_id);
    candidates.set(item.managed_agent_id, ids);
  }
  const rows: OriginalConversation[] = [];
  for (const [agentId, ids] of candidates) {
    signal.throwIfAborted();
    const request = requestSignal();
    const current = await originalConversations(goalId, agentId, token, request, null).catch(() => []);
    signal.throwIfAborted();
    if (request.aborted) continue;
    const verified = current.filter(row => ids.delete(row.sessionId));
    if (!verified.length) continue;
    rows.push(...verified);
    onVerified?.(rows.slice());
  }
  return rows;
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
export async function readOriginalHistory(
  target: OriginalConversation, token: string | undefined, signal: AbortSignal, previousRevision?: string | null,
  onSession?: (session: OriginalConversation) => void,
  page?: { limit: number; cursor?: string; turnId?: string },
) {
  // Registration or the Goal lifetime can change between opening the list and selecting a row.
  const endpoint = loopxApiPath(base);
  // An explicit executor or subscription must still be checked before requesting history.
  const opening = !page?.turnId && !page?.cursor && previousRevision == null && !target.executorId && target.subscriptionSlot === undefined;
  const { rows: current, history } = await readManagedDirectory(target.goalId, target.agentId, token, signal,
    undefined, target.sessionId, opening ? target.instance : undefined, page?.limit);
  signal.throwIfAborted();
  const row = current.find(row => row.sessionId === target.sessionId && row.instance === target.instance);
  if (!row || endpoint !== loopxApiPath(base)) throw new OriginalSessionUnavailableError('Session no longer registered');
  if ((target.executorId && target.executorId !== row.executorId)
    || (target.subscriptionSlot !== undefined && target.subscriptionSlot !== row.subscriptionSlot)) {
    throw new OriginalSessionUnavailableError('Conversation binding changed');
  }
  const rowRevision = row.transcriptRevision ?? null;
  if (!page?.cursor && rowRevision !== null && previousRevision != null && rowRevision === previousRevision && !row.activeTurnId) {
    // Refresh model and permission metadata even when no messages changed.
    if (!signal.aborted) onSession?.(row);
    return null;
  }
  // Legacy directories that ignore the inline preference keep their original full read.
  const params = page && !opening ? managerHistoryQuery(page) : null;
  if (page?.turnId) params?.set('turn_id', page.turnId);
  const query = params ? `?${params}` : '';
  const detail = `${base}/${encodeURIComponent(target.sessionId)}`;
  // Only a rejected tail preference can fall back to the same verified session.
  // A bad cursor must never substitute a full transcript for an earlier page.
  const legacy = query && !page?.cursor && !page?.turnId ? detail : undefined;
  const snapshot = opening && history !== undefined
    ? history : await get(detail + query, token, signal, getLoopxHostId(), 'high', legacy);
  if (!object(snapshot) || snapshot.ok !== true || snapshot.schema_version !== 'loopx_chat_store_v1' || !matches(snapshot.session, target.goalId, target.agentId, target.instance)
    || snapshot.session.session_id !== target.sessionId || !Array.isArray(snapshot.messages)) throw new OriginalSessionUnavailableError('Unverified conversation history');
  if (page?.turnId && (!object(snapshot.message_page) || snapshot.message_page.turn_id !== page.turnId)) {
    throw new OriginalSessionUnavailableError('Turn selection was not confirmed');
  }
  const input = page?.turnId ? snapshot.messages.filter(message => object(message)
    && message.role === 'user' && message.turn_id === page.turnId && message.queue_input_cancelled !== true) : [];
  const queuedInput = input.length === 1 && object(input[0]) && typeof input[0].text === 'string'
    ? { text: input[0].text, revision: input[0].queue_input_revision ?? 0 } : null;
  const snapshotRevision = parseTranscriptRevision(snapshot.session.transcript_revision);
  const observed = parseOriginalRow(snapshot.session, target.goalId, target.agentId, target.instance);
  if (endpoint !== loopxApiPath(base) || observed.executorId !== row.executorId || observed.subscriptionSlot !== row.subscriptionSlot
    || (row.unrestricted && snapshot.session.agent_id !== row.executorId)) {
    throw new OriginalSessionUnavailableError('Conversation binding changed');
  }
  if (row.unrestricted) observed.unrestricted = row.unrestricted;
  if (row.requiredMode !== undefined) {
    observed.requiredMode = observed.requiredMode !== undefined && observed.requiredMode !== row.requiredMode
      ? null : row.requiredMode;
  }
  if (!signal.aborted) onSession?.(observed);
  const activeTurn: ManagerActiveTurn | null = parseManagerActiveTurn(target.sessionId, snapshot);
  // Legacy image support allows an ordinary image turn, never a live steer by itself.
  const imagesEnabled = snapshot.session.input_images === true || snapshot.session.steering_images === true;
  return {
    queuedInput,
    historyPage: parseManagerHistoryPage(snapshot.message_page),
    imagesEnabled, steering: sessionSteering(snapshot.session),
    messages: parseManagerHistory(snapshot.messages, {
      goalId: target.goalId,
      includeImages: imagesEnabled,
      uploadSessionId: target.sessionId,
      preserveAttachmentOnly: true,
    }),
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
    // Older Core versions expose only readiness. Never override an explicit
    // managed-host verdict with ordinary Chat availability.
    if ('managed_session_supported' in row && row.managed_session_supported !== true) continue;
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
      available: row.available === true,
      steering: row.steering === true,
      managedUnrestrictedAvailable: row.managed_unrestricted_available === true,
      ...(row.managed_subscription_supported === true && row.managed_session_supported === true
        ? { subscriptionSupported: true } : {}),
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

export interface ManagedLaunchOption { value: string; label: string; effort?: string }

/** Only the local owner sees the reviewed link between a native account and a Core executor. */
async function reviewedModelRows(executorId: string, token: string | undefined, signal: AbortSignal): Promise<unknown[] | null> {
  if (getLoopxHostId()) return null;
  const agents = await fetchGoalCapabilities(token, signal);
  const matches = agents.filter(a => a.available && a.goalAgentId === executorId && a.reviewedLaunch?.executorId === executorId);
  if (getLoopxHostId() || matches.length !== 1 || !modelValue(matches[0]?.agent)) return null;
  const endpoint = '/api/agents/' + encodeURIComponent(matches[0].agent) + '/models?refresh=1';
  const response = await fetch(endpoint, { headers: { Authorization: `Bearer ${token ?? ''}` }, signal });
  if (!response.ok) throw new OriginalConversationReadError(response.status);
  const models: unknown = await response.json();
  signal.throwIfAborted();
  if (getLoopxHostId() || !Array.isArray(models)) throw new ManagedDirectoryChanged();
  return models;
}

export async function fetchReviewedModels(
  executorId: string, token: string | undefined, signal: AbortSignal,
): Promise<ManagedLaunchOption[] | null> {
  const models = await reviewedModelRows(executorId, token, signal);
  if (!models) return null;
  const choices: ManagedLaunchOption[] = [];
  for (const model of models) {
    if (!object(model) || !modelValue(model.id)) continue;
    const label = modelValue(model.label) ? model.label : model.id;
    if (Array.isArray(model.efforts) && model.efforts.length) {
      for (const effort of new Set(model.efforts)) {
        if (modelValue(effort)) choices.push({ value: model.id, label: label + ' · ' + effort, effort });
      }
    } else if (!model.efforts || Array.isArray(model.efforts)) choices.push({ value: model.id, label });
  }
  return choices;
}

export async function managedHandoffDestinations(from: string, token: string, signal: AbortSignal, current?: PermissionMode | null) {
  if (getLoopxHostId()) return [];
  const result = await get(capabilitiesPath, token, signal, null);
  return getLoopxHostId() ? [] : handoffDestinations(from, result.adapters, current);
}

export function managedHandoffSource(row: OriginalConversation) {
  return !getLoopxHostId() && modelValue(row.executorId) && row.status === 'ready' && !row.activeTurnId
    && !!row.updatedAt && Number.isFinite(Date.parse(row.updatedAt));
}

export async function changeManagedPermission(
  row: OriginalConversation, mode: PermissionMode, token: string, signal: AbortSignal,
) {
  if (!managedHandoffSource(row) || row.executorId !== 'codex' || !knownPermission(row.requiredMode)
    || !knownPermission(mode) || mode === row.requiredMode) throw new ManagedDirectoryChanged();
  signal.throwIfAborted();
  const response = await fetch(`${base}/${encodeURIComponent(row.sessionId)}/managed-handoff`, {
    method: 'POST', signal, redirect: 'error',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify(permissionRequest(row.goalId, row.instance, row.agentId, row.updatedAt!, mode)),
  });
  if (!response.ok) throw new OriginalConversationReadError(response.status);
  const result: unknown = await response.json();
  signal.throwIfAborted();
  if (getLoopxHostId() || !object(result) || result.ok !== true
    || !matches(result.session, row.goalId, row.agentId, row.instance)
    || result.session.session_id !== row.sessionId || result.session.agent_id !== 'codex'
    || result.session.executor_endpoint_id !== 'codex' || observedPermission(result.session) !== mode
    || typeof result.session.updated_at !== 'string' || !Number.isFinite(Date.parse(result.session.updated_at))
    || result.session.updated_at === row.updatedAt) throw new ManagedDirectoryChanged();
  return parseOriginalRow(result.session, row.goalId, row.agentId, row.instance);
}

export async function handoffManagedSession(
  row: OriginalConversation, target: HandoffDestination, choice: ManagedLaunchOption,
  token: string, signal: AbortSignal, slot?: string,
): Promise<OriginalConversation> {
  signal.throwIfAborted();
  if (!managedHandoffSource(row) || row.executorId !== target.from || row.executorId === target.id
    || (row.requiredMode !== undefined && row.requiredMode !== target.currentPermission)
    || !knownPermission(target.permissionMode) || target.unrestricted !== (target.permissionMode === 'unrestricted_explicit')
    || !target.available || !target.supported || !modelValue(target.id)
    || !modelValue(choice.value) || (choice.effort !== undefined && !modelValue(choice.effort))
    || (slot !== undefined && (!target.subscriptions || target.reviewed || !validSubscriptionSlot(slot)))) {
    throw new ManagedDirectoryChanged();
  }
  const response = await fetch(`${base}/${encodeURIComponent(row.sessionId)}/managed-handoff`, {
    method: 'POST', signal, redirect: 'error',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify(transferRequest(row.goalId, row.instance, row.agentId, target.from, row.updatedAt!, {
      executor: target.id, model: choice.value, effort: choice.effort ?? null,
      permissionMode: target.permissionMode, confirmUnrestricted: target.unrestricted,
    }, slot)),
  });
  if (!response.ok) throw new OriginalConversationReadError(response.status);
  const result: unknown = await response.json();
  signal.throwIfAborted();
  if (getLoopxHostId() || !object(result) || result.ok !== true
    || !matches(result.session, row.goalId, row.agentId, row.instance)
    || ((target.permissions || result.session.managed_permission != null) && observedPermission(result.session) !== target.permissionMode)
    || result.session.session_id !== row.sessionId || result.session.agent_id !== target.id
    || result.session.executor_endpoint_id !== target.id || (result.session.subscription_slot ?? undefined) !== slot
    || result.session.agent_model_id !== choice.value
    || (choice.effort !== undefined && result.session.agent_reasoning_effort !== choice.effort)) {
    throw new ManagedDirectoryChanged();
  }
  return parseOriginalRow(result.session, row.goalId, row.agentId, row.instance);
}

export async function handoffModels(goalId: string, destination: HandoffDestination, token: string, signal: AbortSignal) {
  if (getLoopxHostId() || !destination.available) throw new ManagedDirectoryChanged();
  const rows = destination.reviewed
    ? await reviewedModelRows(destination.id, token, signal)
    : await managedModelRows(goalId, destination.id, token, signal);
  signal.throwIfAborted();
  if (getLoopxHostId()) throw new ManagedDirectoryChanged();
  if (!rows) return null;
  const models = [];
  const seen = new Set<string>();
  for (const row of rows) {
    if (!object(row)) throw new ManagedDirectoryChanged();
    const id = destination.reviewed ? row.id : row.value;
    const levels = destination.reviewed ? row.efforts : row.reasoning_efforts;
    if (!modelValue(id) || seen.has(id) || (levels !== undefined && (!Array.isArray(levels) || !levels.every(modelValue)))) {
      throw new ManagedDirectoryChanged();
    }
    seen.add(id);
    const efforts = [...new Set<string>(levels ?? [])];
    models.push({ id, label: modelValue(row.label) ? row.label : id, efforts });
  }
  return models;
}

export interface ManagedModelOption {
  id: string;
  label: string;
  efforts: string[];
}

const EXECUTOR_CATALOG_CACHE_MAX = 32;
const EXECUTOR_CATALOG_CACHE_TTL_MS = 5 * 60 * 1000;

interface CachedExecutorCatalog {
  models: ManagedModelOption[] | null;
  expiresAt: number;
}

const executorCatalogCache = new Map<string, CachedExecutorCatalog>();

function tokenCacheScope(token: string | undefined): string {
  const raw = token ?? '';
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b9;
  for (let i = 0; i < raw.length; i += 1) {
    const c = raw.charCodeAt(i);
    h1 = Math.imul(h1 ^ c, 0x01000193);
    h2 = Math.imul(h2 ^ (c + i), 0x85ebca6b);
  }
  return `${raw.length}:${(h1 >>> 0).toString(36)}:${(h2 >>> 0).toString(36)}`;
}

function executorCatalogCacheKey(
  goalId: string,
  executorId: string,
  token: string | undefined,
  sessionId?: string,
): string {
  return `${getLoopxHostId() ?? ''}\0${tokenCacheScope(token)}\0${goalId}\0${executorId}\0${sessionId ?? ''}`;
}

function cloneCatalog(models: ManagedModelOption[] | null): ManagedModelOption[] | null {
  return models ? models.map(item => ({ ...item, efforts: [...item.efforts] })) : null;
}

function writeExecutorCatalogCache(key: string, models: ManagedModelOption[] | null): void {
  if (executorCatalogCache.has(key)) executorCatalogCache.delete(key);
  else if (executorCatalogCache.size >= EXECUTOR_CATALOG_CACHE_MAX) {
    const oldest = executorCatalogCache.keys().next().value;
    if (oldest !== undefined) executorCatalogCache.delete(oldest);
  }
  executorCatalogCache.set(key, { models: cloneCatalog(models), expiresAt: Date.now() + EXECUTOR_CATALOG_CACHE_TTL_MS });
}

/** Synchronously read a fresh cached executor catalog without triggering network discovery. */
export function peekExecutorModelCatalog(
  goalId: string,
  executorId: string,
  token: string | undefined,
  sessionId?: string,
): ManagedModelOption[] | null | undefined {
  if (!modelValue(executorId)) return undefined;
  const key = executorCatalogCacheKey(goalId, executorId, token, sessionId);
  const entry = executorCatalogCache.get(key);
  if (!entry) return undefined;
  if (Date.now() >= entry.expiresAt) {
    executorCatalogCache.delete(key);
    return undefined;
  }
  return cloneCatalog(entry.models);
}

export function invalidateExecutorModelCatalog(
  goalId: string,
  executorId: string,
  token: string | undefined,
  sessionId?: string,
): void {
  if (!modelValue(executorId)) return;
  executorCatalogCache.delete(executorCatalogCacheKey(goalId, executorId, token, sessionId));
}

export function clearExecutorModelCatalogCache(): void {
  executorCatalogCache.clear();
}

/**
 * Fetch model choices strictly for the session's current executor.
 * Never probes capabilities or lists other executors.
 */
export async function fetchExecutorModelCatalog(
  goalId: string,
  executorId: string,
  token: string,
  signal: AbortSignal,
  sessionId?: string,
  options?: { forceRefresh?: boolean },
): Promise<ManagedModelOption[] | null> {
  if (!modelValue(executorId)) throw new ManagedDirectoryChanged();
  const key = executorCatalogCacheKey(goalId, executorId, token, sessionId);
  if (!options?.forceRefresh) {
    const entry = executorCatalogCache.get(key);
    if (entry) {
      if (Date.now() < entry.expiresAt) {
        executorCatalogCache.delete(key);
        executorCatalogCache.set(key, entry);
        return cloneCatalog(entry.models);
      }
      executorCatalogCache.delete(key);
    }
  }
  const rows = await managedModelRows(goalId, executorId, token, signal, sessionId);
  signal.throwIfAborted();
  if (!rows) {
    writeExecutorCatalogCache(key, null);
    return null;
  }
  const models: ManagedModelOption[] = [];
  const seen = new Set<string>();
  for (const row of rows) {
    if (!object(row)) throw new ManagedDirectoryChanged();
    const id = row.value;
    const levels = row.reasoning_efforts;
    if (!modelValue(id) || seen.has(id) || (levels !== undefined && (!Array.isArray(levels) || !levels.every(modelValue)))) {
      throw new ManagedDirectoryChanged();
    }
    seen.add(id);
    models.push({
      id,
      label: modelValue(row.label) ? row.label : id,
      efforts: [...new Set<string>(levels ?? [])],
    });
  }
  writeExecutorCatalogCache(key, models);
  return cloneCatalog(models);
}

/**
 * Persist a same-executor model/effort choice for the session's next turn.
 * Validates readback so the UI never claims success for an unconfirmed write.
 */
export async function saveManagedModelSettings(
  row: OriginalConversation,
  choice: { model: string; effort?: string | null },
  token: string,
  signal: AbortSignal,
): Promise<OriginalConversation> {
  signal.throwIfAborted();
  if (!row.modelSettingsSupported || !modelValue(row.executorId) || !modelValue(choice.model)
    || !row.updatedAt || !row.updatedAt.trim()
    || (choice.effort != null && !modelValue(choice.effort))) {
    throw new ManagedDirectoryChanged();
  }
  const response = await fetch(loopxApiPath(`${base}/${encodeURIComponent(row.sessionId)}/model-settings`), {
    method: 'POST',
    signal,
    redirect: 'error',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      agent_model_id: choice.model,
      agent_reasoning_effort: choice.effort ?? null,
      expected_agent_id: row.executorId,
      if_session_updated_at: row.updatedAt,
    }),
  });
  if (!response.ok) throw new OriginalConversationReadError(response.status);
  const result: unknown = await response.json();
  signal.throwIfAborted();
  if (!object(result) || result.ok !== true
    || !matches(result.session, row.goalId, row.agentId, row.instance)
    || result.session.session_id !== row.sessionId
    || result.session.agent_id !== row.executorId
    || result.session.executor_endpoint_id !== row.executorId
    || result.session.requested_agent_model_id !== choice.model
    || (choice.effort != null && result.session.requested_agent_reasoning_effort !== choice.effort)) {
    throw new ManagedDirectoryChanged();
  }
  const parsed = parseOriginalRow(result.session, row.goalId, row.agentId, row.instance);
  if (row.unrestricted && result.session.managed_permission == null) {
    parsed.unrestricted = row.unrestricted;
  }
  if (row.requiredMode !== undefined && parsed.requiredMode === undefined) {
    parsed.requiredMode = row.requiredMode;
  }
  return parsed;
}

/** Discovery may open a temporary adapter. Only request it for an explicit picker action. */
async function managedModelRows(
  goalId: string, executorId: string, token: string | undefined, signal: AbortSignal, sessionId?: string,
): Promise<unknown[] | null> {
  const res = await fetch(loopxApiPath('/api/loopx/api/chat/agent-model-options'), {
    method: 'POST', signal,
    headers: { Authorization: `Bearer ${token ?? ''}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      goal_id: goalId,
      agent_id: executorId,
      ...(sessionId ? { session_id: sessionId } : {}),
    }),
  });
  const data: unknown = await res.json();
  if (!res.ok || !object(data) || data.ok !== true || data.schema_version !== 'loopx_chat_agent_model_options_v1'
    || data.agent_id !== executorId) throw new Error('Unverified model catalogue');
  if (data.supported === false) return null;
  if (data.supported !== true || !object(data.model) || !Array.isArray(data.model.options)) {
    throw new Error('Invalid model catalogue');
  }
  return data.model.options;
}

export async function fetchManagedModels(
  goalId: string, executorId: string, token: string | undefined, signal: AbortSignal,
): Promise<ManagedLaunchOption[] | null> {
  const rows = await managedModelRows(goalId, executorId, token, signal);
  if (!rows) return null;
  const choices = new Map<string, ManagedLaunchOption>();
  for (const option of rows) {
    if (!object(option) || !modelValue(option.value) || choices.has(option.value)) continue;
    choices.set(option.value, { value: option.value, label: modelValue(option.label) ? option.label : option.value });
  }
  if (!choices.size) throw new Error('Empty model catalogue');
  return [...choices.values()];
}

function validSubscriptionSlot(value: unknown): value is string {
  return typeof value === 'string' && value !== 'openai-api' && /^[a-z][a-z0-9-]{0,23}$/.test(value);
}

export async function fetchManagedSubscriptions(token: string | undefined, signal: AbortSignal) {
  const { slots } = await get('/api/loopx/api/chat/managed-subscriptions', token, signal);
  if (!Array.isArray(slots) || slots.length > 16 || !slots.every(validSubscriptionSlot)) {
    throw new ManagedSubscriptionError();
  }
  return [...new Set(slots)].map(value => ({ value, label: value }));
}

export class ManagedSubscriptionError extends Error {}
export class ManagedDirectoryChanged extends OriginalSessionUnavailableError {}
export class ManagedModelMismatchError extends OriginalSessionUnavailableError {}

/** Open or resume a Core `managed_runtime` session for a registered Goal employee. */
export async function startManagedSession(params: {
  goalId: string;
  managedAgentId: string;
  executorId?: string;
  modelId?: string;
  effort?: string;
  subscriptionSlot?: string;
  expectedInstance?: string | null;
  requireNew?: boolean;
  token?: string;
  signal: AbortSignal;
}): Promise<OriginalConversation> {
  let expectedInstance = params.expectedInstance;
  const body: Record<string, unknown> = {
    goal_id: params.goalId,
    managed_agent_id: params.managedAgentId,
    mode: 'resume_latest',
  };
  if (params.executorId && params.executorId.trim()) body.agent_id = params.executorId.trim();
  const slot = params.subscriptionSlot;
  const creating = params.requireNew || slot !== undefined;
  if (creating) {
    if (slot !== undefined && (!body.agent_id || !validSubscriptionSlot(slot))) throw new ManagedSubscriptionError();
    if (!body.agent_id) throw new OriginalSessionUnavailableError();
    // Empty lists already carry a lifetime. After registration we may need
    // to look it up. Pinned launches also recheck account availability.
    if (expectedInstance === undefined || slot !== undefined) {
      const endpoint = loopxApiPath(base);
      const [directory, options] = await Promise.all([
        readManagedDirectory(params.goalId, params.managedAgentId, params.token, params.signal),
        slot === undefined ? [] : fetchManagedSubscriptions(params.token, params.signal),
      ]);
      params.signal.throwIfAborted();
      if (endpoint !== loopxApiPath(base)) throw new OriginalSessionUnavailableError();
      if (expectedInstance !== undefined && expectedInstance !== directory.instance) throw new ManagedDirectoryChanged();
      if (directory.rows.length && params.requireNew) throw new ManagedDirectoryChanged();
      if (directory.rows.length || (slot !== undefined && !options.some(option => option.value === slot))) {
        throw new ManagedSubscriptionError();
      }
      expectedInstance = directory.instance;
    }
    // Core checks the whole member directory under lock, across executors.
    body.mode = 'new';
    if (slot !== undefined) body.subscription_slot = slot;
    body.if_no_managed_session = { goal_instance_id: expectedInstance, ...(slot === undefined ? { subscription_slot: null } : {}) };
  }
  if (params.modelId !== undefined) {
    if (!body.agent_id || !modelValue(params.modelId)) throw new ManagedModelMismatchError();
    body.agent_model_id = params.modelId;
  }
  if (params.effort !== undefined) {
    if (!params.modelId || !modelValue(params.effort)) throw new ManagedModelMismatchError();
    body.agent_reasoning_effort = params.effort;
  }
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
    if (params.requireNew && res.status === 409 && object(payload)
      && payload.error_code === 'managed_session_conflict') throw new ManagedDirectoryChanged();
    if (slot !== undefined && res.status === 409) throw new ManagedSubscriptionError();
    if (object(payload) && payload.error_code === 'model_auth_unavailable') throw new ManagedSubscriptionError();
    const message = object(payload) && typeof payload.error === 'string' && payload.error.trim()
      ? payload.error.trim()
      : 'Could not start managed session';
    throw new Error(message);
  }
  const session = payload.session;
  if ((payload.session_id != null && payload.session_id !== session.session_id)
    || (payload.goal_id != null && payload.goal_id !== params.goalId)
    || session.status === 'resume_failed') {
    throw new OriginalSessionUnavailableError('Unverified session');
  }
  const instance = session.goal_instance_id === null || typeof session.goal_instance_id === 'string'
    ? session.goal_instance_id
    : null;
  if (!matches(session, params.goalId, params.managedAgentId, instance)) {
    throw new OriginalSessionUnavailableError('Unverified managed session');
  }
  const opened = parseOriginalRow(session, params.goalId, params.managedAgentId, instance);
  if ((payload.agent_id != null && payload.agent_id !== opened.executorId)
    || (expectedInstance !== undefined && instance !== expectedInstance)
    || (params.executorId?.trim() && (opened.executorId !== params.executorId.trim()
      || (session.agent_id != null && session.agent_id !== opened.executorId)))) {
    throw new OriginalSessionUnavailableError('Unverified executor');
  }
  if (params.modelId !== undefined && (opened.modelId !== params.modelId
    || (payload.agent_model_id != null && payload.agent_model_id !== params.modelId)
    || (session.requested_agent_model_id != null && session.requested_agent_model_id !== params.modelId))) {
    throw new ManagedModelMismatchError();
  }
  if (params.effort !== undefined && (opened.effort !== params.effort
    || (payload.agent_reasoning_effort != null && payload.agent_reasoning_effort !== params.effort)
    || (session.requested_agent_reasoning_effort != null && session.requested_agent_reasoning_effort !== params.effort))) {
    throw new ManagedModelMismatchError();
  }
  if (slot !== undefined && (res.status !== 201 || payload.resumed !== false || opened.subscriptionSlot !== slot)) {
    throw new ManagedSubscriptionError();
  }
  if (creating && slot === undefined && (res.status !== 201 || payload.resumed !== false
    || session.subscription_slot != null)) {
    throw new ManagedDirectoryChanged();
  }
  return opened;
}

// Re-read only the new receiver. A later snapshot must never replace the creation timestamp.
export async function verifyManagedLaunch(
  created: OriginalConversation, unrestricted: boolean, token: string | undefined, signal: AbortSignal, activated = false,
): Promise<string> {
  return (await verifyManagedBinding(created, unrestricted, token, signal, activated)).updatedAt;
}

async function verifyManagedBinding(
  created: OriginalConversation, unrestricted: boolean, token: string | undefined, signal: AbortSignal, activated: boolean,
) {
  const { goalId, agentId, sessionId, updatedAt } = created;
  if (!updatedAt?.trim() || created.status !== 'ready' || created.activeTurnId) throw new ManagedDirectoryChanged();
  const endpoint = loopxApiPath(base);
  const { rows } = await readManagedDirectory(goalId, agentId, token, signal, undefined, sessionId);
  signal.throwIfAborted();
  const [current] = rows;
  if (endpoint !== loopxApiPath(base) || rows.length !== 1 || !current || current.sessionId !== sessionId
    || current.instance !== created.instance || current.executorId !== created.executorId
    || (activated
      ? !current.continueGoal || (current.status !== 'ready' && current.status !== 'busy')
      : current.continueGoal || current.updatedAt !== updatedAt || current.status !== 'ready' || current.activeTurnId)
    || current.modelId !== created.modelId || current.effort !== created.effort || current.subscriptionSlot !== created.subscriptionSlot
    || (unrestricted ? current.unrestricted?.confirmed !== true : !!current.unrestricted)) {
    throw new ManagedDirectoryChanged();
  }
  return { current, updatedAt };
}

/** Confirm the exact receiver even when the first write's reply was lost.
 * Never issue a second write or interpret another caller's success as our own. */
export async function enableManagedLaunch(
  session: OriginalConversation, unrestricted: boolean, token: string | undefined, signal: AbortSignal, stamp: string,
) {
  const endpoint = loopxApiPath(base);
  try {
    await configureManagedContinuation(session, token, signal, { continueGoal: true, initialStamp: stamp });
  } catch (error) {
    signal.throwIfAborted();
    if (error instanceof ManagedDirectoryChanged || endpoint !== loopxApiPath(base)) throw error;
    if (!(await inspectManagedTurn(session, token, signal))?.continueGoal) throw error;
  }
  signal.throwIfAborted();
  if (endpoint !== loopxApiPath(base)) throw new ManagedDirectoryChanged();
  try {
    await verifyManagedLaunch(session, unrestricted, token, signal, true);
  } catch {
    signal.throwIfAborted();
    throw new ManagedDirectoryChanged();
  }
}

function matchesContinuation(reply: Row, target: OriginalConversation): boolean {
  return reply.session_id === target.sessionId && reply.managed_agent_id === target.agentId
    && typeof reply.continue_goal === 'boolean';
}

async function nativeControl(target: OriginalConversation, token: string | undefined, signal: AbortSignal) {
  const path = `${base}/${encodeURIComponent(target.sessionId)}/native-turn?${new URLSearchParams({ agent_id: target.agentId })}`;
  const res = await get(path, token, signal);
  return matchesContinuation(res, target) && typeof res.available === 'boolean' ? res : null;
}

// A conflict alone cannot diagnose a missing checkout. Only offer the separate Core
// check for an unchanged, paused member. Core decides whether a checkout is needed.
export async function canPrepareHandoffTree(source: OriginalConversation, token: string, signal: AbortSignal) {
  if (!managedHandoffSource(source) || source.continueGoal || source.requiredMode !== 'workspace_write') return false;
  const control = await nativeControl(source, token, signal);
  signal.throwIfAborted();
  if (getLoopxHostId() || control?.available !== true || control.continue_goal !== false
    || control.can_prepare_continuation !== true || !Array.isArray(control.registered_agents)
    || !control.registered_agents.every(id => typeof id === 'string' && id.trim())
    || !control.registered_agents.includes(source.agentId) || new Set(control.registered_agents).size < 2) return false;
  const { current } = await verifyManagedBinding(source, false, token, signal, false);
  return !getLoopxHostId() && current.requiredMode === source.requiredMode;
}

export async function prepareHandoffTree(source: OriginalConversation, token: string, signal: AbortSignal) {
  if (!(await canPrepareHandoffTree(source, token, signal)) || getLoopxHostId()) throw new ManagedDirectoryChanged();
  signal.throwIfAborted();
  const response = await fetch(`${base}/${encodeURIComponent(source.sessionId)}/native-turn`, {
    method: 'POST', signal, redirect: 'error',
    headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ agent_id: source.agentId, prepare_continuation: true }),
  });
  if (!response.ok) throw new OriginalConversationReadError(response.status);
  const result: unknown = await response.json();
  if (!object(result) || result.ok !== true || result.session_id !== source.sessionId
    || result.managed_agent_id !== source.agentId || result.can_guard_launch !== true
    || !object(result.continuation) || !preparedContinuationState(result.continuation.state)
    || result.continuation.independent_worktree !== true
    || !(await canPrepareHandoffTree(source, token, signal))) throw new ManagedDirectoryChanged();
}

/** Inspect governed `loopx turn` availability and continuation settings for one Core session. */
export async function inspectManagedTurn(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
): Promise<ManagedTurnControlState | null> {
  const res = await nativeControl(target, token, signal);
  if (!res) return null;
  const replyRoutes = normalizeRouteList(res.reply_route, res.reply_routes);
  const observed = res.continuation;
  const timestamp = (v: unknown) => typeof v === 'number' && Number.isSafeInteger(v) && v > 0 && v < 8.64e15 ? v : null;
  const continuation = res.continue_goal === true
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
    available: res.available === true,
    reason: typeof res.reason === 'string' && res.reason.trim() ? res.reason.trim() : null,
    continueGoal: res.continue_goal === true,
    ...(res.can_prepare_continuation === true ? { canPrepare: true } : {}),
    ...(continuation ? { continuation } : {}),
    replyRoute: replyRoutes[0] ?? null,
    replyRoutes,
  };
}

export function canSendManagedInstruction(target: OriginalConversation | null | undefined): boolean {
  return Boolean(target?.executorId && knownPermission(target.requiredMode) && target.requiredMode !== 'read_only');
}

/** Plain input goes to the existing managed worker. Only explicit task actions select a Todo. */
export async function sendManagedInstruction(
  target: OriginalConversation, token: string | undefined, message: string, operationId: string,
  signal: AbortSignal, images: ChatImage[],
) {
  if (!target.executorId || !knownPermission(target.requiredMode) || target.requiredMode === 'read_only') throw new ManagedDirectoryChanged();
  const response = await fetch(loopxApiPath(`${base}/${encodeURIComponent(target.sessionId)}/native-turn`), {
    method: 'POST', signal,
    headers: { Authorization: `Bearer ${token ?? ''}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      agent_id: target.agentId, goal_instance_id: target.instance, operation_id: operationId, message,
      if_executor_id: target.executorId, if_permission_mode: target.requiredMode,
      ...(images.length ? { attachments: images.map((image, i) => ({ ...image, id: operationId + '-' + i })) } : {}),
    }),
  });
  const result: unknown = await response.json();
  if (!response.ok || !object(result) || result.ok !== true || result.session_id !== target.sessionId
      || result.client_turn_id !== 'managed.input.' + operationId || typeof result.turn_id !== 'string'
      || !result.turn_id || typeof result.status !== 'string') {
    throw new Error(object(result) && typeof result.error === 'string' ? result.error : t('loopx.original.sendError'));
  }
  return { turnId: result.turn_id, status: result.status, eventsPath: buildManagerTurnEventsPath(target.sessionId, result.turn_id) };
}

function verifyNativeTurn(
  turn: unknown, target: OriginalConversation, operationId: string, todoId: string | null,
): asserts turn is Row & { turn_id: string; status: string } {
  if (!object(turn) || turn.session_id !== target.sessionId || turn.origin !== 'native_loopx' || turn.loopx_execution !== true
    || turn.client_turn_id !== 'managed.' + operationId || typeof turn.turn_id !== 'string' || !turn.turn_id
    || typeof turn.status !== 'string' || !object(turn.loopx_request)) throw new Error('Invalid managed turn');
  const {actor, operation, todo_id} = turn.loopx_request;
  if (!object(actor) || actor.goal_id !== target.goalId || actor.session_id !== target.sessionId || actor.agent_id !== target.agentId
    || actor.goal_instance_id !== target.instance || operation !== 'native_turn' || todo_id !== todoId) throw new Error('Managed identity mismatch');
}

/** Submit one governed `loopx turn` on a managed Core session. */
export async function runManagedTurn(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
  operationId: string,
  initialStamp?: string,
): Promise<{ turnId: string; status: string; eventsPath: string }> {
  if (initialStamp !== undefined && (!initialStamp.trim() || initialStamp !== target.updatedAt)) {
    throw new ManagedDirectoryChanged();
  }
  const path = `${base}/${encodeURIComponent(target.sessionId)}/native-turn`;
  const endpoint = loopxApiPath(path);
  const post = () => fetch(endpoint, {
    method: 'POST',
    signal,
    headers: {
      Authorization: `Bearer ${token ?? ''}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      agent_id: target.agentId, operation_id: operationId, if_session_updated_at: initialStamp,
    }),
  });
  let res: Response | undefined;
  let payload: unknown;
  try {
    res = await post();
    payload = await res.json();
  } catch (error) {
    // A lost first receipt may hide a committed turn. Reconcile only the original
    // operation on this host. Never repeat the POST without its precondition.
    signal.throwIfAborted();
    if (initialStamp === undefined || endpoint !== loopxApiPath(path) || (res && !res.ok)) throw error;
    const query = new URLSearchParams({ agent_id: target.agentId, operation_id: operationId });
    const observed = await get(path + '?' + query, token, signal);
    if (endpoint !== loopxApiPath(path) || observed.managed_agent_id !== target.agentId
      || !Array.isArray(observed.registered_agents) || !observed.registered_agents.includes(target.agentId)) {
      throw new ManagedDirectoryChanged();
    }
    res = undefined;
    payload = observed;
  }
  if ((res && !res.ok) || !object(payload) || payload.ok !== true || !object(payload.turn)) {
    if (res?.status === 409 && object(payload) && payload.error_code === 'managed_turn_unavailable') {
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
  if (initialStamp !== undefined) {
    if (payload.session_id !== target.sessionId || (res && typeof payload.created !== 'boolean')) {
      throw new ManagedDirectoryChanged();
    }
    verifyNativeTurn(turn, target, operationId, null);
  }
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
  opts: {
    continueGoal: boolean;
    replyRoute?: string | null;
    replyRoutes?: string[];
    initialStamp?: string;
    ownerWake?: boolean;
  },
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
  if (opts.ownerWake && opts.continueGoal) {
    primaryBody.owner_wake = true;
  }
  if (opts.initialStamp !== undefined) {
    if (!opts.continueGoal || !opts.initialStamp.trim() || opts.initialStamp !== target.updatedAt || routes.length) {
      throw new ManagedDirectoryChanged();
    }
    primaryBody.if_session_updated_at = opts.initialStamp;
  }
  if (opts.continueGoal && routes.length > 1) {
    primaryBody.reply_routes = routes;
  } else if (opts.continueGoal && routes.length === 1) {
    primaryBody.reply_route = routes[0];
  }

  let res = await post(primaryBody);
  // Gracefully fall back for older Core servers that reject owner_wake or plural reply_routes.
  if (res.status === 409 && opts.continueGoal && (opts.ownerWake || routes.length > 1)) {
    const fallbackBody: Record<string, unknown> = {
      agent_id: target.agentId,
      continue_goal: true,
    };
    if (routes.length > 0) fallbackBody.reply_route = routes[0];
    res = await post(fallbackBody);
  }
  const payload: unknown = await res.json().catch(() => null);
  // Preserve an explicit refusal even if the body was truncated. Only an
  // ambiguous transport failure can be reconciled from live session state.
  if (!res.ok || !object(payload) || payload.ok !== true || !matchesContinuation(payload, target)
    || payload.continue_goal !== opts.continueGoal) {
    if (opts.initialStamp !== undefined && res.status < 500 && (!res.ok || payload !== null)) {
      throw new ManagedDirectoryChanged();
    }
    if (!res.ok && object(payload) && payload.ok !== true && typeof payload.error === 'string' && payload.error.trim()) {
      throw new Error(payload.error.trim());
    }
    throw new Error();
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

/** Thin owner_wake trigger: clear backoff hints and schedule one Core-governed continuation wake. */
export async function wakeManagedSession(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
): Promise<{ ok: true; sessionId: string; agentId: string; ownerWake: true }> {
  const path = `${base}/${encodeURIComponent(target.sessionId)}/native-turn`;
  const endpoint = loopxApiPath(path);
  const res = await fetch(endpoint, {
    method: 'POST',
    signal,
    headers: {
      Authorization: `Bearer ${token ?? ''}`,
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      agent_id: target.agentId,
      owner_wake: true,
    }),
  });
  const payload: unknown = await res.json().catch(() => null);
  if (!res.ok || !object(payload) || payload.ok !== true || payload.owner_wake !== true
    || payload.session_id !== target.sessionId || payload.managed_agent_id !== target.agentId) {
    if (!res.ok && object(payload) && typeof payload.error === 'string' && payload.error.trim()) {
      throw new Error(payload.error.trim());
    }
    throw new Error('Managed owner_wake trigger failed');
  }
  return {
    ok: true,
    sessionId: target.sessionId,
    agentId: target.agentId,
    ownerWake: true,
  };
}

export interface OriginalQueuedTurnMutationReceipt {
  action: string | null;
  operationId: string | null;
  inputRevision: number | null;
  status: string | null;
}

export interface OriginalQueuedTurn {
  turnId: string;
  createdAt: string | null;
  origin: string | null;
  preview: string;
  characterCount: number;
  attachmentCount: number;
  steering: unknown;
  inputRevision: number;
  inputMutationAllowed: boolean;
  mutation: OriginalQueuedTurnMutationReceipt | null;
}

function nonNegativeInteger(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : fallback;
}

function parseQueuedMutation(value: unknown): OriginalQueuedTurnMutationReceipt | null {
  if (!object(value)) return null;
  return {
    action: typeof value.action === 'string' ? value.action : null,
    operationId: typeof value.operation_id === 'string' ? value.operation_id : null,
    inputRevision: typeof value.input_revision === 'number'
      ? nonNegativeInteger(value.input_revision) : null,
    status: typeof value.status === 'string' ? value.status : null,
  };
}

/** Parse one row from Core's persisted `GET .../queue` projection. */
export function parseOriginalQueuedTurn(value: unknown): OriginalQueuedTurn {
  if (!object(value) || typeof value.turn_id !== 'string' || !value.turn_id.trim()) {
    throw new Error('Invalid queued turn');
  }
  return {
    turnId: value.turn_id.trim(),
    createdAt: typeof value.created_at === 'string' ? value.created_at : null,
    origin: typeof value.origin === 'string' ? value.origin : null,
    preview: typeof value.preview === 'string' ? value.preview : '',
    characterCount: nonNegativeInteger(value.character_count),
    attachmentCount: nonNegativeInteger(value.attachment_count),
    steering: value.steering ?? null,
    inputRevision: nonNegativeInteger(value.input_revision),
    inputMutationAllowed: value.input_mutation_allowed === true && nonNegativeInteger(value.input_revision, -1) >= 0,
    mutation: parseQueuedMutation(value.mutation),
  };
}

/** Read the durable FIFO queue. Older Cores without this endpoint answer 404. */
export async function readOriginalQueue(
  target: OriginalConversation,
  token: string | undefined,
  signal: AbortSignal,
) {
  const result = await get(`${base}/${encodeURIComponent(target.sessionId)}/queue`, token, signal);
  if (result.session_id !== target.sessionId) {
    throw new Error('Queued turn session identity mismatch');
  }
  if (!Array.isArray(result.turns)) throw new Error('Invalid queued turn list');
  const turns = result.turns.map(parseOriginalQueuedTurn);
  const activeTurnId = typeof result.active_turn_id === 'string' && result.active_turn_id.trim()
    ? result.active_turn_id.trim() : null;
  return { activeTurnId, turns };
}

/** An edit starts from the complete, revision-matched input, never its queue preview. */
export async function readOriginalQueuedInput(
  target: OriginalConversation, turn: OriginalQueuedTurn, token: string | undefined, signal: AbortSignal,
): Promise<string> {
  const snapshot = await readOriginalHistory(target, token, signal, undefined, undefined,
    { limit: 200, turnId: turn.turnId });
  signal.throwIfAborted();
  const input = snapshot?.queuedInput;
  if (!turn.inputMutationAllowed || !input || input.revision !== turn.inputRevision
    || Array.from(input.text).length !== turn.characterCount) {
    throw new Error('Queued input changed or is unavailable');
  }
  return input.text;
}

export class OriginalQueueMutationError extends Error {
  constructor(message: string, readonly status: number, readonly errorCode: string | null = null) {
    super(message);
    this.name = 'OriginalQueueMutationError';
  }
}

async function postQueueAction(
  target: OriginalConversation,
  token: string | undefined,
  path: string,
  body: Record<string, unknown>,
  signal: AbortSignal,
): Promise<Row> {
  const res = await fetch(loopxApiPath(path), {
    method: 'POST',
    signal,
    headers: { Authorization: `Bearer ${token ?? ''}`, 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const payload: unknown = await res.json().catch(() => null);
  if (!res.ok || !object(payload) || payload.ok !== true) {
    const code = object(payload) && typeof payload.error_code === 'string' && payload.error_code.trim()
      ? payload.error_code.trim() : null;
    const message = object(payload) && typeof payload.error === 'string' && payload.error.trim()
      ? payload.error.trim() : 'Could not update queued message';
    throw new OriginalQueueMutationError(message, res.status, code);
  }
  if (payload.session_id !== target.sessionId) {
    throw new Error('Queued turn session identity mismatch');
  }
  return payload;
}

export interface OriginalQueuedInputMutation {
  operationId: string;
  expectedRevision: number;
  action: 'edit' | 'cancel';
  /** Required for edit. Never sent for cancel. */
  message?: string;
}

/** Edit or cancel one persisted queued input under its optimistic concurrency revision. */
export async function mutateOriginalQueuedTurn(
  target: OriginalConversation,
  token: string | undefined,
  turnId: string,
  mutation: OriginalQueuedInputMutation,
  signal: AbortSignal,
) {
  if (!mutation.operationId.trim() || !Number.isSafeInteger(mutation.expectedRevision)
    || mutation.expectedRevision < 0
    || (mutation.action === 'edit' && !(mutation.message ?? '').trim())
    || (mutation.action === 'cancel' && mutation.message !== undefined)) {
    throw new Error('Invalid queued input mutation');
  }
  const path = `${base}/${encodeURIComponent(target.sessionId)}/queue/${encodeURIComponent(turnId)}/input`;
  const body: Record<string, unknown> = {
    operation_id: mutation.operationId,
    expected_revision: mutation.expectedRevision,
    action: mutation.action,
  };
  // Core rejects a cancel request that contains a `message` key, even when empty.
  if (mutation.action === 'edit') body.message = mutation.message;
  const payload = await postQueueAction(target, token, path, body, signal);
  if (payload.queued_turn_id !== turnId || payload.operation_id !== mutation.operationId
    || payload.action !== mutation.action || payload.status !== 'applied'
    || payload.input_revision !== mutation.expectedRevision + 1) {
    throw new Error('Unconfirmed queue mutation receipt');
  }
  return { inputRevision: mutation.expectedRevision + 1 };
}

export interface OriginalQueuedSteerResult {
  queuedTurnId: string;
  targetTurnId: string;
  clientIngressId: string;
  status: string;
  messageId?: string;
}

/** Promote a queued row into the exact active turn without removing it from Core's durable FIFO first. */
export async function steerOriginalQueuedTurn(
  target: OriginalConversation,
  token: string | undefined,
  queuedTurnId: string,
  request: { targetTurnId: string; clientIngressId: string },
  signal: AbortSignal,
): Promise<OriginalQueuedSteerResult> {
  const path = `${base}/${encodeURIComponent(target.sessionId)}/queue/${encodeURIComponent(queuedTurnId)}/steer`;
  const payload = await postQueueAction(target, token, path, {
    target_turn_id: request.targetTurnId,
    client_ingress_id: request.clientIngressId,
  }, signal);
  if (payload.queued_turn_id !== queuedTurnId || payload.turn_id !== request.targetTurnId
    || payload.client_ingress_id !== request.clientIngressId || payload.status !== 'delivered') {
    throw new Error('Unconfirmed queue steering receipt');
  }
  return {
    queuedTurnId,
    targetTurnId: request.targetTurnId,
    clientIngressId: request.clientIngressId,
    status: payload.status,
    ...(typeof payload.message_id === 'string' && payload.message_id ? { messageId: payload.message_id } : {}),
  };
}

export class OriginalSteerRefused extends Error {}

/** Steer an active Core turn in place via `POST /api/chat/sessions/:sid/turns/:tid/steer`. */
export async function steerOriginalTurn(
  target: Pick<OriginalConversation, 'sessionId'>,
  token: string | undefined,
  turnId: string,
  message: string,
  clientIngressId: string,
  signal: AbortSignal,
  attachments?: ChatImage[],
): Promise<{ turnId: string; status: string; created: boolean; clientIngressId: string; messageId?: string }> {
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
  return {
    turnId,
    status: payload.status,
    created: payload.created !== false,
    clientIngressId,
    ...(typeof payload.message_id === 'string' && payload.message_id ? { messageId: payload.message_id } : {}),
  };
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
  verifyNativeTurn(turn, target, attempt.operation, attempt.todo);
  const native = object(turn.response) && turn.response.native_loopx;
  const validation = object(native) && object(native.validation) && native.validation;
  const lineage = object(native) && object(native.receipt) && native.receipt.lineage;
  const validated = turn.status === 'completed' && object(native) && native.status === 'committed'
    && object(lineage) && lineage.goal_id === target.goalId && lineage.agent_id === target.agentId && lineage.todo_id === attempt.todo
    && validation && validation.status === 'passed' && validation.ok === true;
  return { turnId: turn.turn_id, status: turn.status, validated: Boolean(validated) };
}
