import { useCallback, useEffect, useMemo, useState } from 'react';
import type { Thread } from '../api';
import { managedSidebarGoals, managedSidebarSessions, type OriginalConversation } from './original-conversations';
import type { LoopxGoal } from './status';

export type SidebarOriginal = OriginalConversation & { goalTitle?: string };
type Directory = Map<string, SidebarOriginal[]>;

export type ManagedSidebarDirectory = Directory & {
  /** Includes sessions represented by local thread rows, which are hidden from the original leaves. */
  sessionById: ReadonlyMap<string, SidebarOriginal>;
  updateContinueGoal: (sessionId: string, continueGoal: boolean) => void;
};

function updateRows(directory: Directory, sessionId: string, continueGoal: boolean): Directory {
  let changed = false;
  const next: Directory = new Map();
  for (const [goalId, rows] of directory) {
    let goalChanged = false;
    const updated = rows.map(row => {
      if (row.sessionId !== sessionId || row.continueGoal === continueGoal) return row;
      goalChanged = true;
      return { ...row, continueGoal };
    });
    if (goalChanged) changed = true;
    next.set(goalId, goalChanged ? updated : rows);
  }
  return changed ? next : directory;
}

/** Discover local receivers without waiting for the full board. A directory
 * label is only a hint. Core rechecks membership and lifetime for every row. */
export function useManagedSidebar(token: string | undefined, goals: readonly LoopxGoal[] | undefined, threads: readonly Thread[]) {
  const [snapshot, setSnapshot] = useState<{ token: string; rows: Directory; observed: Directory }>();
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
              return { token: owner, rows, observed: previous?.token === owner ? previous.observed : new Map() };
            });
          };
          const publishObserved = (sessions: OriginalConversation[]) => {
            if (signal.aborted) return;
            setSnapshot(previous => {
              const observed = new Map(previous?.token === owner ? previous.observed : []);
              if (sessions.length) observed.set(goal.goalId, sessions.map(row => ({ ...row, goalTitle: goal.title })));
              else observed.delete(goal.goalId);
              return { token: owner, rows: previous?.token === owner ? previous.rows : new Map(), observed };
            });
          };
          const sessions = await managedSidebarSessions(goal.goalId, goal.registeredAgents, bound, owner, signal, publish, publishObserved)
            .catch(() => []);
          if (!sessions.length) publish([]);
        }
      }
      await Promise.all([read(token), read(token)]);
    })();
    return () => controller.abort();
  }, [token, goals, bound]);
  const updateContinueGoal = useCallback((sessionId: string, continueGoal: boolean) => {
    setSnapshot(previous => {
      if (!previous) return previous;
      const rows = updateRows(previous.rows, sessionId, continueGoal);
      const observed = updateRows(previous.observed, sessionId, continueGoal);
      return rows === previous.rows && observed === previous.observed ? previous : { ...previous, rows, observed };
    });
  }, []);
  return useMemo(() => {
    if (!token || snapshot?.token !== token) return;
    // Drop rows on binding or roster changes before the refresh completes.
    const current = new Map(goals?.map(goal => [goal.goalId, goal.registeredAgents]));
    const retainedFor = (rows: readonly SidebarOriginal[], id: string, representedOnly: boolean) =>
      rows.filter(row => (!representedOnly || !bound.has(row.sessionId))
        && (!goals || current.get(id)?.includes(row.agentId)));
    const visible: Directory = new Map();
    const sessionById = new Map<string, SidebarOriginal>();
    for (const [id, rows] of snapshot.rows) {
      const retained = retainedFor(rows, id, true);
      if (retained.length) visible.set(id, retained);
    }
    for (const [id, rows] of snapshot.observed) {
      for (const row of retainedFor(rows, id, false)) sessionById.set(row.sessionId, row);
    }
    // Tests and older Core responses may only have the visible projection.
    for (const rows of visible.values()) for (const row of rows) {
      if (!sessionById.has(row.sessionId)) sessionById.set(row.sessionId, row);
    }
    return Object.assign(visible, { sessionById, updateContinueGoal });
  }, [token, snapshot, goals, bound, updateContinueGoal]);
}
