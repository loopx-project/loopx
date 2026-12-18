import { dispatchAdmission } from './worker-session-bindings.js';
import { isWorkerSessionRetrievalEnabled } from './worker-session-retrieval.js';
import { randomUUID } from 'node:crypto';
import { existsSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, isAbsolute, resolve } from 'node:path';
import type { AgentAdapter, UserQuestion } from './adapters/types.js';
import { mergeQuestionCompanions } from './adapters/questions.js';
import { isLoopxPermission, type LoopxBinding, type LoopxPermission } from './adapters/loopx/binding.js';
import type {
  LoopxService,
  PendingGoalCreatePromotion,
  PendingGoalCreateReconcileResult,
} from './adapters/loopx/service.js';
import { HttpError } from './errors.js';
import type { StoredEvent } from './events.js';
import { turnAnswer } from './coordination.js';
import type { Store } from './store.js';
import type { ThreadManager, ThreadView } from './threads.js';
import { isWithinWorkdirs } from './workdirs.js';
import { findCheckout } from './worktrees.js';
import {
  applyDispatchPresetPatch,
  builtinPresetId,
  DISPATCH_PRESETS_SETTING_KEY,
  hasRememberedAutoDispatchPreset,
  normalizePresetPermissionMode,
  parseBuiltinPresetAgentId,
  readDispatchPresetSettings,
  resolvePersistedDispatchPreset,
  type DispatchPreset,
  type DispatchPresetPatch,
  type DispatchPresetSettings,
} from './dispatch-presets.js';
import {
  MainConversationWakeRelay,
  STARTUP_RECONCILED_FINGERPRINT_PREFIX,
  type MainWakeSignal,
  type SupervisionWakePolicy,
} from './steward-main-wake.js';
import {
  parseStewardContextDeliveryConfig,
  type PendingStewardDeltaCommit,
  type StewardContextCaptureStore,
  type StewardContextDeliveryConfig,
  type StewardDeltaDeliveryTracker,
  type StewardSessionIdentity,
} from './steward-context-delivery.js';
import type { StewardReplanBridge } from './steward-replan-bridge.js';

export const STEWARD_OWNER_STEPS = ['money', 'outward', 'irreversible'] as const;
export type StewardOwnerStep = (typeof STEWARD_OWNER_STEPS)[number];

export const STEWARD_WORKSPACE_POLICIES = ['new', 'existing', 'existing_queue', 'none'] as const;
export type StewardWorkspacePolicy = (typeof STEWARD_WORKSPACE_POLICIES)[number];

export const STEWARD_TASK_STATUSES = [
  'awaiting_approval',
  'queued_workspace',
  'running',
  'idle',
  'completed',
  'failed',
  'cancelled',
  'user_intervened',
] as const;
export type StewardTaskStatus = (typeof STEWARD_TASK_STATUSES)[number];

export interface StewardWorkspaceResolved {
  path: string;
  worktree: { root: string; branch: string; of: string } | null;
  queued: boolean;
  queuedBehindTaskId: string | null;
  queuePosition: number | null;
}

export interface StewardReturnRoute {
  channel?: string;
  laneKey?: string;
  originId?: string;
  goalId?: string;
  goalInstanceId?: string;
  parentThreadId?: string;
}

export const STEWARD_TASK_PERMISSION_MODES = ['read_only', 'ask', 'auto_edit', 'full_access'] as const;
export type StewardTaskPermissionMode = (typeof STEWARD_TASK_PERMISSION_MODES)[number];

export interface StewardTaskRecord {
  id: string;
  planId: string | null;
  title: string;
  objective: string;
  doneWhen: string[];
  readonly: boolean;
  ownerStep: StewardOwnerStep | null;
  agent: string;
  model: string | null;
  effort: string | null;
  permissionMode?: StewardTaskPermissionMode | null;
  sourceCwd: string;
  resolvedCwd: string;
  lockDir: string | null;
  workspacePolicy: StewardWorkspacePolicy;
  workspaceResolved: StewardWorkspaceResolved;
  threadId: string | null;
  status: StewardTaskStatus;
  lastTurnId: string | null;
  expectedLastTurnId?: string | null;
  /** Keep explicit thread admission across approval and workspace waits. */
  queueIfThreadBusy?: boolean;
  returnRoute: StewardReturnRoute | null;
  clientRequestId?: string | null;
  resultSummary?: string | null;
  queueSeq: number | null;
  errorMessage: string | null;
  createdAt: string;
  updatedAt: string;
  startedAt: string | null;
  settledAt: string | null;
  promotedGoalId: string | null;
  promotedAt: string | null;
  supervisionFenced: boolean;
  approvalDeferred?: boolean;
  pendingPromotionProposalId?: string | null;
  mainWakeFingerprint?: string | null;
  mainWokenAt?: string | null;
}

export interface StewardPromoteTaskOptions {
  mode: 'attach' | 'create';
  goalId?: string;
  title?: string;
  objective?: string;
  completion?: string;
  boundary?: string;
  permission?: LoopxPermission;
  cwd?: string;
  agent?: string;
  acceptLanguage?: string;
}

export interface StewardPromoteTaskResult {
  task: StewardTaskRecord;
  mode: 'attach' | 'create';
  goalId: string;
  goalTitle: string;
  threadId: string | null;
  proposalId: string | null;
  alreadyPromoted: boolean;
  supervisionFenced: true;
  promotedAt: string;
}

export interface StewardTaskPlanItemInput {
  title: string;
  objective: string;
  doneWhen?: string[];
  readonly?: boolean;
  cwd?: string;
  repo?: string;
  agent?: string;
  model?: string | null;
  effort?: string | null;
  permissionMode?: StewardTaskPermissionMode | null;
  workspace?: StewardWorkspacePolicy;
  ownerStep?: StewardOwnerStep | null;
  skipProjectMemory?: boolean;
  clientRequestId?: string | null;
}

export interface StewardTaskPlanInput {
  tasks: StewardTaskPlanItemInput[];
  requireApproval?: boolean;
  returnRoute?: StewardReturnRoute | null;
}

export interface StewardTaskPlanResult {
  planId: string;
  status: 'started' | 'queued' | 'awaiting_approval' | 'partial';
  requiresApproval: boolean;
  blockedByOwnerSteps: StewardOwnerStep[];
  tasks: StewardTaskRecord[];
}

export interface StewardPlanTaskOverride {
  taskId: string;
  agent?: string;
  model?: string | null;
  effort?: string | null;
  permissionMode?: StewardTaskPermissionMode;
  readonly?: boolean;
  workspace?: StewardWorkspacePolicy;
}

export const STEWARD_PLAN_REMEMBER_SCOPES = ['none', 'thread', 'global'] as const;
export type StewardPlanRememberScope = (typeof STEWARD_PLAN_REMEMBER_SCOPES)[number];

export interface StewardApprovePlanOptions {
  rememberScope?: StewardPlanRememberScope;
  rememberPresetId?: string | null;
  rememberPresetName?: string | null;
}

export interface StewardSessionHandoffInput {
  mode: 'spawn' | 'continue';
  title?: string;
  objective?: string;
  message?: string;
  doneWhen?: string[];
  readonly?: boolean;
  cwd?: string;
  repo?: string;
  agent?: string;
  model?: string | null;
  effort?: string | null;
  permissionMode?: StewardTaskPermissionMode | null;
  workspace?: StewardWorkspacePolicy;
  ownerStep?: StewardOwnerStep | null;
  requireApproval?: boolean;
  targetKind?: 'workbench_thread' | 'local_session';
  targetId?: string;
  expectedLastTurnId?: string | null;
  queue?: boolean;
  returnRoute?: StewardReturnRoute | null;
  clientRequestId?: string | null;
}

export interface StewardSessionHandoffResult {
  mode: 'spawn' | 'continue';
  task: StewardTaskRecord;
  threadId: string | null;
  turnId: string | null;
  queuedId: string | null;
  imported: boolean;
  reused?: boolean;
}

export interface StewardAgentSendInput {
  threadId: string;
  message: string;
  expectedLastTurnId?: string | null;
  queue?: boolean;
}

export interface StewardAgentSendResult {
  threadId: string;
  turnId: string | null;
  queuedId: string | null;
  previousLastTurnId: string | null;
}

export interface StewardAgentInterruptResult {
  threadId: string;
  wasRunning: boolean;
  droppedQueued: number;
  taskId: string | null;
  dequeuedTaskId: string | null;
}

export const DEFAULT_PLAN_FAILURE_STOP_LOSS_THRESHOLD = 2;

export interface PlanStopLossDecision {
  tripped: boolean;
  failedCount: number;
  threshold: number;
  queuedSiblingIds: string[];
}

/**
 * Pure cascading plan-failure stop-loss decision (`SYS-8` / `J10`):
 * when a single dispatch plan accumulates `>= threshold` terminal failures,
 * remaining `queued_workspace` sibling tasks in that plan are halted rather than
 * launched into a broken plan.
 */
export function evaluatePlanStopLoss(
  planTasks: readonly Pick<StewardTaskRecord, 'id' | 'status'>[],
  threshold = DEFAULT_PLAN_FAILURE_STOP_LOSS_THRESHOLD,
): PlanStopLossDecision {
  const safeThreshold = Math.max(1, Math.trunc(threshold));
  let failedCount = 0;
  const queuedSiblingIds: string[] = [];
  for (const task of planTasks) {
    if (task.status === 'failed') failedCount += 1;
    else if (task.status === 'queued_workspace') queuedSiblingIds.push(task.id);
  }
  return {
    tripped: failedCount >= safeThreshold && queuedSiblingIds.length > 0,
    failedCount,
    threshold: safeThreshold,
    queuedSiblingIds,
  };
}

export interface StewardDispatchDeps {
  store: Store;
  manager: ThreadManager;
  adapters?: Map<string, AgentAdapter>;
  loopx?: LoopxService;
  captures?: StewardContextCaptureStore | null;
  deltaTracker?: StewardDeltaDeliveryTracker | null;
  deliveryConfig?: Partial<StewardContextDeliveryConfig>;
  replanBridge?: StewardReplanBridge | null;
  /** Opt-in flag for automatic child-task -> Main Conversation wake turns (defaults to `false`). */
  wakeEnabled?: boolean;
  /** Debounce/batching window (ms) for waking Main Conversations on child task results; 0 for deterministic tests. */
  wakeDebounceMs?: number;
  /** Optional clock override for MainConversationWakeRelay freshness guards. */
  wakeNow?: () => number;
  /** Optional daemon boot boundary override (ms since epoch) for MainConversationWakeRelay. */
  wakeStartedAtMs?: number;
  /** Optional maximum age (ms) for settled transitions eligible to wake Main Conversation. */
  maxWakeStaleAgeMs?: number;
}

interface StewardTaskRow {
  id: string;
  plan_id: string | null;
  title: string;
  objective: string;
  done_when_json: string;
  readonly: number;
  owner_step: string | null;
  agent: string;
  model: string | null;
  effort: string | null;
  permission_mode?: string | null;
  source_cwd: string;
  resolved_cwd: string;
  lock_dir: string | null;
  workspace_policy: string;
  workspace_resolved_json: string;
  thread_id: string | null;
  status: string;
  last_turn_id: string | null;
  has_expected_last_turn_id: number;
  approval_deferral?: string | null;
  expected_last_turn_id: string | null;
  queue_if_thread_busy: number;
  return_route_json: string | null;
  parent_goal_id?: string | null;
  parent_thread_id?: string | null;
  client_request_id?: string | null;
  result_summary?: string | null;
  queue_seq: number | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  settled_at: string | null;
  promoted_goal_id: string | null;
  promoted_at: string | null;
  supervision_fenced: number;
  pending_promotion_json?: string | null;
  main_wake_fingerprint?: string | null;
  main_woken_at?: string | null;
}

const MAX_PLAN_TASKS = 8;
// Reviewing an old receipt can change updated_at. Only a new handoff transfers a thread.
const THREAD_HANDOFF_ORDER = 'created_at DESC, rowid DESC';
// Exclude pending reservations from interruption, interaction and result routing.
const STARTED_TASK = '(started_at IS NOT NULL OR last_turn_id IS NOT NULL)';
const MAX_DONE_WHEN = 6;

function canonicalPath(input: string): string {
  const expanded = input.startsWith('~/') || input === '~' ? resolve(homedir(), input.slice(2)) : resolve(input);
  try {
    return realpathSync(expanded);
  } catch {
    return expanded;
  }
}

export function normalizeOwnerStep(value: unknown): StewardOwnerStep | null {
  if (value === undefined || value === null || value === '') return null;
  if (value === 'money' || value === 'outward' || value === 'irreversible') return value;
  throw new HttpError(400, `invalid_owner_step:${String(value)}`);
}

function normalizeWorkspacePolicy(value: unknown, readonly: boolean): StewardWorkspacePolicy {
  if (value === undefined || value === null || value === '') {
    return readonly ? 'none' : 'new';
  }
  if (value === 'shared') return readonly ? 'none' : 'existing_queue';
  if (value === 'readonly') return 'none';
  if (value === 'new' || value === 'existing' || value === 'existing_queue' || value === 'none') {
    return value;
  }
  throw new HttpError(400, `invalid_workspace_policy:${String(value)}`);
}

export function normalizeTaskPermissionMode(value: unknown, readonly: boolean): StewardTaskPermissionMode | null {
  if (value === undefined || value === null || value === '') return null;
  if (value !== 'read_only' && value !== 'ask' && value !== 'auto_edit' && value !== 'full_access') {
    throw new HttpError(400, `invalid_permission_mode:${String(value)}`);
  }
  if (readonly && (value === 'auto_edit' || value === 'full_access')) {
    throw new HttpError(400, 'readonly_task_cannot_use_writable_permission');
  }
  return value;
}

function normalizeClientRequestId(value: unknown): string | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== 'string') throw new HttpError(400, 'invalid_client_request_id');
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (trimmed.length > 128) throw new HttpError(400, 'client_request_id_too_long');
  return trimmed;
}

function clipResultSummary(text: string | null | undefined, max = 400): string | null {
  if (!text) return null;
  const cleaned = text.trim();
  if (!cleaned) return null;
  return cleaned.length > max ? `${cleaned.slice(0, max - 1)}…` : cleaned;
}

export function normalizeDoneWhen(value: unknown, readonly: boolean): string[] {
  if (value === undefined || value === null) {
    if (!readonly) throw new HttpError(400, 'done_when_required_for_writable_task');
    return [];
  }
  if (!Array.isArray(value)) throw new HttpError(400, 'done_when_must_be_array');
  const cleaned = value
    .map((item) => (typeof item === 'string' ? item.trim() : ''))
    .filter((item) => item.length > 0);
  if (!readonly && cleaned.length === 0) {
    throw new HttpError(400, 'done_when_required_for_writable_task');
  }
  if (cleaned.length > MAX_DONE_WHEN) {
    throw new HttpError(400, `done_when_exceeds_limit:${MAX_DONE_WHEN}`);
  }
  return cleaned;
}

function buildWorkerPrompt(task: {
  title: string;
  objective: string;
  doneWhen: string[];
  readonly: boolean;
  projectMemoryContext?: string | null;
}): string {
  const lines: string[] = [];
  if (task.readonly) {
    lines.push('[Read-only task] Inspect and answer with evidence only. Do not edit files, commit, push, or perform external writes.');
  }
  lines.push(`Task: ${task.title}`);
  lines.push(task.objective);
  if (task.projectMemoryContext) {
    lines.push('');
    lines.push(task.projectMemoryContext);
  }
  if (task.doneWhen.length > 0) {
    lines.push('');
    lines.push('Acceptance criteria (done_when) — report verifiable evidence for each item before claiming completion:');
    task.doneWhen.forEach((criterion, index) => {
      lines.push(`${index + 1}. ${criterion}`);
    });
  }
  if (!task.readonly) {
    lines.push('Report what was verified and any remaining work or blocker.');
  }
  return lines.join('\n');
}

function parsePendingPromotionJson(raw: string | null | undefined): PendingGoalCreatePromotion | null {
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as Partial<PendingGoalCreatePromotion> | null;
    if (
      !parsed ||
      parsed.mode !== 'create' ||
      typeof parsed.proposalId !== 'string' ||
      !parsed.proposalId.trim() ||
      typeof parsed.goalId !== 'string' ||
      !parsed.goalId.trim()
    ) {
      return null;
    }
    return {
      mode: 'create',
      proposalId: parsed.proposalId.trim(),
      operationId: typeof parsed.operationId === 'string' ? parsed.operationId : '',
      goalId: parsed.goalId.trim(),
      goalTitle: typeof parsed.goalTitle === 'string' ? parsed.goalTitle : parsed.goalId.trim(),
      goalAgentId: typeof parsed.goalAgentId === 'string' ? parsed.goalAgentId : '',
      workspace: typeof parsed.workspace === 'string' ? parsed.workspace : '',
      permission: isLoopxPermission(parsed.permission) ? parsed.permission : 'workspace_auto',
      startedAt: typeof parsed.startedAt === 'string' ? parsed.startedAt : new Date().toISOString(),
      ...(typeof parsed.coreOrigin === 'string' && parsed.coreOrigin.trim()
        ? { coreOrigin: parsed.coreOrigin.trim() }
        : {}),
    };
  } catch {
    return null;
  }
}

function rowToTask(row: StewardTaskRow): StewardTaskRecord {
  const pendingPromotion = parsePendingPromotionJson(row.pending_promotion_json);
  const parsedRoute = row.return_route_json ? (JSON.parse(row.return_route_json) as StewardReturnRoute) : null;
  const returnRoute: StewardReturnRoute | null = parsedRoute
    ? {
        ...parsedRoute,
        ...(row.parent_goal_id && !parsedRoute.goalId ? { goalId: row.parent_goal_id } : {}),
        ...(row.parent_thread_id && !parsedRoute.parentThreadId ? { parentThreadId: row.parent_thread_id } : {}),
      }
    : row.parent_goal_id || row.parent_thread_id
      ? {
          ...(row.parent_goal_id ? { goalId: row.parent_goal_id } : {}),
          ...(row.parent_thread_id ? { parentThreadId: row.parent_thread_id } : {}),
        }
      : null;
  return {
    id: row.id,
    planId: row.plan_id,
    title: row.title,
    objective: row.objective,
    doneWhen: JSON.parse(row.done_when_json) as string[],
    readonly: row.readonly === 1,
    ownerStep: row.owner_step ? (row.owner_step as StewardOwnerStep) : null,
    agent: row.agent,
    model: row.model,
    effort: row.effort,
    ...(row.permission_mode ? { permissionMode: row.permission_mode as StewardTaskPermissionMode } : {}),
    sourceCwd: row.source_cwd,
    resolvedCwd: row.resolved_cwd,
    lockDir: row.lock_dir,
    workspacePolicy: row.workspace_policy as StewardWorkspacePolicy,
    workspaceResolved: JSON.parse(row.workspace_resolved_json) as StewardWorkspaceResolved,
    threadId: row.thread_id,
    status: row.status as StewardTaskStatus,
    // Older queues stored the previous turn here even before admission.
    lastTurnId: row.status === 'queued_workspace' || row.status === 'awaiting_approval' ? null : row.last_turn_id,
    ...(row.queue_if_thread_busy === 1 ? { queueIfThreadBusy: true } : {}),
    ...(row.status === 'awaiting_approval' && row.approval_deferral ? { approvalDeferred: true } : {}),
    ...(row.has_expected_last_turn_id === 1 ? { expectedLastTurnId: row.expected_last_turn_id } : {}),
    returnRoute,
    ...(row.client_request_id ? { clientRequestId: row.client_request_id } : {}),
    ...(row.result_summary ? { resultSummary: row.result_summary } : {}),
    queueSeq: row.queue_seq,
    errorMessage: row.error_message,
    createdAt: row.created_at,
    updatedAt: row.updated_at,
    startedAt: row.started_at,
    settledAt: row.settled_at,
    promotedGoalId: row.promoted_goal_id ?? null,
    promotedAt: row.promoted_at ?? null,
    supervisionFenced: row.supervision_fenced === 1,
    ...(pendingPromotion ? { pendingPromotionProposalId: pendingPromotion.proposalId } : {}),
    ...(row.main_wake_fingerprint ? { mainWakeFingerprint: row.main_wake_fingerprint } : {}),
    ...(row.main_woken_at ? { mainWokenAt: row.main_woken_at } : {}),
  };
}

interface WorkerInterrupt {
  turnId: string | null;
  requests: number;
  accepted: boolean;
  terminal?: StoredEvent;
}

/**
 * Headless Super Agent execution kernel for Workbench Steward (Slice 1):
 * - Multi-task `task_plan` with main-chat direct start and 3 red-line `owner_step` gates.
 * - Automatic workdir/agent resolution, isolated git worktrees, and per-directory FIFO write mutex.
 * - Fenced `session_handoff` (`spawn` / `continue`), `agent_send`, `agent_interrupt`, and durable `done_when` ledger.
 */
export class StewardDispatchService {
  private readonly dirMutexes = new Map<string, Promise<void>>();
  // Admission can await overrides and directory ownership while the durable
  // task still looks like a pending approval. Plan and task IDs can overlap.
  private readonly admittingTasks = new Set<string>();
  /** Tracks tasks whose interrupt was requested while their Turn is still winding down. */
  private readonly pendingInterrupts = new Map<string, WorkerInterrupt>();
  /** Tracks in-process promoteTaskToGoal calls to reject true concurrent promotions without blocking crash recovery. */
  private readonly activePromotions = new Set<string>();
  /** Tracks in-flight startup/background promotion reconciliations per task. */
  private readonly promotionReconciliations = new Map<string, Promise<PendingGoalCreateReconcileResult | null>>();
  private readonly skipMemoryTasks = new Set<string>();
  private readonly trackedWorkerDeltaTurns = new Set<string>();
  /** In-flight idempotent sessionHandoff requests keyed by `<parentThreadId>::<clientRequestId>`. */
  private readonly inflightClientRequests = new Map<string, { fingerprint: string; promise: Promise<StewardSessionHandoffResult> }>();
  private projectMemoryProvider: ((projectRoot: string) => string | null) | null = null;
  private supervisionWakePolicy: SupervisionWakePolicy | null = null;
  private replanBridge: StewardReplanBridge | null = null;
  readonly mainWake: MainConversationWakeRelay;
  private readonly unsubscribe: () => void;
  private disposed = false;

  constructor(private readonly deps: StewardDispatchDeps) {
    this.initSchema();
    this.replanBridge = deps.replanBridge ?? null;
    this.mainWake = new MainConversationWakeRelay({
      store: deps.store,
      manager: deps.manager,
      loopx: deps.loopx,
      captures: deps.captures ?? null,
      deltaTracker: deps.deltaTracker ?? null,
      deliveryConfig: deps.deliveryConfig,
      getTask: (taskId) => this.getTask(taskId),
      latestTaskForThread: (threadId) => this.latestTaskForThread(threadId),
      hasDeferral: (id, turnId) => Boolean(deps.store.db.prepare(
        'SELECT 1 FROM steward_tasks WHERE id = ? AND deferred_wake_turn_id = ? AND last_turn_id = ?',
      ).get(id, turnId, turnId)),
      takeDeferral: (id, turnId) => Boolean(deps.store.db.prepare(
        'UPDATE steward_tasks SET deferred_wake_turn_id = NULL WHERE id = ? AND deferred_wake_turn_id = ? AND last_turn_id = ?',
      ).run(id, turnId, turnId).changes),
      markDelivered: (taskId, fingerprint, wokenAt) => this.markMainWakeDelivered(taskId, fingerprint, wokenAt),
      enabled: deps.wakeEnabled,
      debounceMs: deps.wakeDebounceMs,
      now: deps.wakeNow,
      startedAtMs: deps.wakeStartedAtMs,
      maxStaleAgeMs: deps.maxWakeStaleAgeMs,
    });
    if (deps.loopx?.inlineTurns) deps.loopx.inlineTurns.dispatch = this;
    this.reconcileOnStart();
    this.deps.manager.withdrawQueuedHandoffs = this.withdrawQueuedHandoffs;
    this.unsubscribe = this.deps.manager.subscribe((ev) => {
      this.onThreadEvent(ev);
      if (deps.loopx?.inlineTurns && ['approval.request', 'approval.resolved', 'input.request', 'input.resolved'].includes(ev.type)) {
        deps.loopx.inlineTurns.changed(this.latestTaskForThread(ev.threadId)?.returnRoute?.goalId);
      }
    });
  }

  setProjectMemoryProvider(provider: ((projectRoot: string) => string | null) | null): void {
    this.projectMemoryProvider = provider;
  }

  setReplanBridge(bridge: StewardReplanBridge | null): void {
    this.replanBridge = bridge;
  }

  private resolveWorkerSessionIdentity(threadId: string, task?: StewardTaskRecord | null): StewardSessionIdentity | null {
    const rec = this.deps.store.getThread(threadId);
    if (!rec) return null;
    const binding = this.deps.loopx?.binding(threadId) ?? null;
    return {
      threadId,
      agentSessionId: rec.agentSessionId ?? null,
      goalId: binding?.goalId ?? task?.promotedGoalId ?? task?.returnRoute?.goalId ?? null,
      goalInstanceId: binding?.goalInstanceId ?? task?.returnRoute?.goalInstanceId ?? null,
      permissionScope: rec.permissionMode ?? task?.permissionMode ?? null,
    };
  }

  private prepareDispatchProjectMemory(input: {
    task: StewardTaskRecord;
    thread: ThreadView;
    isContinuation: boolean;
    rawMemory: string | null;
  }): {
    inlineMemory: string | null;
    pendingDeltaCommit: PendingStewardDeltaCommit | null;
  } {
    if (!input.rawMemory) return { inlineMemory: null, pendingDeltaCommit: null };
    const cfg = parseStewardContextDeliveryConfig(process.env, this.deps.deliveryConfig);
    const captures = cfg.captureEnabled ? (this.deps.captures ?? null) : null;
    const deltaTracker = cfg.captureEnabled && cfg.deltaEnabled ? (this.deps.deltaTracker ?? null) : null;

    if (!captures) {
      return {
        inlineMemory: input.isContinuation ? null : input.rawMemory,
        pendingDeltaCommit: null,
      };
    }

    const identity: StewardSessionIdentity = this.resolveWorkerSessionIdentity(input.thread.id, input.task) ?? {
      threadId: input.thread.id,
      agentSessionId: null,
      goalId: input.task.promotedGoalId ?? input.task.returnRoute?.goalId ?? null,
      goalInstanceId: input.task.returnRoute?.goalInstanceId ?? null,
      permissionScope: input.task.permissionMode ?? null,
    };
    const needsOffload = input.rawMemory.length > cfg.maxInlineSegmentChars;
    let pendingDeltaCommit: PendingStewardDeltaCommit | null = null;
    let memoryUnchanged = false;
    let captureReceipt = null;

    if (needsOffload || deltaTracker) {
      captureReceipt = captures.captureSegments({
        scope: {
          sourceKind: 'steward_dispatch',
          sourceId: input.task.id,
          goalId: identity.goalId,
          goalInstanceId: identity.goalInstanceId,
          parentThreadId: input.task.returnRoute?.parentThreadId ?? input.task.returnRoute?.originId ?? null,
        },
        segments: {
          projectMemory: input.rawMemory,
          doneWhen: input.task.doneWhen,
        },
      });
    }

    if (deltaTracker && captureReceipt) {
      const prepared = deltaTracker.prepareTurnDelta({
        channel: 'worker_dispatch',
        identity,
        captureId: captureReceipt.captureId,
        sections: { projectMemory: input.rawMemory },
        deltaEnabled: cfg.deltaEnabled,
      });
      pendingDeltaCommit = prepared.pendingCommit;
      memoryUnchanged = prepared.primed && prepared.unchangedSectionKeys.has('projectMemory');
    }

    // On primed continuation turns, elide unchanged projectMemory completely; inject only when changed!
    if (input.isContinuation && (memoryUnchanged || !deltaTracker)) {
      return { inlineMemory: null, pendingDeltaCommit };
    }
    if (needsOffload && captureReceipt) {
      const ref = captureReceipt.buildReadReference('/projectMemory', input.rawMemory);
      const preview = `${input.rawMemory.slice(0, cfg.maxInlineSegmentChars).trimEnd()}…\n[projectMemory offloaded: status=${ref.status} captureId=${ref.captureId} sha256=${ref.sha256} pointer=${ref.pointer} bytes=${ref.byteLength}]`;
      return { inlineMemory: preview, pendingDeltaCommit };
    }
    return { inlineMemory: input.rawMemory, pendingDeltaCommit };
  }

  /** Wire automatic supervision deferral/recheck policy for Main Conversation child-task wakes. */
  setSupervisionWakePolicy(policy: SupervisionWakePolicy | null): void {
    this.supervisionWakePolicy = policy;
    this.mainWake.setSupervisionPolicy(policy);
    if (policy) this.restoreDeferredWakes(policy);
  }

  private restoreDeferredWakes(policy: SupervisionWakePolicy): void {
    // Only recover a handoff recorded when both supervision and parent wake were active.
    // A missing delivery fingerprint alone is never evidence that a wake was owed.
    const db = this.deps.store.db;
    if (!this.mainWake.isEnabled()) {
      db.exec('UPDATE steward_tasks SET deferred_wake_turn_id = NULL WHERE deferred_wake_turn_id IS NOT NULL');
      return;
    }
    const deferred = db.prepare(
      `SELECT id FROM steward_tasks WHERE deferred_wake_turn_id IS NOT NULL AND deferred_wake_turn_id = last_turn_id AND status IN ('idle', 'failed')`,
    ).all() as Array<{ id: string }>;
    for (const { id } of deferred) {
      const task = this.getTask(id);
      if (!task?.threadId || !task.lastTurnId || (task.status !== 'idle' && task.status !== 'failed')) continue;
      if (this.deps.store.latestStartedTurn(task.threadId)?.turnId !== task.lastTurnId) continue;
      if (task.promotedGoalId || task.supervisionFenced || this.latestTaskForThread(task.threadId)?.id !== id) continue;
      policy.queueRecovery(task);
      if (!policy.hasPendingRecovery(task)) {
        const review = policy.currentTaskEvidence(task)?.review;
        this.notifyMainWake(task.id, {
          reason: task.status,
          turnId: task.lastTurnId,
          ...(task.status === 'idle' && review?.reviewStatus === 'pending_verification'
            ? { reviewSummary: review.lastSummary } : {}),
        });
      }
    }
  }

  /** Schedule a debounced Main Conversation wake for a task (no-op for non-main or ineligible tasks). */
  notifyMainWake(taskId: string, signal: MainWakeSignal): boolean {
    if (this.disposed) return false;
    const task = this.getTask(taskId);
    if (!task) return false;
    return this.mainWake.schedule(task, signal);
  }

  private markMainWakeDelivered(taskId: string, fingerprint: string, wokenAt: string): void {
    this.deps.store.db
      .prepare(`UPDATE steward_tasks SET main_wake_fingerprint = ?, main_woken_at = ? WHERE id = ?`)
      .run(fingerprint, wokenAt, taskId);
  }

  markTaskCompleted(taskId: string, opts: { summary?: string | null } = {}): StewardTaskRecord | null {
    const task = this.getTask(taskId);
    if (!task) return null;
    const prevSettledAt = task.settledAt;
    const now = new Date().toISOString();
    task.status = 'completed';
    task.settledAt = now;
    task.updatedAt = now;
    this.updateTask(task);
    this.replanBridge?.resolveForTask(taskId);
    this.mainWake.schedule(
      task,
      {
        reason: 'completed',
        turnId: task.lastTurnId,
        reviewSummary: opts.summary ?? null,
      },
      { transitionAtIso: prevSettledAt },
    );
    if (task.lockDir) {
      const lockDir = task.lockDir;
      queueMicrotask(() => {
        void this.drainWorkspaceQueue(lockDir).catch(() => undefined);
      });
    }
    return task;
  }

  markTaskReworkRunning(taskId: string, turnId: string | null): StewardTaskRecord | null {
    const task = this.getTask(taskId);
    if (!task) return null;
    const now = new Date().toISOString();
    task.status = 'running';
    if (turnId) task.lastTurnId = turnId;
    task.settledAt = null;
    task.updatedAt = now;
    this.updateTask(task);
    this.mainWake.clearStartupReconciled(taskId);
    this.mainWake.cancelPendingTask(taskId);
    return task;
  }

  dispose(): void {
    this.disposed = true;
    if (this.deps.loopx?.inlineTurns?.dispatch === this) this.deps.loopx.inlineTurns.dispatch = undefined;
    this.mainWake.dispose();
    this.unsubscribe();
    if (this.deps.manager.withdrawQueuedHandoffs === this.withdrawQueuedHandoffs) {
      delete this.deps.manager.withdrawQueuedHandoffs;
    }
  }

  private initSchema(): void {
    this.deps.store.db.exec(`
      CREATE TABLE IF NOT EXISTS steward_tasks (
        id TEXT PRIMARY KEY,
        plan_id TEXT,
        title TEXT NOT NULL,
        objective TEXT NOT NULL,
        done_when_json TEXT NOT NULL,
        readonly INTEGER NOT NULL DEFAULT 0,
        owner_step TEXT,
        agent TEXT NOT NULL,
        model TEXT,
        effort TEXT,
        permission_mode TEXT,
        source_cwd TEXT NOT NULL,
        resolved_cwd TEXT NOT NULL,
        lock_dir TEXT,
        workspace_policy TEXT NOT NULL,
        workspace_resolved_json TEXT NOT NULL,
        thread_id TEXT,
        status TEXT NOT NULL,
        last_turn_id TEXT,
        has_expected_last_turn_id INTEGER NOT NULL DEFAULT 0,
        expected_last_turn_id TEXT,
        queue_if_thread_busy INTEGER NOT NULL DEFAULT 0,
        return_route_json TEXT,
        parent_goal_id TEXT,
        parent_thread_id TEXT,
        client_request_id TEXT,
        result_summary TEXT,
        queue_seq INTEGER,
        error_message TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        started_at TEXT,
        settled_at TEXT,
        promoted_goal_id TEXT,
        promoted_at TEXT,
        supervision_fenced INTEGER NOT NULL DEFAULT 0,
        pending_promotion_json TEXT,
        deferred_wake_turn_id TEXT,
        main_wake_fingerprint TEXT,
        main_woken_at TEXT
      );
      CREATE INDEX IF NOT EXISTS idx_steward_tasks_plan ON steward_tasks(plan_id);
      CREATE INDEX IF NOT EXISTS idx_steward_tasks_thread ON steward_tasks(thread_id);
      CREATE INDEX IF NOT EXISTS idx_steward_tasks_lock_status ON steward_tasks(lock_dir, status, queue_seq);
    `);
    // Idempotent ALTER TABLE migrations for existing SQLite databases created before S2/S4 columns.
    const cols = new Set(
      (this.deps.store.db.prepare(`PRAGMA table_info(steward_tasks)`).all() as Array<{ name: string }>).map(
        (col) => col.name,
      ),
    );
    if (!cols.has('approval_deferral')) {
      this.deps.store.db.exec('ALTER TABLE steward_tasks ADD COLUMN approval_deferral TEXT');
    }
    if (!cols.has('has_expected_last_turn_id')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN has_expected_last_turn_id INTEGER NOT NULL DEFAULT 0`);
    }
    if (!cols.has('expected_last_turn_id')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN expected_last_turn_id TEXT`);
    }
    if (!cols.has('queue_if_thread_busy')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN queue_if_thread_busy INTEGER NOT NULL DEFAULT 0`);
    }
    if (!cols.has('promoted_goal_id')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN promoted_goal_id TEXT`);
    }
    if (!cols.has('promoted_at')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN promoted_at TEXT`);
    }
    if (!cols.has('supervision_fenced')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN supervision_fenced INTEGER NOT NULL DEFAULT 0`);
    }
    if (!cols.has('pending_promotion_json')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN pending_promotion_json TEXT`);
    }
    if (!cols.has('permission_mode')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN permission_mode TEXT`);
    }
    if (!cols.has('parent_goal_id')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN parent_goal_id TEXT`);
    }
    if (!cols.has('parent_thread_id')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN parent_thread_id TEXT`);
    }
    if (!cols.has('client_request_id')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN client_request_id TEXT`);
    }
    if (!cols.has('result_summary')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN result_summary TEXT`);
    }
    if (!cols.has('deferred_wake_turn_id')) {
      this.deps.store.db.exec('ALTER TABLE steward_tasks ADD COLUMN deferred_wake_turn_id TEXT');
    }
    const migratedMainWake = !cols.has('main_wake_fingerprint');
    if (migratedMainWake) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN main_wake_fingerprint TEXT`);
    }
    if (!cols.has('main_woken_at')) {
      this.deps.store.db.exec(`ALTER TABLE steward_tasks ADD COLUMN main_woken_at TEXT`);
    }
    if (migratedMainWake) {
      // Mark pre-migration settled tasks as already accounted for so upgrading never replays historical wakes.
      this.deps.store.db.exec(`
        UPDATE steward_tasks
        SET
          main_wake_fingerprint = status || ':' || COALESCE(last_turn_id, settled_at, updated_at),
          main_woken_at = COALESCE(settled_at, updated_at)
        WHERE status IN ('completed', 'idle', 'failed', 'cancelled', 'user_intervened')
          AND main_wake_fingerprint IS NULL;
      `);
    }
    this.deps.store.db.exec(`
      CREATE INDEX IF NOT EXISTS idx_steward_deferred_wake ON steward_tasks(deferred_wake_turn_id) WHERE deferred_wake_turn_id IS NOT NULL;
      CREATE INDEX IF NOT EXISTS idx_steward_tasks_promoted_goal ON steward_tasks(promoted_goal_id);
      CREATE INDEX IF NOT EXISTS idx_steward_tasks_parent_goal ON steward_tasks(parent_goal_id);
      CREATE INDEX IF NOT EXISTS idx_steward_tasks_parent_thread ON steward_tasks(parent_thread_id);
      CREATE INDEX IF NOT EXISTS idx_steward_goal_recent ON steward_tasks(parent_goal_id, updated_at);
      CREATE INDEX IF NOT EXISTS idx_steward_parent_recent ON steward_tasks(parent_thread_id, updated_at);
      CREATE UNIQUE INDEX IF NOT EXISTS idx_steward_tasks_client_req
        ON steward_tasks(COALESCE(parent_thread_id, ''), client_request_id)
        WHERE client_request_id IS NOT NULL;
    `);
    // Backfill parent Goal / thread ownership columns for tasks persisted before these columns existed.
    this.deps.store.db.exec(`
      UPDATE steward_tasks
      SET
        parent_goal_id = COALESCE(parent_goal_id, NULLIF(TRIM(json_extract(return_route_json, '$.goalId')), '')),
        parent_thread_id = COALESCE(
          parent_thread_id,
          NULLIF(TRIM(json_extract(return_route_json, '$.parentThreadId')), ''),
          CASE
            WHEN json_extract(return_route_json, '$.channel') = 'main_conversation'
            THEN NULLIF(TRIM(json_extract(return_route_json, '$.originId')), '')
            ELSE NULL
          END
        )
      WHERE return_route_json IS NOT NULL
        AND (parent_goal_id IS NULL OR parent_thread_id IS NULL);
    `);
  }

  private reconcileOnStart(): void {
    const running = this.deps.store.db
      .prepare(`SELECT t.*, EXISTS (
          SELECT 1 FROM steward_tasks prior
          WHERE prior.thread_id = t.thread_id AND prior.last_turn_id = t.last_turn_id
            AND prior.status = 'running' AND prior.started_at IS NOT NULL
            AND prior.rowid < t.rowid AND prior.created_at < t.created_at
        ) AS earlier_owner
        FROM steward_tasks t WHERE t.status = 'running'`)
      .all() as unknown as Array<StewardTaskRow & { earlier_owner: number }>;
    const now = new Date().toISOString();
    const lockDirs = new Set<string>();
    for (const row of running) {
      const thread = row.thread_id ? this.deps.store.getThread(row.thread_id) : null;
      // Workspace reservations survive restart, in-memory thread queues do not.
      // A draft that never started cannot inherit the thread's last terminal event.
      // Older versions initialized a continuation with its optimistic fence.
      // A newly admitted turn can never have the same id as its predecessor.
      // Without an explicit fence require both a competing earlier owner in
      // this startup snapshot and an actual start predating the new request.
      const predecessorOnly = row.plan_id === null && row.last_turn_id !== null && (
        row.has_expected_last_turn_id === 1
          ? row.last_turn_id === row.expected_last_turn_id
          : row.earlier_owner === 1 && !!row.thread_id && row.result_summary === null
            && this.deps.store.listTurnEvents(row.thread_id, row.last_turn_id)
              .some(ev => ev.type === 'turn.started' && Date.parse(ev.ts) < Date.parse(row.created_at))
      );
      const unstarted = !!row.thread_id && (predecessorOnly || (row.started_at === null && row.last_turn_id === null));
      if (unstarted || !thread || thread.status !== 'running') {
        const nextStatus: StewardTaskStatus = unstarted || thread?.status === 'error' ? 'failed' : 'idle';
        // Preserve the child thread's actual terminal timestamp rather than stamping daemon boot `now`,
        // and mark this reconciled turn so restart catch-up never wakes Main Conversation chat.
        const lastTurnId =
          unstarted ? null : row.last_turn_id ?? (row.thread_id ? this.deps.store.listTurns(row.thread_id).at(-1)?.turnId ?? null : null);
        const lastTerminalTs =
          row.thread_id && lastTurnId
            ? this.deps.store
                .listTurnEvents(row.thread_id, lastTurnId)
                .filter((ev) => ev.type === 'turn.done' || ev.type === 'turn.error')
                .at(-1)?.ts ?? null
            : null;
        const settledAt = unstarted ? now : lastTerminalTs ?? thread?.updatedAt ?? row.updated_at ?? row.started_at ?? row.created_at ?? now;
        const token = lastTurnId ?? settledAt;
        const reconciledFp = `${STARTUP_RECONCILED_FINGERPRINT_PREFIX}${token}`;
        this.deps.store.db
          .prepare(
            `UPDATE steward_tasks
             SET status = ?,
                 error_message = COALESCE(?, error_message),
                 last_turn_id = ?, started_at = ?,
                 settled_at = ?,
                 updated_at = ?,
                 main_wake_fingerprint = COALESCE(main_wake_fingerprint, ?),
                 main_woken_at = COALESCE(main_woken_at, ?)
             WHERE id = ?`,
          )
          .run(nextStatus, predecessorOnly ? 'Interrupted before queued turn binding was confirmed'
            : unstarted ? 'Interrupted before queued turn started' : null,
            lastTurnId, unstarted ? null : row.started_at, settledAt, now, reconciledFp, settledAt, row.id);
        this.mainWake.markStartupReconciled(row.id, token);
        if (row.lock_dir) lockDirs.add(row.lock_dir);
      }
    }
    for (const lockDir of lockDirs) {
      void this.drainWorkspaceQueue(lockDir).catch(() => undefined);
    }

    // Reconcile any S4 Goal promotions interrupted by a daemon crash or lost Core apply reply.
    void this.reconcilePendingPromotions();
  }

  private withDirMutex<T>(lockKey: string, fn: () => Promise<T>): Promise<T> {
    const prev = this.dirMutexes.get(lockKey) ?? Promise.resolve();
    let release!: () => void;
    const gate = new Promise<void>((resolvePromise) => {
      release = resolvePromise;
    });
    const chain = prev.catch(() => undefined).then(() => gate);
    this.dirMutexes.set(lockKey, chain);
    return prev
      .catch(() => undefined)
      .then(fn)
      .finally(() => {
        release();
        if (this.dirMutexes.get(lockKey) === chain) {
          this.dirMutexes.delete(lockKey);
        }
      });
  }

  private nextQueueSeq(): number {
    const row = this.deps.store.db
      .prepare(`SELECT COALESCE(MAX(queue_seq), 0) AS max_seq FROM steward_tasks`)
      .get() as { max_seq: number } | undefined;
    return (row?.max_seq ?? 0) + 1;
  }

  private normalizeReturnRoute(raw: StewardReturnRoute | null | undefined): StewardReturnRoute | null {
    if (!raw || typeof raw !== 'object') return null;
    const channel = typeof raw.channel === 'string' && raw.channel.trim() ? raw.channel.trim() : undefined;
    const laneKey = typeof raw.laneKey === 'string' && raw.laneKey.trim() ? raw.laneKey.trim() : undefined;
    const originId = typeof raw.originId === 'string' && raw.originId.trim() ? raw.originId.trim() : undefined;
    let goalInstanceId: string | undefined;
    let goalId = typeof raw.goalId === 'string' && raw.goalId.trim() ? raw.goalId.trim() : undefined;
    const parentThreadId =
      typeof raw.parentThreadId === 'string' && raw.parentThreadId.trim()
        ? raw.parentThreadId.trim()
        : channel === 'main_conversation'
          ? originId
          : undefined;
    if (channel === 'main_conversation' && !parentThreadId) {
      throw new HttpError(400, 'parent_thread_required');
    }
    if (parentThreadId) {
      const parentThread = this.deps.store.getThread(parentThreadId);
      if (!parentThread) throw new HttpError(404, 'parent_thread_not_found');
      if (this.deps.loopx) {
        const binding = this.deps.loopx.binding(parentThreadId);
        if (!binding?.goalId) {
          if (channel === 'main_conversation' || goalId) {
            throw new HttpError(409, 'parent_thread_not_bound_to_goal');
          }
        } else {
          if (goalId && goalId !== binding.goalId) {
            throw new HttpError(409, 'parent_goal_mismatch');
          }
          goalId = binding.goalId;
          // Only the original parent binding can supply the lifetime, never the caller.
          if (channel === 'main_conversation') goalInstanceId = binding.goalInstanceId ?? undefined;
        }
      }
    }
    if (!channel && !laneKey && !originId && !goalId && !parentThreadId) return null;
    return {
      ...(channel ? { channel } : {}),
      ...(laneKey ? { laneKey } : {}),
      ...(originId ? { originId } : {}),
      ...(goalId ? { goalId } : {}),
      ...(goalInstanceId ? { goalInstanceId } : {}),
      ...(parentThreadId ? { parentThreadId } : {}),
    };
  }

  /**
   * Validate and resolve a Main Conversation query scope (`goalId` and/or `parentThreadId`).
   * Rejects nonexistent parent threads (404), unbound ordinary threads (409), and mismatched goal/parent pairs (409).
   */
  resolveMainScope(scope: { goalId?: string | null; parentThreadId?: string | null }): {
    goalId: string | null;
    parentThreadId: string | null;
    scoped: boolean;
    goalInstanceId: string | null;
  } {
    let goalInstanceId: string | null = null;
    let goalId = scope.goalId?.trim() || null;
    const parentThreadId = scope.parentThreadId?.trim() || null;
    if (parentThreadId) {
      const parentThread = this.deps.store.getThread(parentThreadId);
      if (!parentThread) throw new HttpError(404, 'parent_thread_not_found');
      if (this.deps.loopx) {
        const binding = this.deps.loopx.binding(parentThreadId);
        if (!binding?.goalId) {
          throw new HttpError(409, 'parent_thread_not_bound_to_goal');
        }
        if (goalId && goalId !== binding.goalId) {
          throw new HttpError(409, 'parent_goal_mismatch');
        }
        goalId = binding.goalId;
        goalInstanceId = binding.goalInstanceId ?? null;
      }
    }
    return { goalId, parentThreadId, goalInstanceId, scoped: Boolean(goalId || parentThreadId) };
  }

  private insertTask(task: StewardTaskRecord): void {
    const parentGoalId = task.returnRoute?.goalId?.trim() || null;
    const parentThreadId =
      task.returnRoute?.parentThreadId?.trim() ||
      (task.returnRoute?.channel === 'main_conversation' ? task.returnRoute.originId?.trim() || null : null);
    this.deps.store.db
      .prepare(
        `INSERT INTO steward_tasks (
          id, plan_id, title, objective, done_when_json, readonly, owner_step,
          agent, model, effort, permission_mode, source_cwd, resolved_cwd, lock_dir,
          workspace_policy, workspace_resolved_json, thread_id, status,
          last_turn_id, has_expected_last_turn_id, expected_last_turn_id, queue_if_thread_busy,
          return_route_json, parent_goal_id, parent_thread_id, client_request_id, result_summary,
          queue_seq, error_message,
          created_at, updated_at, started_at, settled_at,
          promoted_goal_id, promoted_at, supervision_fenced
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      )
      .run(
        task.id,
        task.planId,
        task.title,
        task.objective,
        JSON.stringify(task.doneWhen),
        task.readonly ? 1 : 0,
        task.ownerStep,
        task.agent,
        task.model,
        task.effort,
        task.permissionMode ?? null,
        task.sourceCwd,
        task.resolvedCwd,
        task.lockDir,
        task.workspacePolicy,
        JSON.stringify(task.workspaceResolved),
        task.threadId,
        task.status,
        task.lastTurnId,
        task.expectedLastTurnId !== undefined ? 1 : 0,
        task.expectedLastTurnId ?? null,
        task.queueIfThreadBusy === true ? 1 : 0,
        task.returnRoute ? JSON.stringify(task.returnRoute) : null,
        parentGoalId,
        parentThreadId,
        task.clientRequestId ?? null,
        task.resultSummary ?? null,
        task.queueSeq,
        task.errorMessage,
        task.createdAt,
        task.updatedAt,
        task.startedAt,
        task.settledAt,
        task.promotedGoalId,
        task.promotedAt,
        task.supervisionFenced ? 1 : 0,
      );
    this.deps.loopx?.inlineTurns?.changed(parentGoalId ?? undefined);
  }

  // Goal promotion has its own atomic writes. A stale launch snapshot must
  // never clear a handoff that Core accepted during asynchronous admission.
  private updateTask(task: StewardTaskRecord): void {
    this.deps.store.db
      .prepare(
        `UPDATE steward_tasks SET
          resolved_cwd = ?,
          lock_dir = ?,
          workspace_policy = ?,
          workspace_resolved_json = ?,
          thread_id = ?,
          status = ?,
          last_turn_id = ?,
          client_request_id = ?,
          result_summary = ?,
          queue_seq = ?,
          error_message = ?,
          updated_at = ?,
          started_at = ?,
          settled_at = ?
         WHERE id = ?`,
      )
      .run(
        task.resolvedCwd,
        task.lockDir,
        task.workspacePolicy,
        JSON.stringify(task.workspaceResolved),
        task.threadId,
        task.status,
        task.lastTurnId,
        task.clientRequestId ?? null,
        task.resultSummary ?? null,
        task.queueSeq,
        task.errorMessage,
        task.updatedAt,
        task.startedAt,
        task.settledAt,
        task.id,
      );
    this.deps.loopx?.inlineTurns?.changed(task.returnRoute?.goalId);
  }

  /** True when any Steward task bound to `threadId` has fenced local supervision for Core Goal handoff. */
  isThreadFenced(threadId: string): boolean {
    const row = this.deps.store.db
      .prepare(
        `SELECT 1 AS fenced FROM steward_tasks
         WHERE thread_id = ? AND (supervision_fenced = 1 OR promoted_goal_id IS NOT NULL)
         LIMIT 1`,
      )
      .get(threadId) as { fenced: number } | undefined;
    return row?.fenced === 1;
  }

  private getPendingPromotion(taskId: string): PendingGoalCreatePromotion | null {
    const row = this.deps.store.db
      .prepare(`SELECT pending_promotion_json FROM steward_tasks WHERE id = ?`)
      .get(taskId) as { pending_promotion_json?: string | null } | undefined;
    return parsePendingPromotionJson(row?.pending_promotion_json);
  }

  private persistPendingPromotion(taskId: string, pending: PendingGoalCreatePromotion): void {
    const now = new Date().toISOString();
    this.deps.store.db
      .prepare(
        `UPDATE steward_tasks
         SET pending_promotion_json = ?, supervision_fenced = 1, updated_at = ?
         WHERE id = ? AND promoted_goal_id IS NULL`,
      )
      .run(JSON.stringify(pending), now, taskId);
  }

  private clearPendingPromotionAndUnfence(taskId: string): void {
    const now = new Date().toISOString();
    this.deps.store.db
      .prepare(
        `UPDATE steward_tasks
         SET pending_promotion_json = NULL, supervision_fenced = 0, updated_at = ?
         WHERE id = ? AND promoted_goal_id IS NULL`,
      )
      .run(now, taskId);
  }

  private isPromotionAttach(binding: LoopxBinding): boolean {
    return binding.basis === 'workbench' && binding.source === 'promote_attach';
  }

  private completePromotedTask(task: StewardTaskRecord, goalId: string): string {
    const { store, manager, loopx } = this.deps;
    const { id: taskId, threadId } = task;
    // A crash or failed settings write can leave the new binding with the old
    // handover policy. Finish that step before committing the ledger on recovery.
    if (threadId && loopx?.binding(threadId)?.goalId === goalId && manager.autoHandover.view(threadId).override !== false) {
      manager.autoHandover.setOverride(threadId, false);
    }
    const promotedAt = new Date().toISOString();
    // Keep the original fence and recovery evidence if either write fails.
    store.transaction(() => {
      store.db.prepare(
        `UPDATE steward_tasks
         SET promoted_goal_id = ?, promoted_at = ?, supervision_fenced = 1, pending_promotion_json = NULL, updated_at = ?
         WHERE id = ?`,
      ).run(goalId, promotedAt, promotedAt, taskId);

      // Dispatch can reconcile on startup before supervision initializes its schema.
      if (store.db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'steward_supervision_grants'").get()) {
        store.db.prepare(
          `UPDATE steward_supervision_grants
           SET revoked_at = COALESCE(revoked_at, ?),
               revoked_reason = COALESCE(revoked_reason, 'promoted_to_goal'),
               updated_at = ?
           WHERE task_id = ? AND revoked_at IS NULL`,
        ).run(promotedAt, promotedAt, taskId);
      }
    });
    this.mainWake?.cancelPendingTask(taskId);
    return promotedAt;
  }

  /**
   * Reconcile a single task's persisted pending Core Goal promotion by querying its original proposal receipt.
   * Deduplicates concurrent startup/retry reconciliations for the same task and keeps the fence intact
   * whenever the Core outcome cannot be confirmed.
   */
  async reconcilePendingPromotion(
    taskId: string,
    opts: { applyIfRetryable?: boolean } = {},
  ): Promise<PendingGoalCreateReconcileResult | null> {
    if (this.disposed) return null;
    const inflight = this.promotionReconciliations.get(taskId);
    if (inflight) {
      const prior = await inflight;
      if (!opts.applyIfRetryable || prior?.outcome !== 'retryable') {
        return prior;
      }
    }

    const run = (async (): Promise<PendingGoalCreateReconcileResult | null> => {
      if (this.disposed) return null;
      const task = this.getTask(taskId);
      if (!task || task.promotedGoalId) return null;

      const pending = this.getPendingPromotion(task.id);
      if (!pending) {
        if (this.activePromotions.has(task.id) || !task.supervisionFenced) return null;
        // Only attach can finish between writing the binding and recording the
        // promotion without a create journal. Discovery is not a handoff.
        const binding = task.threadId ? this.deps.loopx?.binding(task.threadId) : null;
        if (!binding || !this.isPromotionAttach(binding)) {
          this.clearPendingPromotionAndUnfence(task.id);
          return null;
        }
        this.completePromotedTask(task, binding.goalId);
        return {
          outcome: 'applied',
          goalId: binding.goalId,
          goalTitle: binding.goalTitle || binding.goalId,
          proposalId: binding.proposalId ?? '',
          workspace: binding.workspace,
          permission: binding.permission,
        };
      }

      const loopx = this.deps.loopx;
      if (!loopx) {
        return {
          outcome: 'uncertain',
          status: null,
          error: new HttpError(503, 'loopx_service_unavailable'),
        };
      }

      const result = await loopx.reconcilePendingGoalCreate(pending, task.threadId, {
        applyIfRetryable: opts.applyIfRetryable === true,
      });
      if (this.disposed) return result;

      if (result.outcome === 'applied') {
        this.completePromotedTask(task, result.goalId);
      } else if (result.outcome === 'not_applied') {
        this.clearPendingPromotionAndUnfence(task.id);
      }
      // For `retryable` and `uncertain`, preserve `supervision_fenced = 1` and `pending_promotion_json`.
      return result;
    })();

    this.promotionReconciliations.set(taskId, run);
    try {
      return await run;
    } finally {
      if (this.promotionReconciliations.get(taskId) === run) {
        this.promotionReconciliations.delete(taskId);
      }
    }
  }

  /** Wait for any in-flight or pending S4 promotion reconciliations to settle. */
  reconcilePendingPromotions(): Promise<void> {
    const rows = this.deps.store.db
      .prepare(
        `SELECT id FROM steward_tasks
         WHERE promoted_goal_id IS NULL AND (pending_promotion_json IS NOT NULL OR supervision_fenced = 1)`,
      )
      .all() as Array<{ id: string }>;
    return Promise.all(rows.map((row) =>
      this.reconcilePendingPromotion(row.id, { applyIfRetryable: false }).catch(() => null),
    )).then(() => undefined);
  }

  /**
   * S4 single-owner explicit promotion / attachment (`steward_task` -> Core Goal, RFC #9329 §5.6):
   * 1. Atomically persist `supervision_fenced = 1` in SQLite (and clear pending local retries) BEFORE calling Core.
   * 2. For `mode: 'create'`, persist the task <-> Core proposal correlation BEFORE applying so crashes or lost
   *    replies can reconcile against the original Core receipt on startup or retry without creating duplicates.
   * 3. Fail-closed rollback only when Core confirms the Goal was not applied; preserve the fence and persisted
   *    proposal correlation whenever the outcome is uncertain.
   * 4. Idempotent on already-promoted tasks (or 409 conflict when attaching to a different Goal).
   */
  async promoteTaskToGoal(
    taskIdRaw: string,
    options: StewardPromoteTaskOptions,
  ): Promise<StewardPromoteTaskResult> {
    const taskId = (taskIdRaw ?? '').trim();
    if (!taskId) throw new HttpError(400, 'missing_task_id');
    const mode = options?.mode;
    if (mode !== 'attach' && mode !== 'create') {
      throw new HttpError(400, `invalid_promote_mode:${String(mode)}`);
    }
    const requestedGoalId = (options.goalId ?? '').trim();
    if (mode === 'attach' && !requestedGoalId) {
      throw new HttpError(400, 'goal_id_required');
    }

    const inflightReconcile = this.promotionReconciliations.get(taskId);
    if (inflightReconcile) {
      await inflightReconcile.catch(() => null);
    }

    const existing = this.getTask(taskId);
    if (!existing) throw new HttpError(404, 'task_not_found');

    const resolveAlreadyPromoted = (promoted: StewardTaskRecord): StewardPromoteTaskResult => {
      const currentGoalId = promoted.promotedGoalId!;
      const binding = promoted.threadId ? this.deps.loopx?.binding(promoted.threadId) ?? null : null;
      if ((mode === 'attach' && requestedGoalId !== currentGoalId) || (binding && binding.goalId !== currentGoalId)) {
        throw new HttpError(409, 'task_already_promoted_to_different_goal', {
          code: 'task_already_promoted',
          promotedGoalId: currentGoalId,
        });
      }
      return {
        task: promoted,
        mode,
        goalId: currentGoalId,
        goalTitle: binding?.goalTitle ?? currentGoalId,
        threadId: promoted.threadId,
        proposalId: binding?.proposalId ?? null,
        alreadyPromoted: true,
        supervisionFenced: true,
        promotedAt: promoted.promotedAt ?? promoted.updatedAt,
      };
    };

    if (existing.promotedGoalId) {
      return resolveAlreadyPromoted(existing);
    }

    if (existing.status !== 'running' && existing.status !== 'idle') {
      throw new HttpError(409, `task_not_promotable:${existing.status}`, {
        code: 'task_not_promotable',
        status: existing.status,
      });
    }

    if (existing.readonly && options.permission && options.permission !== 'read_only') {
      throw new HttpError(409, 'readonly_task_cannot_escalate_permission', {
        code: 'permission_mismatch',
      });
    }

    const loopx = this.deps.loopx;
    if (!loopx) {
      throw new HttpError(503, 'loopx_service_unavailable');
    }

    if (this.activePromotions.has(existing.id)) {
      throw new HttpError(409, 'task_promotion_in_progress', { code: 'task_promotion_in_progress' });
    }

    this.activePromotions.add(existing.id);
    try {
      // Recover any persisted pending promotion (e.g. after daemon crash or lost Core reply) before fencing anew.
      const persistedPending = this.getPendingPromotion(existing.id);
      if (persistedPending) {
        const reconciled = await this.reconcilePendingPromotion(existing.id, {
          applyIfRetryable: mode === 'create',
        });
        if (reconciled?.outcome === 'applied') {
          const updated = this.getTask(existing.id)!;
          if (mode === 'attach' && requestedGoalId !== reconciled.goalId) {
            throw new HttpError(409, 'task_already_promoted_to_different_goal', {
              code: 'task_already_promoted',
              promotedGoalId: reconciled.goalId,
            });
          }
          return {
            task: updated,
            mode,
            goalId: reconciled.goalId,
            goalTitle: reconciled.goalTitle,
            threadId: updated.threadId,
            proposalId: reconciled.proposalId,
            alreadyPromoted: false,
            supervisionFenced: true,
            promotedAt: updated.promotedAt ?? updated.updatedAt,
          };
        }
        if (reconciled?.outcome === 'uncertain') {
          throw new HttpError(503, 'task_promotion_reconcile_uncertain', {
            code: 'task_promotion_reconcile_uncertain',
            proposalId: persistedPending.proposalId,
            status: reconciled.status,
          });
        }
        if (reconciled?.outcome === 'retryable') {
          // Only reached when caller switched to `attach` while the earlier `create` preview was confirmed unapplied.
          this.clearPendingPromotionAndUnfence(existing.id);
        }
        // `not_applied` already cleared `pending_promotion_json` and reset `supervision_fenced = 0`; proceed cleanly.
      }

      const binding = existing.threadId ? loopx.binding(existing.threadId) : null;
      if (binding) {
        // Reject before completing the task: completion also revokes its supervision grant.
        if (mode !== 'attach' || binding.goalId !== requestedGoalId || !this.isPromotionAttach(binding)) {
          throw new HttpError(409, 'task_not_promotable:thread_already_bound', { code: 'task_not_promotable' });
        }
        this.completePromotedTask(existing, binding.goalId);
        return resolveAlreadyPromoted(this.getTask(existing.id)!);
      }

      // Step 1: Atomic SQLite fence BEFORE touching Core so the 30s supervision loop cannot race.
      const fenceAt = new Date().toISOString();
      const fenced = this.deps.store.db
        .prepare(
          `UPDATE steward_tasks SET supervision_fenced = 1, updated_at = ?
           WHERE id = ? AND promoted_goal_id IS NULL AND supervision_fenced = 0 AND status IN ('running', 'idle')`,
        )
        .run(fenceAt, existing.id);

      if (Number(fenced.changes ?? 0) === 0) {
        const latest = this.getTask(existing.id);
        if (latest?.promotedGoalId) return resolveAlreadyPromoted(latest);
        if (latest && latest.status !== 'running' && latest.status !== 'idle') {
          throw new HttpError(409, `task_not_promotable:${latest.status}`, {
            code: 'task_not_promotable',
            status: latest.status,
          });
        }
        throw new HttpError(409, 'task_promotion_in_progress', { code: 'task_promotion_in_progress' });
      }

      if (existing.threadId) {
        try {
          this.deps.store.db
            .prepare(`UPDATE steward_supervision_state SET next_retry_at = NULL, updated_at = ? WHERE thread_id = ?`)
            .run(fenceAt, existing.threadId);
        } catch {
          // Supervision state table may not be initialized in dispatch-only unit harnesses.
        }
      }

      // Step 2: Execute Core attach/create + bind thread, rolling back only when Core confirms non-application.
      let goalId: string;
      let goalTitle: string;
      let proposalId: string | null = null;
      try {
        const defaultCreatePermission: LoopxPermission = existing.readonly ? 'read_only' : 'workspace_auto';
        const effectiveCwd = options.cwd ?? existing.workspaceResolved.worktree?.of ?? existing.sourceCwd;

        if (mode === 'attach') {
          const attached = await loopx.attachExistingThreadToGoal({
            goalId: requestedGoalId,
            threadId: existing.threadId,
            agent: options.agent ?? existing.agent,
            permission: options.permission ?? (existing.readonly ? 'read_only' : undefined),
            cwd: effectiveCwd,
          });
          goalId = attached.goalId;
          goalTitle = attached.goalTitle;
        } else {
          const created = await loopx.createGoalForExistingThread({
            threadId: existing.threadId,
            title: (options.title ?? '').trim() || existing.title,
            objective: (options.objective ?? '').trim() || existing.objective,
            completion: (options.completion ?? '').trim() || existing.doneWhen.join('; '),
            boundary: (options.boundary ?? '').trim(),
            agent: (options.agent ?? '').trim() || existing.agent,
            permission: options.permission ?? defaultCreatePermission,
            cwd: effectiveCwd,
            acceptLanguage: options.acceptLanguage,
            onProposalReady: (pending) => {
              this.persistPendingPromotion(existing.id, pending);
            },
          });
          goalId = created.goalId;
          goalTitle = created.goalTitle;
          proposalId = created.proposalId;
        }
      } catch (err) {
        const pendingAfterErr = this.getPendingPromotion(existing.id);
        if (!pendingAfterErr) {
          // Attach has no proposal journal. The binding can already be durable
          // when a notification or the handover settings write fails.
          const binding = mode === 'attach' && existing.threadId ? loopx.binding(existing.threadId) : null;
          if (!binding || !this.isPromotionAttach(binding)) this.clearPendingPromotionAndUnfence(existing.id);
          throw err;
        }

        const verified = await loopx.reconcilePendingGoalCreate(pendingAfterErr, existing.threadId, {
          applyIfRetryable: false,
        });
        if (verified.outcome !== 'applied') {
          // An uncertain outcome still needs the fence and original proposal.
          if (verified.outcome === 'not_applied' || verified.outcome === 'retryable') {
            this.clearPendingPromotionAndUnfence(existing.id);
          }
          throw err;
        }
        goalId = verified.goalId;
        goalTitle = verified.goalTitle;
        proposalId = verified.proposalId;
      }

      // A local commit failure must leave the confirmed handoff recoverable.
      const promotedAt = this.completePromotedTask(existing, goalId);
      const updated = this.getTask(existing.id)!;
      return {
        task: updated,
        mode,
        goalId,
        goalTitle,
        threadId: updated.threadId,
        proposalId,
        alreadyPromoted: false,
        supervisionFenced: true,
        promotedAt,
      };
    } finally {
      this.activePromotions.delete(existing.id);
    }
  }

  getTask(taskId: string): StewardTaskRecord | null {
    const row = this.deps.store.db
      .prepare(`SELECT * FROM steward_tasks WHERE id = ?`)
      .get(taskId) as unknown as StewardTaskRow | undefined;
    return row ? this.hydrateTask(rowToTask(row)) : null;
  }

  latestTaskForThread(threadId: string): StewardTaskRecord | null {
    const row = this.deps.store.db
      .prepare(`SELECT * FROM steward_tasks WHERE thread_id = ? ORDER BY ${THREAD_HANDOFF_ORDER} LIMIT 1`)
      .get(threadId) as unknown as StewardTaskRow | undefined;
    return row ? this.hydrateTask(rowToTask(row)) : null;
  }

  // A parent can be rebound to a new instance of the same Goal. Keep both
  // history and supervision scoped to the dispatch lifetime. Only a Goal-only
  // query aggregates across conversations.
  private taskScopeFilter(input: { goalId?: string | null; parentThreadId?: string | null }) {
    const { goalId, parentThreadId, goalInstanceId } = this.resolveMainScope(input);
    const where: string[] = [];
    const args: Array<string | null> = [];
    if (parentThreadId) {
      where.push('parent_thread_id = ?');
      args.push(parentThreadId);
      // Other channels never record a Main binding. IS also matches two legacy nulls.
      where.push(`(json_extract(return_route_json, '$.channel') IS NOT 'main_conversation'
        OR json_extract(return_route_json, '$.goalInstanceId') IS ?)`);
      args.push(goalInstanceId);
    }
    if (goalId) {
      where.push(parentThreadId ? '(parent_goal_id = ? OR parent_goal_id IS NULL)' : 'parent_goal_id = ?');
      args.push(goalId);
    }
    return { where, args };
  }
  goalTasks(goalId: string, opts?: { parentThreadId?: string | null }): StewardTaskRecord[] {
    const parentThreadId = opts?.parentThreadId ?? undefined;
    const parent = parentThreadId === undefined ? '' : ' AND parent_thread_id = ?';
    const rows = this.deps.store.db.prepare(`SELECT * FROM steward_tasks WHERE parent_goal_id = ?
      AND supervision_fenced = 0 AND promoted_goal_id IS NULL${parent} ORDER BY created_at, rowid`)
      .all(goalId, ...(parent ? [parentThreadId!] : [])) as unknown as StewardTaskRow[];
    // Check the persisted route before consulting live parent and child bindings.
    return rows.map(rowToTask).filter((task, index) => {
      if (task.returnRoute?.goalId !== goalId ||
          (task.returnRoute.parentThreadId ?? null) !== rows[index].parent_thread_id) return false;
      try {
        if (task.status === 'awaiting_approval' || task.status === 'running') this.assertHandoffBindings(task);
        else this.assertMainRouteBinding(task.returnRoute);
        return true;
      } catch (err) {
        if (err instanceof HttpError && err.details?.code === 'parent_goal_mismatch') return false;
        throw err;
      }
    });
  }

  taskTokens({ threadId, lastTurnId }: StewardTaskRecord): number | null {
    return threadId && lastTurnId ? this.deps.store.telemetry.tokenSumsByTurn(threadId).get(lastTurnId)?.total ?? null : null;
  }

  /** Defer just this approval. The original plan stays approvable and grants no authority. */
  deferTask(task: StewardTaskRecord, note?: string) {
    const at = new Date().toISOString();
    const result = this.deps.store.db.prepare(`UPDATE steward_tasks SET approval_deferral = ?, updated_at = ?
      WHERE id = ? AND status = 'awaiting_approval' AND supervision_fenced = 0 AND promoted_goal_id IS NULL`)
      .run(JSON.stringify({ at, note }), at, task.id);
    if (!result.changes) throw new HttpError(409, 'Approval is no longer pending');
  }

  listTasks(opts: {
    status?: StewardTaskStatus | null;
    planId?: string | null;
    goalId?: string | null;
    parentThreadId?: string | null;
    limit?: number;
  } = {}): StewardTaskRecord[] {
    const limit = Math.max(1, Math.min(opts.limit ?? 50, 200));
    const { where, args } = this.taskScopeFilter(opts);
    if (opts.status) {
      where.push('status = ?');
      args.push(opts.status);
    }
    if (opts.planId) {
      where.push('plan_id = ?');
      args.push(opts.planId);
    }
    const clause = where.length > 0 ? `WHERE ${where.join(' AND ')}` : '';
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_tasks ${clause} ORDER BY created_at DESC, rowid DESC LIMIT ?`)
      .all(...args, limit) as unknown as StewardTaskRow[];
    return rows.map((row) => this.hydrateTask(rowToTask(row)));
  }

  // Read the live ownership set once, without the history page limit. A continued
  // thread can have many receipts, but only its current handoff can act on it.
  scopeChildren(scope: { goalId?: string | null; parentThreadId?: string | null }) {
    const { where, args } = this.taskScopeFilter(scope);
    const taskIds = new Set<string>();
    const threadIds = new Set<string>();
    if (where.length) {
      const rows = this.deps.store.db.prepare(`
        SELECT id, thread_id FROM steward_tasks AS task
        WHERE ${where.join(' AND ')} AND (thread_id IS NULL OR id = (
          SELECT id FROM steward_tasks WHERE thread_id = task.thread_id ORDER BY ${THREAD_HANDOFF_ORDER} LIMIT 1
        ))
      `).all(...args) as Array<{ id: string; thread_id: string | null }>;
      for (const row of rows) {
        taskIds.add(row.id);
        if (row.thread_id) threadIds.add(row.thread_id);
      }
    }
    return { taskIds, threadIds };
  }

  /** A separate user Turn in the same thread cannot stand in for a task report. */
  isCurrentReviewTurn(task: StewardTaskRecord, expected: unknown): boolean {
    return typeof expected === 'string' && expected.length > 0 && task.lastTurnId === expected &&
      !!task.threadId && this.deps.store.latestStartedTurn(task.threadId)?.turnId === expected;
  }

  /** A closed parent retires its review projection without accepting or rewriting child evidence. */
  isTaskParentClosed(task: StewardTaskRecord): boolean {
    const parentId = task.returnRoute?.parentThreadId?.trim() ||
      (task.returnRoute?.channel === 'main_conversation' ? task.returnRoute.originId?.trim() : null);
    const parent = parentId ? this.deps.store.getThread(parentId) : null;
    return Boolean(parent?.archivedAt || parent?.doneAt);
  }

  /** Return all owning Main Conversation parent thread IDs for a dispatched child thread. */
  parentThreadsForChild(childThreadId: string): string[] {
    const rows = this.deps.store.db
      .prepare(
        `SELECT DISTINCT parent_thread_id FROM steward_tasks
         WHERE thread_id = ? AND parent_thread_id IS NOT NULL`,
      )
      .all(childThreadId) as Array<{ parent_thread_id: string }>;
    return rows.map((r) => r.parent_thread_id).filter(Boolean);
  }

  // The parent thread can be rebound while the same client key is still in use.
  private mainRequestBinding(route: StewardReturnRoute | null): string | null {
    return route?.channel === 'main_conversation'
      ? JSON.stringify([route.goalId, route.goalInstanceId])
      : null;
  }

  assertMainRouteBinding(route: StewardReturnRoute | null): void {
    if (route?.channel !== 'main_conversation' || !route.parentThreadId || !this.deps.loopx) return;
    const live = this.deps.loopx.binding(route.parentThreadId);
    if (!live || live.goalMissing || live.goalId !== route.goalId ||
        (live.goalInstanceId ?? null) !== (route.goalInstanceId ?? null)) {
      throw new HttpError(409, 'parent_goal_mismatch', { code: 'parent_goal_mismatch' });
    }
  }

  private assertMainTargetBinding(route: StewardReturnRoute | null, threadId: string): void {
    if (route?.channel !== 'main_conversation') return;
    // Ordinary follow-ups do not replace the last main handoff. A session
    // sync may also have bound the target while approval or admission waited.
    const previous = this.deps.store.db.prepare(
      `SELECT parent_goal_id AS goalId, json_extract(return_route_json, '$.goalInstanceId') AS goalInstanceId
       FROM steward_tasks WHERE thread_id = ? AND json_extract(return_route_json, '$.channel') = 'main_conversation'
       ORDER BY ${THREAD_HANDOFF_ORDER} LIMIT 1`,
    ).get(threadId) as { goalId: string | null; goalInstanceId: string | null } | undefined;
    const target = this.deps.loopx?.binding(threadId);
    if (target?.goalMissing || [previous, target].some(source => source && (
      (source.goalId ?? null) !== (route.goalId ?? null) ||
      (source.goalInstanceId ?? null) !== (route.goalInstanceId ?? null)
    ))) {
      throw new HttpError(409, 'parent_goal_mismatch', { code: 'parent_goal_mismatch' });
    }
  }

  private assertHandoffBindings(task: StewardTaskRecord): void {
    this.assertMainRouteBinding(task.returnRoute);
    if (task.threadId) this.assertMainTargetBinding(task.returnRoute, task.threadId);
  }

  private findTaskByClientRequest(route: StewardReturnRoute | null, clientRequestId: string): StewardTaskRecord | null {
    const row = this.deps.store.db
      .prepare(
        `SELECT * FROM steward_tasks
         WHERE COALESCE(parent_thread_id, '') = ? AND client_request_id = ?
         LIMIT 1`,
      )
      .get(route?.parentThreadId ?? '', clientRequestId) as unknown as StewardTaskRow | undefined;
    if (!row) return null;
    const task = rowToTask(row);
    if (this.mainRequestBinding(task.returnRoute) !== this.mainRequestBinding(route)) {
      throw new HttpError(409, 'client_request_id_conflict');
    }
    return this.hydrateTask(task);
  }

  private releaseClientRequestKey(taskId: string): void {
    this.deps.store.db
      .prepare(`UPDATE steward_tasks SET client_request_id = NULL WHERE id = ?`)
      .run(taskId);
  }

  private hydrateTask(task: StewardTaskRecord): StewardTaskRecord {
    if (task.status !== 'queued_workspace' || !task.lockDir) return task;
    const occupant = this.occupyingTask(task.lockDir, task.id);
    task.workspaceResolved = {
      ...task.workspaceResolved,
      queued: true,
      queuedBehindTaskId: occupant?.id ?? null,
      queuePosition: this.queuePositionFor(task.lockDir, task.id),
    };
    return task;
  }

  /** Find the current writable task occupying a non-worktree canonical directory, if any. */
  private occupyingTask(lockDir: string, excludeTaskId?: string): StewardTaskRecord | null {
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_tasks WHERE lock_dir = ? AND status = 'running' ORDER BY started_at ASC, rowid ASC`)
      .all(lockDir) as unknown as StewardTaskRow[];
    for (const row of rows) {
      if (excludeTaskId && row.id === excludeTaskId) continue;
      return rowToTask(row);
    }
    return null;
  }

  private queuePositionFor(lockDir: string, taskId: string): number {
    const rows = this.deps.store.db
      .prepare(
        `SELECT id FROM steward_tasks WHERE lock_dir = ? AND status = 'queued_workspace' ORDER BY queue_seq ASC, created_at ASC`,
      )
      .all(lockDir) as Array<{ id: string }>;
    const idx = rows.findIndex((r) => r.id === taskId);
    return idx >= 0 ? idx + 1 : rows.length + 1;
  }

  /** Infer or validate target working directory strictly within Workbench's allowed workdirs. */
  resolveCwd(input: { cwd?: string; repo?: string }): string {
    const allowed = this.deps.manager.allowedWorkdirs;
    const roots = this.deps.manager.workdirsConfig().workdirs;

    if (input.cwd && input.cwd.trim()) {
      const raw = input.cwd.trim();
      const expanded = raw.startsWith('~/') || raw === '~' ? resolve(homedir(), raw.slice(2)) : raw;
      if (isAbsolute(expanded)) {
        const resolved = resolve(expanded);
        if (!isWithinWorkdirs(resolved, allowed)) {
          throw new HttpError(400, `cwd_outside_workdirs:${resolved}`);
        }
        if (!existsSync(resolved) || !statSync(resolved).isDirectory()) {
          throw new HttpError(400, `cwd_not_found:${resolved}`);
        }
        return resolved;
      }
      // Relative/short repo name passed in cwd falls through to repo matching below.
      input = { repo: raw };
    }

    const repoHint = (input.repo ?? '').trim().toLowerCase();
    if (repoHint) {
      const rootMatches = roots.filter((r) => basename(r).toLowerCase() === repoHint);
      if (rootMatches.length === 1) return rootMatches[0]!;
      if (rootMatches.length > 1) {
        throw new HttpError(400, `ambiguous_workdir:${rootMatches.join(',')}`);
      }
      const threadCwds = new Set<string>();
      for (const th of this.deps.manager.listThreads()) {
        const base = th.worktree?.of ?? th.cwd;
        if (isWithinWorkdirs(base, allowed) && existsSync(base) && basename(base).toLowerCase() === repoHint) {
          threadCwds.add(canonicalPath(base));
        }
      }
      const matchedThreads = [...threadCwds];
      if (matchedThreads.length === 1) return matchedThreads[0]!;
      if (matchedThreads.length > 1) {
        throw new HttpError(400, `ambiguous_workdir:${matchedThreads.join(',')}`);
      }
      throw new HttpError(400, `workdir_not_found_for_repo:${repoHint}`);
    }

    if (roots.length === 1 && existsSync(roots[0]!)) {
      return roots[0]!;
    }
    throw new HttpError(400, `ambiguous_workdir:${roots.join(',')}`);
  }

  /** Read sanitized dispatch preset settings from hub_settings. */
  private readDispatchPresets(): DispatchPresetSettings {
    const raw = this.deps.store.hubSetting<unknown>(DISPATCH_PRESETS_SETTING_KEY, null);
    return readDispatchPresetSettings(raw);
  }

  /** Read the active thread-or-global dispatch preset when persisted in hub_settings. */
  private persistedDispatchPreset(parentThreadId?: string | null): DispatchPreset | null {
    return resolvePersistedDispatchPreset(this.readDispatchPresets(), parentThreadId);
  }

  /** True when the given thread or global settings already have a remembered direct-dispatch preset. */
  private hasRememberedAutoDispatch(parentThreadId?: string | null): boolean {
    return hasRememberedAutoDispatchPreset(this.readDispatchPresets(), parentThreadId).autoDispatch;
  }

  /**
   * Persists the approved task's effective preset (`agent/model/effort/permissionMode`) as thread or global
   * default AND enables direct auto-dispatch for that scope so subsequent dispatches run immediately.
   */
  private persistRememberedPlanPreset(
    primary: StewardTaskRecord,
    rememberScope: 'thread' | 'global',
    opts?: Pick<StewardApprovePlanOptions, 'rememberPresetId' | 'rememberPresetName'>,
  ): DispatchPresetSettings | null {
    const targetThreadId =
      primary.returnRoute?.parentThreadId?.trim() ||
      (primary.returnRoute?.channel === 'main_conversation' ? primary.returnRoute.originId?.trim() || null : null) ||
      null;
    if (rememberScope === 'thread' && !targetThreadId) {
      return null;
    }

    let fallbackPerm: string | undefined;
    try {
      fallbackPerm = this.permissionModeFor(primary.agent, primary.readonly, primary.permissionMode);
    } catch {
      fallbackPerm = primary.permissionMode ?? undefined;
    }
    const permissionMode = normalizePresetPermissionMode(
      primary.permissionMode ?? fallbackPerm,
      primary.readonly ? 'read_only' : 'auto_edit',
    );
    const desired = {
      agent: primary.agent,
      model: primary.model ?? null,
      effort: primary.effort ?? null,
      permissionMode,
    };
    const sameConfig = (candidate: {
      agent: string;
      model: string | null;
      effort: string | null;
      permissionMode: string;
    }): boolean =>
      candidate.agent === desired.agent &&
      (candidate.model ?? null) === desired.model &&
      (candidate.effort ?? null) === desired.effort &&
      candidate.permissionMode === desired.permissionMode;

    let settings = this.readDispatchPresets();
    const hasBuiltinConflict = (builtinId: string): boolean => {
      const existingSnap = settings.builtinSnapshots?.[builtinId];
      if (!existingSnap || sameConfig(existingSnap)) return false;
      const usedByGlobal = rememberScope !== 'global' && settings.globalDefaultPresetId === builtinId;
      const usedByOtherThread = Object.entries(settings.threadDefaults).some(
        ([tid, pid]) => pid === builtinId && (rememberScope !== 'thread' || tid !== targetThreadId),
      );
      return usedByGlobal || usedByOtherThread;
    };

    let effectivePresetId: string | null = null;
    let builtinSnapshot: DispatchPresetPatch['builtinSnapshot'];
    const requestedId = opts?.rememberPresetId?.trim() || null;

    if (requestedId) {
      const matchedCustom = settings.customPresets.find((p) => p.id === requestedId);
      if (matchedCustom && sameConfig(matchedCustom)) {
        effectivePresetId = matchedCustom.id;
      } else if (parseBuiltinPresetAgentId(requestedId) === desired.agent && !hasBuiltinConflict(requestedId)) {
        effectivePresetId = requestedId;
        builtinSnapshot = { id: requestedId, ...desired };
      }
    }

    if (!effectivePresetId) {
      const matchingCustom = settings.customPresets.find((p) => sameConfig(p));
      if (matchingCustom) {
        effectivePresetId = matchingCustom.id;
      }
    }

    if (!effectivePresetId) {
      const builtinId = builtinPresetId(desired.agent);
      if (!hasBuiltinConflict(builtinId)) {
        effectivePresetId = builtinId;
        builtinSnapshot = { id: builtinId, ...desired };
      } else {
        const autoName =
          opts?.rememberPresetName?.trim() ||
          [desired.agent, desired.model, desired.effort].filter(Boolean).join(' · ') ||
          desired.agent;
        settings = applyDispatchPresetPatch(settings, {
          upsertPreset: {
            name: autoName,
            ...desired,
          },
        });
        effectivePresetId = settings.customPresets[settings.customPresets.length - 1]?.id ?? null;
      }
    }

    if (!effectivePresetId) return null;

    const patch: DispatchPresetPatch = {
      ...(builtinSnapshot ? { builtinSnapshot } : {}),
      ...(rememberScope === 'thread' && targetThreadId
        ? {
            threadDefault: { threadId: targetThreadId, presetId: effectivePresetId },
            threadAutoDispatch: { threadId: targetThreadId, enabled: true },
          }
        : {
            globalDefaultPresetId: effectivePresetId,
            autoDispatchWithPreset: true,
          }),
    };
    const next = applyDispatchPresetPatch(settings, patch);
    this.deps.store.saveHubSetting(DISPATCH_PRESETS_SETTING_KEY, next);
    return next;
  }

  /**
   * Resolves effective agent, model, effort, and permission mode by layering:
   * explicit caller arguments -> thread preset -> global preset -> existing fallback priority.
   */
  private async resolveDispatchSelection(input: {
    agent?: string;
    model?: string | null;
    effort?: string | null;
    permissionMode?: StewardTaskPermissionMode | null;
    readonly?: boolean;
    parentThreadId?: string | null;
  }): Promise<{
    agent: string;
    model: string | null;
    effort: string | null;
    permissionMode: StewardTaskPermissionMode | null;
  }> {
    const explicitAgent = (input.agent ?? '').trim();
    const explicitModel = typeof input.model === 'string' && input.model.trim() ? input.model.trim() : null;
    const explicitEffort = typeof input.effort === 'string' && input.effort.trim() ? input.effort.trim() : null;
    const explicitPerm = input.permissionMode ?? null;
    const readonly = input.readonly === true;

    const preset = this.persistedDispatchPreset(input.parentThreadId);
    const agent = await this.resolveAgent(explicitAgent || undefined, {
      readonly,
      permissionMode: explicitPerm,
      parentThreadId: input.parentThreadId,
    });

    const presetMatchesAgent = Boolean(preset && preset.agent === agent);
    const model = explicitModel ?? (presetMatchesAgent ? (preset!.model ?? null) : null);
    const effort = explicitEffort ?? (presetMatchesAgent ? (preset!.effort ?? null) : null);

    let permissionMode = explicitPerm;
    if (!permissionMode && !readonly && presetMatchesAgent && preset!.permissionMode && preset!.permissionMode !== 'read_only') {
      try {
        this.permissionModeFor(agent, false, preset!.permissionMode);
        permissionMode = preset!.permissionMode;
      } catch {
        // Ignore incompatible preset permission mode and fall back to agent default.
      }
    }

    return { agent, model, effort, permissionMode };
  }

  /** Pick explicitly requested adapter, or thread/global dispatch preset, or the machine's default available coding agent. */
  async resolveAgent(
    requested?: string,
    opts: { readonly?: boolean; permissionMode?: StewardTaskPermissionMode | null; parentThreadId?: string | null } = {},
  ): Promise<string> {
    const trimmed = (requested ?? '').trim();
    const agents = await this.deps.manager.listAgents();
    if (trimmed) {
      const found = agents.find((a) => a.id === trimmed);
      if (!found && !this.deps.adapters?.has(trimmed)) {
        throw new HttpError(400, `unknown_agent:${trimmed}`);
      }
      return trimmed;
    }
    const visibleAvailable = agents.filter((a) => !a.hidden && a.available);
    const availablePool = visibleAvailable.length > 0 ? visibleAvailable : agents.filter((a) => a.available);
    if (availablePool.length > 0) {
      const isPermCompatible = (id: string): boolean => {
        try {
          this.permissionModeFor(id, opts.readonly === true, opts.permissionMode);
          return true;
        } catch {
          return false;
        }
      };
      const compatible = availablePool.filter((a) => isPermCompatible(a.id));
      const candidates = compatible.length > 0 ? compatible : availablePool;
      const preset = this.persistedDispatchPreset(opts.parentThreadId);
      if (preset) {
        const presetCandidate = candidates.find((a) => a.id === preset.agent);
        if (presetCandidate) return presetCandidate.id;
      }
      const CODING_ADAPTER_PRIORITY = ['claude', 'codex', 'agy', 'traex', 'zcode', 'pi', 'dsh'];
      const rankOf = (agent: (typeof candidates)[number]): number => {
        const kind = (agent.adapter ?? agent.id).toLowerCase();
        const idx = CODING_ADAPTER_PRIORITY.indexOf(kind);
        return idx >= 0 ? idx : CODING_ADAPTER_PRIORITY.length;
      };
      const chosen = [...candidates].sort((a, b) => rankOf(a) - rankOf(b))[0];
      if (chosen) return chosen.id;
    }
    if (agents.length === 0) {
      const firstAdapter = this.deps.adapters ? [...this.deps.adapters.keys()][0] : undefined;
      if (firstAdapter) return firstAdapter;
    }
    throw new HttpError(400, 'no_available_agent');
  }

  private async resolveWorkspaceForTask(
    sourceCwd: string,
    policy: StewardWorkspacePolicy,
    readonly: boolean,
  ): Promise<{ useWorktree: boolean; lockDir: string | null; effectivePolicy: StewardWorkspacePolicy }> {
    if (readonly || policy === 'none') {
      return { useWorktree: false, lockDir: null, effectivePolicy: 'none' };
    }
    if (policy === 'new') {
      const checkout = await findCheckout(sourceCwd);
      if (checkout && isWithinWorkdirs(checkout.main, this.deps.manager.allowedWorkdirs)) {
        return { useWorktree: true, lockDir: null, effectivePolicy: 'new' };
      }
      // Non-git directory: degrade safely to canonical directory protected by FIFO write mutex.
      return { useWorktree: false, lockDir: canonicalPath(sourceCwd), effectivePolicy: 'existing_queue' };
    }
    return { useWorktree: false, lockDir: canonicalPath(sourceCwd), effectivePolicy: policy };
  }

  private permissionModeFor(
    agentId: string,
    readonly: boolean,
    requested?: StewardTaskPermissionMode | null,
  ): string | undefined {
    const adapter = this.deps.adapters?.get(agentId);
    if (!adapter) {
      return requested ?? (readonly ? 'read_only' : undefined);
    }
    const modes = (adapter.capabilities.permissionModes ?? []) as readonly string[];
    const wantsReadOnly = requested === 'read_only' || (!requested && readonly);
    const wantsAsk = requested === 'ask';

    // Fail closed: never downgrade explicit read_only or ask to auto_edit / full_access / undefined.
    if (wantsReadOnly) {
      if (modes.includes('read_only')) return 'read_only';
      if (modes.includes('ask')) return 'ask';
      throw new HttpError(400, `unsupported_permission_mode:${agentId}:${requested ?? 'read_only'}`);
    }
    if (wantsAsk) {
      if (modes.includes('ask')) return 'ask';
      throw new HttpError(400, `unsupported_permission_mode:${agentId}:ask`);
    }
    if (requested) {
      if (modes.length > 0) {
        if (modes.includes(requested)) return requested;
        throw new HttpError(400, `unsupported_permission_mode:${agentId}:${requested}`);
      }
      if (requested === 'auto_edit') return undefined;
      throw new HttpError(400, `unsupported_permission_mode:${agentId}:${requested}`);
    }
    if (modes.includes('auto_edit')) return 'auto_edit';
    return adapter.capabilities.defaultPermissionMode;
  }

  private workModeFor(agentId: string, readonly: boolean): 'execute' | 'plan' {
    if (!readonly) return 'execute';
    const adapter = this.deps.adapters?.get(agentId);
    return adapter?.capabilities.workModes?.includes('plan') ? 'plan' : 'execute';
  }

  private failTaskLaunch(
    task: StewardTaskRecord,
    err: unknown,
    suppressAutoDrain: boolean,
    opts: { wasQueued?: boolean } = {},
  ): void {
    const now = new Date().toISOString();
    const userIntervened = err instanceof HttpError && err.status === 409 && err.message === 'user_intervened';
    task.status = userIntervened ? 'user_intervened' : 'failed';
    task.errorMessage = userIntervened ? 'user_intervened' : (err instanceof Error ? err.message : String(err));
    // Release clientRequestId ONLY when initial launch failed before any child thread was ever created (`threadId === null`).
    // Once a thread exists, failed/cancelled tasks keep their idempotency key so retries reuse the original state without restarting.
    if (!userIntervened && task.threadId === null && task.clientRequestId) {
      task.clientRequestId = null;
    }
    task.settledAt = now;
    task.updatedAt = now;
    task.workspaceResolved = {
      ...task.workspaceResolved,
      queued: false,
      queuedBehindTaskId: null,
      queuePosition: null,
    };
    this.updateTask(task);
    if (task.status === 'failed' && (task.threadId !== null || opts.wasQueued === true)) {
      // A failed launch has no settled child turn to recover.
      this.mainWake.schedule(task, { reason: 'failed', turnId: task.lastTurnId });
    } else {
      this.mainWake.cancelPendingTask(task.id);
    }
    if (!suppressAutoDrain && task.lockDir) {
      const lockDir = task.lockDir;
      queueMicrotask(() => {
        void this.drainWorkspaceQueue(lockDir).catch(() => undefined);
      });
    }
  }

  private async launchThreadTurn(
    task: StewardTaskRecord,
    opts: {
      useWorktree: boolean;
      suppressAutoDrain?: boolean;
      wasQueued?: boolean;
    },
  ): Promise<{ task: StewardTaskRecord; turnId: string | null; queuedId: string | null }> {
    const now = new Date().toISOString();
    const prevStartedAt = task.startedAt;
    try {
      // Workspace admission can outlive either binding.
      this.assertHandoffBindings(task);
      const targetThreadId = task.threadId;
      const thread: ThreadView = targetThreadId
        ? this.deps.manager.threadView(targetThreadId)
        : await this.deps.manager.createThread({
            agent: task.agent,
            cwd: task.sourceCwd,
            title: task.title,
            worktree: opts.useWorktree,
            permissionMode: this.permissionModeFor(task.agent, task.readonly, task.permissionMode),
            workMode: this.workModeFor(task.agent, task.readonly),
            model: task.model,
            effort: task.effort,
          });

      const rawProjectMemory =
        !this.skipMemoryTasks.has(task.id) && this.projectMemoryProvider
          ? this.projectMemoryProvider(thread.worktree?.of ?? task.sourceCwd)
          : null;
      const { inlineMemory: projectMemoryContext, pendingDeltaCommit } = this.prepareDispatchProjectMemory({
        task,
        thread,
        isContinuation: Boolean(targetThreadId),
        rawMemory: rawProjectMemory,
      });
      const promptText = targetThreadId
        ? (projectMemoryContext ? `${task.objective}\n\n${projectMemoryContext}` : task.objective)
        : buildWorkerPrompt({
            title: task.title,
            objective: task.objective,
            doneWhen: task.doneWhen,
            readonly: task.readonly,
            projectMemoryContext,
          });

      task.threadId = thread.id;
      task.resolvedCwd = thread.cwd;
      task.status = 'running';
      // Reserve the workspace now, but only claim a result inside turn admission.
      task.lastTurnId = null;
      task.startedAt = null;
      task.updatedAt = now;
      task.settledAt = null;
      task.errorMessage = null;
      task.workspaceResolved = {
        path: thread.cwd,
        worktree: thread.worktree ?? null,
        queued: false,
        queuedBehindTaskId: null,
        queuePosition: null,
      };
      // Persist running ownership before startTurn so concurrent dispatches observe the lock atomically.
      this.updateTask(task);
      this.mainWake.clearStartupReconciled(task.id);
      // A fast worker may settle before startTurn resolves. Bind the actual thread and
      // workspace to any existing consent before its first event becomes visible.
      this.supervisionWakePolicy?.onTaskDispatched(task);

      let boundDeltaTurnId: string | null = null;
      const admission = this.sessionAdmission(task, thread.id, promptText);
      const started = await this.deps.manager.startTurn(thread.id, {
        text: promptText,
        queue: task.queueIfThreadBusy === true,
        ...(task.expectedLastTurnId !== undefined ? { expectedLastTurnId: task.expectedLastTurnId } : {}),
      }, undefined, false, undefined, {
        beforeStart: (id) => {
          // A busy thread holds the admission hook until the actual Turn.
          this.assertHandoffBindings(task);
          const at = new Date().toISOString();
          const bound = this.deps.store.db.prepare(
            `UPDATE steward_tasks SET last_turn_id = ?, started_at = ?, updated_at = ?
             WHERE id = ? AND thread_id = ? AND status = 'running' AND started_at IS NULL AND last_turn_id IS NULL
               AND supervision_fenced = 0 AND promoted_goal_id IS NULL`,
          ).run(id, at, at, task.id, thread.id);
          if (!bound.changes) throw new HttpError(409, 'user_intervened');
          if (pendingDeltaCommit && this.deps.deltaTracker) {
            boundDeltaTurnId = id;
            this.trackedWorkerDeltaTurns.add(id);
            const liveThread = this.deps.store.getThread(thread.id);
            this.deps.deltaTracker.bindPendingTurn(id, pendingDeltaCommit, liveThread?.agentSessionId ?? null);
          }
          admission?.(id);
        },
        onDiscard: (error) => {
          if (boundDeltaTurnId && this.deps.deltaTracker) {
            this.trackedWorkerDeltaTurns.delete(boundDeltaTurnId);
            this.deps.deltaTracker.abortPendingTurn(boundDeltaTurnId);
          }
          const pending = this.getTask(task.id);
          if (!pending || pending.status !== 'running' || pending.startedAt || pending.lastTurnId) return;
          if (error) {
            this.failTaskLaunch(pending, error, false);
            return;
          }
          pending.status = 'cancelled';
          pending.settledAt = pending.updatedAt = new Date().toISOString();
          this.updateTask(pending);
          this.mainWake.cancelPendingTask(pending.id);
          if (pending.lockDir) void this.drainWorkspaceQueue(pending.lockDir).catch(() => undefined);
        },
      });
      // The admission transaction or an immediate terminal event has the latest state.
      return {
        task: this.getTask(task.id) ?? task,
        turnId: 'turnId' in started ? started.turnId : null,
        queuedId: 'queued' in started ? started.id : null,
      };
    } catch (err) {
      // Stop may have withdrawn the reservation during asynchronous admission.
      const settled = this.getTask(task.id);
      if (settled?.status === 'cancelled') return { task: settled, turnId: null, queuedId: null };
      const origClientRequestId = task.clientRequestId ?? null;
      const neverStarted = task.threadId === null;
      const failed = settled ?? task;
      failed.startedAt = prevStartedAt;
      this.failTaskLaunch(failed, err, opts.suppressAutoDrain === true, { wasQueued: opts.wasQueued === true });
      if (err instanceof HttpError) {
        throw err;
      }
      throw new HttpError(503, err instanceof Error ? err.message : String(err), {
        code: 'task_launch_failed',
        retryable: neverStarted,
        taskId: task.id,
        ...(task.threadId ? { threadId: task.threadId } : {}),
        ...(origClientRequestId ? { clientRequestId: origClientRequestId } : {}),
      });
    }
  }

  /**
   * Dispatch a single persisted task: either starts its thread immediately (isolated worktree or free dir)
   * or queues it FIFO when another writable task holds the same non-worktree directory.
   */
  private async dispatchPersistedTask(
    task: StewardTaskRecord,
  ): Promise<{ task: StewardTaskRecord; turnId: string | null; queuedId: string | null }> {
    if (task.supervisionFenced || task.promotedGoalId !== null) {
      throw new HttpError(409, 'task_supervision_fenced', {
        code: 'task_supervision_fenced',
        taskId: task.id,
        promotedGoalId: task.promotedGoalId,
      });
    }
    const run = async (): Promise<{ task: StewardTaskRecord; turnId: string | null; queuedId: string | null }> => {
      const now = new Date().toISOString();
      let ws: { useWorktree: boolean; lockDir: string | null; effectivePolicy: StewardWorkspacePolicy };
      try {
        ws = await this.resolveWorkspaceForTask(task.sourceCwd, task.workspacePolicy, task.readonly);
      } catch (err) {
        const current = this.getTask(task.id);
        if (current?.status === 'cancelled') return { task: current, turnId: null, queuedId: null };
        this.failTaskLaunch(task, err, true);
        throw err;
      }
      const current = this.getTask(task.id);
      if (current?.status === 'cancelled') return { task: current, turnId: null, queuedId: null };
      task.workspacePolicy = ws.effectivePolicy;
      task.lockDir = ws.lockDir;

      if (ws.lockDir) {
        const occupant = this.occupyingTask(ws.lockDir, task.id);
        if (occupant) {
          task.status = 'queued_workspace';
          task.queueSeq = task.queueSeq ?? this.nextQueueSeq();
          task.updatedAt = now;
          task.workspaceResolved = {
            path: task.sourceCwd,
            worktree: null,
            queued: true,
            queuedBehindTaskId: occupant.id,
            queuePosition: this.queuePositionFor(ws.lockDir, task.id),
          };
          this.updateTask(task);
          this.supervisionWakePolicy?.onTaskDispatched(task);
          return { task, turnId: null, queuedId: null };
        }
      }

      return this.launchThreadTurn(task, {
        useWorktree: ws.useWorktree,
      });
    };

    const lockKey = task.readonly ? `ro:${task.id}` : (task.lockDir ?? canonicalPath(task.sourceCwd));
    return this.withDirMutex(lockKey, run);
  }

  /** Claim the whole set synchronously, before an override can change the directory lock key. */
  private async admitOnce<T>(tasks: readonly StewardTaskRecord[], run: () => Promise<T>): Promise<T> {
    if (tasks.some(task => this.admittingTasks.has(task.id))) {
      throw new HttpError(409, 'task_dispatch_in_progress');
    }
    for (const task of tasks) this.admittingTasks.add(task.id);
    try {
      return await run();
    } finally {
      for (const task of tasks) this.admittingTasks.delete(task.id);
    }
  }

  /**
   * Plan and dispatch 1..8 tasks in one non-blocking call.
   * Main-chat direct start: starts immediately unless any task declares `ownerStep`
   * (`money` | `outward` | `irreversible`) or `requireApproval` is explicitly true.
   */
  async taskPlan(input: StewardTaskPlanInput, permissionCeiling?: LoopxPermission): Promise<StewardTaskPlanResult> {
    if (!Array.isArray(input.tasks) || input.tasks.length === 0) {
      throw new HttpError(400, 'tasks_required');
    }
    if (input.tasks.length > MAX_PLAN_TASKS) {
      throw new HttpError(400, `too_many_tasks:${MAX_PLAN_TASKS}`);
    }

    const planId = `plan_${randomUUID().slice(0, 12)}`;
    const now = new Date().toISOString();
    const returnRoute = this.normalizeReturnRoute(input.returnRoute);

    // Validate all tasks before mutating anything.
    const prepared: StewardTaskRecord[] = [];
    const ownerSteps = new Set<StewardOwnerStep>();
    for (const item of input.tasks) {
      const title = (item.title ?? '').trim();
      const objective = (item.objective ?? '').trim();
      if (!title) throw new HttpError(400, 'task_title_required');
      if (!objective) throw new HttpError(400, 'task_objective_required');
      const readonly = item.readonly === true || item.permissionMode === 'read_only';
      const doneWhen = normalizeDoneWhen(item.doneWhen, readonly);
      const ownerStep = normalizeOwnerStep(item.ownerStep);
      if (ownerStep) ownerSteps.add(ownerStep);
      const requestedPermissionMode = normalizeTaskPermissionMode(item.permissionMode, readonly);
      const clientRequestId = normalizeClientRequestId(item.clientRequestId);
      const workspacePolicy = normalizeWorkspacePolicy(item.workspace, readonly);
      const sourceCwd = this.resolveCwd({ cwd: item.cwd, repo: item.repo });
      const resolved = await this.resolveDispatchSelection({
        agent: item.agent,
        model: item.model,
        effort: item.effort,
        permissionMode: requestedPermissionMode,
        readonly,
        parentThreadId: returnRoute?.parentThreadId ?? null,
      });
      const agent = resolved.agent;
      const permissionMode = resolved.permissionMode;
      // Validate permission compatibility before persisting any task row.
      if (!permissionCeiling) this.permissionModeFor(agent, readonly, permissionMode);

      const taskId = `task_${randomUUID().slice(0, 12)}`;
      if (item.skipProjectMemory === true) {
        this.skipMemoryTasks.add(taskId);
      }
      prepared.push({
        id: taskId,
        planId,
        title,
        objective,
        doneWhen,
        readonly,
        ownerStep,
        agent,
        model: resolved.model,
        effort: resolved.effort,
        ...(permissionMode ? { permissionMode } : {}),
        sourceCwd,
        resolvedCwd: sourceCwd,
        lockDir: null,
        workspacePolicy,
        workspaceResolved: {
          path: sourceCwd,
          worktree: null,
          queued: false,
          queuedBehindTaskId: null,
          queuePosition: null,
        },
        threadId: null,
        status: 'awaiting_approval',
        lastTurnId: null,
        returnRoute,
        ...(clientRequestId ? { clientRequestId } : {}),
        queueSeq: null,
        errorMessage: null,
        createdAt: now,
        updatedAt: now,
        startedAt: null,
        settledAt: null,
        promotedGoalId: null,
        promotedAt: null,
        supervisionFenced: false,
      });
    }

    this.assertMainRouteBinding(returnRoute);
    const requiresApproval = input.requireApproval === true || ownerSteps.size > 0;
    if (permissionCeiling) {
      // Agent selection awaits I/O. Validate the binding last.
      const binding = returnRoute?.parentThreadId && this.deps.loopx?.binding(returnRoute.parentThreadId);
      if (!binding || binding.goalId !== returnRoute?.goalId || binding.permission !== permissionCeiling) {
        throw new HttpError(409, 'goal_permission_changed');
      }
      for (const task of prepared) {
        if (!isWithinWorkdirs(task.sourceCwd, [binding.workspace])) throw new HttpError(403, 'cwd_outside_goal_workspace');
        const mode = this.permissionModeFor(task.agent, task.readonly, task.permissionMode);
        if ((permissionCeiling === 'read_only' && !task.readonly) || (permissionCeiling !== 'full_access' && mode === 'full_access')) {
          throw new HttpError(403, 'permission_escalation_denied');
        }
      }
    }
    for (const task of prepared) {
      this.insertTask(task);
    }

    if (requiresApproval) {
      return {
        planId,
        status: 'awaiting_approval',
        requiresApproval: true,
        blockedByOwnerSteps: [...ownerSteps],
        tasks: prepared,
      };
    }

    const dispatched = await this.admitOnce(prepared, async () => {
      const started: StewardTaskRecord[] = [];
      for (const task of prepared) started.push((await this.dispatchPersistedTask(task)).task);
      return started;
    });
    const allQueued = dispatched.every((t) => t.status === 'queued_workspace');
    const anyQueued = dispatched.some((t) => t.status === 'queued_workspace');
    return {
      planId,
      status: allQueued ? 'queued' : anyQueued ? 'partial' : 'started',
      requiresApproval: false,
      blockedByOwnerSteps: [],
      tasks: dispatched,
    };
  }

  /** Approve an `awaiting_approval` plan or single task (with optional preset/workspace overrides and remember policy) and start its work immediately. */
  async approvePlan(
    planOrTaskId: string,
    overrides?: readonly StewardPlanTaskOverride[],
    opts?: StewardApprovePlanOptions,
  ): Promise<{ id: string; tasks: StewardTaskRecord[]; dispatchPresets?: DispatchPresetSettings }> {
    const id = planOrTaskId.trim();
    if (!id) throw new HttpError(400, 'missing_plan_or_task_id');
    const rememberScope: StewardPlanRememberScope = opts?.rememberScope ?? 'none';
    if (rememberScope !== 'none' && rememberScope !== 'thread' && rememberScope !== 'global') {
      throw new HttpError(400, `invalid_remember_scope:${String(rememberScope)}`);
    }
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_tasks WHERE (plan_id = ? OR id = ?) AND status = 'awaiting_approval' ORDER BY created_at ASC, rowid ASC`)
      .all(id, id) as unknown as StewardTaskRow[];
    if (rows.length === 0) throw new HttpError(404, 'pending_plan_not_found');

    const tasks = rows.map(rowToTask);
    return this.admitOnce(tasks, () => this.startApprovedTasks(id, tasks, rememberScope, overrides, opts));
  }

  private async startApprovedTasks(
    id: string,
    tasks: StewardTaskRecord[],
    rememberScope: StewardPlanRememberScope,
    overrides?: readonly StewardPlanTaskOverride[],
    opts?: StewardApprovePlanOptions,
  ) {
    const fencedTask = tasks.find((t) => t.supervisionFenced || t.promotedGoalId !== null);
    if (fencedTask) {
      throw new HttpError(409, 'task_supervision_fenced', {
        code: 'task_supervision_fenced',
        taskId: fencedTask.id,
        promotedGoalId: fencedTask.promotedGoalId,
      });
    }

    for (const task of tasks) this.assertHandoffBindings(task);
    const overrideById = new Map<string, StewardPlanTaskOverride>();
    if (Array.isArray(overrides)) {
      for (const item of overrides) {
        if (item && typeof item.taskId === 'string' && item.taskId.trim()) {
          overrideById.set(item.taskId.trim(), item);
        }
      }
    }

    const prepared: StewardTaskRecord[] = [];
    const now = new Date().toISOString();
    for (const task of tasks) {
      const ov = overrideById.get(task.id);
      if (!ov) {
        prepared.push(task);
        continue;
      }
      const readonly =
        ov.readonly !== undefined
          ? ov.readonly === true || ov.permissionMode === 'read_only'
          : ov.permissionMode !== undefined
            ? ov.permissionMode === 'read_only'
            : task.readonly;
      const requestedPermissionMode =
        ov.permissionMode !== undefined
          ? normalizeTaskPermissionMode(ov.permissionMode, readonly)
          : readonly
            ? 'read_only'
            : task.permissionMode;
      const resolved = await this.resolveDispatchSelection({
        agent: ov.agent ?? task.agent,
        model: ov.model !== undefined ? ov.model : task.model,
        effort: ov.effort !== undefined ? ov.effort : task.effort,
        permissionMode: requestedPermissionMode,
        readonly,
        parentThreadId: task.returnRoute?.parentThreadId ?? null,
      });
      this.permissionModeFor(resolved.agent, readonly, resolved.permissionMode);
      const workspacePolicy = ov.workspace
        ? normalizeWorkspacePolicy(ov.workspace, readonly)
        : normalizeWorkspacePolicy(task.workspacePolicy, readonly);
      const updated: StewardTaskRecord = {
        ...task,
        readonly,
        agent: resolved.agent,
        model: resolved.model,
        effort: resolved.effort,
        permissionMode: resolved.permissionMode,
        workspacePolicy,
        updatedAt: now,
      };
      prepared.push(updated);
    }

    // Resolve all overrides before writing any of them. Selection can await I/O.
    for (const task of prepared) this.assertHandoffBindings(task);
    for (const updated of prepared) {
      if (!overrideById.has(updated.id)) continue;
      this.deps.store.db
        .prepare(
          `UPDATE steward_tasks
           SET readonly = ?, agent = ?, model = ?, effort = ?, permission_mode = ?, workspace_policy = ?, updated_at = ?
           WHERE id = ? AND status = 'awaiting_approval'`,
        )
        .run(
          updated.readonly ? 1 : 0,
          updated.agent,
          updated.model,
          updated.effort,
          updated.permissionMode ?? null,
          updated.workspacePolicy,
          now,
          updated.id,
        );
    }

    const started: StewardTaskRecord[] = [];
    const notifyParents = new Set<string>();
    for (const task of prepared) {
      const res = await this.dispatchPersistedTask(task);
      started.push(res.task);
      const parentId = res.task.returnRoute?.parentThreadId?.trim();
      if (parentId && parentId !== res.task.threadId) {
        notifyParents.add(parentId);
      }
    }

    let dispatchPresets: DispatchPresetSettings | undefined;
    if (rememberScope === 'thread' || rememberScope === 'global') {
      const primary = started.find((t) => !t.readonly) ?? started[0];
      if (primary) {
        const saved = this.persistRememberedPlanPreset(primary, rememberScope, opts);
        if (saved) dispatchPresets = saved;
      }
    }

    for (const parentId of notifyParents) {
      this.deps.manager.notifyCoordination(parentId);
    }
    return {
      id,
      tasks: started,
      ...(dispatchPresets ? { dispatchPresets } : {}),
    };
  }

  /** Reject/cancel an `awaiting_approval` plan or task without starting any thread. */
  rejectPlan(planOrTaskId: string, reason?: string): { id: string; cancelledCount: number } {
    const id = planOrTaskId.trim();
    if (!id) throw new HttpError(400, 'missing_plan_or_task_id');
    const now = new Date().toISOString();
    const res = this.deps.store.db
      .prepare(
        `UPDATE steward_tasks SET status = 'cancelled', error_message = ?, settled_at = ?, updated_at = ?
         WHERE (plan_id = ? OR id = ?) AND status = 'awaiting_approval' AND supervision_fenced = 0 AND promoted_goal_id IS NULL`,
      )
      .run(reason?.trim() || 'rejected_by_owner', now, now, id, id);
    const changes = Number(res.changes ?? 0);
    if (changes === 0) throw new HttpError(404, 'pending_plan_not_found');
    return { id, cancelledCount: changes };
  }

  /**
   * Unified non-Goal session handoff:
   * - `mode: 'spawn'`: creates & dispatches a new managed task via `taskPlan`.
   * - `mode: 'continue'`: validates workdir, imports external `local_session` without widening workdirs,
   *   enforces `expectedLastTurnId` optimistic concurrency fence (`409 user_intervened`), and sends message.
   */
  async sessionHandoff(input: StewardSessionHandoffInput, permissionCeiling?: LoopxPermission): Promise<StewardSessionHandoffResult> {
    if (input.mode !== 'spawn' && input.mode !== 'continue') {
      throw new HttpError(400, `invalid_handoff_mode:${String(input.mode)}`);
    }
    const returnRoute = this.normalizeReturnRoute(input.returnRoute);
    const parentThreadId = returnRoute?.parentThreadId ?? null;
    const clientRequestId = normalizeClientRequestId(input.clientRequestId);
    const objective = (input.objective ?? input.message ?? '').trim();
    const title = (input.title ?? objective.split('\n')[0]?.slice(0, 60) ?? '').trim();
    const readonly = input.readonly === true || input.permissionMode === 'read_only';
    if (input.mode === 'spawn') {
      if (!objective) throw new HttpError(400, 'task_objective_required');
      if (!title) throw new HttpError(400, 'task_title_required');
    }
    const ownerStep = normalizeOwnerStep(input.ownerStep);
    const permissionMode = normalizeTaskPermissionMode(input.permissionMode, readonly);
    const spawnDoneWhen = input.mode === 'spawn'
      ? normalizeDoneWhen(
          input.doneWhen !== undefined
            ? input.doneWhen
            : !readonly && returnRoute?.channel === 'main_conversation' ? [title] : undefined,
          readonly,
        )
      : undefined;
    const continueDoneWhen = input.mode === 'continue'
      ? (input.doneWhen !== undefined ? normalizeDoneWhen(input.doneWhen, true) : [])
      : undefined;

    const run = async (): Promise<StewardSessionHandoffResult> => {
      if (input.mode === 'spawn') {
        const resolvedCwd = this.resolveCwd({ cwd: input.cwd, repo: input.repo });
        const resolved = await this.resolveDispatchSelection({
          agent: input.agent,
          model: input.model,
          effort: input.effort,
          permissionMode,
          readonly,
          parentThreadId,
        });
        this.assertMainRouteBinding(returnRoute);
        const resolvedAgent = resolved.agent;
        const resolvedPermissionMode = resolved.permissionMode;
        // Validate adapter permission compatibility up front before creating any row or checking retries.
        const childMode = this.permissionModeFor(resolvedAgent, readonly, resolvedPermissionMode);
        if (permissionCeiling && permissionCeiling !== 'full_access' && childMode === 'full_access') {
          throw new HttpError(403, 'permission_escalation_denied');
        }

        if (clientRequestId) {
          const existing = this.findTaskByClientRequest(returnRoute, clientRequestId);
          if (existing) {
            if (existing.status === 'failed' && existing.threadId === null) {
              this.releaseClientRequestKey(existing.id);
            } else {
              const existingFp = JSON.stringify({
                mode: 'spawn',
                agent: existing.agent,
                cwd: canonicalPath(existing.sourceCwd),
                title: existing.title,
                objective: existing.objective,
                doneWhen: existing.doneWhen,
                readonly: existing.readonly,
                permissionMode: existing.permissionMode ?? null,
                ownerStep: existing.ownerStep ?? null,
                model: existing.model ?? null,
                effort: existing.effort ?? null,
              });
              const currentFp = JSON.stringify({
                mode: 'spawn',
                agent: resolvedAgent,
                cwd: canonicalPath(resolvedCwd),
                title,
                objective,
                doneWhen: spawnDoneWhen,
                readonly,
                permissionMode: resolvedPermissionMode ?? null,
                ownerStep: ownerStep ?? null,
                model: resolved.model ?? null,
                effort: resolved.effort ?? null,
              });
              if (existingFp !== currentFp) {
                throw new HttpError(409, 'client_request_id_conflict', {
                  code: 'client_request_id_conflict',
                  existingTaskId: existing.id,
                });
              }
              return {
                mode: 'spawn',
                task: existing,
                threadId: existing.threadId,
                turnId: existing.lastTurnId,
                queuedId: null,
                imported: false,
                reused: true,
              };
            }
          }
        }

        const explicitAgent = Boolean(input.agent && input.agent.trim());
        // Only the authenticated main socket supplies a ceiling. A caller-provided route is not authority.
        const needsFirstTimePlanApproval =
          returnRoute?.channel === 'main_conversation' &&
          !permissionCeiling &&
          !explicitAgent &&
          !readonly &&
          input.requireApproval !== false &&
          !this.hasRememberedAutoDispatch(parentThreadId);
        const effectiveRequireApproval = input.requireApproval === true || needsFirstTimePlanApproval;

        const plan = await this.taskPlan({
          tasks: [
            {
              title,
              objective,
              doneWhen: spawnDoneWhen,
              readonly,
              cwd: resolvedCwd,
              agent: resolvedAgent,
              model: resolved.model,
              effort: resolved.effort,
              permissionMode: resolvedPermissionMode,
              workspace: input.workspace,
              ownerStep: input.ownerStep,
              clientRequestId,
            },
          ],
          requireApproval: effectiveRequireApproval,
          returnRoute,
        }, permissionCeiling);
        const task = plan.tasks[0]!;
        if (parentThreadId && parentThreadId !== task.threadId) {
          this.deps.manager.notifyCoordination(parentThreadId);
        }
        return {
          mode: 'spawn',
          task,
          threadId: task.threadId,
          turnId: task.lastTurnId,
          queuedId: null,
          imported: false,
        };
      }

      const message = (input.message ?? input.objective ?? '').trim();
      if (!message) throw new HttpError(400, 'handoff_message_required');
      const targetKind = input.targetKind;
      const targetId = (input.targetId ?? '').trim();
      if (targetKind !== 'workbench_thread' && targetKind !== 'local_session') {
        throw new HttpError(400, 'invalid_target_kind');
      }
      if (!targetId) throw new HttpError(400, 'missing_target_id');

      const doneWhen = continueDoneWhen ?? [];

      let thread: ThreadView;
      let imported = false;
      if (targetKind === 'local_session') {
        const agent = (input.agent ?? '').trim();
        if (!agent) throw new HttpError(400, 'agent_required_for_local_session');
        const existing = this.deps.store.findThreadByAgentSession(agent, targetId);
        if (existing) {
          thread = this.deps.manager.threadView(existing.id);
        } else {
          // Strict: addDirectory is always false so Steward never silently widens workdir allowlist.
          thread = await this.deps.manager.importSession({ agent, sessionId: targetId, addDirectory: false });
          imported = true;
        }
      } else {
        const record = this.deps.store.getThread(targetId);
        if (!record) throw new HttpError(404, 'thread_not_found');
        thread = this.deps.manager.threadView(targetId);
      }

      if (!isWithinWorkdirs(thread.cwd, this.deps.manager.allowedWorkdirs)) {
        throw new HttpError(400, `cwd_outside_workdirs:${thread.cwd}`);
      }
      this.assertMainRouteBinding(returnRoute);
      const prior = this.latestTaskForThread(thread.id);
      const targetGoal = prior?.returnRoute?.goalId ?? this.deps.loopx?.binding(thread.id)?.goalId;
      if (targetGoal && returnRoute?.goalId && targetGoal !== returnRoute.goalId) throw new HttpError(409, 'parent_goal_mismatch');
      if (permissionMode) {
        this.permissionModeFor(thread.agent, readonly, permissionMode);
      }

      if (
        input.expectedLastTurnId !== undefined &&
        input.expectedLastTurnId !== null &&
        typeof input.expectedLastTurnId !== 'string'
      ) {
        throw new HttpError(400, 'invalid_expected_last_turn_id');
      }

      // Check idempotency BEFORE expectedLastTurnId so retries of an already-succeeded/threaded continue
      // return the same child task without restarting or spuriously failing with 409 user_intervened.
      if (clientRequestId) {
        const existing = this.findTaskByClientRequest(returnRoute, clientRequestId);
        if (existing) {
          if (existing.status === 'failed' && existing.threadId === null) {
            this.releaseClientRequestKey(existing.id);
          } else {
            const sameExpected =
              existing.expectedLastTurnId === undefined
                ? input.expectedLastTurnId === undefined
                : existing.expectedLastTurnId === input.expectedLastTurnId;
            if (
              existing.threadId !== thread.id ||
              existing.objective !== message ||
              !sameExpected ||
              JSON.stringify(existing.doneWhen) !== JSON.stringify(doneWhen) ||
              existing.readonly !== readonly ||
              (existing.permissionMode ?? null) !== (permissionMode ?? null) ||
              (existing.ownerStep ?? null) !== (ownerStep ?? null)
            ) {
              throw new HttpError(409, 'client_request_id_conflict', {
                code: 'client_request_id_conflict',
                existingTaskId: existing.id,
              });
            }
            return {
              mode: 'continue',
              task: existing,
              threadId: existing.threadId,
              turnId: existing.lastTurnId,
              queuedId: null,
              imported: false,
              reused: true,
            };
          }
        }
      }

      this.assertMainTargetBinding(returnRoute, thread.id);

      // Optimistic concurrency fence: fail-closed with 409 user_intervened if newer turn landed.
      const actualLastTurnId = this.deps.store.listTurns(thread.id).at(-1)?.turnId ?? null;
      if (input.expectedLastTurnId !== undefined && input.expectedLastTurnId !== actualLastTurnId) {
        throw new HttpError(409, 'user_intervened');
      }

      const now = new Date().toISOString();
      const hasWorktree = Boolean(thread.worktree);
      const workspacePolicy: StewardWorkspacePolicy = readonly ? 'none' : hasWorktree ? 'new' : 'existing_queue';
      const task: StewardTaskRecord = {
        id: `task_${randomUUID().slice(0, 12)}`,
        planId: null,
        title: (input.title ?? thread.title).trim() || thread.title,
        objective: message,
        doneWhen,
        readonly,
        ownerStep,
        agent: thread.agent,
        model: thread.model,
        effort: thread.effort,
        ...(permissionMode ? { permissionMode } : {}),
        sourceCwd: thread.cwd,
        resolvedCwd: thread.cwd,
        lockDir: !readonly && !hasWorktree ? canonicalPath(thread.cwd) : null,
        workspacePolicy,
        workspaceResolved: {
          path: thread.cwd,
          worktree: thread.worktree ?? null,
          queued: false,
          queuedBehindTaskId: null,
          queuePosition: null,
        },
        threadId: thread.id,
        status: 'awaiting_approval',
        // The predecessor is a fence, never the result of this request.
        lastTurnId: null,
        ...(input.expectedLastTurnId !== undefined ? { expectedLastTurnId: input.expectedLastTurnId } : {}),
        ...(input.queue === true ? { queueIfThreadBusy: true } : {}),
        returnRoute: targetGoal && !returnRoute?.goalId ? { ...returnRoute, goalId: targetGoal } : returnRoute,
        ...(clientRequestId ? { clientRequestId } : {}),
        queueSeq: null,
        errorMessage: null,
        createdAt: now,
        updatedAt: now,
        startedAt: null,
        settledAt: null,
        promotedGoalId: null,
        promotedAt: null,
        supervisionFenced: false,
      };
      this.insertTask(task);

      if (ownerStep || input.requireApproval === true) {
        return {
          mode: 'continue',
          task,
          threadId: thread.id,
          turnId: null,
          queuedId: null,
          imported,
        };
      }

      const dispatched = await this.admitOnce([task], () => this.dispatchPersistedTask(task));
      if (parentThreadId && parentThreadId !== thread.id) {
        this.deps.manager.notifyCoordination(parentThreadId);
      }
      return {
        mode: 'continue',
        task: dispatched.task,
        threadId: thread.id,
        turnId: dispatched.turnId,
        queuedId: dispatched.queuedId,
        imported,
      };
    };

    // Deduplicate concurrent identical clientRequestId calls synchronously BEFORE any await.
    if (clientRequestId) {
      const key = `${parentThreadId ?? ''}::${clientRequestId}`;
      const rawFingerprint = JSON.stringify({
        mainBinding: this.mainRequestBinding(returnRoute),
        mode: input.mode,
        agent: (input.agent ?? '').trim(),
        cwd: (input.cwd ?? '').trim(),
        repo: (input.repo ?? '').trim(),
        title: input.mode === 'spawn' ? title : (input.title ?? '').trim(),
        objective: (input.objective ?? input.message ?? '').trim(),
        doneWhen: input.mode === 'spawn' ? spawnDoneWhen : continueDoneWhen,
        readonly,
        permissionMode: permissionMode ?? null,
        ownerStep: ownerStep ?? null,
        model: input.model ?? null,
        effort: input.effort ?? null,
        targetKind: input.targetKind ?? null,
        targetId: (input.targetId ?? '').trim(),
        expectedLastTurnId: input.expectedLastTurnId === undefined ? '__omitted__' : input.expectedLastTurnId,
      });
      const inflight = this.inflightClientRequests.get(key);
      if (inflight) {
        if (inflight.fingerprint !== rawFingerprint) {
          throw new HttpError(409, 'client_request_id_conflict');
        }
        const prior = await inflight.promise;
        return { ...prior, reused: true };
      }
      const promise = run();
      this.inflightClientRequests.set(key, { fingerprint: rawFingerprint, promise });
      try {
        return await promise;
      } finally {
        if (this.inflightClientRequests.get(key)?.promise === promise) {
          this.inflightClientRequests.delete(key);
        }
      }
    }

    return run();
  }

  private sessionAdmission(task: StewardTaskRecord, threadId: string, prompt: string) {
    if (task.threadId !== threadId || !isWorkerSessionRetrievalEnabled(this.deps.store)) return undefined;
    const parent = task.returnRoute?.parentThreadId || task.returnRoute?.originId;
    return dispatchAdmission(this.deps.store, task, threadId, prompt,
      (parent && this.deps.loopx?.binding(parent)?.goalInstanceId) || null);
  }

  /** Send a direct follow-up message to an existing Workbench thread with optional concurrency fence. */
  async agentSend(input: StewardAgentSendInput, beforeStart?: () => void, task?: StewardTaskRecord): Promise<StewardAgentSendResult> {
    const threadId = (input.threadId ?? '').trim();
    const message = (input.message ?? '').trim();
    if (!threadId) throw new HttpError(400, 'missing_thread_id');
    if (!message) throw new HttpError(400, 'message_required');
    const thread = this.deps.store.getThread(threadId);
    if (!thread) throw new HttpError(404, 'thread_not_found');
    if (!isWithinWorkdirs(thread.cwd, this.deps.manager.allowedWorkdirs)) {
      throw new HttpError(400, `cwd_outside_workdirs:${thread.cwd}`);
    }
    if (
      input.expectedLastTurnId !== undefined &&
      input.expectedLastTurnId !== null &&
      typeof input.expectedLastTurnId !== 'string'
    ) {
      throw new HttpError(400, 'invalid_expected_last_turn_id');
    }
    const previousLastTurnId = this.deps.store.listTurns(threadId).at(-1)?.turnId ?? null;
    if (input.expectedLastTurnId !== undefined && input.expectedLastTurnId !== previousLastTurnId) {
      throw new HttpError(409, 'user_intervened');
    }
    const admission = task && this.sessionAdmission(task, threadId, message);
    const started = await this.deps.manager.startTurn(threadId, {
      text: message,
      queue: input.queue === true,
      ...(input.expectedLastTurnId !== undefined ? { expectedLastTurnId: input.expectedLastTurnId } : {}),
    }, undefined, false, undefined, admission ? (turnId) => {
      beforeStart?.();
      admission(turnId);
    } : beforeStart);
    return {
      threadId,
      turnId: 'turnId' in started ? started.turnId : null,
      queuedId: 'queued' in started ? started.id : null,
      previousLastTurnId,
    };
  }

  // A continuation may still be in the durable workspace FIFO, invisible to the
  // thread queue. Withdraw it before cancellation can release the current writer.
  // Keep the request key for idempotent retries. Never return a delegated prompt
  // as a local draft (including to callers that forward drafts to another channel).
  private readonly withdrawQueuedHandoffs = (threadId: string): number => {
    const now = new Date().toISOString();
    const rows = this.deps.store.db.prepare(
      `UPDATE steward_tasks
       SET status = 'cancelled', settled_at = ?, updated_at = ?, last_turn_id = NULL,
           workspace_resolved_json = json_set(workspace_resolved_json,
             '$.queued', json('false'), '$.queuedBehindTaskId', NULL, '$.queuePosition', NULL)
       WHERE thread_id = ? AND plan_id IS NULL AND supervision_fenced = 0 AND promoted_goal_id IS NULL
         AND (status = 'queued_workspace' OR
             (status = 'awaiting_approval' AND id IN (SELECT value FROM json_each(?))))
       RETURNING id`,
    ).all(now, now, threadId, JSON.stringify([...this.admittingTasks])) as Array<{ id: string }>;
    for (const row of rows) this.mainWake.cancelPendingTask(row.id);
    return rows.length;
  };

  // Resolving a local approval can finish the prompt before the adapter
  // acknowledges Stop. Hold that result until we know whether to cancel it.
  private async interruptWorker(threadId: string, task: StewardTaskRecord | null) {
    if (!task || task.status !== 'running') return this.deps.manager.cancelTurn(threadId);
    const turnId = task.lastTurnId ?? this.deps.store.listTurns(threadId).at(-1)?.turnId ?? null;
    const current = this.pendingInterrupts.get(task.id);
    const stop: WorkerInterrupt = current?.turnId === turnId ? current : { turnId, requests: 0, accepted: false };
    stop.requests++;
    this.pendingInterrupts.set(task.id, stop);
    try {
      const result = await this.deps.manager.cancelTurn(threadId);
      stop.accepted = true;
      return result;
    } finally {
      stop.requests--;
      if (this.pendingInterrupts.get(task.id) === stop && (stop.accepted || !stop.requests)) {
        if (!stop.accepted) this.pendingInterrupts.delete(task.id);
        if (stop.terminal) this.onThreadEvent(stop.terminal);
      }
    }
  }

  /**
   * Interrupt a running turn on a Workbench thread.
   * Preserves directory lock occupancy while the active Turn is still stopping (e.g. async ACP cancel);
   * only transitions to `cancelled` and wakes the next FIFO waiter once the Turn is confirmed stopped
   * or emits its matching terminal event.
   */
  async agentInterrupt(threadIdRaw: string): Promise<StewardAgentInterruptResult> {
    const threadId = (threadIdRaw ?? '').trim();
    if (!threadId) throw new HttpError(400, 'missing_thread_id');
    const thread = this.deps.store.getThread(threadId);
    if (!thread) throw new HttpError(404, 'thread_not_found');

    const wasRunning = thread.status === 'running';
    // A pending draft may be newer than the task whose turn is being stopped.
    const row = this.deps.store.db.prepare(
      `SELECT * FROM steward_tasks WHERE thread_id = ?
       ORDER BY (status = 'running' AND ${STARTED_TASK}) DESC, ${THREAD_HANDOFF_ORDER} LIMIT 1`,
    ).get(threadId) as unknown as StewardTaskRow | undefined;
    const target = row ? rowToTask(row) : null;
    const activeTask = target?.startedAt || target?.lastTurnId ? target : null;
    const lockDir = activeTask?.status === 'running' ? activeTask.lockDir : null;
    const cancelled = await this.interruptWorker(threadId, activeTask);
    // Allow immediate-stop adapters' prompt() microtasks to run turn.done + finally before inspecting state.
    await Promise.resolve();
    await Promise.resolve();

    const stillRunning = this.deps.store.getThread(threadId)?.status === 'running';
    let dequeuedTaskId: string | null = null;
    if (!stillRunning && activeTask) {
      this.pendingInterrupts.delete(activeTask.id);
      const latest = this.getTask(activeTask.id);
      if (latest && latest.status === 'running') {
        const now = new Date().toISOString();
        latest.status = 'cancelled';
        latest.settledAt = now;
        latest.updatedAt = now;
        this.updateTask(latest);
        this.mainWake.cancelPendingTask(latest.id);
      }
      if (lockDir) {
        const next = await this.drainWorkspaceQueue(lockDir);
        dequeuedTaskId = next?.id ?? this.occupyingTask(lockDir, activeTask.id)?.id ?? null;
      }
    }
    return {
      threadId,
      wasRunning,
      droppedQueued: cancelled.dropped.length + (cancelled.droppedHandoffs ?? 0),
      taskId: target?.id ?? null,
      dequeuedTaskId,
    };
  }

  private onThreadEvent(ev: StoredEvent): void {
    if (this.disposed) return;
    if (
      ev.type === 'approval.request' ||
      ev.type === 'approval.resolved' ||
      ev.type === 'input.request' ||
      ev.type === 'input.resolved' ||
      ev.type === 'turn.started'
    ) {
      for (const parentId of this.parentThreadsForChild(ev.threadId)) {
        if (parentId !== ev.threadId) {
          this.deps.manager.notifyCoordination(parentId);
        }
      }
      if (ev.type === 'turn.started') {
        const rows = this.deps.store.db
          .prepare(`SELECT id FROM steward_tasks WHERE thread_id = ?`)
          .all(ev.threadId) as Array<{ id: string }>;
        for (const r of rows) {
          this.mainWake.cancelPendingTask(r.id);
        }
      } else if (ev.type === 'approval.request' || ev.type === 'input.request') {
        const runningRows = this.deps.store.db
          .prepare(`SELECT * FROM steward_tasks WHERE thread_id = ? AND status = 'running' AND ${STARTED_TASK}`)
          .all(ev.threadId) as unknown as StewardTaskRow[];
        const isApproval = ev.type === 'approval.request';
        const interactionId = isApproval
          ? (typeof ev.data?.approvalId === 'string' ? ev.data.approvalId : null)
          : (typeof ev.data?.inputId === 'string' ? ev.data.inputId : null);
        const interactionKind = isApproval
          ? ('approval' as const)
          : ev.data?.kind === 'plan'
            ? ('plan' as const)
            : ('question' as const);
        const title = typeof ev.data?.title === 'string' ? ev.data.title.trim() : '';
        const questions = Array.isArray(ev.data?.questions)
          ? mergeQuestionCompanions(ev.data.questions as UserQuestion[])
              .map((q) => (typeof q?.question === 'string' ? q.question.trim() : ''))
              .filter(Boolean)
          : [];
        const detail = [title, questions.join(' / ')].filter(Boolean).join('：') || null;
        for (const row of runningRows) {
          if (row.last_turn_id && ev.turnId && row.last_turn_id !== ev.turnId) continue;
          const task = this.hydrateTask(rowToTask(row));
          this.mainWake.schedule(task, {
            reason: 'needs_user_interaction',
            turnId: ev.turnId ?? task.lastTurnId,
            interactionId,
            interactionKind,
            detail,
          });
        }
      } else if (ev.type === 'approval.resolved' || ev.type === 'input.resolved') {
        const interactionId =
          ev.type === 'approval.resolved'
            ? (typeof ev.data?.approvalId === 'string' ? ev.data.approvalId : null)
            : (typeof ev.data?.inputId === 'string' ? ev.data.inputId : null);
        const rows = this.deps.store.db
          .prepare(`SELECT id FROM steward_tasks WHERE thread_id = ?`)
          .all(ev.threadId) as Array<{ id: string }>;
        for (const r of rows) {
          this.mainWake.cancelPendingInteraction(r.id, interactionId);
        }
      }
      return;
    }
    if (ev.type !== 'turn.done' && ev.type !== 'turn.error') return;
    if (ev.turnId && this.trackedWorkerDeltaTurns.has(ev.turnId) && this.deps.deltaTracker) {
      this.trackedWorkerDeltaTurns.delete(ev.turnId);
      const stop = typeof ev.data?.stopReason === 'string' ? ev.data.stopReason : '';
      if (ev.type === 'turn.error' || stop === 'error' || stop === 'cancelled') {
        this.deps.deltaTracker.abortPendingTurn(ev.turnId);
      } else {
        const liveIdentity = this.resolveWorkerSessionIdentity(ev.threadId, this.latestTaskForThread(ev.threadId));
        if (liveIdentity) {
          this.deps.deltaTracker.commitCompletedTurn(ev.turnId, liveIdentity);
        } else {
          this.deps.deltaTracker.abortPendingTurn(ev.turnId);
        }
      }
    }
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_tasks WHERE thread_id = ? AND status = 'running' AND ${STARTED_TASK}`)
      .all(ev.threadId) as unknown as StewardTaskRow[];
    if (rows.length === 0) return;

    const now = new Date().toISOString();
    const isError = ev.type === 'turn.error';
    const stopReason = typeof ev.data?.stopReason === 'string' ? ev.data.stopReason : null;
    const errMsg = isError && typeof ev.data?.message === 'string' ? ev.data.message : null;
    const answerSummary = isError
      ? clipResultSummary(errMsg)
      : clipResultSummary(turnAnswer(this.deps.store.listEvents(ev.threadId), ev.turnId, 400));
    const lockDirs = new Set<string>();
    const notifyParents = new Set<string>();
    const settledForWake: Array<{ id: string; nextStatus: StewardTaskStatus }> = [];

    for (const row of rows) {
      // Only settle and release directory occupancy on the SAME Turn's terminal event.
      if (row.last_turn_id && ev.turnId && row.last_turn_id !== ev.turnId) continue;

      const stop = this.pendingInterrupts.get(row.id);
      const interruptMatches = stop && (!stop.turnId || !ev.turnId || stop.turnId === ev.turnId);
      if (interruptMatches) {
        if (!stop.accepted) {
          stop.terminal ??= ev;
          continue;
        }
        this.pendingInterrupts.delete(row.id);
      }

      const nextStatus: StewardTaskStatus = interruptMatches
        ? 'cancelled'
        : isError
          ? 'failed'
          : stopReason === 'cancelled'
            ? 'cancelled'
            : 'idle';

      this.deps.store.db
        .prepare(
          `UPDATE steward_tasks SET status = ?, last_turn_id = COALESCE(?, last_turn_id),
           result_summary = COALESCE(?, result_summary),
           error_message = ?, settled_at = ?, updated_at = ? WHERE id = ?`,
        )
        .run(
          nextStatus,
          ev.turnId ?? null,
          nextStatus === 'cancelled' ? null : answerSummary,
          nextStatus === 'cancelled' ? null : errMsg,
          now,
          now,
          row.id,
        );
      this.deps.loopx?.inlineTurns?.changed(row.parent_goal_id ?? undefined);
      settledForWake.push({ id: row.id, nextStatus });
      if (row.lock_dir) lockDirs.add(row.lock_dir);
      if (row.parent_thread_id && row.parent_thread_id !== ev.threadId) {
        notifyParents.add(row.parent_thread_id);
      }
    }

    for (const parentId of notifyParents) {
      this.deps.manager.notifyCoordination(parentId);
    }

    for (const settled of settledForWake) {
      if (settled.nextStatus === 'cancelled') {
        this.mainWake.cancelPendingTask(settled.id);
        continue;
      }
      const updated = this.getTask(settled.id);
      if (!updated) continue;
      if (isError && ev.data?.code === 'interrupted') {
        this.mainWake.cancelPendingTask(settled.id);
        continue;
      }
      this.supervisionWakePolicy?.queueRecovery(updated);
      if (this.supervisionWakePolicy?.hasPendingRecovery(updated)) {
        if (this.mainWake.isEnabled()) {
          this.deps.store.db.prepare(
            'UPDATE steward_tasks SET deferred_wake_turn_id = last_turn_id WHERE id = ? AND last_turn_id = ?',
          ).run(updated.id, updated.lastTurnId);
        }
        continue;
      }
      const turnId = ev.turnId ?? updated.lastTurnId;
      if (settled.nextStatus === 'idle') {
        this.mainWake.schedule(updated, { reason: 'idle', turnId });
      } else if (settled.nextStatus === 'failed') {
        const haltedSiblings = updated.planId
          ? this.tripPlanStopLoss(updated.planId, updated.id, updated.errorMessage ?? 'task_failed')
          : [];
        const replanTrigger = haltedSiblings.length > 0 ? 'cascading_plan_failures' : 'permanent_error';
        if (this.replanBridge) {
          void this.replanBridge
            .escalate({
              task: updated,
              triggerKind: replanTrigger,
              turnId,
              summary: updated.errorMessage ?? '子任务执行失败，需重规划策略或依赖',
              haltedSiblingTaskIds: haltedSiblings,
            })
            .catch(() => undefined);
        }
        this.mainWake.schedule(updated, {
          reason: 'failed', turnId, replanNeeded: true,
          replanTrigger,
          ...(haltedSiblings.length > 0 ? { haltedSiblingTaskIds: haltedSiblings } : {}),
        });
      }
    }

    for (const lockDir of lockDirs) {
      queueMicrotask(() => {
        void this.drainWorkspaceQueue(lockDir).catch(() => undefined);
      });
    }
  }

  /** True when a plan has already reached the cascading failure stop-loss threshold. */
  isPlanStopLossTripped(planId: string, threshold = DEFAULT_PLAN_FAILURE_STOP_LOSS_THRESHOLD): boolean {
    const safeThreshold = Math.max(1, Math.trunc(threshold));
    const row = this.deps.store.db
      .prepare(`SELECT COUNT(*) AS failed_count FROM steward_tasks WHERE plan_id = ? AND status = 'failed'`)
      .get(planId) as { failed_count?: number } | undefined;
    return Number(row?.failed_count ?? 0) >= safeThreshold;
  }

  /**
   * Cancel remaining `queued_workspace` sibling tasks for `planId` once terminal failures
   * reach `threshold`. Returns halted sibling task IDs in queue order.
   */
  tripPlanStopLoss(
    planId: string,
    triggerTaskId: string,
    reason: string,
    threshold = DEFAULT_PLAN_FAILURE_STOP_LOSS_THRESHOLD,
  ): string[] {
    const rows = this.deps.store.db
      .prepare(
        `SELECT id, status FROM steward_tasks
         WHERE plan_id = ? AND status IN ('failed', 'queued_workspace')
         ORDER BY queue_seq ASC, created_at ASC`,
      )
      .all(planId) as Array<{ id: string; status: StewardTaskStatus }>;
    const decision = evaluatePlanStopLoss(rows, threshold);
    if (!decision.tripped) return [];

    const now = new Date().toISOString();
    const stopMsg = `stop_loss_tripped: plan ${planId} reached ${decision.failedCount}/${decision.threshold} failures (trigger ${triggerTaskId}: ${reason.slice(0, 140)})`;
    const halted: string[] = [];
    for (const siblingId of decision.queuedSiblingIds) {
      const changed = this.deps.store.db
        .prepare(
          `UPDATE steward_tasks
           SET status = 'cancelled', error_message = ?, settled_at = ?, updated_at = ?, client_request_id = NULL
           WHERE id = ? AND status = 'queued_workspace'`,
        )
        .run(stopMsg, now, now, siblingId);
      if (changed.changes > 0) {
        this.mainWake.cancelPendingTask(siblingId);
        halted.push(siblingId);
      }
    }
    return halted;
  }

  /** Deterministically start the next FIFO queued writable task on `lockDir` once free. */
  async drainWorkspaceQueue(lockDir: string): Promise<StewardTaskRecord | null> {
    if (this.disposed) return null;
    return this.withDirMutex(lockDir, async () => {
      while (!this.disposed) {
        if (this.occupyingTask(lockDir)) return null;
        const nextRow = this.deps.store.db
          .prepare(
            `SELECT * FROM steward_tasks WHERE lock_dir = ? AND status = 'queued_workspace'
             ORDER BY queue_seq ASC, created_at ASC LIMIT 1`,
          )
          .get(lockDir) as unknown as StewardTaskRow | undefined;
        if (!nextRow) return null;

        let nextTask: StewardTaskRecord;
        try {
          nextTask = rowToTask(nextRow);
        } catch (err) {
          const now = new Date().toISOString();
          const errMsg = err instanceof Error ? err.message : String(err);
          this.deps.store.db
            .prepare(
              `UPDATE steward_tasks SET status = 'failed', error_message = ?, settled_at = ?, updated_at = ?
               WHERE id = ? AND status = 'queued_workspace'`,
            )
            .run(errMsg, now, now, nextRow.id);
          continue;
        }

        if (nextTask.planId && this.isPlanStopLossTripped(nextTask.planId)) {
          const now = new Date().toISOString();
          this.deps.store.db
            .prepare(
              `UPDATE steward_tasks
               SET status = 'cancelled', error_message = ?, settled_at = ?, updated_at = ?, client_request_id = NULL
               WHERE id = ? AND status = 'queued_workspace'`,
            )
            .run(`stop_loss_tripped: plan ${nextTask.planId} exceeded cascading failure threshold`, now, now, nextTask.id);
          continue;
        }

        try {
          const res = await this.launchThreadTurn(nextTask, {
            useWorktree: false,
            suppressAutoDrain: true,
            wasQueued: true,
          });
          return res.task;
        } catch {
          // launchThreadTurn already settled nextTask ('user_intervened' or 'failed')
          // and released directory occupancy; continue to the next FIFO item.
        }
      }
      return null;
    });
  }
}
