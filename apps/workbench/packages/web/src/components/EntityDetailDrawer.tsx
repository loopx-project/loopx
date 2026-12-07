import { useEffect, useMemo, useRef, useState } from 'react';
import type { AgentInfo, Api, StewardTaskRecord, Thread } from '../api';
import { useMinWidth } from '../hooks';
import { formatDateTime, t } from '../i18n';
import { fetchGoalDetail, type LoopxGoalDetail } from '../loopx/goal-detail';
import { goalConversation } from '../loopx/goal-navigation';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import { cleanReadableSummary } from '../loopx/supervision';
import {
  applyTodoMutation,
  fetchGoalTodoDetail,
  previewTodoMutation,
  type TodoDetail,
} from '../loopx/tasks';
import { EFFORT_LABELS } from '../permissions';
import type { EntityTarget } from './EntityMarkdown';
import { taskPermissionLabel, taskWorkspaceName } from './LoopInlineTaskCards';
import { AgentMark, IconCheck, IconClose, IconExternal } from './icons';

export interface EntityDetailDrawerProps {
  target: EntityTarget;
  api: Api;
  token: string | undefined;
  activeGoalId?: string | null;
  agents: readonly AgentInfo[];
  threads: readonly Thread[];
  tasks: readonly StewardTaskRecord[];
  goals: readonly LoopxGoal[];
  attention: readonly LoopxAttention[];
  reviewingTaskIds?: ReadonlySet<string>;
  onClose: () => void;
  onOpenThread: (threadId: string) => void;
  onOpenGoal?: (goalId: string) => void;
  onChanged?: () => void;
}

function formatWhen(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return null;
  return formatDateTime(iso);
}

type TaskStatusKey =
  | 'waiting'
  | 'running'
  | 'queued_workspace'
  | 'reviewing'
  | 'failed'
  | 'cancelled'
  | 'user_intervened'
  | 'completed';

function taskStatusKey(task: StewardTaskRecord, isReviewing: boolean): TaskStatusKey {
  if (task.status === 'awaiting_approval') return 'waiting';
  if (task.status === 'idle' && isReviewing) return 'reviewing';
  if (task.status === 'idle') return 'completed';
  return task.status;
}

export function EntityDetailDrawer({
  target,
  api,
  token,
  activeGoalId,
  agents,
  threads,
  tasks,
  goals,
  attention,
  reviewingTaskIds,
  onClose,
  onOpenThread,
  onOpenGoal,
  onChanged,
}: EntityDetailDrawerProps) {
  const desktop = useMinWidth(901);
  const panelRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const [reloadNonce, setReloadNonce] = useState(0);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);

  // Task state
  const localTask = useMemo(
    () => (target.kind === 'task' ? tasks.find((item) => item.id === target.id) ?? null : null),
    [target, tasks],
  );
  const [fetchedTask, setFetchedTask] = useState<StewardTaskRecord | null>(null);
  const [taskLoading, setTaskLoading] = useState(false);
  const [taskError, setTaskError] = useState<string | null>(null);
  const [taskMissing, setTaskMissing] = useState(false);

  // Todo state
  const resolvedTodoGoalId = target.kind === 'todo' ? (target.goalId ?? activeGoalId ?? null) : null;
  const [todoDetail, setTodoDetail] = useState<TodoDetail | null>(null);
  const [todoLoading, setTodoLoading] = useState(false);
  const [todoError, setTodoError] = useState<string | null>(null);

  // Goal state
  const cachedGoal = useMemo(
    () => (target.kind === 'goal' ? goals.find((g) => g.goalId === target.id) ?? null : null),
    [target, goals],
  );
  const cachedAttention = useMemo(
    () => (target.kind === 'goal' ? attention.find((a) => a.goalId === target.id) ?? null : null),
    [target, attention],
  );
  const [goalDetail, setGoalDetail] = useState<LoopxGoalDetail | null>(null);
  const [goalLoading, setGoalLoading] = useState(false);
  const [goalError, setGoalError] = useState<string | null>(null);

  useEffect(() => {
    setActionBusy(false);
    setActionError(null);
    setActionNotice(null);
  }, [target.kind, target.id]);

  // Escape closes drawer without disturbing conversation scroll.
  useEffect(() => {
    panelRef.current?.focus({ preventScroll: true });
    if (typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.isComposing) {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, []);

  // Load task when not in local loop cache.
  useEffect(() => {
    if (target.kind !== 'task') return;
    if (localTask) {
      setFetchedTask(null);
      setTaskLoading(false);
      setTaskError(null);
      setTaskMissing(false);
      return;
    }
    let alive = true;
    const ctrl = new AbortController();
    setTaskLoading(true);
    setTaskError(null);
    setTaskMissing(false);
    api
      .stewardTasks({ limit: 100 }, ctrl.signal)
      .then((res) => {
        if (!alive) return;
        const found = res.tasks.find((item) => item.id === target.id) ?? null;
        setFetchedTask(found);
        setTaskMissing(!found);
        setTaskLoading(false);
      })
      .catch((err) => {
        if (!alive || ctrl.signal.aborted) return;
        setTaskError(err instanceof Error ? err.message : String(err));
        setTaskLoading(false);
      });
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [api, localTask, target.kind, target.id, reloadNonce]);

  // Load canonical todo detail via LoopX typed owner.
  useEffect(() => {
    if (target.kind !== 'todo') return;
    if (!resolvedTodoGoalId) {
      setTodoDetail(null);
      setTodoLoading(false);
      setTodoError(t('entity.drawer.missingGoalContext'));
      return;
    }
    let alive = true;
    const ctrl = new AbortController();
    setTodoLoading(true);
    setTodoError(null);
    fetchGoalTodoDetail(token, resolvedTodoGoalId, target.id, { signal: ctrl.signal })
      .then((data) => {
        if (!alive) return;
        setTodoDetail(data);
        setTodoLoading(false);
      })
      .catch((err) => {
        if (!alive || ctrl.signal.aborted) return;
        setTodoDetail(null);
        setTodoError(err instanceof Error ? err.message : String(err));
        setTodoLoading(false);
      });
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [token, resolvedTodoGoalId, target.kind, target.id, reloadNonce]);

  // Load canonical goal detail via LoopX typed owner.
  useEffect(() => {
    if (target.kind !== 'goal') return;
    let alive = true;
    const ctrl = new AbortController();
    setGoalLoading(true);
    setGoalError(null);
    fetchGoalDetail(token, target.id, { signal: ctrl.signal })
      .then((data) => {
        if (!alive) return;
        setGoalDetail(data);
        setGoalLoading(false);
      })
      .catch((err) => {
        if (!alive || ctrl.signal.aborted) return;
        setGoalDetail(null);
        setGoalError(err instanceof Error ? err.message : String(err));
        setGoalLoading(false);
      });
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [token, target.kind, target.id, reloadNonce]);

  const task = target.kind === 'task' ? (localTask ?? fetchedTask) : null;
  const isTaskReviewing = Boolean(task && task.status === 'idle' && reviewingTaskIds?.has(task.id));

  const runAction = async (fn: () => Promise<void>, successMessage: string) => {
    if (actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await fn();
      setActionNotice(successMessage);
      setReloadNonce((n) => n + 1);
      onChanged?.();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const kindLabel =
    target.kind === 'task'
      ? t('entity.kind.task')
      : target.kind === 'todo'
        ? t('entity.kind.todo')
        : t('entity.kind.goal');

  const headerTitle =
    target.kind === 'task'
      ? (task?.title ?? target.id)
      : target.kind === 'todo'
        ? (todoDetail?.title ?? target.id)
        : (goalDetail?.title ?? cachedGoal?.title ?? target.id);

  const renderTaskBody = () => {
    if (taskLoading) {
      return <p className="entity-drawer-status" role="status">{t('common.loading')}</p>;
    }
    if (taskError) {
      return (
        <div className="entity-drawer-error" role="alert">
          <p>{taskError}</p>
          <button type="button" className="ghost" onClick={() => setReloadNonce((n) => n + 1)}>
            {t('common.retry')}
          </button>
        </div>
      );
    }
    if (!task || taskMissing) {
      return <p className="entity-drawer-empty">{t('entity.drawer.notFound')}</p>;
    }

    const agentInfo = agents.find((a) => a.id === task.agent);
    const permLabel = taskPermissionLabel(task);
    const workspace = taskWorkspaceName(task);
    const effortLabel = task.effort ? (EFFORT_LABELS[task.effort] ?? task.effort) : null;
    const statusKey = taskStatusKey(task, isTaskReviewing);
    const summary = cleanReadableSummary(task.resultSummary);
    const errorMsg = cleanReadableSummary(task.errorMessage) || task.errorMessage;
    const canReview = isTaskReviewing && !api.demo;
    const canInterrupt = task.status === 'running' && Boolean(task.threadId) && !api.demo;
    const isReadOnlySurface = !canReview && !canInterrupt;

    return (
      <>
        <div className="entity-drawer-badges">
          <span className={`entity-drawer-pill is-${statusKey}`}>
            {t(`mainConv.dock.status.${statusKey}`)}
          </span>
          {task.createdAt && (
            <span className="entity-drawer-time">{formatWhen(task.createdAt) ?? task.createdAt}</span>
          )}
          {isReadOnlySurface && (
            <span className="entity-drawer-readonly">{t('entity.drawer.readOnly')}</span>
          )}
        </div>

        <dl className="entity-drawer-meta">
          <div className="entity-drawer-meta-row">
            <dt>{t('entity.drawer.agent')}</dt>
            <dd className="entity-drawer-agent">
              {agentInfo?.icon && <AgentMark path={agentInfo.icon} size={13} />}
              <span>{agentInfo?.label ?? task.agent}</span>
            </dd>
          </div>
          {task.model && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.model')}</dt>
              <dd>{task.model}</dd>
            </div>
          )}
          {effortLabel && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.effort')}</dt>
              <dd>{effortLabel}</dd>
            </div>
          )}
          {permLabel && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.permission')}</dt>
              <dd>{permLabel}</dd>
            </div>
          )}
          {(workspace || task.resolvedCwd) && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.workspace')}</dt>
              <dd title={task.resolvedCwd || task.sourceCwd}>
                {workspace ?? task.resolvedCwd}
                {task.workspaceResolved?.worktree?.branch ? ` (${task.workspaceResolved.worktree.branch})` : ''}
              </dd>
            </div>
          )}
          {task.settledAt && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.settledAt')}</dt>
              <dd>{formatWhen(task.settledAt)}</dd>
            </div>
          )}
        </dl>

        {task.objective && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.objective')}</h3>
            <p className="entity-drawer-prose">{task.objective}</p>
          </section>
        )}

        {task.doneWhen.length > 0 && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.doneWhen')}</h3>
            <ul className="entity-drawer-list">
              {task.doneWhen.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ul>
          </section>
        )}

        {summary && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.summary')}</h3>
            <p className="entity-drawer-prose">{summary}</p>
          </section>
        )}

        {errorMsg && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.failureReason')}</h3>
            <p className="entity-drawer-prose is-error" role="alert">{errorMsg}</p>
          </section>
        )}

        {actionNotice && <p className="entity-drawer-notice" role="status">{actionNotice}</p>}
        {actionError && <p className="entity-drawer-action-error" role="alert">{actionError}</p>}

        <footer className="entity-drawer-footer">
          {task.threadId && (
            <button
              type="button"
              className="primary entity-drawer-primary"
              data-testid="entity-drawer-open-thread"
              onClick={() => {
                onClose();
                onOpenThread(task.threadId!);
              }}
            >
              <span>{t('entity.drawer.openThread')}</span>
              <IconExternal size={13} />
            </button>
          )}
          {canReview && (
            <>
              <button
                type="button"
                className="ghost"
                disabled={actionBusy}
                onClick={() =>
                  void runAction(
                    async () => {
                      await api.stewardReviewTask(task.id, { action: 'accept' });
                    },
                    t('entity.drawer.actionDone'),
                  )
                }
              >
                <IconCheck size={13} />
                <span>{t('mainConv.dock.acceptReview')}</span>
              </button>
              <button
                type="button"
                className="ghost"
                disabled={actionBusy}
                onClick={() =>
                  void runAction(
                    async () => {
                      await api.stewardReviewTask(task.id, { action: 'rework' });
                    },
                    t('entity.drawer.actionDone'),
                  )
                }
              >
                {t('mainConv.dock.reworkReview')}
              </button>
            </>
          )}
          {canInterrupt && (
            <button
              type="button"
              className="ghost is-danger"
              disabled={actionBusy}
              onClick={() =>
                void runAction(
                  async () => {
                    await api.stewardInterruptAgent(task.threadId!);
                  },
                  t('entity.drawer.actionDone'),
                )
              }
            >
              {t('entity.drawer.interruptTask')}
            </button>
          )}
        </footer>
      </>
    );
  };

  const renderTodoBody = () => {
    if (todoLoading) {
      return <p className="entity-drawer-status" role="status">{t('common.loading')}</p>;
    }
    if (todoError) {
      return (
        <div className="entity-drawer-error" role="alert">
          <p>{todoError}</p>
          {resolvedTodoGoalId && (
            <button type="button" className="ghost" onClick={() => setReloadNonce((n) => n + 1)}>
              {t('common.retry')}
            </button>
          )}
        </div>
      );
    }
    if (!todoDetail) {
      return <p className="entity-drawer-empty">{t('entity.drawer.notFound')}</p>;
    }

    const boundThread = goalConversation(todoDetail.goalId, [...threads]);
    const canToggleDone = Boolean(token) && !api.demo && todoDetail.archiveState === 'active';
    const nextKind = todoDetail.state === 'done' ? 'resume' : 'complete';

    return (
      <>
        <div className="entity-drawer-badges">
          <span className={`entity-drawer-pill is-${todoDetail.state}`}>{todoDetail.status}</span>
          {todoDetail.priority && <span className="entity-drawer-chip">{todoDetail.priority}</span>}
          {todoDetail.updatedAt && (
            <span className="entity-drawer-time">{formatWhen(todoDetail.updatedAt) ?? todoDetail.updatedAt}</span>
          )}
          {!canToggleDone && (
            <span className="entity-drawer-readonly">{t('entity.drawer.readOnly')}</span>
          )}
        </div>

        <dl className="entity-drawer-meta">
          <div className="entity-drawer-meta-row">
            <dt>{t('entity.drawer.role')}</dt>
            <dd>{todoDetail.role}</dd>
          </div>
          {(todoDetail.owner || todoDetail.boundAgent) && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.owner')}</dt>
              <dd>{todoDetail.owner ?? todoDetail.boundAgent}</dd>
            </div>
          )}
          {todoDetail.completedAt && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.settledAt')}</dt>
              <dd>{formatWhen(todoDetail.completedAt)}</dd>
            </div>
          )}
        </dl>

        {todoDetail.text && todoDetail.text !== todoDetail.title && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.objective')}</h3>
            <p className="entity-drawer-prose">{todoDetail.text}</p>
          </section>
        )}

        {todoDetail.blockedReason && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.blockedReason')}</h3>
            <p className="entity-drawer-prose is-warn">{todoDetail.blockedReason}</p>
          </section>
        )}

        {todoDetail.note && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.note')}</h3>
            <p className="entity-drawer-prose">{todoDetail.note}</p>
          </section>
        )}

        {todoDetail.evidence && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.evidence')}</h3>
            <p className="entity-drawer-prose">{todoDetail.evidence}</p>
          </section>
        )}

        {actionNotice && <p className="entity-drawer-notice" role="status">{actionNotice}</p>}
        {actionError && <p className="entity-drawer-action-error" role="alert">{actionError}</p>}

        <footer className="entity-drawer-footer">
          {boundThread && (
            <button
              type="button"
              className="primary entity-drawer-primary"
              data-testid="entity-drawer-open-thread"
              onClick={() => {
                onClose();
                onOpenThread(boundThread.id);
              }}
            >
              <span>{t('entity.drawer.openThread')}</span>
              <IconExternal size={13} />
            </button>
          )}
          {onOpenGoal && (
            <button
              type="button"
              className="ghost"
              onClick={() => {
                onClose();
                onOpenGoal(todoDetail.goalId);
              }}
            >
              {t('entity.drawer.openGoal')}
            </button>
          )}
          {canToggleDone && (
            <button
              type="button"
              className="ghost"
              disabled={actionBusy}
              onClick={() =>
                void runAction(
                  async () => {
                    const proposal = await previewTodoMutation(token, {
                      goalId: todoDetail.goalId,
                      todoId: todoDetail.todoId,
                      role: todoDetail.role,
                      kind: nextKind,
                      summary: `Update todo ${todoDetail.todoId}: ${nextKind}`,
                    });
                    if (proposal.error) throw new Error(proposal.error);
                    await applyTodoMutation(token, proposal.proposalId);
                  },
                  t('entity.drawer.actionDone'),
                )
              }
            >
              {nextKind === 'complete' ? t('entity.drawer.markDone') : t('entity.drawer.reopenTodo')}
            </button>
          )}
        </footer>
      </>
    );
  };

  const renderGoalBody = () => {
    if (goalLoading && !cachedGoal) {
      return <p className="entity-drawer-status" role="status">{t('common.loading')}</p>;
    }
    if (goalError && !cachedGoal && !goalDetail) {
      return (
        <div className="entity-drawer-error" role="alert">
          <p>{goalError}</p>
          <button type="button" className="ghost" onClick={() => setReloadNonce((n) => n + 1)}>
            {t('common.retry')}
          </button>
        </div>
      );
    }
    if (!cachedGoal && !goalDetail) {
      return <p className="entity-drawer-empty">{t('entity.drawer.notFound')}</p>;
    }

    const boundThread = goalConversation(target.id, [...threads]);
    const statusText = goalDetail?.status ?? cachedGoal?.status ?? cachedGoal?.activationState ?? '';
    const updatedAt = cachedGoal?.updatedAt ?? null;
    const objective = cachedGoal?.objective ?? null;
    const nextAction = goalDetail?.recommendedAction ?? cachedAttention?.recommendedAction ?? cachedAttention?.nextAction ?? null;
    const userCounts = goalDetail?.userTodos ?? cachedAttention?.userTodos ?? null;
    const agentCounts = goalDetail?.agentTodos ?? cachedAttention?.agentTodos ?? null;
    const goalAgents = cachedGoal?.agents ?? [];

    return (
      <>
        <div className="entity-drawer-badges">
          {statusText && <span className="entity-drawer-pill is-running">{statusText}</span>}
          {updatedAt && <span className="entity-drawer-time">{formatWhen(updatedAt) ?? updatedAt}</span>}
          <span className="entity-drawer-readonly">{t('entity.drawer.readOnly')}</span>
        </div>

        <dl className="entity-drawer-meta">
          {goalAgents.length > 0 && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.agent')}</dt>
              <dd>{goalAgents.join(', ')}</dd>
            </div>
          )}
          {userCounts && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.userTodos')}</dt>
              <dd>{t('entity.drawer.todoCountSummary', userCounts.open, userCounts.done)}</dd>
            </div>
          )}
          {agentCounts && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.agentTodos')}</dt>
              <dd>{t('entity.drawer.todoCountSummary', agentCounts.open, agentCounts.done)}</dd>
            </div>
          )}
        </dl>

        {objective && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.objective')}</h3>
            <p className="entity-drawer-prose">{objective}</p>
          </section>
        )}

        {nextAction && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.summary')}</h3>
            <p className="entity-drawer-prose">{nextAction}</p>
          </section>
        )}

        {goalError && (
          <p className="entity-drawer-action-error" role="status">{goalError}</p>
        )}

        <footer className="entity-drawer-footer">
          {boundThread && (
            <button
              type="button"
              className="primary entity-drawer-primary"
              data-testid="entity-drawer-open-thread"
              onClick={() => {
                onClose();
                onOpenThread(boundThread.id);
              }}
            >
              <span>{t('entity.drawer.openThread')}</span>
              <IconExternal size={13} />
            </button>
          )}
          {onOpenGoal && (
            <button
              type="button"
              className={boundThread ? 'ghost' : 'primary entity-drawer-primary'}
              data-testid="entity-drawer-open-goal"
              onClick={() => {
                onClose();
                onOpenGoal(target.id);
              }}
            >
              <span>{t('entity.drawer.openGoal')}</span>
              <IconExternal size={13} />
            </button>
          )}
        </footer>
      </>
    );
  };

  const drawerNode = (
    <aside
      ref={panelRef}
      tabIndex={-1}
      role="dialog"
      aria-modal={!desktop}
      aria-label={`${kindLabel}: ${headerTitle}`}
      className={`entity-drawer${desktop ? ' is-desktop' : ' is-sheet'}`}
      data-testid="entity-detail-drawer"
      data-entity-kind={target.kind}
      data-entity-id={target.id}
      onClick={(e) => e.stopPropagation()}
    >
      {!desktop && <div className="entity-drawer-handle" aria-hidden="true" />}
      <header className="entity-drawer-head">
        <div className="entity-drawer-heading">
          <span className="entity-drawer-kind">{kindLabel}</span>
          <h2 className="entity-drawer-title" title={headerTitle}>{headerTitle}</h2>
        </div>
        <button
          type="button"
          className="icon-btn entity-drawer-close"
          data-testid="entity-drawer-close"
          aria-label={t('common.close')}
          title={t('common.close')}
          onClick={onClose}
        >
          <IconClose size={15} />
        </button>
      </header>
      <div className="entity-drawer-body">
        {target.kind === 'task'
          ? renderTaskBody()
          : target.kind === 'todo'
            ? renderTodoBody()
            : renderGoalBody()}
      </div>
    </aside>
  );

  if (desktop) return drawerNode;
  return (
    <div
      className="entity-drawer-scrim"
      data-testid="entity-detail-scrim"
      onClick={onClose}
    >
      {drawerNode}
    </div>
  );
}
