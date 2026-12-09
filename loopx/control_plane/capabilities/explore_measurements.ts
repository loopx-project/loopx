/** Explore result measurements. Producers own scores; this owner compares only
 * explicitly matching scopes. No ranking of tasks, acceptance or launch authority.
 */
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {jsonObject, requireJsonObject, type JsonObject} from "../runtime_decode.ts";
import {isExploreEvidenceRef} from "./explore_evidence_ref.ts";
import {normalizeExploreExecutionObservation} from "./explore_execution_observation.ts";
import {
  matchesExactScopeTuple,
  requireBoundedSingleLine,
  requireExactFields,
  requireOpaqueMethodologyRef,
} from "./stage_methodology_operator.ts";

export const EXPLORE_METRIC_PROFILE_KEYS = [
  "metric",
  "unit",
  "higher_is_better",
  "comparison_scope",
  "input_revision",
  "evaluation_ref",
] as const;

export interface ExploreMetricProfile {
  metric: string;
  unit: string;
  higher_is_better: boolean;
  comparison_scope: string;
  input_revision: string;
  evaluation_ref: string;
}

export interface ExploreMeasurement extends ExploreMetricProfile {
  value: number | null;
  candidate_ref: string;
  evidence_ref: string;
}

export function normalizeExploreMetricProfile(
  value: unknown,
  label = "yardstick profile",
): ExploreMetricProfile {
  const row = requireExactFields(value, EXPLORE_METRIC_PROFILE_KEYS, EXPLORE_METRIC_PROFILE_KEYS, label);
  if (typeof row.higher_is_better !== "boolean") {
    throw new EffectRuntimeRequestError(`${label} requires explicit metric direction`);
  }
  return {
    metric: requireBoundedSingleLine(row.metric, `${label} metric`, 80),
    unit: requireBoundedSingleLine(row.unit, `${label} unit`, 40),
    higher_is_better: row.higher_is_better,
    comparison_scope: requireOpaqueMethodologyRef(row.comparison_scope, `${label} comparison_scope`),
    input_revision: requireBoundedSingleLine(row.input_revision, `${label} input_revision`, 160),
    evaluation_ref: requireOpaqueMethodologyRef(row.evaluation_ref, `${label} evaluation_ref`),
  };
}

export function matchesExploreMetricProfile(
  candidate: object,
  profile: ExploreMetricProfile,
): boolean {
  return matchesExactScopeTuple(candidate, profile, EXPLORE_METRIC_PROFILE_KEYS);
}
export interface ExploreMeasurementPoint {
  finding_id: string; candidate_ref: string; evidence_ref: string; value: number;
}
export interface ExploreMeasurementFeedback {
  node_id: string; metric: string; unit: string; higher_is_better: boolean;
  comparison_scope: string; input_revision: string; evaluation_ref: string;
  latest: {finding_id: string; measurement: ExploreMeasurement};
  best: ExploreMeasurementPoint | null; previous_best: ExploreMeasurementPoint | null;
  improvement: number | null; measured_count: number; unknown_count: number;
  /** Requested by the history reader for the loaded records only. */
  candidate_leaders?: {measured_candidates: number; leaders: ExploreMeasurementPoint[]};
  candidate_points?: ExploreMeasurementPoint[];
}

export function normalizeExploreMeasurements(value: unknown, context?: unknown, executionObservation?: unknown): ExploreMeasurement[] {
  if (!Array.isArray(value) || !value.length || value.length > 8) {
    throw new EffectRuntimeRequestError("measurements requires one to eight explicit measurements");
  }
  if (context !== undefined) {
    const shared = requireJsonObject(context, "measurement_context");
    const keys = ["comparison_scope", "input_revision", "evaluation_ref"];
    if (keys.some(key => !Object.hasOwn(shared, key)) || Object.keys(shared).some(key => !keys.includes(key))) {
      throw new EffectRuntimeRequestError("measurement_context requires only comparison_scope, input_revision and evaluation_ref");
    }
    return normalizeExploreMeasurements(value.map(item => {
      const observation = requireJsonObject(item, "measurement");
      if (keys.some(key => Object.hasOwn(observation, key))) {
        throw new EffectRuntimeRequestError("measurement cannot override its explicit comparison context");
      }
      // Authoring only: persist the existing complete measurement, never a
      // mutable context reference or inferred comparison membership.
      return {...shared, ...observation};
    }), undefined, executionObservation);
  }
  const seen = new Set<string>();
  const measurements = value.map(item => {
    const row = requireJsonObject(item, "measurement");
    const fields = ["metric", "value", "unit", "higher_is_better", "comparison_scope",
      "input_revision", "evaluation_ref", "candidate_ref", "evidence_ref"];
    if (fields.some(key => !Object.hasOwn(row, key)) || Object.keys(row).some(key => !fields.includes(key))) {
      throw new EffectRuntimeRequestError("measurement fields are missing or unsupported");
    }
    const text = (key: string, max: number): string => {
      const text = row[key];
      if (typeof text !== "string" || !text.trim() || text.length > max || /[\u0000-\u001f]/.test(text)) {
        throw new EffectRuntimeRequestError(`measurement ${key} requires bounded single-line text`);
      }
      return text.trim();
    };
    const ref = (key: string): string => {
      const result = text(key, 128);
      if (!isExploreEvidenceRef(result) || result.toLowerCase().startsWith("file:") || result.split("/").includes("..")) {
        throw new EffectRuntimeRequestError(`measurement ${key} requires an opaque reference`);
      }
      return result;
    };
    if (typeof row.higher_is_better !== "boolean" || row.value !== null
      && (typeof row.value !== "number" || !Number.isFinite(row.value))) {
      throw new EffectRuntimeRequestError("measurement requires explicit direction and finite value or null; unknown is not zero");
    }
    const result: ExploreMeasurement = {metric: text("metric", 80), unit: text("unit", 40),
      value: row.value as number | null, higher_is_better: row.higher_is_better,
      comparison_scope: ref("comparison_scope"), input_revision: text("input_revision", 160),
      evaluation_ref: ref("evaluation_ref"), candidate_ref: ref("candidate_ref"), evidence_ref: ref("evidence_ref")};
    // A comparison batch can contain distinct candidates under identical
    // conditions. Candidate identity distinguishes observations, not groups.
    const key = JSON.stringify([comparisonKey("", result), result.candidate_ref]);
    if (seen.has(key)) throw new EffectRuntimeRequestError("measurement candidate/metric/scope is duplicated");
    seen.add(key);
    return result;
  });
  const mismatch = executionMeasurementError(measurements, executionObservation);
  if (mismatch !== null) throw new EffectRuntimeRequestError(mismatch);
  return measurements;
}

export function executionMeasurementError(measurements: readonly ExploreMeasurement[], observation: unknown): string | null {
  if (observation == null) return null;
  const execution = normalizeExploreExecutionObservation({observation});
  if (measurements.some(item => item.input_revision !== execution.input_revision))
    return "measurements must retain the executed candidate's input revision";
  if (execution.result_ref !== undefined && measurements.some(item => item.evidence_ref !== execution.result_ref))
    return "measurements must cite the executed candidate's result reference";
  return null;
}

function comparisonKey(node: string, metric: ExploreMetricProfile): string {
  return JSON.stringify([node, metric.metric, metric.unit, metric.higher_is_better,
    metric.comparison_scope, metric.input_revision, metric.evaluation_ref]);
}

/** Shared canonical finding ordering: append order via `recorded_order` when
 * present, or reverse of newest-first projections for direct callers. */
export function orderCanonicalExploreFindings(
  findings: readonly JsonObject[],
  options: {strictRecordedOrder?: boolean} = {},
): JsonObject[] {
  const ordered = [...findings];
  if (ordered.some(finding => finding.recorded_order !== undefined)) {
    if (options.strictRecordedOrder) {
      if (
        ordered.some(finding => !Number.isSafeInteger(finding.recorded_order) || Number(finding.recorded_order) < 0)
        || new Set(ordered.map(finding => finding.recorded_order)).size !== ordered.length
      ) {
        throw new EffectRuntimeRequestError("measurement source order must be complete and unambiguous");
      }
    }
    ordered.sort((a, b) => Number(a.recorded_order ?? 0) - Number(b.recorded_order ?? 0));
  } else {
    ordered.reverse();
  }
  return ordered;
}

/** Extracts confirmed, execution-consistent measurements and optional method id
 * from a canonical Explore finding record; skips malformed or contradicted rows. */
export function extractVerifiedFindingMeasurements(
  finding: JsonObject,
): {measurements: ExploreMeasurement[]; methodId: string | null} {
  if (finding.measurements === undefined) return {measurements: [], methodId: null};
  const status = finding.status === undefined ? "confirmed" : String(finding.status);
  if (status !== "confirmed") return {measurements: [], methodId: null};
  let measurements: ExploreMeasurement[];
  try {
    measurements = normalizeExploreMeasurements(finding.measurements);
    if (executionMeasurementError(measurements, finding.execution_observation) !== null) {
      return {measurements: [], methodId: null};
    }
  } catch {
    return {measurements: [], methodId: null};
  }
  let methodId: string | null = null;
  if (finding.execution_observation != null) {
    try {
      const exec = normalizeExploreExecutionObservation({observation: finding.execution_observation});
      methodId = typeof exec.executed_method_id === "string"
        ? exec.executed_method_id
        : typeof exec.planned_method_id === "string"
          ? exec.planned_method_id
          : null;
    } catch {
      return {measurements: [], methodId: null};
    }
  }
  return {measurements, methodId};
}

/** Read only measurements attributable to the executed candidate and its recorded result. */
export function executedCandidateMeasurements(attachment: JsonObject) {
  const execution = normalizeExploreExecutionObservation({observation: attachment.execution_observation});
  const resultRef = execution.result_ref;
  if (!resultRef || !Array.isArray(attachment.evidence_refs) || !attachment.evidence_refs.includes(resultRef)) return undefined;
  const candidateRef = `sha256:${execution.candidate_sha256}`;
  const points = normalizeExploreMeasurements(attachment.measurements, attachment.measurement_context, execution)
    .filter(row => row.candidate_ref === candidateRef && row.evidence_ref === resultRef);
  return {execution, resultRef, candidateRef, points};
}

/** Keep every candidate observation together with its exact measurement profile. */
export function groupExploreMeasurements(measurements: readonly ExploreMeasurement[]) {
  type Observation = Pick<ExploreMeasurement, "candidate_ref" | "evidence_ref" | "value">;
  type Comparison = Omit<ExploreMeasurement, keyof Observation> & {observations: Observation[]};
  const groups = new Map<string, Comparison>();
  for (const measurement of measurements) {
    const {candidate_ref, evidence_ref, value, ...profile} = measurement;
    const key = comparisonKey("", measurement);
    const observation = {candidate_ref, evidence_ref, value};
    const current = groups.get(key);
    if (current) current.observations.push(observation);
    else groups.set(key, {...profile, observations: [observation]});
  }
  return [...groups.values()];
}

/** Latest means the last declared observation in the latest appended finding,
 * not execution chronology or the current/retained candidate. Within a batch,
 * previous best includes earlier declared observations; order is not inferred.
 * Keep all matching evidence when computing best; presentation limits apply later.
 */
export function projectExploreMeasurementFeedback(
  findings: readonly JsonObject[],
  includeMeasurement?: (finding: JsonObject, measurement: ExploreMeasurement) => boolean,
  options: {includeCandidateLeaders?: boolean; candidateRefs?: ReadonlySet<string>} = {},
): ExploreMeasurementFeedback[] {
  const groups = new Map<string, ExploreMeasurementFeedback>();
  const measuredEvidence = new Set<string>();
  const candidatesByGroup = new Map<string, {measured: Set<string>; leaders: Map<string, ExploreMeasurementPoint>}>();
  const pointsByGroup = options.candidateRefs ? new Map<string, Map<string, ExploreMeasurementPoint>>() : undefined;
  const ordered = findings.filter(finding => finding.measurements !== undefined);
  // Canonical readers derive this ordinal from append order; it is not stored
  // or inferred from source timestamps, which can tie or arrive out of order.
  if (ordered.some(finding => finding.recorded_order !== undefined)) {
    if (ordered.some(finding => !Number.isSafeInteger(finding.recorded_order) || Number(finding.recorded_order) < 0)
      || new Set(ordered.map(finding => finding.recorded_order)).size !== ordered.length) {
      throw new EffectRuntimeRequestError("measurement source order must be complete and unambiguous");
    }
    ordered.sort((a, b) => Number(a.recorded_order) - Number(b.recorded_order));
  } else ordered.reverse(); // Existing direct callers supply newest-first rows.
  for (const finding of ordered) {
    const node = String(finding.node_id ?? ""), id = String(finding.finding_id ?? "");
    if (!node || !id) throw new EffectRuntimeRequestError("measurements require their node and finding identities");
    const measurements = normalizeExploreMeasurements(finding.measurements);
    // Old canonical history is auditable but is not a quantitative comparison
    // source when its declared execution contradicts its measurements.
    if (executionMeasurementError(measurements, finding.execution_observation) !== null) continue;
    for (const measurement of measurements) {
      if (includeMeasurement && !includeMeasurement(finding, measurement)) continue;
      const key = comparisonKey(node, measurement);
      const work = jsonObject(finding.work_binding);
      if (work && measurement.value !== null) {
        // A later note can cite the same result but cannot turn it into a new evaluation.
        const evidence = JSON.stringify([work.goal_id, work.agent_id, work.todo_id, key,
          measurement.candidate_ref, measurement.evidence_ref]);
        if (measuredEvidence.has(evidence)) continue;
        measuredEvidence.add(evidence);
      }
      const prior = groups.get(key);
      const previous = prior?.best ?? null;
      const point = measurement.value === null ? null : {finding_id: id,
        candidate_ref: measurement.candidate_ref, evidence_ref: measurement.evidence_ref, value: measurement.value};
      const difference = point && previous ? (measurement.higher_is_better
        ? point.value - previous.value : previous.value - point.value) : null;
      if (pointsByGroup && options.candidateRefs?.has(measurement.candidate_ref)) {
        const points = pointsByGroup.get(key) ?? new Map<string, ExploreMeasurementPoint>();
        if (point) points.set(point.candidate_ref, point);
        else points.delete(measurement.candidate_ref);
        pointsByGroup.set(key, points);
      }
      if (options.includeCandidateLeaders && point) {
        const candidates = candidatesByGroup.get(key) ?? {measured: new Set<string>(), leaders: new Map<string, ExploreMeasurementPoint>()};
        candidates.measured.add(point.candidate_ref);
        if (difference !== null && difference > 0) candidates.leaders.clear();
        if ((difference === null || difference >= 0) && !candidates.leaders.has(point.candidate_ref)) {
          candidates.leaders.set(point.candidate_ref, point);
        }
        candidatesByGroup.set(key, candidates);
      }
      groups.set(key, {node_id: node, metric: measurement.metric, unit: measurement.unit,
        higher_is_better: measurement.higher_is_better, comparison_scope: measurement.comparison_scope,
        input_revision: measurement.input_revision, evaluation_ref: measurement.evaluation_ref,
        latest: {finding_id: id, measurement}, previous_best: previous,
        best: point && (!previous || (difference !== null && difference > 0)) ? point : previous,
        improvement: difference !== null && Number.isFinite(difference) ? (difference === 0 ? 0 : difference) : null,
        measured_count: (prior?.measured_count ?? 0) + (point ? 1 : 0),
        unknown_count: (prior?.unknown_count ?? 0) + (point ? 0 : 1)});
    }
  }
  for (const [key, candidates] of candidatesByGroup) {
    groups.get(key)!.candidate_leaders = {measured_candidates: candidates.measured.size, leaders: [...candidates.leaders.values()]};
  }
  for (const [key, points] of pointsByGroup ?? []) {
    if (points.size) groups.get(key)!.candidate_points = [...points.values()];
  }
  const recency = new Map(ordered.map((finding, index) => [String(finding.finding_id), index]));
  return [...groups.values()].sort((a, b) => recency.get(b.latest.finding_id)! - recency.get(a.latest.finding_id)!);
}

export function normalizeExploreMeasurementsRequest(params: JsonObject): JsonObject {
  if (Object.hasOwn(params, "measurement_groups")) {
    const groups = params.measurement_groups;
    if (Object.keys(params).length !== 1 || !Array.isArray(groups) || !groups.length || groups.length > 48) {
      throw new EffectRuntimeRequestError("measurement_groups requires one to 48 persisted measurement lists");
    }
    return {measurement_groups: groups.map(group => normalizeExploreMeasurements(group))};
  }
  return {measurements: normalizeExploreMeasurements(params.measurements, params.measurement_context,
    params.execution_observation)};
}
