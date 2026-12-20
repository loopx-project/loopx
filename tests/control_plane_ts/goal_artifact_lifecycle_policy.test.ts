import assert from "node:assert/strict";
import test from "node:test";

import {
  GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION,
  GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION,
  PHASE_CLOSING,
  PHASE_QUALIFYING,
  PHASE_WAITING_OWNER,
  projectGlobalGoalLifecycleBoard,
  projectGoalArtifactLifecycle,
} from "../../loopx/control_plane/goals/artifact_lifecycle_policy.ts";

test("projectGoalArtifactLifecycle derives milestones, guards, phases, and closing preconditions", () => {
  const waitingOwner = projectGoalArtifactLifecycle({
    goal_id: "goal-a",
    goal: {status: "active"},
    agent_todo_summary: {open_count: 1},
    history: {
      latest_runs: [
        {delivery_outcome: "outcome_progress", run_id: "run-1", recommended_action: "Ship slice"},
      ],
    },
    observation: {
      guards: [{todo_id: "todo_gate_1", kind: "user_gate", owner: "user", evidence_required: true}],
    },
    work_observation: null,
    acceptance_gaps: [],
    agent_id: "agent-a",
  });
  assert.equal(waitingOwner.schema_version, GOAL_ARTIFACT_LIFECYCLE_PROJECTION_SCHEMA_VERSION);
  assert.equal(waitingOwner.lifecycle_phase, PHASE_WAITING_OWNER);
  assert.equal((waitingOwner.milestones as unknown[]).length, 1);
  assert.equal((waitingOwner.guards as unknown[]).length, 1);

  const closing = projectGoalArtifactLifecycle({
    goal_id: "goal-b",
    goal: {status: "active"},
    agent_todo_summary: {open_count: 0},
    history: {
      latest_runs: [{delivery_outcome: "primary_goal_outcome", generated_at: "2026-10-01T00:00:00Z"}],
    },
    observation: {guards: [], missing_sources: ["review_receipts"]},
    work_observation: null,
    acceptance_gaps: [],
    agent_id: "agent-a",
  });
  assert.equal(closing.lifecycle_phase, PHASE_CLOSING);
  const next = (closing.next_transitions as Array<Record<string, unknown>>)[0]!;
  assert.deepEqual(next.reason_codes, ["no_open_agent_work", "acceptance_unverified"]);
  assert.match(String(next.precondition), /review_receipts/);
});

test("projectGlobalGoalLifecycleBoard aggregates rollups, gaps, agent/phase filters, and membership", () => {
  const projA = projectGoalArtifactLifecycle({
    goal_id: "goal-a",
    goal: {status: "active"},
    agent_todo_summary: {open_count: 1},
    history: {latest_runs: [{delivery_outcome: "outcome_progress", run_id: "r1"}]},
    observation: {guards: [{todo_id: "todo_g1", kind: "user_gate", owner: "user"}]},
    work_observation: null,
    acceptance_gaps: [],
    agent_id: "agent-a",
  });
  const projB = projectGoalArtifactLifecycle({
    goal_id: "goal-b",
    goal: {status: "active"},
    agent_todo_summary: {open_count: 1},
    history: {latest_runs: []},
    observation: {guards: []},
    work_observation: {lane: "advancement", next_action: "Work", must_attempt: true},
    acceptance_gaps: [],
    agent_id: "agent-b",
  });

  const board = projectGlobalGoalLifecycleBoard({
    status_payload: {
      run_history: {
        goals: [
          {id: "goal-b", status: "active", coordination: {registered_agents: ["agent-b"]}, artifact_lifecycle: projB},
          {id: "goal-a", status: "active", coordination: {registered_agents: ["agent-a"]}, artifact_lifecycle: projA},
          {id: "goal-gap", status: "active", coordination: {registered_agents: ["agent-a"]}},
          {id: "goal-retired-nonmember", status: "active", artifact_lifecycle: projB},
        ],
      },
    },
    limit: 50,
    phases: [PHASE_WAITING_OWNER],
    agent_id: "agent-a",
    member_goal_ids: ["goal-a", "goal-b", "goal-gap"],
  });

  assert.equal(board.schema_version, GLOBAL_GOAL_LIFECYCLE_BOARD_SCHEMA_VERSION);
  assert.equal(board.complete, false);
  const summary = board.summary as Record<string, unknown>;
  assert.equal(summary.goals_inspected, 3);
  assert.equal(summary.goals_with_projection, 2);
  assert.equal(summary.goals_without_projection, 1);
  assert.equal(summary.agent_scope_goal_count, 2);
  assert.equal(summary.filtered_goal_count, 1);
  assert.equal(summary.blocked_goal_count, 1);
  assert.deepEqual(
    (board.goals as Array<Record<string, unknown>>).map((g) => g.goal_id),
    ["goal-a"],
  );
  assert.deepEqual(
    (board.gaps as Array<Record<string, unknown>>).map((g) => g.goal_id),
    ["goal-gap"],
  );
  assert.deepEqual(
    (board.phases as Array<Record<string, unknown>>).map((p) => p.lifecycle_phase),
    [PHASE_WAITING_OWNER, PHASE_QUALIFYING],
  );
});

test("projectGlobalGoalLifecycleBoard sorts same-phase Goal IDs by Unicode code point", () => {
  const bmpId = "目標﨑"; // ends with U+FA11 (64017)
  const suppId = "目標𠮷"; // ends with U+20BB7 (134071), UTF-16 high surrogate 0xD842
  const makeProj = (goalId: string) =>
    projectGoalArtifactLifecycle({
      goal_id: goalId,
      goal: {status: "active"},
      agent_todo_summary: {open_count: 1},
      history: {latest_runs: []},
      observation: {guards: []},
      work_observation: {lane: "advancement", next_action: "Work", must_attempt: true},
      acceptance_gaps: [],
      agent_id: "agent-a",
    });

  const goalsInput = [
    {id: suppId, status: "active", coordination: {registered_agents: ["agent-a"]}, artifact_lifecycle: makeProj(suppId)},
    {id: bmpId, status: "active", coordination: {registered_agents: ["agent-a"]}, artifact_lifecycle: makeProj(bmpId)},
  ];

  const pageOne = projectGlobalGoalLifecycleBoard({
    status_payload: {run_history: {goals: goalsInput}},
    limit: 1,
    member_goal_ids: [bmpId, suppId],
  });
  const pageTwo = projectGlobalGoalLifecycleBoard({
    status_payload: {run_history: {goals: goalsInput}},
    limit: 2,
    member_goal_ids: [bmpId, suppId],
  });
  assert.deepEqual(
    (pageOne.goals as Array<Record<string, unknown>>).map((g) => g.goal_id),
    [bmpId],
  );
  assert.deepEqual(
    (pageTwo.goals as Array<Record<string, unknown>>).map((g) => g.goal_id),
    [bmpId, suppId],
  );
});
