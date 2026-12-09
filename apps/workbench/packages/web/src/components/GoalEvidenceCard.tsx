import { useEffect, useId, useState } from 'react';
import { safeSourceUrl } from '../desk';
import { formatDateTime, formatNumber, t } from '../i18n';
import { fetchRecentGoalEvidence, projectGoalEvidence, type MetricSeries } from '../loopx/goal-evidence';

function metricValue(value: number | null, unit: string) {
  if (value === null) return t('loopx.goalEvidence.unmeasured');
  return `${formatNumber(value, { maximumSignificantDigits: 6 })} ${unit}`;
}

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

function MetricPlot({ series }: { series: MetricSeries }) {
  const [selected, setSelected] = useState<string | null>(null);
  const { profile, points } = series;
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
    return [prior == null ? `M${x(index)} ${y(point.best)}` : `H${x(index)} V${y(point.best)}`];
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
          aria-label={`${point.title} · ${metricValue(point.value, profile.unit)}`}
          onClick={() => setSelected(point.id)}
        />
      ))}
    </div>
    <div className="goal-evidence-selection" aria-live="polite">
      <strong>{metricValue(active.value, profile.unit)}</strong>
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

export function GoalEvidenceCard({ token, goalId, refreshKey }: { token?: string; goalId: string; refreshKey: number }) {
  const [page, setPage] = useState<Awaited<ReturnType<typeof fetchRecentGoalEvidence>>>(null);
  const [error, setError] = useState(false);
  const [retry, setRetry] = useState(0);
  const [selectedSeries, setSelectedSeries] = useState<string | null>(null);
  const titleId = useId();

  useEffect(() => {
    const controller = new AbortController();
    setError(false);
    void fetchRecentGoalEvidence(token, goalId, controller.signal).then(
      result => { if (!controller.signal.aborted) setPage(result); },
      () => {
        if (!controller.signal.aborted) {
          setPage(null);
          setError(true);
        }
      },
    );
    return () => controller.abort();
  }, [token, goalId, refreshKey, retry]);

  if (error) return <section className="goal-evidence-card">
    <span role="status">{t('loopx.goalEvidence.unavailable')}</span>
    <button type="button" className="ghost" onClick={() => setRetry(value => value + 1)}>{t('common.retry')}</button>
  </section>;
  if (!page) return null;
  const { series: observations, milestones, partial } = projectGoalEvidence(page.items);
  const series = [...page.ratchets, ...observations];
  const active = series.find(item => item.key === selectedSeries) ?? series[0];
  if (!active && milestones.length === 0 && !page.partial) return null;

  return <section className="goal-evidence-card" aria-labelledby={titleId}>
    <div className="goal-evidence-header">
      <h3 id={titleId}>{active ? t('loopx.goalEvidence.metrics') : t('loopx.goalEvidence.milestones')}</h3>
      {active && (series.length === 1 ? <strong>{active.profile.metric}</strong> : (
        <select aria-label={t('loopx.goalEvidence.metrics')} value={active.key} onChange={event => setSelectedSeries(event.target.value)}>
          {series.map(item => {
            const label = seriesLabel(item);
            const { comparison_scope, input_revision, evaluation_ref } = item.profile;
            const ambiguous = series.some(other => other.key !== item.key && seriesLabel(other) === label);
            return <option key={item.key} value={item.key}>
              {ambiguous ? [label, comparison_scope, input_revision, evaluation_ref, item.nodeId].join(' · ') : label}
            </option>;
          })}
        </select>
      ))}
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
    {(page.partial || partial || active?.partial) && <span className="goal-evidence-caption">{t('loopx.goalEvidence.recent')}</span>}
  </section>;
}
