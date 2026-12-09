/**
 * Native Feishu/Lark Bridge client over LoopX Core's loopback HTTP APIs:
 * - `/api/loopx/api/chat/lark/private-conversations` (project & steward bridge connections)
 * - `/api/loopx/api/chat/lark/connections` (Goal group/topic connections)
 * - `/api/loopx/api/chat/lark/apps?verify=false`, `/api/loopx/api/chat/projects`, `/api/loopx/api/chat/capabilities`
 *
 * Every mutation (`connect`, `disconnect`, `selectAppSteward`) confirms the outcome via readback
 * and never retries a failed write automatically.
 */
import { localeTag } from '../i18n';
import { loopxApiPath } from './host-url';

export type LarkListenerStatus =
  | 'listening'
  | 'starting'
  | 'retrying'
  | 'stopped'
  | 'standby'
  | 'inactive'
  | 'unknown';

export interface LarkManagedStewardHealth {
  available: boolean;
  prepared: boolean;
  schedulingEnabled: boolean;
  goalActive: boolean;
  goalId: string | null;
  agentId: string | null;
  errorCode: string | null;
  monitor: {
    todoId: string;
    status: string;
    cadenceMinutes: number | null;
    nextDueAt: string | null;
    lastCheckedAt: string | null;
  } | null;
  report: {
    configured: boolean;
    enabled: boolean;
    scheduleText: string | null;
    nextDueAt: string | null;
    lastAttemptStatus: string | null;
  } | null;
}

export interface LarkBridgeConnection {
  bindingId: string;
  appRef: string;
  contextKind: 'project' | 'steward' | string;
  projectRef: string;
  projectTitle: string;
  contextAvailable: boolean;
  executorEndpointId: string;
  grant: string;
  audience: string;
  groupCount: number;
  goalCount: number;
  goalScope: string | null;
  listenerStatus: LarkListenerStatus;
  pendingCount: number;
  recoveryCount: number;
  ownerAttentionEnabled: boolean | null;
  managedSteward: LarkManagedStewardHealth | null;
}

export interface LarkStopRecovery {
  bindingId: string;
  projectRef: string;
  projectTitle: string;
  sessionId: string | null;
  reason: string | null;
}

export interface GoalTopicConnection {
  connectionId: string;
  appRef: string;
  appLabel: string;
  chatName: string;
  enabled: boolean;
  goalId: string;
  goalTitle: string;
  agentId: string | null;
  conversationKind: 'goal' | 'manager' | string;
  sessionBound: boolean;
  ingressMode: string;
  replyMode: string;
  topicName: string;
  topicSetupRequired: boolean;
  replyReady: boolean;
  healthErrorCode: string | null;
  listenerStatus: LarkListenerStatus;
  listenerErrorCode: string | null;
  eventCount: number;
  repliedCount: number;
  readGoalScope: string | null;
}

export interface LarkBridgeSnapshot {
  revision: number;
  appStewardBindingId: string | null;
  connections: LarkBridgeConnection[];
  stopRecoveries: LarkStopRecovery[];
  goalConnections: GoalTopicConnection[];
  goalConnectionsError: { code: string; message: string } | null;
}

export interface LarkAppOption {
  appRef: string;
  label: string;
  brand: string;
  active: boolean;
  ready: boolean;
  healthErrorCode: string | null;
}

export interface LarkProjectOption {
  projectRef: string;
  title: string;
  grant: string;
}

export interface LarkExecutorOption {
  agentId: string;
  displayName: string;
  available: boolean;
  reason: string | null;
}

export interface LarkBridgeOptions {
  apps: LarkAppOption[];
  appsError: { code: string; message: string } | null;
  projects: LarkProjectOption[];
  executors: LarkExecutorOption[];
  larkCliAvailable: boolean;
  larkCliErrorCode: string | null;
}

export class LarkBridgeError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly maybeApplied = false,
  ) {
    super(message);
  }
}

type Raw = Record<string, unknown>;
const rec = (v: unknown): Raw => (typeof v === 'object' && v !== null && !Array.isArray(v) ? (v as Raw) : {});
const str = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v.trim() : null);
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const int = (v: unknown): number => (typeof v === 'number' && Number.isInteger(v) ? v : 0);

const LISTENER_STATES = new Set<LarkListenerStatus>([
  'listening',
  'starting',
  'retrying',
  'stopped',
  'standby',
  'inactive',
  'unknown',
]);

export function normalizeListenerStatus(value: unknown): LarkListenerStatus {
  const s = str(value);
  return s && LISTENER_STATES.has(s as LarkListenerStatus) ? (s as LarkListenerStatus) : 'unknown';
}

/** True only when Core observes an active `listening` connection. */
export function isBridgeListenerLive(status: LarkListenerStatus): boolean {
  return status === 'listening';
}

function parseManagedSteward(raw: unknown): LarkManagedStewardHealth | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const r = raw as Raw;
  const monRaw = rec(r.monitor);
  const monitor = str(monRaw.todo_id)
    ? {
        todoId: str(monRaw.todo_id)!,
        status: str(monRaw.status) ?? 'unknown',
        cadenceMinutes: num(monRaw.cadence_minutes),
        nextDueAt: str(monRaw.next_due_at),
        lastCheckedAt: str(monRaw.last_checked_at),
      }
    : null;
  const repRaw = rec(r.report);
  const report = Object.keys(repRaw).length > 0
    ? {
        configured: repRaw.configured === true,
        enabled: repRaw.enabled === true,
        scheduleText: str(repRaw.schedule_text) ?? str(repRaw.cadence),
        nextDueAt: str(repRaw.next_due_at),
        lastAttemptStatus: str(repRaw.last_attempt_status),
      }
    : null;
  return {
    available: r.available === true,
    prepared: r.prepared === true,
    schedulingEnabled: r.scheduling_enabled === true,
    goalActive: r.goal_active === true,
    goalId: str(r.goal_id),
    agentId: str(r.agent_id),
    errorCode: str(r.error_code),
    monitor,
    report,
  };
}

export function parsePrivateConnections(payload: unknown): {
  revision: number;
  appStewardBindingId: string | null;
  connections: LarkBridgeConnection[];
  stopRecoveries: LarkStopRecovery[];
} {
  if (typeof payload !== 'object' || payload === null || Array.isArray(payload)) {
    throw new LarkBridgeError(
      502,
      'bridge_invalid_readback',
      'Core returned an invalid Lark Bridge settings response; refresh before retrying.',
    );
  }
  const p = payload as Raw;
  if (typeof p.revision !== 'number' || !Number.isInteger(p.revision) || p.revision < 0 || !Array.isArray(p.connections)) {
    throw new LarkBridgeError(
      502,
      'bridge_invalid_readback',
      'Core returned an incomplete Lark Bridge settings response; refresh before retrying.',
    );
  }
  const revision = p.revision;
  const appStewardBindingId = str(p.app_steward_binding_id);
  const rawList = p.connections;
  const connections: LarkBridgeConnection[] = rawList.flatMap((entry) => {
    const r = rec(entry);
    const bindingId = str(r.binding_id);
    const appRef = str(r.app_ref);
    const projectRef = str(r.project_ref);
    if (!bindingId || !appRef || !projectRef) return [];
    const ownerAttn = rec(r.owner_attention);
    return [{
      bindingId,
      appRef,
      contextKind: str(r.context_kind) ?? 'project',
      projectRef,
      projectTitle: str(r.project_title) ?? projectRef,
      contextAvailable: r.context_available !== false,
      executorEndpointId: str(r.executor_endpoint_id) ?? 'unknown',
      grant: str(r.grant) ?? 'workspace_read',
      audience: str(r.audience) ?? 'owner',
      groupCount: int(r.group_count),
      goalCount: int(r.goal_count),
      goalScope: str(r.goal_scope),
      listenerStatus: normalizeListenerStatus(r.listener_status),
      pendingCount: int(r.pending_count),
      recoveryCount: int(r.recovery_count),
      ownerAttentionEnabled: typeof ownerAttn.enabled === 'boolean' ? ownerAttn.enabled : null,
      managedSteward: parseManagedSteward(r.managed_steward),
    }];
  });
  const rawRecoveries = Array.isArray(p.stop_recoveries) ? p.stop_recoveries : [];
  const stopRecoveries: LarkStopRecovery[] = rawRecoveries.flatMap((entry) => {
    const r = rec(entry);
    const bindingId = str(r.binding_id);
    const projectRef = str(r.project_ref);
    if (!bindingId || !projectRef) return [];
    return [{
      bindingId,
      projectRef,
      projectTitle: str(r.project_title) ?? projectRef,
      sessionId: str(r.session_id),
      reason: str(r.reason),
    }];
  });
  return { revision, appStewardBindingId, connections, stopRecoveries };
}

export function parseGoalTopicConnections(payload: unknown): GoalTopicConnection[] {
  const p = rec(payload);
  const rawList = Array.isArray(p.connections) ? p.connections : [];
  return rawList.flatMap((entry) => {
    const r = rec(entry);
    const connectionId = str(r.connection_id);
    const goalId = str(r.goal_id);
    if (!connectionId || !goalId) return [];
    return [{
      connectionId,
      appRef: str(r.app_ref) ?? 'default',
      appLabel: str(r.app_label) ?? str(r.app_ref) ?? 'Lark',
      chatName: str(r.chat_name) ?? str(r.target_ref) ?? connectionId,
      enabled: r.enabled === true,
      goalId,
      goalTitle: str(r.goal_title) ?? goalId,
      agentId: str(r.agent_id),
      conversationKind: str(r.conversation_kind) ?? 'goal',
      sessionBound: r.session_bound === true,
      ingressMode: str(r.ingress_mode) ?? 'direct_session',
      replyMode: str(r.reply_mode) ?? 'topic_reply',
      topicName: str(r.topic_name) ?? str(r.goal_title) ?? goalId,
      topicSetupRequired: r.topic_setup_required === true,
      replyReady: r.reply_ready === true,
      healthErrorCode: str(r.health_error_code),
      listenerStatus: normalizeListenerStatus(r.listener_status),
      listenerErrorCode: str(r.listener_error_code),
      eventCount: int(r.event_count),
      repliedCount: int(r.replied_count),
      readGoalScope: str(r.read_goal_scope),
    }];
  });
}

async function callBridge<T>(
  token: string | undefined,
  corePath: string,
  init: RequestInit = {},
): Promise<T> {
  const headers: Record<string, string> = {
    'Accept-Language': localeTag(),
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (init.body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(loopxApiPath(`/api/loopx${corePath}`), {
    ...init,
    headers: { ...headers, ...(init.headers as Record<string, string> | undefined) },
  });
  if (!res.ok) {
    const json = rec(await res.json().catch(() => ({})));
    const code = str(json.error_code) ?? str(json.error) ?? `http_${res.status}`;
    const message = str(json.message) ?? str(json.error) ?? `HTTP ${res.status}`;
    throw new LarkBridgeError(res.status, code, message);
  }
  let parsed: unknown;
  try {
    parsed = await res.json();
  } catch {
    throw new LarkBridgeError(
      502,
      'bridge_invalid_response',
      'Core returned an invalid or truncated JSON response; refresh before retrying.',
    );
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    throw new LarkBridgeError(
      502,
      'bridge_invalid_response',
      'Core returned an unexpected JSON payload; refresh before retrying.',
    );
  }
  return parsed as T;
}

const PRIVATE_CONVERSATIONS_PATH = '/api/chat/lark/private-conversations';
const GOAL_CONNECTIONS_PATH = '/api/chat/lark/connections';

export async function fetchLarkBridgeSnapshot(
  token: string | undefined,
  signal?: AbortSignal,
): Promise<LarkBridgeSnapshot> {
  const [privResult, goalResult] = await Promise.allSettled([
    callBridge<unknown>(token, PRIVATE_CONVERSATIONS_PATH, { signal }),
    callBridge<unknown>(token, GOAL_CONNECTIONS_PATH, { signal }),
  ]);

  if (privResult.status === 'rejected') {
    throw privResult.reason;
  }

  const priv = parsePrivateConnections(privResult.value);
  if (goalResult.status === 'fulfilled') {
    return {
      ...priv,
      goalConnections: parseGoalTopicConnections(goalResult.value),
      goalConnectionsError: null,
    };
  }

  const err = goalResult.reason;
  const code = err instanceof LarkBridgeError ? err.code : 'goal_connections_unavailable';
  const message = err instanceof Error ? err.message : String(err);
  return {
    ...priv,
    goalConnections: [],
    goalConnectionsError: { code, message },
  };
}

export async function fetchLarkBridgeOptions(
  token: string | undefined,
  signal?: AbortSignal,
): Promise<LarkBridgeOptions> {
  const [appsRes, projectsRes, capsRes] = await Promise.allSettled([
    callBridge<unknown>(token, '/api/chat/lark/apps?verify=false', { signal }),
    callBridge<unknown>(token, '/api/chat/projects', { signal }),
    callBridge<unknown>(token, '/api/chat/capabilities', { signal }),
  ]);

  if (projectsRes.status === 'rejected') throw projectsRes.reason;
  if (capsRes.status === 'rejected') throw capsRes.reason;

  const projectsRaw = Array.isArray(rec(projectsRes.value).projects) ? (rec(projectsRes.value).projects as unknown[]) : [];
  const projects: LarkProjectOption[] = projectsRaw.flatMap((entry) => {
    const r = rec(entry);
    const projectRef = str(r.project_ref);
    if (!projectRef) return [];
    return [{
      projectRef,
      title: str(r.title) ?? projectRef,
      grant: str(r.grant) ?? 'workspace_read',
    }];
  });

  const caps = rec(capsRes.value);
  const adaptersRaw = Array.isArray(caps.adapters) ? (caps.adapters as unknown[]) : [];
  const executors: LarkExecutorOption[] = adaptersRaw.flatMap((entry) => {
    const r = rec(entry);
    const agentId = str(r.agent_id);
    if (!agentId) return [];
    return [{
      agentId,
      displayName: str(r.display_name) ?? agentId,
      available: r.available === true,
      reason: str(r.reason),
    }];
  });
  const cliInfo = rec(caps.lark_cli);
  const larkCliAvailable = cliInfo.available !== false;
  const larkCliErrorCode = str(cliInfo.error_code);

  let apps: LarkAppOption[] = [];
  let appsError: { code: string; message: string } | null = null;
  if (appsRes.status === 'fulfilled') {
    const rawApps = Array.isArray(rec(appsRes.value).apps) ? (rec(appsRes.value).apps as unknown[]) : [];
    apps = rawApps.flatMap((entry) => {
      const r = rec(entry);
      const appRef = str(r.app_ref);
      if (!appRef) return [];
      return [{
        appRef,
        label: str(r.label) ?? appRef,
        brand: str(r.brand) ?? 'lark',
        active: r.active === true,
        ready: r.ready === true,
        healthErrorCode: str(r.health_error_code),
      }];
    });
  } else {
    const err = appsRes.reason;
    appsError = {
      code: err instanceof LarkBridgeError ? err.code : 'lark_apps_unavailable',
      message: err instanceof Error ? err.message : String(err),
    };
  }

  return {
    apps,
    appsError,
    projects,
    executors,
    larkCliAvailable,
    larkCliErrorCode,
  };
}

export interface ConnectLarkBridgeInput {
  appRef: string;
  projectRef: string;
  executorEndpointId: string;
  projectGrant: 'workspace_read' | 'workspace_write';
}

export async function connectLarkBridge(
  token: string | undefined,
  input: ConnectLarkBridgeInput,
): Promise<LarkBridgeSnapshot> {
  try {
    await callBridge(token, `${PRIVATE_CONVERSATIONS_PATH}?response=minimal`, {
      method: 'POST',
      body: JSON.stringify({
        app_ref: input.appRef,
        project_ref: input.projectRef,
        executor_endpoint_id: input.executorEndpointId,
        context_kind: 'project',
        project_grant: input.projectGrant,
      }),
    });
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'bridge_connect_failed';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, status >= 500);
  }
  let after: LarkBridgeSnapshot;
  try {
    after = await fetchLarkBridgeSnapshot(token);
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'bridge_readback_failed';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, true);
  }
  const confirmed = after.connections.some(
    (row) =>
      row.appRef === input.appRef &&
      row.projectRef === input.projectRef &&
      row.executorEndpointId === input.executorEndpointId &&
      row.contextKind === 'project' &&
      row.audience === 'owner' &&
      row.grant === input.projectGrant,
  );
  if (!confirmed) {
    throw new LarkBridgeError(
      409,
      'bridge_readback_unconfirmed',
      'Connection change could not be confirmed in Core settings; refresh before retrying.',
      true,
    );
  }
  return after;
}

export async function disconnectLarkBridge(
  token: string | undefined,
  bindingId: string,
  revision: number,
): Promise<LarkBridgeSnapshot> {
  try {
    await callBridge(token, `${PRIVATE_CONVERSATIONS_PATH}?response=minimal`, {
      method: 'DELETE',
      body: JSON.stringify({ binding_id: bindingId, revision }),
    });
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'bridge_disconnect_failed';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, status >= 500);
  }
  let after: LarkBridgeSnapshot;
  try {
    after = await fetchLarkBridgeSnapshot(token);
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'bridge_disconnect_readback_failed';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, true);
  }
  if (after.connections.some((row) => row.bindingId === bindingId)) {
    throw new LarkBridgeError(
      409,
      'bridge_disconnect_unconfirmed',
      'Disconnect could not be confirmed in Core settings; refresh before retrying.',
      true,
    );
  }
  return after;
}

export async function selectAppSteward(
  token: string | undefined,
  bindingId: string | null,
  revision: number,
): Promise<void> {
  await callBridge(token, '/api/chat/app-steward', {
    method: 'POST',
    body: JSON.stringify({ binding_id: bindingId, revision }),
  });
}

/**
 * Resolve the active App Steward's bound monitoring Goal ID from a Lark bridge snapshot.
 * Shared by both StewardStatusDock (via App.tsx) and StewardOverview so both surfaces always
 * target the exact same bound Steward Goal when multiple active steward-agent-* Goals exist.
 */
export function resolveBoundStewardGoalId(snap: LarkBridgeSnapshot | null): string | null {
  if (!snap) return null;
  const stewardConn =
    snap.connections.find((c) => c.bindingId === snap.appStewardBindingId) ??
    snap.connections.find((c) => c.contextKind === 'steward') ??
    null;
  const goalId = stewardConn?.managedSteward?.goalId;
  return typeof goalId === 'string' && goalId.trim() ? goalId.trim() : null;
}
