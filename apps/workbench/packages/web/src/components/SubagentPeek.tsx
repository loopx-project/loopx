import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Api, ObservedHostSubagentStatus, SubagentHistoryResponse } from '../api';
import { useMinWidth } from '../hooks';
import { t } from '../i18n';
import type { DispatchedAgentState } from '../loopx/goal-dispatch-activity';
import { buildTimeline, type StoredEvent } from '../timeline';
import { AgentPanelFrame } from './AgentPanelFrame';
import { ConversationSkeleton } from './ConversationSkeleton';
import { dispatchLabel } from './GoalDispatchedAgentsStrip';
import { ThreadView } from './ThreadView';
import { IconChevron, IconClose, IconRefresh } from './icons';

export interface SubagentPeekTarget {
  entryId?: string;
  threadId: string;
  conversationId: string;
  source?: 'thread' | 'managed_session';
  displayName: string;
  role?: string | null;
  state?: DispatchedAgentState;
}

export interface SubagentPeekProps {
  api: Api;
  target: SubagentPeekTarget;
  roots?: string[];
  returnFocus?: HTMLElement | null;
  pollIntervalMs?: number;
  onClose: () => void;
}

const DEFAULT_POLL_MS = 3000;
const EMPTY_ROOTS: string[] = [];

function rejectUnavailable(): Promise<Blob> {
  return Promise.reject(new Error('unavailable'));
}

function normalizeStatus(status?: ObservedHostSubagentStatus | DispatchedAgentState): DispatchedAgentState | null {
  if (!status) return null;
  if (status === 'dispatched') return 'running';
  return status;
}

/** Read-only, live-updating conversation preview drawer for an observed host subagent. */
export function SubagentPeek({
  api,
  target,
  roots = EMPTY_ROOTS,
  returnFocus = null,
  pollIntervalMs = DEFAULT_POLL_MS,
  onClose,
}: SubagentPeekProps) {
  const fullOverlay = !useMinWidth(901);
  const [events, setEvents] = useState<StoredEvent[]>([]);
  const [truncated, setTruncated] = useState(false);
  const [status, setStatus] = useState<DispatchedAgentState | null>(() => normalizeStatus(target.state));
  const [resolvedRole, setResolvedRole] = useState<string | null>(target.role ?? null);
  const [loaded, setLoaded] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [manualNonce, setManualNonce] = useState(0);

  const panelRef = useRef<HTMLElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const stickRef = useRef(true);
  const requestSeqRef = useRef(0);
  const inFlightRef = useRef<AbortController | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const isRunning = status === 'running';

  // Reset state cleanly when switching to a different subagent or host API.
  useEffect(() => {
    setEvents([]);
    setTruncated(false);
    setStatus(normalizeStatus(target.state));
    setResolvedRole(target.role ?? null);
    setLoaded(false);
    setError('');
    stickRef.current = true;
  }, [api, target.source, target.threadId, target.conversationId, target.state, target.role]);

  // Keyboard navigation: focus panel on mount, Escape to close, restore focus on unmount.
  useEffect(() => {
    const previous = returnFocus;
    panelRef.current?.focus({ preventScroll: true });
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        event.key === 'Escape'
        && !event.isComposing
        && !document.querySelector('.pop-panel, [role=menu], [role=dialog][aria-modal=true]')
      ) {
        event.preventDefault();
        onCloseRef.current();
      }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      if (previous && typeof previous.focus === 'function' && previous.isConnected) {
        previous.focus({ preventScroll: true });
      }
    };
  }, [returnFocus]);

  const fetchHistory = useCallback(async (background: boolean) => {
    // Background polling must never abort an in-flight transcript scan, or slow reads could loop forever.
    if (background && inFlightRef.current) return;
    inFlightRef.current?.abort();
    const controller = new AbortController();
    inFlightRef.current = controller;
    const seq = ++requestSeqRef.current;
    if (!background) setRefreshing(true);
    try {
      const response: SubagentHistoryResponse = target.source === 'managed_session'
        ? await api.managedSessionSubagentHistory(
          target.threadId,
          target.conversationId,
          controller.signal,
        )
        : await api.subagentHistory(
          target.threadId,
          target.conversationId,
          controller.signal,
        );
      if (controller.signal.aborted || requestSeqRef.current !== seq) return;
      setEvents(Array.isArray(response.events) ? response.events : []);
      setTruncated(Boolean(response.truncated));
      setStatus(normalizeStatus(response.subagent?.status) ?? normalizeStatus(target.state));
      if (response.subagent?.role) setResolvedRole(response.subagent.role);
      setLoaded(true);
      setError(response.unavailable === 'transcript_unreadable' ? t('subagentPeek.unreadable') : '');
    } catch (cause) {
      if (controller.signal.aborted || requestSeqRef.current !== seq) return;
      setError(cause instanceof Error ? cause.message : String(cause));
      setLoaded(true);
    } finally {
      if (inFlightRef.current === controller) inFlightRef.current = null;
      if (requestSeqRef.current === seq) setRefreshing(false);
    }
  }, [api, target.source, target.threadId, target.conversationId, target.state]);

  // Initial fetch and manual refresh.
  useEffect(() => {
    void fetchHistory(false);
    return () => {
      inFlightRef.current?.abort();
      inFlightRef.current = null;
    };
  }, [fetchHistory, manualNonce]);

  // Auto-poll while running; stop automatically once terminal or closed.
  useEffect(() => {
    if (!isRunning || pollIntervalMs <= 0) return;
    let active = true;
    const tick = () => {
      if (!active) return;
      if (typeof document !== 'undefined' && document.hidden) return;
      void fetchHistory(true);
    };
    const timer = setInterval(tick, pollIntervalMs);
    const onVisible = () => {
      if (active && typeof document !== 'undefined' && !document.hidden) {
        void fetchHistory(true);
      }
    };
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisible);
    }
    return () => {
      active = false;
      clearInterval(timer);
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisible);
      }
    };
  }, [isRunning, pollIntervalMs, fetchHistory]);

  const timeline = useMemo(() => buildTimeline(events), [events]);

  useEffect(() => {
    if (stickRef.current && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [events]);

  const loadFile = useCallback(
    (path: string) => (api.demo || target.source === 'managed_session' ? rejectUnavailable() : api.threadFile(target.threadId, path)),
    [api, target.source, target.threadId],
  );

  const title = target.displayName || resolvedRole || t('loopx.dispatch.host');
  const subtitle = resolvedRole && resolvedRole !== title ? resolvedRole : null;
  const statusTone = status === 'failed' ? 'is-error' : status === 'running' ? 'is-live' : 'is-settled';

  return (
    <AgentPanelFrame detail panelRef={panelRef} label={title}>
      <header className="agent-panel-head" data-testid="subagent-peek-header">
        {fullOverlay && (
          <button
            ref={closeRef}
            type="button"
            className="icon-btn"
            onClick={onClose}
            title={t('threadPeek.back')}
            aria-label={t('threadPeek.back')}
          >
            <span className="coord-back"><IconChevron /></span>
          </button>
        )}
        <div className="agent-panel-heading">
          <strong title={title}>{title}</strong>
          {subtitle && <span title={subtitle}>{subtitle}</span>}
        </div>
        {status && (
          <span
            className={`subagent-peek-status ${statusTone}`}
            data-testid="subagent-peek-status"
            role="status"
          >
            {status === 'running' && <span className="sidebar-ws-dot is-running is-live" aria-hidden="true" />}
            <span>{dispatchLabel(status)}</span>
          </span>
        )}
        <span className="subagent-peek-readonly" data-testid="subagent-peek-readonly">
          {t('subagentPeek.readOnly')}
        </span>
        <button
          type="button"
          className="icon-btn"
          data-testid="subagent-peek-refresh"
          disabled={refreshing}
          onClick={() => setManualNonce(n => n + 1)}
          title={t('subagentPeek.refresh')}
          aria-label={t('subagentPeek.refresh')}
        >
          <IconRefresh size={15} />
        </button>
        {!fullOverlay && (
          <button
            ref={closeRef}
            type="button"
            className="icon-btn"
            data-testid="subagent-peek-close"
            onClick={onClose}
            title={t('common.close')}
            aria-label={t('common.close')}
          >
            <IconClose />
          </button>
        )}
      </header>
      {error && (
        <p className="thread-peek-error" data-testid="subagent-peek-error" role="alert">
          {error}{' '}
          <button
            type="button"
            className="ghost"
            data-testid="subagent-peek-retry"
            onClick={() => setManualNonce(n => n + 1)}
          >
            {t('common.retry')}
          </button>
        </p>
      )}
      <div
        className="agent-panel-body subagent-peek-body"
        data-testid="subagent-peek-body"
        ref={scrollRef}
        tabIndex={0}
        onScroll={() => {
          const el = scrollRef.current;
          if (!el) return;
          stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
        }}
      >
        {!loaded ? (
          !error && <ConversationSkeleton compact />
        ) : timeline.items.length === 0 ? (
          !error && (
            <div className="agent-panel-empty" data-testid="subagent-peek-empty">
              <p>{t('subagentPeek.empty')}</p>
            </div>
          )
        ) : (
          <>
            {truncated && (
              <p className="subagent-peek-truncated" data-testid="subagent-peek-truncated" role="status">
                {t('subagentPeek.truncated')}
              </p>
            )}
            <ThreadView
              observeOlder={false}
              items={timeline.items}
              roots={roots}
              loadImage={rejectUnavailable}
              loadFile={loadFile}
            />
          </>
        )}
      </div>
    </AgentPanelFrame>
  );
}
