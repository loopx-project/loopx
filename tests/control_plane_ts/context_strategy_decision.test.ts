import assert from "node:assert/strict";
import test from "node:test";

import {
  adjudicateContextStrategyAdoption,
  parseContextStrategyProposal,
  resolveHostContextStrategyExecution,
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

  for (const proposed_operator of ["EpochReset", "FoldToReceipt"]) {
    const input = {proposed_operator, boundary_kind: "todo_settled", host_id: "dsh"};
    const fallback = resolveHostContextStrategyExecution({...input, supported_capabilities: ["session_identity_binding"]});
    assert.equal(fallback.effective_operator_candidate, "KeepRaw");
    assert.equal(fallback.replaces_prior_history, false);
    const qualified = resolveHostContextStrategyExecution({...input, supported_capabilities: ["epoch_reset"]});
    assert.equal(qualified.effective_operator_candidate, "EpochReset");
  }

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
