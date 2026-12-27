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
import { getLoopxHostId } from '../loopx/host-url';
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
  skippedGateCount: number;
  skippedMonitorCount: number;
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
  const [needsRePreview, setNeedsRePreview] = useState(false);
  const mutatedTodosRef = useRef(false);
  const anyTodoMutatedRef = useRef(false);
  const needsRePreviewRef = useRef(false);
  const mountedRef = useRef(true);
  const originGoalIdRef = useRef(goal.goalId);
  const originHostIdRef = useRef(getLoopxHostId());
  const originTokenRef = useRef(token);
  const loadAbortRef = useRef<AbortController | null>(null);
  const runAbortRef = useRef<AbortController | null>(null);
  const wrapperRef = useRef<HTMLDivElement>(null);

  const title = goalDisplayTitle(goal.title || goal.goalId);
  const reason = t('loopx.acceptClose.reason');
  const summary = t('loopx.lifecycle.summary', t('loopx.acceptClose.action'), title);
  const clearableThreadIds = onMarkThreadsDone ? reviewThreadIds : [];
  const summaryRef = useRef(summary);
  const reasonRef = useRef(reason);
  summaryRef.current = summary;
  reasonRef.current = reason;

  const isCurrentLoad = (controller: AbortController, loadGoalId: string, loadHostId: string | null) =>
    mountedRef.current
    && !controller.signal.aborted
    && loadAbortRef.current === controller
    && originGoalIdRef.current === loadGoalId
    && getLoopxHostId() === loadHostId;

  const isCurrentRun = (controller: AbortController, runGoalId: string, runHostId: string | null) =>
    mountedRef.current
    && !controller.signal.aborted
    && runAbortRef.current === controller
    && originGoalIdRef.current === runGoalId
    && getLoopxHostId() === runHostId;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadAbortRef.current?.abort();
      runAbortRef.current?.abort();
      returnFocusRef?.current?.focus({ preventScroll: true });
    };
  }, [returnFocusRef]);

  useEffect(() => {
    wrapperRef.current?.querySelector<HTMLButtonElement>('.dialog-actions button:last-child')?.focus();
  }, [loading, closedThreadWarning]);

  useEffect(() => {
    if (originGoalIdRef.current === goal.goalId && originTokenRef.current === token) return;
    runAbortRef.current?.abort();
    runAbortRef.current = null;
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
    originGoalIdRef.current = goal.goalId;
    originHostIdRef.current = getLoopxHostId();
    originTokenRef.current = token;
    mutatedTodosRef.current = false;
    anyTodoMutatedRef.current = false;
    needsRePreviewRef.current = false;
    setNeedsRePreview(false);
    setTasksState(null);
    setTasksError(false);
    setCloseTodos(true);
    setBusy(false);
    setProgressText(null);
    setActionError(null);
    setCompletedTodoIds([]);
    setClosedThreadWarning(null);
    setProposal(null);
    setPreviewError(null);
  }, [goal.goalId, token]);

  useEffect(() => {
    const loadGoalId = goal.goalId;
    const loadHostId = getLoopxHostId();
    originGoalIdRef.current = loadGoalId;
    originHostIdRef.current = loadHostId;
    const controller = new AbortController();
    loadAbortRef.current?.abort();
    loadAbortRef.current = controller;
    needsRePreviewRef.current = false;
    setNeedsRePreview(false);
    setLoading(true);
    setProposal(null);
    setPreviewError(null);
    setTasksError(false);

    const loadPreview = previewLifecycle(token, loadGoalId, 'stop', {
      summary: summaryRef.current,
      reason: reasonRef.current,
      signal: controller.signal,
      hostId: loadHostId,
    }).then(
      (next) => {
        if (!isCurrentLoad(controller, loadGoalId, loadHostId)) return;
        if (next.status !== 'preview_ready') {
          setProposal(null);
          setPreviewError(t('loopx.lifecycle.notReady', next.error ?? next.status));
        } else {
          setProposal(next);
        }
      },
      (cause) => {
        if (!isCurrentLoad(controller, loadGoalId, loadHostId)) return;
        setProposal(null);
        setPreviewError(
          cause instanceof ActionError && cause.status === 502
            ? t('loopx.coreDown')
            : t('loopx.lifecycle.failed', formatError(cause)),
        );
      },
    );

    const loadTasks = fetchGoalTasks(token, loadGoalId, controller.signal, loadHostId).then(
      (data) => {
        if (!isCurrentLoad(controller, loadGoalId, loadHostId)) return;
        const actorAgents = knownAgents(data);
        const hasExplicitAgents = data.registeredAgents !== undefined;
        const openTasks = [...data.user.tasks, ...data.agent.tasks].filter((task) => task.state !== 'done' && !task.archived);
        const closable: CloseableTodo[] = [];
        let skippedCount = 0;
        let skippedGateCount = 0;
        let skippedMonitorCount = 0;
        for (const task of openTasks) {
          if (task.taskClass === 'continuous_monitor') {
            skippedMonitorCount += 1;
            continue;
          }
          if (isUserGateTask(task.taskClass?.trim().toLowerCase())) {
            skippedGateCount += 1;
            continue;
          }
          // Core's ownerConfirmedUnclaimedTerminalOverride requires actor_agent_id === null
          // when closing an unclaimed agent Todo.
          const agentId = task.role === 'agent' && !task.owner
            ? ''
            : defaultTodoActorAgent(task, actorAgents, hasExplicitAgents);
          if (task.role === 'user' && !agentId) skippedCount += 1;
          else closable.push({ task, agentId });
        }
        setCompletedTodoIds([]);
        setTasksError(false);
        setTasksState({
          closable,
          skippedCount,
          skippedGateCount,
          skippedMonitorCount,
          hiddenOpen: data.user.hiddenOpen + data.agent.hiddenOpen,
        });
      },
      () => {
        if (!isCurrentLoad(controller, loadGoalId, loadHostId)) return;
        setTasksState(null);
        setTasksError(true);
      },
    );

    void Promise.allSettled([loadPreview, loadTasks]).finally(() => {
      if (isCurrentLoad(controller, loadGoalId, loadHostId)) setLoading(false);
    });

    return () => controller.abort();
  }, [token, goal.goalId, previewAttempt]);

  const completedSet = new Set(completedTodoIds);
  const remainingTodos = (tasksState?.closable ?? []).filter((item) => !completedSet.has(item.task.id));
  const shownTodos = remainingTodos.slice(0, MAX_SHOWN_TODOS);
  const moreTodosCount = Math.max(0, remainingTodos.length - shownTodos.length);

  const stopGoalWithRetry = async (
    initial: LifecycleProposal | null,
    controller: AbortController,
    runGoalId: string,
    runHostId: string | null,
    runSummary: string,
    runReason: string,
  ): Promise<boolean> => {
    let candidate = needsRePreviewRef.current ? null : initial;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      if (!isCurrentRun(controller, runGoalId, runHostId)) return false;
      if (!candidate || mutatedTodosRef.current || needsRePreviewRef.current) {
        needsRePreviewRef.current = true;
        setNeedsRePreview(true);
        setProposal(null);
        const refreshed = await previewLifecycle(token, runGoalId, 'stop', {
          summary: runSummary,
          reason: runReason,
          signal: controller.signal,
          hostId: runHostId,
        });
        if (!isCurrentRun(controller, runGoalId, runHostId)) return false;
        if (refreshed.status !== 'preview_ready') {
          setProposal(null);
          needsRePreviewRef.current = true;
          setNeedsRePreview(true);
          setPreviewError(t('loopx.lifecycle.notReady', refreshed.error ?? refreshed.status));
          return false;
        }
        candidate = refreshed;
        mutatedTodosRef.current = false;
        needsRePreviewRef.current = false;
        setNeedsRePreview(false);
        setProposal(refreshed);
        setPreviewError(null);
      }
      if (!isCurrentRun(controller, runGoalId, runHostId)) return false;
      // Once apply is dispatched, treat this proposalId as consumed until it returns 'applied'.
      needsRePreviewRef.current = true;
      setNeedsRePreview(true);
      setProposal(null);
      try {
        const applied = await applyLifecycle(token, candidate.proposalId, {
          signal: controller.signal,
          hostId: runHostId,
        });
        if (!isCurrentRun(controller, runGoalId, runHostId)) return false;
        if (applied.stale && attempt === 0) {
          candidate = null;
          continue;
        }
        if (applied.status !== 'applied') {
          setActionError(t('loopx.lifecycle.notReady', applied.error ?? applied.status));
          return false;
        }
        needsRePreviewRef.current = false;
        setNeedsRePreview(false);
        return true;
      } catch (cause) {
        if (!isCurrentRun(controller, runGoalId, runHostId)) return false;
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
    const runGoalId = originGoalIdRef.current;
    const runHostId = originHostIdRef.current;
    if (busy || loading || previewError || (!proposal && !needsRePreviewRef.current)) return;
    if (goal.goalId !== runGoalId || getLoopxHostId() !== runHostId) return;
    const controller = new AbortController();
    runAbortRef.current?.abort();
    runAbortRef.current = controller;
    const runSummary = summary;
    const runReason = reason;
    const runReviewThreadIds = [...clearableThreadIds];
    setBusy(true);
    setActionError(null);
    setProgressText(null);
    const doneNow = [...completedTodoIds];
    try {
      if (closeTodos && remainingTodos.length > 0) {
        const total = remainingTodos.length;
        for (let idx = 0; idx < remainingTodos.length; idx += 1) {
          const item = remainingTodos[idx]!;
          if (!isCurrentRun(controller, runGoalId, runHostId)) return;
          setProgressText(t('loopx.acceptClose.todoProgress', idx + 1, total));
          const result = await executeTodoMutationOneClick(
            token,
            {
              goalId: runGoalId,
              todoId: item.task.id,
              role: item.task.role,
              taskClass: item.task.taskClass,
              kind: 'complete',
              summary: `Complete task ${item.task.id}`,
              agentId: item.agentId || undefined,
              note: runReason,
            },
            controller.signal,
            runHostId,
          );
          if (!isCurrentRun(controller, runGoalId, runHostId)) return;
          if (result.stale || result.error || result.status === 'failed' || result.status === 'gated') {
            setCompletedTodoIds(doneNow);
            const detail = `${goalDisplayTitle(item.task.title)}: ${result.error ?? result.gate?.summary ?? result.status}`;
            setActionError(
              doneNow.length > 0
                ? t('loopx.acceptClose.todoPartialFailure', doneNow.length, detail)
                : t('loopx.lifecycle.failed', detail),
            );
            return;
          }
          mutatedTodosRef.current = true;
          anyTodoMutatedRef.current = true;
          doneNow.push(item.task.id);
          setCompletedTodoIds([...doneNow]);
        }
      }

      if (!isCurrentRun(controller, runGoalId, runHostId)) return;
      setProgressText(null);
      const stopped = await stopGoalWithRetry(proposal, controller, runGoalId, runHostId, runSummary, runReason);
      if (!stopped || !isCurrentRun(controller, runGoalId, runHostId)) return;

      if (runReviewThreadIds.length > 0 && onMarkThreadsDone) {
        try {
          await onMarkThreadsDone(runReviewThreadIds);
        } catch (cause) {
          if (!isCurrentRun(controller, runGoalId, runHostId)) return;
          onChanged();
          setClosedThreadWarning(t('loopx.acceptClose.threadClearFailed', formatError(cause)));
          return;
        }
      }
      if (!isCurrentRun(controller, runGoalId, runHostId)) return;
      onChanged();
      onClose();
    } catch (cause) {
      if (!isCurrentRun(controller, runGoalId, runHostId)) return;
      const errText = cause instanceof ActionError && cause.status === 502
        ? t('loopx.coreDown')
        : t('loopx.lifecycle.failed', formatError(cause));
      setActionError(
        doneNow.length > 0
          ? t('loopx.acceptClose.todoPartialFailure', doneNow.length, formatError(cause))
          : errText,
      );
    } finally {
      if (runAbortRef.current === controller) {
        runAbortRef.current = null;
        if (mountedRef.current && originGoalIdRef.current === runGoalId && getLoopxHostId() === runHostId) {
          setBusy(false);
          setProgressText(null);
        }
      }
    }
  };

  const handleCancel = () => {
    if (busy) return;
    if (completedTodoIds.length > 0 || anyTodoMutatedRef.current) {
      onChanged();
    }
    onClose();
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
        confirmDisabled={!closedThreadWarning && (loading || busy || Boolean(previewError) || (!proposal && !needsRePreview))}
        cancelDisabled={busy}
        onConfirm={() => void handleConfirm()}
        onCancel={handleCancel}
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
                      if (busy) return;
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
              {!loading && tasksState && tasksState.skippedGateCount > 0 && (
                <p className="goal-accept-close-note">{t('loopx.acceptClose.skippedGates', tasksState.skippedGateCount)}</p>
              )}
              {!loading && tasksState && tasksState.skippedMonitorCount > 0 && (
                <p className="goal-accept-close-note">{t('loopx.acceptClose.skippedMonitors', tasksState.skippedMonitorCount)}</p>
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

  useEffect(() => {
    setOpen(false);
  }, [goal.goalId]);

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
          key={goal.goalId}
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
