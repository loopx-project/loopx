import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  evaluateGoalLifecycleBoardPolicy,
  GAP_PROJECTION_NOT_DERIVED,
  GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION,
  GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION,
  GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
  GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA,
  GOAL_LIFECYCLE_BOARD_POLICY_RESULT_SCHEMA,
  projectGlobalGoalLifecycleBoard,
} from "../../loopx/control_plane/goals/lifecycle_board_policy.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

function goalEntry(
  goalId: string | null,
  overrides: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    goal_id: goalId,
    raw_goal_id: goalId,
    goal_status: "active",
    activation_state: "active",
    registered_agents: [],
    projection: {
      schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
      lifecycle_phase: "qualifying",
      milestones: [{ id: "outcome_progress", reached: true }],
      guards: [],
      next_transitions: [],
    },
    ...overrides,
  };
}

test("lifecycle board ranks phases in operator order, deduplicates guards and milestones, and computes rollups", () => {
  const board = projectGlobalGoalLifecycleBoard({
    limit: 50,
    phases: [],
    agent_scope_requested: false,
    requested_agents: [],
    member_goal_ids: null,
    goals: [
      goalEntry("goal-closed", {
        projection: {
          schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
          lifecycle_phase: "closed",
          milestones: [
            { id: "outcome_progress", reached: true },
            { id: "outcome_progress", reached: true },
            { id: null, reached: true },
          ],
          guards: [],
          next_transitions: [],
        },
      }),
      goalEntry("goal-wait", {
        projection: {
          schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
          lifecycle_phase: "waiting_owner",
          milestones: [],
          guards: [
            { id: "g1", kind: "owner_decision", owner: "user", blocked: true },
            { id: "g1", kind: "owner_decision", owner: "user", blocked: true },
            { id: "g2", kind: "owner_decision", owner: "user", blocked: true },
            { id: "g3", kind: "evidence_precondition", owner: "agent", blocked: false },
          ],
          next_transitions: [
            {
              target_phase: "waiting_owner",
              precondition: "resolve owner decision",
              reason_codes: ["guard_open"],
            },
          ],
        },
      }),
      goalEntry("goal-future", {
        projection: {
          schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
          lifecycle_phase: "custom_phase",
          milestones: [],
          guards: [],
          next_transitions: [],
        },
      }),
    ],
  });

  assert.equal(board.schema_version, GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION);
  assert.equal(board.complete, true);
  assert.deepEqual(
    (board.goals as Array<Record<string, unknown>>).map((g) => g.goal_id),
    ["goal-wait", "goal-closed", "goal-future"],
  );
  // Closed goal deduplicated repeated milestone and excluded null id from reached count.
  const closedRow = (board.goals as Array<Record<string, unknown>>)[1];
  assert.deepEqual(closedRow.milestones_reached, ["outcome_progress"]);
  assert.equal(closedRow.milestones_reached_count, 1);
  assert.equal(closedRow.milestones_total_count, 3);

  // Two open guards of the same (kind, owner) on one Goal count as 1 blocked Goal in rollup.
  assert.deepEqual(board.guards, [
    {
      kind: "owner_decision",
      owner: "user",
      blocked_goal_count: 1,
      blocked_goal_ids: ["goal-wait"],
    },
  ]);
  assert.deepEqual(
    (board.phases as Array<Record<string, unknown>>).map((p) => p.lifecycle_phase),
    ["waiting_owner", "closed", "custom_phase"],
  );
});

test("lifecycle board applies member_goal_ids, agent/phase page filters, gaps, and pagination while preserving estate rollups", () => {
  const board = projectGlobalGoalLifecycleBoard({
    limit: 1,
    phases: ["closed"],
    agent_scope_requested: true,
    requested_agents: ["agent-one"],
    member_goal_ids: ["g1", "g2", "g-gap"],
    goals: [
      goalEntry("g-retired", { registered_agents: ["agent-one"] }),
      goalEntry(null, { raw_goal_id: null }),
      goalEntry("g-gap", {
        registered_agents: ["agent-one"],
        projection: { schema_version: "unknown_v0", milestones: [] },
      }),
      goalEntry("g1", {
        registered_agents: ["agent-one"],
        projection: {
          schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
          lifecycle_phase: "closed",
          milestones: [],
          guards: [],
          next_transitions: [],
        },
      }),
      goalEntry("g2", {
        registered_agents: ["agent-one"],
        projection: {
          schema_version: GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
          lifecycle_phase: "closed",
          milestones: [],
          guards: [],
          next_transitions: [],
        },
      }),
    ],
  });

  const summary = board.summary as Record<string, unknown>;
  // g-retired dropped before inspection; g1, g2, g-gap, and unidentified remain.
  assert.equal(summary.goals_inspected, 4);
  assert.equal(summary.goals_with_projection, 2);
  assert.equal(summary.goals_without_projection, 1);
  assert.equal(summary.goals_without_identity, 1);
  assert.equal(summary.agent_scope_goal_count, 3);
  assert.equal(summary.filtered_goal_count, 2);
  assert.equal(summary.returned_goal_count, 1);
  assert.equal(summary.truncated, true);
  assert.equal(board.complete, false);
  assert.deepEqual(
    (board.goals as Array<Record<string, unknown>>).map((g) => g.goal_id),
    ["g1"],
  );
  assert.deepEqual(board.gaps, [
    {
      schema_version: GLOBAL_GOAL_LIFECYCLE_GAP_SCHEMA_VERSION,
      goal_id: "g-gap",
      projection_status: "unavailable",
      reason: GAP_PROJECTION_NOT_DERIVED,
    },
  ]);
});

test("goal.lifecycle_board.project handler is registered and fails closed on invalid input", async () => {
  const response = (await dispatchEffectRuntimeMethod(
    handlers,
    "goal.lifecycle_board.project",
    {
      schema_version: GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA,
      limit: 10,
      phases: [],
      agent_scope_requested: false,
      requested_agents: [],
      member_goal_ids: null,
      goals: [goalEntry("goal-a")],
    },
  )) as Record<string, unknown>;
  assert.equal(response.schema_version, GOAL_LIFECYCLE_BOARD_POLICY_RESULT_SCHEMA);
  const board = response.board as Record<string, unknown>;
  assert.equal(board.complete, true);

  assert.throws(
    () =>
      evaluateGoalLifecycleBoardPolicy({
        schema_version: "wrong_v0",
        limit: 10,
        goals: [],
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateGoalLifecycleBoardPolicy({
        schema_version: GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA,
        limit: "10",
        goals: [],
      }),
    /limit must be an integer/,
  );
  assert.throws(
    () =>
      evaluateGoalLifecycleBoardPolicy({
        schema_version: GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA,
        limit: 10,
        goals: "not-an-array",
      }),
    /goals must be an array/,
  );
});

test("one lifecycle batch keeps evidence, decision and acceptance guards separate", () => {
  const request = {
    schema_version: GOAL_LIFECYCLE_BOARD_POLICY_REQUEST_SCHEMA,
    artifact_inputs: [
      {goal_id: "one", agent_open_count: 0, observation: {missing_sources: ["history"]},
        milestone_runs: [{delivery_outcome: "surface_only"}, {delivery_outcome: "outcome_progress"}]},
      {goal_id: "two", observation: {guards: [{kind: "user_gate"}]}},
      {goal_id: "three", observation: {}, agent_open_count: 0,
        milestone_runs: [{delivery_outcome: "outcome_gap"}]},
    ],
  };
  const rows = evaluateGoalLifecycleBoardPolicy(request).projections as Record<string, unknown>[];
  assert.deepEqual(rows.map(row => row.lifecycle_phase), ["closing", "waiting_owner", "qualifying"]);
  assert.equal((rows[0].milestones as unknown[]).length, 1);
  assert.match(JSON.stringify(rows[0].next_transitions), /history/);
  assert.deepEqual(rows.map(row => row.goal_id), ["one", "two", "three"]);
  assert.throws(() => evaluateGoalLifecycleBoardPolicy({...request, goals: []}));
  assert.throws(() => evaluateGoalLifecycleBoardPolicy({...request, artifact_inputs: [{}]}));
});
