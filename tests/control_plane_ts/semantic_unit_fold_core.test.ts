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
  mergeSemanticUnitFactLists,
  partitionForCoveredFoldSpan,
  sha256Hex,
  stripInternalSemanticUnitFoldAuditFields,
  validateReadOnlyObsCommand,
} from "../../loopx/control_plane/turn_driver/semantic_unit_fold_core.ts";
import {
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
    supportedCapabilities: ["local_file_pointer_read", "session_identity_binding"],
    surfaceOp: "replace",
  });
  assert.equal(dshReplaceSafety.erasesNativeHistory, true);
  assert.equal(dshReplaceSafety.executionMode, "in_session_surface_replace");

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

  // Projection gate rejects native resume without fold_and_prefetch / in_tree_span_fold.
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
  const projDenied = planNextTurnSemanticUnitFoldProjection({
    request: req,
    latest_fold: {
      ...hooksAllowed,
      prefix_digest: prefixDigest,
      covered_exploratory_digests: computeCoveredExploratoryDigests({
        recordedBaseline: null,
        request: req,
        todoId: "todo_host_1",
      }),
    },
    fold_cfg: {enabled: true},
    goal_id: "goal-h",
    agent_id: "agent-h",
    context_epoch: "epoch-host-1",
    host_id: "codex-cli",
    iteration_context: "resume",
    session_action: "resume",
  });
  assert.equal(projDenied.decision, "keep_raw");
  assert.equal((projDenied.fold_payload as Record<string, unknown>).fallback_reason, "native_resume_retains_history");
});
