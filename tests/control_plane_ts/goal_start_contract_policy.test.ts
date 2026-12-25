import assert from "node:assert/strict";
import test from "node:test";

import {
  GOAL_START_CONTRACT_REQUEST_SCHEMA,
  GOAL_START_CONTRACT_RESULT_SCHEMA,
  buildGoalPlannerContract,
  buildGoalStartContract,
  buildGoalStartPrompt,
  evaluateGoalStartContractPolicy,
} from "../../loopx/control_plane/goals/start_contract_policy.ts";

test("goal_planner_contract differentiates standard and fine_grained modes", () => {
  const standard = buildGoalPlannerContract(false);
  assert.equal(standard.required_before_todo_write, true);
  assert.deepEqual(standard.allowed_priorities, ["P0", "P1", "P2"]);
  assert.equal("fine_grained_plan_horizon" in standard, false);
  assert.equal("maximum_runnable_todos_written_ahead" in standard, false);

  const fine = buildGoalPlannerContract(true);
  assert.equal(fine.maximum_runnable_todos_written_ahead, 1);
  assert.match(
    String(fine.fine_grained_plan_horizon),
    /one current runnable checkpoint/,
  );
});

test("build_goal_start_contract handles issue_fix_commands and fine_grained metadata", () => {
  const withoutHints = buildGoalStartContract({
    goal_text: "Ship parser refactor",
    selected_capability_route: null,
    connected: false,
    agent_type: "codex-app",
    issue_fix_commands: {},
    fine_grained: false,
  });
  assert.equal(withoutHints.schema_version, "loopx_goal_start_command_v0");
  assert.equal(withoutHints.goal_text, "Ship parser refactor");
  assert.equal(withoutHints.connected_at_preview_time, false);
  assert.deepEqual(withoutHints.domain_route_hints, {});
  assert.equal("turn_mode" in withoutHints, false);

  const withHints = buildGoalStartContract({
    goal_text: null,
    selected_capability_route: {capability_id: "issue-fix"},
    connected: true,
    agent_type: "agy",
    issue_fix_commands: {
      issue_fix_workflow_plan_template: "loopx plan",
      issue_fix_feasibility_template: "loopx decide",
      issue_fix_reviewer_request_template: "loopx review-req",
      issue_fix_pr_lifecycle_template: "loopx pr-mon",
    },
    fine_grained: true,
  });
  assert.equal(withHints.goal_text, null);
  assert.equal(withHints.turn_mode, "fine_grained");
  assert.deepEqual(withHints.fine_grained, {
    todo_granularity: "small_checkpoint",
    turn_work_budget: "coherent_slice",
    turn_boundary: "settle_after_coherent_slice",
    replan: "direction_change_or_bounded_chain",
    checkpoint_accounting: "advancement_only",
  });
  const hints = withHints.domain_route_hints as {
    issue_fix_workflow: Record<string, string>;
  };
  assert.equal(hints.issue_fix_workflow.preview_command, "loopx plan");
  assert.equal(hints.issue_fix_workflow.decision_command, "loopx decide");
  assert.equal(
    hints.issue_fix_workflow.post_pr_reviewer_request_command,
    "loopx review-req",
  );
  assert.equal(
    hints.issue_fix_workflow.post_pr_monitor_command,
    "loopx pr-mon",
  );
});

test("build_goal_start_prompt matches standard and fine_grained formatting with trailing newline", () => {
  const bare = buildGoalStartPrompt({
    goal_text: null,
    goal_id: "goal-1",
    agent_id: null,
    fine_grained: false,
  });
  assert.match(bare, /Goal text: use the text after `\/loopx`/);
  assert.match(bare, /Goal id: goal-1\.\n/);
  assert.doesNotMatch(bare, /8\. Fine-grained mode/);
  assert.equal(bare.endsWith("\n"), true);

  const fine = buildGoalStartPrompt({
    goal_text: "Improve reliability",
    goal_id: "goal-2",
    agent_id: "agent-a",
    fine_grained: true,
  });
  assert.match(fine, /Goal text: Improve reliability/);
  assert.match(
    fine,
    /Goal id: goal-2\. Use agent id `agent-a` for quota\/claim commands\./,
  );
  assert.match(fine, /\n8\. Fine-grained mode: /);
  assert.equal(fine.endsWith("\n"), true);
});

test("handler dispatches operations and fails closed on invalid inputs", () => {
  const plannerRes = evaluateGoalStartContractPolicy({
    schema_version: GOAL_START_CONTRACT_REQUEST_SCHEMA,
    operation: "goal_planner_contract",
    fine_grained: true,
  });
  assert.equal(plannerRes.schema_version, GOAL_START_CONTRACT_RESULT_SCHEMA);
  assert.equal(
    (plannerRes.planner as {maximum_runnable_todos_written_ahead: number})
      .maximum_runnable_todos_written_ahead,
    1,
  );

  const promptRes = evaluateGoalStartContractPolicy({
    schema_version: GOAL_START_CONTRACT_REQUEST_SCHEMA,
    operation: "build_goal_start_prompt",
    goal_text: "Focus",
    goal_id: "g1",
    agent_id: null,
    fine_grained: false,
  });
  assert.equal(promptRes.schema_version, GOAL_START_CONTRACT_RESULT_SCHEMA);
  assert.equal(typeof promptRes.prompt, "string");

  assert.throws(
    () =>
      evaluateGoalStartContractPolicy({
        schema_version: "bad_schema",
        operation: "goal_planner_contract",
      }),
    /schema_version/,
  );
  assert.throws(
    () =>
      evaluateGoalStartContractPolicy({
        schema_version: GOAL_START_CONTRACT_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    /unsupported operation/,
  );
  assert.throws(
    () =>
      evaluateGoalStartContractPolicy({
        schema_version: GOAL_START_CONTRACT_REQUEST_SCHEMA,
        operation: "build_goal_start_contract",
        goal_text: "x",
        selected_capability_route: null,
        connected: true,
        agent_type: "agy",
        issue_fix_commands: {issue_fix_workflow_plan_template: "only-one"},
        fine_grained: false,
      }),
    /missing issue_fix_commands/,
  );
});
