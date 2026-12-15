import { useEffect, useMemo, useState } from 'react';
import type { Thread } from '../api';
import { managedSidebarGoals, managedSidebarSessions, type OriginalConversation } from './original-conversations';
import type { LoopxGoal } from './status';

export type SidebarOriginal = OriginalConversation & { goalTitle?: string };
type Directory = Map<string, SidebarOriginal[]>;

/** Discover local receivers without waiting for the full board. A directory
 * label is only a hint. Core rechecks membership and lifetime for every row. */
export function useManagedSidebar(token: string | undefined, goals: readonly LoopxGoal[] | undefined, threads: readonly Thread[]) {
  const [snapshot, setSnapshot] = useState<{ token: string; rows: Directory }>();
  const represented = JSON.stringify(threads.flatMap(({ loopx }) =>
    [loopx?.handoff?.sessionId, loopx?.managedLaunch?.sessionId].filter(Boolean)).sort());
  const bound = useMemo(() => new Set<string>(JSON.parse(represented)), [represented]);
  useEffect(() => {
    if (!token) { setSnapshot(undefined); return; }
    const controller = new AbortController();
    const { signal } = controller;
    // Never restore rows from a previous roster when a board read fails.
    if (!goals) setSnapshot(undefined);
    void (async () => {
      const scopes = goals
        ? goals.filter(goal => goal.registeredAgents?.length)
        : await managedSidebarGoals(token, signal).catch(() => []);
      // Two low-priority lanes leave room for the active conversation.
      const pending = scopes.values();
      async function read(owner: string) {
        for (const goal of pending) {
          if (signal.aborted) return;
          const publish = (sessions: OriginalConversation[]) => {
            if (signal.aborted) return;
            setSnapshot(previous => {
              const rows = new Map(previous?.token === owner ? previous.rows : []);
              if (sessions.length) rows.set(goal.goalId, sessions.map(row => ({ ...row, goalTitle: goal.title })));
              else rows.delete(goal.goalId);
              return { token: owner, rows };
            });
          };
          const sessions = await managedSidebarSessions(goal.goalId, goal.registeredAgents, bound, owner, signal, publish)
            .catch(() => []);
          if (!sessions.length) publish([]);
        }
      }
      await Promise.all([read(token), read(token)]);
    })();
    return () => controller.abort();
  }, [token, goals, bound]);
  return useMemo(() => {
    if (!token || snapshot?.token !== token) return;
    // Drop rows on binding or roster changes before the refresh completes.
    const current = new Map(goals?.map(goal => [goal.goalId, goal.registeredAgents]));
    const visible: Directory = new Map();
    for (const [id, rows] of snapshot.rows) {
      const retained = rows.filter(row => !bound.has(row.sessionId) && (!goals || current.get(id)?.includes(row.agentId)));
      if (retained.length) visible.set(id, retained);
    }
    return visible;
  }, [token, snapshot, goals, bound]);
}
