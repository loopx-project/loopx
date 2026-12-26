import { useEffect, useMemo, useRef, useState } from 'react';
import type { Api, Thread } from '../api';
import { isAsyncSubagentManagedSession, type ManagedSessionSubagentsResponse } from './managed-subagents';
import type { OriginalConversation } from './original-conversations';

type Observation = Awaited<ReturnType<Api['threadSubagents']>>;

/** One background observation for the whole sidebar, regardless of the active page. */
export function useGoalSubagents(api: Api, threads: readonly Thread[], event: string) {
  // Keep the original selection priority. Activity can reorder the same members without
  // changing the observation, and a different URL would occupy another HTTP/1.1 slot.
  const members = useMemo(() => threads.filter(t => t.agentSessionId).slice(0, 64)
    .sort((a, b) => a.id < b.id ? -1 : a.id > b.id ? 1 : 0), [threads]);
  const identity = JSON.stringify(members.map(t => [t.id, t.agentSessionId]));
  const revision = JSON.stringify(members.map(t => [t.status, t.doneAt]));
  const running = members.some(t => t.status === 'running');
  const scope = useMemo(() => ({ api, ids: (JSON.parse(identity) as [string, string][]).map(([id]) => id) }),
    [api, identity]);
  const [snapshot, setSnapshot] = useState<{ scope: typeof scope; result: Observation }>();
  const refresh = useRef<() => void>();
  const parentRunning = useRef(running);

  useEffect(() => {
    if (scope.api.demo || !scope.ids.length) return;
    const owner = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    let again = false;
    let childRunning = false;
    const read = async () => {
      if (document.hidden || owner.signal.aborted) return;
      if (pending) { again = true; return; }
      clearTimeout(timer);
      pending = true;
      try {
        // A large host observation can take minutes. Bound a lost request without
        // using the much shorter polling interval as a deadline for a healthy read.
        const signal = AbortSignal.any([owner.signal, AbortSignal.timeout(600_000)]);
        const result = await scope.api.threadSubagents(scope.ids, signal);
        signal.throwIfAborted();
        childRunning = Object.values(result.byThread).some(rows => rows.some(row => row.status === 'running'));
        setSnapshot({ scope, result });
      } catch { /* A missed observation does not establish that native work ended. */ }
      if (owner.signal.aborted) return;
      pending = false;
      // Only actual changes can request one catch-up. Periodic ticks never accumulate.
      if (again) {
        again = false;
        void read();
      } else {
        timer = setTimeout(read, parentRunning.current || childRunning ? 3000 : 10_000);
      }
    };
    refresh.current = read;
    document.addEventListener('visibilitychange', read);
    return () => {
      refresh.current = undefined;
      document.removeEventListener('visibilitychange', read);
      clearTimeout(timer);
      owner.abort();
    };
  }, [scope]);
  useEffect(() => {
    parentRunning.current = running;
    refresh.current?.();
  }, [scope, running, revision, event]);
  return snapshot?.scope === scope ? snapshot.result : undefined;
}

/** Background observation of native host subagents for LoopX managed sessions in the sidebar. */
export function useManagedSessionSubagents(
  api: Api,
  sessions: readonly OriginalConversation[],
): ManagedSessionSubagentsResponse | undefined {
  const members = useMemo(
    () => sessions
      .filter(isAsyncSubagentManagedSession)
      .slice(0, 64)
      .sort((a, b) => (a.sessionId < b.sessionId ? -1 : a.sessionId > b.sessionId ? 1 : 0)),
    [sessions],
  );
  const identity = JSON.stringify(members.map(session => session.sessionId));
  const revision = JSON.stringify(members.map(session => [session.sessionId, Boolean(session.activeTurnId)]));
  const running = members.some(session => Boolean(session.activeTurnId));
  const scope = useMemo(
    () => ({ api, ids: JSON.parse(identity) as string[] }),
    [api, identity],
  );
  const [snapshot, setSnapshot] = useState<{ scope: typeof scope; result: ManagedSessionSubagentsResponse }>();
  const refresh = useRef<() => void>();
  const parentRunning = useRef(running);

  useEffect(() => {
    if (scope.api.demo || !scope.ids.length) return;
    const owner = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    let again = false;
    let childRunning = false;
    let failures = 0;
    const read = async () => {
      if (document.hidden || owner.signal.aborted) return;
      if (pending) { again = true; return; }
      clearTimeout(timer);
      pending = true;
      try {
        const signal = AbortSignal.any([owner.signal, AbortSignal.timeout(600_000)]);
        const result = await scope.api.managedSessionSubagents(scope.ids, signal);
        signal.throwIfAborted();
        failures = 0;
        childRunning = Object.values(result.bySession).some(rows => rows.some(row => row.status === 'running'));
        setSnapshot({ scope, result });
      } catch {
        // Keep last valid snapshot and back off on incomplete scans or transient errors.
        failures += 1;
      }
      if (owner.signal.aborted) return;
      pending = false;
      if (again) {
        again = false;
        void read();
      } else if (parentRunning.current || childRunning) {
        const delayMs = failures === 0 ? 3_000 : failures === 1 ? 8_000 : failures === 2 ? 15_000 : 30_000;
        timer = setTimeout(read, delayMs);
      }
    };
    refresh.current = read;
    document.addEventListener('visibilitychange', read);
    return () => {
      refresh.current = undefined;
      document.removeEventListener('visibilitychange', read);
      clearTimeout(timer);
      owner.abort();
    };
  }, [scope]);

  useEffect(() => {
    parentRunning.current = running;
    refresh.current?.();
  }, [scope, running, revision]);

  return snapshot?.scope === scope ? snapshot.result : undefined;
}
