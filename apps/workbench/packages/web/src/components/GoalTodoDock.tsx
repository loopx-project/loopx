import { useEffect, useMemo, useRef, useState } from 'react';
import { locale, t } from '../i18n';
import {
  buildAutoSuperviseInstruction,
  buildGoalSupervisionPlan,
  isNormalizedUserGateClass,
  type GoalSupervisionItem,
} from '../loopx/goal-supervise';
import {
  defaultTodoActorAgent,
  executeTodoMutationOneClick,
  fetchGoalTasks,
  knownAgents,
  TodoApiError,
  type GoalTasks,
} from '../loopx/tasks';
import { IconAlertTriangle, IconChevron, IconClose, IconShieldAlert } from './icons';

export interface GoalTodoDockProps {
  goalId: string | null | undefined;
  token?: string;
  hostId?: string | null;
  attentionOpenCount: number;
  canReply: boolean;
  writable?: boolean;
  refreshKey?: number;
  onOpenTasks: () => void;
  onAutoSupervise?: (instruction: string) => Promise<void>;
  onChanged?: () => void;
}

export function GoalTodoDock({
  goalId,
  token,
  hostId,
  attentionOpenCount,
  canReply,
  writable,
  refreshKey = 0,
  onOpenTasks,
  onAutoSupervise,
  onChanged,
}: GoalTodoDockProps) {
  const canMutate = writable ?? canReply;
  // Never expose raw token in DOM/attributes; keep scope identity in memory via refs/effects only.
  const scopeIdentity = `${hostId ?? ''}\0${goalId ?? ''}\0${token ?? ''}`;
  const [tasks, setTasks] = useState<GoalTasks | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [busyTodoId, setBusyTodoId] = useState<string | null>(null);
  const [supervising, setSupervising] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [localRefresh, setLocalRefresh] = useState(0);

  const scopeRef = useRef(scopeIdentity);
  scopeRef.current = scopeIdentity;
  const fetchGenRef = useRef(0);
  const actionGenRef = useRef(0);
  const actionAbortRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      actionAbortRef.current?.abort();
      actionAbortRef.current = null;
    };
  }, []);

  // Reset all transient state whenever the bound Goal, host, or credential changes.
  useEffect(() => {
    fetchGenRef.current += 1;
    actionGenRef.current += 1;
    actionAbortRef.current?.abort();
    actionAbortRef.current = null;
    setTasks(null);
    setLoading(false);
    setLoadError(null);
    setExpanded(false);
    setBusyTodoId(null);
    setSupervising(false);
    setActionError(null);
    setNotice(null);
    setLocalRefresh(0);
  }, [scopeIdentity]);

  // Clear stale task list and sticky refresh/error state once Core confirms 0 open items while collapsed.
  useEffect(() => {
    if (attentionOpenCount === 0 && !expanded && localRefresh === 0 && refreshKey === 0) {
      setTasks(null);
      setLoadError(null);
      setLoading(false);
    }
  }, [attentionOpenCount, expanded, localRefresh, refreshKey]);

  // Fetch scoped tasks only when actually needed (never on quiet 0-todo Goals).
  const shouldFetch = Boolean(goalId) && (attentionOpenCount > 0 || expanded || localRefresh > 0 || refreshKey > 0);
  useEffect(() => {
    if (!goalId || !shouldFetch) return;
    const controller = new AbortController();
    const gen = ++fetchGenRef.current;
    const capturedScope = scopeIdentity;
    setLoading(true);
    setLoadError(null);
    void fetchGoalTasks(token, goalId, controller.signal, hostId)
      .then(result => {
        if (!mountedRef.current || controller.signal.aborted || fetchGenRef.current !== gen || scopeRef.current !== capturedScope) return;
        const nextPlan = buildGoalSupervisionPlan(result, attentionOpenCount);
        setTasks(result);
        setLoadError(null);
        if (attentionOpenCount === 0 && nextPlan.openCount === 0) {
          setExpanded(false);
          setLocalRefresh(0);
        }
      })
      .catch(cause => {
        if (!mountedRef.current || controller.signal.aborted || fetchGenRef.current !== gen || scopeRef.current !== capturedScope) return;
        if (cause instanceof DOMException && cause.name === 'AbortError') return;
        setLoadError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.todoDock.loadError'));
        if (attentionOpenCount === 0) {
          setLocalRefresh(0);
        }
      })
      .finally(() => {
        if (mountedRef.current && fetchGenRef.current === gen && scopeRef.current === capturedScope) {
          setLoading(false);
        }
      });
    return () => controller.abort();
  }, [goalId, token, hostId, scopeIdentity, shouldFetch, attentionOpenCount, refreshKey, localRefresh]);

  const plan = useMemo(
    () => buildGoalSupervisionPlan(tasks, attentionOpenCount),
    [tasks, attentionOpenCount],
  );

  const visibleError = actionError ?? loadError;
  if (!goalId || (plan.openCount === 0 && !visibleError && !notice)) {
    return null;
  }

  const canSupervise = canReply && Boolean(onAutoSupervise) && plan.autoEligible.length > 0;
  const busy = busyTodoId !== null || supervising;

  async function handleQuickResolve(item: GoalSupervisionItem) {
    if (!goalId || !canMutate || busy) return;
    const isGate = isNormalizedUserGateClass(item.task.taskClass);
    const availableAgents = tasks ? knownAgents(tasks) : [];
    const agentId = defaultTodoActorAgent(item.task, availableAgents, tasks?.registeredAgents !== undefined);
    const controller = new AbortController();
    actionAbortRef.current?.abort();
    actionAbortRef.current = controller;
    const gen = ++actionGenRef.current;
    const capturedScope = scopeIdentity;
    setBusyTodoId(item.task.id);
    setActionError(null);
    setNotice(null);
    try {
      const result = await executeTodoMutationOneClick(token, {
        goalId,
        todoId: item.task.id,
        role: 'user',
        taskClass: item.task.taskClass,
        kind: isGate ? 'resolve' : 'complete',
        ...(isGate ? { decision: 'approve' as const } : {}),
        ...(agentId ? { agentId } : {}),
        summary: `${isGate ? 'Approve' : 'Complete'} ${item.task.id}`,
      }, controller.signal, hostId);
      if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      if (result.stale) {
        setActionError(t('loopx.todoDock.actionStale'));
        setLocalRefresh(n => n + 1);
        return;
      }
      if (result.error || result.status === 'failed' || result.status === 'gated') {
        const detail = result.error ?? result.gate?.summary ?? t('loopx.todoDock.actionFailed');
        setActionError(detail);
        return;
      }
      setNotice(t('loopx.todoDock.actionDone', item.task.title));
      setLocalRefresh(n => n + 1);
      onChanged?.();
    } catch (cause) {
      if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      if (cause instanceof DOMException && cause.name === 'AbortError') return;
      if (cause instanceof TodoApiError && cause.code === 'action_cancelled') return;
      if (cause instanceof TodoApiError) {
        const detail = cause.gate?.summary ? `${cause.message} — ${cause.gate.summary}` : cause.message;
        setActionError(detail || t('loopx.todoDock.actionFailed'));
      } else {
        setActionError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.todoDock.actionFailed'));
      }
    } finally {
      if (actionAbortRef.current === controller) actionAbortRef.current = null;
      if (mountedRef.current && actionGenRef.current === gen && scopeRef.current === capturedScope) {
        setBusyTodoId(null);
      }
    }
  }

  async function handleAutoSupervise() {
    if (!goalId || !canSupervise || !onAutoSupervise || busy) return;
    const instruction = buildAutoSuperviseInstruction(plan, locale());
    if (!instruction) return;
    const gen = ++actionGenRef.current;
    const capturedScope = scopeIdentity;
    const eligibleCount = plan.autoEligible.length;
    setSupervising(true);
    setActionError(null);
    setNotice(null);
    try {
      await onAutoSupervise(instruction);
      if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      setExpanded(false);
      setNotice(t('loopx.todoDock.superviseSent', eligibleCount));
      setLocalRefresh(n => n + 1);
      onChanged?.();
    } catch (cause) {
      if (!mountedRef.current || actionGenRef.current !== gen || scopeRef.current !== capturedScope) return;
      if (cause instanceof DOMException && cause.name === 'AbortError') return;
      setActionError(cause instanceof Error && cause.message.trim() ? cause.message.trim() : t('loopx.todoDock.superviseError'));
    } finally {
      if (mountedRef.current && actionGenRef.current === gen && scopeRef.current === capturedScope) {
        setSupervising(false);
      }
    }
  }

  const badgeLabel = plan.openCount > 9 ? '9+' : String(plan.openCount);
  const topTitle = plan.summaryTodo?.task.title ?? null;

  // Quiet notice/error bar after the last open todo is resolved.
  if (plan.openCount === 0) {
    return (
      <section className="goal-todo-dock is-quiet-feedback" data-testid="goal-todo-dock" aria-label={t('loopx.todoDock.ariaLabel')}>
        <div className="goal-todo-dock-bar">
          <span className={visibleError ? 'goal-todo-dock-feedback is-error' : 'goal-todo-dock-feedback'} role={visibleError ? 'alert' : 'status'}>
            {visibleError ?? notice}
          </span>
          <button
            type="button"
            className="goal-todo-dock-icon-btn"
            aria-label={t('loopx.todoDock.dismiss')}
            onClick={() => { setActionError(null); setLoadError(null); setNotice(null); }}
          >
            <IconClose size={13} />
          </button>
        </div>
      </section>
    );
  }

  return (
    <section
      className={`goal-todo-dock${expanded ? ' is-expanded' : ''}`}
      data-testid="goal-todo-dock"
      data-expanded={expanded ? 'true' : 'false'}
      aria-label={t('loopx.todoDock.ariaLabel')}
    >
      <div className="goal-todo-dock-bar">
        <button
          type="button"
          className="goal-todo-dock-trigger"
          data-testid="goal-todo-dock-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded(prev => !prev)}
        >
          <span className="goal-todo-dock-count" aria-hidden="true">{badgeLabel}</span>
          <span className="goal-todo-dock-summary">{t('loopx.todoDock.summary', plan.openCount)}</span>
          {!expanded && topTitle && (
            <span className="goal-todo-dock-preview" title={topTitle}>{topTitle}</span>
          )}
          {expanded && plan.blockingCount > 0 && (
            <span className="goal-todo-dock-blocking-summary">{t('loopx.todoDock.blockingCount', plan.blockingCount)}</span>
          )}
        </button>

        <div className="goal-todo-dock-head-actions">
          <button
            type="button"
            className="goal-todo-dock-ghost"
            data-testid="goal-todo-dock-expand-btn"
            aria-expanded={expanded}
            onClick={() => setExpanded(prev => !prev)}
          >
            <span>{expanded ? t('loopx.todoDock.collapse') : t('loopx.todoDock.view')}</span>
            <IconChevron size={12} open={expanded} />
          </button>
          {!expanded && canSupervise && (
            <button
              type="button"
              className="goal-todo-dock-primary"
              data-testid="goal-todo-dock-supervise-btn"
              disabled={busy}
              aria-busy={supervising}
              onClick={() => void handleAutoSupervise()}
            >
              {supervising ? t('loopx.todoDock.supervising') : t('loopx.todoDock.superviseShortCount', plan.autoEligible.length)}
            </button>
          )}
        </div>
      </div>

      {(visibleError || notice) && (
        <div
          className={`goal-todo-dock-alert${visibleError ? ' is-error' : ''}`}
          role={visibleError ? 'alert' : 'status'}
          data-testid="goal-todo-dock-feedback"
        >
          {visibleError && <IconAlertTriangle size={13} />}
          <span>{visibleError ?? notice}</span>
          <button
            type="button"
            className="goal-todo-dock-icon-btn"
            aria-label={t('loopx.todoDock.dismiss')}
            onClick={() => { setActionError(null); setLoadError(null); setNotice(null); }}
          >
            <IconClose size={12} />
          </button>
        </div>
      )}

      {expanded && (
        <div className="goal-todo-dock-body" data-testid="goal-todo-dock-checklist">
          {loading && !tasks ? (
            <p className="goal-todo-dock-empty" role="status">{t('common.loading')}</p>
          ) : loadError && !tasks ? (
            <div className="goal-todo-dock-load-error" data-testid="goal-todo-dock-load-error">
              <p className="goal-todo-dock-empty">{t('loopx.todoDock.loadError')}</p>
              <button
                type="button"
                className="goal-todo-dock-ghost"
                data-testid="goal-todo-dock-retry-btn"
                onClick={() => setLocalRefresh(n => n + 1)}
              >
                {t('common.retry')}
              </button>
            </div>
          ) : plan.items.length === 0 ? (
            <p className="goal-todo-dock-empty">{t('loopx.todoDock.emptyList')}</p>
          ) : (
            <ul className="goal-todo-dock-list">
              {plan.items.map(item => {
                const isGate = isNormalizedUserGateClass(item.task.taskClass);
                const isHold = item.lane === 'hard_gate_hold';
                const isRowBusy = busyTodoId === item.task.id;
                return (
                  <li
                    key={item.task.id}
                    className={`goal-todo-dock-row${isHold ? ' is-hold' : ''}`}
                    data-testid={`goal-todo-dock-row-${item.task.id}`}
                    data-lane={item.lane}
                  >
                    <div className="goal-todo-dock-row-main">
                      <span className="goal-todo-dock-row-title">{item.task.title}</span>
                      <div className="goal-todo-dock-row-meta">
                        {item.task.priority && (
                          <span className="goal-todo-dock-tag is-priority">{item.task.priority}</span>
                        )}
                        {item.blocking && (
                          <span className="goal-todo-dock-tag is-blocking">{t('loopx.todoDock.blockingTag')}</span>
                        )}
                        <span className={`goal-todo-dock-tag ${isHold ? 'is-hold' : 'is-auto'}`}>
                          {isHold && <IconShieldAlert size={11} />}
                          <span>{isHold ? t('loopx.todoDock.laneHold') : t('loopx.todoDock.laneAuto')}</span>
                        </span>
                      </div>
                    </div>
                    {canMutate && (
                      <button
                        type="button"
                        className="goal-todo-dock-row-action"
                        data-testid={`goal-todo-dock-action-${item.task.id}`}
                        disabled={busy}
                        aria-busy={isRowBusy}
                        onClick={() => void handleQuickResolve(item)}
                      >
                        {isGate ? t('loopx.todoDock.approve') : t('loopx.todoDock.complete')}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}

          {!(loadError && !tasks) && plan.hiddenOpenCount > 0 && (
            <button
              type="button"
              className="goal-todo-dock-hidden-link"
              data-testid="goal-todo-dock-hidden-link"
              onClick={onOpenTasks}
            >
              {t('loopx.todoDock.hiddenMore', plan.hiddenOpenCount)}
            </button>
          )}

          <footer className="goal-todo-dock-footer">
            <span className="goal-todo-dock-guardrail">{t('loopx.todoDock.guardrail')}</span>
            <div className="goal-todo-dock-footer-actions">
              <button
                type="button"
                className="goal-todo-dock-ghost"
                data-testid="goal-todo-dock-open-all"
                onClick={onOpenTasks}
              >
                {t('loopx.todoDock.openAllTasks')}
              </button>
              {canSupervise && (
                <button
                  type="button"
                  className="goal-todo-dock-primary"
                  data-testid="goal-todo-dock-supervise-footer-btn"
                  disabled={busy}
                  aria-busy={supervising}
                  onClick={() => void handleAutoSupervise()}
                >
                  {supervising
                    ? t('loopx.todoDock.supervising')
                    : t('loopx.todoDock.superviseAction', plan.autoEligible.length)}
                </button>
              )}
            </div>
          </footer>
        </div>
      )}
    </section>
  );
}
