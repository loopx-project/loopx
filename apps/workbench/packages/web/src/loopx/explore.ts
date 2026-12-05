/**
 * Read-only Explore research & multi-arm experiment comparison client.
 * Reads Core `/api/chat/explore-results?goal_id=...&view=history` through `/api/loopx/*`,
 * verifies schema/goal integrity strictly, and compares only compatible measurements.
 */

import { ActionError } from './actions';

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

const asText = (value: unknown): string => (typeof value === 'string' ? value : '');

const asStringArray = (value: unknown, field: string): string[] => {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) throw new ActionError(502, 'bad_explore_event', `Explore event field "${field}" must be a list`);
  return value.map(item => {
    if (typeof item !== 'string') throw new ActionError(502, 'bad_explore_event', `Explore event field "${field}" must contain strings`);
    return item;
  });
};

const hasControlChars = (text: string): boolean => {
  for (let i = 0; i < text.length; i++) {
    if (text.charCodeAt(i) < 0x20) return true;
  }
  return false;
};

const EXPLORE_EXECUTION_OBSERVATION_SCHEMA = 'explore_execution_observation_v0' as const;
const BARE_SHA256_RE = /^[0-9a-f]{64}$/;
const METHOD_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]*$/;
const HOST_ID_RE = /^[a-z0-9][a-z0-9_.-]{0,63}$/;
const CRITERION_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$/;
const EXECUTION_OBS_REQUIRED_KEYS = [
  'schema_version',
  'candidate_sha256',
  'input_revision',
  'planned_method_id',
  'executed_method_id',
  'change_reason',
  'elapsed_seconds',
  'limit_seconds',
  'search_iterations',
  'stop_reason',
  'evidence_refs',
] as const;
const EXECUTION_OBS_ALLOWED_KEYS = new Set<string>([
  ...EXECUTION_OBS_REQUIRED_KEYS,
  'exit_code',
  'result_ref',
  'result_candidate_sha256',
  'verification_evidence',
]);
const VERIFICATION_EVIDENCE_ALLOWED_KEYS = new Set(['baseline', 'environment', 'source', 'host', 'proofs', 'costs']);
const PROOF_KEYS = new Set(['external_verifier', 'warm_session_cache', 'white_box_hooks', 'receipt_compaction']);
const COST_KEYS = new Set(['warm_cache_tokens', 'cold_cache_tokens', 'verifier_seconds', 'human_confirmations', 'tool_interceptions']);

const requireSingleLineValue = (raw: unknown, field: string, maxLen: number): string => {
  if (typeof raw !== 'string' || !raw.trim() || raw.length > maxLen || hasControlChars(raw)) {
    throw new ActionError(502, 'bad_explore_event', `Explore "${field}" requires bounded single-line text`);
  }
  return raw.trim();
};

const requireSingleLineText = (entry: Record<string, unknown>, key: string, maxLen: number): string => {
  const raw = entry[key];
  if (typeof raw !== 'string' || !raw.trim() || raw.length > maxLen || hasControlChars(raw)) {
    throw new ActionError(502, 'bad_explore_event', `Explore measurement "${key}" requires bounded non-empty text`);
  }
  return raw.trim();
};

const isExploreEvidenceRef = (value: string): boolean => /^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$/.test(value);

const requireOpaqueRef = (entry: Record<string, unknown>, key: string): string => {
  const value = requireSingleLineText(entry, key, 128);
  if (!isExploreEvidenceRef(value) || value.toLowerCase().startsWith('file:') || value.split('/').includes('..')) {
    throw new ActionError(502, 'bad_explore_event', `Explore measurement "${key}" requires an opaque reference`);
  }
  return value;
};

const requireNonNegativeNumberOrNull = (
  raw: unknown,
  field: string,
  integer = false,
  positive = false,
): number | null => {
  if (raw === null) return null;
  if (
    typeof raw !== 'number' ||
    !Number.isFinite(raw) ||
    raw < 0 ||
    (positive && raw === 0) ||
    (integer && !Number.isSafeInteger(raw))
  ) {
    throw new ActionError(502, 'bad_explore_event', `Explore "${field}" requires a nonnegative measurement or explicit null`);
  }
  return raw;
};

const normalizeEvidencePair = (raw: unknown, allowedRefs: ReadonlySet<string>): { ref: string; sha256: string } => {
  if (!isRecord(raw)) {
    throw new ActionError(502, 'bad_explore_event', 'Verification evidence reference must be an object');
  }
  if (
    Object.keys(raw).length !== 2 ||
    typeof raw.ref !== 'string' ||
    !allowedRefs.has(raw.ref) ||
    typeof raw.sha256 !== 'string' ||
    !BARE_SHA256_RE.test(raw.sha256)
  ) {
    throw new ActionError(502, 'bad_explore_event', 'Verification evidence requires a captured reference and its exact SHA-256');
  }
  return { ref: raw.ref, sha256: raw.sha256 };
};

const normalizeVerificationEvidence = (raw: unknown, evidenceRefs: readonly string[]): Record<string, unknown> => {
  if (!isRecord(raw)) {
    throw new ActionError(502, 'bad_explore_event', 'Candidate verification evidence must be an object');
  }
  for (const key of Object.keys(raw)) {
    if (!VERIFICATION_EVIDENCE_ALLOWED_KEYS.has(key)) {
      throw new ActionError(502, 'bad_explore_event', `Unsupported candidate verification evidence field "${key}"`);
    }
  }
  const allowedRefs = new Set(evidenceRefs);
  const result: Record<string, unknown> = {};
  for (const key of ['baseline', 'environment', 'source'] as const) {
    if (Object.hasOwn(raw, key)) result[key] = normalizeEvidencePair(raw[key], allowedRefs);
  }
  if (Object.hasOwn(raw, 'host')) {
    if (typeof raw.host !== 'string' || !isExploreEvidenceRef(raw.host) || !HOST_ID_RE.test(raw.host)) {
      throw new ActionError(502, 'bad_explore_event', 'Verification host requires an opaque identifier');
    }
    result.host = raw.host;
  }
  if (Object.hasOwn(raw, 'proofs')) {
    if (!isRecord(raw.proofs)) {
      throw new ActionError(502, 'bad_explore_event', 'Verification proofs must be an object');
    }
    const proofs: Record<string, unknown> = {};
    for (const key of Object.keys(raw.proofs).sort()) {
      if (!PROOF_KEYS.has(key)) {
        throw new ActionError(502, 'bad_explore_event', `Unsupported verification proof "${key}"`);
      }
      const rawProof = raw.proofs[key];
      if (!isRecord(rawProof)) {
        throw new ActionError(502, 'bad_explore_event', 'Verification proof must be an object');
      }
      const { criterion_id: criterionId, ...pair } = rawProof;
      if (typeof criterionId !== 'string' || !CRITERION_ID_RE.test(criterionId)) {
        throw new ActionError(502, 'bad_explore_event', 'Verification proof requires its owning acceptance criterion');
      }
      const normalizedPair = normalizeEvidencePair(pair, allowedRefs);
      proofs[key] = { ref: normalizedPair.ref, sha256: normalizedPair.sha256, criterion_id: criterionId };
    }
    result.proofs = proofs;
  }
  if (Object.hasOwn(raw, 'costs')) {
    if (!isRecord(raw.costs)) {
      throw new ActionError(502, 'bad_explore_event', 'Verification costs must be an object');
    }
    const costs: Record<string, unknown> = {};
    for (const key of Object.keys(raw.costs).sort()) {
      if (!COST_KEYS.has(key)) {
        throw new ActionError(502, 'bad_explore_event', `Unsupported verification cost "${key}"`);
      }
      const cost = raw.costs[key];
      if (
        !isRecord(cost) ||
        Object.keys(cost).length !== 2 ||
        typeof cost.value !== 'number' ||
        !Number.isFinite(cost.value) ||
        cost.value < 0 ||
        (key !== 'verifier_seconds' && !Number.isSafeInteger(cost.value)) ||
        typeof cost.evidence_ref !== 'string' ||
        !allowedRefs.has(cost.evidence_ref)
      ) {
        throw new ActionError(502, 'bad_explore_event', 'Verification cost requires a nonnegative measurement and a captured reference');
      }
      costs[key] = { value: cost.value, evidence_ref: cost.evidence_ref };
    }
    result.costs = costs;
  }
  return result;
};

/** Validate and canonically normalize execution_observation matching Core explore_execution_observation_v0. */
const normalizeExecutionObservation = (raw: unknown): Record<string, unknown> => {
  if (!isRecord(raw)) {
    throw new ActionError(502, 'bad_explore_event', 'Explore execution observation must be an object');
  }
  if (
    raw.schema_version !== EXPLORE_EXECUTION_OBSERVATION_SCHEMA ||
    EXECUTION_OBS_REQUIRED_KEYS.some(key => !Object.hasOwn(raw, key)) ||
    Object.keys(raw).some(key => !EXECUTION_OBS_ALLOWED_KEYS.has(key))
  ) {
    throw new ActionError(502, 'bad_explore_event', 'Explore execution observation fields are missing or unsupported');
  }
  if (typeof raw.candidate_sha256 !== 'string' || !BARE_SHA256_RE.test(raw.candidate_sha256)) {
    throw new ActionError(502, 'bad_explore_event', 'Explore execution candidate requires its exact SHA-256');
  }
  const planned = requireSingleLineValue(raw.planned_method_id, 'planned_method_id', 128);
  const executed = requireSingleLineValue(raw.executed_method_id, 'executed_method_id', 128);
  if (!METHOD_ID_RE.test(planned) || !METHOD_ID_RE.test(executed)) {
    throw new ActionError(502, 'bad_explore_event', 'Explore execution method id requires an opaque identifier');
  }
  const changeReason = raw.change_reason === null ? null : requireSingleLineValue(raw.change_reason, 'change_reason', 240);
  if (planned !== executed && changeReason === null) {
    throw new ActionError(502, 'bad_explore_event', 'Explore execution requires change_reason when executed method differs');
  }
  if (!Array.isArray(raw.evidence_refs) || raw.evidence_refs.length === 0 || raw.evidence_refs.length > 8) {
    throw new ActionError(502, 'bad_explore_event', 'Explore execution observation requires one to eight evidence references');
  }
  const evidenceRefs = Array.from(
    new Set(
      raw.evidence_refs.map(ref => {
        const text = requireSingleLineValue(ref, 'execution evidence_ref', 128);
        if (!isExploreEvidenceRef(text)) {
          throw new ActionError(502, 'bad_explore_event', 'Explore execution evidence_ref requires an opaque identifier');
        }
        return text;
      }),
    ),
  ).sort();

  const normalized: Record<string, unknown> = {
    schema_version: EXPLORE_EXECUTION_OBSERVATION_SCHEMA,
    candidate_sha256: raw.candidate_sha256,
    input_revision: requireSingleLineValue(raw.input_revision, 'input_revision', 160),
    planned_method_id: planned,
    executed_method_id: executed,
    change_reason: changeReason,
    elapsed_seconds: requireNonNegativeNumberOrNull(raw.elapsed_seconds, 'elapsed_seconds'),
    limit_seconds: requireNonNegativeNumberOrNull(raw.limit_seconds, 'limit_seconds', false, true),
    search_iterations: requireNonNegativeNumberOrNull(raw.search_iterations, 'search_iterations', true),
    stop_reason: raw.stop_reason === null ? null : requireSingleLineValue(raw.stop_reason, 'stop_reason', 160),
    evidence_refs: evidenceRefs,
  };
  if (Object.hasOwn(raw, 'exit_code')) {
    if (raw.exit_code !== null && (typeof raw.exit_code !== 'number' || !Number.isSafeInteger(raw.exit_code))) {
      throw new ActionError(502, 'bad_explore_event', 'Explore exit_code requires an integer process status or null');
    }
    normalized.exit_code = raw.exit_code;
  }
  if (Object.hasOwn(raw, 'result_ref') || Object.hasOwn(raw, 'result_candidate_sha256')) {
    const resultRef = requireSingleLineValue(raw.result_ref, 'result_ref', 128);
    if (!isExploreEvidenceRef(resultRef)) {
      throw new ActionError(502, 'bad_explore_event', 'Explore result_ref requires an opaque identifier');
    }
    if (typeof raw.result_candidate_sha256 !== 'string' || !BARE_SHA256_RE.test(raw.result_candidate_sha256)) {
      throw new ActionError(502, 'bad_explore_event', 'Explore execution result_candidate_sha256 requires an exact SHA-256');
    }
    if (raw.result_candidate_sha256 !== normalized.candidate_sha256 || !evidenceRefs.includes(resultRef)) {
      throw new ActionError(
        502,
        'bad_explore_event',
        'Explore result evidence must name this executed candidate and an included evidence reference',
      );
    }
    normalized.result_ref = resultRef;
    normalized.result_candidate_sha256 = raw.result_candidate_sha256;
  }
  if (Object.hasOwn(raw, 'verification_evidence')) {
    normalized.verification_evidence = normalizeVerificationEvidence(raw.verification_evidence, evidenceRefs);
  }
  return normalized;
};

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

const MEASUREMENT_FIELDS = new Set([
  'metric',
  'value',
  'unit',
  'higher_is_better',
  'comparison_scope',
  'input_revision',
  'evaluation_ref',
  'candidate_ref',
  'evidence_ref',
]);

const parseMeasurementList = (value: unknown, field: string): RawExploreMeasurement[] | undefined => {
  if (value === undefined || value === null) return undefined;
  if (!Array.isArray(value)) throw new ActionError(502, 'bad_explore_event', `Explore measurement list "${field}" must be an array`);
  if (value.length === 0 || value.length > 8) {
    throw new ActionError(502, 'bad_explore_event', `Explore measurement list "${field}" requires one to eight entries`);
  }
  const seen = new Set<string>();
  return value.map((entry, index) => {
    if (!isRecord(entry)) {
      throw new ActionError(502, 'bad_explore_event', `Explore measurement "${field}[${index}]" must be an object`);
    }
    if (Object.keys(entry).some(key => !MEASUREMENT_FIELDS.has(key))) {
      throw new ActionError(502, 'bad_explore_event', `Explore measurement "${field}[${index}]" contains unsupported fields`);
    }
    const metric = requireSingleLineText(entry, 'metric', 80);
    const rawValue = Object.hasOwn(entry, 'value') ? entry.value : undefined;
    if (rawValue !== null && (typeof rawValue !== 'number' || !Number.isFinite(rawValue))) {
      throw new ActionError(502, 'bad_explore_event', `Explore measurement "${metric}" has invalid value`);
    }
    if (typeof entry.higher_is_better !== 'boolean') {
      throw new ActionError(502, 'bad_explore_event', `Explore measurement "${metric}" is missing higher_is_better boolean`);
    }
    const parsed: RawExploreMeasurement = {
      metric,
      value: rawValue,
      unit: requireSingleLineText(entry, 'unit', 40),
      higher_is_better: entry.higher_is_better,
      comparison_scope: requireOpaqueRef(entry, 'comparison_scope'),
      input_revision: requireSingleLineText(entry, 'input_revision', 160),
      evaluation_ref: requireOpaqueRef(entry, 'evaluation_ref'),
      candidate_ref: requireOpaqueRef(entry, 'candidate_ref'),
      evidence_ref: requireOpaqueRef(entry, 'evidence_ref'),
    };
    // Enforce Core normalizeExploreMeasurements per-finding uniqueness without suppressing cross-finding observations.
    const batchKey = JSON.stringify([measurementComparisonKey(parsed), parsed.candidate_ref]);
    if (seen.has(batchKey)) {
      throw new ActionError(502, 'bad_explore_event', 'Explore measurement candidate/metric/scope is duplicated');
    }
    seen.add(batchKey);
    return parsed;
  });
};

/** Validate and normalize a raw Explore history event, failing closed on Goal or schema mismatch. */
export function parseExploreHistoryEvent(raw: unknown, expectedGoalId: string): ExploreHistoryEvent {
  if (!isRecord(raw)) throw new ActionError(502, 'bad_explore_event', 'Explore history item must be an object');
  if (raw.schema_version !== EXPLORE_EVENT_SCHEMA_VERSION) {
    throw new ActionError(502, 'bad_explore_schema', `Unsupported Explore event schema: ${String(raw.schema_version ?? 'missing')}`);
  }
  const eventId = asText(raw.event_id).trim();
  const goalId = asText(raw.goal_id);
  const eventKind = asText(raw.event_kind).trim();
  if (!eventId || !eventKind) {
    throw new ActionError(502, 'bad_explore_event', 'Explore event is missing event_id or event_kind');
  }
  if (goalId !== expectedGoalId) {
    throw new ActionError(502, 'goal_mismatch', `Explore event goal_id "${goalId}" does not match "${expectedGoalId}"`);
  }
  const rawConfidence = raw.confidence;
  let confidence: number | null = null;
  if (rawConfidence !== undefined && rawConfidence !== null) {
    if (typeof rawConfidence !== 'number' || !Number.isFinite(rawConfidence) || rawConfidence < 0 || rawConfidence > 1) {
      throw new ActionError(502, 'bad_explore_event', 'Explore event confidence must be within [0, 1] or null');
    }
    confidence = rawConfidence;
  }
  const parsed: ExploreHistoryEvent = {
    schema_version: EXPLORE_EVENT_SCHEMA_VERSION,
    event_id: eventId,
    goal_id: goalId,
    event_kind: eventKind,
    result_id: asText(raw.result_id),
    recorded_at: asText(raw.recorded_at),
    title: asText(raw.title),
    summary: asText(raw.summary),
    status: asText(raw.status),
    node_kind: asText(raw.node_kind),
    blocked_reason: asText(raw.blocked_reason),
    parent_id: asText(raw.parent_id),
    node_id: asText(raw.node_id),
    from_node: asText(raw.from_node),
    to_node: asText(raw.to_node),
    edge_type: asText(raw.edge_type),
    agent_id: asText(raw.agent_id),
    run_id: asText(raw.run_id),
    evidence_refs: asStringArray(raw.evidence_refs, 'evidence_refs'),
    supersedes: asText(raw.supersedes),
    confidence,
  };
  if (raw.execution_observation !== undefined) {
    parsed.execution_observation = normalizeExecutionObservation(raw.execution_observation);
  }
  const measurements = parseMeasurementList(raw.measurements, 'measurements');
  if (measurements !== undefined) parsed.measurements = measurements;
  const yardstickMeasurements = parseMeasurementList(raw.yardstick_measurements, 'yardstick_measurements');
  if (yardstickMeasurements !== undefined) parsed.yardstick_measurements = yardstickMeasurements;
  if (raw.work_yardstick !== undefined) parsed.work_yardstick = raw.work_yardstick;
  return parsed;
}

/** Validate a paginated response from `/api/loopx/api/chat/explore-results?goal_id=...&view=history`. */
export function parseExploreHistoryPage(raw: unknown, expectedGoalId: string): ExploreHistoryPage {
  if (!isRecord(raw) || raw.ok !== true) {
    throw new ActionError(502, 'bad_explore_page', 'Explore results payload did not confirm ok: true');
  }
  if (raw.goal_id !== expectedGoalId) {
    throw new ActionError(502, 'goal_mismatch', `Explore response goal_id "${String(raw.goal_id ?? '')}" does not match "${expectedGoalId}"`);
  }
  const { items, total, next_cursor: nextCursor } = raw;
  if (!Array.isArray(items) || typeof total !== 'number' || !Number.isSafeInteger(total) || total < 0) {
    throw new ActionError(502, 'bad_explore_page', 'Explore history page is missing valid items or total');
  }
  if (nextCursor !== null && typeof nextCursor !== 'string') {
    throw new ActionError(502, 'bad_explore_page', 'Explore history page next_cursor must be a string or null');
  }
  return {
    goalId: expectedGoalId,
    items: items.map(item => parseExploreHistoryEvent(item, expectedGoalId)),
    total,
    nextCursor,
  };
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
  const res = await fetch(`/api/loopx/api/chat/explore-results?${query.toString()}`, {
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

/** Deduplicate Explore events by `event_id`, rejecting conflicting replay payloads. */
export function mergeExploreHistoryEvents(
  existing: readonly ExploreHistoryEvent[],
  incoming: readonly ExploreHistoryEvent[],
  expectedGoalId?: string,
): ExploreHistoryEvent[] {
  const merged = new Map<string, ExploreHistoryEvent>();
  for (const rawEvent of [...existing, ...incoming]) {
    if (expectedGoalId && rawEvent.goal_id !== expectedGoalId) {
      throw new ActionError(502, 'goal_mismatch', `Explore event goal_id "${rawEvent.goal_id}" does not match "${expectedGoalId}"`);
    }
    if (rawEvent.schema_version !== EXPLORE_EVENT_SCHEMA_VERSION) {
      throw new ActionError(502, 'bad_explore_schema', `Unsupported Explore event schema: ${rawEvent.schema_version}`);
    }
    const event = rawEvent.execution_observation !== undefined
      ? { ...rawEvent, execution_observation: normalizeExecutionObservation(rawEvent.execution_observation) }
      : rawEvent;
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
): (T & { revisions: T[] })[] {
  const { supersededBy } = resolveSupersessionMap(records);
  const latestRoots: T[] = [];
  const childrenByLatest = new Map<T, T[]>();
  const headOf = (item: T): T => {
    let curr = item;
    const visited = new Set<T>([curr]);
    while (supersededBy.has(curr)) {
      const next = supersededBy.get(curr)!;
      if (visited.has(next)) break;
      visited.add(next);
      curr = next;
    }
    return curr;
  };
  for (const record of records) {
    const head = headOf(record);
    if (head === record) {
      latestRoots.push(record);
    } else {
      childrenByLatest.set(head, [...(childrenByLatest.get(head) ?? []), { ...record, superseded: true }]);
    }
  }
  return latestRoots.map(head => ({
    ...head,
    superseded: false,
    revisions: [...(childrenByLatest.get(head) ?? []), { ...head, superseded: false }],
  }));
}

/**
 * Project deduplicated Explore history events into:
 * - strictly compatible multi-arm comparison groups (never mixing scopes/inputs/evaluations/units/directions)
 * - findings & node progression preserving superseded revisions and negative/blocked arms visibly
 */
export function projectExploreComparison(
  events: readonly ExploreHistoryEvent[],
  goalId: string,
  totalEvents?: number,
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
    arms: Omit<ExploreComparisonArm, 'deltaFromBest' | 'isLeader' | 'isTiedLeader'>[];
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
      edges.push({
        eventId: event.event_id,
        fromNode: event.from_node,
        toNode: event.to_node,
        edgeType: event.edge_type,
        recordedAt: event.recorded_at,
      });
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
        candidateRefSet.add(candidateRef);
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

  const comparisonGroups: ExploreComparisonGroup[] = Array.from(groups.values()).map(({ meta, arms }) => {
    const activeNumericValues = arms
      .filter(a => !a.superseded)
      .map(a => a.value)
      .filter((v): v is number => v !== null && Number.isFinite(v));
    const bestValue = activeNumericValues.length > 0
      ? (meta.higherIsBetter ? Math.max(...activeNumericValues) : Math.min(...activeNumericValues))
      : null;

    const scoredArms: ExploreComparisonArm[] = arms.map(arm => {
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
    const finalizedArms = scoredArms
      .map(arm => ({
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

    return {
      ...meta,
      bestValue,
      hasTie,
      leaderCount,
      measuredCount: activeNumericValues.length,
      unmeasuredCount: arms.filter(arm => !arm.superseded && (arm.value === null || !Number.isFinite(arm.value))).length,
      historicalBestNotAccepted: true,
      arms: finalizedArms,
    };
  });

  const resolvedTotal = totalEvents ?? uniqueEvents.length;
  return {
    goalId,
    totalEvents: resolvedTotal,
    loadedEvents: uniqueEvents.length,
    complete: uniqueEvents.length >= resolvedTotal,
    historicalBestNotAccepted: true,
    comparisonGroups,
    findings: buildChain(rawFindings),
    nodes: buildChain(rawNodes),
    edges,
    candidateRefs: Array.from(candidateRefSet).sort((a, b) => a.localeCompare(b)),
  };
}
