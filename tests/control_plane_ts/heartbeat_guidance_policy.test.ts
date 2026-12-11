import assert from "node:assert/strict";
import test from "node:test";
import {
  buildActionSelectionRecoveryRecommendationPolicy,
  buildHeartbeatRecommendationPolicy,
  refineHeartbeatRecommendationPolicy,
} from "../../loopx/control_plane/quota/heartbeat_guidance_policy.ts";

function baseFacts(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    goal_id: "goal-wave1",
    state: "eligible",
    should_run: true,
    status: "active",
    adapter_kind: "harness_self_improvement",
    agent_command: null,
    lifecycle_phase: null,
    lifecycle_flags: null,
    quota: {},
    replan_recommendation: null,
    waiting_notify_reason: "",
    has_user_todos: false,
    has_agent_todos: false,
    lane_state: {lane: "advancement", must_attempt_work: true},
    lane_guidance_labels: {
      recommended_mode: "follow_work_lane_contract",
      spend_policy:
        "follow work_lane_contract.obligation; spend only after validated " +
        "advancement, concrete blocker writeback, or a material monitor transition",
      monitor_reason:
        "work_lane_contract is the machine contract for monitor-vs-advancement routing",
    },
    stall_self_repair: null,
    self_repair_enabled: false,
    handoff_readiness: {},
    post_handoff_latest_run: {},
    post_handoff_primary_outcome: false,
    latest_run_progress_scope_raw: "",
    latest_run_progress_scope_compact: "",
    ...overrides,
  };
}

test("heartbeat recommendation policy enforces ordered precedence across all 12 rules", () => {
  const scopeRepair = buildHeartbeatRecommendationPolicy(baseFacts({
    state: "operator_gate",
    stall_self_repair: {
      allowed: true,
      trigger: "user_gate_scope_projection_drift",
      recommended_mode: "repair_user_gate_scope",
      repair_focus: "restore exact lane",
    },
  }));
  assert.equal(scopeRepair.recommended_mode, "repair_user_gate_scope");
  assert.equal(scopeRepair.repair_focus, "restore exact lane");

  const operatorGate = buildHeartbeatRecommendationPolicy(baseFacts({
    state: "operator_gate",
    stall_self_repair: {allowed: true, trigger: "small_scale_streak"},
    replan_recommendation: {recommended_mode: "autonomous_replan_required", notify: "NOTIFY"},
  }));
  assert.equal(operatorGate.recommended_mode, "ask_operator_gate");
  assert.equal(operatorGate.notify, "NOTIFY");

  const replan = buildHeartbeatRecommendationPolicy(baseFacts({
    state: "waiting",
    has_user_todos: true,
    replan_recommendation: {recommended_mode: "autonomous_replan_required", notify: "NOTIFY"},
  }));
  assert.equal(replan.recommended_mode, "autonomous_replan_required");

  const waitingUser = buildHeartbeatRecommendationPolicy(baseFacts({
    state: "waiting",
    should_run: false,
    has_user_todos: true,
    waiting_notify_reason: "user gate open",
  }));
  assert.equal(waitingUser.recommended_mode, "blocker_push_notify");
  assert.equal(waitingUser.repeat_notification_required, true);
  assert.equal(waitingUser.reason, "user gate open");

  const floorProjected = buildHeartbeatRecommendationPolicy(baseFacts({
    state: "focus_wait",
    should_run: false,
    quota: {handoff_outcome_floor_block: true, outcome_floor_blocker_projected: true},
  }));
  assert.equal(floorProjected.recommended_mode, "outcome_floor_blocker_projected_noop");
  assert.equal(floorProjected.notify, "DONT_NOTIFY");

  const floorRecovery = buildHeartbeatRecommendationPolicy(baseFacts({
    state: "focus_wait",
    should_run: false,
    quota: {handoff_outcome_floor_block: true, safe_bypass_allowed: true, reason: "need evidence"},
  }));
  assert.equal(floorRecovery.recommended_mode, "outcome_floor_recovery");

  const skip = buildHeartbeatRecommendationPolicy(baseFacts({state: "throttled", should_run: false}));
  assert.equal(skip.recommended_mode, "quota_skip");
  assert.match(String(skip.reason), /throttled/);

  const cmd = buildHeartbeatRecommendationPolicy(baseFacts({
    agent_command: "loopx run",
    lane_state: {lane: "continuous_monitor", must_attempt_work: false},
  }));
  assert.equal(cmd.recommended_mode, "run_agent_command");
  assert.equal(cmd.command, "loopx run");

  const quietMonitorNonRunnable = buildHeartbeatRecommendationPolicy(baseFacts({
    lane_state: {
      lane: "continuous_monitor",
      must_attempt_work: false,
      non_runnable_non_monitor_count: 3,
    },
  }));
  assert.equal(quietMonitorNonRunnable.recommended_mode, "monitor_quiet_until_material_transition");
  assert.match(String(quietMonitorNonRunnable.reason), /3 non-monitor todo/);

  const dueMonitor = buildHeartbeatRecommendationPolicy(baseFacts({
    lane_state: {lane: "continuous_monitor", must_attempt_work: true},
    post_handoff_latest_run: {classification: "ok", extra: "ignored"},
    latest_run_progress_scope_raw: "dependency_observation",
  }));
  assert.equal(dueMonitor.recommended_mode, "follow_work_lane_contract");
  assert.deepEqual(dueMonitor.latest_run, {
    classification: "ok",
    progress_scope: "dependency_observation",
  });

  const firstMap = buildHeartbeatRecommendationPolicy(baseFacts({
    status: "connected_without_run",
    adapter_kind: "docs_read_only_map_v0",
  }));
  assert.equal(firstMap.recommended_mode, "run_first_read_only_map");
  assert.equal(firstMap.command, "loopx read-only-map --goal-id goal-wave1");

  const mappedNoop = buildHeartbeatRecommendationPolicy(baseFacts({
    lifecycle_flags: ["MAPPED"],
  }));
  assert.equal(mappedNoop.recommended_mode, "mapped_noop_if_unchanged");
  assert.equal(mappedNoop.stop_if_unchanged, true);

  const postHandoffBacklog = buildHeartbeatRecommendationPolicy(baseFacts({
    self_repair_enabled: true,
    has_agent_todos: true,
    handoff_readiness: {post_handoff_run_seen: true, handoff_status: "post_handoff_run_seen"},
    post_handoff_latest_run: {classification: "merged"},
    post_handoff_primary_outcome: true,
    latest_run_progress_scope_compact: "primary_goal",
  }));
  assert.equal(postHandoffBacklog.recommended_mode, "post_handoff_observe_then_backlog_step");
  assert.equal("stop_if_unchanged" in postHandoffBacklog, false);

  const fallback = buildHeartbeatRecommendationPolicy(baseFacts({has_agent_todos: true}));
  assert.equal(fallback.recommended_mode, "steering_audit_then_one_step");
});

test("refinement and action selection recovery enforce guard precedence and strict input validation", () => {
  const base = {
    source: "quota.should-run",
    recommended_mode: "steering_audit_then_one_step",
    notify: "DONT_NOTIFY",
    reason: "base",
    spend_policy: "base spend",
  };
  const refined = refineHeartbeatRecommendationPolicy({
    recommendation: base,
    should_run: true,
    capability_gate: {action: "ask_owner", reason: "cap reason"},
    capability_monitor_fallback: null,
    workspace_guard: {reason: "ws reason"},
    automation_prompt_upgrade: {reason: "upgrade reason"},
    automation_prompt_upgrade_required: true,
    blocked_priority_fallback: {notify_user: true, reason: "fallback notice"},
  });
  assert.equal(refined.recommended_mode, "automation_prompt_upgrade");
  assert.equal(refined.notify, "NOTIFY");
  assert.equal(refined.reason, "fallback notice");
  assert.deepEqual(refined.blocked_priority_fallback, {notify_user: true, reason: "fallback notice"});

  const recovery = buildActionSelectionRecoveryRecommendationPolicy({reason: "none eligible"});
  assert.equal(recovery.source, "action_selection_recovery");
  assert.equal(recovery.recommended_mode, "quota_skip");
  assert.equal(recovery.agent_must_attempt, false);

  assert.throws(
    () => buildHeartbeatRecommendationPolicy(baseFacts({should_run: "yes"})),
    /should_run must be a boolean/,
  );
  assert.throws(
    () => buildActionSelectionRecoveryRecommendationPolicy({reason: 123}),
    /reason must be a string/,
  );
});
