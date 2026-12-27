import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  GOAL_ROUTE_HINT_POLICY_REQUEST_SCHEMA,
  GOAL_ROUTE_HINT_POLICY_RESULT_SCHEMA,
  GOAL_ROUTE_HINT_SCHEMA_VERSION,
  buildGoalRouteHint,
  projectGoalRouteHint,
} from "../../loopx/control_plane/work_items/goal_route_hint_policy.ts";

test("buildGoalRouteHint returns null for missing or invalid agent_identity", () => {
  assert.equal(buildGoalRouteHint({ agent_identity: null }), null);
  assert.equal(buildGoalRouteHint({ agent_identity: { agent_id: "" } }), null);
  assert.equal(buildGoalRouteHint({ agent_identity: { agent_id: "bad agent!!!" } }), null);
});

test("buildGoalRouteHint enforces all five route decision branches and candidate compaction", () => {
  // 1. Current agent action with claim_required_before_work -> claim_then_run_current_agent
  const claimThenRun = buildGoalRouteHint({
    agent_identity: { agent_id: "Agent Alpha" },
    agent_todo_summary: {
      current_agent_claimed_advancement_count: 1,
      claimed_advancement_open_count: 3,
      claimed_advancement_open_items: [
        { todo_id: "todo_peer1", text: "Peer task 1", claimed_by: "agent-beta", status: "open", task_class: "advancement_task", priority: "P1" },
        { todo_id: "todo_peer1", text: "Duplicate peer task 1", claimed_by: "agent-beta", status: "open", task_class: "advancement_task" },
        { todo_id: "todo_done", text: "Done task", claimed_by: "agent-beta", done: true, task_class: "advancement_task" },
        { todo_id: "todo_mon", text: "Monitor task", claimed_by: "agent-beta", status: "open", task_class: "continuous_monitor" },
      ],
      executable_backlog_items: [
        { text: "Unclaimed without id", status: "open", task_class: "advancement_task", action_kind: "implement" },
      ],
    },
    agent_lane_next_action: {
      todo_id: "todo_cur1",
      selected_by: "priority",
      claim_required_before_work: true,
    },
    agent_lane_frontier_hint: {
      decision: "run",
      source: "quota",
      reason_code: "ok",
      target_todo_id: "todo_cur1",
      quiet_noop_allowed: false,
      ignored_extra: "drop-me",
    },
    active_state_next_action: "Work on goal A",
    selected_recommended_action: "Work on todo_cur1",
    latest_run_recommended_action: "Previous run action",
    selected_action_aligned: false,
  });
  assert.ok(claimThenRun);
  assert.equal(claimThenRun.schema_version, GOAL_ROUTE_HINT_SCHEMA_VERSION);
  assert.equal(claimThenRun.agent_id, "agent-alpha");
  assert.equal(claimThenRun.route_decision, "claim_then_run_current_agent");
  assert.deepEqual(claimThenRun.counts, {
    current_agent_claimed_advancement_count: 1,
    unclaimed_advancement_count: 1,
    other_agent_claimed_advancement_count: 2,
    blocking_handoff_gate_count: 0,
  });
  assert.equal(claimThenRun.selected_action_differs_from_durable, true);
  assert.equal(claimThenRun.has_durable_next_action, true);
  assert.equal(claimThenRun.has_latest_run_recommended_action, true);
  assert.deepEqual(claimThenRun.other_agent_next_actions, [
    { todo_id: "todo_peer1", claimed_by: "agent-beta", priority: "P1" },
  ]);
  assert.deepEqual(claimThenRun.unclaimed_next_actions, [
    { action_kind: "implement", text: "Unclaimed without id" },
  ]);
  assert.deepEqual(claimThenRun.frontier_hint, {
    decision: "run",
    source: "quota",
    reason_code: "ok",
    target_todo_id: "todo_cur1",
    quiet_noop_allowed: false,
  });

  // 2. Current agent action without claim_required -> run_current_agent_lane
  const runCurrent = buildGoalRouteHint({
    agent_identity: { agent_id: "agent-alpha" },
    agent_lane_next_action: { text: "Direct lane step" },
    active_state_next_action: "Same action",
    selected_recommended_action: "Same action",
    selected_action_aligned: true,
  });
  assert.ok(runCurrent);
  assert.equal(runCurrent.route_decision, "run_current_agent_lane");
  assert.deepEqual(runCurrent.current_agent_next_action, { text: "Direct lane step" });
  assert.equal(runCurrent.selected_action_differs_from_durable, false);

  // 3. agent_scope_frontier fallback (supports legacy effective_action)
  const scoped = buildGoalRouteHint({
    agent_identity: { agent_id: "agent-alpha" },
    agent_scope_frontier: { effective_action: "wait_on_peer_gate", reason: "peer holds gate" },
  });
  assert.ok(scoped);
  assert.equal(scoped.route_decision, "wait_on_peer_gate");
  assert.equal(scoped.reason, "peer holds gate");

  // 4. blocking handoff gates or claimed_by_others_items -> wait_or_reassign_other_agent_lane
  const gated = buildGoalRouteHint({
    agent_identity: { agent_id: "agent-alpha" },
    agent_todo_summary: {
      handoff_gates: [
        {
          todo_id: "todo_gate1",
          claimed_by: "agent-beta",
          unblocks_todo_id: "todo_next1",
          excluded_agents: ["agent-alpha"],
          gate_state: "blocking",
        },
        {
          todo_id: "todo_gate2",
          claimed_by: "agent-beta",
          excluded_agents: ["agent-gamma"],
          gate_state: "blocking",
        },
        {
          todo_id: "todo_gate3",
          claimed_by: "agent-beta",
          excluded_agents: ["agent-alpha"],
          gate_state: "satisfied",
        },
      ],
      claimed_by_others_items: [
        { todo_id: "todo_other1", text: "Other item", claimed_by: "agent-beta", status: "open", task_class: "advancement_task" },
      ],
    },
  });
  assert.ok(gated);
  assert.equal(gated.route_decision, "wait_or_reassign_other_agent_lane");
  assert.equal((gated.blocking_handoff_gates as unknown[]).length, 1);
  assert.equal((gated.counts as Record<string, unknown>).blocking_handoff_gate_count, 1);
  assert.equal((gated.counts as Record<string, unknown>).other_agent_claimed_advancement_count, 1);

  // 5. unclaimed actions only -> claim_unowned_in_scope
  const unclaimed = buildGoalRouteHint({
    agent_identity: { agent_id: "agent-alpha" },
    agent_todo_summary: {
      unclaimed_priority_open_items: [
        { todo_id: "todo_u1", text: "Open 1", status: "open", task_class: "advancement_task" },
        { todo_id: "todo_u2", text: "Open 2", status: "open", task_class: "advancement_task" },
        { todo_id: "todo_u3", text: "Open 3", status: "open", task_class: "advancement_task" },
        { todo_id: "todo_u4", text: "Open 4", status: "open", task_class: "advancement_task" },
      ],
    },
  });
  assert.ok(unclaimed);
  assert.equal(unclaimed.route_decision, "claim_unowned_in_scope");
  assert.equal((unclaimed.unclaimed_next_actions as unknown[]).length, 3);
  assert.equal((unclaimed.counts as Record<string, unknown>).unclaimed_advancement_count, 4);

  // 6. Default durable_goal_route
  const durable = buildGoalRouteHint({ agent_identity: { agent_id: "agent-alpha" } });
  assert.ok(durable);
  assert.equal(durable.route_decision, "durable_goal_route");
  assert.equal("current_agent_next_action" in durable, false);
});

test("projectGoalRouteHint is registered in effect runtime and fails closed on schema/type mismatch", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "test-fingerprint",
    requestShutdown: () => undefined,
  });
  assert.ok(handlers.has("work_item.goal_route_hint.project"));

  const response = (await dispatchEffectRuntimeMethod(handlers, "work_item.goal_route_hint.project", {
    schema_version: GOAL_ROUTE_HINT_POLICY_REQUEST_SCHEMA,
    agent_identity: { agent_id: "agent-alpha" },
  })) as Record<string, unknown>;
  assert.equal(response.schema_version, GOAL_ROUTE_HINT_POLICY_RESULT_SCHEMA);
  assert.equal((response.goal_route_hint as Record<string, unknown>).route_decision, "durable_goal_route");

  assert.throws(
    () => projectGoalRouteHint({ schema_version: "bad_schema" }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      projectGoalRouteHint({
        schema_version: GOAL_ROUTE_HINT_POLICY_REQUEST_SCHEMA,
        selected_action_aligned: "yes",
      }),
    EffectRuntimeRequestError,
  );
});
