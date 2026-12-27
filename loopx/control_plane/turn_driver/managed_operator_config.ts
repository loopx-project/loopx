/** Single TypeScript owner for structured Goal & Managed Session Auto-Fold and
 * Meta-Decision Operator configuration, presets, hot-apply lifecycle projection
 * (`configured` | `pending_next_turn` | `effective`), effective launch fingerprints,
 * and stagnation selective-reset evaluation.
 *
 * Pure, deterministic, browser-safe, strictly default-off: zero node:* imports
 * and zero direct filesystem/store I/O so Core, Workbench Daemon, Web UI, and
 * single-factor ablation runners share one typed contract. */

import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {jsonObject, optionalNonEmptyString} from "../runtime_decode.ts";
import {sha256Hex, stableJsonStringify} from "./semantic_unit_fold_core.ts";
import {decodeSemanticUnitFoldOption} from "./semantic_unit_fold_settlement.ts";

export const MANAGED_OPERATOR_CONFIG_SCHEMA = "loopx_managed_operator_config_v0" as const;
export const MANAGED_OPERATOR_READBACK_SCHEMA = "loopx_managed_operator_readback_v0" as const;
export const MANAGED_LAUNCH_FINGERPRINT_SCHEMA = "loopx_managed_launch_fingerprint_v0" as const;
export const MANAGED_OPERATOR_CATALOG_SCHEMA = "loopx_managed_operator_catalog_v0" as const;
export const MANAGED_CHECKPOINT_REFRESH_SCHEMA = "loopx_managed_checkpoint_context_refresh_v0" as const;

export const AUTO_FOLD_MODES = ["off", "interactive", "long_horizon_cache_safe"] as const;
export type AutoFoldMode = (typeof AUTO_FOLD_MODES)[number];

export const MANAGED_OPERATOR_PRESETS = ["off", "interactive", "long_horizon_bench", "custom"] as const;
export type ManagedOperatorPreset = (typeof MANAGED_OPERATOR_PRESETS)[number];

export const META_DECISION_OPERATOR_KEYS = [
  "stride",
  "stagnationSelectiveReset",
  "sessionRetrievalGated",
  "turnMemory",
  "ratchetGate",
] as const;
export type MetaDecisionOperatorKey = (typeof META_DECISION_OPERATOR_KEYS)[number];

export const MANAGED_OPERATOR_LIFECYCLE_STATES = [
  "configured",
  "pending_next_turn",
  "effective",
] as const;
export type ManagedOperatorLifecycleState = (typeof MANAGED_OPERATOR_LIFECYCLE_STATES)[number];

export const OPERATOR_EFFECTIVE_STATUSES = [
  "off",
  "effective",
  "capability_unavailable",
  "permission_denied",
] as const;
export type OperatorEffectiveStatus = (typeof OPERATOR_EFFECTIVE_STATUSES)[number];

export interface AutoFoldThresholds {
  highWatermarkRatio: number;
  highWatermarkTokens: number | null;
  minNetSavingsTokens: number;
  coldPrefillAmortizationTokens: number;
  minNetSavingsBytes: number;
  quiescentBoundary: boolean;
  replaceExploratoryContext: boolean;
  tokenizerEncoding: string;
}

export interface MetaDecisionOperatorsConfig {
  stride: boolean;
  stagnationSelectiveReset: boolean;
  sessionRetrievalGated: boolean;
  turnMemory: boolean;
  ratchetGate: boolean;
}

export interface StrideOperatorParameters {
  replanCadenceCount: number;
  yardstickEnabled: boolean;
}

export interface StagnationOperatorParameters {
  noProgressTurnThreshold: number;
  maxFailedFacts: number;
}

const DEFAULT_STRIDE_REPLAN_CADENCE_COUNT = 6;
const DEFAULT_STAGNATION_THRESHOLD = 2;
const DEFAULT_MAX_FAILED_FACTS = 5;

const INTERACTIVE_AUTO_FOLD_THRESHOLDS: AutoFoldThresholds = {
  highWatermarkRatio: 0.85,
  highWatermarkTokens: null,
  minNetSavingsTokens: 1024,
  coldPrefillAmortizationTokens: 0,
  minNetSavingsBytes: 4096,
  quiescentBoundary: true,
  replaceExploratoryContext: true,
  tokenizerEncoding: "o200k_base",
};

const LONG_HORIZON_CACHE_SAFE_THRESHOLDS: AutoFoldThresholds = {
  highWatermarkRatio: 0.75,
  highWatermarkTokens: null,
  minNetSavingsTokens: 4096,
  coldPrefillAmortizationTokens: 8192,
  minNetSavingsBytes: 16384,
  quiescentBoundary: true,
  replaceExploratoryContext: true,
  tokenizerEncoding: "o200k_base",
};

const DEFAULT_RATCHET_METRIC_PROFILE: JsonObject = {
  metric: "verified_turn_pass",
  unit: "pass_ratio",
  higher_is_better: true,
  comparison_scope: "goal:managed_ratchet_gate",
  input_revision: "goal_baseline_v0",
  evaluation_ref: "validator:independent_task_check",
};

const ALL_OFF_OPERATORS: MetaDecisionOperatorsConfig = {
  stride: false,
  stagnationSelectiveReset: false,
  sessionRetrievalGated: false,
  turnMemory: false,
  ratchetGate: false,
};

const INTERACTIVE_OPERATORS: MetaDecisionOperatorsConfig = {
  stride: true,
  stagnationSelectiveReset: false,
  sessionRetrievalGated: false,
  turnMemory: false,
  ratchetGate: false,
};

const LONG_HORIZON_BENCH_OPERATORS: MetaDecisionOperatorsConfig = {
  stride: true,
  stagnationSelectiveReset: true,
  sessionRetrievalGated: true,
  turnMemory: true,
  ratchetGate: true,
};

const ALLOWED_TOP_KEYS = new Set([
  "schema_version",
  "preset",
  "autoFold",
  "auto_fold",
  "autoFoldThresholds",
  "auto_fold_thresholds",
  "metaDecisionOperators",
  "meta_decision_operators",
  "strideParameters",
  "stride_parameters",
  "stagnationParameters",
  "stagnation_parameters",
]);

const ALLOWED_OPERATOR_KEYS = new Set([
  "stride",
  "stagnationSelectiveReset",
  "stagnation_selective_reset",
  "sessionRetrievalGated",
  "session_retrieval_gated",
  "turnMemory",
  "turn_memory",
  "ratchetGate",
  "ratchet_gate",
]);

const ALLOWED_THRESHOLD_KEYS = new Set([
  "highWatermarkRatio",
  "high_watermark_ratio",
  "highWatermarkTokens",
  "high_watermark_tokens",
  "minNetSavingsTokens",
  "min_net_savings_tokens",
  "coldPrefillAmortizationTokens",
  "cold_prefill_amortization_tokens",
  "minNetSavingsBytes",
  "min_net_savings_bytes",
  "quiescentBoundary",
  "quiescent_boundary",
  "replaceExploratoryContext",
  "replace_exploratory_context",
  "tokenizerEncoding",
  "tokenizer_encoding",
]);

function checkAllowedKeys(obj: JsonObject, allowed: ReadonlySet<string>, label: string): void {
  for (const key of Object.keys(obj)) {
    if (!allowed.has(key)) {
      throw new EffectRuntimeRequestError(`${label} contains unsupported field: ${key}`);
    }
  }
}

function pickDualField(obj: JsonObject, camelKey: string, snakeKey: string, label: string): unknown {
  const hasCamel = Object.hasOwn(obj, camelKey);
  const hasSnake = Object.hasOwn(obj, snakeKey);
  if (hasCamel && hasSnake && stableJsonStringify(obj[camelKey]) !== stableJsonStringify(obj[snakeKey])) {
    throw new EffectRuntimeRequestError(`${label} cannot specify conflicting ${camelKey} and ${snakeKey}`);
  }
  return hasCamel ? obj[camelKey] : hasSnake ? obj[snakeKey] : undefined;
}

function optionalBoolField(value: unknown, label: string): boolean | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== "boolean") {
    throw new EffectRuntimeRequestError(`${label} must be an explicit boolean`);
  }
  return value;
}

function optionalBoundedInt(value: unknown, label: string, min: number, max: number): number | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) {
    throw new EffectRuntimeRequestError(`${label} must be an integer between ${min} and ${max}`);
  }
  return value;
}

function optionalRatio(value: unknown, label: string): number | undefined {
  if (value === undefined || value === null) return undefined;
  if (typeof value !== "number" || !Number.isFinite(value) || value <= 0 || value > 1) {
    throw new EffectRuntimeRequestError(`${label} must be a number in (0, 1]`);
  }
  return value;
}

function presetSeed(preset: ManagedOperatorPreset): {
  autoFold: AutoFoldMode;
  operators: MetaDecisionOperatorsConfig;
  yardstickEnabled: boolean;
} {
  if (preset === "interactive") {
    return {autoFold: "interactive", operators: {...INTERACTIVE_OPERATORS}, yardstickEnabled: false};
  }
  if (preset === "long_horizon_bench") {
    return {
      autoFold: "long_horizon_cache_safe",
      operators: {...LONG_HORIZON_BENCH_OPERATORS},
      yardstickEnabled: true,
    };
  }
  return {autoFold: "off", operators: {...ALL_OFF_OPERATORS}, yardstickEnabled: false};
}

function defaultThresholdsForMode(mode: AutoFoldMode): AutoFoldThresholds | null {
  if (mode === "interactive") return {...INTERACTIVE_AUTO_FOLD_THRESHOLDS};
  if (mode === "long_horizon_cache_safe") return {...LONG_HORIZON_CACHE_SAFE_THRESHOLDS};
  return null;
}

function buildSemanticUnitFoldForThresholds(thresholds: AutoFoldThresholds | null): JsonObject | null {
  if (thresholds === null) return null;
  const candidate: JsonObject = {
    enabled: true,
    mode: "high_watermark",
    high_watermark_ratio: thresholds.highWatermarkRatio,
    min_net_savings_tokens: thresholds.minNetSavingsTokens,
    cold_prefill_amortization_tokens: thresholds.coldPrefillAmortizationTokens,
    min_net_savings_bytes: thresholds.minNetSavingsBytes,
    quiescent_boundary: thresholds.quiescentBoundary,
    replace_exploratory_context: thresholds.replaceExploratoryContext,
    tokenizer_encoding: thresholds.tokenizerEncoding,
    ...(thresholds.highWatermarkTokens !== null ? {high_watermark_tokens: thresholds.highWatermarkTokens} : {}),
  };
  const decoded = decodeSemanticUnitFoldOption({semantic_unit_fold: candidate});
  if (decoded.active !== true || !jsonObject(decoded.config)) {
    throw new EffectRuntimeRequestError("autoFold thresholds failed semantic_unit_fold validation");
  }
  return {
    ...candidate,
    ...(jsonObject(decoded.config) ?? {}),
    mode: "high_watermark",
    high_watermark_ratio: thresholds.highWatermarkRatio,
  };
}

function normalizeThresholdsOverride(
  mode: AutoFoldMode,
  rawThresholds: unknown,
  inheritedThresholds: AutoFoldThresholds | null,
): AutoFoldThresholds | null {
  if (mode === "off") {
    if (rawThresholds !== undefined && rawThresholds !== null) {
      throw new EffectRuntimeRequestError("autoFoldThresholds requires autoFold to be interactive or long_horizon_cache_safe");
    }
    return null;
  }
  const base = inheritedThresholds ?? defaultThresholdsForMode(mode)!;
  if (rawThresholds === undefined || rawThresholds === null) {
    return {...base};
  }
  const obj = jsonObject(rawThresholds);
  if (!obj) {
    throw new EffectRuntimeRequestError("autoFoldThresholds must be a JSON object");
  }
  checkAllowedKeys(obj, ALLOWED_THRESHOLD_KEYS, "autoFoldThresholds");
  const ratio = optionalRatio(
    pickDualField(obj, "highWatermarkRatio", "high_watermark_ratio", "autoFoldThresholds"),
    "autoFoldThresholds.highWatermarkRatio",
  );
  const rawTokens = pickDualField(obj, "highWatermarkTokens", "high_watermark_tokens", "autoFoldThresholds");
  const tokens = rawTokens === null
    ? null
    : optionalBoundedInt(rawTokens, "autoFoldThresholds.highWatermarkTokens", 1, 10_000_000);
  const minSavingsTokens = optionalBoundedInt(
    pickDualField(obj, "minNetSavingsTokens", "min_net_savings_tokens", "autoFoldThresholds"),
    "autoFoldThresholds.minNetSavingsTokens",
    1,
    1_000_000,
  );
  const coldPrefill = optionalBoundedInt(
    pickDualField(obj, "coldPrefillAmortizationTokens", "cold_prefill_amortization_tokens", "autoFoldThresholds"),
    "autoFoldThresholds.coldPrefillAmortizationTokens",
    0,
    1_000_000,
  );
  const minBytes = optionalBoundedInt(
    pickDualField(obj, "minNetSavingsBytes", "min_net_savings_bytes", "autoFoldThresholds"),
    "autoFoldThresholds.minNetSavingsBytes",
    0,
    100_000_000,
  );
  const quiescent = optionalBoolField(
    pickDualField(obj, "quiescentBoundary", "quiescent_boundary", "autoFoldThresholds"),
    "autoFoldThresholds.quiescentBoundary",
  );
  const replaceExp = optionalBoolField(
    pickDualField(obj, "replaceExploratoryContext", "replace_exploratory_context", "autoFoldThresholds"),
    "autoFoldThresholds.replaceExploratoryContext",
  );
  const rawEncoding = pickDualField(obj, "tokenizerEncoding", "tokenizer_encoding", "autoFoldThresholds");
  const encoding = rawEncoding !== undefined
    ? (optionalNonEmptyString(rawEncoding, "autoFoldThresholds.tokenizerEncoding") ?? base.tokenizerEncoding)
    : base.tokenizerEncoding;
  const resolved: AutoFoldThresholds = {
    highWatermarkRatio: ratio ?? base.highWatermarkRatio,
    highWatermarkTokens: tokens === undefined ? base.highWatermarkTokens : tokens,
    minNetSavingsTokens: minSavingsTokens ?? base.minNetSavingsTokens,
    coldPrefillAmortizationTokens: coldPrefill ?? base.coldPrefillAmortizationTokens,
    minNetSavingsBytes: minBytes ?? base.minNetSavingsBytes,
    quiescentBoundary: quiescent ?? base.quiescentBoundary,
    replaceExploratoryContext: replaceExp ?? base.replaceExploratoryContext,
    tokenizerEncoding: encoding,
  };
  buildSemanticUnitFoldForThresholds(resolved);
  return resolved;
}

function normalizeOperatorsOverlay(
  base: MetaDecisionOperatorsConfig,
  rawOps: unknown,
): MetaDecisionOperatorsConfig {
  if (rawOps === undefined) return {...base};
  const obj = jsonObject(rawOps);
  if (!obj) {
    throw new EffectRuntimeRequestError("metaDecisionOperators must be a JSON object");
  }
  checkAllowedKeys(obj, ALLOWED_OPERATOR_KEYS, "metaDecisionOperators");
  const stride = optionalBoolField(obj.stride, "metaDecisionOperators.stride");
  const stagnation = optionalBoolField(
    pickDualField(obj, "stagnationSelectiveReset", "stagnation_selective_reset", "metaDecisionOperators"),
    "metaDecisionOperators.stagnationSelectiveReset",
  );
  const retrieval = optionalBoolField(
    pickDualField(obj, "sessionRetrievalGated", "session_retrieval_gated", "metaDecisionOperators"),
    "metaDecisionOperators.sessionRetrievalGated",
  );
  const memory = optionalBoolField(
    pickDualField(obj, "turnMemory", "turn_memory", "metaDecisionOperators"),
    "metaDecisionOperators.turnMemory",
  );
  const ratchet = optionalBoolField(
    pickDualField(obj, "ratchetGate", "ratchet_gate", "metaDecisionOperators"),
    "metaDecisionOperators.ratchetGate",
  );
  return {
    stride: stride ?? base.stride,
    stagnationSelectiveReset: stagnation ?? base.stagnationSelectiveReset,
    sessionRetrievalGated: retrieval ?? base.sessionRetrievalGated,
    turnMemory: memory ?? base.turnMemory,
    ratchetGate: ratchet ?? base.ratchetGate,
  };
}

function normalizeStrideParams(base: StrideOperatorParameters, rawParams: unknown): StrideOperatorParameters {
  if (rawParams === undefined || rawParams === null) return {...base};
  const obj = jsonObject(rawParams);
  if (!obj) throw new EffectRuntimeRequestError("strideParameters must be a JSON object");
  checkAllowedKeys(
    obj,
    new Set(["replanCadenceCount", "replan_cadence_count", "yardstickEnabled", "yardstick_enabled"]),
    "strideParameters",
  );
  const count = optionalBoundedInt(
    pickDualField(obj, "replanCadenceCount", "replan_cadence_count", "strideParameters"),
    "strideParameters.replanCadenceCount",
    1,
    64,
  );
  const yardstick = optionalBoolField(
    pickDualField(obj, "yardstickEnabled", "yardstick_enabled", "strideParameters"),
    "strideParameters.yardstickEnabled",
  );
  return {
    replanCadenceCount: count ?? base.replanCadenceCount,
    yardstickEnabled: yardstick ?? base.yardstickEnabled,
  };
}

function normalizeStagnationParams(
  base: StagnationOperatorParameters,
  rawParams: unknown,
): StagnationOperatorParameters {
  if (rawParams === undefined || rawParams === null) return {...base};
  const obj = jsonObject(rawParams);
  if (!obj) throw new EffectRuntimeRequestError("stagnationParameters must be a JSON object");
  checkAllowedKeys(
    obj,
    new Set([
      "noProgressTurnThreshold",
      "no_progress_turn_threshold",
      "maxFailedFacts",
      "max_failed_facts",
    ]),
    "stagnationParameters",
  );
  const threshold = optionalBoundedInt(
    pickDualField(obj, "noProgressTurnThreshold", "no_progress_turn_threshold", "stagnationParameters"),
    "stagnationParameters.noProgressTurnThreshold",
    2,
    16,
  );
  const maxFacts = optionalBoundedInt(
    pickDualField(obj, "maxFailedFacts", "max_failed_facts", "stagnationParameters"),
    "stagnationParameters.maxFailedFacts",
    1,
    12,
  );
  return {
    noProgressTurnThreshold: threshold ?? base.noProgressTurnThreshold,
    maxFailedFacts: maxFacts ?? base.maxFailedFacts,
  };
}

function classifyPreset(
  autoFold: AutoFoldMode,
  thresholds: AutoFoldThresholds | null,
  operators: MetaDecisionOperatorsConfig,
  strideParams: StrideOperatorParameters,
  stagnationParams: StagnationOperatorParameters,
): ManagedOperatorPreset {
  const defaultStride = strideParams.replanCadenceCount === DEFAULT_STRIDE_REPLAN_CADENCE_COUNT;
  const defaultStagnation =
    stagnationParams.noProgressTurnThreshold === DEFAULT_STAGNATION_THRESHOLD
    && stagnationParams.maxFailedFacts === DEFAULT_MAX_FAILED_FACTS;
  if (!defaultStride || !defaultStagnation) return "custom";
  if (
    autoFold === "off"
    && thresholds === null
    && stableJsonStringify(operators) === stableJsonStringify(ALL_OFF_OPERATORS)
  ) {
    return "off";
  }
  if (
    autoFold === "interactive"
    && stableJsonStringify(thresholds) === stableJsonStringify(INTERACTIVE_AUTO_FOLD_THRESHOLDS)
    && stableJsonStringify(operators) === stableJsonStringify(INTERACTIVE_OPERATORS)
    && !strideParams.yardstickEnabled
  ) {
    return "interactive";
  }
  if (
    autoFold === "long_horizon_cache_safe"
    && stableJsonStringify(thresholds) === stableJsonStringify(LONG_HORIZON_CACHE_SAFE_THRESHOLDS)
    && stableJsonStringify(operators) === stableJsonStringify(LONG_HORIZON_BENCH_OPERATORS)
  ) {
    return "long_horizon_bench";
  }
  return "custom";
}

interface NormalizedState {
  autoFold: AutoFoldMode;
  thresholds: AutoFoldThresholds | null;
  operators: MetaDecisionOperatorsConfig;
  strideParams: StrideOperatorParameters;
  stagnationParams: StagnationOperatorParameters;
}

function emptyDefaultState(): NormalizedState {
  return {
    autoFold: "off",
    thresholds: null,
    operators: {...ALL_OFF_OPERATORS},
    strideParams: {
      replanCadenceCount: DEFAULT_STRIDE_REPLAN_CADENCE_COUNT,
      yardstickEnabled: false,
    },
    stagnationParams: {
      noProgressTurnThreshold: DEFAULT_STAGNATION_THRESHOLD,
      maxFailedFacts: DEFAULT_MAX_FAILED_FACTS,
    },
  };
}

function applyLayer(base: NormalizedState, rawLayer: unknown, label: string): NormalizedState {
  if (rawLayer === undefined || rawLayer === null) return base;
  const obj = jsonObject(rawLayer);
  if (!obj) throw new EffectRuntimeRequestError(`${label} must be a JSON object`);
  checkAllowedKeys(obj, ALLOWED_TOP_KEYS, label);

  let working: NormalizedState = {
    autoFold: base.autoFold,
    thresholds: base.thresholds ? {...base.thresholds} : null,
    operators: {...base.operators},
    strideParams: {...base.strideParams},
    stagnationParams: {...base.stagnationParams},
  };

  if (obj.preset !== undefined && obj.preset !== null) {
    if (typeof obj.preset !== "string" || !(MANAGED_OPERATOR_PRESETS as readonly string[]).includes(obj.preset)) {
      throw new EffectRuntimeRequestError(
        `${label}.preset must be one of ${MANAGED_OPERATOR_PRESETS.join(", ")}`,
      );
    }
    const preset = obj.preset as ManagedOperatorPreset;
    if (preset !== "custom") {
      const seed = presetSeed(preset);
      working = {
        autoFold: seed.autoFold,
        thresholds: defaultThresholdsForMode(seed.autoFold),
        operators: seed.operators,
        strideParams: {
          replanCadenceCount: DEFAULT_STRIDE_REPLAN_CADENCE_COUNT,
          yardstickEnabled: seed.yardstickEnabled,
        },
        stagnationParams: {
          noProgressTurnThreshold: DEFAULT_STAGNATION_THRESHOLD,
          maxFailedFacts: DEFAULT_MAX_FAILED_FACTS,
        },
      };
    }
  }

  const rawAutoFold = pickDualField(obj, "autoFold", "auto_fold", label);
  let modeChanged = false;
  if (rawAutoFold !== undefined) {
    if (typeof rawAutoFold !== "string" || !(AUTO_FOLD_MODES as readonly string[]).includes(rawAutoFold)) {
      throw new EffectRuntimeRequestError(
        `${label}.autoFold must be one of ${AUTO_FOLD_MODES.join(", ")}`,
      );
    }
    const nextMode = rawAutoFold as AutoFoldMode;
    modeChanged = nextMode !== working.autoFold;
    working.autoFold = nextMode;
  }

  const rawThresholds = pickDualField(obj, "autoFoldThresholds", "auto_fold_thresholds", label);
  const inheritedForMode = modeChanged ? defaultThresholdsForMode(working.autoFold) : working.thresholds;
  working.thresholds = normalizeThresholdsOverride(working.autoFold, rawThresholds, inheritedForMode);

  const rawOps = pickDualField(obj, "metaDecisionOperators", "meta_decision_operators", label);
  working.operators = normalizeOperatorsOverlay(working.operators, rawOps);

  const rawStride = pickDualField(obj, "strideParameters", "stride_parameters", label);
  working.strideParams = normalizeStrideParams(working.strideParams, rawStride);

  const rawStagnation = pickDualField(obj, "stagnationParameters", "stagnation_parameters", label);
  working.stagnationParams = normalizeStagnationParams(working.stagnationParams, rawStagnation);

  return working;
}

function buildCanonicalConfiguredPayload(
  state: NormalizedState,
  source: "default" | "goal_policy" | "session_override",
): JsonObject {
  const preset = classifyPreset(
    state.autoFold,
    state.thresholds,
    state.operators,
    state.strideParams,
    state.stagnationParams,
  );
  const semanticUnitFold = buildSemanticUnitFoldForThresholds(state.thresholds);
  const fingerprintBasis: JsonObject = {
    schema_version: MANAGED_OPERATOR_CONFIG_SCHEMA,
    autoFold: state.autoFold,
    autoFoldThresholds: (state.thresholds as unknown as JsonObject) ?? null,
    metaDecisionOperators: state.operators as unknown as JsonObject,
    strideParameters: state.operators.stride
      ? (state.strideParams as unknown as JsonObject)
      : null,
    stagnationParameters: state.operators.stagnationSelectiveReset
      ? (state.stagnationParams as unknown as JsonObject)
      : null,
  };
  const configuredFingerprint = sha256Hex(stableJsonStringify(fingerprintBasis));
  const anyOperatorOn = Object.values(state.operators).some(Boolean);
  const active = state.autoFold !== "off" || anyOperatorOn;
  return {
    schema_version: MANAGED_OPERATOR_CONFIG_SCHEMA,
    active,
    source,
    preset,
    autoFold: state.autoFold,
    autoFoldThresholds: (state.thresholds as unknown as JsonObject) ?? null,
    semantic_unit_fold: semanticUnitFold,
    metaDecisionOperators: state.operators as unknown as JsonObject,
    strideParameters: state.strideParams as unknown as JsonObject,
    stagnationParameters: state.stagnationParams as unknown as JsonObject,
    configured_fingerprint: configuredFingerprint,
    ablation_switches: {
      fold_mode: state.autoFold === "off" ? "off" : "high_watermark",
      fold_high_watermark_ratio: state.thresholds ? state.thresholds.highWatermarkRatio : null,
      session_retrieval_mode: state.operators.sessionRetrievalGated ? "t_gated" : "off",
      turn_memory_enabled: state.operators.turnMemory,
      stride_mode: state.operators.stride ? "evidence_conditioned_v1" : "off",
      stagnation_selective_reset: state.operators.stagnationSelectiveReset,
      ratchet_gate_enabled: state.operators.ratchetGate,
    },
  };
}

/** Return the canonical preset and operator descriptor catalog for UI, CLI, and ablation callers. */
export function describeManagedOperatorCatalog(): JsonObject {
  return {
    schema_version: MANAGED_OPERATOR_CATALOG_SCHEMA,
    auto_fold_modes: [
      {
        id: "off",
        fold_mode: "off",
        thresholds: null,
      },
      {
        id: "interactive",
        fold_mode: "high_watermark",
        thresholds: INTERACTIVE_AUTO_FOLD_THRESHOLDS as unknown as JsonObject,
      },
      {
        id: "long_horizon_cache_safe",
        fold_mode: "high_watermark",
        thresholds: LONG_HORIZON_CACHE_SAFE_THRESHOLDS as unknown as JsonObject,
      },
    ],
    presets: [
      {
        id: "off",
        autoFold: "off",
        metaDecisionOperators: ALL_OFF_OPERATORS as unknown as JsonObject,
      },
      {
        id: "interactive",
        autoFold: "interactive",
        metaDecisionOperators: INTERACTIVE_OPERATORS as unknown as JsonObject,
      },
      {
        id: "long_horizon_bench",
        autoFold: "long_horizon_cache_safe",
        metaDecisionOperators: LONG_HORIZON_BENCH_OPERATORS as unknown as JsonObject,
      },
    ],
    meta_decision_operators: [
      {
        id: "stride",
        owner: "stride_policy",
        strategy: "evidence_conditioned_v1",
        default_replan_cadence_turns: DEFAULT_STRIDE_REPLAN_CADENCE_COUNT,
      },
      {
        id: "stagnationSelectiveReset",
        owner: "checkpoint_context_refresh",
        default_no_progress_turn_threshold: DEFAULT_STAGNATION_THRESHOLD,
        preserves_best_artifact: true,
        preserves_failed_facts: true,
      },
      {
        id: "sessionRetrievalGated",
        owner: "workerSessionRetrieval",
        mode: "t_gated",
        rechecks_authorization_per_dispatch: true,
      },
      {
        id: "turnMemory",
        owner: "turn_memory_provider_v1",
        advisory_only: true,
        auto_promotes_team_preferences: false,
        rechecks_consent_per_dispatch: true,
      },
      {
        id: "ratchetGate",
        owner: "checkpoint_ratchet",
        protects_incumbent_from_regression: true,
      },
    ],
    non_escalation_boundary: {
      implicitly_grants_session_history_access: false,
      implicitly_grants_turn_memory_consent: false,
      rechecks_authorization_on_every_dispatch: true,
      auto_promotes_session_to_team_preferences: false,
      requires_daemon_restart: false,
    },
  };
}

/** Resolve and validate Goal-level + Session-level + optional Patch operator configuration. */
export function resolveManagedOperatorConfig(params: JsonObject): JsonObject {
  const goalPolicy = jsonObject(params.goal_policy);
  const goalManagedRaw =
    goalPolicy && Object.hasOwn(goalPolicy, "managed_operators")
      ? goalPolicy.managed_operators
      : params.goal_managed_operators;
  const sessionRaw = params.session_override;
  const patchRaw = params.patch;

  let state = emptyDefaultState();
  let source: "default" | "goal_policy" | "session_override" = "default";

  if (goalManagedRaw !== undefined && goalManagedRaw !== null) {
    state = applyLayer(state, goalManagedRaw, "goal_policy.managed_operators");
    source = "goal_policy";
  }
  if (sessionRaw !== undefined && sessionRaw !== null) {
    state = applyLayer(state, sessionRaw, "session_override");
    source = "session_override";
  }
  if (patchRaw !== undefined && patchRaw !== null) {
    const patchTarget = params.patch_target === "goal_policy" ? "goal_policy" : "session_override";
    state = applyLayer(state, patchRaw, "patch");
    source = patchTarget;
  }

  const configured = buildCanonicalConfiguredPayload(state, source);
  const persistableRecord: JsonObject = {
    schema_version: MANAGED_OPERATOR_CONFIG_SCHEMA,
    preset: configured.preset,
    autoFold: configured.autoFold,
    autoFoldThresholds: configured.autoFoldThresholds,
    metaDecisionOperators: configured.metaDecisionOperators,
    strideParameters: configured.strideParameters,
    stagnationParameters: configured.stagnationParameters,
  };
  return {
    ...configured,
    persistable: persistableRecord,
  };
}

/** Default verified-pass metric profile used when `ratchetGate` is enabled without custom Goal research_mode JSON. */
export function defaultManagedRatchetMetricProfile(): JsonObject {
  return {...DEFAULT_RATCHET_METRIC_PROFILE};
}

function evaluateRuntimeOperators(
  configured: JsonObject,
  caps: JsonObject,
): {
  autoFold: JsonObject;
  metaDecisionOperators: JsonObject;
  degradedOperators: JsonObject[];
  effectiveFingerprint: string;
} {
  const autoFoldMode = (configured.autoFold as AutoFoldMode) ?? "off";
  const thresholds = jsonObject(configured.autoFoldThresholds);
  const semanticUnitFold = jsonObject(configured.semantic_unit_fold);
  const ops = jsonObject(configured.metaDecisionOperators) ?? (ALL_OFF_OPERATORS as unknown as JsonObject);
  const strideParams = jsonObject(configured.strideParameters) ?? {
    replanCadenceCount: DEFAULT_STRIDE_REPLAN_CADENCE_COUNT,
    yardstickEnabled: false,
  };
  const stagnationParams = jsonObject(configured.stagnationParameters) ?? {
    noProgressTurnThreshold: DEFAULT_STAGNATION_THRESHOLD,
    maxFailedFacts: DEFAULT_MAX_FAILED_FACTS,
  };

  const goalInstanceValid = caps.goal_instance_valid !== false;
  const workspaceAuthorized = caps.workspace_authorized !== false;
  const permissionMode = typeof caps.permission_mode === "string" ? caps.permission_mode : "workspace_write";
  const readOnly = permissionMode === "read_only";

  const degraded: JsonObject[] = [];
  const recordDegraded = (operator: string, status: OperatorEffectiveStatus, reason: string) => {
    degraded.push({operator, status, reason});
  };

  // 1. autoFold -> semantic_unit_fold
  let autoFoldEffective: JsonObject;
  if (autoFoldMode === "off") {
    autoFoldEffective = {
      configuredMode: "off",
      effectiveMode: "off",
      active: false,
      status: "off",
      reason: null,
      foldMode: "off",
      thresholds: null,
      semanticUnitFold: null,
    };
  } else if (!goalInstanceValid || !workspaceAuthorized) {
    recordDegraded("autoFold", "permission_denied", "session_scope_unauthorized");
    autoFoldEffective = {
      configuredMode: autoFoldMode,
      effectiveMode: "off",
      active: false,
      status: "permission_denied",
      reason: "session_scope_unauthorized",
      foldMode: "off",
      thresholds: null,
      semanticUnitFold: null,
    };
  } else {
    autoFoldEffective = {
      configuredMode: autoFoldMode,
      effectiveMode: autoFoldMode,
      active: true,
      status: "effective",
      reason: null,
      foldMode: "high_watermark",
      thresholds,
      semanticUnitFold,
    };
  }

  // 2. stride -> stride_policy (evidence_conditioned_v1 + replan cadence)
  let strideEffective: JsonObject;
  if (ops.stride !== true) {
    strideEffective = {
      configured: false,
      active: false,
      status: "off",
      reason: null,
      strategy: "off",
      replanCadenceUnit: null,
      replanCadenceCount: null,
      yardstickEnabled: false,
    };
  } else if (!goalInstanceValid) {
    recordDegraded("stride", "permission_denied", "goal_instance_mismatch");
    strideEffective = {
      configured: true,
      active: false,
      status: "permission_denied",
      reason: "goal_instance_mismatch",
      strategy: "off",
      replanCadenceUnit: null,
      replanCadenceCount: null,
      yardstickEnabled: false,
    };
  } else {
    const requestedCadence = strideParams.replanCadenceCount ?? DEFAULT_STRIDE_REPLAN_CADENCE_COUNT;
    const rawGoalCadence = caps.goal_explicit_replan_cadence;
    const goalPinnedCadence =
      typeof rawGoalCadence === "number" && Number.isInteger(rawGoalCadence) && rawGoalCadence >= 1
        ? rawGoalCadence
        : null;
    const goalPinnedCompletedTodos = rawGoalCadence === "completed_todos_override";
    strideEffective = {
      configured: true,
      active: true,
      status: "effective",
      reason: goalPinnedCompletedTodos || (goalPinnedCadence !== null && goalPinnedCadence !== requestedCadence)
        ? "goal_execution_profile_precedence"
        : null,
      strategy: "evidence_conditioned_v1",
      replanCadenceUnit: goalPinnedCompletedTodos ? "completed_todos" : "effective_turns",
      replanCadenceCount: goalPinnedCompletedTodos
        ? null
        : (goalPinnedCadence ?? requestedCadence),
      yardstickEnabled: strideParams.yardstickEnabled === true,
    };
  }

  // 3. stagnationSelectiveReset -> consecutive no-progress detector + checkpoint_context_refresh
  let stagnationEffective: JsonObject;
  if (ops.stagnationSelectiveReset !== true) {
    stagnationEffective = {
      configured: false,
      active: false,
      status: "off",
      reason: null,
      refreshMechanism: null,
      noProgressTurnThreshold: null,
      consecutiveNoProgressTurns:
        typeof caps.stagnation_consecutive_no_progress === "number"
          ? caps.stagnation_consecutive_no_progress
          : 0,
      resetTriggeredOnTurn: false,
    };
  } else if (!goalInstanceValid || !workspaceAuthorized) {
    recordDegraded("stagnationSelectiveReset", "permission_denied", "session_scope_unauthorized");
    stagnationEffective = {
      configured: true,
      active: false,
      status: "permission_denied",
      reason: "session_scope_unauthorized",
      refreshMechanism: null,
      noProgressTurnThreshold: null,
      consecutiveNoProgressTurns: 0,
      resetTriggeredOnTurn: false,
    };
  } else {
    stagnationEffective = {
      configured: true,
      active: true,
      status: "effective",
      reason: null,
      refreshMechanism: "checkpoint_context_refresh",
      noProgressTurnThreshold: stagnationParams.noProgressTurnThreshold ?? DEFAULT_STAGNATION_THRESHOLD,
      maxFailedFacts: stagnationParams.maxFailedFacts ?? DEFAULT_MAX_FAILED_FACTS,
      consecutiveNoProgressTurns:
        typeof caps.stagnation_consecutive_no_progress === "number"
          ? caps.stagnation_consecutive_no_progress
          : 0,
      resetTriggeredOnTurn: caps.stagnation_reset_triggered === true,
      ...(jsonObject(caps.stagnation_refresh_summary)
        ? {checkpointContextRefresh: jsonObject(caps.stagnation_refresh_summary)}
        : {}),
    };
  }

  // 4. sessionRetrievalGated -> workerSessionRetrieval T_gated
  let retrievalEffective: JsonObject;
  if (ops.sessionRetrievalGated !== true) {
    retrievalEffective = {
      configured: false,
      active: false,
      status: "off",
      reason: null,
      mode: "off",
      gateTriggered: false,
      gateReason: null,
    };
  } else if (!goalInstanceValid || !workspaceAuthorized || caps.session_retrieval_authorized === false) {
    const reason = !goalInstanceValid
      ? "goal_instance_mismatch"
      : !workspaceAuthorized
        ? "workspace_outside_allowed_workdirs"
        : typeof caps.session_retrieval_denial_reason === "string"
          ? caps.session_retrieval_denial_reason
          : "session_retrieval_unauthorized";
    recordDegraded("sessionRetrievalGated", "permission_denied", reason);
    retrievalEffective = {
      configured: true,
      active: false,
      status: "permission_denied",
      reason,
      mode: "off",
      gateTriggered: false,
      gateReason: null,
    };
  } else if (caps.session_retrieval_provider_available === false) {
    const reason = typeof caps.session_retrieval_unavailable_reason === "string"
      ? caps.session_retrieval_unavailable_reason
      : "session_retrieval_provider_unavailable";
    recordDegraded("sessionRetrievalGated", "capability_unavailable", reason);
    retrievalEffective = {
      configured: true,
      active: false,
      status: "capability_unavailable",
      reason,
      mode: "off",
      gateTriggered: false,
      gateReason: null,
    };
  } else {
    const gateTriggered = caps.session_retrieval_gate_triggered === true;
    retrievalEffective = {
      configured: true,
      active: true,
      status: "effective",
      reason: null,
      mode: "t_gated",
      gateTriggered,
      gateReason: gateTriggered
        ? (typeof caps.session_retrieval_gate_reason === "string"
            ? caps.session_retrieval_gate_reason
            : "stagnation_or_troubleshooting")
        : null,
      authorizationRechecked: true,
    };
  }

  // 5. turnMemory -> turn_memory_provider_v1 (strict consent & non-promotion invariant)
  let memoryEffective: JsonObject;
  if (ops.turnMemory !== true) {
    memoryEffective = {
      configured: false,
      active: false,
      status: "off",
      reason: null,
      providerProtocol: null,
      recallActive: false,
      captureActive: false,
      advisoryOnly: true,
      autoPromotesTeamPreferences: false,
    };
  } else if (caps.turn_memory_provider_installed !== true) {
    recordDegraded("turnMemory", "capability_unavailable", "turn_memory_provider_unavailable");
    memoryEffective = {
      configured: true,
      active: false,
      status: "capability_unavailable",
      reason: "turn_memory_provider_unavailable",
      providerProtocol: "turn_memory_provider_v1",
      recallActive: false,
      captureActive: false,
      advisoryOnly: true,
      autoPromotesTeamPreferences: false,
    };
  } else if (
    !goalInstanceValid
    || (caps.turn_memory_recall_authorized !== true && caps.turn_memory_capture_authorized !== true)
  ) {
    const reason = !goalInstanceValid ? "goal_instance_mismatch" : "turn_memory_consent_required";
    recordDegraded("turnMemory", "permission_denied", reason);
    memoryEffective = {
      configured: true,
      active: false,
      status: "permission_denied",
      reason,
      providerProtocol: "turn_memory_provider_v1",
      recallActive: false,
      captureActive: false,
      advisoryOnly: true,
      autoPromotesTeamPreferences: false,
    };
  } else {
    memoryEffective = {
      configured: true,
      active: true,
      status: "effective",
      reason: null,
      providerProtocol: "turn_memory_provider_v1",
      providerId: typeof caps.turn_memory_provider_id === "string" ? caps.turn_memory_provider_id : null,
      recallActive: caps.turn_memory_recall_authorized === true,
      captureActive: caps.turn_memory_capture_authorized === true,
      advisoryOnly: true,
      autoPromotesTeamPreferences: false,
      authorizationRechecked: true,
    };
  }

  // 6. ratchetGate -> checkpoint_ratchet
  let ratchetEffective: JsonObject;
  if (ops.ratchetGate !== true) {
    ratchetEffective = {
      configured: false,
      active: false,
      status: "off",
      reason: null,
      operator: null,
      protectsIncumbentFromRegression: false,
    };
  } else if (!goalInstanceValid || !workspaceAuthorized || readOnly) {
    const reason = readOnly
      ? "read_only_session_ratchet_denied"
      : !workspaceAuthorized
        ? "workspace_outside_allowed_workdirs"
        : "goal_instance_mismatch";
    recordDegraded("ratchetGate", "permission_denied", reason);
    ratchetEffective = {
      configured: true,
      active: false,
      status: "permission_denied",
      reason,
      operator: "checkpoint_ratchet",
      protectsIncumbentFromRegression: false,
    };
  } else if (caps.ratchet_workflow_installed === false || caps.ratchet_workspace_git_available === false) {
    const reason = caps.ratchet_workflow_installed === false
      ? "checkpoint_ratchet_workflow_unavailable"
      : "git_workspace_unavailable";
    recordDegraded("ratchetGate", "capability_unavailable", reason);
    ratchetEffective = {
      configured: true,
      active: false,
      status: "capability_unavailable",
      reason,
      operator: "checkpoint_ratchet",
      protectsIncumbentFromRegression: false,
    };
  } else {
    ratchetEffective = {
      configured: true,
      active: true,
      status: "effective",
      reason: null,
      operator: "checkpoint_ratchet",
      protectsIncumbentFromRegression: true,
      settleTrigger: "validated_progress_or_completion",
      forkOnVerificationFailure: true,
      forkOnIncumbentRegression: true,
    };
  }

  const metaOperatorsResult: JsonObject = {
    stride: strideEffective,
    stagnationSelectiveReset: stagnationEffective,
    sessionRetrievalGated: retrievalEffective,
    turnMemory: memoryEffective,
    ratchetGate: ratchetEffective,
  };

  // Fingerprint captures stable effective capability configuration and thresholds (excluding per-turn transient counters).
  const fingerprintBasis: JsonObject = {
    schema_version: MANAGED_OPERATOR_CONFIG_SCHEMA,
    autoFold: {
      effectiveMode: autoFoldEffective.effectiveMode,
      status: autoFoldEffective.status,
      foldMode: autoFoldEffective.foldMode,
      thresholds: autoFoldEffective.thresholds,
    },
    metaDecisionOperators: {
      stride: {
        active: strideEffective.active,
        status: strideEffective.status,
        strategy: strideEffective.strategy,
        replanCadenceUnit: strideEffective.replanCadenceUnit,
        replanCadenceCount: strideEffective.replanCadenceCount,
        yardstickEnabled: strideEffective.yardstickEnabled,
      },
      stagnationSelectiveReset: {
        active: stagnationEffective.active,
        status: stagnationEffective.status,
        refreshMechanism: stagnationEffective.refreshMechanism,
        noProgressTurnThreshold: stagnationEffective.noProgressTurnThreshold,
      },
      sessionRetrievalGated: {
        active: retrievalEffective.active,
        status: retrievalEffective.status,
        mode: retrievalEffective.mode,
      },
      turnMemory: {
        active: memoryEffective.active,
        status: memoryEffective.status,
        recallActive: memoryEffective.recallActive,
        captureActive: memoryEffective.captureActive,
      },
      ratchetGate: {
        active: ratchetEffective.active,
        status: ratchetEffective.status,
        protectsIncumbentFromRegression: ratchetEffective.protectsIncumbentFromRegression,
      },
    },
  };

  return {
    autoFold: autoFoldEffective,
    metaDecisionOperators: metaOperatorsResult,
    degradedOperators: degraded,
    effectiveFingerprint: sha256Hex(stableJsonStringify(fingerprintBasis)),
  };
}

function buildBaselineUnadoptedEffective(): JsonObject {
  const offConfigured = resolveManagedOperatorConfig({});
  const evaluated = evaluateRuntimeOperators(offConfigured, {});
  return {
    adopted: false,
    adopted_turn_id: null,
    adopted_turn_instance_id: null,
    adopted_at: null,
    configured_fingerprint: offConfigured.configured_fingerprint,
    effective_fingerprint: evaluated.effectiveFingerprint,
    autoFold: evaluated.autoFold,
    metaDecisionOperators: evaluated.metaDecisionOperators,
    degraded_operators: evaluated.degradedOperators,
  };
}

function computeLaunchFingerprint(params: {
  sessionIdentity: JsonObject;
  executorIdentity: JsonObject;
  effectiveFingerprint: string;
  roleLaunchFingerprint: string | null;
}): string {
  return sha256Hex(
    stableJsonStringify({
      schema_version: MANAGED_LAUNCH_FINGERPRINT_SCHEMA,
      goal_id: params.sessionIdentity.goal_id ?? null,
      goal_instance_id: params.sessionIdentity.goal_instance_id ?? null,
      managed_agent_id: params.sessionIdentity.managed_agent_id ?? null,
      session_id: params.sessionIdentity.session_id ?? null,
      executor: params.executorIdentity,
      effective_operator_fingerprint: params.effectiveFingerprint,
      role_launch_fingerprint: params.roleLaunchFingerprint,
    }),
  );
}

/**
 * Evaluate `configured`, `pending_next_turn`, and `effective` lifecycle state plus
 * deterministic `launch_fingerprint` for a Managed Session (either at Turn adoption
 * or during passive readback while idle or while an active Turn is in flight).
 */
export function evaluateManagedOperatorEffectiveState(params: JsonObject): JsonObject {
  const configured = jsonObject(params.configured) ?? resolveManagedOperatorConfig(params);
  const configuredFp = String(configured.configured_fingerprint ?? "");
  const caps = jsonObject(params.capabilities) ?? {};
  const sessionIdentity = jsonObject(params.session_identity) ?? {};
  const executorIdentity = jsonObject(params.executor_identity) ?? {};
  const activeTurnId = optionalNonEmptyString(params.active_turn_id, "active_turn_id");
  const explicitlyConfigured = params.explicitly_configured === true || configured.source !== "default";
  const roleLaunchFp = optionalNonEmptyString(params.role_launch_fingerprint, "role_launch_fingerprint");

  const adoptForTurn = jsonObject(params.adopt_for_turn);
  if (adoptForTurn) {
    const evaluated = evaluateRuntimeOperators(configured, caps);
    const turnRoleFp =
      optionalNonEmptyString(adoptForTurn.role_launch_fingerprint, "adopt_for_turn.role_launch_fingerprint")
      ?? roleLaunchFp;
    const launchFp = computeLaunchFingerprint({
      sessionIdentity,
      executorIdentity,
      effectiveFingerprint: evaluated.effectiveFingerprint,
      roleLaunchFingerprint: turnRoleFp,
    });
    const adoptedSnapshot: JsonObject = {
      adopted: true,
      goal_instance_id: sessionIdentity.goal_instance_id ?? null,
      adopted_turn_id: adoptForTurn.turn_id ?? null,
      adopted_turn_instance_id: adoptForTurn.turn_instance_id ?? null,
      adopted_at: adoptForTurn.adopted_at ?? null,
      configured_fingerprint: configuredFp,
      effective_fingerprint: evaluated.effectiveFingerprint,
      launch_fingerprint: launchFp,
      role_launch_fingerprint: turnRoleFp,
      executor: executorIdentity,
      autoFold: evaluated.autoFold,
      metaDecisionOperators: evaluated.metaDecisionOperators,
      degraded_operators: evaluated.degradedOperators,
    };
    return {
      schema_version: MANAGED_OPERATOR_READBACK_SCHEMA,
      state: "effective" satisfies ManagedOperatorLifecycleState,
      configured,
      pending_next_turn: null,
      effective: adoptedSnapshot,
      launch_fingerprint: {
        schema_version: MANAGED_LAUNCH_FINGERPRINT_SCHEMA,
        state: "effective",
        launch_fingerprint: launchFp,
        configured_fingerprint: configuredFp,
        effective_fingerprint: evaluated.effectiveFingerprint,
        role_launch_fingerprint: turnRoleFp,
        adopted_turn_id: adoptForTurn.turn_id ?? null,
        adopted_turn_instance_id: adoptForTurn.turn_instance_id ?? null,
        executor: executorIdentity,
      },
    };
  }

  // Passive readback (no new Turn adoption). Never inherit an adopted snapshot across Goal recreation.
  const rawAdopted = jsonObject(params.adopted_snapshot);
  const sameGoalLifetime =
    rawAdopted !== null
    && (rawAdopted.goal_instance_id ?? null) === (sessionIdentity.goal_instance_id ?? null);
  const adopted = sameGoalLifetime ? rawAdopted : null;

  // Re-evaluate live capability/permission preflight for current configured settings.
  const preflight = evaluateRuntimeOperators(configured, caps);

  let effectiveSnapshot: JsonObject;
  if (adopted !== null) {
    // Re-evaluate live capability/permission shifts on readback if requested by Workbench overlay,
    // while keeping the turn's actually adopted configured basis when another config is pending.
    if (params.overlay_live_capabilities === true && adopted.configured_fingerprint === configuredFp) {
      const updatedLaunchFp = computeLaunchFingerprint({
        sessionIdentity,
        executorIdentity: jsonObject(adopted.executor) ?? executorIdentity,
        effectiveFingerprint: preflight.effectiveFingerprint,
        roleLaunchFingerprint:
          typeof adopted.role_launch_fingerprint === "string" ? adopted.role_launch_fingerprint : roleLaunchFp,
      });
      effectiveSnapshot = {
        ...adopted,
        effective_fingerprint: preflight.effectiveFingerprint,
        launch_fingerprint: updatedLaunchFp,
        autoFold: preflight.autoFold,
        metaDecisionOperators: preflight.metaDecisionOperators,
        degraded_operators: preflight.degradedOperators,
      };
    } else {
      effectiveSnapshot = adopted;
    }
  } else {
    effectiveSnapshot = buildBaselineUnadoptedEffective();
  }

  const adoptedConfiguredFp =
    adopted !== null && typeof adopted.configured_fingerprint === "string"
      ? adopted.configured_fingerprint
      : null;

  let lifecycleState: ManagedOperatorLifecycleState;
  let pendingNextTurn: JsonObject | null = null;

  if (adoptedConfiguredFp !== null && adoptedConfiguredFp === configuredFp) {
    lifecycleState = "effective";
  } else if (activeTurnId !== null || adoptedConfiguredFp !== null || explicitlyConfigured) {
    lifecycleState = "pending_next_turn";
    pendingNextTurn = {
      reason: activeTurnId !== null ? "active_turn_in_flight" : "awaiting_next_turn_dispatch",
      active_turn_id: activeTurnId,
      target_configured_fingerprint: configuredFp,
      target_effective_fingerprint_preview: preflight.effectiveFingerprint,
      preset: configured.preset,
      autoFold: configured.autoFold,
      autoFoldThresholds: configured.autoFoldThresholds,
      metaDecisionOperators: configured.metaDecisionOperators,
      preflight_effective: {
        autoFold: preflight.autoFold,
        metaDecisionOperators: preflight.metaDecisionOperators,
        degraded_operators: preflight.degradedOperators,
      },
    };
  } else {
    lifecycleState = "configured";
  }

  const effectiveFp = String(effectiveSnapshot.effective_fingerprint ?? preflight.effectiveFingerprint);
  const currentRoleFp =
    typeof effectiveSnapshot.role_launch_fingerprint === "string"
      ? effectiveSnapshot.role_launch_fingerprint
      : roleLaunchFp;
  const launchFp =
    typeof effectiveSnapshot.launch_fingerprint === "string"
      ? effectiveSnapshot.launch_fingerprint
      : computeLaunchFingerprint({
          sessionIdentity,
          executorIdentity,
          effectiveFingerprint: effectiveFp,
          roleLaunchFingerprint: currentRoleFp,
        });

  return {
    schema_version: MANAGED_OPERATOR_READBACK_SCHEMA,
    state: lifecycleState,
    configured,
    pending_next_turn: pendingNextTurn,
    effective: effectiveSnapshot,
    launch_fingerprint: {
      schema_version: MANAGED_LAUNCH_FINGERPRINT_SCHEMA,
      state: lifecycleState,
      launch_fingerprint: launchFp,
      configured_fingerprint: configuredFp,
      effective_fingerprint: effectiveFp,
      pending_configured_fingerprint: pendingNextTurn ? configuredFp : null,
      role_launch_fingerprint: currentRoleFp,
      adopted_turn_id: effectiveSnapshot.adopted_turn_id ?? null,
      adopted_turn_instance_id: effectiveSnapshot.adopted_turn_instance_id ?? null,
      executor: jsonObject(effectiveSnapshot.executor) ?? executorIdentity,
    },
  };
}

function isAdvancingTurnRecord(record: JsonObject): boolean {
  const kind = typeof record.result_kind === "string" ? record.result_kind : "";
  const outcome = typeof record.delivery_outcome === "string" ? record.delivery_outcome : "";
  if (record.validation_passed === false) return false;
  if (kind === "validated_completion") return true;
  if (kind === "validated_progress" || kind === "replan_required") {
    return outcome === "outcome_progress" || outcome === "primary_goal_outcome";
  }
  return false;
}

function isNoProgressTurnRecord(record: JsonObject): boolean {
  const kind = typeof record.result_kind === "string" ? record.result_kind : "";
  const outcome = typeof record.delivery_outcome === "string" ? record.delivery_outcome : "";
  if (record.validation_passed === false) return true;
  if (kind === "repair_required" || kind === "iteration_failed" || kind === "validation_failed") {
    return true;
  }
  if ((kind === "validated_progress" || kind === "replan_required") && outcome === "outcome_gap") {
    return true;
  }
  return false;
}

/**
 * Evaluate consecutive no-progress stagnation for `stagnationSelectiveReset`
 * (`checkpoint_context_refresh`) and `sessionRetrievalGated` (`T_gated`).
 */
export function evaluateStagnationSelectiveReset(params: JsonObject): JsonObject {
  const enabled = params.enabled === true;
  const threshold = optionalBoundedInt(params.no_progress_turn_threshold, "no_progress_turn_threshold", 2, 16)
    ?? DEFAULT_STAGNATION_THRESHOLD;
  const maxFacts = optionalBoundedInt(params.max_failed_facts, "max_failed_facts", 1, 12)
    ?? DEFAULT_MAX_FAILED_FACTS;
  const rawTurns = Array.isArray(params.recent_turns) ? params.recent_turns : [];
  const lastRefreshTurnId = optionalNonEmptyString(params.last_refresh_after_turn_id, "last_refresh_after_turn_id");

  let consecutiveNoProgress = 0;
  let turnsSinceLastRefresh = 0;
  let sawRefreshAnchor = lastRefreshTurnId === null;
  const failedFacts: string[] = [];
  let latestAdvancingArtifact: JsonObject | null = null;

  for (const raw of rawTurns) {
    const row = jsonObject(raw);
    if (!row) continue;
    if (isAdvancingTurnRecord(row)) {
      latestAdvancingArtifact = {
        turn_id: typeof row.turn_id === "string" ? row.turn_id : null,
        todo_id: typeof row.todo_id === "string" ? row.todo_id : null,
        result_kind: typeof row.result_kind === "string" ? row.result_kind : null,
        summary: typeof row.summary === "string" ? row.summary.slice(0, 240) : null,
      };
    }
    if (!sawRefreshAnchor && typeof row.turn_id === "string" && row.turn_id === lastRefreshTurnId) {
      sawRefreshAnchor = true;
      turnsSinceLastRefresh = 0;
      continue;
    }
    if (sawRefreshAnchor) {
      turnsSinceLastRefresh += 1;
    }
  }
  if (!sawRefreshAnchor) {
    // `lastRefreshTurnId` aged out of the bounded `recent_turns` window, so at
    // least `rawTurns.length` turns have elapsed since that selective refresh.
    turnsSinceLastRefresh = rawTurns.length;
  }

  for (let idx = rawTurns.length - 1; idx >= 0; idx -= 1) {
    const row = jsonObject(rawTurns[idx]);
    if (!row) continue;
    if (isAdvancingTurnRecord(row)) break;
    if (isNoProgressTurnRecord(row)) {
      consecutiveNoProgress += 1;
      const summary = typeof row.summary === "string" ? row.summary.trim().replace(/\s+/g, " ").slice(0, 200) : "";
      const kind = typeof row.result_kind === "string" ? row.result_kind : "no_progress";
      const todoId = typeof row.todo_id === "string" && row.todo_id ? `${row.todo_id}: ` : "";
      const fact = `${todoId}[${kind}] ${summary || "no verified progress"}`.slice(0, 220);
      if (failedFacts.length < maxFacts && !failedFacts.includes(fact)) {
        failedFacts.push(fact);
      }
    }
  }

  const ratchetIncumbent = jsonObject(params.incumbent_checkpoint);
  const preservedBestArtifact: JsonObject | null = ratchetIncumbent
    ? {
        source: "checkpoint_ratchet",
        checkpoint_id: ratchetIncumbent.checkpoint_id ?? null,
        tree_oid: ratchetIncumbent.tree_oid ?? null,
        todo_id: ratchetIncumbent.todo_id ?? null,
        authoritative_value: ratchetIncumbent.authoritative_value ?? null,
      }
    : latestAdvancingArtifact
      ? {
          source: "validated_turn_history",
          ...latestAdvancingArtifact,
        }
      : null;

  const troubleshootingActive = consecutiveNoProgress >= 1 || params.retry_or_repair === true;
  const stagnationDetected = consecutiveNoProgress >= threshold;
  const eligibleSinceLastRefresh = lastRefreshTurnId === null || turnsSinceLastRefresh >= threshold;
  const shouldRefreshPrefix = enabled && stagnationDetected && eligibleSinceLastRefresh;

  const tailRow = rawTurns.length > 0 ? jsonObject(rawTurns[rawTurns.length - 1]) : null;
  const refreshAnchorTurnId =
    tailRow && typeof tailRow.turn_id === "string" ? tailRow.turn_id : null;

  const refreshPayload: JsonObject | null = shouldRefreshPrefix
    ? {
        schema_version: MANAGED_CHECKPOINT_REFRESH_SCHEMA,
        trigger: "consecutive_no_progress_stagnation",
        consecutive_no_progress_turns: consecutiveNoProgress,
        threshold,
        anchor_turn_id: refreshAnchorTurnId,
        preserved_best_artifact: preservedBestArtifact,
        failed_facts: [...failedFacts].reverse(),
        mandate:
          "Conversation prefix was selectively refreshed after consecutive no-progress turns. " +
          "Anchor on preserved_best_artifact and current Goal/Todo state, and do not repeat approaches listed in failed_facts.",
      }
    : null;

  return {
    consecutive_no_progress_turns: consecutiveNoProgress,
    troubleshooting_active: troubleshootingActive,
    stagnation_detected: stagnationDetected,
    should_refresh_prefix: shouldRefreshPrefix,
    refresh_anchor_turn_id: shouldRefreshPrefix ? refreshAnchorTurnId : lastRefreshTurnId,
    preserved_best_artifact: preservedBestArtifact,
    failed_facts: [...failedFacts].reverse(),
    checkpoint_context_refresh: refreshPayload,
  };
}

/** Pure projection for `publicSession` sidecar summaries owned by `managed_operator_config`. */
export function projectManagedOperatorPublicSessionSummary(
  loaded: unknown,
  payload: JsonObject,
): JsonObject | null {
  const record = jsonObject(loaded);
  if (!record) return null;
  const sid = String(payload.session_id ?? "");
  const currentGoalInstanceId = Object.hasOwn(payload, "goal_instance_id")
    ? (payload.goal_instance_id ?? null)
    : null;
  const recordGoalInstanceId = Object.hasOwn(record, "goal_instance_id")
    ? (record.goal_instance_id ?? null)
    : null;
  if (
    !sid ||
    String(record.session_id ?? "") !== sid ||
    String(record.goal_id ?? "") !== String(payload.goal_id ?? "") ||
    String(record.managed_agent_id ?? "") !== String(payload.managed_agent_id ?? "") ||
    recordGoalInstanceId !== currentGoalInstanceId
  ) {
    return null;
  }
  const overrideObj = jsonObject(record.session_override);
  const sessionOverride = overrideObj && Object.keys(overrideObj).length > 0 ? overrideObj : null;
  const lastObj = jsonObject(record.last_configured);
  const lastConfigured = lastObj && Object.keys(lastObj).length > 0 ? lastObj : null;
  const adoptedObj = jsonObject(record.adopted_snapshot);
  const adopted = adoptedObj && Object.keys(adoptedObj).length > 0 ? adoptedObj : null;
  const explicitlyConfigured = record.explicitly_configured === true;
  if (!explicitlyConfigured && adopted === null && sessionOverride === null) {
    return null;
  }
  const configured =
    sessionOverride !== null
      ? resolveManagedOperatorConfig({ session_override: sessionOverride })
      : lastConfigured !== null
        ? { ...lastConfigured }
        : resolveManagedOperatorConfig({});
  const evaluated = evaluateManagedOperatorEffectiveState({
    configured,
    explicitly_configured: explicitlyConfigured || configured.source !== "default",
    active_turn_id: Object.hasOwn(payload, "active_turn_id") ? (payload.active_turn_id ?? null) : null,
    adopted_snapshot: adopted,
    session_identity: {
      session_id: payload.session_id ?? null,
      goal_id: payload.goal_id ?? null,
      goal_instance_id: currentGoalInstanceId,
      managed_agent_id: payload.managed_agent_id ?? null,
    },
  });
  return {
    schema_version: "loopx_managed_operator_session_summary_v0",
    state: evaluated.state ?? null,
    preset: configured.preset ?? null,
    autoFold: configured.autoFold ?? null,
    metaDecisionOperators: configured.metaDecisionOperators ?? null,
    configured_fingerprint: configured.configured_fingerprint ?? null,
    effective_fingerprint: adopted ? (adopted.effective_fingerprint ?? null) : null,
    launch_fingerprint: adopted ? (adopted.launch_fingerprint ?? null) : null,
    adopted_turn_id: adopted ? (adopted.adopted_turn_id ?? null) : null,
  };
}
