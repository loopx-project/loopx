import { createContext, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Thread } from '../api';
import { managedSidebarGoals, managedSidebarSessions, type OriginalConversation } from './original-conversations';
import type { LoopxGoal } from './status';

export type SidebarOriginal = OriginalConversation & { goalTitle?: string };
type Directory = Map<string, SidebarOriginal[]>;
type Activity = Pick<OriginalConversation, 'sessionId' | 'goalId' | 'agentId' | 'instance' | 'activeTurnId' | 'continueGoal'>;
export const ObserveManagedActivity = createContext<((activity: Activity) => void) | undefined>(undefined);

/** Identity key covering only the fields that affect sidebar session discovery. */
export function sidebarGoalsKey(goals: readonly LoopxGoal[]): string {
  return goals
    .map(goal => `${goal.goalId}\0${goal.title}\0${(goal.registeredAgents ?? []).join('\u0001')}`)
    .join('\n');
}

/** Reuse the previous array when only unrelated status metadata changed. */
export function stabilizeSidebarGoals<T extends LoopxGoal>(
  previous: { key: string; goals: readonly T[] } | null,
  next: readonly T[] | undefined,
): { key: string; goals: readonly T[] } | null {
  if (!next) return null;
  const key = sidebarGoalsKey(next);
  if (previous && previous.key === key) return previous;
  return { key, goals: next };
}

function withActivity(row: SidebarOriginal, update?: Activity) {
  if (!update || row.sessionId !== update.sessionId || row.goalId !== update.goalId
    || row.agentId !== update.agentId || row.instance !== update.instance
    || (row.activeTurnId === update.activeTurnId && row.continueGoal === update.continueGoal)) return row;
  return { ...row, activeTurnId: update.activeTurnId, continueGoal: update.continueGoal };
}

/** Discover local receivers without waiting for the full board. A directory
 * label is only a hint. Core rechecks membership and lifetime for every row. */
export function useManagedSidebar(token: string | undefined, goals: readonly LoopxGoal[] | undefined, threads: readonly Thread[]) {
  const [snapshot, setSnapshot] = useState<{ token: string; rows: Directory }>();
  // Preserve only observations made during this directory read. A late page
  // must not restore a setting the owner just disabled or a turn that ended.
  const pendingReads = useRef<{ token: string; updates: Map<string, Activity> } | null>(null);
  const observe = useCallback((activity: Activity) => {
    if (pendingReads.current?.token === token) pendingReads.current?.updates.set(activity.sessionId, activity);
    setSnapshot(previous => {
      if (!previous || previous.token !== token) return previous;
      const group = previous.rows.get(activity.goalId);
      if (!group) return previous;
      const next = group.map(row => withActivity(row, activity));
      if (next.every((row, i) => row === group[i])) return previous;
      return { token: previous.token, rows: new Map(previous.rows).set(activity.goalId, next) };
    });
  }, [token]);
  useEffect(() => {
    if (!token) { setSnapshot(undefined); return; }
    const updates = new Map<string, Activity>();
    pendingReads.current = { token, updates };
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
            const verified = sessions.map(row => ({
              ...withActivity(row, updates.get(row.sessionId)), goalTitle: goal.title,
            }));
            setSnapshot(previous => {
              const rows = new Map(previous?.token === owner ? previous.rows : []);
              if (verified.length) rows.set(goal.goalId, verified);
              else rows.delete(goal.goalId);
              return { token: owner, rows };
            });
          };
          const sessions = await managedSidebarSessions(goal.goalId, goal.registeredAgents, owner, signal, publish)
            .catch(() => []);
          if (!sessions.length) publish([]);
        }
      }
      await Promise.all([read(token), read(token)]);
      if (!signal.aborted) pendingReads.current = null;
    })();
    return () => { controller.abort(); pendingReads.current = null; };
  }, [token, goals]);
  return useMemo(() => {
    if (!token || snapshot?.token !== token) return { observe: token ? observe : undefined };
    // Bindings change where a verified session appears, never what we fetch.
    const bound = new Set(threads.flatMap(({ loopx }) =>
      [loopx?.handoff?.sessionId, loopx?.managedLaunch?.sessionId].filter(Boolean)));
    const managedSessions = new Map<string, SidebarOriginal>();
    // Drop rows on binding or roster changes before the refresh completes.
    const current = new Map(goals?.map(goal => [goal.goalId, goal.registeredAgents]));
    const originals: Directory = new Map();
    for (const [id, rows] of snapshot.rows) {
      const visible: SidebarOriginal[] = [];
      for (const row of rows) {
        if (goals && !current.get(id)?.includes(row.agentId)) continue;
        if (bound.has(row.sessionId)) managedSessions.set(row.sessionId, row);
        else visible.push(row);
      }
      if (visible.length) originals.set(id, visible);
    }
    return { originals, managedSessions, observe };
  }, [token, snapshot, goals, threads, observe]);
}
