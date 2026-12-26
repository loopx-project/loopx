import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { TrajectoryUsageComparison } from '../../../../../../loopx/control_plane/capabilities/trajectory_usage_comparison';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { readCaptures, readCaptureComparison, type Capture } from '../loopx/research-turn-costs';
import { DialogSurface } from './Dialog';
import { IconClose } from './icons';
import { Popover } from './Popover';

type Props = { token?: string; goalId: string };
export function ResearchUsageComparison(props: Props) {
  const hostId = getLoopxHostId();
  return <ComparisonAction key={JSON.stringify([props.token, props.goalId, hostId])} {...props} hostId={hostId} />;
}
function ComparisonAction(props: Props & { hostId: string | null }) {
  const [open, setOpen] = useState(false);
  const title = useId();
  return <>
    <button className="ghost" aria-haspopup="dialog" onClick={() => setOpen(true)}>{t('loopx.usageCompare.title')}</button>
    {open && createPortal(<DialogSurface labelledBy={title} className="research-turn-cost-dialog research-usage-dialog" onClose={() => setOpen(false)}>
      <header className="panel-head"><h2 id={title} className="panel-title">{t('loopx.usageCompare.title')}</h2>
        <button className="icon-btn" aria-label={t('common.close')} onClick={() => setOpen(false)}><IconClose size={18} /></button>
      </header><ComparisonContent {...props} />
    </DialogSurface>, document.body)}
  </>;
}
function ComparisonContent({ token, goalId, hostId }: Props & { hostId: string | null }) {
  const [packs, setPacks] = useState<Capture[]>([]);
  const [unreadable, setUnreadable] = useState(false);
  const [left, setLeft] = useState('');
  const [right, setRight] = useState('');
  const [value, setValue] = useState<TrajectoryUsageComparison | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const request = useRef<AbortController | null>(null);
  const leftTrigger = useRef<HTMLButtonElement>(null);
  const rightTrigger = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const controller = new AbortController(); request.current = controller;
    void readCaptures(token, goalId, null, controller.signal, hostId).then(data => {
      if (!controller.signal.aborted) { setPacks(data.catalog.packs); setUnreadable(!!data.catalog.unreadable_pack_ids?.length); setLeft(data.pack?.pack_id ?? data.catalog.packs[0]?.pack_id ?? ''); }
    }).catch(e => { if (!controller.signal.aborted) setError(String(e.message ?? e)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [token, goalId, hostId, revision]);
  useEffect(() => {
    if (!left || !right || left === right) return;
    const controller = new AbortController(); request.current = controller;
    setValue(null); setError(null); setLoading(true);
    // Inspect both explicit captures afresh. The comparison must match those exact sources.
    void Promise.all([left, right].map(id => readCaptures(token, goalId, id, controller.signal, hostId)))
      .then(async ([a, b]) => {
        if (!a.pack || !b.pack) throw new Error(t('loopx.usageCompare.unavailable'));
        return readCaptureComparison(token, goalId, a.pack, b.pack, controller.signal, hostId);
      }).then(next => { if (!controller.signal.aborted) setValue(next); })
      .catch(e => { if (!controller.signal.aborted) setError(String(e.message ?? e)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [token, goalId, hostId, left, right]);
  function choose(side: 'left' | 'right', id: string) {
    if ((side === 'left' ? left : right) === id) return;
    request.current?.abort(); setValue(null); setError(null); setLoading(false);
    if (side === 'left') { setLeft(id); if (id === right) setRight(''); } else setRight(id);
  }
  function reload() {
    request.current?.abort(); setValue(null); setError(null); setLoading(true);
    setPacks([]); setUnreadable(false); setLeft(''); setRight(''); setRevision(n => n + 1);
  }
  return <div className="research-turn-cost-body research-usage-comparison">
    <div className="research-turn-cost-controls">
      {(['left', 'right'] as const).map(side => {
        const id = side === 'left' ? left : right;
        return <Popover key={side} disabled={packs.length === 0} triggerRef={side === 'left' ? leftTrigger : rightTrigger} label={t(`loopx.usageCompare.${side}`)} triggerClassName="goal-task-btn"
          trigger={<>{t(`loopx.usageCompare.${side}`)}: {packs.find(pack => pack.pack_id === id)?.title ?? t('loopx.usageCompare.choose')}</>}>
          {close => <>{packs.filter(pack => side === 'left' || pack.pack_id !== left).map(pack =>
            <button className="pop-item" key={pack.pack_id} onClick={() => { close(); (side === 'left' ? leftTrigger : rightTrigger).current?.focus({ preventScroll: true }); choose(side, pack.pack_id); }}><span className="pop-item-text"><span className="pop-item-label">{pack.title}</span><small className="pop-item-hint">{pack.pack_id}</small></span></button>)}</>}
        </Popover>;
      })}
      <button className="goal-task-btn" onClick={reload}>{t('loopx.turnCosts.reload')}</button>
    </div>
    {unreadable ? <p role="status">{t('loopx.turnCosts.unreadable')}</p> : null}
    {loading ? <p role="status">{t('common.loading')}</p> : null}
    {error ? <p role="alert" className="goal-failure">{error}</p> : null}
    {!loading && !error && !right ? <p>{t(packs.length < 2 ? 'loopx.usageCompare.empty' : 'loopx.usageCompare.chooseHint')}</p> : null}
    {value?.status === 'unavailable' ? <p role="status">{t('loopx.usageCompare.unavailable')} <code>{value.reason}</code></p> : null}
    {value?.status === 'observed' ? <ComparisonResult value={value} /> : null}
  </div>;
}
const percent = (n: number | null) => n === null ? t('loopx.turnCosts.unknown') : new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 }).format(n);
const number = (n: number | null) => n === null ? t('loopx.turnCosts.unknown') : n.toLocaleString(undefined, { maximumFractionDigits: 2 });
export function ComparisonResult({ value: v }: { value: Extract<TrajectoryUsageComparison, { status: 'observed' }> }) {
  const rows = [
    ['total', v.left.total.input, v.right.total.input, v.delta.total_input],
    ['cached', v.left.total.cached, v.right.total.cached, v.delta.cached],
    ['uncached', v.left.total.uncached, v.right.total.uncached, v.delta.uncached],
    ['output', v.left.total.output, v.right.total.output, v.delta.output],
    ['control', v.left.input.tokens, v.right.input.tokens, v.delta.input_tokens],
    ['command', v.left.commands.input, v.right.commands.input, v.delta.command_input],
    ['commandCached', v.left.commands.cached, v.right.commands.cached, v.delta.command_cached],
    ['commandUncached', v.left.commands.uncached, v.right.commands.uncached, v.delta.command_uncached],
    ['commandOutput', v.left.commands.output, v.right.commands.output, v.delta.command_output],
  ] as const;
  return <>
    <p className="goal-acceptance-note">{t('loopx.usageCompare.basis')}</p>
    {[v.left, v.right].some(side => side.input.status === 'partial' || (side.commands.unclassified_calls ?? 0) > 0 || (side.commands.unmatched_calls ?? 0) > 0) ? <p role="status">{t('loopx.usageCompare.partial')}</p> : null}
    {(v.input_share_down_absolute_up || v.command_share_down_absolute_up) ? <p role="status">{t('loopx.usageCompare.shareWarning')}</p> : null}
    <table className="goal-research-table research-usage-table">
      <caption>{t('loopx.usageCompare.delta')}</caption>
      <thead><tr><th>{t('loopx.usageCompare.measure')}</th><th>{v.left.title}</th><th>{v.right.title}</th><th>{t('loopx.usageCompare.difference')}</th></tr></thead>
      <tbody>{rows.map(([key, a, b, delta]) => <tr key={key} data-measure={key}><th scope="row">{t(`loopx.usageCompare.${key}`)}</th><td>{number(a)}</td><td>{number(b)}</td><td>{delta !== null && delta > 0 ? '+' : ''}{number(delta)}</td></tr>)}
      {([['controlShare', v.left.input.fraction, v.right.input.fraction, v.delta.input_percentage_points], ['commandShare', v.left.commands.fraction, v.right.commands.fraction, v.delta.command_percentage_points]] as const).map(([key, a, b, delta]) => <tr key={key}><th scope="row">{t(`loopx.usageCompare.${key}`)}</th><td>{percent(a)}</td><td>{percent(b)}</td><td>{number(delta)}{delta === null ? '' : ' pp'}</td></tr>)}
      </tbody>
    </table>
    <p className="goal-acceptance-note">{t('loopx.usageCompare.overlap')}</p>
    {[v.left, v.right].map(side => <details className="goal-research-provenance" key={side.pack_id}>
      <summary>{side.title} · {t('loopx.usageCompare.coverage')}</summary>
      <dl className="goal-research-provenance-grid">
        <div><dt>{t('loopx.turnCosts.capture')}</dt><dd><code>{side.pack_id}</code></dd></div>
        <div><dt>{t('loopx.usageCompare.attributed')}</dt><dd>{side.input.attributed_requests} / {side.input.total_requests} · {side.input.status}</dd></div>
        <div><dt>{t('loopx.usageCompare.commands')}</dt><dd>{number(side.commands.recognized_requests)} / {side.total.requests}</dd></div>
        <div><dt>{t('loopx.usageCompare.unresolved')}</dt><dd>{number(side.commands.unclassified_calls)} / {number(side.commands.unmatched_calls)}</dd></div>
        <div><dt>{t('loopx.usageCompare.scope')}</dt><dd>{side.source.scope.case_id} · {side.source.scope.revision} · {side.source.scope.window}</dd></div>
        <div><dt>{t('loopx.usageCompare.window')}</dt><dd>{side.source.start ?? t('loopx.turnCosts.unknown')} — {side.source.end ?? t('loopx.turnCosts.unknown')}</dd></div>
      </dl>
    </details>)}
  </>;
}
