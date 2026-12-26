import { useContext, useCallback, useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import type { GoalSurfaceDataModel } from '../a2ui/goal-surface';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { goalDisplayTitle, isRedundantGoalSummary } from '../loopx/goal-summary';
import { DiscussItem, GoalItemActions } from './GoalItemActions';
import { GoalDeliveryGraph } from './GoalDeliveryGraph';
import { IconAlertTriangle, IconChevron, IconShield } from './icons';
import {
  adoptPlan,
  bindMountedVerifyTreePacks,
  bootstrapGoalAcceptanceTree,
  createAcceptanceTreeReadArbiter,
  criterionStates,
  gateCounts,
  displayStatus,
  mergeAcceptanceReadback,
  operateAcceptance,
  PAIRED_ABBA_VARIANCE_THRESHOLD,
  readAcceptance,
  readPreparedPlan,
  resolveAcceptanceTreeView,
  resolveTreeOwnerGate,
  runGoalAcceptanceTree,
  type AcceptanceOperation,
  type AcceptanceStatus,
  type AcceptanceTreeReadArbiter,
  type AcceptanceTreeView,
  type Contract,
  type GateNodeView,
  type MetricNodeView,
  type MountedPackView,
  type MountedVerifyTreeView,
  type Observation,
  type PreparedPlan,
  type Readback,
  type TurnGuidanceView,
} from '../loopx/acceptance';
import type { HomeTarget } from '../loopx/goal-home';
import type { LoopxGoal } from '../loopx/status';
import { Dialog } from './Dialog';

const REFRESH_MS = 15000;

interface ProgressProps {
  data: GoalSurfaceDataModel;
  detail?: LoopxGoalDetail;
}

/** Reader-owned, read-only evidence remains visible even under a saved custom layout. */
export function GoalVerification({ data, detail, tree, onOpenAcceptance }: ProgressProps & {
  tree: AcceptanceTreeView | null;
  onOpenAcceptance?: () => void;
}) {
  return <>
    {tree && <AcceptanceTreeAdaptiveCard tree={tree} editorial onOpenAcceptance={onOpenAcceptance} />}
    {data.mountedVerifyTree && <UnifiedVerifyTreeExplorer mounted={data.mountedVerifyTree} />}
    {data.deliveryChecks && <DeliveryChecks data={data} detail={detail} hasAcceptanceTree={Boolean(tree)}
      onOpenAcceptance={onOpenAcceptance} />}
  </>;
}

function PackStatusDetails({ status }: { status: 'absent' | 'unavailable' }) {
  return <details className="acceptance-tree-tech delivery-pack-status" data-testid="delivery-pack-status"
    data-pack-status={status}>
    <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
    <p>{t(status === 'absent' ? 'loopx.delivery.absent' : 'loopx.delivery.unavailable')}</p>
  </details>;
}

export function DeliveryChecks({ data, detail, hasAcceptanceTree = Boolean(data.acceptanceTree), onOpenAcceptance }: ProgressProps & {
  hasAcceptanceTree?: boolean;
  onOpenAcceptance?: () => void;
}) {
  const tasks = data.executionTasks;
  const guards = data.verifySummary?.guards ?? [];
  const rows = (data.deliveryChecks ?? []).filter(row => row.source !== 'core' || !tasks
    || row.group !== 'other' || !isRedundantGoalSummary(detail?.title ?? data.goal.title, row.title));
  const hasTasks = (tasks?.total ?? 0) > 0 || (tasks?.items.length ?? 0) > 0;
  if (!rows.length && !hasTasks && !guards.length) {
    const packStatus = data.verifySummary?.packStatus;
    if (data.mountedVerifyTree || !packStatus || packStatus === 'attached') return null;
    // An absent verification pack says nothing about whether a native acceptance tree exists.
    // Keep that package fact separate from the "no criteria" and "acceptance read failed" guides.
    if (hasAcceptanceTree) return <PackStatusDetails status={packStatus} />;
    return <AcceptanceEmptyGuide
      unavailable={packStatus === 'unavailable'}
      goalTitle={data.goal.title}
      onOpenAcceptance={onOpenAcceptance}
    />;
  }
  return <section className="gs-card gs-delivery" data-testid="goal-delivery">
    {rows.length > 0 || hasTasks ? (
      <GoalDeliveryGraph key={data.goal.id} rows={rows} data={data} detail={detail} />
    ) : (
      <div className="gs-between">
        <h3 className="gs-title">{t(data.mountedVerifyTree ? 'loopx.delivery.results' : 'loopx.delivery.title')}</h3>
      </div>
    )}
    {guards.map((guard, i) => <details className="gs-check-text" key={i}>
      <summary><span>{guard.reason || guard.evidenceRequired}</span><IconChevron open size={15} /></summary>
      <div className="gs-check-body">
        {guard.reason && <p>{guard.evidenceRequired}</p>}
        <DiscussItem inline next={guard.reason || guard.evidenceRequired} />
      </div>
    </details>)}
    {!data.mountedVerifyTree && (data.verifySummary?.packStatus === 'absent'
      || data.verifySummary?.packStatus === 'unavailable') &&
      <PackStatusDetails status={data.verifySummary.packStatus} />}
  </section>;
}

function formatTreeValue(value: number | null, unit: string): string {
  if (value === null) return t('loopx.accept.tree.unmeasured');
  const formatted = Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
  return unit ? `${formatted} ${unit}` : formatted;
}

function gateChipState(gate: GateNodeView): AcceptanceStatus {
  return gate.verdict === 'passed' ? 'accepted' : gate.verdict === 'failed' ? 'failed' : 'unverified';
}

/** Discussion is an existing conversation action, never a second task or state owner. */
function useTreeDiscuss(fallback?: (draft: string) => void) {
  const actions = useContext(GoalItemActions);
  const discuss = actions?.discuss ?? fallback;
  return discuss ? (draft: string) => discuss(draft) : undefined;
}

function gateDiscussionDraft(tree: AcceptanceTreeView, gate: GateNodeView): string {
  const failed = gate.verdict === 'failed';
  return [
    t(failed ? 'loopx.accept.tree.discussFailedGate' : 'loopx.accept.tree.discussOpenGate', gate.title),
    `gate_id: ${gate.id}`,
    `verdict: ${gate.verdict}`,
    gate.thresholdLabel ? `threshold: ${gate.thresholdLabel}` : null,
    gate.counterexampleRef ? `counterexample_ref: ${gate.counterexampleRef}` : null,
    `tree_revision: ${tree.revision}`,
    `recommended_action: ${gate.counterexampleRef ? 'reproduce_counterexample_and_repair' : failed ? 'repair_failed_gate_and_rerun' : 'verify_or_complete_gate'}`,
  ].filter(Boolean).join('\n');
}

function guidanceOriginalText(guidance: TurnGuidanceView): string {
  const text = guidance.kind === 'stalled_l4_branching'
    ? `${
        guidance.recommendedAction === 'retain_verified_checkpoint_budget_exhausted'
          ? t(
              'loopx.accept.tree.guidanceL4BudgetStop',
              guidance.bestCandidateRef ?? 'best',
              guidance.budgetFeasibilityStatus ?? 'deadline_infeasible',
            )
          : guidance.recommendedAction === 'probe_counterfactual_mechanism_before_switching'
            ? guidance.budgetFeasibilityStatus === 'deadline_infeasible' ||
              guidance.budgetFeasibilityStatus === 'token_infeasible' ||
              guidance.budgetFeasibilityStatus === 'eval_slot_infeasible'
              ? t(
                  'loopx.accept.tree.guidanceL4FallbackProbe',
                  guidance.bestCandidateRef ?? 'best',
                  guidance.budgetFeasibilityStatus,
                )
              : t('loopx.accept.tree.guidanceL4Probe', guidance.bestCandidateRef ?? 'best')
            : t('loopx.accept.tree.guidanceL4', guidance.bestCandidateRef ?? 'best')
      }${
        guidance.deadEndExclusions && guidance.deadEndExclusions.length > 0
          ? ` · ${t('loopx.accept.tree.guidanceL4Exclusions', guidance.deadEndExclusions.join(', '))}`
          : ''
      }`
    : guidance.kind === 'noise_limited_micro_gains'
      ? t('loopx.accept.tree.guidanceNoiseAbba', guidance.probeCandidateRef ?? 'candidate')
      : t('loopx.accept.tree.guidanceM1', guidance.failingGateIds.join(', ') || 'gate');
  return text;
}

function guidancePlainText(guidance: TurnGuidanceView): { title: string; body: string } {
  if (guidance.kind === 'blocked_m1_prerequisite') {
    return { title: t('loopx.accept.tree.guidanceM1Title'), body: t('loopx.accept.tree.guidanceM1Body') };
  }
  if (guidance.kind === 'noise_limited_micro_gains') {
    return { title: t('loopx.accept.tree.guidanceNoiseTitle'), body: t('loopx.accept.tree.guidanceNoiseBody') };
  }
  if (guidance.recommendedAction === 'retain_verified_checkpoint_budget_exhausted') {
    return { title: t('loopx.accept.tree.guidanceL4HoldTitle'), body: t('loopx.accept.tree.guidanceL4HoldBody') };
  }
  if (guidance.recommendedAction === 'probe_counterfactual_mechanism_before_switching') {
    return { title: t('loopx.accept.tree.guidanceProbeTitle'), body: t('loopx.accept.tree.guidanceProbeBody') };
  }
  return { title: t('loopx.accept.tree.guidanceBranchTitle'), body: t('loopx.accept.tree.guidanceBranchBody') };
}

function guidanceDiscussionDraft(tree: AcceptanceTreeView, guidance: TurnGuidanceView, plain: { title: string; body: string }): string {
  return [
    t('loopx.accept.tree.discussGuidance', plain.title),
    plain.body,
    `turn_guidance: ${guidance.kind}`,
    `recommended_action: ${guidance.recommendedAction}`,
    guidance.failingGateIds.length ? `failing_gate_ids: ${guidance.failingGateIds.join(', ')}` : null,
    guidance.selectedMetricId ? `metric_id: ${guidance.selectedMetricId}` : null,
    guidance.bestCandidateRef ? `best_checkpoint: ${guidance.bestCandidateRef}` : null,
    guidance.probeCandidateRef ? `probe_candidate: ${guidance.probeCandidateRef}` : null,
    guidance.budgetFeasibilityStatus ? `budget_status: ${guidance.budgetFeasibilityStatus}` : null,
    guidance.deadEndExclusions?.length ? `dead_end_exclusions: ${guidance.deadEndExclusions.join(', ')}` : null,
    `tree_revision: ${tree.revision}`,
  ].filter(Boolean).join('\n');
}

/** Inline setup guidance; an unknown read stays unavailable rather than becoming "nothing configured". */
export function AcceptanceEmptyGuide({
  unavailable = false,
  readOnly = false,
  goalTitle,
  onRetry,
  onOpenAcceptance,
}: {
  unavailable?: boolean;
  readOnly?: boolean;
  goalTitle?: string;
  onRetry?: () => void;
  onOpenAcceptance?: () => void;
}) {
  const discuss = useTreeDiscuss();
  const draft = t('loopx.accept.empty.draft', goalTitle?.trim() || t('loopx.accept.empty.goal'));
  let action: { label: string; run: () => void } | null = null;
  if (unavailable && onRetry) {
    action = { label: t('common.retry'), run: onRetry };
  } else if (!unavailable && !readOnly && discuss) {
    action = { label: t('loopx.accept.empty.discuss'), run: () => discuss(draft) };
  } else if (onOpenAcceptance) {
    action = { label: unavailable ? t('loopx.accept.empty.open') : t('loopx.accept.empty.view'), run: onOpenAcceptance };
  }
  return <div
    className={`acceptance-empty${unavailable ? ' is-unavailable' : ''}`}
    data-testid={unavailable ? 'acceptance-empty-unavailable' : 'acceptance-empty-unconfigured'}
    role={unavailable ? 'alert' : 'status'}
  >
    <span className="acceptance-empty-icon" aria-hidden="true">
      {unavailable ? <IconAlertTriangle size={17} /> : <IconShield size={17} />}
    </span>
    <strong>{unavailable ? t('loopx.accept.empty.unavailable') : t('loopx.accept.empty.title')}</strong>
    {action && <button type="button" className="text-btn" onClick={action.run}>{action.label}</button>}
  </div>;
}

/** Formats a structured candidate reference for curve anchors (normalizing PR refs without fabricating numbers). */
export function formatCandidateAnchor(ref: string | null | undefined): string | null {
  if (typeof ref !== 'string') return null;
  const trimmed = ref.trim();
  if (!trimmed) return null;
  const prMatch = /^(?:pr\s*#?|pull\/|#)(\d+)$/i.exec(trimmed);
  if (prMatch) return `PR #${prMatch[1]}`;
  return trimmed;
}

export interface MetricTrajectorySummary {
  bestIndex: number | null;
  bestAnchor: string | null;
  historicalBestAnchor: string | null;
  promotedCount: number;
  regressedCount: number;
  rollbackCount: number;
  rollbackFloors: ReadonlyMap<number, number>;
}

/**
 * Pure trajectory derivation for `MetricRatchetClimbingCurve`:
 * locates the best promoted anchor (e.g. PR anchor), historical best anchor across basis changes,
 * and every regressed attempt that rolled back to the preserved ratchet best.
 */
export function summarizeMetricTrajectory(metric: MetricNodeView): MetricTrajectorySummary {
  const pts = metric.history;
  const activeBasis = metric.bestBasisDigest ?? null;
  const isCurrentBasis = (pt: MetricNodeView['history'][number]): boolean =>
    !activeBasis || !pt.basisDigest || pt.basisDigest === activeBasis;

  let runningBest: number | null = metric.windowStartBestValue ?? null;
  if (runningBest === null && metric.bestValue !== null && !pts.some(pt => pt.status === 'promoted' && isCurrentBasis(pt))) {
    runningBest = metric.bestValue;
  }

  let bestIndex: number | null = null;
  let bestAnchor: string | null = null;
  let promotedCount = 0;
  let regressedCount = 0;
  const rollbackFloors = new Map<number, number>();

  pts.forEach((pt, idx) => {
    if (!isCurrentBasis(pt)) return;
    if (pt.status === 'promoted') {
      promotedCount += 1;
      runningBest = pt.value;
      if (metric.bestValue === null || pt.value === metric.bestValue || bestIndex === null) {
        bestIndex = idx;
        bestAnchor = formatCandidateAnchor(pt.candidateRef);
      }
    } else if (pt.status === 'regressed') {
      regressedCount += 1;
      if (runningBest !== null) {
        rollbackFloors.set(idx, runningBest);
      }
    }
  });

  return {
    bestIndex,
    bestAnchor,
    historicalBestAnchor: formatCandidateAnchor(metric.historicalBestCandidateRef),
    promotedCount,
    regressedCount,
    rollbackCount: rollbackFloors.size,
    rollbackFloors,
  };
}

/** Inline responsive SVG ratchet climbing curve: promoted step curve, PR/candidate anchor, historical best, rollback drops, and M1-voided diagnostic_only markers. */
function MetricRatchetClimbingCurve({ metric, suppressM1Note = false }: { metric: MetricNodeView; suppressM1Note?: boolean }) {
  const pts = metric.history;
  const width = 360;
  const height = 104;
  const padX = 16;
  const padY = 16;

  const windowStartBest = metric.windowStartBestValue ?? null;
  const historicalBest = metric.historicalBestValue ?? null;
  const activeBasis = metric.bestBasisDigest ?? null;
  const isCurrentBasisPoint = (pt: MetricNodeView['history'][number]): boolean =>
    !activeBasis || !pt.basisDigest || pt.basisDigest === activeBasis;
  const currentBasisPts = pts.filter(isCurrentBasisPoint);
  const trajectory = summarizeMetricTrajectory(metric);
  const showHistoricalBestLine =
    historicalBest !== null && (metric.bestValue === null || historicalBest !== metric.bestValue);
  const m1VoidedCount = currentBasisPts.filter(
    p => p.status === 'diagnostic_only' && p.failingGateIds.length > 0,
  ).length;
  const abbaBaselinePendingPts = currentBasisPts.filter(
    p =>
      p.status === 'diagnostic_only' &&
      p.failingGateIds.length === 0 &&
      (metric.runnerStrategy === 'paired_abba' || p.runnerStrategy !== 'paired_abba'),
  );
  const abbaBaselinePendingCount = abbaBaselinePendingPts.length;
  const abbaHighJitterCount = abbaBaselinePendingPts.filter(
    p => typeof p.relativeVariance === 'number' && p.relativeVariance > PAIRED_ABBA_VARIANCE_THRESHOLD,
  ).length;
  const abbaPlainPendingCount = abbaBaselinePendingCount - abbaHighJitterCount;
  const values = [
    ...pts.map(p => p.value),
    ...(metric.baselineValue !== null ? [metric.baselineValue] : []),
    ...(metric.bestValue !== null ? [metric.bestValue] : []),
    ...(historicalBest !== null ? [historicalBest] : []),
    ...(windowStartBest !== null ? [windowStartBest] : []),
  ];
  const hasValues = values.length > 0;
  const minVal = hasValues ? Math.min(...values) : 0;
  const maxVal = hasValues ? Math.max(...values) : 1;
  const span = maxVal - minVal || Math.max(Math.abs(maxVal) * 0.1, 1);

  const xOf = (idx: number, total: number) =>
    total <= 1 ? width / 2 : padX + (idx / (total - 1)) * (width - padX * 2);
  // Orient vertically so "up on screen" ALWAYS means improvement toward the ratchet best!
  const yOf = (val: number) => {
    const normalized = metric.higherIsBetter
      ? (val - minVal) / span
      : (maxVal - val) / span;
    return height - padY - normalized * (height - padY * 2);
  };

  let runningBest: number | null =
    windowStartBest !== null
      ? windowStartBest
      : metric.bestValue !== null && !pts.some(pt => pt.status === 'promoted' && isCurrentBasisPoint(pt))
        ? metric.bestValue
        : null;
  const ratchetCoords: Array<{ x: number; y: number }> = [];
  pts.forEach((pt, idx) => {
    if (pt.status === 'promoted' && isCurrentBasisPoint(pt)) {
      runningBest = pt.value;
    }
    if (runningBest !== null) {
      ratchetCoords.push({ x: xOf(idx, pts.length), y: yOf(runningBest) });
    }
  });

  const currentBestLabel =
    metric.bestValue === null && historicalBest !== null
      ? t('loopx.accept.status.unverified')
      : formatTreeValue(metric.bestValue, metric.unit);

  const stepPath = ratchetCoords
    .map((coord, idx) => {
      if (idx === 0) return `M ${coord.x.toFixed(1)} ${coord.y.toFixed(1)}`;
      const prev = ratchetCoords[idx - 1]!;
      return `H ${coord.x.toFixed(1)} V ${coord.y.toFixed(1)}`;
    })
    .join(' ');

  const abbaText = abbaHighJitterCount > 0 && abbaPlainPendingCount > 0
    ? `${t('loopx.accept.tree.abbaBaselineNeeded', abbaHighJitterCount)} ${t('loopx.accept.tree.abbaConfiguredBaselineNeeded', abbaPlainPendingCount)}`
    : abbaHighJitterCount > 0
      ? t('loopx.accept.tree.abbaBaselineNeeded', abbaHighJitterCount)
      : t('loopx.accept.tree.abbaConfiguredBaselineNeeded', abbaPlainPendingCount);

  return (
    <div className="acceptance-tree-metric" data-testid={`acceptance-metric-${metric.id}`}>
      <div className="acceptance-tree-metric-head">
        <div className="acceptance-tree-metric-title">
          <strong>{metric.title}</strong>
          <span className="acceptance-tree-direction">
            {metric.higherIsBetter ? t('loopx.research.higherIsBetter') : t('loopx.research.lowerIsBetter')}
          </span>
        </div>
        <div className="acceptance-tree-metric-stats">
          {metric.baselineValue !== null || historicalBest === null ? (
            <span>
              {t('loopx.accept.tree.baseline')}: <strong>{formatTreeValue(metric.baselineValue, metric.unit)}</strong>
            </span>
          ) : null}
          <span className="acceptance-tree-metric-best">
            {t('loopx.accept.tree.best')}: <strong>{currentBestLabel}</strong>
            {trajectory.bestAnchor && (
              <code className="acceptance-tree-anchor" data-testid="metric-best-anchor">{trajectory.bestAnchor}</code>
            )}
          </span>
          {showHistoricalBestLine && (
            <span className="acceptance-tree-metric-historical" data-testid="acceptance-tree-historical-best-stat">
              {t('loopx.accept.tree.historicalBest')}: <strong>{formatTreeValue(historicalBest, metric.unit)}</strong>
              {trajectory.historicalBestAnchor && (
                <code className="acceptance-tree-anchor">{trajectory.historicalBestAnchor}</code>
              )}
            </span>
          )}
        </div>
      </div>

      <svg
        className="acceptance-tree-curve"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`${metric.title}: ${currentBestLabel}`}
      >
        <line x1={padX} y1={height - padY} x2={width - padX} y2={height - padY} className="curve-axis" />
        {metric.baselineValue !== null && (
          <line
            x1={padX}
            y1={yOf(metric.baselineValue)}
            x2={width - padX}
            y2={yOf(metric.baselineValue)}
            className="curve-baseline"
          />
        )}
        {showHistoricalBestLine && (
          <line
            x1={padX}
            y1={yOf(historicalBest)}
            x2={width - padX}
            y2={yOf(historicalBest)}
            className="curve-historical-best"
            data-testid="metric-historical-best-line"
          />
        )}
        {stepPath && <path d={stepPath} className="curve-ratchet" fill="none" />}
        {pts.map((pt, idx) => {
          const floor = trajectory.rollbackFloors.get(idx);
          if (floor === undefined) return null;
          const cx = xOf(idx, pts.length);
          return (
            <line
              key={`rollback-${pt.turnIndex}-${idx}`}
              x1={cx}
              y1={yOf(pt.value)}
              x2={cx}
              y2={yOf(floor)}
              className="curve-rollback-drop"
              data-testid="metric-rollback-drop"
            />
          );
        })}
        {pts.map((pt, idx) => {
          const cx = xOf(idx, pts.length);
          const cy = yOf(pt.value);
          const currentBasis = isCurrentBasisPoint(pt);
          const effectiveStatus = currentBasis ? pt.status : 'regressed';
          const statusTag = currentBasis ? pt.status : t('loopx.accept.tree.historicalTag');
          const anchor = formatCandidateAnchor(pt.candidateRef) ?? pt.candidateRef;
          const isBest = trajectory.bestIndex === idx;
          return (
            <g key={`${pt.turnIndex}-${pt.candidateRef}-${idx}`}>
              {isBest && (
                <path
                  d={`M ${(cx - 6.5).toFixed(1)} ${cy.toFixed(1)} A 6.5 6.5 0 1 0 ${(cx + 6.5).toFixed(1)} ${cy.toFixed(1)} A 6.5 6.5 0 1 0 ${(cx - 6.5).toFixed(1)} ${cy.toFixed(1)}`}
                  className="curve-point-best-ring"
                  data-testid="metric-best-ring"
                />
              )}
              <circle
                cx={cx}
                cy={cy}
                r={effectiveStatus === 'promoted' ? 4 : 3}
                className={`curve-point is-${effectiveStatus}`}
              >
                <title>{`${anchor}: ${formatTreeValue(pt.value, metric.unit)} (${statusTag})`}</title>
              </circle>
            </g>
          );
        })}
      </svg>

      {currentBasisPts.length > 0 && (
        <div className="acceptance-tree-trajectory-bar" data-testid="metric-trajectory-summary">
          {trajectory.promotedCount > 0 && (
            <span>{t('loopx.accept.tree.promotedCount', trajectory.promotedCount)}</span>
          )}
          {trajectory.rollbackCount > 0 ? (
            <span>{t('loopx.accept.tree.rolledBackCount', trajectory.rollbackCount)}</span>
          ) : trajectory.regressedCount > 0 ? (
            <span>{t('loopx.accept.tree.regressedCount', trajectory.regressedCount)}</span>
          ) : null}
          {trajectory.bestAnchor && (
            <span>{trajectory.bestAnchor}</span>
          )}
        </div>
      )}

      {m1VoidedCount > 0 && !suppressM1Note && (
        <div className="acceptance-tree-signal" data-signal="m1-voided">
          <span className="vt-signal" aria-hidden="true">!</span>
          <div>
            <p>{t('loopx.accept.tree.m1VoidedShort', m1VoidedCount)}</p>
            <details className="acceptance-tree-tech">
              <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
              <p data-testid="acceptance-tree-m1-voided">{t('loopx.accept.tree.m1Voided', m1VoidedCount)}</p>
            </details>
          </div>
        </div>
      )}
      {abbaBaselinePendingCount > 0 && (
        <div className="acceptance-tree-signal" role="status" data-signal="abba-baseline">
          <span className="vt-signal" aria-hidden="true">!</span>
          <div>
            <p>{t('loopx.accept.tree.abbaPendingShort')}</p>
            <details className="acceptance-tree-tech">
              <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
              <p data-testid="acceptance-tree-abba-baseline-needed">{abbaText}</p>
            </details>
          </div>
        </div>
      )}

      <details className="acceptance-tree-tech acceptance-tree-metric-tech">
        <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
        <div className="acceptance-tree-tech-body">
          {historicalBest !== null && (
            <span data-testid="acceptance-tree-historical-best">
              {t('loopx.accept.tree.historicalBest')}: <strong>{formatTreeValue(historicalBest, metric.unit)}</strong>
            </span>
          )}
          <code>{metric.id} · {metric.runnerStrategy}{metric.sealedHoldout ? ' · sealed_holdout' : ''}</code>
          {metric.supersededRevisionCount ? <span>{t('loopx.accept.tree.supersededRevisions', metric.supersededRevisionCount)}</span> : null}
        </div>
      </details>
    </div>
  );
}

function GateRow({
  tree,
  gate,
  title,
  focused,
  discuss,
}: {
  tree: AcceptanceTreeView;
  gate: GateNodeView;
  title?: string;
  focused: boolean;
  discuss?: (draft: string) => void;
}) {
  const chipState = gateChipState(gate);
  const status = t(`loopx.accept.status.${chipState}`);
  const failed = gate.verdict === 'failed';
  const pendingOwner = tree.pendingOwnerGate?.gateId === gate.id;
  return <li
    className={`acceptance-gate is-${gate.verdict}${pendingOwner ? ' is-owner-pending' : ''}`}
    data-gate-id={gate.id}
    tabIndex={focused ? -1 : undefined}
  >
    <details className="acceptance-gate-detail">
      <summary>
        <span className={`goal-accept-chip is-${chipState}`}>{status}</span>
        <span className="acceptance-gate-title">{title ?? gate.title}</span>
        {gate.thresholdLabel && <code className="acceptance-gate-threshold">{gate.thresholdLabel}</code>}
        {pendingOwner && <span className="acceptance-gate-owner">{t('loopx.accept.tree.ownerWaitingShort')}</span>}
        <span className="vt-chevron" aria-hidden="true" />
      </summary>
      <div className="acceptance-gate-body">
        {gate.counterexampleRef && <div className="acceptance-counterexample">
          <span>{t('loopx.accept.tree.counterexample')}</span>
          <code>{gate.counterexampleRef}</code>
        </div>}
        <details className="acceptance-tree-tech">
          <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
          <div className="acceptance-tree-tech-body">
            <code>{gate.id} · {gate.tier} · {gate.addedBy}</code>
            {gate.externalPackId && <code>{gate.externalPackId}</code>}
            {gate.sealedHoldout && <span>{t('loopx.accept.tree.sealedHoldout')}</span>}
            {gate.addedBy === 'agent_tightening' && <span>{t('loopx.accept.tree.tightenedTag')}</span>}
          </div>
        </details>
      </div>
    </details>
    {gate.verdict !== 'passed' && gate.id !== tree.pendingOwnerGate?.gateId && discuss && <button
      type="button"
      className={`text-btn gate-discuss${failed ? ' is-failed' : ''}`}
      data-testid={`discuss-gate-${gate.id}`}
      onClick={() => discuss(gateDiscussionDraft(tree, gate))}
    >
      {failed ? t('loopx.accept.tree.discussFix') : t('loopx.accept.tree.discussAdvance')}
    </button>}
  </li>;
}

/**
 * Adaptive AcceptanceTree card shared across Goal Overview first screen, Acceptance, and Research.
 * Failures and owner decisions stay visible; passing gates and protocol detail recede on demand.
 */
export function AcceptanceTreeAdaptiveCard({
  tree,
  writable = false,
  busy = false,
  compact = false,
  editorial,
  focus,
  summarized,
  onResolveOwnerGate,
  onOpenAcceptance,
  onAskSteward,
  onRunTree,
}: {
  tree: AcceptanceTreeView;
  writable?: boolean;
  busy?: boolean;
  compact?: boolean;
  editorial?: boolean;
  focus?: HomeTarget['acceptance'];
  summarized?: string | null;
  onResolveOwnerGate?: (decision: 'approve' | 'reject') => void;
  onOpenAcceptance?: () => void;
  onAskSteward?: (draft: string) => void;
  onRunTree?: () => void;
}) {
  const { passed, failed, total } = gateCounts(tree);
  const discuss = useTreeDiscuss(onAskSteward);
  const pendingId = tree.pendingOwnerGate?.gateId;
  const priorityGates = tree.gates.filter(gate => gate.verdict !== 'passed'
    && (gate.verdict === 'failed' || gate.id === pendingId || gate.tier === 'owner_gated'));
  const priorityIds = new Set(priorityGates.map(gate => gate.id));
  const openGates = tree.gates.filter(gate => gate.verdict !== 'passed' && !priorityIds.has(gate.id));
  const passedGates = tree.gates.filter(gate => gate.verdict === 'passed');
  const visibleOpenGates = openGates.slice(0, compact ? 2 : 4);
  const remainingOpenGates = openGates.slice(visibleOpenGates.length);
  const collapsePassed = compact || total > 3 || passedGates.length > 1;
  const primaryMetric = tree.metrics.find(metric => metric.primary) ?? tree.metrics[0] ?? null;
  const secondaryMetrics = tree.metrics.filter(metric => metric !== primaryMetric);
  const hasRunnableNodes =
    tree.gates.some(g => g.hasCheckArgv || g.sealedHoldout || g.externalPackId !== null) ||
    tree.metrics.some(m => m.hasMeasureArgv);
  const gateSummaryStatus: AcceptanceStatus =
    failed > 0
      ? 'failed'
      : total > 0 && passed === total
        ? 'accepted'
        : 'unverified';
  const l4Badge = tree.turnGuidance?.recommendedAction === 'retain_verified_checkpoint_budget_exhausted'
    ? t('loopx.accept.tree.badgeL4BudgetHold')
    : tree.turnGuidance?.recommendedAction === 'probe_counterfactual_mechanism_before_switching'
      ? t('loopx.accept.tree.badgeL4Probe')
      : t('loopx.accept.tree.badgeL4');
  const showDiagnostics = tree.pairedAbbaActive || tree.outOfTreeSealActive || tree.l4BranchingActive;
  const focusedGateId = focus && 'gateId' in focus ? focus.gateId : null;
  const renderGate = (gate: GateNodeView) => <GateRow
    key={gate.id}
    tree={tree}
    gate={gate}
    title={compact && gate.id === 'completion' && summarized?.includes(gate.title) ? t('loopx.home.completion') : undefined}
    focused={focusedGateId === gate.id}
    discuss={discuss}
  />;
  const guidance = tree.turnGuidance && tree.turnGuidance.kind !== 'awaiting_owner_gate' ? tree.turnGuidance : null;
  const guidancePlain = guidance ? guidancePlainText(guidance) : null;

  return (
    <div
      className={`acceptance-tree-card${compact ? ' is-compact' : ''}`}
      data-testid="acceptance-tree-card"
      data-first-screen-mode={tree.firstScreenMode}
    >
      <div className="acceptance-tree-bar">
        {editorial && <h3 className="gs-title">{t('loopx.accept.tree.title')}</h3>}
        <span className={`goal-accept-chip is-${gateSummaryStatus}`}>
          {total > 0 ? t('loopx.accept.tree.gatesSummary', passed, total) : t('loopx.accept.tree.metricChecks')}
        </span>
        {failed > 0 && <span className="acceptance-tree-failed-count">{t('loopx.accept.tree.failedCount', failed)}</span>}
        <div className="acceptance-tree-escalations">
          {writable && hasRunnableNodes && onRunTree && (
            <button
              type="button"
              className={compact ? 'ghost' : 'primary'}
              disabled={busy}
              data-testid="run-acceptance-tree-btn"
              onClick={onRunTree}
            >
              {busy ? t('loopx.accept.running') : t('loopx.accept.tree.runTree')}
            </button>
          )}
        </div>
      </div>

      {tree.pendingOwnerGate && (
        <div className="acceptance-tree-owner-gate" tabIndex={focus && 'ownerId' in focus && focus.ownerId === tree.pendingOwnerGate.gateId ? -1 : undefined}
          role="region" aria-label={t('loopx.accept.tree.ownerGateTitle')} data-testid="acceptance-owner-gate">
          <strong>{t('loopx.accept.tree.ownerGateTitle')}</strong>
          <p className="goal-acceptance-note">{tree.pendingOwnerGate.reason}</p>
          <ul>
            {tree.pendingOwnerGate.violations.map((v, idx) => (
              <li key={`${v.code}-${v.subject}-${idx}`}>
                <span>{v.detail || v.code}</span>
              </li>
            ))}
          </ul>
          <details className="acceptance-tree-tech">
            <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
            <div className="acceptance-tree-tech-body">
              <code>{tree.pendingOwnerGate!.gateId} · {tree.pendingOwnerGate!.requestedBy}</code>
              {tree.pendingOwnerGate.requestedAt && <span>{tree.pendingOwnerGate.requestedAt}</span>}
              {tree.pendingOwnerGate.violations.map((v, idx) => <code key={`${v.code}-${v.subject}-${idx}`}>{v.code} · {v.subject}</code>)}
            </div>
          </details>
          {((writable && onResolveOwnerGate) || onOpenAcceptance) && (
            <div className="goal-accept-actions">
              {writable && onResolveOwnerGate && (
                <>
                  <button
                    type="button"
                    className="primary"
                    disabled={busy}
                    onClick={() => onResolveOwnerGate('reject')}
                  >
                    {t('loopx.accept.tree.ownerGateReject')}
                  </button>
                  <button
                    type="button"
                    className="ghost"
                    disabled={busy}
                    onClick={() => onResolveOwnerGate('approve')}
                  >
                    {t('loopx.accept.tree.ownerGateApprove')}
                  </button>
                </>
              )}
              {onOpenAcceptance && (
                <button
                  type="button"
                  className="ghost"
                  disabled={busy}
                  data-testid="acceptance-owner-gate-open-section"
                  onClick={onOpenAcceptance}
                >
                  {t('loopx.accept.title')}
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {guidance && guidancePlain && (
        <div className="acceptance-guidance" role="status" data-guidance={guidance.kind}>
          <span className="vt-signal" aria-hidden="true">!</span>
          <div className="acceptance-guidance-copy">
            <strong>{guidancePlain.title}</strong>
            <p>{guidancePlain.body}</p>
            <details className="acceptance-tree-tech">
              <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
              <p data-testid="acceptance-turn-guidance">{guidanceOriginalText(guidance)}</p>
              <div className="acceptance-tree-tech-body">
                <code>{guidance.kind} · {guidance.recommendedAction}</code>
                {guidance.budgetFeasibilityStatus && <span>{guidance.budgetFeasibilityStatus}</span>}
              </div>
            </details>
          </div>
          {discuss && <button
            type="button"
            className="text-btn guidance-discuss"
            data-testid="discuss-turn-guidance"
            onClick={() => discuss(guidanceDiscussionDraft(tree, guidance, guidancePlain))}
          >
            {t('loopx.accept.tree.discussGuidanceAction')}
          </button>}
        </div>
      )}

      {tree.firstScreenMode === 'climbing_curve' && primaryMetric && (
        <MetricRatchetClimbingCurve metric={primaryMetric} suppressM1Note={guidance?.kind === 'blocked_m1_prerequisite'} />
      )}
      {secondaryMetrics.length > 0 && <details className="acceptance-tree-more-metrics">
        <summary>{t('loopx.accept.tree.otherMetrics', secondaryMetrics.length)}</summary>
        {secondaryMetrics.map(metric => <MetricRatchetClimbingCurve key={metric.id} metric={metric} suppressM1Note={guidance?.kind === 'blocked_m1_prerequisite'} />)}
      </details>}

      {tree.gates.length > 0 && <div className="acceptance-tree-gate-groups" data-testid="acceptance-tree-gates">
      {priorityGates.length > 0 && <ul className="acceptance-tree-gates is-priority">
        {priorityGates.map(renderGate)}
      </ul>}
      {visibleOpenGates.length > 0 && <ul className="acceptance-tree-gates" data-testid="acceptance-tree-open-gates">
        {visibleOpenGates.map(renderGate)}
      </ul>}
      {remainingOpenGates.length > 0 && <details className="acceptance-tree-passed acceptance-tree-more">
        <summary><span>{t('loopx.accept.tree.moreOpenGates', remainingOpenGates.length)}</span><span className="vt-chevron" aria-hidden="true" /></summary>
        <ul className="acceptance-tree-gates">{remainingOpenGates.map(renderGate)}</ul>
      </details>}
      {passedGates.length > 0 && <details
        className="acceptance-tree-passed"
        data-testid="acceptance-tree-passed"
        open={!collapsePassed}
      >
        <summary>
          <span className="vt-glyph" aria-hidden="true">✓</span>
          <span>{t('loopx.accept.tree.passedSummary', passedGates.length)}</span>
          <span className="vt-chevron" aria-hidden="true" />
        </summary>
        <ul className="acceptance-tree-gates is-passed" data-testid="acceptance-tree-passed-gates">
          {passedGates.map(renderGate)}
        </ul>
      </details>}
      </div>}

      {showDiagnostics && <details className="acceptance-tree-tech acceptance-tree-diagnostics">
        <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
        <ul className="acceptance-tree-badges">
          {tree.pairedAbbaActive && <li>{t('loopx.accept.tree.badgeAbba')}</li>}
          {tree.outOfTreeSealActive && <li>{t('loopx.accept.tree.badgeSealed')}</li>}
          {tree.l4BranchingActive && <li>{l4Badge}</li>}
        </ul>
      </details>}
    </div>
  );
}

function PackSuiteTreeBranch({
  pack,
  defaultOpen = false,
  writable = false,
  busy = false,
  onRunPack,
}: {
  pack: MountedPackView;
  defaultOpen?: boolean;
  writable?: boolean;
  busy?: boolean;
  onRunPack?: (packId: string) => void;
}) {
  const byDomain = new Map<string, MountedPackView['suites']>();
  for (const suite of pack.suites) {
    const list = byDomain.get(suite.domain) ?? [];
    list.push(suite);
    byDomain.set(suite.domain, list);
  }
  const domains = [...byDomain.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  const gateChipState: AcceptanceStatus | null =
    pack.boundGateVerdict === 'passed' ? 'accepted' : pack.boundGateVerdict === 'failed' ? 'failed' : pack.boundGateVerdict ? 'unverified' : null;

  return (
    <details className="verify-tree-pack-node" open={defaultOpen} data-testid={`verify-tree-pack-${pack.packId}`}>
      <summary className="verify-tree-pack-summary">
        <div className="verify-tree-pack-head">
          <strong>{pack.description || pack.packId}</strong>
          {pack.description && <code className="verify-tree-pack-id">{pack.packId}</code>}
          {pack.suiteCount > 0 && <span className="verify-tree-pack-count">{t('loopx.accept.tree.suiteCount', pack.suiteCount)}</span>}
          {gateChipState ? (
            <span className={`goal-accept-chip is-${gateChipState}`}>
              {t(`loopx.accept.status.${gateChipState}`)}
            </span>
          ) : pack.repository ? (
            <span className="goal-accept-chip">{t('loopx.accept.tree.notBound')}</span>
          ) : null}
          {writable && pack.boundGateId && onRunPack && (
            <button
              type="button"
              className="ghost"
              disabled={busy}
              data-testid={`run-mounted-pack-${pack.packId}`}
              onClick={event => {
                event.preventDefault();
                event.stopPropagation();
                onRunPack(pack.packId);
              }}
            >
              {t('loopx.accept.tree.runPack')}
            </button>
          )}
        </div>
      </summary>
      <details className="acceptance-tree-tech verify-tree-pack-tech">
        <summary>{t('loopx.accept.tree.technicalDetails')}</summary>
        <div className="acceptance-tree-tech-body">
          <code>{pack.packId} · {pack.tiers.join(', ')}</code>
          {pack.repository && <span>{pack.repository}</span>}
          {pack.gitHead && <code>{pack.gitHead.slice(0, 12)}</code>}
          {pack.suiteCount > 0 && <span>
            {t('loopx.accept.tree.shaVerified', pack.verifiedSuiteCount, pack.suiteCount)}
          </span>}
        </div>
      </details>
      {domains.length > 0 && (
        <div className="verify-tree-domain-list">
          {domains.map(([domain, suites]) => {
            const idCounts = new Map<string, number>();
            const basenameCounts = new Map<string, number>();
            for (const suite of suites) {
              idCounts.set(suite.id, (idCounts.get(suite.id) ?? 0) + 1);
              const base = suite.path.split('/').pop() || suite.path;
              basenameCounts.set(base, (basenameCounts.get(base) ?? 0) + 1);
            }
            return (
              <details key={domain} className="verify-tree-domain-node">
                <summary>
                  <code>{domain}</code>
                  <span>{suites.length}</span>
                </summary>
                <ul className="verify-tree-suite-list">
                  {suites.map(suite => {
                    const base = suite.path.split('/').pop() || suite.path;
                    const displayLabel =
                      (idCounts.get(suite.id) ?? 0) <= 1
                        ? suite.id
                        : (basenameCounts.get(base) ?? 0) <= 1
                          ? base
                          : suite.path;
                    return (
                      <li key={`${pack.packId}:${suite.path}`}>
                        <span className={`goal-accept-chip is-${suite.sha256Verified ? 'accepted' : 'unverified'}`}>
                          {suite.sha256Short ?? 'sha256'}
                        </span>
                        <code>{displayLabel}</code>
                        {suite.lines !== null && <span className="verify-tree-suite-lines">{suite.lines}L</span>}
                      </li>
                    );
                  })}
                </ul>
              </details>
            );
          })}
        </div>
      )}
    </details>
  );
}

/**
 * Unified Public L0/L1 + Mounted Private L2/L3 (`loopx-verify-trees`) Explorer.
 * Exposes the full Pack -> Domain -> Suite hierarchy to the local authenticated Owner
 * with zero local path leakage, and omits private chrome entirely when unmounted.
 */
export function UnifiedVerifyTreeExplorer({
  mounted,
  writable = false,
  busy = false,
  onBindMountedPacks,
  onRunPack,
}: {
  mounted: MountedVerifyTreeView;
  writable?: boolean;
  busy?: boolean;
  onBindMountedPacks?: () => void;
  onRunPack?: (packId: string) => void;
}) {
  const packCount = mounted.externalPacks.length + (mounted.publicPack ? 1 : 0);
  const suiteCount = mounted.externalPacks.reduce((sum, pack) => sum + pack.suiteCount, mounted.publicPack?.suiteCount ?? 0);
  const canBind = writable && mounted.unboundExternalPackIds.length > 0 && onBindMountedPacks;
  return (
    <div className="acceptance-tree-card verify-tree-explorer" data-testid="unified-verify-tree-explorer">
      <div className="acceptance-tree-bar">
        <strong>{t('loopx.accept.tree.mountedTitle')}</strong>
        <span className="verify-tree-total">{t('loopx.accept.tree.mountedSummary', packCount, suiteCount)}</span>
        <div className="acceptance-tree-escalations">
          {canBind && (
            <button
              type="button"
              className="ghost"
              disabled={busy}
              data-testid="bind-mounted-packs-btn"
              onClick={onBindMountedPacks}
            >
              {t('loopx.accept.tree.bindPacks')}
            </button>
          )}
        </div>
      </div>

      <div className="verify-tree-packs">
        {mounted.publicPack && <PackSuiteTreeBranch pack={mounted.publicPack} />}
        {mounted.externalPacks.map(pack => (
          <PackSuiteTreeBranch
            key={pack.packId}
            pack={pack}
            writable={writable}
            busy={busy}
            onRunPack={onRunPack}
          />
        ))}
      </div>
    </div>
  );
}

/** The write basis and the prepared plan, read together and refreshed while the page is open. */
function useAcceptance(token: string | undefined, goalId: string) {
  const [state, setState] = useState<{ readback: Readback | null; plan: PreparedPlan | null; planFailed?: boolean; failed: boolean }>({ readback: null, plan: null, failed: false });
  const [nonce, setNonce] = useState(0);
  const arbiterRef = useRef(createAcceptanceTreeReadArbiter());
  const scope = `${token ?? ''}\0${goalId}`;
  const scopeRef = useRef(scope);
  const initializedScopeRef = useRef(scope);
  if (scopeRef.current !== scope) {
    scopeRef.current = scope;
    arbiterRef.current = createAcceptanceTreeReadArbiter();
  }
  const arbiter = arbiterRef.current;
  const allowEmptyNextRead = useRef(false);
  const applyReadback = useCallback((incoming: Readback) => {
    setState(prev => ({
      ...prev,
      readback: mergeAcceptanceReadback(prev.readback, incoming),
      failed: false,
    }));
  }, []);
  const isCurrentScope = useCallback((expected: string) => scopeRef.current === expected, []);
  useEffect(() => {
    let alive = true, timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    // A manual retry keeps the last valid tree on screen; only a Goal/scope change clears it.
    if (initializedScopeRef.current !== scope) {
      initializedScopeRef.current = scope;
      setState({ readback: null, plan: null, failed: false });
    }
    const once = async () => {
      const attempt = arbiter.beginRead();
      // Consume the explicit-retry intent now, but decide whether it may clear when
      // the response lands: a write started meanwhile revokes that permission.
      const explicitEmptyClear = allowEmptyNextRead.current;
      allowEmptyNextRead.current = false;
      const [readResult, planResult] = await Promise.allSettled([
        readAcceptance(token, goalId, controller.signal),
        readPreparedPlan(token, goalId, controller.signal),
      ]);
      if (!alive || controller.signal.aborted || scopeRef.current !== scope) return;
      if (readResult.status === 'fulfilled') {
        const incoming = readResult.value;
        setState(prev => ({
          readback: mergeAcceptanceReadback(prev.readback, incoming, {
            allowEmptyTree: explicitEmptyClear && arbiter.canClear(attempt),
            discardStaleRead: arbiter.actionChanged(attempt),
          }),
          plan: planResult.status === 'fulfilled' ? planResult.value : null,
          planFailed: planResult.status === 'rejected',
          failed: false,
        }));
      } else {
        setState(prev => ({
          ...prev,
          plan: null,
          planFailed: planResult.status === 'rejected',
          failed: true,
        }));
      }
      timer = setTimeout(() => void once(), REFRESH_MS);
    };
    void once();
    return () => { alive = false; clearTimeout(timer); controller.abort(); };
  }, [token, goalId, nonce, scope, arbiter]);
  return {
    ...state,
    reload: useCallback((options: { allowEmptyTree?: boolean } = {}) => {
      allowEmptyNextRead.current = options.allowEmptyTree === true;
      setNonce(n => n + 1);
    }, []),
    applyReadback,
    arbiter,
    scope,
    isCurrentScope,
  };
}

const statusWord = (status: AcceptanceStatus) => t(`loopx.accept.status.${status}`);

type Pending = { kind: 'verify' | 'clear-checks' } | { kind: 'adopt' };

/** The Goal's unified AcceptanceTree & owner check surface. */
export function GoalAcceptance({ token, goal, readOnly = false, focus, onAskSteward }: {
  token: string | undefined; goal: LoopxGoal; readOnly?: boolean; focus?: HomeTarget['acceptance']; onAskSteward?: (draft: string) => void;
}) {
  const { readback, plan, planFailed, failed, reload, applyReadback, arbiter, scope, isCurrentScope } = useAcceptance(token, goal.goalId);
  const observation: Observation | null = goal.acceptance?.goalId === goal.goalId ? goal.acceptance : null;
  const contract: Contract | null = readback?.contract ?? observation?.contract ?? null;
  const treeView = resolveAcceptanceTreeView(contract);
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const flight = useRef(false);
  useEffect(() => {
    flight.current = false;
    setBusy(false);
    setPending(null);
    setError('');
    setNotice('');
  }, [goal.goalId, token, readOnly]);
  const active = (contract?.lifecycleState ?? 'active') === 'active' && goal.activationState === 'active';
  const writable = !readOnly && readback !== null && !failed && active;
  // A poll must not transfer an open confirmation to another revision or proposal.
  useEffect(() => setPending(null), [readback?.providerRevision, plan?.proposalId, writable]);
  const checks = contract?.checks ?? null;
  const outcomeReqs = (contract?.outcomes ?? []).flatMap(o => o.requirements);
  const ownCriteria = checks ? criterionStates(checks).filter(c => !outcomeReqs.some(r => r.id === c.id && r.description === c.description)) : [];
  const outcomeStates = new Map(checks ? criterionStates(checks).map(c => [c.id, c.state]) : []);

  const beginWrite = () => {
    const writeScope = scope;
    const writeArbiter = arbiter;
    flight.current = true;
    setBusy(true);
    setError('');
    setNotice('');
    writeArbiter.beginAction();
    return {
      arbiter: writeArbiter,
      current: () => isCurrentScope(writeScope),
    };
  };
  const endWrite = (write: { arbiter: AcceptanceTreeReadArbiter; current: () => boolean }, clearPending = false) => {
    write.arbiter.endAction();
    if (!write.current()) return;
    flight.current = false;
    setBusy(false);
    if (clearPending) setPending(null);
    reload();
  };

  const run = async (action: Pending['kind']) => {
    if (flight.current || !writable) return;
    const write = beginWrite();
    try {
      if (action === 'adopt') {
        if (!plan) return;
        await adoptPlan(token, plan.proposalId);
      } else {
        const updated = await operateAcceptance(token, goal.goalId, action as AcceptanceOperation, readback!.providerRevision);
        if (!write.current()) return;
        applyReadback(updated);
      }
      if (write.current()) {
        setNotice(action === 'clear-checks' ? t('loopx.accept.cleared') : action === 'adopt' ? t('loopx.accept.adopted') : t('loopx.accept.verified'));
      }
    } catch {
      if (write.current()) setError(t('loopx.accept.unconfirmed'));
    } finally {
      endWrite(write, true);
    }
  };

  const handleResolveOwnerGate = async (decision: 'approve' | 'reject') => {
    if (flight.current || !writable || !readback) return;
    const providerRevision = readback.providerRevision;
    const write = beginWrite();
    try {
      const updated = await resolveTreeOwnerGate(token, goal.goalId, decision, providerRevision);
      if (!write.current()) return;
      applyReadback(updated);
      setNotice(t('loopx.accept.tree.ownerGateResolved'));
    } catch {
      if (write.current()) setError(t('loopx.accept.unconfirmed'));
    } finally {
      endWrite(write);
    }
  };

  const handleBindMountedPacks = async () => {
    if (flight.current || !writable || !readback) return;
    const providerRevision = readback.providerRevision;
    const write = beginWrite();
    try {
      const updated = await bindMountedVerifyTreePacks(token, goal.goalId, providerRevision);
      if (!write.current()) return;
      applyReadback(updated);
      setNotice(t('loopx.accept.tree.packsBound'));
    } catch {
      if (write.current()) setError(t('loopx.accept.unconfirmed'));
    } finally {
      endWrite(write);
    }
  };

  const handleRunTree = async (options: { run_mounted_packs?: boolean; pack_ids?: string[] } = {}) => {
    if (flight.current || !writable || !readback) return;
    const providerRevision = readback.providerRevision;
    const write = beginWrite();
    try {
      const updated = await runGoalAcceptanceTree(token, goal.goalId, providerRevision, options);
      if (!write.current()) return;
      applyReadback(updated);
      setNotice(t('loopx.accept.tree.treeRan'));
    } catch {
      if (write.current()) setError(t('loopx.accept.unconfirmed'));
    } finally {
      endWrite(write);
    }
  };

  const handleBootstrapTree = async () => {
    if (flight.current || !writable || !readback) return;
    const providerRevision = readback.providerRevision;
    const write = beginWrite();
    try {
      const updated = await bootstrapGoalAcceptanceTree(token, goal.goalId, providerRevision);
      if (!write.current()) return;
      applyReadback(updated);
      setNotice(t('loopx.accept.tree.treeBootstrapped'));
    } catch {
      if (write.current()) setError(t('loopx.accept.unconfirmed'));
    } finally {
      endWrite(write);
    }
  };

  const gaps = observation?.gaps ?? [], guards = observation?.guards ?? [];
  const hasObservationContent = Boolean(gaps.length || guards.length || observation?.nextAction);
  const loading = !readback && !failed;
  const showUnconfigured = !treeView && !plan && !checks && outcomeReqs.length === 0
    && !hasObservationContent;
  const region = useRef<HTMLElement>(null);
  const gateId = !contract?.acceptanceTree && focus && 'gateId' in focus ? focus.gateId : null;
  const gapIndex = focus && 'gap' in focus ? gaps.findIndex(gap => JSON.stringify(gap) === JSON.stringify(focus.gap)) : -1;
  useEffect(() => {
    if (!focus) return;
    const target = region.current?.querySelector<HTMLElement>('[tabindex="-1"]') ?? region.current;
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'nearest' });
  }, [focus, !!readback]);
  const confirmText = pending?.kind === 'clear-checks' ? t('loopx.accept.clearConfirm') : t('loopx.accept.runConfirm');
  return <section ref={region} tabIndex={focus ? -1 : undefined} className="goal-acceptance" aria-label={t('loopx.accept.title')} aria-busy={busy}>
    <div className="goal-acceptance-head">
      <h2>{t('loopx.accept.title')}</h2>
      {checks ? <span className={`goal-accept-chip is-${displayStatus(checks)}`}>{statusWord(displayStatus(checks))}</span> : null}
      {writable && !contract?.acceptanceTree ? (
        <button
          type="button"
          className="ghost"
          data-testid="bootstrap-acceptance-tree-btn"
          disabled={busy}
          onClick={() => void handleBootstrapTree()}
        >
          {t('loopx.accept.tree.bootstrapTree')}
        </button>
      ) : null}
    </div>
    {failed && treeView ? <p className="goal-failure" role="alert">
      {t('loopx.accept.unavailable')} <button type="button" className="ghost" onClick={() => reload({ allowEmptyTree: true })}>{t('common.retry')}</button>
    </p> : null}
    {!failed && planFailed ? <p className="goal-failure" role="alert">
      {t('loopx.accept.plan.unavailable')} <button type="button" className="ghost" onClick={() => reload({ allowEmptyTree: true })}>{t('common.retry')}</button>
    </p> : null}

    {contract?.acceptanceTree ? (
      <AcceptanceTreeAdaptiveCard
        tree={contract.acceptanceTree}
        focus={focus}
        onAskSteward={onAskSteward}
        writable={writable}
        busy={busy}
        onResolveOwnerGate={decision => void handleResolveOwnerGate(decision)}
        onRunTree={() => void handleRunTree({ run_mounted_packs: Boolean(readback?.mountedVerifyTree?.externalPacks.some(p => p.boundGateId)) })}
      />
    ) : null}

    {readback?.mountedVerifyTree ? (
      <UnifiedVerifyTreeExplorer
        mounted={readback.mountedVerifyTree}
        writable={writable}
        busy={busy}
        onBindMountedPacks={() => void handleBindMountedPacks()}
        onRunPack={packId => void handleRunTree({ pack_ids: [packId] })}
      />
    ) : null}

    {contract?.outcomes.map(outcome => <div className="goal-accept-outcome" key={outcome.id}>
      <p className="goal-accept-objective">{outcome.objective}</p>
      <ul>{outcome.requirements.map(req => <li key={req.id} tabIndex={req.id === gateId ? -1 : undefined}>
        <span className={`goal-accept-chip is-${checks ? (outcomeStates.get(req.id) ?? req.status) : req.status}`}>{statusWord(checks ? (outcomeStates.get(req.id) ?? req.status) : req.status)}</span>
        <span>{req.description}</span>
        {req.review ? <small>{t(`loopx.accept.review.${req.review.conclusion}`)}{req.review.note ? ` · ${req.review.note}` : ''}</small> : null}
      </li>)}</ul>
    </div>)}

    {plan ? <div className="goal-accept-plan">
      <h3>{t('loopx.accept.plan.title')}</h3>
      <p>{plan.objective}</p>
      <p className="goal-acceptance-note">{plan.scope === 'goal' ? t('loopx.accept.scope.goal') : plan.scope === 'selected_work' ? t('loopx.accept.scope.selected', plan.selectedTasks) : t('loopx.accept.scope.all')}</p>
      <ul>{plan.criteria.map(c => <li key={c.id}><span>{c.description}</span></li>)}</ul>
      <details><summary>{t('loopx.accept.plan.commands')}</summary>
        {plan.criteria.map(c => <div key={c.id}><p>{c.description}</p><code>{c.command}</code>{c.outputs.map(ref => <p key={ref}>{t('loopx.accept.plan.output', ref)}</p>)}</div>)}
      </details>
      {!readOnly && <p className="goal-acceptance-note">{t('loopx.accept.plan.hint')}</p>}
      {!readOnly && <button type="button" className="primary" disabled={busy || !writable} onClick={() => setPending({ kind: 'adopt' })}>{t('loopx.accept.plan.adopt')}</button>}
    </div> : null}

    {checks ? <div className="goal-accept-checks">
      <h3>{t('loopx.accept.checks')}</h3>
      {ownCriteria.length ? <><p>{checks.objective}</p>
      <ul>{ownCriteria.map(c => <li key={c.id} tabIndex={c.id === gateId ? -1 : undefined}>
        <span className={`goal-accept-chip is-${c.state}`}>{statusWord(c.state)}</span><span>{c.description}</span>
      </li>)}</ul></> : null}
      <details><summary>{t('loopx.accept.receipt')}</summary>
        {checks.receipt ? <>
          <p>{t('loopx.accept.receiptLine', checks.receipt.results.filter(r => r.passed).length, checks.receipt.results.length)}</p>
          {checks.receipt.results.map(r => <p key={r.criterionId}>
            {checks.criteria.find(c => c.id === r.criterionId)?.description ?? r.criterionId} · {r.passed ? t('loopx.accept.passed') : t('loopx.accept.failedResult')}
            {r.exitCode !== null ? ` · ${t('loopx.accept.exit', r.exitCode)}` : ''}
          </p>)}
          <p className="goal-acceptance-note"><code>{checks.receipt.operationId}</code> · r{checks.receipt.contractRevision}</p>
        </> : <p>{t('loopx.accept.noReceipt')}</p>}
      </details>
      {!readOnly && <div className="goal-accept-actions">
        <button type="button" className="primary" disabled={busy || !writable} onClick={() => setPending({ kind: 'verify' })}>{busy ? t('loopx.accept.running') : t('loopx.accept.verify')}</button>
        <button type="button" className="ghost" disabled={busy || !writable} onClick={() => setPending({ kind: 'clear-checks' })}>{t('loopx.accept.clear')}</button>
      </div>}
      {!active ? <p className="goal-acceptance-note">{t('loopx.accept.stopped')}</p> : null}
    </div> : null}

    {failed && !treeView ? <AcceptanceEmptyGuide
      unavailable
      goalTitle={goal.title}
      onRetry={() => reload({ allowEmptyTree: true })}
    /> : null}
    {!failed && showUnconfigured ? (loading
      ? <p className="goal-empty" role="status">{t('common.loading')}</p>
      : <AcceptanceEmptyGuide
        readOnly={!writable}
        goalTitle={goal.title}
      />) : null}

    {notice ? <p role="status" className="goal-acceptance-note">{notice}</p> : null}
    {error ? <p role="alert" className="goal-failure">{error}</p> : null}

    {observation && observation.coverage !== 'unavailable' ? <div className="goal-accept-observation">
      {observation.nextAction ? <div><h3>{t('loopx.accept.next')}</h3><p>{observation.nextAction}</p></div> : null}
      <h3>{t('loopx.accept.gaps', gaps.length)}</h3>
      {gaps.map((gap, i) => <div className="goal-accept-gap" key={i} tabIndex={i === gapIndex ? -1 : undefined}>
        <p>{gap.reason ?? t('loopx.accept.unknown')}</p>
        {gap.resolutionHint ? <p>{gap.resolutionHint}</p> : null}
        {gap.evidenceRequired ? <p className="goal-acceptance-note">{t('loopx.accept.required')}: {gap.evidenceRequired}</p> : null}
        {gap.failedChecks > 0 ? <p className="goal-acceptance-note">{t('loopx.accept.failedChecks', gap.failedChecks)}</p> : null}
      </div>)}
      <h3>{t('loopx.accept.guards', guards.length)}</h3>
      {guards.map((guard, i) => <div className="goal-accept-gap" key={i}>
        <p>{guard.reason ?? t('loopx.accept.unknown')}</p>
        {guard.evidenceRequired ? <p className="goal-acceptance-note">{t('loopx.accept.required')}: {guard.evidenceRequired}</p> : null}
      </div>)}
      {observation.missingSources.length || observation.truncated ? <p className="goal-acceptance-note">{t('loopx.accept.partial')}</p> : null}
    </div> : observation ? <p className="goal-acceptance-note">{t('loopx.accept.observationUnavailable')}</p> : null}

    {pending && !readOnly ? <Dialog
      title={pending.kind === 'clear-checks' ? t('loopx.accept.clear') : pending.kind === 'adopt' ? t('loopx.accept.plan.adopt') : t('loopx.accept.verify')}
      confirmLabel={pending.kind === 'clear-checks' ? t('loopx.accept.clear') : pending.kind === 'adopt' ? t('loopx.accept.plan.adopt') : t('loopx.accept.verify')}
      danger={pending.kind === 'clear-checks'}
      confirmDisabled={busy || !writable || (pending.kind === 'adopt' && !plan)}
      onConfirm={() => void run(pending.kind)}
      onCancel={() => setPending(null)}
    >
      <p>{pending.kind === 'adopt' ? t('loopx.accept.plan.hint') : confirmText}</p>
      {pending.kind === 'adopt' && plan ? <ul>{plan.criteria.map(c => <li key={c.id}><code>{c.command}</code></li>)}</ul> : null}
    </Dialog> : null}
  </section>;
}
