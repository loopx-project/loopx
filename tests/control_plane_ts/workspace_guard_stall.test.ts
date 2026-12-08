import assert from "node:assert/strict";
import {mkdir, mkdtemp, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {
  DEFAULT_WORKSPACE_GUARD_BOUNCE_THRESHOLD,
  detectWorkspaceGuardStallFromEvents,
  evaluateWorkspaceGuardStall,
  WORKSPACE_GUARD_STALL_SCHEMA_VERSION,
} from "../../loopx/control_plane/quota/workspace_guard_stall.ts";

function bounceEvent(
  runId: string,
  overrides: JsonObject = {},
): JsonObject {
  return {
    schema_version: "loopx_rollout_event_v0",
    event_kind: "quota_should_run",
    goal_id: "goal-alpha",
    agent_id: "agent-a",
    run_id: runId,
    status: "agent_workspace_repair",
    recorded_at: "2026-12-07T07:00:00Z",
    details: {
      selected_todo_id: "todo_impl",
      stall_observation: "not_applicable",
    },
    ...overrides,
  };
}

test("first bounce stays non-stalled while consecutive bounces trip workspace_guard_stall", () => {
  const zero = detectWorkspaceGuardStallFromEvents({
    goalId: "goal-alpha",
    agentId: "agent-a",
    todoId: "todo_impl",
    currentTurnInstanceId: "turn-1",
    goalRef: null,
    threshold: DEFAULT_WORKSPACE_GUARD_BOUNCE_THRESHOLD,
    events: [],
  });
  assert.equal(zero.schema_version, WORKSPACE_GUARD_STALL_SCHEMA_VERSION);
  assert.equal(zero.detected, false);
  assert.equal(zero.consecutive_bounces, 0);
  assert.equal(zero.stall_observation, "not_applicable");

  const one = detectWorkspaceGuardStallFromEvents({
    goalId: "goal-alpha",
    agentId: "agent-a",
    todoId: "todo_impl",
    currentTurnInstanceId: "turn-2",
    goalRef: null,
    threshold: DEFAULT_WORKSPACE_GUARD_BOUNCE_THRESHOLD,
    events: [bounceEvent("turn-1")],
  });
  assert.equal(one.detected, false);
  assert.equal(one.consecutive_bounces, 1);
  assert.equal(one.stall_observation, "workspace_guard_bounce_observed");

  // Same-turn replays do not inflate the bounce count.
  const sameTurnReplay = detectWorkspaceGuardStallFromEvents({
    goalId: "goal-alpha",
    agentId: "agent-a",
    todoId: "todo_impl",
    currentTurnInstanceId: "turn-2",
    goalRef: null,
    threshold: DEFAULT_WORKSPACE_GUARD_BOUNCE_THRESHOLD,
    events: [bounceEvent("turn-1"), bounceEvent("turn-1"), bounceEvent("turn-2")],
  });
  assert.equal(sameTurnReplay.detected, false);
  assert.equal(sameTurnReplay.consecutive_bounces, 1);

  const two = detectWorkspaceGuardStallFromEvents({
    goalId: "goal-alpha",
    agentId: "agent-a",
    todoId: "todo_impl",
    currentTurnInstanceId: "turn-3",
    goalRef: null,
    threshold: DEFAULT_WORKSPACE_GUARD_BOUNCE_THRESHOLD,
    events: [
      bounceEvent("turn-1", {recorded_at: "2026-12-07T07:00:00Z"}),
      bounceEvent("turn-2", {recorded_at: "2026-12-07T07:05:00Z"}),
    ],
  });
  assert.equal(two.detected, true);
  assert.equal(two.consecutive_bounces, 2);
  assert.equal(two.stall_observation, "workspace_guard_stall_escalated");
  assert.deepEqual(two.bounce_turn_ids, ["turn-2", "turn-1"]);
  assert.match(String(two.reason), /2 consecutive turns/);
});

test("progress events, peer lanes, and different todos break or isolate the bounce streak", () => {
  for (const progressKind of ["quota_spend", "refresh_state", "todo_update", "todo_complete"]) {
    const reset = detectWorkspaceGuardStallFromEvents({
      goalId: "goal-alpha",
      agentId: "agent-a",
      todoId: "todo_impl",
      currentTurnInstanceId: "turn-4",
      goalRef: null,
      threshold: 2,
      events: [
        bounceEvent("turn-1"),
        bounceEvent("turn-2"),
        {
          schema_version: "loopx_rollout_event_v0",
          event_kind: progressKind,
          goal_id: "goal-alpha",
          agent_id: "agent-a",
          run_id: "turn-2",
        },
        bounceEvent("turn-3"),
      ],
    });
    assert.equal(reset.detected, false, progressKind);
    assert.equal(reset.consecutive_bounces, 1, progressKind);
  }

  // Other agents and different todos do not trip agent-a's breaker.
  const isolated = detectWorkspaceGuardStallFromEvents({
    goalId: "goal-alpha",
    agentId: "agent-a",
    todoId: "todo_impl",
    currentTurnInstanceId: "turn-4",
    goalRef: null,
    threshold: 2,
    events: [
      bounceEvent("turn-1", {details: {selected_todo_id: "todo_other"}}),
      bounceEvent("turn-2", {agent_id: "agent-b"}),
      bounceEvent("turn-3", {details: {selected_todo_id: "todo_impl"}}),
    ],
  });
  assert.equal(isolated.detected, false);
  assert.equal(isolated.consecutive_bounces, 1);
});

test("evaluateWorkspaceGuardStall reads committed rollout log lines from runtime_root", async () => {
  const root = await mkdtemp(join(tmpdir(), "workspace-guard-stall-"));
  try {
    const goalDir = join(root, "goals", "goal-alpha");
    await mkdir(goalDir, {recursive: true});
    const logPath = join(goalDir, "rollout-event-log.jsonl");
    await writeFile(
      logPath,
      [bounceEvent("turn-1"), bounceEvent("turn-2")]
        .map((row) => JSON.stringify(row))
        .join("\n") + "\n",
      "utf8",
    );
    const result = await evaluateWorkspaceGuardStall({
      runtime_root: root,
      goal_id: "goal-alpha",
      agent_id: "agent-a",
      todo_id: "todo_impl",
      current_turn_instance_id: "turn-3",
    });
    assert.equal(result.detected, true);
    assert.equal(result.consecutive_bounces, 2);
    assert.equal(result.stall_observation, "workspace_guard_stall_escalated");
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});
