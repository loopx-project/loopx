import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  type JsonObject,
} from "../runtime_decode.ts";
import { classifyPrReviewRiskLane } from "./pr_review_approval_closeout.ts";

export const SDLC_ANTI_ENTROPY_SHADOW_SCHEMA_VERSION = "sdlc_anti_entropy_shadow_verdict_v0";

// Local scope: S1 observe-only shadow pilot verdict & diff-scope vocabulary.
const ALLOWED_MODES = new Set(["observe"]);
const CODE_EXTENSIONS = [
  ".ts", ".tsx", ".js", ".mjs", ".cjs", ".py", ".go", ".rs", ".java", ".kt", ".sh",
];
const DOC_EXTENSIONS = [".md", ".rst", ".txt", ".adoc"];

export interface ShadowDiffFile {
  readonly path: string;
  readonly previous_path?: string;
  readonly additions: number;
  readonly deletions: number;
  readonly status?: string;
}

export interface DiffScopeBucket {
  files: number;
  additions: number;
  deletions: number;
  net_additions: number;
}

export interface ShadowFinding {
  readonly rule_id: string;
  readonly category: string;
  readonly severity: "advisory";
  readonly blocking: false;
  readonly message: string;
  readonly paths?: readonly string[];
}

export interface ShadowDetectorContext {
  readonly files: readonly ShadowDiffFile[];
  readonly risk_lane: JsonObject;
  readonly diff_scope: Record<string, DiffScopeBucket>;
}

export interface ShadowDetector {
  readonly id: string;
  readonly run: (context: ShadowDetectorContext) => readonly ShadowFinding[];
}

export function normalizeShadowPath(raw: string): string {
  let normalized = raw.trim().replaceAll("\\", "/");
  while (normalized.startsWith("./")) normalized = normalized.slice(2);
  while (normalized.startsWith("/")) normalized = normalized.slice(1);
  return normalized;
}

function classifyDiffPathCategory(normalizedPath: string): "test_only" | "docs_only" | "production_only" | "other_only" {
  const lower = normalizedPath.toLowerCase();
  const slashIdx = lower.lastIndexOf("/");
  const base = slashIdx >= 0 ? lower.slice(slashIdx + 1) : lower;
  if (
    lower.startsWith("tests/") || lower.startsWith("test/")
    || lower.includes("/tests/") || lower.includes("/__tests__/")
    || base.startsWith("test_")
    || base.endsWith("_test.py") || base.endsWith(".test.ts") || base.endsWith(".test.tsx")
    || base.endsWith(".spec.ts") || base.endsWith(".spec.tsx") || base.endsWith(".spec.mjs")
  ) {
    return "test_only";
  }
  if (lower.startsWith("docs/") || DOC_EXTENSIONS.some((ext) => lower.endsWith(ext))) {
    return "docs_only";
  }
  if (CODE_EXTENSIONS.some((ext) => lower.endsWith(ext))) {
    return "production_only";
  }
  return "other_only";
}

function emptyBucket(): DiffScopeBucket {
  return { files: 0, additions: 0, deletions: 0, net_additions: 0 };
}

function addToBucket(bucket: DiffScopeBucket, additions: number, deletions: number): void {
  bucket.files += 1;
  bucket.additions += additions;
  bucket.deletions += deletions;
  bucket.net_additions += additions - deletions;
}

function requireNonNegativeInt(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new EffectRuntimeRequestError(`${label} must be a non-negative integer`);
  }
  return value;
}

function decodeDiffFiles(raw: unknown): ShadowDiffFile[] {
  if (!Array.isArray(raw)) {
    throw new EffectRuntimeRequestError("files must be an array");
  }
  return raw.map((entry, idx) => {
    const obj = requireJsonObject(entry, `files[${idx}]`);
    if (typeof obj.path !== "string" || obj.path.trim() === "") {
      throw new EffectRuntimeRequestError(`files[${idx}].path must be a non-empty string`);
    }
    const normalizedPath = normalizeShadowPath(obj.path);
    if (normalizedPath === "") {
      throw new EffectRuntimeRequestError(`files[${idx}].path must be a non-empty string`);
    }
    let previousPath: string | undefined;
    if (obj.previous_path !== undefined && obj.previous_path !== null) {
      if (typeof obj.previous_path !== "string") {
        throw new EffectRuntimeRequestError(`files[${idx}].previous_path must be a string`);
      }
      const normPrev = normalizeShadowPath(obj.previous_path);
      if (normPrev !== "") previousPath = normPrev;
    }
    const additions = obj.additions === undefined ? 0 : requireNonNegativeInt(obj.additions, `files[${idx}].additions`);
    const deletions = obj.deletions === undefined ? 0 : requireNonNegativeInt(obj.deletions, `files[${idx}].deletions`);
    let status: string | undefined;
    if (obj.status !== undefined && obj.status !== null) {
      if (typeof obj.status !== "string") {
        throw new EffectRuntimeRequestError(`files[${idx}].status must be a string`);
      }
      status = obj.status.trim() || undefined;
    }
    return {
      path: normalizedPath,
      ...(previousPath !== undefined ? { previous_path: previousPath } : {}),
      additions,
      deletions,
      ...(status !== undefined ? { status } : {}),
    };
  });
}

export function runFaultIsolatedDetectors(
  detectors: readonly ShadowDetector[],
  context: ShadowDetectorContext,
): { findings: ShadowFinding[]; detector_errors: Array<{ detector_id: string; error: string }> } {
  const findings: ShadowFinding[] = [];
  const detectorErrors: Array<{ detector_id: string; error: string }> = [];
  for (const detector of detectors) {
    try {
      for (const finding of detector.run(context)) {
        findings.push({
          ...finding,
          severity: "advisory",
          blocking: false,
        });
      }
    } catch (err) {
      detectorErrors.push({
        detector_id: detector.id,
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }
  return { findings, detector_errors: detectorErrors };
}

/** Observe-only TS SDLC anti-entropy shadow pilot evaluator (S1 vertical loop). */
export function evaluateSdlcAntiEntropyShadowPilot(
  value: unknown,
  extraDetectors: readonly ShadowDetector[] = [],
): JsonObject {
  const request = requireJsonObject(value, "SDLC anti-entropy shadow pilot request");

  const mode = request.mode === undefined ? "observe" : request.mode;
  if (typeof mode !== "string" || !ALLOWED_MODES.has(mode)) {
    throw new EffectRuntimeRequestError(
      `SDLC anti-entropy shadow pilot is observe-only; unsupported mode: ${String(mode)}`,
    );
  }

  const files = decodeDiffFiles(request.files);
  const diffScope: Record<string, DiffScopeBucket> = {
    whole_pr: emptyBucket(),
    production_only: emptyBucket(),
    test_only: emptyBucket(),
    docs_only: emptyBucket(),
    other_only: emptyBucket(),
  };
  const pathSet = new Set<string>();
  const previousPathSet = new Set<string>();

  for (const file of files) {
    addToBucket(diffScope.whole_pr, file.additions, file.deletions);
    addToBucket(diffScope[classifyDiffPathCategory(file.path)], file.additions, file.deletions);
    pathSet.add(file.path);
    if (file.previous_path !== undefined) {
      previousPathSet.add(file.previous_path);
    }
  }

  const overlapObservationStatus =
    typeof request.overlap_observation_status === "string"
      ? request.overlap_observation_status
      : undefined;
  const riskLane = classifyPrReviewRiskLane({
    changed_files: files.length,
    additions: diffScope.whole_pr.additions,
    deletions: diffScope.whole_pr.deletions,
    paths: Array.from(pathSet),
    previous_paths: Array.from(previousPathSet),
    in_flight_overlaps: Array.isArray(request.in_flight_overlaps) ? request.in_flight_overlaps : [],
    escalation_texts: Array.isArray(request.escalation_texts) ? request.escalation_texts : [],
    ...(overlapObservationStatus !== undefined
      ? { overlap_observation_status: overlapObservationStatus }
      : {}),
  });

  const detectorResult = runFaultIsolatedDetectors(extraDetectors, {
    files,
    risk_lane: riskLane,
    diff_scope: diffScope,
  });

  const notMeasured = [
    "architecture_boundaries_manifest",
    "retirement_registry_manifest",
    "python_oracle_evidence",
    "semantic_reviewer",
    ...detectorResult.detector_errors.map((err) => `detector:${err.detector_id}`),
  ];

  const isFastLane = riskLane.risk_lane === "fast_lane";
  const verdict = detectorResult.detector_errors.length > 0
    ? "NOT_MEASURED"
    : detectorResult.findings.length > 0 ? "ADVISORY_FINDINGS" : "CLEAN";

  return {
    schema_version: SDLC_ANTI_ENTROPY_SHADOW_SCHEMA_VERSION,
    mode: "observe",
    shadow: true,
    blocking: false,
    verdict,
    risk_lane: riskLane,
    diff_scope: diffScope,
    findings: detectorResult.findings,
    detector_errors: detectorResult.detector_errors,
    not_measured: notMeasured,
    telemetry: {
      // Wall-clock latency stays out of this verdict so reports and queue rows
      // that embed it remain deterministic across identical evaluations.
      l1_tokens: 0,
      l2_invoked: false,
      l2_latency_ms: 0,
      l2_tokens_in: 0,
      l2_tokens_out: 0,
      model_review_skipped_for_fast_lane: isFastLane,
    },
  };
}
