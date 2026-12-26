import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Api, Thread } from '../api';
import {
  isAsyncSubagentManagedSession,
  managedSubagentRetryDelayMs,
  MAX_MANAGED_SUBAGENT_RETRIES,
  type ManagedSessionSubagentsResponse,
  type ManagedSubagentsStatus,
} from './managed-subagents';
import type { OriginalConversation } from './original-conversations';

export interface ManagedSessionSubagentsState {
  data: ManagedSessionSubagentsResponse | undefined;
  status: ManagedSubagentsStatus;
  exhausted: boolean;
  retry: () => void;
}

const noop = () => {};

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

/**
 * Shared read loop for daemon-observed native host subagents on LoopX managed sessions.
 * Retries with bounded exponential backoff on errors and incomplete scans even for settled sessions.
 */
export function useManagedSubagentRead(
  api: Api | null | undefined,
  ids: readonly string[],
  running: boolean,
  enabled = true,
  activePollMs = 3_000,
): ManagedSessionSubagentsState {
  const identity = JSON.stringify(ids);
  const scope = useMemo(
    () => ({ api: api ?? null, ids: JSON.parse(identity) as string[], enabled }),
    [api, identity, enabled],
  );
  const [snapshot, setSnapshot] = useState<{
    scope: typeof scope;
    data: ManagedSessionSubagentsResponse | undefined;
    status: ManagedSubagentsStatus;
    exhausted: boolean;
  }>();
  const refresh = useRef<((opts?: { resetFailures?: boolean }) => void)>();
  const parentRunning = useRef(running);

  useEffect(() => {
    if (!scope.enabled || !scope.api || scope.api.demo || !scope.ids.length) return;
    const targetApi = scope.api;
    const targetIds = scope.ids;
    const owner = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    let again = false;
    let childRunning = false;
    let failures = 0;
    const read = async (opts?: { resetFailures?: boolean }) => {
      if (owner.signal.aborted) return;
      if (opts?.resetFailures) {
        failures = 0;
        clearTimeout(timer);
        setSnapshot(prev => (prev?.scope === scope ? { ...prev, exhausted: false } : prev));
      }
      if (typeof document !== 'undefined' && document.hidden) return;
      if (pending) {
        again = true;
        return;
      }
      clearTimeout(timer);
      pending = true;
      let ok = false;
      try {
        const signal = AbortSignal.any([owner.signal, AbortSignal.timeout(600_000)]);
        const result = await targetApi.managedSessionSubagents(targetIds, signal);
        signal.throwIfAborted();
        childRunning = Object.values(result.bySession).some(rows => rows.some(row => row.status === 'running'));
        if (result.complete === false) {
          failures += 1;
          const willRetry = parentRunning.current || childRunning || failures < MAX_MANAGED_SUBAGENT_RETRIES;
          setSnapshot({ scope, data: result, status: 'incomplete', exhausted: !willRetry });
        } else {
          failures = 0;
          ok = true;
          setSnapshot({ scope, data: result, status: 'ok', exhausted: false });
        }
      } catch {
        if (owner.signal.aborted) return;
        // Keep last valid snapshot and surface an honest retryable error state even when settled.
        failures += 1;
        const willRetry = parentRunning.current || childRunning || failures < MAX_MANAGED_SUBAGENT_RETRIES;
        setSnapshot(prev => ({
          scope,
          data: prev?.scope === scope ? prev.data : undefined,
          status: 'error',
          exhausted: !willRetry,
        }));
      }
      if (owner.signal.aborted) return;
      pending = false;
      if (again && ok) {
        again = false;
        void read();
      } else {
        again = false;
        if (failures > 0) {
          if (parentRunning.current || childRunning || failures < MAX_MANAGED_SUBAGENT_RETRIES) {
            timer = setTimeout(() => { void read(); }, managedSubagentRetryDelayMs(failures));
          }
        } else if (parentRunning.current || childRunning) {
          timer = setTimeout(() => { void read(); }, activePollMs);
        }
      }
    };
    const onVisible = () => { void read(); };
    refresh.current = read;
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisible);
    }
    return () => {
      refresh.current = undefined;
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisible);
      }
      clearTimeout(timer);
      owner.abort();
    };
  }, [scope, activePollMs]);

  useEffect(() => {
    parentRunning.current = running;
    refresh.current?.();
  }, [scope, running, activePollMs]);

  const retry = useCallback(() => {
    refresh.current?.({ resetFailures: true });
  }, []);

  if (!enabled || !api || api.demo || !ids.length) {
    return { data: undefined, status: 'idle', exhausted: false, retry: noop };
  }
  if (snapshot?.scope !== scope) {
    return { data: undefined, status: 'idle', exhausted: false, retry };
  }
  return { data: snapshot.data, status: snapshot.status, exhausted: snapshot.exhausted, retry };
}

/** Background observation of native host subagents for LoopX managed sessions in the sidebar. */
export function useManagedSessionSubagents(
  api: Api,
  sessions: readonly OriginalConversation[],
): ManagedSessionSubagentsState {
  const members = useMemo(
    () => sessions
      .filter(isAsyncSubagentManagedSession)
      .slice(0, 64)
      .sort((a, b) => (a.sessionId < b.sessionId ? -1 : a.sessionId > b.sessionId ? 1 : 0)),
    [sessions],
  );
  const ids = useMemo(() => members.map(session => session.sessionId), [members]);
  const running = members.some(session => Boolean(session.activeTurnId));
  return useManagedSubagentRead(api, ids, running, !api.demo && ids.length > 0, 3_000);
}
