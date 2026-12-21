import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { readManagerWork, type ManagerMessage } from '../loopx/manager';
import { IconChevron } from './icons';
import { CoreWorkTimeline } from './StewardWorkSteps';
import { HistoryMore, ResourceStatus, useWorkDuration } from './WorkTimeline';

const PAGE_SIZE = 80;

/** One handle per finished turn, even when the snapshot contains several messages for that turn. */
export function storedTurnWork(
  messages: readonly ManagerMessage[] | null | undefined, token: string | undefined,
  sessionId: string | null | undefined, activeTurnId?: string, onResize?: () => void,
) {
  const replies = new Map<string, ManagerMessage>();
  for (const message of messages ?? []) {
    const id = message.turnId;
    if (message.role !== 'user' && message.id && id?.trim() && id !== activeTurnId && id !== '.' && id !== '..') {
      replies.set(id, message);
    }
  }
  return (message: ManagerMessage) => {
    const id = message.turnId;
    if (!sessionId || !id || replies.get(id) !== message) return null;
    return <StoredTurnWork key={JSON.stringify([getLoopxHostId(), sessionId, id])} token={token} sessionId={sessionId} turnId={id} onResize={onResize} />;
  };
}

type Result = Awaited<ReturnType<typeof readManagerWork>>;

/** Fetch only after a click. A different host, login or turn never reuses an open disclosure. */
function StoredTurnWork({ sessionId, turnId, token, onResize }: {
  sessionId: string; turnId: string; token?: string; onResize?: () => void;
}) {
  const body = useRef<HTMLDivElement>(null);
  const panelId = useId();
  const host = getLoopxHostId();
  const scope = useMemo(() => ({ host, sessionId, turnId }), [host, sessionId, turnId, token]);
  const [expanded, setExpanded] = useState<typeof scope>();
  const [loaded, setLoaded] = useState<{ scope: typeof scope; data: Result | null }>();
  const [visible, setVisible] = useState(PAGE_SIZE);
  const open = expanded === scope;
  const result = loaded?.scope === scope ? loaded.data : undefined;
  const time = useWorkDuration(false, result?.startedAt, result?.endedAt);
  useLayoutEffect(() => {
    if (!open || !onResize) return;
    // Account for this commit immediately, then track nested action groups.
    onResize();
    if (!body.current || typeof ResizeObserver !== 'function') return;
    const observer = new ResizeObserver(onResize);
    observer.observe(body.current);
    return () => observer.disconnect();
  }, [open, result, visible, onResize]);
  useEffect(() => {
    if (!open || result !== undefined || scope.host !== getLoopxHostId()) return;
    const controller = new AbortController();
    const finish = (data: Result | null) => {
      if (controller.signal.aborted || scope.host !== getLoopxHostId()) return;
      setVisible(PAGE_SIZE);
      setLoaded({ scope, data });
    };
    const timeout = setTimeout(() => { finish(null); controller.abort(); }, 45_000);
    void readManagerWork(token, scope.sessionId, scope.turnId, controller.signal)
      .then(finish, () => finish(null))
      .finally(() => clearTimeout(timeout));
    return () => { clearTimeout(timeout); controller.abort(); };
  }, [open, result, scope, token]);

  return (
    <section className="row work steward-work-steps stored-turn-work">
      <button type="button" className={`work-toggle steward-work-steps-trigger${open ? ' is-open' : ''}`} data-stored-turn-work={turnId}
        aria-expanded={open} aria-controls={panelId} onClick={() => setExpanded(open ? undefined : scope)}>
        <span className="work-label">{time ? t('view.workedFor', time) : t('loopx.workSteps.inspect')}</span>
        {open && result && result.count > 0 && <span className="muted">
          · {t(result.outcomes || result.partial ? 'loopx.workSteps.recent' : 'view.steps', result.count)}
        </span>}
        {result && result.failed > 0 && <span className="steward-work-steps-failures">· {t('loopx.workSteps.failures', result.failed)}</span>}
        <IconChevron size={14} open={open} />
      </button>
      {open && (
        <div ref={body} className="work-body core-work-timeline" id={panelId} aria-busy={result === undefined}>
          <ResourceStatus resource={{ loading: result === undefined, error: result === null, retry: () => setLoaded(undefined) }} />
          {result && (result.outcomes ? <span className="muted">{t('loopx.workSteps.outcomes')}</span>
            : !result.steps.length ? <span className="muted">{t('loopx.workSteps.empty')}</span>
            : <>
              {result.partial && <span className="muted">{t('loopx.workSteps.partial')}</span>}
              <CoreWorkTimeline steps={result.steps.slice(0, visible)} live={false} />
              {result.steps.length > visible && <HistoryMore onClick={() => setVisible(n => n + PAGE_SIZE)} />}
            </>)}
        </div>
      )}
    </section>
  );
}
