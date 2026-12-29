import { useEffect, useId, useRef, useState } from 'react';
import { safeSourceUrl } from '../desk';
import { formatDateTime, localeTag, t } from '../i18n';
import {
  fetchRecentGoalEvidence, projectGoalEvidence,
  type MetricSeries,
} from '../loopx/goal-evidence';
import { IconChevron } from './icons';
import { Popover } from './Popover';

const RAW_HASH_REF_RE = /^(?:sha(?:256|512|1):)?[0-9a-f]{16,}$/i;

function isRawTechnicalRef(reference: string): boolean {
  const trimmed = reference.trim();
  if (!trimmed || safeSourceUrl(trimmed)) return false;
  return RAW_HASH_REF_RE.test(trimmed) || (!/\s/.test(trimmed) && trimmed.length >= 28);
}

function EvidenceLink({ reference }: { reference: string }) {
  const url = safeSourceUrl(reference);
  return url
    ? <a href={url} target="_blank" rel="noreferrer">{t('loopx.goalEvidence.openEvidence')}</a>
    : <code>{reference}</code>;
}

function TechnicalRefDisclosure({ refs }: { refs: Array<{ label?: string; value: string }> }) {
  if (refs.length === 0) return null;
  return <details className="goal-evidence-details">
    <summary>{t('loopx.goalEvidence.technicalRef')}</summary>
    <div className="goal-evidence-details-body">
      {refs.map((item, idx) => (
        <span key={`${item.label ?? 'ref'}-${idx}`} className="goal-evidence-detail-item">
          {item.label ? <span className="goal-evidence-caption">{item.label}</span> : null}
          <code title={item.value}>{item.value}</code>
        </span>
      ))}
    </div>
  </details>;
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

  const singlePoint = points.length <= 1;
  const technicalRefs: Array<{ label?: string; value: string }> = [];
  const activeRefFolded = Boolean(active.reference && isRawTechnicalRef(active.reference));
  if (activeRefFolded) technicalRefs.push({ value: active.reference });
  if (active.tree) technicalRefs.push({ value: active.tree });
  const retainedDifferentRef = Boolean(
    active.retained && active.retained.tree !== active.tree && active.retained.reference !== active.reference,
  );
  const retainedRefFolded = Boolean(retainedDifferentRef && active.retained && isRawTechnicalRef(active.retained.reference));
  if (retainedRefFolded && active.retained) {
    technicalRefs.push({ label: t('loopx.goalEvidence.retained'), value: active.retained.reference });
  }

  return <>
    {!singlePoint && <>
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
    </>}
    <div
      className={singlePoint ? 'goal-evidence-selection goal-evidence-single' : 'goal-evidence-selection'}
      data-single-point={singlePoint ? 'true' : undefined}
      aria-live="polite"
    >
      <strong className="goal-evidence-value">{metricValue(active.value)}</strong>
      <span>{active.title}</span>
      {singlePoint && <span className="goal-evidence-caption">{t('loopx.goalEvidence.singlePoint')}</span>}
      {singlePoint && active.best !== null && active.best !== active.value && (
        <span className="goal-evidence-caption">
          {t(series.variant === 'ratchet' ? 'loopx.goalEvidence.retained' : 'loopx.goalEvidence.bestVerified')} · {metricValue(active.best)}
        </span>
      )}
      {active.rejected && <span className="goal-evidence-caption">{t(active.restored ? 'loopx.goalEvidence.restored' : series.variant === 'ratchet' ? 'loopx.goalEvidence.rejected' : 'loopx.goalEvidence.refuted')}</span>}
      {active.forkProposed && <span className="goal-evidence-caption">{t('loopx.goalEvidence.forkProposed')}</span>}
      {active.reference && !activeRefFolded && <EvidenceLink reference={active.reference} />}
      {active.retained && active.retained.tree !== active.tree && <>
        <span className="goal-evidence-caption">{t('loopx.goalEvidence.retained')} · {active.retained.title}</span>
        {retainedDifferentRef && !retainedRefFolded && <EvidenceLink reference={active.retained.reference} />}
      </>}
    </div>
    <TechnicalRefDisclosure refs={technicalRefs} />
  </>;
}

export function GoalEvidenceCard({ token, goalId, refreshKey }: {
  token?: string;
  goalId: string;
  refreshKey: number;
}) {
  type Page = Awaited<ReturnType<typeof fetchRecentGoalEvidence>>;
  const [read, setRead] = useState<{ token?: string; goalId: string; page: Page } | null>(null);
  const page = read?.goalId === goalId && read.token === token ? read.page : null;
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
        setRead({ token, goalId, page: result });
      },
      () => {
        if (!controller.signal.aborted) {
          setRead(null);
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

  const compactSinglePoint = Boolean(active && active.points.length <= 1);
  return <section
    className="goal-evidence-card"
    data-compact={compactSinglePoint ? 'true' : undefined}
    aria-labelledby={titleId}
  >
    <div className="goal-evidence-header">
      <h3 id={titleId}>{active ? t('loopx.goalEvidence.metrics') : t('loopx.goalEvidence.milestones')}</h3>
      {active && (series.length === 1 ? <strong>{active.profile.metric}</strong>
        : <SeriesPicker active={active} series={series} onSelect={setSelectedSeries} />)}
    </div>
    {active ? <MetricPlot key={active.key} series={active} /> : milestones.length ? (
      <ul className="goal-evidence-milestones">
        {milestones.map(item => {
          const inlineRefs = item.evidence_refs.filter(ref => !isRawTechnicalRef(ref));
          const foldedRefs = item.evidence_refs.filter(isRawTechnicalRef).map(value => ({ value }));
          return <li key={item.event_id}>
            <strong>{item.title}</strong>
            <time dateTime={item.recorded_at}>{formatDateTime(item.recorded_at)}</time>
            {inlineRefs.map(reference => <EvidenceLink key={reference} reference={reference} />)}
            <TechnicalRefDisclosure refs={foldedRefs} />
          </li>;
        })}
      </ul>
    ) : null}
    {(page.partial || partial || active?.partial) && <span className="goal-evidence-caption">{t('loopx.goalEvidence.recent')}</span>}
  </section>;
}
