import { executionMeasurementError } from '../../../../../../loopx/control_plane/capabilities/explore_measurements.ts';
import { ActionError } from './actions';
import {
  measurementComparisonKey,
  parseExploreHistoryPage,
  type ExploreHistoryEvent,
  type RawExploreMeasurement,
} from './explore';
import { loopxApiPath } from './host-url';

type EvidencePage = { items: ExploreHistoryEvent[]; partial: boolean };
type MetricPoint = {
  id: string;
  value: number;
  best: number | null;
  finding: ExploreHistoryEvent;
  measurement: RawExploreMeasurement;
};
export type MetricSeries = { key: string; profile: RawExploreMeasurement; points: MetricPoint[] };

export async function fetchRecentGoalEvidence(
  token: string | undefined, goalId: string, signal: AbortSignal,
): Promise<EvidencePage | null> {
  const query = new URLSearchParams({ goal_id: goalId, view: 'recent-evidence' });
  const response = await fetch(loopxApiPath(`/api/loopx/api/chat/explore-results?${query}`), {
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
  return { items: parseExploreHistoryPage(body, goalId).items, partial: body.partial };
}

export function projectGoalEvidence(items: readonly ExploreHistoryEvent[]) {
  const groups = new Map<string, { profile: RawExploreMeasurement; points: Map<string, MetricPoint> }>();
  const milestones = new Map<string, ExploreHistoryEvent>();
  for (const finding of items) {
    if (finding.event_kind !== 'finding') continue;
    milestones.delete(finding.result_id);
    milestones.set(finding.result_id, finding);
    const measurements = finding.measurements ?? [];
    if (executionMeasurementError(measurements, finding.execution_observation) !== null) continue;
    for (const measurement of measurements) {
      if (measurement.value === null) continue;
      const key = JSON.stringify([finding.node_id, measurementComparisonKey(measurement)]);
      const points = groups.get(key)?.points ?? new Map<string, MetricPoint>();
      const id = JSON.stringify([measurement.candidate_ref, measurement.evidence_ref]);
      points.set(id, { id, value: measurement.value, best: null, finding, measurement });
      // Recency follows the evidence window's append order.
      groups.delete(key);
      groups.set(key, { profile: measurement, points });
    }
  }

  const series: MetricSeries[] = [...groups].reverse().map(([key, { profile, points }]) => {
    let best: number | null = null;
    const observed = [...points.values()].map(point => {
      if (point.finding.status === 'confirmed'
          && (best === null || (profile.higher_is_better ? point.value > best : point.value < best))) {
        best = point.value;
      }
      return { ...point, best };
    });
    return { key, profile, points: observed.slice(-16) };
  });
  return {
    series,
    milestones: [...milestones.values()].reverse()
      .filter(finding => finding.status === 'confirmed' && finding.evidence_refs.length > 0).slice(0, 4),
  };
}
