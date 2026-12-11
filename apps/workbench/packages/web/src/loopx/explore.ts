/**
 * Read-only Explore research & multi-arm experiment comparison client.
 * Reads Core `/api/chat/explore-results?goal_id=...&view=history` through `/api/loopx/*`,
 * verifies schema/goal integrity strictly, and compares only compatible measurements.
 */

import { ActionError } from './actions';
import { loopxApiPath } from './host-url';
import {
  groupUnlinkedHistoryQuestions,
  parseExploreHistoryPage as parseCoreExploreHistoryPage,
  projectExploreHistory,
  type ExploreHistoryNode,
} from '../../../../../../loopx/control_plane/presentation/explore_history.ts';
export {
  groupUnlinkedHistoryQuestions,
  projectExploreHistory,
  type ExploreHistoryNode,
};
export {
  buildExploreTimeline,
  exploreTimelinePhaseAt,
  exploreTimelineTickOffsets,
  groupExploreTimelineDecisions,
  groupExploreTimelinePoints,
  MIN_THIRDS_SPAN_MS,
  parseExploreFindingSections,
  type ExploreDecision,
  type ExploreFindingSections,
  type ExploreTimeline,
  type TimelineBin,
  type TimelineFinding,
  type TimelineNode,
  type TimelinePhase,
  type TimelineRoute,
} from '../../../../../../loopx/control_plane/presentation/explore_timeline.ts';
export {
  collectResearchStatuses,
  exportResearchRecords,
  researchRecordSnapshot,
  searchResearchRecords,
  validResearchDate,
  validResearchDateRange,
  type ResearchDateRange,
  type ResearchRecordDisplay,
  type ResearchRecordExport,
  type ResearchRecordSnapshot,
} from '../../../../../../loopx/control_plane/presentation/explore_record_query.ts';

/** Build a filesystem-safe portable JSON snapshot filename for a Goal's research records. */
export function researchSnapshotFilename(goalId: string, exportedAt: string): string {
  const safeGoal = goalId.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '') || 'goal';
  const day = /^\d{4}-\d{2}-\d{2}/.test(exportedAt) ? exportedAt.slice(0, 10) : 'snapshot';
  return `loopx-research-${safeGoal}-${day}.json`;
}

export const EXPLORE_EVENT_SCHEMA_VERSION = 'loopx_explore_result_event_v0' as const;

export interface RawExploreMeasurement {
  metric: string;
  value: number | null;
  unit: string;
  higher_is_better: boolean;
  comparison_scope: string;
  input_revision: string;
  evaluation_ref: string;
  candidate_ref: string;
  evidence_ref: string;
}

export interface ExploreHistoryEvent {
  schema_version: string;
  event_id: string;
  goal_id: string;
  event_kind: string;
  result_id: string;
  recorded_at: string;
  title: string;
  summary: string;
  status: string;
  node_kind: string;
  blocked_reason: string;
  parent_id: string;
  node_id: string;
  from_node: string;
  to_node: string;
  edge_type: string;
  agent_id: string;
  run_id: string;
  evidence_refs: string[];
  supersedes: string;
  confidence: number | null;
  execution_observation?: unknown;
  measurements?: RawExploreMeasurement[];
  yardstick_measurements?: RawExploreMeasurement[];
  work_yardstick?: unknown;
}

export interface ExploreHistoryPage {
  goalId: string;
  items: ExploreHistoryEvent[];
  total: number;
  nextCursor: string | null;
}

export interface ExploreComparisonArm {
  armId: string;
  candidateRef: string;
  value: number | null;
  unit: string;
  deltaFromBest: number | null;
  isLeader: boolean;
  isTiedLeader: boolean;
  superseded: boolean;
  evidenceRef: string;
  recordedAt: string;
  findingId: string;
  findingTitle: string;
  status: string;
  blockedReason: string;
  agentId: string;
  comparisonScope: string;
  inputRevision: string;
  evaluationRef: string;
}

export interface ExploreComparisonGroup {
  key: string;
  metric: string;
  unit: string;
  higherIsBetter: boolean;
  comparisonScope: string;
  inputRevision: string;
  evaluationRef: string;
  bestValue: number | null;
  hasTie: boolean;
  leaderCount: number;
  measuredCount: number;
  unmeasuredCount: number;
  /** Historical best strictly compares recorded compatible arms; it never asserts acceptance. */
  historicalBestNotAccepted: true;
  arms: ExploreComparisonArm[];
}

export interface ExploreFindingRevision {
  eventId: string;
  resultId: string;
  title: string;
  summary: string;
  status: string;
  blockedReason: string;
  agentId: string;
  runId: string;
  recordedAt: string;
  confidence: number | null;
  evidenceRefs: string[];
  supersedes: string;
  superseded: boolean;
}

export interface ExploreFindingEntry extends ExploreFindingRevision {
  revisions: ExploreFindingRevision[];
}

export interface ExploreNodeRevision {
  eventId: string;
  nodeId: string;
  resultId: string;
  title: string;
  summary: string;
  status: string;
  nodeKind: string;
  blockedReason: string;
  parentId: string;
  agentId: string;
  recordedAt: string;
  evidenceRefs: string[];
  supersedes: string;
  superseded: boolean;
}

export interface ExploreNodeEntry extends ExploreNodeRevision {
  revisions: ExploreNodeRevision[];
}

export interface ExploreEdgeEntry {
  eventId: string;
  fromNode: string;
  toNode: string;
  edgeType: string;
  recordedAt: string;
}

export interface ExploreComparisonProjection {
  goalId: string;
  totalEvents: number;
  loadedEvents: number;
  complete: boolean;
  historicalBestNotAccepted: true;
  comparisonGroups: ExploreComparisonGroup[];
  findings: ExploreFindingEntry[];
  nodes: ExploreNodeEntry[];
  edges: ExploreEdgeEntry[];
  candidateRefs: string[];
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const stableSerialize = (value: unknown): string => {
  if (Array.isArray(value)) {
    return `[${value.map(item => stableSerialize(item === undefined ? null : item)).join(',')}]`;
  }
  if (isRecord(value)) {
    const keys = Object.keys(value)
      .filter(key => value[key] !== undefined)
      .sort();
    return `{${keys.map(key => `${JSON.stringify(key)}:${stableSerialize(value[key])}`).join(',')}}`;
  }
  return JSON.stringify(value);
};

function mapCoreExploreError(cause: unknown, rawPage?: unknown, expectedGoalId?: string): ActionError {
  if (cause instanceof ActionError) return cause;
  const message = cause instanceof Error ? cause.message : String(cause);
  if (isRecord(rawPage)) {
    if (rawPage.ok !== true) {
      return new ActionError(502, 'bad_explore_page', 'Explore results payload did not confirm ok: true');
    }
    if (expectedGoalId !== undefined && rawPage.goal_id !== expectedGoalId) {
      return new ActionError(502, 'goal_mismatch', `Explore response goal_id "${String(rawPage.goal_id ?? '')}" does not match "${expectedGoalId}"`);
    }
    if (!Array.isArray(rawPage.items) || typeof rawPage.total !== 'number' || !Number.isSafeInteger(rawPage.total) || rawPage.total < 0
        || (rawPage.next_cursor !== null && typeof rawPage.next_cursor !== 'string')) {
      return new ActionError(502, 'bad_explore_page', message);
    }
  }
  if (message.includes('identity mismatch') && isRecord(rawPage) && Array.isArray(rawPage.items)) {
    for (const item of rawPage.items) {
      if (isRecord(item)) {
        if (item.schema_version !== EXPLORE_EVENT_SCHEMA_VERSION) {
          return new ActionError(502, 'bad_explore_schema', `Unsupported Explore event schema: ${String(item.schema_version ?? 'missing')}`);
        }
        if (expectedGoalId !== undefined && item.goal_id !== expectedGoalId) {
          return new ActionError(502, 'goal_mismatch', `Explore event goal_id "${String(item.goal_id ?? '')}" does not match "${expectedGoalId}"`);
        }
      }
    }
  }
  return new ActionError(502, 'bad_explore_event', message);
}

/** Validate and normalize a raw Explore history event using Core's canonical parser. */
export function parseExploreHistoryEvent(raw: unknown, expectedGoalId: string): ExploreHistoryEvent {
  return parseExploreHistoryPage(
    { ok: true, goal_id: expectedGoalId, items: [raw], total: 1, next_cursor: null },
    expectedGoalId,
  ).items[0]!;
}

/** Validate a paginated response from `/api/loopx/api/chat/explore-results?goal_id=...&view=history`. */
export function parseExploreHistoryPage(raw: unknown, expectedGoalId: string): ExploreHistoryPage {
  try {
    const page = parseCoreExploreHistoryPage(raw, expectedGoalId);
    return {
      goalId: page.goal_id,
      items: page.items as ExploreHistoryEvent[],
      total: page.total,
      nextCursor: page.next_cursor,
    };
  } catch (cause) {
    throw mapCoreExploreError(cause, raw, expectedGoalId);
  }
}

/** Read one page of Explore history for a Goal (read-only GET). */
export async function fetchExploreHistoryPage(
  token: string | undefined,
  goalId: string,
  cursor?: string | null,
  signal?: AbortSignal,
): Promise<ExploreHistoryPage> {
  const query = new URLSearchParams({ goal_id: goalId, view: 'history' });
  if (cursor) query.set('cursor', cursor);
  const res = await fetch(loopxApiPath(`/api/loopx/api/chat/explore-results?${query.toString()}`), {
    method: 'GET',
    signal,
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
  });
  const body = await res.json().catch(() => null);
  const record = isRecord(body) ? body : {};
  if (!res.ok) {
    throw new ActionError(
      res.status,
      typeof record.error_code === 'string' ? record.error_code : `http_${res.status}`,
      typeof record.error === 'string' ? record.error : `HTTP ${res.status}`,
    );
  }
  return parseExploreHistoryPage(record, goalId);
}

/** Deduplicate Explore events by `event_id`, rejecting invalid schemas/bindings or conflicting replay payloads. */
export function mergeExploreHistoryEvents(
  existing: readonly ExploreHistoryEvent[],
  incoming: readonly ExploreHistoryEvent[],
  expectedGoalId?: string,
): ExploreHistoryEvent[] {
  const merged = new Map<string, ExploreHistoryEvent>();
  for (const rawEvent of [...existing, ...incoming]) {
    const targetGoal = expectedGoalId ?? (isRecord(rawEvent) && typeof rawEvent.goal_id === 'string' ? rawEvent.goal_id : '');
    const event = parseExploreHistoryEvent(rawEvent, targetGoal);
    const previous = merged.get(event.event_id);
    if (previous && stableSerialize(previous) !== stableSerialize(event)) {
      throw new ActionError(409, 'conflicting_replay', `Conflicting replay for Explore event "${event.event_id}"`);
    }
    if (!previous) merged.set(event.event_id, event);
  }
  return Array.from(merged.values());
}

/**
 * Exact compatibility tuple for comparing multi-arm measurements:
 * metric + unit + direction + comparison_scope + input_revision + evaluation_ref.
 * Measurements differing on any tuple element remain in separate groups.
 */
export function measurementComparisonKey(measurement: RawExploreMeasurement): string {
  return JSON.stringify([
    measurement.metric,
    measurement.unit,
    measurement.higher_is_better,
    measurement.comparison_scope,
    measurement.input_revision,
    measurement.evaluation_ref,
  ]);
}

function hasContradictoryExecutionObservation(
  event: ExploreHistoryEvent,
  measurements: readonly RawExploreMeasurement[],
): boolean {
  const obs = event.execution_observation;
  if (!isRecord(obs)) return false;
  const inputRev = typeof obs.input_revision === 'string' ? obs.input_revision.trim() : '';
  if (inputRev && measurements.some(item => item.input_revision !== inputRev)) {
    return true;
  }
  const resultRef = typeof obs.result_ref === 'string' ? obs.result_ref.trim() : '';
  if (resultRef && measurements.some(item => item.evidence_ref !== resultRef)) {
    return true;
  }
  return false;
}

function resolveSupersessionMap<T extends { eventId: string; resultId: string; supersedes: string }>(
  records: readonly T[],
): { supersededBy: Map<T, T>; supersededEventIds: Set<string> } {
  const byEventId = new Map<string, T>();
  const lastByResultId = new Map<string, T>();
  const firstByResultId = new Map<string, T>();
  const supersededBy = new Map<T, T>();
  for (const record of records) {
    byEventId.set(record.eventId, record);
    if (record.resultId) {
      const prevSameResult = lastByResultId.get(record.resultId);
      if (prevSameResult && prevSameResult !== record) {
        supersededBy.set(prevSameResult, record);
      } else if (!firstByResultId.has(record.resultId)) {
        firstByResultId.set(record.resultId, record);
      }
      lastByResultId.set(record.resultId, record);
    }
  }
  for (const record of records) {
    if (!record.supersedes) continue;
    const prev = byEventId.get(record.supersedes) ?? firstByResultId.get(record.supersedes);
    if (prev && prev !== record) {
      supersededBy.set(prev, record);
    }
  }
  const supersededEventIds = new Set<string>();
  for (const prev of supersededBy.keys()) {
    supersededEventIds.add(prev.eventId);
  }
  return { supersededBy, supersededEventIds };
}

function collectEventMeasurements(event: ExploreHistoryEvent): RawExploreMeasurement[] {
  const seen = new Set<string>();
  const out: RawExploreMeasurement[] = [];
  for (const list of [event.measurements ?? [], event.yardstick_measurements ?? []]) {
    for (const item of list) {
      const fingerprint = JSON.stringify([
        measurementComparisonKey(item),
        item.candidate_ref,
        item.evidence_ref,
        item.value,
      ]);
      if (seen.has(fingerprint)) continue;
      seen.add(fingerprint);
      out.push(item);
    }
  }
  return out;
}

function buildChain<T extends { eventId: string; resultId: string; supersedes: string; superseded: boolean }>(
  records: T[],
  visibleEventIds?: ReadonlySet<string>,
): (T & { revisions: T[] })[] {
  const { supersededBy, supersededEventIds } = resolveSupersessionMap(records);
  const latestRoots: T[] = [];
  const childrenByLatest = new Map<T, T[]>();
  const latestVisibleOf = (item: T): T => {
    let curr = item;
    let latestVisible = item;
    const visited = new Set<T>([curr]);
    while (supersededBy.has(curr)) {
      const next = supersededBy.get(curr)!;
      if (visited.has(next)) break;
      visited.add(next);
      curr = next;
      if (!visibleEventIds || visibleEventIds.has(curr.eventId)) {
        latestVisible = curr;
      }
    }
    return latestVisible;
  };
  for (const record of records) {
    if (visibleEventIds && !visibleEventIds.has(record.eventId)) continue;
    const head = latestVisibleOf(record);
    const isSuperseded = supersededEventIds.has(record.eventId);
    if (head === record) {
      latestRoots.push(record);
    } else {
      childrenByLatest.set(head, [...(childrenByLatest.get(head) ?? []), { ...record, superseded: isSuperseded }]);
    }
  }
  return latestRoots.map(head => {
    const headSuperseded = supersededEventIds.has(head.eventId);
    return {
      ...head,
      superseded: headSuperseded,
      revisions: [...(childrenByLatest.get(head) ?? []), { ...head, superseded: headSuperseded }],
    };
  });
}

/**
 * Project deduplicated Explore history events into:
 * - strictly compatible multi-arm comparison groups (never mixing scopes/inputs/evaluations/units/directions)
 * - findings & node progression preserving superseded revisions and negative/blocked arms visibly
 *
 * When `visibleEventIds` is provided, supersession and current-version leadership are derived from
 * the full loaded `events` first, and only matching events are projected into visible groups/records.
 */
export function projectExploreComparison(
  events: readonly ExploreHistoryEvent[],
  goalId: string,
  totalEvents?: number,
  visibleEventIds?: ReadonlySet<string>,
): ExploreComparisonProjection {
  const uniqueEvents = mergeExploreHistoryEvents([], events, goalId);
  const candidateRefSet = new Set<string>();

  const rawFindings: ExploreFindingRevision[] = [];
  const rawNodes: ExploreNodeRevision[] = [];
  const edges: ExploreEdgeEntry[] = [];

  const findingSuperseded = resolveSupersessionMap(
    uniqueEvents
      .filter(e => e.event_kind === 'finding')
      .map(e => ({ eventId: e.event_id, resultId: e.result_id, supersedes: e.supersedes })),
  ).supersededEventIds;
  const nodeSuperseded = resolveSupersessionMap(
    uniqueEvents
      .filter(e => e.event_kind === 'node')
      .map(e => ({ eventId: e.event_id, resultId: e.result_id, supersedes: e.supersedes })),
  ).supersededEventIds;

  type PendingArm = Omit<ExploreComparisonArm, 'deltaFromBest' | 'isLeader' | 'isTiedLeader'> & {
    eventId: string;
  };
  type PendingGroup = {
    meta: {
      key: string;
      metric: string;
      unit: string;
      higherIsBetter: boolean;
      comparisonScope: string;
      inputRevision: string;
      evaluationRef: string;
    };
    arms: PendingArm[];
  };
  const groups = new Map<string, PendingGroup>();

  for (const event of uniqueEvents) {
    const isSuperseded = findingSuperseded.has(event.event_id) || nodeSuperseded.has(event.event_id);

    if (event.event_kind === 'finding') {
      rawFindings.push({
        eventId: event.event_id,
        resultId: event.result_id,
        title: event.title || event.result_id || event.event_id,
        summary: event.summary,
        status: event.status,
        blockedReason: event.blocked_reason,
        agentId: event.agent_id,
        runId: event.run_id,
        recordedAt: event.recorded_at,
        confidence: event.confidence,
        evidenceRefs: event.evidence_refs,
        supersedes: event.supersedes,
        superseded: isSuperseded,
      });
    } else if (event.event_kind === 'node') {
      rawNodes.push({
        eventId: event.event_id,
        nodeId: event.node_id || event.result_id || event.event_id,
        resultId: event.result_id,
        title: event.title || event.node_id || event.result_id || event.event_id,
        summary: event.summary,
        status: event.status,
        nodeKind: event.node_kind,
        blockedReason: event.blocked_reason,
        parentId: event.parent_id,
        agentId: event.agent_id,
        recordedAt: event.recorded_at,
        evidenceRefs: event.evidence_refs,
        supersedes: event.supersedes,
        superseded: isSuperseded,
      });
    } else if (event.event_kind === 'edge') {
      if (!visibleEventIds || visibleEventIds.has(event.event_id)) {
        edges.push({
          eventId: event.event_id,
          fromNode: event.from_node,
          toNode: event.to_node,
          edgeType: event.edge_type,
          recordedAt: event.recorded_at,
        });
      }
    }

    if (event.event_kind === 'finding' || event.event_kind === 'node') {
      const measurements = collectEventMeasurements(event);
      if (measurements.length === 0 || hasContradictoryExecutionObservation(event, measurements)) {
        continue;
      }
      for (let index = 0; index < measurements.length; index++) {
        const m = measurements[index];
        const key = measurementComparisonKey(m);
        const candidateRef = m.candidate_ref || event.title || event.result_id || event.event_id;
        if (!groups.has(key)) {
          groups.set(key, {
            meta: {
              key,
              metric: m.metric,
              unit: m.unit,
              higherIsBetter: m.higher_is_better,
              comparisonScope: m.comparison_scope,
              inputRevision: m.input_revision,
              evaluationRef: m.evaluation_ref,
            },
            arms: [],
          });
        }
        groups.get(key)!.arms.push({
          eventId: event.event_id,
          armId: `${event.event_id}:${index}`,
          candidateRef,
          value: m.value,
          unit: m.unit,
          superseded: isSuperseded,
          evidenceRef: m.evidence_ref || event.evidence_refs[0] || '',
          recordedAt: event.recorded_at,
          findingId: event.result_id || event.event_id,
          findingTitle: event.title || event.result_id || event.event_id,
          status: event.status,
          blockedReason: event.blocked_reason,
          agentId: event.agent_id,
          comparisonScope: m.comparison_scope,
          inputRevision: m.input_revision,
          evaluationRef: m.evaluation_ref,
        });
      }
    }
  }

  const comparisonGroups: ExploreComparisonGroup[] = Array.from(groups.values())
    .map(({ meta, arms }) => {
      const activeNumericValues = arms
        .filter(a => !a.superseded)
        .map(a => a.value)
        .filter((v): v is number => v !== null && Number.isFinite(v));
      const bestValue = activeNumericValues.length > 0
        ? (meta.higherIsBetter ? Math.max(...activeNumericValues) : Math.min(...activeNumericValues))
        : null;

      const scoredArms = arms.map(arm => {
        const hasNumeric = arm.value !== null && Number.isFinite(arm.value) && bestValue !== null;
        const isLeader = !arm.superseded && hasNumeric && arm.value === bestValue;
        const deltaFromBest = hasNumeric && bestValue !== null
          ? (meta.higherIsBetter ? arm.value! - bestValue : bestValue - arm.value!)
          : null;
        return {
          ...arm,
          deltaFromBest,
          isLeader,
          isTiedLeader: false,
        };
      });

      const leaderCount = new Set(scoredArms.filter(arm => arm.isLeader).map(arm => arm.candidateRef)).size;
      const hasTie = leaderCount > 1;
      const visibleArms: ExploreComparisonArm[] = scoredArms
        .filter(arm => !visibleEventIds || visibleEventIds.has(arm.eventId))
        .map(({ eventId: _eventId, ...arm }) => ({
          ...arm,
          isTiedLeader: arm.isLeader && hasTie,
        }))
        .sort((a, b) => {
          if (a.superseded !== b.superseded) return a.superseded ? 1 : -1;
          if (a.value !== null && b.value !== null) {
            return meta.higherIsBetter ? b.value - a.value : a.value - b.value;
          }
          if (a.value !== null) return -1;
          if (b.value !== null) return 1;
          return 0;
        });

      for (const arm of visibleArms) {
        candidateRefSet.add(arm.candidateRef);
      }

      return {
        ...meta,
        bestValue,
        hasTie,
        leaderCount,
        measuredCount: activeNumericValues.length,
        unmeasuredCount: arms.filter(arm => !arm.superseded && (arm.value === null || !Number.isFinite(arm.value))).length,
        historicalBestNotAccepted: true as const,
        arms: visibleArms,
      };
    })
    .filter(group => group.arms.length > 0);

  const resolvedTotal = totalEvents ?? uniqueEvents.length;
  return {
    goalId,
    totalEvents: resolvedTotal,
    loadedEvents: uniqueEvents.length,
    complete: uniqueEvents.length >= resolvedTotal,
    historicalBestNotAccepted: true,
    comparisonGroups,
    findings: buildChain(rawFindings, visibleEventIds),
    nodes: buildChain(rawNodes, visibleEventIds),
    edges,
    candidateRefs: Array.from(candidateRefSet).sort((a, b) => a.localeCompare(b)),
  };
}
