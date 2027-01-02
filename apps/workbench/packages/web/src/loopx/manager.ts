import { isArtifact, relationships, type Recheck } from './artifact-flow';
import { isSquadReport } from './squad-performance';
import type { ModelChoice } from './executor-model';
import { LIVE_WORK_LIMIT, WORK_NOTE_LIMIT, WorkStepWindow, compactWorkSummary, recordManagerWorkStep, workActions, type ManagerWorkStep } from './manager-steps';
import { STEWARD_NOISE_STATUS_LABELS, stripStewardStatusActorPrefix } from '../i18n/steward-status-noise';
import { loopxApiPath } from './host-url';
import { parseContextUsage, type ContextUsageSnapshot } from './context-usage';

/**
 * The LoopX steward conversation, on the Python manager service, read through the workbench proxy
 * (`/api/loopx/api/chat/*`). Portfolio and Goal conversations share history and turns streamed over
 * SSE. The event stream carries the core's own words; unknown kinds pass through as-is instead of
 * being dropped, so a newer core never renders as silence.
 */

export interface ChatImage {
  name: string;
  data_url: string;
}

// Mirror Core's chat attachment envelope for local feedback and history validation.
export const MAX_STEWARD_IMAGES = 20;
export const MAX_STEWARD_IMAGE_TOTAL_BYTES = 40 * 1024 * 1024;
export const MAX_STEWARD_UPLOADS = 10;
export const MAX_STEWARD_UPLOAD_BYTES = 25 * 1024 * 1024;

export interface ChatUpload {
  id: string;
  name: string;
  mime_type: string;
  size: number;
  download_url: string;
}

export type GitFileStatus = 'A' | 'M' | 'D' | 'R' | 'C' | 'T' | 'U' | '?';

export interface ManagerTurnChangedFile {
  path: string;
  status: GitFileStatus;
  added: number;
  removed: number;
  binary?: boolean;
  untracked?: boolean;
}

export interface ManagerTurnWorktreeSummary {
  worktreeRel: string;
  branch: string | null;
  beforeRef: string;
  afterRef: string;
  files: ManagerTurnChangedFile[];
  added: number;
  removed: number;
  totalFiles: number;
  truncated: boolean;
}

export interface ManagerTurnChanges extends ManagerTurnWorktreeSummary {
  otherWorktrees?: ManagerTurnWorktreeSummary[];
}

export const OAR_RESUME_CWD_ERROR_CODES = [
  'oar_resume_cwd_mismatch',
  'oar_resume_cwd_unlisted',
  'oar_resume_cwd_unverified',
] as const;

export type OarResumeCwdErrorCode = typeof OAR_RESUME_CWD_ERROR_CODES[number];

export function isOarResumeCwdErrorCode(code: unknown): code is OarResumeCwdErrorCode {
  return typeof code === 'string' && (OAR_RESUME_CWD_ERROR_CODES as readonly string[]).includes(code);
}

/** One stored message of the manager conversation, as the session snapshot serves it. */
export interface ManagerMessage {
  /** The history endpoint binds these uncharged stops to the original receipt. */
  waitReason?: 'wait' | 'no_typed_host_result' | 'missing_host_execution_evidence' | 'unsupported_host_result_kind';
  origin?: 'native_loopx' | 'manager_followup';
  delegations?: ManagerDelegation[];
  returnedResult?: { key: string; revision: number };
  gitChanges?: ManagerTurnChanges;
  images?: ChatImage[];
  uploads?: ChatUpload[];
  /** True when the raw Core user message carried non-empty attachments or uploads, even when omitted from display. */
  hasAttachments?: boolean;
  id: string;
  role: 'user' | 'agent' | 'error';
  text: string;
  /** Typed Core error code persisted or projected on role="error" rows. */
  errorCode?: string;
  createdAt: string | null;
  turnId: string | null;
  /** Present when Core records ingress provenance on a steered user row. */
  clientIngressId?: string;
  /** Cancelled queued input remains in Core's journal but is not delivered chat. */
  queueInputCancelled?: boolean;
}

// Core supplies the audience-checked replies on the original message. Display
// only the per-recipient summary, never a host dispatch or a guessed completion.
export interface ManagerDelegation {
  requestId: string;
  goalId: string;
  agentId: string;
  purpose: string;
  readStatus: string;
  decision: string;
  returnStatus: string | null;
  /** Only the current, final return can anchor a new evidence question. */
  returnedRevision?: number;
  resultKey?: string;
  decisionReason?: string;
  unavailable?: boolean;
  hasRemainingWork?: boolean;
  requestRevision?: number;
  requestCancelled?: boolean;
  awaitingReconciliation?: boolean;
}

function objectRow(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function readDelegations(message: Record<string, unknown>, goalId?: string): ManagerDelegation[] {
  const rows = Array.isArray(message.collaborations) ? message.collaborations : [message.collaboration];
  const out = new Map<string, ManagerDelegation>();
  for (const value of rows) {
    const row = objectRow(value);
    if (row.schema_version !== 'collaboration_request_readback_v0'
      || typeof row.request_id !== 'string' || !row.request_id
      || typeof row.agent_id !== 'string' || !row.agent_id
      || typeof row.goal_id !== 'string' || !row.goal_id || (goalId && row.goal_id !== goalId)) continue;
    const purpose = objectRow(row.brief).purpose;
    const control = objectRow(row.request_control);
    const revision = typeof row.request_revision === 'number' && Number.isSafeInteger(row.request_revision)
      && row.request_revision > 0 ? row.request_revision : undefined;
    const cancelled = control.control_state === 'cancelled' && control.request_id === row.request_id
      && revision !== undefined && control.revision === revision;
    const returns = Array.isArray(row.returns) ? row.returns.map(objectRow) : [];
    const conclusion = returns.filter(reply => reply.phase === 'conclusion'
      && (row.request_revision === undefined
        ? reply.request_revision === undefined || reply.request_revision === 1
        : reply.request_revision === row.request_revision && Number.isInteger(row.request_revision))).at(-1);
    const effectiveRevision = row.request_revision === undefined ? 1 : revision;
    const route = objectRow(row.control_route);
    const unavailable = row.control_route != null && (route.available !== true || route.goal_id !== row.goal_id
      || route.agent_id !== row.agent_id || route.request_id !== row.request_id);
    const open = row.request_control == null || (control.request_id === row.request_id
      && control.revision === effectiveRevision && control.control_state === 'open');
    const resultKey = conclusion?.result_key === undefined ? 'conclusion' : conclusion.result_key;
    out.set(row.request_id, {
      requestId: row.request_id, goalId: row.goal_id, agentId: row.agent_id,
      purpose: typeof purpose === 'string' ? purpose : '',
      readStatus: typeof row.read_status === 'string' ? row.read_status : 'unavailable',
      decision: typeof row.decision === 'string' ? row.decision : 'unavailable',
      ...(revision !== undefined ? { requestRevision: revision } : {}),
      ...(cancelled ? { requestCancelled: true } : {}),
      // These delivery states can still settle. Preserve any error in the visible status.
      ...(conclusion?.status === 'admitted' || conclusion?.status === 'retry_pending'
        || conclusion?.status === 'verification_required' ? { awaitingReconciliation: true } : {}),
      ...(conclusion?.has_remaining_work === true && !conclusion.error ? { hasRemainingWork: true } : {}),
      ...(typeof row.decision_reason === 'string' && row.decision_reason && {decisionReason: row.decision_reason}),
      ...(!cancelled && (!open || unavailable) && {unavailable:true}),
      ...(open && !unavailable && effectiveRevision !== undefined
        && typeof resultKey === 'string' && resultKey.length > 0
        && conclusion?.status === 'delivered' && !conclusion.error && !conclusion.has_remaining_work
        ? {returnedRevision: effectiveRevision, resultKey} : {}),
      returnStatus: conclusion && !conclusion.error && typeof conclusion.status === 'string'
        ? conclusion.status : conclusion ? 'unavailable' : null,
    });
  }
  return [...out.values()];
}

/** One live activity event of a turn (agent.phase steps, answer deltas, turn bookkeeping). */
export interface ManagerEvent {
  id: string;
  kind: string;
  payload: Record<string, unknown>;
  replayAfter?: string;
  createdAt?: string;
  /** The compacted terminal checkpoint omits command text and output. */
  stepOutcomes?: ReturnType<typeof compactWorkSummary>;
}

export type ManagerTurnState = 'idle' | 'sending' | 'streaming' | 'stopping';

/** An in-flight turn reported by `GET /api/chat/sessions/:id`, used to reattach SSE on reload/foreground. */
export interface ManagerActiveTurn {
  turnId: string;
  status: string;
  eventsPath: string;
  startedAt: string | null;
}

export interface ManagerHistoryPage {
  total: number;
  offset: number;
  prevCursor: string | null;
  nextCursor: string | null;
  order: 'tail' | 'forward';
}

export interface ManagerSessionSnapshot {
  modelSettings?: {
    selection: ModelChoice;
    observed: ModelChoice;
    allocation?: {
      executorEndpoint: string;
      configuredEndpoint: string | null;
      allocationReason?: string;
    };
    supported: boolean;
    original: boolean;
    runtimeProfile?: StewardRuntimeProfile;
    steering?: { images: boolean };
  };
  managerTail?: string;
  messages: ManagerMessage[];
  activeTurn: ManagerActiveTurn | null;
  historyPage: ManagerHistoryPage | null;
  /** Latest provider-reported context/cache reading, when Core reported one. */
  contextUsage?: ContextUsageSnapshot | null;
}

/** Number of recent messages loaded on initial Steward open and refresh. */
export const DEFAULT_MANAGER_HISTORY_LIMIT = 30;

/** Only receipts the next tail read could update justify a refresh. */
export function hasPendingGoalReturns(messages: readonly ManagerMessage[] | null, goalId: string): boolean {
  if (!messages) return false;
  return messages.slice(-DEFAULT_MANAGER_HISTORY_LIMIT).some(message => message.delegations?.some(item => {
    if (item.goalId !== goalId) return false;
    // Cancellation stops new work, but an already queued reply can still reach this conversation.
    if (item.returnStatus === 'queued' || item.awaitingReconciliation) return true;
    if (item.requestCancelled) return false;
    if (item.returnStatus !== null) return item.returnStatus === 'delivered' && item.hasRemainingWork === true;
    return item.decision === 'pending' || item.decision === 'not_recorded'
      || item.decision === 'adopt' || item.decision === 'defer';
  }));
}

/** A steer marker recorded when `turn.steered` splits an active turn into segments. */
export interface ManagerTurnSteerMarker {
  id: string;
  eventId?: string;
  clientIngressId?: string;
  messageId?: string;
  queuedTurnId?: string;
  message?: string;
  createdAt?: string;
}

/** A sealed pre-steer assistant segment paired with the steer marker that followed it. */
export interface ManagerTurnSegment {
  steps: string[];
  workSteps: ManagerWorkStep[];
  earlierSteps?: boolean;
  answer: string;
  startedAt?: string;
  endedAt?: string;
  steer: ManagerTurnSteerMarker;
}

/** A historical work replay segment separated by a `turn.steered` marker. */
export interface ManagerWorkSegment {
  steps: ManagerWorkStep[];
  steered?: ManagerTurnSteerMarker;
}

function parseTurnSteerMarker(event: ManagerEvent, fallbackId: string): ManagerTurnSteerMarker {
  const payload = event.payload ?? {};
  const eventId = typeof event.id === 'string' && event.id ? event.id : undefined;
  const clientIngressId = typeof payload.client_ingress_id === 'string' && payload.client_ingress_id
    ? payload.client_ingress_id : undefined;
  const messageId = typeof payload.message_id === 'string' && payload.message_id
    ? payload.message_id : undefined;
  const queuedTurnId = typeof payload.queued_turn_id === 'string' && payload.queued_turn_id
    ? payload.queued_turn_id : undefined;
  const message = typeof payload.message === 'string' && payload.message.trim()
    ? payload.message : undefined;
  const createdAt = event.createdAt || undefined;
  return {
    id: clientIngressId || messageId || queuedTurnId || eventId || fallbackId,
    ...(eventId ? { eventId } : {}),
    ...(clientIngressId ? { clientIngressId } : {}),
    ...(messageId ? { messageId } : {}),
    ...(queuedTurnId ? { queuedTurnId } : {}),
    ...(message ? { message } : {}),
    ...(createdAt ? { createdAt } : {}),
  };
}

function sameTurnSteerMarker(prior: ManagerTurnSteerMarker, next: ManagerTurnSteerMarker): boolean {
  return Boolean(
    (next.clientIngressId && prior.clientIngressId === next.clientIngressId)
    || (next.messageId && prior.messageId === next.messageId)
    || (!next.clientIngressId && !next.messageId && next.queuedTurnId && prior.queuedTurnId === next.queuedTurnId)
    || (!next.clientIngressId && !next.messageId && !next.queuedTurnId && next.eventId && prior.eventId === next.eventId),
  );
}

/** Match a persisted user row to a steer marker within the active turn to prevent duplicate rendering. */
export function matchesTurnSteerMarker(
  message: Pick<ManagerMessage, 'id' | 'role' | 'turnId' | 'clientIngressId'>,
  turnId: string,
  steer: ManagerTurnSteerMarker,
): boolean {
  if (message.role !== 'user') return false;
  // Promoted queued inputs remain persisted under their original queued_turn_id.
  if (steer.queuedTurnId && message.turnId === steer.queuedTurnId) return true;
  if (message.turnId !== turnId) return false;
  return Boolean(
    (steer.messageId && message.id === steer.messageId)
    || (steer.clientIngressId && message.clientIngressId === steer.clientIngressId),
  );
}

export interface ManagerTurn {
  turnId: string;
  eventsPath: string;
  state: ManagerTurnState;
  /** ISO timestamp when the turn began (from Core `started_at`/`created_at` or local send time). */
  startedAt?: string;
  /** ISO timestamp when the latest active segment began (equals `startedAt` before any steer). */
  segmentStartedAt?: string;
  /** Sealed pre-steer segments and their steer markers in strict chronological order. */
  priorSegments?: ManagerTurnSegment[];
  /** Local ISO timestamp when the turn reached a terminal or idle state. */
  endedAt?: string | null;
  /** Activity step labels in arrival order; the last one may still be running. */
  steps: string[];
  /** Bounded live-only Core step details; stored history remains authoritative. */
  workSteps?: ManagerWorkStep[];
  earlierSteps?: boolean;
  workWindow?: WorkStepWindow;
  /** The answer text accumulated from answer.delta events. */
  answer: string;
  gitChanges?: ManagerTurnChanges;
  error: string | null;
}

export class ManagerError extends Error {
  constructor(readonly status: number, readonly code: string, message: string, readonly body: Record<string, unknown> = {}) {
    super(message);
  }
}

export interface ManagerAdapter {
  agentId: string;
  displayName: string;
  available: boolean;
  unavailableReason: string | null;
  executable: string | null;
  environmentVariable?: string | null;
  /** Missing on older Cores. Absence never justifies a machine profile change. */
  trustedOwnerStewardSupported?: boolean;
  restrictedStewardSupported?: boolean;
  managedGoalOnly?: boolean;
}

/** Why this adapter cannot take the steward channel right now, for honest disabled rows. */
export function managerAdapterBlock(adapter: ManagerAdapter):
  { kind: 'managedGoalOnly' } | { kind: 'notInstalled'; executable: string } | { kind: 'needEnv'; variable: string } | { kind: 'unavailable' } | null {
  if (adapter.available) return null;
  if (adapter.unavailableReason === 'executable_not_found') return { kind: 'notInstalled', executable: adapter.executable ?? '' };
  if (adapter.unavailableReason === 'api_key_not_set') return { kind: 'needEnv', variable: adapter.environmentVariable ?? '' };
  if (adapter.managedGoalOnly) return { kind: 'managedGoalOnly' };
  return { kind: 'unavailable' };
}

export type StewardRuntimeProfile = 'trusted_owner' | 'restricted';

export interface ManagerCapabilities {
  selectedAgentId: string | null;
  runtimeProfile: StewardRuntimeProfile | null;
  selectionPolicy: 'preferred' | 'pinned' | 'flexible' | null;
  endpointSource?: string | null;
  configuredEndpoint?: string | null;
  eligibleEndpoints: string[];
  adapters: ManagerAdapter[];
  /** Available adapters the person can switch the steward to under the current policy. */
  availableAlternatives: ManagerAdapter[];
}

export function requiresRestrictedProfile(profile: ManagerCapabilities['runtimeProfile'], adapter?: ManagerAdapter): boolean {
  return profile === 'trusted_owner' && adapter?.available === true && adapter.trustedOwnerStewardSupported === false;
}

export function managerRuntimeProfile(manager: unknown): ManagerCapabilities['runtimeProfile'] {
  const runtime = objectRow(objectRow(manager).runtime);
  if (runtime.status !== undefined && runtime.status !== 'ready') return null;
  const profile = runtime.runtime_profile;
  return profile === 'trusted_owner' || profile === 'restricted' ? profile : null;
}

/** Ordinary Chat readiness and Steward readiness have different audiences. */
export function parseChatAdapters(rows: unknown, profile: ManagerCapabilities['runtimeProfile']): ManagerAdapter[] {
  const adapters: ManagerAdapter[] = [];
  for (const item of Array.isArray(rows) ? rows : []) {
    if (typeof item !== 'object' || item === null) continue;
    const row = item as Record<string, unknown>;
    const agentId = typeof row.agent_id === 'string' ? row.agent_id : '';
    if (!agentId) continue;
    const supported = row.trusted_owner_steward_supported;
    const stewardReady = profile === 'trusted_owner' && row.source === 'builtin_oar'
      && supported === true && row.steward_available === true;
    adapters.push({
      agentId,
      displayName: typeof row.display_name === 'string' && row.display_name ? row.display_name : agentId,
      available: row.available === true || stewardReady,
      restrictedStewardSupported: row.available === true && row.read_only_enforced !== false,
      trustedOwnerStewardSupported: typeof supported === 'boolean' ? supported : undefined,
      unavailableReason: typeof row.unavailable_reason === 'string' ? row.unavailable_reason : null,
      executable: typeof row.executable === 'string' ? row.executable : null,
      environmentVariable: typeof row.environment_variable === 'string' ? row.environment_variable : null,
      managedGoalOnly: row.source === 'builtin_oar' && !stewardReady,
    });
  }
  return adapters;
}

export interface StewardHostContainerEnv {
  search?: string;
  hash?: string;
  userAgent?: string;
  hostContainer?: string | null;
  hasAntigravityGlobal?: boolean;
}

/** Detect whether Workbench is mounted inside an Antigravity plugin/webview container. */
export function detectStewardHostContainer(env?: StewardHostContainerEnv): 'antigravity' | null {
  const hostAttr = env?.hostContainer ?? (typeof document !== 'undefined' ? document.documentElement?.dataset?.hostContainer : null);
  if (typeof hostAttr === 'string' && hostAttr.trim().toLowerCase() === 'antigravity') return 'antigravity';

  const hasGlobal = env?.hasAntigravityGlobal ?? (
    typeof window !== 'undefined'
    && Boolean((window as unknown as Record<string, unknown>).__ANTIGRAVITY__)
  );
  if (hasGlobal) return 'antigravity';

  const search = env?.search ?? (typeof window !== 'undefined' ? window.location?.search ?? '' : '');
  const hash = env?.hash ?? (typeof window !== 'undefined' ? window.location?.hash ?? '' : '');
  for (const raw of [search, hash.includes('?') ? hash.slice(hash.indexOf('?')) : '']) {
    if (!raw) continue;
    try {
      const params = new URLSearchParams(raw.startsWith('?') ? raw : `?${raw}`);
      for (const key of ['host', 'container', 'host_container']) {
        if (params.get(key)?.trim().toLowerCase() === 'antigravity') return 'antigravity';
      }
    } catch {
      // Ignore malformed query/hash fragments.
    }
  }

  const ua = env?.userAgent ?? (typeof navigator !== 'undefined' ? navigator.userAgent ?? '' : '');
  if (/\bAntigravity\b/i.test(ua)) return 'antigravity';
  return null;
}

/**
 * When opening the steward fails because the unconfigured shipped default (codex) is not installed,
 * return the ready Antigravity adapter for one automatic recovery attempt. Never overrides an
 * explicit machine configuration, pinned policy, or explicit user agent selection.
 */
export function selectUnconfiguredStewardAutoRecovery(
  cause: unknown,
  capabilities: ManagerCapabilities | null,
  explicitlySelectedAgent?: string,
): ManagerAdapter | null {
  if (explicitlySelectedAgent || !capabilities) return null;
  if (!(cause instanceof ManagerError) || cause.code !== 'agent_endpoint_unavailable') return null;
  if (capabilities.selectionPolicy === 'pinned') return null;
  if (capabilities.endpointSource !== 'product_default') return null;
  if (capabilities.configuredEndpoint) return null;
  return capabilities.availableAlternatives.find(a => a.available && a.agentId === 'antigravity') ?? null;
}

async function call<T>(token: string | undefined, path: string, init: RequestInit = {}, hostId?: string | null): Promise<T> {
  const res = await fetch(loopxApiPath(path, hostId), {
    ...init,
    headers: { Authorization: `Bearer ${token ?? ''}`, ...(init.body ? { 'Content-Type': 'application/json' } : {}), ...init.headers },
  });
  const json = await res.json().catch(() => ({})) as Record<string, unknown>;
  if (!res.ok) {
    const code = typeof json.error_code === 'string' ? json.error_code : `http_${res.status}`;
    throw new ManagerError(res.status, code, typeof json.error === 'string' ? json.error : `HTTP ${res.status}`, json);
  }
  return json as T;
}

function modelFields(choice?: ModelChoice) {
  return choice ? {
    agent_id: choice.endpoint,
    ...(choice.model && { agent_model_id: choice.model }),
    ...(choice.effort && { agent_reasoning_effort: choice.effort }),
  } : {};
}

/** Resume (or create) the person's manager session. Idempotent on the core. */
export async function openManagerSession(
  token: string | undefined,
  signal?: AbortSignal,
  agentId?: string,
  hostContainer: 'antigravity' | null = detectStewardHostContainer(),
  choice?: ModelChoice,
): Promise<ManagerSessionSnapshot & { sessionId: string }> {
  const created = await call<{ session_id: string; session?: unknown; history?: unknown }>(token, '/api/loopx/api/chat/sessions', {
    method: 'POST',
    headers: agentId || choice ? undefined : {
      'X-LoopX-Manager-Tail': String(DEFAULT_MANAGER_HISTORY_LIMIT),
      ...(hostContainer && { 'X-LoopX-Host-Container': hostContainer }),
    },
    body: JSON.stringify({ context_kind: 'manager', ...(agentId && { agent_id: agentId }), ...modelFields(choice) }),
    signal,
  });
  if (!created.session_id) throw new ManagerError(502, 'bad_session_answer', 'the core did not name the manager session');
  const openingChannel = created.session == null ? undefined : requireManagerChannel(created.session, created.session_id);
  if (created.history !== undefined) {
    const page = objectRow(created.history);
    const active = parseManagerActiveTurn(created.session_id, page);
    if (agentId || !openingChannel || openingChannel === 'manager'
        || !isManagerTail(created.session_id, page, active)
        || objectRow(page.session).channel_id !== openingChannel) {
      throw new ManagerError(409, 'wrong_manager_session', 'The original manager conversation is unavailable.');
    }
    return { sessionId: created.session_id, ...parseSessionPage(created.session_id, page, active) };
  }
  const snapshot = await readManagerSessionSnapshot(token, created.session_id, signal, { openingChannel });
  return {
    sessionId: created.session_id,
    ...snapshot,
  };
}

function requireManagerChannel(raw: unknown, sessionId: string, expected?: string): string {
  const session = objectRow(raw);
  const channel = session.channel_id;
  if (session.session_id !== sessionId || session.goal_id !== 'loopx-manager'
      || session.status === 'closed' || session.managed_agent_id != null
      || typeof channel !== 'string' || !channel.trim() || expected && channel !== expected) {
    throw new ManagerError(409, 'wrong_manager_session', 'The original manager conversation is unavailable.');
  }
  return channel;
}

function requireGoalCoordinator(raw: unknown, sessionId: string, goalId: string) {
  const session = objectRow(raw);
  if (session.session_id !== sessionId || session.goal_id !== goalId
    || session.channel_id !== 'goal.' + goalId || session.managed_agent_id != null) {
    throw new ManagerError(409, 'wrong_goal_session', 'The original Goal conversation is unavailable.');
  }
}

/** A Goal steward coordinates registered members. No worker selection, portfolio fallback or host override. */
export async function openGoalStewardSession(token: string | undefined, goalId: string, signal?: AbortSignal, choice?: ModelChoice) {
  if (!goalId.trim()) throw new ManagerError(400, 'missing_goal', 'Select a Goal.');
  const opened = await call<Record<string, unknown>>(token, '/api/loopx/api/chat/sessions', {
    method: 'POST', body: JSON.stringify({ context_kind: 'goal', goal_id: goalId, ...modelFields(choice) }), signal,
  });
  const sessionId = opened.session_id;
  if (typeof sessionId !== 'string' || !sessionId || opened.goal_id !== goalId || opened.context_kind !== 'goal') {
    throw new ManagerError(409, 'wrong_goal_session', 'The original Goal conversation is unavailable.');
  }
  requireGoalCoordinator(opened.session, sessionId, goalId);
  const snapshot = await readManagerSessionSnapshot(token, sessionId, signal, { goalId });
  return {sessionId, ...snapshot, historyPage: snapshot.historyPage ?? null};
}

function readAppSteward(token: string | undefined, signal?: AbortSignal, hostId?: string | null) {
  return call<Record<string, unknown>>(token, '/api/loopx/api/chat/app-steward', { signal, cache: 'no-store' }, hostId);
}

// Local recovery can edit the machine runtime. An original conversation has its
// own executor, and a failed source lookup does not establish local ownership.
export async function requireLocalSteward(token: string | undefined, signal?: AbortSignal, hostId?: string | null) {
  const target = await readAppSteward(token, signal, hostId);
  if (target.ok !== true || target.binding_id !== null || target.session_id !== null) {
    throw new ManagerError(409, 'wrong_manager_session', 'The original manager conversation is unavailable.');
  }
}

/** Read local Steward policy and adapter readiness for recovery and permission changes. */
export async function readManagerCapabilities(
  token: string | undefined,
  failedAgentId?: string | null,
  signal?: AbortSignal,
  hostContainer: 'antigravity' | null = detectStewardHostContainer(),
  hostId?: string | null,
): Promise<ManagerCapabilities | null> {
  try {
    await requireLocalSteward(token, signal, hostId);
    const raw = await call<Record<string, unknown>>(token, '/api/loopx/api/chat/capabilities', {
      headers: hostContainer ? { 'X-LoopX-Host-Container': hostContainer } : undefined,
      signal, cache: 'no-store',
    }, hostId);
    if (raw.ok === false) return null;
    const manager = objectRow(raw.manager);
    const binding = objectRow(manager.channel_binding);
    const runtimeProfile = managerRuntimeProfile(manager);
    const selectionPolicy = binding.selection_policy === 'preferred' || binding.selection_policy === 'pinned' || binding.selection_policy === 'flexible'
      ? binding.selection_policy : null;
    const endpointSource = typeof binding.executor_endpoint_source === 'string' && binding.executor_endpoint_source
      ? binding.executor_endpoint_source : null;
    const configuredEndpoint = typeof binding.configured_endpoint === 'string' && binding.configured_endpoint
      ? binding.configured_endpoint : null;
    const selectedAgentId = typeof binding.executor_endpoint === 'string' && binding.executor_endpoint ? binding.executor_endpoint : (failedAgentId ?? null);
    const eligibleEndpoints = Array.isArray(binding.eligible_endpoints)
      ? binding.eligible_endpoints.filter((x): x is string => typeof x === 'string' && x.length > 0) : [];
    const adapters = parseChatAdapters(raw.adapters, runtimeProfile);
    const excluded = failedAgentId ?? selectedAgentId;
    const availableAlternatives = selectionPolicy === 'pinned'
      ? []
      : adapters.filter(a => a.available && a.agentId !== excluded && (selectionPolicy !== 'flexible' || eligibleEndpoints.includes(a.agentId)));
    return { selectedAgentId, runtimeProfile, selectionPolicy, endpointSource, configuredEndpoint, eligibleEndpoints, adapters, availableAlternatives };
  } catch {
    return null;
  }
}

// Capture the whole document revision before checking eligibility. The runtime's own
// configuration_revision omits concurrent changes to the executor namespace.
export async function readStewardPermissionSource(token: string | undefined, hostId: string | null, signal: AbortSignal) {
  const { revision, status, ok } = await call<{ revision?: unknown; status?: string; ok?: boolean }>(
    token, '/api/loopx/api/chat/machine-configuration', { signal, cache: 'no-store' }, hostId);
  if (ok === false || typeof revision !== 'string' || !revision.trim() || status === 'invalid') return null;
  const caps = await readManagerCapabilities(token, null, signal, undefined, hostId);
  return caps?.runtimeProfile ? { revision, hostId, caps } : null;
}

export async function applyMachineNamespace(token: string | undefined, namespace: string, namespaceConfiguration: Record<string, unknown>, signal?: AbortSignal,
  source?: { revision: string; hostId: string | null }): Promise<{ transactionId: string | null } | null> {
  const preview = await call<{ ok?: boolean; plan_revision?: unknown; current_revision?: unknown }>(token, '/api/loopx/api/chat/machine-configuration/preview', {
    method: 'POST',
    body: JSON.stringify({ namespace, operation: 'upsert', namespace_configuration: namespaceConfiguration }),
    signal,
  }, source?.hostId);
  if (preview.ok === false || (source && preview.current_revision !== source.revision)) return null;
  const revision = typeof preview.plan_revision === 'string' ? preview.plan_revision : '';
  if (!revision.trim()) return null;
  signal?.throwIfAborted();
  const applied = await call<{ transaction_id?: unknown; rollback_id?: unknown; ok?: boolean; status?: string; action?: string }>(token, '/api/loopx/api/chat/machine-configuration/apply', {
    method: 'POST',
    body: JSON.stringify({ namespace, operation: 'upsert', namespace_configuration: namespaceConfiguration, expected_plan_revision: revision }),
    signal,
  }, source?.hostId);
  if (applied.ok === false) return null;
  for (const transactionId of [applied.transaction_id, applied.rollback_id]) {
    if (typeof transactionId === 'string' && transactionId.trim()) return { transactionId };
  }
  // An idempotent save still needs the caller's verified readback. It has no rollback id.
  return source && namespace === 'steward_executor' && applied.ok === true
    && applied.status === 'unchanged' && applied.action === 'unchanged' ? { transactionId: null } : null;
}

async function rollbackMachineTransaction(token: string | undefined, transactionId: string): Promise<void> {
  try {
    const preview = await call<{ rollback_allowed?: unknown; plan_revision?: unknown }>(token, '/api/loopx/api/chat/machine-configuration/rollback', {
      method: 'POST',
      body: JSON.stringify({ transaction_id: transactionId, execute: false }),
    });
    const revision = typeof preview.plan_revision === 'string' ? preview.plan_revision : '';
    if (!revision || preview.rollback_allowed === false) return;
    await call(token, '/api/loopx/api/chat/machine-configuration/rollback', {
      method: 'POST',
      body: JSON.stringify({ transaction_id: transactionId, execute: true, expected_plan_revision: revision }),
    });
  } catch {
    // Best-effort rollback so the original session open error still surfaces.
  }
}

export async function setStewardRuntimeProfile(token: string | undefined, profile: StewardRuntimeProfile, signal?: AbortSignal,
  source?: { revision: string; hostId: string | null }): Promise<string> {
  await requireLocalSteward(token, signal, source?.hostId);
  signal?.throwIfAborted();
  const result = await applyMachineNamespace(token, 'manager_runtime', {
    schema_version: 'manager_runtime_profile_v0', runtime_profile: profile,
  }, signal, source);
  if (!result?.transactionId) throw new ManagerError(409, 'manager_runtime_unconfirmed', 'Unconfirmed Steward profile change.');
  return result.transactionId;
}

export async function restoreTrustedOwnerProfile(token: string | undefined, signal?: AbortSignal) {
  await setStewardRuntimeProfile(token, 'trusted_owner', signal);
}

/** Switch the steward to an available Agent and open its session; roll back runtime profile if opening fails. */
export async function switchManagerAgent(
  token: string | undefined,
  agentId: string,
  capabilities?: ManagerCapabilities | null,
  signal?: AbortSignal,
): Promise<ManagerSessionSnapshot & { sessionId: string }> {
  let runtimeTransactionId: string | null = null;
  const selected = capabilities?.availableAlternatives.find(row => row.agentId === agentId);
  if (requiresRestrictedProfile(capabilities?.runtimeProfile ?? null, selected)) {
    runtimeTransactionId = await setStewardRuntimeProfile(token, 'restricted', signal);
  } else {
    await requireLocalSteward(token, signal);
  }

  try {
    return await openManagerSession(token, signal, agentId);
  } catch (cause) {
    // Only roll back when a configuration transaction was confirmed and attributable to this switch.
    // Core guards rollback by expected plan revision, preserving newer user settings.
    if (runtimeTransactionId) {
      await rollbackMachineTransaction(token, runtimeTransactionId);
    }
    throw cause;
  }
}

const TERMINAL_TURN_STATUSES = new Set(['completed', 'failed', 'cancelled', 'interrupted', 'timed_out']);

/** Canonical proxy path for one manager turn's SSE event stream. */
export function buildManagerTurnEventsPath(sessionId: string, turnId: string): string {
  return loopxApiPath(`/api/loopx/api/chat/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/events`);
}

function parseTimestampIso(raw: unknown): string | null {
  if (typeof raw === 'number' && Number.isFinite(new Date(raw).getTime())) return new Date(raw).toISOString();
  if (typeof raw === 'string' && raw.trim()) {
    const ms = Date.parse(raw);
    return Number.isFinite(ms) ? new Date(ms).toISOString() : null;
  }
  return null;
}

/**
 * Derive an attachable active turn from a Core session snapshot (`active_turn` and/or
 * `session.active_turn_id`), excluding terminal turn statuses.
 */
export function parseManagerActiveTurn(sessionId: string, raw: unknown): ManagerActiveTurn | null {
  if (typeof raw !== 'object' || raw === null) return null;
  const snapshot = raw as Record<string, unknown>;
  const rawActive = typeof snapshot.active_turn === 'object' && snapshot.active_turn !== null
    ? snapshot.active_turn as Record<string, unknown>
    : null;
  const rawSession = typeof snapshot.session === 'object' && snapshot.session !== null
    ? snapshot.session as Record<string, unknown>
    : null;

  if (rawActive) {
    const turnId = typeof rawActive.turn_id === 'string' ? rawActive.turn_id.trim() : '';
    if (turnId) {
      const status = typeof rawActive.status === 'string' && rawActive.status.trim()
        ? rawActive.status.trim().toLowerCase()
        : 'running';
      if (TERMINAL_TURN_STATUSES.has(status)) return null;
      const rawEvents = typeof rawActive.events_path === 'string' && rawActive.events_path.trim()
        ? rawActive.events_path.trim()
        : typeof rawActive.events_url === 'string' && rawActive.events_url.trim()
          ? rawActive.events_url.trim()
          : '';
      const eventsPath = rawEvents ? proxyPathOfCorePath(rawEvents) : buildManagerTurnEventsPath(sessionId, turnId);
      const startedAt = parseTimestampIso(rawActive.started_at) ?? parseTimestampIso(rawActive.created_at);
      return { turnId, status, eventsPath, startedAt };
    }
  }

  if (rawSession) {
    const turnId = typeof rawSession.active_turn_id === 'string' ? rawSession.active_turn_id.trim() : '';
    if (turnId) {
      const sessionStatus = typeof rawSession.status === 'string' ? rawSession.status.trim().toLowerCase() : '';
      if (TERMINAL_TURN_STATUSES.has(sessionStatus)) return null;
      return {
        turnId,
        status: sessionStatus === 'interrupting' ? 'interrupting' : 'running',
        eventsPath: buildManagerTurnEventsPath(sessionId, turnId),
        startedAt: null,
      };
    }
  }

  return null;
}

export function parseManagerHistoryPage(raw: unknown): ManagerHistoryPage | null {
  if (typeof raw !== 'object' || raw === null) return null;
  const page = raw as Record<string, unknown>;
  const total = typeof page.total === 'number' && Number.isInteger(page.total) && page.total >= 0 ? page.total : null;
  const offset = typeof page.offset === 'number' && Number.isInteger(page.offset) && page.offset >= 0 ? page.offset : null;
  if (total === null || offset === null) return null;
  const prevCursor = typeof page.prev_cursor === 'string' && page.prev_cursor.trim() ? page.prev_cursor.trim() : null;
  const nextCursor = typeof page.next_cursor === 'string' && page.next_cursor.trim() ? page.next_cursor.trim() : null;
  const order = page.order === 'tail' ? 'tail' : 'forward';
  return { total, offset, prevCursor, nextCursor, order };
}

export interface ManagerHistoryGap {
  /** Contiguous older messages already expanded before a disjoint tail refresh. */
  prefixMessages: ManagerMessage[];
  /** Pagination state of `prefixMessages`, restored once the gap bridges back into it. */
  prefixHistoryPage: ManagerHistoryPage | null;
}

export interface ManagerHistoryReconcileResult {
  messages: ManagerMessage[];
  historyPage: ManagerHistoryPage | null;
  gap: ManagerHistoryGap | null;
  expandedOlder: boolean;
}

/**
 * Merge a freshly fetched latest window into an already-expanded Steward history without
 * duplicating overlapping rows or losing older pages loaded earlier in this session.
 */
export function mergeManagerMessages(
  existing: readonly ManagerMessage[] | null,
  latest: readonly ManagerMessage[],
): ManagerMessage[] {
  if (!existing || existing.length === 0) return [...latest];
  if (latest.length === 0) return [];
  const firstLatestId = latest[0]?.id;
  if (!firstLatestId) return [...latest];
  const overlapIdx = existing.findIndex(item => item.id === firstLatestId);
  if (overlapIdx < 0) return [...latest];
  if (overlapIdx === 0) return [...latest];
  const latestIds = new Set(latest.map(item => item.id).filter(Boolean));
  const preservedOlder = existing.slice(0, overlapIdx).filter(item => !item.id || !latestIds.has(item.id));
  return [...preservedOlder, ...latest];
}

function newerControl(candidate: ManagerDelegation, current: ManagerDelegation): boolean {
  const revision = current.requestRevision ?? 1;
  return !!candidate.requestRevision && (candidate.requestRevision > revision
    || (candidate.requestRevision === revision && !!candidate.requestCancelled && !current.requestCancelled));
}

/** Prepend an older history page ahead of currently displayed messages without duplicates. */
export function prependOlderManagerMessages(
  older: readonly ManagerMessage[],
  current: readonly ManagerMessage[] | null,
): ManagerMessage[] {
  if (!current || current.length === 0) return [...older];
  if (older.length === 0) return [...current];
  const currentIds = new Set(current.map(item => item.id).filter(Boolean));
  const uniqueOlder = older.filter(item => !item.id || !currentIds.has(item.id));
  return reconcileDelegationControls([...uniqueOlder, ...current]);
}

// Foreground reads and older pages can finish out of order. Only the original
// Turn and recipient can supply a newer control for the same request.
function reconcileDelegationControls(
  messages: ManagerMessage[],
  previous?: readonly ManagerMessage[] | null,
): ManagerMessage[] {
  if (!messages.some(message => message.delegations?.length)) return messages;
  const controls = new Map<string, ManagerDelegation>();
  for (const page of [messages, previous]) {
    for (const message of page ?? []) {
      for (const item of message.delegations ?? []) {
        if (!message.turnId || !item.requestRevision) continue;
        const key = delegationKey(message, item);
        const prior = controls.get(key);
        if (!prior || newerControl(item, prior)) controls.set(key, item);
      }
    }
  }
  if (!controls.size) return messages;
  return messages.map(message => {
    if (!message.delegations) return message;
    const delegations = message.delegations.map(item => {
      const control = controls.get(delegationKey(message, item));
      if (!control || !newerControl(control, item)) return item;
      // Cancellation does not settle a return that was already in flight.
      return control.requestRevision === (item.requestRevision ?? 1)
        ? { ...item, requestCancelled: true, returnedRevision: undefined, resultKey: undefined }
        : control;
    });
    return { ...message, delegations };
  });
}

function appendUniqueMessages(
  prefix: readonly ManagerMessage[],
  suffix: readonly ManagerMessage[],
): ManagerMessage[] {
  if (prefix.length === 0) return [...suffix];
  if (suffix.length === 0) return [...prefix];
  const prefixIds = new Set(prefix.map(item => item.id).filter(Boolean));
  const uniqueSuffix = suffix.filter(item => !item.id || !prefixIds.has(item.id));
  return [...prefix, ...uniqueSuffix];
}

function findOverlapIndex(
  haystack: readonly ManagerMessage[],
  needleFirst: ManagerMessage | undefined,
): number {
  const id = needleFirst?.id;
  if (!id) return -1;
  return haystack.findIndex(item => item.id === id);
}

/**
 * Reconcile a newly fetched latest tail snapshot against the currently displayed Steward history.
 * - Overlapping windows preserve already-expanded older messages seamlessly.
 * - Disjoint windows (more than one full page of new messages while away) retain the expanded
 *   older prefix AND adopt the incoming tail's `prevCursor` so the user can backfill the gap
 *   in exact chronological order without losing earlier messages or the load-earlier control.
 */
export function reconcileManagerSnapshot(state: {
  existing: readonly ManagerMessage[] | null;
  currentHistoryPage: ManagerHistoryPage | null;
  gap: ManagerHistoryGap | null;
  expandedOlder: boolean;
  snapshotMessages: readonly ManagerMessage[];
  snapshotHistoryPage: ManagerHistoryPage | null;
}): ManagerHistoryReconcileResult {
  const { existing, currentHistoryPage, gap, expandedOlder, snapshotHistoryPage } = state;
  const snapshotMessages = reconcileDelegationControls([...state.snapshotMessages], existing);
  if (!expandedOlder || !existing || existing.length === 0) {
    return {
      messages: snapshotMessages,
      historyPage: snapshotHistoryPage,
      gap: null,
      expandedOlder: false,
    };
  }
  if (snapshotMessages.length === 0) {
    return {
      messages: [],
      historyPage: snapshotHistoryPage,
      gap: null,
      expandedOlder: false,
    };
  }

  if (gap) {
    const prefix = gap.prefixMessages;
    const currentTail = existing.slice(prefix.length);
    const prefixOverlap = findOverlapIndex(prefix, snapshotMessages[0]);
    if (prefixOverlap >= 0) {
      return {
        messages: mergeManagerMessages(prefix, snapshotMessages),
        historyPage: gap.prefixHistoryPage,
        gap: null,
        expandedOlder: true,
      };
    }
    const prefixStartInLatest = findOverlapIndex(snapshotMessages, prefix[0]);
    if (prefixStartInLatest >= 0) {
      return {
        messages: snapshotMessages,
        historyPage: snapshotHistoryPage,
        gap: null,
        expandedOlder: true,
      };
    }
    const tailOverlap = findOverlapIndex(currentTail, snapshotMessages[0]);
    if (tailOverlap >= 0) {
      const mergedTail = mergeManagerMessages(currentTail, snapshotMessages);
      return {
        messages: appendUniqueMessages(prefix, mergedTail),
        historyPage: currentHistoryPage,
        gap,
        expandedOlder: true,
      };
    }
    const tailStartInLatest = findOverlapIndex(snapshotMessages, currentTail[0]);
    if (tailStartInLatest >= 0) {
      return {
        messages: appendUniqueMessages(prefix, snapshotMessages),
        historyPage: snapshotHistoryPage,
        gap,
        expandedOlder: true,
      };
    }
    // Latest jumped ahead of the previous disjoint tail too: keep the original expanded prefix
    // and adopt the newest window's prevCursor so one contiguous cursor chain backfills everything.
    if (snapshotHistoryPage?.prevCursor) {
      return {
        messages: appendUniqueMessages(prefix, snapshotMessages),
        historyPage: snapshotHistoryPage,
        gap,
        expandedOlder: true,
      };
    }
    return {
      messages: snapshotMessages,
      historyPage: snapshotHistoryPage,
      gap: null,
      expandedOlder: false,
    };
  }

  const overlapIdx = findOverlapIndex(existing, snapshotMessages[0]);
  if (overlapIdx >= 0) {
    return {
      messages: mergeManagerMessages(existing, snapshotMessages),
      historyPage: currentHistoryPage,
      gap: null,
      expandedOlder: true,
    };
  }
  const existingStartInLatest = findOverlapIndex(snapshotMessages, existing[0]);
  if (existingStartInLatest >= 0) {
    return {
      messages: snapshotMessages,
      historyPage: snapshotHistoryPage,
      gap: null,
      expandedOlder: true,
    };
  }

  // Disjoint tail window: preserve the expanded history prefix and expose the incoming prevCursor
  // so the operator can bridge the gap without losing already-expanded messages.
  if (snapshotHistoryPage?.prevCursor) {
    const prefixMessages = [...existing];
    return {
      messages: appendUniqueMessages(prefixMessages, snapshotMessages),
      historyPage: snapshotHistoryPage,
      gap: { prefixMessages, prefixHistoryPage: currentHistoryPage },
      expandedOlder: true,
    };
  }

  return {
    messages: snapshotMessages,
    historyPage: snapshotHistoryPage,
    gap: null,
    expandedOlder: false,
  };
}

/**
 * Apply an older page fetched via `loadOlderManagerHistory`.
 * When filling a disjoint gap created by a large foreground jump, splice the older page right
 * before the disjoint tail and close the gap once it bridges back into `gap.prefixMessages`.
 */
export function applyOlderManagerHistoryPage(state: {
  current: readonly ManagerMessage[] | null;
  gap: ManagerHistoryGap | null;
  olderMessages: readonly ManagerMessage[];
  olderHistoryPage: ManagerHistoryPage | null;
}): ManagerHistoryReconcileResult {
  const { current, gap, olderMessages, olderHistoryPage } = state;
  if (!gap) {
    return {
      messages: prependOlderManagerMessages(olderMessages, current),
      historyPage: olderHistoryPage,
      gap: null,
      expandedOlder: true,
    };
  }

  const prefix = gap.prefixMessages;
  const currentTail = current ? current.slice(prefix.length) : [];
  const prefixOverlap = findOverlapIndex(prefix, olderMessages[0]);
  if (prefixOverlap >= 0) {
    const bridgedPrefix = mergeManagerMessages(prefix, olderMessages);
    return {
      messages: prependOlderManagerMessages(bridgedPrefix, currentTail),
      historyPage: gap.prefixHistoryPage,
      gap: null,
      expandedOlder: true,
    };
  }

  const prefixStartInOlder = findOverlapIndex(olderMessages, prefix[0]);
  if (prefixStartInOlder >= 0) {
    return {
      messages: prependOlderManagerMessages(olderMessages, currentTail),
      historyPage: olderHistoryPage,
      gap: null,
      expandedOlder: true,
    };
  }

  // Even if `olderMessages` reached offset 0 without overlapping (e.g. truncated prefix), close the gap.
  if (!olderHistoryPage?.prevCursor) {
    return {
      messages: prependOlderManagerMessages(olderMessages, currentTail),
      historyPage: olderHistoryPage,
      gap: null,
      expandedOlder: true,
    };
  }

  const extendedTail = prependOlderManagerMessages(olderMessages, currentTail);
  return {
    messages: appendUniqueMessages(prefix, extendedTail),
    historyPage: olderHistoryPage,
    gap,
    expandedOlder: true,
  };
}

export function managerHistoryQuery(options: { limit?: number; cursor?: string | null }) {
  const limit = Math.max(1, Math.min(200, Math.floor(options.limit ?? DEFAULT_MANAGER_HISTORY_LIMIT)));
  const cursor = options.cursor?.trim() || null;
  const params = new URLSearchParams({ message_limit: String(limit), message_order: 'tail' });
  if (cursor) params.set('message_cursor', cursor);
  return params;
}

/** Read the stored conversation and any currently running turn from `GET /api/chat/sessions/:id`. */
export async function readManagerSessionSnapshot(
  token: string | undefined,
  sessionId: string,
  signal?: AbortSignal,
  options: { limit?: number; cursor?: string | null; goalId?: string; afterTurnId?: string | null; openingChannel?: string } = {},
): Promise<ManagerSessionSnapshot> {
  const basePath = `/api/loopx/api/chat/sessions/${encodeURIComponent(sessionId)}`;
  const params = managerHistoryQuery(options);
  let snapshot: Record<string, unknown>;
  try {
    snapshot = await call<Record<string, unknown>>(token, `${basePath}?${params}`, {
      signal, ...(options.openingChannel && { priority: 'high' }),
    });
  } catch (cause) {
    // Older Core services predating `message_order=tail` return HTTP 400; fall back gracefully once.
    if (!params.has('message_cursor') && cause instanceof ManagerError && cause.status === 400) {
      snapshot = await call<Record<string, unknown>>(token, basePath, { signal });
    } else {
      throw cause;
    }
  }
  if (options.goalId) requireGoalCoordinator(snapshot.session, sessionId, options.goalId);
  const active = parseManagerActiveTurn(sessionId, snapshot);
  if (!options.goalId && (options.openingChannel || objectRow(snapshot.session).goal_id === 'loopx-manager')) {
    const channel = requireManagerChannel(snapshot.session, sessionId, options.openingChannel);
    // Older paged Core versions lack the private marker. Re-check the selected
    // original through the read-only entry, never by opening another session.
    if (channel !== 'manager' && !tailMarker(snapshot)) {
      const target = await readAppSteward(token, signal);
      if (snapshot.manager_tail !== undefined || target.ok !== true || target.session_id !== sessionId
          || typeof target.binding_id !== 'string' || !target.binding_id.trim()) {
        throw new ManagerError(409, 'wrong_manager_session', 'The original manager conversation is unavailable.');
      }
    }
  }
  if (options.afterTurnId !== undefined && active && active.turnId !== options.afterTurnId
    && (options.goalId ? active.eventsPath !== buildManagerTurnEventsPath(sessionId, active.turnId)
      : !isManagerTail(sessionId, snapshot, active))) {
    throw new ManagerError(409, 'wrong_manager_session', 'The original manager conversation is unavailable.');
  }
  return parseSessionPage(sessionId, snapshot, active, options.goalId);
}

/** Passive reads must never negotiate an older Core down to unbounded history. */
export async function refreshManagerTail(
  token: string | undefined, sessionId: string, signal: AbortSignal, known?: string,
): Promise<ManagerSessionSnapshot | null> {
  const path = `/api/loopx/api/chat/sessions/${encodeURIComponent(sessionId)}?${managerHistoryQuery({})}`;
  const snapshot = await call<Record<string, unknown>>(token, path, {
    signal, cache: 'no-store', headers: known ? { 'X-LoopX-If-Manager-Tail': known } : {},
  });
  if (known && snapshot.ok === true && snapshot.session_id === sessionId && snapshot.unchanged_manager_tail === known) return null;
  const active = parseManagerActiveTurn(sessionId, snapshot);
  return isManagerTail(sessionId, snapshot, active) ? parseSessionPage(sessionId, snapshot, active) : null;
}

function isManagerTail(sessionId: string, snapshot: Record<string, unknown>, active: ManagerActiveTurn | null): boolean {
  const session = snapshot.session as Record<string, unknown> | null;
  if (snapshot.ok !== true || session?.session_id !== sessionId
    || session.managed_agent_id != null || session.status === 'closed' || !Array.isArray(snapshot.messages)
    || snapshot.messages.length > DEFAULT_MANAGER_HISTORY_LIMIT) return false;
  // Only Core can identify the selected private steward. The literal local
  // channel is also available on older paged services without read hints.
  if (session.channel_id !== 'manager' && (session.goal_id !== 'loopx-manager' || !tailMarker(snapshot))) return false;
  return !active || ((session.active_turn_id == null || session.active_turn_id === active.turnId)
    && active.eventsPath === buildManagerTurnEventsPath(sessionId, active.turnId));
}

function tailMarker(snapshot: Record<string, unknown>): string | undefined {
  const marker = snapshot.manager_tail;
  return typeof marker === 'string' && /^[a-f0-9]{64}$/.test(marker) ? marker : undefined;
}

export function sessionSteering(session: Record<string, unknown>) {
  return session.steering === true ? { images: session.steering_images === true } : undefined;
}

/** A persisted request for the next turn can differ from the previous adapter observation. */
function managerModelSettings(session: Record<string, unknown>) {
  const text = (value: unknown) => typeof value === 'string' ? value.trim() : '';
  const endpoint = text(session.executor_endpoint_id) || text(session.agent_id);
  const steering = sessionSteering(session);
  const observed = { endpoint, model: text(session.agent_model_id), effort: text(session.agent_reasoning_effort) };
  const runtime = objectRow(session.manager_runtime);
  const runtimeProfile = session.goal_id === 'loopx-manager' && session.channel_id === 'manager' && runtime.status === 'ready'
    ? managerRuntimeProfile({ runtime }) : null;
  const model = text(session.requested_agent_model_id) || observed.model;
  const effort = text(session.requested_agent_reasoning_effort) || (model === observed.model ? observed.effort : '');
  const rawAllocation = objectRow(session.manager_executor_allocation);
  const allocationEndpoint = text(rawAllocation.executor_endpoint);
  const allocationConfigured = text(rawAllocation.configured_endpoint);
  const allocationReason = text(rawAllocation.allocation_reason);
  const allocation = allocationEndpoint ? {
    executorEndpoint: allocationEndpoint,
    configuredEndpoint: allocationConfigured || null,
    ...(allocationReason && { allocationReason }),
  } : undefined;
  return {
    selection: { endpoint, model, effort }, observed,
    ...(allocation && { allocation }),
    ...(runtimeProfile && { runtimeProfile }),
    ...(steering && { steering }),
    supported: session.model_settings_supported === true,
    original: session.goal_id === 'loopx-manager' && session.channel_id !== 'manager',
  };
}

/** Confirm a request for this exact session. A machine transaction cannot prove this. */
export async function requestManagerModel(
  token: string | undefined, hostId: string | null, id: string, next: ModelChoice, signal: AbortSignal,
): Promise<{ applied: boolean; observedOnFailure?: string }> {
  const path = '/api/loopx/api/chat/sessions/' + encodeURIComponent(id);
  type Reply = { ok?: boolean; session?: Record<string, unknown> };
  try {
    const reply = await call<Reply>(token, path + '/model-settings', {
      method: 'POST', signal,
      body: JSON.stringify({ agent_model_id: next.model, agent_reasoning_effort: next.effort || null }),
    }, hostId);
    const saved = reply.session && managerModelSettings(reply.session).selection;
    if (reply.ok === true && reply.session?.session_id === id && saved?.model === next.model
        && (!saved.endpoint || saved.endpoint === next.endpoint) && (!next.effort || saved.effort === next.effort)) {
      return { applied: true };
    }
  } catch (error) {
    if (error instanceof ManagerError && (error.status === 404 || error.status === 405
        || (error.status === 424 && error.code === 'unsupported_configuration'))) return { applied: false };
  }
  signal.throwIfAborted();
  const actual = await call<Reply>(token, path, { method: 'GET', signal }, hostId).catch(() => null);
  const session = actual?.session;
  return { applied: false, observedOnFailure: session?.session_id === id ? managerModelSettings(session).observed.model : '' };
}

function parseSessionPage(sessionId: string, snapshot: Record<string, unknown>, activeTurn: ManagerActiveTurn | null, goalId?: string): ManagerSessionSnapshot {
  const marker = tailMarker(snapshot);
  const session = objectRow(snapshot.session);
  const contextUsage = parseContextUsage(session.context_usage);
  return {
    ...(session.session_id === sessionId && { modelSettings: managerModelSettings(session) }),
    ...(marker && { managerTail: marker }),
    messages: parseManagerHistory(snapshot.messages, { goalId, includeImages: true, uploadSessionId: sessionId }),
    activeTurn,
    historyPage: parseManagerHistoryPage(snapshot.message_page),
    ...(contextUsage ? { contextUsage } : {}),
  };
}

/** Load one older page of stored Steward messages using the `prevCursor` from the previous read. */
export async function loadOlderManagerHistory(
  token: string | undefined,
  sessionId: string,
  cursor: string,
  signal?: AbortSignal,
  limit = DEFAULT_MANAGER_HISTORY_LIMIT,
  goalId?: string,
): Promise<{ messages: ManagerMessage[]; historyPage: ManagerHistoryPage | null }> {
  const snapshot = await readManagerSessionSnapshot(token, sessionId, signal, { limit, cursor, goalId });
  return { messages: snapshot.messages, historyPage: snapshot.historyPage };
}

function chatImages(raw: unknown): ChatImage[] {
  if (!Array.isArray(raw)) return [];
  return raw.slice(0, MAX_STEWARD_IMAGES).flatMap(row => {
    const data = row?.data_url;
    if (typeof data !== 'string' || data.length > 7_000_000
      || !/^data:image\/(?:png|jpeg|gif|webp);base64,[a-zA-Z0-9+/=]+$/.test(data)) return [];
    return [{ data_url: data, name: typeof row.name === 'string' ? row.name.slice(0, 180) : '' }];
  });
}

function chatUploads(raw: unknown, sessionId: string): ChatUpload[] {
  if (!Array.isArray(raw)) return [];
  return raw.slice(0, MAX_STEWARD_UPLOADS).flatMap(row => {
    const value = objectRow(row);
    if (typeof value.id !== 'string' || !/^[a-f0-9]{24,32}$/.test(value.id)
      || typeof value.name !== 'string' || !value.name || Array.from(value.name).length > 180
      || typeof value.mime_type !== 'string' || !/^[\w!#$&^.+-]{1,64}\/[\w!#$&^.+-]{1,128}$/.test(value.mime_type)
      || typeof value.size !== 'number' || !Number.isSafeInteger(value.size) || value.size <= 0
      || value.size > MAX_STEWARD_UPLOAD_BYTES
      || value.download_url !== `/api/chat/sessions/${encodeURIComponent(sessionId)}/uploads/${value.id}`) return [];
    return [{ id: value.id, name: value.name, mime_type: value.mime_type, size: value.size,
      download_url: value.download_url }];
  });
}

function delegationKey(message: ManagerMessage, item: ManagerDelegation): string {
  return JSON.stringify([message.turnId, item.goalId, item.requestId, item.agentId]);
}

/** Keep the visible card on the original message when expanding history across a returned result. */
export function managerCardMessages(messages: ManagerMessage[]): ManagerMessage[] {
  const updates = new Map<string, ManagerDelegation>();
  for (const message of messages) {
    if (message.origin !== 'manager_followup') continue;
    for (const item of message.delegations ?? []) updates.set(delegationKey(message, item), item);
  }
  if (!updates.size) return messages;
  return messages.map(message => {
    if (!message.delegations) return message;
    if (message.origin === 'manager_followup') return { ...message, delegations: [] };
    return { ...message, delegations: message.delegations.map(item => updates.get(delegationKey(message, item)) ?? item) };
  });
}

const GIT_HASH_RE = /^[0-9a-f]{40,64}$/;
const GIT_FILE_STATUS_SET = new Set<string>(['A', 'M', 'D', 'R', 'C', 'T', 'U', '?']);

function parseTurnWorktreeSummary(raw: unknown): ManagerTurnWorktreeSummary | undefined {
  const row = objectRow(raw);
  if (row.schema_version !== undefined && row.schema_version !== 'git_turn_changes_v0') return undefined;
  const beforeRef = typeof row.before_ref === 'string' ? row.before_ref : '';
  const afterRef = typeof row.after_ref === 'string' ? row.after_ref : '';
  if (!GIT_HASH_RE.test(beforeRef) || !GIT_HASH_RE.test(afterRef)) return undefined;
  if (!Array.isArray(row.files)) return undefined;
  const files: ManagerTurnChangedFile[] = [];
  for (const item of row.files) {
    const file = objectRow(item);
    if (typeof file.path !== 'string' || !file.path) continue;
    const rawStatus = typeof file.status === 'string' ? file.status : '';
    const status: GitFileStatus = GIT_FILE_STATUS_SET.has(rawStatus) ? (rawStatus as GitFileStatus) : '?';
    files.push({
      path: file.path,
      status,
      added: typeof file.added === 'number' && Number.isFinite(file.added) && file.added >= 0 ? Math.floor(file.added) : 0,
      removed: typeof file.removed === 'number' && Number.isFinite(file.removed) && file.removed >= 0 ? Math.floor(file.removed) : 0,
      ...(file.binary === true ? { binary: true } : {}),
      ...(file.untracked === true ? { untracked: true } : {}),
    });
  }
  const totalFiles = typeof row.total_files === 'number' && Number.isFinite(row.total_files) && row.total_files >= files.length
    ? Math.floor(row.total_files)
    : files.length;
  if (totalFiles <= 0) return undefined;
  return {
    worktreeRel: typeof row.worktree_rel === 'string' ? row.worktree_rel : '',
    branch: typeof row.branch === 'string' && row.branch ? row.branch : null,
    beforeRef,
    afterRef,
    files,
    added: typeof row.added === 'number' && Number.isFinite(row.added) && row.added >= 0
      ? Math.floor(row.added) : files.reduce((sum, f) => sum + f.added, 0),
    removed: typeof row.removed === 'number' && Number.isFinite(row.removed) && row.removed >= 0
      ? Math.floor(row.removed) : files.reduce((sum, f) => sum + f.removed, 0),
    totalFiles,
    truncated: row.truncated === true,
  };
}

export function parseManagerTurnChanges(raw: unknown): ManagerTurnChanges | undefined {
  const main = parseTurnWorktreeSummary(raw);
  if (!main) return undefined;
  const row = objectRow(raw);
  const others = Array.isArray(row.other_worktrees)
    ? row.other_worktrees.map(parseTurnWorktreeSummary).filter((entry): entry is ManagerTurnWorktreeSummary => Boolean(entry))
    : [];
  return others.length ? { ...main, otherWorktrees: others } : main;
}

export function parseManagerHistory(raw: unknown, {
  goalId, includeImages = false, uploadSessionId, preserveAttachmentOnly = false,
}: { goalId?: string; includeImages?: boolean; uploadSessionId?: string; preserveAttachmentOnly?: boolean } = {}): ManagerMessage[] {
  if (!Array.isArray(raw)) return [];
  const out: ManagerMessage[] = [];
  for (const item of raw) {
    if (typeof item !== 'object' || item === null) continue;
    const record = item as Record<string, unknown>;
    const role = record.role === 'user' || record.role === 'agent' || record.role === 'error' ? record.role : null;
    const text = typeof record.text === 'string' ? record.text : '';
    const images = includeImages && role === 'user' ? chatImages(record.attachments) : [];
    const uploads = uploadSessionId && role === 'user' ? chatUploads(record.uploads, uploadSessionId) : [];
    const rawHasAttachments = role === 'user' && (
      chatImages(record.attachments).length > 0
      || (Array.isArray(record.attachments) && record.attachments.some(entry => {
        const mime = objectRow(entry).mime_type;
        return mime === 'text/plain' || mime === 'text/markdown';
      }))
      || (Array.isArray(record.uploads) && record.uploads.length > 0)
    );
    const delivery = objectRow(record.return_delivery);
    const followup = record.origin === 'manager_followup' && delivery.schema_version === 'manager_return_delivery_status_v0';
    const delegations = readDelegations(followup ? delivery : record, goalId);
    const gitChanges = role === 'agent' ? parseManagerTurnChanges(record.git_changes) : undefined;
    if (!role || (!text.trim() && !delegations.length && !images.length && !uploads.length && !gitChanges && !(preserveAttachmentOnly && rawHasAttachments))) continue;
    const reason = record.wait_reason;
    const waitReason = role === 'agent' && record.origin == null && typeof record.turn_id === 'string'
      && record.turn_id && record.message_id === `managed.${record.turn_id}.completed`
      && (reason === 'wait' || reason === 'no_typed_host_result' || reason === 'missing_host_execution_evidence'
        || reason === 'unsupported_host_result_kind') ? reason : undefined;
    const revision = delivery.request_revision === undefined ? 1 : delivery.request_revision;
    const key = delivery.result_key === undefined ? 'conclusion' : delivery.result_key;
    const returnedResult = role === 'agent' && delivery.schema_version === 'manager_return_delivery_status_v0'
      && delivery.phase === 'conclusion' && delivery.status === 'delivered' && !delivery.error
      && typeof key === 'string' && typeof revision === 'number' && Number.isSafeInteger(revision)
      ? {key, revision} : undefined;
    const errorCode = role === 'error' && typeof record.error_code === 'string' && record.error_code.trim()
      ? record.error_code.trim()
      : undefined;
    out.push({
      id: String(record.message_id ?? ''),
      role, text,
      ...(errorCode ? { errorCode } : {}),
      ...(waitReason && { waitReason }),
      ...(delegations.length ? {delegations} : {}),
      ...(returnedResult && {returnedResult}),
      ...(gitChanges ? { gitChanges } : {}),
      ...(images.length ? { images } : {}),
      ...(uploads.length ? { uploads } : {}),
      ...(rawHasAttachments ? { hasAttachments: true as const } : {}),
      ...(followup && delegations.length ? { origin: 'manager_followup' as const } : {}),
      ...(record.origin === 'native_loopx' ? { origin: 'native_loopx' as const } : {}),
      createdAt: typeof record.created_at === 'string' ? record.created_at : null,
      turnId: typeof record.turn_id === 'string' ? record.turn_id : null,
      ...(typeof record.client_ingress_id === 'string' && record.client_ingress_id
        ? { clientIngressId: record.client_ingress_id } : {}),
      ...(record.queue_input_cancelled === true ? { queueInputCancelled: true as const } : {}),
    });
  }
  return out;
}

/** Upload one arbitrary file as raw bytes; the Core never receives a browser path. */
export async function uploadStewardFile(
  token: string | undefined,
  sessionId: string,
  file: File,
  signal?: AbortSignal,
): Promise<ChatUpload> {
  const result = await call<{ upload?: ChatUpload }>(
    token,
    `/api/loopx/api/chat/sessions/${encodeURIComponent(sessionId)}/uploads`,
    {
      method: 'POST',
      signal,
      headers: {
        'X-Filename': encodeURIComponent(file.name || 'upload.bin'),
        'Content-Type': file.type || 'application/octet-stream',
      },
      body: file,
    },
  );
  const [upload] = chatUploads([result.upload], sessionId);
  if (!upload) {
    throw new ManagerError(502, 'bad_upload_answer', 'the Core did not return valid upload metadata');
  }
  return upload;
}

/** Core can echo a prompt in history before it starts. Only the session queue knows what is waiting. */
export async function readManagerQueue(token: string | undefined, sessionId: string, signal: AbortSignal) {
  const page = await call<Record<string, unknown>>(token,
    `/api/loopx/api/chat/sessions/${encodeURIComponent(sessionId)}/queue`, { signal });
  if (page.ok !== true || page.session_id !== sessionId || !Array.isArray(page.turns)) {
    throw new ManagerError(502, 'bad_queue_answer', 'Invalid session queue');
  }
  return page.turns.map(value => {
    const row = objectRow(value);
    if (typeof row.turn_id !== 'string' || !row.turn_id.trim() || typeof row.preview !== 'string') {
      throw new ManagerError(502, 'bad_queue_answer', 'Invalid queued turn');
    }
    return { turnId: row.turn_id, preview: Array.from(row.preview).slice(0, 240).join('') };
  });
}

/** Submit a turn; the core answers 202 with the turn and its event stream. */
export async function sendManagerTurn(
  token: string | undefined, sessionId: string, text: string, clientTurnId: string,
  signal?: AbortSignal, options: { attachments?: ChatImage[]; uploads?: string[]; queue?: boolean } = {},
): Promise<{ turnId: string; eventsPath: string; status?: string }> {
  const accepted = await call<{ ok?: boolean; session_id?: string; turn_id?: string; events_url?: string; status?: string }>(token, `/api/loopx/api/chat/sessions/${encodeURIComponent(sessionId)}/turns`, {
    method: 'POST', signal,
    body: JSON.stringify({
      message: text, client_turn_id: clientTurnId,
      ...(options.queue && { delivery: 'queue' }),
      ...(options.attachments?.length ? { attachments: options.attachments.map((image, i) => ({ ...image, id: clientTurnId + '-' + i })) } : {}),
      ...(options.uploads?.length ? { uploads: options.uploads } : {}),
    }),
  });
  if (typeof accepted.turn_id !== 'string' || !accepted.turn_id.trim() || typeof accepted.events_url !== 'string'
    || !accepted.events_url || accepted.ok === false || (accepted.session_id != null && accepted.session_id !== sessionId)
    || (options.queue && (accepted.ok !== true || accepted.session_id !== sessionId
      || accepted.events_url !== `/api/chat/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(accepted.turn_id)}/events`))) {
    throw new ManagerError(502, 'bad_turn_answer', 'The Core did not confirm this turn');
  }
  return {
    turnId: accepted.turn_id,
    eventsPath: proxyPathOfCorePath(accepted.events_url),
    ...(typeof accepted.status === 'string' ? { status: accepted.status } : {}),
  };
}

/** Ask the running turn to stop. The stream then carries the interrupted turn's terminal event. */
export async function interruptManagerTurn(token: string | undefined, sessionId: string, turnId: string): Promise<void> {
  await call(token, `/api/loopx/api/chat/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/interrupt`, { method: 'POST', body: '{}' });
}

/** The core speaks `/api/...`; the page can only reach it through the workbench proxy's prefix. */
export function proxyPathOfCorePath(path: string): string {
  return path.startsWith('/api/') ? loopxApiPath(`/api/loopx${path}`) : path;
}

export type ManagerEventListener = (event: ManagerEvent) => void;

/** Fold one SSE event into the turn's live state. Unknown kinds become an idle step, shown as text only if they carry a label. */
export function applyManagerEvent(turn: ManagerTurn, event: ManagerEvent): ManagerTurn {
  const payload = event.payload ?? {};
  switch (event.kind) {
    case 'turn.started':
      // Reconnecting to an active turn can supply only its id. The replay
      // supplies the original start rather than the time the page opened.
      return event.createdAt && (!turn.startedAt || Date.parse(event.createdAt) < Date.parse(turn.startedAt))
        ? { ...turn, startedAt: event.createdAt } : turn;
    case 'agent.phase': {
      const label = typeof payload.label === 'string' ? payload.label : '';

      // The core announces each step at least twice (started, completed); consecutive repeats are one step.
      const nextSteps = !label ? turn.steps : turn.steps.length && turn.steps[turn.steps.length - 1] === label ? turn.steps : [...turn.steps, label].slice(-80);
      // A distinct action separates a visible progress note from the next
      // answer. A status update or a chunk of tool output does not.
      if (!payload.step) return { ...turn, steps: nextSteps };
      const workWindow = new WorkStepWindow(LIVE_WORK_LIMIT, turn.workWindow);
      const priorSegments = turn.priorSegments;
      if (!priorSegments?.length) {
        const actions = new Map(turn.workSteps?.map(step => [step.id, step]));
        const inserted = recordManagerWorkStep(actions, payload.step, turn.answer, workWindow);
        return {
          ...turn, steps: nextSteps, workSteps: [...actions.values()], workWindow,
          answer: inserted ? '' : turn.answer,
          ...(workWindow.partial ? { earlierSteps: true } : {}),
        };
      }
      // Share one retention window across all segments so updates to a step that started
      // before a steer stay in its original segment without clearing the post-steer answer.
      const owner = new Map<string, number>();
      const actions = new Map<string, ManagerWorkStep>();
      priorSegments.forEach((segment, index) => {
        for (const step of segment.workSteps) {
          owner.set(step.id, index);
          actions.set(step.id, step);
        }
      });
      const prevActive = turn.workSteps ?? [];
      for (const step of prevActive) {
        owner.set(step.id, -1);
        actions.set(step.id, step);
      }
      const rawStepId = typeof (payload.step as Record<string, unknown>).id === 'string'
        ? (payload.step as Record<string, unknown>).id as string
        : '';
      const existingBucket = rawStepId ? owner.get(rawStepId) : undefined;
      const inserted = recordManagerWorkStep(actions, payload.step, turn.answer, workWindow);
      const nextBuckets: ManagerWorkStep[][] = priorSegments.map(() => []);
      const nextActive: ManagerWorkStep[] = [];
      for (const step of actions.values()) {
        const bucket = owner.get(step.id) ?? -1;
        if (bucket >= 0 && bucket < nextBuckets.length) nextBuckets[bucket]!.push(step);
        else nextActive.push(step);
      }
      const nextPriorSegments = priorSegments.map((segment, index) => {
        const nextWorkSteps = nextBuckets[index]!;
        const evicted = workWindow.partial && nextWorkSteps.length < segment.workSteps.length;
        const unchanged = nextWorkSteps.length === segment.workSteps.length
          && nextWorkSteps.every((step, i) => step === segment.workSteps[i]);
        if (unchanged && (!evicted || segment.earlierSteps)) return segment;
        return {
          ...segment,
          workSteps: nextWorkSteps,
          ...(evicted || segment.earlierSteps ? { earlierSteps: true } : {}),
        };
      });
      const addedActive = existingBucket === undefined && rawStepId !== '' && actions.has(rawStepId);
      const activeEvicted = workWindow.partial && (nextActive.length < prevActive.length || (inserted && !addedActive));
      const steps = existingBucket !== undefined && existingBucket >= 0 ? turn.steps : nextSteps;
      return {
        ...turn,
        priorSegments: nextPriorSegments,
        steps,
        workSteps: nextActive,
        workWindow,
        answer: inserted ? '' : turn.answer,
        ...(activeEvicted || turn.earlierSteps ? { earlierSteps: true } : {}),
      };
    }
    case 'turn.steered': {
      const steer = parseTurnSteerMarker(event, `steer-${(turn.priorSegments?.length ?? 0) + 1}`);
      if (turn.priorSegments?.some(seg => sameTurnSteerMarker(seg.steer, steer))) return turn;
      const steeredAt = steer.createdAt;
      const segment: ManagerTurnSegment = {
        steps: turn.steps,
        workSteps: turn.workSteps ?? [],
        ...(turn.earlierSteps ? { earlierSteps: true } : {}),
        answer: turn.answer,
        ...(turn.segmentStartedAt ?? turn.startedAt ? { startedAt: turn.segmentStartedAt ?? turn.startedAt } : {}),
        ...(steeredAt ? { endedAt: steeredAt } : {}),
        steer,
      };
      return {
        ...turn,
        priorSegments: [...(turn.priorSegments ?? []), segment],
        steps: [],
        workSteps: [],
        earlierSteps: false,
        answer: '',
        segmentStartedAt: steeredAt,
      };
    }
    case 'answer.delta': {
      const text = typeof payload.text === 'string' ? payload.text : '';
      return { ...turn, answer: turn.answer + text };
    }
    case 'git.changes': {
      const parsed = parseManagerTurnChanges(payload);
      return parsed ? { ...turn, gitChanges: parsed } : turn;
    }
    case 'answer.final': {
      const response = payload.response as { message?: unknown; git_changes?: unknown } | undefined;
      const finalMsg = typeof response?.message === 'string' && response.message ? response.message : '';
      const gitChanges = parseManagerTurnChanges(response?.git_changes) ?? turn.gitChanges;
      const gitPatch = gitChanges ? { gitChanges } : {};
      if (!turn.priorSegments?.length) {
        return { ...turn, answer: finalMsg || turn.answer, ...gitPatch };
      }
      if (!finalMsg) return gitChanges && gitChanges !== turn.gitChanges ? { ...turn, gitChanges } : turn;
      const tail = stripPriorSegmentPrefix(finalMsg, turn.priorSegments);
      if (tail !== null) return { ...turn, answer: tail || turn.answer, ...gitPatch };
      // Adapters may send the full pre+post text on answer.final; never duplicate prior segments below a steer bubble.
      if (turn.answer || turn.priorSegments.some(seg => seg.answer.trim())) {
        return gitChanges && gitChanges !== turn.gitChanges ? { ...turn, gitChanges } : turn;
      }
      return { ...turn, answer: finalMsg, ...gitPatch };
    }
    case 'turn.completed': {
      const response = payload.response as { message?: unknown; git_changes?: unknown } | undefined;
      const finalMsg = typeof response?.message === 'string' && response.message ? response.message : '';
      const gitChanges = parseManagerTurnChanges(response?.git_changes) ?? turn.gitChanges;
      const mergedLive = turn.priorSegments?.length
        ? [...turn.priorSegments.map(seg => seg.answer), turn.answer].filter(part => part.trim()).join('\n\n')
        : turn.answer;
      const answer = finalMsg || mergedLive;
      return { ...turn, state: 'idle', endedAt: turn.endedAt ?? new Date().toISOString(), steps: [], workSteps: [], workWindow: undefined, priorSegments: undefined, segmentStartedAt: undefined, answer, ...(gitChanges ? { gitChanges } : {}) };
    }
    case 'turn.interrupted':
      return { ...turn, state: 'idle', endedAt: turn.endedAt ?? new Date().toISOString(), steps: [], workSteps: [], workWindow: undefined, priorSegments: undefined, segmentStartedAt: undefined };
    case 'turn.failed':
      return { ...turn, state: 'idle', endedAt: turn.endedAt ?? new Date().toISOString(), steps: [], workSteps: [], workWindow: undefined, priorSegments: undefined, segmentStartedAt: undefined, error: errorMessage(payload) ?? 'turn failed' };
    default:
      return turn;
  }
}

function stripPriorSegmentPrefix(full: string, priorSegments: readonly ManagerTurnSegment[]): string | null {
  let rest = full;
  let matchedAny = false;
  for (const seg of priorSegments) {
    const part = seg.answer;
    if (!part) continue;
    const trimmedRest = rest.trimStart();
    const trimmedPart = part.trim();
    if (!trimmedPart) continue;
    if (rest.startsWith(part)) {
      rest = rest.slice(part.length);
      matchedAny = true;
    } else if (trimmedRest.startsWith(trimmedPart)) {
      rest = trimmedRest.slice(trimmedPart.length);
      matchedAny = true;
    } else {
      return null;
    }
  }
  return matchedAny ? rest.trimStart() : null;
}

function errorMessage(payload: Record<string, unknown>): string | null {
  if (typeof payload.error === 'string' && payload.error.trim()) return payload.error;
  const response = payload.response as { message?: unknown } | undefined;
  if (response && typeof response.message === 'string' && response.message.trim()) return response.message;
  return null;
}

/** The turn statuses after which the core closes the event stream. */
const TERMINAL_KINDS = new Set(['turn.completed', 'turn.failed', 'turn.interrupted']);

/** Replay public activity on demand. The stored answer remains the only final response. */
export async function readManagerWork(token: string | undefined, sessionId: string, turnId: string, signal: AbortSignal) {
  const path = buildManagerTurnEventsPath(sessionId, turnId);
  const actions = new Map<string, ManagerWorkStep>();
  const stepSegment = new Map<string, number>();
  const steers: ManagerTurnSteerMarker[] = [];
  let startedAt: string | undefined;
  let endedAt: string | undefined;
  let completed = false;
  let terminalKind = '';
  let partial = false;
  let sawStructuredStep = false;
  let summary: ManagerEvent['stepOutcomes'];
  let pending = '';
  const legacyPhases: Array<{ title: string; count: number; segment: number }> = [];
  const pushLegacyPhase = (rawLabel: string) => {
    const clean = rawLabel.trim().replace(/\s+/g, ' ');
    const key = clean.replace(/[.。…]+$/g, '').trim().toLowerCase();
    if (!key || STEWARD_NOISE_STATUS_LABELS.has(key)) return;
    const title = stripStewardStatusActorPrefix(clean).slice(0, 160);
    if (!title) return;
    const segment = steers.length;
    const last = legacyPhases.at(-1);
    if (last && last.segment === segment && last.title === title) {
      last.count += 1;
    } else if (legacyPhases.length < LIVE_WORK_LIMIT) {
      legacyPhases.push({ title, count: 1, segment });
    }
  };
  const workWindow = new WorkStepWindow(2048);
  await streamManagerEvents(token, path, {
    signal,
    onEvent(event) {
      if (signal.aborted) return;
      if (event.kind === 'turn.started') startedAt ??= event.createdAt;
      if (event.kind === 'turn.steered') {
        const steer = parseTurnSteerMarker(event, `steer-${steers.length + 1}`);
        if (!steers.some(prior => sameTurnSteerMarker(prior, steer))) {
          steers.push(steer);
          // Pre-steer prose belongs before the steered user message, never to a post-steer step.
          pending = '';
        }
        return;
      }
      if (event.kind === 'answer.delta' && typeof event.payload.text === 'string') {
        const remaining = WORK_NOTE_LIMIT + 1 - pending.length;
        if (remaining > 0) pending += event.payload.text.slice(0, remaining);
      }
      if (event.kind === 'answer.final') pending = '';
      if (event.kind === 'agent.phase') {
        if (event.payload.step && typeof event.payload.step === 'object') {
          sawStructuredStep = true;
          const rawId = (event.payload.step as Record<string, unknown>).id;
          const stepId = typeof rawId === 'string' ? rawId : '';
          const existed = stepId !== '' && actions.has(stepId);
          if (recordManagerWorkStep(actions, event.payload.step, pending, workWindow)) {
            if (pending.length > WORK_NOTE_LIMIT) partial = true;
            pending = '';
          }
          if (!existed && stepId !== '' && actions.has(stepId)) stepSegment.set(stepId, steers.length);
        } else if (!sawStructuredStep && typeof event.payload.label === 'string') {
          pushLegacyPhase(event.payload.label);
        }
      } else if (!sawStructuredStep && event.kind === 'manager.evidence_read' && typeof event.payload.view === 'string') {
        pushLegacyPhase(event.payload.view);
      }
      if (TERMINAL_KINDS.has(event.kind)) {
        completed = true;
        terminalKind = event.kind;
        endedAt = event.createdAt;
        summary = event.stepOutcomes;
      }
    },
  });
  if (!completed || signal.aborted) throw new Error('Incomplete turn history');
  if (!sawStructuredStep && !actions.size && !summary?.count && legacyPhases.length > 0) {
    legacyPhases.forEach((entry, index) => {
      const stepId = `phase-${index + 1}`;
      recordManagerWorkStep(actions, {
        id: stepId,
        kind: 'tool',
        state: terminalKind === 'turn.failed' && index === legacyPhases.length - 1 ? 'failed' : 'completed',
        title: entry.title,
        ...(entry.count > 1 ? { count: entry.count } : {}),
      }, '', workWindow);
      if (actions.has(stepId)) stepSegment.set(stepId, entry.segment);
    });
  }
  const steps = [...actions.values()];
  const segments: ManagerWorkSegment[] | undefined = steers.length > 0
    ? Array.from({ length: steers.length + 1 }, (_, index) => ({
        steps: steps.filter(step => (stepSegment.get(step.id) ?? 0) === index),
        ...(index < steers.length ? { steered: steers[index]! } : {}),
      }))
    : undefined;
  const commandsAndTools = workActions(steps);
  if (steps.length || !summary?.count) summary = undefined;
  return {
    steps,
    ...(segments ? { segments } : {}),
    partial: partial || workWindow.partial, startedAt, endedAt, outcomes: Boolean(summary),
    count: summary?.count ?? commandsAndTools.length,
    failed: summary?.failed ?? commandsAndTools.filter(step => step.state === 'failed').length,
  };
}

/**
 * Read one turn's SSE stream with fetch (EventSource cannot send the proxy's Bearer token).
 * `after` resumes from an event cursor. Resolves when the turn ends or the caller aborts.
 */
export async function streamManagerEvents(token: string | undefined, path: string, options: {
  signal: AbortSignal;
  after?: string;
  onEvent: ManagerEventListener;
}): Promise<void> {
  const url = new URL(loopxApiPath(path), location.origin);
  if (options.after) {
    url.searchParams.set('after', options.after);
    url.searchParams.set('recover', 'terminal');
  }
  const res = await fetch(url, { headers: { Authorization: `Bearer ${token ?? ''}`, Accept: 'text/event-stream' }, signal: options.signal });
  if (!res.ok || !res.body) throw new ManagerError(res.status, res.ok ? 'no_stream_body' : 'stream_http_error', `the event stream answered ${res.status}`);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let cursor = options.after;
  let buffer = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf('\n\n');
    while (boundary !== -1) {
      const frame = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      boundary = buffer.indexOf('\n\n');
      const event = parseSseFrame(frame);
      if (event) {
        const terminal = TERMINAL_KINDS.has(event.kind);
        if (event.replayAfter !== undefined && (!terminal || !options.after || event.replayAfter !== cursor)) continue;
        if (event.id) cursor = event.id;
        options.onEvent(event);
        if (terminal) return;
      }
    }
  }
}

/** One `id:/event:/data:` frame, or null for heartbeats and empty frames. */
export function parseSseFrame(frame: string): ManagerEvent | null {
  let id = '';
  let kind = '';
  let data = '';
  for (const line of frame.split('\n')) {
    if (line.startsWith('id:')) id = line.slice(3).trim();
    else if (line.startsWith('event:')) kind = line.slice(6).trim();
    else if (line.startsWith('data:')) data += line.slice(5).trimStart();
  }
  if (!kind || kind === 'heartbeat') return null;
  let payload: Record<string, unknown> = {};
  let replayAfter: string | undefined;
  let createdAt: string | null = null;
  let stepOutcomes: ManagerEvent['stepOutcomes'];
  if (data) {
    try {
      const parsed = JSON.parse(data);
      if (parsed && typeof parsed === 'object') {
        if (typeof parsed.replay_after === 'string') replayAfter = parsed.replay_after;
        createdAt = parseTimestampIso(parsed.created_at);
        if (TERMINAL_KINDS.has(kind) && Array.isArray(parsed.step_outcomes)) {
          stepOutcomes = compactWorkSummary(parsed.step_outcomes);
        }
        // The data frame carries the whole event envelope; its payload field is the event's own.
        const inner = (parsed as { payload?: unknown }).payload;
        payload = inner && typeof inner === 'object' ? inner as Record<string, unknown> : parsed as Record<string, unknown>;
      }
    } catch { /* the core's frames are JSON; a stray frame stays empty rather than failing the stream */ }
  }
  // The frame's own event field is the kind; the payload's copy of it stays in the payload.
  return {
    id, kind, payload,
    ...(replayAfter === undefined ? {} : { replayAfter }),
    ...(createdAt ? { createdAt } : {}),
    ...(stepOutcomes ? { stepOutcomes } : {}),
  };
}

/** Chat execution belongs to the original local Codex Goal session. The browser
 * selects a registered requester, never worker commands or a workspace. */
export interface LeadMode {
  squadName?: string;
  squadId?: string;
  enabled: boolean;
  paused: boolean;
  busy: boolean;
  executing: boolean;
  configured: boolean;
  coordinator: string | null;
  budget: number | null;
  used: number;
  status: string;
  agents: string[];
  members: {id: string; agent_id: string; todo_id?: string | null}[];
  deliveries: {operation_id: string; agent_id: string; status: string; todo_id?: string | null}[];
  recovery: boolean;
}
export type LeadAction =
  | {operation: 'configure'; settings: {agent_id: string; token_budget: number}}
  | {operation: 'start' | 'resume'; operation_id: string; recheck?: Recheck; squad_id?: string; paused_agents?: string[]; settings: {agent_id: string; token_budget: number}}
  | {operation: 'pause'};

export function parseLeadMode(raw: unknown, session: string): LeadMode {
  const data = objectRow(raw);
  const settings = objectRow(data.settings);
  const native = objectRow(data.native);
  const invalid = () => new ManagerError(502, 'invalid_lead_mode', 'Invalid Goal session readback');
  if (data.ok !== true || data.session_id !== session || typeof data.enabled !== 'boolean'
    || typeof data.paused !== 'boolean' || typeof data.conversation_busy !== 'boolean'
    || typeof data.recovery_required !== 'boolean' || typeof native.status !== 'string'
    || !['absent', 'active', 'paused', 'blocked', 'usageLimited', 'budgetLimited', 'complete'].includes(native.status)
    || (native.tokensUsed != null && (!Number.isSafeInteger(native.tokensUsed) || Number(native.tokensUsed) < 0))
    || (data.active_turn_id != null && typeof data.active_turn_id !== 'string')
    || !Array.isArray(data.registered_agents) || !data.registered_agents.every(id => typeof id === 'string' && id)
    || !Array.isArray(data.members) || !data.members.every(m => m && typeof m.id === 'string' && typeof m.agent_id === 'string'
      && (m.todo_id == null || typeof m.todo_id === 'string'))
    || !Array.isArray(data.deliveries) || !data.deliveries.every(d => d && typeof d.operation_id === 'string'
      && typeof d.agent_id === 'string' && typeof d.status === 'string')) throw invalid();
  return {
    enabled: data.enabled, paused: data.paused, busy: data.conversation_busy, recovery: data.recovery_required,
    executing: !!data.active_turn_id,
    squadId: typeof data.squad_id === 'string' ? data.squad_id : undefined,
    squadName: typeof data.squad_name === 'string' ? data.squad_name : undefined,
    configured: typeof settings.execution_config === 'string' && !!settings.execution_config,
    coordinator: typeof settings.agent_id === 'string' ? settings.agent_id : null,
    budget: typeof settings.token_budget === 'number' ? settings.token_budget : null,
    used: typeof native.tokensUsed === 'number' ? native.tokensUsed : 0,
    agents: data.registered_agents, members: data.members, deliveries: data.deliveries, status: native.status,
  };
}

export async function goalLeadMode(token: string | undefined, session: string, signal: AbortSignal, action?: LeadAction) {
  const raw = await call<unknown>(token, '/api/loopx/api/chat/sessions/' + encodeURIComponent(session) + '/loopx',
    action ? {method:'POST', body:JSON.stringify(action), signal} : {signal}, null);
  return parseLeadMode(raw, session);
}

export async function readLeadResult(token: string | undefined, session: string, operation: string, agent: string, signal: AbortSignal, lineage = false) {
  const result = objectRow(await call<unknown>(token, '/api/loopx/api/chat/sessions/' + encodeURIComponent(session) + '/loopx',
    {method:'POST',signal,body:JSON.stringify({operation:lineage ? 'lineage' : 'read',operation_id:operation})}, null));
  if (result.ok !== true || result.operation_id !== operation || result.agent_id !== agent || typeof result.status !== 'string') {
    throw new ManagerError(502, 'invalid_operation', 'Invalid delegation readback');
  }
  const artifacts = result.status === 'accepted' && Array.isArray(result.artifacts)
    ? result.artifacts.flatMap(item => typeof item?.ref === 'string' && typeof item.text === 'string'
      ? [{ref:item.ref as string, text:item.text as string,
          sha256: isArtifact(item) ? item.sha256 : undefined}] : []) : [];
  const historical = lineage && result.status === 'unavailable' && Array.isArray(result.historical)
    ? result.historical.filter(isArtifact) : undefined;
  return {...(historical && {historical}), artifacts, ...relationships(result), failedCheck: !!result.task_failure, status:result.status,error:typeof result.error === 'string' ? result.error : null};
}

export interface SquadMember {agent_id: string; role: string; lesson: string}
export interface Squad {
  paused_agents?: string[];
  id: string; name: string; coordinator: string; source_goal: string; budget: number; members: SquadMember[];
}
type SquadAction = {operation: 'list_squads'} | {operation: 'delete_squad'; squad_id: string}
  | {operation: 'set_lesson_paused'; squad_id: string; agent_id: string; paused: boolean}
  | {operation: 'save_squad'; name: string; members: SquadMember[]};

export async function squadLibrary(token: string | undefined, session: string, action: SquadAction, signal: AbortSignal): Promise<Squad[]> {
  const data = objectRow(await call<unknown>(token, '/api/loopx/api/chat/sessions/' + encodeURIComponent(session) + '/loopx',
    {method:'POST', signal, body:JSON.stringify(action)}, null));
  if (data.ok !== true || data.session_id !== session || !Array.isArray(data.squads) ||
    !data.squads.every(s => s && typeof s.id === 'string' && typeof s.name === 'string'
      && typeof s.coordinator === 'string' && typeof s.source_goal === 'string' && Number.isSafeInteger(s.budget)
      && Array.isArray(s.members)
      && (s.paused_agents === undefined || (Array.isArray(s.paused_agents) &&
        s.paused_agents.every((id: unknown) => typeof id === 'string' && s.members.some((m: SquadMember) => m?.agent_id === id && m.lesson))))
      && s.members.every((m: SquadMember) => m && typeof m.agent_id === 'string'
        && typeof m.role === 'string' && typeof m.lesson === 'string'))) {
    throw new ManagerError(502, 'invalid_squads', 'Invalid squad library');
  }
  return data.squads;
}

export async function squadPerformance(token: string | undefined, session: string, name: string, signal: AbortSignal) {
  const data = await call<unknown>(token, '/api/loopx/api/chat/sessions/' + encodeURIComponent(session) + '/loopx',
    {method: 'POST', signal, body: JSON.stringify({operation:'squad_performance'})}, null);
  if (!isSquadReport(data, session, name)) throw new ManagerError(502, 'invalid_report', 'Invalid squad performance report');
  return data;
}

export async function previewRecheck(token:string|undefined, session:string, selection:Recheck,
  target: LeadMode['members'][number], signal:AbortSignal) {
  const data = objectRow(await call<unknown>(token, '/api/loopx/api/chat/sessions/' + encodeURIComponent(session) + '/loopx',
    {method:'POST',signal,body:JSON.stringify({operation:'preview_recheck',selection})}, null));
  if (data.ok!==true || data.session_id!==session || data.agent_id!==target.agent_id ||
      data.todo_id!==target.todo_id || typeof data.operation_id!=='string' || !data.operation_id) {
    throw new ManagerError(502,'invalid_recheck','Invalid recheck preview');
  }
  return data.operation_id;
}
