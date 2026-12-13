import { createHash, randomBytes, timingSafeEqual } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import { basename, dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { AgentAdapter } from './adapters/types.js';
import { coreJson } from './adapters/loopx/core.js';
import { exceedsGoalPermission, isLoopxPermission, type LoopxBinding } from './adapters/loopx/binding.js';
import type { LoopxService } from './adapters/loopx/service.js';
import { HttpError } from './errors.js';
import { GramExclusionIndex, sha256Text } from './gram-exclusion-index.js';
import { StewardBudgetGuard } from './steward-budget-guard.js';
import type { ExternalSession, LocalSessions } from './local-sessions.js';
import type { Store } from './store.js';
import { isWithinWorkdirs } from './workdirs.js';
import { StewardEscalationService } from './steward-escalation.js';
import {
  StewardDispatchService,
  type StewardOwnerStep,
  type StewardReturnRoute,
  type StewardTaskPermissionMode,
  type StewardTaskRecord,
  type StewardTaskStatus,
  type StewardWorkspacePolicy,
} from './steward-dispatch.js';
import {
  StewardInboxService,
  type StewardConcernStatus,
  type StewardFollowupStatus,
} from './steward-inbox.js';
import {
  StewardSupervisionService,
  type StewardMemoryVerification,
  type StewardProjectMemoryKind,
  type StewardReviewFinding,
  type StewardSupervisionOptions,
  type WorkerCloseoutArtifact,
} from './steward-supervision.js';
import {
  StewardReplyRecoveryService,
  type StewardReplyRecoveryDeps,
} from './steward-reply-recovery.js';
import type { ThreadManager, ThreadView } from './threads.js';
import {
  DisabledSessionRetrievalProvider,
  isWorkerSessionRetrievalEnabled,
  opaqueSessionRef,
  parseSessionRetrievalInput,
  resolveScopedSessionTargets,
  WorkbenchSessionRetrievalProvider,
  WorkerSessionRetrieval,
  WORKER_SESSION_SCOPE_SCHEMA,
  type WorkerSessionBindingTarget,
  type WorkerSessionRetrievalResponse,
} from './worker-session-retrieval.js';

const EXTERNAL_HISTORY_CONCURRENCY = 4;

async function mapWithConcurrency<T, R>(
  items: readonly T[],
  limit: number,
  fn: (item: T) => Promise<R>,
): Promise<R[]> {
  if (items.length === 0) return [];
  const results = new Array<R>(items.length);
  const workerCount = Math.max(1, Math.min(limit, items.length));
  let cursor = 0;
  await Promise.all(
    Array.from({ length: workerCount }, async () => {
      while (cursor < items.length) {
        const idx = cursor++;
        results[idx] = await fn(items[idx]!);
      }
    }),
  );
  return results;
}

export type StewardLedgerPhase = 'running' | 'needs_user' | 'blocked' | 'idle_open' | 'done_recent';
export type StewardGovernanceTier = 'goal' | 'supervised' | 'observed';

export interface StewardSourceHealthEntry {
  status: 'ok' | 'stale' | 'unavailable';
  reason?: string;
  error?: string;
  scannedAt?: string | null;
  itemCount?: number;
}

export interface StewardCoreGoalProjection {
  goalId: string;
  status: string;
  activationState: string;
  waitingOn: string | null;
  userTodosOpen: number;
  agentTodosOpen: number;
  topTodo: string | null;
  recommendedAction: string | null;
  linkedThreadIds: string[];
  linkedTaskIds: string[];
}

export interface StewardLedgerItem {
  id: string;
  kind: 'core_goal' | 'workbench_thread' | 'local_session';
  governanceTier: StewardGovernanceTier;
  phase: StewardLedgerPhase;
  title: string;
  agent: string;
  cwd: string;
  updatedAt: string | null;
  goalId: string | null;
  goalTitle: string | null;
  linkedGoalId: string | null;
  taskId: string | null;
  taskStatus: StewardTaskStatus | null;
  promotedGoalId: string | null;
  supervisionFenced: boolean;
  summary: string | null;
  chainIds: string[];
  task?: {
    taskId: string;
    planId: string | null;
    status: StewardTaskStatus;
    doneWhen: string[];
    ownerStep: StewardOwnerStep | null;
    workspacePolicy: StewardWorkspacePolicy;
    queuedBehindTaskId: string | null;
    promotedGoalId: string | null;
    promotedAt: string | null;
    supervisionFenced: boolean;
  } | null;
  coreGoal?: StewardCoreGoalProjection | null;
  jumpTarget:
    | { kind: 'goal'; goalId: string; threadId?: string | null }
    | { kind: 'thread'; threadId: string }
    | { kind: 'local_session'; agent: string; sessionId: string; cwd: string }
    | null;
}

export interface StewardLedgerSnapshot {
  revision: string;
  generatedAt: string;
  ledgerCapture: boolean;
  cacheHit?: boolean;
  sourceHealth: {
    coreGoals: StewardSourceHealthEntry;
    workbenchThreads: StewardSourceHealthEntry;
    localSessions: StewardSourceHealthEntry;
  };
  sources: {
    coreGoals: StewardSourceHealthEntry;
    workbenchThreads: StewardSourceHealthEntry;
    localSessions: StewardSourceHealthEntry;
  };
  coverage: {
    coreGoals: 'complete' | 'unavailable';
    workbenchThreads: 'complete' | 'unavailable';
    localSessions: 'complete' | 'unavailable';
  };
  counts: Record<StewardLedgerPhase, number>;
  tierCounts: Record<StewardGovernanceTier, number>;
  items: StewardLedgerItem[];
  nextCursor: string | null;
}

export interface StewardSessionFindHit {
  id: string;
  kind: 'workbench_thread' | 'local_session';
  title: string;
  agent: string;
  cwd: string;
  updatedAt: string | null;
  phase: StewardLedgerPhase;
  goalId: string | null;
  snippet: string;
  jumpTarget:
    | { kind: 'thread'; threadId: string }
    | { kind: 'local_session'; agent: string; sessionId: string; cwd: string };
}

export interface StewardSessionsFindResult {
  query: string;
  revision: string;
  indexStatus: 'ready' | 'rebuilding';
  sourceHealth: {
    workbenchThreads: StewardSourceHealthEntry;
    localSessions: StewardSourceHealthEntry;
  };
  hits: StewardSessionFindHit[];
}

export interface StewardSessionReadChunk {
  index: number;
  role: 'user' | 'assistant' | 'tool' | 'summary';
  ts: string | null;
  text: string;
}

export interface StewardSessionReadResult {
  id: string;
  kind: 'workbench_thread' | 'local_session';
  title: string;
  agent: string;
  cwd: string;
  updatedAt: string | null;
  imported: boolean;
  mode: 'outline' | 'recent_turns' | 'turn_range';
  chunks: StewardSessionReadChunk[];
  nextCursor: string | null;
}

export interface StewardLedgerDeps {
  store: Store;
  manager: ThreadManager;
  localSessions?: LocalSessions;
  adapters?: Map<string, AgentAdapter>;
  loopx?: LoopxService;
  coreUrl?: URL | null;
  dataDir: string;
  /** Opt-in flag for automatic child-task -> Main Conversation wake turns (defaults to `false`). */
  wakeEnabled?: boolean;
  wakeDebounceMs?: number;
  wakeNow?: () => number;
  wakeStartedAtMs?: number;
  maxWakeStaleAgeMs?: number;
  feishuBridge?: StewardReplyRecoveryDeps['feishuBridge'];
  supervision?: Partial<Pick<StewardSupervisionOptions, 'intervalMs' | 'enabled' | 'startTimer' | 'autoReviewOnIdle' | 'noProgressThreshold' | 'now' | 'independentReviewer'>>;
}

export interface StewardLedgerReadOptions {
  cursor?: string | null;
  limit?: number;
  includeDoneSince?: string | null;
  coreUrl?: URL | null;
  timeoutMs?: number;
}

const DEFAULT_CORE_GOALS_TIMEOUT_MS = 20_000;

interface CoreGoalEntry {
  goalId: string;
  title: string;
  status: string;
  activationState: string;
  updatedAt: string | null;
  waitingOn: string | null;
  userTodosOpen: number;
  agentTodosOpen: number;
  topTodo: string | null;
  recommendedAction: string | null;
  nextAction: string | null;
  phase: StewardLedgerPhase;
  summary: string | null;
}

function firstOpenTodoText(...summaries: Array<Record<string, unknown> | undefined>): string | null {
  for (const raw of summaries) {
    if (!raw || typeof raw !== 'object') continue;
    const firstList = Array.isArray(raw.first_open_items) ? raw.first_open_items : [];
    const itemsList = Array.isArray(raw.items) ? raw.items : [];
    const candidate =
      (firstList[0] as Record<string, unknown> | undefined) ??
      (itemsList.find((it) => it && typeof it === 'object' && (it as Record<string, unknown>).done !== true) as
        | Record<string, unknown>
        | undefined);
    const text =
      (typeof candidate?.text === 'string' && candidate.text.trim()) ||
      (typeof candidate?.title === 'string' && candidate.title.trim()) ||
      null;
    if (text) return text;
  }
  return null;
}

function parseCoreGoalsStatus(payload: unknown, doneCutoffIso: string): CoreGoalEntry[] {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('core_status_invalid');
  }
  const record = payload as Record<string, unknown>;
  const runHistory = (record.run_history && typeof record.run_history === 'object'
    ? record.run_history
    : {}) as Record<string, unknown>;
  if (!Array.isArray(runHistory.goals)) {
    throw new Error('core_status_goals_missing');
  }

  const attentionQueue = (record.attention_queue && typeof record.attention_queue === 'object'
    ? record.attention_queue
    : {}) as Record<string, unknown>;
  const rawAttention = Array.isArray(attentionQueue.items) ? attentionQueue.items : [];
  const attentionByGoal = new Map<string, Record<string, unknown>>();
  for (const item of rawAttention) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const gid = typeof rec.goal_id === 'string' ? rec.goal_id.trim() : '';
    if (gid) attentionByGoal.set(gid, rec);
  }

  const goals: CoreGoalEntry[] = [];
  for (const raw of runHistory.goals) {
    if (!raw || typeof raw !== 'object') continue;
    const g = raw as Record<string, unknown>;
    const goalId = typeof g.id === 'string' ? g.id.trim() : '';
    const status = String(g.status ?? g.activation_state ?? 'unknown');
    if (!goalId || status === 'legacy-runtime') continue;
    const activationState = String(g.activation_state ?? 'unknown');
    const title = String(g.display_name ?? g.title ?? goalId).trim() || goalId;
    const updatedAt = typeof g.updated_at === 'string' && g.updated_at.trim() ? g.updated_at : null;
    const att = attentionByGoal.get(goalId);
    const waitingOn = typeof att?.waiting_on === 'string' && att.waiting_on.trim() ? att.waiting_on.trim() : null;
    const userTodos = (att?.user_todos && typeof att.user_todos === 'object' ? att.user_todos : undefined) as
      | Record<string, unknown>
      | undefined;
    const agentTodos = (att?.agent_todos && typeof att.agent_todos === 'object' ? att.agent_todos : undefined) as
      | Record<string, unknown>
      | undefined;
    const userTodosOpen = Number(userTodos?.open_count ?? 0) || 0;
    const agentTodosOpen = Number(agentTodos?.open_count ?? 0) || 0;
    const topTodo = firstOpenTodoText(userTodos, agentTodos);
    const recommendedAction =
      typeof att?.recommended_action === 'string' && att.recommended_action.trim()
        ? att.recommended_action.trim()
        : null;
    const nextAction =
      typeof att?.active_state_next_action === 'string' && att.active_state_next_action.trim()
        ? att.active_state_next_action.trim()
        : null;

    let phase: StewardLedgerPhase;
    if (activationState === 'stopped') {
      phase = status === 'completed' && updatedAt && updatedAt >= doneCutoffIso ? 'done_recent' : 'idle_open';
    } else if (userTodosOpen > 0 || waitingOn === 'user' || waitingOn === 'owner') {
      phase = 'needs_user';
    } else if (waitingOn === 'blocked' || status === 'blocked' || status === 'failed') {
      phase = 'blocked';
    } else if (activationState === 'active') {
      phase = 'running';
    } else {
      phase = 'idle_open';
    }

    const summary = topTodo ?? (phase === 'needs_user' ? recommendedAction : nextAction) ?? recommendedAction ?? null;
    goals.push({
      goalId,
      title,
      status,
      activationState,
      updatedAt,
      waitingOn,
      userTodosOpen,
      agentTodosOpen,
      topTodo,
      recommendedAction,
      nextAction,
      phase,
      summary,
    });
  }
  return goals;
}

const PHASE_PRIORITY: Record<StewardLedgerPhase, number> = {
  needs_user: 0,
  running: 1,
  blocked: 2,
  idle_open: 3,
  done_recent: 4,
};

const DONE_RECENT_WINDOW_MS = 24 * 60 * 60 * 1000;

function deriveThreadPhase(
  thread: ThreadView,
  doneCutoffIso: string,
): { phase: StewardLedgerPhase | 'done_old'; summary: string | null } {
  if (thread.waiting) {
    const kind = thread.waitingReason ?? 'question';
    return {
      phase: 'needs_user',
      summary:
        kind === 'approval'
          ? '等待确认权限请求'
          : kind === 'plan'
            ? '等待确认执行计划'
            : '等待回答会话提问',
    };
  }
  if (thread.report?.stage === 'blocked') {
    return {
      phase: 'blocked',
      summary: thread.report.note || '需要你确认下一步',
    };
  }
  if (thread.status === 'error') {
    return {
      phase: 'blocked',
      summary: thread.failure?.message || '上一轮运行出错，等待处理',
    };
  }
  if (thread.status === 'running') {
    return {
      phase: 'running',
      summary: thread.report?.note || thread.coordination?.doing || thread.preview || null,
    };
  }
  if (thread.report?.stage === 'review') {
    return {
      phase: 'needs_user',
      summary: thread.report.note || '待你验收结果',
    };
  }
  const doneTs = thread.doneAt ?? thread.archivedAt;
  if (doneTs) {
    if (doneTs >= doneCutoffIso || thread.updatedAt >= doneCutoffIso) {
      return { phase: 'done_recent', summary: thread.report?.note || thread.preview || null };
    }
    return { phase: 'done_old', summary: null };
  }
  return {
    phase: 'idle_open',
    summary: thread.report?.note || thread.preview || null,
  };
}

interface SearchableThreadDoc {
  thread: ThreadView;
  priors: ThreadView[];
  docText: string;
  contentSha256: string;
}

export class StewardLedgerService {
  readonly gramIndex: GramExclusionIndex;
  readonly budget: StewardBudgetGuard;
  readonly dispatch: StewardDispatchService;
  readonly escalations: StewardEscalationService;
  readonly supervision: StewardSupervisionService;
  readonly inbox: StewardInboxService;
  readonly replyRecovery: StewardReplyRecoveryService;
  private readonly disabledSessionRetrieval = new WorkerSessionRetrieval(new DisabledSessionRetrievalProvider());
  private sessionRetrieval: WorkerSessionRetrieval | null = null;
  readonly credentialPath: string;
  readonly credentialFile: string;
  readonly socketPath: string;
  private readonly supervisorToken: string;
  private cachedLedger: {
    revision: string;
    items: StewardLedgerItem[];
    counts: Record<StewardLedgerPhase, number>;
    tierCounts: Record<StewardGovernanceTier, number>;
    sourceHealth: StewardLedgerSnapshot['sourceHealth'];
    coverage: StewardLedgerSnapshot['coverage'];
  } | null = null;
  private cachedThreadDocs = new Map<
    string,
    { updatedAt: string; title: string; priorKey: string; eventCount: number; text: string; sha256: string }
  >();
  private readonly defaultCoreUrl: URL | null;

  constructor(private readonly deps: StewardLedgerDeps) {
    this.defaultCoreUrl = deps.coreUrl !== undefined ? deps.coreUrl : (deps.loopx?.coreEndpoint ?? null);
    this.gramIndex = new GramExclusionIndex(deps.dataDir);
    this.budget = new StewardBudgetGuard(deps.store);
    this.dispatch = new StewardDispatchService({
      store: deps.store,
      manager: deps.manager,
      adapters: deps.adapters,
      loopx: deps.loopx,
      wakeEnabled: deps.wakeEnabled,
      wakeDebounceMs: deps.wakeDebounceMs,
      wakeNow: deps.wakeNow,
      wakeStartedAtMs: deps.wakeStartedAtMs,
      maxWakeStaleAgeMs: deps.maxWakeStaleAgeMs,
    });
    this.supervision = new StewardSupervisionService({
      store: deps.store,
      manager: deps.manager,
      dispatch: this.dispatch,
      dataDir: deps.dataDir,
      ...deps.supervision,
    });
    this.dispatch.setProjectMemoryProvider((projectRoot) => this.supervision.memory.formatPromptContext(projectRoot));
    this.dispatch.setSupervisionWakePolicy(this.supervision);
    this.dispatch.setTaskDispatchedHook((task) => {
      this.supervision.autoGrantLoopTaskIfEligible(task);
    });
    this.escalations = new StewardEscalationService({ store: deps.store, manager: deps.manager, dispatch: this.dispatch });
    this.escalations.reconcileInterrupted();
    this.inbox = new StewardInboxService({
      escalations: this.escalations,
      store: deps.store,
      manager: deps.manager,
      dispatch: this.dispatch,
      supervision: this.supervision,
      loopx: deps.loopx,
      coreUrl: this.defaultCoreUrl,
    });
    this.replyRecovery = new StewardReplyRecoveryService({
      store: deps.store,
      manager: deps.manager,
      isWorkerChildThread: (threadId) => this.dispatch.latestTaskForThread(threadId) !== null,
      feishuBridge: deps.feishuBridge ?? null,
    });
    const stewardDir = join(deps.dataDir, 'steward');
    mkdirSync(stewardDir, { recursive: true, mode: 0o700 });
    this.socketPath = join(stewardDir, 'calli.sock');
    this.credentialPath = join(stewardDir, 'credential.json');
    this.credentialFile = this.credentialPath;
    this.supervisorToken = randomBytes(32).toString('hex');
    this.writeCredentialFile();
  }

  private writeCredentialFile(): void {
    const payload = JSON.stringify({
      schemaVersion: 'workbench_steward_credential_v0',
      socketPath: this.socketPath,
      token: this.supervisorToken,
      pid: process.pid,
      createdAt: new Date().toISOString(),
    });
    const tmp = `${this.credentialPath}.tmp-${process.pid}`;
    writeFileSync(tmp, payload, { mode: 0o600 });
    chmodSync(tmp, 0o600);
    renameSync(tmp, this.credentialPath);
  }

  /** Constant-time verification of supervisor socket bearer credential. Workers receive 403. */
  verifySupervisorToken(bearerHeader: string | undefined): void {
    const raw = (bearerHeader ?? '').replace(/^Bearer\s+/i, '').trim();
    const expected = Buffer.from(this.supervisorToken, 'utf8');
    const received = Buffer.from(raw, 'utf8');
    if (expected.length !== received.length || !timingSafeEqual(expected, received)) {
      throw new HttpError(403, 'unauthorized_caller_role');
    }
  }

  private readonly mainTokens = new Map<string, { token: string; threadId: string; goalId: string; instance: string | null }>();

  /** Read the current LoopX Goal binding for a thread, if any. */
  loopxBinding(threadId: string): LoopxBinding | null {
    return this.deps.loopx?.binding(threadId) ?? null;
  }

  /** Look up a Workbench thread's working directory/worktree origin for workspace ceiling verification. */
  threadWorkspace(threadId: string): string | null {
    const th = this.deps.store.getThread(threadId);
    if (!th) return null;
    return th.worktree?.of ?? th.cwd;
  }

  assertChildPermission(binding: LoopxBinding, threadId: string): void {
    const latest = this.dispatch.latestTaskForThread(threadId);
    const thread = this.deps.store.getThread(threadId);
    const childBinding = this.loopxBinding(threadId);
    if ((childBinding && exceedsGoalPermission(childBinding.permission, binding.permission))
      || (binding.permission === 'read_only' && !latest?.readonly)
      || (binding.permission !== 'full_access' && (latest?.permissionMode === 'full_access' || thread?.permissionMode === 'full_access'))) {
      throw new HttpError(403, 'permission_escalation_denied');
    }
  }

  /**
   * Scoped socket credentials injected ONLY into LoopX Goal-bound Main Conversation threads.
   * Ordinary threads and dispatched child worker threads receive `undefined` and cannot dispatch.
   */
  mainConversationEnvironment(threadId: string): Record<string, string> | undefined {
    const binding = this.deps.loopx?.binding(threadId);
    if (!binding?.goalId) return undefined;
    let entry = this.mainTokens.get(threadId);
    if (!entry || entry.goalId !== binding.goalId || (entry.instance !== binding.goalInstanceId && this.isSessionRetrievalEnabled())) {
      entry = {
        token: randomBytes(32).toString('hex'),
        instance: binding.goalInstanceId,
        threadId,
        goalId: binding.goalId,
      };
      this.mainTokens.set(threadId, entry);
    }
    return {
      LOOPX_WORKBENCH_MAIN_SOCKET: this.socketPath,
      LOOPX_WORKBENCH_MAIN_TOKEN: entry.token,
      LOOPX_WORKBENCH_BIN_DIR: resolve(dirname(fileURLToPath(import.meta.url)), '../bin'),
    };
  }

  /** Verify caller credentials on the Steward Unix socket: full supervisor OR Goal-scoped Main Conversation. */
  verifyCaller(
    bearerHeader: string | undefined,
  ): { role: 'supervisor' } | { role: 'main_conversation'; threadId: string; goalId: string } {
    const raw = (bearerHeader ?? '').replace(/^Bearer\s+/i, '').trim();
    const received = Buffer.from(raw, 'utf8');
    const expectedSup = Buffer.from(this.supervisorToken, 'utf8');
    if (expectedSup.length === received.length && timingSafeEqual(expectedSup, received)) {
      return { role: 'supervisor' };
    }
    for (const entry of this.mainTokens.values()) {
      const expectedMain = Buffer.from(entry.token, 'utf8');
      if (expectedMain.length === received.length && timingSafeEqual(expectedMain, received)) {
        const currentBinding = this.deps.loopx?.binding(entry.threadId);
        if (currentBinding?.goalId === entry.goalId) {
          return { role: 'main_conversation', threadId: entry.threadId, goalId: entry.goalId };
        }
        this.mainTokens.delete(entry.threadId);
        throw new HttpError(403, 'unauthorized_caller_role');
      }
    }
    throw new HttpError(403, 'unauthorized_caller_role');
  }

  isSessionRetrievalEnabled(): boolean {
    return isWorkerSessionRetrievalEnabled(this.deps.store);
  }

  private getSessionRetrieval(): WorkerSessionRetrieval {
    if (!this.isSessionRetrievalEnabled()) {
      return this.disabledSessionRetrieval;
    }
    if (!this.sessionRetrieval) {
      this.sessionRetrieval = new WorkerSessionRetrieval(new WorkbenchSessionRetrievalProvider(this.deps.store));
    }
    return this.sessionRetrieval;
  }

  /**
   * High-frequency Controller -> Worker session retrieval over existing Steward / Goal-main credentials.
   * Requires no chat collaboration toggle; child worker threads lack main credentials and cannot invoke it.
   */
  retrieveSession(
    caller: { role: 'supervisor' } | { role: 'main_conversation'; threadId: string; goalId: string },
    rawParams: Record<string, unknown>,
  ): WorkerSessionRetrievalResponse {
    if (rawParams.scope === 'peers') {
      if (caller.role !== 'main_conversation' ||
          this.mainTokens.get(caller.threadId)?.instance !== this.loopxBinding(caller.threadId)?.goalInstanceId) {
        throw new HttpError(403, 'unauthorized_caller_role');
      }
      return this.deps.manager.references.retrieveSession(caller.threadId, rawParams, caller.goalId);
    }
    if (rawParams.scope !== undefined && rawParams.scope !== 'workers') throw new HttpError(400, 'invalid_session_scope');
    const parsed = parseSessionRetrievalInput(rawParams);
    const goalId =
      caller.role === 'main_conversation'
        ? caller.goalId
        : typeof (rawParams.goalId ?? rawParams.goal_id) === 'string' && String(rawParams.goalId ?? rawParams.goal_id).trim()
          ? String(rawParams.goalId ?? rawParams.goal_id).trim()
          : undefined;
    const parentThreadId =
      caller.role === 'main_conversation'
        ? caller.threadId
        : typeof (rawParams.parentThreadId ?? rawParams.parent_thread_id) === 'string' && String(rawParams.parentThreadId ?? rawParams.parent_thread_id).trim()
          ? String(rawParams.parentThreadId ?? rawParams.parent_thread_id).trim()
          : undefined;

    const tasks = this.dispatch.listTasks({
      goalId: goalId ?? null,
      parentThreadId: parentThreadId ?? null,
      limit: 200,
    });
    const scopedThreadIds =
      goalId || parentThreadId
        ? this.dispatch.scopeThreadIds({ goalId: goalId ?? null, parentThreadId: parentThreadId ?? null })
        : new Set(tasks.map((t) => t.threadId).filter((id): id is string => Boolean(id)));

    const tasksByThread = new Map<string, StewardTaskRecord[]>();
    for (const task of tasks) {
      if (!task.threadId) continue;
      const list = tasksByThread.get(task.threadId) ?? [];
      list.push(task);
      tasksByThread.set(task.threadId, list);
    }

    const allTargets: WorkerSessionBindingTarget[] = [];
    for (const tid of scopedThreadIds) {
      if (caller.role === 'main_conversation' && tid === caller.threadId) continue;
      const threadTasks = tasksByThread.get(tid) ?? [];
      const latestTask = threadTasks[0] ?? this.dispatch.latestTaskForThread(tid);
      const thread = this.deps.store.getThread(tid);
      const reqIds = new Set<string>();
      for (const task of threadTasks) {
        reqIds.add(task.id);
        if (task.clientRequestId) reqIds.add(task.clientRequestId);
      }
      if (latestTask) {
        reqIds.add(latestTask.id);
        if (latestTask.clientRequestId) reqIds.add(latestTask.clientRequestId);
      }
      allTargets.push({
        targetAgentId: tid,
        targetName: latestTask?.title || thread?.title || tid,
        threadId: tid,
        sessionRef: opaqueSessionRef(tid),
        role: 'worker',
        hostObservedState: thread?.status ?? latestTask?.status ?? 'idle',
        requestIds: [...reqIds],
        todoIds: [],
      });
    }

    const resolved = resolveScopedSessionTargets(
      allTargets,
      parsed,
      (tid) => Boolean(this.deps.store.getThread(tid)),
      this.isSessionRetrievalEnabled() ? { store: this.deps.store, goalId, parent: parentThreadId,
        lifetime: parentThreadId ? this.deps.loopx?.binding(parentThreadId)?.goalInstanceId : null } : undefined,
    );

    const unitScopeId =
      caller.role === 'main_conversation'
        ? `goal:${caller.goalId}:${caller.threadId}`
        : goalId
          ? `goal:${goalId}`
          : 'steward:supervisor';
    const callerAgentId = caller.role === 'main_conversation' ? caller.threadId : 'steward-supervisor';

    return this.getSessionRetrieval().execute(
      {
        operation: parsed.operation,
        scope: {
          schema_version: WORKER_SESSION_SCOPE_SCHEMA,
          unit_scope_id: unitScopeId,
          ...(goalId ? { goal_id: goalId } : {}),
          caller_agent_id: callerAgentId,
          ...(parsed.target ? { target_agent_id: parsed.target } : {}),
          ...(parsed.requestId ? { request_id: parsed.requestId } : {}),
          ...(parsed.todoId ? { todo_id: parsed.todoId } : {}),
          ...(parsed.sessionRef ? { session_ref: parsed.sessionRef } : {}),
        },
        execute: parsed.execute,
        query: parsed.query,
        eventRef: parsed.eventRef,
        facets: parsed.facets,
        limit: parsed.limit,
        offset: parsed.offset,
        maxChars: parsed.maxChars,
      },
      resolved,
    );
  }

  dispose(): void {
    this.replyRecovery.dispose();
    this.supervision.dispose();
    this.inbox.dispose();
    this.dispatch.dispose();
    rmSync(this.socketPath, { force: true });
    rmSync(this.credentialPath, { force: true });
  }

  private isInternalThread(thread: ThreadView): boolean {
    const routerId = this.deps.manager.personal.router.status().threadId;
    if (routerId && thread.id === routerId) return true;
    if (this.deps.store.isRouterThread(thread.id) || this.deps.store.isReviewThread(thread.id)) return true;
    if (this.deps.store.summaryThreadIds().has(thread.id)) return true;
    return false;
  }

  /** Fold handover chains so superseded segments attach under the active head thread. */
  private foldHandoverChains(threads: ThreadView[]): Array<{ active: ThreadView; priors: ThreadView[] }> {
    const byId = new Map(threads.map((t) => [t.id, t]));
    const supersededBy = new Map<string, string>();
    for (const t of threads) {
      const legacy = t.handover as (NonNullable<ThreadView['handover']> & {
        from?: string;
        sourceMoved?: boolean;
      }) | null | undefined;
      const legacySource = !t.forkedFrom && !legacy?.detached && !legacy?.sourceMoved
        ? legacy?.sourceId ?? legacy?.from
        : undefined;
      const srcId = t.forkKind === 'handoff' ? (t.forkedFrom ?? legacySource) : legacySource;
      if (srcId && byId.has(srcId) && srcId !== t.id) {
        const src = byId.get(srcId)!;
        if (src.status !== 'running') {
          supersededBy.set(srcId, t.id);
        }
      }
    }

    const rootTarget = (id: string): string => {
      const seen = new Set<string>([id]);
      let cur = id;
      while (supersededBy.has(cur)) {
        const next = supersededBy.get(cur)!;
        if (seen.has(next)) break;
        seen.add(next);
        cur = next;
      }
      return cur;
    };

    const priorsMap = new Map<string, ThreadView[]>();
    const actives: ThreadView[] = [];
    for (const t of threads) {
      if (supersededBy.has(t.id)) {
        const target = rootTarget(t.id);
        const list = priorsMap.get(target) ?? [];
        list.push(t);
        priorsMap.set(target, list);
      } else {
        actives.push(t);
      }
    }
    for (const list of priorsMap.values()) {
      list.sort((a, b) => a.createdAt.localeCompare(b.createdAt));
    }
    return actives.map((active) => ({ active, priors: priorsMap.get(active.id) ?? [] }));
  }

  private computeLocalSessionsHealth(ledgerCapture: boolean): {
    health: StewardSourceHealthEntry;
    coverage: StewardLedgerSnapshot['coverage']['localSessions'];
    externalSessions: ExternalSession[];
  } {
    if (!ledgerCapture) {
      return {
        health: { status: 'unavailable', reason: 'ledger_capture_disabled', scannedAt: null, itemCount: 0 },
        coverage: 'unavailable',
        externalSessions: [],
      };
    }
    const ls = this.deps.localSessions;
    if (!ls || !ls.isEnabled()) {
      return {
        health: { status: 'unavailable', reason: 'local_scan_disabled', scannedAt: null, itemCount: 0 },
        coverage: 'unavailable',
        externalSessions: [],
      };
    }
    ls.ensureFresh();
    const scannedAt = ls.lastScannedAt();
    if (scannedAt === null) {
      return {
        health: { status: 'stale', reason: 'initial_scan_pending', scannedAt: null, itemCount: 0 },
        coverage: 'unavailable',
        externalSessions: [],
      };
    }
    const importedOwners = this.deps.store.agentSessionOwners();
    const listAll = this.deps.manager.generalSettings().autoImportLocal;
    const external = ls.all().filter((s) => !importedOwners.has(s.sessionId) && (listAll || Boolean(s.loopx)));
    return {
      health: { status: 'ok', scannedAt, itemCount: external.length },
      coverage: 'complete',
      externalSessions: external,
    };
  }

  private async fetchCoreGoals(
    core: URL | null | undefined,
    doneCutoffIso: string,
    timeoutMs: number,
  ): Promise<{
    goals: CoreGoalEntry[];
    health: StewardSourceHealthEntry;
    coverage: 'complete' | 'unavailable';
  }> {
    if (!core) {
      return {
        goals: [],
        health: { status: 'unavailable', reason: 'core_not_configured', itemCount: 0 },
        coverage: 'unavailable',
      };
    }
    try {
      const payload = await coreJson('/status.json', { timeoutMs }, core);
      const goals = parseCoreGoalsStatus(payload, doneCutoffIso);
      return {
        goals,
        health: { status: 'ok', scannedAt: new Date().toISOString(), itemCount: goals.length },
        coverage: 'complete',
      };
    } catch (err) {
      return {
        goals: [],
        health: {
          status: 'unavailable',
          reason: 'core_unavailable',
          error: err instanceof Error ? err.message : String(err),
          itemCount: 0,
        },
        coverage: 'unavailable',
      };
    }
  }

  private buildRevisionKey(
    ledgerCapture: boolean,
    threads: ThreadView[],
    externalSessions: ExternalSession[],
    lsHealth: StewardSourceHealthEntry,
    doneBucket: number,
    tasks: StewardTaskRecord[] = [],
    coreGoals: CoreGoalEntry[] = [],
    coreHealth?: StewardSourceHealthEntry,
  ): string {
    const h = createHash('sha256');
    h.update(
      `capture:${ledgerCapture}|bucket:${doneBucket}|ls:${lsHealth.status}:${lsHealth.reason ?? ''}:${lsHealth.scannedAt ?? ''}|core:${coreHealth?.status ?? 'unavailable'}:${coreHealth?.reason ?? ''}\n`,
    );
    for (const g of coreGoals) {
      h.update(
        `g:${g.goalId}:${g.status}:${g.activationState}:${g.phase}:${g.updatedAt ?? ''}:${g.userTodosOpen}:${g.agentTodosOpen}:${g.topTodo ?? ''}\n`,
      );
    }
    for (const t of threads) {
      const boundGoal = this.deps.loopx?.binding(t.id)?.goalId ?? t.loopx?.goalId ?? t.loopxInfo?.goalId ?? '';
      h.update(
        `t:${t.id}:${t.updatedAt}:${t.status}:${t.waiting}:${t.waitingReason ?? ''}:${t.doneAt ?? ''}:${t.archivedAt ?? ''}:${t.report?.stage ?? ''}:${t.report?.at ?? ''}:${boundGoal}\n`,
      );
    }
    for (const s of externalSessions) {
      h.update(`e:${s.agent}:${s.sessionId}:${s.updatedAt ?? ''}:${s.title}:${s.loopx?.goalId ?? ''}\n`);
    }
    for (const task of tasks) {
      h.update(
        `k:${task.id}:${task.threadId ?? ''}:${task.status}:${task.updatedAt}:${task.promotedGoalId ?? ''}:${task.supervisionFenced ? 1 : 0}\n`,
      );
    }
    return `sha256:${h.digest('hex')}`;
  }

  private composeLedgerSnapshot(
    opts: { cursor?: string | null; limit?: number; includeDoneSince?: string | null },
    coreSource: { goals: CoreGoalEntry[]; health: StewardSourceHealthEntry; coverage: 'complete' | 'unavailable' },
    nowMs = Date.now(),
  ): StewardLedgerSnapshot {
    const limit = Number.isFinite(opts.limit) ? Math.min(Math.max(Math.trunc(opts.limit!), 1), 100) : 50;
    const cursor = typeof opts.cursor === 'string' && opts.cursor ? opts.cursor : null;
    const includeDoneSince = typeof opts.includeDoneSince === 'string' && opts.includeDoneSince ? opts.includeDoneSince : null;
    const ledgerCapture = this.deps.manager.generalSettings().ledgerCapture !== false;
    const nowIso = new Date(nowMs).toISOString();

    if (!ledgerCapture) {
      this.gramIndex.clear();
      this.cachedLedger = null;
      const revision = `sha256:${sha256Text('ledger_capture_disabled')}`;
      const sourceHealth = {
        coreGoals: coreSource.health,
        workbenchThreads: { status: 'unavailable' as const, reason: 'ledger_capture_disabled', itemCount: 0 },
        localSessions: { status: 'unavailable' as const, reason: 'ledger_capture_disabled', itemCount: 0 },
      };
      return {
        revision,
        generatedAt: nowIso,
        ledgerCapture: false,
        cacheHit: false,
        sourceHealth,
        sources: sourceHealth,
        coverage: {
          coreGoals: coreSource.coverage,
          workbenchThreads: 'unavailable',
          localSessions: 'unavailable',
        },
        counts: { running: 0, needs_user: 0, blocked: 0, idle_open: 0, done_recent: 0 },
        tierCounts: { goal: 0, supervised: 0, observed: 0 },
        items: [],
        nextCursor: null,
      };
    }

    const doneCutoffIso = includeDoneSince ?? new Date(nowMs - DONE_RECENT_WINDOW_MS).toISOString();
    // Bucket default 24h cutoff to 60s intervals so warm reads within the same minute hit the cache in <1ms.
    const doneBucket = includeDoneSince ? 0 : Math.floor(nowMs / 60_000);

    // Open work is NEVER dropped by age (>30d, >90d all stay visible until explicitly marked done/archived).
    const activeThreads = this.deps.manager.listThreads({ archived: false }).filter((t) => !this.isInternalThread(t));
    const recentArchived = this.deps.manager
      .listThreads({ archived: true })
      .filter((t) => !this.isInternalThread(t) && (t.archivedAt ?? t.updatedAt) >= doneCutoffIso);
    const allCandidateThreads = [...activeThreads, ...recentArchived];
    const { health: lsHealth, coverage: lsCoverage, externalSessions } = this.computeLocalSessionsHealth(true);
    const stewardTasks = this.dispatch.listTasks({ limit: 200 });
    const revision = this.buildRevisionKey(
      true,
      allCandidateThreads,
      externalSessions,
      lsHealth,
      doneBucket,
      stewardTasks,
      coreSource.goals,
      coreSource.health,
    );

    let allItems: StewardLedgerItem[];
    let counts: Record<StewardLedgerPhase, number>;
    let tierCounts: Record<StewardGovernanceTier, number>;
    let sourceHealth: StewardLedgerSnapshot['sourceHealth'];
    let coverage: StewardLedgerSnapshot['coverage'];
    let cacheHit = false;

    if (!includeDoneSince && this.cachedLedger && this.cachedLedger.revision === revision) {
      allItems = this.cachedLedger.items;
      counts = this.cachedLedger.counts;
      tierCounts = this.cachedLedger.tierCounts;
      sourceHealth = this.cachedLedger.sourceHealth;
      coverage = this.cachedLedger.coverage;
      cacheHit = true;
    } else {
      const latestTaskByThread = new Map<string, StewardTaskRecord>();
      for (const task of stewardTasks) {
        if (task.threadId && !latestTaskByThread.has(task.threadId)) {
          latestTaskByThread.set(task.threadId, task);
        }
      }
      const coreGoalsById = new Map(coreSource.goals.map((g) => [g.goalId, g]));
      const boundToCoreGoal = new Map<
        string,
        {
          threads: Array<{ active: ThreadView; priors: ThreadView[]; phase: StewardLedgerPhase; summary: string | null }>;
          tasks: StewardTaskRecord[];
        }
      >();

      const folded = this.foldHandoverChains(allCandidateThreads);
      const renderedThreadIds = new Set<string>();
      allItems = [];

      for (const { active, priors } of folded) {
        renderedThreadIds.add(active.id);
        for (const p of priors) renderedThreadIds.add(p.id);
        const derived = deriveThreadPhase(active, doneCutoffIso);
        if (derived.phase === 'done_old') continue;

        const linkedTask = latestTaskByThread.get(active.id) ?? null;
        // Strict #9329 deduplication redline: ONLY explicit LoopxBinding or steward_tasks.promoted_goal_id
        // associates a Workbench thread/task with a Core Goal. Never guess by cwd or title similarity.
        const binding = this.deps.loopx?.binding(active.id) ?? null;
        const bindingGoalId = binding?.goalId ?? active.loopx?.goalId ?? active.loopxInfo?.goalId ?? null;
        const promotedGoalId = linkedTask?.promotedGoalId ?? null;
        const explicitGoalId = promotedGoalId ?? bindingGoalId;
        const goalTitle = binding?.goalTitle ?? active.loopx?.goalTitle ?? active.loopxInfo?.goalTitle ?? null;

        if (explicitGoalId && coreGoalsById.has(explicitGoalId)) {
          const bucket = boundToCoreGoal.get(explicitGoalId) ?? { threads: [], tasks: [] };
          bucket.threads.push({ active, priors, phase: derived.phase, summary: derived.summary });
          if (linkedTask) bucket.tasks.push(linkedTask);
          boundToCoreGoal.set(explicitGoalId, bucket);
          continue;
        }

        const governanceTier: StewardGovernanceTier = explicitGoalId
          ? 'goal'
          : linkedTask !== null
            ? 'supervised'
            : 'observed';

        allItems.push({
          id: `thread:${active.id}`,
          kind: 'workbench_thread',
          governanceTier,
          phase: derived.phase,
          title: active.title,
          agent: active.agent,
          cwd: active.cwd || '',
          updatedAt: active.updatedAt,
          goalId: explicitGoalId,
          goalTitle,
          linkedGoalId: explicitGoalId,
          taskId: linkedTask?.id ?? null,
          taskStatus: linkedTask?.status ?? null,
          promotedGoalId,
          supervisionFenced: linkedTask?.supervisionFenced ?? false,
          summary: derived.summary,
          chainIds: [...priors.map((p) => p.id), active.id],
          ...(linkedTask
            ? {
                task: {
                  taskId: linkedTask.id,
                  planId: linkedTask.planId,
                  status: linkedTask.status,
                  doneWhen: linkedTask.doneWhen,
                  ownerStep: linkedTask.ownerStep,
                  workspacePolicy: linkedTask.workspacePolicy,
                  queuedBehindTaskId: linkedTask.workspaceResolved.queuedBehindTaskId,
                  promotedGoalId: linkedTask.promotedGoalId,
                  promotedAt: linkedTask.promotedAt,
                  supervisionFenced: linkedTask.supervisionFenced,
                },
              }
            : {}),
          jumpTarget: { kind: 'thread', threadId: active.id },
        });
      }

      // Include active standalone steward tasks that do not yet have a rendered Workbench thread
      // (e.g. awaiting_approval or queued_workspace), still applying explicit promoted_goal_id dedup only.
      for (const task of stewardTasks) {
        if (task.threadId && renderedThreadIds.has(task.threadId)) continue;
        if (task.status === 'cancelled' || task.status === 'completed') continue;
        if (task.promotedGoalId && coreGoalsById.has(task.promotedGoalId)) {
          const bucket = boundToCoreGoal.get(task.promotedGoalId) ?? { threads: [], tasks: [] };
          bucket.tasks.push(task);
          boundToCoreGoal.set(task.promotedGoalId, bucket);
          continue;
        }
        const phase: StewardLedgerPhase =
          task.status === 'awaiting_approval'
            ? 'needs_user'
            : task.status === 'running' || task.status === 'queued_workspace'
              ? 'running'
              : task.status === 'failed'
                ? 'blocked'
                : 'idle_open';
        allItems.push({
          id: `task:${task.id}`,
          kind: 'workbench_thread',
          governanceTier: task.promotedGoalId ? 'goal' : 'supervised',
          phase,
          title: task.title,
          agent: task.agent,
          cwd: task.resolvedCwd || task.sourceCwd || '',
          updatedAt: task.updatedAt,
          goalId: task.promotedGoalId,
          goalTitle: null,
          linkedGoalId: task.promotedGoalId,
          taskId: task.id,
          taskStatus: task.status,
          promotedGoalId: task.promotedGoalId,
          supervisionFenced: task.supervisionFenced,
          summary: task.objective.slice(0, 120) || null,
          chainIds: task.threadId ? [task.threadId] : [],
          task: {
            taskId: task.id,
            planId: task.planId,
            status: task.status,
            doneWhen: task.doneWhen,
            ownerStep: task.ownerStep,
            workspacePolicy: task.workspacePolicy,
            queuedBehindTaskId: task.workspaceResolved.queuedBehindTaskId,
            promotedGoalId: task.promotedGoalId,
            promotedAt: task.promotedAt,
            supervisionFenced: task.supervisionFenced,
          },
          jumpTarget: task.threadId
            ? { kind: 'thread', threadId: task.threadId }
            : task.promotedGoalId
              ? { kind: 'goal', goalId: task.promotedGoalId, threadId: null }
              : null,
        });
      }

      // Emit Core Goals (merged ONLY with explicitly bound Workbench threads/tasks).
      for (const goal of coreSource.goals) {
        const bound = boundToCoreGoal.get(goal.goalId);
        const boundThreads = bound?.threads ?? [];
        const boundTasks = bound?.tasks ?? [];
        const primaryThread = boundThreads[0]?.active ?? null;
        const primaryTask = boundTasks[0] ?? null;

        let effectivePhase: StewardLedgerPhase = goal.phase;
        for (const bt of boundThreads) {
          if ((PHASE_PRIORITY[bt.phase] ?? 99) < (PHASE_PRIORITY[effectivePhase] ?? 99)) {
            effectivePhase = bt.phase;
          }
        }
        const timestamps = [
          goal.updatedAt,
          ...boundThreads.map((bt) => bt.active.updatedAt),
          ...boundTasks.map((t) => t.updatedAt),
        ].filter((ts): ts is string => Boolean(ts));
        const latestUpdatedAt = timestamps.sort((a, b) => b.localeCompare(a))[0] ?? null;
        const linkedThreadIds = [...new Set(boundThreads.flatMap((bt) => [...bt.priors.map((p) => p.id), bt.active.id]))];
        const linkedTaskIds = [...new Set(boundTasks.map((t) => t.id))];

        allItems.push({
          id: `goal:${goal.goalId}`,
          kind: 'core_goal',
          governanceTier: 'goal',
          phase: effectivePhase,
          title: goal.title,
          agent: primaryThread?.agent ?? 'loopx',
          cwd: primaryThread?.cwd ?? primaryTask?.resolvedCwd ?? '',
          updatedAt: latestUpdatedAt,
          goalId: goal.goalId,
          goalTitle: goal.title,
          linkedGoalId: goal.goalId,
          taskId: primaryTask?.id ?? null,
          taskStatus: primaryTask?.status ?? null,
          promotedGoalId: primaryTask?.promotedGoalId ?? null,
          supervisionFenced: boundTasks.some((t) => t.supervisionFenced),
          summary: goal.summary ?? boundThreads[0]?.summary ?? null,
          chainIds: linkedThreadIds,
          ...(primaryTask
            ? {
                task: {
                  taskId: primaryTask.id,
                  planId: primaryTask.planId,
                  status: primaryTask.status,
                  doneWhen: primaryTask.doneWhen,
                  ownerStep: primaryTask.ownerStep,
                  workspacePolicy: primaryTask.workspacePolicy,
                  queuedBehindTaskId: primaryTask.workspaceResolved.queuedBehindTaskId,
                  promotedGoalId: primaryTask.promotedGoalId,
                  promotedAt: primaryTask.promotedAt,
                  supervisionFenced: primaryTask.supervisionFenced,
                },
              }
            : {}),
          coreGoal: {
            goalId: goal.goalId,
            status: goal.status,
            activationState: goal.activationState,
            waitingOn: goal.waitingOn,
            userTodosOpen: goal.userTodosOpen,
            agentTodosOpen: goal.agentTodosOpen,
            topTodo: goal.topTodo,
            recommendedAction: goal.recommendedAction,
            linkedThreadIds,
            linkedTaskIds,
          },
          jumpTarget: { kind: 'goal', goalId: goal.goalId, threadId: primaryThread?.id ?? null },
        });
      }

      // Local scanned external sessions always remain observed and are never merged by cwd/title.
      for (const ext of externalSessions) {
        const goalId = ext.loopx?.goalId ?? null;
        const goalTitle = ext.loopx?.goalTitle ?? null;
        allItems.push({
          id: `local:${ext.agent}:${ext.sessionId}`,
          kind: 'local_session',
          governanceTier: 'observed',
          phase: 'idle_open',
          title: ext.title || `${ext.agent} ${ext.sessionId.slice(0, 8)}`,
          agent: ext.agent,
          cwd: ext.cwd || '',
          updatedAt: ext.updatedAt,
          goalId,
          goalTitle,
          linkedGoalId: goalId,
          taskId: null,
          taskStatus: null,
          promotedGoalId: null,
          supervisionFenced: false,
          summary: null,
          chainIds: [ext.sessionId],
          jumpTarget: {
            kind: 'local_session',
            agent: ext.agent,
            sessionId: ext.sessionId,
            cwd: ext.cwd || '',
          },
        });
      }

      allItems.sort((a, b) => {
        const pa = PHASE_PRIORITY[a.phase] ?? 99;
        const pb = PHASE_PRIORITY[b.phase] ?? 99;
        if (pa !== pb) return pa - pb;
        const ta = a.updatedAt ?? '';
        const tb = b.updatedAt ?? '';
        if (ta !== tb) return tb.localeCompare(ta);
        return a.id.localeCompare(b.id);
      });

      counts = {
        running: allItems.filter((i) => i.phase === 'running').length,
        needs_user: allItems.filter((i) => i.phase === 'needs_user').length,
        blocked: allItems.filter((i) => i.phase === 'blocked').length,
        idle_open: allItems.filter((i) => i.phase === 'idle_open').length,
        done_recent: allItems.filter((i) => i.phase === 'done_recent').length,
      };
      tierCounts = {
        goal: allItems.filter((i) => i.governanceTier === 'goal').length,
        supervised: allItems.filter((i) => i.governanceTier === 'supervised').length,
        observed: allItems.filter((i) => i.governanceTier === 'observed').length,
      };
      sourceHealth = {
        coreGoals: coreSource.health,
        workbenchThreads: { status: 'ok', scannedAt: nowIso, itemCount: folded.length },
        localSessions: lsHealth,
      };
      coverage = {
        coreGoals: coreSource.coverage,
        workbenchThreads: 'complete',
        localSessions: lsCoverage,
      };
      if (!includeDoneSince) {
        this.cachedLedger = { revision, items: allItems, counts, tierCounts, sourceHealth, coverage };
      }
    }

    let start = 0;
    if (cursor !== null) {
      const idx = allItems.findIndex((item) => item.id === cursor);
      if (idx < 0) {
        return {
          revision,
          generatedAt: nowIso,
          ledgerCapture: true,
          cacheHit,
          sourceHealth,
          sources: sourceHealth,
          coverage,
          counts,
          tierCounts,
          items: [],
          nextCursor: null,
        };
      }
      start = idx + 1;
    }

    const pageItems = allItems.slice(start, start + limit);
    const nextCursor =
      start + limit < allItems.length && pageItems.length > 0 ? pageItems.at(-1)!.id : null;

    return {
      revision,
      generatedAt: nowIso,
      ledgerCapture: true,
      cacheHit,
      sourceHealth,
      sources: sourceHealth,
      coverage,
      counts,
      tierCounts,
      items: pageItems,
      nextCursor,
    };
  }

  /**
   * Unified three-source open-work ledger (Core Goals/Todos + Workbench supervised tasks/threads + local sessions).
   * Strictly fail-open when Core `/status.json` is unreachable.
   */
  async readLedger(opts: StewardLedgerReadOptions = {}): Promise<StewardLedgerSnapshot> {
    const nowMs = Date.now();
    const includeDoneSince = typeof opts.includeDoneSince === 'string' && opts.includeDoneSince ? opts.includeDoneSince : null;
    const doneCutoffIso = includeDoneSince ?? new Date(nowMs - DONE_RECENT_WINDOW_MS).toISOString();
    const effectiveCoreUrl = opts.coreUrl !== undefined ? opts.coreUrl : this.defaultCoreUrl;
    const coreSource = await this.fetchCoreGoals(
      effectiveCoreUrl,
      doneCutoffIso,
      opts.timeoutMs ?? DEFAULT_CORE_GOALS_TIMEOUT_MS,
    );
    return this.composeLedgerSnapshot(opts, coreSource, nowMs);
  }

  /** Synchronous local-only snapshot (reuses warm revision cache for <1ms local reads). */
  ledgerRead(opts: { cursor?: string | null; limit?: number; includeDoneSince?: string | null } = {}): StewardLedgerSnapshot {
    return this.composeLedgerSnapshot(
      opts,
      {
        goals: [],
        health: { status: 'unavailable', reason: 'core_not_configured', itemCount: 0 },
        coverage: 'unavailable',
      },
      Date.now(),
    );
  }

  private extractThreadChunks(threadId: string): StewardSessionReadChunk[] {
    const events = this.deps.store.listEvents(threadId, 0, -1);
    const chunks: StewardSessionReadChunk[] = [];
    let currentAssistant = '';
    let currentAssistantTs: string | null = null;

    const flushAssistant = () => {
      const trimmed = currentAssistant.trim();
      if (trimmed) {
        chunks.push({ index: chunks.length, role: 'assistant', ts: currentAssistantTs, text: trimmed });
      }
      currentAssistant = '';
      currentAssistantTs = null;
    };

    for (const ev of events) {
      if (ev.type === 'turn.started') {
        flushAssistant();
        const text = typeof ev.data.text === 'string' ? ev.data.text.trim() : '';
        if (text) {
          chunks.push({ index: chunks.length, role: 'user', ts: ev.ts, text });
        }
      } else if (ev.type === 'message.delta') {
        currentAssistantTs ??= ev.ts;
        currentAssistant += typeof ev.data.text === 'string' ? ev.data.text : '';
      } else if (ev.type === 'message.replace') {
        currentAssistantTs = ev.ts;
        currentAssistant = typeof ev.data.text === 'string' ? ev.data.text : '';
      } else if (ev.type === 'turn.done') {
        flushAssistant();
      }
    }
    flushAssistant();
    return chunks;
  }

  private loadThreadDocs(folded: Array<{ active: ThreadView; priors: ThreadView[] }>): SearchableThreadDoc[] {
    const docs: SearchableThreadDoc[] = [];
    const countStmt = this.deps.store.db.prepare('SELECT COUNT(*) as c FROM events WHERE thread_id = ?');

    for (const { active, priors } of folded) {
      const allIds = [...priors.map((p) => p.id), active.id];
      let eventCount = 0;
      for (const id of allIds) {
        const row = countStmt.get(id) as { c?: number } | undefined;
        eventCount += Number(row?.c ?? 0);
      }
      const priorKey = priors.map((p) => `${p.id}:${p.updatedAt}:${p.title}`).join('|');
      const cached = this.cachedThreadDocs.get(active.id);
      if (
        cached &&
        cached.updatedAt === active.updatedAt &&
        cached.title === active.title &&
        cached.priorKey === priorKey &&
        cached.eventCount === eventCount
      ) {
        docs.push({
          thread: active,
          priors,
          docText: cached.text,
          contentSha256: cached.sha256,
        });
        continue;
      }

      const parts: string[] = [
        active.title,
        active.cwd,
        basename(active.cwd || ''),
        active.report?.note ?? '',
        ...priors.map((p) => p.title),
      ];
      for (const id of allIds) {
        for (const chunk of this.extractThreadChunks(id)) {
          parts.push(chunk.text);
        }
      }
      const docText = parts.filter(Boolean).join('\n');
      const sha256 = sha256Text(docText);
      this.cachedThreadDocs.set(active.id, {
        updatedAt: active.updatedAt,
        title: active.title,
        priorKey,
        eventCount,
        text: docText,
        sha256,
      });
      docs.push({ thread: active, priors, docText, contentSha256: sha256 });
    }
    return docs;
  }

  private async loadExternalDoc(
    ext: ExternalSession,
  ): Promise<{ text: string; sha256: string; chunks: StewardSessionReadChunk[]; historyReadFailed: boolean }> {
    const chunks: StewardSessionReadChunk[] = [];
    let historyReadFailed = false;
    const adapter = this.deps.adapters?.get(ext.agent);
    if (adapter?.loadHistory) {
      try {
        const turns = await adapter.loadHistory(ext.sessionId, ext.cwd);
        for (const turn of turns) {
          if (turn.text?.trim()) {
            chunks.push({ index: chunks.length, role: 'user', ts: ext.updatedAt, text: turn.text.trim() });
          }
          let answer = '';
          for (const ev of turn.events ?? []) {
            if (ev.type === 'message.delta' && typeof ev.data.text === 'string') answer += ev.data.text;
            else if (ev.type === 'message.replace' && typeof ev.data.text === 'string') answer = ev.data.text;
          }
          if (answer.trim()) {
            chunks.push({ index: chunks.length, role: 'assistant', ts: ext.updatedAt, text: answer.trim() });
          }
        }
      } catch {
        historyReadFailed = true;
      }
    }

    const text = [
      ext.title,
      ext.cwd,
      basename(ext.cwd || ''),
      ext.agent,
      ...chunks.map((c) => c.text),
    ]
      .filter(Boolean)
      .join('\n');
    return { text, sha256: sha256Text(text), chunks, historyReadFailed };
  }

  async sessionsFind(opts: {
    query: string;
    repo?: string | null;
    agent?: string | null;
    cursor?: string | null;
    limit?: number;
  }): Promise<StewardSessionsFindResult> {
    const rawQuery = (opts.query ?? '').trim();
    const limit = Number.isFinite(opts.limit) ? Math.min(Math.max(Math.trunc(opts.limit!), 1), 50) : 20;
    const repoFilter = opts.repo?.trim().toLowerCase() || null;
    const agentFilter = opts.agent?.trim().toLowerCase() || null;
    const ledgerCapture = this.deps.manager.generalSettings().ledgerCapture !== false;
    const nowMs = Date.now();
    const nowIso = new Date(nowMs).toISOString();
    const doneCutoffIso = new Date(nowMs - DONE_RECENT_WINDOW_MS).toISOString();

    if (!ledgerCapture) {
      this.gramIndex.clear();
      return {
        query: rawQuery,
        revision: `sha256:${sha256Text('ledger_capture_disabled')}`,
        indexStatus: 'ready',
        sourceHealth: {
          workbenchThreads: { status: 'unavailable', reason: 'ledger_capture_disabled', itemCount: 0 },
          localSessions: { status: 'unavailable', reason: 'ledger_capture_disabled', itemCount: 0 },
        },
        hits: [],
      };
    }

    const matchesFilter = (cwd: string | null, agent: string): boolean => {
      if (repoFilter && !(cwd ?? '').toLowerCase().includes(repoFilter)) return false;
      if (agentFilter && agent.toLowerCase() !== agentFilter) return false;
      return true;
    };
    const isScopedQuery = Boolean(repoFilter || agentFilter);

    const allThreads = [
      ...this.deps.manager.listThreads({ archived: false }),
      ...this.deps.manager.listThreads({ archived: true }),
    ].filter((t) => !this.isInternalThread(t));
    const folded = this.foldHandoverChains(allThreads);
    const scopedFolded = isScopedQuery
      ? folded.filter((entry) => matchesFilter(entry.active.cwd, entry.active.agent))
      : folded;
    const threadDocs = this.loadThreadDocs(scopedFolded);
    const { health: lsHealth, externalSessions } = this.computeLocalSessionsHealth(true);
    const scopedExternalSessions = isScopedQuery
      ? externalSessions.filter((ext) => matchesFilter(ext.cwd, ext.agent))
      : externalSessions;
    const externalDocs = await mapWithConcurrency(
      scopedExternalSessions,
      EXTERNAL_HISTORY_CONCURRENCY,
      async (ext) => ({ ext, doc: await this.loadExternalDoc(ext) }),
    );
    const hasExternalHistoryFailure = externalDocs.some(({ doc }) => doc.historyReadFailed);
    const effectiveLocalHealth: StewardSourceHealthEntry =
      hasExternalHistoryFailure && lsHealth.status === 'ok'
        ? { ...lsHealth, status: 'stale', reason: 'external_history_read_failed' }
        : lsHealth;

    const indexedInputs = [
      ...threadDocs.map((d) => ({
        docId: `thread:${d.thread.id}`,
        text: d.docText,
        contentSha256: d.contentSha256,
      })),
      ...externalDocs
        .filter(({ doc }) => !doc.historyReadFailed)
        .map(({ ext, doc }) => ({
          docId: `local:${ext.agent}:${ext.sessionId}`,
          text: doc.text,
          contentSha256: doc.sha256,
        })),
    ];

    if (!isScopedQuery) {
      if (!existsSync(this.gramIndex.searchDir)) {
        this.gramIndex.rebuild(indexedInputs);
      } else {
        this.gramIndex.sync(indexedInputs);
      }
    }

    const { excluded } = rawQuery
      ? this.gramIndex.excludeNonMatching(
          rawQuery,
          indexedInputs.map((d) => ({ docId: d.docId, contentSha256: d.contentSha256 })),
        )
      : { excluded: new Set<string>() };

    const queryTerms = rawQuery
      .normalize('NFC')
      .toLowerCase()
      .split(/\s+/)
      .filter(Boolean);

    const scored: Array<{ score: number; hit: StewardSessionFindHit }> = [];

    for (const d of threadDocs) {
      const docId = `thread:${d.thread.id}`;
      if (excluded.has(docId)) continue;

      const normDoc = d.docText.normalize('NFC').toLowerCase();
      if (queryTerms.length > 0 && !queryTerms.every((term) => normDoc.includes(term))) continue;

      const normTitle = d.thread.title.normalize('NFC').toLowerCase();
      const normPriors = d.priors.map((p) => p.title.normalize('NFC').toLowerCase());
      const normCwd = (d.thread.cwd || '').normalize('NFC').toLowerCase();
      let score = d.thread.archivedAt ? 5 : 25;
      for (const term of queryTerms) {
        if (normTitle === term) score += 120;
        else if (normTitle.includes(term)) score += 70;
        if (normPriors.some((pt) => pt.includes(term))) score += 45;
        if (basename(normCwd) === term || normCwd.endsWith(`/${term}`)) score += 55;
        else if (normCwd.includes(term)) score += 30;
      }

      const derived = deriveThreadPhase(d.thread, doneCutoffIso);
      const phase: StewardLedgerPhase = derived.phase === 'done_old' ? 'done_recent' : derived.phase;
      const goalId = d.thread.loopx?.goalId ?? d.thread.loopxInfo?.goalId ?? null;
      scored.push({
        score,
        hit: {
          id: docId,
          kind: 'workbench_thread',
          title: d.thread.title,
          agent: d.thread.agent,
          cwd: d.thread.cwd || '',
          updatedAt: d.thread.updatedAt,
          phase,
          goalId,
          snippet: this.extractSnippet(d.docText, queryTerms) ?? d.thread.report?.note ?? d.thread.preview ?? d.thread.title,
          jumpTarget: { kind: 'thread', threadId: d.thread.id },
        },
      });
    }

    for (const { ext, doc } of externalDocs) {
      const docId = `local:${ext.agent}:${ext.sessionId}`;
      if (excluded.has(docId)) continue;

      const normDoc = doc.text.normalize('NFC').toLowerCase();
      if (queryTerms.length > 0 && !queryTerms.every((term) => normDoc.includes(term))) continue;

      const normTitle = (ext.title || '').normalize('NFC').toLowerCase();
      const normCwd = (ext.cwd || '').normalize('NFC').toLowerCase();
      let score = 20;
      for (const term of queryTerms) {
        if (normTitle === term) score += 115;
        else if (normTitle.includes(term)) score += 68;
        if (basename(normCwd) === term || normCwd.endsWith(`/${term}`)) score += 55;
        else if (normCwd.includes(term)) score += 30;
      }
      scored.push({
        score,
        hit: {
          id: docId,
          kind: 'local_session',
          title: ext.title || `${ext.agent} ${ext.sessionId.slice(0, 8)}`,
          agent: ext.agent,
          cwd: ext.cwd || '',
          updatedAt: ext.updatedAt,
          phase: 'idle_open',
          goalId: ext.loopx?.goalId ?? null,
          snippet: this.extractSnippet(doc.text, queryTerms) ?? ext.title ?? ext.cwd ?? '',
          jumpTarget: {
            kind: 'local_session',
            agent: ext.agent,
            sessionId: ext.sessionId,
            cwd: ext.cwd || '',
          },
        },
      });
    }

    scored.sort((a, b) => {
      if (b.score !== a.score) return b.score - a.score;
      const ta = a.hit.updatedAt ?? '';
      const tb = b.hit.updatedAt ?? '';
      if (tb !== ta) return tb.localeCompare(ta);
      return a.hit.id.localeCompare(b.hit.id);
    });

    const revision = this.buildRevisionKey(true, allThreads, externalSessions, effectiveLocalHealth, Math.floor(nowMs / 60_000));
    return {
      query: rawQuery,
      revision,
      indexStatus: 'ready',
      sourceHealth: {
        workbenchThreads: { status: 'ok', scannedAt: nowIso, itemCount: folded.length },
        localSessions: effectiveLocalHealth,
      },
      hits: scored.slice(0, limit).map((s) => s.hit),
    };
  }

  private extractSnippet(text: string, terms: string[]): string | null {
    if (!terms.length) return null;
    const norm = text.normalize('NFC');
    const lower = norm.toLowerCase();
    const first = terms[0]!;
    const idx = lower.indexOf(first);
    if (idx < 0) return null;
    const start = Math.max(0, idx - 24);
    const end = Math.min(norm.length, idx + first.length + 48);
    const slice = norm.slice(start, end).replace(/\s+/g, ' ').trim();
    return `${start > 0 ? '…' : ''}${slice}${end < norm.length ? '…' : ''}`;
  }

  /**
   * Read-only bounded transcript/outline inspection.
   * S1 invariant: NEVER imports or mutates an external `local_session`.
   */
  async sessionRead(opts: {
    kind: 'workbench_thread' | 'local_session';
    id: string;
    agent?: string | null;
    mode?: 'outline' | 'recent_turns' | 'turn_range' | null;
    cursor?: string | null;
    maxChars?: number;
  }): Promise<StewardSessionReadResult> {
    if (this.deps.manager.generalSettings().ledgerCapture === false) {
      throw new HttpError(403, 'ledger_capture_disabled');
    }
    const mode = opts.mode === 'outline' || opts.mode === 'turn_range' ? opts.mode : 'recent_turns';
    const maxChars = Number.isFinite(opts.maxChars) ? Math.min(Math.max(Math.trunc(opts.maxChars!), 200), 24_000) : 8_000;

    if (opts.kind === 'workbench_thread') {
      const record = this.deps.store.getThread(opts.id);
      if (!record) throw new HttpError(404, 'session_not_found');
      const view = this.deps.manager.threadView(opts.id);
      if (this.isInternalThread(view)) throw new HttpError(404, 'session_not_found');

      const allChunks = this.extractThreadChunks(view.id);
      const { chunks, nextCursor } = this.boundChunks(allChunks, mode, opts.cursor ?? null, maxChars);
      return {
        id: `thread:${view.id}`,
        kind: 'workbench_thread',
        title: view.title,
        agent: view.agent,
        cwd: view.cwd || '',
        updatedAt: view.updatedAt,
        imported: true,
        mode,
        chunks,
        nextCursor,
      };
    }

    if (opts.kind === 'local_session') {
      const allLocal = this.deps.localSessions?.all() ?? [];
      const found =
        allLocal.find((s) => s.sessionId === opts.id && (!opts.agent || s.agent === opts.agent)) ??
        this.deps.localSessions?.find(opts.id);
      if (!found || (opts.agent && found.agent !== opts.agent)) {
        throw new HttpError(404, 'session_not_found');
      }
      const doc = await this.loadExternalDoc(found);
      if (doc.historyReadFailed) {
        throw new HttpError(503, 'external_history_unavailable');
      }
      const { chunks, nextCursor } = this.boundChunks(doc.chunks, mode, opts.cursor ?? null, maxChars);
      return {
        id: `local:${found.agent}:${found.sessionId}`,
        kind: 'local_session',
        title: found.title || `${found.agent} ${found.sessionId.slice(0, 8)}`,
        cwd: found.cwd || '',
        agent: found.agent,
        updatedAt: found.updatedAt,
        imported: false,
        mode,
        chunks,
        nextCursor,
      };
    }

    throw new HttpError(400, 'invalid_target_kind');
  }

  private boundChunks(
    allChunks: StewardSessionReadChunk[],
    mode: 'outline' | 'recent_turns' | 'turn_range',
    cursor: string | null,
    maxChars: number,
  ): { chunks: StewardSessionReadChunk[]; nextCursor: string | null } {
    if (allChunks.length === 0) return { chunks: [], nextCursor: null };
    if (mode === 'outline') {
      const first = allChunks[0]!;
      const last = allChunks.length > 1 ? allChunks.at(-1)! : null;
      const picked = last ? [first, last] : [first];
      return {
        chunks: picked.map((c) => ({ ...c, text: c.text.slice(0, Math.floor(maxChars / picked.length)) })),
        nextCursor: null,
      };
    }

    const startIdx = cursor !== null && Number.isFinite(Number(cursor)) ? Math.max(0, Math.trunc(Number(cursor))) : null;
    if (mode === 'recent_turns' && startIdx === null) {
      let budget = maxChars;
      const reversed: StewardSessionReadChunk[] = [];
      for (let i = allChunks.length - 1; i >= 0; i--) {
        const c = allChunks[i]!;
        const clipped = c.text.slice(0, Math.min(c.text.length, Math.max(200, budget)));
        if (reversed.length > 0 && clipped.length > budget) break;
        reversed.push({ ...c, text: clipped });
        budget -= clipped.length;
        if (budget <= 0) break;
      }
      reversed.reverse();
      const earliest = reversed[0]?.index ?? 0;
      return {
        chunks: reversed,
        nextCursor: earliest > 0 ? String(earliest - 1) : null,
      };
    }

    const from = startIdx ?? 0;
    let budget = maxChars;
    const forward: StewardSessionReadChunk[] = [];
    for (let i = from; i < allChunks.length; i++) {
      const c = allChunks[i]!;
      const clipped = c.text.slice(0, Math.min(c.text.length, Math.max(200, budget)));
      if (forward.length > 0 && clipped.length > budget) {
        return { chunks: forward, nextCursor: String(i) };
      }
      forward.push({ ...c, text: clipped });
      budget -= clipped.length;
    }
    return { chunks: forward, nextCursor: null };
  }
}

/**
 * Private supervisor Unix socket server (`<dataDir>/steward/calli.sock`).
 * Enforces caller-credential ACL (`403 unauthorized_caller_role` to workers).
 */
export function stewardServer(service: StewardLedgerService): Server {
  const MAIN_ALLOWED_METHODS = new Set([
    'steward_session_handoff',
    'steward_task_list',
    'steward_surface',
    'steward_agent_send',
    'steward_agent_interrupt',
    'steward_session_retrieve',
  ]);
  return createServer(async (req, res) => {
    try {
      const caller = service.verifyCaller(req.headers.authorization);
      if (req.method !== 'POST' || req.url !== '/rpc') {
        throw new HttpError(404, 'not_found');
      }
      const chunks: Buffer[] = [];
      let size = 0;
      for await (const chunk of req) {
        const buf = chunk as Buffer;
        size += buf.length;
        if (size > 65536) throw new HttpError(413, 'request_too_large');
        chunks.push(buf);
      }
      let payload: Record<string, unknown>;
      try {
        payload = JSON.parse(Buffer.concat(chunks).toString('utf8')) as Record<string, unknown>;
      } catch {
        throw new HttpError(400, 'invalid_json');
      }
      if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
        throw new HttpError(400, 'payload_must_be_object');
      }

      const method = String(payload.method ?? '');
      const params = (payload.params && typeof payload.params === 'object' ? payload.params : {}) as Record<string, unknown>;
      let mainBinding: LoopxBinding | null = null;
      if (caller.role === 'main_conversation') {
        if (!MAIN_ALLOWED_METHODS.has(method)) {
          throw new HttpError(403, 'unauthorized_caller_role');
        }
        mainBinding = service.loopxBinding(caller.threadId);
        if (!mainBinding || mainBinding.goalId !== caller.goalId) {
          throw new HttpError(403, 'unauthorized_caller_role');
        }
      }

      let result: unknown;
      if (method === 'steward_ledger_read') {
        const rawSince = params.includeDoneSince ?? params.include_done_since;
        result = await service.readLedger({
          cursor: typeof params.cursor === 'string' ? params.cursor : null,
          limit: typeof params.limit === 'number' ? params.limit : undefined,
          includeDoneSince: typeof rawSince === 'string' ? rawSince : null,
        });
      } else if (method === 'steward_sessions_find') {
        result = await service.sessionsFind({
          query: typeof params.query === 'string' ? params.query : '',
          repo: typeof params.repo === 'string' ? params.repo : null,
          agent: typeof params.agent === 'string' ? params.agent : null,
          cursor: typeof params.cursor === 'string' ? params.cursor : null,
          limit: typeof params.limit === 'number' ? params.limit : undefined,
        });
      } else if (method === 'steward_session_read') {
        const target = (params.target_ref && typeof params.target_ref === 'object' ? params.target_ref : null) as Record<string, unknown> | null;
        const rawKind = params.kind ?? target?.kind;
        const kind = rawKind === 'local_session' ? 'local_session' : rawKind === 'workbench_thread' ? 'workbench_thread' : null;
        if (!kind) throw new HttpError(400, 'invalid_target_kind');
        const id = String(params.id ?? (kind === 'workbench_thread' ? target?.threadId : target?.sessionId) ?? '');
        if (!id) throw new HttpError(400, 'missing_target_id');
        const rawAgent = params.agent ?? target?.agent;
        const rawMode = params.mode;
        const rawCursor = params.cursor ?? params.turn_cursor;
        const rawMaxChars = params.maxChars ?? params.max_chars;
        result = await service.sessionRead({
          kind,
          id,
          agent: typeof rawAgent === 'string' ? rawAgent : null,
          mode: rawMode === 'outline' || rawMode === 'recent_turns' || rawMode === 'turn_range' ? rawMode : null,
          cursor: typeof rawCursor === 'string' ? rawCursor : null,
          maxChars: typeof rawMaxChars === 'number' ? rawMaxChars : undefined,
        });
      } else if (method === 'steward_task_plan') {
        const rawTasks = Array.isArray(params.tasks) ? params.tasks : [];
        result = await service.dispatch.taskPlan({
          tasks: rawTasks.map((t) => {
            const item = (t && typeof t === 'object' ? t : {}) as Record<string, unknown>;
            return {
              title: typeof item.title === 'string' ? item.title : '',
              objective: typeof item.objective === 'string' ? item.objective : '',
              doneWhen: (item.doneWhen ?? item.done_when) as string[] | undefined,
              readonly: item.readonly === true,
              cwd: typeof item.cwd === 'string' ? item.cwd : undefined,
              repo: typeof item.repo === 'string' ? item.repo : undefined,
              agent: typeof item.agent === 'string' ? item.agent : undefined,
              model: typeof item.model === 'string' ? item.model : null,
              effort: typeof item.effort === 'string' ? item.effort : null,
              workspace: item.workspace as StewardWorkspacePolicy | undefined,
              ownerStep: (item.ownerStep ?? item.owner_step) as StewardOwnerStep | null | undefined,
              skipProjectMemory: (item.skipProjectMemory ?? item.skip_project_memory) === true,
            };
          }),
          requireApproval: (params.requireApproval ?? params.require_approval) === true,
          returnRoute: (params.returnRoute ?? params.return_route) as { channel?: string; laneKey?: string; originId?: string } | null | undefined,
        });
      } else if (method === 'steward_session_handoff') {
        const target = (params.target_ref && typeof params.target_ref === 'object' ? params.target_ref : null) as Record<string, unknown> | null;
        const rawTargetKind = params.targetKind ?? params.target_kind ?? target?.kind;
        const rawTargetId = params.targetId ?? params.target_id ?? (rawTargetKind === 'local_session' ? target?.sessionId : target?.threadId);
        const rawExpected = params.expectedLastTurnId !== undefined ? params.expectedLastTurnId : params.expected_last_turn_id;
        const rawPermissionMode = params.permissionMode ?? params.permission_mode;
        const rawClientRequestId = params.clientRequestId ?? params.client_request_id;
        let effectiveReturnRoute = (params.returnRoute ?? params.return_route) as StewardReturnRoute | null | undefined;
        let effectiveCwd = typeof params.cwd === 'string' ? params.cwd : typeof params.workdir === 'string' ? params.workdir : undefined;
        let effectiveRepo = typeof params.repo === 'string' ? params.repo : undefined;
        let effectiveReadonly = params.readonly === true;
        let effectivePermissionMode =
          typeof rawPermissionMode === 'string' ? (rawPermissionMode as StewardTaskPermissionMode) : undefined;
        let effectiveWorkspace = params.workspace as StewardWorkspacePolicy | undefined;

        if (caller.role === 'main_conversation') {
          const binding = mainBinding!;
          const goalWorkspace = binding.workspace;
          // Server-side binding is sole authority for parent, Goal, workspace boundary, and permission ceiling.
          effectiveReturnRoute = {
            channel: 'main_conversation',
            goalId: binding.goalId,
            parentThreadId: caller.threadId,
            originId: caller.threadId,
          };
          try {
            if (effectiveRepo && effectiveRepo.trim()) {
              throw new HttpError(403, 'cwd_outside_goal_workspace');
            }
            effectiveRepo = undefined;

            if (binding.permission === 'read_only') {
              if (
                params.readonly === false ||
                effectivePermissionMode === 'auto_edit' ||
                effectivePermissionMode === 'full_access' ||
                (effectiveWorkspace !== undefined && effectiveWorkspace !== 'none')
              ) {
                throw new HttpError(403, 'permission_escalation_denied');
              }
              effectiveReadonly = true;
              effectivePermissionMode = effectivePermissionMode === 'ask' ? 'ask' : 'read_only';
              effectiveWorkspace = 'none';
            } else if (binding.permission === 'workspace_auto') {
              if (effectivePermissionMode === 'full_access') {
                throw new HttpError(403, 'permission_escalation_denied');
              }
            }

            if (params.mode === 'continue') {
              const scoped = service.dispatch.scopeThreadIds({ goalId: binding.goalId, parentThreadId: caller.threadId });
              if (rawTargetKind !== 'workbench_thread' || typeof rawTargetId !== 'string' || !scoped.has(rawTargetId)) {
                throw new HttpError(403, 'unauthorized_target_thread');
              }
              const targetWs = service.threadWorkspace(rawTargetId);
              if (!targetWs || !isWithinWorkdirs(targetWs, [goalWorkspace])) {
                throw new HttpError(403, 'cwd_outside_goal_workspace');
              }
              service.assertChildPermission(binding, rawTargetId);
            } else {
              const candidate = effectiveCwd && effectiveCwd.trim()
                ? resolve(goalWorkspace, effectiveCwd.trim())
                : goalWorkspace;
              if (!isWithinWorkdirs(candidate, [goalWorkspace])) {
                throw new HttpError(403, 'cwd_outside_goal_workspace');
              }
              effectiveCwd = candidate;
            }
          } catch (err) {
            if (!(err instanceof HttpError) || params.requestApproval !== true ||
              (err.message !== 'cwd_outside_goal_workspace' && err.message !== 'permission_escalation_denied')) throw err;
            if (params.mode !== 'spawn' && params.mode !== 'continue') throw new HttpError(400, 'invalid_handoff_mode');
            // Approval always creates a fresh, controlled child; it never reuses a target session's authority.
            if (params.mode === 'continue') {
              const scoped = service.dispatch.scopeThreadIds({ goalId: binding.goalId, parentThreadId: caller.threadId });
              if (rawTargetKind !== 'workbench_thread' || typeof rawTargetId !== 'string' || !scoped.has(rawTargetId)) {
                throw new HttpError(403, 'unauthorized_target_thread');
              }
            }
            const candidate = params.mode === 'continue' && typeof rawTargetId === 'string'
              ? service.threadWorkspace(rawTargetId)
              : resolve(goalWorkspace, (effectiveCwd || effectiveRepo || '').trim());
            if (!candidate) throw new HttpError(403, 'unauthorized_target_thread');
            const objective = typeof params.objective === 'string' ? params.objective
              : typeof params.message === 'string' ? params.message : typeof params.brief === 'string' ? params.brief : '';
            const permissionEscalation = err.message === 'permission_escalation_denied';
            const proposal = await service.escalations.create({
              goalId: binding.goalId, parentThreadId: caller.threadId, goalWorkspace,
              requestedCwd: candidate,
              readonly: effectiveReadonly || params.readonly === true ||
                (binding.permission === 'read_only' && params.readonly !== false &&
                  rawPermissionMode !== 'auto_edit' && rawPermissionMode !== 'full_access'),
              doneWhen: params.doneWhen ?? params.done_when,
              ownerStep: params.ownerStep ?? params.owner_step,
              requireApproval: (params.requireApproval ?? params.require_approval) === true,
              requestedPermissionMode: typeof rawPermissionMode === 'string' ? rawPermissionMode as StewardTaskPermissionMode
                : params.readonly === true || (!permissionEscalation && binding.permission === 'read_only') ? 'read_only' : 'auto_edit',
              reason: permissionEscalation ? 'permission_escalation' : 'cwd_outside_goal_workspace',
              title: typeof params.title === 'string' ? params.title : objective.split('\n')[0]?.slice(0, 60) ?? '',
              objective,
              impactSummary: typeof params.impactSummary === 'string' ? params.impactSummary : null,
              agent: typeof (params.agent ?? target?.agent) === 'string' ? String(params.agent ?? target?.agent) : null,
              model: typeof params.model === 'string' ? params.model : null,
              effort: typeof params.effort === 'string' ? params.effort : null,
              clientRequestId: typeof rawClientRequestId === 'string' ? rawClientRequestId : null,
            });
            res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
            res.end(JSON.stringify({ ok: true, result: { mode: 'approval_required', proposal } }));
            return;
          }
        }

        const rawRequireApproval = params.requireApproval ?? params.require_approval;
        result = await service.dispatch.sessionHandoff({
          mode: params.mode as 'spawn' | 'continue',
          title: typeof params.title === 'string' ? params.title : undefined,
          objective: typeof params.objective === 'string' ? params.objective : undefined,
          message: typeof params.message === 'string' ? params.message : typeof params.brief === 'string' ? params.brief : undefined,
          doneWhen: (params.doneWhen ?? params.done_when) as string[] | undefined,
          readonly: effectiveReadonly,
          cwd: effectiveCwd,
          repo: effectiveRepo,
          agent: typeof (params.agent ?? target?.agent) === 'string' ? String(params.agent ?? target?.agent) : undefined,
          model: typeof params.model === 'string' ? params.model : null,
          effort: typeof params.effort === 'string' ? params.effort : null,
          permissionMode: effectivePermissionMode,
          workspace: effectiveWorkspace,
          ownerStep: (params.ownerStep ?? params.owner_step) as StewardOwnerStep | null | undefined,
          requireApproval: typeof rawRequireApproval === 'boolean' ? rawRequireApproval : undefined,
          targetKind: rawTargetKind === 'workbench_thread' || rawTargetKind === 'local_session' ? rawTargetKind : undefined,
          targetId: typeof rawTargetId === 'string' ? rawTargetId : undefined,
          expectedLastTurnId: rawExpected === undefined ? undefined : rawExpected === null ? null : String(rawExpected),
          queue: params.queue === true,
          returnRoute: effectiveReturnRoute,
          clientRequestId: typeof rawClientRequestId === 'string' ? rawClientRequestId : undefined,
        }, mainBinding?.permission);
      } else if (method === 'steward_agent_send') {
        const targetThreadId = String(params.threadId ?? params.thread_id ?? '');
        if (caller.role === 'main_conversation') {
          const binding = mainBinding!;
          const scoped = service.dispatch.scopeThreadIds({ goalId: binding.goalId, parentThreadId: caller.threadId });
          if (!scoped.has(targetThreadId) || targetThreadId === caller.threadId) {
            throw new HttpError(403, 'unauthorized_target_thread');
          }
          const targetWs = service.threadWorkspace(targetThreadId);
          if (!targetWs || !isWithinWorkdirs(targetWs, [binding.workspace])) {
            throw new HttpError(403, 'cwd_outside_goal_workspace');
          }
          service.assertChildPermission(binding, targetThreadId);
        }
        const rawExpected = params.expectedLastTurnId !== undefined ? params.expectedLastTurnId : params.expected_last_turn_id;
        result = await service.dispatch.agentSend({
          threadId: targetThreadId,
          message: String(params.message ?? params.text ?? ''),
          expectedLastTurnId: rawExpected === undefined ? undefined : rawExpected === null ? null : String(rawExpected),
          queue: params.queue === true,
        });
      } else if (method === 'steward_agent_interrupt') {
        const targetThreadId = String(params.threadId ?? params.thread_id ?? '');
        if (caller.role === 'main_conversation') {
          const binding = mainBinding!;
          const scoped = service.dispatch.scopeThreadIds({ goalId: binding.goalId, parentThreadId: caller.threadId });
          if (!scoped.has(targetThreadId) || targetThreadId === caller.threadId) {
            throw new HttpError(403, 'unauthorized_target_thread');
          }
        }
        result = await service.dispatch.agentInterrupt(targetThreadId);
      } else if (method === 'steward_task_list') {
        const rawStatus = params.status;
        result = {
          tasks: service.dispatch.listTasks({
            status: typeof rawStatus === 'string' && rawStatus ? (rawStatus as StewardTaskStatus) : null,
            planId: typeof (params.planId ?? params.plan_id) === 'string' ? String(params.planId ?? params.plan_id) : null,
            ...(caller.role === 'main_conversation'
              ? { goalId: mainBinding!.goalId, parentThreadId: caller.threadId }
              : {
                  goalId: typeof (params.goalId ?? params.goal_id) === 'string' ? String(params.goalId ?? params.goal_id) : null,
                  parentThreadId:
                    typeof (params.parentThreadId ?? params.parent_thread_id) === 'string'
                      ? String(params.parentThreadId ?? params.parent_thread_id)
                      : null,
                }),
            limit: typeof params.limit === 'number' ? params.limit : undefined,
          }),
        };
      } else if (method === 'steward_plan_approve') {
        result = await service.dispatch.approvePlan(String(params.id ?? params.planId ?? params.plan_id ?? params.taskId ?? params.task_id ?? ''));
      } else if (method === 'steward_plan_reject') {
        result = service.dispatch.rejectPlan(
          String(params.id ?? params.planId ?? params.plan_id ?? params.taskId ?? params.task_id ?? ''),
          typeof params.reason === 'string' ? params.reason : undefined,
        );
      } else if (method === 'steward_concern_create') {
        result = service.inbox.createConcern({
          title: String(params.title ?? ''),
          conditionSummary: typeof (params.conditionSummary ?? params.condition_summary) === 'string'
            ? String(params.conditionSummary ?? params.condition_summary)
            : undefined,
          targetThreadId: typeof (params.targetThreadId ?? params.target_thread_id) === 'string'
            ? String(params.targetThreadId ?? params.target_thread_id)
            : null,
          originLaneKey: typeof (params.originLaneKey ?? params.origin_lane_key) === 'string'
            ? String(params.originLaneKey ?? params.origin_lane_key)
            : undefined,
        });
      } else if (method === 'steward_concern_report') {
        result = service.inbox.reportConcern({
          id: String(params.id ?? params.concernId ?? params.concern_id ?? ''),
          summary: String(params.summary ?? params.reportText ?? params.report_text ?? ''),
          evidence: typeof params.evidence === 'string' ? params.evidence : null,
        });
      } else if (method === 'steward_concern_list') {
        result = {
          concerns: service.inbox.listConcerns({
            status: typeof params.status === 'string' && params.status ? (params.status as StewardConcernStatus) : null,
            limit: typeof params.limit === 'number' ? params.limit : undefined,
          }),
        };
      } else if (method === 'steward_followup_schedule') {
        const rawAfter = params.afterMinutes ?? params.after_minutes;
        const rawEvery = params.everyMinutes ?? params.every_minutes;
        result = service.inbox.scheduleFollowup({
          prompt: String(params.prompt ?? ''),
          afterMinutes: typeof rawAfter === 'number' ? rawAfter : undefined,
          dueAt: typeof (params.dueAt ?? params.due_at) === 'string' ? String(params.dueAt ?? params.due_at) : undefined,
          everyMinutes: typeof rawEvery === 'number' ? rawEvery : null,
          threadId: typeof (params.threadId ?? params.thread_id) === 'string' ? String(params.threadId ?? params.thread_id) : null,
        });
      } else if (method === 'steward_followup_list') {
        result = {
          followups: service.inbox.listFollowups({
            status: typeof params.status === 'string' && params.status ? (params.status as StewardFollowupStatus) : null,
            limit: typeof params.limit === 'number' ? params.limit : undefined,
          }),
        };
      } else if (method === 'steward_followup_cancel') {
        result = service.inbox.cancelFollowup(String(params.id ?? params.followupId ?? params.followup_id ?? ''));
      } else if (method === 'steward_surface') {
        result = await service.inbox.surface(
          caller.role === 'main_conversation'
            ? { goalId: caller.goalId, parentThreadId: caller.threadId }
            : {
                goalId: typeof (params.goalId ?? params.goal_id) === 'string' ? String(params.goalId ?? params.goal_id) : null,
                parentThreadId:
                  typeof (params.parentThreadId ?? params.parent_thread_id) === 'string'
                    ? String(params.parentThreadId ?? params.parent_thread_id)
                    : null,
              },
        );
      } else if (method === 'steward_session_retrieve') {
        result = service.retrieveSession(caller, params);
      } else if (method === 'steward_task_promote_goal') {
        const rawMode = params.mode ?? 'attach';
        if (rawMode !== 'attach') {
          throw new HttpError(
            403,
            'unix_socket_promote_attach_only: creating a new Goal requires human preview confirmation via Workbench HTTP/Core actions',
          );
        }
        const rawGoalId = params.goalId ?? params.goal_id;
        const rawPermission = params.permission;
        if (rawPermission != null && !isLoopxPermission(rawPermission)) throw new HttpError(400, 'invalid Goal permission');
        result = await service.dispatch.promoteTaskToGoal(
          String(params.taskId ?? params.task_id ?? params.id ?? ''),
          {
            mode: 'attach',
            goalId: typeof rawGoalId === 'string' ? rawGoalId : undefined,
            permission: isLoopxPermission(rawPermission) ? rawPermission : undefined,
            cwd: typeof params.cwd === 'string' ? params.cwd : undefined,
            agent: typeof params.agent === 'string' ? params.agent : undefined,
          },
        );
      } else if (method === 'steward_supervision_status') {
        result = service.supervision.status();
      } else if (method === 'steward_supervision_tick') {
        result = await service.supervision.tick();
      } else if (method === 'steward_supervision_grant') {
        result = service.supervision.grantTaskSupervision(
          String(params.taskId ?? params.task_id ?? params.id ?? ''),
          {
            actions: Array.isArray(params.actions) ? params.actions : undefined,
            scopeCwd: typeof (params.scopeCwd ?? params.scope_cwd) === 'string'
              ? String(params.scopeCwd ?? params.scope_cwd)
              : undefined,
          },
        );
      } else if (method === 'steward_supervision_revoke') {
        result = service.supervision.revokeTaskSupervision(
          String(params.taskId ?? params.task_id ?? params.id ?? ''),
          typeof params.reason === 'string' ? params.reason : undefined,
        );
      } else if (method === 'steward_task_review') {
        const rawVerdict = params.verdict;
        const verdict = rawVerdict === 'accepted' || rawVerdict === 'rework' ? rawVerdict : undefined;
        result = await service.supervision.reviewTask(
          String(params.taskId ?? params.task_id ?? params.id ?? ''),
          {
            verdict,
            summary: typeof params.summary === 'string' ? params.summary : undefined,
            findings: Array.isArray(params.findings) ? (params.findings as StewardReviewFinding[]) : undefined,
            forceEscalate: (params.forceEscalate ?? params.force_escalate) === true,
            recordMemory: (params.recordMemory ?? params.record_memory) !== false,
          },
        );
      } else if (method === 'steward_task_reviews_list') {
        result = {
          reviews: service.supervision.listTaskReviews(
            typeof (params.taskId ?? params.task_id) === 'string' ? String(params.taskId ?? params.task_id) : null,
            typeof params.limit === 'number' ? params.limit : undefined,
          ),
        };
      } else if (method === 'steward_memory_record') {
        const rawKind = String(params.kind ?? 'outcome');
        if (rawKind !== 'outcome' && rawKind !== 'decision' && rawKind !== 'pitfall') {
          throw new HttpError(400, `invalid_memory_kind:${rawKind}`);
        }
        const rawVerification = String(params.verification ?? 'steward_accepted');
        const verification: StewardMemoryVerification =
          rawVerification === 'agent_reported' ? 'agent_reported' : 'steward_accepted';
        const projectRoot = String(params.projectRoot ?? params.project_root ?? params.cwd ?? '').trim();
        if (!projectRoot) throw new HttpError(400, 'memory_project_root_required');
        result = service.supervision.memory.record({
          projectRoot,
          taskId: typeof (params.taskId ?? params.task_id) === 'string' ? String(params.taskId ?? params.task_id) : null,
          threadId: typeof (params.threadId ?? params.thread_id) === 'string' ? String(params.threadId ?? params.thread_id) : null,
          turnId: typeof (params.turnId ?? params.turn_id) === 'string' ? String(params.turnId ?? params.turn_id) : null,
          kind: rawKind as StewardProjectMemoryKind,
          summary: String(params.summary ?? ''),
          detail: typeof params.detail === 'string' ? params.detail : null,
          artifacts: Array.isArray(params.artifacts) ? (params.artifacts as WorkerCloseoutArtifact[]) : undefined,
          verification,
        });
      } else if (method === 'steward_memory_list') {
        const rawKind = params.kind;
        const kind =
          rawKind === 'outcome' || rawKind === 'decision' || rawKind === 'pitfall' ? rawKind : null;
        result = {
          entries: service.supervision.memory.list({
            projectRoot:
              typeof (params.projectRoot ?? params.project_root ?? params.cwd) === 'string'
                ? String(params.projectRoot ?? params.project_root ?? params.cwd)
                : null,
            kind,
            limit: typeof params.limit === 'number' ? params.limit : undefined,
          }),
        };
      } else if (method === 'steward_budget_inspect') {
        const threadId = typeof (params.threadId ?? params.thread_id) === 'string'
          ? String(params.threadId ?? params.thread_id).trim()
          : '';
        const taskId = typeof (params.taskId ?? params.task_id) === 'string'
          ? String(params.taskId ?? params.task_id).trim()
          : '';
        const planId = typeof (params.planId ?? params.plan_id) === 'string'
          ? String(params.planId ?? params.plan_id).trim()
          : '';
        const provided = [threadId, taskId, planId].filter(Boolean);
        if (provided.length !== 1) {
          throw new HttpError(400, 'specify exactly one of threadId, taskId, or planId');
        }
        if (planId) {
          const plan = service.budget.inspectPlan(planId);
          if (!plan) throw new HttpError(404, `plan not found: ${planId}`);
          result = plan;
        } else if (taskId) {
          const task = service.budget.inspectTask(taskId);
          if (!task) throw new HttpError(404, `task not found: ${taskId}`);
          result = task;
        } else {
          if (!service.budget.hasThread(threadId)) throw new HttpError(404, `thread not found: ${threadId}`);
          result = service.budget.inspectThread(threadId);
        }
      } else {
        throw new HttpError(400, `unsupported_steward_method:${method}`);
      }

      res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' }).end(JSON.stringify({ ok: true, result }));
    } catch (err) {
      const status = err instanceof HttpError ? err.status : 400;
      const error = err instanceof Error ? err.message : 'bad_request';
      res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' }).end(JSON.stringify({ ok: false, error }));
    }
  });
}
