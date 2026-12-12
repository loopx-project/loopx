/** Self-calibrating trajectory plateau, gap-reduction, and incumbent ratchet operator.
 * Replaces domain-specialized fixed thresholds (such as absolute epsilon=0.4 or
 * fixed 1.5% relative gain gates) with scale-free trajectory self-calibration:
 * 1. Repeat-observation evaluator noise floor (robust scaled MAD / half-range);
 * 2. Historical productive-step quantile floor across prior incumbent advances;
 * 3. Optional theoretical-bound remaining-gap reduction for bounded metrics;
 * 4. Optional marginal utility-per-million-tokens (Token-ROI) burn slope;
 * 5. Multi-point proxy rank-cliff fusion via `evaluateScopedYardstickFidelity`.
 * Pure, deterministic, browser-safe, and advisory-only: zero node:* imports. */
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject, type JsonObject} from "../runtime_decode.ts";
import {
  extractVerifiedFindingMeasurements,
  matchesExploreMetricProfile,
  normalizeExploreMetricProfile,
  orderCanonicalExploreFindings,
  type ExploreMetricProfile,
} from "./explore_measurements.ts";
import {
  assertMethodologyOperatorOutput,
  formatScalePreservingMetric as fmtMetric,
  optionalFiniteNumber,
  projectBoundedMethodologyItems,
  requireOpaqueMethodologyRef,
} from "./stage_methodology_operator.ts";
import {
  evaluateScopedYardstickFidelity,
  type YardstickFidelityStatus,
} from "./yardstick_fidelity.ts";

export const TRAJECTORY_PLATEAU_EVAL_SCHEMA = "trajectory_plateau_eval_v0";

export const TRAJECTORY_PLATEAU_STATUSES = [
  "insufficient_trajectory",
  "productive_progression",
  "noise_limited_micro_gains",
  "self_calibrated_plateau",
  "incumbent_regression",
  "yardstick_cliff_or_reversal",
] as const;
export type TrajectoryPlateauStatus = (typeof TRAJECTORY_PLATEAU_STATUSES)[number];

export const TRAJECTORY_META_ACTIONS = [
  "continue_probing",
  "continue_current_mechanism",
  "verify_with_repeat_measurements",
  "restore_incumbent_checkpoint",
  "fork_from_incumbent_switch_mechanism",
  "fork_from_incumbent_and_recalibrate",
] as const;
export type TrajectoryMetaAction = (typeof TRAJECTORY_META_ACTIONS)[number];

export interface TrajectoryCandidateStep {
  step_index: number;
  candidate_ref: string;
  finding_id: string;
  evidence_ref: string;
  authoritative_value: number;
  proxy_value: number | null;
  utility_delta_vs_incumbent: number | null;
  gap_reduction_ratio: number | null;
  token_cost: number | null;
  advanced_incumbent: boolean;
}

export interface TrajectoryPlateauEvaluation {
  schema_version: typeof TRAJECTORY_PLATEAU_EVAL_SCHEMA;
  node_id: string;
  authoritative: ExploreMetricProfile;
  proxy: ExploreMetricProfile | null;
  plateau_status: TrajectoryPlateauStatus;
  recommended_meta_action: TrajectoryMetaAction;
  proxy_fidelity_status: YardstickFidelityStatus | null;
  counts: {
    distinct_candidates: number;
    repeat_observations: number;
    authoritative_unknowns: number;
    productive_steps: number;
    consecutive_non_advancing_steps: number;
    effective_stall_steps: number;
    min_stall_steps: number;
  };
  calibration: {
    noise_sigma: number;
    noise_clearance: number;
    noise_source: "calibration_repeats" | "candidate_repeats" | "deterministic_zero";
    median_productive_gain: number | null;
    iqr_productive_gain: number | null;
    effective_step_floor: number | null;
    theoretical_bound: number | null;
    median_productive_gap_reduction: number | null;
    median_productive_gain_per_mtok: number | null;
    trailing_gain_per_mtok: number | null;
    token_roi_collapsed: boolean | null;
  };
  incumbent: {
    incumbent_candidate_ref: string | null;
    incumbent_finding_id: string | null;
    incumbent_evidence_ref: string | null;
    incumbent_value: number | null;
    latest_candidate_ref: string | null;
    latest_finding_id: string | null;
    latest_value: number | null;
    terminal_regressed_from_incumbent: boolean;
    terminal_utility_drop: number | null;
  };
  recent_steps: TrajectoryCandidateStep[];
  omitted_steps: number;
  scope_bound: true;
  advisory_only: true;
  grants_execution_authority: false;
}

const RECENT_STEP_CAP = 16;
const HISTORICAL_TAIL_FRACTION = 0.15;
const REGRESSION_STEP_FRACTION = 0.5;
const MAD_GAUSSIAN_SCALE = 1.4826;

function median(values: readonly number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 1 ? sorted[mid]! : (sorted[mid - 1]! + sorted[mid]!) / 2;
}

/** Log-domain median over strictly positive magnitudes (geometric tie-breaking for even length):
 * preserves exact positive unit-scaling homogeneity while preventing a single huge Turn-1
 * cold-start jump (e.g. 100 -> 1000 -> 1050 -> 1100, gains [900, 50, 50]) from linearly
 * skewing a 2-sample arithmetic mean (900 + 50) / 2 = 475 into a false plateau trigger. */
function positiveLogMedian(values: readonly number[]): number {
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  if (sorted.length % 2 === 1) return sorted[mid]!;
  const lo = sorted[mid - 1]!;
  const hi = sorted[mid]!;
  if (lo <= 0 || hi <= 0) return (lo + hi) / 2;
  return Math.exp((Math.log(lo) + Math.log(hi)) / 2);
}

function interquartileRange(values: readonly number[]): number {
  if (values.length < 2) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  const lower = sorted.slice(0, mid);
  const upper = sorted.length % 2 === 0 ? sorted.slice(mid) : sorted.slice(mid + 1);
  return Math.max(0, median(upper) - median(lower));
}

function dispersionSigma(samples: readonly number[]): number {
  if (samples.length < 2) return 0;
  if (samples.length === 2) {
    return Math.abs(samples[1]! - samples[0]!) / Math.SQRT2;
  }
  const med = median(samples);
  const absDevs = samples.map(v => Math.abs(v - med));
  const mad = median(absDevs);
  if (mad > 0) return MAD_GAUSSIAN_SCALE * mad;
  const mean = samples.reduce((a, b) => a + b, 0) / samples.length;
  const variance = samples.reduce((acc, v) => acc + (v - mean) * (v - mean), 0) / (samples.length - 1);
  return Math.sqrt(Math.max(0, variance));
}

function normalizeCalibrationRepeats(value: unknown): number[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.length > 32) {
    throw new EffectRuntimeRequestError("calibration_repeats requires an array of at most 32 finite numbers");
  }
  return value.map((item, idx) => {
    if (typeof item !== "number" || !Number.isFinite(item)) {
      throw new EffectRuntimeRequestError(`calibration_repeats[${idx}] requires a finite number`);
    }
    return item;
  });
}

function normalizeTokenCosts(value: unknown): Map<string, number> {
  if (value === undefined || value === null) return new Map();
  const row = requireJsonObject(value, "token_costs_by_candidate");
  const out = new Map<string, number>();
  for (const [cand, rawCost] of Object.entries(row)) {
    const ref = requireOpaqueMethodologyRef(cand, "token_costs_by_candidate key");
    const cost = optionalFiniteNumber(rawCost, `token_costs_by_candidate.${ref}`, {nonNegative: true});
    if (cost !== null && cost > 0) out.set(ref, cost);
  }
  return out;
}

export function evaluateTrajectoryPlateau(
  params: JsonObject,
  includeMeasurement?: (finding: JsonObject, measurement: ReturnType<typeof extractVerifiedFindingMeasurements>["measurements"][number]) => boolean,
): TrajectoryPlateauEvaluation {
  const nodeId = requireOpaqueMethodologyRef(params.node_id, "node_id");
  const authoritative = normalizeExploreMetricProfile(params.authoritative, "authoritative profile");
  const proxy = params.proxy === null || params.proxy === undefined
    ? null
    : normalizeExploreMetricProfile(params.proxy, "proxy profile");
  if (proxy && JSON.stringify(proxy) === JSON.stringify(authoritative)) {
    throw new EffectRuntimeRequestError("proxy and authoritative profiles must be distinct");
  }
  if (!Array.isArray(params.findings)) {
    throw new EffectRuntimeRequestError("findings requires an array of Explore finding records");
  }
  const minStallSteps = params.min_stall_steps === undefined || params.min_stall_steps === null
    ? 2
    : Number(params.min_stall_steps);
  if (!Number.isSafeInteger(minStallSteps) || minStallSteps < 2 || minStallSteps > 16) {
    throw new EffectRuntimeRequestError("min_stall_steps requires an integer in 2..16");
  }
  const theoreticalBound = optionalFiniteNumber(params.theoretical_bound, "theoretical_bound");
  const calibrationRepeats = normalizeCalibrationRepeats(params.calibration_repeats);
  const tokenCosts = normalizeTokenCosts(params.token_costs_by_candidate);

  const rawFindings = (params.findings as unknown[]).map(row => requireJsonObject(row, "Explore finding"));
  const ordered = orderCanonicalExploreFindings(rawFindings.filter(row => String(row.node_id ?? "") === nodeId));

  const util = (v: number) => (authoritative.higher_is_better ? v : -v);
  const proxyUtil = proxy ? (v: number) => (proxy.higher_is_better ? v : -v) : null;

  type CandRecord = {
    candidate_ref: string;
    finding_id: string;
    evidence_ref: string;
    samples: number[];
    latest_value: number;
    proxy_value: number | null;
  };
  const candidateOrder: string[] = [];
  const byCand = new Map<string, CandRecord>();
  let authUnknowns = 0;
  let repeatObservations = 0;

  for (const finding of ordered) {
    const findingId = String(finding.finding_id ?? finding.result_id ?? "");
    if (!findingId) continue;
    for (const m of extractVerifiedFindingMeasurements(finding).measurements) {
      if (includeMeasurement && !includeMeasurement(finding, m)) continue;
      if (matchesExploreMetricProfile(m, authoritative)) {
        if (m.value === null) {
          authUnknowns++;
        } else {
          const existing = byCand.get(m.candidate_ref);
          if (existing) {
            repeatObservations++;
            existing.samples.push(m.value);
            existing.latest_value = m.value;
            existing.finding_id = findingId;
            existing.evidence_ref = m.evidence_ref;
          } else {
            candidateOrder.push(m.candidate_ref);
            byCand.set(m.candidate_ref, {
              candidate_ref: m.candidate_ref,
              finding_id: findingId,
              evidence_ref: m.evidence_ref,
              samples: [m.value],
              latest_value: m.value,
              proxy_value: null,
            });
          }
        }
      } else if (proxy && matchesExploreMetricProfile(m, proxy) && m.value !== null) {
        const existing = byCand.get(m.candidate_ref);
        if (existing) existing.proxy_value = m.value;
      }
    }
  }

  // Validate theoretical_bound orientation against observed authoritative values.
  if (theoreticalBound !== null) {
    for (const cand of byCand.values()) {
      if (authoritative.higher_is_better && cand.latest_value > theoreticalBound) {
        throw new EffectRuntimeRequestError("observed authoritative value exceeds declared theoretical_bound");
      }
      if (!authoritative.higher_is_better && cand.latest_value < theoreticalBound) {
        throw new EffectRuntimeRequestError("observed authoritative value is below declared theoretical_bound");
      }
    }
  }

  let noiseSigma = 0;
  let noiseSource: TrajectoryPlateauEvaluation["calibration"]["noise_source"] = "deterministic_zero";
  if (calibrationRepeats.length >= 2) {
    noiseSigma = dispersionSigma(calibrationRepeats);
    noiseSource = "calibration_repeats";
  } else {
    const candidateSigmas: number[] = [];
    for (const cand of byCand.values()) {
      if (cand.samples.length >= 2) {
        candidateSigmas.push(dispersionSigma(cand.samples));
      }
    }
    if (candidateSigmas.length > 0) {
      noiseSigma = median(candidateSigmas);
      noiseSource = "candidate_repeats";
    }
  }
  const noiseClearance = 2 * noiseSigma;

  const fidelity = proxy
    ? evaluateScopedYardstickFidelity(
        {
          node_id: nodeId,
          authoritative: authoritative as unknown as JsonObject,
          proxy: proxy as unknown as JsonObject,
          findings: rawFindings,
        },
        includeMeasurement,
      )
    : null;

  let allPositiveValues = candidateOrder.length > 0;
  for (const cand of byCand.values()) {
    if (!(cand.latest_value > 0 && cand.samples.every(sample => sample > 0))) {
      allPositiveValues = false;
      break;
    }
  }

  type InternalStepRecord = {
    rawUtilityDelta: number | null;
    rawLogUtilityDelta: number | null;
    rawGapReduction: number | null;
    rawGainPerMtok: number | null;
    step: TrajectoryCandidateStep;
  };
  const internalSteps: InternalStepRecord[] = [];
  const productiveGains: number[] = [];
  const productiveLogGains: number[] = [];
  const productiveGapReductions: number[] = [];
  const productiveGainsPerMtok: number[] = [];

  let incumbent: CandRecord | null = null;
  let consecutiveNonAdvancing = 0;
  const trailingStepDeltas: number[] = [];
  const trailingStepGapReductions: number[] = [];
  let trailingTokens = 0;
  let trailingPositiveGain = 0;

  for (let i = 0; i < candidateOrder.length; i++) {
    const rec = byCand.get(candidateOrder[i]!)!;
    const tok = tokenCosts.get(rec.candidate_ref) ?? null;
    if (incumbent === null) {
      incumbent = rec;
      internalSteps.push({
        rawUtilityDelta: null,
        rawLogUtilityDelta: null,
        rawGapReduction: null,
        rawGainPerMtok: null,
        step: {
          step_index: i,
          candidate_ref: rec.candidate_ref,
          finding_id: rec.finding_id,
          evidence_ref: rec.evidence_ref,
          authoritative_value: rec.latest_value,
          proxy_value: rec.proxy_value,
          utility_delta_vs_incumbent: null,
          gap_reduction_ratio: null,
          token_cost: tok,
          advanced_incumbent: true,
        },
      });
      continue;
    }

    const deltaU = util(rec.latest_value) - util(incumbent.latest_value);
    const rawLogUtilityDelta =
      allPositiveValues && rec.latest_value > 0 && incumbent.latest_value > 0
        ? authoritative.higher_is_better
          ? Math.log(rec.latest_value / incumbent.latest_value)
          : Math.log(incumbent.latest_value / rec.latest_value)
        : null;
    let rawGapReduction: number | null = null;
    if (theoreticalBound !== null) {
      const prevGap = Math.abs(theoreticalBound - incumbent.latest_value);
      const nextGap = Math.abs(theoreticalBound - rec.latest_value);
      rawGapReduction = prevGap > 0 ? (prevGap - nextGap) / prevGap : 0;
    }

    const clearsNoise = noiseClearance > 0 ? deltaU > noiseClearance : deltaU > 0;
    const stepGainPerMtok =
      tok !== null && tok > 0
        ? ((clearsNoise ? deltaU : Math.max(0, deltaU)) * 1_000_000) / tok
        : null;
    if (clearsNoise) {
      productiveGains.push(deltaU);
      if (rawLogUtilityDelta !== null && rawLogUtilityDelta > 0) {
        productiveLogGains.push(rawLogUtilityDelta);
      }
      if (rawGapReduction !== null && rawGapReduction > 0) {
        productiveGapReductions.push(rawGapReduction);
      }
      if (stepGainPerMtok !== null) {
        productiveGainsPerMtok.push(stepGainPerMtok);
      }
      incumbent = rec;
      consecutiveNonAdvancing = 0;
      trailingStepDeltas.length = 0;
      trailingStepGapReductions.length = 0;
      trailingTokens = 0;
      trailingPositiveGain = 0;
    } else {
      consecutiveNonAdvancing += 1;
      trailingStepDeltas.push(deltaU);
      if (rawGapReduction !== null) trailingStepGapReductions.push(rawGapReduction);
      if (tok !== null && tok > 0) {
        trailingTokens += tok;
        if (deltaU > 0) trailingPositiveGain += deltaU;
      }
    }

    internalSteps.push({
      rawUtilityDelta: deltaU,
      rawLogUtilityDelta,
      rawGapReduction,
      rawGainPerMtok: stepGainPerMtok,
      step: {
        step_index: i,
        candidate_ref: rec.candidate_ref,
        finding_id: rec.finding_id,
        evidence_ref: rec.evidence_ref,
        authoritative_value: rec.latest_value,
        proxy_value: rec.proxy_value,
        utility_delta_vs_incumbent: fmtMetric(deltaU),
        gap_reduction_ratio: rawGapReduction === null ? null : fmtMetric(rawGapReduction),
        token_cost: tok,
        advanced_incumbent: clearsNoise,
      },
    });
  }

  const allSteps = internalSteps.map(item => item.step);

  const medianProductiveGain =
    productiveGains.length > 0 ? positiveLogMedian(productiveGains) : null;
  const iqrProductiveGain = productiveGains.length >= 2 ? interquartileRange(productiveGains) : null;
  const effectiveStepFloor =
    medianProductiveGain !== null
      ? Math.max(noiseClearance, HISTORICAL_TAIL_FRACTION * medianProductiveGain)
      : noiseClearance > 0
        ? noiseClearance
        : null;
  const medianGapReduction =
    productiveGapReductions.length > 0 ? positiveLogMedian(productiveGapReductions) : null;
  const medianGainPerMtok =
    productiveGainsPerMtok.length > 0 ? positiveLogMedian(productiveGainsPerMtok) : null;
  let trailingTokenRoiStallCount = 0;
  let latestStepGainPerMtok: number | null = null;
  if (productiveGainsPerMtok.length >= 2) {
    const priorRoiMedian = positiveLogMedian(productiveGainsPerMtok.slice(0, -1));
    const roiThreshold = HISTORICAL_TAIL_FRACTION * priorRoiMedian;
    for (let idx = internalSteps.length - 1; idx >= 1; idx--) {
      const recStep = internalSteps[idx]!;
      if (recStep.rawGainPerMtok === null) break;
      if (latestStepGainPerMtok === null) latestStepGainPerMtok = recStep.rawGainPerMtok;
      const gapRelief =
        theoreticalBound !== null &&
        recStep.rawGapReduction !== null &&
        (medianGapReduction === null ||
          recStep.rawGapReduction > HISTORICAL_TAIL_FRACTION * medianGapReduction ||
          recStep.rawGapReduction >= 0.25);
      if (recStep.rawGainPerMtok <= roiThreshold && !gapRelief) {
        trailingTokenRoiStallCount += 1;
      } else {
        break;
      }
    }
  }
  const trailingGainPerMtok =
    trailingTokens > 0
      ? (trailingPositiveGain * 1_000_000) / trailingTokens
      : latestStepGainPerMtok;
  const roiReferenceMedian =
    trailingTokens > 0
      ? medianGainPerMtok
      : productiveGainsPerMtok.length >= 2
        ? positiveLogMedian(productiveGainsPerMtok.slice(0, -1))
        : null;
  const tokenRoiCollapsed =
    roiReferenceMedian !== null && trailingGainPerMtok !== null
      ? trailingGainPerMtok <= HISTORICAL_TAIL_FRACTION * roiReferenceMedian
      : null;

  const latestRec = candidateOrder.length > 0 ? byCand.get(candidateOrder[candidateOrder.length - 1]!)! : null;
  const terminalDrop =
    incumbent !== null && latestRec !== null && latestRec.candidate_ref !== incumbent.candidate_ref
      ? Math.max(0, util(incumbent.latest_value) - util(latestRec.latest_value))
      : 0;
  const terminalRegressed =
    incumbent !== null &&
    latestRec !== null &&
    latestRec.candidate_ref !== incumbent.candidate_ref &&
    (noiseClearance > 0 ? terminalDrop > noiseClearance : terminalDrop > 0);

  // Detect proxy-up / authoritative-down divergence on the latest candidate vs incumbent.
  const latestProxyDiverged =
    proxyUtil !== null &&
    incumbent !== null &&
    latestRec !== null &&
    latestRec.candidate_ref !== incumbent.candidate_ref &&
    incumbent.proxy_value !== null &&
    latestRec.proxy_value !== null &&
    proxyUtil(latestRec.proxy_value) >= proxyUtil(incumbent.proxy_value) &&
    terminalRegressed;

  const fidelityCliff =
    fidelity?.fidelity_status === "frontier_bias_cliff" ||
    fidelity?.fidelity_status === "order_reversed" ||
    latestProxyDiverged;

  const regressionFloor = Math.max(
    noiseClearance,
    medianProductiveGain !== null ? REGRESSION_STEP_FRACTION * medianProductiveGain : 0,
  );
  const severeLatestRegression =
    terminalRegressed && (regressionFloor > 0 ? terminalDrop > regressionFloor : terminalDrop > 0);

  // Check whether recent advancements are genuine remaining-gap reductions near a known bound.
  const latestStep = allSteps.length > 0 ? allSteps[allSteps.length - 1]! : null;
  const recentGapStillStrong =
    theoreticalBound !== null &&
    medianGapReduction !== null &&
    trailingStepGapReductions.length > 0 &&
    trailingStepGapReductions.some(r => r > HISTORICAL_TAIL_FRACTION * medianGapReduction);

  const recentMicroGainInsideNoise =
    noiseClearance > 0 &&
    trailingStepDeltas.length > 0 &&
    trailingStepDeltas[trailingStepDeltas.length - 1]! > 0 &&
    trailingStepDeltas[trailingStepDeltas.length - 1]! <= noiseClearance;

  // Also detect trailing productive step tail decay when steps technically advanced incumbent
  // by tiny positive amounts (< 15% of prior productive log-domain median) without bound gap relief
  // or strictly-positive multiplicative log-step relief (Delta ln|U|).
  // Always compare raw unrounded deltas so positive unit scaling preserves decisions.
  let trailingAdvanceTailStallCount = 0;
  if (productiveGains.length >= 2) {
    const priorMedian = positiveLogMedian(productiveGains.slice(0, -1));
    const tailThreshold = Math.max(noiseClearance, HISTORICAL_TAIL_FRACTION * priorMedian);
    const priorLogMedian =
      allPositiveValues && productiveLogGains.length >= 2
        ? positiveLogMedian(productiveLogGains.slice(0, -1))
        : null;
    const logTailThreshold =
      priorLogMedian !== null ? HISTORICAL_TAIL_FRACTION * priorLogMedian : null;
    for (let idx = internalSteps.length - 1; idx >= 1; idx--) {
      const recStep = internalSteps[idx]!;
      const d = recStep.rawUtilityDelta ?? 0;
      const dLog = recStep.rawLogUtilityDelta ?? 0;
      const gapRelief =
        theoreticalBound !== null &&
        recStep.rawGapReduction !== null &&
        (medianGapReduction === null ||
          recStep.rawGapReduction > HISTORICAL_TAIL_FRACTION * medianGapReduction ||
          recStep.rawGapReduction >= 0.25);
      const stepClearsNoise = noiseClearance > 0 ? d > noiseClearance : d > 0;
      const logScaleRelief =
        logTailThreshold !== null && stepClearsNoise && dLog > logTailThreshold;
      if (d <= tailThreshold && !gapRelief && !logScaleRelief) {
        trailingAdvanceTailStallCount += 1;
      } else {
        break;
      }
    }
  }
  const effectiveStallCount = Math.max(
    consecutiveNonAdvancing,
    trailingAdvanceTailStallCount,
    trailingTokenRoiStallCount,
  );

  let status: TrajectoryPlateauStatus;
  let action: TrajectoryMetaAction;

  if (candidateOrder.length < 3) {
    status = "insufficient_trajectory";
    action = "continue_probing";
  } else if (fidelityCliff) {
    status = "yardstick_cliff_or_reversal";
    action = "fork_from_incumbent_and_recalibrate";
  } else if (recentMicroGainInsideNoise && consecutiveNonAdvancing < minStallSteps + 1) {
    status = "noise_limited_micro_gains";
    action = "verify_with_repeat_measurements";
  } else if (
    effectiveStallCount >= minStallSteps &&
    !recentGapStillStrong &&
    (tokenRoiCollapsed === null || tokenRoiCollapsed === true || consecutiveNonAdvancing >= minStallSteps)
  ) {
    status = "self_calibrated_plateau";
    action = "fork_from_incumbent_switch_mechanism";
  } else if (severeLatestRegression && latestStep && !latestStep.advanced_incumbent) {
    status = "incumbent_regression";
    action = "restore_incumbent_checkpoint";
  } else {
    status = "productive_progression";
    action = "continue_current_mechanism";
  }

  const recentReversed = [...allSteps].reverse();
  const boundedSteps = projectBoundedMethodologyItems(recentReversed, RECENT_STEP_CAP);

  return assertMethodologyOperatorOutput("trajectory_plateau", {
    schema_version: TRAJECTORY_PLATEAU_EVAL_SCHEMA,
    node_id: nodeId,
    authoritative,
    proxy,
    plateau_status: status,
    recommended_meta_action: action,
    proxy_fidelity_status: fidelity?.fidelity_status ?? null,
    counts: {
      distinct_candidates: candidateOrder.length,
      repeat_observations: repeatObservations,
      authoritative_unknowns: authUnknowns,
      productive_steps: productiveGains.length,
      consecutive_non_advancing_steps: consecutiveNonAdvancing,
      effective_stall_steps: effectiveStallCount,
      min_stall_steps: minStallSteps,
    },
    calibration: {
      noise_sigma: fmtMetric(noiseSigma),
      noise_clearance: fmtMetric(noiseClearance),
      noise_source: noiseSource,
      median_productive_gain: medianProductiveGain === null ? null : fmtMetric(medianProductiveGain),
      iqr_productive_gain: iqrProductiveGain === null ? null : fmtMetric(iqrProductiveGain),
      effective_step_floor: effectiveStepFloor === null ? null : fmtMetric(effectiveStepFloor),
      theoretical_bound: theoreticalBound === null ? null : fmtMetric(theoreticalBound),
      median_productive_gap_reduction: medianGapReduction === null ? null : fmtMetric(medianGapReduction),
      median_productive_gain_per_mtok: medianGainPerMtok === null ? null : fmtMetric(medianGainPerMtok),
      trailing_gain_per_mtok: trailingGainPerMtok === null ? null : fmtMetric(trailingGainPerMtok),
      token_roi_collapsed: tokenRoiCollapsed,
    },
    incumbent: {
      incumbent_candidate_ref: incumbent?.candidate_ref ?? null,
      incumbent_finding_id: incumbent?.finding_id ?? null,
      incumbent_evidence_ref: incumbent?.evidence_ref ?? null,
      incumbent_value: incumbent === null ? null : fmtMetric(incumbent.latest_value),
      latest_candidate_ref: latestRec?.candidate_ref ?? null,
      latest_finding_id: latestRec?.finding_id ?? null,
      latest_value: latestRec === null ? null : fmtMetric(latestRec.latest_value),
      terminal_regressed_from_incumbent: terminalRegressed,
      terminal_utility_drop: incumbent === null || latestRec === null ? null : fmtMetric(terminalDrop),
    },
    recent_steps: boundedSteps.visible.reverse(),
    omitted_steps: boundedSteps.omitted_count,
    scope_bound: true,
    advisory_only: true,
    grants_execution_authority: false,
  } as unknown as JsonObject) as unknown as TrajectoryPlateauEvaluation;
}
