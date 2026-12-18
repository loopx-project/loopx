import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Api, Thread, ThreadSubagentHistory } from '../api';
import { t } from '../i18n';
import type { DispatchedAgentEntry, DispatchedAgentState } from '../loopx/goal-dispatch-activity';
import type { GoalSection } from '../loopx/goal-navigation';
import { buildTimeline } from '../timeline';
import { BackStrip } from './BackStrip';
import { ConversationSkeleton } from './ConversationSkeleton';
import { dispatchLabel } from './GoalDispatchedAgentsStrip';
import { ThreadView } from './ThreadView';

export type SubagentReturnOrigin =
  | { kind: 'thread'; threadId: string }
  | { kind: 'goal'; goalId: string; section: GoalSection | null };

export interface SelectedSubagentViewState {
  entryId: string;
  goalId: string;
  parentThreadId: string;
  callId: string;
  conversationId: string | null;
  displayName: string;
  role: string | null;
  state: DispatchedAgentState;
  origin: SubagentReturnOrigin;
}

export function SubagentConversationView({
  api,
  selection,
  parentThread,
  goalTitle,
  liveEntry,
  onBack,
  onOpenFile,
  onPreview,
}: {
  api: Api;
  selection: SelectedSubagentViewState;
  parentThread: Thread | null;
  goalTitle?: string | null;
  liveEntry?: DispatchedAgentEntry | null;
  onBack: () => void;
  onOpenFile?: (path: string, opts?: { source?: boolean; threadId?: string }) => Promise<void>;
  onPreview?: (threadId: string, path: string) => void;
}) {
  const [snapshot, setSnapshot] = useState<ThreadSubagentHistory | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [retrySeq, setRetrySeq] = useState(0);
  const [backDismissed, setBackDismissed] = useState(false);
  const scrollerRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  const effectiveConversationId =
    liveEntry?.conversationId ?? snapshot?.subagent.conversationId ?? selection.conversationId;
  const observedState: DispatchedAgentState = liveEntry?.state ?? selection.state;
  const observedLive = observedState === 'running' || observedState === 'dispatched';
  const effectiveState: DispatchedAgentState =
    snapshot && (snapshot.subagent.status !== 'running' || observedLive)
      ? snapshot.subagent.status
      : observedState;
  const isLive = effectiveState === 'running' || effectiveState === 'dispatched';

  useEffect(() => {
    setSnapshot(null);
    setLoading(true);
    setError('');
    setBackDismissed(false);
    stickRef.current = true;
  }, [selection.parentThreadId, selection.callId, selection.entryId]);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let activeCtrl: AbortController | null = null;

    const loadOnce = async (isInitial: boolean) => {
      activeCtrl?.abort();
      const ctrl = new AbortController();
      activeCtrl = ctrl;
      try {
        const res = await api.threadSubagentHistory(
          selection.parentThreadId,
          { callId: selection.callId, conversationId: effectiveConversationId },
          ctrl.signal,
        );
        if (!alive || ctrl.signal.aborted) return;
        setSnapshot(res);
        setError('');
        setLoading(false);
        const stillRunning = res.subagent.status === 'running' || isLive;
        if (stillRunning) {
          timer = setTimeout(() => {
            if (alive && (typeof document === 'undefined' || !document.hidden)) {
              void loadOnce(false);
            }
          }, 2000);
        }
      } catch (cause) {
        if (!alive || ctrl.signal.aborted) return;
        if (isInitial) setLoading(false);
        setError(cause instanceof Error ? cause.message : String(cause));
      }
    };

    void loadOnce(true);

    const onVisibility = () => {
      if (alive && typeof document !== 'undefined' && !document.hidden && isLive) {
        clearTimeout(timer);
        void loadOnce(false);
      }
    };
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisibility);
    }
    return () => {
      alive = false;
      clearTimeout(timer);
      activeCtrl?.abort();
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisibility);
      }
    };
  }, [api, selection.parentThreadId, selection.callId, effectiveConversationId, observedState, isLive, retrySeq]);

  const timeline = useMemo(() => buildTimeline(snapshot?.events ?? []), [snapshot?.events]);

  useEffect(() => {
    const el = scrollerRef.current;
    if (el && stickRef.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [snapshot?.events]);

  const roots = useMemo(() => {
    const list = [snapshot?.cwd, parentThread?.cwd, parentThread?.cwdReal].filter(
      (item): item is string => typeof item === 'string' && item.length > 0,
    );
    return [...new Set(list)];
  }, [snapshot?.cwd, parentThread?.cwd, parentThread?.cwdReal]);

  const loadImage = useCallback(
    (attachmentId: string) => api.attachment(selection.parentThreadId, attachmentId),
    [api, selection.parentThreadId],
  );
  const loadFile = useCallback(
    (path: string) => api.threadFile(selection.parentThreadId, path),
    [api, selection.parentThreadId],
  );

  const parentTitle = parentThread?.title || snapshot?.parentTitle || '';
  const backInfo =
    selection.origin.kind === 'goal'
      ? {
          label: goalTitle ? t('loopx.goalSteward.back', goalTitle) : t('loopx.goalsPage.backToGoals'),
          title: goalTitle || selection.origin.goalId,
        }
      : {
          label: t('mainConv.backStrip', parentTitle),
          title: parentTitle,
        };

  return (
    <div className="wb-subagent-stage" data-testid="subagent-conversation-view" data-subagent-state={effectiveState}>
      {!backDismissed && (
        <BackStrip
          label={backInfo.label}
          title={backInfo.title}
          dismissLabel={t('app.dismissBackStrip')}
          onBack={onBack}
          onDismiss={() => setBackDismissed(true)}
        />
      )}
      <div
        className="scroller"
        ref={scrollerRef}
        onScroll={() => {
          const el = scrollerRef.current;
          if (!el) return;
          stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
        }}
      >
        {error && (
          <div className="wb-subagent-alert" role="alert">
            <span>{error}</span>
            <button type="button" className="ghost" onClick={() => { setLoading(true); setRetrySeq((n) => n + 1); }}>
              {t('common.retry')}
            </button>
          </div>
        )}
        {loading && !snapshot ? (
          <ConversationSkeleton />
        ) : timeline.items.length > 0 ? (
          <ThreadView
            historyApi={api}
            historyThreadId={selection.parentThreadId}
            historyTitle={selection.displayName}
            items={timeline.items}
            roots={roots}
            loadImage={loadImage}
            loadFile={loadFile}
            onOpenFile={onOpenFile ? (path: string) => onOpenFile(path, { threadId: selection.parentThreadId }) : undefined}
            onPreview={onPreview ? (path) => onPreview(selection.parentThreadId, path) : undefined}
            hasOlder={false}
            loadingOlder={false}
            onLoadOlder={() => undefined}
          />
        ) : !error ? (
          <div className="wb-subagent-empty" role="status" data-testid="subagent-empty-state">
            <span className={`sidebar-ws-dot ${isLive ? 'is-running' : 'is-idle'}`} aria-hidden="true" />
            <span>{t(isLive ? 'loopx.subagentView.starting' : 'loopx.subagentView.empty')}</span>
          </div>
        ) : null}
      </div>
      <div className="wb-subagent-foot" data-testid="subagent-readonly-footer">
        <span className={`sidebar-ws-dot ${isLive ? 'is-running' : effectiveState === 'failed' ? 'is-error' : 'is-idle'}`} aria-hidden="true" />
        <span className="wb-dispatch-source">{t('loopx.dispatch.host')}</span>
        <span className={`wb-dispatch-state${isLive ? ' is-live' : effectiveState === 'failed' ? ' is-error' : ''}`}>
          {dispatchLabel(effectiveState)}
        </span>
        <span className="wb-subagent-foot-note">{t('loopx.subagentView.readOnly')}</span>
      </div>
    </div>
  );
}
