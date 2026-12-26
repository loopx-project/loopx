import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { formatDateTime, t } from '../i18n';
import {
  cancelCoreAsyncSubagent,
  fetchCoreAsyncSubagents,
  isActiveCoreAsyncSubagent,
  readCoreAsyncSubagent,
  type CoreAsyncSubagentDetailResponse,
  type CoreAsyncSubagentItem,
  type CoreAsyncSubagentStatus,
} from '../loopx/core-subagents';

const ACTIVE_POLL_MS = 3_000;
const MAX_BACKOFF_MS = 12_000;

function backoffDelayMs(failures: number): number {
  return Math.min(MAX_BACKOFF_MS, ACTIVE_POLL_MS * Math.pow(2, Math.max(0, failures - 1)));
}

function statusLabel(status: CoreAsyncSubagentStatus): string {
  switch (status) {
    case 'queued':
      return t('loopx.asyncSubagent.statusQueued');
    case 'running':
      return t('loopx.asyncSubagent.statusRunning');
    case 'completed':
      return t('loopx.asyncSubagent.statusCompleted');
    case 'failed':
      return t('loopx.asyncSubagent.statusFailed');
    case 'cancelled':
      return t('loopx.asyncSubagent.statusCancelled');
    case 'timed_out':
      return t('loopx.asyncSubagent.statusTimedOut');
  }
}

function callbackLabel(item: CoreAsyncSubagentItem): string | null {
  if (item.callback_state === 'delivered') return t('loopx.asyncSubagent.callbackDelivered');
  if (item.callback_state === 'skipped') return t('loopx.asyncSubagent.callbackSkipped');
  if (!isActiveCoreAsyncSubagent(item)) return t('loopx.asyncSubagent.callbackPending');
  return null;
}

export function CoreAsyncSubagentsStrip({
  sessionId,
  token,
  active,
  canManage,
  hostId,
  refreshKey,
}: {
  sessionId: string;
  token?: string;
  active: boolean;
  canManage: boolean;
  hostId?: string | null;
  refreshKey?: string | null;
}) {
  const [items, setItems] = useState<CoreAsyncSubagentItem[]>([]);
  const [listError, setListError] = useState(false);
  const [retryNonce, setRetryNonce] = useState(0);
  const [openChildId, setOpenChildId] = useState<string | null>(null);
  const [detail, setDetail] = useState<CoreAsyncSubagentDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);

  const lastHasActiveRef = useRef(false);
  const targetRef = useRef({ sessionId, openChildId });
  const stopAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    targetRef.current = { sessionId, openChildId };
  }, [sessionId, openChildId]);

  useEffect(() => {
    stopAbortRef.current?.abort();
    stopAbortRef.current = null;
    lastHasActiveRef.current = false;
    setItems([]);
    setListError(false);
    setOpenChildId(null);
    setDetail(null);
    setDetailError(null);
    setStopping(false);
  }, [sessionId, hostId]);

  useEffect(() => {
    if (!active || !sessionId) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    const controller = new AbortController();

    const poll = async () => {
      try {
        const rows = await fetchCoreAsyncSubagents(token, sessionId, controller.signal, hostId);
        if (cancelled) return;
        failures = 0;
        const hasActive = rows.some(isActiveCoreAsyncSubagent);
        lastHasActiveRef.current = hasActive;
        setItems(rows);
        setListError(false);
        // Keep an independent timer alive only while a background subagent is active.
        // When idle, refreshes piggyback on the parent session's poll via `refreshKey`.
        if (hasActive) {
          timer = setTimeout(poll, ACTIVE_POLL_MS);
        }
      } catch {
        if (cancelled || controller.signal.aborted) return;
        failures += 1;
        setListError(true);
        if (lastHasActiveRef.current) {
          timer = setTimeout(poll, backoffDelayMs(failures));
        }
      }
    };

    void poll();
    return () => {
      cancelled = true;
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [active, hostId, refreshKey, retryNonce, sessionId, token]);

  useEffect(() => {
    stopAbortRef.current?.abort();
    stopAbortRef.current = null;
    setStopping(false);
    setDetail(null);
    setDetailError(null);
    if (!openChildId) {
      setDetailLoading(false);
      return;
    }

    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    const controller = new AbortController();

    const loadDetail = async (showSpinner: boolean) => {
      if (showSpinner) setDetailLoading(true);
      try {
        const next = await readCoreAsyncSubagent(token, sessionId, openChildId, controller.signal, hostId);
        if (cancelled) return;
        failures = 0;
        if (next.subagent && next.subagent.child_session_id !== openChildId) return;
        setDetail(next);
        setDetailError(null);
        if (next.subagent && isActiveCoreAsyncSubagent(next.subagent)) {
          timer = setTimeout(() => void loadDetail(false), ACTIVE_POLL_MS);
        }
      } catch {
        if (cancelled || controller.signal.aborted) return;
        failures += 1;
        setDetailError(t('loopx.asyncSubagent.loadError'));
        if (lastHasActiveRef.current) {
          timer = setTimeout(() => void loadDetail(false), backoffDelayMs(failures));
        }
      } finally {
        if (!cancelled && showSpinner) setDetailLoading(false);
      }
    };

    void loadDetail(true);
    return () => {
      cancelled = true;
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [hostId, openChildId, sessionId, token]);

  useEffect(() => {
    if (!openChildId) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpenChildId(null);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [openChildId]);

  if (items.length === 0 && !listError) return null;

  const matchedDetail =
    openChildId && detail?.subagent?.child_session_id === openChildId ? detail : null;
  const selectedItem =
    matchedDetail?.subagent ??
    items.find(item => item.child_session_id === openChildId) ??
    null;

  const handleStop = async (childId: string) => {
    const reqSession = sessionId;
    const reqChild = childId;
    stopAbortRef.current?.abort();
    const controller = new AbortController();
    stopAbortRef.current = controller;
    setStopping(true);
    setDetailError(null);
    try {
      const next = await cancelCoreAsyncSubagent(token, reqSession, reqChild, controller.signal, hostId);
      if (
        controller.signal.aborted ||
        targetRef.current.sessionId !== reqSession ||
        targetRef.current.openChildId !== reqChild
      ) {
        return;
      }
      if (next.subagent && next.subagent.child_session_id === reqChild) {
        setDetail(next);
        setItems(prev => {
          const updated = prev.map(row => row.child_session_id === reqChild ? next.subagent! : row);
          lastHasActiveRef.current = updated.some(isActiveCoreAsyncSubagent);
          return updated;
        });
      }
    } catch {
      if (
        !controller.signal.aborted &&
        targetRef.current.sessionId === reqSession &&
        targetRef.current.openChildId === reqChild
      ) {
        setDetailError(t('loopx.asyncSubagent.stopError'));
      }
    } finally {
      if (stopAbortRef.current === controller) {
        stopAbortRef.current = null;
        if (targetRef.current.sessionId === reqSession) setStopping(false);
      }
    }
  };

  const drawer = openChildId ? (
    <div
      className="core-subagent-backdrop"
      role="presentation"
      onClick={() => setOpenChildId(null)}
    >
      <div
        className="core-subagent-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={selectedItem ? `${t('loopx.asyncSubagent.heading')}: ${selectedItem.role}` : t('loopx.asyncSubagent.heading')}
        onClick={event => event.stopPropagation()}
        data-core-subagent-drawer="true"
      >
        <div className="core-subagent-drawer-head">
          <div className="core-subagent-drawer-title">
            <strong>{selectedItem?.role ?? openChildId}</strong>
            <span className="core-subagent-meta">
              {selectedItem
                ? [
                    selectedItem.model ? `${selectedItem.agent_id} · ${selectedItem.model}` : selectedItem.agent_id,
                    statusLabel(selectedItem.status),
                    callbackLabel(selectedItem),
                  ].filter(Boolean).join(' · ')
                : ''}
            </span>
          </div>
          <div className="core-subagent-drawer-actions">
            {canManage && selectedItem && isActiveCoreAsyncSubagent(selectedItem) && (
              <button
                type="button"
                className="ghost core-subagent-stop-btn"
                disabled={stopping}
                onClick={() => void handleStop(selectedItem.child_session_id)}
                data-core-subagent-stop="true"
              >
                {stopping ? t('loopx.asyncSubagent.stopping') : t('loopx.asyncSubagent.stop')}
              </button>
            )}
            <button
              type="button"
              className="ghost"
              onClick={() => setOpenChildId(null)}
              aria-label={t('loopx.asyncSubagent.close')}
            >
              ×
            </button>
          </div>
        </div>
        <div className="core-subagent-drawer-body">
          {detailLoading && !matchedDetail && <p className="goal-empty">{t('common.loading')}</p>}
          {detailError && <p role="alert" className="goal-failure">{detailError}</p>}
          {matchedDetail && matchedDetail.messages.length === 0 && !detailLoading && (
            <p className="goal-empty">{t('loopx.asyncSubagent.emptyMessages')}</p>
          )}
          {matchedDetail && matchedDetail.messages.length > 0 && (
            <ol className="core-subagent-messages">
              {matchedDetail.messages.map((msg, index) => (
                <li
                  key={msg.id || `${msg.role}-${index}`}
                  className={`core-subagent-msg core-subagent-msg-${msg.role}`}
                >
                  <div className="core-subagent-msg-head">
                    <span>{msg.role}</span>
                    {msg.created_at && Number.isFinite(Date.parse(msg.created_at)) && (
                      <time dateTime={msg.created_at}>{formatDateTime(msg.created_at)}</time>
                    )}
                  </div>
                  <pre className="core-subagent-msg-text">{msg.text}</pre>
                </li>
              ))}
            </ol>
          )}
        </div>
      </div>
    </div>
  ) : null;

  return (
    <div
      className="core-subagent-strip"
      aria-label={t('loopx.asyncSubagent.heading')}
      data-core-subagent-strip="true"
    >
      <span className="core-subagent-strip-label">{t('loopx.asyncSubagent.heading')}</span>
      {items.length > 0 && (
        <div className="core-subagent-list" role="list">
          {items.map(item => {
            const cb = callbackLabel(item);
            return (
              <button
                key={item.child_session_id}
                type="button"
                role="listitem"
                className={`core-subagent-chip core-subagent-status-${item.status}`}
                onClick={() => setOpenChildId(item.child_session_id)}
                data-core-subagent-chip={item.child_session_id}
                data-core-subagent-status={item.status}
              >
                <span className="core-subagent-dot" aria-hidden="true" />
                <span className="core-subagent-role">{item.role}</span>
                <span className="core-subagent-agent">
                  {item.model ? `${item.agent_id}/${item.model}` : item.agent_id}
                </span>
                <span className="core-subagent-state">{statusLabel(item.status)}</span>
                {cb && (
                  <span className={`core-subagent-callback core-subagent-cb-${item.callback_state}`}>
                    {cb}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}
      {listError && (
        <span className="core-subagent-error" role="status" aria-live="polite" data-core-subagent-error="true">
          <span>{t('loopx.asyncSubagent.listLoadError')}</span>
          <button
            type="button"
            className="ghost core-subagent-retry-btn"
            onClick={() => setRetryNonce(n => n + 1)}
          >
            {t('common.retry')}
          </button>
        </span>
      )}
      {drawer && (typeof document !== 'undefined' && document.body ? createPortal(drawer, document.body) : drawer)}
    </div>
  );
}
