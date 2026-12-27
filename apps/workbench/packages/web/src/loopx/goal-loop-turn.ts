import { ApiError, type Api, type StewardTaskRecord, type UserQuestion } from '../api';
import type { GoalPermission } from './launch';
import { t } from '../i18n';
import { originalConversations, type OriginalConversation } from './original-conversations';

export type GoalInlineTurnSource = 'auto_turn' | 'co_create';
export type GoalInlineTurnStatus = 'running' | 'completed' | 'verified' | 'repair_required' | 'replan_required' | 'needs_user' | 'paused' | 'failed' | 'queued' | 'cancelled' | 'idle' | 'user_intervened';

interface GoalPermissions {
  threadId?: string;
  goalInstanceId?: string | null;
  permission: GoalPermission;
  availablePermissions: GoalPermission[];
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
  progressRecovered?: true;
  progressRecoveryPhase?: 'durable_writeback' | 'quota_spend' | 'scheduler_apply';
  artifacts?: GoalInlineTurnArtifact[];
  verifyNodeLabel?: string | null;
  gate?: GoalInlineTurnGate | null;
  threadId?: string | null;
  parentThreadId?: string | null;
  runId?: string | null;
}

export interface GoalInlineTurnsCoverage {
  scope: 'goal' | 'conversation';
  bounded: boolean;
  sessionsInspected: number;
  sessionsTotal: number;
  turnsReturned: number;
  truncated: boolean;
  autoCountExact?: boolean;
  turnNumbersExact?: boolean;
}

export interface GoalInlineTurnsResponse {
  ok: true;
  goalId: string;
  parentThreadId?: string | null;
  permissions?: GoalPermissions;
  budget: GoalQuotaBudgetSnapshot;
  turns: GoalInlineTurnItem[];
  coverage?: GoalInlineTurnsCoverage;
}

export type GateDecision = 'approve' | 'defer' | 'reject' | 'answer' | 'cancel';
export type GateOutcome = 'approved' | 'deferred' | 'rejected' | 'answered' | 'cancelled' | 'applied';
// A legacy completion has no verification receipt. Never promote it to "verified".
export type DisplayTurn = Omit<GoalInlineTurnItem, 'status'> & { status: GoalInlineTurnStatus | 'completed' };
type Snapshot = {
  permissions?: GoalPermissions;
  legacy?: boolean;
  budget: Partial<GoalQuotaBudgetSnapshot>;
  turns: DisplayTurn[];
  coverage?: GoalInlineTurnsCoverage;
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
      status: task.status === 'queued_workspace' ? 'queued'
        : task.status === 'dispatch_unconfirmed' ? 'paused' : task.status,
      phase: task.status,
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
  return { legacy: true, turns, budget: detail ? {
    completedTodos: detail.agentTodos.done + detail.userTodos.done,
    totalTodos: detail.agentTodos.total + detail.userTodos.total,
  } : {} };
}

interface TurnState {
  snapshot?: Snapshot;
  pending?: 'permission' | GateDecision;
  permissionUnavailable?: boolean;
  gateId?: string;
  error?: string;
  readFailed?: boolean;
  receipt?: { gateId: string; outcome: GateOutcome };
}

// One feed for the conversation and its Goal reader. Switching host or Goal replaces the
// entire owner, so neither late reads nor an in-flight write can update the new scope.
export function goalTurnFeed(api: Api, goalId: string, token?: string, parentThreadId?: string | null) {
  let state: TurnState = {};
  const listeners = new Set<() => void>();
  let read: AbortController | undefined;
  let agents: string[] = [];
  const update = (patch: Partial<TurnState>) => {
    state = { ...state, ...patch };
    listeners.forEach(notify => notify());
  };
  const accept = (snapshot: Snapshot) => {
    update({ snapshot, readFailed: false });
  };
  const refresh = async () => {
    read?.abort();
    read = new AbortController();
    const { signal } = read;
    try {
      const result = await api.goalInlineTurns(goalId, { parentThreadId, signal });
      if (signal.aborted) return;
      if (!result?.ok || result.goalId !== goalId
        || (parentThreadId && result.parentThreadId !== parentThreadId)
        || !result.budget || !Array.isArray(result.turns)) throw new Error();
      // Older daemons expose the stored cancellation only in phase.
      const turns = result.turns.filter(item => !parentThreadId || item.source !== 'co_create'
        || item.parentThreadId === parentThreadId).map(item => item.status === 'paused' && item.phase === 'cancelled'
        ? { ...item, status: 'cancelled' as const } : item);
      const permissions = parentThreadId && result.permissions?.threadId !== parentThreadId ? undefined : result.permissions;
      accept({ ...result, permissions, turns });
    } catch (cause) {
      if (signal.aborted) return;
      if (!(cause instanceof ApiError && cause.status === 404)) {
        update({ readFailed: true });
        return;
      }
      const [detail, tasks, sessions] = await Promise.all([
        api.getGoalDetail(goalId, signal).catch(() => null),
        api.stewardTasks({ goalId, ...(parentThreadId ? { parentThreadId } : {}) }, signal)
          .then(res => Array.isArray(res.tasks) ? res.tasks : []).catch(() => []),
        parentThreadId ? [] : Promise.all(agents.map(agent => originalConversations(goalId, agent, token, signal, api.host).catch(() => []))),
      ]);
      if (!signal.aborted) {
        const scoped = tasks.filter(task => task?.returnRoute?.goalId === goalId && task.createdAt
          && (!parentThreadId || (task.returnRoute?.parentThreadId
            ?? (task.returnRoute?.channel === 'main_conversation' ? task.returnRoute.originId : null)) === parentThreadId));
        accept(legacySnapshot(detail, scoped, sessions.flat()));
      }
    }
  };
  const write = async (pending: NonNullable<TurnState['pending']>, action: () => Promise<void>, gateId?: string) => {
    if (state.pending || !state.snapshot || state.snapshot.legacy || state.readFailed) return;
    read?.abort();
    update({ pending, gateId, error: undefined, receipt: undefined });
    try {
      await action();
      if (listeners.size) await refresh();
    } catch (cause) {
      const status = cause instanceof ApiError ? cause.status : undefined;
      if (pending === 'permission' && status === 404) {
        update({ permissionUnavailable: true });
      } else if (pending === 'permission') {
        const code = cause instanceof ApiError && cause.details?.code;
        const error = code === 'full_access_unavailable' ? t('loopx.goal.perm.full_access.unavailable')
          : code === 'read_only_unavailable' ? t('loopx.goal.perm.read_only.unavailable')
          : code === 'goal_permission_changed' ? t('loopx.goal.permissionUnconfirmed')
          : t(status === 400 || status === 409 ? 'turns.permissionDenied' : 'loopx.goal.permissionUnconfirmed');
        if (code === 'goal_permission_changed') {
          await refresh();
          update({ error });
          return;
        }
        update({ error });
      } else update({ error: t('turns.actionFailed') });
    } finally {
      update({ pending: undefined, gateId: undefined });
    }
  };
  return {
    api, goalId, parentThreadId: parentThreadId ?? null,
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
    event(type: string, data: { goalId?: string }) {
      if (data?.goalId === goalId && type === 'goal_inline_turns.updated') void refresh();
    },
    clearReceipt: () => update({ receipt: undefined }),
    setPermission: async (permission: GoalPermission) => {
      const current = state.snapshot?.permissions;
      if (!current || state.permissionUnavailable || !current.permission
        || current.permission === permission || !current.availablePermissions?.includes(permission)) return;
      const targetThreadId = current.threadId;
      if (!targetThreadId) {
        update({ error: t('loopx.goal.permissionUnconfirmed') });
        return;
      }
      await write('permission', async () => {
        const result = await api.setGoalPermission(goalId, {
          permission, threadId: targetThreadId, expectedPermission: current.permission,
          goalInstanceId: current.goalInstanceId ?? null,
        });
        if (!result.ok || result.goalId !== goalId || result.threadId !== targetThreadId
          || (result.goalInstanceId ?? null) !== (current.goalInstanceId ?? null) || result.permission !== permission) throw new Error();
        if (state.snapshot) accept({ ...state.snapshot, permissions: { ...current, permission } });
      });
    },
    resolve: async (gateId: string, decision: GateDecision, answers?: Record<string, string[]>) => {
      const item = state.snapshot?.turns.find(t => t.gate?.gateId === gateId);
      const gate = item?.gate;
      if (!gate || state.receipt?.gateId === gateId || (gate.supportedActions && !gate.supportedActions.includes(decision))) return;
      return write(decision, async () => {
        const result = await api.resolveGoalGate(goalId, gateId, decision, answers, parentThreadId ?? item?.parentThreadId);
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
