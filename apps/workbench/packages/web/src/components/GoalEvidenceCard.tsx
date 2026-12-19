import { useEffect, useId, useRef, useState } from 'react';
import { safeSourceUrl } from '../desk';
import { formatDateTime, localeTag, t } from '../i18n';
import {
  fetchGoalFoldEvidence, fetchGoalForkEvidence, fetchRecentGoalEvidence, projectGoalEvidence,
  type FoldApplication, type ForkApplication, type ForkReadback, type MetricSeries,
} from '../loopx/goal-evidence';
import { IconChevron } from './icons';
import { Popover } from './Popover';

function EvidenceLink({ reference }: { reference: string }) {
  const url = safeSourceUrl(reference);
  return url
    ? <a href={url} target="_blank" rel="noreferrer">{t('loopx.goalEvidence.openEvidence')}</a>
    : <code>{reference}</code>;
}

function seriesLabel(series: MetricSeries) {
  const { metric, unit } = series.profile;
  const variant = t(series.variant === 'ratchet' ? 'loopx.goalEvidence.retained' : 'loopx.goalEvidence.measured');
  return `${metric} · ${unit} · ${variant}`;
}

function SeriesPicker({ active, series, onSelect }: {
  active: MetricSeries; series: MetricSeries[]; onSelect: (key: string) => void;
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  return <Popover
    label={t('loopx.goalEvidence.metrics')}
    triggerRef={trigger}
    triggerClassName="goal-evidence-control"
    placement="below"
    trigger={<>{seriesLabel(active)} <IconChevron size={12} open /></>}
  >
    {close => series.map(item => {
      const label = seriesLabel(item);
      const { comparison_scope, input_revision, evaluation_ref } = item.profile;
      const ambiguous = series.some(other => other.key !== item.key && seriesLabel(other) === label);
      return <button key={item.key} type="button" role="menuitemradio" aria-checked={item.key === active.key}
        className="pop-item compact goal-evidence-option"
        onClick={() => { onSelect(item.key); close(); trigger.current?.focus(); }}>
        {ambiguous ? [label, comparison_scope, input_revision, evaluation_ref, item.nodeId].join(' · ') : label}
      </button>;
    })}
  </Popover>;
}

function OperationReceipt({ token, goalId, evidence }: {
  token?: string; goalId: string; evidence: FoldApplication | ForkApplication;
}) {
  const [open, setOpen] = useState(false);
  const [retry, setRetry] = useState(0);
  const [detail, setDetail] = useState<FoldApplication | ForkReadback | 'unavailable' | null>(null);
  const detailId = useId();
  const isFold = evidence.kind === 'fold';
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setDetail(null);
    const read = evidence.kind === 'fold'
      ? fetchGoalFoldEvidence(token, goalId, evidence, controller.signal)
      : fetchGoalForkEvidence(token, goalId, evidence, controller.signal);
    void read.then(
      result => { if (!controller.signal.aborted) setDetail(result); },
      () => { if (!controller.signal.aborted) setDetail('unavailable'); },
    );
    return () => controller.abort();
  }, [evidence, goalId, open, retry, token]);

  return <div className={`goal-evidence-${evidence.kind}`}>
    <button type="button" className="goal-evidence-control" aria-expanded={open} aria-controls={detailId}
      onClick={() => { if (!open) setDetail(null); setOpen(!open); }}>
      {t(isFold ? 'loopx.goalEvidence.folded' : 'loopx.goalEvidence.forked')} <IconChevron size={12} open={open} />
    </button>
    <div id={detailId} hidden={!open} className="goal-evidence-receipt-detail">
      <span role="status">
        {detail === null ? t('common.loading')
          : detail === 'unavailable' ? t(isFold ? 'loopx.goalEvidence.foldUnavailable' : 'loopx.goalEvidence.forkUnavailable')
          : 'kind' in detail ? <>{t('loopx.goalEvidence.foldVerified')} <code>{detail.receiptSha256}</code></>
          : t('loopx.goalEvidence.forkVerified')}
      </span>
      {detail && detail !== 'unavailable' && 'checkpointSha256' in detail && <dl>
        <dt>{t('loopx.goalEvidence.checkpointDigest')}</dt>
        <dd><code>{detail.checkpointSha256}</code></dd>
        <dt>{t('loopx.goalEvidence.historyDigest')}</dt>
        <dd><code>{detail.historySha256}</code></dd>
      </dl>}
      {detail === 'unavailable' && <button type="button" className="ghost"
        onClick={() => setRetry(value => value + 1)}>{t('common.retry')}</button>}
    </div>
  </div>;
}

function MetricPlot({ series }: { series: MetricSeries }) {
  const [selected, setSelected] = useState<string | null>(null);
  const { profile, points } = series;
  const formatter = new Intl.NumberFormat(localeTag(), { maximumSignificantDigits: 6 });
  const metricValue = (value: number | null) => value === null
    ? t('loopx.goalEvidence.unmeasured')
    : `${formatter.format(value)} ${profile.unit}`;
  const active = points.find(point => point.id === selected) ?? points.at(-1)!;
  const values = points.flatMap(point => [point.value, point.best]).filter((value): value is number => value !== null);
  if (values.length === 0) values.push(0);
  const magnitude = Math.max(1, ...values.map(Math.abs));
  const min = Math.min(...values) / magnitude;
  const max = Math.max(...values) / magnitude;
  const y = (value: number) => max === min ? 50 : 88 - ((value / magnitude - min) / (max - min)) * 76;
  const x = (index: number) => points.length === 1 ? 50 : 4 + index * 92 / (points.length - 1);
  const observed = points.flatMap((point, index) => point.value === null ? [] : [
    `${points[index - 1]?.value == null ? 'M' : 'L'}${x(index)} ${y(point.value)}`,
  ]).join(' ');
  const best = points.flatMap((point, index) => {
    if (point.best === null) return [];
    const prior = points[index - 1]?.best;
    if (prior != null) return [`H${x(index)} V${y(point.best)}`];
    if (points[index + 1]?.best != null) return [`M${x(index)} ${y(point.best)}`];
    const startX = points.length === 1 ? 4 : x(index);
    const endX = points.length === 1 ? 96 : 100;
    return [`M${startX} ${y(point.best)} H${endX}`];
  }).join(' ');

  return <>
    <div className="goal-evidence-legend">
      <span>{t('loopx.goalEvidence.measured')}</span>
      {best && <span>{t(series.variant === 'ratchet' ? 'loopx.goalEvidence.retained' : 'loopx.goalEvidence.bestVerified')}</span>}
    </div>
    <div className="goal-evidence-plot" role="group" aria-label={profile.metric}>
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {[12, 50, 88].map(line => <line key={line} className="goal-evidence-grid" x1="0" x2="100" y1={line} y2={line} />)}
        <path className="goal-evidence-measured" d={observed} />
        {best && <path className="goal-evidence-best" d={best} />}
      </svg>
      {points.map((point, index) => (
        <button
          key={point.id}
          type="button"
          className="goal-evidence-point"
          data-refuted={point.rejected}
          data-fork={point.forkProposed}
          data-unknown={point.value === null}
          style={{ left: `${x(index)}%`, top: `${point.value === null ? 96 : y(point.value)}%` }}
          aria-pressed={point.id === active.id}
          aria-label={`${point.title} · ${metricValue(point.value)}`}
          onClick={() => setSelected(point.id)}
        />
      ))}
    </div>
    <div className="goal-evidence-selection" aria-live="polite">
      <strong>{metricValue(active.value)}</strong>
      <span>{active.title}</span>
      {active.rejected && <span className="goal-evidence-caption">{t(active.restored ? 'loopx.goalEvidence.restored' : series.variant === 'ratchet' ? 'loopx.goalEvidence.rejected' : 'loopx.goalEvidence.refuted')}</span>}
      {active.forkProposed && <span className="goal-evidence-caption">{t('loopx.goalEvidence.forkProposed')}</span>}
      <EvidenceLink reference={active.reference} />
      {active.tree && <code title={active.tree}>{active.tree.slice(0, 12)}</code>}
      {active.retained && active.retained.tree !== active.tree && <>
        <span className="goal-evidence-caption">{t('loopx.goalEvidence.retained')} · {active.retained.title}</span>
        {active.retained.reference !== active.reference && <EvidenceLink reference={active.retained.reference} />}
      </>}
    </div>
  </>;
}

export function GoalEvidenceCard({ token, goalId, refreshKey, onReadSettled }: {
  token?: string;
  goalId: string;
  refreshKey: number;
  onReadSettled?: () => void;
}) {
  const [page, setPage] = useState<Awaited<ReturnType<typeof fetchRecentGoalEvidence>>>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [selectedSeries, setSelectedSeries] = useState<string | null>(null);
  const titleId = useId();

  useEffect(() => {
    const controller = new AbortController();
    setError(false);
    void fetchRecentGoalEvidence(token, goalId, controller.signal).then(
      result => {
        if (controller.signal.aborted) return;
        setPage(result);
        onReadSettled?.();
      },
      () => {
        if (!controller.signal.aborted) {
          setPage(null);
          setError(true);
          onReadSettled?.();
        }
      },
    );
    return () => controller.abort();
  }, [token, goalId, refreshKey, retry, onReadSettled]);

  if (error) return <section className="goal-evidence-card">
    <span role="status">{t('loopx.goalEvidence.unavailable')}</span>
    <button type="button" className="ghost" onClick={() => setRetry(value => value + 1)}>{t('common.retry')}</button>
  </section>;
  if (!page) return null;
  const { series: observations, milestones, partial } = projectGoalEvidence(page.items);
  const series = [...page.ratchets, ...observations];
  const active = series.find(item => item.key === selectedSeries) ?? series[0];
  if (!active && milestones.length === 0 && !page.partial && !page.latestFold && !page.fork) return null;

  return <section className="goal-evidence-card" aria-labelledby={titleId}>
    <div className="goal-evidence-header">
      <h3 id={titleId}>{active ? t('loopx.goalEvidence.metrics') : t('loopx.goalEvidence.milestones')}</h3>
      {active && (series.length === 1 ? <strong>{active.profile.metric}</strong>
        : <SeriesPicker active={active} series={series} onSelect={setSelectedSeries} />)}
    </div>
    {active ? <MetricPlot key={active.key} series={active} /> : milestones.length ? (
      <ul className="goal-evidence-milestones">
        {milestones.map(item => (
          <li key={item.event_id}>
            <strong>{item.title}</strong>
            <time dateTime={item.recorded_at}>{formatDateTime(item.recorded_at)}</time>
            {item.evidence_refs.map(reference => <EvidenceLink key={reference} reference={reference} />)}
          </li>
        ))}
      </ul>
    ) : null}
    {(page.latestFold || page.fork) && <div className="goal-evidence-receipts">
      {[page.latestFold, page.fork].map(evidence => evidence &&
        <OperationReceipt key={evidence.kind + evidence.receiptSha256} token={token} goalId={goalId} evidence={evidence} />)}
    </div>}
    {(page.partial || partial || active?.partial) && <span className="goal-evidence-caption">{t('loopx.goalEvidence.recent')}</span>}
  </section>;
}
