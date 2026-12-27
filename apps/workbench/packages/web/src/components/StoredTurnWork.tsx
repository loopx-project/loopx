import { Fragment, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { matchesTurnSteerMarker, readManagerWork, type ManagerMessage } from '../loopx/manager';
import { isSubagentSpawnStep } from '../loopx/managed-subagents';
import { IconChevron } from './icons';
import { CoreWorkTimeline, type ManagedSubagentStepContext } from './StewardWorkSteps';
import { HistoryMore, ResourceStatus, useWorkDuration } from './WorkTimeline';

const PAGE_SIZE = 80;

export interface StoredTurnWorkOptions {
  /** Workspace root paths used to shorten absolute paths like Chat's StepRow. */
  roots?: readonly string[];
  /** Optional host file opener; falls back to copying the path when absent or on error. */
  onOpenFile?: (path: string) => Promise<void>;
  /** Optional managed-session subagent observation context for inline clickable subagent cards. */
  subagentContext?: ManagedSubagentStepContext;
  /** Called once when a loaded stored turn contains at least one subagent spawn step. */
  onSubagentStepDetected?: () => void;
}

function validTimeBounds(
  startedAt?: string | null,
  endedAt?: string | null,
): { startedAt: string; endedAt: string } | null {
  if (!startedAt || !endedAt) return null;
  const start = Date.parse(startedAt);
  const end = Date.parse(endedAt);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null;
  return { startedAt, endedAt };
}

/**
 * Derive trustworthy wall-clock bounds for a finished turn from transcript messages:
 * uses the earliest non-system user message paired with the same `turnId` strictly before `reply`.
 * Never fabricates a duration for unpaired or system turns.
 */
export function resolveTurnTimeBounds(
  messages: readonly ManagerMessage[],
  reply: ManagerMessage,
): { startedAt?: string; endedAt?: string } {
  const turnId = reply.turnId?.trim();
  if (!turnId || !reply.createdAt) return {};
  const replyIndex = messages.indexOf(reply);
  if (replyIndex <= 0) return {};
  for (let i = 0; i < replyIndex; i += 1) {
    const candidate = messages[i]!;
    if (
      candidate.role === 'user'
      && candidate.origin !== 'native_loopx'
      && candidate.turnId === turnId
      && candidate.createdAt
    ) {
      return validTimeBounds(candidate.createdAt, reply.createdAt) ?? {};
    }
  }
  return {};
}

/** One handle per finished turn, even when the snapshot contains several messages for that turn. */
export function storedTurnWork(
  messages: readonly ManagerMessage[] | null | undefined,
  token: string | undefined,
  sessionId: string | null | undefined,
  activeTurnId?: string,
  onResize?: () => void,
  options?: StoredTurnWorkOptions,
) {
  const list = messages ?? [];
  const replies = new Map<string, ManagerMessage>();
  for (const message of list) {
    const id = message.turnId;
    if (message.role !== 'user' && message.id && id?.trim() && id !== activeTurnId && id !== '.' && id !== '..') {
      replies.set(id, message);
    }
  }
  return (message: ManagerMessage) => {
    const id = message.turnId;
    if (!sessionId || !id || replies.get(id) !== message) return null;
    const bounds = resolveTurnTimeBounds(list, message);
    return (
      <StoredTurnWork
        key={JSON.stringify([getLoopxHostId(), sessionId, id])}
        token={token}
        sessionId={sessionId}
        turnId={id}
        onResize={onResize}
        startedAt={bounds.startedAt}
        endedAt={bounds.endedAt}
        roots={options?.roots}
        onOpenFile={options?.onOpenFile}
        subagentContext={options?.subagentContext}
        onSubagentStepDetected={options?.onSubagentStepDetected}
        messages={list}
      />
    );
  };
}

type Result = Awaited<ReturnType<typeof readManagerWork>>;

/** Fetch only after a click. A different host, login or turn never reuses an open disclosure. */
export function StoredTurnWork({
  sessionId,
  turnId,
  token,
  onResize,
  startedAt = null,
  endedAt = null,
  roots,
  onOpenFile,
  subagentContext,
  onSubagentStepDetected,
  messages = [],
}: {
  sessionId: string;
  turnId: string;
  token?: string;
  onResize?: () => void;
  startedAt?: string | null;
  endedAt?: string | null;
  roots?: readonly string[];
  onOpenFile?: (path: string) => Promise<void>;
  subagentContext?: ManagedSubagentStepContext;
  onSubagentStepDetected?: () => void;
  messages?: readonly ManagerMessage[];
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
  const activeBounds = validTimeBounds(result?.startedAt, result?.endedAt) ?? validTimeBounds(startedAt, endedAt);
  const time = useWorkDuration(false, activeBounds?.startedAt, activeBounds?.endedAt);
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
      if (data?.steps.some(isSubagentSpawnStep)) {
        onSubagentStepDetected?.();
      }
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
              {(() => {
                const turnSubagentContext = subagentContext ? {
                  ...subagentContext,
                  turnWindow: {
                    startedAt: activeBounds?.startedAt ?? null,
                    endedAt: activeBounds?.endedAt ?? null,
                  },
                } : undefined;
                if (!result.segments?.length) {
                  return (
                    <CoreWorkTimeline
                      steps={result.steps.slice(0, visible)}
                      live={false}
                      roots={roots}
                      onOpenFile={onOpenFile}
                      subagentContext={turnSubagentContext}
                    />
                  );
                }
                let remaining = visible;
                return result.segments.map((segment, index) => {
                  const priorRemaining = remaining;
                  const slice = remaining > 0 ? segment.steps.slice(0, remaining) : [];
                  remaining -= slice.length;
                  const steer = segment.steered && priorRemaining > 0 && slice.length === segment.steps.length
                    ? segment.steered
                    : undefined;
                  const matched = steer
                    ? messages.find(message => matchesTurnSteerMarker(message, turnId, steer))
                    : undefined;
                  const steerText = matched?.text?.trim() || steer?.message?.trim() || '';
                  const steerId = steer?.clientIngressId || steer?.messageId || steer?.queuedTurnId || steer?.eventId || steer?.id || String(index);
                  return (
                    <Fragment key={`seg-${index}`}>
                      {slice.length > 0 && (
                        <CoreWorkTimeline
                          steps={slice}
                          live={false}
                          roots={roots}
                          onOpenFile={onOpenFile}
                          subagentContext={turnSubagentContext}
                        />
                      )}
                      {steer && (
                        <div className="steward-work-steer-divider" data-work-steer-divider={steerId}>
                          <span className="steward-work-steer-badge">{t('loopx.original.steeredBadge')}</span>
                          {steerText && <span className="steward-work-steer-text">{steerText}</span>}
                        </div>
                      )}
                    </Fragment>
                  );
                });
              })()}
              {result.steps.length > visible && <HistoryMore onClick={() => setVisible(n => n + PAGE_SIZE)} />}
            </>)}
        </div>
      )}
    </section>
  );
}
