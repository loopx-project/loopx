import { useEffect, useMemo, useRef, useState } from 'react';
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
  cleanReadableSummary,
  filterMainDockApprovalCards,
  useLoopMatterState,
  type ClassifiedLoopTask,
  type LoopMatterState,
} from '../loopx/supervision';
import { GoalTasks } from './GoalTasks';
import { CoreActionProposalCard } from './StewardInlineCards';
import { IconClose, IconPlus } from './icons';

export { filterMainDockApprovalCards };

export type MainDockTab = 'approvals' | 'dispatch' | 'done' | 'todos';

export interface MainConversationDockProps {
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
  onOpenThread: (threadId: string) => void;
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
  onOpenThread,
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
  const setOpenTab = (next: MainDockTab | null | ((cur: MainDockTab | null) => MainDockTab | null)) => {
    const resolved = typeof next === 'function' ? next(openTab) : next;
    if (onOpenTabChange) onOpenTabChange(resolved);
    else setUncontrolledOpenTab(resolved);
  };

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
  const waitingTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'needs_you'),
    [classifiedTasks],
  );
  const doneTasks = useMemo(
    () => classifiedTasks.filter((item) => item.bucket === 'done'),
    [classifiedTasks],
  );
  const openTodosCount = attention ? attention.userTodos.open + attention.agentTodos.open : null;

  const firstApprovalCard = approvalCards[0] ?? null;
  const firstApprovalLabel = useMemo(() => {
    if (!firstApprovalCard) return null;
    if (firstApprovalCard.kind === 'thread_approval' || firstApprovalCard.kind === 'thread_input') {
      return `${firstApprovalCard.threadTitle}：${firstApprovalCard.title}`;
    }
    if (firstApprovalCard.kind === 'free_text_question') {
      return `${firstApprovalCard.threadTitle}：${firstApprovalCard.question}`;
    }
    if (firstApprovalCard.kind === 'supervision_alert') {
      return `${firstApprovalCard.threadTitle}：${firstApprovalCard.summary}`;
    }
    if (firstApprovalCard.kind === 'core_action_proposal') {
      return firstApprovalCard.summary;
    }
    if (firstApprovalCard.kind === 'followup_due') {
      return firstApprovalCard.prompt;
    }
    return firstApprovalCard.title;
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
    if (!objective || currentDispatch.busy) return;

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
                onClick={() => onOpenThread(task.threadId!)}
              >
                {t('mainConv.dock.openChild')} ↗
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

  return (
    <section
      className="main-dock"
      data-goal-id={goalId}
      data-thread-id={thread.id}
      aria-label={t('mainConv.dock.label')}
    >
      {approvalCards.length > 0 && openTab !== 'approvals' && (
        <div className="main-dock-alert" role="status" data-testid="main-dock-approval-banner">
          <span className="main-dock-alert-dot" aria-hidden="true" />
          <span className="main-dock-alert-text">
            <strong>{t('mainConv.dock.approvalBanner', approvalCards.length)}</strong>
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

      {openTab && (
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
                {approvalCards.length === 0 ? (
                  <p className="main-dock-empty">{t('mainConv.dock.noApprovals')}</p>
                ) : (
                  <div className="main-dock-card-list">
                    {approvalCards.map((card) => {
                      if (card.kind === 'thread_approval') {
                        const busy = approvalBusySet.has(card.approvalId);
                        return (
                          <article
                            key={card.id}
                            className="main-dock-card"
                            data-approval-id={card.approvalId}
                            data-child-thread-id={card.threadId}
                          >
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{card.title}</span>
                              <button
                                type="button"
                                className="main-dock-child-link"
                                data-testid="main-dock-open-approval-thread"
                                onClick={() => onOpenThread(card.threadId)}
                              >
                                {card.threadTitle} ↗
                              </button>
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
                        return (
                          <article key={card.id} className="main-dock-card" data-child-thread-id={card.threadId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{card.title}</span>
                              <span className="main-dock-pill is-waiting">{card.threadTitle}</span>
                            </div>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                onClick={() => onOpenThread(card.threadId)}
                              >
                                {t('mainConv.dock.goHandle')} ↗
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
                              <span className="main-dock-card-title">{card.title}</span>
                              <span className="main-dock-pill is-waiting">
                                {card.ownerSteps.join(' · ') || t('mainConv.dock.status.waiting')}
                              </span>
                            </div>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                disabled={busy}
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
                        const busyKey = `review:${card.taskId}`;
                        const busy = approvalBusySet.has(busyKey);
                        return (
                          <article key={card.id} className="main-dock-card" data-task-id={card.taskId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{card.title}</span>
                              {card.threadId && (
                                <button
                                  type="button"
                                  className="main-dock-child-link"
                                  onClick={() => onOpenThread(card.threadId!)}
                                >
                                  {t('mainConv.dock.openChild')} ↗
                                </button>
                              )}
                            </div>
                            <p className="main-dock-task-summary">{card.summary}</p>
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
                        const busyKey = `question:${card.threadId}`;
                        const busy = approvalBusySet.has(busyKey);
                        return (
                          <article key={card.id} className="main-dock-card" data-child-thread-id={card.threadId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{card.question}</span>
                              <span className="main-dock-pill is-waiting">{card.threadTitle}</span>
                            </div>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                onClick={() => onOpenThread(card.threadId)}
                              >
                                {t('mainConv.dock.goHandle')} ↗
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
                        const busyKey = `alert:${card.threadId}`;
                        const busy = approvalBusySet.has(busyKey);
                        return (
                          <article key={card.id} className="main-dock-card" data-child-thread-id={card.threadId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{card.summary}</span>
                              <span className="main-dock-pill is-error">{card.threadTitle}</span>
                            </div>
                            {card.detail && <p className="main-dock-task-summary">{card.detail}</p>}
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                onClick={() => onOpenThread(card.threadId)}
                              >
                                {t('mainConv.dock.openChild')} ↗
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
                {currentDispatch.formOpen && (
                  <form
                    className="main-dock-dispatch-form"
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
                        disabled={currentDispatch.busy || !currentDispatch.text.trim()}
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
                )}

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
    </section>
  );
}
