import {createHash} from "node:crypto";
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

export const BARE_SHA256_RE = /^[a-f0-9]{64}$/u;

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

export function sha256Hex(text: string): string {
  return createHash("sha256").update(text, "utf8").digest("hex");
}

/**
 * Deterministic compact JSON encoding matching Python `json.dumps(..., sort_keys=True, separators=(",", ":"))`.
 */
export function stableJsonStringify(value: unknown): string {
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
    const encodedItems = value.map((item) => stableJsonStringify(item));
    return `[${encodedItems.join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    const entries: string[] = [];
    for (const key of keys) {
      const prop = record[key];
      if (prop === undefined) continue;
      entries.push(`${JSON.stringify(key)}:${stableJsonStringify(prop)}`);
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
 */
export function evaluateHostHistoryErasureSafety(
  input: HostHistoryErasureSafetyInput,
): HostHistoryErasureSafetyDecision {
  const caps = new Set<string>(input.supportedCapabilities ?? []);
  const supportsSpanFold =
    caps.has("fold_and_prefetch") || caps.has("in_tree_span_fold");
  const retainsNativeResumeHistory =
    caps.has("managed_thread_resume") && !supportsSpanFold;
  const forcedMode = input.forcedSessionMode ?? null;
  const iterCtx = input.iterationContext ?? null;
  const sessionAction = input.sessionAction ?? null;

  if (forcedMode === "resume_locked" && !supportsSpanFold && input.surfaceOp !== "replace") {
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  if (forcedMode === "resume_locked" && input.surfaceOp === "append") {
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  if (input.surfaceOp === "replace") {
    return {
      erasesNativeHistory: true,
      executionMode: "in_session_surface_replace",
      fallbackReason: null,
    };
  }
  if (input.surfaceOp === "append" && iterCtx !== "fresh") {
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  if (supportsSpanFold) {
    return {
      erasesNativeHistory: true,
      executionMode: "hook_span_fold",
      fallbackReason: null,
    };
  }
  if (sessionAction === "start_new" || iterCtx === "fresh") {
    return {
      erasesNativeHistory: true,
      executionMode: "fresh_session_boundary",
      fallbackReason: null,
    };
  }
  if (
    retainsNativeResumeHistory
    && (iterCtx === "resume" || sessionAction === "resume" || sessionAction === "reuse")
  ) {
    return {
      erasesNativeHistory: false,
      executionMode: "retain_native_keep_raw",
      fallbackReason: "native_resume_retains_history",
    };
  }
  if (iterCtx === "resume" && input.hostId && input.hostId !== "dsh") {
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
}): string {
  const cfg = params.foldCfg ?? null;
  if (cfg && typeof cfg.prefix_digest === "string") {
    const candidate = cfg.prefix_digest.trim();
    if (candidate.length === 64) {
      return candidate;
    }
  }
  const parentPrefix =
    cfg && Object.hasOwn(cfg, "parent_prefix")
      ? (cfg.parent_prefix ?? null)
      : (params.request.parent_prefix ?? null);
  const retainedItems: unknown[] = [];
  const rawExp = params.request.exploratory_context;
  const ignoreTodo = params.ignoreExploratoryTodoId ?? null;
  if (Array.isArray(rawExp)) {
    for (const item of rawExp) {
      const obj = asPlainRecord(item);
      if (obj) {
        const itemTodo = typeof obj.todo_id === "string" ? obj.todo_id.trim() : "";
        if (ignoreTodo && itemTodo === ignoreTodo) {
          break;
        }
      }
      retainedItems.push(item);
    }
  }
  return sha256Hex(
    stableJsonStringify({
      goal_id: params.goalId,
      agent_id: params.agentId,
      context_epoch: params.contextEpoch,
      parent_prefix: parentPrefix,
      retained_items: retainedItems,
    }),
  );
}

export function partitionExploratoryContextForFold(
  request: Record<string, unknown>,
  foldedTodoId: string,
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
      baselineInlineText: stableJsonStringify(foldedItems),
    };
  }
  if (asPlainRecord(rawExp) !== null) {
    if (isBoundExploratoryItem(rawExp, foldedTodoId)) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: null,
        baselineInlineText: stableJsonStringify(rawExp),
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
}): string[] {
  let sourceJson =
    typeof params.recordedBaseline === "string" && params.recordedBaseline.length > 0
      ? params.recordedBaseline
      : "";
  if (!sourceJson) {
    const part = partitionExploratoryContextForFold(params.request, params.todoId);
    if (!part.hasFoldedInline || !part.baselineInlineText) {
      return [];
    }
    sourceJson = part.baselineInlineText;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(sourceJson);
  } catch {
    return [];
  }
  if (Array.isArray(parsed)) {
    return parsed.map((item) => sha256Hex(stableJsonStringify(item)));
  }
  if (asPlainRecord(parsed) !== null) {
    return [sha256Hex(stableJsonStringify(parsed))];
  }
  return [];
}

export function partitionForCoveredFoldSpan(
  request: Record<string, unknown>,
  foldedTodoId: string,
  coveredDigestsRaw: unknown,
): {
  readonly hasFoldedInline: boolean;
  readonly retainedExploratoryContext: unknown;
  readonly baselineInlineText: string;
  readonly scopeMismatch: boolean;
} {
  if (!Object.hasOwn(request, "exploratory_context")) {
    return {
      hasFoldedInline: false,
      retainedExploratoryContext: null,
      baselineInlineText: "",
      scopeMismatch: false,
    };
  }
  const rawExp = request.exploratory_context ?? null;
  if (!foldedTodoId) {
    return {
      hasFoldedInline: false,
      retainedExploratoryContext: rawExp,
      baselineInlineText: "",
      scopeMismatch: false,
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
      };
    }
    if (!coveredDigests || coveredDigests.length === 0) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
        scopeMismatch: true,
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
      };
    }
    for (let i = start; i < end; i++) {
      if (!isBoundExploratoryItem(rawExp[i], foldedTodoId)) {
        return {
          hasFoldedInline: true,
          retainedExploratoryContext: rawExp,
          baselineInlineText: "",
          scopeMismatch: true,
        };
      }
    }
    const spanItems = rawExp.slice(start, end);
    const spanDigests = spanItems.map((item) => sha256Hex(stableJsonStringify(item)));
    if (spanDigests.some((digest, idx) => digest !== coveredDigests![idx])) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
        scopeMismatch: true,
      };
    }
    const retainedItems = [...rawExp.slice(0, start), ...rawExp.slice(end)];
    return {
      hasFoldedInline: true,
      retainedExploratoryContext: retainedItems,
      baselineInlineText: stableJsonStringify(spanItems),
      scopeMismatch: false,
    };
  }
  if (asPlainRecord(rawExp) !== null) {
    if (!isBoundExploratoryItem(rawExp, foldedTodoId)) {
      return {
        hasFoldedInline: false,
        retainedExploratoryContext: rawExp,
        baselineInlineText: "",
        scopeMismatch: false,
      };
    }
    if (
      coveredDigests !== null
      && coveredDigests.length === 1
      && sha256Hex(stableJsonStringify(rawExp)) === coveredDigests[0]
    ) {
      return {
        hasFoldedInline: true,
        retainedExploratoryContext: null,
        baselineInlineText: stableJsonStringify(rawExp),
        scopeMismatch: false,
      };
    }
    return {
      hasFoldedInline: true,
      retainedExploratoryContext: rawExp,
      baselineInlineText: "",
      scopeMismatch: true,
    };
  }
  return {
    hasFoldedInline: false,
    retainedExploratoryContext: rawExp,
    baselineInlineText: "",
    scopeMismatch: false,
  };
}
