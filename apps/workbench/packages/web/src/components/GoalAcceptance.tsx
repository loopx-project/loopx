import { useContext, useCallback, useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import type { GoalSurfaceDataModel } from '../a2ui/goal-surface';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { goalDisplayTitle, isRedundantGoalSummary } from '../loopx/goal-summary';
import { DiscussItem, GoalArtifact, GoalItemActions } from './GoalItemActions';
import { IconChevron } from './icons';
import {
  adoptPlan,
  bindMountedVerifyTreePacks,
  criterionStates,
  gateCounts,
  displayStatus,
  operateAcceptance,
  PAIRED_ABBA_VARIANCE_THRESHOLD,
  readAcceptance,
  readPreparedPlan,
  resolveAcceptanceTreeView,
  resolveTreeOwnerGate,
  runGoalAcceptanceTree,
  type AcceptanceOperation,
  type AcceptanceStatus,
  type AcceptanceTreeView,
  type Contract,
  type MetricNodeView,
  type MountedPackView,
  type MountedVerifyTreeView,
  type Observation,
  type PreparedPlan,
  type Readback,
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
export function GoalVerification({ data, detail, tree }: ProgressProps & { tree: AcceptanceTreeView | null }) {
  return <>
    {tree && <AcceptanceTreeAdaptiveCard tree={tree} editorial />}
    {data.mountedVerifyTree && <UnifiedVerifyTreeExplorer mounted={data.mountedVerifyTree} />}
    {data.deliveryChecks && <DeliveryChecks data={data} detail={detail} />}
  </>;
}

export function DeliveryChecks({ data, detail }: ProgressProps) {
  const actions = useContext(GoalItemActions);
  const tasks = data.executionTasks;
  const guards = data.verifySummary?.guards ?? [];
  const todos = detail ? [...detail.userTodos.items, ...detail.agentTodos.items] : [];
  const rows = (data.deliveryChecks ?? []).filter(row => row.source !== 'core' || !tasks
    || row.group !== 'other' || !isRedundantGoalSummary(detail?.title ?? data.goal.title, row.title));
  const core = rows.filter(row => row.source === 'core');
  const total = core.length + (tasks?.total ?? 0);
  const done = core.filter(row => row.group === 'completed').length + (tasks?.completed ?? 0);
  const groups = [
    ['failed', 'loopx.delivery.blocked'], ['awaitingReview', 'loopx.delivery.awaitingReview'],
    ['running', 'loopx.delivery.inProgress'], ['other', 'loopx.delivery.remaining'], ['completed', 'loopx.tasks.state.done'],
  ] as const;
  if (data.mountedVerifyTree && !tasks && !guards.length) return null;
  return <section className="gs-card gs-delivery" data-testid="goal-delivery">
    <div className="gs-between">
      <h3 className="gs-title">{t(data.mountedVerifyTree ? 'loopx.delivery.results' : 'loopx.delivery.title')}</h3>
      {!!total && <span className="gs-meta">{t('loopx.delivery.ratio', done, total)}</span>}
    </div>
    {guards.map((guard, i) => <details className="gs-check-text" key={i}>
      <summary><span>{guard.reason || guard.evidenceRequired}</span><IconChevron open size={15} /></summary>
      <div className="gs-check-body">
        {guard.reason && <p>{guard.evidenceRequired}</p>}
        <DiscussItem inline next={guard.reason || guard.evidenceRequired} />
      </div>
    </details>)}
    {tasks && tasks.total > tasks.items.length && <p className="gs-meta">{t('loopx.delivery.recent', tasks.items.length)}</p>}
    {groups.map(([group, key]) => {
      const items = rows.filter(row => row.group === group);
      if (!items.length) return null;
      const allOpen = group === 'other' && items.every(row =>
        row.source === 'core' && todos.some(todo => todo.id === row.id && todo.status === 'open'));
      const label = t(allOpen ? 'loopx.tasks.state.open' : key);
      return <div key={group} data-group={group}>
        <h4>{label} · {items.length}</h4>
        <ul className="gs-checks">{items.map(row => {
          const task = row.source === 'dispatch' && tasks?.items.find(item => item.id === row.id);
          const todo = row.source === 'core' && todos.find(item => item.id === row.id);
          const title = goalDisplayTitle(row.title);
          const state = task && group === 'other' && (task.status === 'idle' ? t('status.idle')
            : task.status === 'cancelled' || task.status === 'user_intervened' || task.status === 'queued_workspace' || task.status === 'awaiting_approval'
              ? t(`mainConv.dock.status.${task.status}`) : null);
          return <li className="gs-check" key={row.source + row.id}>
            <details className="gs-check-text">
              <summary><span>{state && state + ' · '}{title}</span><IconChevron open size={15} /></summary>
              <div className="gs-check-body">
                {task && <>
                  <span className="gs-owner">{[task.agent, task.model].filter(Boolean).join(' · ')}</span>
                  {task.errorMessage && <p>{task.errorMessage}</p>}
                  {task.resultSummary && <p>{task.resultSummary}</p>}
                </>}
                {todo && <>
                  {(todo.evidence || todo.note) && <p>{goalDisplayTitle(todo.evidence || todo.note || '')}</p>}
                  {todo.reviewMaterials?.map((item, i) => <GoalArtifact key={i} item={item} onOpenFile={actions?.openFile} />)}
                </>}
                <DiscussItem inline delivery={title} status={state || label} />
              </div>
            </details>
          </li>;
        })}</ul>
      </div>;
    })}
    {!data.mountedVerifyTree && <p className="gs-meta">{t(data.verifySummary?.packStatus === 'absent'
      ? 'loopx.delivery.absent' : 'loopx.delivery.unavailable')}</p>}
  </section>;
}

function formatTreeValue(value: number | null, unit: string): string {
  if (value === null) return t('loopx.accept.tree.unmeasured');
  const formatted = Number.isInteger(value) ? String(value) : String(Number(value.toFixed(4)));
  return unit ? `${formatted} ${unit}` : formatted;
}

/** Inline responsive SVG ratchet climbing curve: promoted step curve, muted regressions, and M1-voided diagnostic_only markers. */
function MetricRatchetClimbingCurve({ metric }: { metric: MetricNodeView }) {
  const pts = metric.history;
  const width = 360;
  const height = 112;
  const padX = 16;
  const padY = 16;

  const windowStartBest = metric.windowStartBestValue ?? null;
  const historicalBest = metric.historicalBestValue ?? null;
  const activeBasis = metric.bestBasisDigest ?? null;
  const isCurrentBasisPoint = (pt: MetricNodeView['history'][number]): boolean =>
    !activeBasis || !pt.basisDigest || pt.basisDigest === activeBasis;
  const currentBasisPts = pts.filter(isCurrentBasisPoint);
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

  // Build monotone ratchet step path across turns: anchor at window-start verified best
  // (when earlier promotions rolled out of the 64-point window) or leave leading unpromoted
  // span blank, and advance ONLY on verified `promoted` records (never on `regressed` or `diagnostic_only`).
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

  return (
    <div className="acceptance-tree-metric" data-testid={`acceptance-metric-${metric.id}`}>
      <div className="acceptance-tree-metric-head">
        <div className="acceptance-tree-metric-title">
          <strong>{metric.title}</strong>
          <span className="goal-accept-chip">
            {metric.higherIsBetter ? t('loopx.research.higherIsBetter') : t('loopx.research.lowerIsBetter')}
          </span>
        </div>
        <div className="acceptance-tree-metric-stats">
          {metric.baselineValue !== null || historicalBest === null ? (
            <span>
              {t('loopx.accept.tree.baseline')}: <strong>{formatTreeValue(metric.baselineValue, metric.unit)}</strong>
            </span>
          ) : null}
          {historicalBest !== null && (
            <span data-testid="acceptance-tree-historical-best">
              {t('loopx.accept.tree.historicalBest')}: <strong>{formatTreeValue(historicalBest, metric.unit)}</strong>
            </span>
          )}
          <span>
            {t('loopx.accept.tree.best')}: <strong>{currentBestLabel}</strong>
          </span>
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
        {stepPath && <path d={stepPath} className="curve-ratchet" fill="none" />}
        {pts.map((pt, idx) => {
          const cx = xOf(idx, pts.length);
          const cy = yOf(pt.value);
          const currentBasis = isCurrentBasisPoint(pt);
          const effectiveStatus = currentBasis ? pt.status : 'regressed';
          const statusTag = currentBasis ? pt.status : t('loopx.accept.tree.historicalTag');
          return (
            <circle
              key={`${pt.turnIndex}-${pt.candidateRef}-${idx}`}
              cx={cx}
              cy={cy}
              r={effectiveStatus === 'promoted' ? 4 : 3}
              className={`curve-point is-${effectiveStatus}`}
            >
              <title>{`${pt.candidateRef}: ${formatTreeValue(pt.value, metric.unit)} (${statusTag})`}</title>
            </circle>
          );
        })}
      </svg>

      {m1VoidedCount > 0 && (
        <p className="acceptance-tree-m1-note" data-testid="acceptance-tree-m1-voided">
          {t('loopx.accept.tree.m1Voided', m1VoidedCount)}
        </p>
      )}
      {abbaBaselinePendingCount > 0 && (
        <p className="acceptance-tree-m1-note" role="status" data-testid="acceptance-tree-abba-baseline-needed">
          {abbaHighJitterCount > 0 && abbaPlainPendingCount > 0
            ? `${t('loopx.accept.tree.abbaBaselineNeeded', abbaHighJitterCount)} ${t('loopx.accept.tree.abbaConfiguredBaselineNeeded', abbaPlainPendingCount)}`
            : abbaHighJitterCount > 0
              ? t('loopx.accept.tree.abbaBaselineNeeded', abbaHighJitterCount)
              : t('loopx.accept.tree.abbaConfiguredBaselineNeeded', abbaPlainPendingCount)}
        </p>
      )}
    </div>
  );
}

/**
 * Adaptive AcceptanceTree card shared across Goal Overview first screen, Acceptance, and Research:
 * - Renders Ratchet Climbing Curve automatically whenever a MetricNode exists (zero manual research-mode toggle).
 * - Renders calm compact GateNode indicators when only boolean invariant gates exist.
 * - Surfaces in-place Owner Gate approval/rejection whenever an Agent requests relaxation or metric redefinition.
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
  const visibleGates = compact
    ? [...tree.gates.filter(g => g.verdict !== 'passed'), ...tree.gates.filter(g => g.verdict === 'passed')].slice(0, 4)
    : tree.gates;
  const hasRunnableNodes =
    tree.gates.some(g => g.hasCheckArgv || g.sealedHoldout || g.externalPackId !== null) ||
    tree.metrics.some(m => m.hasMeasureArgv);
  const gateSummaryStatus: AcceptanceStatus =
    failed > 0
      ? 'failed'
      : total > 0 && passed === total
        ? 'accepted'
        : 'unverified';

  return (
    <div
      className={`acceptance-tree-card${compact ? ' is-compact' : ''}`}
      data-testid="acceptance-tree-card"
      data-first-screen-mode={tree.firstScreenMode}
    >
      <div className="acceptance-tree-bar">
        {editorial && <h3 className="gs-title">{t('loopx.accept.checks')}</h3>}
        <span className={`goal-accept-chip is-${gateSummaryStatus}`}>
          {t('loopx.accept.tree.gatesSummary', passed, total)}
        </span>
        <div className="acceptance-tree-escalations">
          {tree.pairedAbbaActive && <span className="goal-accept-chip">{t('loopx.accept.tree.badgeAbba')}</span>}
          {tree.outOfTreeSealActive && <span className="goal-accept-chip">{t('loopx.accept.tree.badgeSealed')}</span>}
          {tree.l4BranchingActive && (
            <span className="goal-accept-chip is-stale">
              {tree.turnGuidance?.recommendedAction === 'retain_verified_checkpoint_budget_exhausted'
                ? t('loopx.accept.tree.badgeL4BudgetHold')
                : tree.turnGuidance?.recommendedAction === 'probe_counterfactual_mechanism_before_switching'
                  ? t('loopx.accept.tree.badgeL4Probe')
                  : t('loopx.accept.tree.badgeL4')}
            </span>
          )}
          {writable && hasRunnableNodes && onRunTree && (
            <button
              type="button"
              className="ghost"
              disabled={busy}
              data-testid="run-acceptance-tree-btn"
              onClick={onRunTree}
            >
              {t('loopx.accept.tree.runTree')}
            </button>
          )}
        </div>
      </div>

      {tree.turnGuidance && tree.turnGuidance.kind !== 'awaiting_owner_gate' && (
        <p className="acceptance-tree-m1-note" role="status" data-testid="acceptance-turn-guidance">
          {tree.turnGuidance.kind === 'stalled_l4_branching'
            ? `${
                tree.turnGuidance.recommendedAction === 'retain_verified_checkpoint_budget_exhausted'
                  ? t(
                      'loopx.accept.tree.guidanceL4BudgetStop',
                      tree.turnGuidance.bestCandidateRef ?? 'best',
                      tree.turnGuidance.budgetFeasibilityStatus ?? 'deadline_infeasible',
                    )
                  : tree.turnGuidance.recommendedAction === 'probe_counterfactual_mechanism_before_switching'
                    ? tree.turnGuidance.budgetFeasibilityStatus === 'deadline_infeasible' ||
                      tree.turnGuidance.budgetFeasibilityStatus === 'token_infeasible' ||
                      tree.turnGuidance.budgetFeasibilityStatus === 'eval_slot_infeasible'
                      ? t(
                          'loopx.accept.tree.guidanceL4FallbackProbe',
                          tree.turnGuidance.bestCandidateRef ?? 'best',
                          tree.turnGuidance.budgetFeasibilityStatus,
                        )
                      : t('loopx.accept.tree.guidanceL4Probe', tree.turnGuidance.bestCandidateRef ?? 'best')
                    : t('loopx.accept.tree.guidanceL4', tree.turnGuidance.bestCandidateRef ?? 'best')
              }${
                tree.turnGuidance.deadEndExclusions && tree.turnGuidance.deadEndExclusions.length > 0
                  ? ` · ${t('loopx.accept.tree.guidanceL4Exclusions', tree.turnGuidance.deadEndExclusions.join(', '))}`
                  : ''
              }`
            : tree.turnGuidance.kind === 'noise_limited_micro_gains'
              ? t('loopx.accept.tree.guidanceNoiseAbba', tree.turnGuidance.probeCandidateRef ?? 'candidate')
              : t('loopx.accept.tree.guidanceM1', tree.turnGuidance.failingGateIds.join(', ') || 'gate')}
        </p>
      )}

      {tree.pendingOwnerGate && (
        <div className="acceptance-tree-owner-gate" tabIndex={focus && 'ownerId' in focus && focus.ownerId === tree.pendingOwnerGate.gateId ? -1 : undefined}
          role="region" aria-label={t('loopx.accept.tree.ownerGateTitle')} data-testid="acceptance-owner-gate">
          <strong>{t('loopx.accept.tree.ownerGateTitle')}</strong>
          <p className="goal-acceptance-note">
            {tree.pendingOwnerGate.requestedBy}: {tree.pendingOwnerGate.reason}
          </p>
          <ul>
            {tree.pendingOwnerGate.violations.map((v, idx) => (
              <li key={`${v.code}-${v.subject}-${idx}`}>
                <code>{v.subject || v.code}</code>
                <span>{v.detail}</span>
              </li>
            ))}
          </ul>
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

      {tree.firstScreenMode === 'climbing_curve' && tree.metrics.map(metric => (
        <MetricRatchetClimbingCurve key={metric.id} metric={metric} />
      ))}

      <ul className="acceptance-tree-gates" data-testid="acceptance-tree-gates">
        {visibleGates.map(gate => {
          const chipState: AcceptanceStatus =
            gate.verdict === 'passed' ? 'accepted' : gate.verdict === 'failed' ? 'failed' : 'unverified';
          if (editorial) return <li key={gate.id}>
            <details className="gs-check-text">
              <summary>
                <span className={`goal-accept-chip is-${chipState}`}>{t(`loopx.accept.status.${chipState}`)}</span>
                <span>{gate.title}</span><IconChevron open size={15} />
              </summary>
              <div className="gs-check-body">
                <p>{t(`loopx.accept.status.${chipState}`)} {gate.thresholdLabel && <code>{gate.thresholdLabel}</code>}</p>
                {gate.addedBy === 'agent_tightening' && <span>{t('loopx.accept.tree.tightenedTag')}</span>}
                {gate.counterexampleRef && <p>{gate.counterexampleRef}</p>}
                <DiscussItem inline next={gate.title} />
              </div>
            </details>
          </li>;
          return (
            <li key={gate.id} tabIndex={focus && 'gateId' in focus && focus.gateId === gate.id ? -1 : undefined}>
              <span className={`goal-accept-chip is-${chipState}`}>
                {t(`loopx.accept.status.${chipState}`)}
              </span>
              <span>{compact && gate.id === 'completion' && summarized?.includes(gate.title) ? t('loopx.home.completion') : gate.title}</span>
              {gate.thresholdLabel && <code>{gate.thresholdLabel}</code>}
              {gate.addedBy === 'agent_tightening' && (
                <span className="goal-accept-chip">{t('loopx.accept.tree.tightenedTag')}</span>
              )}
              {onAskSteward && gate.verdict !== 'passed' && gate.tier !== 'owner_gated' && !tree.pendingOwnerGate && (
                <button type="button" className="text-btn gate-ask-steward" disabled={busy}
                  aria-label={t('loopx.goalSteward.askAbout', gate.title)}
                  onClick={() => onAskSteward(t('loopx.goalSteward.gateDraft', gate.title, gate.id, tree.revision))}>
                  {t('loopx.goalSteward.askAction')}
                </button>
              )}
              {gate.counterexampleRef && <small>{gate.counterexampleRef}</small>}
            </li>
          );
        })}
      </ul>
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
          <strong>{pack.packId}</strong>
          <span className="goal-accept-chip">{pack.tiers.join(', ')}</span>
          {pack.gitHead && <code>{pack.gitHead.slice(0, 8)}</code>}
          {pack.suiteCount > 0 && (
            <span className={`goal-accept-chip is-${pack.verifiedSuiteCount === pack.suiteCount ? 'accepted' : 'unverified'}`}>
              {t('loopx.accept.tree.shaVerified', pack.verifiedSuiteCount, pack.suiteCount)}
            </span>
          )}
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
        {pack.description && <small className="verify-tree-pack-desc">{pack.description}</small>}
      </summary>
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
              <details key={domain} className="verify-tree-domain-node" open={domains.length <= 3}>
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
  const hasExternal = mounted.externalPacks.length > 0;
  return (
    <div className="acceptance-tree-card verify-tree-explorer" data-testid="unified-verify-tree-explorer">
      <div className="acceptance-tree-bar">
        <strong>{t('loopx.accept.tree.mountedTitle')}</strong>
        <div className="acceptance-tree-escalations">
          {mounted.publicPack && (
            <span className="goal-accept-chip">
              {t('loopx.accept.tree.publicTier', mounted.publicPack.suiteCount)}
            </span>
          )}
          {hasExternal && (
            <span className="goal-accept-chip is-accepted">
              {t('loopx.accept.tree.privateSummary', mounted.totalExternalPacks, mounted.totalExternalSuites)}
            </span>
          )}
        </div>
      </div>

      {writable && mounted.unboundExternalPackIds.length > 0 && onBindMountedPacks && (
        <div className="goal-accept-actions">
          <button
            type="button"
            className="primary"
            disabled={busy}
            data-testid="bind-mounted-packs-btn"
            onClick={onBindMountedPacks}
          >
            {t('loopx.accept.tree.bindPacks')}
          </button>
        </div>
      )}

      <div className="verify-tree-packs">
        {mounted.publicPack && <PackSuiteTreeBranch pack={mounted.publicPack} defaultOpen={!hasExternal} />}
        {mounted.externalPacks.map((pack, idx) => (
          <PackSuiteTreeBranch
            key={pack.packId}
            pack={pack}
            defaultOpen={idx === 0}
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
  useEffect(() => {
    let alive = true, timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    setState({ readback: null, plan: null, failed: false });
    const once = async () => {
      try {
        const readback = await readAcceptance(token, goalId, controller.signal);
        const plan = await readPreparedPlan(token, goalId, controller.signal).catch(() => undefined);
        if (alive) setState({ readback, plan: plan ?? null, planFailed: plan === undefined, failed: false });
      } catch {
        if (!alive || controller.signal.aborted) return;
        setState(prev => ({ ...prev, failed: true }));
      } finally {
        if (alive) timer = setTimeout(() => void once(), REFRESH_MS);
      }
    };
    void once();
    return () => { alive = false; clearTimeout(timer); controller.abort(); };
  }, [token, goalId, nonce]);
  return { ...state, reload: useCallback(() => setNonce(n => n + 1), []) };
}

const statusWord = (status: AcceptanceStatus) => t(`loopx.accept.status.${status}`);

type Pending = { kind: 'verify' | 'clear-checks' } | { kind: 'adopt' };

/** The Goal's unified AcceptanceTree & owner check surface. */
export function GoalAcceptance({ token, goal, readOnly = false, focus, onAskSteward }: {
  token: string | undefined; goal: LoopxGoal; readOnly?: boolean; focus?: HomeTarget['acceptance']; onAskSteward?: (draft: string) => void;
}) {
  const { readback, plan, planFailed, failed, reload } = useAcceptance(token, goal.goalId);
  const observation: Observation | null = goal.acceptance?.goalId === goal.goalId ? goal.acceptance : null;
  const contract: Contract | null = readback ? readback.contract : observation?.contract ?? null;
  const treeView = resolveAcceptanceTreeView(contract);
  const [pending, setPending] = useState<Pending | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const flight = useRef(false);
  useEffect(() => { setPending(null); setError(''); setNotice(''); }, [goal.goalId, readOnly]);
  const active = (contract?.lifecycleState ?? 'active') === 'active' && goal.activationState === 'active';
  const writable = !readOnly && readback !== null && !failed && active;
  // A poll must not transfer an open confirmation to another revision or proposal.
  useEffect(() => setPending(null), [readback?.providerRevision, plan?.proposalId, writable]);
  const checks = contract?.checks ?? null;
  const outcomeReqs = (contract?.outcomes ?? []).flatMap(o => o.requirements);
  const ownCriteria = checks ? criterionStates(checks).filter(c => !outcomeReqs.some(r => r.id === c.id && r.description === c.description)) : [];
  const outcomeStates = new Map(checks ? criterionStates(checks).map(c => [c.id, c.state]) : []);

  const run = async (action: Pending['kind']) => {
    if (flight.current || !writable) return;
    flight.current = true; setBusy(true); setError(''); setNotice('');
    try {
      if (action === 'adopt') { if (!plan) return; await adoptPlan(token, plan.proposalId); }
      else await operateAcceptance(token, goal.goalId, action as AcceptanceOperation, readback!.providerRevision);
      setNotice(action === 'clear-checks' ? t('loopx.accept.cleared') : action === 'adopt' ? t('loopx.accept.adopted') : t('loopx.accept.verified'));
    } catch {
      setError(t('loopx.accept.unconfirmed'));
    } finally {
      flight.current = false; setBusy(false); setPending(null); reload();
    }
  };

  const handleResolveOwnerGate = async (decision: 'approve' | 'reject') => {
    if (flight.current || !writable || !readback) return;
    flight.current = true; setBusy(true); setError(''); setNotice('');
    try {
      await resolveTreeOwnerGate(token, goal.goalId, decision, readback.providerRevision);
      setNotice(t('loopx.accept.tree.ownerGateResolved'));
    } catch {
      setError(t('loopx.accept.unconfirmed'));
    } finally {
      flight.current = false; setBusy(false); reload();
    }
  };

  const handleBindMountedPacks = async () => {
    if (flight.current || !writable || !readback) return;
    flight.current = true; setBusy(true); setError(''); setNotice('');
    try {
      await bindMountedVerifyTreePacks(token, goal.goalId, readback.providerRevision);
      setNotice(t('loopx.accept.tree.packsBound'));
    } catch {
      setError(t('loopx.accept.unconfirmed'));
    } finally {
      flight.current = false; setBusy(false); reload();
    }
  };

  const handleRunTree = async (options: { run_mounted_packs?: boolean; pack_ids?: string[] } = {}) => {
    if (flight.current || !writable || !readback) return;
    flight.current = true; setBusy(true); setError(''); setNotice('');
    try {
      await runGoalAcceptanceTree(token, goal.goalId, readback.providerRevision, options);
      setNotice(t('loopx.accept.tree.treeRan'));
    } catch {
      setError(t('loopx.accept.unconfirmed'));
    } finally {
      flight.current = false; setBusy(false); reload();
    }
  };

  const gaps = observation?.gaps ?? [], guards = observation?.guards ?? [];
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
    </div>
    <p className="goal-acceptance-note">{t('loopx.accept.note')}</p>
    {failed || planFailed ? <p className="goal-failure" role="alert">{t(failed ? 'loopx.accept.unavailable' : 'loopx.accept.plan.unavailable')} <button type="button" className="ghost" onClick={reload}>{t('common.retry')}</button></p> : null}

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
    </div> : !treeView && !plan && !failed ? <p className="goal-empty" role={readback || observation ? undefined : 'status'}>{t(readback || observation ? 'loopx.accept.noChecks' : 'common.loading')}</p> : null}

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
