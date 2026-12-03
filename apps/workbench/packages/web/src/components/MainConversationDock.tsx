import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ApiError,
  type AgentInfo,
  type Api,
  type StewardInlineCard,
  type StewardSurfaceSnapshot,
  type StewardTaskPermissionMode,
  type StewardTaskRecord,
  type Thread,
} from '../api';
import { t } from '../i18n';
import type { CoreActionProposal } from '../loopx/actions';
import { goalOf } from '../loopx/launch';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import { GoalTasks } from './GoalTasks';
import { CoreActionProposalCard } from './StewardInlineCards';
import { IconAgents, IconCheck, IconClose, IconList, IconShield, LooMark } from './icons';

export type MainDockTab = 'approvals' | 'dispatch' | 'todos';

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
  onOpenThread: (threadId: string) => void;
  onOpenGoal?: (goalId: string) => void;
  onChanged: () => void;
}

const ACTIONABLE_KINDS = new Set<StewardInlineCard['kind']>([
  'thread_approval',
  'thread_input',
  'plan_approval',
  'core_action_proposal',
]);

export function filterMainDockApprovalCards(surface: StewardSurfaceSnapshot | null): StewardInlineCard[] {
  if (!surface) return [];
  return surface.inlineCards.filter((card) => ACTIONABLE_KINDS.has(card.kind));
}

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

function dispatchStatusTone(status: string, waiting: boolean): 'waiting' | 'running' | 'done' | 'error' | 'muted' {
  if (waiting || status === 'awaiting_approval') return 'waiting';
  if (status === 'running' || status === 'queued_workspace') return 'running';
  if (status === 'failed') return 'error';
  if (status === 'cancelled' || status === 'user_intervened') return 'muted';
  return 'done';
}

function dispatchStatusLabel(status: StewardTaskRecord['status'], waiting: boolean): string {
  if (waiting) return t('mainConv.dock.status.waiting');
  return t(`mainConv.dock.status.${status}`);
}

export function MainConversationDock({
  api,
  token,
  thread,
  goalId,
  agents,
  threads,
  goal,
  attention,
  refreshTick,
  onOpenThread,
  onOpenGoal,
  onChanged,
}: MainConversationDockProps) {
  const scopeKey = `${thread.id}:${goalId}`;
  const scopeRef = useRef(scopeKey);
  scopeRef.current = scopeKey;

  const [openTab, setOpenTab] = useState<MainDockTab | null>(null);
  const [surface, setSurface] = useState<StewardSurfaceSnapshot | null>(null);
  const [tasks, setTasks] = useState<StewardTaskRecord[]>([]);
  const [localReload, setLocalReload] = useState(0);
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

  const [dispatchAgent, setDispatchAgent] = useState(defaultAgentId);
  const [dispatchPerm, setDispatchPerm] = useState<StewardTaskPermissionMode>('auto_edit');
  const [dispatchText, setDispatchText] = useState('');
  const [dispatching, setDispatching] = useState(false);
  const [dispatchError, setDispatchError] = useState<string | null>(null);
  const [approvalBusyIds, setApprovalBusyIds] = useState<ReadonlySet<string>>(() => new Set());
  const [approvalNotice, setApprovalNotice] = useState<string | null>(null);
  const [approvalError, setApprovalError] = useState<string | null>(null);

  const pendingRequestRef = useRef<{ key: string; id: string } | null>(null);

  useEffect(() => {
    if (!fallbackAgents.some((a) => a.id === dispatchAgent)) {
      setDispatchAgent(defaultAgentId);
    }
  }, [fallbackAgents, dispatchAgent, defaultAgentId]);

  // Reset matter-local state immediately when switching between matters to prevent cross-matter flicker or leakage.
  useEffect(() => {
    setSurface(null);
    setTasks([]);
    setDispatchText('');
    setDispatchError(null);
    setApprovalNotice(null);
    setApprovalError(null);
    setApprovalBusyIds(new Set());
    pendingRequestRef.current = null;
  }, [scopeKey]);

  useEffect(() => {
    if (api.demo) return;
    const expectedScope = scopeKey;
    const ctrl = new AbortController();
    Promise.all([
      api.stewardSurface({ goalId, parentThreadId: thread.id, signal: ctrl.signal }).catch(() => null),
      api.stewardTasks({ goalId, parentThreadId: thread.id, limit: 50 }, ctrl.signal).catch(() => null),
    ]).then(([nextSurface, nextTasks]) => {
      if (ctrl.signal.aborted || scopeRef.current !== expectedScope) return;
      if (nextSurface) setSurface(nextSurface);
      if (nextTasks) setTasks(nextTasks.tasks);
    });
    return () => ctrl.abort();
  }, [api, goalId, thread.id, scopeKey, refreshTick, localReload]);

  // Esc closes the open dock tray without stopping an active turn in the composer.
  useEffect(() => {
    if (!openTab || typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpenTab(null);
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [openTab]);

  const reloadNow = useCallback(() => {
    setLocalReload((n) => n + 1);
    onChanged();
  }, [onChanged]);

  const approvalCards = useMemo(() => filterMainDockApprovalCards(surface), [surface]);
  const approvalThreadIds = useMemo(() => {
    const ids = new Set<string>();
    for (const card of approvalCards) {
      if (card.kind === 'thread_approval' || card.kind === 'thread_input') {
        ids.add(card.threadId);
      }
    }
    return ids;
  }, [approvalCards]);
  const threadById = useMemo(() => new Map(threads.map((item) => [item.id, item])), [threads]);

  const runningCount = useMemo(
    () => tasks.filter((item) => item.status === 'running' || item.status === 'queued_workspace').length,
    [tasks],
  );
  const openTodosCount = attention ? attention.userTodos.open + attention.agentTodos.open : null;

  const firstThreadApproval = useMemo(
    () => approvalCards.find((card): card is Extract<StewardInlineCard, { kind: 'thread_approval' }> => card.kind === 'thread_approval') ?? null,
    [approvalCards],
  );

  const toggleTab = (tab: MainDockTab) => {
    setApprovalNotice(null);
    setApprovalError(null);
    setDispatchError(null);
    setOpenTab((cur) => (cur === tab ? null : tab));
  };

  const handleThreadApproval = async (approvalId: string, optionId: string) => {
    if (approvalBusyIds.has(approvalId)) return;
    setApprovalError(null);
    setApprovalNotice(null);
    setApprovalBusyIds((prev) => new Set(prev).add(approvalId));
    try {
      await api.decide(approvalId, { optionId });
      reloadNow();
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setApprovalNotice(t('mainConv.dock.alreadyHandled'));
        reloadNow();
      } else {
        setApprovalError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setApprovalBusyIds((prev) => {
        const next = new Set(prev);
        next.delete(approvalId);
        return next;
      });
    }
  };

  const handlePlanDecision = async (planId: string, action: 'approve' | 'reject') => {
    const busyKey = `plan:${planId}`;
    if (approvalBusyIds.has(busyKey)) return;
    setApprovalError(null);
    setApprovalNotice(null);
    setApprovalBusyIds((prev) => new Set(prev).add(busyKey));
    try {
      if (action === 'approve') await api.stewardApprovePlan(planId);
      else await api.stewardRejectPlan(planId);
      reloadNow();
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setApprovalNotice(t('mainConv.dock.alreadyHandled'));
        reloadNow();
      } else {
        setApprovalError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setApprovalBusyIds((prev) => {
        const next = new Set(prev);
        next.delete(busyKey);
        return next;
      });
    }
  };

  const handleDispatch = async (e: React.FormEvent) => {
    e.preventDefault();
    const objective = dispatchText.trim();
    if (!objective || dispatching) return;
    const intentKey = `${thread.id}|${goalId}|${dispatchAgent}|${dispatchPerm}|${objective}`;
    if (!pendingRequestRef.current || pendingRequestRef.current.key !== intentKey) {
      pendingRequestRef.current = {
        key: intentKey,
        id: `main_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`,
      };
    }
    const clientRequestId = pendingRequestRef.current.id;
    const binding = goalOf(thread);
    const title = objective.split('\n')[0]!.slice(0, 60);
    setDispatching(true);
    setDispatchError(null);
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
          goalId,
          parentThreadId: thread.id,
          originId: thread.id,
        },
      });
      pendingRequestRef.current = null;
      setDispatchText('');
      reloadNow();
    } catch (err) {
      setDispatchError(err instanceof Error ? err.message : String(err));
    } finally {
      setDispatching(false);
    }
  };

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
            {firstThreadApproval && (
              <span className="main-dock-alert-detail">
                {' · '}
                {firstThreadApproval.threadTitle}：{firstThreadApproval.title}
              </span>
            )}
          </span>
          <span className="main-dock-alert-actions">
            {firstThreadApproval && (
              <button
                type="button"
                className="main-dock-link-btn"
                onClick={() => onOpenThread(firstThreadApproval.threadId)}
              >
                {t('mainConv.dock.goApprove')}
              </button>
            )}
            <button
              type="button"
              className="main-dock-link-btn is-primary"
              onClick={() => setOpenTab('approvals')}
            >
              {t('mainConv.dock.viewApprovals')}
            </button>
          </span>
        </div>
      )}

      {openTab && (
        <div className="main-dock-tray" data-testid={`main-dock-tray-${openTab}`}>
          <div className="main-dock-tray-head">
            <span className="main-dock-tray-title">
              {openTab === 'approvals'
                ? t('mainConv.dock.approvals')
                : openTab === 'dispatch'
                  ? t('mainConv.dock.dispatch')
                  : t('mainConv.dock.todos')}
            </span>
            <button
              type="button"
              className="main-dock-close"
              aria-label={t('mainConv.dock.close')}
              onClick={() => setOpenTab(null)}
            >
              <IconClose size={14} />
            </button>
          </div>

          <div className="main-dock-tray-body">
            {openTab === 'approvals' && (
              <div className="main-dock-approvals">
                {approvalNotice && <p className="main-dock-note" role="status">{approvalNotice}</p>}
                {approvalError && <p className="main-dock-error" role="alert">{approvalError}</p>}
                {approvalCards.length === 0 ? (
                  <p className="main-dock-empty">{t('mainConv.dock.noApprovals')}</p>
                ) : (
                  <div className="main-dock-card-list">
                    {approvalCards.map((card) => {
                      if (card.kind === 'thread_approval') {
                        const busy = approvalBusyIds.has(card.approvalId);
                        return (
                          <article key={card.id} className="main-dock-card" data-approval-id={card.approvalId} data-child-thread-id={card.threadId}>
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{card.title}</span>
                              <span className="main-dock-pill is-waiting">{card.threadTitle}</span>
                            </div>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn"
                                onClick={() => onOpenThread(card.threadId)}
                              >
                                {t('mainConv.dock.goApprove')}
                              </button>
                              {card.options.map((opt) => (
                                <button
                                  key={opt.optionId}
                                  type="button"
                                  className={`main-dock-action-btn${opt.kind.startsWith('allow') ? ' is-primary' : ''}`}
                                  disabled={busy}
                                  onClick={() => void handleThreadApproval(card.approvalId, opt.optionId)}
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
                                {t('mainConv.dock.goHandle')}
                              </button>
                            </div>
                          </article>
                        );
                      }
                      if (card.kind === 'plan_approval') {
                        const busy = approvalBusyIds.has(`plan:${card.planId}`);
                        return (
                          <article key={card.id} className="main-dock-card">
                            <div className="main-dock-card-head">
                              <span className="main-dock-card-title">{card.title}</span>
                              <span className="main-dock-pill is-waiting">{card.ownerSteps.join(' · ') || t('mainConv.dock.status.awaiting_approval')}</span>
                            </div>
                            <div className="main-dock-card-actions">
                              <button
                                type="button"
                                className="main-dock-action-btn is-primary"
                                disabled={busy}
                                onClick={() => void handlePlanDecision(card.planId, 'approve')}
                              >
                                {t('mainConv.dock.approve')}
                              </button>
                              <button
                                type="button"
                                className="main-dock-action-btn"
                                disabled={busy}
                                onClick={() => void handlePlanDecision(card.planId, 'reject')}
                              >
                                {t('common.cancel')}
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
                            onDismiss={(proposalId) => api.stewardDismissCoreAction(proposalId).then(() => reloadNow())}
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
                <form className="main-dock-dispatch-form" onSubmit={(e) => void handleDispatch(e)}>
                  <div className="main-dock-dispatch-controls">
                    <select
                      className="main-dock-select"
                      aria-label={t('mainConv.dock.dispatchAgent')}
                      value={dispatchAgent}
                      onChange={(e) => setDispatchAgent(e.target.value)}
                      disabled={dispatching}
                    >
                      {fallbackAgents.map((agent) => (
                        <option key={agent.id} value={agent.id}>{agent.label}</option>
                      ))}
                    </select>
                    <select
                      className="main-dock-select"
                      aria-label={t('mainConv.dock.dispatchPermission')}
                      value={dispatchPerm}
                      onChange={(e) => setDispatchPerm(e.target.value as StewardTaskPermissionMode)}
                      disabled={dispatching}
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
                      value={dispatchText}
                      onChange={(e) => setDispatchText(e.target.value)}
                      disabled={dispatching}
                    />
                    <button
                      type="submit"
                      className="main-dock-submit"
                      disabled={dispatching || !dispatchText.trim()}
                    >
                      {dispatching ? t('mainConv.dock.dispatching') : t('mainConv.dock.dispatchSubmit')}
                    </button>
                  </div>
                  {dispatchError && <p className="main-dock-error" role="alert">{dispatchError}</p>}
                </form>

                {tasks.length === 0 ? (
                  <p className="main-dock-empty">{t('mainConv.dock.noDispatches')}</p>
                ) : (
                  <ul className="main-dock-task-list">
                    {tasks.map((task) => {
                      const childThread = task.threadId ? threadById.get(task.threadId) : undefined;
                      const isWaiting = Boolean(
                        task.threadId && (approvalThreadIds.has(task.threadId) || childThread?.waiting),
                      );
                      const tone = dispatchStatusTone(task.status, isWaiting);
                      const agentLabel = agents.find((a) => a.id === task.agent)?.label ?? task.agent;
                      const summary = task.resultSummary || task.errorMessage || null;
                      return (
                        <li
                          key={task.id}
                          className="main-dock-task-row"
                          data-task-id={task.id}
                          data-child-thread-id={task.threadId ?? undefined}
                        >
                          <div className="main-dock-task-head">
                            <span className="main-dock-task-title">{task.title}</span>
                            <span className="main-dock-task-meta">
                              <span className="main-dock-agent-chip">{agentLabel}</span>
                              <span className={`main-dock-pill is-${tone}`}>
                                {dispatchStatusLabel(task.status, isWaiting)}
                              </span>
                            </span>
                          </div>
                          {summary && <p className="main-dock-task-summary">{summary}</p>}
                          {task.threadId && (
                            <div className="main-dock-task-actions">
                              <button
                                type="button"
                                className={`main-dock-link-btn${isWaiting ? ' is-primary' : ''}`}
                                onClick={() => onOpenThread(task.threadId!)}
                              >
                                {isWaiting ? t('mainConv.dock.goApprove') : t('mainConv.dock.openChild')}
                              </button>
                            </div>
                          )}
                        </li>
                      );
                    })}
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
            type="button"
            role="tab"
            aria-selected={openTab === 'approvals'}
            className={`main-dock-capsule${openTab === 'approvals' ? ' active' : ''}${approvalCards.length > 0 ? ' has-attention' : ''}`}
            data-testid="main-dock-tab-approvals"
            onClick={() => toggleTab('approvals')}
          >
            <IconShield size={14} />
            <span>{t('mainConv.dock.approvals')}</span>
            {approvalCards.length > 0 && <span className="main-dock-count is-attention">{approvalCards.length}</span>}
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={openTab === 'dispatch'}
            className={`main-dock-capsule${openTab === 'dispatch' ? ' active' : ''}`}
            data-testid="main-dock-tab-dispatch"
            onClick={() => toggleTab('dispatch')}
          >
            <IconAgents size={14} />
            <span>{t('mainConv.dock.dispatch')}</span>
            {tasks.length > 0 && (
              <span className={`main-dock-count${runningCount > 0 ? ' is-live' : ''}`}>{tasks.length}</span>
            )}
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={openTab === 'todos'}
            className={`main-dock-capsule${openTab === 'todos' ? ' active' : ''}`}
            data-testid="main-dock-tab-todos"
            onClick={() => toggleTab('todos')}
          >
            <IconList size={14} />
            <span>{t('mainConv.dock.todos')}</span>
            {openTodosCount !== null && <span className="main-dock-count">{openTodosCount}</span>}
          </button>
        </div>

        <span className="main-dock-goal-tag" title={goalId}>
          <LooMark size={13} />
          <span>{goal?.title || thread.loopxInfo?.goalTitle || goalId}</span>
          {goal?.status === 'completed' && <IconCheck size={12} />}
        </span>
      </div>
    </section>
  );
}
