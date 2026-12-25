import { useEffect, useState } from 'react';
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
  const [openChildId, setOpenChildId] = useState<string | null>(null);
  const [detail, setDetail] = useState<CoreAsyncSubagentDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);

  useEffect(() => {
    setItems([]);
    setOpenChildId(null);
    setDetail(null);
    setDetailError(null);
  }, [sessionId, hostId]);

  useEffect(() => {
    if (!active || !sessionId) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();

    const poll = async () => {
      let hasActive = false;
      try {
        const rows = await fetchCoreAsyncSubagents(token, sessionId, controller.signal, hostId);
        if (!cancelled) {
          setItems(rows);
          hasActive = rows.some(isActiveCoreAsyncSubagent);
        }
      } catch {
        // Keep the strip quiet on transient polling errors or older Core servers.
      }
      // Only keep an independent timer alive while a background subagent is actually active.
      // When idle, refreshes piggyback on the parent session's existing poll via `refreshKey`.
      if (!cancelled && hasActive) {
        timer = setTimeout(poll, ACTIVE_POLL_MS);
      }
    };

    void poll();
    return () => {
      cancelled = true;
      controller.abort();
      if (timer) clearTimeout(timer);
    };
  }, [active, hostId, refreshKey, sessionId, token]);

  useEffect(() => {
    if (!openChildId) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();

    const loadDetail = async (showSpinner: boolean) => {
      if (showSpinner) setDetailLoading(true);
      try {
        const next = await readCoreAsyncSubagent(token, sessionId, openChildId, controller.signal, hostId);
        if (!cancelled) {
          setDetail(next);
          setDetailError(null);
          if (next.subagent && isActiveCoreAsyncSubagent(next.subagent)) {
            timer = setTimeout(() => void loadDetail(false), ACTIVE_POLL_MS);
          }
        }
      } catch {
        if (!cancelled) {
          setDetailError(t('loopx.asyncSubagent.loadError'));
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

  if (items.length === 0) return null;

  const selectedItem =
    (detail?.subagent && detail.subagent.child_session_id === openChildId ? detail.subagent : null) ??
    items.find(item => item.child_session_id === openChildId) ??
    null;

  const handleStop = async (childId: string) => {
    setStopping(true);
    setDetailError(null);
    try {
      const next = await cancelCoreAsyncSubagent(token, sessionId, childId, undefined, hostId);
      setDetail(next);
      if (next.subagent) {
        setItems(prev => prev.map(row => row.child_session_id === childId ? next.subagent! : row));
      }
    } catch {
      setDetailError(t('loopx.asyncSubagent.stopError'));
    } finally {
      setStopping(false);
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
                    selectedItem.callback_state === 'delivered' ? t('loopx.asyncSubagent.callbackDelivered') : null,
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
          {detailLoading && !detail && <p className="goal-empty">{t('common.loading')}</p>}
          {detailError && <p role="alert" className="goal-failure">{detailError}</p>}
          {detail && detail.messages.length === 0 && !detailLoading && (
            <p className="goal-empty">{t('loopx.asyncSubagent.emptyMessages')}</p>
          )}
          {detail && detail.messages.length > 0 && (
            <ol className="core-subagent-messages">
              {detail.messages.map((msg, index) => (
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
    <div className="core-subagent-strip" aria-label={t('loopx.asyncSubagent.heading')} data-core-subagent-strip="true">
      <span className="core-subagent-strip-label">{t('loopx.asyncSubagent.heading')}</span>
      <div className="core-subagent-list" role="list">
        {items.map(item => (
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
            {item.callback_state === 'delivered' && (
              <span className="core-subagent-callback">{t('loopx.asyncSubagent.callbackDelivered')}</span>
            )}
          </button>
        ))}
      </div>
      {drawer && (typeof document !== 'undefined' && document.body ? createPortal(drawer, document.body) : drawer)}
    </div>
  );
}
