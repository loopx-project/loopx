import { useEffect, useRef, useState } from 'react';
import type { Thread } from '../api';
import { t } from '../i18n';
import {
  ActionError,
  applyLifecycle,
  previewLifecycle,
  type LifecycleProposal,
} from '../loopx/actions';
import { goalDisplayTitle } from '../loopx/goal-summary';
import type { LoopxGoal } from '../loopx/status';
import {
  defaultTodoActorAgent,
  executeTodoMutationOneClick,
  fetchGoalTasks,
  isUserGateTask,
  knownAgents,
  type Task,
} from '../loopx/tasks';
import { Dialog } from './Dialog';
import { IconCheck } from './icons';

const MAX_SHOWN_TODOS = 5;

export function reviewGoalThreadIds(threads: readonly Pick<Thread, 'id' | 'doneAt' | 'archivedAt' | 'report'>[]): string[] {
  return threads
    .filter((thread) => !thread.archivedAt && !thread.doneAt && thread.report?.stage === 'review')
    .map((thread) => thread.id);
}

interface CloseableTodo {
  task: Task;
  agentId: string;
}

interface LoadedTasks {
  closable: CloseableTodo[];
  skippedCount: number;
  hiddenOpen: number;
}

export interface GoalAcceptCloseDialogProps {
  token: string | undefined;
  goal: Pick<LoopxGoal, 'goalId' | 'title'>;
  reviewThreadIds?: readonly string[];
  onMarkThreadsDone?: (threadIds: readonly string[]) => Promise<void>;
  onChanged: () => void;
  onClose: () => void;
  returnFocusRef?: React.RefObject<HTMLButtonElement | null>;
}

function formatError(cause: unknown): string {
  if (cause instanceof ActionError && cause.status === 502) return t('loopx.coreDown');
  if (cause instanceof Error && cause.message.trim()) return cause.message;
  return String(cause);
}

export function GoalAcceptCloseDialog({
  token,
  goal,
  reviewThreadIds = [],
  onMarkThreadsDone,
  onChanged,
  onClose,
  returnFocusRef,
}: GoalAcceptCloseDialogProps) {
  const [proposal, setProposal] = useState<LifecycleProposal | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [tasksState, setTasksState] = useState<LoadedTasks | null>(null);
  const [tasksError, setTasksError] = useState(false);
  const [closeTodos, setCloseTodos] = useState(true);
  const [busy, setBusy] = useState(false);
  const [progressText, setProgressText] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [completedTodoIds, setCompletedTodoIds] = useState<string[]>([]);
  const [closedThreadWarning, setClosedThreadWarning] = useState<string | null>(null);
  const mutatedTodosRef = useRef(false);
  const mountedRef = useRef(true);
  const abortRef = useRef<AbortController | null>(null);
  const wrapperRef = useRef<HTMLDivElement>(null);

  const title = goalDisplayTitle(goal.title || goal.goalId);
  const reason = t('loopx.acceptClose.reason');
  const summary = t('loopx.lifecycle.summary', t('loopx.acceptClose.action'), title);
  const clearableThreadIds = onMarkThreadsDone ? reviewThreadIds : [];
  const summaryRef = useRef(summary);
  const reasonRef = useRef(reason);
  summaryRef.current = summary;
  reasonRef.current = reason;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortRef.current?.abort();
      returnFocusRef?.current?.focus({ preventScroll: true });
    };
  }, [returnFocusRef]);

  useEffect(() => {
    wrapperRef.current?.querySelector<HTMLButtonElement>('.dialog-actions button:last-child')?.focus();
  }, [loading, closedThreadWarning]);

  useEffect(() => {
    const controller = new AbortController();
    abortRef.current?.abort();
    abortRef.current = controller;
    setLoading(true);
    setProposal(null);
    setPreviewError(null);
    setTasksError(false);

    const loadPreview = previewLifecycle(token, goal.goalId, 'stop', {
      summary: summaryRef.current,
      reason: reasonRef.current,
      signal: controller.signal,
    }).then(
      (next) => {
        if (controller.signal.aborted || !mountedRef.current) return;
        if (next.status !== 'preview_ready') {
          setPreviewError(t('loopx.lifecycle.notReady', next.error ?? next.status));
        } else {
          setProposal(next);
        }
      },
      (cause) => {
        if (controller.signal.aborted || !mountedRef.current) return;
        setPreviewError(
          cause instanceof ActionError && cause.status === 502
            ? t('loopx.coreDown')
            : t('loopx.lifecycle.failed', formatError(cause)),
        );
      },
    );

    const loadTasks = fetchGoalTasks(token, goal.goalId, controller.signal).then(
      (data) => {
        if (controller.signal.aborted || !mountedRef.current) return;
        const actorAgents = knownAgents(data);
        const hasExplicitAgents = data.registeredAgents !== undefined;
        const openTasks = [...data.user.tasks, ...data.agent.tasks].filter((task) => task.state !== 'done');
        const closable: CloseableTodo[] = [];
        let skippedCount = 0;
        for (const task of openTasks) {
          const agentId = defaultTodoActorAgent(task, actorAgents, hasExplicitAgents);
          if (task.role === 'user' && !agentId) skippedCount += 1;
          else closable.push({ task, agentId });
        }
        setTasksState({
          closable,
          skippedCount,
          hiddenOpen: data.user.hiddenOpen + data.agent.hiddenOpen,
        });
      },
      () => {
        if (controller.signal.aborted || !mountedRef.current) return;
        setTasksState(null);
        setTasksError(true);
      },
    );

    void Promise.allSettled([loadPreview, loadTasks]).finally(() => {
      if (!controller.signal.aborted && mountedRef.current) setLoading(false);
    });

    return () => controller.abort();
  }, [token, goal.goalId, previewAttempt]);

  const completedSet = new Set(completedTodoIds);
  const remainingTodos = (tasksState?.closable ?? []).filter((item) => !completedSet.has(item.task.id));
  const shownTodos = remainingTodos.slice(0, MAX_SHOWN_TODOS);
  const moreTodosCount = Math.max(0, remainingTodos.length - shownTodos.length);

  const stopGoalWithRetry = async (initial: LifecycleProposal | null): Promise<boolean> => {
    let candidate = initial;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      if (!candidate || mutatedTodosRef.current) {
        const refreshed = await previewLifecycle(token, goal.goalId, 'stop', {
          summary,
          reason,
          signal: abortRef.current?.signal,
        });
        if (refreshed.status !== 'preview_ready') {
          setPreviewError(t('loopx.lifecycle.notReady', refreshed.error ?? refreshed.status));
          return false;
        }
        candidate = refreshed;
        mutatedTodosRef.current = false;
        if (mountedRef.current) setProposal(refreshed);
      }
      try {
        const applied = await applyLifecycle(token, candidate.proposalId);
        if (applied.stale && attempt === 0) {
          candidate = null;
          continue;
        }
        if (applied.status !== 'applied') {
          setActionError(t('loopx.lifecycle.notReady', applied.error ?? applied.status));
          return false;
        }
        return true;
      } catch (cause) {
        if (attempt === 0 && cause instanceof ActionError && cause.isStale) {
          candidate = null;
          continue;
        }
        throw cause;
      }
    }
    return false;
  };

  const handleConfirm = async () => {
    if (closedThreadWarning) {
      onClose();
      return;
    }
    if (busy || loading || !proposal) return;
    setBusy(true);
    setActionError(null);
    setProgressText(null);
    const doneNow = [...completedTodoIds];
    try {
      if (closeTodos && remainingTodos.length > 0) {
        const total = tasksState?.closable.length ?? remainingTodos.length;
        for (const item of remainingTodos) {
          if (!mountedRef.current) return;
          setProgressText(t('loopx.acceptClose.todoProgress', doneNow.length + 1, total));
          const isGate = item.task.role === 'user' && isUserGateTask(item.task.taskClass);
          const result = await executeTodoMutationOneClick(
            token,
            {
              goalId: goal.goalId,
              todoId: item.task.id,
              role: item.task.role,
              taskClass: item.task.taskClass,
              kind: isGate ? 'resolve' : 'complete',
              ...(isGate ? { decision: 'approve' as const } : {}),
              summary: isGate ? `Approve user gate ${item.task.id}` : `Complete task ${item.task.id}`,
              agentId: item.agentId || undefined,
              note: reason,
            },
            abortRef.current?.signal,
          );
          if (result.stale || result.error || result.status === 'failed' || result.status === 'gated') {
            if (mountedRef.current) {
              setCompletedTodoIds(doneNow);
              const detail = `${goalDisplayTitle(item.task.title)}: ${result.error ?? result.gate?.summary ?? result.status}`;
              setActionError(
                doneNow.length > 0
                  ? t('loopx.acceptClose.todoPartialFailure', doneNow.length, detail)
                  : t('loopx.lifecycle.failed', detail),
              );
            }
            return;
          }
          mutatedTodosRef.current = true;
          doneNow.push(item.task.id);
          if (mountedRef.current) setCompletedTodoIds([...doneNow]);
        }
      }

      if (!mountedRef.current) return;
      setProgressText(null);
      const stopped = await stopGoalWithRetry(proposal);
      if (!stopped || !mountedRef.current) return;

      if (clearableThreadIds.length > 0 && onMarkThreadsDone) {
        try {
          await onMarkThreadsDone(clearableThreadIds);
        } catch (cause) {
          onChanged();
          if (mountedRef.current) {
            setClosedThreadWarning(t('loopx.acceptClose.threadClearFailed', formatError(cause)));
          }
          return;
        }
      }
      onChanged();
      if (mountedRef.current) onClose();
    } catch (cause) {
      if (!mountedRef.current) return;
      const errText = cause instanceof ActionError && cause.status === 502
        ? t('loopx.coreDown')
        : t('loopx.lifecycle.failed', formatError(cause));
      setActionError(
        doneNow.length > 0
          ? t('loopx.acceptClose.todoPartialFailure', doneNow.length, formatError(cause))
          : errText,
      );
    } finally {
      if (mountedRef.current) {
        setBusy(false);
        setProgressText(null);
      }
    }
  };

  return (
    <div ref={wrapperRef} data-menu-disclosure="open">
      <Dialog
        title={t('loopx.acceptClose.title')}
        confirmLabel={
          closedThreadWarning
            ? t('common.close')
            : busy
              ? t('loopx.acceptClose.closing')
              : t('loopx.acceptClose.confirm')
        }
        hideCancel={Boolean(closedThreadWarning)}
        confirmDisabled={!closedThreadWarning && (loading || busy || !proposal)}
        cancelDisabled={busy}
        onConfirm={() => void handleConfirm()}
        onCancel={() => { if (!busy) onClose(); }}
      >
        <div className="goal-lifecycle-confirm goal-accept-close-body">
          {closedThreadWarning ? (
            <p className="goal-failure" role="alert">{closedThreadWarning}</p>
          ) : (
            <>
              <p className="goal-lifecycle-summary">{t('loopx.acceptClose.summary', title)}</p>
              {loading && <p className="goal-accept-close-note" role="status">{t('loopx.acceptClose.loading')}</p>}
              {!loading && proposal && proposal.evidence.length > 0 && (
                <ul className="goal-lifecycle-evidence">
                  {proposal.evidence.map((line, index) => <li key={index}>{line}</li>)}
                </ul>
              )}
              {!loading && previewError && (
                <div className="goal-accept-close-error" role="alert">
                  <p className="goal-failure">{previewError}</p>
                  <button
                    type="button"
                    className="ghost"
                    disabled={busy}
                    onClick={() => {
                      setActionError(null);
                      setPreviewAttempt((n) => n + 1);
                    }}
                  >
                    {t('common.retry')}
                  </button>
                </div>
              )}
              {!loading && remainingTodos.length > 0 && (
                <div className="goal-accept-close-todos">
                  <label className="dialog-option">
                    <input
                      type="checkbox"
                      checked={closeTodos}
                      disabled={busy}
                      onChange={(event) => {
                        setCloseTodos(event.target.checked);
                        setActionError(null);
                      }}
                    />
                    <span className="dialog-option-text">
                      <span>{t('loopx.acceptClose.closeTodos', remainingTodos.length)}</span>
                    </span>
                  </label>
                  <ul className="goal-accept-close-list">
                    {shownTodos.map((item) => (
                      <li key={`${item.task.role}:${item.task.id}`}>{goalDisplayTitle(item.task.title)}</li>
                    ))}
                    {moreTodosCount > 0 && (
                      <li className="goal-accept-close-more">{t('loopx.acceptClose.moreTodos', moreTodosCount)}</li>
                    )}
                  </ul>
                </div>
              )}
              {!loading && tasksState && tasksState.skippedCount > 0 && (
                <p className="goal-accept-close-note">{t('loopx.acceptClose.skippedTodos', tasksState.skippedCount)}</p>
              )}
              {!loading && tasksState && tasksState.hiddenOpen > 0 && (
                <p className="goal-accept-close-note">{t('loopx.acceptClose.hiddenTodos', tasksState.hiddenOpen)}</p>
              )}
              {!loading && tasksError && (
                <p className="goal-accept-close-note" role="status">{t('loopx.acceptClose.todosUnavailable')}</p>
              )}
              {!loading && clearableThreadIds.length > 0 && (
                <p className="goal-accept-close-note">{t('loopx.acceptClose.clearReviewThreads', clearableThreadIds.length)}</p>
              )}
              {progressText && <p className="goal-accept-close-note" role="status">{progressText}</p>}
              {actionError && <p className="goal-failure" role="alert">{actionError}</p>}
            </>
          )}
        </div>
      </Dialog>
    </div>
  );
}

export function GoalAcceptCloseButton({
  token,
  goal,
  reviewThreadIds,
  onMarkThreadsDone,
  onChanged,
  className = 'tool-btn goal-accept-close',
  testId = 'goal-accept-close-btn',
}: Omit<GoalAcceptCloseDialogProps, 'onClose' | 'returnFocusRef'> & {
  className?: string;
  testId?: string;
}) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={className}
        data-testid={testId}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
      >
        <IconCheck size={13} />
        <span>{t('loopx.acceptClose.action')}</span>
      </button>
      {open && (
        <GoalAcceptCloseDialog
          token={token}
          goal={goal}
          reviewThreadIds={reviewThreadIds}
          onMarkThreadsDone={onMarkThreadsDone}
          onChanged={onChanged}
          onClose={() => setOpen(false)}
          returnFocusRef={triggerRef}
        />
      )}
    </>
  );
}
