/**
 * Per-Goal "changes since last view" checkpoint and structured diff.
 *
 * Quiet by default: on first visit, or when nothing observable changed since the last acknowledged
 * checkpoint, `diffSinceLastView` returns an empty list and the UI renders nothing.
 * Every delta is derived strictly from canonical typed fields—unknown values never become zero.
 */
import { formatNumber, t } from '../i18n';
import { gateCounts, technicalAcceptanceTree, type AcceptanceTreeView } from '../loopx/acceptance';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import {
  isMetricUnavailable,
  stageFromCycleStage,
  type GoalSurfaceDataModel,
  type GoalSurfaceMemoryVerdict,
  type GoalSurfaceStage,
  type MetricFreshness,
  type SurfaceModeStorage,
} from './goal-surface';

export const GOAL_VIEW_CHECKPOINT_KEY = 'loopx.goal.lastView.v1';
const MAX_STORED_GOALS = 128;
const MAX_EVIDENCE_IDS = 20;
const MAX_CHANGES = 5;

export interface GoalViewCheckpoint {
  seenAt: string;
  status: string | null;
  stage: GoalSurfaceStage | null;
  tasksDone: number | null;
  tasksTotal: number | null;
  acceptancePassed: number | null;
  acceptanceFailed: number | null;
  acceptanceTotal: number | null;
  /** False when neither the data model nor the reader supplied an acceptance tree. */
  acceptanceTreeAvailable: boolean;
  /** Null means a present tree explicitly reports no pending gate; undefined means that observation is unavailable. */
  pendingOwnerGateId: string | null | undefined;
  evidenceCount: number;
  evidenceIds: string[];
  solutionsCount: number;
  selectedSolutionId: string | null;
  prNumber: number | null;
  prTestStatus: 'passed' | 'failed' | 'untested' | null;
  metricValue: number | null;
  metricUnit: string;
  metricFreshness: MetricFreshness | null;
  watchVerdict: GoalSurfaceMemoryVerdict | null;
  latestProgress: string | null;
}

export type SinceChangeKind =
  | 'gate_opened'
  | 'gate_resolved'
  | 'acceptance_failed'
  | 'acceptance_progressed'
  | 'stage_changed'
  | 'metric_unavailable'
  | 'metric_changed'
  | 'evidence_added'
  | 'solutions_added'
  | 'pr_updated'
  | 'reflect_verdict'
  | 'tasks_completed';

export type SinceChangeTone = 'danger' | 'warn' | 'positive' | 'info' | 'neutral';

export interface SinceChangeItem {
  kind: SinceChangeKind;
  tone: SinceChangeTone;
  text: string;
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const own = (record: Record<string, unknown>, key: string): unknown =>
  (Object.hasOwn(record, key) ? record[key] : undefined);
const optionalString = (value: unknown, max = 240): string | null =>
  (typeof value === 'string' && value.trim() ? value.trim().slice(0, max) : null);
const optionalFinite = (value: unknown): number | null =>
  (typeof value === 'number' && Number.isFinite(value) ? value : null);
const nonNegInt = (value: unknown): number | null =>
  (typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null);

const STAGES: ReadonlySet<string> = new Set(['explore', 'decide', 'review', 'watch']);
const FRESHNESS: ReadonlySet<string> = new Set(['fresh', 'stale', 'unavailable']);
const TEST_STATUSES: ReadonlySet<string> = new Set(['passed', 'failed', 'untested']);
const VERDICTS: ReadonlySet<string> = new Set(['improved', 'neutral', 'regressed', 'inconclusive']);

const scopeKey = (hostId: string | null | undefined, goalId: string): string =>
  `${hostId ? `${hostId}:` : ''}${goalId}`;

function parseCheckpoint(raw: unknown): GoalViewCheckpoint | null {
  if (!isRecord(raw)) return null;
  const seenAt = optionalString(own(raw, 'seenAt'), 80);
  if (!seenAt) return null;
  const stageRaw = own(raw, 'stage');
  const freshRaw = own(raw, 'metricFreshness');
  const testRaw = own(raw, 'prTestStatus');
  const verdictRaw = own(raw, 'watchVerdict');
  const idsRaw = own(raw, 'evidenceIds');
  const evidenceIds = Array.isArray(idsRaw)
    ? idsRaw.filter((item): item is string => typeof item === 'string' && item.length > 0).slice(0, MAX_EVIDENCE_IDS)
    : [];
  const hasPendingOwnerGateId = Object.hasOwn(raw, 'pendingOwnerGateId');
  const pendingOwnerGateRaw = own(raw, 'pendingOwnerGateId');
  const pendingOwnerGateId = !hasPendingOwnerGateId
    ? undefined
    : pendingOwnerGateRaw === null
      ? null
      : optionalString(pendingOwnerGateRaw, 160) ?? undefined;
  const acceptanceTreeAvailableRaw = own(raw, 'acceptanceTreeAvailable');
  // Legacy checkpoints predate the availability marker but always wrote pendingOwnerGateId.
  const acceptanceTreeAvailable = typeof acceptanceTreeAvailableRaw === 'boolean'
    ? acceptanceTreeAvailableRaw
    : acceptanceTreeAvailableRaw === undefined && hasPendingOwnerGateId;
  return {
    seenAt,
    status: optionalString(own(raw, 'status'), 100),
    stage: typeof stageRaw === 'string' && STAGES.has(stageRaw) ? stageRaw as GoalSurfaceStage : null,
    tasksDone: nonNegInt(own(raw, 'tasksDone')),
    tasksTotal: nonNegInt(own(raw, 'tasksTotal')),
    acceptancePassed: nonNegInt(own(raw, 'acceptancePassed')),
    acceptanceFailed: nonNegInt(own(raw, 'acceptanceFailed')),
    acceptanceTotal: nonNegInt(own(raw, 'acceptanceTotal')),
    acceptanceTreeAvailable,
    pendingOwnerGateId,
    evidenceCount: nonNegInt(own(raw, 'evidenceCount')) ?? 0,
    evidenceIds,
    solutionsCount: nonNegInt(own(raw, 'solutionsCount')) ?? 0,
    selectedSolutionId: optionalString(own(raw, 'selectedSolutionId'), 160),
    prNumber: nonNegInt(own(raw, 'prNumber')),
    prTestStatus: typeof testRaw === 'string' && TEST_STATUSES.has(testRaw)
      ? testRaw as 'passed' | 'failed' | 'untested' : null,
    metricValue: optionalFinite(own(raw, 'metricValue')),
    metricUnit: typeof own(raw, 'metricUnit') === 'string' ? (own(raw, 'metricUnit') as string).slice(0, 40) : '',
    metricFreshness: typeof freshRaw === 'string' && FRESHNESS.has(freshRaw) ? freshRaw as MetricFreshness : null,
    watchVerdict: typeof verdictRaw === 'string' && VERDICTS.has(verdictRaw)
      ? verdictRaw as GoalSurfaceMemoryVerdict : null,
    latestProgress: optionalString(own(raw, 'latestProgress'), 240),
  };
}

/** Build a canonical, public-safe checkpoint from current Goal surface and Core state. */
export function buildGoalViewCheckpoint(
  data: GoalSurfaceDataModel,
  detail?: LoopxGoalDetail,
  tree?: AcceptanceTreeView | null,
  now: () => string = () => new Date().toISOString(),
  canonicalStage?: GoalSurfaceStage | null,
): GoalViewCheckpoint {
  const effectiveTree = data.acceptanceTree ?? tree ?? null;
  const technical = technicalAcceptanceTree(effectiveTree);
  const counts = technical?.gates.length ? gateCounts(technical) : null;
  const acceptanceTreeAvailable = effectiveTree !== null;
  // Only an explicit null means "no owner gate pending". Missing tree data stays unknown.
  const pendingOwnerGate = effectiveTree?.pendingOwnerGate;
  const pendingOwnerGateId = pendingOwnerGate === null
    ? null
    : optionalString(pendingOwnerGate?.gateId, 160) ?? undefined;

  let tasksDone: number | null = null;
  let tasksTotal: number | null = null;
  if (data.executionTasks && data.executionTasks.total > 0) {
    tasksDone = data.executionTasks.completed;
    tasksTotal = data.executionTasks.total;
  } else if (detail && detail.userTodos.complete && detail.agentTodos.complete) {
    const total = detail.userTodos.total + detail.agentTodos.total;
    if (total > 0) {
      tasksDone = detail.userTodos.done + detail.agentTodos.done;
      tasksTotal = total;
    }
  }

  const evidence = data.evidence ?? [];
  const evidenceIds = evidence
    .slice(0, MAX_EVIDENCE_IDS)
    .map(item => (item.id && item.id.trim() ? item.id.trim() : `${item.source}:${item.title}`.slice(0, 120)));

  const metric = data.metric ?? null;
  const unavailable = !metric || isMetricUnavailable(metric.current, metric.freshness);
  const metricValue = unavailable ? null : (metric.current as number);
  const metricFreshness: MetricFreshness | null = !metric
    ? null
    : unavailable
      ? 'unavailable'
      : metric.freshness === 'stale'
        ? 'stale'
        : 'fresh';

  const watch = metric?.watch;
  const watchVerdict = watch && watch.cycleId === data.loop?.cycleId && watch.freshness === 'fresh'
    && watch.beforeValue != null && watch.afterValue != null
    ? watch.verdict
    : null;

  const pr = data.pr ?? null;
  const stage: GoalSurfaceStage | null = data.loop
    ? stageFromCycleStage(data.loop.cycleStage, data.loop.state)
    : (canonicalStage ?? data.goal.stage ?? null);
  return {
    seenAt: now(),
    status: optionalString(detail?.status ?? data.goal.status, 100),
    stage,
    tasksDone,
    tasksTotal,
    acceptancePassed: counts?.passed ?? null,
    acceptanceFailed: counts?.failed ?? null,
    acceptanceTotal: counts?.total ?? null,
    acceptanceTreeAvailable,
    pendingOwnerGateId,
    evidenceCount: evidence.length,
    evidenceIds,
    solutionsCount: data.solutions?.length ?? 0,
    selectedSolutionId: optionalString(data.selectedSolutionId, 160),
    prNumber: nonNegInt(pr?.number),
    prTestStatus: pr?.testStatus ?? null,
    metricValue,
    metricUnit: metric?.unit ?? '',
    metricFreshness,
    watchVerdict,
    latestProgress: optionalString(data.latestProgress, 240),
  };
}

function readAllCheckpoints(storage: SurfaceModeStorage | null | undefined): Record<string, GoalViewCheckpoint> {
  const out: Record<string, GoalViewCheckpoint> = Object.create(null) as Record<string, GoalViewCheckpoint>;
  try {
    const parsed: unknown = JSON.parse(storage?.getItem(GOAL_VIEW_CHECKPOINT_KEY) ?? 'null');
    const goals = isRecord(parsed) ? own(parsed, 'goals') : null;
    if (!isRecord(goals)) return out;
    for (const [key, value] of Object.entries(goals)) {
      if (key === '__proto__' || key === 'constructor' || key === 'prototype') continue;
      const checkpoint = parseCheckpoint(value);
      if (checkpoint) out[key] = checkpoint;
    }
  } catch {
    return out;
  }
  return out;
}

export function readGoalViewCheckpoint(
  storage: SurfaceModeStorage | null | undefined,
  hostId: string | null | undefined,
  goalId: string,
): GoalViewCheckpoint | null {
  const all = readAllCheckpoints(storage);
  const key = scopeKey(hostId, goalId);
  return Object.hasOwn(all, key) ? all[key] : null;
}

export function writeGoalViewCheckpoint(
  storage: SurfaceModeStorage | null | undefined,
  hostId: string | null | undefined,
  goalId: string,
  checkpoint: GoalViewCheckpoint,
): void {
  try {
    if (!storage) return;
    const all = readAllCheckpoints(storage);
    const key = scopeKey(hostId, goalId);
    all[key] = checkpoint;
    const keys = Object.keys(all);
    if (keys.length > MAX_STORED_GOALS) {
      keys
        .sort((a, b) => Date.parse(all[a].seenAt) - Date.parse(all[b].seenAt))
        .slice(0, keys.length - MAX_STORED_GOALS)
        .forEach(evicted => { delete all[evicted]; });
    }
    storage.setItem(GOAL_VIEW_CHECKPOINT_KEY, JSON.stringify({ goals: all }));
  } catch {
    // Storage may be blocked or full; degradation stays in-memory only.
  }
}

/**
 * Mark other observed changes seen without forgetting a gate that could not be read this time.
 * The checkpoint keeps `acceptanceTreeAvailable: false`, so the carried ID is known-last, not a
 * fresh observation. A present tree that explicitly reports null can still resolve it later.
 */
export function acknowledgeGoalViewChanges(
  previous: GoalViewCheckpoint | null,
  current: GoalViewCheckpoint,
): GoalViewCheckpoint {
  const ownerGateObserved = current.acceptanceTreeAvailable && current.pendingOwnerGateId !== undefined;
  if (!previous || ownerGateObserved) return current;
  return { ...current, pendingOwnerGateId: previous.pendingOwnerGateId };
}

const fmtMetric = (value: number, unit: string): string =>
  `${formatNumber(value, { maximumFractionDigits: 3 })}${unit ? ` ${unit}` : ''}`;

/** Compute prioritized, human-readable changes between a stored checkpoint and current state. */
export function diffSinceLastView(
  previous: GoalViewCheckpoint | null,
  current: GoalViewCheckpoint,
): SinceChangeItem[] {
  if (!previous) return [];
  const items: SinceChangeItem[] = [];

  if (current.acceptanceTreeAvailable && current.pendingOwnerGateId !== undefined) {
    if (current.pendingOwnerGateId && current.pendingOwnerGateId !== previous.pendingOwnerGateId) {
      items.push({ kind: 'gate_opened', tone: 'warn', text: t('a2ui.since.gateOpened') });
    } else if (current.pendingOwnerGateId === null && previous.pendingOwnerGateId) {
      items.push({ kind: 'gate_resolved', tone: 'positive', text: t('a2ui.since.gateResolved') });
    }
  }

  // Earlier checkpoints also counted outcome shortcuts. Never restate a prior count over a different total.
  const sameTotal = current.acceptanceTotal === previous.acceptanceTotal;
  if (
    sameTotal && current.acceptanceFailed !== null
    && previous.acceptanceFailed !== null
    && current.acceptanceFailed > previous.acceptanceFailed
  ) {
    items.push({
      kind: 'acceptance_failed',
      tone: 'danger',
      text: t('a2ui.since.acceptanceFailed', current.acceptanceFailed - previous.acceptanceFailed),
    });
  } else if (
    current.acceptancePassed !== null
    && current.acceptanceTotal !== null && sameTotal
    && previous.acceptancePassed !== null
    && current.acceptancePassed > previous.acceptancePassed
  ) {
    items.push({
      kind: 'acceptance_progressed',
      tone: 'positive',
      text: t('a2ui.since.acceptancePassed', previous.acceptancePassed, current.acceptancePassed, current.acceptanceTotal),
    });
  }

  if (current.stage && previous.stage && current.stage !== previous.stage) {
    items.push({
      kind: 'stage_changed',
      tone: 'info',
      text: t('a2ui.since.stageChanged', t(`a2ui.stage.${current.stage}`)),
    });
  }

  if (current.metricFreshness === 'unavailable' && previous.metricFreshness && previous.metricFreshness !== 'unavailable') {
    items.push({ kind: 'metric_unavailable', tone: 'danger', text: t('a2ui.since.metricUnavailable') });
  } else if (
    current.metricValue !== null
    && previous.metricValue !== null
    && current.metricValue !== previous.metricValue
  ) {
    items.push({
      kind: 'metric_changed',
      tone: 'info',
      text: t('a2ui.since.metricChanged', fmtMetric(previous.metricValue, previous.metricUnit), fmtMetric(current.metricValue, current.metricUnit)),
    });
  }

  if (current.watchVerdict && current.watchVerdict !== previous.watchVerdict) {
    items.push({
      kind: 'reflect_verdict',
      tone: current.watchVerdict === 'improved' ? 'positive' : current.watchVerdict === 'regressed' ? 'danger' : 'warn',
      text: t('a2ui.since.reflectVerdict', t(`a2ui.memory.verdict.${current.watchVerdict}`)),
    });
  }

  const prevIds = new Set(previous.evidenceIds);
  const newIdCount = current.evidenceIds.filter(id => !prevIds.has(id)).length;
  const addedEvidence = Math.max(newIdCount, current.evidenceCount - previous.evidenceCount);
  if (addedEvidence > 0) {
    items.push({ kind: 'evidence_added', tone: 'info', text: t('a2ui.since.evidenceAdded', addedEvidence) });
  }

  if (current.solutionsCount > previous.solutionsCount) {
    items.push({
      kind: 'solutions_added',
      tone: 'info',
      text: t('a2ui.since.solutionsAdded', current.solutionsCount - previous.solutionsCount),
    });
  }

  if (
    current.prNumber !== null
    && (current.prNumber !== previous.prNumber || current.prTestStatus !== previous.prTestStatus)
  ) {
    const testWord = current.prTestStatus ? t(`a2ui.pr.testStatus.${current.prTestStatus}`) : null;
    items.push({
      kind: 'pr_updated',
      tone: current.prTestStatus === 'passed' ? 'positive' : current.prTestStatus === 'failed' ? 'danger' : 'info',
      text: testWord
        ? t('a2ui.since.prUpdatedStatus', current.prNumber, testWord)
        : t('a2ui.since.prUpdated', current.prNumber),
    });
  }

  if (
    current.tasksDone !== null
    && previous.tasksDone !== null
    && current.tasksDone > previous.tasksDone
  ) {
    items.push({
      kind: 'tasks_completed',
      tone: 'positive',
      text: t('a2ui.since.tasksCompleted', current.tasksDone - previous.tasksDone),
    });
  }

  return items.slice(0, MAX_CHANGES);
}
