import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { Api, MatterSignal, SignalReviewCursor } from '../api';
import { formatDateTime, t } from '../i18n';
import { signalDestination } from '../lark';
import { signalSourceUrl } from '../signals';
import { DialogSurface } from './Dialog';
import { IconClose } from './icons';

type Page = Awaited<ReturnType<Api['signalReviewPage']>>;
const errorText = (error: unknown) => error instanceof Error ? error.message : String(error);

export function StewardSignalReview({ api, refreshKey }: { api: Api; refreshKey: number }) {
  const heading = useId();
  const [count, setCount] = useState(0);
  const [open, setOpen] = useState(false);
  const [cursors, setCursors] = useState<SignalReviewCursor[]>([]);
  const [page, setPage] = useState<Page | null>(null);
  const [countError, setCountError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState('');
  const [revision, setRevision] = useState(0);
  const owner = useRef<Api | null>(api);
  const cursor = cursors.at(-1);
  const nextCursor = page?.nextCursor;

  useEffect(() => {
    owner.current = api;
    setCount(0); setCountError(''); setOpen(false); setCursors([]); setPage(null); setError(''); setResult(''); setBusy(false);
    return () => { owner.current = null; };
  }, [api]);
  useEffect(() => {
    let current = true;
    void api.signalReviewCount().then(value => {
      if (current) { setCount(value.count); setCountError(''); }
    }).catch(e => { if (current) setCountError(errorText(e)); });
    return () => { current = false; };
  }, [api, refreshKey, revision]);
  useEffect(() => {
    if (!open) return;
    let current = true;
    void api.signalReviewPage(cursor).then(value => {
      if (current) { setPage(value); setError(''); }
    }).catch(e => { if (current) setError(errorText(e)); });
    return () => { current = false; };
  }, [api, open, cursor, refreshKey, revision]);

  async function reconcile(signal: MatterSignal) {
    setBusy(true); setError(''); setResult('');
    try {
      const checked = await api.reconcileSignal(signal.key);
      if (owner.current !== api) return;
      if (checked.key !== signal.key) throw new Error(t('desk.material.wrongSignal'));
      const hasWorkerDelivery = checked.disposition.workerStates?.length || checked.disposition.deliveries?.length;
      const state = checked.routerNeedsReview === false && hasWorkerDelivery ? t('signalReview.checked')
        : checked.disposition.outcome === 'unconfirmed' ? t('signalReview.stillPending') : signalDestination(checked.disposition);
      setResult(`${signal.summary || signal.key} · ${state}`);
      setRevision(n => n + 1);
    } catch (e) {
      if (owner.current === api) setError(errorText(e));
    } finally {
      if (owner.current === api) setBusy(false);
    }
  }
  function changePage(next: SignalReviewCursor[]) {
    setPage(null); setError(''); setResult(''); setCursors(next);
  }
  function show() {
    setCursors([]); setPage(null); setError(''); setResult(''); setOpen(true);
  }

  if (owner.current !== api || (!count && !countError && !open)) return null;
  return <>
    {count > 0 && <button type="button" className="ghost steward-signal-entry personal-warning" onClick={show}>{t('signalReview.count', count)}</button>}
    {countError && !open && <p className="steward-signal-entry" role="alert">{t('signalReview.loadFailed')} <button type="button" className="ghost" onClick={() => setRevision(n => n + 1)}>{t('common.retry')}</button></p>}
    {open && createPortal(<DialogSurface labelledBy={heading} className="steward-signal-dialog" onClose={() => setOpen(false)} busy={busy}>
      <div className="dialog-title-row"><h2 id={heading}>{t('signalReview.title')}</h2>
        <button type="button" className="icon-btn" aria-label={t('common.close')} disabled={busy} onClick={() => setOpen(false)}><IconClose size={16}/></button></div>
      {result && <p role="status">{result}</p>}
      {error ? <p role="alert">{error} <button type="button" className="ghost" onClick={() => setRevision(n => n + 1)}>{t('common.retry')}</button></p>
        : !page ? <p role="status">{t('common.loading')}</p>
        : !page.signals.length ? <p>{t('signalReview.empty')}</p>
        : <ul className="steward-signal-list">{page.signals.map(signal => {
          const url = signalSourceUrl(signal.source?.url);
          return <li key={signal.key}>
            <strong>{signal.summary || signal.key}</strong>
            <small>{[signal.source?.from, signal.source?.ref ?? signal.key, formatDateTime(signal.at)].filter(Boolean).join(' · ')}</small>
            <div>{url && <a href={url} target="_blank" rel="noreferrer">{t('signalReview.source')}</a>}
              <button type="button" className="ghost" disabled={busy} onClick={() => void reconcile(signal)}>{t('signalReview.check')}</button></div>
          </li>;
        })}</ul>}
      {(cursor || nextCursor) && <div className="dialog-actions">
        {cursor && <button type="button" className="ghost" disabled={busy} onClick={() => changePage(cursors.slice(0, -1))}>{t('signalReview.previous')}</button>}
        {nextCursor && <button type="button" className="ghost" disabled={busy} onClick={() => changePage([...cursors, nextCursor])}>{t('signalReview.next')}</button>}
      </div>}
    </DialogSurface>, document.body)}
  </>;
}
