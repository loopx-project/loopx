import {createHash} from "node:crypto";

import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {
  optionalNonEmptyString,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";
import {
  CONTEXT_POLICY_OPERATORS,
  type ContextPolicyOperator,
  DEFAULT_COLD_PREFILL_AMORTIZATION_DIVISOR,
  DEFAULT_MIN_NET_SAVINGS_TOKENS,
  DEFAULT_TOKENIZER_ENCODING,
  validatePrefetchCommandSafety,
} from "./stage_then_swap.ts";

export const CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION = "turn_context_strategy_proposal_v0";
export const CONTEXT_STRATEGY_DECISION_SCHEMA_VERSION = "loopx_context_strategy_decision_v0";
export const CONTEXT_STRATEGY_HANDOFF_SCHEMA_VERSION = "loopx_context_strategy_handoff_v0";

export const CONTEXT_STRATEGY_BOUNDARY_KINDS = [
  "active_hypothesis",
  "todo_settled",
  "replan_checkpoint",
  "exploration_exhausted",
] as const;

export type ContextStrategyBoundaryKind = (typeof CONTEXT_STRATEGY_BOUNDARY_KINDS)[number];

export const MODEL_PREFIX_STATE_REUSE_MODES = [
  "token_prefix_kv",
  "semantic_anchor_checkpoint",
  "append_only_evolving_state",
  "explicit_breakpoint_required",
] as const;

export type ModelPrefixStateReuseMode = (typeof MODEL_PREFIX_STATE_REUSE_MODES)[number];

const BOUNDARY_KIND_SET = new Set<string>(CONTEXT_STRATEGY_BOUNDARY_KINDS);
const MODEL_PREFIX_REUSE_MODE_SET = new Set<string>(MODEL_PREFIX_STATE_REUSE_MODES);
const OPERATOR_SET = new Set<string>(CONTEXT_POLICY_OPERATORS);
const MAX_FAILURE_FACTS = 32;
const MAX_OPEN_OBLIGATIONS = 64;
const MAX_RATIONALE_CHARS = 512;
const MAX_PROPOSAL_JSON_CHARS = 2400;

const UNSETTLED_OR_REPAIR_RESULT_KINDS = new Set<string>([
  "repair_required",
  "iteration_failed",
  "wait",
  "user_action_required",
]);

function sha256Hex(value: string): string {
  return createHash("sha256").update(value, "utf8").digest("hex");
}

function boundedCleanList(value: unknown, maxItems: number): {items: string[]; overflowed: boolean} {
  if (!Array.isArray(value)) return {items: [], overflowed: false};
  const seen = new Set<string>();
  const items: string[] = [];
  for (const entry of value) {
    const raw = typeof entry === "string"
      ? entry.trim()
      : entry && typeof entry === "object"
      ? JSON.stringify(entry)
      : "";
    if (!raw) continue;
    const clipped = raw.length > 512 ? `${raw.slice(0, 509)}...` : raw;
    if (seen.has(clipped)) continue;
    seen.add(clipped);
    if (items.length >= maxItems) {
      return {items, overflowed: true};
    }
    items.push(clipped);
  }
  return {items, overflowed: false};
}

function optionalBoundedInt(
  value: unknown,
  label: string,
  min: number,
  max: number,
): number | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) {
    throw new EffectRuntimeRequestError(`${label} must be an integer between ${min} and ${max}`);
  }
  return value;
}

export function parseContextStrategyProposal(input: JsonObject): JsonObject {
  const raw = input.proposal_json;
  if (raw === undefined || raw === null || (typeof raw === "string" && raw.trim() === "")) {
    return {
      schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
      status: "implicit_keep_raw",
      proposed_operator: "KeepRaw",
      boundary_kind: "active_hypothesis",
      rationale: "",
      retain_raw_dependency: "",
      failure_facts: [],
      open_obligations: [],
      next_command: null,
      prefetch_safety: null,
      rejection_reason: null,
    };
  }
  if (typeof raw !== "string") {
    return {
      schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
      status: "malformed_proposal",
      proposed_operator: "KeepRaw",
      boundary_kind: "active_hypothesis",
      rationale: "",
      retain_raw_dependency: "",
      failure_facts: [],
      open_obligations: [],
      next_command: null,
      prefetch_safety: null,
      rejection_reason: "proposal_json_must_be_string",
    };
  }
  if (raw.length > MAX_PROPOSAL_JSON_CHARS) {
    return {
      schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
      status: "malformed_proposal",
      proposed_operator: "KeepRaw",
      boundary_kind: "active_hypothesis",
      rationale: "",
      retain_raw_dependency: "",
      failure_facts: [],
      open_obligations: [],
      next_command: null,
      prefetch_safety: null,
      rejection_reason: "proposal_json_exceeds_max_chars",
    };
  }
  let parsedUnknown: unknown;
  try {
    parsedUnknown = JSON.parse(raw);
  } catch {
    return {
      schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
      status: "malformed_proposal",
      proposed_operator: "KeepRaw",
      boundary_kind: "active_hypothesis",
      rationale: "",
      retain_raw_dependency: "",
      failure_facts: [],
      open_obligations: [],
      next_command: null,
      prefetch_safety: null,
      rejection_reason: "proposal_json_invalid_syntax",
    };
  }
  if (!parsedUnknown || typeof parsedUnknown !== "object" || Array.isArray(parsedUnknown)) {
    return {
      schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
      status: "malformed_proposal",
      proposed_operator: "KeepRaw",
      boundary_kind: "active_hypothesis",
      rationale: "",
      retain_raw_dependency: "",
      failure_facts: [],
      open_obligations: [],
      next_command: null,
      prefetch_safety: null,
      rejection_reason: "proposal_json_not_object",
    };
  }
  const obj = parsedUnknown as Record<string, unknown>;
  if (obj.schema_version !== CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION) {
    return {
      schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
      status: "malformed_proposal",
      proposed_operator: "KeepRaw",
      boundary_kind: "active_hypothesis",
      rationale: "",
      retain_raw_dependency: "",
      failure_facts: [],
      open_obligations: [],
      next_command: null,
      prefetch_safety: null,
      rejection_reason: "unsupported_proposal_schema_version",
    };
  }
  const op = typeof obj.proposed_operator === "string" ? obj.proposed_operator.trim() : "";
  if (!OPERATOR_SET.has(op)) {
    return {
      schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
      status: "malformed_proposal",
      proposed_operator: "KeepRaw",
      boundary_kind: "active_hypothesis",
      rationale: "",
      retain_raw_dependency: "",
      failure_facts: [],
      open_obligations: [],
      next_command: null,
      prefetch_safety: null,
      rejection_reason: "unsupported_proposed_operator",
    };
  }
  const boundary = typeof obj.boundary_kind === "string" ? obj.boundary_kind.trim() : "active_hypothesis";
  if (!BOUNDARY_KIND_SET.has(boundary)) {
    return {
      schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
      status: "malformed_proposal",
      proposed_operator: "KeepRaw",
      boundary_kind: "active_hypothesis",
      rationale: "",
      retain_raw_dependency: "",
      failure_facts: [],
      open_obligations: [],
      next_command: null,
      prefetch_safety: null,
      rejection_reason: "unsupported_boundary_kind",
    };
  }

  const rationale = typeof obj.rationale === "string" ? obj.rationale.trim().slice(0, MAX_RATIONALE_CHARS) : "";
  const retainRawDep = typeof obj.retain_raw_dependency === "string"
    ? obj.retain_raw_dependency.trim().slice(0, MAX_RATIONALE_CHARS)
    : "";
  const failures = boundedCleanList(obj.failure_facts, MAX_FAILURE_FACTS);
  const obligations = boundedCleanList(obj.open_obligations, MAX_OPEN_OBLIGATIONS);

  let nextCommand: string | string[] | null = null;
  let prefetchSafety: JsonObject | null = null;
  if (obj.next_command !== undefined && obj.next_command !== null && obj.next_command !== "") {
    if (typeof obj.next_command === "string") {
      nextCommand = obj.next_command;
    } else if (Array.isArray(obj.next_command) && obj.next_command.every((p) => typeof p === "string")) {
      nextCommand = obj.next_command as string[];
    } else {
      return {
        schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
        status: "malformed_proposal",
        proposed_operator: op as ContextPolicyOperator,
        boundary_kind: boundary as ContextStrategyBoundaryKind,
        rationale,
        retain_raw_dependency: retainRawDep,
        failure_facts: failures.items,
        open_obligations: obligations.items,
        next_command: null,
        prefetch_safety: null,
        rejection_reason: "invalid_next_command_type",
      };
    }
    const safety = validatePrefetchCommandSafety({
      prefetch_command: nextCommand,
      initiator: "agent_context_strategy",
    });
    prefetchSafety = {
      allowed: safety.allowed,
      reason: safety.reason,
      argv: safety.argv,
      command_sha256: safety.command_sha256,
    };
  }

  return {
    schema_version: CONTEXT_STRATEGY_PROPOSAL_SCHEMA_VERSION,
    status: "explicit_proposal",
    proposed_operator: op as ContextPolicyOperator,
    boundary_kind: boundary as ContextStrategyBoundaryKind,
    rationale,
    retain_raw_dependency: retainRawDep,
    failure_facts: failures.items,
    failure_facts_overflowed: failures.overflowed,
    open_obligations: obligations.items,
    open_obligations_overflowed: obligations.overflowed,
    next_command: nextCommand,
    prefetch_safety: prefetchSafety,
    rejection_reason: null,
  };
}

function isHybridEvolvingStateModelId(normalizedModelId: string): boolean {
  return (
    normalizedModelId.startsWith("deepseek-v4") ||
    normalizedModelId.includes("/deepseek-v4") ||
    normalizedModelId.startsWith("qwen3.6") ||
    normalizedModelId.includes("/qwen3.6") ||
    normalizedModelId.startsWith("kimi-k3") ||
    normalizedModelId.includes("/kimi-k3")
  );
}

function isDeepSeekReasoningModelId(normalizedModelId: string, thinkingMode: boolean): boolean {
  if (
    normalizedModelId.startsWith("deepseek-reasoner") ||
    normalizedModelId.includes("/deepseek-reasoner")
  ) {
    return true;
  }
  return (
    thinkingMode &&
    (normalizedModelId.startsWith("deepseek-v3") ||
      normalizedModelId.includes("/deepseek-v3") ||
      normalizedModelId.startsWith("deepseek-chat") ||
      normalizedModelId.includes("/deepseek-chat"))
  );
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

export function resolveModelPrefixStateCapabilities(
  input: JsonObject,
): ResolvedModelPrefixStateProfile {
  const rawCaps =
    input.model_capabilities &&
    typeof input.model_capabilities === "object" &&
    !Array.isArray(input.model_capabilities)
      ? (input.model_capabilities as JsonObject)
      : {};
  const modelId =
    optionalNonEmptyString(rawCaps.model_id, "model_capabilities.model_id") ??
    optionalNonEmptyString(input.model_id, "model_id");
  const normalizedModelId = modelId ? modelId.toLowerCase() : "";
  const servingEngine =
    optionalNonEmptyString(rawCaps.serving_engine, "model_capabilities.serving_engine") ??
    optionalNonEmptyString(input.serving_engine, "serving_engine");
  const normalizedEngine = servingEngine ? servingEngine.toLowerCase() : "";
  const explicitMode = optionalNonEmptyString(
    rawCaps.prefix_state_reuse_mode,
    "model_capabilities.prefix_state_reuse_mode",
  );
  if (explicitMode !== null && !MODEL_PREFIX_REUSE_MODE_SET.has(explicitMode)) {
    throw new EffectRuntimeRequestError(
      `model_capabilities.prefix_state_reuse_mode must be one of ${MODEL_PREFIX_STATE_REUSE_MODES.join(", ")}`,
    );
  }
  const thinkingMode = rawCaps.thinking_mode === true || input.thinking_mode === true;
  const semanticAnchorCheckpoints =
    rawCaps.semantic_anchor_checkpoints === true ||
    normalizedEngine === "freetoken" ||
    explicitMode === "semantic_anchor_checkpoint";
  const anchorBreakpointPlaced = rawCaps.anchor_cache_breakpoint_placed === true;
  const explicitReasoningChain =
    typeof rawCaps.intra_turn_reasoning_kv_chain === "boolean"
      ? rawCaps.intra_turn_reasoning_kv_chain
      : null;

  if (explicitMode !== null) {
    return {
      model_id: modelId,
      serving_engine: servingEngine,
      prefix_state_reuse_mode: explicitMode as ModelPrefixStateReuseMode,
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

function evaluateSpanFoldPrefixCacheRetention(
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

export function resolveHostContextStrategyExecution(input: JsonObject): JsonObject {
  const proposed = requireNonEmptyString(input.proposed_operator, "proposed_operator");
  const boundaryKind =
    optionalNonEmptyString(input.boundary_kind, "boundary_kind") ?? "active_hypothesis";
  const hostId = requireNonEmptyString(input.host_id, "host_id");
  const rawCaps = Array.isArray(input.supported_capabilities)
    ? input.supported_capabilities.filter((item): item is string => typeof item === "string")
    : [];
  const capSet = new Set<string>(rawCaps);
  const forcedSessionMode =
    optionalNonEmptyString(input.forced_session_mode, "forced_session_mode") ?? "dynamic";
  const modelProfile = resolveModelPrefixStateCapabilities(input);

  const supportsSpanFold =
    capSet.has("fold_and_prefetch") || capSet.has("in_tree_span_fold");
  const supportsEpochReset =
    capSet.has("epoch_reset") || hostId === "generic-cli";

  if (proposed === "KeepRaw") {
    return {
      host_id: hostId,
      supported_capabilities: rawCaps,
      model_prefix_state_profile: modelProfile,
      planned_execution: "append_keep_raw",
      effective_operator_candidate: "KeepRaw",
      replaces_prior_history: false,
      cold_prefix_rebuilt: false,
      prefix_cache_invalidation_reason: null,
      host_downgrade_reason: null,
    };
  }

  if (proposed === "FoldToReceipt") {
    if (forcedSessionMode === "resume_locked" && !supportsSpanFold) {
      return {
        host_id: hostId,
        supported_capabilities: rawCaps,
        model_prefix_state_profile: modelProfile,
        planned_execution: "retain_native_keep_raw",
        effective_operator_candidate: "KeepRaw",
        replaces_prior_history: false,
        cold_prefix_rebuilt: false,
        prefix_cache_invalidation_reason: null,
        host_downgrade_reason: "native_resume_retains_history",
      };
    }
    if (supportsSpanFold) {
      const cacheRetention = evaluateSpanFoldPrefixCacheRetention(modelProfile, boundaryKind);
      return {
        host_id: hostId,
        supported_capabilities: rawCaps,
        model_prefix_state_profile: modelProfile,
        planned_execution: "span_fold_to_receipt",
        effective_operator_candidate: "FoldToReceipt",
        replaces_prior_history: true,
        cold_prefix_rebuilt: cacheRetention.coldPrefixRebuilt,
        prefix_cache_invalidation_reason: cacheRetention.invalidationReason,
        host_downgrade_reason: null,
      };
    }
    // Boundary CLIs (e.g. codex-cli without hooks, or outer dsh without dsh-loopx-plugin)
    // retain native history on resume (#9711) and cannot delete mid-session spans, so settled
    // FoldToReceipt can only replace input by promoting to a fresh-session EpochReset at a settled boundary.
    if (
      supportsEpochReset &&
      forcedSessionMode !== "resume_locked" &&
      (boundaryKind === "todo_settled" ||
        boundaryKind === "replan_checkpoint" ||
        boundaryKind === "exploration_exhausted")
    ) {
      return {
        host_id: hostId,
        supported_capabilities: rawCaps,
        model_prefix_state_profile: modelProfile,
        planned_execution: "promote_settled_fold_to_epoch_reset",
        effective_operator_candidate: "EpochReset",
        replaces_prior_history: true,
        cold_prefix_rebuilt: true,
        prefix_cache_invalidation_reason: "fresh_session_epoch_reset",
        host_downgrade_reason: "boundary_cli_lacks_span_fold_promoted_to_epoch_reset",
      };
    }
    return {
      host_id: hostId,
      supported_capabilities: rawCaps,
      model_prefix_state_profile: modelProfile,
      planned_execution: "retain_native_keep_raw",
      effective_operator_candidate: "KeepRaw",
      replaces_prior_history: false,
      cold_prefix_rebuilt: false,
      prefix_cache_invalidation_reason: null,
      host_downgrade_reason: "host_lacks_span_fold_and_native_resume_retains_history",
    };
  }

  if (proposed === "EpochReset") {
    if (forcedSessionMode === "resume_locked") {
      return {
        host_id: hostId,
        supported_capabilities: rawCaps,
        model_prefix_state_profile: modelProfile,
        planned_execution: "retain_native_keep_raw",
        effective_operator_candidate: "KeepRaw",
        replaces_prior_history: false,
        cold_prefix_rebuilt: false,
        prefix_cache_invalidation_reason: null,
        host_downgrade_reason: "native_resume_retains_history",
      };
    }
    if (supportsEpochReset) {
      return {
        host_id: hostId,
        supported_capabilities: rawCaps,
        model_prefix_state_profile: modelProfile,
        planned_execution: "fresh_session_epoch_reset",
        effective_operator_candidate: "EpochReset",
        replaces_prior_history: true,
        cold_prefix_rebuilt: true,
        prefix_cache_invalidation_reason: "fresh_session_epoch_reset",
        host_downgrade_reason: null,
      };
    }
    return {
      host_id: hostId,
      supported_capabilities: rawCaps,
      model_prefix_state_profile: modelProfile,
      planned_execution: "retain_native_keep_raw",
      effective_operator_candidate: "KeepRaw",
      replaces_prior_history: false,
      cold_prefix_rebuilt: false,
      prefix_cache_invalidation_reason: null,
      host_downgrade_reason: "host_lacks_epoch_reset",
    };
  }

  throw new EffectRuntimeRequestError(`unsupported proposed_operator: ${proposed}`);
}

export function adjudicateContextStrategyAdoption(input: JsonObject): JsonObject {
  const parsedProposal = parseContextStrategyProposal({proposal_json: input.proposal_json});
  const hostId = requireNonEmptyString(input.host_id, "host_id");
  const contextEpoch = requireNonEmptyString(input.context_epoch, "context_epoch");
  const nextEpoch =
    optionalNonEmptyString(input.next_context_epoch, "next_context_epoch") ??
    `${contextEpoch}:next`;
  const resultKind = optionalNonEmptyString(input.result_kind, "result_kind") ?? "";
  const turnSettled = input.turn_settled === true;

  const hostExecution = resolveHostContextStrategyExecution({
    proposed_operator: parsedProposal.proposed_operator,
    boundary_kind: parsedProposal.boundary_kind,
    host_id: hostId,
    supported_capabilities: input.supported_capabilities,
    forced_session_mode: input.forced_session_mode,
    model_id: input.model_id,
    serving_engine: input.serving_engine,
    thinking_mode: input.thinking_mode,
    model_capabilities: input.model_capabilities,
  });

  const policyObj = input.policy && typeof input.policy === "object" && !Array.isArray(input.policy)
    ? (input.policy as JsonObject)
    : {};
  const minNetSavingsTokens =
    optionalBoundedInt(policyObj.min_net_savings_tokens, "min_net_savings_tokens", 0, 1_000_000) ??
    DEFAULT_MIN_NET_SAVINGS_TOKENS;
  const configuredColdAmort = optionalBoundedInt(
    policyObj.cold_prefill_amortization_tokens,
    "cold_prefill_amortization_tokens",
    0,
    1_000_000,
  );
  const parentPrefixTokens =
    optionalBoundedInt(input.parent_prefix_tokens, "parent_prefix_tokens", 0, 100_000_000) ?? 0;
  const baselineHistoryTokens = optionalBoundedInt(
    input.baseline_history_tokens,
    "baseline_history_tokens",
    0,
    100_000_000,
  );

  // Merge Core-verified failure facts & open obligations with Agent-reported items.
  const coreFailures = boundedCleanList(input.core_failure_facts, MAX_FAILURE_FACTS);
  const coreObligations = boundedCleanList(input.core_open_obligations, MAX_OPEN_OBLIGATIONS);
  const mergedFailures = boundedCleanList(
    [...coreFailures.items, ...(parsedProposal.failure_facts as string[])],
    MAX_FAILURE_FACTS,
  );
  const mergedObligations = boundedCleanList(
    [...coreObligations.items, ...(parsedProposal.open_obligations as string[])],
    MAX_OPEN_OBLIGATIONS,
  );
  const factBudgetOverflowed =
    Boolean(parsedProposal.failure_facts_overflowed) ||
    Boolean(parsedProposal.open_obligations_overflowed) ||
    coreFailures.overflowed ||
    coreObligations.overflowed ||
    mergedFailures.overflowed ||
    mergedObligations.overflowed;

  let sourceRef: {path: string; sha256: string} | null = null;
  if (input.source_ref && typeof input.source_ref === "object" && !Array.isArray(input.source_ref)) {
    const rawRef = input.source_ref as JsonObject;
    const refPath = typeof rawRef.path === "string" && rawRef.path.trim() ? rawRef.path.trim() : null;
    const refSha = typeof rawRef.sha256 === "string" && rawRef.sha256.trim() ? rawRef.sha256.trim() : null;
    if (refPath && refSha && BARE_SHA256_PATTERN.test(refSha)) {
      sourceRef = {path: refPath, sha256: refSha};
    }
  }

  const probe = input.prefetch_probe && typeof input.prefetch_probe === "object" && !Array.isArray(input.prefetch_probe)
    ? (input.prefetch_probe as JsonObject)
    : null;
  const prefetchedOutput = probe && typeof probe.prefetched_output === "string"
    ? probe.prefetched_output
    : "";
  const summaryText = typeof input.turn_summary === "string" ? input.turn_summary.trim().slice(0, 600) : "";

  const handoffBody = {
    schema_version: CONTEXT_STRATEGY_HANDOFF_SCHEMA_VERSION,
    prior_epoch: contextEpoch,
    active_epoch: nextEpoch,
    settled_result_kind: resultKind,
    summary: summaryText,
    source_ref: sourceRef,
    preserved_failure_facts: mergedFailures.items,
    preserved_open_obligations: mergedObligations.items,
    prefetched_output: prefetchedOutput,
  };
  const serializedHandoff = JSON.stringify(handoffBody);
  const measuredReplacementTokens = optionalBoundedInt(
    input.replacement_tokens,
    "replacement_tokens",
    0,
    100_000_000,
  );
  const estimatedReplacementTokens =
    measuredReplacementTokens ?? Math.ceil(Buffer.byteLength(serializedHandoff, "utf8") / 4);

  const coldRebuild = hostExecution.cold_prefix_rebuilt === true;
  const coldAmortTokens = coldRebuild
    ? (configuredColdAmort ?? Math.ceil(parentPrefixTokens / DEFAULT_COLD_PREFILL_AMORTIZATION_DIVISOR))
    : 0;

  const rejectToKeepRaw = (fallbackReason: string): JsonObject => ({
    schema_version: CONTEXT_STRATEGY_DECISION_SCHEMA_VERSION,
    agent_proposal: parsedProposal,
    host_execution: hostExecution,
    core_adoption: {
      adopted_operator: "KeepRaw",
      status: "fallback_keep_raw",
      fallback_reason: fallbackReason,
      next_turn_session_action: "resume",
      replaces_prior_history: false,
      cold_prefix_rebuilt: false,
      preserves_original_session: true,
      active_epoch: contextEpoch,
      preserved_failure_facts: mergedFailures.items,
      preserved_open_obligations: mergedObligations.items,
      source_ref: sourceRef,
      metrics: {
        baseline_history_tokens: baselineHistoryTokens,
        replacement_tokens: estimatedReplacementTokens,
        cold_prefill_amortization_tokens: coldAmortTokens,
        min_net_savings_tokens: minNetSavingsTokens,
        amortized_net_savings_tokens:
          baselineHistoryTokens !== null
            ? baselineHistoryTokens - estimatedReplacementTokens - coldAmortTokens
            : null,
        tokenizer_encoding: DEFAULT_TOKENIZER_ENCODING,
      },
    },
    handoff_receipt: null,
  });

  if (parsedProposal.status === "malformed_proposal") {
    return rejectToKeepRaw(String(parsedProposal.rejection_reason ?? "malformed_proposal"));
  }
  if (!turnSettled) {
    return rejectToKeepRaw("turn_not_settled");
  }
  if (typeof parsedProposal.retain_raw_dependency === "string" && parsedProposal.retain_raw_dependency.length > 0) {
    return rejectToKeepRaw("agent_declared_raw_dependency");
  }
  if (UNSETTLED_OR_REPAIR_RESULT_KINDS.has(resultKind)) {
    return rejectToKeepRaw("unverified_or_repair_turn_retains_raw");
  }
  if (parsedProposal.proposed_operator === "FoldToReceipt" && resultKind !== "validated_completion") {
    return rejectToKeepRaw("fold_requires_validated_todo_completion");
  }
  if (parsedProposal.proposed_operator === "KeepRaw") {
    return rejectToKeepRaw("agent_selected_keep_raw");
  }
  if (
    hostExecution.effective_operator_candidate === "KeepRaw" ||
    hostExecution.replaces_prior_history !== true
  ) {
    return rejectToKeepRaw(
      String(hostExecution.host_downgrade_reason ?? "host_cannot_replace_prior_history"),
    );
  }
  if (factBudgetOverflowed) {
    return rejectToKeepRaw("obligation_or_failure_fact_budget_exceeded");
  }
  if (sourceRef === null) {
    return rejectToKeepRaw("missing_verified_source_ref");
  }
  if (parsedProposal.next_command !== null) {
    const safety = parsedProposal.prefetch_safety as JsonObject | null;
    if (!safety || safety.allowed !== true) {
      return rejectToKeepRaw(
        `prefetch_command_disallowed:${String(safety?.reason ?? "unsafe_command")}`,
      );
    }
    if (
      !probe ||
      probe.exit_code !== 0 ||
      probe.timed_out === true ||
      probe.truncated === true
    ) {
      return rejectToKeepRaw("prefetch_command_failed_or_truncated");
    }
  }
  if (baselineHistoryTokens === null || measuredReplacementTokens === null) {
    return rejectToKeepRaw("unverified_token_measurement");
  }
  const amortizedNetSavings =
    baselineHistoryTokens - measuredReplacementTokens - coldAmortTokens;
  if (amortizedNetSavings < minNetSavingsTokens) {
    return rejectToKeepRaw("insufficient_amortized_net_savings");
  }

  const adoptedOperator = hostExecution.effective_operator_candidate as ContextPolicyOperator;
  const nextSessionAction = adoptedOperator === "EpochReset" ? "start_new" : "resume";
  const handoffSha256 = sha256Hex(serializedHandoff);

  return {
    schema_version: CONTEXT_STRATEGY_DECISION_SCHEMA_VERSION,
    agent_proposal: parsedProposal,
    host_execution: hostExecution,
    core_adoption: {
      adopted_operator: adoptedOperator,
      status: adoptedOperator === "EpochReset" ? "staged_for_next_turn" : "adopted_span_fold",
      fallback_reason: null,
      next_turn_session_action: nextSessionAction,
      replaces_prior_history: true,
      cold_prefix_rebuilt: coldRebuild,
      preserves_original_session: true,
      active_epoch: nextEpoch,
      preserved_failure_facts: mergedFailures.items,
      preserved_open_obligations: mergedObligations.items,
      source_ref: sourceRef,
      handoff_sha256: handoffSha256,
      metrics: {
        baseline_history_tokens: baselineHistoryTokens,
        replacement_tokens: measuredReplacementTokens,
        net_savings_tokens: baselineHistoryTokens - measuredReplacementTokens,
        cold_prefill_amortization_tokens: coldAmortTokens,
        min_net_savings_tokens: minNetSavingsTokens,
        amortized_net_savings_tokens: amortizedNetSavings,
        tokenizer_encoding: DEFAULT_TOKENIZER_ENCODING,
      },
    },
    handoff_receipt: {
      ...handoffBody,
      adopted_operator: adoptedOperator,
      handoff_sha256: handoffSha256,
    },
  };
}
