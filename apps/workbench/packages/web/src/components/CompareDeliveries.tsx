import { useEffect, useMemo, useState } from 'react';
import { t } from '../i18n';
import { readLeadResult, type LeadMode } from '../loopx/manager';
import { compareResults, displayValue, integerDelta } from '../loopx/compare-results';
import { IconCornerUpLeft, IconRefresh } from './icons';

type Delivery = LeadMode['deliveries'][number];
type Artifact = Awaited<ReturnType<typeof readLeadResult>>['artifacts'][number];
type Source = {row: Delivery; item: Artifact};

function sourceLabel({row, item}: Source) {
  return displayValue([row.agent_id, row.operation_id, item.ref, item.sha256?.slice(0, 12)].filter(Boolean).join(' · '));
}

function short(value: string) {
  return value.length > 180 ? value.slice(0, 179) + '…' : value;
}

function Differences({a, b, disabled, onQuote}: {
  a: Source; b: Source; disabled: boolean; onQuote: (quote: string) => void;
}) {
  const {structured, rows} = useMemo(() => compareResults(a.item.text, b.item.text), [a.item, b.item]);
  const [picked, setPicked] = useState<number[]>([]);
  const [limit, setLimit] = useState(60);
  const value = (raw?: string) => raw === undefined ? '—' : raw === '' ? '""' : displayValue(raw);
  const quote = () => {
    const selected = rows.flatMap((row, index) => picked.includes(index)
      ? [short(displayValue(row.field)) + '   A = ' + short(value(row.left)) + '   B = ' + short(value(row.right))] : []);
    onQuote([...selected, 'A · ' + sourceLabel(a), 'B · ' + sourceLabel(b)].join('\n'));
  };
  return <>
    <div className="gc-summary" role="status">
      <strong>{!rows.length ? t('loopx.compare.same') : structured
        ? t('loopx.compare.fields', rows.length) : t('loopx.compare.lines', rows.length)}</strong>
      {rows.length > 0 && <span>{t('loopx.compare.hint')}</span>}
    </div>
    {rows.length > 0 && <>
      <div className="gc-table">
        <div className="gc-row gc-heading"><span>{t('loopx.compare.field')}</span><span>A · {a.row.agent_id}</span><span>B · {b.row.agent_id}</span></div>
        {rows.slice(0, limit).map((row, i) => {
          const checked = picked.includes(i);
          const delta = structured && integerDelta(row);
          return <label className="gc-row" key={i} data-checked={checked}>
            <span><input type="checkbox" checked={checked} disabled={!checked && picked.length >= 5}
              onChange={() => setPicked(checked ? picked.filter(n => n !== i) : [...picked, i])}/>
              <code>{displayValue(row.field)}</code></span>
            <code>{value(row.left)}</code>
            <code>{value(row.right)}{delta && <small className="gc-delta" title="B − A">{delta}</small>}</code>
          </label>;
        })}
        {limit < rows.length && <button type="button" className="gt-toggle" onClick={() => setLimit(limit + 60)}>{t('loopx.compare.more')}</button>}
      </div>
      <div className="gc-actions">
        <span>{t('loopx.compare.selected', picked.length)}</span>
        <button type="button" className="gt-primary" disabled={disabled || !picked.length} onClick={quote}>
          <IconCornerUpLeft size={15}/>{t('loopx.compare.draft')}
        </button>
      </div>
    </>}
  </>;
}

function Pair({token, session, a, b, disabled, onQuote}: {
  token?: string; session: string; a: Delivery; b: Delivery; disabled: boolean; onQuote: (quote: string) => void;
}) {
  const [files, setFiles] = useState<Artifact[][]>();
  const [indices, setIndices] = useState([0, 0]);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setFailed(false);
    void Promise.all([a, b].map(row => readLeadResult(token, session, row.operation_id, row.agent_id, controller.signal)))
      .then(results => {
        if (controller.signal.aborted) return;
        if (results.some(r => r.status !== 'accepted' || r.use?.state === 'unavailable' || r.error || !r.artifacts.length)) setFailed(true);
        else setFiles(results.map(r => r.artifacts));
      }).catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [token, session, a.operation_id, a.agent_id, b.operation_id, b.agent_id, retry]);
  if (failed) return <div role="alert">{t('loopx.compare.unavailable')}
    <button type="button" className="gt-toggle" onClick={() => setRetry(retry + 1)}><IconRefresh size={14}/>{t('loopx.lead.refresh')}</button>
  </div>;
  if (!files) return <p role="status">{t('common.loading')}</p>;
  return <>
    <div className="gc-pair gc-files">{files.map((items, i) => items.length === 1
      ? <span key={i} title={items[0].sha256}>{displayValue(items[0].ref)}{items[0].sha256 && ' · ' + items[0].sha256.slice(0, 8)}</span>
      : <select key={i} value={indices[i]} aria-label={t('loopx.compare.file', i === 0 ? 'A' : 'B')}
          onChange={e => setIndices(indices.map((v, n) => i === n ? Number(e.target.value) : v))}>
          {items.map((item, n) => <option key={n} value={n}>{displayValue(item.ref)}</option>)}
        </select>)}</div>
    <Differences key={indices.join(',')} a={{row:a,item:files[0][indices[0]]}} b={{row:b,item:files[1][indices[1]]}}
      disabled={disabled} onQuote={onQuote}/>
  </>;
}

export function CompareDeliveries({token, session, choices, disabled, onQuote, revision}: {
  revision: number;
  token?: string; session: string; choices: Delivery[]; disabled: boolean; onQuote: (quote: string) => void;
}) {
  const [ids, setIds] = useState(() => choices.slice(0, 2).map(row => row.operation_id));
  const [a, b] = ids.map(id => choices.find(row => row.operation_id === id));
  return <section className="gc-review">
    <div className="gc-pair">{ids.map((id, i) =>
      <label key={i}><b>{i === 0 ? 'A' : 'B'}</b>
        <select value={id} onChange={e => setIds(ids.map((v, n) => i === n ? e.target.value : v))}>
          {!choices.some(row => row.operation_id === id) && <option value={id} disabled>{displayValue(id)}</option>}
          {choices.map(row => <option key={row.operation_id} disabled={row.operation_id === ids[1-i]} value={row.operation_id}>
            {row.agent_id} · {row.operation_id}
          </option>)}
        </select>
      </label>)}</div>
    {a && b && a.operation_id !== b.operation_id
      ? <Pair key={JSON.stringify([revision, a.agent_id, b.agent_id, ...ids])} token={token} session={session} a={a} b={b} disabled={disabled} onQuote={onQuote}/>
      : <p role="alert">{t('loopx.compare.unavailable')}</p>}
  </section>;
}
