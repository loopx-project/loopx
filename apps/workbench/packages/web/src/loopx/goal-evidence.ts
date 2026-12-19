import { executionMeasurementError, normalizeExploreMetricProfile, type ExploreMetricProfile } from '../../../../../../loopx/control_plane/capabilities/explore_measurements.ts';
import { ActionError } from './actions';
import {
  measurementComparisonKey,
  parseExploreHistoryPage,
  type ExploreHistoryEvent,
  type RawExploreMeasurement,
} from './explore';
import { loopxApiPath } from './host-url';
import { takeLoopxStartupRead } from './startup-read';

export type FoldApplication = { kind: 'fold'; turnKey: string; receiptSha256: string };
export type ForkApplication = { kind: 'fork'; receiptSha256: string };
export type ForkReadback = { checkpointSha256: string; historySha256: string };
type EvidencePage = {
  items: ExploreHistoryEvent[]; ratchets: MetricSeries[];
  latestFold: FoldApplication | null; fork: ForkApplication | null; partial: boolean;
};
type MetricPoint = {
  id: string;
  title: string;
  reference: string;
  value: number | null;
  best: number | null;
  retained?: { title: string; reference: string; tree: string };
  tree?: string;
  rejected: boolean;
  restored?: boolean;
  forkProposed?: boolean;
};
export type MetricSeries = {
  key: string;
  nodeId: string;
  profile: ExploreMetricProfile;
  points: MetricPoint[];
  variant: 'findings' | 'ratchet';
  partial?: boolean;
};

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Invalid checkpoint evidence');
  return value as Record<string, unknown>;
}

function text(value: unknown): string {
  if (typeof value !== 'string' || !value) throw new Error('Missing checkpoint evidence identity');
  return value;
}

function measurement(value: unknown): number | null {
  if (value === null || typeof value === 'number' && Number.isFinite(value)) return value;
  throw new Error('Invalid checkpoint measurement');
}

function sha256(value: unknown): string {
  if (typeof value !== 'string' || !/^[a-f0-9]{64}$/.test(value)) throw new Error('Invalid evidence digest');
  return value;
}

function parseFoldApplication(raw: unknown, goalId: string): FoldApplication {
  const row = record(raw);
  const turnKey = text(row.turn_key);
  const receiptSha256 = sha256(row.receipt_sha256);
  if (row.goal_id !== goalId || !/^sha256:[a-f0-9]{64}$/.test(turnKey)) {
    throw new Error('Invalid fold application identity');
  }
  return { kind: 'fold', turnKey, receiptSha256 };
}

export async function fetchGoalFoldEvidence(
  token: string | undefined, goalId: string, expected: FoldApplication, signal: AbortSignal,
): Promise<FoldApplication> {
  const query = new URLSearchParams({ goal_id: goalId, view: 'fold-evidence', turn_key: expected.turnKey });
  const response = await fetch(loopxApiPath(`/api/loopx/api/chat/explore-results?${query}`), {
    signal,
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  if (!response.ok) throw new ActionError(response.status, 'goal_fold_receipt_unavailable', 'Fold receipt is unavailable');
  const body = await response.json();
  const application = parseFoldApplication(body?.application, goalId);
  if (body.ok !== true || body.goal_id !== goalId || application.turnKey !== expected.turnKey
      || application.receiptSha256 !== expected.receiptSha256) {
    throw new Error('Fold receipt changed');
  }
  return application;
}

export async function fetchGoalForkEvidence(
  token: string | undefined, goalId: string, expected: ForkApplication, signal: AbortSignal,
): Promise<ForkReadback> {
  const query = new URLSearchParams({ goal_id: goalId, view: 'fork-evidence', receipt_sha256: expected.receiptSha256 });
  const response = await fetch(loopxApiPath(`/api/loopx/api/chat/explore-results?${query}`), {
    signal,
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  if (!response.ok) throw new ActionError(response.status, 'goal_fork_receipt_unavailable', 'Fork receipt is unavailable');
  const body = await response.json();
  const fork = record(body?.fork);
  if (body.ok !== true || body.goal_id !== goalId || fork.goal_id !== goalId || fork.receipt_sha256 !== expected.receiptSha256) {
    throw new Error('Fork receipt changed');
  }
  return { checkpointSha256: sha256(fork.checkpoint_sha256), historySha256: sha256(fork.history_sha256) };
}

export function parseRatchetOverview(raw: unknown, goalId: string): { series: MetricSeries[]; partial: boolean } {
  if (raw == null) return { series: [], partial: false };
  const page = record(raw);
  if (page.goal_id !== goalId || !Array.isArray(page.series) || page.series.length > 4 || typeof page.partial !== 'boolean') {
    throw new Error('Invalid checkpoint evidence scope or coverage');
  }
  return {
    partial: page.partial,
    series: page.series.map((input): MetricSeries => {
      const series = record(input);
      const profile = normalizeExploreMetricProfile(series.profile);
      if (!Array.isArray(series.points) || series.points.length === 0 || series.points.length > 16 || typeof series.partial !== 'boolean') {
        throw new Error('Invalid checkpoint series coverage');
      }
      const points = series.points.map((inputPoint): MetricPoint => {
        const entry = record(inputPoint);
        const retained = entry.retained == null ? null : record(entry.retained);
        const title = text(entry.checkpoint_id);
        const tree = text(entry.tree_oid);
        if (typeof entry.verification_passed !== 'boolean' || typeof entry.restored !== 'boolean' || typeof entry.fork_proposed !== 'boolean') {
          throw new Error('Invalid checkpoint transition evidence');
        }
        return {
          id: JSON.stringify([title, tree]),
          title,
          reference: text(entry.candidate_ref),
          tree,
          value: measurement(entry.value),
          best: retained ? measurement(retained.value) : null,
          retained: retained ? {
            title: text(retained.checkpoint_id), reference: text(retained.candidate_ref), tree: text(retained.tree_oid),
          } : undefined,
          rejected: entry.restored || !entry.verification_passed,
          restored: entry.restored,
          forkProposed: entry.fork_proposed,
        };
      });
      const nodeId = text(series.node_id);
      return { key: JSON.stringify(['ratchet', nodeId, profile]), nodeId, profile, points, variant: 'ratchet', partial: series.partial };
    }),
  };
}

export async function fetchRecentGoalEvidence(
  token: string | undefined, goalId: string, signal: AbortSignal,
): Promise<EvidencePage | null> {
  const query = new URLSearchParams({ goal_id: goalId, view: 'recent-evidence' });
  const path = loopxApiPath(`/api/loopx/api/chat/explore-results?${query}`);
  const startup = takeLoopxStartupRead(path, token, signal);
  const response = (startup ? await startup : null) ?? await fetch(path, {
    signal,
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  // Old Core releases do not implement this view.
  if (response.status === 400 || response.status === 404) return null;
  if (!response.ok) throw new ActionError(response.status, 'goal_evidence_unavailable', 'Goal evidence is unavailable');
  const body = await response.json();
  if (body?.ok !== true || body.goal_id !== goalId || typeof body.available !== 'boolean' || typeof body.partial !== 'boolean') {
    throw new ActionError(502, 'goal_evidence_scope', 'Goal evidence scope or coverage changed');
  }
  if (!body.available) return null;
  const ratchet = parseRatchetOverview(body.ratchets, goalId);
  const folds: unknown = body.fold_applications;
  if (folds != null && (!Array.isArray(folds) || folds.length > 8)) {
    throw new Error('Invalid fold evidence coverage');
  }
  const latestFold = Array.isArray(folds) && folds.length
    ? parseFoldApplication(folds[0], goalId) : null;
  return {
    items: parseExploreHistoryPage(body, goalId).items, ratchets: ratchet.series,
    latestFold,
    fork: body.checkpoint_fork_sha256 == null ? null : { kind: 'fork', receiptSha256: sha256(body.checkpoint_fork_sha256) },
    partial: body.partial || ratchet.partial,
  };
}

export function projectGoalEvidence(items: readonly ExploreHistoryEvent[]) {
  type Observation = MetricPoint & { value: number; confirmed: boolean };
  const milestones = new Map<string, ExploreHistoryEvent>();
  for (const finding of items) {
    if (finding.event_kind !== 'finding') continue;
    milestones.delete(finding.result_id);
    milestones.set(finding.result_id, finding);
  }

  const confirmedByResult = new Map<string, Set<string>>();
  for (const [resultId, latest] of milestones) {
    if (latest.status !== 'confirmed') continue;
    const measurements = latest.measurements ?? [];
    if (measurements.length === 0 || executionMeasurementError(measurements, latest.execution_observation) !== null) {
      continue;
    }
    const active = new Set<string>();
    for (const measurement of measurements) {
      if (measurement.value === null) continue;
      const key = JSON.stringify([latest.node_id, measurementComparisonKey(measurement)]);
      const id = JSON.stringify([measurement.candidate_ref, measurement.evidence_ref]);
      active.add(JSON.stringify([key, id, measurement.value]));
    }
    if (active.size > 0) confirmedByResult.set(resultId, active);
  }

  const groups = new Map<string, { nodeId: string; profile: RawExploreMeasurement; points: Map<string, Observation> }>();
  for (const finding of items) {
    if (finding.event_kind !== 'finding') continue;
    const measurements = finding.measurements ?? [];
    if (executionMeasurementError(measurements, finding.execution_observation) !== null) continue;
    const latest = milestones.get(finding.result_id)!;
    const activeConfirmed = confirmedByResult.get(finding.result_id);
    for (const measurement of measurements) {
      if (measurement.value === null) continue;
      const key = JSON.stringify([finding.node_id, measurementComparisonKey(measurement)]);
      const points = groups.get(key)?.points ?? new Map<string, Observation>();
      const id = JSON.stringify([measurement.candidate_ref, measurement.evidence_ref]);
      const confirmed = activeConfirmed?.has(JSON.stringify([key, id, measurement.value])) ?? false;
      points.set(id, {
        id,
        value: measurement.value,
        best: null,
        title: finding.title,
        reference: measurement.evidence_ref,
        confirmed,
        rejected: !confirmed && latest.status === 'refuted',
      });
      // Recency follows the evidence window's append order.
      groups.delete(key);
      groups.set(key, { nodeId: finding.node_id, profile: measurement, points });
    }
  }

  const series: MetricSeries[] = [...groups].slice(-8).reverse().map(([key, { nodeId, profile, points }]) => {
    let best: number | null = null;
    const observed = [...points.values()].map(point => {
      if (point.confirmed
          && (best === null || (profile.higher_is_better ? point.value > best : point.value < best))) {
        best = point.value;
      }
      return { ...point, best };
    });
    return { key, nodeId, profile, points: observed.slice(-16), variant: 'findings', partial: points.size > 16 };
  });
  return {
    series,
    partial: groups.size > series.length,
    milestones: [...milestones.values()].reverse()
      .filter(finding => finding.status === 'confirmed' && finding.evidence_refs.length > 0).slice(0, 4),
  };
}
