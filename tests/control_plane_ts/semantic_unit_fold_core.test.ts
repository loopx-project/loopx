import assert from "node:assert/strict";
import test from "node:test";

import {
  DEFAULT_TODO_FOLD_MAX_OBS_BYTES,
  MAX_TODO_FOLD_FACT_LENGTH,
  MAX_TODO_FOLD_FAILURE_FACTS,
  MAX_TODO_FOLD_OPEN_OBLIGATIONS,
  compactSemanticUnitFoldWireFields,
  computeCoveredExploratoryDigests,
  computeTurnParentPrefixDigest,
  evaluateHostHistoryErasureSafety,
  evaluateObsNextCommand,
  evaluateSemanticUnitTokenBudget,
  exceedsSemanticUnitFactBudget,
  indexSourceNumberTokens,
  mergeSemanticUnitFactLists,
  partitionForCoveredFoldSpan,
  sha256Hex,
  stableJsonStringify,
  stripInternalSemanticUnitFoldAuditFields,
  validateReadOnlyObsCommand,
} from "../../loopx/control_plane/turn_driver/semantic_unit_fold_core.ts";
import {
  buildSettlementFoldEvalRequest,
  decodeSemanticUnitFoldOption,
  planNextTurnSemanticUnitFoldProjection,
} from "../../loopx/control_plane/turn_driver/semantic_unit_fold_settlement.ts";
import {
  buildSemanticUnitFoldSwap,
  recordSemanticUnitAnchor,
} from "../../loopx/control_plane/quota/stage_then_swap.ts";

test("decodeSemanticUnitFoldOption decodes only top-level semantic_unit_fold without legacy fallbacks", () => {
  const hiddenNested = decodeSemanticUnitFoldOption({
    epoch_prefetch: {semantic_unit_fold: {enabled: true, todo_id: "todo_nested_1"}},
    decision_capture_payload: {
      semantic_unit_fold: {enabled: true, todo_id: "todo_nested_2"},
      epoch_prefetch: {semantic_unit_fold: {enabled: true, todo_id: "todo_nested_3"}},
    },
  });
  assert.equal(hiddenNested.active, false);
  assert.equal(hiddenNested.config, null);

  const disabled = decodeSemanticUnitFoldOption({
    semantic_unit_fold: {enabled: false, min_net_savings_tokens: 64},
  });
  assert.equal(disabled.active, false);
  assert.equal(disabled.config, null);

  const canonical = decodeSemanticUnitFoldOption({
    semantic_unit_fold: {
      enabled: true,
      todo_id: "todo_1",
      min_net_savings_tokens: 128,
      host_id: "dsh",
      surface_op: "replace",
    },
  });
  assert.equal(canonical.active, true);
  const cfg = canonical.config as Record<string, unknown>;
  assert.equal(cfg.todo_id, "todo_1");
  assert.equal(cfg.min_net_savings_tokens, 128);
  assert.equal(cfg.host_id, "dsh");
  assert.equal(cfg.surface_op, "replace");
});

test("fact merge deduplicates cleanly and 512-char / count limits short-circuit", () => {
  const merged = mergeSemanticUnitFactLists(
    ["  err-1  ", "", "err-2"],
    ["err-2", "err-3"],
  );
  assert.deepEqual(merged, ["err-1", "err-2", "err-3"]);
  assert.equal(exceedsSemanticUnitFactBudget(["x".repeat(MAX_TODO_FOLD_FACT_LENGTH)], MAX_TODO_FOLD_FAILURE_FACTS), false);
  assert.equal(exceedsSemanticUnitFactBudget(["x".repeat(MAX_TODO_FOLD_FACT_LENGTH + 1)], MAX_TODO_FOLD_FAILURE_FACTS), true);
  const tooManyFailures = Array.from({length: MAX_TODO_FOLD_FAILURE_FACTS + 1}, (_, i) => `f-${i}`);
  assert.equal(exceedsSemanticUnitFactBudget(tooManyFailures, MAX_TODO_FOLD_FAILURE_FACTS), true);
  const tooManyObligations = Array.from({length: MAX_TODO_FOLD_OPEN_OBLIGATIONS + 1}, (_, i) => `o-${i}`);
  assert.equal(exceedsSemanticUnitFactBudget(tooManyObligations, MAX_TODO_FOLD_OPEN_OBLIGATIONS), true);
});

test("validateReadOnlyObsCommand and evaluateObsNextCommand enforce strict read-only safety", () => {
  assert.equal(validateReadOnlyObsCommand(["git", "status", "--short"]).allowed, true);
  assert.equal(validateReadOnlyObsCommand(["cat", "README.md"]).allowed, true);
  assert.equal(validateReadOnlyObsCommand(["loopx", "quota", "receipt", "--goal-id", "g"]).allowed, true);
  assert.equal(validateReadOnlyObsCommand(["git", "push", "origin", "main"]).allowed, false);
  assert.equal(validateReadOnlyObsCommand(["find", ".", "-exec", "rm", "{}", ";"]).allowed, false);
  assert.equal(validateReadOnlyObsCommand(["git", "status"], "passive_plugin").allowed, false);

  const overflow = evaluateObsNextCommand({
    command: ["cat", "big.txt"],
    exit_code: 0,
    output: "a".repeat(DEFAULT_TODO_FOLD_MAX_OBS_BYTES + 1),
  });
  assert.equal(overflow?.ok, false);
  assert.equal(overflow?.reason, "output_overflow");
});

test("covered exploratory span SHA verification preserves unbound items and flags drift", () => {
  const req = {
    parent_prefix: {policy: "keep"},
    exploratory_context: [
      {todo_id: "todo_1", output: "first"},
      {todo_id: "todo_1", output: "second"},
      {todo_id: "todo_unbound", output: "keep-me"},
    ],
  };
  const prefixDigest = computeTurnParentPrefixDigest({
    request: req,
    goalId: "goal-1",
    agentId: "agent-1",
    contextEpoch: "epoch-1",
    ignoreExploratoryTodoId: "todo_1",
  });
  assert.equal(prefixDigest.length, 64);

  const covered = computeCoveredExploratoryDigests({
    recordedBaseline: null,
    request: req,
    todoId: "todo_1",
  });
  assert.equal(covered.length, 2);

  const exact = partitionForCoveredFoldSpan(req, "todo_1", covered);
  assert.equal(exact.hasFoldedInline, true);
  assert.equal(exact.scopeMismatch, false);
  assert.deepEqual(exact.retainedExploratoryContext, [{todo_id: "todo_unbound", output: "keep-me"}]);

  const lateExtra = {
    ...req,
    exploratory_context: [
      ...req.exploratory_context,
      {todo_id: "todo_1", output: "late-uncovered"},
    ],
  };
  const mismatched = partitionForCoveredFoldSpan(lateExtra, "todo_1", covered);
  assert.equal(mismatched.scopeMismatch, false);

  const tampered = partitionForCoveredFoldSpan(
    {
      ...req,
      exploratory_context: [
        {todo_id: "todo_1", output: "tampered"},
        {todo_id: "todo_1", output: "second"},
      ],
    },
    "todo_1",
    covered,
  );
  assert.equal(tampered.scopeMismatch, true);
});

test("token budget and wire telemetry stripping enforce gate & strip internals", () => {
  const passBudget = evaluateSemanticUnitTokenBudget({
    baselineTokens: 800,
    replacementTokens: 120,
    minNetSavingsTokens: 64,
  });
  assert.equal(passBudget.passed, true);
  assert.equal(passBudget.cold_prefill_amortization_tokens, 6);
  assert.equal(passBudget.amortized_net_savings_tokens, 674);

  const stripped = stripInternalSemanticUnitFoldAuditFields({
    operator: "FoldToReceipt",
    net_savings_tokens: 500,
    covered_exploratory_digests: ["a".repeat(64)],
    replacement_text: "mu body",
  });
  assert.equal("net_savings_tokens" in stripped, false);
  assert.equal("covered_exploratory_digests" in stripped, false);
  assert.equal(stripped.replacement_text, "mu body");

  const compact = compactSemanticUnitFoldWireFields({
    operator: "FoldToReceipt",
    net_savings_tokens: 500,
    replacement_text: "mu body",
    receipt_mu: {todo_id: "t1"},
    error_observation: "none",
  });
  assert.equal("replacement_text" in compact, false);
  assert.equal("receipt_mu" in compact, false);
  assert.equal(compact.operator, "FoldToReceipt");
});

test("HostCapabilities native-history-erasure gate distinguishes DSH/hooks/fresh from codex-cli resume", () => {
  const codexResumeSafety = evaluateHostHistoryErasureSafety({
    hostId: "codex-cli",
    supportedCapabilities: ["epoch_reset", "managed_thread_resume"],
    iterationContext: "resume",
    sessionAction: "resume",
  });
  assert.equal(codexResumeSafety.erasesNativeHistory, false);
  assert.equal(codexResumeSafety.executionMode, "retain_native_keep_raw");
  assert.equal(codexResumeSafety.fallbackReason, "native_resume_retains_history");

  const dshReplaceSafety = evaluateHostHistoryErasureSafety({
    hostId: "dsh",
    supportedCapabilities: ["local_file_pointer_read", "session_identity_binding", "in_tree_span_fold"],
    surfaceOp: "replace",
  });
  assert.equal(dshReplaceSafety.erasesNativeHistory, true);
  assert.equal(dshReplaceSafety.executionMode, "in_session_surface_replace");

  // Config surfaceOp=replace MUST NOT override a bound codex-cli resume or fabricate in_session_surface_replace.
  const codexResumeSurfaceReplaceDenied = evaluateHostHistoryErasureSafety({
    hostId: "codex-cli",
    supportedCapabilities: ["epoch_reset", "quiet_turn", "managed_thread_resume"],
    iterationContext: "resume",
    sessionAction: "resume",
    surfaceOp: "replace",
  });
  assert.equal(codexResumeSurfaceReplaceDenied.erasesNativeHistory, false);
  assert.equal(codexResumeSurfaceReplaceDenied.executionMode, "retain_native_keep_raw");
  assert.equal(codexResumeSurfaceReplaceDenied.fallbackReason, "native_resume_retains_history");

  // Bound resume takes precedence even if config also claims iterationContext=fresh and surfaceOp=replace.
  const boundResumeOverridesConfigFresh = evaluateHostHistoryErasureSafety({
    hostId: "codex-cli",
    supportedCapabilities: ["epoch_reset", "managed_thread_resume"],
    iterationContext: "fresh",
    sessionAction: "resume",
    surfaceOp: "replace",
  });
  assert.equal(boundResumeOverridesConfigFresh.erasesNativeHistory, false);
  assert.equal(boundResumeOverridesConfigFresh.executionMode, "retain_native_keep_raw");

  // Fresh codex-cli dispatch with surfaceOp=replace stays fresh_session_boundary, never in_session_surface_replace.
  const codexFreshWithSurfaceReq = evaluateHostHistoryErasureSafety({
    hostId: "codex-cli",
    supportedCapabilities: ["epoch_reset", "managed_thread_resume"],
    iterationContext: "resume",
    sessionAction: "start_new",
    surfaceOp: "replace",
  });
  assert.equal(codexFreshWithSurfaceReq.erasesNativeHistory, true);
  assert.equal(codexFreshWithSurfaceReq.executionMode, "fresh_session_boundary");

  // Outer DSH without in_tree_span_fold cannot claim in_session_surface_replace via config surfaceOp=replace.
  const outerDshResumeDenied = evaluateHostHistoryErasureSafety({
    hostId: "dsh",
    supportedCapabilities: ["local_file_pointer_read", "session_identity_binding"],
    sessionAction: "resume",
    surfaceOp: "replace",
  });
  assert.equal(outerDshResumeDenied.erasesNativeHistory, false);
  assert.equal(outerDshResumeDenied.executionMode, "retain_native_keep_raw");

  const sourceRef = {path: "receipts/receipt.json", sha256: sha256Hex("receipt")};
  const anchor = recordSemanticUnitAnchor({
    todo_id: "todo_host_1",
    turn_instance_id: "turn_host_1",
    anchor_step_index: 1,
    prefix_digest: "a".repeat(64),
    context_epoch: "epoch-host-1",
  });
  const baseSwapArgs = {
    enabled: true,
    anchor,
    todo_id: "todo_host_1",
    turn_instance_id: "turn_host_1",
    context_epoch: "epoch-host-1",
    prefix_digest: "a".repeat(64),
    now_step_index: 3,
    baseline_tokens: 2000,
    replacement_tokens: 180,
    tokenizer: {name: "tiktoken", encoding: "o200k_base"},
    completion_receipt: {
      todo_id: "todo_host_1",
      completion_receipt_id: "rec-1",
      exit_code: 0,
      sha256: "b".repeat(64),
      source_ref: sourceRef,
    },
  };

  // codex-cli with active native resume must NOT fabricate token savings.
  const deniedResume = buildSemanticUnitFoldSwap({
    ...baseSwapArgs,
    host_id: "codex-cli",
    iteration_context: "resume",
    session_action: "resume",
  });
  assert.equal(deniedResume.operator, "KeepRaw");
  assert.equal(deniedResume.fallback_reason, "native_resume_retains_history");
  assert.equal(deniedResume.preserves_raw_state, true);
  assert.equal(deniedResume.net_savings_tokens, null);
  assert.equal(deniedResume.amortized_net_savings_tokens, null);

  // codex-cli-hooks supports fold_and_prefetch; DSH surface_op=replace erases span in place.
  const hooksAllowed = buildSemanticUnitFoldSwap({
    ...baseSwapArgs,
    host_id: "codex-cli-hooks",
    iteration_context: "resume",
  });
  assert.equal(hooksAllowed.operator, "FoldToReceipt");
  assert.equal(hooksAllowed.history_erasure_mode, "hook_span_fold");

  // Projection gate distinguishes external-only native resume (KeepRaw) from verified inline replacement (prompt gate).
  const req = {
    parent_prefix: "Q",
    exploratory_context: [{todo_id: "todo_host_1", output: "bloat"}],
  };
  const prefixDigest = computeTurnParentPrefixDigest({
    request: req,
    goalId: "goal-h",
    agentId: "agent-h",
    contextEpoch: "epoch-host-1",
    ignoreExploratoryTodoId: "todo_host_1",
  });
  const latestFoldForProjection = {
    ...hooksAllowed,
    prefix_digest: prefixDigest,
    covered_exploratory_digests: computeCoveredExploratoryDigests({
      recordedBaseline: null,
      request: req,
      todoId: "todo_host_1",
    }),
  };

  // External-observation-only (no verified inline covered records) on bound codex-cli resume MUST stay KeepRaw
  // with 0 savings even when surface_op=replace is configured.
  const projExternalDenied = planNextTurnSemanticUnitFoldProjection({
    request: {parent_prefix: "Q"},
    latest_fold: latestFoldForProjection,
    fold_cfg: {enabled: true, surface_op: "replace"},
    goal_id: "goal-h",
    agent_id: "agent-h",
    context_epoch: "epoch-host-1",
    host_id: "codex-cli",
    iteration_context: "resume",
    session_action: "resume",
    surface_op: "replace",
  });
  assert.equal(projExternalDenied.decision, "keep_raw");
  const deniedPayload = projExternalDenied.fold_payload as Record<string, unknown>;
  assert.equal(deniedPayload.operator, "KeepRaw");
  assert.equal(deniedPayload.fallback_reason, "native_resume_retains_history");
  assert.equal(deniedPayload.history_erasure_mode, "retain_native_keep_raw");
  assert.equal(deniedPayload.bytes_saved, 0);
  assert.equal(deniedPayload.net_savings_tokens, null);

  // Verified inline covered exploration in THIS new request proceeds to the actual render-cost prompt gate
  // without spoofing in_session_surface_replace or carrying over external savings.
  const projInlineGate = planNextTurnSemanticUnitFoldProjection({
    request: req,
    latest_fold: latestFoldForProjection,
    fold_cfg: {enabled: true, surface_op: "replace"},
    goal_id: "goal-h",
    agent_id: "agent-h",
    context_epoch: "epoch-host-1",
    host_id: "codex-cli",
    iteration_context: "resume",
    session_action: "resume",
    surface_op: "replace",
  });
  assert.equal(projInlineGate.decision, "evaluate_prompt_gate");
  assert.equal(projInlineGate.has_inline, true);
  assert.deepEqual(projInlineGate.removed_span, [0, 1]);
  const projectedInlineFold = projInlineGate.projected_fold as Record<string, unknown>;
  assert.equal(projectedInlineFold.operator, "FoldToReceipt");
  assert.equal(projectedInlineFold.history_erasure_mode, "retain_native_keep_raw");
  assert.equal("net_savings_tokens" in projectedInlineFold, false);

  // Explicit replace_exploratory_context=false on inline resume still fails closed KeepRaw.
  const projInlineNoReplace = planNextTurnSemanticUnitFoldProjection({
    request: req,
    latest_fold: latestFoldForProjection,
    fold_cfg: {enabled: true, replace_exploratory_context: false},
    goal_id: "goal-h",
    agent_id: "agent-h",
    context_epoch: "epoch-host-1",
    host_id: "codex-cli",
    iteration_context: "resume",
    session_action: "resume",
  });
  assert.equal(projInlineNoReplace.decision, "keep_raw");
  assert.equal((projInlineNoReplace.fold_payload as Record<string, unknown>).fallback_reason, "negative_net_savings");

  // Settlement eval prep uses actual plan host/session dispatch, ignoring spoofed fold_cfg host/capability overrides.
  const settlementPrep = buildSettlementFoldEvalRequest({
    fold_cfg: {
      enabled: true,
      host_id: "dsh",
      supported_capabilities: ["in_tree_span_fold"],
      iteration_context: "fresh",
      session_action: "start_new",
      surface_op: "replace",
    },
    plan: {
      host: {kind: "codex-cli"},
      session: {action: "resume", context_policy: {mode: "resume"}},
    },
    result: {summary: "done"},
    journal: {request: req},
    anchor,
    source_ref: sourceRef,
    goal_id: "goal-h",
    agent_id: "agent-h",
    todo_id: "todo_host_1",
    turn_instance_id: "turn_host_1",
    context_epoch: "epoch-host-1",
    receipt_id: "rec-1",
    completion_record: {todo_id: "todo_host_1"},
    recorded_baseline: null,
    host_id: "codex-cli",
  });
  const evalReq = settlementPrep.fold_eval_req as Record<string, unknown>;
  assert.equal(evalReq.host_id, "codex-cli");
  assert.equal(evalReq.session_action, "resume");
  assert.equal(evalReq.iteration_context, "resume");
  assert.equal(
    (evalReq.supported_capabilities as string[]).includes("in_tree_span_fold"),
    false,
  );
  const deniedWithSurfaceReplace = buildSemanticUnitFoldSwap({
    ...baseSwapArgs,
    host_id: evalReq.host_id as string,
    supported_capabilities: evalReq.supported_capabilities as string[],
    iteration_context: evalReq.iteration_context as string,
    session_action: evalReq.session_action as string,
    surface_op: "replace",
  });
  assert.equal(deniedWithSurfaceReplace.operator, "KeepRaw");
  assert.equal(deniedWithSurfaceReplace.fallback_reason, "native_resume_retains_history");
  assert.equal(deniedWithSurfaceReplace.net_savings_tokens, null);
  assert.equal(deniedWithSurfaceReplace.amortized_net_savings_tokens, null);
  assert.equal(deniedWithSurfaceReplace.bytes_saved, 0);
  assert.equal(deniedWithSurfaceReplace.history_erasure_mode, "retain_native_keep_raw");
  assert.deepEqual(deniedWithSurfaceReplace.host_capabilities, [
    "epoch_reset",
    "quiet_turn",
    "managed_thread_resume",
    "local_file_pointer_read",
    "session_identity_binding",
  ]);
});

test("single-authority HostCapabilities registry routes every host tier and records receipt flags", () => {
  const dshAuto = evaluateHostHistoryErasureSafety({
    hostId: "dsh",
    sessionAction: "resume",
    iterationContext: "resume",
  });
  assert.equal(dshAuto.erasesNativeHistory, true);
  assert.equal(dshAuto.executionMode, "in_session_surface_replace");
  assert.equal(dshAuto.fallbackReason, null);
  assert.equal(dshAuto.hostCapabilities.includes("in_tree_span_fold"), true);

  const appServerAuto = evaluateHostHistoryErasureSafety({
    hostId: "codex-app-server",
    sessionAction: "resume",
    iterationContext: "resume",
  });
  assert.equal(appServerAuto.erasesNativeHistory, true);
  assert.equal(appServerAuto.executionMode, "in_session_surface_replace");
  assert.equal(appServerAuto.fallbackReason, null);
  assert.equal(appServerAuto.hostCapabilities.includes("in_tree_span_fold"), true);

  const hooksAuto = evaluateHostHistoryErasureSafety({
    hostId: "codex-cli-hooks",
    sessionAction: "resume",
    iterationContext: "resume",
  });
  assert.equal(hooksAuto.erasesNativeHistory, true);
  assert.equal(hooksAuto.executionMode, "hook_span_fold");
  assert.equal(hooksAuto.fallbackReason, null);
  assert.equal(hooksAuto.hostCapabilities.includes("fold_and_prefetch"), true);

  const codexResumeAuto = evaluateHostHistoryErasureSafety({
    hostId: "codex-cli",
    sessionAction: "resume",
    iterationContext: "resume",
  });
  assert.equal(codexResumeAuto.erasesNativeHistory, false);
  assert.equal(codexResumeAuto.executionMode, "retain_native_keep_raw");
  assert.equal(codexResumeAuto.fallbackReason, "native_resume_retains_history");
  assert.equal(codexResumeAuto.hostCapabilities.includes("in_tree_span_fold"), false);

  const codexFreshAuto = evaluateHostHistoryErasureSafety({
    hostId: "codex-cli",
    sessionAction: "start_new",
    iterationContext: "fresh",
  });
  assert.equal(codexFreshAuto.erasesNativeHistory, true);
  assert.equal(codexFreshAuto.executionMode, "fresh_session_boundary");
  assert.equal(codexFreshAuto.fallbackReason, null);

  const sourceRef = {path: "receipts/receipt.json", sha256: sha256Hex("receipt-tier")};
  const anchor = recordSemanticUnitAnchor({
    todo_id: "todo_tier_1",
    turn_instance_id: "turn_tier_1",
    anchor_step_index: 1,
    prefix_digest: "c".repeat(64),
    context_epoch: "epoch-tier-1",
  });
  const native = {
    before_turn_id: "native-task",
    native_session_sha256: "1".repeat(64),
    native_input_sha256: "2".repeat(64),
  };
  const appServerRequest = {
    enabled: true,
    anchor,
    todo_id: "todo_tier_1",
    turn_instance_id: "turn_tier_1",
    context_epoch: "epoch-tier-1",
    prefix_digest: "c".repeat(64),
    now_step_index: 3,
    baseline_tokens: 2000,
    replacement_tokens: 180,
    tokenizer: {name: "tiktoken", encoding: "o200k_base"},
    host_id: "codex-app-server",
    session_action: "resume",
    iteration_context: "resume",
    completion_receipt: {
      todo_id: "todo_tier_1",
      completion_receipt_id: "rec-tier-1",
      exit_code: 0,
      sha256: "d".repeat(64),
      source_ref: sourceRef,
    },
  };
  for (const bad of [null, {...native, native_input_sha256: "bad"}, {...native, before_turn_id: " "}]) {
    const rejected = buildSemanticUnitFoldSwap({
      ...appServerRequest, anchor: {...anchor, native_revert: bad},
      before_turn_id: "from-config", reclaim_bounds: native,
    });
    assert.equal(rejected.operator, "KeepRaw");
    assert.equal(rejected.fallback_reason, "missing_revert_anchor");
    assert.equal(rejected.history_erasure_mode, "retain_native_keep_raw");
  }
  const appServerSwap = buildSemanticUnitFoldSwap({
    ...appServerRequest, anchor: {...anchor, native_revert: native},
  });
  assert.equal((appServerSwap.reclaim_bounds as Record<string, unknown>).before_turn_id, "native-task");
  assert.equal(appServerSwap.operator, "FoldToReceipt");
  assert.equal(appServerSwap.history_erasure_mode, "in_session_surface_replace");
  assert.equal(appServerSwap.fallback_reason, null);
  assert.equal(
    (appServerSwap.host_capabilities as string[]).includes("in_tree_span_fold"),
    true,
  );
});

test("legacy Python float canonical encoding (1.0 / 1e-05) preserves v0 prefix and covered digests while rejecting tamper", () => {
  const legacyPrefixJson =
    '{"agent_id":"agent-1","context_epoch":"epoch-1","goal_id":"goal-1","parent_prefix":{"eps":1e-05,"version":1.0},"retained_items":[]}';
  const expectedLegacyPrefixDigest = sha256Hex(legacyPrefixJson);

  const reqWithFloatPrefix = {
    parent_prefix: {version: 1, eps: 0.00001},
    exploratory_context: [
      {todo_id: "todo_1", score: 1, output: "bloat"},
    ],
  };
  const root = {request: reqWithFloatPrefix};
  const sourceNumbers = indexSourceNumberTokens(root, [
    {path: ["request", "parent_prefix", "version"], token: "1.0"},
    {path: ["request", "parent_prefix", "eps"], token: "1e-05"},
    {path: ["request", "exploratory_context", 0, "score"], token: "1.0"},
  ]);
  const livePrefix = computeTurnParentPrefixDigest({
    request: reqWithFloatPrefix,
    goalId: "goal-1",
    agentId: "agent-1",
    contextEpoch: "epoch-1",
    ignoreExploratoryTodoId: "todo_1",
    sourceNumbers,
  });
  assert.equal(livePrefix, expectedLegacyPrefixDigest);

  // Without the 1.0 float token (genuine int 1 vs legacy float 1.0), digest MUST NOT spuriously match.
  const intOnlyPrefix = computeTurnParentPrefixDigest({
    request: reqWithFloatPrefix,
    goalId: "goal-1",
    agentId: "agent-1",
    contextEpoch: "epoch-1",
    ignoreExploratoryTodoId: "todo_1",
  });
  assert.notEqual(intOnlyPrefix, expectedLegacyPrefixDigest);

  // Legacy recordedBaseline string containing `1.0` produces exact legacy per-item digest.
  const legacyItemJson = '{"output":"bloat","score":1.0,"todo_id":"todo_1"}';
  const expectedLegacyItemDigest = sha256Hex(legacyItemJson);
  const coveredFromBaseline = computeCoveredExploratoryDigests({
    recordedBaseline: `[${legacyItemJson}]`,
    request: {},
    todoId: "todo_1",
  });
  assert.deepEqual(coveredFromBaseline, [expectedLegacyItemDigest]);

  const coveredFromLive = computeCoveredExploratoryDigests({
    recordedBaseline: null,
    request: reqWithFloatPrefix,
    todoId: "todo_1",
    sourceNumbers,
  });
  assert.deepEqual(coveredFromLive, [expectedLegacyItemDigest]);

  // Partitioning with matching sourceNumbers verifies legacy digest; tampering still fails closed.
  const matchedSpan = partitionForCoveredFoldSpan(
    reqWithFloatPrefix,
    "todo_1",
    [expectedLegacyItemDigest],
    sourceNumbers,
  );
  assert.equal(matchedSpan.scopeMismatch, false);
  assert.deepEqual(matchedSpan.removedRange, [0, 1]);
  assert.equal(matchedSpan.baselineInlineText, `[${legacyItemJson}]`);
  assert.equal(stableJsonStringify(reqWithFloatPrefix.exploratory_context[0], sourceNumbers), legacyItemJson);

  const tamperedSpan = partitionForCoveredFoldSpan(
    {
      ...reqWithFloatPrefix,
      exploratory_context: [{todo_id: "todo_1", score: 2, output: "bloat"}],
    },
    "todo_1",
    [expectedLegacyItemDigest],
    indexSourceNumberTokens(
      {request: {exploratory_context: [{todo_id: "todo_1", score: 2, output: "bloat"}]}},
      [{path: ["request", "exploratory_context", 0, "score"], token: "2.0"}],
    ),
  );
  assert.equal(tamperedSpan.scopeMismatch, true);
});
