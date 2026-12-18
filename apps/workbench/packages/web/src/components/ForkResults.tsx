import { useEffect, useState } from 'react';
import type { Api, ChildForkReturnStatus, ForkResult } from '../api';
import { t } from '../i18n';
import { deliveredPreview } from '../timeline';
import { IconCheck, IconChevron, IconExternal, IconHandover } from './icons';
import { Prose } from './ThreadView';

function errorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message.trim()) return error.message.trim();
  return fallback;
}

const LOOPX_CONTEXT_WIRE_BLOCKS = /<loopx-context\b[^>]*>[\s\S]*?<\/loopx-context>/g;

function sanitizeForkResultText(raw: string): string {
  const stripped = raw.replace(LOOPX_CONTEXT_WIRE_BLOCKS, '').trim();
  return stripped || raw.trim();
}

/**
 * Quiet pending-return mailbox shown in a main conversation only when unaccepted child returns
 * (or a retryable read/adopt failure) need the user's decision.
 */
export function ForkResults({
  api,
  threadId,
  revision,
  running,
  readOnly = false,
  onOpen,
  onAdopted,
}: {
  api: Api;
  threadId: string;
  revision: number;
  running: boolean;
  readOnly?: boolean;
  onOpen: (id: string) => void;
  onAdopted?: () => void;
}) {
  const [results, setResults] = useState<ForkResult[]>([]);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [readFailed, setReadFailed] = useState<string | null>(null);
  const [adoptFailure, setAdoptFailure] = useState<{ id: string; message: string } | null>(null);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let current = true;
    void api
      .forkResults(threadId)
      .then((items) => {
        if (!current) return;
        setResults(items);
        setReadFailed(null);
      })
      .catch((err) => {
        if (!current) return;
        setReadFailed(errorMessage(err, t('forkResults.readFailed')));
      });
    return () => {
      current = false;
    };
  }, [api, threadId, revision, retry]);

  const continueWith = async (id: string) => {
    if (busyId !== null || running || readOnly) return;
    setBusyId(id);
    setAdoptFailure(null);
    try {
      await api.continueForkResult(threadId, id);
      setResults((items) => items.map((item) => (item.id === id ? { ...item, adopted: true } : item)));
      onAdopted?.();
    } catch (err) {
      setAdoptFailure({ id, message: errorMessage(err, t('forkResults.continueFailed')) });
    } finally {
      setBusyId(null);
    }
  };

  const pending = results.filter((result) => !result.adopted);
  if (!readFailed && pending.length === 0) return null;

  return (
    <section className="fork-results" aria-label={t('forkResults.pending')}>
      {readFailed && (
        <div className="fork-result-alert" role="alert">
          <span>{readFailed}</span>
          <button type="button" className="ghost" onClick={() => setRetry((n) => n + 1)}>
            {t('forkResults.retry')}
          </button>
        </div>
      )}
      {pending.map((result) => {
        const displayText = sanitizeForkResultText(result.text);
        const long = displayText.length > 160 || displayText.split('\n').length > 3;
        const expanded = Boolean(expandedIds[result.id]);
        const preview = deliveredPreview(displayText);
        const rowError = adoptFailure?.id === result.id ? adoptFailure.message : null;
        return (
          <article key={result.id} className={`fork-result${expanded ? ' open' : ''}`}>
            <div className="fork-result-head">
              <span className="delivered-dot review" aria-hidden="true" />
              <strong className="fork-result-title">{result.childTitle}</strong>
              {result.forkTag && result.forkTag !== result.childTitle && (
                <span className="fork-result-tag">{result.forkTag}</span>
              )}
              <span className="fork-result-status">{t('forkResults.pending')}</span>
              {long && (
                <button
                  type="button"
                  className="icon-btn fork-result-expand"
                  aria-expanded={expanded}
                  aria-label={expanded ? t('common.collapse') : t('common.expandAll')}
                  onClick={() => setExpandedIds((prev) => ({ ...prev, [result.id]: !expanded }))}
                >
                  <IconChevron size={13} open={expanded} />
                </button>
              )}
            </div>
            {long && !expanded ? (
              <p className="fork-result-preview">{preview}</p>
            ) : (
              <div className="fork-result-body">
                <Prose text={displayText} />
              </div>
            )}
            {rowError && (
              <div className="fork-result-alert" role="alert">
                <span>{rowError}</span>
                {!readOnly && (
                  <button
                    type="button"
                    className="ghost"
                    disabled={running || busyId !== null}
                    onClick={() => void continueWith(result.id)}
                  >
                    {t('forkResults.retry')}
                  </button>
                )}
              </div>
            )}
            <div className="fork-result-actions">
              <button type="button" className="ghost" onClick={() => onOpen(result.childId)}>
                <IconExternal size={13} />
                <span>{t('forkResults.open')}</span>
              </button>
              {!readOnly && (
                <button
                  type="button"
                  className="primary fork-result-continue"
                  disabled={running || busyId !== null}
                  onClick={() => void continueWith(result.id)}
                >
                  <IconHandover size={13} />
                  <span>{t('forkResults.continue')}</span>
                </button>
              )}
            </div>
          </article>
        );
      })}
    </section>
  );
}

/**
 * Quiet explicit handback bar shown in a grouped fork/handoff child conversation ONLY when the
 * daemon reports a finished post-fork turn ready to hand back (or already returned).
 */
export function ForkReturnBar({
  api,
  threadId,
  updatedAt,
  running,
  revision = 0,
  readOnly = false,
  onOpenMain,
  onReturned,
}: {
  api: Api;
  threadId: string;
  updatedAt: string;
  running: boolean;
  revision?: number;
  readOnly?: boolean;
  onOpenMain?: (mainThreadId: string) => void;
  onReturned?: (result: ForkResult) => void;
}) {
  const [status, setStatus] = useState<ChildForkReturnStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    if (running) return;
    let current = true;
    void api
      .childForkReturnStatus(threadId)
      .then((next) => {
        if (current) setStatus(next);
      })
      .catch(() => {
        if (current) setStatus(null);
      });
    return () => {
      current = false;
    };
  }, [api, threadId, updatedAt, running, revision]);

  const handBack = async () => {
    if (busy || running || readOnly) return;
    setBusy(true);
    setActionError(null);
    try {
      const returned = await api.returnForkResult(threadId);
      setStatus((prev) => ({
        eligible: true,
        rootId: returned.rootId,
        mainThreadId: returned.mainThreadId ?? returned.rootId,
        sourceTurnId: returned.sourceTurnId,
        latestReturn: returned,
        ...(prev?.reason ? { reason: prev.reason } : {}),
      }));
      onReturned?.(returned);
    } catch (err) {
      setActionError(errorMessage(err, t('forkResults.returnFailed')));
    } finally {
      setBusy(false);
    }
  };

  if (running) return null;
  const returned = status?.latestReturn ?? null;
  const ready = Boolean(status?.eligible && !returned);
  if (!ready && !returned && !actionError) return null;
  if (readOnly && !returned) return null;

  const targetMainId = returned?.mainThreadId ?? status?.mainThreadId ?? returned?.rootId ?? status?.rootId ?? null;

  return (
    <div className="fork-return-bar" role="region" aria-label={t('forkResults.return')}>
      {actionError ? (
        <div className="fork-result-alert" role="alert">
          <span>{actionError}</span>
          {!readOnly && (
            <button type="button" className="ghost" disabled={busy} onClick={() => void handBack()}>
              {t('forkResults.retry')}
            </button>
          )}
        </div>
      ) : returned ? (
        <div className="fork-return-row">
          {returned.adopted ? (
            <span className="fork-return-state adopted">
              <IconCheck size={13} />
              <span>{t('forkResults.returnedAdopted')}</span>
            </span>
          ) : (
            <span className="fork-return-state pending">
              <span className="delivered-dot review" aria-hidden="true" />
              <span>{t('forkResults.returnedPending')}</span>
            </span>
          )}
          {targetMainId && onOpenMain && (
            <button type="button" className="ghost" onClick={() => onOpenMain(targetMainId)}>
              <IconExternal size={13} />
              <span>{t('forkResults.openMain')}</span>
            </button>
          )}
        </div>
      ) : (
        <div className="fork-return-row">
          <span className="fork-return-hint">{t('forkResults.ready')}</span>
          <button type="button" className="ghost fork-return-btn" disabled={busy} onClick={() => void handBack()}>
            <IconHandover size={13} />
            <span>{t('forkResults.return')}</span>
          </button>
        </div>
      )}
    </div>
  );
}
