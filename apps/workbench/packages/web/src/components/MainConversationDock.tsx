import { useCallback, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  ApiError,
  type AgentInfo,
  type Api,
  type StewardInlineCard,
  type StewardTaskPermissionMode,
  type Thread,
} from '../api';
import { t } from '../i18n';
import type { CoreActionProposal } from '../loopx/actions';
import { goalOf } from '../loopx/launch';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import {
  cleanCardDisplayText,
  cleanReadableSummary,
  filterMainDockApprovalCards,
  formatScopeFolderTail,
  recordLoopTaskSeen,
  useLoopMatterState,
  type ClassifiedLoopTask,
  type LoopMatterState,
  type LoopSupervisionOutcome,
} from '../loopx/supervision';
import { GoalTasks } from './GoalTasks';
import { taskPermissionLabel, taskWorkspaceName } from './LoopInlineTaskCards';
import {
  CoreActionProposalCard,
  EscalationApprovalCard,
  EscalationReceiptBar,
  formatEscalationPermissionMode,
  type EscalationApprovalCardData,
  type EscalationResolvedReceipt,
} from './StewardInlineCards';
import { AgentMark, IconCheck, IconChevron, IconClose, IconPlus, IconShield } from './icons';
import { resetPatrolSummaryScroll } from './TimelineLoopCards';

export { filterMainDockApprovalCards };

export type MainDockTab = 'approvals' | 'dispatch' | 'done' | 'todos';
export type MainDockInlinePanel = 'approvals' | 'in_progress' | 'unseen_done' | 'done' | null;

export interface MainConversationDockProps {
  dispatchBlocked?: boolean;
  api: Api;
  token: string | undefined;
  thread: Thread;
  goalId: string;
  agents: AgentInfo[];
  threads: Thread[];
  goal: LoopxGoal | undefined;
  attention: LoopxAttention | undefined;
  refreshTick: number;
  sharedState?: LoopMatterState;
  openTab?: MainDockTab | null;
  onOpenTabChange?: (tab: MainDockTab | null) => void;
  /** When true, renders the compact dual-pill supervision dock (multi-option list, quick detail card, in-progress supervision panel) above the composer. */
  inlineDecision?: boolean;
  /** Called whenever the active inline panel changes so the conversation stream can avoid duplicating visible task cards. */
  onActivePanelChange?: (panel: MainDockInlinePanel) => void;
  /** Plan IDs already rendered inline in the timeline via `TimelinePlanCard`, excluded from bottom approval rows to prevent duplicate cards. */
  inlineGateIds?: readonly string[];
  inlinePlanIds?: ReadonlySet<string> | readonly string[];
  /** Focuses/scrolls to an inline `TimelinePlanCard` when the user clicks the bottom "Needs you" summary capsule and all pending items are inline plans. */
  onFocusInlinePlan?: (planId: string) => void;
  /** Opens the Dispatch Preset Selector dialog for manual task dispatch. */
  onOpenDispatchDialog?: () => void;
  onOpenOverview?: () => void;
  onOpenGeneralSettings?: () => void;
  onOpenThread: (threadId: string) => void;
  onFocusCurrentThread?: (turnId?: string | null) => void;
  onOpenGoal?: (goalId: string) => void;
  onChanged: () => void;
}

interface ScopedDispatchState {
  formOpen: boolean;
  text: string;
  agent: string | null;
  perm: StewardTaskPermissionMode;
  busy: boolean;
  error: string | null;
}

interface ScopedApprovalState {
  busyIds: string[];
  notice: string | null;
  error: string | null;
}

interface ScopedSupervisionPartialFailure {
  error: string | null;
  retrying: boolean;
  priorReceiptAt: string | null;
  priorStandingArmedAt: string | null;
}

function getAllSkippedSupervisionError(outcome: LoopSupervisionOutcome | null): string | null {
  if (
    !outcome ||
    outcome.mode !== 'supervise' ||
    outcome.eligibleTaskCount <= 0 ||
    outcome.activeGrantCount > 0 ||
    outcome.skippedTasks.length === 0
  ) {
    return null;
  }
  const uniqueReasons = Array.from(
    new Set(outcome.skippedTasks.map((item) => item.reason.trim()).filter(Boolean)),
  );
  return uniqueReasons.join('; ') || 'supervision_grant_failed';
}

const EMPTY_DISPATCH_STATE: ScopedDispatchState = {
  formOpen: false,
  text: '',
  agent: null,
  perm: 'auto_edit',
  busy: false,
  error: null,
};

const EMPTY_APPROVAL_STATE: ScopedApprovalState = {
  busyIds: [],
  notice: null,
  error: null,
};

function toCoreActionProposal(
  card: Extract<StewardInlineCard, { kind: 'core_action_proposal' }>,
): CoreActionProposal {
  return {
    proposalId: card.proposalId,
    actionKind: card.actionKind,
    summary: card.summary,
    status: card.status,
    goalId: card.goalId,
    context: card.goalId ? { goal_id: card.goalId } : {},
    parameters: card.parameters,
    evidence: card.evidence,
    availableTransitions: card.availableTransitions,
    permissionClassification: card.permissionClassification,
    riskLevel: card.riskLevel,
    requiresConfirmation: card.requiresConfirmation,
    stale: card.stale,
    staleDetail: null,
    gate: card.gate,
    error: card.error,
    regeneratedFrom: card.regeneratedFrom,
    createdAt: card.createdAt,
    updatedAt: card.updatedAt,
    appliedAt: null,
    rejectedAt: null,
    deferredAt: null,
    cancelledAt: null,
  };
}

function taskStatusLabel(item: ClassifiedLoopTask): string {
  return t(`mainConv.dock.status.${item.stateKey}`);
}

export function MainConversationDock({
  dispatchBlocked,
  api,
  token,
  thread,
  goalId,
  agents,
  threads,
  attention,
  refreshTick,
  sharedState,
  openTab: controlledOpenTab,
  onOpenTabChange,
  inlineDecision = false,
  onActivePanelChange,
  inlineGateIds,
  inlinePlanIds,
  onFocusInlinePlan,
  onOpenDispatchDialog,
  onOpenOverview,
  onOpenGeneralSettings,
  onOpenThread,
  onFocusCurrentThread,
  onOpenGoal,
  onChanged,
}: MainConversationDockProps) {
  const scopeKey = `${thread.id}:${goalId}`;
  const scopeRef = useRef(scopeKey);
  scopeRef.current = scopeKey;

  const fallbackState = useLoopMatterState({
    api: sharedState ? null : api,
    thread: sharedState ? null : thread,
    goalId: sharedState ? null : goalId,
    threads,
    refreshTick,
    onChanged,
  });
  const state = sharedState ?? fallbackState;
  const { approvalCards, classifiedTasks, reloadNow } = state;

  const [uncontrolledOpenTab, setUncontrolledOpenTab] = useState<MainDockTab | null>(null);
  const openTab = controlledOpenTab !== undefined ? controlledOpenTab : uncontrolledOpenTab;
  const openTabRef = useRef<MainDockTab | null>(openTab);
  openTabRef.current = openTab;
  const setOpenTab = useCallback(
    (next: MainDockTab | null | ((cur: MainDockTab | null) => MainDockTab | null)) => {
      const resolved = typeof next === 'function' ? next(openTabRef.current) : next;
      if (onOpenTabChange) onOpenTabChange(resolved);
      else setUncontrolledOpenTab(resolved);
    },
    [onOpenTabChange],
  );

  const [todoRefreshKey, setTodoRefreshKey] = useState(0);

  const visibleAgents = useMemo(
    () => agents.filter((a) => !a.hidden && a.available),
    [agents],
  );
  const fallbackAgents = useMemo(
    () => (visibleAgents.length ? visibleAgents : agents.filter((a) => !a.hidden)),
    [visibleAgents, agents],
  );
  const defaultAgentId = useMemo(() => {
    const other = fallbackAgents.find((a) => a.id !== thread.agent);
    return other?.id ?? fallbackAgents[0]?.id ?? thread.agent;
  }, [fallbackAgents, thread.agent]);

  // Scope dispatch and approval in-flight state, selections, errors, and notices strictly by (thread.id, goalId)
  // so switching loops mid-request never disables another loop's controls or leaks errors across loops.
  const [dispatchByScope, setDispatchByScope] = useState<Record<string, ScopedDispatchState>>({});
  const [approvalByScope, setApprovalByScope] = useState<Record<string, ScopedApprovalState>>({});
  const pendingRequestByScopeRef = useRef<Map<string, { key: string; id: string }>>(new Map());
  const tabRefs = useRef<Partial<Record<MainDockTab, HTMLButtonElement | null>>>({});
  const lastTabRef = useRef<MainDockTab | null>(null);

  const currentDispatch = dispatchByScope[scopeKey] ?? EMPTY_DISPATCH_STATE;
  const dispatchAgent = currentDispatch.agent && fallbackAgents.some((a) => a.id === currentDispatch.agent)
    ? currentDispatch.agent
    : defaultAgentId;
  const dispatchPerm = currentDispatch.perm;
  const currentApproval = approvalByScope[scopeKey] ?? EMPTY_APPROVAL_STATE;
  const approvalBusySet = useMemo(() => new Set(currentApproval.busyIds), [currentApproval.busyIds]);

  const updateDispatchScope = (key: string, updater: (prev: ScopedDispatchState) => ScopedDispatchState) => {
    setDispatchByScope((prev) => ({
      ...prev,
      [key]: updater(prev[key] ?? EMPTY_DISPATCH_STATE),
    }));
  };

  const updateApprovalScope = (key: string, updater: (prev: ScopedApprovalState) => ScopedApprovalState) => {
    setApprovalByScope((prev) => ({
      ...prev,
      [key]: updater(prev[key] ?? EMPTY_APPROVAL_STATE),
    }));
  };

  // Esc closes the open dock tray without stopping an active turn in the composer and returns focus to the trigger tab.
  useEffect(() => {
    if (!openTab || typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpenTab(null);
        const returnTab = lastTabRef.current ?? openTab;
        tabRefs.current[returnTab]?.focus({ preventScroll: true });
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [openTab]);

  const inProgressTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'in_progress'),
    [classifiedTasks],
  );
  const unseenDoneTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'unseen_done'),
    [classifiedTasks],
  );
  const waitingTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'needs_you'),
    [classifiedTasks],
  );
  const doneTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'done'),
    [classifiedTasks],
  );
  const openTodosCount = attention ? attention.userTodos.open + attention.agentTodos.open : null;

  const renderedInlinePlanIds = useMemo(() => {
    if (inlinePlanIds !== undefined) {
      return inlinePlanIds instanceof Set ? inlinePlanIds : new Set(inlinePlanIds);
    }
    if (!inlineDecision) return new Set<string>();
    const ids = new Set<string>();
    for (const item of classifiedTasks) {
      if (item.task.status === 'awaiting_approval') {
        ids.add(item.task.planId || item.task.id);
      }
    }
    return ids;
  }, [inlinePlanIds, inlineDecision, classifiedTasks]);

  const dockApprovalCards = useMemo(
    () =>
      approvalCards.filter(
        (card) => !(card.kind === 'plan_approval' && renderedInlinePlanIds.has(card.planId)),
      ),
    [approvalCards, renderedInlinePlanIds],
  );

  const inlinePlanApprovalCards = useMemo(
    () =>
      approvalCards.filter(
        (card): card is Extract<StewardInlineCard, { kind: 'plan_approval' }> =>
          card.kind === 'plan_approval' && renderedInlinePlanIds.has(card.planId),
      ),
    [approvalCards, renderedInlinePlanIds],
  );

  const firstApprovalCard = dockApprovalCards[0] ?? null;
  const firstApprovalLabel = useMemo(() => {
    if (!firstApprovalCard) return null;
    if (firstApprovalCard.kind === 'thread_approval' || firstApprovalCard.kind === 'thread_input') {
      return `${firstApprovalCard.threadTitle}：${cleanCardDisplayText(firstApprovalCard.title)}`;
    }
    if (firstApprovalCard.kind === 'free_text_question') {
      return `${firstApprovalCard.threadTitle}：${cleanCardDisplayText(firstApprovalCard.question)}`;
    }
    if (firstApprovalCard.kind === 'supervision_alert') {
      return `${firstApprovalCard.threadTitle}：${cleanCardDisplayText(firstApprovalCard.summary)}`;
    }
    if (firstApprovalCard.kind === 'core_action_proposal') {
      return cleanCardDisplayText(firstApprovalCard.summary);
    }
    if (firstApprovalCard.kind === 'followup_due') {
      return cleanCardDisplayText(firstApprovalCard.prompt);
    }
    return cleanCardDisplayText(firstApprovalCard.title);
  }, [firstApprovalCard]);

  const toggleTab = (tab: MainDockTab) => {
    lastTabRef.current = tab;
    updateApprovalScope(scopeKey, (prev) => ({ ...prev, notice: null, error: null }));
    updateDispatchScope(scopeKey, (prev) => ({ ...prev, error: null }));
    setOpenTab((cur) => (cur === tab ? null : tab));
  };

  const runScopedApprovalAction = async (busyKey: string, action: () => Promise<unknown>) => {
    const originScope = scopeKey;
    if ((approvalByScope[originScope]?.busyIds ?? []).includes(busyKey)) return;
    updateApprovalScope(originScope, (prev) => ({
      ...prev,
      error: null,
      notice: null,
      busyIds: prev.busyIds.includes(busyKey) ? prev.busyIds : [...prev.busyIds, busyKey],
    }));
    try {
      await action();
      if (scopeRef.current === originScope) reloadNow();
      else onChanged();
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        updateApprovalScope(originScope, (prev) => ({
          ...prev,
          notice: t('mainConv.dock.alreadyHandled'),
        }));
        if (scopeRef.current === originScope) reloadNow();
        else onChanged();
      } else {
        const message = err instanceof Error ? err.message : String(err);
        updateApprovalScope(originScope, (prev) => ({ ...prev, error: message }));
      }
    } finally {
      updateApprovalScope(originScope, (prev) => ({
        ...prev,
        busyIds: prev.busyIds.filter((id) => id !== busyKey),
      }));
    }
  };

  const handleDispatch = async (e: React.FormEvent) => {
    e.preventDefault();
    const originScope = scopeKey;
    const originThreadId = thread.id;
    const originGoalId = goalId;
    const objective = currentDispatch.text.trim();
    if (dispatchBlocked || !objective || currentDispatch.busy) return;

    const intentKey = `${originThreadId}|${originGoalId}|${dispatchAgent}|${dispatchPerm}|${objective}`;
    const existingPending = pendingRequestByScopeRef.current.get(originScope);
    let clientRequestId: string;
    if (existingPending && existingPending.key === intentKey) {
      clientRequestId = existingPending.id;
    } else {
      clientRequestId = `main_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
      pendingRequestByScopeRef.current.set(originScope, { key: intentKey, id: clientRequestId });
    }

    const binding = goalOf(thread);
    const title = objective.split('\n')[0]!.slice(0, 60);
    updateDispatchScope(originScope, (prev) => ({ ...prev, busy: true, error: null }));
    try {
      await api.stewardHandoff({
        mode: 'spawn',
        agent: dispatchAgent,
        cwd: binding?.workspace ?? thread.cwd,
        title,
        objective,
        readonly: dispatchPerm === 'read_only',
        permissionMode: dispatchPerm,
        clientRequestId,
        returnRoute: {
          channel: 'main_conversation',
          goalId: originGoalId,
          parentThreadId: originThreadId,
          originId: originThreadId,
        },
      });
      pendingRequestByScopeRef.current.delete(originScope);
      updateDispatchScope(originScope, (prev) => ({
        ...prev,
        busy: false,
        text: '',
        error: null,
        formOpen: false,
      }));
      if (scopeRef.current === originScope) reloadNow();
      else onChanged();
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      updateDispatchScope(originScope, (prev) => ({
        ...prev,
        busy: false,
        error: message,
      }));
    }
  };

  const renderTaskRow = (item: ClassifiedLoopTask) => {
    const { task, tone, activeGrant } = item;
    const agentLabel = agents.find((a) => a.id === task.agent)?.label ?? task.agent;
    const summary = cleanReadableSummary(task.resultSummary || task.errorMessage || null);
    return (
      <li
        key={task.id}
        className="main-dock-task-row"
        data-task-id={task.id}
        data-child-thread-id={task.threadId ?? undefined}
        data-task-state={item.stateKey}
      >
        <div className="main-dock-task-head">
          <span className="main-dock-task-title">{task.title}</span>
          <span className="main-dock-task-meta">
            <span className="main-dock-agent-chip">{agentLabel}</span>
            {activeGrant && (
              <span className="main-dock-agent-chip is-supervised">{t('mainConv.inlineTasks.supervised')}</span>
            )}
            <span className={`main-dock-pill is-${tone}`}>{taskStatusLabel(item)}</span>
          </span>
        </div>
        {summary && <p className="main-dock-task-summary">{summary}</p>}
        {(task.threadId || item.isReviewing) && (
          <div className="main-dock-task-actions">
            {item.isReviewing && (
              <button
                type="button"
                className="main-dock-action-btn is-primary"
                data-testid="main-dock-accept-review"
                disabled={approvalBusySet.has(`accept:${task.id}`)}
                onClick={() =>
                  void runScopedApprovalAction(`accept:${task.id}`, () =>
                    api.stewardReviewTask(task.id, { verdict: 'accepted' }),
                  )
                }
              >
                {t('mainConv.dock.acceptReview')}
              </button>
            )}
            {task.threadId && (
              <button
                type="button"
                className="main-dock-link-btn"
                onClick={() => handleOpenCardThread(task.threadId!)}
              >
                {task.threadId === thread.id ? t('mainConv.dock.viewInThread') : `${t('mainConv.dock.openChild')} ↗`}
              </button>
            )}
          </div>
        )}
      </li>
    );
  };

  const activeTasksInDispatchTab = useMemo(
    () => [...inProgressTasks, ...waitingTasks],
    [inProgressTasks, waitingTasks],
  );

  // Scoped supervision dock state (multi-option list, detail drill-in, dismiss memory, and in-progress panel).
  const [panelChoiceByScope, setPanelChoiceByScope] = useState<Record<string, 'approvals' | 'in_progress' | 'unseen_done' | 'done' | null | undefined>>({});
  const [dismissedIdsByScope, setDismissedIdsByScope] = useState<Record<string, string[]>>({});
  const [selectedCardIdByScope, setSelectedCardIdByScope] = useState<Record<string, string | null>>({});
  const [showAllByScope, setShowAllByScope] = useState<Record<string, boolean>>({});
  const [doneOpenByScope, setDoneOpenByScope] = useState<Record<string, boolean>>({});
  const [supScopeOpenByScope, setSupScopeOpenByScope] = useState<Record<string, boolean>>({});
  const [partialFailureByScope, setPartialFailureByScope] = useState<Record<string, ScopedSupervisionPartialFailure | null>>({});
  const [escalationReceiptsByScope, setEscalationReceiptsByScope] = useState<
    Record<string, EscalationResolvedReceipt[]>
  >({});
  const partialFailureByScopeRef = useRef(partialFailureByScope);
  partialFailureByScopeRef.current = partialFailureByScope;

  const currentPartialFailure = partialFailureByScope[scopeKey] ?? null;
  const activePartialFailure = useMemo(() => {
    if (!currentPartialFailure) return null;
    const receipt = state.supervisionUi.receipt;
    const hasNewSuperviseSuccess =
      !state.supervisionUi.error &&
      receipt?.mode === 'supervise' &&
      receipt.executedAt !== currentPartialFailure.priorReceiptAt &&
      getAllSkippedSupervisionError(receipt) === null;
    const hasNewStandingIntent =
      !state.supervisionUi.error &&
      Boolean(state.standingIntent) &&
      state.standingIntent?.armedAt !== currentPartialFailure.priorStandingArmedAt;
    if (hasNewSuperviseSuccess || hasNewStandingIntent) return null;
    return currentPartialFailure;
  }, [currentPartialFailure, state.supervisionUi.error, state.supervisionUi.receipt, state.standingIntent]);

  useEffect(() => {
    if (currentPartialFailure && !activePartialFailure) {
      setPartialFailureByScope((prev) => (prev[scopeKey] ? { ...prev, [scopeKey]: null } : prev));
    }
  }, [scopeKey, currentPartialFailure, activePartialFailure]);

  const hasNewUndismissedApproval = useMemo(() => {
    if (dockApprovalCards.length === 0) return false;
    const dismissed = new Set(dismissedIdsByScope[scopeKey] ?? []);
    // A gate already visible in the timeline should not also pop the dock open.
    // The full approval options remain accessible from the dock on demand.
    return dockApprovalCards.some(card => {
      const gate = card.kind === 'thread_approval' ? 'approval:' + card.approvalId
        : card.kind === 'thread_input' ? 'input:' + card.inputId
        : card.kind === 'core_action_proposal' ? 'action:' + card.proposalId : null;
      return !dismissed.has(card.id) && !(gate && inlineGateIds?.includes(gate));
    });
  }, [dockApprovalCards, dismissedIdsByScope, scopeKey, inlineGateIds]);

  const panelChoice = panelChoiceByScope[scopeKey];
  const activeSupPanel: MainDockInlinePanel = useMemo(() => {
    if (!inlineDecision) return null;
    if (openTab === 'dispatch') return 'in_progress';
    if (openTab === 'done') return 'done';
    if (openTab === 'approvals' && (dockApprovalCards.length > 0 || Boolean(activePartialFailure))) return 'approvals';
    if (panelChoice === 'in_progress') return 'in_progress';
    if (panelChoice === 'unseen_done') return unseenDoneTasks.length > 0 ? 'unseen_done' : null;
    if (panelChoice === 'done') return doneTasks.length > 0 ? 'done' : null;
    if (panelChoice === 'approvals') return dockApprovalCards.length > 0 || Boolean(activePartialFailure) ? 'approvals' : null;
    if (hasNewUndismissedApproval) return 'approvals';
    return null;
  }, [inlineDecision, openTab, dockApprovalCards.length, unseenDoneTasks.length, doneTasks.length, activePartialFailure, panelChoice, hasNewUndismissedApproval]);

  useEffect(() => {
    onActivePanelChange?.(activeSupPanel);
  }, [activeSupPanel, onActivePanelChange]);

  const rawSelectedCardId = selectedCardIdByScope[scopeKey] ?? null;
  const activeDecisionCard = useMemo(
    () => (rawSelectedCardId ? dockApprovalCards.find((c) => c.id === rawSelectedCardId) ?? null : null),
    [rawSelectedCardId, dockApprovalCards],
  );

  const closeSupPanel = useCallback(() => {
    setDismissedIdsByScope((prev) => ({
      ...prev,
      [scopeKey]: dockApprovalCards.map((c) => c.id),
    }));
    setPanelChoiceByScope((prev) => ({ ...prev, [scopeKey]: null }));
    setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: null }));
    if (openTab === 'approvals' || openTab === 'dispatch' || openTab === 'done') setOpenTab(null);
  }, [scopeKey, dockApprovalCards, openTab, setOpenTab]);

  const handleOpenCardThread = useCallback(
    (targetThreadId: string, turnId?: string | null, taskRef?: { taskId?: string | null; settledAt?: string | null }) => {
      if (targetThreadId !== thread.id) {
        const matched = taskRef?.taskId
          ? null
          : classifiedTasks.find((item) => item.task.threadId === targetThreadId)?.task ?? null;
        const ref = {
          taskId: taskRef?.taskId ?? matched?.id ?? null,
          threadId: targetThreadId,
          settledAt: taskRef?.settledAt ?? matched?.settledAt ?? matched?.updatedAt ?? null,
        };
        if (state.markTaskSeen) state.markTaskSeen(ref);
        else recordLoopTaskSeen(ref);
      }
      if (inlineDecision) closeSupPanel();
      else setOpenTab(null);
      if (targetThreadId === thread.id) {
        if (onFocusCurrentThread) {
          onFocusCurrentThread(turnId);
        } else if (typeof document !== 'undefined') {
          const input = document.querySelector<HTMLTextAreaElement>('.composer-slot .composer textarea');
          input?.focus();
        }
        return;
      }
      onOpenThread(targetThreadId);
    },
    [inlineDecision, closeSupPanel, setOpenTab, thread.id, onFocusCurrentThread, onOpenThread, classifiedTasks, state],
  );

  const selectSupPanel = useCallback((next: 'approvals' | 'in_progress' | 'unseen_done' | 'done') => {
    if (next === 'approvals' && dockApprovalCards.length === 0 && !activePartialFailure) {
      const firstInlinePlan = inlinePlanApprovalCards[0];
      setPanelChoiceByScope((prev) => ({ ...prev, [scopeKey]: null }));
      setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: null }));
      if (openTab === 'approvals' || openTab === 'dispatch' || openTab === 'done') setOpenTab(null);
      if (firstInlinePlan) {
        if (onFocusInlinePlan) {
          onFocusInlinePlan(firstInlinePlan.planId);
        } else if (typeof document !== 'undefined') {
          const escaped = firstInlinePlan.planId.replace(/"/g, '\\"');
          const el =
            document.querySelector(`[data-testid="timeline-plan-card"][data-plan-id="${escaped}"]`) ??
            document.querySelector('[data-testid="timeline-plan-card"]');
          el?.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
        }
      }
      return;
    }
    if (activeSupPanel === next) {
      closeSupPanel();
      return;
    }
    if (next !== 'approvals' && dockApprovalCards.length > 0) {
      setDismissedIdsByScope((prev) => ({
        ...prev,
        [scopeKey]: dockApprovalCards.map((c) => c.id),
      }));
    }
    setPanelChoiceByScope((prev) => ({ ...prev, [scopeKey]: next }));
    setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: null }));
    if (openTab === 'approvals' || openTab === 'dispatch' || openTab === 'done') setOpenTab(null);
  }, [activeSupPanel, activePartialFailure, closeSupPanel, dockApprovalCards, inlinePlanApprovalCards, onFocusInlinePlan, scopeKey, openTab, setOpenTab]);

  const clearSelectedCard = useCallback(() => {
    setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: null }));
  }, [scopeKey]);

  const dismissPartialFailure = useCallback(() => {
    setPartialFailureByScope((prev) => ({ ...prev, [scopeKey]: null }));
  }, [scopeKey]);

  const retryPartialSupervision = useCallback(async () => {
    const originScope = scopeKey;
    const current = partialFailureByScopeRef.current[originScope];
    if (!current || current.retrying || state.supervisionUi.busy) return;
    const priorReceiptAt = state.supervisionUi.receipt?.executedAt ?? current.priorReceiptAt;
    const priorStandingArmedAt = state.standingIntent?.armedAt ?? current.priorStandingArmedAt;
    setPartialFailureByScope((prev) => {
      const entry = prev[originScope];
      if (!entry) return prev;
      return { ...prev, [originScope]: { ...entry, retrying: true } };
    });
    let supOutcome: LoopSupervisionOutcome | null = null;
    let supThrownError: string | null = null;
    try {
      supOutcome = await state.runSupervision('supervise', 'top_bar');
    } catch (err) {
      supThrownError = err instanceof Error ? err.message : String(err);
    }
    const failedGrantReason = getAllSkippedSupervisionError(supOutcome);
    const supFailed = supThrownError !== null || supOutcome === null || failedGrantReason !== null;
    if (supFailed) {
      setPartialFailureByScope((prev) => {
        const entry = prev[originScope];
        if (!entry) return prev;
        return {
          ...prev,
          [originScope]: {
            error: supThrownError ?? failedGrantReason,
            retrying: false,
            priorReceiptAt,
            priorStandingArmedAt,
          },
        };
      });
    } else {
      setPartialFailureByScope((prev) => ({ ...prev, [originScope]: null }));
      if (scopeRef.current === originScope) reloadNow();
      else onChanged();
    }
  }, [scopeKey, state, reloadNow, onChanged]);

  const runDetailApprovalAction = useCallback(
    async (busyKey: string, action: () => Promise<unknown>) => {
      const originScope = scopeKey;
      await runScopedApprovalAction(busyKey, action);
      setSelectedCardIdByScope((prev) => ({ ...prev, [originScope]: null }));
    },
    [scopeKey],
  );

  const runAllowAndSuperviseAction = useCallback(
    async (approvalId: string, optionId: string) => {
      const originScope = scopeKey;
      if ((approvalByScope[originScope]?.busyIds ?? []).includes(approvalId)) return;
      const priorReceiptAt = state.supervisionUi.receipt?.executedAt ?? null;
      const priorStandingArmedAt = state.standingIntent?.armedAt ?? null;

      updateApprovalScope(originScope, (prev) => ({
        ...prev,
        error: null,
        notice: null,
        busyIds: prev.busyIds.includes(approvalId) ? prev.busyIds : [...prev.busyIds, approvalId],
      }));

      try {
        try {
          await api.decide(approvalId, { optionId });
        } catch (err) {
          if (err instanceof ApiError && err.status === 404) {
            updateApprovalScope(originScope, (prev) => ({
              ...prev,
              notice: t('mainConv.dock.alreadyHandled'),
            }));
            setSelectedCardIdByScope((prev) => ({ ...prev, [originScope]: null }));
            if (scopeRef.current === originScope) reloadNow();
            else onChanged();
          } else {
            const message = err instanceof Error ? err.message : String(err);
            updateApprovalScope(originScope, (prev) => ({ ...prev, error: message }));
          }
          return;
        }

        let supOutcome: LoopSupervisionOutcome | null = null;
        let supThrownError: string | null = null;
        try {
          supOutcome = await state.runSupervision('supervise', 'top_bar');
        } catch (err) {
          supThrownError = err instanceof Error ? err.message : String(err);
        }
        const failedGrantReason = getAllSkippedSupervisionError(supOutcome);
        const supFailed = supThrownError !== null || supOutcome === null || failedGrantReason !== null;
        if (supFailed) {
          setPartialFailureByScope((prev) => ({
            ...prev,
            [originScope]: {
              error: supThrownError ?? failedGrantReason,
              retrying: false,
              priorReceiptAt,
              priorStandingArmedAt,
            },
          }));
          setPanelChoiceByScope((prev) => ({ ...prev, [originScope]: 'approvals' }));
        } else {
          setPartialFailureByScope((prev) => ({ ...prev, [originScope]: null }));
        }
        setSelectedCardIdByScope((prev) => ({ ...prev, [originScope]: null }));
        if (scopeRef.current === originScope) reloadNow();
        else onChanged();
      } finally {
        updateApprovalScope(originScope, (prev) => ({
          ...prev,
          busyIds: prev.busyIds.filter((id) => id !== approvalId),
        }));
      }
    },
    [scopeKey, approvalByScope, api, state, reloadNow, onChanged],
  );

  interface InlineDecisionOption {
    keyNum: number;
    label: string;
    primary?: boolean;
    isEsc?: boolean;
    disabled?: boolean;
    onSelect: () => void;
  }

  interface ApprovalRowMeta {
    id: string;
    kind: StewardInlineCard['kind'];
    title: string;
    subtitle: string;
    badgeKind: 'check' | 'shield' | 'question' | 'alert';
    statusTag: string;
  }

  const buildApprovalRowMeta = useCallback((card: StewardInlineCard): ApprovalRowMeta => {
    if (card.kind === 'escalation_approval') {
      const targetShort = formatScopeFolderTail(card.requestedCwd) || card.requestedCwd;
      const permLabel = formatEscalationPermissionMode(card.requestedPermissionMode);
      const subtitle =
        card.reason === 'permission_escalation' && permLabel
          ? t('loopx.stewardCard.escalation.subPermission', permLabel)
          : t('loopx.stewardCard.escalation.subCrossDir', targetShort);
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        subtitle,
        badgeKind: 'shield',
        statusTag: t('mainConv.sup.tagApprove'),
      };
    }
    if (card.kind === 'review_escalated') {
      const cleaned = cleanReadableSummary(card.summary);
      const sub = cleaned && cleaned.length <= 42
        ? t('mainConv.sup.doneVerifyWith', cleaned)
        : t('mainConv.sup.doneVerify');
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title),
        subtitle: sub,
        badgeKind: 'check',
        statusTag: t('mainConv.sup.tagReview'),
      };
    }
    if (card.kind === 'thread_approval') {
      const source = card.threadId === thread.id ? t('mainConv.decision.currentThreadSource') : card.threadTitle;
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        subtitle: t('mainConv.sup.needApprove', source),
        badgeKind: 'shield',
        statusTag: t('mainConv.sup.tagApprove'),
      };
    }
    if (card.kind === 'plan_approval') {
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        subtitle: t('mainConv.sup.needApprove', card.ownerSteps[0] ?? t('mainConv.dock.status.waiting')),
        badgeKind: 'shield',
        statusTag: t('mainConv.sup.tagApprove'),
      };
    }
    if (card.kind === 'free_text_question') {
      const source = card.threadId === thread.id ? t('mainConv.decision.currentThreadSource') : card.threadTitle;
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.question),
        subtitle: t('mainConv.sup.needAnswer', source),
        badgeKind: 'question',
        statusTag: t('mainConv.sup.tagAnswer'),
      };
    }
    if (card.kind === 'thread_input') {
      const source = card.threadId === thread.id ? t('mainConv.decision.currentThreadSource') : card.threadTitle;
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.title),
        subtitle: t('mainConv.sup.needAnswer', source),
        badgeKind: 'question',
        statusTag: t('mainConv.sup.tagAnswer'),
      };
    }
    if (card.kind === 'supervision_alert') {
      const source = card.threadId === thread.id ? t('mainConv.decision.currentThreadSource') : card.threadTitle;
      return {
        id: card.id,
        kind: card.kind,
        title: cleanCardDisplayText(card.summary),
        subtitle: t('mainConv.sup.alertSub', source),
        badgeKind: 'alert',
        statusTag: t('mainConv.sup.tagCheck'),
      };
    }
    return {
      id: card.id,
      kind: card.kind,
      title: cleanCardDisplayText(
        card.kind === 'core_action_proposal'
          ? card.summary
          : card.kind === 'followup_due'
            ? card.prompt
            : card.title,
      ),
      subtitle: t('mainConv.sup.proposalSub'),
      badgeKind: 'shield',
      statusTag: t('mainConv.sup.tagApprove'),
    };
  }, [thread.id]);

  const inlineDecisionMeta = useMemo(() => {
    if (!inlineDecision || !activeDecisionCard) return null;
    const card = activeDecisionCard;
    if (card.kind === 'thread_approval') {
      const isSelfThread = card.threadId === thread.id;
      const busy = approvalBusySet.has(card.approvalId);
      const allowOnce = card.options.find((o) => o.kind === 'allow_once') ?? card.options.find((o) => o.kind.startsWith('allow'));
      const allowAlways = card.options.find((o) => o.kind === 'allow_always') ?? allowOnce;
      const rejectOpt = card.options.find((o) => o.kind.startsWith('reject')) ?? card.options.find((o) => !o.kind.startsWith('allow'));
      const opts: InlineDecisionOption[] = [];
      if (allowOnce) {
        opts.push({
          keyNum: 1,
          label: allowOnce.name,
          primary: true,
          disabled: busy,
          onSelect: () => {
            void runDetailApprovalAction(card.approvalId, () =>
              api.decide(card.approvalId, { optionId: allowOnce.optionId }),
            );
          },
        });
      }
      if (allowAlways) {
        opts.push({
          keyNum: opts.length + 1,
          label: t('mainConv.decision.allowAndSupervise'),
          disabled: busy,
          onSelect: () => {
            void runAllowAndSuperviseAction(card.approvalId, allowAlways.optionId);
          },
        });
      }
      if (rejectOpt) {
        opts.push({
          keyNum: opts.length + 1,
          label: t('mainConv.decision.rejectEsc', rejectOpt.name),
          isEsc: true,
          disabled: busy,
          onSelect: () => {
            void runDetailApprovalAction(card.approvalId, () =>
              api.decide(card.approvalId, { optionId: rejectOpt.optionId }),
            );
          },
        });
      }
      return {
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        sourceLabel: isSelfThread
          ? t('mainConv.decision.currentThreadSource')
          : t('mainConv.decision.subtaskSource', card.threadTitle),
        sourceThreadId: isSelfThread ? null : card.threadId,
        preview: null as string | null,
        options: opts,
        coreProposal: null as Extract<StewardInlineCard, { kind: 'core_action_proposal' }> | null,
        escalationCard: null as EscalationApprovalCardData | null,
      };
    }
    if (card.kind === 'escalation_approval') {
      return {
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        sourceLabel: t('mainConv.dock.approvals'),
        sourceThreadId: null,
        preview: null,
        options: [],
        coreProposal: null,
        escalationCard: card,
      };
    }
    if (card.kind === 'plan_approval') {
      const busyKey = `plan:${card.planId}`;
      const busy = approvalBusySet.has(busyKey);
      return {
        title: cleanCardDisplayText(card.title) || t('mainConv.decision.proceedTitle'),
        sourceLabel: card.ownerSteps.join(' · ') || t('mainConv.dock.status.waiting'),
        sourceThreadId: null as string | null,
        preview: card.ownerSteps.length ? card.ownerSteps.join('\n') : null,
        options: [
          {
            keyNum: 1,
            label: t('mainConv.dock.approve'),
            primary: true,
            disabled: busy || !!dispatchBlocked,
            onSelect: () => void runDetailApprovalAction(busyKey, () => api.stewardApprovePlan(card.planId)),
          },
          {
            keyNum: 2,
            label: t('mainConv.decision.rejectEsc', t('common.cancel')),
            isEsc: true,
            disabled: busy,
            onSelect: () => void runDetailApprovalAction(busyKey, () => api.stewardRejectPlan(card.planId)),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'review_escalated') {
      const isSelfThread = Boolean(card.threadId && card.threadId === thread.id);
      const busyKey = `review:${card.taskId}`;
      const busy = approvalBusySet.has(busyKey);
      return {
        title: cleanCardDisplayText(card.title),
        sourceLabel: t('mainConv.dock.status.reviewing'),
        sourceThreadId: isSelfThread ? null : (card.threadId ?? null),
        preview: cleanReadableSummary(card.summary),
        options: [
          {
            keyNum: 1,
            label: t('mainConv.dock.acceptReview'),
            primary: true,
            disabled: busy,
            onSelect: () =>
              void runDetailApprovalAction(busyKey, () =>
                api.stewardReviewTask(card.taskId, { action: 'accept' }),
              ),
          },
          {
            keyNum: 2,
            label: t('mainConv.decision.rejectEsc', t('mainConv.dock.reworkReview')),
            isEsc: true,
            disabled: busy,
            onSelect: () =>
              void runDetailApprovalAction(busyKey, () =>
                api.stewardReviewTask(card.taskId, { action: 'rework' }),
              ),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'thread_input') {
      const isSelfThread = card.threadId === thread.id;
      return {
        title: cleanCardDisplayText(card.title),
        sourceLabel: isSelfThread
          ? t('mainConv.decision.currentThreadSource')
          : t('mainConv.decision.subtaskSource', card.threadTitle),
        sourceThreadId: isSelfThread ? null : card.threadId,
        preview: null,
        options: [
          {
            keyNum: 1,
            label: isSelfThread ? t('mainConv.dock.replyInThread') : `${t('mainConv.dock.goHandle')} ↗`,
            primary: true,
            onSelect: () => handleOpenCardThread(card.threadId),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'free_text_question') {
      const isSelfThread = card.threadId === thread.id;
      const busyKey = `question:${card.threadId}`;
      const busy = approvalBusySet.has(busyKey);
      return {
        title: cleanCardDisplayText(card.question),
        sourceLabel: isSelfThread
          ? t('mainConv.decision.currentThreadSource')
          : t('mainConv.decision.subtaskSource', card.threadTitle),
        sourceThreadId: isSelfThread ? null : card.threadId,
        preview: null,
        options: [
          {
            keyNum: 1,
            label: isSelfThread ? t('mainConv.dock.replyInThread') : `${t('mainConv.dock.goHandle')} ↗`,
            primary: true,
            onSelect: () => handleOpenCardThread(card.threadId, card.turnId),
          },
          {
            keyNum: 2,
            label: t('mainConv.decision.rejectEsc', t('app.dismiss')),
            isEsc: true,
            disabled: busy,
            onSelect: () =>
              void runDetailApprovalAction(busyKey, () =>
                api.stewardDismissFreeTextQuestion(card.threadId),
              ),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'supervision_alert') {
      const isSelfThread = card.threadId === thread.id;
      const busyKey = `alert:${card.threadId}`;
      const busy = approvalBusySet.has(busyKey);
      return {
        title: cleanCardDisplayText(card.summary),
        sourceLabel: isSelfThread
          ? t('mainConv.decision.currentThreadSource')
          : t('mainConv.decision.subtaskSource', card.threadTitle),
        sourceThreadId: isSelfThread ? null : card.threadId,
        preview: card.detail ? cleanCardDisplayText(card.detail) : null,
        options: [
          {
            keyNum: 1,
            label: isSelfThread ? t('mainConv.dock.viewInThread') : `${t('mainConv.dock.openChild')} ↗`,
            primary: true,
            onSelect: () => handleOpenCardThread(card.threadId, card.turnId),
          },
          {
            keyNum: 2,
            label: t('mainConv.decision.rejectEsc', t('app.dismiss')),
            isEsc: true,
            disabled: busy,
            onSelect: () =>
              void runDetailApprovalAction(busyKey, () =>
                api.stewardDismissAlert(card.threadId),
              ),
          },
        ],
        coreProposal: null,
        escalationCard: null,
      };
    }
    if (card.kind === 'core_action_proposal') {
      return {
        title: cleanCardDisplayText(card.summary),
        sourceLabel: t('mainConv.dock.approvals'),
        sourceThreadId: null,
        preview: null,
        options: [],
        coreProposal: card,
        escalationCard: null,
      };
    }
    return null;
  }, [inlineDecision, activeDecisionCard, dispatchBlocked, approvalBusySet, api, thread.id, handleOpenCardThread, runDetailApprovalAction, runAllowAndSuperviseAction]);

  const showDetailCard = Boolean(inlineDecision && activeSupPanel === 'approvals' && inlineDecisionMeta);
  const decisionOptsRef = useRef<InlineDecisionOption[]>([]);
  decisionOptsRef.current = showDetailCard && inlineDecisionMeta ? inlineDecisionMeta.options : [];

  // Keyboard shortcuts 1 / 2 / 3 and Esc when inspecting a pending item in detail view (safe outside inputs/modals/popovers).
  useEffect(() => {
    if (!showDetailCard || typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey) return;
      const active = document.activeElement as HTMLElement | null;
      if (active && (active.tagName === 'TEXTAREA' || active.tagName === 'INPUT' || active.tagName === 'SELECT' || active.isContentEditable)) {
        return;
      }
      if (
        document.querySelector(
          '[role="dialog"], .menu-float, .pop-panel, .dock-panel, .files-panel, .terminal-panel, .git-panel, .trace-panel, .trace-side',
        )
      ) {
        return;
      }
      const opts = decisionOptsRef.current;
      if (e.key === 'Escape') {
        const escOpt = opts.find((o) => o.isEsc && !o.disabled);
        if (escOpt) {
          e.preventDefault();
          e.stopPropagation();
          escOpt.onSelect();
        } else {
          e.preventDefault();
          e.stopPropagation();
          clearSelectedCard();
        }
        return;
      }
      if (e.key === '1' || e.key === '2' || e.key === '3') {
        const match = opts.find((o) => String(o.keyNum) === e.key && !o.disabled);
        if (match) {
          e.preventDefault();
          e.stopPropagation();
          match.onSelect();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [showDetailCard, clearSelectedCard]);

  const activeScopeEscalationIds = new Set(
    dockApprovalCards
      .filter((c): c is EscalationApprovalCardData => c.kind === 'escalation_approval')
      .map((c) => c.proposalId),
  );
  const retainedEscalationReceipts = (escalationReceiptsByScope[scopeKey] ?? []).filter(
    (r) => r.decision === 'approve' && !activeScopeEscalationIds.has(r.proposalId),
  );
  const recordEscalationReceipt = useCallback(
    (receipt: EscalationResolvedReceipt) => {
      if (receipt.decision !== 'approve') return;
      const originScope = scopeKey;
      setEscalationReceiptsByScope((prev) => ({
        ...prev,
        [originScope]: [
          receipt,
          ...(prev[originScope] ?? []).filter((item) => item.proposalId !== receipt.proposalId),
        ],
      }));
      setSelectedCardIdByScope((prev) => ({ ...prev, [originScope]: null }));
    },
    [scopeKey],
  );
  const dismissEscalationReceipt = useCallback(
    (proposalId: string) => {
      const originScope = scopeKey;
      setEscalationReceiptsByScope((prev) => ({
        ...prev,
        [originScope]: (prev[originScope] ?? []).filter((item) => item.proposalId !== proposalId),
      }));
    },
    [scopeKey],
  );

  // Derived loop supervision state for the "In progress" panel toggle.
  const activeGrantCount = state.activeGrantsByTaskId.size;
  const isArmedWaitingTasks = Boolean(state.standingIntent) && state.eligibleTaskCount === 0 && approvalCards.length === 0;
  const isFullySupervised =
    state.globalSupervisionEnabled &&
    state.eligibleTaskCount > 0 &&
    activeGrantCount === state.eligibleTaskCount &&
    approvalCards.length === 0;
  const showActiveSupervision = isFullySupervised || (isArmedWaitingTasks && state.globalSupervisionEnabled) || (state.globalSupervisionEnabled && activeGrantCount > 0);
  const hasAnySupervisionSurface =
    approvalCards.length > 0 ||
    retainedEscalationReceipts.length > 0 ||
    classifiedTasks.length > 0 ||
    state.hasAnyLoopGrant ||
    Boolean(state.standingIntent) ||
    Boolean(state.supervisionUi.receipt) ||
    Boolean(state.supervisionUi.error) ||
    Boolean(activePartialFailure) ||
    openTab === 'dispatch' ||
    openTab === 'approvals';

  const partialFailureError = activePartialFailure
    ? (activePartialFailure.error ?? state.supervisionUi.error)
    : null;
  const partialFailureRetrying = Boolean(activePartialFailure?.retrying || state.supervisionUi.busy);

  const renderPartialFailureAlert = () => {
    if (!activePartialFailure) return null;
    return (
      <div
        className="wb-sup-partial-alert"
        role="alert"
        data-testid="wb-sup-partial-failure"
      >
        <div className="wb-sup-partial-head">
          <div className="wb-sup-partial-status">
            <span className="wb-sup-partial-ok">
              <IconCheck size={11} />
              <span>{t('mainConv.sup.partialApproved')}</span>
            </span>
            <span className="wb-sup-partial-fail">
              {t('mainConv.sup.partialSuperviseFailed')}
            </span>
          </div>
          <div className="wb-sup-partial-actions">
            <button
              type="button"
              className="wb-sup-pill-btn is-primary-soft wb-sup-partial-retry"
              data-testid="wb-sup-retry-supervision"
              disabled={partialFailureRetrying}
              onClick={() => void retryPartialSupervision()}
            >
              <IconShield size={12} />
              <span>
                {partialFailureRetrying
                  ? t('mainConv.supervise.running')
                  : t('mainConv.sup.retrySuperviseOnly')}
              </span>
            </button>
            <button
              type="button"
              className="wb-sup-close"
              data-testid="wb-sup-dismiss-partial-failure"
              aria-label={t('mainConv.sup.partialDismiss')}
              onClick={dismissPartialFailure}
            >
              <IconClose size={13} />
            </button>
          </div>
        </div>
        {partialFailureError && (
          <p className="wb-sup-partial-error" data-testid="wb-sup-partial-error">
            {partialFailureError}
          </p>
        )}
      </div>
    );
  };

  const showAllApprovals = Boolean(showAllByScope[scopeKey]);
  const doneExpanded = Boolean(doneOpenByScope[scopeKey]);
  const supScopeOpen = Boolean(supScopeOpenByScope[scopeKey]);
  const visibleApprovalCards = showAllApprovals || dockApprovalCards.length <= 4 ? dockApprovalCards : dockApprovalCards.slice(0, 4);

  const renderDispatchForm = (extraClassName?: string) => (
    <form
      className={`main-dock-dispatch-form${extraClassName ? ` ${extraClassName}` : ''}`}
      data-testid="main-dock-dispatch-form"
      onSubmit={(e) => void handleDispatch(e)}
    >
      <div className="main-dock-dispatch-controls">
        <select
          className="main-dock-select"
          aria-label={t('mainConv.dock.dispatchAgent')}
          value={dispatchAgent}
          onChange={(e) =>
            updateDispatchScope(scopeKey, (prev) => ({ ...prev, agent: e.target.value }))
          }
          disabled={currentDispatch.busy}
        >
          {fallbackAgents.map((agent) => (
            <option key={agent.id} value={agent.id}>{agent.label}</option>
          ))}
        </select>
        <select
          className="main-dock-select"
          aria-label={t('mainConv.dock.dispatchPermission')}
          value={dispatchPerm}
          onChange={(e) =>
            updateDispatchScope(scopeKey, (prev) => ({
              ...prev,
              perm: e.target.value as StewardTaskPermissionMode,
            }))
          }
          disabled={currentDispatch.busy}
        >
          <option value="auto_edit">{t('mainConv.dock.permAutoEdit')}</option>
          <option value="ask">{t('mainConv.dock.permAsk')}</option>
          <option value="full_access">{t('mainConv.dock.permFullAccess')}</option>
          <option value="read_only">{t('mainConv.dock.permReadOnly')}</option>
        </select>
      </div>
      <div className="main-dock-dispatch-input-row">
        <input
          type="text"
          className="main-dock-input"
          aria-label={t('mainConv.dock.dispatch')}
          placeholder={t('mainConv.dock.dispatchPlaceholder')}
          value={currentDispatch.text}
          onChange={(e) =>
            updateDispatchScope(scopeKey, (prev) => ({ ...prev, text: e.target.value }))
          }
          disabled={currentDispatch.busy}
        />
        <button
          type="submit"
          className="main-dock-submit"
          disabled={dispatchBlocked || currentDispatch.busy || !currentDispatch.text.trim()}
          title={dispatchBlocked ? t('turns.locked') : undefined}
        >
          {currentDispatch.busy ? t('mainConv.dock.dispatching') : t('mainConv.dock.dispatchSubmit')}
        </button>
      </div>
      {currentDispatch.error && (
        <p className="main-dock-error" role="alert" data-testid="main-dock-dispatch-error">
          {currentDispatch.error}
        </p>
      )}
    </form>
  );

  if (inlineDecision && !hasAnySupervisionSurface) {
    return null;
  }

  return (
    <section
      className={`main-dock${inlineDecision ? ' is-inline' : ''}`}
      data-goal-id={goalId}
      data-thread-id={thread.id}
      aria-label={t('mainConv.dock.label')}
    >
      {retainedEscalationReceipts.length > 0 && (
        <div className="steward-chat-retained-receipts">
          {retainedEscalationReceipts.map((receipt) => (
            <EscalationReceiptBar
              key={receipt.proposalId}
              receipt={receipt}
              onOpenThread={(targetThreadId) => handleOpenCardThread(targetThreadId)}
              onDismiss={dismissEscalationReceipt}
            />
          ))}
        </div>
      )}
      {inlineDecision && activeSupPanel === 'approvals' && (dockApprovalCards.length > 0 || Boolean(activePartialFailure)) && (
        <article
          className="wb-sup-card"
          data-testid={showDetailCard ? 'wb-inline-decision-card' : 'wb-sup-approvals-card'}
          aria-label={t('mainConv.dock.approvals')}
        >
          {currentApproval.notice && (
            <p className="main-dock-note" role="status">{currentApproval.notice}</p>
          )}
          {currentApproval.error && (
            <p className="main-dock-error" role="alert">{currentApproval.error}</p>
          )}

          {showDetailCard && inlineDecisionMeta ? (
            <>
              <div className="wb-sup-head">
                <button
                  type="button"
                  className="wb-sup-back"
                  data-testid="wb-sup-back"
                  onClick={clearSelectedCard}
                >
                  <span aria-hidden="true">‹</span>
                  <span>{t('mainConv.sup.backCount', dockApprovalCards.length)}</span>
                </button>
                <div className="wb-sup-head-actions">
                  {inlineDecisionMeta.sourceThreadId && inlineDecisionMeta.sourceThreadId !== thread.id && (
                    <button
                      type="button"
                      className="wb-sup-pill-btn"
                      data-testid="wb-decision-open-source"
                      onClick={() => handleOpenCardThread(inlineDecisionMeta.sourceThreadId!)}
                    >
                      {t('mainConv.dock.openChild')} ↗
                    </button>
                  )}
                  <button
                    type="button"
                    className="wb-sup-pill-btn"
                    data-testid="wb-sup-all-btn"
                    onClick={clearSelectedCard}
                  >
                    {t('mainConv.sup.all')}
                  </button>
                  <button
                    type="button"
                    className="wb-sup-close"
                    data-testid="wb-sup-close"
                    aria-label={t('mainConv.dock.close')}
                    onClick={closeSupPanel}
                  >
                    <IconClose size={14} />
                  </button>
                </div>
              </div>

              {renderPartialFailureAlert()}

              {inlineDecisionMeta.coreProposal ? (
                <div className="wb-sup-detail-body">
                  <CoreActionProposalCard
                    proposal={toCoreActionProposal(inlineDecisionMeta.coreProposal)}
                    token={token}
                    onChanged={reloadNow}
                    onOpenGoal={onOpenGoal}
                    onDismiss={(proposalId) =>
                      runDetailApprovalAction(`proposal:${proposalId}`, () =>
                        api.stewardDismissCoreAction(proposalId),
                      )
                    }
                  />
                </div>
              ) : inlineDecisionMeta.escalationCard ? (
                <div className="wb-sup-detail-body">
                  <EscalationApprovalCard
                    card={inlineDecisionMeta.escalationCard}
                    api={api}
                    onChanged={reloadNow}
                    onOpenThread={(targetThreadId) => handleOpenCardThread(targetThreadId)}
                    onResolved={recordEscalationReceipt}
                  />
                </div>
              ) : (
                <div className="wb-sup-detail-body">
                  <div className="wb-decision-title">{inlineDecisionMeta.title}</div>
                  {inlineDecisionMeta.preview && (
                    <div className="wb-decision-preview">{inlineDecisionMeta.preview}</div>
                  )}
                  <div className="wb-decision-options">
                    {inlineDecisionMeta.options.map((opt) => (
                      <button
                        key={opt.keyNum}
                        type="button"
                        className={`wb-decision-opt${opt.primary ? ' is-primary' : ''}`}
                        data-testid={`wb-decision-opt-${opt.keyNum}`}
                        disabled={opt.disabled}
                        onClick={opt.onSelect}
                      >
                        <span className="wb-decision-num" aria-hidden="true">{opt.keyNum}</span>
                        <span>{opt.label}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </>
          ) : dockApprovalCards.length > 0 ? (
            <>
              <div className="wb-sup-head">
                <span className="wb-sup-head-title">{t('mainConv.dock.approvals')}</span>
                <div className="wb-sup-head-actions">
                  <button
                    type="button"
                    className="wb-sup-pill-btn"
                    data-testid="wb-sup-all-btn"
                    onClick={() => {
                      if (dockApprovalCards.length > 4 && !showAllApprovals) {
                        setShowAllByScope((prev) => ({ ...prev, [scopeKey]: true }));
                      } else if (onOpenOverview) {
                        onOpenOverview();
                      } else {
                        setShowAllByScope((prev) => ({ ...prev, [scopeKey]: !prev[scopeKey] }));
                      }
                    }}
                  >
                    {t('mainConv.sup.all')}
                  </button>
                  <button
                    type="button"
                    className="wb-sup-close"
                    data-testid="wb-sup-close"
                    aria-label={t('mainConv.dock.close')}
                    onClick={closeSupPanel}
                  >
                    <IconClose size={14} />
                  </button>
                </div>
              </div>
              {renderPartialFailureAlert()}
              {dockApprovalCards.length === 1 && dockApprovalCards[0]!.kind === 'escalation_approval' ? (
                <div className="wb-sup-detail-body">
                  <EscalationApprovalCard
                    card={dockApprovalCards[0]!}
                    api={api}
                    onChanged={reloadNow}
                    onOpenThread={(targetThreadId) => handleOpenCardThread(targetThreadId)}
                    onResolved={recordEscalationReceipt}
                  />
                </div>
              ) : (
                <div className="wb-sup-list" role="list">
                  {visibleApprovalCards.map((card) => {
                    const row = buildApprovalRowMeta(card);
                    return (
                      <button
                        key={card.id}
                        type="button"
                        role="listitem"
                        className="wb-sup-row"
                        data-testid="wb-sup-row"
                        data-card-id={card.id}
                        data-card-kind={card.kind}
                        onClick={() => setSelectedCardIdByScope((prev) => ({ ...prev, [scopeKey]: card.id }))}
                      >
                        <span className={`wb-sup-dot is-${row.badgeKind}`} aria-hidden="true" />
                        <span className="wb-sup-row-main">
                          <span className="wb-sup-row-title">{row.title}</span>
                          <span className="wb-sup-row-sub">
                            <span className={`wb-sup-sub-badge is-${row.badgeKind}`} aria-hidden="true">
                              {row.badgeKind === 'check' ? '✓' : row.badgeKind === 'question' ? '?' : '!'}
                            </span>
                            <span className="wb-sup-row-sub-text">{row.subtitle}</span>
                          </span>
                        </span>
                        <span className="wb-sup-row-right">
                          <span className="wb-sup-row-status">{row.statusTag}</span>
                          <span className="wb-sup-row-chev" aria-hidden="true">›</span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </>
          ) : (
            renderPartialFailureAlert()
          )}
        </article>
      )}

      {inlineDecision && activeSupPanel === 'in_progress' && (
        <article
          className="wb-sup-card"
          data-testid="wb-sup-progress-card"
          aria-label={t('mainConv.dock.inProgress')}
        >
          <div className="wb-sup-head">
            <span className="wb-sup-head-title">{t('mainConv.dock.inProgress')}</span>
            <div className="wb-sup-head-actions">
              {showActiveSupervision ? (
                <button
                  type="button"
                  className="wb-sup-pill-btn is-supervising"
                  data-testid="wb-sup-toggle-btn"
                  aria-expanded={supScopeOpen}
                  disabled={state.supervisionUi.busy}
                  onClick={() =>
                    setSupScopeOpenByScope((prev) => ({ ...prev, [scopeKey]: !prev[scopeKey] }))
                  }
                >
                  <IconCheck size={12} />
                  <span>{t('mainConv.sup.activeShort')}</span>
                </button>
              ) : (
                <button
                  type="button"
                  className="wb-sup-pill-btn is-primary-soft"
                  data-testid="wb-sup-toggle-btn"
                  disabled={state.supervisionUi.busy}
                  onClick={() => void state.runSupervision('supervise', 'top_bar')}
                >
                  <IconShield size={12} />
                  <span>{state.supervisionUi.busy ? t('mainConv.supervise.running') : t('mainConv.supervise.cta')}</span>
                </button>
              )}
              <button
                type="button"
                className="wb-sup-close"
                data-testid="wb-sup-close"
                aria-label={t('mainConv.dock.close')}
                onClick={closeSupPanel}
              >
                <IconClose size={14} />
              </button>
            </div>
          </div>

          {renderPartialFailureAlert()}

          {(supScopeOpen || !state.globalSupervisionEnabled || (!activePartialFailure && state.supervisionUi.error) || state.supervisionUi.receipt) && (
            <div className="wb-sup-scope-bar" data-testid="wb-sup-scope-bar">
              {!state.globalSupervisionEnabled && (
                <div className="wb-sup-scope-row">
                  <span className="wb-sup-scope-text">{t('mainConv.supervise.statusGlobalOff')}</span>
                  {onOpenGeneralSettings && (
                    <button type="button" className="wb-sup-inline-link" onClick={onOpenGeneralSettings}>
                      {t('mainConv.supervise.openSettings')}
                    </button>
                  )}
                </div>
              )}
              {supScopeOpen && (
                <div className="wb-sup-scope-row">
                  <span className="wb-sup-scope-text">
                    {t('mainConv.supervise.scopeSummary', activeGrantCount, state.eligibleTaskCount)}
                  </span>
                  {(state.hasAnyLoopGrant || state.standingIntent) && (
                    <button
                      type="button"
                      className="wb-sup-inline-link is-danger"
                      data-testid="wb-sup-revoke-btn"
                      disabled={state.supervisionUi.busy}
                      onClick={() => {
                        void state.runSupervision('revoke', 'top_bar');
                        setSupScopeOpenByScope((prev) => ({ ...prev, [scopeKey]: false }));
                      }}
                    >
                      {state.hasAnyLoopGrant ? t('mainConv.supervise.revokeLoop') : t('mainConv.supervise.cancelIntent')}
                    </button>
                  )}
                </div>
              )}
              {!activePartialFailure && state.supervisionUi.error && (
                <p className="main-dock-error" role="alert">{state.supervisionUi.error}</p>
              )}
            </div>
          )}

          <div className="wb-sup-list" role="list">
            {inProgressTasks.length === 0 ? (
              <p className="wb-sup-empty">{t('mainConv.dock.noInProgress')}</p>
            ) : (
              inProgressTasks.map((item) => {
                const agentInfo = agents.find((a) => a.id === item.task.agent);
                const agentLbl = agentInfo?.label ?? item.task.agent;
                const permLbl = taskPermissionLabel(item.task);
                const wsLbl = taskWorkspaceName(item.task);
                return (
                  <button
                    key={item.task.id}
                    type="button"
                    role="listitem"
                    className="wb-sup-row is-task"
                    data-testid="wb-sup-task-row"
                    data-task-id={item.task.id}
                    disabled={!item.task.threadId}
                    onClick={() => item.task.threadId && handleOpenCardThread(item.task.threadId)}
                  >
                    <span className="wb-sup-task-dot" aria-hidden="true" />
                    <span className="wb-sup-row-main">
                      <span className="wb-sup-row-title">{item.task.title}</span>
                      <span className="wb-sup-row-sub">
                        <span className="wb-sup-row-agent">
                          {agentInfo?.icon && (
                            <span className="wb-sup-row-agent-icon" aria-hidden="true">
                              <AgentMark path={agentInfo.icon} size={12} />
                            </span>
                          )}
                          <span>{agentLbl}</span>
                        </span>
                        {permLbl && (
                          <>
                            <span className="wb-sup-row-sep" aria-hidden="true">·</span>
                            <span className="wb-sup-row-perm">{permLbl}</span>
                          </>
                        )}
                        {wsLbl && (
                          <>
                            <span className="wb-sup-row-sep" aria-hidden="true">·</span>
                            <span className="wb-sup-row-sub-text">{wsLbl}</span>
                          </>
                        )}
                      </span>
                    </span>
                    <span className="wb-sup-row-right">
                      <span className="wb-sup-row-status is-muted">{taskStatusLabel(item)}</span>
                      {item.activeGrant && (
                        <span className="wb-sup-grant-chip" data-testid="wb-sup-task-supervised">
                          <IconCheck size={10} />
                          <span>{t('mainConv.sup.activeShort')}</span>
                        </span>
                      )}
                      {item.task.threadId && <span className="wb-sup-row-chev" aria-hidden="true">↗</span>}
                    </span>
                  </button>
                );
              })
            )}
          </div>

          {doneTasks.length > 0 && (
            <div className="wb-sup-done-section">
              <button
                type="button"
                className="wb-sup-done-toggle"
                data-testid="wb-sup-done-toggle"
                aria-expanded={doneExpanded}
                onClick={() => setDoneOpenByScope((prev) => ({ ...prev, [scopeKey]: !prev[scopeKey] }))}
              >
                <span>{t('mainConv.sup.doneCount', doneTasks.length)}</span>
                <span aria-hidden="true">{doneExpanded ? '⌄' : '›'}</span>
              </button>
              {doneExpanded && (
                <div className="wb-sup-done-list">
                  {doneTasks.map((item) => {
                    const agentInfo = agents.find((a) => a.id === item.task.agent);
                    const agentLbl = agentInfo?.label ?? item.task.agent;
                    return (
                      <button
                        key={item.task.id}
                        type="button"
                        className="wb-sup-done-row"
                        disabled={!item.task.threadId}
                        onClick={() => item.task.threadId && handleOpenCardThread(item.task.threadId)}
                      >
                        <span className="wb-sup-done-dot" aria-hidden="true" />
                        <span className="wb-sup-done-title">{item.task.title}</span>
                        <span className="wb-sup-done-agent">
                          {agentInfo?.icon && <AgentMark path={agentInfo.icon} size={11} />}
                          <span>{agentLbl}</span>
                        </span>
                        {item.task.threadId && <span className="wb-sup-row-chev" aria-hidden="true">↗</span>}
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </article>
      )}

      {inlineDecision && activeSupPanel === 'unseen_done' && (
        <article
          className="wb-sup-card"
          data-testid="wb-sup-unseen-done-card"
          aria-label={t('mainConv.dock.unseenDone')}
        >
          <div className="wb-sup-head">
            <span className="wb-sup-head-title">{t('mainConv.dock.unseenDone')}</span>
            <div className="wb-sup-head-actions">
              <button
                type="button"
                className="wb-sup-close"
                data-testid="wb-sup-close"
                aria-label={t('mainConv.dock.close')}
                onClick={closeSupPanel}
              >
                <IconClose size={14} />
              </button>
            </div>
          </div>
          <div className="wb-sup-list" role="list">
            {unseenDoneTasks.length === 0 ? (
              <p className="wb-sup-empty">{t('mainConv.dock.noUnseenDone')}</p>
            ) : (
              unseenDoneTasks.map((item) => {
                const agentInfo = agents.find((a) => a.id === item.task.agent);
                const agentLbl = agentInfo?.label ?? item.task.agent;
                const summary = cleanReadableSummary(item.task.resultSummary);
                return (
                  <div
                    key={item.task.id}
                    role="listitem"
                    className="wb-sup-row is-task is-unseen-done"
                    data-testid="wb-sup-unseen-row"
                    data-task-id={item.task.id}
                  >
                    <button
                      type="button"
                      className="wb-sup-unseen-hit"
                      disabled={!item.task.threadId}
                      onClick={() =>
                        item.task.threadId &&
                        handleOpenCardThread(item.task.threadId, null, {
                          taskId: item.task.id,
                          settledAt: item.task.settledAt || item.task.updatedAt,
                        })
                      }
                    >
                      <span className={`loop-inline-dot is-${item.tone}`} aria-hidden="true" />
                      <span className="wb-sup-row-main">
                        <span className="wb-sup-row-title">{item.task.title}</span>
                        <span className="wb-sup-row-sub">
                          <span className="wb-sup-row-agent">
                            {agentInfo?.icon && (
                              <span className="wb-sup-row-agent-icon" aria-hidden="true">
                                <AgentMark path={agentInfo.icon} size={12} />
                              </span>
                            )}
                            <span>{agentLbl}</span>
                          </span>
                          {summary && (
                            <>
                              <span className="wb-sup-row-sep" aria-hidden="true">·</span>
                              <span className="wb-sup-row-sub-text">{summary}</span>
                            </>
                          )}
                        </span>
                      </span>
                      <span className="wb-sup-row-right">
                        <span className="wb-sup-row-status is-unseen">{taskStatusLabel(item)}</span>
                        {item.task.threadId && <span className="wb-sup-row-chev" aria-hidden="true">↗</span>}
                      </span>
                    </button>
                    {item.isReviewing && (
                      <button
                        type="button"
                        className="wb-sup-pill-btn is-supervising wb-sup-unseen-accept"
                        data-testid="wb-sup-unseen-accept"
                        disabled={approvalBusySet.has(`accept:${item.task.id}`)}
                        onClick={() =>
                          void runScopedApprovalAction(`accept:${item.task.id}`, () =>
                            api.stewardReviewTask(item.task.id, { verdict: 'accepted' }),
                          )
                        }
                      >
                        {t('mainConv.dock.acceptReview')}
                      </button>
                    )}
                  </div>
                );
              })
            )}
          </div>
        </article>
      )}

      {inlineDecision && activeSupPanel === 'done' && (
        <article
          className="wb-sup-card"
          data-testid="wb-sup-done-card"
          aria-label={t('mainConv.dock.done')}
        >
          <div className="wb-sup-head">
            <span className="wb-sup-head-title">{t('mainConv.dock.done')}</span>
            <div className="wb-sup-head-actions">
              <button
                type="button"
                className="wb-sup-close"
                data-testid="wb-sup-close"
                aria-label={t('mainConv.dock.close')}
                onClick={closeSupPanel}
              >
                <IconClose size={14} />
              </button>
            </div>
          </div>
          <div className="wb-sup-list" role="list">
            {doneTasks.length === 0 ? (
              <p className="wb-sup-empty">{t('mainConv.dock.noDone')}</p>
            ) : (
              doneTasks.map((item) => {
                const agentInfo = agents.find((a) => a.id === item.task.agent);
                const agentLbl = agentInfo?.label ?? item.task.agent;
                return (
                  <button
                    key={item.task.id}
                    type="button"
                    role="listitem"
                    className="wb-sup-row is-task"
                    data-testid="wb-sup-done-row"
                    data-task-id={item.task.id}
                    disabled={!item.task.threadId}
                    onClick={() => item.task.threadId && handleOpenCardThread(item.task.threadId)}
                  >
                    <span className={`loop-inline-dot is-${item.tone}`} aria-hidden="true" />
                    <span className="wb-sup-row-main">
                      <span className="wb-sup-row-title">{item.task.title}</span>
                      <span className="wb-sup-row-sub">
                        <span className="wb-sup-row-agent">
                          {agentInfo?.icon && (
                            <span className="wb-sup-row-agent-icon" aria-hidden="true">
                              <AgentMark path={agentInfo.icon} size={12} />
                            </span>
                          )}
                          <span>{agentLbl}</span>
                        </span>
                      </span>
                    </span>
                    <span className="wb-sup-row-right">
                      <span className={`wb-sup-row-status${item.tone === 'error' ? ' is-error' : ' is-muted'}`}>
                        {taskStatusLabel(item)}
                      </span>
                      {item.task.threadId && <span className="wb-sup-row-chev" aria-hidden="true">↗</span>}
                    </span>
                  </button>
                );
              })
            )}
          </div>
        </article>
      )}

      {inlineDecision && (
        <div className="wb-sup-pills" data-testid="wb-sup-pills" role="tablist" aria-label={t('mainConv.dock.label')}>
          {approvalCards.length > 0 && (
            <button
              type="button"
              role="tab"
              aria-selected={activeSupPanel === 'approvals'}
              className={`wb-sup-pill is-needs${activeSupPanel === 'approvals' ? ' is-active' : ''}`}
              data-testid="wb-pill-approvals"
              onClick={() => selectSupPanel('approvals')}
            >
              {t('mainConv.sup.pillNeeds', approvalCards.length)}
            </button>
          )}
          <button
            type="button"
            role="tab"
            aria-selected={activeSupPanel === 'in_progress'}
            className={`wb-sup-pill is-progress${activeSupPanel === 'in_progress' ? ' is-active' : ''}`}
            data-testid="wb-pill-in-progress"
            onClick={() => selectSupPanel('in_progress')}
          >
            {showActiveSupervision && inProgressTasks.length > 0 && (
              <span className="wb-sup-pill-dot" aria-hidden="true" />
            )}
            <span>
              {inProgressTasks.length > 0
                ? t('mainConv.sup.pillInProgress', inProgressTasks.length)
                : t('mainConv.dock.inProgress')}
            </span>
          </button>
          {unseenDoneTasks.length > 0 && (
            <button
              type="button"
              role="tab"
              aria-selected={activeSupPanel === 'unseen_done'}
              className={`wb-sup-pill is-unseen${activeSupPanel === 'unseen_done' ? ' is-active' : ''}`}
              data-testid="wb-pill-unseen-done"
              onClick={() => selectSupPanel('unseen_done')}
            >
              <span className="wb-sup-unseen-dot" aria-hidden="true" />
              <span>{t('mainConv.sup.pillUnseenDone', unseenDoneTasks.length)}</span>
            </button>
          )}
          {doneTasks.length > 0 && (
            <button
              type="button"
              role="tab"
              aria-selected={activeSupPanel === 'done'}
              className={`wb-sup-pill is-done${activeSupPanel === 'done' ? ' is-active' : ''}`}
              data-testid="wb-pill-done"
              onClick={() => selectSupPanel('done')}
            >
              <span>{t('mainConv.sup.pillDone', doneTasks.length)}</span>
            </button>
          )}
        </div>
      )}

      {!inlineDecision && dockApprovalCards.length > 0 && openTab !== 'approvals' && (
        <div className="main-dock-alert" role="status" data-testid="main-dock-approval-banner">
          <span className="main-dock-alert-dot" aria-hidden="true" />
          <span className="main-dock-alert-text">
            <strong>{t('mainConv.dock.approvalBanner', dockApprovalCards.length)}</strong>
            {firstApprovalLabel && (
              <span className="main-dock-alert-detail">{' · '}{firstApprovalLabel}</span>
            )}
          </span>
          <button
            type="button"
            className="main-dock-link-btn is-primary"
            data-testid="main-dock-banner-action"
            onClick={() => setOpenTab('approvals')}
          >
            {t('mainConv.dock.handleNow')}
          </button>
        </div>
      )}

      {!inlineDecision && openTab && (
        <div className="main-dock-tray" data-testid={`main-dock-tray-${openTab}`}>
          <div className="main-dock-tray-head">
            <span className="main-dock-tray-title">
              {openTab === 'approvals'
                ? t('mainConv.dock.approvals')
                : openTab === 'dispatch'
                  ? t('mainConv.dock.inProgress')
                  : openTab === 'done'
                    ? t('mainConv.dock.done')
                    : t('mainConv.dock.todos')}
            </span>
            <span className="main-dock-tray-head-actions">
              {(openTab === 'dispatch' || openTab === 'done') && (
                <button
                  type="button"
                  className={`main-dock-link-btn${currentDispatch.formOpen ? ' is-primary' : ''}`}
                  data-testid="main-dock-toggle-dispatch-form"
                  aria-expanded={currentDispatch.formOpen}
                  onClick={() => {
                    if (openTab !== 'dispatch') setOpenTab('dispatch');
                    updateDispatchScope(scopeKey, (prev) => ({
                      ...prev,
                      formOpen: openTab !== 'dispatch' ? true : !prev.formOpen,
                      error: null,
                    }));
                  }}
                >
                  <IconPlus size={12} />
                  <span>{t('mainConv.dock.manualDispatch')}</span>
                </button>
              )}
              <button
                type="button"
                className="main-dock-close"
                aria-label={t('mainConv.dock.close')}
                onClick={() => setOpenTab(null)}
              >
                <IconClose size={14} />
              </button>
            </span>
          </div>

          <div className="main-dock-tray-body">
            {openTab === 'approvals' && (
              <div className="main-dock-approvals">
                {currentApproval.notice && (
                  <p className="main-dock-note" role="status">{currentApproval.notice}</p>
                )}
                {currentApproval.error && (
                  <p className="main-dock-error" role="alert">{currentApproval.error}</p>
                )}
                {dockApprovalCards.length === 0 ? (
                  <p className="main-dock-empty">{t('mainConv.dock.noApprovals')}</p>
                ) : (
                  <div className="main-dock-card-list">
                    {dockApprovalCards.map((card) => {
                      if (card.kind === 'thread_approval') {
                        const isSelfThread = card.threadId === thread.id;
                        const busy = approvalBusySet.has(card.approvalId);
                        return (
                          <article
                            key={card.id}
                            className="main-dock-card"
                            data-approval-id={card.approvalId}
                            data-child-thread-id={card.threadId}
                          >
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{cleanCardDisplayText(card.title)}</span>
                              {!isSelfThread && (
                                <button
                                  type="button"
                                  className="main-dock-child-link"
                                  data-testid="main-dock-open-approval-thread"
                                  onClick={() => handleOpenCardThread(card.threadId)}
                                >
                                  {card.threadTitle} ↗
                                </button>
                              )}
                            </div>
                            <div className="main-dock-card-actions">
                              {card.options.map((opt) => (
                                <button
                                  key={opt.optionId}
                                  type="button"
                                  className={`main-dock-action-btn${opt.kind.startsWith('allow') ? ' is-primary' : ''}`}
                                  disabled={busy}
                                  onClick={() =>
                                    void runScopedApprovalAction(card.approvalId, () =>
                                      api.decide(card.approvalId, { optionId: opt.optionId }),
                                    )
                                  }
                                >
                                  {opt.name}
                                </button>
                              ))}
                            </div>
                          </article>
                        );
                      }
                      if (card.kind === 'thread_input') {
                        const isSelfThread = card.threadId === thread.id;
                        return (
                          <article key={card.id} className="main-dock-card" data-child-thread-id={card.threadId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{cleanCardDisplayText(card.title)}</span>
                              <span className="main-dock-pill is-waiting">
                                {isSelfThread ? t('mainConv.decision.currentThreadSource') : card.threadTitle}
                              </span>
                            </div>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                onClick={() => handleOpenCardThread(card.threadId)}
                              >
                                {isSelfThread ? t('mainConv.dock.replyInThread') : `${t('mainConv.dock.goHandle')} ↗`}
                              </button>
                            </div>
                          </article>
                        );
                      }
                      if (card.kind === 'plan_approval') {
                        const busyKey = `plan:${card.planId}`;
                        const busy = approvalBusySet.has(busyKey);
                        return (
                          <article key={card.id} className="main-dock-card">
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{cleanCardDisplayText(card.title)}</span>
                              <span className="main-dock-pill is-waiting">
                                {card.ownerSteps.join(' · ') || t('mainConv.dock.status.waiting')}
                              </span>
                            </div>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                disabled={busy || dispatchBlocked}
                                onClick={() =>
                                  void runScopedApprovalAction(busyKey, () => api.stewardApprovePlan(card.planId))
                                }
                              >
                                {t('mainConv.dock.approve')}
                              </button>
                              <button
                                type="button"
                                className="main-dock-action-btn"
                                disabled={busy}
                                onClick={() =>
                                  void runScopedApprovalAction(busyKey, () => api.stewardRejectPlan(card.planId))
                                }
                              >
                                {t('common.cancel')}
                              </button>
                            </div>
                          </article>
                        );
                      }
                      if (card.kind === 'review_escalated') {
                        const isSelfThread = Boolean(card.threadId && card.threadId === thread.id);
                        const busyKey = `review:${card.taskId}`;
                        const busy = approvalBusySet.has(busyKey);
                        return (
                          <article key={card.id} className="main-dock-card" data-task-id={card.taskId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{cleanCardDisplayText(card.title)}</span>
                              {card.threadId && !isSelfThread && (
                                <button
                                  type="button"
                                  className="main-dock-child-link"
                                  onClick={() => handleOpenCardThread(card.threadId!)}
                                >
                                  {t('mainConv.dock.openChild')} ↗
                                </button>
                              )}
                            </div>
                            <p className="main-dock-task-summary">{cleanCardDisplayText(card.summary)}</p>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                disabled={busy}
                                onClick={() =>
                                  void runScopedApprovalAction(busyKey, () =>
                                    api.stewardReviewTask(card.taskId, { action: 'accept' }),
                                  )
                                }
                              >
                                {t('mainConv.dock.acceptReview')}
                              </button>
                              <button
                                type="button"
                                className="main-dock-action-btn"
                                disabled={busy}
                                onClick={() =>
                                  void runScopedApprovalAction(busyKey, () =>
                                    api.stewardReviewTask(card.taskId, { action: 'rework' }),
                                  )
                                }
                              >
                                {t('mainConv.dock.reworkReview')}
                              </button>
                            </div>
                          </article>
                        );
                      }
                      if (card.kind === 'free_text_question') {
                        const isSelfThread = card.threadId === thread.id;
                        const busyKey = `question:${card.threadId}`;
                        const busy = approvalBusySet.has(busyKey);
                        return (
                          <article key={card.id} className="main-dock-card" data-child-thread-id={card.threadId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{cleanCardDisplayText(card.question)}</span>
                              <span className="main-dock-pill is-waiting">
                                {isSelfThread ? t('mainConv.decision.currentThreadSource') : card.threadTitle}
                              </span>
                            </div>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                onClick={() => handleOpenCardThread(card.threadId, card.turnId)}
                              >
                                {isSelfThread ? t('mainConv.dock.replyInThread') : `${t('mainConv.dock.goHandle')} ↗`}
                              </button>
                              <button
                                type="button"
                                className="main-dock-action-btn"
                                disabled={busy}
                                onClick={() =>
                                  void runScopedApprovalAction(busyKey, () =>
                                    api.stewardDismissFreeTextQuestion(card.threadId),
                                  )
                                }
                              >
                                {t('app.dismiss')}
                              </button>
                            </div>
                          </article>
                        );
                      }
                      if (card.kind === 'supervision_alert') {
                        const isSelfThread = card.threadId === thread.id;
                        const busyKey = `alert:${card.threadId}`;
                        const busy = approvalBusySet.has(busyKey);
                        return (
                          <article key={card.id} className="main-dock-card" data-child-thread-id={card.threadId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{cleanCardDisplayText(card.summary)}</span>
                              <span className="main-dock-pill is-error">
                                {isSelfThread ? t('mainConv.decision.currentThreadSource') : card.threadTitle}
                              </span>
                            </div>
                            {card.detail && <p className="main-dock-task-summary">{cleanCardDisplayText(card.detail)}</p>}
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                onClick={() => handleOpenCardThread(card.threadId, card.turnId)}
                              >
                                {isSelfThread ? t('mainConv.dock.viewInThread') : `${t('mainConv.dock.openChild')} ↗`}
                              </button>
                              <button
                                type="button"
                                className="main-dock-action-btn"
                                disabled={busy}
                                onClick={() =>
                                  void runScopedApprovalAction(busyKey, () =>
                                    api.stewardDismissAlert(card.threadId),
                                  )
                                }
                              >
                                {t('app.dismiss')}
                              </button>
                            </div>
                          </article>
                        );
                      }
                      if (card.kind === 'escalation_approval') {
                        return (
                          <EscalationApprovalCard
                            key={card.id}
                            card={card}
                            api={api}
                            onChanged={reloadNow}
                            onOpenThread={(targetThreadId) => handleOpenCardThread(targetThreadId)}
                            onResolved={recordEscalationReceipt}
                          />
                        );
                      }
                      if (card.kind === 'core_action_proposal') {
                        return (
                          <CoreActionProposalCard
                            key={card.id}
                            proposal={toCoreActionProposal(card)}
                            token={token}
                            onChanged={reloadNow}
                            onOpenGoal={onOpenGoal}
                            onDismiss={(proposalId) =>
                              runScopedApprovalAction(`proposal:${proposalId}`, () =>
                                api.stewardDismissCoreAction(proposalId),
                              )
                            }
                          />
                        );
                      }
                      return null;
                    })}
                  </div>
                )}
              </div>
            )}

            {openTab === 'dispatch' && (
              <div className="main-dock-dispatch">
                {currentDispatch.formOpen && renderDispatchForm()}

                {activeTasksInDispatchTab.length === 0 ? (
                  <p className="main-dock-empty">{t('mainConv.dock.noInProgress')}</p>
                ) : (
                  <ul className="main-dock-task-list">
                    {activeTasksInDispatchTab.map(renderTaskRow)}
                  </ul>
                )}
              </div>
            )}

            {openTab === 'done' && (
              <div className="main-dock-dispatch">
                {doneTasks.length === 0 ? (
                  <p className="main-dock-empty">{t('mainConv.dock.noDone')}</p>
                ) : (
                  <ul className="main-dock-task-list">
                    {doneTasks.map(renderTaskRow)}
                  </ul>
                )}
              </div>
            )}

            {openTab === 'todos' && (
              <div className="main-dock-todos">
                <GoalTasks
                  key={goalId}
                  token={token}
                  goalId={goalId}
                  refreshKey={todoRefreshKey}
                  readOnly={false}
                  onChanged={() => {
                    setTodoRefreshKey((n) => n + 1);
                    onChanged();
                  }}
                />
              </div>
            )}
          </div>
        </div>
      )}

      {!inlineDecision && (
        <div className="main-dock-strip">
          <div className="main-dock-capsules" role="tablist" aria-label={t('mainConv.dock.label')}>
            <button
              ref={(el) => { tabRefs.current.approvals = el; }}
              type="button"
              role="tab"
              aria-selected={openTab === 'approvals'}
              className={`main-dock-capsule${openTab === 'approvals' ? ' active' : ''}${approvalCards.length > 0 ? ' has-attention' : ''}`}
              data-testid="main-dock-tab-approvals"
              onClick={() => toggleTab('approvals')}
            >
              <span
                className={`main-dock-cap-dot ${approvalCards.length > 0 ? 'is-att' : 'is-idle'}`}
                aria-hidden="true"
              />
              <span>{t('mainConv.dock.approvals')}</span>
              {approvalCards.length > 0 && (
                <span className="main-dock-count is-attention">{approvalCards.length}</span>
              )}
            </button>

            <button
              ref={(el) => { tabRefs.current.dispatch = el; }}
              type="button"
              role="tab"
              aria-selected={openTab === 'dispatch'}
              className={`main-dock-capsule${openTab === 'dispatch' ? ' active' : ''}`}
              data-testid="main-dock-tab-dispatch"
              onClick={() => toggleTab('dispatch')}
            >
              {inProgressTasks.length > 0 && (
                <svg className="main-dock-cap-arc" viewBox="0 0 12 12" fill="none" aria-hidden="true">
                  <path d="M2.2 6.6A4 4 0 0 0 6.8 9.8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" />
                </svg>
              )}
              <span>{t('mainConv.dock.inProgress')}</span>
              {inProgressTasks.length > 0 && (
                <span className="main-dock-count is-live">{inProgressTasks.length}</span>
              )}
            </button>

            <button
              ref={(el) => { tabRefs.current.done = el; }}
              type="button"
              role="tab"
              aria-selected={openTab === 'done'}
              className={`main-dock-capsule${openTab === 'done' ? ' active' : ''}`}
              data-testid="main-dock-tab-done"
              onClick={() => toggleTab('done')}
            >
              {doneTasks.length > 0 && (
                <span className="main-dock-cap-dot is-moss" aria-hidden="true" />
              )}
              <span>{t('mainConv.dock.done')}</span>
              {doneTasks.length > 0 && <span className="main-dock-count">{doneTasks.length}</span>}
            </button>

            <button
              ref={(el) => { tabRefs.current.todos = el; }}
              type="button"
              role="tab"
              aria-selected={openTab === 'todos'}
              className={`main-dock-capsule${openTab === 'todos' ? ' active' : ''}`}
              data-testid="main-dock-tab-todos"
              onClick={() => toggleTab('todos')}
            >
              <span>{t('mainConv.dock.todos')}</span>
              {openTodosCount !== null && openTodosCount > 0 && (
                <span className="main-dock-count">{openTodosCount}</span>
              )}
            </button>
          </div>
        </div>
      )}
    </section>
  );
}

export interface LoopPatrolCardProps {
  state: LoopMatterState;
}

/** In-conversation collapsible supervision patrol summary card showing recent patrol events and grant scope. */
export function LoopPatrolCard({ state }: LoopPatrolCardProps) {
  const [expanded, setExpanded] = useState(false);
  const bodyId = useId();
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const events = state.loopRecentEvents;
  const receipt = state.supervisionUi.receipt;
  const activeGrantCount = state.activeGrantsByTaskId.size;

  useEffect(() => {
    if (!expanded) resetPatrolSummaryScroll(bodyRef.current);
  }, [expanded]);

  const lines = useMemo(() => {
    const out: string[] = [];
    for (const ev of events) {
      const text = cleanReadableSummary(ev.detail) || ev.detail.trim();
      if (text) out.push(text);
    }
    if (out.length === 0 && receipt) {
      out.push(
        receipt.mode === 'revoke'
          ? t('mainConv.supervise.receiptRevoked', receipt.revokedTaskIds.length)
          : t(
              'mainConv.supervise.receiptActiveScoped',
              receipt.activeGrantCount,
              receipt.eligibleTaskCount,
              receipt.grantedTaskIds.length,
              receipt.alreadyGrantedTaskIds.length,
            ),
      );
    }
    return out;
  }, [events, receipt]);

  if (lines.length === 0) return null;
  const previewLines = expanded ? lines : lines.slice(0, 2);

  return (
    <div className="wb-patrol-wrap">
      <aside className="wb-patrol-card" data-testid="wb-patrol-card" aria-label={t('mainConv.patrol.tag')}>
        <div className="wb-patrol-head">
          <div className="wb-patrol-head-meta">
            <span className="wb-patrol-tag">{t('mainConv.patrol.tag')}</span>
          </div>
          <button
            type="button"
            className="wb-patrol-toggle"
            data-testid="wb-patrol-toggle"
            aria-expanded={expanded}
            aria-controls={bodyId}
            onClick={() => setExpanded((v) => !v)}
          >
            <span>{expanded ? t('mainConv.patrol.collapse') : t('mainConv.patrol.expand')}</span>
            <span className={`wb-patrol-toggle-chev${expanded ? ' is-open' : ''}`} aria-hidden="true">
              <IconChevron size={12} open />
            </span>
          </button>
        </div>
        <div
          id={bodyId}
          ref={bodyRef}
          className={`wb-patrol-body${expanded ? ' is-expanded' : ''}`}
          onBlur={() => {
            if (!expanded) resetPatrolSummaryScroll(bodyRef.current);
          }}
        >
          {previewLines.map((line, idx) => (
            <p key={idx} className="wb-patrol-line">
              {`${idx + 1}. ${line}`}
            </p>
          ))}
          {expanded && (activeGrantCount > 0 || state.standingIntent) && (
            <p className="wb-patrol-meta">
              {t('mainConv.supervise.scopeSummary', activeGrantCount, state.eligibleTaskCount)}
            </p>
          )}
        </div>
      </aside>
    </div>
  );
}
