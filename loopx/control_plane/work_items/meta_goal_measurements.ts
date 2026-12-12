/** A measured Todo question keeps its original criterion, comparison profile and optional pass condition. */
import {ENVELOPED_SHA256_PATTERN} from "../content_digest.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {jsonObject, requireJsonObject, type JsonObject} from "../runtime_decode.ts";
import type {executedCandidateMeasurements} from "../capabilities/explore_measurements.ts";
import {EXPLORE_RESULT_ATTACHMENT_SCHEMA} from "../capabilities/explore_context_delivery.ts";
import {matchesWorkYardstickProfile, normalizeWorkYardstickProfile, yardstickObject, yardstickRef,
  type WorkYardstickProfile} from "./yardstick_profile.ts";

export type MetaGoalMeasurementBasis = {
  authoritative: WorkYardstickProfile;
  acceptance_ref?: string;
  verification?: {evaluation_ref: string; threshold: number};
};

export function normalizeMetaGoalMeasurementBasis(value: unknown): MetaGoalMeasurementBasis {
  const input = requireJsonObject(value, "meta-goal measurement basis");
  const fields = ["authoritative", ...(input.acceptance_ref === undefined ? [] : ["acceptance_ref"]),
    ...(input.verification === undefined ? [] : ["verification"])];
  yardstickObject(input, fields, "meta-goal measurement basis");
  const authoritative = normalizeWorkYardstickProfile(input.authoritative);
  const basis: MetaGoalMeasurementBasis = {authoritative};
  if (input.acceptance_ref !== undefined) basis.acceptance_ref = yardstickRef(input.acceptance_ref, "acceptance_ref");
  if (input.verification !== undefined) {
    const check = yardstickObject(input.verification, ["evaluation_ref", "threshold"], "meta-goal verification");
    if (typeof check.threshold !== "number" || !Number.isFinite(check.threshold)
        || Number.isInteger(check.threshold) && !Number.isSafeInteger(check.threshold)) {
      throw new EffectRuntimeRequestError("meta-goal verification requires a finite, representable threshold");
    }
    basis.verification = {evaluation_ref: yardstickRef(check.evaluation_ref, "verification evaluation_ref"), threshold: check.threshold};
  }
  return basis;
}

/** Only an explicit question or shared acceptance reference identifies the owner. */
export function matchesQuestionYardstick(entry: JsonObject, cue: JsonObject): boolean {
  const basis = jsonObject(jsonObject(entry.meta_goal)?.measurement_basis);
  const profile = jsonObject(basis?.authoritative);
  const observed = jsonObject(cue.authoritative);
  return typeof entry.question_ref === "string" && typeof cue.acceptance_ref === "string"
    && (cue.acceptance_ref === entry.question_ref || cue.acceptance_ref === basis?.acceptance_ref)
    && !!profile && !!observed && matchesWorkYardstickProfile(observed, profile);
}

/** Bind the same Explore cue for the opening, Host projection and settled-proof lookup. */
export function selectOrdinaryWorkYardstick(
  sources: unknown, scope: {goalId: string; agentId: string; todoId: string}, question: JsonObject | null,
) {
  if (!Array.isArray(sources)) return;
  const {goalId, agentId, todoId} = scope;
  const meta = jsonObject(question?.meta_goal);
  for (const [sourceIndex, value] of sources.entries()) {
    const source = jsonObject(value), view = jsonObject(source?.content);
    const graph = jsonObject(view?.graph);
    if (source?.kind !== "explore_turn_context" || source.capability_id !== "explore" ||
        view?.ok !== true || view.graph_enabled !== true || view.goal_id !== goalId ||
        view.agent_id !== agentId || (view.todo_id !== undefined && view.todo_id !== todoId) ||
        !graph || typeof jsonObject(graph.work_yardstick_capture)?.guidance !== "string") continue;
    const measurements = graph.work_measurements;
    const measurementIndex = Array.isArray(measurements)
      ? measurements.findIndex(row => jsonObject(row)?.todo_id === todoId) : -1;
    const cues = graph.work_yardsticks;
    const cueIndex = Array.isArray(cues) ? cues.findIndex(row => {
      const cue = jsonObject(row);
      return cue && cue.todo_id === todoId && (!question || question.agent_id === agentId
        && meta?.todo_id === todoId && matchesQuestionYardstick(question, cue));
    }) : -1;
    const cue = Array.isArray(cues) && cueIndex >= 0 ? jsonObject(cues[cueIndex]) : undefined;
    const candidate = cue?.comparison_candidate_ref;
    const comparisonCandidateRef = typeof candidate === "string" && ENVELOPED_SHA256_PATTERN.test(candidate)
      && !jsonObject(cue?.next_probe_candidate) ? candidate : undefined;
    return {sourceIndex, measurementIndex, cueIndex, comparisonCandidateRef};
  }
}

export type MetaGoalVerification = {
  candidate_ref: string; planned_method_id: string; executed_method_id: string;
  change_reason?: string; result_ref: string; value: number | null; exit_code?: number;
};

/** The enclosing settlement supplies this exact writeback. Standalone findings cannot supply a result. */
export function settledMetaGoalVerification(
  writeback: JsonObject, questionRef: string, basis: MetaGoalMeasurementBasis,
  readExecutedMeasurements?: typeof executedCandidateMeasurements,
): MetaGoalVerification | undefined {
  return settledMetaGoalVerificationEvidence(writeback, questionRef, basis, readExecutedMeasurements)?.result;
}

export function settledMetaGoalVerificationEvidence(
  writeback: JsonObject, questionRef: string, basis: MetaGoalMeasurementBasis,
  readExecutedMeasurements?: typeof executedCandidateMeasurements,
): {result: MetaGoalVerification; replayKey: string} | undefined {
  const attachment = jsonObject(writeback.explore_result);
  if (!readExecutedMeasurements || !basis.verification || attachment?.schema_version !== EXPLORE_RESULT_ATTACHMENT_SCHEMA
      || attachment.status !== "confirmed" || !Array.isArray(attachment.evidence_refs)
      || !attachment.execution_observation || !Array.isArray(attachment.measurements)) return undefined;
  const refs = attachment.evidence_refs;
  if (!refs.includes(questionRef) && !(basis.acceptance_ref && refs.includes(basis.acceptance_ref))) return undefined;
  try {
    const observed = readExecutedMeasurements(attachment);
    if (!observed || observed.execution.input_revision !== basis.authoritative.input_revision) return undefined;
    const {execution, resultRef, candidateRef, points} = observed;
    const profile = {...basis.authoritative, evaluation_ref: basis.verification.evaluation_ref};
    const measured = points.find(row => matchesWorkYardstickProfile(row, profile));
    if (!measured) return undefined;
    const {evidence_refs: _supportingRefs, verification_evidence: verification, ...executionIdentity} = execution;
    const {evidence_ref: _resultLabel, ...measurementIdentity} = measured;
    // Separate retained reports can contain identical bytes. Preserve their
    // exact source identities when folding result aliases and extra citations.
    const sourceIdentity = verification?.source ?? executionIdentity;
    return {
      result: {candidate_ref: candidateRef, planned_method_id: execution.planned_method_id,
        executed_method_id: execution.executed_method_id, ...(execution.change_reason ? {change_reason: execution.change_reason} : {}),
        result_ref: resultRef, value: measured.value, ...(execution.exit_code == null ? {} : {exit_code: execution.exit_code})},
      replayKey: JSON.stringify([sourceIdentity, execution.exit_code ?? null, measurementIdentity]),
    };
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    return undefined;
  }
}

export function hasMetaGoalVerificationValue(result: MetaGoalVerification): result is MetaGoalVerification & {value: number} {
  return result.value !== null && Number.isFinite(result.value)
    && (!Number.isInteger(result.value) || Number.isSafeInteger(result.value))
    && (result.exit_code === undefined || result.exit_code === 0);
}

export function passesMetaGoalVerification(result: MetaGoalVerification, basis: MetaGoalMeasurementBasis): boolean {
  if (!basis.verification || !hasMetaGoalVerificationValue(result)) return false;
  return basis.authoritative.higher_is_better
    ? result.value >= basis.verification.threshold : result.value <= basis.verification.threshold;
}

/** A current passing proof can answer the selected question before another comparison. */
export function hasCurrentPassingVerification(entry: JsonObject): boolean {
  const goal = jsonObject(entry.meta_goal);
  const measurementBasis = jsonObject(goal?.measurement_basis);
  if (goal?.resolution !== undefined || !measurementBasis || entry.evidence_unavailable === true) return false;
  const latest = jsonObject(entry.latest_verification);
  const alternate = jsonObject(entry.current_passing_verification);
  const latestCandidate = jsonObject(latest?.verification_result)?.candidate_ref;
  try {
    const basis = normalizeMetaGoalMeasurementBasis(measurementBasis);
    for (const [index, receipt] of [latest, alternate].entries()) {
      const result = jsonObject(receipt?.verification_result);
      const candidate = result?.candidate_ref;
      if (typeof receipt?.evidence_ref !== "string" || !receipt.evidence_ref
          || typeof candidate !== "string" || !ENVELOPED_SHA256_PATTERN.test(candidate)) continue;
      // An older result for the same candidate cannot override its latest check.
      if (index === 1 && candidate === latestCandidate) continue;
      if (passesMetaGoalVerification(result as MetaGoalVerification, basis)) return true;
    }
    return false;
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    return false;
  }
}
