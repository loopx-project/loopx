import assert from "node:assert/strict";
import test from "node:test";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  FRONTIER_EXHAUSTED_MONITOR_TRIGGER,
  TODO_SUCCESSION_GAP_TRIGGER,
  buildGoalFrontierRuleObligationSpec,
  selectGoalFrontierReplanRule,
} from "../../loopx/control_plane/goals/goal_frontier/replan_rules_policy.ts";

test("selectGoalFrontierReplanRule enforces policy precedence and terminal fallback", () => {
  assert.equal(
    selectGoalFrontierReplanRule({ existing_replan_required: true, blocking_handoff_gate_count: 2 }).rule,
    "existing_obligation",
  );
  assert.equal(
    selectGoalFrontierReplanRule({ ready_deferred_successor_count: 1, successor_vision_required: false }).rule,
    "ready_deferred_successor",
  );
  const succession = selectGoalFrontierReplanRule({
    succession_gap_count: 1,
    agent_advancement_count: 0,
    total_frontier_advancement: 0,
  });
  assert.equal(succession.rule, "todo_succession_gap");
  assert.equal(succession.derives_obligation, true);

  const visionGap = selectGoalFrontierReplanRule({
    acceptance_gap_count: 1,
    selectable_frontier_advancement: 0,
  });
  assert.equal(visionGap.rule, "vision_acceptance_gap");
  assert.equal(visionGap.derives_obligation, true);

  const terminal = selectGoalFrontierReplanRule({
    monitor_only_lane: true,
    monitor_count: 1,
    monitor_due_count: 0,
    future_monitor_schedule_present: false,
  });
  assert.equal(terminal.rule, "monitor_frontier_exhausted");
  assert.equal(terminal.derives_obligation, true);
});

test("buildGoalFrontierRuleObligationSpec builds typed specs for deriving rules and rejects invalid ones", () => {
  const succession = buildGoalFrontierRuleObligationSpec({
    rule: "todo_succession_gap",
    agent_id: "worker",
    succession_gap_items: [{ todo_id: "todo_1", text: "done work", claimed_by: "worker" }],
  });
  const sSpec = succession.spec as Record<string, unknown>;
  assert.equal((sSpec.triggers as Record<string, unknown>[])[0].kind, TODO_SUCCESSION_GAP_TRIGGER);
  assert.equal((sSpec.extra_fields as Record<string, unknown>).resolution_mode, "todo_lifecycle_settlement");

  const visionHeld = buildGoalFrontierRuleObligationSpec({
    rule: "vision_acceptance_gap",
    agent_id: "worker",
    compact_acceptance_gaps: [
      { kind: "goal_acceptance_stale", agent_id: "worker", resolution_hint: "refresh acceptance" },
      { kind: "goal_acceptance_stale", agent_id: "worker", resolution_hint: "refresh 2" },
      { kind: "goal_acceptance_stale", agent_id: "worker", resolution_hint: "refresh 3" },
      { kind: "goal_acceptance_stale", agent_id: "worker", resolution_hint: "refresh 4" },
    ],
    vision_rearmed_after_obligation_id: "replan-0123456789abcdef",
  });
  const vSpec = visionHeld.spec as Record<string, unknown>;
  assert.deepEqual(vSpec.todo_actions, []);
  assert.deepEqual((vSpec.extra_fields as Record<string, unknown>).omitted_trigger_kind_counts, {
    goal_acceptance_stale: 1,
  });

  const exhausted = buildGoalFrontierRuleObligationSpec({
    rule: "monitor_frontier_exhausted",
    agent_id: "worker",
    agent_counts: { open: 1, monitor: 1 },
    future_schedule_present: false,
  });
  assert.equal(
    ((exhausted.spec as Record<string, unknown>).triggers as Record<string, unknown>[])[0].kind,
    FRONTIER_EXHAUSTED_MONITOR_TRIGGER,
  );

  assert.throws(
    () => buildGoalFrontierRuleObligationSpec({ rule: "not_monitor_only" }),
    EffectRuntimeRequestError,
  );

  const monitorStreak = buildGoalFrontierRuleObligationSpec({
    rule: "monitor_no_change_streak",
    agent_id: "worker",
    monitor_no_change_trigger: {
      kind: "monitor_no_change_streak",
      todo_id: "mon_1",
      threshold: 5,
      no_change_streak: 5,
    },
  });
  const mSpec = monitorStreak.spec as Record<string, unknown>;
  assert.equal(mSpec.stall_threshold, 5);
  assert.equal((mSpec.triggers as Record<string, unknown>[])[0].threshold, 5);
});
