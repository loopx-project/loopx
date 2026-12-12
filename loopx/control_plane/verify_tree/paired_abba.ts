/**
 * Domain-neutral Auto-Escalated Paired A-B-B-A Leaf Executor (`paired_abba`).
 *
 * Accepts arbitrary domain-neutral subprocess commands (`argv`, shell-free `execFile`)
 * or programmatic async measurement callbacks, probes Turn-0 baseline jitter, and
 * automatically escalates from fast `single_shot` to interleaved same-environment
 * `[A, B, B, A]` paired rounds whenever observed relative jitter exceeds the configured
 * threshold (default 1%) or swamps a single-shot improvement delta.
 *
 * Interpolation at the candidate sample times cancels linear drift for known anchors.
 * A child may measure before it exits. Bound this additional uncertainty by its
 * execution window, independently of the configured stochastic noise threshold.
 * Emits truthful `requested_strategy` vs `executed_strategy` receipts, round-level paired deltas,
 * and a confidence verdict (`improved` | `regressed` | `inconclusive_noise`). Optionally enforces
 * pre- and post-execution `out_of_tree_seal` holdout integrity.
 */

import { execFile } from "node:child_process";
import { performance } from "node:perf_hooks";
import { promisify } from "node:util";
import {
  type OutOfTreeSealManifest,
  verifyOutOfTreeSeal,
} from "./out_of_tree_seal.ts";

const execFileAsync = promisify(execFile);

export const PAIRED_ABBA_RECEIPT_SCHEMA_VERSION = "loopx_paired_abba_receipt_v1" as const;
export const DEFAULT_PAIRED_ABBA_VARIANCE_THRESHOLD = 0.01;
export const DEFAULT_PAIRED_ABBA_ROUNDS = 2;
export const MAX_PAIRED_ABBA_ROUNDS = 20;
export const DEFAULT_METRIC_COMMAND_TIMEOUT_MS = 60_000;

export const LEAF_EXECUTION_STRATEGIES = ["auto", "single_shot", "paired_abba"] as const;
export type LeafExecutionStrategy = (typeof LEAF_EXECUTION_STRATEGIES)[number];

export const EXECUTED_LEAF_STRATEGIES = ["single_shot", "paired_abba"] as const;
export type ExecutedLeafStrategy = (typeof EXECUTED_LEAF_STRATEGIES)[number];

export const PAIRED_ABBA_VERDICTS = ["improved", "regressed", "inconclusive_noise"] as const;
export type PairedAbbaVerdict = (typeof PAIRED_ABBA_VERDICTS)[number];

// For an external process we can bound the sampling instant only by
// its execution window. A callback with a known anchor stays point-valued.
type MetricSampler = (() => Promise<number>) & { readonly sampledDuringExecution?: boolean };

export type MonotonicClockMs = () => number;
export type SampleTimestampAnchor = "completion" | "midpoint" | "start";

export interface RoundSampleTimings {
  readonly a1: number;
  readonly b1: number;
  readonly b2: number;
  readonly a2: number;
}

export type MetricExtractorSpec =
  | { readonly kind: "json_field"; readonly path: string }
  | { readonly kind: "regex"; readonly pattern: string; readonly group?: number }
  | { readonly kind: "last_number" };

export interface CommandMeasurementSpec {
  readonly argv: readonly string[];
  readonly cwd?: string;
  readonly env?: Readonly<Record<string, string>>;
  readonly timeoutMs?: number;
  readonly metricExtractor?: MetricExtractorSpec;
}

export interface VarianceProbeResult {
  readonly samples: readonly [number, number];
  readonly mean: number;
  readonly relative_spread: number;
  readonly variance_threshold: number;
  readonly exceeded_threshold: boolean;
  readonly recommended_strategy: ExecutedLeafStrategy;
}

export interface PairedAbbaRound {
  readonly round_index: number;
  readonly order: readonly ["A", "B", "B", "A"];
  readonly a1: number;
  readonly b1: number;
  readonly b2: number;
  readonly a2: number;
  readonly mean_a: number;
  /** Baseline value linearly interpolated to the candidate sample timestamps `(t_B1, t_B2)`. */
  readonly aligned_mean_a: number;
  readonly mean_b: number;
  readonly timestamps_ms: RoundSampleTimings;
  readonly durations_ms: RoundSampleTimings;
  readonly timestamps_comparable: boolean;
  /** Time-aligned signed improvement (`higherIsBetter ? mean_b - aligned_mean_a : aligned_mean_a - mean_b`). */
  readonly signed_improvement: number;
}

export interface PairedAbbaSummary {
  readonly rounds: readonly PairedAbbaRound[];
  readonly mean_a: number;
  /** Mean time-aligned baseline reference across rounds at candidate sample timestamps. */
  readonly aligned_mean_a: number;
  readonly mean_b: number;
  /** Mean time-aligned signed improvement across all rounds (> 0 means candidate improved over baseline). */
  readonly mean_improvement: number;
  readonly relative_improvement: number;
  readonly round_stddev: number;
  readonly confidence_margin: number;
  readonly pooled_relative_variance: number;
  readonly all_rounds_agree_direction: boolean;
  readonly timestamps_comparable: boolean;
  readonly incomparability_reason: string | null;
  readonly verdict: PairedAbbaVerdict;
}

export interface AdaptivePairedLeafOptions {
  readonly strategy?: LeafExecutionStrategy;
  readonly higherIsBetter: boolean;
  readonly measureCandidate: MetricSampler;
  readonly measureBaseline?: MetricSampler;
  readonly varianceThreshold?: number;
  readonly rounds?: number;
  /** Minimum signal-to-noise ratio required before declaring a confident verdict (default 1.5). */
  readonly minSignalToNoise?: number;
  /** Injectable monotonic clock in milliseconds (defaults to `performance.now()`). */
  readonly nowMs?: MonotonicClockMs;
  /** Reference timestamp within each sample window used for linear drift alignment (default `"completion"`). */
  readonly sampleTimestampAnchor?: SampleTimestampAnchor;
  /** Optional Turn-0 out-of-tree seal verified before AND after execution. */
  readonly sealedHoldout?: {
    readonly manifest: OutOfTreeSealManifest;
    readonly solverWritableRoot?: string;
  };
}

export interface AdaptivePairedLeafReceipt {
  readonly schema_version: typeof PAIRED_ABBA_RECEIPT_SCHEMA_VERSION;
  readonly ok: boolean;
  readonly higher_is_better: boolean;
  readonly requested_strategy: LeafExecutionStrategy;
  readonly executed_strategy: ExecutedLeafStrategy;
  readonly escalated_from_single_shot: boolean;
  readonly escalation_reason: string | null;
  readonly candidate_value: number;
  readonly baseline_value: number | null;
  readonly signed_improvement: number | null;
  readonly relative_improvement: number | null;
  readonly variance_probe: VarianceProbeResult | null;
  readonly abba_summary: PairedAbbaSummary | null;
  readonly verdict: PairedAbbaVerdict;
  readonly seal_verified: boolean;
}

/**
 * Validates and normalizes an explicit `MetricExtractorSpec` fail-closed.
 * Only `"last_number"`, `"json_field"`, and `"regex"` are accepted; any unknown or
 * malformed extractor throws instead of silently falling back to `"last_number"`.
 */
export function validateMetricExtractorSpec(
  raw: unknown,
  label = "metricExtractor",
): MetricExtractorSpec {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    throw new Error(
      `Invalid ${label}: expected an object with kind 'last_number' | 'json_field' | 'regex'`,
    );
  }
  const obj = raw as Record<string, unknown>;
  const kind = obj.kind;
  if (typeof kind !== "string") {
    throw new Error(`Invalid ${label}.kind: expected 'last_number' | 'json_field' | 'regex'`);
  }
  if (kind === "last_number") {
    return { kind: "last_number" };
  }
  if (kind === "json_field") {
    if (
      typeof obj.path !== "string" ||
      obj.path.trim().length === 0 ||
      obj.path.split(".").filter((seg) => seg.trim().length > 0).length === 0
    ) {
      throw new Error(
        `Invalid ${label}.path: json_field extractor requires a non-empty dotted path string`,
      );
    }
    return { kind: "json_field", path: obj.path };
  }
  if (kind === "regex") {
    if (typeof obj.pattern !== "string" || obj.pattern.length === 0) {
      throw new Error(
        `Invalid ${label}.pattern: regex extractor requires a non-empty pattern string`,
      );
    }
    try {
      new RegExp(obj.pattern);
    } catch (err) {
      throw new Error(
        `Invalid ${label}.pattern: ${err instanceof Error ? err.message : String(err)}`,
      );
    }
    if (obj.group !== undefined) {
      if (typeof obj.group !== "number" || !Number.isInteger(obj.group) || obj.group < 0) {
        throw new Error(`Invalid ${label}.group: expected a non-negative integer`);
      }
      return { kind: "regex", pattern: obj.pattern, group: obj.group };
    }
    return { kind: "regex", pattern: obj.pattern };
  }
  throw new Error(
    `Unsupported metric extractor kind '${kind}': expected 'last_number' | 'json_field' | 'regex'`,
  );
}

/**
 * Extracts a finite numeric metric from raw subprocess stdout according to `extractor`.
 */
export function extractNumericMetric(
  stdout: string,
  extractor: MetricExtractorSpec = { kind: "last_number" },
): number {
  const validated = validateMetricExtractorSpec(extractor);
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error("Metric command produced empty stdout");
  }

  if (validated.kind === "json_field") {
    let parsed: unknown;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      // Try parsing the last non-empty JSON line when logs precede the final JSON payload.
      const lines = trimmed.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
      const lastLine = lines.at(-1) ?? "";
      parsed = JSON.parse(lastLine);
    }
    const segments = validated.path.split(".").filter(Boolean);
    if (segments.length === 0) {
      throw new Error("json_field extractor requires a non-empty dotted path");
    }
    let cursor: unknown = parsed;
    for (const seg of segments) {
      if (cursor === null || typeof cursor !== "object" || Array.isArray(cursor)) {
        throw new Error(`json_field path '${validated.path}' could not traverse segment '${seg}'`);
      }
      cursor = (cursor as Record<string, unknown>)[seg];
    }
    if (typeof cursor !== "number" || !Number.isFinite(cursor)) {
      throw new Error(`json_field '${validated.path}' did not resolve to a finite number`);
    }
    return cursor;
  }

  if (validated.kind === "regex") {
    const regex = new RegExp(validated.pattern);
    const match = regex.exec(trimmed);
    const groupIdx = validated.group ?? 1;
    const raw = match?.[groupIdx];
    if (raw === undefined) {
      throw new Error(`regex extractor '${validated.pattern}' did not match group ${groupIdx}`);
    }
    // A missing reading is not a measured zero, even though Number("") is 0.
    if (raw.trim() === "") {
      throw new Error("regex extractor captured an empty metric");
    }
    const num = Number(raw);
    if (!Number.isFinite(num)) {
      throw new Error(`regex extractor captured non-finite number '${raw}'`);
    }
    return num;
  }

  if (validated.kind === "last_number") {
    const matches = trimmed.match(/[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?/g);
    if (!matches || matches.length === 0) {
      throw new Error("last_number extractor found no numeric value in stdout");
    }
    const num = Number(matches.at(-1));
    if (!Number.isFinite(num)) {
      throw new Error("last_number extractor parsed a non-finite number");
    }
    return num;
  }

  const _exhaustive: never = validated;
  throw new Error(
    `Unsupported metric extractor kind '${String((_exhaustive as { kind?: unknown })?.kind)}'`,
  );
}

/**
 * Wraps a shell-free subprocess specification (`execFile`) into an async metric sampler.
 */
export function createCommandMetricSampler(spec: CommandMeasurementSpec): MetricSampler {
  if (!Array.isArray(spec.argv) || spec.argv.length === 0 || !spec.argv[0]?.trim()) {
    throw new Error("CommandMeasurementSpec.argv must contain a non-empty executable and arguments");
  }
  const [executable, ...args] = spec.argv;
  const timeoutMs = spec.timeoutMs ?? DEFAULT_METRIC_COMMAND_TIMEOUT_MS;
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) {
    throw new Error("CommandMeasurementSpec.timeoutMs must be a positive number");
  }
  const metricExtractor =
    spec.metricExtractor !== undefined
      ? validateMetricExtractorSpec(spec.metricExtractor)
      : undefined;
  const sample = async () => {
    const { stdout } = await execFileAsync(executable, args, {
      cwd: spec.cwd,
      env: spec.env ? { ...process.env, ...spec.env } : process.env,
      timeout: timeoutMs,
      maxBuffer: 4 * 1024 * 1024,
    });
    return extractNumericMetric(String(stdout), metricExtractor);
  };
  return Object.assign(sample, { sampledDuringExecution: true });
}

function assertFiniteSample(value: number, label: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new Error(`${label} returned a non-finite metric value`);
  }
  return value;
}

function sampleStddev(values: readonly number[]): number {
  if (values.length <= 1) return 0;
  const mean = values.reduce((acc, v) => acc + v, 0) / values.length;
  const sumSq = values.reduce((acc, v) => acc + (v - mean) ** 2, 0);
  return Math.sqrt(sumSq / (values.length - 1));
}

function relativeDenominator(reference: number): number {
  const abs = Math.abs(reference);
  return abs > 1e-12 ? abs : 1;
}

// Student-t 0.975 quantiles, rounded up to nine decimals. Index by df - 1.
// Keep the entire supported range so a missing row cannot relax the gate.
const T_CRITICAL_95 = [
  12.706204737, 4.302652730, 3.182446306, 2.776445106, 2.570581836,
  2.446911852, 2.364624252, 2.306004136, 2.262157163, 2.228138852,
  2.200985161, 2.178812830, 2.160368657, 2.144786688, 2.131449546,
  2.119905300, 2.109815578, 2.100922041, 2.093024055,
];

function tCritical95(df: number): number {
  const critical = T_CRITICAL_95[df - 1];
  if (critical === undefined) throw new Error("unsupported paired degrees of freedom");
  return critical;
}

function defaultNowMs(): number {
  return performance.now();
}

function anchorTimestampMs(
  startMs: number,
  endMs: number,
  anchor: SampleTimestampAnchor,
): number {
  if (anchor === "start") return startMs;
  if (anchor === "midpoint") return (startMs + endMs) / 2;
  return endMs;
}

interface TimedSample {
  readonly value: number;
  readonly startMs: number;
  readonly endMs: number;
  readonly sampleMs: number;
  readonly durationMs: number;
  readonly earliestMs: number;
  readonly latestMs: number;
}

async function measureTimedSample(
  measure: MetricSampler,
  label: string,
  nowMs: MonotonicClockMs,
  anchor: SampleTimestampAnchor,
): Promise<TimedSample> {
  const startMs = nowMs();
  const value = assertFiniteSample(await measure(), label);
  const endMs = nowMs();
  const sampleMs = anchorTimestampMs(startMs, endMs, anchor);
  return {
    value,
    startMs,
    endMs,
    sampleMs,
    durationMs: endMs - startMs,
    earliestMs: measure.sampledDuringExecution ? startMs : sampleMs,
    latestMs: measure.sampledDuringExecution ? endMs : sampleMs,
  };
}

// Under linear drift the aligned baseline depends only on the mean B
// timestamp. The interpolation weight decreases as either A time increases.
// These two endpoints therefore enclose every possible aligned baseline.
function alignmentUncertainty(
  a1: TimedSample, b1: TimedSample, b2: TimedSample, a2: TimedSample, weight: number,
): number {
  const lateSpan = a2.latestMs - a1.latestMs;
  const earlySpan = a2.earliestMs - a1.earliestMs;
  const low = lateSpan > 0
    ? ((b1.earliestMs - a1.latestMs) + (b2.earliestMs - a1.latestMs)) / (2 * lateSpan) : 0;
  const high = earlySpan > 0
    ? ((b1.latestMs - a1.earliestMs) + (b2.latestMs - a1.earliestMs)) / (2 * earlySpan) : 1;
  return Math.abs(a2.value - a1.value) * Math.max(0, weight - low, high - weight);
}

// Escalate a single observation when the three values can lie on one
// straight line at some ordered times within the three sampling windows.
function consistentWithLinearDrift(first: TimedSample, second: TimedSample, candidate: TimedSample): boolean {
  const drift = second.value - first.value;
  if (drift === 0) return false;
  const ratio = (candidate.value - second.value) / drift;
  return Number.isFinite(ratio) && ratio >= 0 &&
    ratio * (second.earliestMs - first.latestMs) <= candidate.latestMs - second.earliestMs &&
    ratio * (second.latestMs - first.earliestMs) >= candidate.earliestMs - second.latestMs;
}

function areSequentialSamplesMonotonic(samples: readonly TimedSample[]): boolean {
  for (let i = 0; i < samples.length; i++) {
    const cur = samples[i]!;
    if (
      typeof cur.startMs !== "number" ||
      typeof cur.endMs !== "number" ||
      typeof cur.sampleMs !== "number" ||
      !Number.isFinite(cur.startMs) ||
      !Number.isFinite(cur.endMs) ||
      !Number.isFinite(cur.sampleMs) ||
      cur.endMs < cur.startMs
    ) {
      return false;
    }
    if (i > 0) {
      const prev = samples[i - 1]!;
      if (cur.startMs < prev.endMs || cur.sampleMs < prev.sampleMs) {
        return false;
      }
    }
  }
  return true;
}

function nonNegativeThreshold(value: unknown, field: string): number {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
    throw new Error(`${field} must be a non-negative finite number`);
  }
  return value;
}

/** Missing values alone use defaults. Validate before strategy selection or sampling. */
export function resolveMeasurementOptions({
  rounds: roundCount = DEFAULT_PAIRED_ABBA_ROUNDS,
  minSignalToNoise = 1.5,
  varianceThreshold = DEFAULT_PAIRED_ABBA_VARIANCE_THRESHOLD,
}: { rounds?: unknown; minSignalToNoise?: unknown; varianceThreshold?: unknown }) {
  if (typeof roundCount !== "number" || !Number.isInteger(roundCount) || roundCount < 1 || roundCount > MAX_PAIRED_ABBA_ROUNDS) {
    throw new Error(`rounds must be an integer between 1 and ${MAX_PAIRED_ABBA_ROUNDS}`);
  }
  return {
    rounds: roundCount,
    minSignalToNoise: nonNegativeThreshold(minSignalToNoise, "minSignalToNoise"),
    varianceThreshold: nonNegativeThreshold(varianceThreshold, "varianceThreshold"),
  };
}

async function probeBaselineVarianceTimed(
  measureBaseline: MetricSampler,
  varianceThreshold: number,
  nowMs: MonotonicClockMs,
  anchor: SampleTimestampAnchor,
): Promise<{ readonly probe: VarianceProbeResult; readonly samples: readonly [TimedSample, TimedSample] }> {
  nonNegativeThreshold(varianceThreshold, "varianceThreshold");
  const t1 = await measureTimedSample(measureBaseline, "baseline variance probe #1", nowMs, anchor);
  const t2 = await measureTimedSample(measureBaseline, "baseline variance probe #2", nowMs, anchor);
  const mean = (t1.value + t2.value) / 2;
  const relativeSpread = Math.abs(t1.value - t2.value) / relativeDenominator(mean);
  const exceeded = relativeSpread > varianceThreshold;
  return {
    samples: [t1, t2],
    probe: {
      samples: [t1.value, t2.value],
      mean,
      relative_spread: relativeSpread,
      variance_threshold: varianceThreshold,
      exceeded_threshold: exceeded,
      recommended_strategy: exceeded ? "paired_abba" : "single_shot",
    },
  };
}

/**
 * Dual Turn-0 variance probe on the baseline evaluator. Escalates to `paired_abba`
 * whenever relative spread `|s1 - s2| / max(|mean|, 1e-12)` exceeds `varianceThreshold`.
 */
export async function probeBaselineVariance(
  measureBaseline: MetricSampler,
  varianceThreshold = DEFAULT_PAIRED_ABBA_VARIANCE_THRESHOLD,
  options?: {
    readonly nowMs?: MonotonicClockMs;
    readonly sampleTimestampAnchor?: SampleTimestampAnchor;
  },
): Promise<VarianceProbeResult> {
  const { probe } = await probeBaselineVarianceTimed(
    measureBaseline,
    varianceThreshold,
    options?.nowMs ?? defaultNowMs,
    options?.sampleTimestampAnchor ?? "completion",
  );
  return probe;
}

/**
 * Executes `rounds` interleaved same-environment `[A, B, B, A]` rounds and computes
 * time-aligned, linear-drift-cancelled paired deltas and a conservative confidence verdict.
 */
export async function runPairedAbbaRounds(options: {
  readonly measureBaseline: MetricSampler;
  readonly measureCandidate: MetricSampler;
  readonly higherIsBetter: boolean;
  readonly rounds?: number;
  readonly minSignalToNoise?: number;
  readonly nowMs?: MonotonicClockMs;
  readonly sampleTimestampAnchor?: SampleTimestampAnchor;
}): Promise<PairedAbbaSummary> {
  const { rounds: roundCount, minSignalToNoise: minSnr } = resolveMeasurementOptions(options);
  const nowMs = options.nowMs ?? defaultNowMs;
  const anchor = options.sampleTimestampAnchor ?? "completion";

  const rounds: PairedAbbaRound[] = [];
  const allA: number[] = [];
  const allAlignedA: number[] = [];
  const allB: number[] = [];
  const signedDeltas: number[] = [];
  const withinRoundNoises: number[] = [];
  let allTimestampsComparable = true;
  let timingUncertainty = 0;

  for (let i = 0; i < roundCount; i++) {
    const sA1 = await measureTimedSample(options.measureBaseline, `ABBA round ${i + 1} A1`, nowMs, anchor);
    const sB1 = await measureTimedSample(options.measureCandidate, `ABBA round ${i + 1} B1`, nowMs, anchor);
    const sB2 = await measureTimedSample(options.measureCandidate, `ABBA round ${i + 1} B2`, nowMs, anchor);
    const sA2 = await measureTimedSample(options.measureBaseline, `ABBA round ${i + 1} A2`, nowMs, anchor);

    const a1 = sA1.value;
    const b1 = sB1.value;
    const b2 = sB2.value;
    const a2 = sA2.value;
    const meanA = (a1 + a2) / 2;
    const meanB = (b1 + b2) / 2;

    const roundComparable = areSequentialSamplesMonotonic([sA1, sB1, sB2, sA2]);
    if (!roundComparable) {
      allTimestampsComparable = false;
    }

    let alignedMeanA: number;
    let rawDelta: number;
    let roundWithinNoise: number;

    if (roundComparable && sA2.sampleMs > sA1.sampleMs) {
      // Linearly interpolate the outer baseline bracket (A1, t_A1) -- (A2, t_A2) to each
      // candidate sample timestamp (t_B1, t_B2), cancelling pure linear time drift identically
      // regardless of duration asymmetry between A and B.
      const spanA = sA2.sampleMs - sA1.sampleMs;
      const w1 = (sB1.sampleMs - sA1.sampleMs) / spanA;
      const w2 = (sB2.sampleMs - sA1.sampleMs) / spanA;
      timingUncertainty += alignmentUncertainty(sA1, sB1, sB2, sA2, (w1 + w2) / 2);
      const aHat1 = a1 + (a2 - a1) * w1;
      const aHat2 = a1 + (a2 - a1) * w2;
      alignedMeanA = (aHat1 + aHat2) / 2;
      const d1 = b1 - aHat1;
      const d2 = b2 - aHat2;
      rawDelta = (d1 + d2) / 2;
      roundWithinNoise = Math.abs(d2 - d1) / Math.SQRT2;
    } else {
      // Degenerate zero-span equal timestamps (t_A1 == t_B1 == t_B2 == t_A2) or invalid clock:
      // fall back to plain equal-weight difference, treating any intra-arm spread as pure noise.
      alignedMeanA = meanA;
      rawDelta = meanB - meanA;
      roundWithinNoise = Math.max(Math.abs(b2 - b1), Math.abs(a2 - a1)) / Math.SQRT2;
    }

    const signedImprovement = options.higherIsBetter ? rawDelta : -rawDelta;
    allA.push(a1, a2);
    allAlignedA.push(alignedMeanA);
    allB.push(b1, b2);
    signedDeltas.push(signedImprovement);
    withinRoundNoises.push(roundWithinNoise);

    rounds.push({
      round_index: i,
      order: ["A", "B", "B", "A"],
      a1,
      b1,
      b2,
      a2,
      mean_a: meanA,
      aligned_mean_a: alignedMeanA,
      mean_b: meanB,
      timestamps_ms: {
        a1: sA1.sampleMs,
        b1: sB1.sampleMs,
        b2: sB2.sampleMs,
        a2: sA2.sampleMs,
      },
      durations_ms: {
        a1: sA1.durationMs,
        b1: sB1.durationMs,
        b2: sB2.durationMs,
        a2: sA2.durationMs,
      },
      timestamps_comparable: roundComparable,
      signed_improvement: signedImprovement,
    });
  }

  const meanA = allA.reduce((acc, v) => acc + v, 0) / allA.length;
  const alignedMeanA = allAlignedA.reduce((acc, v) => acc + v, 0) / allAlignedA.length;
  const meanB = allB.reduce((acc, v) => acc + v, 0) / allB.length;
  const meanImprovement = signedDeltas.reduce((acc, v) => acc + v, 0) / signedDeltas.length;
  const denom = relativeDenominator(alignedMeanA);
  const relativeImprovement = meanImprovement / denom;
  const roundStddev = sampleStddev(signedDeltas);

  // Time-aligned within-pair residual estimates uncancelled non-linear / random jitter inside each ABBA block.
  const withinPairNoise =
    withinRoundNoises.reduce((acc, v) => acc + v, 0) / withinRoundNoises.length;
  const pooledRelativeVariance = Math.max(roundStddev, withinPairNoise) / denom;

  let confidenceMargin: number;
  if (roundCount >= 2) {
    const se = roundStddev / Math.sqrt(roundCount);
    confidenceMargin = Math.max(tCritical95(roundCount - 1) * se, withinPairNoise * minSnr * 0.5);
  } else {
    confidenceMargin = withinPairNoise * minSnr;
  }

  // Exit lag can recur in the same direction on every round.
  confidenceMargin += timingUncertainty / roundCount;

  const positiveRounds = signedDeltas.filter((d) => d > 0).length;
  const negativeRounds = signedDeltas.filter((d) => d < 0).length;
  const allAgree = positiveRounds === roundCount || negativeRounds === roundCount;
  const incomparabilityReason = allTimestampsComparable
    ? null
    : "non_monotonic_or_invalid_sample_timestamps";

  let verdict: PairedAbbaVerdict;
  if (!allTimestampsComparable) {
    verdict = "inconclusive_noise";
  } else if (Math.abs(meanImprovement) <= 1e-12) {
    verdict = "inconclusive_noise";
  } else if (
    meanImprovement > 0 &&
    allAgree &&
    (confidenceMargin === 0 || meanImprovement > confidenceMargin)
  ) {
    verdict = "improved";
  } else if (
    meanImprovement < 0 &&
    allAgree &&
    (confidenceMargin === 0 || Math.abs(meanImprovement) > confidenceMargin)
  ) {
    verdict = "regressed";
  } else {
    verdict = "inconclusive_noise";
  }

  return {
    rounds,
    mean_a: meanA,
    aligned_mean_a: alignedMeanA,
    mean_b: meanB,
    mean_improvement: meanImprovement,
    relative_improvement: relativeImprovement,
    round_stddev: roundStddev,
    confidence_margin: confidenceMargin,
    pooled_relative_variance: pooledRelativeVariance,
    all_rounds_agree_direction: allAgree,
    timestamps_comparable: allTimestampsComparable,
    incomparability_reason: incomparabilityReason,
    verdict,
  };
}

/**
 * Domain-neutral auto-escalated leaf executor combining optional Turn-0 `out_of_tree_seal`
 * verification with adaptive `single_shot` -> `paired_abba` execution.
 */
export async function runAdaptivePairedLeaf(
  options: AdaptivePairedLeafOptions,
): Promise<AdaptivePairedLeafReceipt> {
  const requestedStrategy: LeafExecutionStrategy = options.strategy ?? "auto";
  if (!LEAF_EXECUTION_STRATEGIES.includes(requestedStrategy)) {
    throw new Error(`Unsupported strategy '${String(requestedStrategy)}'`);
  }
  const { varianceThreshold, rounds, minSignalToNoise: minSnr } = resolveMeasurementOptions(options);
  const nowMs = options.nowMs ?? defaultNowMs;
  const anchor = options.sampleTimestampAnchor ?? "completion";

  if (options.sealedHoldout) {
    const pre = verifyOutOfTreeSeal(options.sealedHoldout.manifest, {
      solverWritableRoot: options.sealedHoldout.solverWritableRoot,
    });
    if (!pre.ok) {
      throw new Error(`seal_verification_failed (pre): ${pre.violations.join("; ")}`);
    }
  }

  let executedStrategy: ExecutedLeafStrategy;
  let escalatedFromSingleShot = false;
  let escalationReason: string | null = null;
  let varianceProbe: VarianceProbeResult | null = null;
  let candidateValue: number;
  let baselineValue: number | null = null;
  let signedImprovement: number | null = null;
  let relativeImprovement: number | null = null;
  let abbaSummary: PairedAbbaSummary | null = null;
  let verdict: PairedAbbaVerdict;

  if (requestedStrategy === "paired_abba") {
    if (!options.measureBaseline) {
      throw new Error("paired_abba strategy requires measureBaseline");
    }
    executedStrategy = "paired_abba";
    abbaSummary = await runPairedAbbaRounds({
      measureBaseline: options.measureBaseline,
      measureCandidate: options.measureCandidate,
      higherIsBetter: options.higherIsBetter,
      rounds,
      minSignalToNoise: minSnr,
      nowMs,
      sampleTimestampAnchor: anchor,
    });
    candidateValue = abbaSummary.mean_b;
    baselineValue = abbaSummary.aligned_mean_a;
    signedImprovement = abbaSummary.mean_improvement;
    relativeImprovement = abbaSummary.relative_improvement;
    verdict = abbaSummary.verdict;
  } else if (requestedStrategy === "single_shot") {
    executedStrategy = "single_shot";
    if (options.measureBaseline) {
      baselineValue = assertFiniteSample(await options.measureBaseline(), "single_shot baseline");
    }
    candidateValue = assertFiniteSample(await options.measureCandidate(), "single_shot candidate");
    if (baselineValue !== null) {
      const rawDelta = candidateValue - baselineValue;
      signedImprovement = options.higherIsBetter ? rawDelta : -rawDelta;
      relativeImprovement = signedImprovement / relativeDenominator(baselineValue);
      verdict =
        Math.abs(signedImprovement) <= 1e-12
          ? "inconclusive_noise"
          : signedImprovement > 0
            ? "improved"
            : "regressed";
    } else {
      // Never certify an uncompared standalone measurement as "improved".
      escalationReason = "baseline_missing: cannot adjudicate improvement without measureBaseline";
      verdict = "inconclusive_noise";
    }
  } else {
    // Auto-escalated mode: probe baseline jitter when baseline is supplied.
    if (options.measureBaseline) {
      const timedProbe = await probeBaselineVarianceTimed(
        options.measureBaseline,
        varianceThreshold,
        nowMs,
        anchor,
      );
      varianceProbe = timedProbe.probe;
      if (varianceProbe.exceeded_threshold) {
        executedStrategy = "paired_abba";
        escalatedFromSingleShot = true;
        escalationReason = `baseline_relative_spread (${varianceProbe.relative_spread.toFixed(4)}) exceeded variance_threshold (${varianceThreshold})`;
        abbaSummary = await runPairedAbbaRounds({
          measureBaseline: options.measureBaseline,
          measureCandidate: options.measureCandidate,
          higherIsBetter: options.higherIsBetter,
          rounds,
          minSignalToNoise: minSnr,
          nowMs,
          sampleTimestampAnchor: anchor,
        });
        candidateValue = abbaSummary.mean_b;
        baselineValue = abbaSummary.aligned_mean_a;
        signedImprovement = abbaSummary.mean_improvement;
        relativeImprovement = abbaSummary.relative_improvement;
        verdict = abbaSummary.verdict;
      } else {
        // Low baseline jitter: try fast single-shot candidate first; if delta sits inside
        // observed baseline jitter OR drift projected across elapsed time, auto-escalate to paired_abba!
        const singleCandidateSample = await measureTimedSample(
          options.measureCandidate,
          "auto single_shot candidate",
          nowMs,
          anchor,
        );
        const singleCandidate = singleCandidateSample.value;
        const rawDelta = singleCandidate - varianceProbe.mean;
        const singleSigned = options.higherIsBetter ? rawDelta : -rawDelta;
        const probeDenom = relativeDenominator(varianceProbe.mean);
        const singleRelative = Math.abs(singleSigned) / probeDenom;

        const [p1, p2] = timedProbe.samples;
        const probeTimingValid = areSequentialSamplesMonotonic([p1, p2, singleCandidateSample]);
        let projectedRelativeDrift = 0;
        if (probeTimingValid && p2.sampleMs > p1.sampleMs) {
          const driftRatePerMs = Math.abs(p2.value - p1.value) / (p2.sampleMs - p1.sampleMs);
          const probeMidMs = (p1.sampleMs + p2.sampleMs) / 2;
          const elapsedMs = Math.max(0, singleCandidateSample.sampleMs - probeMidMs);
          projectedRelativeDrift = (driftRatePerMs * elapsedMs) / probeDenom;
        }
        // Never scale projected linear drift down by minSignalToNoise (< 1.0): drift is a
        // systematic bias ceiling that must remain unscaled (at least 1x), while minSignalToNoise
        // scales the stochastic baseline jitter floor (and scales drift upward only when >= 1.0).
        const driftFloor = projectedRelativeDrift * Math.max(1, minSnr);
        const stochasticNoiseFloor = varianceProbe.relative_spread * minSnr;
        const driftTolerance =
          projectedRelativeDrift > 0 ? Math.max(1e-12, projectedRelativeDrift * 1e-12) : 0;
        const escalationFloor = driftFloor + stochasticNoiseFloor;

        const withinNoise = escalationFloor > 0 && singleRelative <= escalationFloor + driftTolerance;
        if (!probeTimingValid || withinNoise || consistentWithLinearDrift(p1, p2, singleCandidateSample)) {
          executedStrategy = "paired_abba";
          escalatedFromSingleShot = true;
          escalationReason = !probeTimingValid
            ? "non_monotonic_probe_timestamps"
            : !withinNoise ? "linear_drift_within_sample_windows"
            : `single_shot_delta (${singleRelative.toFixed(4)}) within baseline drift/jitter floor (${escalationFloor.toFixed(4)}; drift=${driftFloor.toFixed(4)}, jitter=${stochasticNoiseFloor.toFixed(4)})`;
          abbaSummary = await runPairedAbbaRounds({
            measureBaseline: options.measureBaseline,
            measureCandidate: options.measureCandidate,
            higherIsBetter: options.higherIsBetter,
            rounds,
            minSignalToNoise: minSnr,
            nowMs,
            sampleTimestampAnchor: anchor,
          });
          candidateValue = abbaSummary.mean_b;
          baselineValue = abbaSummary.aligned_mean_a;
          signedImprovement = abbaSummary.mean_improvement;
          relativeImprovement = abbaSummary.relative_improvement;
          verdict = abbaSummary.verdict;
        } else {
          executedStrategy = "single_shot";
          candidateValue = singleCandidate;
          baselineValue = varianceProbe.mean;
          signedImprovement = singleSigned;
          relativeImprovement = singleSigned / probeDenom;
          verdict =
            Math.abs(singleSigned) <= 1e-12
              ? "inconclusive_noise"
              : singleSigned > 0
                ? "improved"
                : "regressed";
        }
      }
    } else {
      // Never certify an uncompared standalone measurement as "improved".
      executedStrategy = "single_shot";
      candidateValue = assertFiniteSample(
        await options.measureCandidate(),
        "auto single_shot candidate",
      );
      escalationReason = "baseline_missing: cannot adjudicate improvement without measureBaseline";
      verdict = "inconclusive_noise";
    }
  }

  if (options.sealedHoldout) {
    const post = verifyOutOfTreeSeal(options.sealedHoldout.manifest, {
      solverWritableRoot: options.sealedHoldout.solverWritableRoot,
    });
    if (!post.ok) {
      throw new Error(`seal_verification_failed (post): ${post.violations.join("; ")}`);
    }
  }

  return {
    schema_version: PAIRED_ABBA_RECEIPT_SCHEMA_VERSION,
    ok: verdict === "improved",
    higher_is_better: options.higherIsBetter,
    requested_strategy: requestedStrategy,
    executed_strategy: executedStrategy,
    escalated_from_single_shot: escalatedFromSingleShot,
    escalation_reason: escalationReason,
    candidate_value: candidateValue,
    baseline_value: baselineValue,
    signed_improvement: signedImprovement,
    relative_improvement: relativeImprovement,
    variance_probe: varianceProbe,
    abba_summary: abbaSummary,
    verdict,
    seal_verified: Boolean(options.sealedHoldout),
  };
}
