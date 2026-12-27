import assert from "node:assert/strict";
import test from "node:test";

import {
  buildAutonomousReplanRecommendation,
  buildGoalFrontierProjection,
  buildVisionContinuationAudit,
  compactReplanObligation,
} from "../../loopx/control_plane/goals/goal_frontier/frontier_read_model.ts";

test("compacts replan obligation and projects autonomous replan recommendation", () => {
  const obligation = {
    schema_version: "autonomous_replan_obligation_v0",
    obligation_id: "replan-1",
    stall_threshold: 2,
    trigger_count: 1,
    triggers: [{kind: "periodic_review_due"}],
    stop_condition: "stop on gate",
    frontier_identity: "fid-1",
    replan_novelty_policy: {extra: "trimmed"},
    replan_ack_feedback: {status: "pending"},
    recommended_action: "review now",
  };
  const compact = compactReplanObligation(obligation);
  assert.deepEqual(compact.replan_novelty_policy, {
    evidence_source: "compact_run_history",
    delivery: "host_projected",
    writeback: "typed_semantic_delta",
  });
  assert.equal(compact.recommended_action, "review now");

  const rec = buildAutonomousReplanRecommendation(obligation);
  assert.equal(rec.notify, "NOTIFY");
  assert.equal(rec.recommended_mode, "autonomous_replan_required");
});

test("builds vision continuation audit and full goal frontier projection", () => {
  const gap = {
    kind: "vision_gap",
    acceptance_summary: "Prove end-to-end invariant",
    replan_trigger_summary: "Missing verification artifact",
    reason_code: "missing_evidence",
    component_checks: ["c1"],
    resolution_hint: "run check",
  };
  const audit = buildVisionContinuationAudit({
    goalId: "g-demo",
    agentId: "agent-a",
    acceptanceGaps: [gap],
  });
  assert.ok(audit);
  assert.equal(audit.trigger_count, 1);
  assert.deepEqual(audit.acceptance_requirements, ["Prove end-to-end invariant"]);
  assert.equal((audit.outcome_checkpoint_diagnostics as unknown[]).length, 1);

  const projection = buildGoalFrontierProjection({
    goal_id: "g-demo",
    agent_id: "agent-a",
    user_counts: {open: 1},
    agent_counts: {open: 1, advancement: 0, monitor: 1, monitor_due: 0, watch_only_monitor_due: 0},
    current_agent_claimed_advancement_count: 0,
    unclaimed_advancement_count: 0,
    other_agent_claimed_advancement_count: 1,
    monitor_lane: true,
    replan_obligation: {required: true, trigger_count: 1, triggers: [{kind: "periodic_review_due"}]},
    acceptance_gaps: [gap],
    vision_wait_state: {reason_code: "current_agent_blocker"},
    fallback_gaps: [{kind: "fb1"}, {kind: "fb2"}],
    todo_backlog_hygiene: {replan_triage_hint: {triage_recommended: true, count: 5}},
  });
  assert.deepEqual(projection.autonomy_blockers, [
    "monitor_only_lane",
    "other_agent_claimed_advancement",
    "autonomous_replan_obligation",
    "current_agent_blocker",
  ]);
  assert.equal((projection.fallback_gaps as unknown[]).length, 1);
  assert.deepEqual(projection.backlog_hygiene_triage, {triage_recommended: true, count: 5});
  assert.equal(
    (projection.autonomous_replan_decision as Record<string, unknown>).decision,
    "autonomous_replan_required",
  );
  const reqSummary = `${"a".repeat(179)}\u{1F600}tail`;
  const triggerSummary = `${"b".repeat(219)}\u{1F600}tail`;
  const unicodeAudit = buildVisionContinuationAudit({
    goalId: "g-unicode",
    agentId: "agent-a",
    acceptanceGaps: [
      {
        kind: "vision_gap",
        acceptance_summary: reqSummary,
        replan_trigger_summary: triggerSummary,
        reason_code: "missing_evidence",
      },
    ],
  });
  assert.ok(unicodeAudit);
  assert.deepEqual(unicodeAudit.acceptance_requirements, [`${"a".repeat(179)}\u{1F600}`]);
  const judge = unicodeAudit.vision_gap_judge as Record<string, unknown>;
  assert.equal(judge.reason, `${"b".repeat(219)}\u{1F600}`);
});


test("monitor scope excludes another agent only for a scoped read", () => {
  const facts = {
    agent_counts: {monitor: 1, advancement: 0}, monitor_lane: true,
    other_agent_claimed_advancement_count: 1, replan_obligation: {required: "false"},
  };
  const scoped = buildGoalFrontierProjection({...facts, agent_id: "worker"});
  assert.equal(scoped.replan_required, false);
  assert.equal((scoped.monitor_only_lanes as Record<string, unknown>).present, true);
  const global = buildGoalFrontierProjection(facts);
  assert.equal((global.monitor_only_lanes as Record<string, unknown>).present, false);
});
