import { useEffect, useRef, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import { attachedMessages, attachedSlice, LoopxError, type AttachedMessage, type AttachedPage } from '../loopx/launch';
import { IconClose, IconRefresh, IconSearch } from './icons';
import { EntityMarkdown } from './EntityMarkdown';

function readFailure(err: unknown) {
  return t(err instanceof LoopxError && err.code === 'handoff_changed' ? 'loopx.handoff.changed' : 'loopx.handoff.original');
}

function Message({ hit, threadId, token, revision }: { hit: AttachedMessage; threadId: string; token: string; revision: string }) {
  const [slice, setSlice] = useState<{ text: string; nextOffset: number | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const expand = async () => {
    setBusy(true);
    setError('');
    try {
      const more = await attachedSlice(token, threadId, hit.event, slice?.nextOffset ?? 0, revision);
      setSlice({ ...more, text: (slice?.text ?? '') + more.text });
    } catch (err) {
      setError(readFailure(err));
    } finally { setBusy(false); }
  };
  const text = slice?.text ?? hit.preview;
  return <li className={hit.role === 'user' ? 'row user' : 'row assistant'}>
    {hit.role === 'user' ? <div className="bubble">{text}</div> : <EntityMarkdown className="markdown original-answer" text={text} />}
    {hit.truncated && (!slice || slice.nextOffset !== null) &&
      <button type="button" className="ghost" disabled={busy} onClick={() => void expand()}>
        {t(busy ? 'common.loading' : 'loopx.attached.readMore')}
      </button>}
    {error && <p role="alert" className="goal-failure">{error}</p>}
    {hit.at && <time className="message-time" dateTime={hit.at}>{formatDateTime(hit.at)}</time>}
  </li>;
}

/** This reader uses the same source and cursors as the receiving Agent, never the importer's last page. */
export function AttachedHistory({ threadId, token, onLocal, handoff }: {
  threadId: string; token: string; onLocal?: () => void;
  handoff?: { label: string; disabled: boolean; onSelect: () => void };
}) {
  const [query, setQuery] = useState('');
  const [draft, setDraft] = useState('');
  const [searching, setSearching] = useState(false);
  const [page, setPage] = useState<AttachedPage>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const [before, setBefore] = useState<number>();
  const [paged, setPaged] = useState(false);
  const request = useRef<AbortController>();
  const refresh = () => {
    setPaged(false);
    setBefore(undefined);
    setReload(n => n + 1);
  };
  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    const load = async (quiet = false) => {
      if (!quiet) setBusy(true);
      try {
        const result = await attachedMessages(token, threadId, query, controller.signal, before);
        if (!controller.signal.aborted) {
          setPage(prev => prev?.revision === result.revision && quiet ? prev : result);
          setError('');
        }
      } catch (err) {
        if (!controller.signal.aborted) setError(readFailure(err));
      } finally { if (!controller.signal.aborted) setBusy(false); }
    };
    if (!paged) void load();
    const check = () => {
      if (!document.hidden && !query && !before && !paged) void load(true);
    };
    const timer = setInterval(check, 30_000);
    document.addEventListener('visibilitychange', check);
    return () => {
      controller.abort();
      clearInterval(timer);
      document.removeEventListener('visibilitychange', check);
    };
  }, [threadId, token, query, before, reload, paged]);

  const older = async () => {
    const signal = request.current?.signal;
    if (!page?.nextBefore || !signal || busy) return;
    setBusy(true);
    try {
      const earlier = await attachedMessages(token, threadId, query, signal, page.nextBefore, page.revision);
      if (!signal.aborted) {
        setPaged(true);
        setPage({ ...earlier, hits: [...page.hits, ...earlier.hits] });
      }
    } catch (err) {
      if (!signal.aborted) setError(readFailure(err));
    } finally { if (!signal.aborted) setBusy(false); }
  };

  return <section className="thread attached-history" aria-label={t('loopx.attached.source')}>
    <div className="attached-tools">
      {searching ? <form onSubmit={e => { e.preventDefault(); setPage(undefined); setQuery(draft.trim()); refresh(); }}>
        <input autoFocus value={draft} onChange={e => setDraft(e.target.value)} maxLength={256}
          aria-label={t('loopx.attached.search')} placeholder={t('loopx.attached.search')} />
        <button type="submit" className="icon-btn" aria-label={t('loopx.attached.search')}><IconSearch size={16} /></button>
        <button type="button" className="icon-btn" aria-label={t('common.close')} onClick={() => {
          setQuery(''); setDraft(''); setSearching(false); refresh();
        }}><IconClose size={15} /></button>
      </form> : <>
        <span>{t('loopx.attached.source')}</span>
        {handoff && <button className="ghost" type="button" disabled={handoff.disabled}
          onClick={handoff.onSelect}>{handoff.label}</button>}
        {onLocal && <button className="ghost" type="button" onClick={onLocal}>{t('loopx.attached.local')}</button>}
        {page && !busy && !before && !paged && page.latest_answer > 0 && page.latest_answer < (page.hits.at(-1)?.event ?? 0) &&
          <button className="ghost" type="button" onClick={() => setBefore(page.latest_answer + 1)}>{t('loopx.attached.latestReply')}</button>}
        {(before || paged) && <button type="button" className="ghost" onClick={refresh}>{t('loopx.attached.latest')}</button>}
        <button type="button" className="icon-btn" onClick={() => setSearching(true)} aria-label={t('loopx.attached.search')}><IconSearch size={16} /></button>
        <button type="button" className="icon-btn" onClick={refresh} disabled={busy} aria-label={t('loopx.research.refresh')}><IconRefresh size={15} /></button>
      </>}
    </div>
    {error ? <p className="goal-failure" role="alert">{error} <button className="ghost" onClick={refresh}>{t('common.retry')}</button></p>
      : busy && !page ? <p className="goal-empty" role="status">{t('common.loading')}</p>
      : page && !page.hits.length && <p className="goal-empty">{t(query ? 'common.noMatch' : 'loopx.original.noMessages')}</p>}
    {page?.nextBefore && <button className="ghost" disabled={busy} onClick={() => void older()}>{t(busy ? 'common.loading' : 'view.loadOlder')}</button>}
    {page && <ol className="original-messages">{[...page.hits].reverse().map(hit =>
      <Message key={`${page.revision}/${hit.event}`} hit={hit} threadId={threadId} token={token} revision={page.revision} />)}</ol>}
  </section>;
}
