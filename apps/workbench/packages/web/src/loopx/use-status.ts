import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  fetchLoopxStatus, loopxFailureOf,
  type LoopxStatus, type LoopxStatusFailure,
} from './status';
import { fetchGoalCapabilities, type GoalAgentCapability } from './launch';

const noCapabilities: GoalAgentCapability[] = [];

/** Keep pending, failed and empty capability reads distinct, even across A → B → A. */
export function useGoalCapabilities(token: string | undefined, hostId: string | null) {
  const [attempt, retry] = useState(0);
  const scope = useMemo(() => ({ token, hostId, attempt }), [token, hostId, attempt]);
  const [result, setResult] = useState<{ scope: typeof scope; agents: GoalAgentCapability[] | null }>();
  useEffect(() => {
    if (!scope.token) return;
    const controller = new AbortController();
    const publish = (agents: GoalAgentCapability[] | null) => {
      if (!controller.signal.aborted) setResult({ scope, agents });
    };
    void fetchGoalCapabilities(scope.token, controller.signal, scope.hostId).then(
      agents => publish(Array.isArray(agents) && agents.every(cap =>
        typeof cap?.agent === 'string' && cap.agent.trim() && typeof cap.available === 'boolean' && Array.isArray(cap.permissions)
      ) ? agents : null),
      () => publish(null),
    );
    return () => controller.abort();
  }, [scope]);
  const agents = result?.scope === scope ? result.agents : undefined;
  return { agents: agents ?? noCapabilities, pending: Boolean(token) && agents === undefined,
    failed: agents === null, retry: () => retry(value => value + 1) };
}

/** Give the visible conversation first use of the browser's connection pool.
 * A failed, missing or slow reader must never prevent the board from loading. */
export function useConversationOpening(sessionId: string | null) {
  const request = useMemo(() => sessionId ? { sessionId } : null, [sessionId]);
  const [settled, setSettled] = useState<typeof request>(null);
  const pending = request !== null && request !== settled;
  const finish = useCallback(() => setSettled(request), [request]);
  useEffect(() => {
    if (!pending) return;
    const timer = setTimeout(finish, 4000);
    return () => clearTimeout(timer);
  }, [finish, pending]);
  return { pending, finish };
}

/** One shared status read for the board metadata and conversation overviews. */
export function useLoopxStatus(token: string | undefined, refreshMs = 15000, hostId: string | null = null, deferInitial = false) {
  const scope = useMemo(() => ({ token, hostId }), [token, hostId]);
  const [snapshot, setRead] = useState<{ scope: typeof scope; loading: boolean; status: LoopxStatus | null; failure: LoopxStatusFailure | null; at: number }>();
  const read = snapshot?.scope === scope ? snapshot : { loading: Boolean(token), status: null, failure: null, at: 0 };
  const [nonce, setNonce] = useState(0);
  const poll = useRef<AbortController | null>(null);
  const deferred = deferInitial && !read.at && !nonce;
  useEffect(() => {
    if (!token || deferred) return;
    const controller = new AbortController();
    poll.current = controller;
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    const publish = (status: LoopxStatus) => {
      if (!signal.aborted) setRead({ scope, loading: false, status, failure: null, at: Date.now() });
    };
    let initial = !read.at;
    const readOnce = async () => {
      if (signal.aborted) return;
      try {
        const status = await fetchLoopxStatus({ token, hostId, signal, onDirectory: initial ? publish : undefined });
        publish(status);
        initial = false;
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') return;
        if (!signal.aborted) setRead({ scope, loading: false, status: null, failure: loopxFailureOf(error), at: Date.now() });
      } finally {
        if (!signal.aborted) timer = setTimeout(readOnce, refreshMs);
      }
    };
    void readOnce();
    return () => { clearTimeout(timer); controller.abort(); poll.current = null; };
  }, [scope, refreshMs, nonce, deferred]);
  function reload() {
    // A pre-mutation poll must not publish in the gap before effect cleanup.
    poll.current?.abort();
    setNonce(value => value + 1);
  }
  return { loading: read.loading, status: read.status, failure: read.failure, at: read.at, reload };
}
