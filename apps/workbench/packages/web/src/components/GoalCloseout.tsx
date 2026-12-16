import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import type { Thread } from '../api';
import { boardStage } from '../sidebar';
import {
  executeTodoMutationOneClick,
  fetchGoalTasks,
  isWork,
  knownAgents,
  TodoApiError,
  type GoalTasks,
  type Task,
} from '../loopx/tasks';
import { defaultTodoActorAgent } from '../loopx/mutation-payload';
import { ActionError, applyLifecycle, previewLifecycle } from '../loopx/actions';
import { Dialog } from './Dialog';

/**
 * Whether a Goal awaits the person's acceptance: an agent reported 待验收 on one of the Goal's
 * conversations and the person has not closed that conversation. The board's own judgement is
 * reused, minus its default column: a conversation that never reported anything is not a
 * delivered result waiting for acceptance.
 */
export function goalAwaitingAcceptance(threads: ReadonlyArray<Pick<Thread, 'id' | 'waiting' | 'waitingReason' | 'unread' | 'status' | 'doneAt' | 'report' | 'snoozedUntil'>>): boolean {
  return threads.some(thread => Boolean(thread.report) && boardStage(thread) === 'review');
}

/** The Goal's open, finishable Todos a closeout marks done; standing monitors and archived rows stay. */
export function closeoutTodos(goal: GoalTasks): Task[] {
  return [...goal.user.tasks, ...goal.agent.tasks]
    .filter(task => task.state === 'open' && isWork(task) && task.taskClass !== 'continuous_monitor');
}

/**
 * The Goal's one-click acceptance closeout: shown while the Goal is active and an agent reported
 * 待验收. Confirming completes the Goal's open Todos and stops the Goal through the core's typed
 * actions — the person's own acceptance, never the agent closing its own Goal.
 */
export function GoalCloseout({ token, goalId, goalTitle, threads, onChanged }: {
  token: string | undefined;
  goalId: string;
  goalTitle: string;
  threads: readonly Thread[];
  onChanged?: () => void;
}) {
  const awaiting = goalAwaitingAcceptance(threads);
  const [open, setOpen] = useState(false);
  const [plan, setPlan] = useState<GoalTasks | null>(null);
  const [planFailed, setPlanFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const flight = useRef(false);
  useEffect(() => { setPlan(null); setPlanFailed(false); setError(''); setNotice(''); }, [goalId, awaiting]);
  if (!awaiting) return null;

  const readPlan = async () => {
    setPlan(null);
    setPlanFailed(false);
    try {
      setPlan(await fetchGoalTasks(token, goalId));
    } catch {
      setPlanFailed(true);
    }
  };

  const stopGoal = async () => {
    const summary = t('loopx.closeout.summary', goalTitle);
    // The person already confirmed in the dialog; stop applies directly, retrying once on stale.
    for (let attempt = 0; attempt < 2; attempt++) {
      const proposal = await previewLifecycle(token, goalId, 'stop', { summary });
      if (proposal.status !== 'preview_ready') {
        throw new Error(proposal.error ?? proposal.status);
      }
      try {
        const applied = await applyLifecycle(token, proposal.proposalId);
        if (applied.stale && attempt === 0) continue;
        if (applied.status !== 'applied') throw new Error(applied.error ?? applied.status);
        return;
      } catch (cause) {
        if (attempt === 0 && cause instanceof ActionError && cause.isStale) continue;
        throw cause;
      }
    }
  };

  const confirm = async () => {
    if (flight.current || !awaiting) return;
    flight.current = true;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const tasks = plan ?? await fetchGoalTasks(token, goalId);
      const todos = closeoutTodos(tasks);
      const actorAgents = knownAgents(tasks);
      for (const todo of todos) {
        const result = await executeTodoMutationOneClick(token, {
          goalId,
          todoId: todo.id,
          role: todo.role,
          taskClass: todo.taskClass,
          kind: 'complete',
          summary: `Accept goal ${goalId}: complete ${todo.id}`,
          agentId: defaultTodoActorAgent(todo, actorAgents, tasks.registeredAgents !== undefined) || undefined,
        });
        if (result.stale) throw new TodoApiError(409, 'action_stale', t('loopx.tasks.mutation.stale'));
        if (result.error || result.status === 'failed') {
          throw new TodoApiError(502, 'todo_mutation_failed', result.error ?? result.status);
        }
      }
      await stopGoal();
      setNotice(t('loopx.closeout.done'));
      setOpen(false);
      onChanged?.();
    } catch (cause) {
      setError(t('loopx.closeout.failed', cause instanceof Error ? cause.message : String(cause)));
    } finally {
      flight.current = false;
      setBusy(false);
    }
  };

  const todos = plan ? closeoutTodos(plan) : null;
  const kept = plan ? [...plan.user.tasks, ...plan.agent.tasks].filter(task => task.state !== 'done' && (task.taskClass === 'continuous_monitor' || task.state === 'blocked' || task.state === 'deferred')).length : 0;
  return <>
    <div className="goal-closeout" data-testid="goal-closeout">
      <button type="button" className="primary" data-testid="goal-closeout-btn" onClick={() => { setOpen(true); void readPlan(); }}>
        {t('loopx.closeout.action')}
      </button>
      {notice ? <p role="status" className="goal-closeout-note">{notice}</p> : null}
      {error && !open ? <p role="alert" className="goal-failure">{error}</p> : null}
    </div>
    {open ? <Dialog
      title={t('loopx.closeout.dialogTitle')}
      confirmLabel={t('loopx.closeout.action')}
      confirmDisabled={busy}
      cancelDisabled={busy}
      onConfirm={() => void confirm()}
      onCancel={() => { if (!busy) setOpen(false); }}
    >
      {planFailed ? <p role="alert" className="goal-failure">{t('loopx.closeout.planUnavailable')}</p>
        : todos ? <p>{t('loopx.closeout.confirmBody', todos.length, kept)}</p> : <p role="status">{t('common.loading')}</p>}
      {todos && todos.length ? <ul className="goal-closeout-todos">{todos.slice(0, 5).map(todo => <li key={todo.id}>{todo.title}</li>)}{todos.length > 5 ? <li>{t('loopx.closeout.moreTodos', todos.length - 5)}</li> : null}</ul> : null}
      {error ? <p role="alert" className="goal-failure">{error}</p> : null}
    </Dialog> : null}
  </>;
}
