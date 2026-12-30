import { createContext, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { hasLinkedReceiver, isIsolatedGoalLink } from './launch';
import type { Thread } from '../api';
import { managedSidebarGoals, managedSidebarSessions, originalConversations, type OriginalConversation } from './original-conversations';
import type { LoopxGoal } from './status';

export type SidebarOriginal = OriginalConversation & { goalTitle?: string };
type Directory = Map<string, SidebarOriginal[]>;
type Activity = Pick<OriginalConversation, 'sessionId' | 'goalId' | 'agentId' | 'instance' | 'activeTurnId' | 'continueGoal'>;
export const ObserveManagedActivity = createContext<((activity: Activity) => void) | undefined>(undefined);

/** A local link is a lookup hint. Only the member directory can verify its activity. */
export function sidebarReceiver(thread: Thread) {
  const binding = thread.loopx;
  if (!binding || isIsolatedGoalLink(thread) || !hasLinkedReceiver(binding)) return;
  const { handoff, managedLaunch } = binding;
  if (!handoff && !managedLaunch?.confirmed) return;
  const sessionId = handoff ? handoff.sessionId : managedLaunch?.sessionId;
  const agentId = handoff ? handoff.source.agentId : binding.managedAgentId;
  if (sessionId && agentId) return { sessionId, agentId, goalId: binding.goalId, instance: binding.goalInstanceId };
}

/** Cached directory rows can outlive a link while the next page is pending. */
export function verifiedSidebarReceiver(thread: Thread, sessions?: ReadonlyMap<string, SidebarOriginal>) {
  const hint = sidebarReceiver(thread);
  if (!hint) return;
  const session = sessions?.get(hint.sessionId);
  if (session && session.goalId === hint.goalId && session.instance === hint.instance
    && session.agentId === hint.agentId) return session;
}

/** Thread scans and the board refresh independently. A disagreement cannot
 * tell us which arrived late. Keep the saved label and local activity until
 * they agree, without changing the binding or declaring the Goal deleted. */
export function alignSidebarThreads(threads: Thread[], goals?: readonly LoopxGoal[]): Thread[] {
  if (!goals?.length) return threads;
  const instances = new Map(goals.map(goal => [goal.goalId, goal.goalInstanceId]));
  return threads.map(thread => {
    const link = thread.loopx;
    if (!link?.goalInstanceId || isIsolatedGoalLink(thread)) return thread;
    // A preview may already carry a replacement title without its instance.
    if (!instances.has(link.goalId) || instances.get(link.goalId) === link.goalInstanceId) return thread;
    return { ...thread, loopxInfo: {
      goalId: link.goalId, goalTitle: link.goalTitle || link.goalId,
      basis: link.basis ?? 'workbench', source: link.source ?? 'binding', instanceUnverified: true,
    } };
  });
}

export function useGoalThreadView(source: Thread[], goals: readonly LoopxGoal[] | undefined, selectedId: string | null) {
  const threads = useMemo(() => alignSidebarThreads(source, goals), [source, goals]);
  const selected = threads.find(thread => thread.id === selectedId) ?? null;
  return { threads, selected };
}

/** Identity key covering only the fields that affect sidebar session discovery. */
export function sidebarGoalsKey(goals: readonly LoopxGoal[]): string {
  return goals
    .map(goal => `${goal.goalId}\0${goal.goalInstanceId ?? ''}\0${goal.title}\0${(goal.registeredAgents ?? []).join('\u0001')}`)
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

// The same session ID may be observed under a different Goal lifetime during a refresh.
function activityKey({ goalId, instance, agentId, sessionId }: Activity): string {
  return JSON.stringify([goalId, instance, agentId, sessionId]);
}

function withActivity(row: SidebarOriginal, update?: Activity) {
  if (!update || row.sessionId !== update.sessionId || row.goalId !== update.goalId
    || row.agentId !== update.agentId || row.instance !== update.instance
    || (row.activeTurnId === update.activeTurnId && row.continueGoal === update.continueGoal)) return row;
  return { ...row, activeTurnId: update.activeTurnId, continueGoal: update.continueGoal };
}

/** Discover local receivers without waiting for the full board. A directory
 * label is only a hint. Core rechecks membership and lifetime for every row.
 * null means initial status pending (links only), undefined allows discovery
 * through the fallback registry after status failed. */
export function useManagedSidebar(token: string | undefined, goals: readonly LoopxGoal[] | null | undefined, threads: readonly Thread[]) {
  // A verified attachment can recover without a direct session link or a
  // roster change. Recheck the directory once per distinct active lifetime.
  const { links, attachments } = useMemo(() => {
    const receivers = new Set<string>();
    const pinned = new Set<string>();
    for (const thread of threads) {
      const hint = sidebarReceiver(thread);
      if (hint) receivers.add(JSON.stringify(hint));
      else if (thread.loopx?.goalInstanceId && !isIsolatedGoalLink(thread)) {
        pinned.add(JSON.stringify([thread.loopx.goalId, thread.loopx.goalInstanceId]));
      }
    }
    return { links: [...receivers].sort().join('\n'), attachments: [...pinned].sort().join('\n') };
  }, [threads]);
  const [snapshot, setSnapshot] = useState<{ token: string; rows: Directory }>();
  // Preserve only observations made during this directory read. A late page
  // must not restore a setting the owner just disabled or a turn that ended.
  const pendingReads = useRef<{ token: string; updates: Map<string, Activity> } | null>(null);
  const observe = useCallback((activity: Activity) => {
    if (pendingReads.current?.token === token) pendingReads.current?.updates.set(activityKey(activity), activity);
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
    const hints = links ? links.split('\n').map(line => JSON.parse(line) as NonNullable<ReturnType<typeof sidebarReceiver>>) : [];
    const linked = new Set(hints.map(hint => hint.sessionId));
    const verified: Directory = new Map();
    function publish(goalId: string, incoming: SidebarOriginal[]) {
      if (signal.aborted) return;
      verified.set(goalId, incoming);
      const group = incoming.map(row => withActivity(row, updates.get(activityKey(row))));
      setSnapshot(previous => {
        const rows = new Map(previous && previous.token === token ? previous.rows : []);
        if (group.length) rows.set(goalId, group);
        else rows.delete(goalId);
        return { token: token!, rows };
      });
    }
    if (!goals) setSnapshot(undefined);
    void (async () => {
      const scopes = goals
        ? goals.filter(goal => goal.registeredAgents?.length)
        : goals === null ? [] : await managedSidebarGoals(token, signal).catch(() => []);
      const byGoal = new Map(scopes.map(goal => [goal.goalId, goal]));
      const pending = scopes.values();
      const bound = hints.values();
      // Resolve links independently of inventory. Check every identity with
      // Core, even when a different member or an entire index never returns.
      async function readBound(owner: string) {
        for (const hint of bound) {
          if (signal.aborted) return;
          const goal = byGoal.get(hint.goalId);
          if (goals !== null && (!goal || (goal.registeredAgents && !goal.registeredAgents.includes(hint.agentId)))) continue;
          const rows = await originalConversations(hint.goalId, hint.agentId, owner, signal, null, hint.sessionId).catch(() => []);
          const match = rows.find(row => row.sessionId === hint.sessionId && row.instance === hint.instance);
          const group = verified.get(hint.goalId) ?? [];
          if (!match) {
            if (signal.aborted) return;
            setSnapshot(previous => {
              if (!previous || previous.token !== token) return previous;
              const current = previous.rows.get(hint.goalId);
              if (!current?.some(row => row.sessionId === hint.sessionId && row.instance === hint.instance)) return previous;
              const rows = new Map(previous.rows);
              rows.set(hint.goalId, current.filter(row => row.sessionId !== hint.sessionId || row.instance !== hint.instance));
              return { token: previous.token, rows };
            });
          } else if (!group.some(row => row.sessionId === match.sessionId)) {
            publish(hint.goalId, [...group, { ...match, goalTitle: goal?.title }]);
          }
        }
      }
      async function readIndex(owner: string) {
        for (const goal of pending) {
          if (signal.aborted) return;
          const show = (sessions: OriginalConversation[]) => {
            const direct = verified.get(goal.goalId)?.filter(row => linked.has(row.sessionId)) ?? [];
            publish(goal.goalId, [...direct, ...sessions.map(row => ({ ...row, goalTitle: goal.title }))]);
          };
          const sessions = await managedSidebarSessions(goal.goalId, goal.registeredAgents, owner, signal, show, linked)
            .catch(() => []);
          if (!sessions.length) show([]);
        }
      }
      await Promise.all([readBound(token), readBound(token), readIndex(token), readIndex(token)]);
      if (!signal.aborted) pendingReads.current = null;
    })();
    return () => { controller.abort(); pendingReads.current = null; };
  }, [token, goals, links, attachments]);
  return useMemo(() => {
    if (!token || snapshot?.token !== token) return { observe: token ? observe : undefined };
    // An isolated link only reserves its own lifetime. Keep the session-wide
    // reservation for active links and when either lifetime is unknown.
    const bound = new Map<string, Set<string | null>>();
    const attached = new Map<string, string | null>();
    const isolatedInstances = new Map<string, Set<string>>();
    for (const thread of threads) {
      const binding = thread.loopx;
      if (!binding) continue;
      const isolated = isIsolatedGoalLink(thread);
      if (binding.goalInstanceId && isolated) {
        const instances = isolatedInstances.get(binding.goalId) ?? new Set<string>();
        instances.add(binding.goalInstanceId);
        isolatedInstances.set(binding.goalId, instances);
      } else if (binding.goalInstanceId) {
        const { goalId, goalInstanceId } = binding;
        const previous = attached.get(goalId);
        // Conflicting pins leave the group ambiguous regardless of thread order.
        attached.set(goalId, previous === undefined || previous === goalInstanceId ? goalInstanceId : null);
      }
      const instance = isolated ? binding.goalInstanceId || null : null;
      for (const id of [binding.handoff?.sessionId, binding.managedLaunch?.sessionId]) {
        if (!id) continue;
        const instances = bound.get(id) ?? new Set<string | null>();
        instances.add(instance);
        bound.set(id, instances);
      }
    }
    const managedSessions = new Map<string, SidebarOriginal>();
    // Drop rows on binding or roster changes before the refresh completes.
    const current = new Map(goals?.map(goal => [goal.goalId, goal]));
    const originals: Directory = new Map();
    for (const [id, rows] of snapshot.rows) {
      // Unbound originals share a group by Goal ID. A cached row must not
      // follow a replacement into that group, even before the effect runs.
      const goal = current.get(id);
      const active = attached.get(id);
      const visible: SidebarOriginal[] = [];
      for (const row of rows) {
        if (goals && !goal?.registeredAgents?.includes(row.agentId)) continue;
        if (goal?.goalInstanceId && row.instance !== goal.goalInstanceId) continue;
        const instances = bound.get(row.sessionId);
        if (instances && (!row.instance || instances.has(null) || instances.has(row.instance))) {
          managedSessions.set(row.sessionId, row);
          continue;
        }
        // While no attachment is current, cached siblings from a missing or
        // unverified instance must not create a live group under a reused ID.
        if (active === undefined ? row.instance && isolatedInstances.get(id)?.has(row.instance)
          : active === null || row.instance !== active) continue;
        if (goals !== null) visible.push(row);
      }
      if (visible.length) originals.set(id, visible);
    }
    return { originals, managedSessions, observe };
  }, [token, snapshot, goals, threads, observe]);
}
