import assert from "node:assert/strict";
import test from "node:test";

import {
  CHANNEL_PROJECTION_SCHEMA,
  buildGoalChannelProjection,
  collectRawMaterialKeys,
  compactChannelText,
  compactCoordinationEntry,
  evaluateGoalChannelProjectionPolicy,
} from "../../loopx/control_plane/goals/goal_channel_projection_policy.ts";

test("compactChannelText redacts private paths and matches Python truncation", () => {
  const sampleUserPath = "/" + "Users" + "/example/secret";
  assert.equal(compactChannelText(null), null);
  assert.equal(compactChannelText("   \n\t  "), null);
  assert.equal(compactChannelText(sampleUserPath), null);
  assert.equal(compactChannelText("/" + "private/var/log"), null);
  assert.equal(compactChannelText("hello   world", 11), "hello world");
  assert.equal(compactChannelText("hello world!", 11), "hello worl...");
  assert.equal(compactChannelText("hello", 0), "...");
  assert.equal(compactChannelText(false), "False");
  assert.deepEqual(
    collectRawMaterialKeys([
      {Credential_Blob: "x", nested: {safe: `path ${sampleUserPath}`}},
      [{trace_id: "t1", ok: 1}],
    ]),
    ["Credential_Blob", "nested", "safe", "trace_id"],
  );
});

test("compactCoordinationEntry excludes booleans from integer lease fields", () => {
  const sampleUserPath = "/" + "Users" + "/private";
  assert.deepEqual(
    compactCoordinationEntry({
      todo_id: "t1",
      lease_version: 2,
      lease_epoch: true,
      write_scope: ["a.py", null, sampleUserPath, "b.py"],
    }),
    {
      todo_id: "t1",
      lease_version: 2,
      write_scope: ["a.py", "b.py"],
    },
  );
});

test("buildGoalChannelProjection assembles read-only frontstage projection with warnings", () => {
  const projection = buildGoalChannelProjection({
    goal_id: "goal-ts",
    status_item: {
      status: "running",
      project_asset: {
        user_todos: {
          first_open_items: [{title: "Approve release", task_class: "user_gate", todo_id: "u1"}],
        },
        agent_todos: {
          items: [{title: "Ship slice", todo_id: "a1", priority: "P1"}],
        },
      },
    },
    quota_payload: {
      recommended_action: "Verify checks",
      interaction_contract: {
        user_channel: {action_required: true},
        agent_channel: {must_attempt: false, quiet_noop_allowed: true},
      },
    },
    review_packet: {token: "redact-me"},
    observation: {
      status: "loaded",
      source_authority: "canonical_local_authority",
      truncated: true,
      entries: [{todo_id: "t-1", owner_agent: "antigravity", lease_version: 3}],
    },
    coordination_authority: {state: "canonical_local_authority"},
    generated_at: "2026-12-10T20:00:00Z",
  });

  assert.equal(projection.schema_version, CHANNEL_PROJECTION_SCHEMA);
  assert.equal(projection.mode, "read_only");
  assert.deepEqual(projection.decision_frame, {
    user_action_required: true,
    agent_action_required: false,
    quiet_noop_allowed: true,
  });
  const warnings = projection.source_warnings as Array<Record<string, unknown>>;
  assert.deepEqual(
    warnings.map((w) => w.kind),
    ["raw_or_private_material_omitted", "coordination_truncated"],
  );
  const dispatch = evaluateGoalChannelProjectionPolicy({
    operation: "compact_todo",
    item: {title: "Check", goal_bound: false, priority: ""},
  });
  assert.deepEqual(dispatch.result, {title: "Check", status: "open", goal_bound: "False"});

  const supplementaryName = `${"a".repeat(118)}\u{20BB7}xy`;
  const truncated = compactChannelText(supplementaryName, 120);
  assert.equal(truncated, `${"a".repeat(118)}\u{20BB7}...`);
  const built = buildGoalChannelProjection({
    goal_id: "goal-unicode",
    status_item: {display_name: supplementaryName},
    generated_at: "2026-12-11T00:00:00Z",
  });
  assert.equal(built.display_name, `${"a".repeat(118)}\u{20BB7}...`);
});
