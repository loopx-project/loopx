import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import type { Thread } from '../api';
import { boardStage } from '../sidebar';
import { getLoopxHostId } from '../loopx/host-url';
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

/** Thrown inside one closeout batch when its confirmed binding no longer holds. */
const BATCH_STOPPED = Symbol('goal-closeout-batch-stopped');

/**
 * Whether a Goal awaits the person's acceptance closeout in Core:
 * - an agent reported 待验收 on one of the Goal's conversations and the person has not closed it
 *   (the board's own judgement, minus its default column: a conversation that never reported
 *   anything is not a delivered result), or
 * - the person already accepted a conversation — the chat acceptance word or the board's done —
 *   while the Goal in Core is still active. Their word closes the conversation, never the Goal:
 *   this entry must survive so the Core closeout path stays reachable.
 */
export function goalAwaitingAcceptance(threads: ReadonlyArray<Pick<Thread, 'id' | 'waiting' | 'waitingReason' | 'unread' | 'status' | 'doneAt' | 'report' | 'snoozedUntil'>>): boolean {
  return threads.some(thread => {
    if (thread.report && boardStage(thread) === 'review') return true;
    return Boolean(thread.doneAt) && !thread.report;
  });
}

/** The Goal's open, finishable Todos a closeout marks done; standing monitors and archived rows stay. */
export function closeoutTodos(goal: GoalTasks): Task[] {
  return [...goal.user.tasks, ...goal.agent.tasks]
    .filter(task => task.state === 'open' && isWork(task) && task.taskClass !== 'continuous_monitor');
}

/**
 * The Goal's one-click acceptance closeout: shown while the Goal is active and an agent reported
 * 待验收 (or the person already accepted a bound conversation). Confirming completes the Goal's
 * open Todos and stops the Goal through the core's typed actions — the person's own acceptance,
 * never the agent closing its own Goal.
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
  const planRead = useRef<AbortController | null>(null);
  const batchAbort = useRef<AbortController | null>(null);
  const unmountedRef = useRef(false);
  useEffect(() => () => {
    // Leaving the page stops the whole batch: the abort travels to unsent steps and to the
    // one-click retry loop; requests already in flight stay on the machine they targeted.
    unmountedRef.current = true;
    batchAbort.current?.abort();
    planRead.current?.abort();
  }, []);
  useEffect(() => { setPlan(null); setPlanFailed(false); setError(''); setNotice(''); }, [goalId, awaiting]);
  if (!awaiting) return null;

  const readPlan = async () => {
    setPlan(null);
    setPlanFailed(false);
    const controller = new AbortController();
    planRead.current = controller;
    try {
      setPlan(await fetchGoalTasks(token, goalId, controller.signal));
    } catch {
      if (controller.signal.aborted) return;
      setPlanFailed(true);
    }
  };

  const stopGoal = async (ensureBound: () => void, signal: AbortSignal, hostId: string | null) => {
    const summary = t('loopx.closeout.summary', goalTitle);
    // The person already confirmed in the dialog; stop applies directly, retrying once on stale.
    for (let attempt = 0; attempt < 2; attempt++) {
      ensureBound();
      const proposal = await previewLifecycle(token, goalId, 'stop', { summary, signal, hostId });
      if (proposal.status !== 'preview_ready') {
        throw new Error(proposal.error ?? proposal.status);
      }
      try {
        ensureBound();
        const applied = await applyLifecycle(token, proposal.proposalId, { hostId, signal });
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
    // One confirmation binds the whole batch to the machine, identity, goal and displayed plan
    // the person confirmed. Nothing re-reads the active machine mid-batch, and a machine switch
    // or unmount stops every unsent step — including the stop and one-click stale retries.
    const capturedHostId = getLoopxHostId();
    const controller = new AbortController();
    batchAbort.current = controller;
    const bindingLost = () => controller.signal.aborted || unmountedRef.current || getLoopxHostId() !== capturedHostId;
    const ensureBound = () => { if (bindingLost()) throw BATCH_STOPPED; };
    let applied = 0;
    let total = 0;
    flight.current = true;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const tasks = plan ?? await fetchGoalTasks(token, goalId, controller.signal, capturedHostId);
      const todos = closeoutTodos(tasks);
      total = todos.length;
      const actorAgents = knownAgents(tasks);
      for (const todo of todos) {
        ensureBound();
        const result = await executeTodoMutationOneClick(token, {
          goalId,
          todoId: todo.id,
          role: todo.role,
          taskClass: todo.taskClass,
          kind: 'complete',
          summary: `Accept goal ${goalId}: complete ${todo.id}`,
          agentId: defaultTodoActorAgent(todo, actorAgents, tasks.registeredAgents !== undefined) || undefined,
        }, controller.signal, capturedHostId);
        ensureBound();
        if (result.stale) throw new TodoApiError(409, 'action_stale', t('loopx.tasks.mutation.stale'));
        // Only an explicit applied receipt advances the batch; a gated, failed or unknown
        // proposal (with or without error text) stops it before the stop step.
        if (result.status !== 'applied') throw new TodoApiError(502, 'todo_mutation_failed', result.error ?? result.status);
        applied += 1;
      }
      await stopGoal(ensureBound, controller.signal, capturedHostId);
      if (unmountedRef.current) return;
      setNotice(t('loopx.closeout.done'));
      setOpen(false);
      onChanged?.();
    } catch (cause) {
      if (cause === BATCH_STOPPED) {
        // Already-sent operations stay on the captured machine. Read nothing here: the next
        // confirmation re-reads the fresh state, shows the remaining Todos, and needs the
        // person's confirmation again before anything else is written.
        if (!unmountedRef.current) {
          setError(t('loopx.closeout.interrupted', applied, total));
          setPlan(null);
          setOpen(false);
        }
        return;
      }
      if (controller.signal.aborted || unmountedRef.current || getLoopxHostId() !== capturedHostId) return;
      setError(t('loopx.closeout.failed', cause instanceof Error ? cause.message : String(cause)));
    } finally {
      flight.current = false;
      if (!unmountedRef.current) setBusy(false);
      if (batchAbort.current === controller) batchAbort.current = null;
    }
  };

  const todos = plan ? closeoutTodos(plan) : null;
  const kept = plan ? [...plan.user.tasks, ...plan.agent.tasks]
    .filter(task => task.state !== 'done' && (task.taskClass === 'continuous_monitor' || task.state === 'blocked' || task.state === 'deferred')).length : 0;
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
      confirmDisabled={busy || plan === null}
      cancelDisabled={busy}
      onConfirm={() => void confirm()}
      onCancel={() => { if (!busy) setOpen(false); }}
    >
      {planFailed ? <p role="alert" className="goal-failure">{t('loopx.closeout.planUnavailable')} <button type="button" className="ghost" onClick={() => void readPlan()}>{t('common.retry')}</button></p>
        : todos ? <p>{t('loopx.closeout.confirmBody', todos.length, kept)}</p> : <p role="status">{t('common.loading')}</p>}
      {todos && todos.length ? <ul className="goal-closeout-todos">{todos.slice(0, 5).map(todo => <li key={todo.id}>{todo.title}</li>)}{todos.length > 5 ? <li>{t('loopx.closeout.moreTodos', todos.length - 5)}</li> : null}</ul> : null}
      {error ? <p role="alert" className="goal-failure">{error}</p> : null}
    </Dialog> : null}
  </>;
}
