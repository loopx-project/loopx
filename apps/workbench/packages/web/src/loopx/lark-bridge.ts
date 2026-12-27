/**
 * Native Feishu/Lark Bridge client over LoopX Core's loopback HTTP APIs:
 * - `/api/loopx/api/chat/lark/private-conversations` (project & steward bridge connections)
 * - `/api/loopx/api/chat/lark/private-conversations/owner-notifications` (steward auto notifications)
 * - `/api/loopx/api/chat/lark/private-conversations/managed-steward/monitor` (steward periodic monitor)
 * - `/api/loopx/api/chat/lark/private-conversations/managed-steward/report` (steward periodic report)
 * - `/api/loopx/api/chat/lark/connections` (Goal group/topic connections)
 * - `/api/loopx/api/chat/lark/apps?verify=false`, `/api/loopx/api/chat/projects`, `/api/loopx/api/chat/capabilities`
 *
 * Every mutation confirms the outcome via Core readback and never retries a failed write automatically.
 */
import { localeTag, t } from '../i18n';
import { loopxApiPath } from './host-url';

export type LarkListenerStatus =
  | 'listening'
  | 'starting'
  | 'retrying'
  | 'stopped'
  | 'standby'
  | 'inactive'
  | 'unknown';

export interface LarkOwnerAttentionSourceCoverage {
  goalCount: number;
  readGoalCount: number;
  unavailableGoalCount: number;
}

export interface LarkOwnerAttentionSourceFailure {
  goalId: string;
  errorCode: string;
}

export interface LarkOwnerAttentionHealth {
  available: boolean;
  enabled: boolean;
  revision: number;
  lastCheckedAt: number | null;
  errorCode: string | null;
  pendingCount: number;
  unconfirmedCount: number;
  failedCount: number;
  sourceCoverage: LarkOwnerAttentionSourceCoverage | null;
  sourceFailures: LarkOwnerAttentionSourceFailure[];
}

export interface LarkStewardReportHealth {
  available: boolean;
  configured: boolean;
  enabled: boolean;
  schedule: Record<string, unknown> | null;
  scheduleText: string | null;
  nextDueAt: string | null;
  retainedWindowDueAt: string | null;
  generationId: string | null;
  deliveryStatus: string | null;
  executionFailed: boolean;
  publicationVerified: boolean;
  lastAttemptStatus: string | null;
  errorCode: string | null;
}

const STEWARD_PRESET_DEFAULTS = {
  'steward-portfolio-watch': 120,
  'steward-delegation-followthrough': 720,
  'steward-stalled-pr-followthrough': 1440,
} as const;

export type LarkStewardPresetId = keyof typeof STEWARD_PRESET_DEFAULTS;

export interface LarkStewardPreset {
  id: LarkStewardPresetId;
  targetKey: string | null;
  defaultEnabled: boolean | null;
  defaultCadenceMinutes: number;
  cadenceMinutes: number | null;
  enabled: boolean | null;
  available: boolean | null;
  skippedReason: string | null;
  todoId: string | null;
  status: string | null;
  nextDueAt: string | null;
}

export interface LarkStewardPresetSetting {
  id: LarkStewardPresetId;
  enabled: boolean;
  cadenceMinutes?: number;
}

export function isStandardStewardMonitor(targetKey: string | null | undefined): targetKey is LarkStewardPresetId {
  return !!targetKey && Object.hasOwn(STEWARD_PRESET_DEFAULTS, targetKey);
}

export function isStewardMonitorCadence(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 30 && value <= 10080;
}

export interface LarkStewardVoiceHealth {
  enabled: boolean;
  provider: string | null;
  profileMatched: boolean;
  credentialConfigured: boolean;
  ready: boolean;
}

export interface LarkManagedStewardHealth {
  available: boolean;
  prepared: boolean;
  schedulingEnabled: boolean;
  executionAvailable: boolean;
  executionErrorCode: string | null;
  goalActive: boolean;
  goalId: string | null;
  agentId: string | null;
  sessionId: string | null;
  errorCode: string | null;
  presets: LarkStewardPreset[] | null;
  monitor: {
    todoId: string;
    status: string;
    cadenceMinutes: number | null;
    nextDueAt: string | null;
    lastCheckedAt: string | null;
  } | null;
  report: LarkStewardReportHealth | null;
}

export function summarizeStewardMonitorSchedule(steward: LarkManagedStewardHealth): {
  runningPresetCount: number | null;
  nextDueAt: number | null;
} {
  if (steward.presets === null) {
    const due = steward.schedulingEnabled ? Date.parse(steward.monitor?.nextDueAt ?? '') : NaN;
    return { runningPresetCount: null, nextDueAt: Number.isFinite(due) ? due : null };
  }
  const running = steward.goalActive
    ? steward.presets.filter(preset => preset.available === true && preset.enabled === true && preset.status === 'open')
    : [];
  const earliest = running.reduce((soonest, preset) => {
    const due = Date.parse(preset.nextDueAt ?? '');
    return Number.isFinite(due) ? Math.min(soonest, due) : soonest;
  }, Infinity);
  return { runningPresetCount: running.length, nextDueAt: Number.isFinite(earliest) ? earliest : null };
}

export interface LarkBridgeConnection {
  bindingId: string;
  appRef: string;
  contextKind: 'project' | 'steward' | string;
  projectRef: string;
  projectTitle: string;
  contextAvailable: boolean;
  executorEndpointId: string;
  executorModel?: string | null;
  executorEffort?: string | null;
  editableProject?: boolean;
  grant: string;
  audience: string;
  groupCount: number;
  goalCount: number;
  goalScope: string | null;
  listenerStatus: LarkListenerStatus;
  pendingCount: number;
  recoveryCount: number;
  ownerAttentionEnabled: boolean | null;
  ownerAttention: LarkOwnerAttentionHealth | null;
  stewardVoice?: LarkStewardVoiceHealth | null;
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
const isRec = (v: unknown): v is Raw => typeof v === 'object' && v !== null && !Array.isArray(v);
const rec = (v: unknown): Raw => (isRec(v) ? v : {});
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

const PLAN_ID_RE = /^[a-f0-9]{64}$/;

export function normalizeListenerStatus(value: unknown): LarkListenerStatus {
  const s = str(value);
  return s && LISTENER_STATES.has(s as LarkListenerStatus) ? (s as LarkListenerStatus) : 'unknown';
}

/** True only when Core observes an active `listening` connection. */
export function isBridgeListenerLive(status: LarkListenerStatus): boolean {
  return status === 'listening';
}

export type StewardReportFrequency = 'DAILY' | 'WEEKLY';
export type StewardReportWeekday = 'MO' | 'TU' | 'WE' | 'TH' | 'FR' | 'SA' | 'SU';
export const STEWARD_REPORT_WEEKDAYS: readonly StewardReportWeekday[] = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'];

export interface ParsedStewardReportSchedule {
  frequency: StewardReportFrequency;
  weekday: StewardReportWeekday;
  hour: string;
  minute: string;
  timezone: string;
  startDate: string;
  scheduleId: string;
  supported: boolean;
}

export function defaultLocalTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

export function buildStewardReportSchedule(opts: {
  frequency: StewardReportFrequency;
  weekday?: StewardReportWeekday;
  hour: string;
  minute: string;
  timezone: string;
  startDate?: string;
  scheduleId?: string;
}): Record<string, unknown> {
  const hourNum = Math.min(23, Math.max(0, Number.parseInt(opts.hour, 10) || 0));
  const minNum = Math.min(59, Math.max(0, Number.parseInt(opts.minute, 10) || 0));
  const weekday = STEWARD_REPORT_WEEKDAYS.includes(opts.weekday as StewardReportWeekday)
    ? (opts.weekday as StewardReportWeekday)
    : 'MO';
  const rrule = [
    `FREQ=${opts.frequency}`,
    ...(opts.frequency === 'WEEKLY' ? [`BYDAY=${weekday}`] : []),
    `BYHOUR=${hourNum}`,
    `BYMINUTE=${minNum}`,
  ].join(';');
  const startDate = opts.startDate?.trim();
  return {
    schema_version: 'periodic_report_schedule_v0',
    schedule_id: opts.scheduleId?.trim() || 'steward-report',
    timezone: opts.timezone.trim() || defaultLocalTimeZone(),
    rrule,
    ...(startDate && /^\d{4}-\d{2}-\d{2}$/.test(startDate) ? { start_date: startDate } : {}),
  };
}

export function parseStewardReportSchedule(
  schedule: Record<string, unknown> | null | undefined,
  fallbackTz = defaultLocalTimeZone(),
): ParsedStewardReportSchedule {
  if (!schedule) {
    let today = '';
    try {
      today = new Intl.DateTimeFormat('sv-SE', { timeZone: fallbackTz }).format(new Date());
    } catch {
      today = '';
    }
    return {
      frequency: 'DAILY',
      weekday: 'MO',
      hour: '09',
      minute: '00',
      timezone: fallbackTz,
      startDate: today,
      scheduleId: 'steward-report',
      supported: true,
    };
  }
  const timezone = str(schedule.timezone) ?? fallbackTz;
  const scheduleId = str(schedule.schedule_id) ?? 'steward-report';
  const startDate = typeof schedule.start_date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(schedule.start_date)
    ? schedule.start_date
    : '';
  const parts = String(schedule.rrule ?? '')
    .split(';')
    .map((part) => part.split('='));
  const rule = Object.fromEntries(parts.filter((pair) => pair.length === 2));
  const inRange = (val: string | undefined, max: number) => val !== undefined && /^\d+$/.test(val) && Number(val) <= max;
  const freq = rule.FREQ === 'WEEKLY' ? 'WEEKLY' : 'DAILY';
  const weekday = STEWARD_REPORT_WEEKDAYS.includes(rule.BYDAY as StewardReportWeekday)
    ? (rule.BYDAY as StewardReportWeekday)
    : 'MO';
  const supported =
    schedule.schema_version === 'periodic_report_schedule_v0' &&
    ['DAILY', 'WEEKLY'].includes(rule.FREQ) &&
    inRange(rule.BYHOUR, 23) &&
    inRange(rule.BYMINUTE ?? '0', 59) &&
    (rule.FREQ === 'WEEKLY' ? STEWARD_REPORT_WEEKDAYS.includes(rule.BYDAY as StewardReportWeekday) : !rule.BYDAY) &&
    (!rule.INTERVAL || rule.INTERVAL === '1');
  const hour = (inRange(rule.BYHOUR, 23) ? rule.BYHOUR : '9').padStart(2, '0');
  const minute = (inRange(rule.BYMINUTE ?? '0', 59) ? (rule.BYMINUTE ?? '0') : '0').padStart(2, '0');
  return { frequency: freq, weekday, hour, minute, timezone, startDate, scheduleId, supported };
}

/**
 * The schedule as one line. Core names a weekday by its rule code (`MO`); `weekdayLabel` says it
 * in the words on screen.
 */
export function formatStewardReportScheduleText(
  schedule: Record<string, unknown> | null | undefined,
  weekdayLabel?: (day: StewardReportWeekday) => string,
): string | null {
  if (!schedule) return null;
  const parsed = parseStewardReportSchedule(schedule);
  if (!parsed.supported) {
    return str(schedule.rrule);
  }
  const time = `${parsed.hour}:${parsed.minute}`;
  return parsed.frequency === 'WEEKLY'
    ? `${weekdayLabel ? weekdayLabel(parsed.weekday) : parsed.weekday} ${time} (${parsed.timezone})`
    : `${time} (${parsed.timezone})`;
}

/** Core's own words for the schedule when it sends them; otherwise the schedule as one line. */
export function stewardReportScheduleText(
  report: LarkStewardReportHealth,
  weekdayLabel?: (day: StewardReportWeekday) => string,
): string | null {
  return report.scheduleText ?? formatStewardReportScheduleText(report.schedule, weekdayLabel);
}

export function isValidTimeZone(tz: string): boolean {
  const trimmed = tz.trim();
  if (!trimmed) return false;
  try {
    new Intl.DateTimeFormat('en', { timeZone: trimmed }).format();
    return true;
  } catch {
    return false;
  }
}

export function parseOwnerAttention(raw: unknown): LarkOwnerAttentionHealth | null {
  if (!isRec(raw)) return null;
  const errorCode = str(raw.error_code);
  if (raw.available === false) {
    return {
      available: false,
      enabled: false,
      revision: 0,
      lastCheckedAt: null,
      errorCode,
      pendingCount: 0,
      unconfirmedCount: 0,
      failedCount: 0,
      sourceCoverage: null,
      sourceFailures: [],
    };
  }
  if (raw.available !== true && typeof raw.enabled !== 'boolean') return null;
  const covRaw = isRec(raw.source_coverage) ? raw.source_coverage : null;
  const sourceCoverage = covRaw
    ? {
        goalCount: int(covRaw.goal_count),
        readGoalCount: int(covRaw.read_goal_count),
        unavailableGoalCount: int(covRaw.unavailable_goal_count),
      }
    : null;
  const rawFailures = Array.isArray(raw.source_failures) ? raw.source_failures : [];
  const sourceFailures: LarkOwnerAttentionSourceFailure[] = rawFailures.flatMap((entry) => {
    const f = rec(entry);
    const goalId = str(f.goal_id);
    const code = str(f.error_code);
    return goalId && code ? [{ goalId, errorCode: code }] : [];
  });
  return {
    available: raw.available !== false,
    enabled: raw.enabled === true,
    revision: int(raw.revision),
    lastCheckedAt: num(raw.last_checked_at),
    errorCode,
    pendingCount: int(raw.pending_count),
    unconfirmedCount: int(raw.unconfirmed_count),
    failedCount: int(raw.failed_count),
    sourceCoverage,
    sourceFailures,
  };
}

function parseStewardPresets(value: unknown): LarkStewardPreset[] | null {
  if (!Array.isArray(value)) return null;
  const presets = new Map<LarkStewardPresetId, LarkStewardPreset>();
  const duplicated = new Set<LarkStewardPresetId>();
  const reportedBoolean = (value: unknown): boolean | null => typeof value === 'boolean' ? value : null;
  for (const item of value) {
    const row = rec(item);
    const presetId = str(row.preset_id);
    if (!isStandardStewardMonitor(presetId)) continue;
    if (presets.has(presetId)) duplicated.add(presetId);
    presets.set(presetId, {
      id: presetId,
      targetKey: str(row.target_key),
      defaultEnabled: reportedBoolean(row.default_enabled),
      defaultCadenceMinutes: isStewardMonitorCadence(row.default_cadence_minutes)
        ? row.default_cadence_minutes : STEWARD_PRESET_DEFAULTS[presetId],
      cadenceMinutes: isStewardMonitorCadence(row.cadence_minutes) ? row.cadence_minutes : null,
      enabled: reportedBoolean(row.enabled),
      available: reportedBoolean(row.available),
      skippedReason: str(row.skipped_reason),
      todoId: str(row.todo_id),
      status: str(row.status),
      nextDueAt: str(row.next_due_at),
    });
  }
  return [...presets.values()].filter(preset => !duplicated.has(preset.id));
}

function parseManagedSteward(raw: unknown): LarkManagedStewardHealth | null {
  if (!isRec(raw)) return null;
  const monRaw = rec(raw.monitor);
  const monitor = str(monRaw.todo_id)
    ? {
        todoId: str(monRaw.todo_id)!,
        status: str(monRaw.status) ?? 'unknown',
        cadenceMinutes: num(monRaw.cadence_minutes),
        nextDueAt: str(monRaw.next_due_at),
        lastCheckedAt: str(monRaw.last_checked_at),
      }
    : null;
  const repRaw = rec(raw.report);
  const hasReport = Object.keys(repRaw).length > 0;
  const schedule = isRec(repRaw.schedule) ? repRaw.schedule : null;
  const report: LarkStewardReportHealth | null = hasReport
    ? {
        available: repRaw.available !== false,
        configured: repRaw.configured === true,
        enabled: repRaw.enabled === true,
        schedule,
        scheduleText: str(repRaw.schedule_text) ?? str(repRaw.cadence),
        nextDueAt: str(repRaw.next_due_at),
        retainedWindowDueAt: str(repRaw.retained_window_due_at),
        generationId: str(repRaw.generation_id),
        deliveryStatus: str(repRaw.delivery_status),
        executionFailed: repRaw.execution_failed === true,
        publicationVerified: repRaw.publication_verified === true,
        lastAttemptStatus: str(repRaw.last_attempt_status) ?? str(repRaw.delivery_status),
        errorCode: str(repRaw.error_code),
      }
    : null;
  return {
    available: raw.available === true,
    prepared: raw.prepared === true,
    schedulingEnabled: raw.scheduling_enabled === true,
    executionAvailable: raw.execution_available !== false,
    executionErrorCode: str(raw.execution_error_code),
    goalActive: raw.goal_active !== false,
    goalId: str(raw.goal_id),
    agentId: str(raw.agent_id),
    sessionId: str(raw.session_id),
    presets: parseStewardPresets(raw.presets),
    errorCode: str(raw.error_code),
    monitor,
    report,
  };
}

function parseStewardVoice(value: unknown): LarkStewardVoiceHealth | null {
  if (!isRec(value)) return null;
  const enabled = value.enabled === true;
  const credentialConfigured = value.credential_configured === true;
  return {
    enabled,
    provider: str(value.provider),
    profileMatched: value.profile_matched === true,
    credentialConfigured,
    ready: typeof value.ready === 'boolean' ? value.ready : (enabled && credentialConfigured),
  };
}

function privateDiagnostics(r: Record<string, unknown>) {
  const ownerAttention = parseOwnerAttention(r.owner_attention);
  return {
    listenerStatus: normalizeListenerStatus(r.listener_status),
    pendingCount: int(r.pending_count),
    recoveryCount: int(r.recovery_count),
    ownerAttentionEnabled: ownerAttention?.available ? ownerAttention.enabled : null,
    ownerAttention,
    stewardVoice: parseStewardVoice(r.steward_voice),
    managedSteward: parseManagedSteward(r.managed_steward),
  };
}

export function parsePrivateConnections(payload: unknown): {
  revision: number;
  appStewardBindingId: string | null;
  connections: LarkBridgeConnection[];
  stopRecoveries: LarkStopRecovery[];
} {
  if (!isRec(payload)) {
    throw new LarkBridgeError(
      502,
      'bridge_invalid_readback',
      'Core returned an invalid Lark Bridge settings response; refresh before retrying.',
    );
  }
  const p = payload;
  if (typeof p.revision !== 'number' || !Number.isInteger(p.revision) || p.revision < 0 || !Array.isArray(p.connections)) {
    throw new LarkBridgeError(
      502,
      'bridge_invalid_readback',
      'Core returned an incomplete Lark Bridge settings response; refresh before retrying.',
    );
  }
  const revision = p.revision;
  const appStewardBindingId = str(p.app_steward_binding_id);
  if (p.app_steward_binding_id != null && !appStewardBindingId) {
    throw new LarkBridgeError(502, 'bridge_invalid_readback', 'Core returned an invalid App steward selection.');
  }
  const rawList = p.connections;
  const connections: LarkBridgeConnection[] = rawList.flatMap((entry) => {
    const r = rec(entry);
    const bindingId = str(r.binding_id);
    const appRef = str(r.app_ref);
    const projectRef = str(r.project_ref);
    if (!bindingId || !appRef || !projectRef) return [];
    return [{
      bindingId,
      appRef,
      contextKind: str(r.context_kind) ?? 'project',
      projectRef,
      projectTitle: str(r.project_title) ?? projectRef,
      contextAvailable: r.context_available !== false,
      executorEndpointId: str(r.executor_endpoint_id) ?? 'unknown',
      executorModel: str(r.executor_model),
      executorEffort: str(r.executor_reasoning_effort),
      editableProject: r.context_kind === 'project' && r.audience === 'owner' && r.context_available === true
        && (r.grant === 'workspace_write' || r.grant === 'workspace_read')
        && Array.isArray(r.agent_targets) && !r.agent_targets.length,
      grant: str(r.grant) ?? 'workspace_read',
      audience: str(r.audience) ?? 'owner',
      groupCount: int(r.group_count),
      goalCount: int(r.goal_count),
      goalScope: str(r.goal_scope),
      ...privateDiagnostics(r),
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

export async function callBridge<T>(
  token: string | undefined,
  corePath: string,
  init: RequestInit = {},
  hostId?: string | null,
): Promise<T> {
  const headers: Record<string, string> = {
    'Accept-Language': localeTag(),
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (init.body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch(loopxApiPath(`/api/loopx${corePath}`, hostId), {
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
  if (!isRec(parsed)) {
    throw new LarkBridgeError(
      502,
      'bridge_invalid_response',
      'Core returned an unexpected JSON payload; refresh before retrying.',
    );
  }
  return parsed as T;
}

const PRIVATE_CONVERSATIONS_PATH = '/api/chat/lark/private-conversations';
const OWNER_NOTIFICATIONS_PATH = `${PRIVATE_CONVERSATIONS_PATH}/owner-notifications`;
const STEWARD_MONITOR_PATH = `${PRIVATE_CONVERSATIONS_PATH}/managed-steward/monitor`;
const STEWARD_REPORT_PATH = `${PRIVATE_CONVERSATIONS_PATH}/managed-steward/report`;
const GOAL_CONNECTIONS_PATH = '/api/chat/lark/connections';

async function fetchGoalTopicResult(
  token: string | undefined,
  signal?: AbortSignal,
): Promise<{ goalConnections: GoalTopicConnection[]; goalConnectionsError: { code: string; message: string } | null }> {
  try {
    const raw = await callBridge<unknown>(token, GOAL_CONNECTIONS_PATH, { signal });
    return {
      goalConnections: parseGoalTopicConnections(raw),
      goalConnectionsError: null,
    };
  } catch (err) {
    const code = err instanceof LarkBridgeError ? err.code : 'goal_connections_unavailable';
    const message = err instanceof Error ? err.message : String(err);
    return {
      goalConnections: [],
      goalConnectionsError: { code, message },
    };
  }
}

/** Apply only the explicitly edited presets to their original Steward binding. */
export async function configureLarkStewardPresets(
  token: string | undefined,
  input: { bindingId: string; goalId: string; settings: LarkStewardPresetSetting[] },
): Promise<LarkBridgeSnapshot> {
  const { bindingId, goalId, settings } = input;
  const selectedIds = new Set(settings.map(setting => setting.id));
  const path = `${PRIVATE_CONVERSATIONS_PATH}/managed-steward/monitor`;
  const body = {
    binding_id: bindingId,
    operation: 'enable',
    presets: settings.map(setting => ({
      preset_id: setting.id,
      enabled: setting.enabled,
      ...(setting.enabled ? { cadence_minutes: setting.cadenceMinutes } : {}),
    })),
  };
  if (!settings.length || selectedIds.size !== settings.length ||
      settings.some(setting => !isStandardStewardMonitor(setting.id)
        || (setting.enabled && !isStewardMonitorCadence(setting.cadenceMinutes)))) {
    throw new LarkBridgeError(400, 'steward_preset_invalid_selection', 'Select valid monitor settings.');
  }

  const preview = await callBridge<Raw>(token, path, { method: 'POST', body: JSON.stringify(body) });
  const plan = rec(preview.plan);
  const planId = str(plan.plan_id);
  const planned = Array.isArray(plan.presets) ? plan.presets.map(rec) : [];
  const preservesOtherPresets = planned.every(row => {
    const id = str(row.preset_id);
    return row.planned_action === 'keep' || (isStandardStewardMonitor(id) && selectedIds.has(id));
  });
  const matches = settings.every(setting => {
    const rows = planned.filter(row => row.preset_id === setting.id);
    if (rows.length !== 1) return false;
    const row = rows[0]!;
    return setting.enabled
      ? row.planned_action === 'enable' && row.cadence_minutes === setting.cadenceMinutes
      : row.planned_action === 'pause' || row.planned_action === 'skip';
  });
  if (preview.ok !== true || preview.applied !== false || !planId
      || rec(plan.actor).goal_id !== goalId || !matches || !preservesOtherPresets) {
    throw new LarkBridgeError(409, 'steward_preset_preview_unconfirmed', 'Refresh the original Steward settings before saving.');
  }

  try {
    const result = await callBridge<Raw>(token, path, {
      method: 'POST', body: JSON.stringify({ ...body, plan_id: planId, execute: true }),
    });
    if (result.ok !== true || result.applied !== true) throw new Error('Core did not confirm the configuration.');
    const snapshot = await fetchLarkBridgeSnapshot(token);
    const steward = snapshot.connections.find(row => row.bindingId === bindingId)?.managedSteward;
    const confirmed = steward?.goalId === goalId && settings.every(setting => {
      const row = steward.presets?.find(preset => preset.id === setting.id);
      return row?.enabled === setting.enabled && (!setting.enabled || row.cadenceMinutes === setting.cadenceMinutes);
    });
    if (!confirmed) throw new Error('Core did not confirm the saved settings on readback.');
    return snapshot;
  } catch (error) {
    throw new LarkBridgeError(409, 'steward_preset_readback_unconfirmed',
      error instanceof Error ? error.message : String(error), true);
  }
}

export async function fetchLarkBridgeSnapshot(
  token: string | undefined,
  signal?: AbortSignal,
  hostId?: string | null,
): Promise<LarkBridgeSnapshot> {
  const [privResult, goalResult] = await Promise.allSettled([
    callBridge<unknown>(token, PRIVATE_CONVERSATIONS_PATH, { signal }, hostId),
    callBridge<unknown>(token, GOAL_CONNECTIONS_PATH, { signal }, hostId),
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

export async function readBridgeSettings(token: string | undefined, signal?: AbortSignal, hostId?: string | null) {
  const raw = await callBridge(token, PRIVATE_CONVERSATIONS_PATH + '?view=settings', { signal }, hostId);
  return parsePrivateConnections(raw);
}

/** A diagnostics row carries no settings. Join only a complete matching binding revision. */
export async function readBridgeDiagnostics(token: string | undefined, settings: ReturnType<typeof parsePrivateConnections>,
  signal?: AbortSignal, hostId?: string | null) {
  const raw = rec(await callBridge(token, PRIVATE_CONVERSATIONS_PATH + '?view=diagnostics&revision=' + settings.revision,
    { signal }, hostId));
  const invalid = () => new LarkBridgeError(409, 'bridge_invalid_readback', 'Refresh to verify the current bindings.');
  if (raw.revision !== settings.revision || !Array.isArray(raw.connections)
      || raw.connections.length !== settings.connections.length) throw invalid();
  const rows = new Map(raw.connections.map(item => {
    const row = rec(item);
    return [str(row.binding_id), row] as const;
  }));
  const connections = settings.connections.map(connection => {
    const row = rows.get(connection.bindingId);
    if (!row) throw invalid();
    return { ...connection, ...privateDiagnostics(row) };
  });
  return { ...settings, connections, stopRecoveries: parsePrivateConnections(raw).stopRecoveries };
}

export interface ConnectLarkBridgeInput {
  appRef: string;
  projectRef: string;
  executorEndpointId: string;
  projectGrant: 'workspace_read' | 'workspace_write';
  change?: { bindingId: string; revision: number; model: string; effort: string; hostId: string | null };
}

export async function connectLarkBridge(
  token: string | undefined,
  input: ConnectLarkBridgeInput,
): Promise<LarkBridgeSnapshot> {
  const change = input.change;
  if (change) {
    const current = await readBridgeSettings(token, undefined, change.hostId);
    const row = current.connections.find(item => item.bindingId === change.bindingId);
    if (current.revision !== change.revision || !row?.editableProject || row.appRef !== input.appRef
        || row.projectRef !== input.projectRef || row.grant !== input.projectGrant) {
      throw new Error(t('loopx.bridge.modelStale'));
    }
  }
  try {
    await callBridge(token, `${PRIVATE_CONVERSATIONS_PATH}?response=minimal`, {
      method: 'POST',
      body: JSON.stringify({
        app_ref: input.appRef,
        project_ref: input.projectRef,
        executor_endpoint_id: input.executorEndpointId,
        context_kind: 'project',
        project_grant: input.projectGrant,
        ...(change && {
          binding_id: change.bindingId, revision: change.revision,
          executor_model: change.model, executor_reasoning_effort: change.effort,
        }),
      }),
    }, change?.hostId);
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'bridge_connect_failed';
    const message = change && status === 409 && code === 'conversation_binding_conflict'
      ? t('loopx.bridge.modelStale')
      : err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, status >= 500);
  }
  let after: LarkBridgeSnapshot;
  try {
    after = change
      ? { ...await readBridgeSettings(token, undefined, change.hostId), goalConnections: [], goalConnectionsError: null }
      : await fetchLarkBridgeSnapshot(token);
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
      row.grant === input.projectGrant &&
      (!change || (row.executorModel === change.model && row.executorEffort === change.effort)),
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

export interface SetStewardOwnerNotificationsInput {
  bindingId: string;
  bindingRevision: number;
  revision: number;
  enabled: boolean;
}

/**
 * Toggle Core steward automatic owner notifications (`POST /api/chat/lark/private-conversations/owner-notifications`).
 * Validates returned snapshot & owner_attention revision/enabled state; never auto-retries a write.
 */
export async function setStewardOwnerNotifications(
  token: string | undefined,
  input: SetStewardOwnerNotificationsInput,
  currentGoalState?: { goalConnections: GoalTopicConnection[]; goalConnectionsError: { code: string; message: string } | null },
): Promise<LarkBridgeSnapshot> {
  let raw: unknown;
  try {
    raw = await callBridge<unknown>(token, OWNER_NOTIFICATIONS_PATH, {
      method: 'POST',
      body: JSON.stringify({
        binding_id: input.bindingId,
        binding_revision: input.bindingRevision,
        revision: input.revision,
        enabled: input.enabled,
      }),
    });
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'owner_notifications_update_failed';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, status >= 500);
  }

  let priv: ReturnType<typeof parsePrivateConnections>;
  try {
    priv = parsePrivateConnections(raw);
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'bridge_invalid_readback';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, true);
  }

  const updated = priv.connections.find((c) => c.bindingId === input.bindingId);
  const attn = updated?.ownerAttention;
  if (!attn || !attn.available || attn.enabled !== input.enabled || attn.revision <= input.revision) {
    throw new LarkBridgeError(
      409,
      'owner_notifications_readback_unconfirmed',
      'Owner notification change could not be confirmed in Core readback; refresh before retrying.',
      true,
    );
  }

  const goals = currentGoalState ?? (await fetchGoalTopicResult(token));
  return {
    ...priv,
    goalConnections: goals.goalConnections,
    goalConnectionsError: goals.goalConnectionsError,
  };
}

export type StewardMonitorOperation = 'enable' | 'pause';

export interface StewardMonitorPlanInput {
  bindingId: string;
  operation: StewardMonitorOperation;
  cadenceMinutes: number;
}

export interface StewardMonitorPlanPreview {
  planId: string;
  operation: StewardMonitorOperation;
  cadenceMinutes: number;
  plan: Record<string, unknown>;
}

export interface ConfigureStewardMonitorResult {
  applied: true;
  planId: string;
  snapshot: LarkBridgeSnapshot;
}

function parseMonitorPlanResponse(raw: unknown): { applied: boolean; planId: string; plan: Record<string, unknown> } {
  const payload = rec(raw);
  const plan = rec(payload.plan);
  const planId = str(plan.plan_id);
  if (
    payload.ok !== true ||
    typeof payload.applied !== 'boolean' ||
    plan.schema_version !== 'loopx_steward_monitor_plan_v0' ||
    !planId ||
    !PLAN_ID_RE.test(planId)
  ) {
    throw new LarkBridgeError(
      502,
      'steward_monitor_invalid_plan',
      'Core returned an invalid steward monitor plan response; refresh before retrying.',
    );
  }
  return { applied: payload.applied, planId, plan };
}

/** Step 1 (preview, `execute: false`) of Core's steward monitor contract. */
export async function previewStewardMonitor(
  token: string | undefined,
  input: StewardMonitorPlanInput,
): Promise<StewardMonitorPlanPreview> {
  if (!Number.isInteger(input.cadenceMinutes) || input.cadenceMinutes < 30 || input.cadenceMinutes > 1440) {
    throw new LarkBridgeError(400, 'invalid_cadence_minutes', 'Monitor interval must be an integer between 30 and 1440 minutes.');
  }
  const raw = await callBridge<unknown>(token, STEWARD_MONITOR_PATH, {
    method: 'POST',
    body: JSON.stringify({
      binding_id: input.bindingId,
      operation: input.operation,
      cadence_minutes: input.cadenceMinutes,
      execute: false,
    }),
  });
  const parsed = parseMonitorPlanResponse(raw);
  return {
    planId: parsed.planId,
    operation: input.operation,
    cadenceMinutes: input.cadenceMinutes,
    plan: parsed.plan,
  };
}

/** Step 2 (confirm/apply, `execute: true`) + Core snapshot readback. Never auto-retries. */
export async function applyStewardMonitor(
  token: string | undefined,
  input: StewardMonitorPlanInput & { planId: string },
): Promise<ConfigureStewardMonitorResult> {
  if (!PLAN_ID_RE.test(input.planId)) {
    throw new LarkBridgeError(400, 'invalid_plan_id', 'A verified monitor plan preview is required before applying.');
  }
  let raw: unknown;
  try {
    raw = await callBridge<unknown>(token, STEWARD_MONITOR_PATH, {
      method: 'POST',
      body: JSON.stringify({
        binding_id: input.bindingId,
        operation: input.operation,
        cadence_minutes: input.cadenceMinutes,
        plan_id: input.planId,
        execute: true,
      }),
    });
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'managed_steward_monitor_unavailable';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, status >= 500);
  }
  const parsed = parseMonitorPlanResponse(raw);
  if (!parsed.applied) {
    throw new LarkBridgeError(
      409,
      'steward_monitor_not_applied',
      'The original native monitor setting was not applied; refresh before retrying.',
      true,
    );
  }
  let snapshot: LarkBridgeSnapshot;
  try {
    snapshot = await fetchLarkBridgeSnapshot(token);
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'bridge_readback_failed';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, true);
  }
  const updated = snapshot.connections.find((c) => c.bindingId === input.bindingId);
  const steward = updated?.managedSteward;
  const expectedEnabled = input.operation === 'enable';
  if (
    !steward ||
    !steward.available ||
    steward.schedulingEnabled !== expectedEnabled ||
    (expectedEnabled && steward.monitor?.cadenceMinutes != null && steward.monitor.cadenceMinutes !== input.cadenceMinutes)
  ) {
    throw new LarkBridgeError(
      409,
      'steward_monitor_readback_unconfirmed',
      'Monitor change could not be confirmed in Core readback; refresh before retrying.',
      true,
    );
  }
  return { applied: true, planId: parsed.planId, snapshot };
}

export type StewardReportOperation = 'enable' | 'pause' | 'cancel';

export interface StewardReportPlanInput {
  bindingId: string;
  operation: StewardReportOperation;
  schedule?: Record<string, unknown>;
}

export interface StewardReportPlanPreview {
  planId: string;
  operation: StewardReportOperation;
  schedule?: Record<string, unknown>;
  plan: Record<string, unknown>;
}

export interface ConfigureStewardReportResult {
  applied: true;
  planId: string;
  stopStatus: string | null;
  /** A cancel took effect, but whether the run it interrupted has stopped is not known yet. */
  stopUnconfirmed: boolean;
  snapshot: LarkBridgeSnapshot;
}

function parseReportPlanResponse(raw: unknown): {
  applied: boolean;
  planId: string;
  stopStatus: string | null;
  plan: Record<string, unknown>;
} {
  const payload = rec(raw);
  const plan = rec(payload.plan);
  const planId = str(plan.plan_id);
  if (
    payload.ok !== true ||
    typeof payload.applied !== 'boolean' ||
    plan.schema_version !== 'loopx_steward_report_plan_v0' ||
    !planId ||
    !PLAN_ID_RE.test(planId)
  ) {
    throw new LarkBridgeError(
      502,
      'steward_report_invalid_plan',
      'Core returned an invalid steward report plan response; refresh before retrying.',
    );
  }
  return {
    applied: payload.applied,
    planId,
    stopStatus: str(payload.stop_status),
    plan,
  };
}

/** Step 1 (preview, `execute: false`) of Core's steward periodic report contract. */
export async function previewStewardReport(
  token: string | undefined,
  input: StewardReportPlanInput,
): Promise<StewardReportPlanPreview> {
  if (input.operation === 'enable' && !isRec(input.schedule)) {
    throw new LarkBridgeError(400, 'invalid_report_schedule', 'A valid report schedule is required when enabling periodic reports.');
  }
  const raw = await callBridge<unknown>(token, STEWARD_REPORT_PATH, {
    method: 'POST',
    body: JSON.stringify({
      binding_id: input.bindingId,
      operation: input.operation,
      ...(input.operation === 'enable' && input.schedule ? { schedule: input.schedule } : {}),
      execute: false,
    }),
  });
  const parsed = parseReportPlanResponse(raw);
  return {
    planId: parsed.planId,
    operation: input.operation,
    ...(input.operation === 'enable' ? { schedule: input.schedule } : {}),
    plan: parsed.plan,
  };
}

/** Step 2 (confirm/apply, `execute: true`) + Core snapshot readback. Explicitly surfaces 409 managed_steward_report_pending. */
export async function applyStewardReport(
  token: string | undefined,
  input: StewardReportPlanInput & { planId: string },
): Promise<ConfigureStewardReportResult> {
  if (!PLAN_ID_RE.test(input.planId)) {
    throw new LarkBridgeError(400, 'invalid_plan_id', 'A verified report plan preview is required before applying.');
  }
  let raw: unknown;
  try {
    raw = await callBridge<unknown>(token, STEWARD_REPORT_PATH, {
      method: 'POST',
      body: JSON.stringify({
        binding_id: input.bindingId,
        operation: input.operation,
        ...(input.operation === 'enable' && input.schedule ? { schedule: input.schedule } : {}),
        plan_id: input.planId,
        execute: true,
      }),
    });
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'managed_steward_report_unavailable';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, status >= 500);
  }
  const parsed = parseReportPlanResponse(raw);
  if (!parsed.applied) {
    throw new LarkBridgeError(
      409,
      'steward_report_not_applied',
      'The original report setting was not applied; refresh before retrying.',
      true,
    );
  }
  let snapshot: LarkBridgeSnapshot;
  try {
    snapshot = await fetchLarkBridgeSnapshot(token);
  } catch (err) {
    const status = err instanceof LarkBridgeError ? err.status : 502;
    const code = err instanceof LarkBridgeError ? err.code : 'bridge_readback_failed';
    const message = err instanceof Error ? err.message : String(err);
    throw new LarkBridgeError(status, code, message, true);
  }
  const updated = snapshot.connections.find((c) => c.bindingId === input.bindingId);
  const report = updated?.managedSteward?.report;
  const expectedEnabled = input.operation === 'enable';
  if (!report || !report.available || report.enabled !== expectedEnabled) {
    throw new LarkBridgeError(
      409,
      'steward_report_readback_unconfirmed',
      'Report setting change could not be confirmed in Core readback; refresh before retrying.',
      true,
    );
  }
  return {
    applied: true,
    planId: parsed.planId,
    stopStatus: parsed.stopStatus,
    // The setting did change and the snapshot below shows it; only the stop of the interrupted run is open.
    stopUnconfirmed: parsed.stopStatus === 'unconfirmed',
    snapshot,
  };
}

// An explicit choice never falls through to another connection, even while
// its original source is offline or absent from the diagnostics snapshot.
export function resolveAppSteward(snap: LarkBridgeSnapshot): LarkBridgeConnection | null {
  const matches = snap.connections.filter(c => c.contextKind === 'steward' && c.audience === 'owner'
    && (snap.appStewardBindingId === null || c.bindingId === snap.appStewardBindingId));
  return matches.length === 1 ? matches[0] : null;
}

/** Only a verified unbound installation without a private steward may use local Goal discovery. */
export function resolveBoundStewardGoalId(snap: LarkBridgeSnapshot | null): string | null | undefined {
  if (!snap) return null;
  if (snap.appStewardBindingId === null && !snap.connections.some(c => c.contextKind === 'steward')) return undefined;
  const connection = resolveAppSteward(snap);
  if (!connection?.contextAvailable || !connection.managedSteward?.goalActive) return null;
  return connection.managedSteward.goalId?.trim() || null;
}
