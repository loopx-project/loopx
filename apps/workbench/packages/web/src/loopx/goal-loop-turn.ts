import { ApiError, type Api, type StewardTaskRecord, type UserQuestion } from '../api';
import type { GoalPermission } from './launch';
import { t } from '../i18n';
import { originalConversations, type OriginalConversation } from './original-conversations';

export type GoalExecutionMode = 'co_create' | 'autonomous';
export type GoalLeaseOwner = 'workbench' | 'core_turn' | 'draining' | 'none';
export type GoalInlineTurnSource = 'auto_turn' | 'co_create';
export type GoalInlineTurnStatus = 'running' | 'verified' | 'needs_user' | 'paused' | 'failed' | 'queued' | 'cancelled' | 'idle' | 'user_intervened';

export interface GoalActiveTaskSummary {
  taskId: string;
  title: string;
  agent?: string;
  status: string;
  threadId?: string | null;
}

export interface GoalExecutionModeState {
  goalId: string;
  permission?: GoalPermission;
  availablePermissions?: GoalPermission[];
  permissionEditable?: boolean;
  mode: GoalExecutionMode;
  leaseOwner: GoalLeaseOwner;
  drainingTargetMode: GoalExecutionMode | null;
  activeCoCreateTasks: GoalActiveTaskSummary[];
  activeAutoTurnId: string | null;
  activeAutoPhase: string | null;
  coreExecutor: string | null;
  canSwitchToAutonomous: boolean;
  handoffRequired: boolean;
  updatedAt: string;
}

export interface GoalQuotaBudgetSnapshot {
  completedTodos: number;
  totalTodos: number;
  autoTurnCount: number;
  coCreateRoundCount: number;
  tokensUsed: number | null;
  tokenBudget: number | null;
  budgetRatio: number | null;
  stopConditions: string[];
  quotaAvailable: boolean;
}

export interface GoalInlineTurnArtifact {
  label: string;
  href?: string;
  kind?: 'pr' | 'file' | 'test' | 'screenshot' | 'link';
}

export type GoalGateReasonCode = 'owner_step_money' | 'owner_step_outward' | 'owner_step_irreversible'
  | 'permission_escalation' | 'workspace_boundary' | 'tool_approval' | 'plan_confirmation' | 'user_decision';

export interface GoalInlineTurnGate {
  reasonCode?: GoalGateReasonCode | null;
  reasonSummary?: string | null;
  gateId: string;
  prompt: string;
  supportedActions?: GateDecision[];
  questions?: UserQuestion[];
  approvalDeferred?: boolean;
  kind?: string;
}

export interface GoalInlineTurnItem {
  id: string;
  turnNumber: number;
  source: GoalInlineTurnSource;
  title: string;
  status: GoalInlineTurnStatus;
  phase?: string | null;
  startedAt: string;
  updatedAt: string;
  elapsedMs: number | null;
  tokensUsed: number | null;
  executorLabel?: string | null;
  objective?: string | null;
  rationale?: string | null;
  evidenceSummary?: string | null;
  artifacts?: GoalInlineTurnArtifact[];
  verifyNodeLabel?: string | null;
  gate?: GoalInlineTurnGate | null;
  threadId?: string | null;
  runId?: string | null;
}

export interface GoalInlineTurnsResponse {
  ok: true;
  goalId: string;
  execution: GoalExecutionModeState;
  budget: GoalQuotaBudgetSnapshot;
  turns: GoalInlineTurnItem[];
}

export type GateDecision = 'approve' | 'defer' | 'reject' | 'answer' | 'cancel';
export type GateOutcome = 'approved' | 'deferred' | 'rejected' | 'answered' | 'cancelled' | 'applied';
export interface HandoffReceipt {
  interruptedTaskIds?: string[];
  cancelledTaskIds?: string[];
  failedTaskIds?: string[];
  outcome?: 'continuation_stopped' | 'interrupted' | 'turn_finished';
}
export interface GoalModeRequest {
  mode: GoalExecutionMode;
  strategy?: 'check' | 'drain' | 'interrupt_and_cancel' | 'interrupt';
  turnId?: string;
  taskIds?: string[];
  executor?: string;
  continueGoal?: boolean;
}

// A legacy completion has no verification receipt. Never promote it to "verified".
export type DisplayTurn = Omit<GoalInlineTurnItem, 'status'> & { status: GoalInlineTurnStatus | 'completed' };
type Snapshot = {
  execution: GoalExecutionModeState | null;
  budget: Partial<GoalQuotaBudgetSnapshot>;
  turns: DisplayTurn[];
};

function legacySnapshot(detail: Awaited<ReturnType<Api['getGoalDetail']>> | null,
  tasks: StewardTaskRecord[], sessions: OriginalConversation[]): Snapshot {
  const turns: DisplayTurn[] = [];
  for (const task of tasks) {
    if (task.status === 'awaiting_approval') continue;
    const start = task.startedAt && Date.parse(task.startedAt);
    const end = task.settledAt && Date.parse(task.settledAt);
    turns.push({
      id: task.id, source: 'co_create', turnNumber: 0, title: task.title,
      status: task.status === 'queued_workspace' ? 'queued' : task.status,
      startedAt: task.startedAt || task.createdAt, updatedAt: task.updatedAt,
      elapsedMs: typeof end === 'number' && typeof start === 'number' && end >= start ? end - start : null,
      tokensUsed: null, threadId: task.threadId, executorLabel: task.agent, objective: task.objective,
      evidenceSummary: task.resultSummary || task.errorMessage, verifyNodeLabel: task.doneWhen?.join('\n'),
    });
  }
  for (const session of sessions) {
    if (!session.activeTurnId) continue;
    turns.push({
      id: session.activeTurnId, source: 'auto_turn', turnNumber: 0, title: session.agentId, status: 'running',
      startedAt: session.updatedAt ?? '', updatedAt: session.updatedAt ?? '',
      elapsedMs: null, tokensUsed: null, executorLabel: session.executorId,
    });
  }
  turns.sort((a, b) => a.startedAt.localeCompare(b.startedAt));
  return { execution: null, turns, budget: detail ? {
    completedTodos: detail.agentTodos.done + detail.userTodos.done,
    totalTodos: detail.agentTodos.total + detail.userTodos.total,
  } : {} };
}

function isExecution(value: unknown, goalId: string): value is GoalExecutionModeState {
  const state = value as GoalExecutionModeState | null;
  return state?.goalId === goalId && (state.mode === 'co_create' || state.mode === 'autonomous')
    && Array.isArray(state.activeCoCreateTasks);
}

export function isDraining(state: GoalExecutionModeState) {
  return state.leaseOwner === 'draining' || Boolean(state.drainingTargetMode);
}

export function tokenPercent(budget: Partial<GoalQuotaBudgetSnapshot>) {
  const { tokensUsed, tokenBudget } = budget;
  if (tokensUsed == null || !Number.isFinite(tokensUsed) || tokensUsed < 0 || !tokenBudget || tokenBudget <= 0) return null;
  return Math.round(tokensUsed / tokenBudget * 1000) / 10;
}

interface TurnState {
  snapshot?: Snapshot;
  handoff?: GoalModeRequest;
  pending?: 'mode' | 'run' | 'permission' | GateDecision;
  permissionUnavailable?: boolean;
  gateId?: string;
  error?: string;
  readFailed?: boolean;
  receipt?: { gateId: string; outcome: GateOutcome };
  handoffReceipt?: HandoffReceipt;
}

// One feed for the conversation and its Goal reader. Switching host or Goal replaces the
// entire owner, so neither late reads nor an in-flight write can update the new scope.
export function goalTurnFeed(api: Api, goalId: string, token?: string) {
  let state: TurnState = {};
  const listeners = new Set<() => void>();
  let read: AbortController | undefined;
  let agents: string[] = [];
  const update = (patch: Partial<TurnState>) => {
    state = { ...state, ...patch };
    listeners.forEach(notify => notify());
  };
  const accept = (snapshot: Snapshot) => {
    const execution = snapshot.execution;
    const keep = execution && !isDraining(execution) && (state.handoff?.mode === 'co_create'
      ? execution.mode === 'autonomous' && execution.activeAutoTurnId === state.handoff.turnId
      : execution.mode === 'co_create' && execution.handoffRequired);
    const handoff = keep ? state.handoff : undefined;
    update({ snapshot, readFailed: false, handoff });
  };
  const refresh = async () => {
    read?.abort();
    read = new AbortController();
    const { signal } = read;
    try {
      const result = await api.goalInlineTurns(goalId, signal);
      if (signal.aborted) return;
      if (!result?.ok || result.goalId !== goalId || !isExecution(result.execution, goalId)
        || !result.budget || !Array.isArray(result.turns)) throw new Error();
      const previous = state.snapshot?.execution;
      const newer = previous && Date.parse(previous.updatedAt) > Date.parse(result.execution.updatedAt);
      // Older daemons expose the stored cancellation only in phase.
      const turns = result.turns.map(item => item.status === 'paused' && item.phase === 'cancelled'
        ? { ...item, status: 'cancelled' as const } : item);
      accept({ ...result, turns, execution: newer ? previous : result.execution });
    } catch (cause) {
      if (signal.aborted) return;
      if (!(cause instanceof ApiError && cause.status === 404)) {
        update({ readFailed: true });
        return;
      }
      const [detail, tasks, sessions] = await Promise.all([
        api.getGoalDetail(goalId, signal).catch(() => null),
        api.stewardTasks({ goalId }, signal).then(res => Array.isArray(res.tasks) ? res.tasks : []).catch(() => []),
        Promise.all(agents.map(agent => originalConversations(goalId, agent, token, signal, api.host).catch(() => []))),
      ]);
      if (!signal.aborted) {
        const scoped = tasks.filter(task => task?.returnRoute?.goalId === goalId && task.createdAt);
        accept(legacySnapshot(detail, scoped, sessions.flat()));
      }
    }
  };
  const applyExecution = (execution: unknown) => {
    if (!isExecution(execution, goalId)) throw new Error();
    const previous = state.snapshot?.execution;
    if (previous && Date.parse(previous.updatedAt) > Date.parse(execution.updatedAt)) return;
    if (state.snapshot) accept({ ...state.snapshot, execution });
  };
  const write = async (pending: NonNullable<TurnState['pending']>, action: () => Promise<void>, gateId?: string) => {
    if (state.pending || !state.snapshot?.execution || state.readFailed || (state.handoff && pending !== 'mode')) return;
    read?.abort();
    update({ pending, gateId, error: undefined, receipt: undefined, handoffReceipt: undefined });
    try {
      await action();
      if (listeners.size && !state.handoff) await refresh();
    } catch (cause) {
      const status = cause instanceof ApiError ? cause.status : undefined;
      if (pending === 'mode' && status === 409) {
        update({ handoff: undefined, error: t('turns.actionFailed') });
        await refresh();
      } else if (pending === 'permission' && status === 404) {
        update({ permissionUnavailable: true });
      } else if (pending === 'permission') {
        const code = cause instanceof ApiError && cause.details?.code;
        const error = code === 'full_access_unavailable' ? t('loopx.goal.perm.full_access.unavailable')
          : code === 'read_only_unavailable' ? t('loopx.goal.perm.read_only.unavailable')
          : t(status === 400 || status === 409 ? 'turns.permissionDenied' : 'loopx.goal.permissionUnconfirmed');
        update({ error });
      } else update({ error: t('turns.actionFailed') });
    } finally {
      update({ pending: undefined, gateId: undefined });
    }
  };
  return {
    api, goalId,
    subscribe(notify: () => void) {
      listeners.add(notify);
      return () => { listeners.delete(notify); if (!listeners.size) read?.abort(); };
    },
    getSnapshot: () => state,
    load(ids: string[]) {
      agents = ids;
      return refresh();
    },
    refresh,
    event(type: string, data: { goalId?: string; execution?: unknown }) {
      if (data?.goalId !== goalId) return;
      if (type === 'goal_execution_mode.changed' && isExecution(data.execution, goalId)) applyExecution(data.execution);
      if (type === 'goal_execution_mode.changed' || type === 'goal_inline_turns.updated') void refresh();
    },
    clearReceipt: () => update({ receipt: undefined }),
    cancel: () => update({ handoff: undefined, error: undefined }),
    setPermission: async (permission: GoalPermission) => {
      const current = state.snapshot?.execution;
      if (!current?.permissionEditable || state.permissionUnavailable || !current.permission
        || current.permission === permission || !current.availablePermissions?.includes(permission)) return;
      await write('permission', async () => {
        const result = await api.setGoalPermission(goalId, permission);
        if (!result.ok || result.goalId !== goalId || result.permission !== permission
          || result.execution.permission !== permission) throw new Error();
        applyExecution(result.execution);
      });
    },
    switchMode: (request: GoalModeRequest) => write('mode', async () => {
      const active = state.snapshot?.execution?.activeAutoTurnId;
      if (request.mode === 'co_create' && active && !request.strategy) {
        update({ handoff: { ...request, turnId: active } });
        return;
      }
      try {
        const response = await api.setGoalExecutionMode(goalId, request);
        if (!response.ok) throw new Error();
        applyExecution(response.execution);
        update({ handoff: undefined, handoffReceipt: response });
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 409) throw error;
        if (error.details.code === 'handoff_incomplete') {
          applyExecution(error.details.execution);
          update({ handoff: undefined, handoffReceipt: error.details, error: t('turns.incomplete') });
          return;
        }
        if (request.mode !== 'autonomous' || error.details.code !== 'handoff_required') throw error;
        applyExecution(error.details.execution);
        update({ handoff: { mode: 'autonomous', executor: request.executor } });
      }
    }),
    run: (executor?: string) => write('run', async () => {
      const result = await api.runGoalTurnOnce(goalId, executor);
      if (!result.ok) throw new Error();
      applyExecution(result.execution);
    }),
    resolve: async (gateId: string, decision: GateDecision, answers?: Record<string, string[]>) => {
      const gate = state.snapshot?.turns.find(t => t.gate?.gateId === gateId)?.gate;
      if (!gate || state.receipt?.gateId === gateId || (gate.supportedActions && !gate.supportedActions.includes(decision))) return;
      return write(decision, async () => {
        const result = await api.resolveGoalGate(goalId, gateId, decision, answers);
        if (!result.ok || result.gateId !== gateId || result.decision !== decision) throw new Error();
        const outcome = result.outcome ?? (!gate.supportedActions &&
          (decision === 'approve' ? 'approved' : decision === 'defer' && gate.kind === 'task' ? 'deferred' : undefined));
        if (!outcome || !['approved', 'deferred', 'rejected', 'answered', 'cancelled', 'applied'].includes(outcome)) throw new Error();
        update({ receipt: { gateId, outcome } });
      }, gateId);
    },
  };
}

export type GoalTurnFeed = ReturnType<typeof goalTurnFeed>;
