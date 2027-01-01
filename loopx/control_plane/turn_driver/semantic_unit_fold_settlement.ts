/** Single TypeScript owner for semantic-unit fold config decoding, projection, and settlement prep. */

import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {
  jsonObject,
  optionalNonEmptyString,
  requireBoolean,
  requireNonEmptyString,
  sourceNumberTokens,
} from "../runtime_decode.ts";
import {
  SEMANTIC_UNIT_FOLD_SWAP_SCHEMA_VERSION,
  codexRevertBounds,
  compactSemanticUnitFoldWireFields,
  computeCoveredExploratoryDigests,
  computeTurnParentPrefixDigest,
  evaluateHostHistoryErasureSafety,
  indexSourceNumberTokens,
  isLongHorizonWorkload,
  longHorizonSavingsFloor,
  partitionExploratoryContextForFold,
  partitionForCoveredFoldSpan,
  resolveHostCapabilitiesForFold,
  sha256Hex,
  stableJsonStringify,
  stripInternalSemanticUnitFoldAuditFields,
  type SemanticUnitSourceNumbers,
} from "./semantic_unit_fold_core.ts";
import {validateReplayedSemanticUnitVerifierGate} from "./verifier_hook_contract.ts";

const DEFAULT_TOKENIZER_ENCODING = "o200k_base";
const SUPPORTED_TOKENIZER_ENCODINGS = new Set([
  "o200k_base",
  "cl100k_base",
  "o200k_harmony",
  "p50k_base",
  "r50k_base",
]);

function asJsonRecord(value: unknown): JsonObject {
  return jsonObject(value) ?? {};
}

function cleanStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function optionalBoundedInt(value: unknown, label: string, min: number, max: number): number | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < min || value > max) {
    throw new EffectRuntimeRequestError(`${label} must be an integer between ${min} and ${max}`);
  }
  return value;
}

function optionalHostIterationContext(value: unknown): "resume" | "fresh" | null {
  if (value === undefined || value === null || value === "") return null;
  if (value === "resume" || value === "fresh") return value;
  throw new EffectRuntimeRequestError(`unsupported iteration_context: ${String(value)}`);
}

function optionalForcedSessionMode(value: unknown): "dynamic" | "resume_locked" | "fresh_only" | null {
  if (value === undefined || value === null || value === "") return null;
  if (value === "dynamic" || value === "resume_locked" || value === "fresh_only") return value;
  throw new EffectRuntimeRequestError(`unsupported forced_session_mode: ${String(value)}`);
}

function optionalSurfaceOp(value: unknown): "replace" | "append" | null {
  if (value === undefined || value === null || value === "") return null;
  if (value === "replace" || value === "append") return value;
  throw new EffectRuntimeRequestError(`unsupported surface_op: ${String(value)}`);
}

function resolveSourceNumbers(rawInput: JsonObject): SemanticUnitSourceNumbers | undefined {
  if (rawInput.source_number_tokens === undefined) return undefined;
  const validated = sourceNumberTokens(rawInput, rawInput.source_number_tokens);
  return indexSourceNumberTokens(rawInput, validated);
}

export function resolveSemanticUnitSupportedCapabilities(
  hostId: string | null,
  explicitCapabilities?: unknown,
): readonly string[] {
  if (Array.isArray(explicitCapabilities)) {
    const valid = explicitCapabilities.filter((item): item is string => typeof item === "string" && item.length > 0);
    return resolveHostCapabilitiesForFold(hostId, valid);
  }
  return resolveHostCapabilitiesForFold(hostId, null);
}

/**
 * Single canonical decoder for opt-in semantic_unit_fold configuration.
 * Only reads top-level `options.semantic_unit_fold` (no nested epoch_prefetch/decision_capture_payload fallbacks).
 */
export function decodeSemanticUnitFoldOption(rawInput: JsonObject): JsonObject {
  const topLevelOptions = jsonObject(rawInput.options) ?? rawInput;
  const rawFold = topLevelOptions.semantic_unit_fold;
  if (rawFold === undefined || rawFold === null || rawFold === false) {
    return {active: false, config: null};
  }
  const obj = jsonObject(rawFold);
  if (!obj || obj.enabled !== true) {
    return {active: false, config: null};
  }
  const encoding = optionalNonEmptyString(obj.tokenizer_encoding, "tokenizer_encoding") ?? DEFAULT_TOKENIZER_ENCODING;
  if (!SUPPORTED_TOKENIZER_ENCODINGS.has(encoding)) {
    throw new EffectRuntimeRequestError(`unsupported tokenizer_encoding ${encoding}`);
  }
  let minNetSavingsTokens = optionalBoundedInt(obj.min_net_savings_tokens, "min_net_savings_tokens", 1, 1_000_000);
  const coldPrefillAmortizationTokens = optionalBoundedInt(
    obj.cold_prefill_amortization_tokens,
    "cold_prefill_amortization_tokens",
    0,
    1_000_000,
  );
  if (isLongHorizonWorkload(obj.workload_class)) {
    minNetSavingsTokens = longHorizonSavingsFloor(
      minNetSavingsTokens, coldPrefillAmortizationTokens, obj.debug_allow_early_fold,
    );
  }
  const minNetSavingsBytes = optionalBoundedInt(obj.min_net_savings_bytes, "min_net_savings_bytes", 0, 100_000_000);
  const replaceExploratory =
    obj.replace_exploratory_context === undefined
      ? true
      : requireBoolean(obj.replace_exploratory_context, "replace_exploratory_context");
  const quiescentBoundary =
    obj.quiescent_boundary === undefined
      ? true
      : requireBoolean(obj.quiescent_boundary, "quiescent_boundary");
  const anchorStepIndex = optionalBoundedInt(obj.anchor_step_index, "anchor_step_index", 0, 1_000_000);
  const nowStepIndex = optionalBoundedInt(obj.now_step_index, "now_step_index", 0, 1_000_000);
  const hostId = optionalNonEmptyString(obj.host_id, "host_id") ?? optionalNonEmptyString(obj.host, "host");
  const iterationContext = optionalHostIterationContext(obj.iteration_context);
  const forcedSessionMode = optionalForcedSessionMode(obj.forced_session_mode);
  const surfaceOp = optionalSurfaceOp(obj.surface_op);

  const normalized: JsonObject = {
    ...obj,
    enabled: true,
    tokenizer_encoding: encoding,
    replace_exploratory_context: replaceExploratory,
    quiescent_boundary: quiescentBoundary,
    ...(minNetSavingsTokens !== null ? {min_net_savings_tokens: minNetSavingsTokens} : {}),
    ...(coldPrefillAmortizationTokens !== null ? {cold_prefill_amortization_tokens: coldPrefillAmortizationTokens} : {}),
    ...(minNetSavingsBytes !== null ? {min_net_savings_bytes: minNetSavingsBytes} : {}),
    ...(anchorStepIndex !== null ? {anchor_step_index: anchorStepIndex} : {}),
    ...(nowStepIndex !== null ? {now_step_index: nowStepIndex} : {}),
    ...(hostId !== null ? {host_id: hostId} : {}),
    ...(iterationContext !== null ? {iteration_context: iterationContext} : {}),
    ...(forcedSessionMode !== null ? {forced_session_mode: forcedSessionMode} : {}),
    ...(surfaceOp !== null ? {surface_op: surfaceOp} : {}),
  };
  return {active: true, config: normalized};
}

function buildKeepRawProjectionPayload(params: {
  readonly latestFold: JsonObject;
  readonly contextEpoch: string;
  readonly foldedTodoId: string;
  readonly failureFacts: string[];
  readonly openObligations: string[];
  readonly reason: string;
  readonly historyErasureMode?: string | undefined;
  readonly hostCapabilities?: readonly string[] | undefined;
  readonly verifierGate?: JsonObject | null | undefined;
}): JsonObject {
  const receiptMu = asJsonRecord(params.latestFold.receipt_mu);
  const preservedFailures = params.failureFacts.length > 0
    ? params.failureFacts
    : cleanStringArray(receiptMu.failure_facts);
  const preservedObligations = params.openObligations.length > 0
    ? params.openObligations
    : cleanStringArray(receiptMu.open_obligations);
  const verifierGateOutcome =
    params.verifierGate !== undefined
      ? params.verifierGate
      : jsonObject(params.latestFold.verifier_gate);
  return {
    schema_version:
      typeof params.latestFold.schema_version === "string" && params.latestFold.schema_version
        ? params.latestFold.schema_version
        : SEMANTIC_UNIT_FOLD_SWAP_SCHEMA_VERSION,
    operator: "KeepRaw",
    status: "fallback_keep_raw",
    fallback_reason: params.reason,
    preserves_raw_state: true,
    preserves_prefix_kv: true,
    todo_id: params.foldedTodoId,
    turn_instance_id: String(params.latestFold.turn_instance_id ?? ""),
    context_epoch: params.contextEpoch,
    prefix_digest: params.latestFold.prefix_digest ?? null,
    preserved_failure_facts: preservedFailures,
    preserved_open_obligations: preservedObligations,
    bytes_saved: 0,
    net_savings_tokens: null,
    ...(params.historyErasureMode !== undefined
      ? {history_erasure_mode: params.historyErasureMode}
      : {}),
    ...(params.hostCapabilities !== undefined
      ? {host_capabilities: [...params.hostCapabilities]}
      : {}),
    ...(verifierGateOutcome !== null ? {verifier_gate: verifierGateOutcome} : {}),
    error_observation: `Todo semantic-unit fold kept raw context (${params.reason}).`,
  };
}

/**
 * Compute Turn 2 semantic-unit fold projection or KeepRaw rollback over a verified FoldToReceipt.
 */
export function planNextTurnSemanticUnitFoldProjection(rawInput: JsonObject): JsonObject {
  const request = asJsonRecord(rawInput.request);
  const latestFold = asJsonRecord(rawInput.latest_fold);
  const foldCfg = asJsonRecord(rawInput.fold_cfg);
  const goalId = requireNonEmptyString(rawInput.goal_id, "goal_id");
  const agentId = requireNonEmptyString(rawInput.agent_id, "agent_id");
  const contextEpoch = requireNonEmptyString(rawInput.context_epoch, "context_epoch");
  const conflictReason = optionalNonEmptyString(rawInput.conflict_reason, "conflict_reason");
  const hostId =
    optionalNonEmptyString(rawInput.host_id, "host_id")
    ?? optionalNonEmptyString(foldCfg.host_id, "fold_cfg.host_id");
  const supportedCapabilities = resolveSemanticUnitSupportedCapabilities(hostId, rawInput.supported_capabilities);
  const iterationContext =
    optionalHostIterationContext(rawInput.iteration_context)
    ?? optionalHostIterationContext(foldCfg.iteration_context);
  const forcedSessionMode =
    optionalForcedSessionMode(rawInput.forced_session_mode)
    ?? optionalForcedSessionMode(foldCfg.forced_session_mode);
  const surfaceOp =
    optionalSurfaceOp(rawInput.surface_op)
    ?? optionalSurfaceOp(foldCfg.surface_op);
  const sessionAction = optionalNonEmptyString(rawInput.session_action, "session_action");

  const foldedTodo = String(latestFold.todo_id ?? "");
  const sourceNumbers = resolveSourceNumbers(rawInput);
  const partition = partitionForCoveredFoldSpan(
    request,
    foldedTodo,
    latestFold.covered_exploratory_digests,
    sourceNumbers,
  );
  const failureFacts = cleanStringArray(latestFold.preserved_failure_facts);
  const openObligations = cleanStringArray(latestFold.preserved_open_obligations);

  const failKeepRaw = (
    reason: string,
    historyErasureMode?: string,
    verifierGateOverride?: JsonObject | null,
    hostCapabilities?: readonly string[],
  ): JsonObject => {
    const effectiveMode =
      historyErasureMode
      ?? (typeof latestFold.history_erasure_mode === "string"
        ? latestFold.history_erasure_mode
        : undefined);
    const effectiveCaps =
      hostCapabilities !== undefined
        ? hostCapabilities
        : supportedCapabilities.length > 0
          ? supportedCapabilities
          : undefined;
    const foldPayload = buildKeepRawProjectionPayload({
      latestFold,
      contextEpoch,
      foldedTodoId: foldedTodo,
      failureFacts,
      openObligations,
      reason,
      historyErasureMode: effectiveMode,
      hostCapabilities: effectiveCaps,
      verifierGate: verifierGateOverride,
    });
    return {
      decision: "keep_raw",
      fold_payload: foldPayload,
    };
  };

  if (conflictReason !== null) return failKeepRaw(conflictReason);
  if (latestFold.operator !== "FoldToReceipt") {
    return failKeepRaw(String(latestFold.fallback_reason ?? "fold_not_committed"));
  }
  const sameTodoFoldCfgObligations =
    typeof foldCfg.todo_id === "string" && foldCfg.todo_id.trim() === foldedTodo
      ? cleanStringArray(foldCfg.open_obligations)
      : [];
  const verifierReplayCheck = validateReplayedSemanticUnitVerifierGate({
    cached_fold: latestFold,
    verifier_gate: foldCfg.verifier_gate,
    context: {
      todo_id: foldedTodo,
      context_epoch: contextEpoch,
      goal_id: goalId,
      has_open_obligations: openObligations.length > 0 || sameTodoFoldCfgObligations.length > 0,
    },
    mode: "next_turn_projection",
  });
  if (verifierReplayCheck.enabled && !verifierReplayCheck.valid) {
    return failKeepRaw(
      verifierReplayCheck.fallback_reason ?? "verifier_gate_keep_raw",
      undefined,
      verifierReplayCheck.outcome,
    );
  }
  if (latestFold.context_epoch !== contextEpoch) {
    return failKeepRaw("context_epoch_mismatch");
  }

  const livePrefix = computeTurnParentPrefixDigest({
    request,
    goalId,
    agentId,
    contextEpoch,
    foldCfg,
    ignoreExploratoryTodoId: foldedTodo,
    sourceNumbers,
  });
  if (livePrefix !== latestFold.prefix_digest) {
    return failKeepRaw("prefix_digest_mismatch");
  }
  if (partition.scopeMismatch) {
    return failKeepRaw("source_digest_mismatch");
  }

  const erasureSafety = evaluateHostHistoryErasureSafety({
    hostId,
    supportedCapabilities,
    surfaceOp,
    iterationContext,
    sessionAction,
    forcedSessionMode,
  });
  // This RPC drops the suffix, including the anchor itself. Never promote an old
  // receipt, config-supplied ID or internal Turn instance to a native boundary.
  const nativeReplace = hostId === "codex-app-server" && erasureSafety.executionMode === "in_session_surface_replace";
  const nativeBounds = nativeReplace ? codexRevertBounds(latestFold.reclaim_bounds) : null;
  if (nativeReplace && (latestFold.status !== "committed" || latestFold.trust_level !== "tool"
    || !nativeBounds || latestFold.reverted_before_turn_id !== undefined
    || (sessionAction !== "resume" && sessionAction !== "reuse"))) {
    return failKeepRaw("missing_revert_anchor", "retain_native_keep_raw");
  }
  if (nativeBounds) {
    const {context_tokens: occupied, context_window: limit} = nativeBounds;
    const tokens = foldCfg.high_watermark_tokens;
    const ratio = foldCfg.high_watermark_ratio;
    if ((tokens != null && (!occupied || typeof tokens !== "number" || tokens <= 0 || occupied < tokens))
      || (ratio != null && (!occupied || !limit || typeof ratio !== "number" || ratio <= 0 || occupied / limit < ratio))) {
      return failKeepRaw("context_below_high_watermark", "retain_native_keep_raw");
    }
  }
  // Separate digest-verified inline replacement in this new request (`partition.hasFoldedInline`)
  // from external/native host-retained history (`!partition.hasFoldedInline`):
  // - External-observation-only on a bound resume without verified span erasure MUST stay KeepRaw.
  // - Digest-verified inline covered exploration proceeds to the actual rendered prompt-cost gate,
  //   which measures ONLY the byte/token delta of this new request's rendered payload.
  if (!partition.hasFoldedInline && !erasureSafety.erasesNativeHistory) {
    return failKeepRaw(
      erasureSafety.fallbackReason ?? "native_resume_retains_history",
      erasureSafety.executionMode,
      undefined,
      erasureSafety.hostCapabilities,
    );
  }

  const replaceInline = foldCfg.replace_exploratory_context !== false;
  if (partition.hasFoldedInline && !replaceInline) {
    return failKeepRaw(
      "negative_net_savings",
      erasureSafety.executionMode,
      undefined,
      erasureSafety.hostCapabilities,
    );
  }

  const receiptMu = asJsonRecord(latestFold.receipt_mu);
  const foldMarker: JsonObject = {
    replaced_by_semantic_unit_fold: true,
    todo_id: foldedTodo,
    completion_receipt_id: receiptMu.completion_receipt_id ?? null,
    source_ref: receiptMu.source_ref ?? null,
  };
  const nextExploratoryContext: JsonObject | JsonObject[] | null = partition.hasFoldedInline
    ? (Array.isArray(partition.retainedExploratoryContext)
        ? [...(partition.retainedExploratoryContext as JsonObject[]), foldMarker]
        : foldMarker)
    : null;

  const committedVerifierGate = jsonObject(latestFold.verifier_gate);
  const projectedFold: JsonObject = {
    schema_version: latestFold.schema_version ?? SEMANTIC_UNIT_FOLD_SWAP_SCHEMA_VERSION,
    operator: "FoldToReceipt",
    status: "committed",
    trust_level: "tool",
    preserves_raw_state: false,
    preserves_prefix_kv: true,
    todo_id: foldedTodo,
    turn_instance_id: latestFold.turn_instance_id ?? null,
    context_epoch: contextEpoch,
    prefix_digest: livePrefix,
    reclaim_range: latestFold.reclaim_range ?? null,
    ...(nativeBounds ? {reclaim_bounds: nativeBounds} : {}),
    receipt_mu: receiptMu,
    obs_next_cmd: latestFold.obs_next_cmd ?? null,
    replacement_text: latestFold.replacement_text ?? null,
    preserved_failure_facts: failureFacts,
    preserved_open_obligations: openObligations,
    receipt_sha256: latestFold.receipt_sha256 ?? null,
    replayed: true,
    history_erasure_mode: erasureSafety.executionMode,
    host_capabilities: [...erasureSafety.hostCapabilities],
    ...(committedVerifierGate !== null ? {verifier_gate: committedVerifierGate} : {}),
  };

  const encodingName = optionalNonEmptyString(foldCfg.tokenizer_encoding, "tokenizer_encoding") ?? DEFAULT_TOKENIZER_ENCODING;
  const gatePolicy: JsonObject = {
    enabled: true,
    replace_exploratory_context: replaceInline,
    tokenizer_encoding: encodingName,
  };
  for (const key of ["min_net_savings_bytes", "min_net_savings_tokens", "cold_prefill_amortization_tokens"] as const) {
    if (Object.hasOwn(foldCfg, key) && foldCfg[key] !== null && foldCfg[key] !== undefined) {
      gatePolicy[key] = foldCfg[key];
    } else if (key === "min_net_savings_tokens" && latestFold[key] !== null && latestFold[key] !== undefined) {
      gatePolicy[key] = latestFold[key];
    }
  }

  return {
    decision: partition.hasFoldedInline ? "evaluate_prompt_gate" : "committed",
    has_inline: partition.hasFoldedInline,
    next_exploratory_context: nextExploratoryContext,
    removed_span: partition.removedRange,
    fold_marker: partition.hasFoldedInline ? foldMarker : null,
    inline_baseline_present: partition.baselineInlineText.length > 0,
    projected_fold: {
      ...projectedFold,
      ...(!partition.hasFoldedInline && partition.baselineInlineText.length > 0 && latestFold.net_savings_tokens !== undefined
        ? {net_savings_tokens: latestFold.net_savings_tokens}
        : {}),
    },
    gate_policy: gatePolicy,
    keep_raw_template: buildKeepRawProjectionPayload({
      latestFold,
      contextEpoch,
      foldedTodoId: foldedTodo,
      failureFacts,
      openObligations,
      reason: "negative_net_savings",
      historyErasureMode: erasureSafety.executionMode,
      hostCapabilities: erasureSafety.hostCapabilities,
    }),
  };
}

/**
 * Resolve settlement todo_id / turn_instance_id / context_epoch / immutable completion record in TS.
 */
export function resolveSemanticUnitTurnScope(rawInput: JsonObject): JsonObject {
  const plan = asJsonRecord(rawInput.plan);
  const request = asJsonRecord(rawInput.request);
  const settlementLineage = asJsonRecord(rawInput.settlement_lineage);
  const foldCfg = asJsonRecord(rawInput.fold_cfg);
  const goalId = requireNonEmptyString(rawInput.goal_id, "goal_id");
  const agentId = requireNonEmptyString(rawInput.agent_id, "agent_id");
  const turnKey = requireNonEmptyString(rawInput.turn_key, "turn_key");

  const envelope = asJsonRecord(plan.turn_envelope ?? request.turn_envelope);
  const selectedTodo = asJsonRecord(envelope.selected_todo);
  const todoId = String(
    foldCfg.todo_id
    || settlementLineage.todo_id
    || selectedTodo.todo_id
    || "",
  ).trim();
  const turnInstanceId = String(
    foldCfg.turn_instance_id
    || settlementLineage.turn_instance_id
    || turnKey,
  ).trim();
  const session = asJsonRecord(plan.session);
  const contextEpoch = String(
    foldCfg.context_epoch
    || session.context_epoch
    || `goal:${goalId}`,
  ).trim();

  const journal = asJsonRecord(rawInput.journal);
  const result = asJsonRecord(rawInput.result);
  const writeback = asJsonRecord(journal.writeback);
  const completion = asJsonRecord(writeback.completion);
  const settlementResult = asJsonRecord(journal.settlement_result);
  const receiptId = String(
    completion.event_id
    || settlementResult.effect_id
    || turnKey,
  ).trim();

  const completionRecord: JsonObject = {
    goal_id: goalId,
    agent_id: agentId,
    todo_id: todoId,
    turn_instance_id: turnInstanceId,
    turn_key: turnKey,
    completion_receipt_id: receiptId,
    summary: result.summary ?? null,
    work_evidence: result.work_evidence ?? null,
    validation_evidence: result.validation_evidence ?? null,
  };

  return {
    todo_id: todoId,
    turn_instance_id: turnInstanceId,
    context_epoch: contextEpoch,
    scope_key: `turn_driver:${goalId}:${agentId}:${contextEpoch}`,
    receipt_id: receiptId,
    replay_key: `${todoId}:${turnInstanceId}:${receiptId}:${contextEpoch}`,
    completion_record: completionRecord,
  };
}

/**
 * Assemble verified settlement fold evaluation request and covered exploratory digests in TS.
 */
export function buildSettlementFoldEvalRequest(rawInput: JsonObject): JsonObject {
  const foldCfg = asJsonRecord(rawInput.fold_cfg);
  const result = asJsonRecord(rawInput.result);
  const journal = asJsonRecord(rawInput.journal);
  const journalRequest = asJsonRecord(journal.request);
  const plan = asJsonRecord(rawInput.plan);
  const session = asJsonRecord(plan.session);
  const contextPolicy = asJsonRecord(session.context_policy);
  const plannedHost = asJsonRecord(plan.host);
  const anchor = jsonObject(rawInput.anchor);
  const sourceRef = jsonObject(rawInput.source_ref);

  const goalId = requireNonEmptyString(rawInput.goal_id, "goal_id");
  const agentId = requireNonEmptyString(rawInput.agent_id, "agent_id");
  const todoId = requireNonEmptyString(rawInput.todo_id, "todo_id");
  const turnInstanceId = requireNonEmptyString(rawInput.turn_instance_id, "turn_instance_id");
  const contextEpoch = requireNonEmptyString(rawInput.context_epoch, "context_epoch");
  const receiptId = requireNonEmptyString(rawInput.receipt_id, "receipt_id");
  const completionRecord = asJsonRecord(rawInput.completion_record);
  const recordedBaseline = rawInput.recorded_baseline ?? null;
  const sourceNumbers = resolveSourceNumbers(rawInput);

  // Carry only the receipt actually projected for this turn. The latest
  // store entry may already belong to a concurrent turn.
  const delivered = asJsonRecord(journal.semantic_unit_fold);
  const sanitizedFoldCfg: JsonObject = {...foldCfg};
  if (delivered.operator === "FoldToReceipt" && delivered.status === "committed" &&
      delivered.replayed === true && delivered.context_epoch === contextEpoch) {
    for (const key of ["open_obligations", "failure_facts"]) {
      const prior = delivered[`preserved_${key}`];
      const current = foldCfg[key];
      if (Array.isArray(prior) && prior.length > 0 && (current == null || Array.isArray(current))) {
        sanitizedFoldCfg[key] = [...prior, ...(current ?? [])];
      }
    }
  }

  let completionReceipt: JsonObject | null;
  if (foldCfg.completion_receipt === false) {
    completionReceipt = null;
  } else if (jsonObject(foldCfg.completion_receipt) !== null) {
    completionReceipt = jsonObject(foldCfg.completion_receipt);
  } else {
    completionReceipt = {
      todo_id: todoId,
      completion_receipt_id: receiptId,
      exit_code: 0,
      sha256: sha256Hex(stableJsonStringify(completionRecord, sourceNumbers)),
      failure_facts: sanitizedFoldCfg.failure_facts ?? [],
      open_obligations: sanitizedFoldCfg.open_obligations ?? [],
      source_ref: sourceRef,
    };
  }

  let baselineText = typeof foldCfg.baseline_text === "string" ? foldCfg.baseline_text : null;
  if (baselineText === null) {
    baselineText = stableJsonStringify(
      {
        anchored_baseline: typeof recordedBaseline === "string" ? recordedBaseline : "",
        summary: result.summary ?? "",
        work_evidence: result.work_evidence ?? [],
        validation_evidence: result.validation_evidence ?? [],
        exploratory_suffix: foldCfg.exploratory_suffix ?? "",
      },
      sourceNumbers,
    );
  }

  const rawAnchorStep = anchor?.anchor_step_index;
  const anchorStep =
    typeof rawAnchorStep === "number" && Number.isSafeInteger(rawAnchorStep) && rawAnchorStep >= 0
      ? rawAnchorStep
      : 0;
  const nowStepRaw = foldCfg.now_step_index;
  const nowStep =
    typeof nowStepRaw === "number" && Number.isSafeInteger(nowStepRaw) && nowStepRaw >= 0
      ? nowStepRaw
      : anchorStep + 1;

  const prefixDigest =
    anchor && typeof anchor.prefix_digest === "string" && anchor.prefix_digest
      ? anchor.prefix_digest
      : computeTurnParentPrefixDigest({
          request: journalRequest,
          goalId,
          agentId,
          contextEpoch,
          foldCfg,
          ignoreExploratoryTodoId: todoId,
          sourceNumbers,
        });

  const quiescent =
    foldCfg.quiescent_boundary !== false
    && !Boolean(foldCfg.tool_in_flight)
    && !Boolean(foldCfg.unpaired_tool_calls);

  // Authoritative host & session dispatch facts from the plan take precedence over foldCfg requests.
  const hostId =
    optionalNonEmptyString(plannedHost.kind, "plan.host.kind")
    ?? optionalNonEmptyString(rawInput.host_id, "host_id")
    ?? optionalNonEmptyString(foldCfg.host_id, "fold_cfg.host_id");
  const supportedCapabilities = resolveSemanticUnitSupportedCapabilities(
    hostId,
    plannedHost.supported_capabilities,
  );
  const iterationContext =
    optionalHostIterationContext(contextPolicy.mode)
    ?? optionalHostIterationContext(foldCfg.iteration_context);
  const sessionAction = optionalNonEmptyString(session.action, "plan.session.action");
  const forcedSessionMode = optionalForcedSessionMode(foldCfg.forced_session_mode);
  const surfaceOp = optionalSurfaceOp(foldCfg.surface_op);

  delete sanitizedFoldCfg.host_id;
  delete sanitizedFoldCfg.supported_capabilities;
  delete sanitizedFoldCfg.iteration_context;
  delete sanitizedFoldCfg.session_action;

  const foldEvalReq: JsonObject = {
    ...sanitizedFoldCfg,
    goal_id: goalId,
    todo_id: todoId,
    turn_instance_id: turnInstanceId,
    prefix_digest: prefixDigest,
    now_step_index: nowStep,
    baseline_text: baselineText,
    completion_receipt: completionReceipt,
    ...(hostId !== null ? {host_id: hostId} : {}),
    ...(supportedCapabilities.length > 0 ? {supported_capabilities: [...supportedCapabilities]} : {}),
    ...(iterationContext !== null ? {iteration_context: iterationContext} : {}),
    ...(sessionAction !== null ? {session_action: sessionAction} : {}),
    ...(forcedSessionMode !== null ? {forced_session_mode: forcedSessionMode} : {}),
    ...(surfaceOp !== null ? {surface_op: surfaceOp} : {}),
  };

  const coveredDigests = computeCoveredExploratoryDigests({
    recordedBaseline,
    request: journalRequest,
    todoId,
    sourceNumbers,
  });

  return {
    quiescent,
    fold_eval_req: foldEvalReq,
    covered_exploratory_digests: coveredDigests,
  };
}

export function semanticUnitPrefixDigestOp(rawInput: JsonObject): JsonObject {
  const sourceNumbers = resolveSourceNumbers(rawInput);
  const digest = computeTurnParentPrefixDigest({
    request: asJsonRecord(rawInput.request),
    goalId: requireNonEmptyString(rawInput.goal_id, "goal_id"),
    agentId: requireNonEmptyString(rawInput.agent_id, "agent_id"),
    contextEpoch: requireNonEmptyString(rawInput.context_epoch, "context_epoch"),
    foldCfg: jsonObject(rawInput.fold_cfg),
    ignoreExploratoryTodoId: optionalNonEmptyString(rawInput.ignore_exploratory_todo_id, "ignore_exploratory_todo_id"),
    sourceNumbers,
  });
  return {prefix_digest: digest};
}

export function semanticUnitPartitionExploratoryOp(rawInput: JsonObject): JsonObject {
  const sourceNumbers = resolveSourceNumbers(rawInput);
  const part = partitionExploratoryContextForFold(
    asJsonRecord(rawInput.request),
    optionalNonEmptyString(rawInput.todo_id, "todo_id") ?? "",
    sourceNumbers,
  );
  return {
    has_folded_inline: part.hasFoldedInline,
    retained_exploratory_context: part.retainedExploratoryContext === undefined ? null : (part.retainedExploratoryContext as JsonObject),
    baseline_inline_text: part.baselineInlineText,
  };
}

export function semanticUnitWireStripOp(rawInput: JsonObject): JsonObject {
  const foldReceipt = asJsonRecord(rawInput.fold_receipt);
  const compact = rawInput.compact === true;
  const cleaned = compact
    ? compactSemanticUnitFoldWireFields(foldReceipt)
    : stripInternalSemanticUnitFoldAuditFields(foldReceipt);
  return {fold_receipt: cleaned as JsonObject};
}

export function semanticUnitCoveredDigestsOp(rawInput: JsonObject): JsonObject {
  const sourceNumbers = resolveSourceNumbers(rawInput);
  const digests = computeCoveredExploratoryDigests({
    recordedBaseline: rawInput.recorded_baseline ?? null,
    request: asJsonRecord(rawInput.request),
    todoId: optionalNonEmptyString(rawInput.todo_id, "todo_id") ?? "",
    sourceNumbers,
  });
  return {covered_exploratory_digests: digests};
}
