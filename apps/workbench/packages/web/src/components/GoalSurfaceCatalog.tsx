/**
 * The components a Goal surface can name, drawn with the Workbench's own tokens.
 *
 * Briefings carry plain text. Live readings resolve validated DataModel pointers at render time.
 *
 * A reading that was never measured stays missing. A metric with no value, or whose source is
 * down, says so: it is never drawn as a zero, and a trend keeps its gaps.
 */
import { useContext, useEffect, useId, useMemo, useRef, useState, type ReactElement, type ReactNode, type RefObject } from 'react';
import type { MilestoneTrack, ComparisonMatrix, InsightDeck } from '../../../daemon/src/a2ui-briefing';
import { goalDisplayTitle, isRedundantGoalSummary } from '../loopx/goal-summary';
import { DiscussItem, GoalArtifact, GoalItemActions } from './GoalItemActions';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { AcceptanceTreeAdaptiveCard, DeliveryChecks, UnifiedVerifyTreeExplorer } from './GoalAcceptance';
import { GoalHorizon } from './GoalHomeArt';
import { formatDate, formatDateTime, formatNumber, t, type MessageKey } from '../i18n';
import {
  asA2UISurface, validateA2UISurface, validateGoalSurfaceDataModel,
  bind, chartTickFormatOptions, classifyWorktreeTask, computeChartScale, formatMetricDelta, historyTailState, isA2UIBinding, isMetricUnavailable, localizeSynthesizedText, measuredSamples, metricTrendTone, resolveBinding, safeSurfaceUrl,
  type A2UIActionBar, type A2UIChecklist, type A2UIComponent, type A2UIDataTable, type A2UIDiffPreview,
  type A2UIEvidenceList, type A2UIGrid, type A2UIHypothesisTree, type A2UIMemoryList, type A2UIMetricCard,
  type A2UISection, type A2UISolutionCompare, type A2UIStack, type A2UIStatusBanner,
  type A2UITrendChart, type A2UIValue, type A2UIVisualBeforeAfter, type AllowedSurfaceActionId,
  type GoalSurfaceChecklistItem, type GoalSurfaceDataModel, type GoalSurfaceDiffLine, type GoalSurfaceEvidence,
  type GoalSurfaceHypothesis, type GoalSurfaceMemoryEntry, type GoalSurfaceSolution, type GoalSurfaceTableRow,
  type MetricDirection, type MetricFreshness, type MetricHistory, type MetricTrendTone, type WorktreeExecutionStatus,
} from '../a2ui/goal-surface';
import {
  IconAlertTriangle, IconArrowRight, IconSideChat, IconCheck, IconCheckCircle, IconChevron, IconExternal, IconFlask, IconInfo, IconPullRequest, IconTarget, IconXCircle,
} from './icons';

/** What a component needs beyond its own fields: the data it binds to, and how it asks for an action. */
export interface SurfaceContext {
  data: GoalSurfaceDataModel;
  detail?: LoopxGoalDetail;
  editorial?: boolean;
  hero?: { id: string; original?: ReactNode };
  core?: ReactNode;
  coreHost?: string;
  /** Opens the Goal's acceptance view from unavailable/empty delivery check recovery controls. */
  onOpenAcceptance?: () => void;
  /** Local preview only. The selected solution still comes from the document. */
  trialId?: string;
  /** False when the hub takes no surface actions: nothing is then drawn as a control. */
  writable: boolean;
  /** An action is running: every control waits for it. */
  busy: boolean;
  /** The action that is running, so its own button can say so. */
  busyAction: AllowedSurfaceActionId | null;
  run: (actionId: AllowedSurfaceActionId, payload?: Record<string, unknown>) => void;
}

type Resolve = <T>(value: A2UIValue<T> | undefined) => T | undefined;
interface NodeProps<C> { component: C; resolve: Resolve; ctx: SurfaceContext }
type Tone = typeof TONES[number];
type Icon = (props: { size?: number }) => ReactElement;

const TONES = ['neutral', 'positive', 'warn', 'danger', 'info'] as const;
const DIRECTIONS: readonly MetricDirection[] = ['higher_is_better', 'lower_is_better'];
const FRESHNESS: readonly MetricFreshness[] = ['fresh', 'stale', 'unavailable'];
const CHART_HEIGHT = 176;
const CHART_BOX = { left: 50, right: 16, top: 16, bottom: 28 };
/** How many diff lines show before the rest wait behind "show all". */
const DIFF_ROWS = 14;
/** How many evidence items show before the rest fold behind an in-place disclosure. */
const EVIDENCE_PREVIEW = 4;

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const text = (value: unknown): string | null => (typeof value === 'string' && value.trim() ? value : null);
const numeric = (value: unknown): number | null => (typeof value === 'number' && Number.isFinite(value) ? value : null);
const records = <T,>(value: unknown): T[] => (Array.isArray(value) ? value.filter(isRecord) as T[] : []);
const strings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []);
/** A series with anything but a finite number replaced by a gap. */
const series = (value: unknown): MetricHistory => (Array.isArray(value) ? value.map(sample => numeric(sample)) : []);
const oneOf = <T extends string>(value: unknown, allowed: readonly T[]): T | null => (allowed.includes(value as T) ? value as T : null);
const toneOf = (value: unknown): Tone =>
  value === 'success' ? 'positive' : value === 'warning' ? 'warn' : oneOf(value, TONES) ?? 'neutral';
/** A reading with its unit: "4.16 %". */
const reading = (value: number, unit?: string | null): string => `${formatNumber(value, { maximumFractionDigits: 3 })}${unit ? ` ${unit}` : ''}`;
/** A date and time in the words of the interface, or null for anything that is not one. */
const moment = (value: unknown): string | null => {
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(at) ? formatDateTime(at) : null;
};
const day = (value: unknown): string | null => {
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(at) ? formatDate(at) : null;
};
/** The parts of a line that exist, joined the way the language writes a list. */
const joined = (parts: Array<string | null>): string | null => {
  const present = parts.filter((part): part is string => Boolean(part));
  return present.length ? present.join(' · ') : null;
};

const ACTION_LABELS: Record<AllowedSurfaceActionId, MessageKey> = {
  advance_stage: 'a2ui.action.advance_stage',
  run_probe: 'a2ui.action.run_probe',
  select_solution: 'a2ui.action.select_solution',
  dismiss_cycle: 'a2ui.action.dismiss_cycle',
  start_build: 'a2ui.action.start_build',
  toggle_checklist: 'a2ui.action.toggle_checklist',
  refresh_reflect: 'a2ui.action.refresh_reflect',
  pause_loop: 'a2ui.action.pause_loop',
  resume_loop: 'a2ui.action.resume_loop',
  reset_surface: 'a2ui.action.reset_surface',
  regenerate_surface: 'a2ui.action.regenerate_surface',
};

/** The width of an element as laid out, so a chart can be drawn in real pixels. Zero before the first measure. */
function useElementWidth<T extends HTMLElement>(): [RefObject<T>, number] {
  const ref = useRef<T>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => setWidth(element.getBoundingClientRect().width);
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width];
}

function Chip({ tone = 'neutral', icon, children }: { tone?: Tone; icon?: ReactNode; children: ReactNode }) {
  return <span className="gs-chip" data-tone={tone}>{icon}{children}</span>;
}

/** A region with nothing in it says so, instead of drawing a heading over blank space. */
function Empty({ children }: { children: ReactNode }) {
  return <p className="gs-empty"><IconInfo size={14} /><span>{children}</span></p>;
}

function Stack({ children }: { children?: ReactNode }) {
  return <div className="gs-stack">{children}</div>;
}

function Grid({ columns, children }: { columns?: number; children?: ReactNode }) {
  return <div className="gs-grid" data-columns={columns === 3 ? 3 : columns === 1 ? 1 : 2}>{children}</div>;
}

function Section({ component, resolve, children }: NodeProps<A2UISection> & { children?: ReactNode }) {
  const declaredOpen = resolve(component.open) === true;
  const [open, setOpen] = useState(declaredOpen);
  useEffect(() => setOpen(declaredOpen), [declaredOpen]);
  const title = localizeSynthesizedText(text(resolve(component.title)));
  // A section with no words for its heading has nothing to toggle: it only groups.
  if (!title) return <section className="gs-section gs-section-group">{children}</section>;
  return <section className="gs-section">
    <button type="button" className="gs-section-toggle" aria-expanded={open} onClick={() => setOpen(value => !value)}>
      <IconChevron size={12} open={open} /><span>{title}</span>
    </button>
    {open && <div className="gs-section-body">{children}</div>}
  </section>;
}

const BANNER_ICONS: Partial<Record<Tone, Icon>> = { positive: IconCheckCircle, warn: IconAlertTriangle, danger: IconXCircle, info: IconInfo };

function StatusBanner({ component, resolve, ctx }: NodeProps<A2UIStatusBanner>) {
  const [source, setSource] = useState(false);
  const shade = toneOf(resolve(component.tone));
  const Mark = BANNER_ICONS[shade];
  const title = localizeSynthesizedText(text(resolve(component.title)));
  const subtitle = localizeSynthesizedText(text(resolve(component.subtitle)));
  const owned = isA2UIBinding(component.title) && ['/goal/status', '/goal/title'].includes(component.title.$bind);
  const next = isA2UIBinding(component.subtitle) && component.subtitle.$bind === '/goal/recommendedAction';
  if (ctx.hero?.id === component.id) {
    const { goal, latestProgress } = ctx.data;
    const badge = goal.status;
    const heading = !title || title === goal.status ? goal.title : title;
    return <header className="gs-hero" data-tint={shade === 'warn' || shade === 'danger' ? 'decision' : 'work'}>
      <GoalHorizon />
      <div className="gs-between">
        {badge && <Chip tone={shade} icon={Mark && <Mark size={13} />}>{goalDisplayTitle(badge)}</Chip>}
        {ctx.hero.original && <button type="button" aria-expanded={source} onClick={() => setSource(!source)}>
          <IconTarget size={15} />{t('loopx.home.read')}<IconChevron size={14} open={source} />
        </button>}
      </div>
      <h1>{goalDisplayTitle(heading)}</h1>
      {subtitle && subtitle !== goal.status && subtitle !== heading && <p>{goalDisplayTitle(subtitle)}</p>}
      {owned && latestProgress && latestProgress !== subtitle && latestProgress !== heading && <p className="gs-latest">{latestProgress}</p>}
      {next && subtitle && <DiscussItem next={subtitle} />}
      {source && <div className="gs-original">{ctx.hero.original}</div>}
    </header>;
  }
  if (ctx.editorial && component.type === 'StatusBanner' && owned && (!subtitle || next)) return null;
  return <div className="gs-banner" data-tone={shade} role="status">
    {Mark && <span className="gs-banner-mark"><Mark size={16} /></span>}
    <div className="gs-banner-text">
      <p className="gs-banner-title">{title && goalDisplayTitle(title)}</p>
      {subtitle && <p className="gs-banner-sub">{goalDisplayTitle(subtitle)}</p>}
      {!ctx.editorial && component.type === 'StatusBanner' && subtitle && next && <DiscussItem next={subtitle} />}
    </div>
  </div>;
}

const milestoneState = {
  done: 'loopx.tasks.state.done', active: 'loopx.running', blocked: 'loopx.tasks.state.blocked', pending: 'loopx.tasks.state.open',
} as const;

function Briefing({ component, resolve }: { component: MilestoneTrack | ComparisonMatrix | InsightDeck; resolve: Resolve }) {
  const actions = useContext(GoalItemActions);
  const title = text(resolve(component.title));
  const subtitle = 'subtitle' in component && component.subtitle;
  return <section className="gs-card gs-brief">
    <div className="gs-card-head">
      <h3 className="gs-title">{title}</h3>
      <span className="gs-attribution">{t('a2ui.brief.summary')}</span>
    </div>
    {subtitle && <p className="gs-row-detail">{subtitle}</p>}
    {component.type === 'MilestoneTrack' && <ol className="gs-track">
      {component.items.map((item, i) => {
        const state = t(milestoneState[item.status]);
        const quote = [item.title, item.ref].filter(Boolean).join(' · ');
        return <li key={i} data-status={item.status}>
          <span className="gs-node" title={state}>
            {item.status === 'done' ? <IconCheck size={13} /> : item.status === 'blocked' && <IconAlertTriangle size={16} />}
            <span className="sr-only">{state}</span>
          </span>
          <div>
            <div className="gs-track-title">
              <strong>{item.title}</strong>
              {item.badge && <Chip>{item.badge}</Chip>}
              {item.ref && <span className="gs-count">{item.ref}</span>}
            </div>
            {item.summary && <p className="gs-row-detail">{item.summary}</p>}
          </div>
          {actions && <button type="button" className="gs-track-discuss" title={t('loopx.tasks.discuss')}
            aria-label={t('a2ui.brief.discuss', item.title)} onClick={() => actions.discuss(t('loopx.tasks.about', quote, state))}>
            <IconSideChat size={16} />
          </button>}
        </li>;
      })}
    </ol>}
    {component.type === 'ComparisonMatrix' && <Matrix matrix={component} />}
    {component.type === 'InsightDeck' && component.items.map(({ kind, title, detail, actionPrompt, actionLabel }, i) => {
      const Mark = kind === 'conclusion' ? IconCheckCircle : kind === 'decision' ? IconTarget : IconAlertTriangle;
      return <article className="gs-insight" key={i} data-kind={kind}>
        <Mark size={17} />
        <div>
          <strong><span className="sr-only">{t(`a2ui.brief.${kind}`)} </span>{title}</strong>
          {detail && <p className="gs-row-detail">{detail}</p>}
          {actionPrompt && actions && <button type="button" onClick={() => actions.discuss(actionPrompt)}>
            {actionLabel ?? t('loopx.tasks.discuss')}<IconArrowRight size={14} />
          </button>}
        </div>
      </article>;
    })}
  </section>;
}

function Matrix({ matrix: { columns, rows, title } }: { matrix: ComparisonMatrix }) {
  const headers = rows[0].cells.length === columns.length ? ['', ...columns] : columns;
  return <table className="gs-table gs-matrix" aria-label={title}>
    <thead><tr>{headers.map((header, i) => <th scope="col" key={i}>{header}</th>)}</tr></thead>
    <tbody>{rows.map(({ label, cells, highlight, badge }, i) => {
      const pill = badge ?? (highlight && label);
      return <tr key={i}>
        <th scope="row">
          {(!highlight || badge) && label}
          {pill && <Chip tone={highlight === 'warning' ? 'warn' : highlight}>{pill}</Chip>}
        </th>
        {cells.map((cell, j) => <td key={j} data-column={headers[j + 1]}>{cell}</td>)}
      </tr>;
    })}</tbody>
  </table>;
}

/** A line without axes: the shape of a series, gaps included. Monochrome unless semantically toned. */
export function Sparkline({ points, tone = 'neutral' }: { points: MetricHistory; tone?: MetricTrendTone }) {
  const samples = measuredSamples(points);
  if (samples.length < 2) return null;
  const width = 96, height = 28, inset = 3;
  const low = samples.reduce((least, sample) => Math.min(least, sample.value), Infinity);
  const high = samples.reduce((most, sample) => Math.max(most, sample.value), -Infinity);
  const x = (index: number) => inset + (index / (points.length - 1)) * (width - inset * 2);
  const y = (value: number) => inset + (1 - (value - low) / (high - low || 1)) * (height - inset * 2);
  // Each run of consecutive samples is one line; a sample that was never taken ends it.
  let line = '';
  let previous: number | null = null;
  for (const sample of samples) {
    line += `${previous !== null && sample.index === previous + 1 ? ' L' : line ? ' M' : 'M'}${x(sample.index).toFixed(1)} ${y(sample.value).toFixed(1)}`;
    previous = sample.index;
  }
  return <svg className="gs-spark" data-tone={tone} width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
    <path d={line} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
  </svg>;
}

function MetricCard({ component, resolve, ctx }: NodeProps<A2UIMetricCard>) {
  const label = text(resolve(component.label));
  const raw = resolve(component.value);
  const source = isA2UIBinding(component.value) ? component.value.$bind.match(/^(.*)\/[^/]+$/)?.[1] : undefined;
  const owned = source !== undefined ? oneOf(resolveBinding(bind(`${source}/freshness`), ctx.data), FRESHNESS) : null;
  // A layout cannot upgrade an unavailable owner to a healthy reading.
  const declared = owned === 'unavailable' ? owned : oneOf(resolve(component.freshness), FRESHNESS) ?? owned;
  // No value, or a source that is down, is a missing reading: not a zero, and not the last number either.
  const unavailable = isMetricUnavailable(raw, declared);
  const value = unavailable ? null : numeric(raw);
  const state: MetricFreshness = unavailable ? 'unavailable' : declared === 'stale' ? 'stale' : 'fresh';
  const unit = text(resolve(component.unit));
  const target = numeric(resolve(component.target));
  const direction = oneOf(resolve(component.direction), DIRECTIONS);
  const delta = text(resolve(component.delta));
  const spark = series(resolve(component.sparkline));
  const samples = measuredSamples(spark);
  const last = samples.at(-1)?.value ?? null;
  // A rolling history is not a baseline. Only the qualified watch supplies one.
  const watch = source === '/metric' ? ctx.data.metric?.watch : null;
  const ownsWatch = Boolean(watch && watch.cycleId === ctx.data.loop?.cycleId && watch.afterValue === value
    && watch.freshness === 'fresh' && state === 'fresh');
  const baseline = ownsWatch ? watch!.beforeValue : null;
  const change = value !== null && baseline != null && baseline !== 0
    ? (value - baseline) / Math.abs(baseline) : null;
  const formattedDelta = change ? null : formatMetricDelta(value, unit, delta, direction);
  const improved = state === 'fresh'
    ? (change && direction
      ? (direction === 'lower_is_better' ? change < 0 : change > 0)
      : formattedDelta?.improved ?? null)
    : null;
  const difference = change
    ? (change < 0 ? '↓ ' : '↑ ') + formatNumber(Math.abs(change), { style: 'percent', maximumFractionDigits: 1 })
    : formattedDelta?.text ?? null;
  const sparkBind = isA2UIBinding(component.sparkline) ? component.sparkline.$bind : undefined;
  const sparkFreshness: MetricFreshness = historyTailState(spark, value) === 'unavailable' ? 'unavailable' : state;
  const trendTone = metricTrendTone({
    points: spark,
    direction,
    target,
    freshness: sparkFreshness,
    watchVerdict: ownsWatch && sparkBind === '/metric/watchHistory' ? watch?.verdict : null,
  });
  const observedAt = moment(resolve(component.observedAt));
  const note = text(resolve(component.note));
  // A target says nothing on its own: whether a reading meets it depends on which way is better.
  const met = value !== null && target !== null && direction !== null
    ? (direction === 'higher_is_better' ? value >= target : value <= target)
    : null;
  const StateIcon = state === 'unavailable' ? IconXCircle : IconAlertTriangle;
  return <div className="gs-card gs-metric" data-state={state}>
    <div className="gs-card-head">
      <h3 className="gs-title">{label}</h3>
      {state !== 'fresh' && <Chip tone={state === 'unavailable' ? 'danger' : 'warn'} icon={<StateIcon size={12} />}>
        {t(state === 'unavailable' ? 'a2ui.metric.unavailable' : 'a2ui.metric.stale')}
      </Chip>}
    </div>
    {value !== null
      ? <p className="gs-metric-value"><span className="gs-metric-num">{reading(value)}</span>{unit && <span className="gs-metric-unit">{unit}</span>}
        {difference && <span className="gs-metric-delta" data-improved={improved ?? undefined}>{difference}</span>}
      </p>
      // No reading is a dash, never a zero; what the data says about it is kept under the dash.
      : <p className="gs-metric-value gs-metric-none" aria-label={t('a2ui.metric.noReading')}>—</p>}
    {(target !== null || baseline != null) && <p className="gs-metric-target">
      {baseline != null && <span>{t('loopx.accept.tree.baseline')} {reading(baseline, unit)}</span>}
      {target !== null && t('a2ui.metric.target', reading(target, unit))}
      {met !== null && <span className="gs-verdict" data-tone={met ? 'positive' : 'warn'}>
        {met ? <IconCheckCircle size={13} /> : <IconAlertTriangle size={13} />}
        {t(met ? 'a2ui.metric.targetMet' : 'a2ui.metric.targetMissed')}
      </span>}
    </p>}
    {/* What was measured before the outage is kept, and named as such. */}
    {note && <p className="gs-note">{note}</p>}
    <div className="gs-metric-foot">
      {unavailable
        ? <span className="gs-metric-last">{t('a2ui.metric.lastReading')}{last !== null ? ` ${reading(last, unit)}` : `: ${t('a2ui.metric.noReading')}`}</span>
        : <Sparkline points={spark} tone={trendTone} />}
      {observedAt && <span className="gs-meta">{t('a2ui.metric.observedAt', observedAt)}</span>}
    </div>
  </div>;
}

function TrendChart({ component, resolve, ctx }: NodeProps<A2UITrendChart>) {
  const title = localizeSynthesizedText(text(resolve(component.title))) ?? '';
  const points = series(resolve(component.points));
  const unit = text(resolve(component.unit));
  const target = numeric(resolve(component.target));
  const direction = oneOf(resolve(component.direction), DIRECTIONS);
  // A layout cannot upgrade an unavailable owner; literal series have no metric owner.
  const pointsBind = isA2UIBinding(component.points) ? component.points.$bind : undefined;
  const source = pointsBind?.match(/^(.*)\/[^/]+$/)?.[1];
  const owned = source !== undefined ? oneOf(resolveBinding(bind(`${source}/freshness`), ctx.data), FRESHNESS) : null;
  const state = owned === 'unavailable' ? owned : oneOf(resolve(component.freshness), FRESHNESS) ?? owned ?? historyTailState(points, null);
  const note = text(resolve(component.note));
  // Only a series explicitly bound to the reflection window (/metric/watchHistory) represents
  // the reflection verdict; /metric/history is live current history and must follow its own points.
  const watch = pointsBind === '/metric/watchHistory' ? ctx.data.metric?.watch : null;
  const matchesWatchCycle = Boolean(watch && watch.cycleId === ctx.data.loop?.cycleId);
  const effectiveFreshness: MetricFreshness = state !== 'fresh'
    ? state
    : historyTailState(points, null) === 'unavailable'
      ? 'unavailable'
      : matchesWatchCycle && watch!.freshness !== 'fresh'
        ? watch!.freshness
        : 'fresh';
  const tone = metricTrendTone({
    points,
    direction,
    target,
    freshness: effectiveFreshness,
    watchVerdict: matchesWatchCycle ? watch?.verdict : null,
  });
  const samples = measuredSamples(points);
  const last = samples.at(-1);
  const [frame, measured] = useElementWidth<HTMLDivElement>();
  const [cursor, setCursor] = useState<number | null>(null);
  const keyboardHint = useId();
  if (!last || samples.length < 2) return <section className="gs-card gs-chart-card">
    <h3 className="gs-title">{title}</h3>
    <Empty>{t('a2ui.trend.empty')}</Empty>
  </section>;

  const width = Math.max(260, Math.round(measured) || 640);
  const innerWidth = width - CHART_BOX.left - CHART_BOX.right;
  const innerHeight = CHART_HEIGHT - CHART_BOX.top - CHART_BOX.bottom;
  const bounds = target === null ? samples.map(sample => sample.value) : [...samples.map(sample => sample.value), target];
  const scale = computeChartScale(bounds);
  const { floor, ceiling } = scale;
  const x = (index: number) => CHART_BOX.left + (points.length > 1 ? (index / (points.length - 1)) * innerWidth : innerWidth / 2);
  const y = (value: number) => CHART_BOX.top + (1 - (value - floor) / (ceiling - floor || 1)) * innerHeight;
  // Each run of consecutive measured samples is one line. A sample that was never taken ends it.
  let line = '', area = '';
  const bottom = CHART_HEIGHT - CHART_BOX.bottom;
  for (const { index, value } of samples) {
    const px = x(index).toFixed(1), py = y(value).toFixed(1);
    const start = points[index - 1] == null;
    line += (start ? 'M' : 'L') + px + ' ' + py;
    area += (start ? 'M' + px + ' ' + bottom : '') + 'L' + px + ' ' + py;
    if (points[index + 1] == null) area += 'V' + bottom + 'Z';
  }
  const ticks = scale.ticks.map((value, index) => ({
    value,
    top: y(value),
    label: formatNumber(value, chartTickFormatOptions(scale, value))
      + (index === 0 && unit ? ` ${unit}` : ''),
  }));
  // An outage leaves samples missing, at the end or in the middle, or the whole series stale: the chart says so.
  const outage = state !== 'fresh' || points.length !== samples.length;
  const cursorValue = cursor === null ? null : numeric(points[cursor]);
  const cursorX = cursor === null ? 0 : x(cursor);
  const place = (clientX: number, element: Element) => {
    const position = (clientX - element.getBoundingClientRect().left - CHART_BOX.left) / innerWidth;
    return Math.max(0, Math.min(points.length - 1, Math.round(position * (points.length - 1))));
  };
  const step = (by: number) => setCursor(current => Math.max(0, Math.min(points.length - 1, (current ?? last.index) + by)));
  const targetY = target !== null ? y(target) : null;
  const targetLabelY = targetY === null ? 0 : targetY < CHART_BOX.top + 16 ? targetY + 14 : Math.min(targetY - 6, bottom - 6);

  return <section className="gs-card gs-chart-card">
    <h3 className="gs-title">{title}</h3>
    <div ref={frame} className="gs-chart" tabIndex={0} role="group"
      aria-label={t('a2ui.trend.summary', title, samples.length, reading(last.value, unit))}
      aria-describedby={keyboardHint}
      onPointerMove={event => setCursor(place(event.clientX, event.currentTarget))}
      onPointerLeave={() => setCursor(null)}
      onFocus={() => setCursor(current => current ?? last.index)}
      onBlur={() => setCursor(null)}
      onKeyDown={event => {
        if (event.key === 'ArrowLeft') { event.preventDefault(); step(-1); }
        else if (event.key === 'ArrowRight') { event.preventDefault(); step(1); }
        else if (event.key === 'Home') { event.preventDefault(); setCursor(0); }
        else if (event.key === 'End') { event.preventDefault(); setCursor(points.length - 1); }
      }}>
      <svg className="gs-chart-svg" data-tone={tone} width={width} height={CHART_HEIGHT} viewBox={`0 0 ${width} ${CHART_HEIGHT}`} aria-hidden="true">
        {ticks.map(tick => <g key={tick.value}>
          <line className="gs-chart-grid" x1={CHART_BOX.left} x2={width - CHART_BOX.right} y1={tick.top} y2={tick.top} />
          <text className="gs-chart-tick" x={CHART_BOX.left - 8} y={tick.top} dy="0.35em" textAnchor="end">{tick.label}</text>
        </g>)}
        {target !== null && targetY !== null && <g>
          <line className="gs-chart-target" x1={CHART_BOX.left} x2={width - CHART_BOX.right} y1={targetY} y2={targetY} />
          <text className="gs-chart-target-label" x={width - CHART_BOX.right - 2} y={targetLabelY} textAnchor="end">{t('a2ui.metric.target', reading(target, unit))}</text>
        </g>}
        <defs><linearGradient id={keyboardHint + '-fill'} x2="0" y2="1">
          <stop stopColor="currentColor" stopOpacity=".14" />
          <stop offset="1" stopColor="currentColor" stopOpacity=".01" />
        </linearGradient></defs>
        <path className="gs-chart-area" d={area} fill={'url(#' + keyboardHint + '-fill)'} />
        <path className="gs-chart-line" d={line} />
        {points.length <= 16 && samples.slice(0, -1).map(sample =>
          <circle key={sample.index} className="gs-chart-sample" cx={x(sample.index)} cy={y(sample.value)} r={3.5} />)}
        {cursor !== null && <line className="gs-chart-cursor" x1={cursorX} x2={cursorX} y1={CHART_BOX.top} y2={CHART_HEIGHT - CHART_BOX.bottom} />}
        {cursor !== null && cursorValue !== null && <circle className="gs-chart-dot" cx={cursorX} cy={y(cursorValue)} r={4.5} />}
        <circle className="gs-chart-dot" cx={x(last.index)} cy={y(last.value)} r={4.5} />
        {points.length <= 10 && points.slice(1, -1).map((_, i) =>
          <text key={i} className="gs-chart-tick" x={x(i + 1)} y={CHART_HEIGHT - 8} textAnchor="middle">{i + 2}</text>)}
        {points.length > 1 && <>
          <text className="gs-chart-tick" x={CHART_BOX.left} y={CHART_HEIGHT - 8} textAnchor="middle">1</text>
          <text className="gs-chart-tick" x={width - CHART_BOX.right} y={CHART_HEIGHT - 8} textAnchor="middle">{formatNumber(points.length)}</text>
        </>}
      </svg>
      {cursor !== null && <div className="gs-chart-tip" data-align={cursorX < 96 ? 'start' : cursorX > width - 96 ? 'end' : 'middle'} style={{ left: cursorX }} aria-hidden="true">
        <span className="gs-tip-index">{t('a2ui.trend.sample', cursor + 1, points.length)}</span>
        <span className="gs-tip-value">{cursorValue === null ? t('a2ui.metric.noReading') : reading(cursorValue, unit)}</span>
      </div>}
    </div>
    <p id={keyboardHint} className="sr-only">{t('a2ui.trend.keyboard')}</p>
    {outage && <p className="gs-chart-note" data-tone={state === 'fresh' ? 'warn' : 'danger'}>
      <IconAlertTriangle size={14} />
      <span>{t('a2ui.trend.outage')}{note ? ` ${note}` : ''}</span>
    </p>}
    <table className="sr-only">
      <caption>{t('a2ui.trend.tableCaption', title)}</caption>
      <thead><tr><th scope="col">{t('a2ui.trend.sampleHead')}</th><th scope="col">{t('a2ui.trend.valueHead')}</th></tr></thead>
      <tbody>{samples.map(sample => <tr key={sample.index}>
        <td>{t('a2ui.trend.sample', sample.index + 1, points.length)}</td>
        <td>{reading(sample.value, unit)}</td>
      </tr>)}</tbody>
    </table>
  </section>;
}

const SEVERITY_TONE: Record<'high' | 'medium' | 'low', Tone> = { high: 'danger', medium: 'warn', low: 'neutral' };

function EvidenceList({ component, resolve }: NodeProps<A2UIEvidenceList>) {
  const title = localizeSynthesizedText(text(resolve(component.title))) ?? t('a2ui.evidence.title');
  const items = records<GoalSurfaceEvidence>(resolve(component.items));
  const [expanded, setExpanded] = useState(false);
  const overflow = items.length > EVIDENCE_PREVIEW;
  const shown = overflow && !expanded ? items.slice(0, EVIDENCE_PREVIEW) : items;
  return <section className="gs-card">
    <div className="gs-card-head"><h3 className="gs-title">{title}</h3><span className="gs-count">{t('a2ui.evidence.count', items.length)}</span></div>
    {items.length ? <>
      <ul className="gs-evidence">{shown.map((item, index) => {
        const severity = oneOf(item.severity, ['high', 'medium', 'low'] as const) ?? 'low';
        const url = safeSurfaceUrl(item.url);
        const source = joined([text(item.source), moment(item.observedAt) ? t('a2ui.metric.observedAt', moment(item.observedAt) as string) : null]);
        return <li key={text(item.id) ?? index}>
          <div className="gs-row-head">
            <Chip tone={SEVERITY_TONE[severity]}>{t(`a2ui.severity.${severity}`)}</Chip>
            <p className="gs-row-title">{item.title}</p>
            <DiscussItem next={item.title} />
          </div>
          {item.detail && <p className="gs-row-detail">{item.detail}</p>}
          {source && <p className="gs-meta">{source}</p>}
          {url && <a className="gs-link" href={url} target="_blank" rel="noopener noreferrer">{t('a2ui.evidence.open')}<IconExternal size={12} /></a>}
        </li>;
      })}</ul>
      {overflow && <button type="button" className="ghost gs-evidence-more" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>
        {expanded ? t('a2ui.evidence.showLess') : t('a2ui.evidence.showMore', items.length - EVIDENCE_PREVIEW)}
      </button>}
    </> : <Empty>{t('a2ui.evidence.empty')}</Empty>}
  </section>;
}

const RISK_TONE: Record<'low' | 'medium' | 'high', Tone> = { low: 'positive', medium: 'warn', high: 'danger' };

function SolutionCompare({ component, resolve, ctx }: NodeProps<A2UISolutionCompare>) {
  const title = localizeSynthesizedText(text(resolve(component.title))) ?? t('a2ui.solution.title');
  const items = records<GoalSurfaceSolution>(resolve(component.items));
  const selectedId = text(resolve(component.selectedId));
  return <section className="gs-card">
    <div className="gs-card-head"><h3 className="gs-title">{title}</h3><span className="gs-count">{t('a2ui.solution.count', items.length)}</span></div>
    {items.length ? <div className="gs-solutions">{items.map((item, index) => {
      const id = text(item.id);
      const risk = oneOf(item.risk, ['low', 'medium', 'high'] as const);
      const selected = id !== null && id === selectedId;
      const tradeoffs = strings(item.tradeoffs);
      const previewUrl = safeSurfaceUrl(item.visualPreviewPath);
      return <article className="gs-solution" key={id ?? index} data-selected={selected || undefined} data-trial={id === ctx.trialId || undefined}>
        <div className="gs-row-head">
          <p className="gs-row-title">{item.title}</p>
          {item.recommended && <Chip tone="positive">{t('a2ui.solution.recommended')}</Chip>}
          {selected && <Chip icon={<IconCheck size={12} />}>{t('a2ui.solution.selected')}</Chip>}
          {risk && <Chip tone={RISK_TONE[risk]}>{t(`a2ui.solution.risk.${risk}`)}</Chip>}
        </div>
        {item.summary && <p className="gs-row-detail">{item.summary}</p>}
        {item.scope && <p className="gs-meta">{item.scope}</p>}
        {previewUrl && !previewUrl.startsWith('/') && (
          <a className="gs-link" href={previewUrl} target="_blank" rel="noopener noreferrer">{t('a2ui.solution.preview')}<IconExternal size={12} /></a>
        )}
        {tradeoffs.length > 0 && <>
          <p className="gs-label">{t('a2ui.solution.tradeoffs')}</p>
          <ul className="gs-tradeoffs">{tradeoffs.map((tradeoff, at) => <li key={at}>{tradeoff}</li>)}</ul>
        </>}
        <div className="gs-solution-foot">
          <DiscussItem next={item.title} />
          {ctx.writable && id !== null && <div className="gs-actions-row">
            {/* One step at a time: a proposal is chosen first, and the build then starts from the chosen one. */}
            {selected
              ? <button type="button" className="primary" disabled={ctx.busy} data-action="start_build" onClick={() => ctx.run('start_build', { solutionId: id })}>
                {t('a2ui.solution.startBuild')}
              </button>
              : <button type="button" className="ghost" disabled={ctx.busy} data-action="select_solution" onClick={() => ctx.run('select_solution', { solutionId: id })}>
                {t('a2ui.solution.choose')}
              </button>}
          </div>}
        </div>
      </article>;
    })}</div> : <Empty>{t('a2ui.solution.empty')}</Empty>}
  </section>;
}

/** One side of a before/after: a frame with a label, its rows and its call to action. */
function VisualPane({ side, title, tag, shade, rows, cta, image }: {
  side: 'before' | 'after'; title: string; tag: string; shade: Tone; rows: string[][]; cta: string; image: string | null;
}) {
  return <article className="gs-visual-pane" data-side={side} data-tone={shade}>
    <header className="gs-row-head"><span className="gs-visual-tag">{tag}</span><p className="gs-row-title">{title}</p></header>
    {image
      ? <img className="gs-visual-image" src={image} alt="" loading="lazy" />
      : <div className="gs-visual-frame">
        {rows.map((cells, index) => <div className="gs-visual-row" key={index}>{cells.map((cell, at) => <span key={at}>{cell}</span>)}</div>)}
        {cta && <span className="gs-visual-cta">{cta}</span>}
      </div>}
  </article>;
}

function VisualBeforeAfter({ component, resolve }: NodeProps<A2UIVisualBeforeAfter>) {
  const title = localizeSynthesizedText(text(resolve(component.title))) ?? t('a2ui.visual.title');
  const data = resolve(component.data);
  if (!isRecord(data)) return <section className="gs-card"><h3 className="gs-title">{title}</h3><Empty>{t('a2ui.visual.empty')}</Empty></section>;
  const rows = (value: unknown): string[][] => (Array.isArray(value) ? value.map(strings) : []);
  // A picture comes from an address, never from a path on this origin that could be a page.
  const image = (value: unknown): string | null => {
    const url = safeSurfaceUrl(value);
    return url && !url.startsWith('/') ? url : null;
  };
  const words = (value: unknown): string => text(value) ?? '';
  return <section className="gs-card">
    <h3 className="gs-title">{title}</h3>
    <div className="gs-visual">
      <VisualPane side="before" title={words(data.beforeTitle)} tag={words(data.beforeTag)} shade={toneOf(data.beforeTone)} rows={rows(data.beforeRows)} cta={words(data.beforeCta)} image={image(data.beforeImageUrl)} />
      <VisualPane side="after" title={words(data.afterTitle)} tag={words(data.afterTag)} shade={toneOf(data.afterTone)} rows={rows(data.afterRows)} cta={words(data.afterCta)} image={image(data.afterImageUrl)} />
    </div>
  </section>;
}

const WORKTREE_STATUS: Record<WorktreeExecutionStatus, { tone: Tone; icon: Icon | null }> = {
  running: { tone: 'info', icon: IconFlask },
  completed: { tone: 'positive', icon: IconCheckCircle },
  failed: { tone: 'danger', icon: IconXCircle },
  awaitingReview: { tone: 'warn', icon: IconAlertTriangle },
  idle: { tone: 'neutral', icon: null },
};

function DiffPreview({ component, resolve, ctx }: NodeProps<A2UIDiffPreview>) {
  const pr = resolve(component.pr);
  const [expanded, setExpanded] = useState(false);
  const worktrees = ctx.data.executionTasks?.items ?? [];
  const hasPr = isRecord(pr);
  if (!hasPr && !worktrees.length) return <section className="gs-card"><Empty>{t('a2ui.pr.empty')}</Empty></section>;

  const lines = hasPr
    ? records<GoalSurfaceDiffLine>(pr.lines)
      .filter(line => (line.t === 'hunk' || line.t === 'add' || line.t === 'del' || line.t === 'ctx') && typeof line.s === 'string')
    : [];
  const url = hasPr ? safeSurfaceUrl(pr.url) : null;
  const branch = hasPr ? text(pr.branch) : null;
  const prWorktree = hasPr ? text(pr.worktree) : null;
  const prAgent = hasPr ? text(pr.agent) : null;
  const rawStats = hasPr ? text(pr.stats) : null;
  const statsMatch = rawStats ? /^(\d+)\s+files\s*·\s*\+(\d+)\s*\/\s*-(\d+)(\s*·\s*local branch)?$/.exec(rawStats) : null;
  const stats = statsMatch
    ? (lines.length === 0 && statsMatch[1] === '0' && statsMatch[2] === '0' && statsMatch[3] === '0'
      ? (statsMatch[4] ? t('a2ui.pr.localBranch') : null)
      : t('a2ui.pr.stats', Number(statsMatch[1]), Number(statsMatch[2]), Number(statsMatch[3])) + (statsMatch[4] ? ` · ${t('a2ui.pr.localBranch')}` : ''))
    : (rawStats && !(lines.length === 0 && rawStats === '0 files · +0 / -0') ? rawStats : null);
  const test = hasPr ? oneOf(pr.testStatus, ['running', 'passed', 'failed', 'untested'] as const) : null;
  const TestIcon = test === 'passed' ? IconCheckCircle : test === 'failed' ? IconXCircle : test === 'running' ? IconFlask : null;
  const testTone: Tone = test === 'passed' ? 'positive' : test === 'failed' ? 'danger' : test === 'running' ? 'info' : 'neutral';
  const number = hasPr ? numeric(pr.number) : null;
  const shown = expanded ? lines : lines.slice(0, DIFF_ROWS);

  const executionTasks = ctx.data.executionTasks;
  const runningCount = executionTasks?.running ?? 0;
  const completedCount = executionTasks?.completed ?? 0;
  const failedCount = executionTasks?.failed ?? 0;
  const totalCount = executionTasks?.total ?? worktrees.length;
  const hasMoreTasks = totalCount > worktrees.length;

  return <section className="gs-card gs-diff">
    {worktrees.length > 0 && <div className="gs-worktrees" data-testid="build-worktrees">
      <div className="gs-card-head">
        <h3 className="gs-title">{t('a2ui.build.worktreesTitle')}</h3>
        <span className="gs-meta" data-testid="build-worktrees-summary">
          {t('a2ui.build.worktreesSummary', runningCount, completedCount, failedCount, totalCount)}
          {hasMoreTasks && ` · ${t('a2ui.build.worktreesWindow', worktrees.length, totalCount)}`}
        </span>
      </div>
      <ul className="gs-worktree-list">{worktrees.map(task => {
        const displayStatus = classifyWorktreeTask(task);
        const StatusIcon = WORKTREE_STATUS[displayStatus].icon;
        const runner = [text(task.agent), text(task.model)].filter(Boolean).join(' · ');
        const slug = text(task.worktree);
        const taskBranch = text(task.branch);
        const note = text(task.errorMessage) ?? text(task.resultSummary);
        return <li key={task.id} className="gs-worktree-row" data-status={displayStatus}>
          <div className="gs-worktree-head">
            <Chip tone={WORKTREE_STATUS[displayStatus].tone} icon={StatusIcon ? <StatusIcon size={12} /> : undefined}>
              {t(`a2ui.build.status.${displayStatus}`)}
            </Chip>
            <p className="gs-row-title">{goalDisplayTitle(task.title)}</p>
          </div>
          <div className="gs-worktree-meta">
            {runner && <span className="gs-meta">{runner}</span>}
            {slug && <code className="gs-worktree-slug">{slug}</code>}
            {taskBranch && <code className="gs-pr-branch">{taskBranch}</code>}
          </div>
          {note && <p className="gs-worktree-note" data-tone={task.errorMessage ? 'danger' : undefined}>{note}</p>}
        </li>;
      })}</ul>
    </div>}
    {hasPr && <div className={worktrees.length ? 'gs-pr-block gs-pr-divided' : 'gs-pr-block'}>
      <div className="gs-card-head">
        <h3 className="gs-title"><IconPullRequest size={15} /><span>{number !== null ? `#${number}` : t('a2ui.pr.localBranch')}</span></h3>
        {branch && <code className="gs-pr-branch">{branch}</code>}
        {prWorktree && <code className="gs-worktree-slug">{prWorktree}</code>}
        {prAgent && <span className="gs-meta">{prAgent}</span>}
        {stats && <span className="gs-meta">{stats}</span>}
        {test && <Chip tone={testTone} icon={TestIcon ? <TestIcon size={12} /> : undefined}>
          {t(`a2ui.pr.testStatus.${test}`)}
        </Chip>}
        {url && <a className="gs-link" href={url} target="_blank" rel="noopener noreferrer">{t('a2ui.pr.open')}<IconExternal size={12} /></a>}
      </div>
      {text(pr.testReport) && <p className="gs-meta">{pr.testReport}</p>}
      {lines.length ? <>
        <ol className="gs-diff-lines">{shown.map((line, index) => {
          const mark = line.t === 'add' ? (line.s.startsWith('+') ? '' : '+')
            : line.t === 'del' ? (line.s.startsWith('-') ? '' : '-')
            : line.t === 'ctx' ? ' ' : '';
          return <li key={index} data-kind={line.t}>{mark && <span className="gs-diff-mark" aria-hidden="true">{mark}</span>}{line.s}</li>;
        })}</ol>
        {lines.length > DIFF_ROWS && !expanded && <button type="button" className="ghost gs-show-all" onClick={() => setExpanded(true)}>
          {t('a2ui.pr.showAll', lines.length)}
        </button>}
      </> : <Empty>{t('a2ui.pr.noDiff')}</Empty>}
    </div>}
  </section>;
}

function Checklist({ component, resolve, ctx, footer }: NodeProps<A2UIChecklist> & { footer?: ReactNode }) {
  const title = localizeSynthesizedText(text(resolve(component.title))) ?? t('a2ui.checklist.title');
  const actions = useContext(GoalItemActions);
  const items = records<GoalSurfaceChecklistItem>(resolve(component.items));
  const tasks = ctx.detail ? [...ctx.detail.userTodos.items, ...ctx.detail.agentTodos.items] : [];
  const goal = goalDisplayTitle(ctx.detail?.title || ctx.data.goal.title);
  if (ctx.editorial && ctx.data.deliveryChecks && (!ctx.data.mountedVerifyTree || ctx.data.executionTasks)
    && isA2UIBinding(component.title) && component.title.$bind === '/goal/todoProgress'
    && items.every(item => tasks.some(row => item.id === row.id || item.id === 'todo-' + row.id))) return <>{footer}</>;
  const heading = ctx.editorial && isA2UIBinding(component.title) && component.title.$bind === '/goal/todoProgress'
    ? t('loopx.tabTasks') : goalDisplayTitle(title);
  return <section className="gs-card gs-tasks">
    <div className="gs-card-head"><h3 className="gs-title">{heading}</h3></div>
    {items.length ? <ul className="gs-checks">{items.map((item, index) => {
      const id = text(item.id);
      const done = item.done === true;
      const raw = item.text ?? '';
      const todo = tasks.find(row => (id === row.id || id === 'todo-' + row.id) && row.text === raw);
      const result = todo?.evidence || todo?.note;
      const localized = !todo ? (localizeSynthesizedText(raw) ?? raw) : raw;
      const label = goalDisplayTitle(localized);
      const compact = !done && items.length === 1 && (isRedundantGoalSummary(goal, label)
        || isRedundantGoalSummary(goalDisplayTitle(ctx.data.goal.title), label));
      const headline = done && result ? goalDisplayTitle(result) : compact ? t('loopx.home.current') : label;
      const editable = ctx.writable && !todo && id !== null;
      return <li className="gs-check" key={id ?? index} data-done={done || undefined}>
        {editable && <input type="checkbox" checked={done} aria-label={t('a2ui.checklist.toggle', label)} disabled={ctx.busy}
          onChange={() => ctx.run('toggle_checklist', { itemId: id, done: !done })} />}
        <details className="gs-check-text">
          <summary>
            {!editable && <span className="gs-check-state">{done ? <IconCheckCircle size={16} /> : <i />}
              {t(done ? 'loopx.tasks.state.done' : 'loopx.tasks.state.open')}</span>}
            <span>{headline}</span>
            <IconChevron open size={15} />
          </summary>
          <div className="gs-check-body">
            {result && result !== headline && <p>{result}</p>}
            {todo?.reviewMaterials?.map((item, i) => <GoalArtifact key={i} item={item} onOpenFile={actions?.openFile} />)}
            {done ? <details><summary>{t('loopx.tasks.original')}</summary>{raw}</details> : raw !== headline && <p>{raw}</p>}
            {text(item.owner) && <span className="gs-owner">{item.owner}</span>}
            <DiscussItem inline task={{ title: label, state: done ? 'done' : 'open',
              role: item.owner === 'human' || item.owner === t('a2ui.synth.you') ? 'user' : 'agent' }} />
          </div>
        </details>
      </li>;
    })}</ul> : <Empty>{t('a2ui.checklist.empty')}</Empty>}
    {footer}
  </section>;
}

function DataTable({ component, resolve }: NodeProps<A2UIDataTable>) {
  const title = localizeSynthesizedText(text(resolve(component.title))) ?? t('a2ui.table.title');
  const table = resolve(component.table);
  const headers = isRecord(table) ? strings(table.headers) : [];
  const rows = isRecord(table) ? records<GoalSurfaceTableRow>(table.rows) : [];
  return <section className="gs-card">
    <div className="gs-card-head"><h3 className="gs-title">{title}</h3></div>
    {rows.length ? <div className="gs-table-wrap" role="region" aria-label={title} tabIndex={0}>
      <table className="gs-table">
        {headers.length > 0 && <thead><tr>{headers.map((header, index) => <th scope="col" key={index}>{header}</th>)}</tr></thead>}
        <tbody>{rows.map((row, index) => <tr key={index} data-hl={row.hl === true || undefined}>
          {strings(row.cells).map((cell, at) => (at === 0 && headers.length > 0 ? <th scope="row" key={at}>{cell}</th> : <td key={at}>{cell}</td>))}
        </tr>)}</tbody>
      </table>
    </div> : <Empty>{t('a2ui.table.empty')}</Empty>}
  </section>;
}

const HYPOTHESIS: Record<'supported' | 'testing' | 'refuted', { tone: Tone; icon: Icon }> = {
  supported: { tone: 'positive', icon: IconCheckCircle },
  testing: { tone: 'warn', icon: IconFlask },
  refuted: { tone: 'neutral', icon: IconXCircle },
};

function HypothesisTree({ component, resolve }: NodeProps<A2UIHypothesisTree>) {
  const title = localizeSynthesizedText(text(resolve(component.title))) ?? t('a2ui.hypothesis.title');
  const items = records<GoalSurfaceHypothesis>(resolve(component.items));
  return <section className="gs-card">
    <div className="gs-card-head"><h3 className="gs-title">{title}</h3></div>
    {items.length ? <ul className="gs-rows">{items.map((item, index) => {
      const status = oneOf(item.status, ['supported', 'testing', 'refuted'] as const);
      const StatusIcon = status ? HYPOTHESIS[status].icon : null;
      return <li key={text(item.id) ?? index}>
        <div className="gs-row-head">
          {status && <Chip tone={HYPOTHESIS[status].tone} icon={StatusIcon ? <StatusIcon size={12} /> : undefined}>{t(`a2ui.hypothesis.status.${status}`)}</Chip>}
          <p className="gs-row-title">{item.title}</p>
        </div>
        {item.note && <p className="gs-row-detail">{item.note}</p>}
      </li>;
    })}</ul> : <Empty>{t('a2ui.hypothesis.empty')}</Empty>}
  </section>;
}

const MEMORY: Record<'improved' | 'neutral' | 'regressed' | 'inconclusive', { tone: Tone; icon: Icon | null }> = {
  improved: { tone: 'positive', icon: IconCheckCircle },
  neutral: { tone: 'neutral', icon: null },
  regressed: { tone: 'danger', icon: IconXCircle },
  inconclusive: { tone: 'neutral', icon: null },
};

function MemoryList({ component, resolve }: NodeProps<A2UIMemoryList>) {
  const title = localizeSynthesizedText(text(resolve(component.title))) ?? t('a2ui.memory.title');
  const items = records<GoalSurfaceMemoryEntry>(resolve(component.items));
  return <section className="gs-card">
    <div className="gs-card-head"><h3 className="gs-title">{title}</h3></div>
    {items.length ? <ul className="gs-rows">{items.map((item, index) => {
      const verdict = oneOf(item.verdict, ['improved', 'neutral', 'regressed', 'inconclusive'] as const);
      const VerdictIcon = verdict ? MEMORY[verdict].icon : null;
      const createdAt = day(item.createdAt);
      return <li key={text(item.id) ?? index}>
        <div className="gs-row-head">
          {verdict && <Chip tone={MEMORY[verdict].tone} icon={VerdictIcon ? <VerdictIcon size={12} /> : undefined}>{t(`a2ui.memory.verdict.${verdict}`)}</Chip>}
          <p className="gs-row-text">{item.text}</p>
        </div>
        {createdAt && <p className="gs-meta">{createdAt}</p>}
      </li>;
    })}</ul> : <Empty>{t('a2ui.memory.empty')}</Empty>}
  </section>;
}

function ActionBar({ component, resolve, ctx }: NodeProps<A2UIActionBar>) {
  const hint = localizeSynthesizedText(text(resolve(component.hint)));
  // Where the hub takes no action there is nothing to press: the bar is left out altogether.
  const actions = component.actions?.filter(action => action.actionId !== 'regenerate_surface');
  if (!ctx.writable || !actions?.length) return null;
  return <div className="gs-actionbar">
    {hint && <p className="gs-actions-hint">{hint}</p>}
    <div className="gs-actions-row">{actions.map((action, index) => {
      const label = localizeSynthesizedText(text(resolve(action.label))) ?? t(ACTION_LABELS[action.actionId]);
      const working = ctx.busyAction === action.actionId;
      // `positive` is the daemon's word for the filled button.
      return <button type="button" key={index} className={action.style === 'primary' || action.style === 'positive' ? 'primary' : 'ghost'} disabled={ctx.busy}
        data-action={action.actionId} aria-busy={working || undefined} onClick={() => ctx.run(action.actionId, action.payload)}>
        {working ? t('a2ui.action.working') : label}
      </button>;
    })}<DiscussItem next={hint ?? localizeSynthesizedText(text(resolve(actions[0].label))) ?? t(ACTION_LABELS[actions[0].actionId])} /></div>
  </div>;
}

/** Draws the component `id` names, and under a container the components it places. */
export function SurfaceNode({ id, components, ctx }: { id: string; components: ReadonlyMap<string, A2UIComponent>; ctx: SurfaceContext }): ReactNode {
  const component = components.get(id);
  if (!component) return null;
  const resolve: Resolve = value => resolveBinding(value, ctx.data);
  // Only a container reaches `nest`; the validator has already checked every id it names.
  const nest = () => ('children' in component ? component.children ?? [] : []).map(child => <SurfaceNode key={child} id={child} components={components} ctx={ctx} />);
  switch (component.type) {
    case 'Stack': return <Stack>{nest()}</Stack>;
    case 'Grid': return <Grid columns={resolve(component.columns)}>{nest()}</Grid>;
    case 'Section': return <Section component={component} resolve={resolve} ctx={ctx}>{nest()}</Section>;
    case 'Callout':
    case 'StatusBanner': return <StatusBanner component={component} resolve={resolve} ctx={ctx} />;
    case 'MilestoneTrack':
    case 'ComparisonMatrix':
    case 'InsightDeck': return <Briefing component={component} resolve={resolve} />;
    case 'MetricCard': return <MetricCard component={component} resolve={resolve} ctx={ctx} />;
    case 'TrendChart': return <TrendChart component={component} resolve={resolve} ctx={ctx} />;
    case 'EvidenceList': return <EvidenceList component={component} resolve={resolve} ctx={ctx} />;
    case 'SolutionCompare': return <SolutionCompare component={component} resolve={resolve} ctx={ctx} />;
    case 'VisualBeforeAfter': return <VisualBeforeAfter component={component} resolve={resolve} ctx={ctx} />;
    case 'DiffPreview': return <DiffPreview component={component} resolve={resolve} ctx={ctx} />;
    case 'Checklist': return <Checklist component={component} resolve={resolve} ctx={ctx}
      footer={ctx.coreHost === id && ctx.core} />;
    case 'DataTable': return <DataTable component={component} resolve={resolve} ctx={ctx} />;
    case 'HypothesisTree': return <HypothesisTree component={component} resolve={resolve} ctx={ctx} />;
    case 'MemoryList': return <MemoryList component={component} resolve={resolve} ctx={ctx} />;
    // The default overview already includes the native checks.
    case 'DeliveryChecks':
      return ctx.editorial ? null : <DeliveryChecks data={ctx.data} detail={ctx.detail}
        hasAcceptanceTree={Boolean(ctx.data.acceptanceTree)} onOpenAcceptance={ctx.onOpenAcceptance} />;
    case 'AcceptanceTreeCard': {
      if (ctx.editorial) return null;
      const tree = resolve<GoalSurfaceDataModel['acceptanceTree']>(component.tree);
      return tree ? <AcceptanceTreeAdaptiveCard tree={tree} compact={component.compact} /> : <Empty>{t('a2ui.acceptance.unavailable')}</Empty>;
    }
    case 'VerifyTreeExplorer': {
      if (ctx.editorial) return null;
      const mounted = resolve<GoalSurfaceDataModel['mountedVerifyTree']>(component.mounted);
      return mounted ? <UnifiedVerifyTreeExplorer mounted={mounted} /> : <Empty>{t('a2ui.verify.unavailable')}</Empty>;
    }
    case 'ActionBar': return <ActionBar component={component} resolve={resolve} ctx={ctx} />;
  }
}

/** Draws a layout, or what `fallback` says when the layout fails the catalog. */
export function GoalSurfaceCanvas({ surface, ctx, fallback }: { surface: unknown; ctx: SurfaceContext; fallback: ReactNode }) {
  // Checked here, at the last moment before anything is drawn: a layout that reaches this point
  // from the hub, from a draft, or from a later edit gets the same answer.
  const issues = useMemo(() => [...validateA2UISurface(surface), ...validateGoalSurfaceDataModel(ctx.data)], [surface, ctx.data]);
  if (issues.length) return <>{fallback}</>;
  const spec = asA2UISurface(surface);
  const coreHost = spec.components.find(node => node.type === 'Checklist')?.id;
  return <div className="gs-canvas" data-surface-id={spec.surfaceId}>
    <SurfaceNode id={spec.rootId} components={new Map(spec.components.map(component => [component.id, component]))} ctx={{ ...ctx, coreHost }} />
    {!coreHost && ctx.core}
  </div>;
}
