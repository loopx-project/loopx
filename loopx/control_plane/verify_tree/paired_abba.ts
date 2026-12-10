/**
 * Domain-neutral Auto-Escalated Paired A-B-B-A Leaf Executor (`paired_abba`).
 *
 * Accepts arbitrary domain-neutral subprocess commands (`argv`, shell-free `execFile`)
 * or programmatic async measurement callbacks, probes Turn-0 baseline jitter, and
 * automatically escalates from fast `single_shot` to interleaved same-environment
 * `[A, B, B, A]` paired rounds whenever observed relative jitter exceeds the configured
 * threshold (default 1%) or swamps a single-shot improvement delta.
 *
 * Interleaving `[A, B, B, A]` cancels linear thermal / background-load drift identically
 * within every round (`(B1 + B2)/2 - (A1 + A2)/2`), emitting truthful `requested_strategy`
 * vs `executed_strategy` receipts, round-level paired deltas, and a confidence verdict
 * (`improved` | `regressed` | `inconclusive_noise`). Optionally enforces pre- and
 * post-execution `out_of_tree_seal` holdout integrity.
 */

import { execFile } from "node:child_process";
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
  readonly mean_b: number;
  /** Signed improvement (`higherIsBetter ? mean_b - mean_a : mean_a - mean_b`). */
  readonly signed_improvement: number;
}

export interface PairedAbbaSummary {
  readonly rounds: readonly PairedAbbaRound[];
  readonly mean_a: number;
  readonly mean_b: number;
  /** Mean signed improvement across all rounds (> 0 means candidate improved over baseline). */
  readonly mean_improvement: number;
  readonly relative_improvement: number;
  readonly round_stddev: number;
  readonly confidence_margin: number;
  readonly pooled_relative_variance: number;
  readonly all_rounds_agree_direction: boolean;
  readonly verdict: PairedAbbaVerdict;
}

export interface AdaptivePairedLeafOptions {
  readonly strategy?: LeafExecutionStrategy;
  readonly higherIsBetter: boolean;
  readonly measureCandidate: () => Promise<number>;
  readonly measureBaseline?: () => Promise<number>;
  readonly varianceThreshold?: number;
  readonly rounds?: number;
  /** Minimum signal-to-noise ratio required before declaring a confident verdict (default 1.5). */
  readonly minSignalToNoise?: number;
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
 * Extracts a finite numeric metric from raw subprocess stdout according to `extractor`.
 */
export function extractNumericMetric(
  stdout: string,
  extractor: MetricExtractorSpec = { kind: "last_number" },
): number {
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new Error("Metric command produced empty stdout");
  }

  if (extractor.kind === "json_field") {
    let parsed: unknown;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      // Try parsing the last non-empty JSON line when logs precede the final JSON payload.
      const lines = trimmed.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
      const lastLine = lines.at(-1) ?? "";
      parsed = JSON.parse(lastLine);
    }
    const segments = extractor.path.split(".").filter(Boolean);
    if (segments.length === 0) {
      throw new Error("json_field extractor requires a non-empty dotted path");
    }
    let cursor: unknown = parsed;
    for (const seg of segments) {
      if (cursor === null || typeof cursor !== "object" || Array.isArray(cursor)) {
        throw new Error(`json_field path '${extractor.path}' could not traverse segment '${seg}'`);
      }
      cursor = (cursor as Record<string, unknown>)[seg];
    }
    if (typeof cursor !== "number" || !Number.isFinite(cursor)) {
      throw new Error(`json_field '${extractor.path}' did not resolve to a finite number`);
    }
    return cursor;
  }

  if (extractor.kind === "regex") {
    const regex = new RegExp(extractor.pattern);
    const match = regex.exec(trimmed);
    const groupIdx = extractor.group ?? 1;
    const raw = match?.[groupIdx];
    if (raw === undefined) {
      throw new Error(`regex extractor '${extractor.pattern}' did not match group ${groupIdx}`);
    }
    const num = Number(raw);
    if (!Number.isFinite(num)) {
      throw new Error(`regex extractor captured non-finite number '${raw}'`);
    }
    return num;
  }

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

/**
 * Wraps a shell-free subprocess specification (`execFile`) into an async metric sampler.
 */
export function createCommandMetricSampler(spec: CommandMeasurementSpec): () => Promise<number> {
  if (!Array.isArray(spec.argv) || spec.argv.length === 0 || !spec.argv[0]?.trim()) {
    throw new Error("CommandMeasurementSpec.argv must contain a non-empty executable and arguments");
  }
  const [executable, ...args] = spec.argv;
  const timeoutMs = spec.timeoutMs ?? DEFAULT_METRIC_COMMAND_TIMEOUT_MS;
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) {
    throw new Error("CommandMeasurementSpec.timeoutMs must be a positive number");
  }
  return async () => {
    const { stdout } = await execFileAsync(executable, args, {
      cwd: spec.cwd,
      env: spec.env ? { ...process.env, ...spec.env } : process.env,
      timeout: timeoutMs,
      maxBuffer: 4 * 1024 * 1024,
    });
    return extractNumericMetric(String(stdout), spec.metricExtractor);
  };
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

// Conservative two-sided 95% Student-t critical values by degrees of freedom (df = rounds - 1).
function tCritical95(df: number): number {
  const table: Record<number, number> = {
    1: 12.706,
    2: 4.303,
    3: 3.182,
    4: 2.776,
    5: 2.571,
    6: 2.447,
    7: 2.365,
    8: 2.306,
    9: 2.262,
    10: 2.228,
    15: 2.131,
    19: 2.093,
  };
  if (df <= 1) return table[1];
  if (table[df] !== undefined) return table[df];
  if (df < 15) return 2.228;
  return 2.093;
}

/**
 * Dual Turn-0 variance probe on the baseline evaluator. Escalates to `paired_abba`
 * whenever relative spread `|s1 - s2| / max(|mean|, 1e-12)` exceeds `varianceThreshold`.
 */
export async function probeBaselineVariance(
  measureBaseline: () => Promise<number>,
  varianceThreshold = DEFAULT_PAIRED_ABBA_VARIANCE_THRESHOLD,
): Promise<VarianceProbeResult> {
  if (!Number.isFinite(varianceThreshold) || varianceThreshold < 0) {
    throw new Error("varianceThreshold must be a non-negative finite number");
  }
  const s1 = assertFiniteSample(await measureBaseline(), "baseline variance probe #1");
  const s2 = assertFiniteSample(await measureBaseline(), "baseline variance probe #2");
  const mean = (s1 + s2) / 2;
  const relativeSpread = Math.abs(s1 - s2) / relativeDenominator(mean);
  const exceeded = relativeSpread > varianceThreshold;
  return {
    samples: [s1, s2],
    mean,
    relative_spread: relativeSpread,
    variance_threshold: varianceThreshold,
    exceeded_threshold: exceeded,
    recommended_strategy: exceeded ? "paired_abba" : "single_shot",
  };
}

/**
 * Executes `rounds` interleaved same-environment `[A, B, B, A]` rounds and computes
 * drift-cancelled paired deltas and a conservative confidence verdict.
 */
export async function runPairedAbbaRounds(options: {
  readonly measureBaseline: () => Promise<number>;
  readonly measureCandidate: () => Promise<number>;
  readonly higherIsBetter: boolean;
  readonly rounds?: number;
  readonly minSignalToNoise?: number;
}): Promise<PairedAbbaSummary> {
  const roundCount = options.rounds ?? DEFAULT_PAIRED_ABBA_ROUNDS;
  if (!Number.isInteger(roundCount) || roundCount < 1 || roundCount > MAX_PAIRED_ABBA_ROUNDS) {
    throw new Error(`rounds must be an integer between 1 and ${MAX_PAIRED_ABBA_ROUNDS}`);
  }
  const minSnr = options.minSignalToNoise ?? 1.5;
  if (!Number.isFinite(minSnr) || minSnr < 0) {
    throw new Error("minSignalToNoise must be a non-negative finite number");
  }

  const rounds: PairedAbbaRound[] = [];
  const allA: number[] = [];
  const allB: number[] = [];
  const signedDeltas: number[] = [];

  for (let i = 0; i < roundCount; i++) {
    const a1 = assertFiniteSample(await options.measureBaseline(), `ABBA round ${i + 1} A1`);
    const b1 = assertFiniteSample(await options.measureCandidate(), `ABBA round ${i + 1} B1`);
    const b2 = assertFiniteSample(await options.measureCandidate(), `ABBA round ${i + 1} B2`);
    const a2 = assertFiniteSample(await options.measureBaseline(), `ABBA round ${i + 1} A2`);
    const meanA = (a1 + a2) / 2;
    const meanB = (b1 + b2) / 2;
    const rawDelta = meanB - meanA;
    const signedImprovement = options.higherIsBetter ? rawDelta : -rawDelta;
    allA.push(a1, a2);
    allB.push(b1, b2);
    signedDeltas.push(signedImprovement);
    rounds.push({
      round_index: i,
      order: ["A", "B", "B", "A"],
      a1,
      b1,
      b2,
      a2,
      mean_a: meanA,
      mean_b: meanB,
      signed_improvement: signedImprovement,
    });
  }

  const meanA = allA.reduce((acc, v) => acc + v, 0) / allA.length;
  const meanB = allB.reduce((acc, v) => acc + v, 0) / allB.length;
  const meanImprovement = signedDeltas.reduce((acc, v) => acc + v, 0) / signedDeltas.length;
  const denom = relativeDenominator(meanA);
  const relativeImprovement = meanImprovement / denom;
  const roundStddev = sampleStddev(signedDeltas);

  // Within-pair symmetric spread estimates uncancelled non-linear jitter inside each ABBA block.
  const withinPairNoise =
    rounds.reduce((acc, r) => acc + Math.abs((r.b1 - r.b2) - (r.a1 - r.a2)) / 2, 0) / rounds.length;
  const pooledRelativeVariance = Math.max(roundStddev, withinPairNoise) / denom;

  let confidenceMargin: number;
  if (roundCount >= 2) {
    const se = roundStddev / Math.sqrt(roundCount);
    confidenceMargin = Math.max(tCritical95(roundCount - 1) * se, withinPairNoise * minSnr * 0.5);
  } else {
    confidenceMargin = withinPairNoise * minSnr;
  }

  const positiveRounds = signedDeltas.filter((d) => d > 0).length;
  const negativeRounds = signedDeltas.filter((d) => d < 0).length;
  const allAgree = positiveRounds === roundCount || negativeRounds === roundCount;

  let verdict: PairedAbbaVerdict;
  if (Math.abs(meanImprovement) <= 1e-12) {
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
    mean_b: meanB,
    mean_improvement: meanImprovement,
    relative_improvement: relativeImprovement,
    round_stddev: roundStddev,
    confidence_margin: confidenceMargin,
    pooled_relative_variance: pooledRelativeVariance,
    all_rounds_agree_direction: allAgree,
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
  const varianceThreshold = options.varianceThreshold ?? DEFAULT_PAIRED_ABBA_VARIANCE_THRESHOLD;
  const minSnr = options.minSignalToNoise ?? 1.5;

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
      rounds: options.rounds,
      minSignalToNoise: minSnr,
    });
    candidateValue = abbaSummary.mean_b;
    baselineValue = abbaSummary.mean_a;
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
      verdict = "improved";
    }
  } else {
    // Auto-escalated mode: probe baseline jitter when baseline is supplied.
    if (options.measureBaseline) {
      varianceProbe = await probeBaselineVariance(options.measureBaseline, varianceThreshold);
      if (varianceProbe.exceeded_threshold) {
        executedStrategy = "paired_abba";
        escalatedFromSingleShot = true;
        escalationReason = `baseline_relative_spread (${varianceProbe.relative_spread.toFixed(4)}) exceeded variance_threshold (${varianceThreshold})`;
        abbaSummary = await runPairedAbbaRounds({
          measureBaseline: options.measureBaseline,
          measureCandidate: options.measureCandidate,
          higherIsBetter: options.higherIsBetter,
          rounds: options.rounds,
          minSignalToNoise: minSnr,
        });
        candidateValue = abbaSummary.mean_b;
        baselineValue = abbaSummary.mean_a;
        signedImprovement = abbaSummary.mean_improvement;
        relativeImprovement = abbaSummary.relative_improvement;
        verdict = abbaSummary.verdict;
      } else {
        // Low baseline jitter: try fast single-shot candidate first; if delta sits inside
        // observed baseline jitter noise floor, auto-escalate to paired_abba!
        const singleCandidate = assertFiniteSample(
          await options.measureCandidate(),
          "auto single_shot candidate",
        );
        const rawDelta = singleCandidate - varianceProbe.mean;
        const singleSigned = options.higherIsBetter ? rawDelta : -rawDelta;
        const singleRelative = Math.abs(singleSigned) / relativeDenominator(varianceProbe.mean);
        if (
          varianceProbe.relative_spread > 0 &&
          singleRelative <= varianceProbe.relative_spread * minSnr
        ) {
          executedStrategy = "paired_abba";
          escalatedFromSingleShot = true;
          escalationReason = `single_shot_delta (${singleRelative.toFixed(4)}) within baseline jitter noise floor (${(varianceProbe.relative_spread * minSnr).toFixed(4)})`;
          abbaSummary = await runPairedAbbaRounds({
            measureBaseline: options.measureBaseline,
            measureCandidate: options.measureCandidate,
            higherIsBetter: options.higherIsBetter,
            rounds: options.rounds,
            minSignalToNoise: minSnr,
          });
          candidateValue = abbaSummary.mean_b;
          baselineValue = abbaSummary.mean_a;
          signedImprovement = abbaSummary.mean_improvement;
          relativeImprovement = abbaSummary.relative_improvement;
          verdict = abbaSummary.verdict;
        } else {
          executedStrategy = "single_shot";
          candidateValue = singleCandidate;
          baselineValue = varianceProbe.mean;
          signedImprovement = singleSigned;
          relativeImprovement = singleSigned / relativeDenominator(varianceProbe.mean);
          verdict =
            Math.abs(singleSigned) <= 1e-12
              ? "inconclusive_noise"
              : singleSigned > 0
                ? "improved"
                : "regressed";
        }
      }
    } else {
      executedStrategy = "single_shot";
      candidateValue = assertFiniteSample(
        await options.measureCandidate(),
        "auto single_shot candidate",
      );
      verdict = "improved";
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
