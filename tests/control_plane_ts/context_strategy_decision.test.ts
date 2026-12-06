import assert from "node:assert/strict";
import test from "node:test";

import {
  MODEL_PREFIX_STATE_REUSE_MODES,
  adjudicateContextStrategyAdoption,
  parseContextStrategyProposal,
  resolveHostContextStrategyExecution,
  resolveModelPrefixStateCapabilities,
} from "../../loopx/control_plane/quota/context_strategy_decision.ts";

test("parseContextStrategyProposal handles empty, valid, and malformed piggybacked JSON", () => {
  const empty = parseContextStrategyProposal({proposal_json: ""});
  assert.equal(empty.status, "implicit_keep_raw");
  assert.equal(empty.proposed_operator, "KeepRaw");

  const invalid = parseContextStrategyProposal({proposal_json: "{broken"});
  assert.equal(invalid.status, "malformed_proposal");
  assert.equal(invalid.proposed_operator, "KeepRaw");

  const valid = parseContextStrategyProposal({
    proposal_json: JSON.stringify({
      schema_version: "turn_context_strategy_proposal_v0",
      proposed_operator: "EpochReset",
      boundary_kind: "todo_settled",
      rationale: "Settled Todo 1",
      retain_raw_dependency: "",
      failure_facts: ["f1"],
      open_obligations: ["o1"],
      next_command: ["git", "status", "--short"],
    }),
  });
  assert.equal(valid.status, "explicit_proposal");
  assert.equal(valid.proposed_operator, "EpochReset");
  assert.equal((valid.prefetch_safety as Record<string, unknown>).allowed, true);
});

test("resolveHostContextStrategyExecution enforces HostCapabilities and native resume history retention", () => {
  const codexSettledFold = resolveHostContextStrategyExecution({
    proposed_operator: "FoldToReceipt",
    boundary_kind: "todo_settled",
    host_id: "codex-cli",
    supported_capabilities: ["epoch_reset", "managed_thread_resume"],
  });
  assert.equal(codexSettledFold.effective_operator_candidate, "EpochReset");
  assert.equal(codexSettledFold.replaces_prior_history, true);
  assert.equal(codexSettledFold.cold_prefix_rebuilt, true);

  const codexLockedResume = resolveHostContextStrategyExecution({
    proposed_operator: "EpochReset",
    boundary_kind: "todo_settled",
    host_id: "codex-cli",
    supported_capabilities: ["epoch_reset", "managed_thread_resume"],
    forced_session_mode: "resume_locked",
  });
  assert.equal(codexLockedResume.effective_operator_candidate, "KeepRaw");
  assert.equal(codexLockedResume.replaces_prior_history, false);
  assert.equal(codexLockedResume.host_downgrade_reason, "native_resume_retains_history");

  const dshSpanFold = resolveHostContextStrategyExecution({
    proposed_operator: "FoldToReceipt",
    boundary_kind: "todo_settled",
    host_id: "dsh",
    supported_capabilities: ["epoch_reset", "in_tree_span_fold"],
  });
  assert.equal(dshSpanFold.effective_operator_candidate, "FoldToReceipt");
  assert.equal(dshSpanFold.cold_prefix_rebuilt, false);
});

test("adjudicateContextStrategyAdoption enforces KeepRaw counterexamples and cold-prefix break-even", () => {
  const sourceRef = {path: "/tmp/source.jsonl", sha256: "b".repeat(64)};

  const activeDep = adjudicateContextStrategyAdoption({
    proposal_json: JSON.stringify({
      schema_version: "turn_context_strategy_proposal_v0",
      proposed_operator: "EpochReset",
      boundary_kind: "active_hypothesis",
      rationale: "Try compressing",
      retain_raw_dependency: "Need exact assertion line from failing test output",
    }),
    host_id: "codex-cli",
    supported_capabilities: ["epoch_reset", "managed_thread_resume"],
    context_epoch: "epoch:g:0",
    result_kind: "validated_progress",
    turn_settled: true,
    source_ref: sourceRef,
    baseline_history_tokens: 4000,
    replacement_tokens: 180,
    parent_prefix_tokens: 800,
  });
  assert.equal((activeDep.core_adoption as Record<string, unknown>).adopted_operator, "KeepRaw");
  assert.equal(
    (activeDep.core_adoption as Record<string, unknown>).fallback_reason,
    "agent_declared_raw_dependency",
  );

  const adopted = adjudicateContextStrategyAdoption({
    proposal_json: JSON.stringify({
      schema_version: "turn_context_strategy_proposal_v0",
      proposed_operator: "EpochReset",
      boundary_kind: "todo_settled",
      rationale: "Settled large exploration",
      retain_raw_dependency: "",
      failure_facts: ["quadratic loop timed out"],
      open_obligations: ["start Todo 2"],
    }),
    host_id: "codex-cli",
    supported_capabilities: ["epoch_reset", "managed_thread_resume"],
    context_epoch: "epoch:g:0",
    next_context_epoch: "epoch:g:1",
    result_kind: "validated_completion",
    turn_settled: true,
    source_ref: sourceRef,
    baseline_history_tokens: 4200,
    replacement_tokens: 190,
    parent_prefix_tokens: 1000,
  });
  assert.equal((adopted.core_adoption as Record<string, unknown>).adopted_operator, "EpochReset");
  assert.equal(
    (adopted.core_adoption as Record<string, unknown>).next_turn_session_action,
    "start_new",
  );
  assert.ok(adopted.handoff_receipt !== null);
});

test("resolveModelPrefixStateCapabilities and cold-prefix amortization enforce model/serving reuse regimes", () => {
  assert.deepEqual(MODEL_PREFIX_STATE_REUSE_MODES, [
    "token_prefix_kv",
    "semantic_anchor_checkpoint",
    "append_only_evolving_state",
    "explicit_breakpoint_required",
  ]);

  // 1. Pure KV/MLA (DeepSeek-V3.2 / GPT): preserves prefix at settled boundary; reasoning KV chain breaks on intra-turn active_hypothesis.
  const dsV3Settled = resolveHostContextStrategyExecution({
    proposed_operator: "FoldToReceipt",
    boundary_kind: "todo_settled",
    host_id: "dsh-loopx-plugin",
    supported_capabilities: ["epoch_reset", "in_tree_span_fold"],
    model_id: "deepseek-reasoner",
  });
  assert.equal(dsV3Settled.effective_operator_candidate, "FoldToReceipt");
  assert.equal(dsV3Settled.cold_prefix_rebuilt, false);
  assert.equal(dsV3Settled.prefix_cache_invalidation_reason, null);

  const dsV3MidTurn = resolveHostContextStrategyExecution({
    proposed_operator: "FoldToReceipt",
    boundary_kind: "active_hypothesis",
    host_id: "dsh-loopx-plugin",
    supported_capabilities: ["epoch_reset", "in_tree_span_fold"],
    model_id: "deepseek-reasoner",
  });
  assert.equal(dsV3MidTurn.effective_operator_candidate, "FoldToReceipt");
  assert.equal(dsV3MidTurn.cold_prefix_rebuilt, true);
  assert.equal(
    dsV3MidTurn.prefix_cache_invalidation_reason,
    "active_hypothesis_breaks_reasoning_kv_chain",
  );

  // 2. Hybrid linear/SSM evolving-state model (DeepSeek-V4-Flash / Qwen3.6 / Kimi-K3):
  //    Standard backend without semantic-anchor checkpoints marks cold_prefix_rebuilt=true and charges coldAmortTokens.
  const dsV4Standard = resolveHostContextStrategyExecution({
    proposed_operator: "FoldToReceipt",
    boundary_kind: "todo_settled",
    host_id: "dsh-loopx-plugin",
    supported_capabilities: ["epoch_reset", "in_tree_span_fold"],
    model_id: "deepseek-v4-1-flash-260910",
  });
  assert.equal(
    (dsV4Standard.model_prefix_state_profile as Record<string, unknown>).prefix_state_reuse_mode,
    "append_only_evolving_state",
  );
  assert.equal(dsV4Standard.cold_prefix_rebuilt, true);
  assert.equal(
    dsV4Standard.prefix_cache_invalidation_reason,
    "evolving_state_without_semantic_anchor",
  );

  const sourceRef = {path: "/tmp/source.jsonl", sha256: "c".repeat(64)};
  const foldProposal = JSON.stringify({
    schema_version: "turn_context_strategy_proposal_v0",
    proposed_operator: "FoldToReceipt",
    boundary_kind: "todo_settled",
    rationale: "Settled small Todo after large warm prefix",
    retain_raw_dependency: "",
    failure_facts: [],
    open_obligations: ["continue Todo 2"],
  });

  // With 40k parent prefix tokens and only 1,500 -> 200 fold savings, standard evolving-state backend
  // charges 10k cold amortization and rejects the fold to KeepRaw, whereas FreeToken semantic-anchor backend adopts it!
  const rejectedOnStandardBackend = adjudicateContextStrategyAdoption({
    proposal_json: foldProposal,
    host_id: "dsh-loopx-plugin",
    supported_capabilities: ["epoch_reset", "in_tree_span_fold"],
    model_id: "deepseek-v4-1-flash-260910",
    context_epoch: "epoch:g:0",
    next_context_epoch: "epoch:g:1",
    result_kind: "validated_completion",
    turn_settled: true,
    source_ref: sourceRef,
    baseline_history_tokens: 1500,
    replacement_tokens: 200,
    parent_prefix_tokens: 40000,
  });
  assert.equal(
    (rejectedOnStandardBackend.core_adoption as Record<string, unknown>).adopted_operator,
    "KeepRaw",
  );
  assert.equal(
    (rejectedOnStandardBackend.core_adoption as Record<string, unknown>).fallback_reason,
    "insufficient_amortized_net_savings",
  );

  const adoptedOnFreeTokenBackend = adjudicateContextStrategyAdoption({
    proposal_json: foldProposal,
    host_id: "dsh-loopx-plugin",
    supported_capabilities: ["epoch_reset", "in_tree_span_fold"],
    model_id: "deepseek-v4-1-flash-260910",
    serving_engine: "freetoken",
    context_epoch: "epoch:g:0",
    next_context_epoch: "epoch:g:1",
    result_kind: "validated_completion",
    turn_settled: true,
    source_ref: sourceRef,
    baseline_history_tokens: 1500,
    replacement_tokens: 200,
    parent_prefix_tokens: 40000,
  });
  assert.equal(
    (adoptedOnFreeTokenBackend.core_adoption as Record<string, unknown>).adopted_operator,
    "FoldToReceipt",
  );
  assert.equal(
    (adoptedOnFreeTokenBackend.core_adoption as Record<string, unknown>).cold_prefix_rebuilt,
    false,
  );

  // 3. Explicit breakpoint models (Claude): require anchor_cache_breakpoint_placed=true to avoid cold rebuild.
  const claudeUnmarked = resolveHostContextStrategyExecution({
    proposed_operator: "FoldToReceipt",
    boundary_kind: "todo_settled",
    host_id: "claude",
    supported_capabilities: ["in_tree_span_fold"],
    model_id: "claude-sonnet-4-5",
  });
  assert.equal(claudeUnmarked.cold_prefix_rebuilt, true);
  assert.equal(
    claudeUnmarked.prefix_cache_invalidation_reason,
    "missing_explicit_anchor_cache_breakpoint",
  );

  const claudeMarked = resolveHostContextStrategyExecution({
    proposed_operator: "FoldToReceipt",
    boundary_kind: "todo_settled",
    host_id: "claude",
    supported_capabilities: ["in_tree_span_fold"],
    model_id: "claude-sonnet-4-5",
    model_capabilities: {anchor_cache_breakpoint_placed: true},
  });
  assert.equal(claudeMarked.cold_prefix_rebuilt, false);
  assert.equal(claudeMarked.prefix_cache_invalidation_reason, null);

  assert.throws(
    () =>
      resolveModelPrefixStateCapabilities({
        model_capabilities: {prefix_state_reuse_mode: "unknown_mode"},
      }),
    /prefix_state_reuse_mode must be one of/,
  );
});
