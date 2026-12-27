import assert from "node:assert/strict";
import test from "node:test";

import {compactAgentLaneStatusPayload, projectAgentLaneMembers} from "../../loopx/control_plane/status/agent_lane_projection_policy.ts";
import type {JsonObject} from "../../loopx/control_plane/runtime_decode.ts";

test("member claims and advisory roles do not confer a lease or change another Goal's mode", () => {
  const lane = {todo_id: "todo_selected", agent_id: "agent-a", selected_by: "current_agent_claimed_todo"};
  const claimed = Array.from({length: 11}, (_, i) => ({todo_id: "todo_" + i, claimed_by: "Agent A"}));
  const rows = [
    {handoff_mode: "hard_lease", lane, profile: {profile_role: "inspect", scope_summary: "docs",
      preferred_action_kinds: ["build"], vision_requirement: "required"},
      todos: {items: [...claimed, {todo_id: "todo_done", claimed_by: "agent-a", done: true}]},
      asset_todos: {items: [], first_open_items: [claimed[0], {todo_id: "todo_other", claimed_by: "agent-b"}]}},
    {handoff_mode: "soft_claim", lane: {...lane, claimed_by: "agent-b"},
      identity_profile: {profile_role: "check", scopes: [" one ", " two "]}},
    {lane: {...lane, claim_required_before_work: true}, profile: {profile_role: "<unsafe>"}},
    {handoff_mode: "legacy", lane: {...lane, agent_id: "agent-b"},
      identity_profile: {agent_id: "agent-b", profile_role: "another peer"}},
  ];
  const snapshot = structuredClone(rows);
  const batch = projectAgentLaneMembers({agent_id: "agent-a", rows}).members as JsonObject[];
  assert.deepEqual(rows, snapshot);
  assert.equal(batch.length, 4);
  const [hard, soft, missing, legacy] = batch;
  assert.equal(hard.current_claim_count, 12);
  assert.deepEqual(hard.current_claims, ["todo_selected", ...claimed.slice(0, 9).map(row => row.todo_id)]);
  assert.equal(hard.profile_role_is_advisory, true);
  assert.equal(hard.vision_requirement, "required");
  assert.equal(hard.preferred_action_kinds, undefined);
  assert.equal((hard.lease_projection as JsonObject).hard_lease_enforced_by_quota, true);
  assert.equal((soft.lease_projection as JsonObject).hard_lease_enforced_by_quota, false);
  assert.equal(soft.profile_source, "quota.agent_identity");
  assert.equal(soft.scope_summary, "one; two");
  assert.equal(missing.profile_role, undefined);
  assert.equal(legacy.profile_role, undefined);
  for (const row of [missing, legacy]) {
    const lease = row.lease_projection as JsonObject;
    assert.equal(lease.hard_lease_enforced_by_quota, null);
    assert.equal(lease.soft_claim_default, null);
  }
  for (const row of [soft, missing, legacy]) assert.deepEqual(row.current_claims, []);
});

test("compacts attention items, run history, and agent management projection for one lane", () => {
  const frontier = {
    schema_version: "goal_frontier_projection_v0",
    goal_id: "g-demo",
    agent_id: "agent-a",
    acceptance_gaps: [
      {kind: "gap", state: "open", reason_code: "missing"},
      {kind: "gap", state: "open", reason_code: "second"},
    ],
    vision_continuation_audit: {
      schema_version: "vision_continuation_audit_v0",
      required: true,
      acceptance_requirements: ["req1", "req2"],
      vision_gap_judge: {done: false, decision: "continue", extra_ignored: true},
    },
  };
  const result = compactAgentLaneStatusPayload({
    agent_id: "agent-a",
    attention_queue: {
      items: [
        {
          goal_id: "g-demo",
          goal_frontier_projection: frontier,
          active_state_next_action: "ship slice",
          control_plane: {mode: "v1"},
          project_asset: {
            next_action: "ship slice",
            active_state_next_action: "ship slice",
            control_plane: {mode: "v1"},
            goal_frontier_projection: frontier,
          },
          goal_channel_projection: {
            channel_id: "c1",
            agent_todos: [{id: 1}, {id: 2}],
            user_todos: [],
            recent_events: [{id: 1}],
            active_leases: [],
            source_warnings: ["w1"],
          },
        },
      ],
    },
    run_history: {
      available: true,
      run_count: 10,
      goal_count: 1,
      recent_runs: [
        {goal_id: "g-demo", agent_id: "agent-a", recommended_action: "a".repeat(260)},
        {goal_id: "g-demo", agent_id: "agent-b", recommended_action: "other"},
      ],
      goals: [
        {
          id: "g-demo",
          semantic_history: {
            schema_version: "goal_semantic_history_v0",
            agents: [{agent_id: "agent-a", slot: 1}, {agent_id: "agent-b", slot: 2}],
          },
        },
      ],
    },
    agent_management_projection: {
      schema_version: "agent_management_projection_v0",
      agents: [{agent_id: "agent-a"}, {agent_id: "agent-b"}],
    },
  });

  assert.equal(result.applied, true);
  const updates = result.updates as Record<string, any>;
  const item = updates.attention_queue_items[0];
  assert.equal("goal_frontier_projection" in item, false);
  assert.equal("control_plane" in item, false);
  assert.equal("active_state_next_action" in item, false);
  assert.equal(item.project_asset.goal_frontier_projection.acceptance_gap_count, 2);
  assert.equal(item.project_asset.goal_frontier_projection.acceptance_gaps.length, 1);
  assert.equal(
    item.project_asset.goal_frontier_projection.vision_continuation_audit.acceptance_requirements_count,
    2,
  );
  assert.equal(item.goal_channel_projection.payload_compaction.omitted_agent_todo_count, 2);
  assert.equal(item.goal_channel_projection.payload_compaction.omitted_source_warning_count, 1);
  assert.equal(updates.run_history.latest_agent_run.recommended_action.length, 240);
  assert.equal(updates.run_history.goals[0].semantic_history.agents.length, 1);
  assert.equal(updates.agent_management_projection.agents.length, 1);
  assert.equal(updates.agent_lane_status_payload_compaction.removed_project_asset_duplicate_count, 3);
});

test("returns applied=false when agent_id is blank", () => {
  assert.deepEqual(compactAgentLaneStatusPayload({agent_id: "   "}), {applied: false});
});

test("counts and truncates recommended_action by Unicode code points without splitting surrogates", () => {
  const belowLimitWithEmoji = `${"😀".repeat(120)}abcd`; // 124 code points, 244 UTF-16 code units
  const boundaryTruncated = `${"a".repeat(236)}😀${"b".repeat(10)}`; // 😀 at code point 237 (index 236)

  const keepRes = compactAgentLaneStatusPayload({
    agent_id: "agent-u",
    run_history: {
      recent_runs: [{goal_id: "g-u", agent_id: "agent-u", recommended_action: belowLimitWithEmoji}],
    },
  });
  assert.equal(keepRes.applied, true);
  assert.equal(
    (keepRes.updates as Record<string, any>).run_history.latest_agent_run.recommended_action,
    belowLimitWithEmoji,
  );

  const truncRes = compactAgentLaneStatusPayload({
    agent_id: "agent-u",
    run_history: {
      recent_runs: [{goal_id: "g-u", agent_id: "agent-u", recommended_action: boundaryTruncated}],
    },
  });
  const compactedAction = (truncRes.updates as Record<string, any>).run_history.latest_agent_run
    .recommended_action as string;
  assert.equal(compactedAction, `${"a".repeat(236)}😀...`);
  assert.equal(Buffer.from(compactedAction, "utf8").toString("utf8"), compactedAction);
});
