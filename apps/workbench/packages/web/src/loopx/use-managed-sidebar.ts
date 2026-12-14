import { useEffect, useState } from 'react';
import type { Thread } from '../api';
import { managedSidebarSessions, type OriginalConversation } from './original-conversations';
import type { LoopxGoal } from './status';

type Directory = Map<string, OriginalConversation[]>;

/** Only local owners can discover receivers without a Workbench thread.
 * Follow the existing Goal refresh cadence. Never import a second writable thread. */
export function useManagedSidebar(token: string | undefined, goals: readonly LoopxGoal[] | undefined, threads: readonly Thread[]) {
  const [snapshot, setSnapshot] = useState<{ token: string; rows: Directory }>();
  const represented = JSON.stringify(threads.flatMap(({ loopx }) =>
    [loopx?.handoff?.sessionId, loopx?.managedLaunch?.sessionId].filter(Boolean)).sort());
  useEffect(() => {
    if (!token || !goals) { setSnapshot(undefined); return; }
    const controller = new AbortController();
    const { signal } = controller;
    const bound = new Set<string>(JSON.parse(represented));
    const rows: Directory = new Map();
    void (async () => {
      for (const goal of goals) {
        if (signal.aborted) return;
        if (!goal.registeredAgents?.length) continue;
        try {
          const sessions = await managedSidebarSessions(goal.goalId, goal.registeredAgents, bound, token, signal);
          if (sessions.length) rows.set(goal.goalId, sessions);
        } catch {
          // A failed directory cannot authorize a stale receiver. The Goal reader retains its retry.
        }
      }
      if (!signal.aborted) setSnapshot({ token, rows });
    })();
    return () => controller.abort();
  }, [token, goals, represented]);
  return token && snapshot?.token === token ? snapshot.rows : undefined;
}
