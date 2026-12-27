import assert from "node:assert/strict";
import test from "node:test";
import {
  AUTO_FOLD_MODES,
  MANAGED_OPERATOR_PRESETS,
  META_DECISION_OPERATOR_KEYS,
  describeManagedOperatorCatalog,
  evaluateManagedOperatorEffectiveState,
  evaluateStagnationSelectiveReset,
  resolveManagedOperatorConfig,
} from "../../loopx/control_plane/turn_driver/managed_operator_config.ts";
import {resolveTurnExecutionConfig} from "../../loopx/control_plane/turn_driver/turn_execution_config.ts";

test("catalog exposes presets, autoFold cache-safe thresholds, and non-escalation invariants", () => {
  const catalog = describeManagedOperatorCatalog();
  assert.equal(catalog.schema_version, "loopx_managed_operator_catalog_v0");
  assert.deepEqual(AUTO_FOLD_MODES, ["off", "interactive", "long_horizon_cache_safe"]);
  assert.deepEqual(MANAGED_OPERATOR_PRESETS, ["off", "interactive", "long_horizon_bench", "custom"]);
  assert.deepEqual(META_DECISION_OPERATOR_KEYS, [
    "stride",
    "stagnationSelectiveReset",
    "sessionRetrievalGated",
    "turnMemory",
    "ratchetGate",
  ]);
  const boundary = catalog.non_escalation_boundary as Record<string, unknown>;
  assert.equal(boundary.implicitly_grants_session_history_access, false);
  assert.equal(boundary.implicitly_grants_turn_memory_consent, false);
  assert.equal(boundary.rechecks_authorization_on_every_dispatch, true);
  assert.equal(boundary.auto_promotes_session_to_team_preferences, false);
  assert.equal(boundary.requires_daemon_restart, false);
});

test("presets expand deterministically and preserve strict baseline off parity", () => {
  const baseline = resolveManagedOperatorConfig({});
  assert.equal(baseline.active, false);
  assert.equal(baseline.preset, "off");
  assert.equal(baseline.autoFold, "off");
  assert.equal(baseline.semantic_unit_fold, null);
  assert.deepEqual(baseline.ablation_switches, {
    fold_mode: "off",
    fold_high_watermark_ratio: null,
    session_retrieval_mode: "off",
    turn_memory_enabled: false,
    stride_mode: "off",
    stagnation_selective_reset: false,
    ratchet_gate_enabled: false,
  });

  const interactive = resolveManagedOperatorConfig({
    patch: {preset: "interactive"},
    patch_target: "goal_policy",
  });
  assert.equal(interactive.active, true);
  assert.equal(interactive.preset, "interactive");
  assert.equal(interactive.autoFold, "interactive");
  assert.equal((interactive.semantic_unit_fold as Record<string, unknown>).high_watermark_ratio, 0.85);
  assert.deepEqual(interactive.metaDecisionOperators, {
    stride: true,
    stagnationSelectiveReset: false,
    sessionRetrievalGated: false,
    turnMemory: false,
    ratchetGate: false,
  });

  const bench = resolveManagedOperatorConfig({
    patch: {preset: "long_horizon_bench"},
    patch_target: "goal_policy",
  });
  assert.equal(bench.active, true);
  assert.equal(bench.preset, "long_horizon_bench");
  assert.equal(bench.autoFold, "long_horizon_cache_safe");
  const fold = bench.semantic_unit_fold as Record<string, unknown>;
  assert.equal(fold.high_watermark_ratio, 0.75);
  assert.equal(fold.min_net_savings_tokens, 4096);
  assert.equal(fold.cold_prefill_amortization_tokens, 8192);
  assert.deepEqual(bench.metaDecisionOperators, {
    stride: true,
    stagnationSelectiveReset: true,
    sessionRetrievalGated: true,
    turnMemory: true,
    ratchetGate: true,
  });
  assert.deepEqual(bench.ablation_switches, {
    fold_mode: "high_watermark",
    fold_high_watermark_ratio: 0.75,
    session_retrieval_mode: "t_gated",
    turn_memory_enabled: true,
    stride_mode: "evidence_conditioned_v1",
    stagnation_selective_reset: true,
    ratchet_gate_enabled: true,
  });

  // Switching back to "off" restores exact baseline fingerprint parity.
  const backOff = resolveManagedOperatorConfig({
    goal_policy: {managed_operators: bench.persistable},
    patch: {preset: "off"},
    patch_target: "session_override",
  });
  assert.equal(backOff.active, false);
  assert.equal(backOff.preset, "off");
  assert.equal(backOff.configured_fingerprint, baseline.configured_fingerprint);
});

test("single-operator custom combinations and validation boundaries", () => {
  const singleFactor = resolveManagedOperatorConfig({
    patch: {
      preset: "off",
      metaDecisionOperators: {sessionRetrievalGated: true},
    },
  });
  assert.equal(singleFactor.preset, "custom");
  assert.equal(singleFactor.autoFold, "off");
  assert.deepEqual(singleFactor.metaDecisionOperators, {
    stride: false,
    stagnationSelectiveReset: false,
    sessionRetrievalGated: true,
    turnMemory: false,
    ratchetGate: false,
  });

  assert.throws(
    () =>
      resolveManagedOperatorConfig({
        patch: {autoFold: "off", autoFoldThresholds: {highWatermarkRatio: 0.75}},
      }),
    /autoFoldThresholds requires autoFold/,
  );

  assert.throws(
    () =>
      resolveManagedOperatorConfig({
        patch: {autoFold: "long_horizon_cache_safe", auto_fold: "interactive"},
      }),
    /conflicting autoFold and auto_fold/,
  );
});

test("lifecycle distinguishes configured, pending_next_turn, and effective with truthful degradations", () => {
  const sessionIdentity = {
    session_id: "a".repeat(32),
    goal_id: "goal-alpha",
    goal_instance_id: "inst-1",
    managed_agent_id: "builder",
  };
  const executorIdentity = {
    agent_id: "codex",
    agent_model_id: "gpt-5.4",
    permission_mode: "workspace_write",
  };

  // 1. Untouched baseline session before first turn -> configured
  const untouched = evaluateManagedOperatorEffectiveState({
    configured: resolveManagedOperatorConfig({}),
    explicitly_configured: false,
    active_turn_id: null,
    session_identity: sessionIdentity,
    executor_identity: executorIdentity,
  });
  assert.equal(untouched.state, "configured");
  assert.equal(untouched.pending_next_turn, null);

  // 2. Toggle long_horizon_bench while active turn is running -> pending_next_turn (active_turn_in_flight)
  const bench = resolveManagedOperatorConfig({patch: {preset: "long_horizon_bench"}});
  const inFlight = evaluateManagedOperatorEffectiveState({
    configured: bench,
    explicitly_configured: true,
    active_turn_id: "turn_active_1",
    session_identity: sessionIdentity,
    executor_identity: executorIdentity,
  });
  assert.equal(inFlight.state, "pending_next_turn");
  const pending = inFlight.pending_next_turn as Record<string, unknown>;
  assert.equal(pending.reason, "active_turn_in_flight");
  assert.equal(pending.target_configured_fingerprint, bench.configured_fingerprint);
  // Active turn effective state remains unadopted baseline, never falsely claiming mid-turn adoption
  assert.equal((inFlight.effective as Record<string, unknown>).adopted, false);

  // 3. Next turn dispatches without daemon restart; turnMemory lacks consent & ratchetGate runs in read_only
  const adopted = evaluateManagedOperatorEffectiveState({
    configured: bench,
    explicitly_configured: true,
    active_turn_id: "turn_next_2",
    session_identity: sessionIdentity,
    executor_identity: {...executorIdentity, permission_mode: "read_only"},
    capabilities: {
      goal_instance_valid: true,
      workspace_authorized: true,
      permission_mode: "read_only",
      session_retrieval_provider_available: false,
      session_retrieval_unavailable_reason: "workbench_session_retrieval_disabled",
      session_retrieval_authorized: true,
      turn_memory_provider_installed: true,
      turn_memory_recall_authorized: false,
      turn_memory_capture_authorized: false,
      ratchet_workflow_installed: true,
      ratchet_workspace_git_available: true,
    },
    adopt_for_turn: {
      turn_id: "turn_next_2",
      turn_instance_id: "managed-session.t2",
      adopted_at: "2026-12-18T08:00:00Z",
    },
  });
  assert.equal(adopted.state, "effective");
  assert.equal(adopted.pending_next_turn, null);
  const eff = adopted.effective as Record<string, any>;
  assert.equal(eff.adopted, true);
  assert.equal(eff.autoFold.status, "effective");
  assert.equal(eff.metaDecisionOperators.stride.status, "effective");
  assert.equal(eff.metaDecisionOperators.stagnationSelectiveReset.status, "effective");
  assert.equal(eff.metaDecisionOperators.sessionRetrievalGated.status, "capability_unavailable");
  assert.equal(
    eff.metaDecisionOperators.sessionRetrievalGated.reason,
    "workbench_session_retrieval_disabled",
  );
  assert.equal(eff.metaDecisionOperators.turnMemory.status, "permission_denied");
  assert.equal(eff.metaDecisionOperators.turnMemory.reason, "turn_memory_consent_required");
  assert.equal(eff.metaDecisionOperators.ratchetGate.status, "permission_denied");
  assert.equal(eff.metaDecisionOperators.ratchetGate.reason, "read_only_session_ratchet_denied");
  assert.equal(eff.degraded_operators.length, 3);
  assert.match(String((adopted.launch_fingerprint as Record<string, unknown>).launch_fingerprint), /^[a-f0-9]{64}$/);

  // 4. Subsequent idle readback with unchanged config stays effective; recreated Goal invalidates adopted snapshot
  const idleReadback = evaluateManagedOperatorEffectiveState({
    configured: bench,
    explicitly_configured: true,
    active_turn_id: null,
    adopted_snapshot: eff,
    session_identity: sessionIdentity,
    executor_identity: executorIdentity,
  });
  assert.equal(idleReadback.state, "effective");

  const recreatedGoalReadback = evaluateManagedOperatorEffectiveState({
    configured: bench,
    explicitly_configured: true,
    active_turn_id: null,
    adopted_snapshot: eff,
    session_identity: {...sessionIdentity, goal_instance_id: "inst-2"},
    executor_identity: executorIdentity,
  });
  assert.equal(recreatedGoalReadback.state, "pending_next_turn");
});

test("stagnationSelectiveReset preserves historical best artifact and failed facts without loop-resetting", () => {
  const recent = [
    {
      turn_id: "t1",
      todo_id: "todo_a",
      result_kind: "validated_progress",
      delivery_outcome: "outcome_progress",
      validation_passed: true,
      summary: "Delivered verified schema",
    },
    {
      turn_id: "t2",
      todo_id: "todo_b",
      result_kind: "repair_required",
      validation_passed: false,
      summary: "Type mismatch on adapter",
    },
    {
      turn_id: "t3",
      todo_id: "todo_b",
      result_kind: "validated_progress",
      delivery_outcome: "outcome_gap",
      validation_passed: true,
      summary: "Still blocked on missing mock",
    },
  ];
  const fired = evaluateStagnationSelectiveReset({
    enabled: true,
    no_progress_turn_threshold: 2,
    recent_turns: recent,
  });
  assert.equal(fired.consecutive_no_progress_turns, 2);
  assert.equal(fired.troubleshooting_active, true);
  assert.equal(fired.stagnation_detected, true);
  assert.equal(fired.should_refresh_prefix, true);
  const refresh = fired.checkpoint_context_refresh as Record<string, any>;
  assert.equal(refresh.preserved_best_artifact.turn_id, "t1");
  assert.equal(refresh.failed_facts.length, 2);

  // Immediately after refreshing at anchor t3, do not re-fire until threshold new turns run.
  const suppressed = evaluateStagnationSelectiveReset({
    enabled: true,
    no_progress_turn_threshold: 2,
    recent_turns: recent,
    last_refresh_after_turn_id: "t3",
  });
  assert.equal(suppressed.should_refresh_prefix, false);

  // Once `last_refresh_after_turn_id` ages out of the 16-turn window in a 30+ turn session,
  // selective reset remains eligible instead of permanently deadlocking.
  const agedOutWindow = Array.from({length: 14}, (_, i) => ({
    turn_id: `t_adv_${i + 10}`,
    todo_id: "todo_c",
    result_kind: "validated_progress",
    delivery_outcome: "outcome_progress",
    validation_passed: true,
    summary: "Advancing step",
  })).concat([
    {
      turn_id: "t_stag_30",
      todo_id: "todo_d",
      result_kind: "repair_required",
      delivery_outcome: "outcome_gap",
      validation_passed: false,
      summary: "New failure 1",
    },
    {
      turn_id: "t_stag_31",
      todo_id: "todo_d",
      result_kind: "iteration_failed",
      delivery_outcome: "outcome_gap",
      validation_passed: false,
      summary: "New failure 2",
    },
  ]);
  const refiredAfterEviction = evaluateStagnationSelectiveReset({
    enabled: true,
    no_progress_turn_threshold: 2,
    recent_turns: agedOutWindow,
    last_refresh_after_turn_id: "t3",
  });
  assert.equal(refiredAfterEviction.should_refresh_prefix, true);
  assert.equal(refiredAfterEviction.refresh_anchor_turn_id, "t_stag_31");
});

test("resolveTurnExecutionConfig bridges Goal and Session managed_operators with explicit off override", () => {
  const bench = resolveManagedOperatorConfig({patch: {preset: "long_horizon_bench"}});
  const fromGoal = resolveTurnExecutionConfig({
    goal_policy: {managed_operators: bench.persistable},
  });
  assert.equal(fromGoal.active, true);
  assert.equal(fromGoal.fold_mode, "high_watermark");
  assert.equal(fromGoal.research_mode_enabled, true);

  const sessionOff = resolveManagedOperatorConfig({patch: {preset: "off"}});
  const overriddenOff = resolveTurnExecutionConfig({
    goal_policy: {managed_operators: bench.persistable},
    managed_operators: sessionOff.persistable,
  });
  assert.equal(overriddenOff.active, false);
  assert.equal(overriddenOff.fold_mode, "off");
  assert.equal(overriddenOff.research_mode_enabled, false);
});

test("stride readback reflects explicit Goal execution_profile cadence precedence and fails closed on missing delivery_outcome", () => {
  const configured = resolveManagedOperatorConfig({
    session_override: {
      preset: "long_horizon_bench",
      strideParameters: {replanCadenceCount: 1},
    },
  });
  const readback = evaluateManagedOperatorEffectiveState({
    configured,
    explicitly_configured: true,
    capabilities: {
      goal_instance_valid: true,
      workspace_authorized: true,
      goal_explicit_replan_cadence: 6,
    },
    adopt_for_turn: {
      turn_id: "t_goal_prec_1",
      turn_instance_id: "managed-session.t_goal_prec_1",
      adopted_at: "2026-12-22T10:35:00Z",
    },
  });
  const stride = ((readback.effective as Record<string, unknown>).metaDecisionOperators as Record<string, Record<string, unknown>>).stride;
  assert.equal(stride.replanCadenceCount, 6);
  assert.equal(stride.reason, "goal_execution_profile_precedence");

  const missingOutcomeEval = evaluateStagnationSelectiveReset({
    enabled: true,
    no_progress_turn_threshold: 2,
    recent_turns: [
      {
        turn_id: "t_missing_outcome",
        todo_id: "todo_missing",
        result_kind: "validated_progress",
        delivery_outcome: null,
        validation_passed: true,
        summary: "Missing delivery_outcome must not be treated as preserved best artifact",
      },
      {
        turn_id: "t_fail_1",
        todo_id: "todo_missing",
        result_kind: "repair_required",
        delivery_outcome: "outcome_gap",
        validation_passed: false,
        summary: "Repair 1",
      },
      {
        turn_id: "t_fail_2",
        todo_id: "todo_missing",
        result_kind: "repair_required",
        delivery_outcome: "outcome_gap",
        validation_passed: false,
        summary: "Repair 2",
      },
    ],
  });
  assert.equal(missingOutcomeEval.should_refresh_prefix, true);
  const refresh = missingOutcomeEval.checkpoint_context_refresh as Record<string, unknown>;
  assert.equal(refresh.preserved_best_artifact, null);
});

test("evaluateStagnationSelectiveReset counts replan_required outcome_gap while preserving progressing and untyped replan semantics", () => {
  // 1. First replan_required + outcome_gap opens troubleshooting/retrieval gate without refreshing yet.
  const firstGap = evaluateStagnationSelectiveReset({
    enabled: true,
    no_progress_turn_threshold: 2,
    recent_turns: [
      {
        turn_id: "t_replan_gap_1",
        todo_id: "todo_rg",
        result_kind: "replan_required",
        delivery_outcome: "outcome_gap",
        validation_passed: true,
        summary: "Blocked on external prerequisite",
      },
    ],
  });
  assert.equal(firstGap.consecutive_no_progress_turns, 1);
  assert.equal(firstGap.troubleshooting_active, true);
  assert.equal(firstGap.should_refresh_prefix, false);

  // 2. Two consecutive replan_required + outcome_gap turns trigger selective refresh and never promote gap as best artifact.
  const twoGaps = evaluateStagnationSelectiveReset({
    enabled: true,
    no_progress_turn_threshold: 2,
    recent_turns: [
      {
        turn_id: "t_replan_gap_1",
        todo_id: "todo_rg",
        result_kind: "replan_required",
        delivery_outcome: "outcome_gap",
        validation_passed: true,
        summary: "Blocked on external prerequisite 1",
      },
      {
        turn_id: "t_replan_gap_2",
        todo_id: "todo_rg",
        result_kind: "replan_required",
        delivery_outcome: "outcome_gap",
        validation_passed: true,
        summary: "Blocked on external prerequisite 2",
      },
    ],
  });
  assert.equal(twoGaps.consecutive_no_progress_turns, 2);
  assert.equal(twoGaps.troubleshooting_active, true);
  assert.equal(twoGaps.should_refresh_prefix, true);
  const twoGapRefresh = twoGaps.checkpoint_context_refresh as Record<string, unknown>;
  assert.equal(twoGapRefresh.preserved_best_artifact, null);

  // 3. Progressing replan_required resets prior stagnation streak, keeps gate closed, and is preserved as best artifact.
  const progressingControl = evaluateStagnationSelectiveReset({
    enabled: true,
    no_progress_turn_threshold: 2,
    recent_turns: [
      {
        turn_id: "t_replan_gap_0",
        todo_id: "todo_rg",
        result_kind: "replan_required",
        delivery_outcome: "outcome_gap",
        validation_passed: true,
        summary: "Prior blocked turn",
      },
      {
        turn_id: "t_replan_prog",
        todo_id: "todo_rg",
        result_kind: "replan_required",
        delivery_outcome: "outcome_progress",
        validation_passed: true,
        summary: "Delivered verified replan progression",
      },
    ],
  });
  assert.equal(progressingControl.consecutive_no_progress_turns, 0);
  assert.equal(progressingControl.troubleshooting_active, false);
  assert.equal(progressingControl.should_refresh_prefix, false);
  assert.equal((progressingControl.preserved_best_artifact as Record<string, unknown>).turn_id, "t_replan_prog");

  // 4. Untyped replan_required (null delivery_outcome) is not blindly counted as stagnation nor promoted as best artifact.
  const untypedReplan = evaluateStagnationSelectiveReset({
    enabled: true,
    no_progress_turn_threshold: 2,
    recent_turns: [
      {
        turn_id: "t_replan_untyped",
        todo_id: "todo_rg",
        result_kind: "replan_required",
        delivery_outcome: null,
        validation_passed: true,
        summary: "Routine replan without delivery_outcome",
      },
    ],
  });
  assert.equal(untypedReplan.consecutive_no_progress_turns, 0);
  assert.equal(untypedReplan.troubleshooting_active, false);
  assert.equal(untypedReplan.preserved_best_artifact, null);
});
