import { getLoopxHostId } from '../loopx/host-url';
import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { DialogSurface } from './Dialog';
import { IconClose } from './icons';
import { t } from '../i18n';
import { orderTurns, readCaptures, readTurn, usageTurns, type Captures } from '../loopx/research-turn-costs';
import { Popover } from './Popover';

/** Secondary Research action. Unmounting the reader cancels all capture/evidence reads. */
export function ResearchTurnCosts({ token, goalId }: { token?: string; goalId: string }) {
  const [open, setOpen] = useState(false);
  const titleId = useId();
  return <>
    <button type="button" className="ghost" aria-haspopup="dialog" onClick={() => setOpen(true)}>{t('loopx.turnCosts.title')}</button>
    {open && createPortal(<DialogSurface labelledBy={titleId} className="research-turn-cost-dialog" onClose={() => setOpen(false)}>
      <header className="panel-head"><h2 id={titleId} className="panel-title">{t('loopx.turnCosts.title')}</h2>
        <button type="button" className="icon-btn" aria-label={t('common.close')} onClick={() => setOpen(false)}><IconClose size={18} /></button>
      </header>
      <ResearchTurnCostsContent token={token} goalId={goalId} />
    </DialogSurface>, document.body)}
  </>;
}

/** Mounted only in an open detail; each capture/read supersedes all earlier responses. */
export function ResearchTurnCostsContent({ token, goalId }: { token?: string; goalId: string }) {
  const hostId = useRef(getLoopxHostId()).current;
  const [data, setData] = useState<Captures | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sort, setSort] = useState<'input' | 'elapsed' | 'time'>('input');
  const [page, setPage] = useState(0);
  const [evidence, setEvidence] = useState<{ id: string; text?: string; error?: string } | null>(null);
  const request = useRef<AbortController | null>(null);
  const evidenceRequest = useRef<AbortController | null>(null);
  const selectedPack = useRef<string | null>(null);
  const origin = useRef<HTMLButtonElement | null>(null);
  useEffect(() => { void load(null); return () => { request.current?.abort(); evidenceRequest.current?.abort(); }; }, []);
  async function load(pack: string | null) {
    request.current?.abort(); evidenceRequest.current?.abort(); selectedPack.current = pack;
    const controller = new AbortController(); request.current = controller;
    setLoading(true); setError(null); setEvidence(null); setPage(0); setData(null);
    try {
      const next = await readCaptures(token, goalId, pack, controller.signal, hostId);
      if (!controller.signal.aborted) { selectedPack.current = next.pack?.pack_id ?? pack; setData(next); }
    } catch (e) { if (!controller.signal.aborted) setError(e instanceof Error ? e.message : String(e)); }
    finally { if (!controller.signal.aborted) setLoading(false); }
  }
  async function inspect(id: string, button: HTMLButtonElement) {
    if (!data?.pack) return;
    evidenceRequest.current?.abort(); const controller = new AbortController(); evidenceRequest.current = controller;
    origin.current = button; setEvidence({ id });
    try {
      const text = await readTurn(token, goalId, data.pack, id, controller.signal, hostId);
      if (!controller.signal.aborted) setEvidence({ id, text });
    } catch (e) { if (!controller.signal.aborted) setEvidence({ id, error: e instanceof Error ? e.message : String(e) }); }
  }
  function closeEvidence() { evidenceRequest.current?.abort(); setEvidence(null); origin.current?.focus(); }
  const capture = data?.pack;
  const usage = capture?.solver_usage;
  const rows = usage ? orderTurns(usageTurns(usage.projection), sort) : [];
  const pages = Math.max(1, Math.ceil(rows.length / 8));
  const number = (value: number | undefined | null) => value == null ? t('loopx.turnCosts.unknown') : value.toLocaleString();
  return <div className="research-turn-costs research-turn-cost-body">
      <div className="research-turn-cost-controls">
        {data && data.catalog.packs.length > 0 ? <Popover triggerClassName="goal-task-btn" label={t('loopx.turnCosts.capture')} trigger={capture?.title ?? t('loopx.turnCosts.capture')}>
          {close => <>{data.catalog.packs.map(pack => <button key={pack.pack_id} className="pop-item" type="button" onClick={() => { close(); void load(pack.pack_id); }}>{pack.title}</button>)}</>}
        </Popover> : null}
        <button type="button" className="goal-task-btn" disabled={loading} onClick={() => void load(selectedPack.current)}>{t('loopx.turnCosts.reload')}</button>
      </div>
      {loading ? <p role="status">{t('common.loading')}</p> : null}
      {error ? <p role="alert" className="goal-failure">{error}</p> : null}
      {data?.catalog.unreadable_pack_ids?.length ? <p role="status">{t('loopx.turnCosts.unreadable')}</p> : null}
      {data && !usage ? <p>{t('loopx.turnCosts.empty')}</p> : null}
      {usage ? <>
        <p className="goal-acceptance-note">{t('loopx.turnCosts.basis')}</p>
        {usage.applicability !== 'current' ? <p role="status">{t('loopx.turnCosts.historical')}</p> : null}
        <Popover triggerClassName="goal-task-btn" label={t('loopx.turnCosts.sort')} trigger={t(`loopx.turnCosts.${sort}`)}>
          {close => <>{(['input', 'elapsed', 'time'] as const).map(key => <button key={key} className="pop-item" type="button" onClick={() => { setSort(key); setPage(0); close(); }}>{t(`loopx.turnCosts.${key}`)}</button>)}</>}
        </Popover>
        <ol className="research-turn-cost-list">{rows.slice(page * 8, (page + 1) * 8).map(turn => <li key={turn.id}>
          <strong>{t('loopx.turnCosts.turn', turn.ordinal)}</strong>{turn.partial ? <span> · {t('loopx.turnCosts.partial')}</span> : null}
          <dl>{([
            ['inputCount', turn.usage?.input_tokens], ['cached', turn.usage?.cached_input_tokens],
            ['uncached', turn.usage?.uncached_input_tokens], ['output', turn.usage?.output_tokens], ['seconds', turn.seconds],
          ] as const).map(([key, value]) => <div key={key}><dt>{t(`loopx.turnCosts.${key}`)}</dt><dd>{number(value)}</dd></div>)}</dl>
          <button type="button" className="goal-task-btn" onClick={event => void inspect(turn.id, event.currentTarget)}>{t('loopx.turnCosts.evidence')}</button>
          {evidence?.id === turn.id ? <section aria-label={t('loopx.turnCosts.evidence')} tabIndex={-1} onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); closeEvidence(); } }}>
            <button type="button" className="goal-task-btn" onClick={closeEvidence}>{t('loopx.turnCosts.close')}</button>
            {evidence.error ? <p className="goal-failure" role="alert">{evidence.error}</p> : evidence.text ? <pre>{evidence.text}</pre> : <p role="status">{t('common.loading')}</p>}
          </section> : null}
        </li>)}</ol>
        {pages > 1 ? <nav aria-label={t('loopx.turnCosts.pages')}><button type="button" disabled={!page} onClick={() => { closeEvidence(); setPage(page - 1); }}>{t('loopx.turnCosts.previous')}</button><span>{page + 1} / {pages}</span><button type="button" disabled={page + 1 >= pages} onClick={() => { closeEvidence(); setPage(page + 1); }}>{t('loopx.turnCosts.next')}</button></nav> : null}
      </> : null}
    </div>;
}
