import {createHash} from "node:crypto";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
export {
  DEFAULT_TODO_FOLD_MAX_OBS_BYTES,
  MAX_TODO_FOLD_MAX_OBS_BYTES,
  MIN_TODO_FOLD_MAX_OBS_BYTES,
  evaluateObsNextCommand,
  splitObsCommandTokens,
  validateReadOnlyObsCommand,
} from "./semantic_unit_obs_safety.ts";
export type {
  EvaluatedObsNextCommand,
  ObsCommandSafetyDecision,
} from "./semantic_unit_obs_safety.ts";

export const SEMANTIC_UNIT_ANCHOR_SCHEMA_VERSION = "loopx_semantic_unit_anchor_v0" as const;
export const SEMANTIC_UNIT_FOLD_SWAP_SCHEMA_VERSION = "loopx_semantic_unit_fold_swap_v0" as const;

export const DEFAULT_TODO_FOLD_MIN_NET_SAVINGS_TOKENS = 64;
export const DEFAULT_TODO_FOLD_AMORTIZATION_DIVISOR = 20;
export const MAX_TODO_FOLD_FAILURE_FACTS = 32;
export const MAX_TODO_FOLD_OPEN_OBLIGATIONS = 64;
export const MAX_TODO_FOLD_FACT_LENGTH = 512;

export const BARE_SHA256_RE = BARE_SHA256_PATTERN;

export const HOST_WIRE_EXCLUDED_PREFETCH_FIELDS: ReadonlySet<string> = new Set([
  "potential_bytes_saved",
  "bytes_saved",
  "net_savings_bytes",
  "baseline_tokens",
  "hydrated_tokens",
  "baseline_tokens_verified",
  "net_savings_tokens",
  "cold_prefill_amortization_tokens",
  "amortized_net_savings_tokens",
  "min_net_savings_tokens",
  "rendered_prompt_baseline_bytes",
  "rendered_prompt_delivered_bytes",
  "rendered_prompt_delta_bytes",
  "rendered_prompt_baseline_tokens",
  "rendered_prompt_delivered_tokens",
  "rendered_prompt_delta_tokens",
  "tokenizer",
]);

export const HOST_WIRE_EXCLUDED_SEMANTIC_UNIT_AUDIT_FIELDS: ReadonlySet<string> = new Set([
  "persistence",
  "anchor_recorded",
  "covered_exploratory_digests",
  ...HOST_WIRE_EXCLUDED_PREFETCH_FIELDS,
]);

export const HOST_WIRE_EXCLUDED_FOLD_TEXT_FIELDS: ReadonlySet<string> = new Set([
  "replacement_text",
  "receipt_mu",
  "obs_next_cmd",
  "preserved_failure_facts",
  "preserved_open_obligations",
  "error_observation",
]);

export interface SemanticUnitTokenBudgetResult {
  readonly passed: boolean;
  readonly fallback_reason: string | null;
  readonly baseline_tokens: number;
  readonly replacement_tokens: number;
  readonly net_savings_tokens: number;
  readonly cold_prefill_amortization_tokens: number;
  readonly amortized_net_savings_tokens: number;
  readonly min_net_savings_tokens: number;
}

export const MODEL_PREFIX_STATE_REUSE_MODES = [
  "token_prefix_kv",
  "semantic_anchor_checkpoint",
  "append_only_evolving_state",
  "explicit_breakpoint_required",
] as const;

export type ModelPrefixStateReuseMode = (typeof MODEL_PREFIX_STATE_REUSE_MODES)[number];

const SHARED_MODEL_PREFIX_REUSE_MODE_SET: ReadonlySet<string> = new Set<string>(
  MODEL_PREFIX_STATE_REUSE_MODES,
);

export interface SharedModelPrefixStateCapabilitiesInput {
  readonly modelId?: string | null | undefined;
  readonly servingEngine?: string | null | undefined;
  readonly prefixStateReuseMode?: string | null | undefined;
  readonly thinkingMode?: boolean | null | undefined;
  readonly semanticAnchorCheckpoints?: boolean | null | undefined;
  readonly anchorCacheBreakpointPlaced?: boolean | null | undefined;
  readonly intraTurnReasoningKvChain?: boolean | null | undefined;
}

export interface ResolvedModelPrefixStateProfile {
  readonly model_id: string | null;
  readonly serving_engine: string | null;
  readonly prefix_state_reuse_mode: ModelPrefixStateReuseMode;
  readonly intra_turn_reasoning_kv_chain: boolean;
  readonly semantic_anchor_checkpoints: boolean;
  readonly anchor_cache_breakpoint_placed: boolean;
  readonly source: "explicit_capability" | "model_family_default" | "baseline_default";
}

function cleanOptionalString(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

export function isHybridEvolvingStateModelId(normalizedModelId: string): boolean {
  return (
    normalizedModelId.startsWith("deepseek-v4")
    || normalizedModelId.includes("/deepseek-v4")
    || normalizedModelId.startsWith("qwen3.6")
    || normalizedModelId.includes("/qwen3.6")
    || normalizedModelId.startsWith("kimi-k3")
    || normalizedModelId.includes("/kimi-k3")
  );
}

export function isDeepSeekReasoningModelId(
  normalizedModelId: string,
  thinkingMode: boolean,
): boolean {
  if (
    normalizedModelId.startsWith("deepseek-reasoner")
    || normalizedModelId.includes("/deepseek-reasoner")
  ) {
    return true;
  }
  return (
    thinkingMode
    && (
      normalizedModelId.startsWith("deepseek-v3")
      || normalizedModelId.includes("/deepseek-v3")
      || normalizedModelId.startsWith("deepseek-chat")
      || normalizedModelId.includes("/deepseek-chat")
    )
  );
}

export function isValidModelPrefixStateReuseMode(
  value: string,
): value is ModelPrefixStateReuseMode {
  return SHARED_MODEL_PREFIX_REUSE_MODE_SET.has(value);
}

export function resolveSharedModelPrefixStateCapabilities(
  input: SharedModelPrefixStateCapabilitiesInput,
): ResolvedModelPrefixStateProfile {
  const modelId = cleanOptionalString(input.modelId);
  const normalizedModelId = modelId ? modelId.toLowerCase() : "";
  const servingEngine = cleanOptionalString(input.servingEngine);
  const normalizedEngine = servingEngine ? servingEngine.toLowerCase() : "";
  const rawExplicitMode = cleanOptionalString(input.prefixStateReuseMode);
  const explicitMode =
    rawExplicitMode !== null && isValidModelPrefixStateReuseMode(rawExplicitMode)
      ? rawExplicitMode
      : null;
  const thinkingMode = input.thinkingMode === true;
  const semanticAnchorCheckpoints =
    input.semanticAnchorCheckpoints === true
    || normalizedEngine === "freetoken"
    || explicitMode === "semantic_anchor_checkpoint";
  const anchorBreakpointPlaced = input.anchorCacheBreakpointPlaced === true;
  const explicitReasoningChain =
    typeof input.intraTurnReasoningKvChain === "boolean"
      ? input.intraTurnReasoningKvChain
      : null;

  if (explicitMode !== null) {
    return {
      model_id: modelId,
      serving_engine: servingEngine,
      prefix_state_reuse_mode: explicitMode,
      intra_turn_reasoning_kv_chain:
        explicitReasoningChain ?? isDeepSeekReasoningModelId(normalizedModelId, thinkingMode),
      semantic_anchor_checkpoints: semanticAnchorCheckpoints,
      anchor_cache_breakpoint_placed: anchorBreakpointPlaced,
      source: "explicit_capability",
    };
  }

  if (normalizedModelId) {
    if (isHybridEvolvingStateModelId(normalizedModelId)) {
      return {
        model_id: modelId,
        serving_engine: servingEngine,
        prefix_state_reuse_mode: semanticAnchorCheckpoints
          ? "semantic_anchor_checkpoint"
          : "append_only_evolving_state",
        intra_turn_reasoning_kv_chain: explicitReasoningChain ?? false,
        semantic_anchor_checkpoints: semanticAnchorCheckpoints,
        anchor_cache_breakpoint_placed: anchorBreakpointPlaced,
        source: "model_family_default",
      };
    }
    if (normalizedModelId.startsWith("claude-") || normalizedModelId.includes("/claude-")) {
      return {
        model_id: modelId,
        serving_engine: servingEngine,
        prefix_state_reuse_mode: "explicit_breakpoint_required",
        intra_turn_reasoning_kv_chain: explicitReasoningChain ?? false,
        semantic_anchor_checkpoints: false,
        anchor_cache_breakpoint_placed: anchorBreakpointPlaced,
        source: "model_family_default",
      };
    }
    return {
      model_id: modelId,
      serving_engine: servingEngine,
      prefix_state_reuse_mode: "token_prefix_kv",
      intra_turn_reasoning_kv_chain:
        explicitReasoningChain ?? isDeepSeekReasoningModelId(normalizedModelId, thinkingMode),
      semantic_anchor_checkpoints: semanticAnchorCheckpoints,
      anchor_cache_breakpoint_placed: anchorBreakpointPlaced,
      source: "model_family_default",
    };
  }

  return {
    model_id: null,
    serving_engine: servingEngine,
    prefix_state_reuse_mode: "token_prefix_kv",
    intra_turn_reasoning_kv_chain: explicitReasoningChain ?? false,
    semantic_anchor_checkpoints: semanticAnchorCheckpoints,
    anchor_cache_breakpoint_placed: anchorBreakpointPlaced,
    source: "baseline_default",
  };
}

export function evaluateSpanFoldPrefixCacheRetention(
  profile: ResolvedModelPrefixStateProfile,
  boundaryKind: string,
): {readonly coldPrefixRebuilt: boolean; readonly invalidationReason: string | null} {
  if (profile.prefix_state_reuse_mode === "append_only_evolving_state") {
    return {
      coldPrefixRebuilt: true,
      invalidationReason: "evolving_state_without_semantic_anchor",
    };
  }
  if (profile.prefix_state_reuse_mode === "explicit_breakpoint_required") {
    if (!profile.anchor_cache_breakpoint_placed) {
      return {
        coldPrefixRebuilt: true,
        invalidationReason: "missing_explicit_anchor_cache_breakpoint",
      };
    }
    return {coldPrefixRebuilt: false, invalidationReason: null};
  }
  if (profile.prefix_state_reuse_mode === "semantic_anchor_checkpoint") {
    if (boundaryKind === "active_hypothesis") {
      return {
        coldPrefixRebuilt: true,
        invalidationReason: "non_quiescent_boundary_misses_semantic_anchor",
      };
    }
    return {coldPrefixRebuilt: false, invalidationReason: null};
  }
  if (profile.intra_turn_reasoning_kv_chain && boundaryKind === "active_hypothesis") {
    return {
      coldPrefixRebuilt: true,
      invalidationReason: "active_hypothesis_breaks_reasoning_kv_chain",
    };
  }
  return {coldPrefixRebuilt: false, invalidationReason: null};
}

export function resolveSpanFoldColdAmortizationTokens(params: {
  readonly coldPrefixRebuilt: boolean;
  readonly parentPrefixTokens: number;
  readonly replacementTokens: number;
  readonly configuredColdPrefillAmortizationTokens?: number | null | undefined;
  readonly defaultForWarmPrefix?: "zero" | "replacement_amortized" | undefined;
}): number {
  if (
    params.configuredColdPrefillAmortizationTokens !== undefined
    && params.configuredColdPrefillAmortizationTokens !== null
  ) {
    return params.configuredColdPrefillAmortizationTokens;
  }
  const warmDefault =
    params.defaultForWarmPrefix === "replacement_amortized"
      ? Math.ceil(Math.max(0, params.replacementTokens) / DEFAULT_TODO_FOLD_AMORTIZATION_DIVISOR)
      : 0;
  if (!params.coldPrefixRebuilt) {
    return warmDefault;
  }
  const parentAmortized = Math.ceil(
    Math.max(0, params.parentPrefixTokens) / DEFAULT_TODO_FOLD_AMORTIZATION_DIVISOR,
  );
  return Math.max(parentAmortized, warmDefault);
}

export interface HostHistoryErasureSafetyInput {
  readonly hostId?: string | null | undefined;
  readonly supportedCapabilities?: readonly string[] | null | undefined;
  readonly surfaceOp?: "replace" | "append" | null | undefined;
  readonly iterationContext?: "resume" | "fresh" | null | undefined;
  readonly sessionAction?: string | null | undefined;
  readonly forcedSessionMode?: "dynamic" | "resume_locked" | "fresh_only" | null | undefined;
}

export interface HostHistoryErasureSafetyDecision {
  readonly erasesNativeHistory: boolean;
  readonly executionMode:
    | "in_session_surface_replace"
    | "hook_span_fold"
    | "fresh_session_boundary"
    | "retain_native_keep_raw";
  readonly fallbackReason: string | null;
}

export type SemanticUnitSourceNumbers = WeakMap<object, Map<string, string>>;

export interface SemanticUnitSourceNumberToken {
  readonly path: readonly (string | number)[];
  readonly token: string;
}

export function sha256Hex(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

function unicodeCodePointCompare(left: string, right: string): number {
  let i = 0;
  let j = 0;
  while (i < left.length && j < right.length) {
    const a = left.codePointAt(i)!;
    const b = right.codePointAt(j)!;
    if (a !== b) return a < b ? -1 : 1;
    i += a > 0xffff ? 2 : 1;
    j += b > 0xffff ? 2 : 1;
  }
  return left.length - right.length;
}

/**
 * Index validated path-based source number spellings onto their parent containers so
 * canonical JSON digests preserve Python v0 float/large-int formatting (e.g. `1.0`, `-0.0`, `1e-05`).
 */
export function indexSourceNumberTokens(
  root: unknown,
  tokens?: readonly SemanticUnitSourceNumberToken[] | null,
): SemanticUnitSourceNumbers | undefined {
  if (!tokens || tokens.length === 0 || root === null || typeof root !== "object") {
    return undefined;
  }
  const map: SemanticUnitSourceNumbers = new WeakMap();
  for (const entry of tokens) {
    const {path, token} = entry;
    if (!path.length) continue;
    let parent: unknown = root;
    let reachable = true;
    for (let i = 0; i < path.length - 1; i++) {
      if (parent === null || typeof parent !== "object") {
        reachable = false;
        break;
      }
      const key = path[i]!;
      parent = (parent as Record<string | number, unknown>)[key];
    }
    if (!reachable || parent === null || typeof parent !== "object") continue;
    const leafKey = String(path[path.length - 1]!);
    let containerMap = map.get(parent);
    if (!containerMap) {
      containerMap = new Map<string, string>();
      map.set(parent, containerMap);
    }
    containerMap.set(leafKey, token);
  }
  return map;
}

/**
 * Parse a JSON string while preserving raw numeric tokens that differ from JS `JSON.stringify`
 * (such as `1.0`, `-0.0`, `1e-05`, or >2^53 integers) via ES2024 JSON.parse `context.source`.
 */
export function parseJsonWithSourceNumbers(encoded: string): {
  readonly value: unknown;
  readonly numbers: SemanticUnitSourceNumbers;
} {
  const numbers: SemanticUnitSourceNumbers = new WeakMap();
  const value: unknown = JSON.parse(
    encoded,
    function (
      this: unknown,
      key: string,
      item: unknown,
      context?: {readonly source?: string},
    ) {
      if (
        typeof item === "number"
        && Number.isFinite(item)
        && context?.source !== undefined
        && context.source !== JSON.stringify(item)
        && this !== null
        && typeof this === "object"
      ) {
        let fields = numbers.get(this);
        if (!fields) {
          fields = new Map<string, string>();
          numbers.set(this, fields);
        }
        fields.set(key, context.source);
      }
      return item;
    },
  );
  return {value, numbers};
}

/**
 * Deterministic compact JSON encoding matching Python `json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(",", ":"))`.
 */
export function stableJsonStringify(
  value: unknown,
  sourceNumbers?: SemanticUnitSourceNumbers,
): string {
  if (value === null || value === undefined) {
    return "null";
  }
  if (typeof value === "boolean" || typeof value === "string") {
    return JSON.stringify(value);
  }
  if (typeof value === "number") {
    return Number.isFinite(value) ? JSON.stringify(value) : "null";
  }
  if (Array.isArray(value)) {
    const containerNumbers = sourceNumbers?.get(value);
    const encodedItems = value.map((item, idx) => {
      if (typeof item === "number" && Number.isFinite(item)) {
        const token = containerNumbers?.get(String(idx));
        if (token !== undefined) return token;
      }
      return stableJsonStringify(item, sourceNumbers);
    });
    return `[${encodedItems.join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const containerNumbers = sourceNumbers?.get(record);
    const keys = Object.keys(record).sort(unicodeCodePointCompare);
    const entries: string[] = [];
    for (const key of keys) {
      const prop = record[key];
      if (prop === undefined) continue;
      let encodedProp: string;
      if (typeof prop === "number" && Number.isFinite(prop)) {
        const token = containerNumbers?.get(key);
        encodedProp = token !== undefined ? token : JSON.stringify(prop);
      } else {
        encodedProp = stableJsonStringify(prop, sourceNumbers);
      }
      entries.push(`${JSON.stringify(key)}:${encodedProp}`);
    }
    return `{${entries.join(",")}}`;
  }
  return "null";
}

export function approximateUtf8Tokens(text: string): number {
  const bytes = Buffer.byteLength(text, "utf8");
  return bytes === 0 ? 0 : Math.ceil(bytes / 4);
}

/**
 * Deduplicate and union primary + secondary fact strings, preserving first-seen order.
 */
export function mergeSemanticUnitFactLists(
  primary?: readonly unknown[] | null,
  secondary?: readonly unknown[] | null,
): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const list of [primary, secondary]) {
    if (!Array.isArray(list)) continue;
    for (const item of list) {
      if (typeof item !== "string") continue;
      const trimmed = item.trim();
      if (!trimmed || seen.has(trimmed)) continue;
      seen.add(trimmed);
      out.push(trimmed);
    }
  }
  return out;
}

/**
 * Fail closed when fact count exceeds `maxCount` or any individual item exceeds 512 chars.
 */
export function exceedsSemanticUnitFactBudget(
  values: readonly string[],
  maxCount: number,
): boolean {
  return (
    values.length > maxCount
    || values.some((item) => item.length > MAX_TODO_FOLD_FACT_LENGTH)
  );
}

function asPlainRecord(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function formatSemanticUnitReceiptText(params: {
  readonly todoId: string;
  readonly completionReceiptId: string;
  readonly sha256: string;
  readonly turnInstanceId: string;
  readonly contextEpoch: string;
  readonly prefixDigest: string;
  readonly reclaimRange: readonly [number, number];
  readonly exitCode: number;
  readonly sourceRefPath: string;
  readonly sourceRefSha256: string;
  readonly failureFacts: readonly string[];
  readonly openObligations: readonly string[];
  readonly obsOutput?: string | null | undefined;
}): string {
  const lines = [
    "[Semantic-Unit Fold Receipt mu | trust=tool]",
    `todo_id: ${params.todoId}`,
    `completion_receipt_id: ${params.completionReceiptId}`,
    `completion_sha256: ${params.sha256}`,
    `turn_instance_id: ${params.turnInstanceId}`,
    `context_epoch: ${params.contextEpoch}`,
    `prefix_digest: ${params.prefixDigest}`,
    `reclaim_range: [${params.reclaimRange[0]}..${params.reclaimRange[1]}]`,
    `exit_code: ${String(params.exitCode)}`,
    `source_ref: ${params.sourceRefPath} (sha256:${params.sourceRefSha256})`,
    `failure_facts: ${JSON.stringify(params.failureFacts)}`,
    `open_obligations: ${JSON.stringify(params.openObligations)}`,
  ];
  if (params.obsOutput !== undefined && params.obsOutput !== null && params.obsOutput.length > 0) {
    lines.push("--- obs_next_cmd ---", params.obsOutput);
  }
  return lines.join("\n");
}

export function evaluateSemanticUnitTokenBudget(params: {
  readonly baselineTokens: number;
  readonly replacementTokens: number;
  readonly minNetSavingsTokens?: number | null | undefined;
  readonly coldPrefillAmortizationTokens?: number | null | undefined;
}): SemanticUnitTokenBudgetResult {
  const minSavings =
    params.minNetSavingsTokens !== undefined && params.minNetSavingsTokens !== null
      ? params.minNetSavingsTokens
      : DEFAULT_TODO_FOLD_MIN_NET_SAVINGS_TOKENS;
  const amortization =
    params.coldPrefillAmortizationTokens !== undefined
    && params.coldPrefillAmortizationTokens !== null
      ? params.coldPrefillAmortizationTokens
      : Math.ceil(params.replacementTokens / DEFAULT_TODO_FOLD_AMORTIZATION_DIVISOR);
  const rawNet = params.baselineTokens - params.replacementTokens;
  const amortizedNet = rawNet - amortization;
  const passed = rawNet > 0 && amortizedNet >= minSavings;
  return {
    passed,
    fallback_reason: passed ? null : "negative_net_savings",
    baseline_tokens: params.baselineTokens,
    replacement_tokens: params.replacementTokens,
    net_savings_tokens: rawNet,
    cold_prefill_amortization_tokens: amortization,
    amortized_net_savings_tokens: amortizedNet,
    min_net_savings_tokens: minSavings,
  };
}

/**
 * Enforce real native-history-erasure semantics aligned with HostCapabilities (#9711/#9864).
 * Actual dispatch (`sessionAction`) and verified host capabilities take precedence over
 * config requests (`surfaceOp=replace` only requests in-session replacement when the host
 * actually advertises `in_tree_span_fold`).
 */
export function evaluateHostHistoryErasureSafety(
  input: HostHistoryErasureSafetyInput,
): HostHistoryErasureSafetyDecision {
  const caps = new Set<string>(input.supportedCapabilities ?? []);
  const supportsInTreeSurfaceReplace = caps.has("in_tree_span_fold");
  const supportsHookSpanFold = caps.has("fold_and_prefetch");
  const supportsSpanFold = supportsInTreeSurfaceReplace || supportsHookSpanFold;
  const retainsNativeResumeHistory =
    caps.has("managed_thread_resume") && !supportsSpanFold;
  const forcedMode = input.forcedSessionMode ?? null;
  const iterCtx = input.iterationContext ?? null;
  const sessionAction = input.sessionAction ?? null;
  const isResumingSession =
    sessionAction === "resume" || sessionAction === "reuse";
  const isFreshSessionDispatch = sessionAction === "start_new";

  if (
    input.surfaceOp === "append"
    && !isFreshSessionDispatch
    && (forcedMode === "resume_locked" || iterCtx !== "fresh")
  ) {
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  if (forcedMode === "resume_locked" && !supportsSpanFold) {
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  if (isResumingSession) {
    if (supportsInTreeSurfaceReplace && input.surfaceOp === "replace") {
      return {
        erasesNativeHistory: true,
        executionMode: "in_session_surface_replace",
        fallbackReason: null,
      };
    }
    if (supportsHookSpanFold) {
      return {
        erasesNativeHistory: true,
        executionMode: "hook_span_fold",
        fallbackReason: null,
      };
    }
    if (supportsInTreeSurfaceReplace) {
      return {
        erasesNativeHistory: true,
        executionMode: "in_session_surface_replace",
        fallbackReason: null,
      };
    }
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  if (supportsInTreeSurfaceReplace && input.surfaceOp === "replace") {
    return {
      erasesNativeHistory: true,
      executionMode: "in_session_surface_replace",
      fallbackReason: null,
    };
  }
  if (supportsHookSpanFold) {
    return {
      erasesNativeHistory: true,
      executionMode: "hook_span_fold",
      fallbackReason: null,
    };
  }
  if (supportsInTreeSurfaceReplace) {
    return {
      erasesNativeHistory: true,
      executionMode: "in_session_surface_replace",
      fallbackReason: null,
    };
  }
  if (isFreshSessionDispatch || iterCtx === "fresh") {
    return {
      erasesNativeHistory: true,
      executionMode: "fresh_session_boundary",
      fallbackReason: null,
    };
  }
  if (retainsNativeResumeHistory && iterCtx === "resume") {
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  if (iterCtx === "resume" && input.hostId) {
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  return {
    erasesNativeHistory: true,
    executionMode: "fresh_session_boundary",
    fallbackReason: null,
  };
}

export function stripInternalSemanticUnitFoldAuditFields(
  foldReceipt: Record<string, unknown>,
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(foldReceipt)) {
    if (!HOST_WIRE_EXCLUDED_SEMANTIC_UNIT_AUDIT_FIELDS.has(key)) {
      out[key] = value;
    }
  }
  return out;
}

export function compactSemanticUnitFoldWireFields(
  foldReceipt: Record<string, unknown>,
): Record<string, unknown> {
  const stripped = stripInternalSemanticUnitFoldAuditFields(foldReceipt);
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(stripped)) {
    if (!HOST_WIRE_EXCLUDED_FOLD_TEXT_FIELDS.has(key)) {
      out[key] = value;
    }
  }
  return out;
}

export function isBoundExploratoryItem(
  item: unknown,
  foldedTodoId: string,
): boolean {
  if (!foldedTodoId) return false;
  const obj = asPlainRecord(item);
  if (!obj) return false;
  if (obj.replaced_by_semantic_unit_fold === true) return false;
  const rawTodo = obj.todo_id;
  const todoStr = typeof rawTodo === "string" ? rawTodo.trim() : "";
  return todoStr === foldedTodoId;
}

export function computeTurnParentPrefixDigest(params: {
  readonly request: Record<string, unknown>;
  readonly goalId: string;
  readonly agentId: string;
  readonly contextEpoch: string;
  readonly foldCfg?: Record<string, unknown> | null | undefined;
  readonly ignoreExploratoryTodoId?: string | null | undefined;
  readonly sourceNumbers?: SemanticUnitSourceNumbers | undefined;
}): string {
  const cfg = params.foldCfg ?? null;
  if (cfg && typeof cfg.prefix_digest === "string") {
    const candidate = cfg.prefix_digest.trim();
    if (candidate.length === 64) {
      return candidate;
    }
  }
  const hasFoldParentPrefix = Boolean(cfg && Object.hasOwn(cfg, "parent_prefix"));
  const parentPrefix = hasFoldParentPrefix
    ? (cfg!.parent_prefix ?? null)
    : (params.request.parent_prefix ?? null);
  const parentPrefixToken =
    typeof parentPrefix === "number"
      ? (hasFoldParentPrefix
          ? params.sourceNumbers?.get(cfg!)?.get("parent_prefix")
          : params.sourceNumbers?.get(params.request)?.get("parent_prefix"))
      : undefined;
  const retainedItems: unknown[] = [];
  let retainedItemNumbers: Map<string, string> | undefined;
  const rawExp = params.request.exploratory_context;
  const rawExpNumbers = Array.isArray(rawExp) ? params.sourceNumbers?.get(rawExp) : undefined;
  const ignoreTodo = params.ignoreExploratoryTodoId ?? null;
  if (Array.isArray(rawExp)) {
    for (let idx = 0; idx < rawExp.length; idx++) {
      const item = rawExp[idx];
      const obj = asPlainRecord(item);
      if (obj) {
        const itemTodo = typeof obj.todo_id === "string" ? obj.todo_id.trim() : "";
        if (ignoreTodo && itemTodo === ignoreTodo) {
          break;
        }
      }
      const nextIdx = retainedItems.length;
      retainedItems.push(item);
      const itemToken = rawExpNumbers?.get(String(idx));
      if (itemToken !== undefined) {
        retainedItemNumbers ??= new Map<string, string>();
        retainedItemNumbers.set(String(nextIdx), itemToken);
      }
    }
  }
  const digestEnvelope = {
    goal_id: params.goalId,
    agent_id: params.agentId,
    context_epoch: params.contextEpoch,
    parent_prefix: parentPrefix,
    retained_items: retainedItems,
  };
  let effectiveNumbers = params.sourceNumbers;
  if (parentPrefixToken !== undefined || retainedItemNumbers !== undefined) {
    effectiveNumbers ??= new WeakMap();
    if (parentPrefixToken !== undefined) {
      effectiveNumbers.set(digestEnvelope, new Map([["parent_prefix", parentPrefixToken]]));
    }
    if (retainedItemNumbers !== undefined) {
      effectiveNumbers.set(retainedItems, retainedItemNumbers);
    }
  }
  return sha256Hex(stableJsonStringify(digestEnvelope, effectiveNumbers));
}

export function partitionExploratoryContextForFold(
  request: Record<string, unknown>,
  foldedTodoId: string,
  sourceNumbers?: SemanticUnitSourceNumbers,
): {
  readonly hasFoldedInline: boolean;
  readonly retainedExploratoryContext: unknown;
  readonly baselineInlineText: string;
} {
  if (!Object.hasOwn(request, "exploratory_context")) {
    return {
      hasFoldedInline: false,
      retainedExploratoryContext: null,
      baselineInlineText: "",
    };
  }
  const rawExp = request.exploratory_context ?? null;
  if (!foldedTodoId) {
    return {
      hasFoldedInline: false,
      retainedExploratoryContext: rawExp,
      baselineInlineText: "",
    };
  }
  if (Array.isArray(rawExp)) {
    const foldedItems = rawExp.filter((item) => isBoundExploratoryItem(item, foldedTodoId));
    if (foldedItems.length === 0) {
      return {
        hasFoldedInline: false,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
      };
    }
    const retainedItems = rawExp.filter((item) => !isBoundExploratoryItem(item, foldedTodoId));
    return {
      hasFoldedInline: true,
      retainedExploratoryContext: retainedItems,
      baselineInlineText: stableJsonStringify(foldedItems, sourceNumbers),
    };
  }
  if (asPlainRecord(rawExp) !== null) {
    if (isBoundExploratoryItem(rawExp, foldedTodoId)) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: null,
        baselineInlineText: stableJsonStringify(rawExp, sourceNumbers),
      };
    }
    return {
      hasFoldedInline: false,
      retainedExploratoryContext: rawExp,
      baselineInlineText: "",
    };
  }
  return {
    hasFoldedInline: false,
    retainedExploratoryContext: rawExp,
    baselineInlineText: "",
  };
}

export function computeCoveredExploratoryDigests(params: {
  readonly recordedBaseline: unknown;
  readonly request: Record<string, unknown>;
  readonly todoId: string;
  readonly sourceNumbers?: SemanticUnitSourceNumbers | undefined;
}): string[] {
  let sourceJson =
    typeof params.recordedBaseline === "string" && params.recordedBaseline.length > 0
      ? params.recordedBaseline
      : "";
  if (!sourceJson) {
    const part = partitionExploratoryContextForFold(
      params.request,
      params.todoId,
      params.sourceNumbers,
    );
    if (!part.hasFoldedInline || !part.baselineInlineText) {
      return [];
    }
    sourceJson = part.baselineInlineText;
  }
  let parsed: unknown;
  let parsedNumbers: SemanticUnitSourceNumbers;
  try {
    const decoded = parseJsonWithSourceNumbers(sourceJson);
    parsed = decoded.value;
    parsedNumbers = decoded.numbers;
  } catch {
    return [];
  }
  if (Array.isArray(parsed)) {
    return parsed.map((item) => sha256Hex(stableJsonStringify(item, parsedNumbers)));
  }
  if (asPlainRecord(parsed) !== null) {
    return [sha256Hex(stableJsonStringify(parsed, parsedNumbers))];
  }
  return [];
}

export function partitionForCoveredFoldSpan(
  request: Record<string, unknown>,
  foldedTodoId: string,
  coveredDigestsRaw: unknown,
  sourceNumbers?: SemanticUnitSourceNumbers,
): {
  readonly hasFoldedInline: boolean;
  readonly retainedExploratoryContext: unknown;
  readonly baselineInlineText: string;
  readonly scopeMismatch: boolean;
  readonly removedRange: readonly [number, number] | "single" | null;
} {
  if (!Object.hasOwn(request, "exploratory_context")) {
    return {
      hasFoldedInline: false,
      retainedExploratoryContext: null,
      baselineInlineText: "",
      scopeMismatch: false,
      removedRange: null,
    };
  }
  const rawExp = request.exploratory_context ?? null;
  if (!foldedTodoId) {
    return {
      hasFoldedInline: false,
      retainedExploratoryContext: rawExp,
      baselineInlineText: "",
      scopeMismatch: false,
      removedRange: null,
    };
  }
  let coveredDigests: string[] | null = Array.isArray(coveredDigestsRaw)
    ? coveredDigestsRaw.filter(
        (digest): digest is string => typeof digest === "string" && BARE_SHA256_RE.test(digest),
      )
    : null;
  if (
    coveredDigests !== null
    && Array.isArray(coveredDigestsRaw)
    && coveredDigests.length !== coveredDigestsRaw.length
  ) {
    coveredDigests = null;
  }
  if (Array.isArray(rawExp)) {
    const boundPositions: number[] = [];
    for (let idx = 0; idx < rawExp.length; idx++) {
      if (isBoundExploratoryItem(rawExp[idx], foldedTodoId)) {
        boundPositions.push(idx);
      }
    }
    if (boundPositions.length === 0) {
      return {
        hasFoldedInline: false,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
        scopeMismatch: false,
        removedRange: null,
      };
    }
    if (!coveredDigests || coveredDigests.length === 0) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
        scopeMismatch: true,
        removedRange: null,
      };
    }
    const start = boundPositions[0]!;
    const end = start + coveredDigests.length;
    if (end > rawExp.length) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
        scopeMismatch: true,
        removedRange: null,
      };
    }
    for (let i = start; i < end; i++) {
      if (!isBoundExploratoryItem(rawExp[i], foldedTodoId)) {
        return {
          hasFoldedInline: true,
          retainedExploratoryContext: rawExp,
          baselineInlineText: "",
          scopeMismatch: true,
          removedRange: null,
        };
      }
    }
    const spanItems = rawExp.slice(start, end);
    const spanDigests = spanItems.map((item) => sha256Hex(stableJsonStringify(item, sourceNumbers)));
    if (spanDigests.some((digest, idx) => digest !== coveredDigests![idx])) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
        scopeMismatch: true,
        removedRange: null,
      };
    }
    const retainedItems = [...rawExp.slice(0, start), ...rawExp.slice(end)];
    return {
      hasFoldedInline: true,
      retainedExploratoryContext: retainedItems,
      baselineInlineText: stableJsonStringify(spanItems, sourceNumbers),
      scopeMismatch: false,
      removedRange: [start, end],
    };
  }
  if (asPlainRecord(rawExp) !== null) {
    if (!isBoundExploratoryItem(rawExp, foldedTodoId)) {
      return {
        hasFoldedInline: false,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
        scopeMismatch: false,
        removedRange: null,
      };
    }
    if (
      coveredDigests !== null
      && coveredDigests.length === 1
      && sha256Hex(stableJsonStringify(rawExp, sourceNumbers)) === coveredDigests[0]
    ) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: null,
        baselineInlineText: stableJsonStringify(rawExp, sourceNumbers),
        scopeMismatch: false,
        removedRange: "single",
      };
    }
    return {
      hasFoldedInline: true,
      retainedExploratoryContext: rawExp,
      baselineInlineText: "",
      scopeMismatch: true,
      removedRange: null,
    };
  }
  return {
    hasFoldedInline: false,
    retainedExploratoryContext: rawExp,
    baselineInlineText: "",
    scopeMismatch: false,
    removedRange: null,
  };
}
