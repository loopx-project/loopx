import { useEffect, useRef, useState } from 'react';
import { getLoopxHostId } from './host-url';
import { fetchGoalTasks, fetchGoalTaskSessions, type GoalTaskSession, type GoalTasks } from './tasks';
import { buildCoreTaskDispatches, type CoreTaskDispatch } from './goal-dispatch-activity';

const POLL_MS = 8000;
const FAILURE_POLL_MS = 20000;
const pageVisible = () => typeof document === 'undefined' || document.visibilityState !== 'hidden';

/**
 * Quietly coalesced Goal task/session reads for the dispatch strip and task rows.
 * Both reads are scoped to one Goal and one active host; a late response after a
 * Goal/host change is discarded rather than borrowed by the next view.
 */
export function useGoalTaskActivity({
  token,
  goalId,
  enabled,
  refreshNonce = 0,
  includeTasks = true,
}: {
  token: string | undefined;
  goalId: string;
  enabled: boolean;
  refreshNonce?: number;
  /** Task rows already own the scoped Todo read; they request only session metadata. */
  includeTasks?: boolean;
}) {
  const hostId = getLoopxHostId();
  const [state, setState] = useState<{
    key: string;
    tasks: GoalTasks | null;
    sessions: GoalTaskSession[];
    taskDispatches: CoreTaskDispatch[];
  }>({ key: '', tasks: null, sessions: [], taskDispatches: [] });
  const stateRef = useRef(state);
  stateRef.current = state;

  useEffect(() => {
    if (!enabled || !goalId) return;
    const key = JSON.stringify([hostId, goalId]);
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | null = null;

    setState(previous => previous.key === key ? previous : { key, tasks: null, sessions: [], taskDispatches: [] });

    const once = async () => {
      controller?.abort();
      const current = new AbortController();
      controller = current;
      const [tasksResult, sessionsResult] = await Promise.allSettled([
        includeTasks ? fetchGoalTasks(token, goalId, current.signal, hostId) : Promise.resolve(null),
        fetchGoalTaskSessions(token, goalId, { signal: current.signal, hostId }),
      ]);
      if (!alive || current.signal.aborted || getLoopxHostId() !== hostId) return;
      const previous = stateRef.current.key === key ? stateRef.current : null;
      const tasks = includeTasks
        ? tasksResult.status === 'fulfilled' ? tasksResult.value : previous?.tasks ?? null
        : null;
      const sessions = sessionsResult.status === 'fulfilled' ? sessionsResult.value : previous?.sessions ?? [];
      const taskDispatches = tasks
        ? buildCoreTaskDispatches([...tasks.agent.tasks, ...tasks.user.tasks], sessions)
        : previous?.taskDispatches ?? [];
      setState({ key, tasks, sessions, taskDispatches });
      const failed = (includeTasks && tasksResult.status === 'rejected') || sessionsResult.status === 'rejected';
      timer = setTimeout(() => {
        timer = undefined;
        if (pageVisible()) void once();
      }, failed ? FAILURE_POLL_MS : POLL_MS);
    };

    const onVisible = () => {
      if (document.visibilityState === 'visible' && !timer) void once();
    };
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisible);
    void once();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      controller?.abort();
      if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisible);
    };
  }, [token, goalId, enabled, refreshNonce, includeTasks, hostId]);

  const key = JSON.stringify([hostId, goalId]);
  return state.key === key ? state : { tasks: null, sessions: [], taskDispatches: [] };
}
