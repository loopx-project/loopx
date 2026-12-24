import { Popover } from './Popover';
import { ResearchUsageComparison } from './ResearchUsageComparison';
import { ResearchTurnCosts } from './ResearchTurnCosts';
import { ResearchCaseStudyArticle } from './ResearchCaseStudy';
import { ExecutionObservationRow, GoalResearchTimeline } from './GoalResearchTimeline';
import { AcceptanceTreeAdaptiveCard } from './GoalAcceptance';
import { selectNewestAcceptanceTree } from './GoalHome';
import { PAIRED_ABBA_VARIANCE_THRESHOLD, readAcceptance, type AcceptanceTreeView } from '../loopx/acceptance';
import {
  readCaseStudyCatalog,
  type CaseStudyCatalogRead,
} from '../loopx/research-case-study';
import type { LoopxGoal } from '../loopx/status';
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { formatDateTime, t } from '../i18n';
import { ActionError } from '../loopx/actions';
import {
  collectResearchStatuses,
  exportResearchRecords,
  fetchExploreHistoryPage,
  mergeExploreHistoryEvents,
  projectExploreComparison,
  researchSnapshotFilename,
  searchResearchRecords,
  validResearchDateRange,
  type ExploreComparisonGroup,
  type ExploreFindingEntry,
  type ExploreHistoryEvent,
  type ExploreNodeEntry,
} from '../loopx/explore';

type ResearchSubview = 'comparison' | 'findings';

interface ResearchLoadState {
  events: ExploreHistoryEvent[];
  total: number;
  nextCursor: string | null;
  loaded: boolean;
  loading: boolean;
  loadingMore: boolean;
  error: { kind: 'conflict' | 'unavailable'; phase: 'initial' | 'more'; message: string } | null;
}

const INITIAL_STATE: ResearchLoadState = {
  events: [],
  total: 0,
  nextCursor: null,
  loaded: false,
  loading: true,
  loadingMore: false,
  error: null,
};

function formatNumeric(value: number): string {
  if (Object.is(value, -0) || value === 0) return '0';
  return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
}

function formatMeasurementValue(value: number | null, unit: string): string {
  if (value === null) return t('loopx.research.unmeasured');
  const formatted = formatNumeric(value);
  return unit ? `${formatted} ${unit}` : formatted;
}

function formatDeltaValue(delta: number | null, unit: string): string {
  if (delta === null || !Number.isFinite(delta)) return '—';
  const normalized = Object.is(delta, -0) || delta === 0 ? 0 : delta;
  const rounded = formatNumeric(normalized);
  // Preserve direction below the ordinary display precision without floating-point noise.
  const formatted = normalized !== 0 && Number(rounded) === 0
    ? Number(normalized.toPrecision(3)).toExponential()
    : rounded;
  const signed = normalized > 0 ? `+${formatted}` : formatted;
  return unit ? `${signed} ${unit}` : signed;
}

function formatConfidence(confidence: number | null): string | null {
  if (confidence === null || !Number.isFinite(confidence)) return null;
  const pct = confidence <= 1 && confidence >= 0 ? Math.round(confidence * 100) : Math.round(confidence);
  return t('loopx.research.confidenceLabel', pct);
}

function toResearchError(
  cause: unknown,
  phase: 'initial' | 'more',
): { kind: 'conflict' | 'unavailable'; phase: 'initial' | 'more'; message: string } {
  if (cause instanceof ActionError && cause.status === 409) {
    return { kind: 'conflict', phase, message: t('loopx.research.errorConflict') };
  }
  const detail = cause instanceof Error ? cause.message : String(cause);
  return { kind: 'unavailable', phase, message: t('loopx.research.errorUnavailable', detail) };
}

function ComparisonGroupCard({
  group,
  selectedCandidate,
}: {
  group: ExploreComparisonGroup;
  selectedCandidate: string | null;
}) {
  const [referenceId, setReferenceId] = useState<string | null>(null);
  const referenceTrigger = useRef<HTMLButtonElement>(null);
  const reference = group.arms.find(arm => arm.armId === referenceId);
  const referenceLabel = referenceId === null ? t('loopx.research.bestLabel')
    : reference ? `${reference.candidateRef} · ${reference.findingTitle}` : t('loopx.research.referenceMissing');
  const visibleArms = useMemo(
    () => (selectedCandidate ? group.arms.filter(arm => arm.candidateRef === selectedCandidate) : group.arms),
    [group.arms, selectedCandidate],
  );
  if (visibleArms.length === 0) return null;

  const provenanceArms = visibleArms.filter(arm => arm.evidenceRef);
  return (
    <article className="goal-research-group" data-comparison-key={group.key}>
      <header className="goal-research-group-head">
        <div className="goal-research-group-title">
          <span>{group.metric}</span>
          {group.unit && <span className="goal-research-badge">{group.unit}</span>}
          <span className="goal-research-badge">
            {group.higherIsBetter ? t('loopx.research.higherIsBetter') : t('loopx.research.lowerIsBetter')}
          </span>
          {group.hasTie && <span className="goal-research-badge is-leader">{t('loopx.research.tieBadge')}</span>}
        </div>
        <div className="goal-research-group-meta">
          {group.bestValue !== null && (
            <span>
              {t('loopx.research.bestLabel')}: {formatMeasurementValue(group.bestValue, group.unit)}
            </span>
          )}
          {group.comparisonScope && <span>{group.comparisonScope}</span>}
          {group.inputRevision && <span>{group.inputRevision}</span>}
        </div>
      </header>

      <div className="goal-research-reference">
        <Popover label={t('loopx.research.referenceLabel')} triggerRef={referenceTrigger}
          triggerClassName="goal-task-btn" triggerTitle={referenceLabel}
          trigger={<>{t('loopx.research.referenceLabel')}: {referenceLabel}</>}>
          {close => {
            const choose = (id: string | null) => {
              setReferenceId(id); close(); referenceTrigger.current?.focus({ preventScroll: true });
            };
            return <>
              <p className="pop-hint">{t('loopx.research.referenceHint')}</p>
              <button className="pop-item" aria-pressed={referenceId === null} onClick={() => choose(null)}>{t('loopx.research.bestLabel')}</button>
              {group.arms.map(arm => <button key={arm.armId} className="pop-item" disabled={arm.value === null}
                aria-pressed={referenceId === arm.armId} onClick={() => choose(arm.armId)}>
                <span className="pop-item-text"><span className="pop-item-label">{arm.candidateRef} · {formatMeasurementValue(arm.value, arm.unit)}</span>
                  <small className="pop-item-hint">{arm.findingTitle} · {arm.recordedAt ? formatDateTime(arm.recordedAt) : '—'}{arm.superseded ? ` · ${t('loopx.research.superseded')}` : ''}</small>
                </span>
              </button>)}
            </>;
          }}
        </Popover>
        {referenceId !== null && !reference && <span role="status">{t('loopx.research.referenceMissingHint')}</span>}
      </div>

      <div className="goal-research-table-wrap">
        <table className="goal-research-table">
          <thead>
            <tr>
              <th scope="col">{t('loopx.research.colCandidate')}</th>
              <th scope="col">{t('loopx.research.colValue')}</th>
              <th scope="col">{t(referenceId === null ? 'loopx.research.colDelta' : 'loopx.research.colReferenceDelta')}</th>
              <th scope="col">{t('loopx.research.colFinding')}</th>
              <th scope="col">{t('loopx.research.colRecorded')}</th>
            </tr>
          </thead>
          <tbody>
            {visibleArms.map(arm => {
              const rowClass = [
                arm.isLeader ? 'is-leader' : '',
                arm.superseded ? 'is-superseded' : '',
              ].filter(Boolean).join(' ');
              const isBlocked = arm.status === 'blocked' || Boolean(arm.blockedReason);
              return (
                <tr key={arm.armId} className={rowClass || undefined}>
                  <td>
                    <div className="goal-research-arm-cell">
                      <strong>{arm.candidateRef}</strong>
                      {arm.isTiedLeader && (
                        <span className="goal-research-badge is-leader">{t('loopx.research.tiedLeader')}</span>
                      )}
                      {arm.isLeader && !arm.isTiedLeader && (
                        <span className="goal-research-badge is-leader">{t('loopx.research.leader')}</span>
                      )}
                      {arm.superseded && (
                        <span className="goal-research-badge">{t('loopx.research.superseded')}</span>
                      )}
                      {isBlocked && (
                        <span className="goal-research-badge is-blocked">{arm.status || 'blocked'}</span>
                      )}
                    </div>
                  </td>
                  <td className="goal-research-num">{formatMeasurementValue(arm.value, arm.unit)}</td>
                  <td className="goal-research-num">{formatDeltaValue(referenceId === null ? arm.deltaFromBest
                    : arm.value === null || reference?.value == null ? null
                    : (group.higherIsBetter ? arm.value - reference.value : reference.value - arm.value), arm.unit)}</td>
                  <td>
                    <span>{arm.findingTitle}</span>
                    {arm.status && arm.status !== 'completed' && !isBlocked && (
                      <> · <small>{arm.status}</small></>
                    )}
                    {arm.blockedReason && (
                      <> · <small>{arm.blockedReason}</small></>
                    )}
                  </td>
                  <td>
                    {arm.recordedAt ? <time dateTime={arm.recordedAt}>{formatDateTime(arm.recordedAt)}</time> : '—'}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <details className="goal-research-provenance">
        <summary>{t('loopx.research.provenanceToggle')}</summary>
        <dl className="goal-research-provenance-grid">
          {group.comparisonScope && (
            <div>
              <dt>{t('loopx.research.scopeLabel')}</dt>
              <dd>{group.comparisonScope}</dd>
            </div>
          )}
          {group.inputRevision && (
            <div>
              <dt>{t('loopx.research.inputLabel')}</dt>
              <dd>{group.inputRevision}</dd>
            </div>
          )}
          {group.evaluationRef && (
            <div>
              <dt>{t('loopx.research.evaluationLabel')}</dt>
              <dd>{group.evaluationRef}</dd>
            </div>
          )}
          {provenanceArms.length > 0 && (
            <div>
              <dt>{t('loopx.research.evidenceLabel')}</dt>
              <dd>
                <ul className="goal-research-evidence-list">
                  {provenanceArms.map(arm => (
                    <li key={`${arm.armId}-ev`}>{arm.candidateRef}: {arm.evidenceRef}</li>
                  ))}
                </ul>
              </dd>
            </div>
          )}
        </dl>
      </details>
    </article>
  );
}

function FindingCard({ finding }: { finding: ExploreFindingEntry }) {
  const confidence = formatConfidence(finding.confidence);
  const earlierRevisions = finding.revisions.filter(rev => rev.eventId !== finding.eventId);
  return (
    <article className={`goal-research-card${finding.superseded ? ' is-superseded' : ''}`}>
      <header className="goal-research-card-head">
        <strong>{finding.title}</strong>
        <div className="goal-research-card-meta">
          {finding.status && (
            <span className={`goal-research-badge${finding.status === 'blocked' ? ' is-blocked' : ''}`}>
              {finding.status}
            </span>
          )}
          {finding.superseded && <span className="goal-research-badge">{t('loopx.research.superseded')}</span>}
          {finding.agentId && <span>{t('loopx.research.agentLabel')}: {finding.agentId}</span>}
          {confidence && <span>{confidence}</span>}
          {finding.recordedAt && <time dateTime={finding.recordedAt}>{formatDateTime(finding.recordedAt)}</time>}
        </div>
      </header>
      {finding.summary && <p className="goal-research-card-summary">{finding.summary}</p>}
      {finding.executionObservation && (
        <dl className="goal-research-provenance-grid">
          <ExecutionObservationRow observation={finding.executionObservation} />
        </dl>
      )}
      {finding.blockedReason && (
        <p className="goal-research-blocked">{t('loopx.research.blockedLabel')}: {finding.blockedReason}</p>
      )}
      {finding.evidenceRefs.length > 0 && (
        <details className="goal-research-provenance">
          <summary>{t('loopx.research.evidenceLabel')} ({finding.evidenceRefs.length})</summary>
          <ul className="goal-research-evidence-list">
            {finding.evidenceRefs.map((ref, idx) => <li key={`${finding.eventId}-ev-${idx}`}>{ref}</li>)}
          </ul>
        </details>
      )}
      {earlierRevisions.length > 0 && (
        <details className="goal-research-provenance">
          <summary>{t('loopx.research.revisionsSummary', earlierRevisions.length)}</summary>
          <div className="goal-research-revisions">
            {earlierRevisions.map(rev => (
              <div key={rev.eventId} className="goal-research-card is-superseded">
                <header className="goal-research-card-head">
                  <strong>{rev.title || rev.resultId || rev.eventId}</strong>
                  <div className="goal-research-card-meta">
                    {rev.status && <span className="goal-research-badge">{rev.status}</span>}
                    <span className="goal-research-badge">{t('loopx.research.superseded')}</span>
                    {rev.recordedAt && <time dateTime={rev.recordedAt}>{formatDateTime(rev.recordedAt)}</time>}
                  </div>
                </header>
                {rev.summary && <p className="goal-research-card-summary">{rev.summary}</p>}
                {rev.executionObservation && (
                  <dl className="goal-research-provenance-grid">
                    <ExecutionObservationRow observation={rev.executionObservation} />
                  </dl>
                )}
                {rev.blockedReason && (
                  <p className="goal-research-blocked">{t('loopx.research.blockedLabel')}: {rev.blockedReason}</p>
                )}
              </div>
            ))}
          </div>
        </details>
      )}
    </article>
  );
}

function NodeProgressionList({ nodes }: { nodes: ExploreNodeEntry[] }) {
  if (nodes.length === 0) return null;
  return (
    <section className="goal-research-nodes" aria-label={t('loopx.research.nodesTitle')}>
      <h3>{t('loopx.research.nodesTitle')}</h3>
      <ul className="goal-research-node-list">
        {nodes.map(node => {
          const earlier = node.revisions.filter(rev => rev.eventId !== node.eventId);
          return (
            <li key={node.eventId} className={`goal-research-node-item${node.superseded ? ' is-superseded' : ''}`}>
              <div className="goal-research-card-head">
                <strong>{node.title}</strong>
                <div className="goal-research-card-meta">
                  {node.nodeKind && <span className="goal-research-badge">{node.nodeKind}</span>}
                  {node.status && (
                    <span className={`goal-research-badge${node.status === 'blocked' ? ' is-blocked' : ''}`}>
                      {node.status}
                    </span>
                  )}
                  {node.superseded && <span className="goal-research-badge">{t('loopx.research.superseded')}</span>}
                  {node.agentId && <span>{node.agentId}</span>}
                  {node.recordedAt && <time dateTime={node.recordedAt}>{formatDateTime(node.recordedAt)}</time>}
                </div>
              </div>
              {node.summary && <p className="goal-research-card-summary">{node.summary}</p>}
              {node.blockedReason && (
                <p className="goal-research-blocked">{t('loopx.research.blockedLabel')}: {node.blockedReason}</p>
              )}
              {earlier.length > 0 && (
                <details className="goal-research-provenance">
                  <summary>{t('loopx.research.revisionsSummary', earlier.length)}</summary>
                  <div className="goal-research-revisions">
                    {earlier.map(rev => (
                      <div key={rev.eventId} className="goal-research-node-item">
                        <div className="goal-research-card-head">
                          <strong>{rev.title}</strong>
                          <span className="goal-research-badge">{t('loopx.research.superseded')}</span>
                        </div>
                        {rev.summary && <p className="goal-research-card-summary">{rev.summary}</p>}
                      </div>
                    ))}
                  </div>
                </details>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function downloadJsonSnapshot(filename: string, content: string): void {
  if (typeof document === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
    return;
  }
  const blob = new Blob([content], { type: 'application/json;charset=utf-8' });
  const href = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = href;
  link.download = filename;
  link.rel = 'noopener';
  document.body?.appendChild(link);
  link.click();
  link.remove();
  if (typeof URL.revokeObjectURL === 'function') {
    URL.revokeObjectURL(href);
  }
}

/** Read-only Explore research & multi-arm benchmark comparison section inside GoalDetails. */
function ExploreResearch({
  token,
  goalId,
  onExportSnapshot,
  secondaryAction,
}: {
  token?: string;
  goalId: string;
  secondaryAction?: ReactNode;
  onExportSnapshot?: (payload: { filename: string; content: string; recordCount: number }) => void;
}) {
  const [state, setState] = useState<ResearchLoadState>(INITIAL_STATE);
  const [subview, setSubview] = useState<ResearchSubview>('comparison');
  const [selectedCandidate, setSelectedCandidate] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [exportNotice, setExportNotice] = useState<{ kind: 'ok' | 'error'; message: string } | null>(null);
  const generation = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const snapshotRef = useRef<{ events: ExploreHistoryEvent[]; total: number; nextCursor: string | null }>({
    events: [],
    total: 0,
    nextCursor: null,
  });
  const usedCursorsRef = useRef<Set<string>>(new Set());

  const resetFilters = useCallback(() => {
    setQuery('');
    setStatusFilter('');
    setDateFrom('');
    setDateTo('');
    setSelectedCandidate(null);
    setExportNotice(null);
  }, []);

  useEffect(() => {
    resetFilters();
  }, [goalId, resetFilters]);

  const loadInitial = useCallback(async () => {
    const current = ++generation.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setSelectedCandidate(null);
    usedCursorsRef.current = new Set();
    snapshotRef.current = { events: [], total: 0, nextCursor: null };
    setState({ ...INITIAL_STATE, loading: true });
    try {
      const page = await fetchExploreHistoryPage(token, goalId, null, controller.signal);
      if (current !== generation.current) return;
      if (page.items.length === 0 && page.nextCursor !== null) {
        throw new ActionError(409, 'snapshot_drift', 'Explore history returned an empty page with a continuation cursor');
      }
      const merged = mergeExploreHistoryEvents([], page.items, goalId);
      snapshotRef.current = { events: merged, total: page.total, nextCursor: page.nextCursor };
      setState({
        events: merged,
        total: page.total,
        nextCursor: page.nextCursor,
        loaded: true,
        loading: false,
        loadingMore: false,
        error: null,
      });
    } catch (cause) {
      if (current !== generation.current || controller.signal.aborted) return;
      snapshotRef.current = { events: [], total: 0, nextCursor: null };
      setState({
        events: [],
        total: 0,
        nextCursor: null,
        loaded: false,
        loading: false,
        loadingMore: false,
        error: toResearchError(cause, 'initial'),
      });
    }
  }, [token, goalId]);

  const loadMore = useCallback(async () => {
    const snap = snapshotRef.current;
    if (!snap.nextCursor || state.loadingMore) return;
    if (usedCursorsRef.current.has(snap.nextCursor)) {
      setState(prev => ({
        ...prev,
        loadingMore: false,
        error: toResearchError(new ActionError(409, 'snapshot_drift', 'Repeated Explore history cursor'), 'initial'),
      }));
      return;
    }
    const cursor = snap.nextCursor;
    const current = generation.current;
    const controller = new AbortController();
    abortRef.current = controller;
    setState(prev => ({ ...prev, loadingMore: true, error: null }));
    try {
      const page = await fetchExploreHistoryPage(token, goalId, cursor, controller.signal);
      if (current !== generation.current) return;
      if (
        page.total !== snap.total ||
        (page.items.length === 0 && page.nextCursor !== null) ||
        (page.nextCursor !== null && (page.nextCursor === cursor || usedCursorsRef.current.has(page.nextCursor)))
      ) {
        throw new ActionError(409, 'snapshot_drift', 'Explore history snapshot changed while paging');
      }
      // Validate merge BEFORE React setState so conflicting replays never throw inside a state updater.
      const merged = mergeExploreHistoryEvents(snap.events, page.items, goalId);
      usedCursorsRef.current.add(cursor);
      snapshotRef.current = { events: merged, total: page.total, nextCursor: page.nextCursor };
      setState({
        events: merged,
        total: page.total,
        nextCursor: page.nextCursor,
        loaded: true,
        loading: false,
        loadingMore: false,
        error: null,
      });
    } catch (cause) {
      if (current !== generation.current || controller.signal.aborted) return;
      const isSnapshotDrift = cause instanceof ActionError && cause.code === 'snapshot_drift';
      setState(prev => ({
        ...prev,
        loadingMore: false,
        error: toResearchError(cause, isSnapshotDrift ? 'initial' : 'more'),
      }));
    }
  }, [token, goalId, state.loadingMore]);

  useEffect(() => {
    void loadInitial();
    return () => {
      generation.current++;
      abortRef.current?.abort();
    };
  }, [loadInitial]);

  const dateRangeValid = useMemo(
    () => validResearchDateRange({ from: dateFrom || undefined, to: dateTo || undefined }),
    [dateFrom, dateTo],
  );
  const hasActiveFilters = Boolean(query.trim() || statusFilter || dateFrom || dateTo);
  const availableStatuses = useMemo(() => collectResearchStatuses(state.events), [state.events]);
  const filteredEvents = useMemo(
    () => (
      !hasActiveFilters
        ? state.events
        : searchResearchRecords(state.events, query, statusFilter, undefined, {
            ...(dateFrom ? { from: dateFrom } : {}),
            ...(dateTo ? { to: dateTo } : {}),
          })
    ),
    [state.events, hasActiveFilters, query, statusFilter, dateFrom, dateTo],
  );

  const visibleEventIds = useMemo(
    () => (hasActiveFilters ? new Set(filteredEvents.map(event => event.event_id)) : undefined),
    [hasActiveFilters, filteredEvents],
  );

  const fullProjection = useMemo(
    () => (state.loaded ? projectExploreComparison(state.events, goalId, state.total) : null),
    [state.loaded, state.events, goalId, state.total],
  );
  const projection = useMemo(
    () => (
      !state.loaded
        ? null
        : visibleEventIds
          ? projectExploreComparison(state.events, goalId, state.total, visibleEventIds)
          : fullProjection
    ),
    [state.loaded, visibleEventIds, state.events, goalId, state.total, fullProjection],
  );

  const handleExport = useCallback(() => {
    if (!dateRangeValid) {
      setExportNotice({ kind: 'error', message: t('loopx.research.invalidDateRange') });
      return;
    }
    try {
      const exportedAt = new Date().toISOString();
      const historyComplete = state.nextCursor === null && state.events.length >= state.total;
      const content = exportResearchRecords({
        goalId,
        events: state.events,
        query,
        status: statusFilter,
        ...(dateFrom ? { from: dateFrom } : {}),
        ...(dateTo ? { to: dateTo } : {}),
        complete: historyComplete,
        stale: state.error !== null,
        exportedAt,
      });
      const filename = researchSnapshotFilename(goalId, exportedAt);
      const recordCount = filteredEvents.length;
      if (onExportSnapshot) {
        onExportSnapshot({ filename, content, recordCount });
      } else {
        downloadJsonSnapshot(filename, content);
      }
      setExportNotice({ kind: 'ok', message: t('loopx.research.exportedNotice', recordCount) });
    } catch (cause) {
      const detail = cause instanceof Error ? cause.message : String(cause);
      setExportNotice({ kind: 'error', message: t('loopx.research.exportError', detail) });
    }
  }, [
    dateRangeValid,
    state.nextCursor,
    state.events,
    state.total,
    state.error,
    goalId,
    query,
    statusFilter,
    dateFrom,
    dateTo,
    filteredEvents.length,
    onExportSnapshot,
  ]);

  if (state.loading && !state.loaded) {
    return <p className="goal-empty" role="status">{t('common.loading')}</p>;
  }

  if (state.error && !state.loaded) {
    return (
      <div className="goal-research" aria-busy="false">
        <div className="goal-research-toolbar">{secondaryAction}</div>
        <p className="goal-failure" role="alert">
          {state.error.message}{' '}
          <button type="button" className="ghost" onClick={() => void loadInitial()}>{t('common.retry')}</button>
        </p>
      </div>
    );
  }

  if (!projection || !fullProjection) return null;

  const hasLoadedContent =
    fullProjection.comparisonGroups.length > 0 ||
    fullProjection.findings.length > 0 ||
    fullProjection.nodes.length > 0;
  const hasAnyContent =
    projection.comparisonGroups.length > 0 ||
    projection.findings.length > 0 ||
    projection.nodes.length > 0;
  const hasMore = state.nextCursor !== null;

  if (!hasLoadedContent && !hasMore && !state.error) {
    return (
      <div className="goal-research">
        <div className="goal-research-toolbar">
          <span className="goal-empty">{t('loopx.research.empty')}</span>
          {secondaryAction}
          <button type="button" className="ghost" onClick={() => void loadInitial()}>{t('loopx.research.refresh')}</button>
        </div>
      </div>
    );
  }

  const hasComparison = projection.comparisonGroups.length > 0;
  const activeSubview: ResearchSubview = hasComparison ? subview : 'findings';
  const showPartialBanner = state.nextCursor !== null || !fullProjection.complete;

  return (
    <div className="goal-research" aria-busy={state.loading || state.loadingMore}>
      <div className="goal-research-toolbar">
        <div className="goal-research-controls">
          {hasComparison && (
            <div className="goal-tasks-view-toggle" role="group" aria-label={t('loopx.tabResearch')}>
              <button
                type="button"
                aria-pressed={activeSubview === 'comparison'}
                onClick={() => setSubview('comparison')}
              >
                {t('loopx.research.subviewComparison')}
              </button>
              <button
                type="button"
                aria-pressed={activeSubview === 'findings'}
                onClick={() => setSubview('findings')}
              >
                {t('loopx.research.subviewFindings')}
              </button>
            </div>
          )}
        </div>
        <div className="goal-research-actions">
          {secondaryAction}
          <button
            type="button"
            className="ghost"
            disabled={!dateRangeValid}
            onClick={handleExport}
          >
            {t('loopx.research.exportJson')}
          </button>
          <button type="button" className="ghost" onClick={() => void loadInitial()}>
            {t('loopx.research.refresh')}
          </button>
        </div>
      </div>

      {hasLoadedContent && (
        <div className="goal-research-query-bar" role="search" aria-label={t('loopx.research.searchLabel')}>
          <input
            type="search"
            className="goal-research-search"
            aria-label={t('loopx.research.searchLabel')}
            placeholder={t('loopx.research.searchPlaceholder')}
            value={query}
            onChange={event => {
              setQuery(event.target.value);
              setExportNotice(null);
            }}
          />
          {availableStatuses.length > 0 && (
            <select
              className="goal-research-select"
              aria-label={t('loopx.research.statusFilterLabel')}
              value={statusFilter}
              onChange={event => {
                setStatusFilter(event.target.value);
                setExportNotice(null);
              }}
            >
              <option value="">{t('loopx.research.statusAll')}</option>
              {availableStatuses.map(status => (
                <option key={status} value={status}>{status}</option>
              ))}
            </select>
          )}
          <label className="goal-research-date-field">
            <span>{t('loopx.research.dateFromLabel')}</span>
            <input
              type="date"
              className="goal-research-date"
              aria-label={t('loopx.research.dateFromLabel')}
              value={dateFrom}
              onChange={event => {
                setDateFrom(event.target.value);
                setExportNotice(null);
              }}
            />
          </label>
          <label className="goal-research-date-field">
            <span>{t('loopx.research.dateToLabel')}</span>
            <input
              type="date"
              className="goal-research-date"
              aria-label={t('loopx.research.dateToLabel')}
              value={dateTo}
              onChange={event => {
                setDateTo(event.target.value);
                setExportNotice(null);
              }}
            />
          </label>
          {hasActiveFilters && (
            <button type="button" className="ghost" onClick={resetFilters}>
              {t('loopx.research.clearFilters')}
            </button>
          )}
        </div>
      )}

      {!dateRangeValid && (
        <p className="goal-failure" role="alert">{t('loopx.research.invalidDateRange')}</p>
      )}

      {hasActiveFilters && dateRangeValid && (
        <p className="goal-research-match-count" role="status">
          {t('loopx.research.matchCount', filteredEvents.length, state.events.length)}
        </p>
      )}

      {exportNotice && (
        <p
          className={exportNotice.kind === 'error' ? 'goal-failure' : 'goal-research-export-status'}
          role={exportNotice.kind === 'error' ? 'alert' : 'status'}
        >
          {exportNotice.message}
        </p>
      )}

      {state.error && (
        <p className="goal-failure" role="alert">
          {state.error.message}{' '}
          <button
            type="button"
            className="ghost"
            onClick={() => void (state.error?.phase === 'more' ? loadMore() : loadInitial())}
          >
            {t('common.retry')}
          </button>
        </p>
      )}

      {showPartialBanner && (
        <div className="goal-research-banner" role="status">
          <span>{t('loopx.research.partialBanner', fullProjection.loadedEvents, fullProjection.totalEvents)}</span>
          {state.nextCursor !== null && (
            <button
              type="button"
              className="ghost"
              disabled={state.loadingMore}
              onClick={() => void loadMore()}
            >
              {state.loadingMore ? t('common.loading') : t('loopx.research.loadMore')}
            </button>
          )}
        </div>
      )}

      {hasActiveFilters && dateRangeValid && !hasAnyContent && (
        <div className="goal-research-banner" role="status">
          <span>{t('loopx.research.noMatchingRecords')}</span>
          <button type="button" className="ghost" onClick={resetFilters}>
            {t('loopx.research.clearFilters')}
          </button>
        </div>
      )}

      {hasAnyContent && (
        <GoalResearchTimeline
          goalId={goalId}
          events={state.events}
          visibleEventIds={visibleEventIds}
          complete={state.nextCursor === null && state.events.length >= state.total && !hasActiveFilters}
          partialLoaded={state.nextCursor !== null || !fullProjection.complete}
          loadedCount={fullProjection.loadedEvents}
          totalCount={fullProjection.totalEvents}
        />
      )}

      {hasAnyContent && (activeSubview === 'comparison' ? (
        <>
          {projection.candidateRefs.length > 1 && (
            <div
              className="goal-research-filters"
              role="group"
              aria-label={t('loopx.research.candidateFilterLabel')}
            >
              <button
                type="button"
                className="steward-tier-filter"
                aria-pressed={selectedCandidate === null}
                onClick={() => setSelectedCandidate(null)}
              >
                {t('loopx.research.filterAllCandidates', projection.candidateRefs.length)}
              </button>
              {projection.candidateRefs.map(candidate => (
                <button
                  key={candidate}
                  type="button"
                  className="steward-tier-filter"
                  aria-pressed={selectedCandidate === candidate}
                  onClick={() => setSelectedCandidate(prev => (prev === candidate ? null : candidate))}
                >
                  {candidate}
                </button>
              ))}
            </div>
          )}

          <div className="goal-research-groups">
            {projection.comparisonGroups.map(group => (
              <ComparisonGroupCard key={`${goalId}:${group.key}`} group={group} selectedCandidate={selectedCandidate} />
            ))}
          </div>

          <p className="goal-research-footnote">{t('loopx.research.comparisonFootnote')}</p>
        </>
      ) : (
        <>
          {!hasComparison && (
            <p className="goal-research-footnote">{t('loopx.research.noMeasurements')}</p>
          )}
          <section className="goal-research-findings" aria-label={t('loopx.research.findingsTitle')}>
            <h3>{t('loopx.research.findingsTitle')}</h3>
            {projection.findings.length > 0
              ? projection.findings.map(finding => <FindingCard key={finding.eventId} finding={finding} />)
              : <p className="goal-empty">{t('loopx.research.noFindings')}</p>}
          </section>
          <NodeProgressionList nodes={projection.nodes} />
        </>
      ))}
    </div>
  );
}

export interface YardstickFidelitySummary {
  pairedAbbaActive: boolean;
  pairedAbbaRequired: boolean;
  sealedHoldoutCount: number;
  externalPackCount: number;
  promotedPoints: number;
  totalPoints: number;
  voidedDiagnosticCount: number;
  voidedDiagnosticRefs: string[];
  unpairedDiagnosticCount: number;
  unpairedDiagnosticRefs: string[];
  plainUnpairedDiagnosticCount: number;
  plainUnpairedDiagnosticRefs: string[];
  highJitterDiagnosticCount: number;
  highJitterDiagnosticRefs: string[];
  bestCandidateRef: string | null;
  branchingRecommended: boolean;
}

/** Pure projection of multi-point Yardstick fidelity, M1 frontier-bias cliff protection, and counterfactual continuation anchor. */
export function summarizeYardstickFidelity(tree: AcceptanceTreeView): YardstickFidelitySummary {
  const pairedAbbaObserved = tree.metrics.some(m =>
    m.history.some(pt => pt.runnerStrategy === 'paired_abba'),
  );
  const pairedAbbaRequired =
    tree.pairedAbbaActive || tree.metrics.some(m => m.runnerStrategy === 'paired_abba');
  const sealedHoldoutCount =
    tree.gates.filter(g => g.sealedHoldout).length + tree.metrics.filter(m => m.sealedHoldout).length;
  const externalPackIds = new Set(tree.gates.map(g => g.externalPackId).filter((id): id is string => Boolean(id)));
  let promotedPoints = 0;
  let totalPoints = 0;
  let voidedDiagnosticCount = 0;
  let plainUnpairedDiagnosticCount = 0;
  let highJitterDiagnosticCount = 0;
  const voidedSet = new Set<string>();
  const unpairedSet = new Set<string>();
  const plainUnpairedSet = new Set<string>();
  const highJitterSet = new Set<string>();
  for (const metric of tree.metrics) {
    for (const pt of metric.history) {
      totalPoints += 1;
      if (pt.status === 'promoted') promotedPoints += 1;
      if (pt.status === 'diagnostic_only') {
        if (pt.failingGateIds.length > 0) {
          voidedDiagnosticCount += 1;
          voidedSet.add(pt.candidateRef);
        } else {
          unpairedSet.add(pt.candidateRef);
          if (typeof pt.relativeVariance === 'number' && pt.relativeVariance > PAIRED_ABBA_VARIANCE_THRESHOLD) {
            highJitterDiagnosticCount += 1;
            highJitterSet.add(pt.candidateRef);
          } else {
            plainUnpairedDiagnosticCount += 1;
            plainUnpairedSet.add(pt.candidateRef);
          }
        }
      }
    }
  }
  const primary = tree.metrics.find(m => m.primary) ?? tree.metrics[0] ?? null;
  const bestCandidateRef = tree.turnGuidance?.bestCandidateRef ?? primary?.bestCandidateRef ?? null;
  const branchingRecommended =
    tree.l4BranchingActive
    || tree.milestoneStatus === 'stalled_l4_branching'
    || tree.turnGuidance?.kind === 'stalled_l4_branching'
    || tree.metrics.some(m => m.l4Escalated);
  return {
    pairedAbbaActive: pairedAbbaObserved,
    pairedAbbaRequired,
    sealedHoldoutCount,
    externalPackCount: externalPackIds.size,
    promotedPoints,
    totalPoints,
    voidedDiagnosticCount,
    voidedDiagnosticRefs: [...voidedSet],
    unpairedDiagnosticCount: plainUnpairedDiagnosticCount + highJitterDiagnosticCount,
    unpairedDiagnosticRefs: [...unpairedSet],
    plainUnpairedDiagnosticCount,
    plainUnpairedDiagnosticRefs: [...plainUnpairedSet],
    highJitterDiagnosticCount,
    highJitterDiagnosticRefs: [...highJitterSet],
    bestCandidateRef,
    branchingRecommended,
  };
}

function ResearchYardstickFidelity({ tree }: { tree: AcceptanceTreeView }) {
  const summary = useMemo(() => summarizeYardstickFidelity(tree), [tree]);
  const samplingLabel = summary.totalPoints === 0
    ? (summary.pairedAbbaRequired
        ? t('loopx.research.fidelity.samplingUnmeasuredAbbaPlan')
        : t('loopx.research.fidelity.samplingUnmeasured'))
    : summary.pairedAbbaActive
      ? t('loopx.research.fidelity.samplingAbba')
      : summary.pairedAbbaRequired
        ? t('loopx.research.fidelity.samplingPendingAbba')
        : t('loopx.research.fidelity.samplingSingle');
  return (
    <details className="goal-research-provenance goal-research-fidelity" data-testid="research-yardstick-fidelity">
      <summary>
        {t('loopx.research.fidelity.toggle', samplingLabel, summary.promotedPoints, summary.totalPoints)}
      </summary>
      <dl className="goal-research-provenance-grid">
        <div>
          <dt>{t('loopx.research.fidelity.holdoutLabel')}</dt>
          <dd>{t('loopx.research.fidelity.holdoutValue', summary.sealedHoldoutCount, summary.externalPackCount)}</dd>
        </div>
        <div>
          <dt>{t('loopx.research.fidelity.cliffLabel')}</dt>
          <dd>
            {summary.totalPoints === 0
              ? (summary.pairedAbbaRequired
                  ? t('loopx.research.fidelity.cliffUnmeasuredAbbaPlan')
                  : t('loopx.research.fidelity.cliffUnmeasured'))
              : (
                  <>
                    {summary.voidedDiagnosticCount > 0
                      ? t('loopx.research.fidelity.cliffVoided', summary.voidedDiagnosticCount, summary.voidedDiagnosticRefs.join(', '))
                      : t('loopx.research.fidelity.cliffClean')}
                    {summary.plainUnpairedDiagnosticCount > 0
                      ? ` · ${t('loopx.research.fidelity.unpairedDiagnostic', summary.plainUnpairedDiagnosticCount, summary.plainUnpairedDiagnosticRefs.join(', '))}`
                      : ''}
                    {summary.highJitterDiagnosticCount > 0
                      ? ` · ${t('loopx.research.fidelity.highJitterDiagnostic', summary.highJitterDiagnosticCount, summary.highJitterDiagnosticRefs.join(', '))}`
                      : ''}
                  </>
                )}
          </dd>
        </div>
        <div>
          <dt>{t('loopx.research.fidelity.checkpointLabel')}</dt>
          <dd>
            {summary.bestCandidateRef
              ? (summary.branchingRecommended
                  ? t('loopx.research.fidelity.checkpointBranching', summary.bestCandidateRef)
                  : t('loopx.research.fidelity.checkpointReady', summary.bestCandidateRef))
              : t('loopx.research.fidelity.checkpointNone')}
          </dd>
        </div>
      </dl>
    </details>
  );
}

export function GoalResearch(props: Parameters<typeof ExploreResearch>[0] & { machineAvailable?: boolean; goal?: LoopxGoal }) {
  const canProbeCaseStudy = props.machineAvailable !== false && Boolean(props.token);
  const [liveAcceptance, setLiveAcceptance] = useState<{ goalId: string; tree: AcceptanceTreeView | null }>({
    goalId: props.goalId,
    tree: null,
  });
  useEffect(() => {
    setLiveAcceptance({ goalId: props.goalId, tree: null });
    if (!canProbeCaseStudy || !props.token) return;
    const controller = new AbortController();
    void readAcceptance(props.token, props.goalId, controller.signal)
      .then(readback => {
        if (controller.signal.aborted || readback.goalId !== props.goalId) return;
        const nextTree = readback.contract?.acceptanceTree ?? null;
        setLiveAcceptance(prev => ({
          goalId: props.goalId,
          tree: prev.goalId === props.goalId ? selectNewestAcceptanceTree(nextTree, prev.tree) : nextTree,
        }));
      })
      .catch(() => {
        // Leave prop-backed tree and ExploreResearch intact when live acceptance is unavailable.
      });
    return () => controller.abort();
  }, [canProbeCaseStudy, props.goalId, props.token]);

  const propTree = props.goal?.acceptance?.goalId === props.goalId
    ? (props.goal.acceptance.contract?.acceptanceTree ?? null)
    : null;
  const scopedLiveTree = liveAcceptance.goalId === props.goalId ? liveAcceptance.tree : null;
  const activeTree = selectNewestAcceptanceTree(scopedLiveTree, propTree);
  const metricTree = activeTree?.metrics.length ? activeTree : null;
  const [readingMode, setReadingMode] = useState<'case' | 'records'>('case');
  const [selectedPackId, setSelectedPackId] = useState<string | null>(null);
  const [caseState, setCaseState] = useState<{
    data: CaseStudyCatalogRead | null;
    loading: boolean;
    error: string | null;
    everHadStudy: boolean;
  }>({ data: null, loading: false, error: null, everHadStudy: false });
  const caseAbortRef = useRef<AbortController | null>(null);

  const loadCaseStudy = useCallback(
    async (packId: string | null) => {
      if (!canProbeCaseStudy) return;
      caseAbortRef.current?.abort();
      const controller = new AbortController();
      caseAbortRef.current = controller;
      setCaseState(prev => ({ ...prev, loading: true, error: null }));
      try {
        const read = await readCaseStudyCatalog(props.token, props.goalId, packId, controller.signal);
        if (controller.signal.aborted) return;
        const hasStudy =
          Boolean(read.pack?.case_study) ||
          read.catalog.packs.some(item => Boolean(item.case_study_summary));
        setCaseState(prev => ({
          data: read,
          loading: false,
          error: null,
          everHadStudy: prev.everHadStudy || hasStudy,
        }));
      } catch (cause) {
        if (controller.signal.aborted) return;
        // Goals without registered trajectory packs return 400/404; leave ExploreResearch untouched.
        if (cause instanceof ActionError && (cause.status === 400 || cause.status === 404) && packId === null) {
          setCaseState({ data: null, loading: false, error: null, everHadStudy: false });
          return;
        }
        const detail = cause instanceof Error ? cause.message : String(cause);
        setCaseState(prev => ({
          ...prev,
          loading: false,
          error: prev.everHadStudy || packId !== null ? detail : null,
        }));
      }
    },
    [canProbeCaseStudy, props.token, props.goalId],
  );

  useEffect(() => {
    setReadingMode('case');
    setSelectedPackId(null);
    setCaseState({ data: null, loading: false, error: null, everHadStudy: false });
    if (canProbeCaseStudy) {
      void loadCaseStudy(null);
    }
    return () => caseAbortRef.current?.abort();
  }, [props.goalId, props.token, canProbeCaseStudy, loadCaseStudy]);

  const secondaryTools =
    props.machineAvailable === false ? null : (
      <>
        <ResearchUsageComparison token={props.token} goalId={props.goalId} />
        <ResearchTurnCosts key={`${props.goalId}:${props.token ?? ''}`} token={props.token} goalId={props.goalId} />
      </>
    );

  const hasCaseCapability =
    caseState.everHadStudy ||
    Boolean(caseState.data?.pack?.case_study) ||
    Boolean(caseState.data?.catalog.packs.some(item => Boolean(item.case_study_summary)));

  return (
    <>
      {metricTree && (
        <>
          <AcceptanceTreeAdaptiveCard tree={metricTree} compact />
          <ResearchYardstickFidelity tree={metricTree} />
        </>
      )}
      {hasCaseCapability && (
        <div className="goal-research-mode-bar">
          <div className="goal-tasks-view-toggle" role="group" aria-label={t('loopx.tabResearch')}>
            <button
              type="button"
              aria-pressed={readingMode === 'case'}
              onClick={() => setReadingMode('case')}
            >
              {t('loopx.caseStudy.modeCase')}
            </button>
            <button
              type="button"
              aria-pressed={readingMode === 'records'}
              onClick={() => setReadingMode('records')}
            >
              {t('loopx.caseStudy.modeRecords')}
            </button>
          </div>
        </div>
      )}
      {hasCaseCapability && readingMode === 'case' ? (
        <div className="goal-research" aria-busy={caseState.loading}>
          {caseState.error && (
            <p className="goal-failure" role="alert">
              {caseState.error}{' '}
              <button
                type="button"
                className="ghost"
                onClick={() => void loadCaseStudy(selectedPackId)}
              >
                {t('common.retry')}
              </button>
            </p>
          )}
          {caseState.data ? (
            <ResearchCaseStudyArticle
              token={props.token}
              goalId={props.goalId}
              parentGoalId={props.goal?.parentId ?? null}
              packs={caseState.data.catalog.packs}
              pack={caseState.data.pack}
              unreadablePacks={Boolean(caseState.data.catalog.unreadable_pack_ids?.length)}
              onSelectPack={nextId => {
                setSelectedPackId(nextId);
                void loadCaseStudy(nextId);
              }}
              toolbarRight={secondaryTools}
            />
          ) : caseState.loading ? (
            <p className="goal-empty" role="status">{t('common.loading')}</p>
          ) : null}
        </div>
      ) : (
        <ExploreResearch
          {...props}
          secondaryAction={secondaryTools}
        />
      )}
    </>
  );
}
