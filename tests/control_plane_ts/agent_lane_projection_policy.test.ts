import assert from "node:assert/strict";
import test from "node:test";

import {compactAgentLaneStatusPayload} from "../../loopx/control_plane/status/agent_lane_projection_policy.ts";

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
