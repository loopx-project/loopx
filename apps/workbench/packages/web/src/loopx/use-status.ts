import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  fetchLoopxStatus, loopxFailureOf,
  type LoopxStatus, type LoopxStatusFailure,
} from './status';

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
  const [read, setRead] = useState<{ loading: boolean; status: LoopxStatus | null; failure: LoopxStatusFailure | null; at: number }>(
    { loading: Boolean(token), status: null, failure: null, at: 0 },
  );
  const [nonce, setNonce] = useState(0);
  const poll = useRef<AbortController | null>(null);
  const deferred = deferInitial && !read.at && !nonce;
  useEffect(() => {
    if (!token) {
      setRead({ loading: false, status: null, failure: null, at: 0 });
      return;
    }
    if (deferred) return;
    const controller = new AbortController();
    poll.current = controller;
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    const readOnce = async () => {
      if (signal.aborted) return;
      try {
        const status = await fetchLoopxStatus({ token, hostId, signal });
        if (!signal.aborted) setRead({ loading: false, status, failure: null, at: Date.now() });
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') return;
        if (!signal.aborted) setRead({ loading: false, status: null, failure: loopxFailureOf(error), at: Date.now() });
      } finally {
        if (!signal.aborted) timer = setTimeout(readOnce, refreshMs);
      }
    };
    void readOnce();
    return () => { clearTimeout(timer); controller.abort(); poll.current = null; };
  }, [token, refreshMs, hostId, nonce, deferred]);
  function reload() {
    // A pre-mutation poll must not publish in the gap before effect cleanup.
    poll.current?.abort();
    setNonce(value => value + 1);
  }
  return { ...read, reload };
}
