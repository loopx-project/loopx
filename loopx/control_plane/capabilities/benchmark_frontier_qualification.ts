/**
 * Stage-1D Frontier-Model Routing Guard, AcceptanceTree MetricNode Efficiency
 * Receipt Builder, and Stage-2 Clean-Slate Cold-Start Readiness Auditor.
 *
 * Aligns with Goal-scoped `AcceptanceTree` (`GateNode` + `MetricNode`) global
 * meta-invariant `M1` and Two-Stage Clean-Slate Qualification:
 * 1. Hard-blocks systems-level (`systems_reasoning`), multi-hop CLI composition
 *    (`multi_hop_cli`), and autonomous `AcceptanceTree` evolution workloads from
 *    routing or silently falling back to legacy `1017` / `seed-1.6`, sub-frontier
 *    lightweight tiers (`lite`/`mini`/`nano`/`turbo`/`haiku`), regressed
 *    `deepseek-v4-pro`, or missing/sub-high reasoning effort.
 * 2. Projects single-evaluation CLI step count, token consumption (including KV
 *    cache hit breakdown), and wall duration into a content-addressed
 *    `MetricNode` efficiency receipt (`MetricTrajectoryPoint`-compatible) that
 *    requires complete passing `GateNode` evidence for the current candidate and
 *    current acceptance basis before promotion, leaving failed, missing, unknown,
 *    or basis-mismatched readings `diagnostic_only`.
 * 3. Audits Stage-2 zero-state session readiness against both workspace cleanliness
 *    and live runtime Stage-1 primitive availability (`AcceptanceTree` & `LeafRunner`).
 */

import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { canonicalAuthoritySha256 } from "../coordination/authority_store_codec.ts";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireBoolean,
  requireJsonObject,
  requireNonEmptyString,
  requireStringLiteral,
} from "../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";

export const BENCHMARK_FRONTIER_QUALIFICATION_SCHEMA =
  "loopx_frontier_model_qualification_v0" as const;
export const ACCEPTANCE_METRIC_EFFICIENCY_RECEIPT_SCHEMA =
  "loopx_acceptance_metric_efficiency_receipt_v0" as const;
export const STAGE2_CLEAN_SLATE_READINESS_SCHEMA =
  "loopx_stage2_clean_slate_readiness_v0" as const;
export const STAGE2_PRIMITIVE_FRICTION_TEMPLATE_SCHEMA =
  "loopx_stage2_primitive_friction_v0" as const;

export const EVALUATION_WORKLOAD_CLASSES = [
  "systems_reasoning",
  "multi_hop_cli",
  "autonomous_acceptance_evolution",
  "routine_smoke",
] as const;
export type EvaluationWorkloadClass = (typeof EVALUATION_WORKLOAD_CLASSES)[number];

export const MODEL_ROUTE_SOURCES = [
  "explicit",
  "env_default",
  "implicit_fallback",
] as const;
export type ModelRouteSource = (typeof MODEL_ROUTE_SOURCES)[number];

export const METRIC_RUNNER_STRATEGIES = ["single_shot", "paired_abba"] as const;
export type MetricRunnerStrategy = (typeof METRIC_RUNNER_STRATEGIES)[number];

export const METRIC_POINT_STATUSES = [
  "promoted",
  "regressed",
  "diagnostic_only",
] as const;
export type MetricPointStatus = (typeof METRIC_POINT_STATUSES)[number];

const GATE_EVALUATION_VERDICTS = ["passed", "failed", "unverified"] as const;
type GateEvaluationVerdict = (typeof GATE_EVALUATION_VERDICTS)[number];

type PrerequisiteInventoryState =
  | "unverified"
  | "verified_empty"
  | "verified_non_empty";

const STAGE1_PRIMITIVE_STATES = ["verified", "missing", "unknown"] as const;
type Stage1PrimitiveState = (typeof STAGE1_PRIMITIVE_STATES)[number];

const STAGE1_PRIMITIVE_KEYS = [
  "acceptance_tree_fusion",
  "paired_abba_runner",
  "out_of_tree_holdout_seal",
  "metric_efficiency_receipt",
] as const;
type Stage1PrimitiveKey = (typeof STAGE1_PRIMITIVE_KEYS)[number];

const FRONTIER_REQUIRED_WORKLOADS = new Set<EvaluationWorkloadClass>([
  "systems_reasoning",
  "multi_hop_cli",
  "autonomous_acceptance_evolution",
]);

const QUALIFIED_FRONTIER_REASONING_EFFORTS = new Set<string>([
  "high",
  "xhigh",
  "max",
]);

const MODEL_TOKEN_PATTERN = /^[A-Za-z0-9._:/@-]{1,128}$/;
const COMPACT_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

const LEGACY_1017_PATTERNS: readonly RegExp[] = [
  /(?:^|[-_./:])(?:25)?1017(?:$|[-_./:])/i,
  /(?:^|\/)(?:doubao-)?seed-1[.-]6(?:$|[-_.])/i,
];

const SUB_FRONTIER_TIER_PATTERN =
  /(?:^|[-_./:])(?:lite|mini|nano|turbo|haiku|small|free)(?:$|[-_./:])/i;

const GEMINI_FLASH_SUB_FRONTIER_PATTERN =
  /(?:^|\/)gemini-[a-z0-9.-]*-flash(?:$|[-_.])/i;

const REGRESSED_V4_PRO_PATTERN =
  /(?:^|\/)deepseek-v4-pro(?:$|[-_.])/i;

const OPENAI_FRONTIER_SLUGS = new Set([
  "gpt-6.2-sol",
  "gpt-6.2-astra",
  "gpt-6.1-sol",
  "gpt-6.1-terra",
  "gpt-6-sol",
  "gpt-6-astra",
  "gpt-5.6-sol",
  "o3",
  "o3-pro",
]);

const FRONTIER_FAMILY_MATCHERS: ReadonlyArray<{
  readonly family: string;
  readonly matches: (bareSlug: string) => boolean;
}> = [
  {
    family: "openai_frontier",
    matches: (slug) => OPENAI_FRONTIER_SLUGS.has(slug),
  },
  {
    family: "anthropic_frontier",
    matches: (slug) =>
      /^claude-(?:opus-4|sonnet-4|4-(?:opus|sonnet))(?:$|[-_.])/.test(slug),
  },
  {
    family: "deepseek_frontier",
    matches: (slug) =>
      /^deepseek-(?:r1|v4[.-]1)(?:$|[-_.])/.test(slug),
  },
  {
    family: "doubao_frontier",
    matches: (slug) =>
      slug === "doubao-seed-evolving" ||
      /^doubao-seed-2[.-]1-pro(?:$|[-_.])/.test(slug),
  },
  {
    family: "google_frontier",
    matches: (slug) =>
      /^gemini-(?:2\.5-pro|3(?:\.\d+)?-pro|4(?:[.-][a-z0-9]+)*)(?:$|[-_.])/.test(
        slug,
      ) && !/(?:^|[-_.])(?:flash|lite|nano)(?:$|[-_.])/.test(slug),
  },
];

function validateModelToken(value: unknown, label: string): string {
  const cleaned = requireNonEmptyString(value, label).trim();
  if (
    cleaned.includes("..") ||
    cleaned.includes("\\") ||
    cleaned.startsWith("/") ||
    !MODEL_TOKEN_PATTERN.test(cleaned)
  ) {
    throw new EffectRuntimeRequestError(`${label} must be a valid model identifier`);
  }
  return cleaned;
}

function validateCompactId(value: unknown, label: string): string {
  const cleaned = requireNonEmptyString(value, label).trim();
  if (!COMPACT_ID_PATTERN.test(cleaned)) {
    throw new EffectRuntimeRequestError(`${label} must be a compact identifier`);
  }
  return cleaned;
}

function optionalTrimmedString(value: unknown, label: string): string | null {
  if (value === undefined || value === null) return null;
  const cleaned = requireNonEmptyString(value, label).trim();
  if (!cleaned) {
    throw new EffectRuntimeRequestError(`${label} must not be empty`);
  }
  return cleaned;
}

function validateIsoTimestamp(value: unknown, label: string): string {
  const text = requireNonEmptyString(value, label).trim();
  if (parseTodoTimestampMicros(text, true) === null) {
    throw new EffectRuntimeRequestError(
      `${label} must be an ISO-8601 timestamp with timezone`,
    );
  }
  return text;
}

function requireNonNegativeSafeInt(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    throw new EffectRuntimeRequestError(
      `${label} must be a non-negative safe integer`,
    );
  }
  return value;
}

function requireFiniteNumber(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new EffectRuntimeRequestError(`${label} must be a finite number`);
  }
  return value;
}

function requireNonNegativeFinite(value: unknown, label: string): number {
  const num = requireFiniteNumber(value, label);
  if (num < 0) {
    throw new EffectRuntimeRequestError(`${label} must be non-negative`);
  }
  return num;
}

function optionalStringArray(value: unknown, label: string): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an array of strings`);
  }
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of value) {
    const text = requireNonEmptyString(item, label).trim();
    if (!seen.has(text)) {
      seen.add(text);
      out.push(text);
    }
  }
  return out;
}

function bareModelSlug(modelId: string): string {
  const lowered = modelId.toLowerCase();
  const slashIdx = lowered.lastIndexOf("/");
  return slashIdx >= 0 ? lowered.slice(slashIdx + 1) : lowered;
}

function matchesAnyPattern(tokens: readonly string[], patterns: readonly RegExp[]): boolean {
  return tokens.some((tok) => patterns.some((re) => re.test(tok)));
}

export function qualifyFrontierModelRoute(value: unknown): JsonObject {
  const request = requireJsonObject(value, "frontier model qualification");
  const modelId = validateModelToken(request.model_id, "model_id");
  const underlyingModel =
    request.underlying_model === undefined || request.underlying_model === null
      ? null
      : validateModelToken(request.underlying_model, "underlying_model");
  const workloadClass = requireStringLiteral(
    request.workload_class ?? "systems_reasoning",
    EVALUATION_WORKLOAD_CLASSES,
    "workload_class",
  );
  const modelSource = requireStringLiteral(
    request.model_source ?? "explicit",
    MODEL_ROUTE_SOURCES,
    "model_source",
  );
  const effort =
    request.effort === undefined || request.effort === null
      ? null
      : requireNonEmptyString(request.effort, "effort").trim().toLowerCase();
  const requireFrontier =
    request.require_frontier === undefined
      ? FRONTIER_REQUIRED_WORKLOADS.has(workloadClass)
      : requireBoolean(request.require_frontier, "require_frontier");
  const requireHighEffort =
    request.require_high_effort === undefined
      ? requireFrontier
      : requireBoolean(request.require_high_effort, "require_high_effort");

  const allowlistRaw = optionalStringArray(
    request.explicit_frontier_allowlist,
    "explicit_frontier_allowlist",
  );
  const explicitAllowlist = new Set(
    allowlistRaw.map((entry) => validateModelToken(entry, "explicit_frontier_allowlist").toLowerCase()),
  );

  const inspectedTokens = [
    modelId.toLowerCase(),
    bareModelSlug(modelId),
    ...(underlyingModel
      ? [underlyingModel.toLowerCase(), bareModelSlug(underlyingModel)]
      : []),
  ];

  const deny = (rejectionCode: string, reason: string): JsonObject => ({
    schema_version: BENCHMARK_FRONTIER_QUALIFICATION_SCHEMA,
    qualified: false,
    model_id: modelId,
    underlying_model: underlyingModel,
    workload_class: workloadClass,
    model_source: modelSource,
    effort,
    require_frontier: requireFrontier,
    require_high_effort: requireHighEffort,
    frontier_family: null,
    rejection_code: rejectionCode,
    reason,
  });

  // Unconditional block against legacy 1017 / Seed-1.6 weak evaluation fallbacks.
  if (matchesAnyPattern(inspectedTokens, LEGACY_1017_PATTERNS)) {
    return deny(
      "legacy_1017_weak_model_forbidden",
      "Legacy 1017 / Seed-1.6 weak models distort systems and multi-hop CLI evaluation conclusions and are hard-blocked.",
    );
  }

  if (requireFrontier && modelSource === "implicit_fallback") {
    return deny(
      "implicit_model_fallback_forbidden",
      "Frontier evaluation and autonomous AcceptanceTree evolution require an explicit model route, never an implicit fallback.",
    );
  }

  if (
    requireFrontier &&
    inspectedTokens.some(
      (tok) =>
        SUB_FRONTIER_TIER_PATTERN.test(tok) ||
        GEMINI_FLASH_SUB_FRONTIER_PATTERN.test(tok),
    )
  ) {
    return deny(
      "sub_frontier_tier_forbidden",
      "Sub-frontier lightweight tiers (lite/mini/nano/turbo/haiku/gemini-flash/small/free) are forbidden on frontier evaluation workloads.",
    );
  }

  if (requireFrontier && inspectedTokens.some((tok) => REGRESSED_V4_PRO_PATTERN.test(tok))) {
    return deny(
      "regressed_v4_pro_model_forbidden",
      "deepseek-v4-pro is blocked on frontier workloads due to regressed reasoning/coding capability relative to calibrated frontier tiers.",
    );
  }

  const candidateBareSlugs = [
    bareModelSlug(modelId),
    ...(underlyingModel ? [bareModelSlug(underlyingModel)] : []),
  ];
  let matchedFamily: string | null = null;
  for (const slug of candidateBareSlugs) {
    for (const matcher of FRONTIER_FAMILY_MATCHERS) {
      if (matcher.matches(slug)) {
        matchedFamily = matcher.family;
        break;
      }
    }
    if (matchedFamily !== null) break;
  }
  if (
    matchedFamily === null &&
    inspectedTokens.some((tok) => explicitAllowlist.has(tok))
  ) {
    matchedFamily = "explicit_allowlist";
  }

  if (requireFrontier && matchedFamily === null) {
    return deny(
      "unrecognized_non_frontier_model",
      `Model '${modelId}' is not in the qualified frontier reasoning catalog for workload '${workloadClass}'.`,
    );
  }

  // Uniform high-reasoning effort enforcement across all frontier workloads
  // (`systems_reasoning`, `multi_hop_cli`, `autonomous_acceptance_evolution`).
  if (requireFrontier || requireHighEffort) {
    if (effort === null) {
      return deny(
        "missing_frontier_reasoning_effort",
        `Workload '${workloadClass}' requires explicit high/xhigh/max reasoning effort; none was supplied.`,
      );
    }
    if (!QUALIFIED_FRONTIER_REASONING_EFFORTS.has(effort)) {
      return deny(
        "insufficient_reasoning_effort",
        `Workload '${workloadClass}' requires high/xhigh/max reasoning effort, got '${effort}'.`,
      );
    }
  }

  return {
    schema_version: BENCHMARK_FRONTIER_QUALIFICATION_SCHEMA,
    qualified: true,
    model_id: modelId,
    underlying_model: underlyingModel,
    workload_class: workloadClass,
    model_source: modelSource,
    effort,
    require_frontier: requireFrontier,
    require_high_effort: requireHighEffort,
    frontier_family: matchedFamily ?? "routine_smoke_unrestricted",
    rejection_code: null,
    reason: "Model route satisfies frontier qualification policy.",
  };
}

interface NormalizedGateEvaluation {
  readonly gate_id: string;
  readonly verdict: GateEvaluationVerdict;
  readonly candidate_ref: string | null;
  readonly acceptance_basis_ref: string | null;
}

function parseGateEvaluations(value: unknown): NormalizedGateEvaluation[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError("gate_evaluations must be an array");
  }
  return value.map((item, idx) => {
    const obj = requireJsonObject(item, `gate_evaluations[${idx}]`);
    const gateId = validateCompactId(obj.gate_id, `gate_evaluations[${idx}].gate_id`);
    const verdict = requireStringLiteral(
      obj.verdict,
      GATE_EVALUATION_VERDICTS,
      `gate_evaluations[${idx}].verdict`,
    );
    const candidateRef = optionalTrimmedString(
      obj.candidate_ref,
      `gate_evaluations[${idx}].candidate_ref`,
    );
    const acceptanceBasisRef = optionalTrimmedString(
      obj.acceptance_basis_ref,
      `gate_evaluations[${idx}].acceptance_basis_ref`,
    );
    return {
      gate_id: gateId,
      verdict,
      candidate_ref: candidateRef,
      acceptance_basis_ref: acceptanceBasisRef,
    };
  });
}

export function buildAcceptanceMetricEfficiencyReceipt(value: unknown): JsonObject {
  const request = requireJsonObject(value, "AcceptanceTree MetricNode efficiency receipt");
  const metricNodeId = validateCompactId(request.metric_node_id, "metric_node_id");
  const metric = validateCompactId(request.metric, "metric");
  const unit = requireNonEmptyString(request.unit, "unit").trim();
  const higherIsBetter = requireBoolean(request.higher_is_better, "higher_is_better");
  const turnIndex = requireNonNegativeSafeInt(request.turn_index, "turn_index");
  const candidateRef = requireNonEmptyString(request.candidate_ref, "candidate_ref").trim();
  const requestedBasisRef = optionalTrimmedString(
    request.acceptance_basis_ref,
    "acceptance_basis_ref",
  );
  const measuredValue = requireFiniteNumber(request.value, "value");
  const runnerStrategy = requireStringLiteral(
    request.runner_strategy ?? "single_shot",
    METRIC_RUNNER_STRATEGIES,
    "runner_strategy",
  );
  const relativeVariance =
    request.relative_variance === undefined || request.relative_variance === null
      ? null
      : requireNonNegativeFinite(request.relative_variance, "relative_variance");
  const callerPrereqIds = optionalStringArray(
    request.prerequisite_gate_ids,
    "prerequisite_gate_ids",
  ).map((id) => validateCompactId(id, "prerequisite_gate_ids"));
  const confirmedEmptyPrereqs =
    request.no_prerequisite_gates === undefined || request.no_prerequisite_gates === null
      ? false
      : requireBoolean(request.no_prerequisite_gates, "no_prerequisite_gates");
  if (confirmedEmptyPrereqs && callerPrereqIds.length > 0) {
    throw new EffectRuntimeRequestError(
      "no_prerequisite_gates cannot be combined with non-empty prerequisite_gate_ids",
    );
  }
  const explicitFailingGateIds = optionalStringArray(
    request.failing_gate_ids,
    "failing_gate_ids",
  ).map((id) => validateCompactId(id, "failing_gate_ids"));
  const callerGateEvaluations = parseGateEvaluations(request.gate_evaluations);

  let prerequisiteGateIds: string[] = callerPrereqIds;
  let prerequisiteInventoryState: PrerequisiteInventoryState;
  let treeDigest: string | null = null;
  const treeDerivedEvaluations: NormalizedGateEvaluation[] = [];

  if (request.acceptance_tree !== undefined && request.acceptance_tree !== null) {
    const rawTree = requireJsonObject(request.acceptance_tree, "acceptance_tree");
    const treeObj =
      rawTree.tree !== undefined &&
      rawTree.tree !== null &&
      typeof rawTree.tree === "object" &&
      !Array.isArray(rawTree.tree)
        ? (rawTree.tree as JsonObject)
        : rawTree;
    treeDigest = optionalTrimmedString(
      treeObj.digest ?? treeObj.basis_digest ?? null,
      "acceptance_tree.digest",
    );

    let matchedMetricNode: JsonObject | null = null;
    if (Array.isArray(treeObj.metrics)) {
      for (const entry of treeObj.metrics) {
        if (
          entry !== null &&
          typeof entry === "object" &&
          !Array.isArray(entry) &&
          (entry as JsonObject).id === metricNodeId
        ) {
          matchedMetricNode = entry as JsonObject;
          break;
        }
      }
    }

    if (
      matchedMetricNode !== null &&
      Array.isArray(matchedMetricNode.prerequisite_gate_ids)
    ) {
      const treePrereqs = optionalStringArray(
        matchedMetricNode.prerequisite_gate_ids,
        "acceptance_tree.metrics[].prerequisite_gate_ids",
      ).map((id) => validateCompactId(id, "prerequisite_gate_ids"));
      if (confirmedEmptyPrereqs && treePrereqs.length > 0) {
        throw new EffectRuntimeRequestError(
          "no_prerequisite_gates contradicts non-empty AcceptanceTree prerequisite_gate_ids",
        );
      }
      prerequisiteGateIds = Array.from(
        new Set<string>([...treePrereqs, ...callerPrereqIds]),
      );
      prerequisiteInventoryState =
        prerequisiteGateIds.length === 0 ? "verified_empty" : "verified_non_empty";
    } else {
      prerequisiteInventoryState = "unverified";
    }

    if (Array.isArray(treeObj.gates)) {
      const callerEvaluatedIds = new Set(
        callerGateEvaluations.map((ev) => ev.gate_id),
      );
      for (let idx = 0; idx < treeObj.gates.length; idx++) {
        const gObj = requireJsonObject(
          treeObj.gates[idx],
          `acceptance_tree.gates[${idx}]`,
        );
        const gId = validateCompactId(
          gObj.id,
          `acceptance_tree.gates[${idx}].id`,
        );
        if (callerEvaluatedIds.has(gId)) {
          continue;
        }
        const gVerdict = requireStringLiteral(
          gObj.verdict ?? "unverified",
          GATE_EVALUATION_VERDICTS,
          `acceptance_tree.gates[${idx}].verdict`,
        );
        const verifiedCandidates = optionalStringArray(
          gObj.verified_candidate_refs,
          `acceptance_tree.gates[${idx}].verified_candidate_refs`,
        );
        const gCandidateRef = verifiedCandidates.includes(candidateRef)
          ? candidateRef
          : optionalTrimmedString(
              gObj.verified_candidate_ref,
              `acceptance_tree.gates[${idx}].verified_candidate_ref`,
            );
        const gBasisRef = optionalTrimmedString(
          gObj.verified_basis_digest,
          `acceptance_tree.gates[${idx}].verified_basis_digest`,
        );
        treeDerivedEvaluations.push({
          gate_id: gId,
          verdict: gVerdict,
          candidate_ref: gCandidateRef,
          acceptance_basis_ref: gBasisRef,
        });
      }
    }
  } else if (callerPrereqIds.length > 0) {
    prerequisiteInventoryState = "verified_non_empty";
  } else if (confirmedEmptyPrereqs) {
    prerequisiteInventoryState = "verified_empty";
  } else {
    prerequisiteInventoryState = "unverified";
  }

  const acceptanceBasisRef = requestedBasisRef ?? treeDigest;
  const gateEvaluations = [...treeDerivedEvaluations, ...callerGateEvaluations];
  const baselineValue =
    request.baseline_value === undefined || request.baseline_value === null
      ? null
      : requireFiniteNumber(request.baseline_value, "baseline_value");
  const previousBestValue =
    request.previous_best_value === undefined || request.previous_best_value === null
      ? null
      : requireFiniteNumber(request.previous_best_value, "previous_best_value");
  const recordedAt = validateIsoTimestamp(request.recorded_at, "recorded_at");

  const effInput = requireJsonObject(request.efficiency, "efficiency");
  const cliSteps = requireNonNegativeSafeInt(effInput.cli_steps, "efficiency.cli_steps");
  const inputTokens = requireNonNegativeSafeInt(
    effInput.input_tokens,
    "efficiency.input_tokens",
  );
  const cachedInputTokens =
    effInput.cached_input_tokens === undefined || effInput.cached_input_tokens === null
      ? 0
      : requireNonNegativeSafeInt(
          effInput.cached_input_tokens,
          "efficiency.cached_input_tokens",
        );
  if (cachedInputTokens > inputTokens) {
    throw new EffectRuntimeRequestError(
      "efficiency.cached_input_tokens cannot exceed efficiency.input_tokens",
    );
  }
  const cacheWriteInputTokens =
    effInput.cache_write_input_tokens === undefined ||
    effInput.cache_write_input_tokens === null
      ? 0
      : requireNonNegativeSafeInt(
          effInput.cache_write_input_tokens,
          "efficiency.cache_write_input_tokens",
        );
  const outputTokens = requireNonNegativeSafeInt(
    effInput.output_tokens,
    "efficiency.output_tokens",
  );
  const reasoningOutputTokens =
    effInput.reasoning_output_tokens === undefined ||
    effInput.reasoning_output_tokens === null
      ? 0
      : requireNonNegativeSafeInt(
          effInput.reasoning_output_tokens,
          "efficiency.reasoning_output_tokens",
        );
  const minTotalTokens = inputTokens + outputTokens;
  const totalTokens =
    effInput.total_tokens === undefined || effInput.total_tokens === null
      ? minTotalTokens
      : requireNonNegativeSafeInt(effInput.total_tokens, "efficiency.total_tokens");
  if (totalTokens < minTotalTokens) {
    throw new EffectRuntimeRequestError(
      "efficiency.total_tokens cannot be smaller than input_tokens + output_tokens",
    );
  }
  const durationMs = requireNonNegativeFinite(
    effInput.duration_ms,
    "efficiency.duration_ms",
  );

  // Global Meta-Invariant M1 + Verify Tree §5 Current-Candidate & Current-Basis Rule:
  // Promotion requires complete passing evidence for every prerequisite gate on the
  // exact same `candidate_ref` and current `acceptance_basis_ref`. Failed, missing,
  // unknown/unverified, or candidate/basis-mismatched gates stay `diagnostic_only`.
  const evalsByGate = new Map<string, NormalizedGateEvaluation[]>();
  for (const ev of gateEvaluations) {
    const bucket = evalsByGate.get(ev.gate_id);
    if (bucket) {
      bucket.push(ev);
    } else {
      evalsByGate.set(ev.gate_id, [ev]);
    }
  }

  const explicitFailedGateSet = new Set<string>(explicitFailingGateIds);
  const scopedBlockingGateIds = Array.from(
    new Set<string>([...prerequisiteGateIds, ...explicitFailingGateIds]),
  );
  const scopedBlockingGateSet = new Set<string>(scopedBlockingGateIds);

  const effectiveFailingGateIds: string[] = [];
  const missingOrUnverifiedGateIds: string[] = [];
  const mismatchedGateIds: string[] = [];
  const verifiedPassedGateIds: string[] = [];

  for (const gateId of scopedBlockingGateIds) {
    const evals = evalsByGate.get(gateId) ?? [];
    if (
      explicitFailedGateSet.has(gateId) ||
      evals.some((ev) => ev.verdict === "failed")
    ) {
      effectiveFailingGateIds.push(gateId);
      continue;
    }
    if (evals.length === 0 || evals.some((ev) => ev.verdict === "unverified")) {
      missingOrUnverifiedGateIds.push(gateId);
      continue;
    }
    const allMatchCurrentCandidateAndBasis =
      acceptanceBasisRef !== null &&
      evals.every(
        (ev) =>
          ev.verdict === "passed" &&
          ev.candidate_ref === candidateRef &&
          ev.acceptance_basis_ref === acceptanceBasisRef,
      );
    if (!allMatchCurrentCandidateAndBasis) {
      mismatchedGateIds.push(gateId);
      continue;
    }
    verifiedPassedGateIds.push(gateId);
  }

  const nonPrerequisiteGateDiagnostics: JsonObject[] = gateEvaluations
    .filter((ev) => !scopedBlockingGateSet.has(ev.gate_id))
    .map((ev) => ({
      gate_id: ev.gate_id,
      verdict: ev.verdict,
      candidate_ref: ev.candidate_ref,
      acceptance_basis_ref: ev.acceptance_basis_ref,
    }));

  const gateHoldReasons: string[] = [];
  if (prerequisiteInventoryState === "unverified") {
    gateHoldReasons.push("prerequisite_gate_inventory_unverified");
  }
  if (acceptanceBasisRef === null) {
    gateHoldReasons.push("missing_acceptance_basis_ref");
  }
  if (
    requestedBasisRef !== null &&
    treeDigest !== null &&
    requestedBasisRef !== treeDigest
  ) {
    gateHoldReasons.push("acceptance_basis_mismatch");
  }
  if (effectiveFailingGateIds.length > 0) {
    gateHoldReasons.push("prerequisite_gate_failed");
  }
  if (missingOrUnverifiedGateIds.length > 0) {
    gateHoldReasons.push("prerequisite_gate_missing_or_unverified");
  }
  if (mismatchedGateIds.length > 0) {
    gateHoldReasons.push("prerequisite_gate_candidate_or_basis_mismatch");
  }

  const verifiedPassedSet = new Set(verifiedPassedGateIds);
  const prerequisiteGatesPassed =
    prerequisiteInventoryState !== "unverified" &&
    gateHoldReasons.length === 0 &&
    prerequisiteGateIds.every((id) => verifiedPassedSet.has(id));

  let status: MetricPointStatus;
  let ratchetEligible: boolean;
  if (!prerequisiteGatesPassed) {
    status = "diagnostic_only";
    ratchetEligible = false;
  } else if (previousBestValue === null) {
    status = "promoted";
    ratchetEligible = true;
  } else {
    const improved = higherIsBetter
      ? measuredValue > previousBestValue
      : measuredValue < previousBestValue;
    status = improved ? "promoted" : "regressed";
    ratchetEligible = improved;
  }

  const uncachedInputTokens = inputTokens - cachedInputTokens;
  const promptCacheHitRatio =
    inputTokens > 0 ? cachedInputTokens / inputTokens : null;
  const tokensPerCliStep = cliSteps > 0 ? totalTokens / cliSteps : null;
  const durationMsPerCliStep = cliSteps > 0 ? durationMs / cliSteps : null;
  const directionalGainVsBaseline =
    baselineValue === null
      ? null
      : higherIsBetter
        ? measuredValue - baselineValue
        : baselineValue - measuredValue;
  const directionalGainPer1kTokens =
    !prerequisiteGatesPassed ||
    directionalGainVsBaseline === null ||
    totalTokens <= 0
      ? null
      : (directionalGainVsBaseline * 1000) / totalTokens;

  const efficiencySummary: JsonObject = {
    cli_steps: cliSteps,
    input_tokens: inputTokens,
    cached_input_tokens: cachedInputTokens,
    uncached_input_tokens: uncachedInputTokens,
    cache_write_input_tokens: cacheWriteInputTokens,
    output_tokens: outputTokens,
    reasoning_output_tokens: reasoningOutputTokens,
    total_tokens: totalTokens,
    duration_ms: durationMs,
    prompt_cache_hit_ratio: promptCacheHitRatio,
    tokens_per_cli_step: tokensPerCliStep,
    duration_ms_per_cli_step: durationMsPerCliStep,
    directional_gain_vs_baseline: directionalGainVsBaseline,
    directional_gain_per_1k_tokens: directionalGainPer1kTokens,
  };

  const trajectoryPoint: JsonObject = {
    turn_index: turnIndex,
    candidate_ref: candidateRef,
    acceptance_basis_ref: acceptanceBasisRef,
    value: measuredValue,
    status,
    relative_variance: relativeVariance,
    runner_strategy: runnerStrategy,
    recorded_at: recordedAt,
    failing_gate_ids: effectiveFailingGateIds,
    unverified_gate_ids: missingOrUnverifiedGateIds,
    mismatched_gate_ids: mismatchedGateIds,
    efficiency: efficiencySummary,
  };

  const bodyWithoutDigest: JsonObject = {
    schema_version: ACCEPTANCE_METRIC_EFFICIENCY_RECEIPT_SCHEMA,
    metric_node_id: metricNodeId,
    metric,
    unit,
    higher_is_better: higherIsBetter,
    acceptance_basis_ref: acceptanceBasisRef,
    prerequisite_inventory_state: prerequisiteInventoryState,
    prerequisite_gate_ids: prerequisiteGateIds,
    verified_passed_gate_ids: verifiedPassedGateIds,
    missing_or_unverified_gate_ids: missingOrUnverifiedGateIds,
    mismatched_gate_ids: mismatchedGateIds,
    non_prerequisite_gate_diagnostics: nonPrerequisiteGateDiagnostics,
    gate_hold_reasons: gateHoldReasons,
    prerequisite_gates_passed: prerequisiteGatesPassed,
    ratchet_eligible: ratchetEligible,
    baseline_value: baselineValue,
    previous_best_value: previousBestValue,
    metric_trajectory_point: trajectoryPoint,
  };

  return {
    ...bodyWithoutDigest,
    receipt_sha256: canonicalAuthoritySha256(bodyWithoutDigest),
  };
}

function defaultControlPlaneRoot(): string {
  return path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
}

function normalizeDeclaredStage1PrimitiveState(
  value: unknown,
  label: string,
): Stage1PrimitiveState {
  if (value === undefined || value === null) {
    return "unknown";
  }
  if (typeof value === "boolean") {
    return value ? "verified" : "missing";
  }
  return requireStringLiteral(value, STAGE1_PRIMITIVE_STATES, label);
}

async function probeRuntimeStage1Primitives(
  controlPlaneRoot: string,
): Promise<Record<Stage1PrimitiveKey, Stage1PrimitiveState>> {
  const resolvedRoot = path.resolve(controlPlaneRoot);
  if (!existsSync(resolvedRoot)) {
    return {
      acceptance_tree_fusion: "unknown",
      paired_abba_runner: "unknown",
      out_of_tree_holdout_seal: "unknown",
      metric_efficiency_receipt: "unknown",
    };
  }

  let acceptanceTreeState: Stage1PrimitiveState = "missing";
  const acceptanceTreePath = path.join(resolvedRoot, "goals", "acceptance_tree.ts");
  if (existsSync(acceptanceTreePath)) {
    try {
      const mod = (await import(pathToFileURL(acceptanceTreePath).href)) as Record<
        string,
        unknown
      >;
      acceptanceTreeState =
        typeof mod.GOAL_ACCEPTANCE_TREE_SCHEMA === "string" &&
        typeof mod.normalizeGateNode === "function"
          ? "verified"
          : "unknown";
    } catch {
      acceptanceTreeState = "unknown";
    }
  }

  let pairedAbbaState: Stage1PrimitiveState = "missing";
  let outOfTreeSealState: Stage1PrimitiveState = "missing";
  const leafRunnerPath = path.join(resolvedRoot, "verify_tree", "leaf_runner.ts");
  if (existsSync(leafRunnerPath)) {
    try {
      const mod = (await import(pathToFileURL(leafRunnerPath).href)) as Record<
        string,
        unknown
      >;
      pairedAbbaState =
        typeof mod.runPairedAbbaLeaf === "function" ? "verified" : "unknown";
      outOfTreeSealState =
        typeof mod.freezeOutOfTreeSealedHoldout === "function"
          ? "verified"
          : "unknown";
    } catch {
      pairedAbbaState = "unknown";
      outOfTreeSealState = "unknown";
    }
  }
  if (pairedAbbaState !== "verified") {
    const pairedAbbaPath = path.join(resolvedRoot, "verify_tree", "paired_abba.ts");
    if (existsSync(pairedAbbaPath)) {
      try {
        const mod = (await import(pathToFileURL(pairedAbbaPath).href)) as Record<
          string,
          unknown
        >;
        pairedAbbaState =
          typeof mod.runAdaptivePairedLeaf === "function" ||
          typeof mod.runPairedAbbaRounds === "function"
            ? "verified"
            : "unknown";
      } catch {
        pairedAbbaState = "unknown";
      }
    }
  }
  if (outOfTreeSealState !== "verified") {
    const outOfTreeSealPath = path.join(
      resolvedRoot,
      "verify_tree",
      "out_of_tree_seal.ts",
    );
    if (existsSync(outOfTreeSealPath)) {
      try {
        const mod = (await import(pathToFileURL(outOfTreeSealPath).href)) as Record<
          string,
          unknown
        >;
        outOfTreeSealState =
          typeof mod.freezeOutOfTreeSeal === "function" ? "verified" : "unknown";
      } catch {
        outOfTreeSealState = "unknown";
      }
    }
  }

  let metricEfficiencyState: Stage1PrimitiveState = "missing";
  const activeRoot = defaultControlPlaneRoot();
  if (resolvedRoot === activeRoot) {
    metricEfficiencyState =
      typeof buildAcceptanceMetricEfficiencyReceipt === "function"
        ? "verified"
        : "unknown";
  } else {
    const frontierQualPath = path.join(
      resolvedRoot,
      "capabilities",
      "benchmark_frontier_qualification.ts",
    );
    if (existsSync(frontierQualPath)) {
      try {
        const mod = (await import(pathToFileURL(frontierQualPath).href)) as Record<
          string,
          unknown
        >;
        metricEfficiencyState =
          typeof mod.buildAcceptanceMetricEfficiencyReceipt === "function"
            ? "verified"
            : "unknown";
      } catch {
        metricEfficiencyState = "unknown";
      }
    }
  }

  return {
    acceptance_tree_fusion: acceptanceTreeState,
    paired_abba_runner: pairedAbbaState,
    out_of_tree_holdout_seal: outOfTreeSealState,
    metric_efficiency_receipt: metricEfficiencyState,
  };
}

export async function auditStage2CleanSlateReadiness(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "Stage-2 clean-slate readiness audit");
  const workloadClass = requireStringLiteral(
    request.workload_class,
    ["systems_reasoning", "multi_hop_cli"] as const,
    "workload_class",
  );
  const goalPrompt = requireNonEmptyString(request.goal_prompt, "goal_prompt").trim();
  const modelQualification = qualifyFrontierModelRoute({
    model_id: request.model_id,
    underlying_model: request.underlying_model ?? null,
    workload_class: workloadClass,
    model_source: request.model_source ?? "explicit",
    effort: request.effort ?? null,
    require_frontier: true,
    explicit_frontier_allowlist: request.explicit_frontier_allowlist ?? [],
  });

  const workspaceObs = requireJsonObject(
    request.workspace_observation,
    "workspace_observation",
  );
  const prebakedScripts = optionalStringArray(
    workspaceObs.prebaked_bespoke_scripts,
    "workspace_observation.prebaked_bespoke_scripts",
  );
  const preseededTreePresent = requireBoolean(
    workspaceObs.preseeded_acceptance_tree_present ?? false,
    "workspace_observation.preseeded_acceptance_tree_present",
  );
  const scanComplete =
    workspaceObs.scan_complete === undefined || workspaceObs.scan_complete === null
      ? false
      : requireBoolean(
          workspaceObs.scan_complete,
          "workspace_observation.scan_complete",
        );
  const scannedFileCount =
    workspaceObs.scanned_file_count === undefined ||
    workspaceObs.scanned_file_count === null
      ? null
      : requireNonNegativeSafeInt(
          workspaceObs.scanned_file_count,
          "workspace_observation.scanned_file_count",
        );
  const maxScanFiles =
    workspaceObs.max_files === undefined || workspaceObs.max_files === null
      ? null
      : requireNonNegativeSafeInt(
          workspaceObs.max_files,
          "workspace_observation.max_files",
        );
  const workspaceClean =
    scanComplete && prebakedScripts.length === 0 && !preseededTreePresent;

  let primitiveStates: Record<Stage1PrimitiveKey, Stage1PrimitiveState>;
  let stage1PrimitivesSource: "runtime_probed" | "caller_declared";
  if (request.stage1_primitives !== undefined && request.stage1_primitives !== null) {
    const rawPrimitives = requireJsonObject(
      request.stage1_primitives,
      "stage1_primitives",
    );
    primitiveStates = {
      acceptance_tree_fusion: normalizeDeclaredStage1PrimitiveState(
        rawPrimitives.acceptance_tree_fusion,
        "stage1_primitives.acceptance_tree_fusion",
      ),
      paired_abba_runner: normalizeDeclaredStage1PrimitiveState(
        rawPrimitives.paired_abba_runner,
        "stage1_primitives.paired_abba_runner",
      ),
      out_of_tree_holdout_seal: normalizeDeclaredStage1PrimitiveState(
        rawPrimitives.out_of_tree_holdout_seal,
        "stage1_primitives.out_of_tree_holdout_seal",
      ),
      metric_efficiency_receipt: normalizeDeclaredStage1PrimitiveState(
        rawPrimitives.metric_efficiency_receipt,
        "stage1_primitives.metric_efficiency_receipt",
      ),
    };
    stage1PrimitivesSource = "caller_declared";
  } else {
    const controlPlaneRoot =
      optionalTrimmedString(
        request.runtime_control_plane_root,
        "runtime_control_plane_root",
      ) ?? defaultControlPlaneRoot();
    primitiveStates = await probeRuntimeStage1Primitives(controlPlaneRoot);
    stage1PrimitivesSource = "runtime_probed";
  }

  const blockingReasons: string[] = [];
  if (modelQualification.qualified !== true) {
    blockingReasons.push(
      `frontier_model_unqualified:${String(modelQualification.rejection_code)}`,
    );
  }
  if (goalPrompt.length > 2000 || goalPrompt.includes("```")) {
    blockingReasons.push("goal_prompt_not_single_paragraph_clean_slate");
  }
  if (prebakedScripts.length > 0) {
    blockingReasons.push("prebaked_bespoke_verify_scripts_present");
  }
  if (preseededTreePresent) {
    blockingReasons.push("preseeded_acceptance_tree_present");
  }
  if (!scanComplete) {
    blockingReasons.push("workspace_scan_incomplete");
  }
  for (const key of STAGE1_PRIMITIVE_KEYS) {
    const state = primitiveStates[key];
    if (state !== "verified") {
      blockingReasons.push(`stage1_primitive_${state}:${key}`);
    }
  }
  const stage1PrimitivesReady = STAGE1_PRIMITIVE_KEYS.every(
    (key) => primitiveStates[key] === "verified",
  );

  return {
    schema_version: STAGE2_CLEAN_SLATE_READINESS_SCHEMA,
    ready: blockingReasons.length === 0,
    workspace_clean: workspaceClean,
    workspace_scan_complete: scanComplete,
    scanned_file_count: scannedFileCount,
    max_scan_files: maxScanFiles,
    stage1_primitives_ready: stage1PrimitivesReady,
    stage1_primitives_source: stage1PrimitivesSource,
    stage1_primitives: primitiveStates,
    workload_class: workloadClass,
    goal_prompt_char_count: goalPrompt.length,
    model_qualification: modelQualification,
    prebaked_bespoke_scripts: prebakedScripts,
    preseeded_acceptance_tree_present: preseededTreePresent,
    blocking_reasons: blockingReasons,
    friction_feedback_template: {
      schema_version: STAGE2_PRIMITIVE_FRICTION_TEMPLATE_SCHEMA,
      workload_class: workloadClass,
      exposed_stage: "turn_1_bootstrap|gate_tightening|metric_measurement|stall_replan",
      observed_friction: "",
      bespoke_workaround_avoided: true,
      proposed_domain_neutral_primitive: "",
      owning_control_plane_surface: "AcceptanceTree|LeafRunner|TurnDriver|ContextPolicy",
    },
  };
}

export async function evaluateBenchmarkFrontierQualification(
  value: unknown,
): Promise<JsonObject> {
  const request = requireJsonObject(value, "benchmark frontier qualification request");
  const operation = requireStringLiteral(
    request.operation,
    [
      "qualify_model_route",
      "build_metric_efficiency_receipt",
      "audit_clean_slate_readiness",
    ] as const,
    "operation",
  );
  if (operation === "qualify_model_route") {
    return qualifyFrontierModelRoute(request.payload ?? request);
  }
  if (operation === "build_metric_efficiency_receipt") {
    return buildAcceptanceMetricEfficiencyReceipt(request.payload ?? request);
  }
  return await auditStage2CleanSlateReadiness(request.payload ?? request);
}
