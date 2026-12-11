import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from 'react';
import { formatDateTime, t } from '../i18n';
import {
  buildExploreTimeline,
  exploreTimelinePhaseAt,
  exploreTimelineTickOffsets,
  groupExploreTimelineDecisions,
  groupExploreTimelinePoints,
  groupUnlinkedHistoryQuestions,
  parseExploreFindingSections,
  projectExploreHistory,
  type ExploreHistoryEvent,
  type RawExploreMeasurement,
  type TimelineNode,
  type TimelinePhase,
} from '../loopx/explore';

const OUTCOME_LABELS = ['confirmed', 'refuted', 'tentative'] as const;

function markerTone(label: string): string {
  return (OUTCOME_LABELS as readonly string[]).includes(label) ? `is-${label}` : 'is-unlabeled';
}

function isOpenTimelineNode(item: TimelineNode): boolean {
  return item.node.latest.status === 'open' || item.node.latest.status === 'exploring' || item.node.latest.status === 'blocked';
}

function formatElapsedOffset(offsetMs: number): string {
  if (offsetMs <= 0) return t('loopx.research.timeline.offsetZero');
  if (offsetMs < 1_000) return `${offsetMs}ms`;
  let rem = Math.round(offsetMs);
  const days = Math.floor(rem / 86_400_000);
  rem %= 86_400_000;
  const hours = Math.floor(rem / 3_600_000);
  rem %= 3_600_000;
  const mins = Math.floor(rem / 60_000);
  rem %= 60_000;
  const secs = Math.floor(rem / 1_000);
  const parts: string[] = [];
  if (days > 0) parts.push(`${days}d`);
  if (hours > 0) parts.push(`${hours}h`);
  if (mins > 0) parts.push(`${mins}m`);
  if (secs > 0 && days === 0 && hours === 0) parts.push(`${secs}s`);
  return parts.join(' ') || t('loopx.research.timeline.offsetZero');
}

function formatSpanDuration(startMs: number, endMs: number): string {
  const diff = Math.max(0, endMs - startMs);
  const hours = diff / 3_600_000;
  if (hours >= 48) return `${(hours / 24).toFixed(1)}d`;
  if (hours >= 1) return `${hours.toFixed(1)}h`;
  const mins = diff / 60_000;
  if (mins >= 1) return `${Math.round(mins)}m`;
  return `${Math.round(diff / 1_000)}s`;
}

function localizeFindingStatus(status: string): string {
  switch (status) {
    case 'confirmed':
      return t('loopx.research.timeline.statusConfirmed');
    case 'refuted':
      return t('loopx.research.timeline.statusRefuted');
    case 'tentative':
      return t('loopx.research.timeline.statusTentative');
    default:
      return status || t('loopx.research.timeline.statusUnlabeled');
  }
}

function localizeDecisionOutcome(outcome: string): string {
  switch (outcome) {
    case 'continue':
      return t('loopx.research.timeline.decisionContinue');
    case 'replan':
      return t('loopx.research.timeline.decisionReplan');
    case 'stop':
      return t('loopx.research.timeline.decisionStop');
    case 'wait':
      return t('loopx.research.timeline.decisionWait');
    case 'no_change':
      return t('loopx.research.timeline.decisionNoChange');
    case 'ask_human':
      return t('loopx.research.timeline.decisionAskHuman');
    default:
      return outcome;
  }
}

function formatInlineMeasurement(m: RawExploreMeasurement): string {
  const val = m.value === null || !Number.isFinite(m.value) ? t('loopx.research.unmeasured') : String(Number(m.value.toFixed(4)));
  return `${m.metric}: ${val}${m.unit ? ` ${m.unit}` : ''}${m.candidate_ref ? ` (${m.candidate_ref})` : ''}`;
}

function extractExecutionSummary(raw: unknown): {
  executedMethod: string;
  plannedMethod: string;
  changeReason: string | null;
  elapsedSeconds: number;
  limitSeconds: number;
  budgetPct: number | null;
  iterations: number | null;
  stopReason: string;
  candidateShaShort: string;
} | null {
  if (!raw || typeof raw !== 'object') return null;
  const obs = raw as Record<string, unknown>;
  if (obs.schema_version !== 'explore_execution_observation_v0') return null;
  const elapsed = typeof obs.elapsed_seconds === 'number' && Number.isFinite(obs.elapsed_seconds) ? obs.elapsed_seconds : null;
  const limit = typeof obs.limit_seconds === 'number' && Number.isFinite(obs.limit_seconds) ? obs.limit_seconds : null;
  if (elapsed === null || limit === null) return null;
  const budgetPct = limit > 0 ? Math.round((elapsed / limit) * 100) : null;
  const sha = typeof obs.candidate_sha256 === 'string' ? obs.candidate_sha256.slice(0, 12) : '';
  return {
    executedMethod: typeof obs.executed_method_id === 'string' ? obs.executed_method_id : '',
    plannedMethod: typeof obs.planned_method_id === 'string' ? obs.planned_method_id : '',
    changeReason: typeof obs.change_reason === 'string' && obs.change_reason ? obs.change_reason : null,
    elapsedSeconds: elapsed,
    limitSeconds: limit,
    budgetPct,
    iterations: typeof obs.search_iterations === 'number' ? obs.search_iterations : null,
    stopReason: typeof obs.stop_reason === 'string' ? obs.stop_reason : '',
    candidateShaShort: sha,
  };
}

function extractWorkYardstickNextAction(raw: unknown): {
  targetSummary: string;
  methodId: string;
  reason: string;
  costBound: string;
  counterevidenceCount: number;
} | null {
  if (!raw || typeof raw !== 'object') return null;
  const cap = raw as Record<string, unknown>;
  const dec = cap.decision && typeof cap.decision === 'object' ? (cap.decision as Record<string, unknown>) : null;
  if (!dec || dec.schema_version !== 'work_yardstick_decision_v0') return null;
  const target = dec.target && typeof dec.target === 'object' ? (dec.target as Record<string, unknown>) : {};
  const next = dec.next_action && typeof dec.next_action === 'object' ? (dec.next_action as Record<string, unknown>) : {};
  if (typeof next.method_id !== 'string') return null;
  return {
    targetSummary: typeof target.summary === 'string' ? target.summary : '',
    methodId: next.method_id,
    reason: typeof next.reason === 'string' ? next.reason : '',
    costBound: typeof next.cost_bound === 'string' ? next.cost_bound : '',
    counterevidenceCount: Array.isArray(dec.counterevidence_refs) ? dec.counterevidence_refs.length : 0,
  };
}

export interface GoalResearchTimelineProps {
  goalId: string;
  events: readonly ExploreHistoryEvent[];
  visibleEventIds?: ReadonlySet<string>;
  /** True only when all pages are loaded and no active search/date filter narrows the set. */
  complete: boolean;
  /** True when backend pagination still has unloaded pages (`nextCursor !== null`). */
  partialLoaded: boolean;
  loadedCount: number;
  totalCount: number;
  initialSelectedIds?: string[];
}

/**
 * Default zero-config full-history research map over canonical Explore history:
 * - Projects the entire recorded span (hours/days) onto one record-time axis via `buildExploreTimeline`.
 * - Connects routes strictly by recorded `parent_id` or typed `edge` events (never time adjacency).
 * - Aggregates colliding markers >=44px apart while preserving dead ends, stalls, gaps, and superseded negative findings.
 * - Supports 1-click branch/attempt inspection (evidence, input revision, Proxy vs Native Yardstick, execution time-budget share, and next-action rationale) with focus-restoring `[Return to whole map]`.
 */
export function GoalResearchTimeline({
  goalId,
  events,
  visibleEventIds,
  complete,
  partialLoaded,
  loadedCount,
  totalCount,
  initialSelectedIds,
}: GoalResearchTimelineProps) {
  const plotRef = useRef<HTMLDivElement | null>(null);
  const openerRef = useRef<HTMLButtonElement | null>(null);
  const [plotWidth, setPlotWidth] = useState(640);
  const [phase, setPhase] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>(initialSelectedIds ?? []);
  const [selectedDay, setSelectedDay] = useState<string | null>(null);
  const [selectedEventId, setSelectedEventId] = useState<string | null>(null);

  useEffect(() => {
    setPhase(null);
    setSelectedIds(initialSelectedIds ?? []);
    setSelectedDay(null);
    setSelectedEventId(null);
    openerRef.current = null;
  }, [goalId]);

  const history = useMemo(() => {
    try {
      const full = projectExploreHistory(events as unknown as Parameters<typeof projectExploreHistory>[0], goalId);
      if (!visibleEventIds) return full;
      const matchingNodes = full.nodes
        .filter(
          node =>
            visibleEventIds.has(node.latest.event_id) ||
            node.updates.some(u => visibleEventIds.has(u.event_id)) ||
            node.findings.some(f => visibleEventIds.has(f.event_id)) ||
            node.revisions.some(r => visibleEventIds.has(r.event_id)),
        )
        .map(node => ({
          ...node,
          findings: node.findings.filter(f => visibleEventIds.has(f.event_id)),
          revisions: node.revisions.filter(r => visibleEventIds.has(r.event_id)),
        }));
      const keepIds = new Set(matchingNodes.map(n => n.id));
      const matchingEdges = full.edges.filter(
        e => visibleEventIds.has(e.event_id) || (keepIds.has(e.from_node) && keepIds.has(e.to_node)),
      );
      const matchingEvents = full.events.filter(
        ev =>
          visibleEventIds.has(ev.event_id) ||
          (ev.event_kind === 'node' && keepIds.has(ev.result_id)) ||
          (ev.event_kind === 'finding' && keepIds.has(ev.node_id)),
      );
      return {
        ...full,
        nodes: matchingNodes,
        edges: matchingEdges,
        events: matchingEvents,
        findings: full.findings.filter(f => visibleEventIds.has(f.event_id) || keepIds.has(f.node_id)),
      };
    } catch {
      return null;
    }
  }, [events, goalId, visibleEventIds]);

  const timeline = useMemo(
    () => (history ? buildExploreTimeline(history.nodes, history.edges, history.events) : null),
    [history],
  );

  const dayGroups = useMemo(
    () => (history ? groupUnlinkedHistoryQuestions(history.nodes, history.edges).groups : []),
    [history],
  );

  useLayoutEffect(() => {
    const el = plotRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const measure = () => {
      const w = el.getBoundingClientRect().width;
      if (w > 0) setPlotWidth(w);
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [timeline?.start, timeline?.end]);

  const selectNodes = useCallback((ids: string[], opener?: HTMLButtonElement | null, eventId?: string | null, day?: string | null) => {
    if (opener) openerRef.current = opener;
    setSelectedIds(ids);
    setSelectedDay(day ?? null);
    setSelectedEventId(eventId ?? null);
  }, []);

  const returnToWholeMap = useCallback(() => {
    setSelectedIds([]);
    setSelectedDay(null);
    setSelectedEventId(null);
    openerRef.current?.focus();
  }, []);

  if (!history || !timeline || (history.nodes.length === 0 && history.events.length === 0)) {
    return null;
  }

  const { start, end } = timeline;
  const activeFindingIds = new Set(history.findings.map(f => f.event_id));
  const selectedNodes = selectedIds
    .map(id => timeline.nodes.get(id)?.node ?? history.nodes.find(n => n.id === id))
    .filter((n): n is NonNullable<typeof n> => Boolean(n));
  const selectedDecisionEvent = selectedEventId
    ? ((history.events.find(ev => ev.event_id === selectedEventId) as ExploreHistoryEvent | undefined) ?? null)
    : null;
  const standaloneDecisionEvent =
    selectedDecisionEvent && !selectedNodes.some(n => n.id === selectedDecisionEvent.node_id)
      ? selectedDecisionEvent
      : null;

  const renderFindingDetail = (
    finding: ExploreHistoryEvent,
    options: { superseded?: boolean; selectedDecision?: boolean; standalone?: boolean } = {},
  ) => {
    const sections = parseExploreFindingSections(finding.summary);
    const execObs = extractExecutionSummary(finding.execution_observation);
    const wyNext = extractWorkYardstickNextAction(finding.work_yardstick);
    const proxyMeasurements = (finding.measurements ?? []) as RawExploreMeasurement[];
    const nativeMeasurements = (finding.yardstick_measurements ?? []) as RawExploreMeasurement[];

    return (
      <div
        key={finding.event_id}
        data-testid={options.selectedDecision ? 'goal-research-selected-decision' : undefined}
        data-focused-event={options.selectedDecision ? finding.event_id : undefined}
        className={`goal-research-focus-finding${options.selectedDecision ? ' is-selected' : ''}${options.superseded ? ' is-superseded' : ''}${options.standalone ? ' is-standalone' : ''}`}
      >
        <div className="goal-research-card-head">
          <strong>{finding.title}</strong>
          <div className="goal-research-card-meta">
            {options.selectedDecision && (
              <span className="goal-research-badge is-leader">
                {t('loopx.research.timeline.selectedDecisionBadge')}
              </span>
            )}
            <span className="goal-research-badge">{localizeFindingStatus(finding.status)}</span>
            {options.superseded && (
              <span className="goal-research-badge is-blocked">{t('loopx.research.superseded')}</span>
            )}
            {sections?.inputRevision && (
              <span className="goal-research-badge">
                {t('loopx.research.timeline.inputRevisionBadge', sections.inputRevision)}
              </span>
            )}
            {finding.recorded_at && <time dateTime={finding.recorded_at}>{formatDateTime(finding.recorded_at)}</time>}
          </div>
        </div>

        {sections ? (
          <dl className="goal-research-provenance-grid">
            <div>
              <dt>{t('loopx.research.timeline.observationLabel')}</dt>
              <dd>{sections.observation}</dd>
            </div>
            <div>
              <dt>{t('loopx.research.timeline.applicabilityLabel')}</dt>
              <dd>{sections.applicability}</dd>
            </div>
            <div>
              <dt>{t('loopx.research.timeline.interpretationLabel')}</dt>
              <dd>
                {sections.decision
                  ? `${localizeDecisionOutcome(sections.decision.outcome)}${
                      sections.decision.changed.length
                        ? ` · ${t('loopx.research.timeline.deltaChanged')}: ${sections.decision.changed.join('; ')}`
                        : ''
                    }${
                      sections.decision.stopped.length
                        ? ` · ${t('loopx.research.timeline.deltaStopped')}: ${sections.decision.stopped.join('; ')}`
                        : ''
                    }${
                      sections.decision.retained.length
                        ? ` · ${t('loopx.research.timeline.deltaRetained')}: ${sections.decision.retained.join('; ')}`
                        : ''
                    }`
                  : sections.interpretation}
              </dd>
            </div>
          </dl>
        ) : (
          finding.summary && <p className="goal-research-card-summary">{finding.summary}</p>
        )}

        {(proxyMeasurements.length > 0 || nativeMeasurements.length > 0 || execObs || wyNext) && (
          <dl className="goal-research-provenance-grid" data-testid="goal-research-selecting-computations">
            {proxyMeasurements.length > 0 && (
              <div>
                <dt>{t('loopx.research.timeline.proxySignalLabel')}</dt>
                <dd>{proxyMeasurements.map(formatInlineMeasurement).join(' · ')}</dd>
              </div>
            )}
            {nativeMeasurements.length > 0 && (
              <div>
                <dt>{t('loopx.research.timeline.nativeYardstickLabel')}</dt>
                <dd>{nativeMeasurements.map(formatInlineMeasurement).join(' · ')}</dd>
              </div>
            )}
            {execObs && (
              <div>
                <dt>{t('loopx.research.timeline.budgetShareLabel')}</dt>
                <dd>
                  {t(
                    'loopx.research.timeline.budgetShareValue',
                    execObs.elapsedSeconds,
                    execObs.limitSeconds,
                    execObs.budgetPct ?? 0,
                    execObs.executedMethod,
                    execObs.stopReason,
                  )}
                </dd>
              </div>
            )}
            {wyNext && (
              <div>
                <dt>{t('loopx.research.timeline.nextDecisionLabel')}</dt>
                <dd>
                  {t(
                    'loopx.research.timeline.nextDecisionValue',
                    wyNext.methodId,
                    wyNext.costBound,
                    wyNext.reason,
                  )}
                </dd>
              </div>
            )}
          </dl>
        )}

        {finding.evidence_refs.length > 0 && (
          <p className="goal-research-focus-evidence">
            <span>{t('loopx.research.evidenceLabel')}:</span> {finding.evidence_refs.join(', ')}
          </p>
        )}
      </div>
    );
  };

  if (start === null || end === null) {
    return (
      <section className="goal-research-timeline" data-testid="goal-research-full-history-map" aria-label={t('loopx.research.timeline.title')}>
        <header className="goal-research-timeline-head">
          <strong>{t('loopx.research.timeline.title')}</strong>
        </header>
        <p className="goal-research-footnote">{t('loopx.research.timeline.noRecordTime')}</p>
      </section>
    );
  }

  const elapsed = Math.max(0, end - start);
  const span = Math.max(1, elapsed);
  const pct = (at: number) => `${Math.min(100, Math.max(0, ((at - start) / span) * 100)).toFixed(2)}%`;
  const inPhase = (at: number | null) => phase === null || exploreTimelinePhaseAt(timeline.phases, at) === phase;
  const nodeInPhase = (item: TimelineNode) => phase === null || item.recordedPhases.has(phase);
  const maxEvents = Math.max(1, ...timeline.bins.map(b => b.events));
  const gapBinCount = timeline.bins.filter(b => b.events === 0).length;
  const ticks = exploreTimelineTickOffsets(elapsed, plotWidth);
  const groupedDayNodeIds = new Set(dayGroups.flatMap(g => g.nodes.map(n => n.id)));
  const swarmItems = timeline.singles
    .filter(id => !groupedDayNodeIds.has(id))
    .map(id => timeline.nodes.get(id))
    .filter((item): item is TimelineNode => Boolean(item && item.first !== null));
  const undatedNodes = [...timeline.nodes.values()].filter(item => item.first === null);
  const decisionGroups = groupExploreTimelineDecisions(timeline, phase);

  const phaseTitle = (item: TimelinePhase) =>
    timeline.phases.length === 1
      ? t('loopx.research.timeline.phaseWhole')
      : item.index === 0
        ? t('loopx.research.timeline.phaseEarly')
        : item.index === 1
          ? t('loopx.research.timeline.phaseMiddle')
          : t('loopx.research.timeline.phaseLate');

  const renderPoints = (items: readonly TimelineNode[], extraClass = '') =>
    groupExploreTimelinePoints(items, start, end, plotWidth).map(group => {
      if (group.items.length === 1) {
        const item = group.items[0]!;
        const isSelected = selectedIds.includes(item.node.id);
        const labelText = `${item.node.latest.title} · ${localizeFindingStatus(item.label)}${item.first !== null ? ` · ${formatDateTime(new Date(item.first).toISOString())}` : ''}`;
        const style: CSSProperties = { left: pct(group.at) };
        return (
          <button
            key={item.node.id}
            type="button"
            title={labelText}
            aria-label={labelText}
            aria-pressed={isSelected}
            data-research-nodes={item.node.id}
            className={`goal-research-tl-marker ${markerTone(item.label)}${isOpenTimelineNode(item) ? ' is-open' : ''}${isSelected ? ' is-selected' : ''}${nodeInPhase(item) ? '' : ' is-dimmed'}${extraClass}`}
            style={style}
            onClick={e => selectNodes(isSelected && selectedIds.length === 1 ? [] : [item.node.id], e.currentTarget)}
          />
        );
      }
      const ids = group.items.map(i => i.node.id);
      const isSelected = ids.length === selectedIds.length && ids.every(id => selectedIds.includes(id));
      const clusterLabel = t('loopx.research.timeline.clusterLabel', ids.length);
      return (
        <button
          key={`cluster:${ids[0]}`}
          type="button"
          title={clusterLabel}
          aria-label={clusterLabel}
          aria-pressed={isSelected}
          data-research-nodes={ids.join(' ')}
          className={`goal-research-tl-marker is-cluster${isSelected ? ' is-selected' : ''}${group.items.some(nodeInPhase) ? '' : ' is-dimmed'}`}
          style={{ left: pct(group.at) }}
          onClick={e => selectNodes(isSelected ? [] : ids, e.currentTarget)}
        >
          <span>{ids.length}</span>
        </button>
      );
    });

  return (
    <section
      className="goal-research-timeline"
      data-testid="goal-research-full-history-map"
      aria-label={t('loopx.research.timeline.title')}
    >
      <header className="goal-research-timeline-head">
        <div className="goal-research-timeline-title">
          <strong>{t('loopx.research.timeline.title')}</strong>
          <span className="goal-research-badge">
            {t('loopx.research.timeline.spanBadge', formatSpanDuration(start, end), history.nodes.length, timeline.routes.length)}
          </span>
          {partialLoaded && (
            <span className="goal-research-badge is-blocked" data-testid="goal-research-timeline-partial">
              {t('loopx.research.timeline.partialCoverage', loadedCount, totalCount)}
            </span>
          )}
        </div>
        <div className="goal-research-timeline-legend">
          {OUTCOME_LABELS.map(status => (
            <span key={status} className="goal-research-tl-key">
              <i className={`goal-research-tl-dot is-${status}`} aria-hidden="true" />
              {localizeFindingStatus(status)}
            </span>
          ))}
          {gapBinCount > 0 && (
            <span className="goal-research-tl-key">
              <i className="goal-research-tl-gap-swatch" aria-hidden="true" />
              {complete ? t('loopx.research.timeline.recordingGap') : t('loopx.research.timeline.partialGap')}
            </span>
          )}
          {phase !== null && (
            <button type="button" className="ghost" onClick={() => setPhase(null)}>
              {t('loopx.research.timeline.wholeHistory')}
            </button>
          )}
        </div>
      </header>

      {complete && timeline.phases.length > 1 && (
        <div className="goal-research-tl-phases" role="group" aria-label={t('loopx.research.timeline.phaseGroupLabel')}>
          {timeline.phases.map(item => (
            <button
              key={item.index}
              type="button"
              aria-pressed={phase === item.index}
              className={`goal-research-tl-phase${phase === item.index ? ' is-active' : ''}`}
              onClick={() => setPhase(prev => (prev === item.index ? null : item.index))}
            >
              <span className="goal-research-tl-phase-top">
                <strong>{phaseTitle(item)}</strong>
                <span>{t('loopx.research.timeline.phaseCounts', item.nodes, item.findings)}</span>
              </span>
              <span className="goal-research-tl-phase-bar" aria-hidden="true">
                {OUTCOME_LABELS.map(key =>
                  item.labels[key] ? (
                    <span key={key} className={`is-${key}`} style={{ flexGrow: item.labels[key] }} />
                  ) : null,
                )}
              </span>
            </button>
          ))}
        </div>
      )}

      <div className="goal-research-tl-grid">
        <div className="goal-research-tl-row">
          <div className="goal-research-tl-label">
            <strong>{t('loopx.research.timeline.densityLabel')}</strong>
            <small>{complete ? t('loopx.research.timeline.axisComplete') : t('loopx.research.timeline.axisPartial')}</small>
          </div>
          <div className="goal-research-tl-plot">
            <div className="goal-research-tl-density" ref={plotRef}>
              {timeline.bins.map((bin, idx) => (
                <span
                  key={idx}
                  className={bin.events > 0 ? 'has-events' : 'is-gap'}
                  title={`${formatDateTime(new Date(bin.start).toISOString())} — ${formatDateTime(new Date(bin.end).toISOString())} · ${bin.events}`}
                  style={{ height: bin.events > 0 ? `${Math.max(12, Math.round((bin.events / maxEvents) * 100))}%` : '100%' }}
                />
              ))}
            </div>
            {timeline.decisions.some(d => d.at !== null) && (
              <div className="goal-research-tl-decision-ticks" aria-hidden="true">
                {timeline.decisions
                  .filter(d => d.at !== null)
                  .map(item => (
                    <span
                      key={item.event.event_id}
                      className={`is-${item.sections!.decision!.outcome}${inPhase(item.at) ? '' : ' is-dimmed'}`}
                      style={{ left: pct(item.at!) }}
                      title={`${localizeDecisionOutcome(item.sections!.decision!.outcome)} · ${formatDateTime(item.event.recorded_at)}`}
                    />
                  ))}
              </div>
            )}
            <div className="goal-research-tl-axis">
              {ticks.map(offset => (
                <time
                  key={offset}
                  dateTime={`PT${Math.round(offset / 1_000)}S`}
                  className={offset === 0 ? 'is-start' : offset === elapsed ? 'is-end' : undefined}
                  style={{ left: pct(start + offset) }}
                >
                  {formatElapsedOffset(offset)}
                </time>
              ))}
            </div>
          </div>
        </div>

        {timeline.routes.map(route => {
          const members = route.nodeIds
            .map(id => timeline.nodes.get(id))
            .filter((item): item is TimelineNode => Boolean(item && item.first !== null));
          if (members.length === 0) return null;
          const first = members[0]!;
          const last = members[members.length - 1]!;
          const pos = new Map(members.map(m => [m.node.id, m.first ?? start]));
          const xOf = (id: string) => ((pos.get(id)! - start) / span) * 1000;
          const arcs = [
            ...members
              .filter(m => m.node.latest.parent_id && pos.has(m.node.latest.parent_id))
              .map(m => ({
                key: `parent:${m.node.id}`,
                from: m.node.latest.parent_id,
                to: m.node.id,
                kind: 'is-parent',
                title: '',
              })),
            ...timeline.edges
              .filter(edge => pos.has(edge.from_node) && pos.has(edge.to_node))
              .map(edge => ({
                key: edge.event_id,
                from: edge.from_node,
                to: edge.to_node,
                kind: edge.edge_type === 'refutes' ? 'is-refutation' : 'is-edge',
                title: edge.summary ? `${edge.edge_type}: ${edge.summary}` : edge.edge_type,
              })),
          ];
          const tally = OUTCOME_LABELS
            .map(k => [k, members.filter(m => m.label === k).length] as const)
            .filter(([, count]) => count > 0);
          const blockedOrDeadCount = members.filter(m =>
            ['blocked', 'dead_end', 'abandoned', 'failed'].includes(m.node.latest.status),
          ).length;

          return (
            <div
              key={route.id}
              className="goal-research-tl-row goal-research-tl-route"
              data-testid={`research-route-${route.id}`}
              role="group"
              aria-label={first.node.latest.title}
            >
              <div className="goal-research-tl-label">
                <strong>{first.node.latest.title}</strong>
                <small>
                  {t('loopx.research.timeline.routeMeta', members.length, formatSpanDuration(route.first ?? start, route.last ?? end))}
                </small>
                {(tally.length > 0 || blockedOrDeadCount > 0) && (
                  <small>
                    {[
                      ...tally.map(([k, c]) => `${localizeFindingStatus(k)} ${c}`),
                      ...(blockedOrDeadCount > 0 ? [t('loopx.research.timeline.blockedOrStoppedCount', blockedOrDeadCount)] : []),
                    ].join(' · ')}
                  </small>
                )}
              </div>
              <div className="goal-research-tl-plot">
                <div className="goal-research-tl-anchors">
                  {[first, ...(members.length > 1 ? [last] : [])].map((item, idx) => (
                    <button
                      key={`${route.id}:anchor:${item.node.id}:${idx}`}
                      type="button"
                      className="ghost"
                      aria-pressed={selectedIds.includes(item.node.id)}
                      onClick={e => selectNodes([item.node.id], e.currentTarget)}
                    >
                      <span>{idx === 0 ? t('loopx.research.timeline.routeStart') : t('loopx.research.timeline.routeLatest')}</span>{' '}
                      <strong>{item.node.latest.title}</strong>
                    </button>
                  ))}
                </div>
                <div className="goal-research-tl-track">
                  <svg viewBox="0 0 1000 40" preserveAspectRatio="none" aria-hidden="true" className="goal-research-tl-svg">
                    <line x1={xOf(first.node.id)} x2={xOf(last.node.id)} y1="28" y2="28" className="route-baseline" />
                    {arcs.map(arc => {
                      const a = Math.min(xOf(arc.from), xOf(arc.to));
                      const b = Math.max(xOf(arc.from), xOf(arc.to));
                      const h = Math.min(22, 7 + (b - a) / 10);
                      return (
                        <path
                          key={arc.key}
                          vectorEffect="non-scaling-stroke"
                          className={arc.kind}
                          d={`M${a},26 C${a},${26 - h} ${b},${26 - h} ${b},26`}
                        >
                          {arc.title ? <title>{arc.title}</title> : null}
                        </path>
                      );
                    })}
                  </svg>
                  {renderPoints(members)}
                </div>
              </div>
            </div>
          );
        })}

        {dayGroups.length > 0 && (
          <div className="goal-research-tl-row">
            <div className="goal-research-tl-label">
              <strong>{t('loopx.research.timeline.unlinkedLabel', groupedDayNodeIds.size)}</strong>
            </div>
            <div className="goal-research-tl-days">
              {dayGroups.map(group => {
                const ids = group.nodes.map(n => n.id);
                const active = selectedDay === group.day;
                return (
                  <button
                    key={group.day || 'undated'}
                    type="button"
                    className={`steward-tier-filter${active ? ' is-selected' : ''}`}
                    aria-pressed={active}
                    onClick={e => selectNodes(active ? [] : ids, e.currentTarget, null, active ? null : group.day)}
                  >
                    {group.day ? `${group.day} UTC` : t('loopx.research.timeline.unknownTime')} · {ids.length}
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {swarmItems.length > 0 && (
          <div className="goal-research-tl-row">
            <div className="goal-research-tl-label">
              <strong>{t('loopx.research.timeline.unlinkedLabel', swarmItems.length)}</strong>
            </div>
            <div className="goal-research-tl-plot">
              <div className="goal-research-tl-track is-swarm">{renderPoints(swarmItems, ' is-small')}</div>
            </div>
          </div>
        )}
      </div>

      {undatedNodes.length > 0 && (
        <div className="goal-research-tl-undated">
          <span>{t('loopx.research.timeline.undatedNotice', undatedNodes.length)}</span>
          {undatedNodes.map(item => (
            <button
              key={item.node.id}
              type="button"
              className="ghost"
              onClick={e => selectNodes([item.node.id], e.currentTarget)}
            >
              {item.node.latest.title}
            </button>
          ))}
        </div>
      )}

      {decisionGroups.length > 0 && (
        <details className="goal-research-provenance goal-research-tl-decisions" data-testid="goal-research-decision-trail">
          <summary>{t('loopx.research.timeline.decisionTrailSummary', timeline.decisions.length)}</summary>
          <ul className="goal-research-tl-decision-list">
            {decisionGroups.map(group =>
              group.items.map(item => {
                const dec = item.sections!.decision!;
                const preview = dec.changed[0] ?? dec.stopped[0] ?? dec.retained[0] ?? '';
                const isDecisionSelected = selectedEventId === item.event.event_id;
                const isSupersededDecision = !activeFindingIds.has(item.event.event_id);
                return (
                  <li key={item.event.event_id}>
                    <button
                      type="button"
                      aria-pressed={isDecisionSelected}
                      data-decision-event={item.event.event_id}
                      className={`goal-research-tl-decision-btn${isDecisionSelected ? ' is-selected' : ''}`}
                      onClick={e => {
                        if (isDecisionSelected) {
                          selectNodes([], e.currentTarget, null);
                          return;
                        }
                        const hasLinkedNode = Boolean(
                          item.event.node_id &&
                            (timeline.nodes.has(item.event.node_id) || history.nodes.some(n => n.id === item.event.node_id)),
                        );
                        selectNodes(hasLinkedNode ? [item.event.node_id] : [], e.currentTarget, item.event.event_id);
                      }}
                    >
                      <span className="goal-research-badge">{localizeDecisionOutcome(dec.outcome)}</span>
                      {isSupersededDecision && (
                        <span className="goal-research-badge is-blocked">{t('loopx.research.superseded')}</span>
                      )}
                      <strong>{group.title}</strong>
                      {preview && <span className="goal-research-tl-decision-preview">{preview}</span>}
                      {item.event.recorded_at && <time dateTime={item.event.recorded_at}>{formatDateTime(item.event.recorded_at)}</time>}
                    </button>
                  </li>
                );
              }),
            )}
          </ul>
        </details>
      )}

      {(selectedNodes.length > 0 || selectedDecisionEvent !== null) && (
        <section
          className="goal-research-branch-focus"
          data-testid="goal-research-branch-focus"
          role="region"
          aria-label={t('loopx.research.timeline.focusTitle')}
        >
          <header className="goal-research-branch-focus-head">
            <strong>
              {selectedNodes.length > 0
                ? t('loopx.research.timeline.focusTitleCount', selectedNodes.length)
                : t('loopx.research.timeline.focusDecisionTitle')}
            </strong>
            <button
              type="button"
              className="ghost"
              data-testid="goal-research-return-map"
              onClick={returnToWholeMap}
            >
              {t('loopx.research.timeline.returnToWholeMap')}
            </button>
          </header>

          <div className="goal-research-branch-cards">
            {standaloneDecisionEvent && (
              <article
                key={`decision:${standaloneDecisionEvent.event_id}`}
                className="goal-research-card"
                data-focused-decision={standaloneDecisionEvent.event_id}
              >
                {renderFindingDetail(standaloneDecisionEvent, {
                  superseded: !activeFindingIds.has(standaloneDecisionEvent.event_id),
                  selectedDecision: true,
                  standalone: true,
                })}
              </article>
            )}

            {selectedNodes.map(node => {
              const latestFindingIds = new Set(node.findings.map(f => f.event_id));
              const supersededFindings = (node.revisions as unknown as ExploreHistoryEvent[]).filter(
                ev => ev.event_kind === 'finding' && !latestFindingIds.has(ev.event_id),
              );
              const earlierNodeStates = node.updates.slice(0, -1);
              const selectedHistoricalOnNode =
                selectedDecisionEvent &&
                selectedDecisionEvent.node_id === node.id &&
                !latestFindingIds.has(selectedDecisionEvent.event_id)
                  ? selectedDecisionEvent
                  : null;

              return (
                <article key={node.id} className="goal-research-card" data-focused-node={node.id}>
                  <header className="goal-research-card-head">
                    <strong>{node.latest.title}</strong>
                    <div className="goal-research-card-meta">
                      {node.latest.node_kind && <span className="goal-research-badge">{node.latest.node_kind}</span>}
                      {node.latest.status && (
                        <span className={`goal-research-badge${['blocked', 'dead_end', 'abandoned'].includes(node.latest.status) ? ' is-blocked' : ''}`}>
                          {node.latest.status}
                        </span>
                      )}
                      {node.latest.recorded_at && <time dateTime={node.latest.recorded_at}>{formatDateTime(node.latest.recorded_at)}</time>}
                    </div>
                  </header>

                  {node.latest.summary && <p className="goal-research-card-summary">{node.latest.summary}</p>}
                  {node.latest.blocked_reason && (
                    <p className="goal-research-blocked">
                      {t('loopx.research.blockedLabel')}: {node.latest.blocked_reason}
                    </p>
                  )}

                  {selectedHistoricalOnNode &&
                    renderFindingDetail(selectedHistoricalOnNode, {
                      superseded: true,
                      selectedDecision: true,
                    })}

                  {(node.findings as unknown as ExploreHistoryEvent[]).map(finding =>
                    renderFindingDetail(finding, {
                      superseded: false,
                      selectedDecision: selectedDecisionEvent?.event_id === finding.event_id,
                    }),
                  )}

                  {(supersededFindings.length > 0 || earlierNodeStates.length > 0) && (
                    <details
                      className="goal-research-provenance"
                      data-testid="goal-research-superseded-lineage"
                      open={Boolean(selectedHistoricalOnNode) || undefined}
                    >
                      <summary>
                        {t('loopx.research.revisionsSummary', supersededFindings.length + earlierNodeStates.length)}
                      </summary>
                      <div className="goal-research-revisions">
                        {supersededFindings.map(rev => (
                          <div
                            key={rev.event_id}
                            className={`goal-research-card is-superseded${selectedDecisionEvent?.event_id === rev.event_id ? ' is-selected-revision' : ''}`}
                          >
                            <div className="goal-research-card-head">
                              <strong>{rev.title}</strong>
                              <div className="goal-research-card-meta">
                                <span className="goal-research-badge">{localizeFindingStatus(rev.status)}</span>
                                <span className="goal-research-badge">{t('loopx.research.superseded')}</span>
                                {rev.recorded_at && <time dateTime={rev.recorded_at}>{formatDateTime(rev.recorded_at)}</time>}
                              </div>
                            </div>
                            {rev.summary && <p className="goal-research-card-summary">{rev.summary}</p>}
                            {rev.evidence_refs.length > 0 && (
                              <p className="goal-research-focus-evidence">
                                <span>{t('loopx.research.evidenceLabel')}:</span> {rev.evidence_refs.join(', ')}
                              </p>
                            )}
                          </div>
                        ))}
                        {earlierNodeStates.map(rev => (
                          <div key={rev.event_id} className="goal-research-card is-superseded">
                            <div className="goal-research-card-head">
                              <strong>{rev.title}</strong>
                              <div className="goal-research-card-meta">
                                {rev.status && <span className="goal-research-badge">{rev.status}</span>}
                                <span className="goal-research-badge">{t('loopx.research.superseded')}</span>
                                {rev.recorded_at && <time dateTime={rev.recorded_at}>{formatDateTime(rev.recorded_at)}</time>}
                              </div>
                            </div>
                            {rev.summary && <p className="goal-research-card-summary">{rev.summary}</p>}
                          </div>
                        ))}
                      </div>
                    </details>
                  )}
                </article>
              );
            })}
          </div>
        </section>
      )}

      <p className="goal-research-footnote">{t('loopx.research.timeline.provenanceFootnote')}</p>
    </section>
  );
}
