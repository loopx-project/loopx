import { knownPermission, type HandoffDestination, type TransferSelection } from '../../../daemon/src/adapters/loopx/handoff-destination';
/** The daemon's LoopX Goal routes (`/api/loopx/...`): who can hold a Goal, launching one, and its bar. */
import type { LoopxBinding } from '../../../daemon/src/adapters/loopx/binding';
import { localeTag, t } from '../i18n';
import { randomUuid } from '../random-id';
import { isSupportedVideo } from '../videos';
import { getLoopxHostId, loopxApiPath } from './host-url';

export type GoalPermission = LoopxBinding['permission'];

export interface AgentHandoff {
  destination?: TransferSelection;
  phase: 'creating' | 'reading' | 'releasing' | 'activating' | 'completed';
  autoContinue?: boolean;
  subscriptionSlot?: string;
  source: { goalId: string; agentId: string; goalInstanceId: string | null };
  sessionId?: string;
  turnId?: string;
  priorPreparationTurnIds?: string[];
  model: string;
  effort: string;
}

export interface HandoffCadence {
  minIntervalMinutes: number;
  eligibleNow: boolean | null;
  nextEligibleAtMs: number | null;
}

export interface AgentHandoffPreview {
  resumeRead?: string;
  destinations?: HandoffDestination[];
  subscriptionSlots?: string[];
  cadence: HandoffCadence;
  agentId: string;
  goalId: string;
  updatedAt: string;
  revision: string;
  continuation: { hostWake: boolean; parked: boolean; schedules: number; resume: boolean; autoHandover: boolean };
  models: Array<{ id: string; label: string; efforts: string[] }>;
  handoff?: AgentHandoff;
}

export type GoalBinding = Pick<LoopxBinding,
  'goalId' | 'goalAgentId' | 'managedAgentId' | 'goalInstanceId' | 'workspace' | 'permission' | 'goalTitle' | 'goalMissing' | 'basis' | 'source' | 'canHandoff' | 'nativeHistory' | 'attachedAgentId' | 'managedLaunch'> & {
  handoff?: AgentHandoff;
};

/** Link views can open a bound receiver, never a directory or an unconfirmed replacement. */
export function hasLinkedReceiver(binding?: GoalBinding | null): boolean {
  if (!binding) return false;
  const { handoff, managedLaunch } = binding;
  if (handoff) return Boolean(handoff.phase === 'completed' && handoff.sessionId?.trim()
    && handoff.source.agentId && handoff.source.goalId === binding.goalId
    && handoff.source.goalInstanceId === binding.goalInstanceId);
  return Boolean(binding.managedAgentId && managedLaunch?.sessionId?.trim());
}

/** The binding a thread carries when it is a Goal conversation; absent on an ordinary thread. */
export const goalOf = (thread: object | null | undefined): GoalBinding | null => (thread as { loopx?: GoalBinding | null } | null | undefined)?.loopx ?? null;

export interface GoalAgentCapability {
  goalAgentId?: string | null;
  // maxLength bounds only the legacy Codex full-access default, never the launch itself.
  managedLaunch?: { subscriptions?: boolean; fullAccess?: boolean; maxLength?: number };
  loopDefault?: GoalPermission;
  managedDefaultOnly?: boolean;
  reviewedLaunch?: { executorId: string };
  agent: string;
  available: boolean;
  reason?: string;
  /** `sandboxed`: whether writing is held to the workspace by a sandbox, or only by instruction. */
  permissions: { id: GoalPermission; available: boolean; reason?: string; isDefault?: boolean; sandboxed?: boolean; dispatchUnavailable?: boolean }[];
}

export interface GoalTodoGroup { total: number; open: number; items: { id: string; text: string; status: string }[]; complete: boolean }
export interface GoalState {
  goalId: string; title: string; status: string; summary?: string; waitingOn?: string; activation?: string;
  agentTodos: GoalTodoGroup; userTodos: GoalTodoGroup; updatedAt?: string;
}
export interface GoalBarRead {
  binding: GoalBinding;
  state: GoalState | null;
  freshness: 'fresh' | 'unavailable';
  observedAt: string;
  error?: string;
}

export interface GoalPreview extends ReviewedLaunch {
  executionOwner?: LaunchInput['executionOwner'];
  proposalId: string; goalId: string; title: string; workspace: string; agent: string; goalAgent: string;
  permission: GoalPermission; objective: string; completion: string; boundary: string;
}

const BOUNDED_VISIBLE_TEXT_RE = /^([A-Za-z0-9_.\[\]-]+)\s+must be bounded visible text\.?$/i;
const BOUNDED_PUBLIC_TEXT_RE = /^([A-Za-z0-9_.\[\]-]+)\s+must contain bounded public-safe text\.?$/i;
const SENSITIVE_MATERIAL_RE = /^([A-Za-z0-9_.\[\]-]+)\s+contains sensitive material\.?$/i;

/**
 * Translates raw LoopX Core / daemon schema validation messages (such as `<field> must be bounded visible text`)
 * into localized user-facing copy without exposing internal field names, while keeping readable messages intact.
 */
export function formatLoopxErrorMessage(raw: string, code?: string): string {
  if (code === 'managed_launch_unconfirmed' || code === 'join_unconfirmed' || code === 'managed_incomplete') {
    return t('loopx.goal.checkManagedLaunch');
  }
  if (code === 'managed_executor' || code === 'managed_launch_unavailable' || code === 'launch_owner_mismatch' || code === 'managed_local_only') {
    return t('loopx.goal.noManagedLaunch');
  }
  if (code === 'handoff_busy') return t('loopx.handoff.busy');
  if (code === 'managed_receiver') return t('loopx.handoff.conflict');
  if (code === 'agent_not_registered') return t('loopx.goal.activateNotRegistered');
  if (code === 'agent_not_goal_capable') return t('loopx.newChat.noAgent');
  if (code === 'managed_member_limit') return t('loopx.newChat.error.managedMemberLimit');
  if (code === 'join_binding_changed') return t('loopx.newChat.error.joinBindingChanged');
  if (code === 'workspace_mismatch') return t('loopx.newChat.error.workspaceMismatch');
  if (code === 'goal_not_found') return t('loopx.goal.stateUnavailable');
  if (code === 'goal_not_active') return t('loopx.newChat.error.goalNotActive');
  if (code === 'goal_root_unknown') return t('loopx.goal.error.workspaceMissing');
  if (code === 'workspace_not_allowed') return t('loopx.goal.error.workspaceOutside');
  if (code === 'permission_mismatch') return t('loopx.newChat.error.permissionMismatch');
  if (code === 'loopx_core_unavailable') return t('loopx.goal.coreDown');
  const text = raw.trim();
  if (!text) return raw;
  const boundedMatch = BOUNDED_VISIBLE_TEXT_RE.exec(text);
  if (boundedMatch) {
    switch (boundedMatch[1]!.toLowerCase()) {
      case 'initial_todos': return t('loopx.goal.error.bounded.initialTodos');
      case 'title': return t('loopx.goal.error.bounded.title');
      case 'summary': return t('loopx.goal.error.bounded.summary');
      case 'objective': return t('loopx.goal.error.bounded.objective');
      case 'completion_criteria': return t('loopx.goal.error.bounded.completionCriteria');
      case 'execution_boundary': return t('loopx.goal.error.bounded.executionBoundary');
      case 'stop_condition': return t('loopx.goal.error.bounded.stopCondition');
      default: return t('loopx.goal.error.bounded.generic');
    }
  }
  if (BOUNDED_PUBLIC_TEXT_RE.test(text)) return t('loopx.goal.error.bounded.generic');
  if (SENSITIVE_MATERIAL_RE.test(text)) return t('loopx.goal.error.sensitiveMaterial');
  if (/^objective is required\.?$/i.test(text)) return t('loopx.goal.error.objectiveRequired');
  if (/^objective is too long\.?$/i.test(text)) return t('loopx.goal.error.objectiveTooLong');
  if (/^(?:cwd is required|cwd does not exist|workspace_path does not exist|workspace_path must be an existing(?: absolute)? directory)\.?$/i.test(text)) {
    return t('loopx.goal.error.workspaceMissing');
  }
  if (/^(?:cwd is not in the allowed workdirs|workspace_path must lie within a server-configured workspace root.*)$/i.test(text)) {
    return t('loopx.goal.error.workspaceOutside');
  }
  if (/^goal_id already exists in the active LoopX registry\.?$/i.test(text)) return t('loopx.goal.error.goalExists');
  if (/^completion_criteria require the Goal's selected Agent\.?$/i.test(text)) return t('loopx.goal.error.agentRequired');
  return raw;
}

/** The daemon refused or the core was unreachable. `code` names the case the card handles itself. */
export class LoopxError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string, readonly candidates?: { title: string }[]) { super(message); }
}

async function call<T>(token: string | undefined, path: string, body?: unknown, signal?: AbortSignal, hostId?: string | null): Promise<T> {
  const res = await fetch(loopxApiPath(path, hostId), {
    method: body === undefined ? 'GET' : 'POST', signal,
    headers: { Authorization: `Bearer ${token ?? ''}`, 'Accept-Language': localeTag(), ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const json = await res.json().catch(() => ({})) as { error?: string; code?: string; candidates?: { title: string }[] };
  if (!res.ok) throw new LoopxError(formatLoopxErrorMessage(json.error ?? `HTTP ${res.status}`, json.code), res.status, json.code, json.candidates);
  return json as T;
}

export interface AttachedMessage {
  role: 'agent' | 'user'; event: number; turn: number; at: string | null; preview: string; truncated: boolean;
}
export interface AttachedPage {
  revision: string; updated_at: string; hits: AttachedMessage[]; nextBefore: number | null; latest_answer: number; events: number;
}
export function attachedMessages(token: string, threadId: string, text: string, signal: AbortSignal, before?: number, revision?: string) {
  return call<AttachedPage>(token, `/api/loopx/session-reader/${encodeURIComponent(threadId)}`,
    { operation: text ? 'search' : 'timeline', text, before, revision }, signal);
}
export function attachedSlice(token: string, threadId: string, event: number, offset: number, revision: string) {
  return call<{ text: string; nextOffset: number | null }>(token, `/api/loopx/session-reader/${encodeURIComponent(threadId)}`,
    { operation: 'read_slice', event, offset, revision });
}

const handoffPath = (threadId: string) => `/api/loopx/agent-handoff/${encodeURIComponent(threadId)}`;
export const previewAgentHandoff = (token: string, threadId: string, signal: AbortSignal) =>
  call<AgentHandoffPreview>(token, handoffPath(threadId), undefined, signal);

export type HandoffTaskSource = Pick<AgentHandoffPreview, 'goalId' | 'agentId'> & (
  { threadId: string; revision: string } | { sessionId: string; instance: string | null; updatedAt: string | null }
);

interface ClaimRead {
  ok: boolean; goal_id: string; agent_id: string; goal_instance_id: string | null;
  provider_revision: string;
  preview: null | {
    goal_id: string; agent_id: string; provider_revision: string; claimed_by: string; todo_id: string;
    note_state: 'current' | 'stale' | 'missing'; failed_attempt_count: number | null;
    can_adopt: boolean; execution_authority: { allowed: boolean } | null; next_action: string;
    source_session_matches: boolean | null;
    recorded_outputs?: { ready: boolean; count: number };
  };
}

type ManagedSource = Extract<HandoffTaskSource, { sessionId: string }>;

function managedTaskPath(source: ManagedSource, selection?: Record<string, string>) {
  return '/api/loopx/api/chat/todo/handoff?' + new URLSearchParams({ goal_id: source.goalId,
    agent_id: source.agentId, goal_instance_id: source.instance ?? '', session_id: source.sessionId,
    if_session_updated_at: source.updatedAt ?? '', ...selection });
}

function checkSource(data: Omit<ClaimRead, 'preview'>, source: HandoffTaskSource) {
  if (data.ok !== true || data.goal_id !== source.goalId || data.agent_id !== source.agentId
    || ('instance' in source && data.goal_instance_id !== source.instance)
    || typeof data.provider_revision !== 'string' || !data.provider_revision.trim()) throw new Error('Invalid claim summary');
}

function taskHistory(data: ClaimRead, source: HandoffTaskSource) {
  const { preview } = data;
  if (!preview || typeof preview.todo_id !== 'string' || !preview.todo_id.trim()
    || preview.claimed_by !== source.agentId || preview.agent_id !== data.agent_id
    || preview.goal_id !== data.goal_id || preview.provider_revision !== data.provider_revision) {
    throw new Error('Task source changed');
  }
  const { note_state: note, failed_attempt_count: failures } = preview;
  if (!['current', 'stale', 'missing'].includes(note)
    || (failures !== null && (note !== 'current' || !Number.isSafeInteger(failures) || failures < 0))) {
    throw new Error('Invalid task history');
  }
  return { note, failures };
}

/** Only the owner read. Never use a claim snapshot as input to a session change. */
export async function handoffTasks(token: string, source: HandoffTaskSource, signal: AbortSignal) {
  if (getLoopxHostId()) throw new Error('Local handoff required');
  const path = 'threadId' in source
    ? handoffPath(source.threadId) + '/managed-handoff?' + new URLSearchParams({ revision: source.revision })
    : managedTaskPath(source);
  const data = await call<ClaimRead & { claimed_count: number }>(token, path, undefined, signal, null);
  checkSource(data, source);
  const count = data.claimed_count;
  if (!Number.isSafeInteger(count) || count < 0) throw new Error('Invalid claim summary');
  if (count !== 1) {
    if (data.preview !== null) throw new Error('Unexpected task selection');
    return { count };
  }
  const { note, failures } = taskHistory(data, source);
  return { count, note, failures };
}

/** Only forward the five source fields returned by Todo detail. Never send notes or lease credentials. */
export function taskHandoffBasis(raw: Record<string, unknown> | null) {
  if (raw?.schema_version !== 'loopx_chat_canonical_update_basis_v0') return null;
  const { schema_version, provider_revision, source_authority, source_identity, registry_sha256 } = raw;
  if (typeof provider_revision !== 'string' || !provider_revision.trim()
    || typeof source_authority !== 'string' || !source_authority.trim()
    || typeof source_identity !== 'string' || !source_identity.trim()
    || typeof registry_sha256 !== 'string' || !registry_sha256.trim()) return null;
  return { schema_version, provider_revision, source_authority, source_identity, registry_sha256 };
}

export async function previewTaskHandoff(token: string, source: ManagedSource, todoId: string, target: string,
  basis: NonNullable<ReturnType<typeof taskHandoffBasis>>, signal: AbortSignal) {
  const fields = taskHandoffBasis(basis);
  if (getLoopxHostId() || !target || target === source.agentId || !todoId || !fields || !source.updatedAt) {
    throw new Error('Invalid task selection');
  }
  const path = managedTaskPath(source, { ...fields, todo_id: todoId, target_agent_id: target });
  const data = await call<ClaimRead & { target_agent_id: string; review_id?: string }>(token, path, undefined, signal, null);
  checkSource(data, source);
  const { preview } = data;
  const outputs = preview?.recorded_outputs;
  const idleReview = preview?.note_state === 'current' && preview.source_session_matches === true
    && (preview.next_action === 'review_transfer'
      || (preview.next_action === 'restore_inputs' && outputs?.ready === false && outputs.count > 0));
  if (data.target_agent_id !== target || data.provider_revision !== fields.provider_revision
    || preview?.todo_id !== todoId || preview.can_adopt !== false || preview.execution_authority?.allowed !== false
    || (!idleReview && preview.next_action !== 'inspect_with_proof' && preview.next_action !== 'resolve_execution')
    || (preview.note_state === 'current' ? typeof preview.source_session_matches !== 'boolean'
      : preview.source_session_matches !== null)) throw new Error('Unverified task preview');
  const id = data.review_id;
  if (outputs && (preview.note_state !== 'current' || !preview.source_session_matches ||
      typeof outputs.ready !== 'boolean' || !Number.isSafeInteger(outputs.count) || outputs.count < 0)) {
    throw new Error('Invalid output review');
  }
  if (id !== undefined && (typeof id !== 'string' || !/^[a-f0-9]{64}$/.test(id) || !outputs?.ready)) {
    throw new Error('Unverified transfer selection');
  }
  // Keep the original query and confirmation together, even on a retry after a lost response.
  const transfer = id && outputs?.ready ? async () => {
    if (getLoopxHostId()) throw new Error('Local owner required');
    const result = await call<{ ok: boolean; review_id: string; goal_id: string; todo_id: string; claimed_by: string }>(
      token, path, { confirm_transfer: true, review_id: id }, AbortSignal.timeout(60_000), null);
    if (result.ok !== true || result.review_id !== id || result.goal_id !== source.goalId ||
        result.todo_id !== todoId || result.claimed_by !== target) throw new Error('Check current ownership');
  } : null;
  return { ...taskHistory(data, source), needsProof: preview.next_action === 'inspect_with_proof',
    otherSession: preview.source_session_matches === false, outputs, transfer };
}

/** Review context with its original owner. The receiver is a separate, later decision. */
export async function previewHandoffNote(token: string, source: ManagedSource, todoId: string,
  basis: NonNullable<ReturnType<typeof taskHandoffBasis>>,
  input: { original: string | null; summary: string; next: string; file: string; attempt: string; reason: string },
  signal: AbortSignal) {
  const fields = taskHandoffBasis(basis);
  if (getLoopxHostId() || !todoId || !fields || !source.updatedAt) throw new Error('Missing task source');
  const path = managedTaskPath(source, { ...fields, todo_id: todoId });
  const context = {
    ...(!input.original && { work_summary: input.summary }),
    ...(input.next && { next_steps: [input.next] }),
    ...(input.file && { files_touched: [{ path: input.file, action: 'edited' }] }),
    ...(input.attempt && { approaches_tried: [{ approach: input.attempt, outcome: 'failed', reason: input.reason }] }),
  };
  const data = await call<Omit<ClaimRead, 'preview'> & {
    todo_id: string; work_summary: string; draft_id: string; review_id: string;
    failed_attempt_count: number | null; recorded_outputs: { count: number; ready: boolean };
  }>(token, path, { preview_draft: true, context }, signal, null);
  checkSource(data, source);
  const { draft_id, review_id, failed_attempt_count: failures, recorded_outputs: outputs } = data;
  if (data.todo_id !== todoId || data.provider_revision !== fields.provider_revision
    || ![draft_id, review_id].every(value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value))
    || data.work_summary !== (input.original || input.summary) || failures !== (input.attempt ? 1 : null)
    || outputs?.ready !== true || outputs.count !== (input.file ? 1 : 0)) throw new Error('Draft changed');
  const save = async () => {
    if (getLoopxHostId()) throw new Error('Local owner required');
    const result = await call<{ ok: boolean; prepared: boolean; review_id: string; goal_id: string; todo_id: string; claimed_by: string }>(
      token, path, { confirm_prepare: true, context, draft_id, review_id }, AbortSignal.timeout(60_000), null);
    if (result.ok !== true || result.prepared !== true || result.review_id !== review_id
      || result.goal_id !== source.goalId || result.todo_id !== todoId || result.claimed_by !== source.agentId) {
      throw new Error('Check the saved note');
    }
  };
  return { summary: data.work_summary, failures, outputs, save };
}

export const applyAgentHandoff = (token: string, threadId: string, input: { resumeRead?: string; destination?: TransferSelection; revision: string; model: string; effort: string; subscriptionSlot?: string; autoContinue: boolean }) =>
  call<{ handoff: AgentHandoff }>(token, handoffPath(threadId) + (input.destination ? '/managed-handoff' : ''), input);

export const loopDefaultsChanged = 'loopx:loop-defaults-changed';
export function notifyLoopDefaultsChanged() {
  window.dispatchEvent(new Event(loopDefaultsChanged));
  // Other windows on this origin only need invalidation, never a stored permission.
  try { window.localStorage.setItem(loopDefaultsChanged, String(Date.now())); } catch { /* recheck at launch */ }
}

export type LoopSettings = { revision: string; machine_configuration?: { namespaces?: { managed_loop?: {
    schema_version: string; permission_mode: unknown; confirm_unrestricted: boolean; all_supported_executors?: boolean;
  } } }; namespace_catalog?: { namespaces?: { namespace: string }[] } };

export async function readLoopDefault(token?: string, signal?: AbortSignal) {
  if (getLoopxHostId()) return;
  return loopDefault(await call<LoopSettings>(token, '/api/loopx/api/chat/machine-configuration', undefined, signal, null));
}

export function loopDefault(data: LoopSettings) {
  const stored = data.machine_configuration?.namespaces?.managed_loop;
  if (!data.revision || getLoopxHostId() || (!stored && !data.namespace_catalog?.namespaces?.some(n => n.namespace === 'managed_loop'))) return;
  if (stored && (stored.schema_version !== 'managed_loop_defaults_v1' || !knownPermission(stored.permission_mode)
    || (stored.all_supported_executors !== undefined && typeof stored.all_supported_executors !== 'boolean')
    || stored.confirm_unrestricted !== (stored.permission_mode === 'unrestricted_explicit'))) return;
  return { configured: !!stored, mode: stored && knownPermission(stored.permission_mode) ? stored.permission_mode : 'workspace_write' as const,
    revision: data.revision, codexOnly: !!stored && stored.all_supported_executors !== true };
}

export async function fetchJoinOptions(token: string, goalId: string, signal: AbortSignal, hostId: string | null) {
  const result = await call<{ joinGoalId?: string; workspace?: string; agents: GoalAgentCapability[] }>(
    token, `/api/loopx/capabilities?joinGoalId=${encodeURIComponent(goalId)}`, undefined, signal, hostId);
  // Older hosts ignore the query. Keep their original join without offering unscoped overrides.
  if (result.joinGoalId === undefined && result.workspace === undefined && Array.isArray(result.agents)) return { agents: [] };
  if (result.joinGoalId !== goalId || typeof result.workspace !== 'string' || !result.workspace.trim()
      || !result.agents.every(cap => cap.permissions.filter(p => p.isDefault === true).length === 1
        && cap.permissions.every(p => typeof p.available === 'boolean' && typeof p.isDefault === 'boolean'
          && (p.id === 'workspace_auto' || p.id === 'read_only' || (p.id === 'full_access' && !p.isDefault))))) {
    throw new Error(t('loopx.goal.stateUnavailable'));
  }
  return { agents: result.agents, workspace: result.workspace };
}

export async function fetchGoalCapabilities(token: string | undefined, signal?: AbortSignal, hostId?: string | null) {
  const { agents, localOwner } = await call<{ agents: GoalAgentCapability[]; localOwner?: boolean }>(
    token, '/api/loopx/capabilities', undefined, signal, hostId);
  if (localOwner === true && !hostId && !getLoopxHostId()) {
    const observed = await readLoopDefault(token, signal).catch(() => undefined);
    if (observed?.configured) for (const cap of agents) {
      if (!cap.available || (observed.codexOnly && cap.agent !== 'codex')) continue;
      cap.managedDefaultOnly = observed.codexOnly;
      cap.loopDefault = observed.mode === 'unrestricted_explicit' ? 'full_access'
        : observed.mode === 'workspace_write' ? 'workspace_auto' : 'read_only';
    }
  }
  return agents;
}

/** The directories the core lets a Goal be created in; `path` is where that is here, null when this machine cannot tell. */
export interface GoalWorkspace { ref: string; title: string; path: string | null; granted?: boolean }
export const fetchGoalWorkspaces = (token: string | undefined, signal?: AbortSignal) =>
  call<{ workspaces: GoalWorkspace[] }>(token, '/api/loopx/workspaces', undefined, signal).then((r) => r.workspaces);

/** Prefer located Core grants. A local-only host can still accept a verified path at preview. */
export function selectableGoalWorkspaces(workspaces: readonly GoalWorkspace[]): GoalWorkspace[] {
  const withPath = workspaces.filter((w) => Boolean(w.path));
  const coreGranted = withPath.filter((w) => w.granted === true);
  return coreGranted.length > 0 ? coreGranted : withPath;
}

export function canLaunchManagedGoal(cap: GoalAgentCapability | undefined): boolean {
  return Boolean(cap && cap.available && (cap.managedLaunch || cap.reviewedLaunch));
}

export function canLaunchManagedGoalPermission(
  cap: GoalAgentCapability | undefined,
  permission: GoalPermission,
): boolean {
  if (!cap || !canLaunchManagedGoal(cap) || permission === 'read_only') return false;
  if (!cap.permissions.some(p => p.id === permission && p.available)) return false;
  if (cap.reviewedLaunch) return permission === 'workspace_auto' || permission === 'full_access';
  return Boolean(cap.managedLaunch && (permission !== 'full_access' || cap.managedLaunch.fullAccess === true));
}

/** Project a GoalAgentCapability for New Loop creation (100% Core managed_runtime). */
export function launchGoalCapability(cap: GoalAgentCapability | undefined): GoalAgentCapability | undefined {
  if (!cap) return undefined;
  if (!canLaunchManagedGoal(cap)) {
    return { ...cap, available: false, reason: cap.reason ?? t('loopx.goal.noManagedLaunch') };
  }
  // Don't silently turn a saved read-only default into a write grant.
  const legacy = cap.loopDefault === 'read_only' || (cap.loopDefault === undefined
    && cap.permissions.some(p => p.id === 'read_only' && p.isDefault && p.available));
  return { ...cap, ...(legacy && { loopDefault: 'read_only' as const }),
    permissions: cap.permissions.filter(p => p.id !== 'read_only') };
}

interface ReviewedLaunch {
  managedAgentId?: string;
  unrestrictedExecutor?: string;
  subscriptionSlot?: string;
  continueGoal?: boolean;
  model?: string | null;
  effort?: string | null;
}

export interface StagedLaunchUploads {
  stagingId: string;
  videos: string[];
}

// A lost confirmation may leave up to a gigabyte staged. Reuse only this review's
// immutable File objects on this host. Dropping the attempt releases the cache.
type LaunchReview = Pick<GoalPreview, 'proposalId'>;
const stagedByReview = new WeakMap<LaunchReview, {
  host: string | null; files: readonly File[]; uploads: StagedLaunchUploads;
}>();

export async function uploadLaunchFiles(
  token: string | undefined,
  files: readonly File[],
  signal?: AbortSignal,
  review?: LaunchReview,
): Promise<StagedLaunchUploads | undefined> {
  if (!files.length) return undefined;
  const host = getLoopxHostId();
  const saved = review && stagedByReview.get(review);
  if (saved && saved.host === host && saved.files.length === files.length
      && saved.files.every((file, index) => file === files[index])) return saved.uploads;
  const stagingId = randomUuid();
  const videos = await Promise.all(
    files.map(async (file) => {
      const isVideo = isSupportedVideo(file);
      const res = await fetch(
        loopxApiPath(`/api/loopx/launch/uploads/${stagingId}/${isVideo ? 'videos' : 'files'}`),
        {
          method: 'POST',
          signal,
          headers: {
            Authorization: `Bearer ${token ?? ''}`,
            'Content-Type': file.type || 'application/octet-stream',
            'X-File-Name': encodeURIComponent(file.name),
          },
          body: file,
        },
      );
      const json = (await res.json().catch(() => ({}))) as { id?: string; error?: string; code?: string };
      if (!res.ok || typeof json.id !== 'string' || !json.id.trim()) {
        throw new LoopxError(formatLoopxErrorMessage(json.error ?? `HTTP ${res.status}`, json.code), res.status, json.code);
      }
      return json.id;
    }),
  );
  const uploads = { stagingId, videos };
  if (review) stagedByReview.set(review, { host, files: [...files], uploads });
  return uploads;
}

export interface LaunchInput extends ReviewedLaunch { executionOwner?: 'core_turn'; agent: string; cwd: string; permission: GoalPermission; objective: string; title?: string; completion?: string; boundary?: string }
export async function previewGoal(token: string | undefined, input: LaunchInput, signal?: AbortSignal) {
  if ((input.unrestrictedExecutor || input.subscriptionSlot) && getLoopxHostId()) {
    throw new LoopxError(t('loopx.goal.noManagedLaunch'), 409, 'launch_owner_mismatch');
  }
  const request: LaunchInput = { ...input, executionOwner: 'core_turn' };
  const preview = await call<GoalPreview>(token, '/api/loopx/launch/preview', request, signal);
  if (preview.managedAgentId !== request.managedAgentId
      || preview.subscriptionSlot !== request.subscriptionSlot
      || (preview.continueGoal ?? true) !== (request.continueGoal ?? true)
      || preview.executionOwner !== 'core_turn'
      || (request.unrestrictedExecutor && (getLoopxHostId() || !preview.goalId || preview.unrestrictedExecutor !== request.unrestrictedExecutor
        || preview.agent !== request.agent || preview.goalAgent !== request.unrestrictedExecutor
        || preview.permission !== request.permission || !preview.proposalId
        || (preview.model ?? null) !== (request.model ?? null) || (preview.effort ?? null) !== (request.effort ?? null)))) {
    throw new LoopxError(t('loopx.goal.noManagedLaunch'), 409, 'launch_owner_mismatch');
  }
  return preview;
}

export interface ApplyInput extends ReviewedLaunch {
  executionOwner?: LaunchInput['executionOwner'];
  proposalId: string;
  agent: string;
  permission: GoalPermission;
  text?: string;
  /** Pictures the Goal starts with. Vision models receive native multimodal attachments; non-vision models receive stored paths. */
  images?: LaunchImage[];
  /** Pre-staged videos/files adopted into the managed Goal conversation before Turn 1 starts. */
  stagedUploads?: StagedLaunchUploads;
}

export interface LaunchImage { data: string; mimeType: string }
// A lost reply or an incomplete receipt does not authorize a fresh proposal.
export function mayHaveLaunched(error: unknown): boolean {
  return !(error instanceof LoopxError) || error.status >= 500 || error.code === 'managed_launch_unconfirmed';
}

export async function applyGoal(token: string | undefined, input: ApplyInput) {
  if ((input.unrestrictedExecutor || input.subscriptionSlot) && getLoopxHostId()) {
    throw new LoopxError(t('loopx.goal.noManagedLaunch'), 409, 'launch_owner_mismatch');
  }
  const done = await call<{ threadId: string; goalId: string; managedAgentId?: string; turnId?: string | null; reused?: boolean; delivery?: 'uncertain' }>(
    token,
    '/api/loopx/launch/apply',
    { ...input, executionOwner: 'core_turn', model: input.model ?? undefined, effort: input.effort ?? undefined },
  );
  if (((input.unrestrictedExecutor || input.subscriptionSlot) && getLoopxHostId())
      || (input.managedAgentId && done?.managedAgentId !== input.managedAgentId)
      || typeof done?.threadId !== 'string' || !done.threadId.trim()
      || typeof done.goalId !== 'string' || !done.goalId.trim() || (done.delivery !== undefined && done.delivery !== 'uncertain')) {
    throw new LoopxError(t('loopx.goal.checkManagedLaunch'), 409, 'managed_launch_unconfirmed');
  }
  return done;
}

export type CoreAutoContinueUpgrade =
  | { kind: 'managed' }
  | { kind: 'reviewed'; executorId: string };

/** Whether an existing local Workbench Goal conversation can bind & start Core auto-continue. */
export function coreAutoContinueUpgrade(
  binding: GoalBinding | null | undefined,
  agent: string | undefined,
  activationState: string | undefined,
  goalCaps: readonly GoalAgentCapability[] | undefined,
  ownerView: boolean,
): CoreAutoContinueUpgrade | null {
  if (!ownerView || !binding || !agent) return null;
  if (binding.basis !== 'workbench' || binding.managedLaunch || binding.handoff || binding.goalMissing) return null;
  if (activationState !== 'active') return null;
  const cap = goalCaps?.find((c) => c.agent === agent);
  if (!cap) return null;
  if (cap.managedLaunch && (binding.permission === 'workspace_auto' || binding.permission === 'full_access')) {
    return { kind: 'managed' };
  }
  if (cap.reviewedLaunch && cap.reviewedLaunch.executorId === binding.goalAgentId
    && (binding.permission === 'workspace_auto' || binding.permission === 'full_access')) {
    return { kind: 'reviewed', executorId: cap.reviewedLaunch.executorId };
  }
  return null;
}

export interface ActivateAutoContinueInput {
  unrestrictedExecutor?: string;
  model?: string | null;
  effort?: string | null;
}

export interface ActivateAutoContinueResult {
  threadId: string;
  goalId: string;
  managedAgentId?: string;
  sessionId?: string;
  reused?: boolean;
  delivery?: 'uncertain';
}

export async function activateGoalAutoContinue(
  token: string | undefined,
  threadId: string,
  input: ActivateAutoContinueInput = {},
): Promise<ActivateAutoContinueResult> {
  if (input.unrestrictedExecutor && getLoopxHostId()) {
    throw new LoopxError(t('loopx.goal.noManagedLaunch'), 409, 'launch_owner_mismatch');
  }
  const body = {
    ...(input.unrestrictedExecutor ? { unrestrictedExecutor: input.unrestrictedExecutor } : {}),
    ...(input.model ? { model: input.model } : {}),
    ...(input.effort ? { effort: input.effort } : {}),
  };
  const done = await call<ActivateAutoContinueResult>(
    token,
    `/api/loopx/launch/activate/${encodeURIComponent(threadId)}`,
    body,
  );
  if (input.unrestrictedExecutor && (getLoopxHostId()
    || typeof done?.threadId !== 'string' || !done.threadId.trim()
    || typeof done.goalId !== 'string' || !done.goalId.trim()
    || (done.delivery !== undefined && done.delivery !== 'uncertain'))) {
    throw new LoopxError(t('loopx.goal.checkManagedLaunch'), 409, 'managed_launch_unconfirmed');
  }
  return done;
}

export const fetchGoalBar = (token: string | undefined, threadId: string, refresh = false, signal?: AbortSignal) =>
  call<GoalBarRead>(token, `/api/loopx/goal/${encodeURIComponent(threadId)}${refresh ? '?refresh=1' : ''}`, undefined, signal);

export interface ControllerEffectiveLaunchConfig {
  schemaVersion: 'loopx_effective_launch_config_v0';
  startupFingerprint: string | null;
  startupFingerprintShort: string | null;
  fold: {
    configuredMode: 'off' | 'high_watermark';
    effectiveMode: 'keep_raw' | 'high_watermark';
    source: string;
    hostId: string | null;
    hostTier: string | null;
    hostSupportsFold: boolean;
    keepRawFallback: boolean;
    fallbackReason: 'fold_disabled' | 'host_unsupported' | null;
    highWatermarkRatio: number | null;
    highWatermarkTokens: number | null;
  };
  workspaceIsolation: {
    mode: 'git_worktree' | 'non_git_degraded';
    rollbackSafe: boolean;
    nonGitDegraded: boolean;
  };
}

export interface ControllerProfilePreview {
  iterationContext: 'fresh';
  operatorInput: boolean;
  workSelected: boolean;
  launchId?: string;
  workerWorkspace?: string;
  effectiveLaunchConfig?: ControllerEffectiveLaunchConfig;
}

export const previewControllerProfile = (token: string | undefined, threadId: string,
  input: { workspace: string; todoId: string; deadline: number; contextStrategy?: 'off' }, signal?: AbortSignal) =>
  call<ControllerProfilePreview>(token, `/api/loopx/controller-profile/${encodeURIComponent(threadId)}`, input, signal);

export interface ControllerLaunch {
  launchId: string;
  status: 'reviewed' | 'pending' | 'in_progress' | 'committed' | 'stopped' | 'failed' | 'review_changed' | 'unconfirmed';
  turnKey?: string;
}

const controllerLaunchPath = (threadId: string) => `/api/loopx/controller-launch/${encodeURIComponent(threadId)}`;
export const startControllerLaunch = (token: string | undefined, threadId: string, launchId: string, signal?: AbortSignal) =>
  call<ControllerLaunch>(token, controllerLaunchPath(threadId), { launchId }, signal);
export const fetchControllerLaunch = (token: string | undefined, threadId: string, launchId: string, signal?: AbortSignal) =>
  call<ControllerLaunch>(token, `${controllerLaunchPath(threadId)}?${new URLSearchParams({ launchId })}`, undefined, signal);

interface ControllerInput {
  operationId: string;
  workerSequence: number;
  dispatched: boolean;
  text?: string;
  answer?: string;
}

export interface ControllerTurn {
  goalId: string;
  agentId: string;
  turnKey: string;
  status: string;
  configuration?: { iterationContext: 'fresh' | 'resume'; operatorInput: boolean };
  inputEnabled?: true;
  executionLost?: true;
  goalActivation?: { state: 'active' | 'stopped'; title: string; sourceFingerprint: string };
  calls: { role: string; sequence: number; returned: boolean }[];
  input?: ControllerInput;
  inputs?: ControllerInput[];
  inputHasCapacity?: boolean;
}

const controllerTurnPath = (threadId: string) => `/api/loopx/controller-turn/${encodeURIComponent(threadId)}`;
export const fetchControllerTurn = (token: string | undefined, threadId: string, signal?: AbortSignal) =>
  call<ControllerTurn | null>(token, controllerTurnPath(threadId), undefined, signal);
export function submitControllerText(
  token: string | undefined, threadId: string, { goalId, agentId, turnKey }: ControllerTurn,
  input: { workerSequence: number; operationId: string; text: string },
) {
  const query = new URLSearchParams({ goalId, agentId, turnKey });
  return call<{ operationId: string; workerSequence: number; queued: true }>(token, `${controllerTurnPath(threadId)}?${query}`, input);
}

export function confirmedFullAccessDefault(cap: GoalAgentCapability | undefined): boolean {
  return Boolean(
    cap?.available
    && !getLoopxHostId()
    && cap.loopDefault === 'full_access'
    && cap.managedDefaultOnly === false
    && cap.permissions.some(p => p.id === 'full_access' && p.available),
  );
}

/** Which permission a new Goal conversation starts under for this agent: the agent's own default, else the first available. */
export function defaultGoalPermission(cap: GoalAgentCapability | undefined,
    managed?: { objective: string; hasMedia: boolean }): GoalPermission {
  if (cap?.loopDefault === 'read_only' && !getLoopxHostId()) return 'read_only';
  if (cap?.available && cap.loopDefault && !getLoopxHostId()
    && (!cap.managedDefaultOnly || cap.loopDefault !== 'full_access'
      || (managed && !managed.hasMedia && cap.managedLaunch?.fullAccess === true
        && managed.objective.trim().length <= (cap.managedLaunch.maxLength ?? 0)))
    && cap.permissions.some(p => p.available && p.id === cap.loopDefault)) return cap.loopDefault;
  const available = cap?.permissions.filter(p => p.available && p.id !== 'full_access');
  return available?.find(p => p.isDefault)?.id ?? available?.[0]?.id ?? 'read_only';
}

/**
 * Read when rendered, so a language switch applies at once. Writing without a sandbox is named as
 * such: the agent is only told to stay in the directory. Unknown counts as unsandboxed.
 */
export const permissionCopy = (p: GoalPermission, cap?: GoalAgentCapability): { label: string; hint: string } => {
  if (p === 'full_access') return { label: t('loopx.goal.perm.full_access'), hint: t('loopx.goal.perm.full_access.hint') };
  if (p === 'read_only') return { label: t('loopx.goal.perm.read_only'), hint: t('loopx.goal.perm.read_only.hint') };
  const sandboxed = cap?.permissions.find((row) => row.id === 'workspace_auto')?.sandboxed === true;
  return sandboxed
    ? { label: t('loopx.goal.perm.workspace_auto'), hint: t('loopx.goal.perm.workspace_auto.hint') }
    : { label: t('loopx.goal.perm.workspace_open'), hint: t('loopx.goal.perm.workspace_open.hint') };
};

/** The core's status words for the bar; a status the hub has no word for shows as the core said it, without the underscores. */
export function statusWord(status: string): string {
  switch (status) {
    case 'active': return t('loopx.running');
    case 'stopped': return t('loopx.stoppedShort');
    case 'connected_without_run': return t('loopx.goal.status.connected_without_run');
    case 'active_state_agent_todo': return t('loopx.goal.status.active_state_agent_todo');
    case 'active_state_user_gate': return t('loopx.goal.status.active_state_user_gate');
    case 'active_state_user_todo': return t('loopx.goal.status.active_state_user_todo');
    case 'state_refreshed': return t('loopx.goal.status.state_refreshed');
    case 'state_incomplete': return t('loopx.goal.status.state_incomplete');
    case 'state_projection_gap': return t('loopx.goal.status.state_projection_gap');
    case 'run_artifact_missing': return t('loopx.goal.status.run_artifact_missing');
    case 'side_effect_free_turn_archived': return t('loopx.goal.status.side_effect_free_turn_archived');
    case 'unknown': return t('loopx.goal.status.unknown');
    default: return status.replace(/_/g, ' ');
  }
}
