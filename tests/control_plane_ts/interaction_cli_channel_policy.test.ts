import assert from "node:assert/strict";
import test from "node:test";
import { AgentScopeFrontierAction } from "../../loopx/control_plane/agents/agent_scope_frontier.generated.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  AUXILIARY_MONITOR_POLL_CLI_SCHEMA_VERSION,
  INTERACTION_RESPONSE_PLAN_SCHEMA_VERSION,
  MONITOR_USER_GATE_NOTICE,
  buildInteractionResponsePlan,
  interactionSpendAfterValidation,
  interactionSpendPolicy,
  projectInteractionCliChannel,
  projectInteractionNextCliActions,
} from "../../loopx/control_plane/work_items/interaction_cli_channel_policy.ts";

test("interaction CLI actions policy routes modes, due monitors, and successor replan", () => {
  const checkpoint = projectInteractionNextCliActions({
    mode: "bounded_delivery",
    checkpoint_context_command: "loopx checkpoint-context --goal-id g1",
  });
  assert.deepEqual(checkpoint.next_cli_actions, ["loopx checkpoint-context --goal-id g1"]);

  const monitorDue = projectInteractionNextCliActions({
    mode: "bounded_delivery",
    goal_id: "g1",
    command_prefix: "loopx",
    host_shell_command_prefix: "loopx",
    scoped_cli_args: " --agent-id worker",
    scheduler_args: " --antigravity_app",
    goal_ref_arg: "",
    turn_instance_id: "2026-12-10T15:00:00Z",
    turn_instance_arg_concrete: "--turn-instance-id 2026-12-10T15:00:00Z",
    turn_instance_arg_default: '--turn-instance-id "${LOOPX_TURN:?}"',
    result_hash_env_arg: '"${LOOPX_MONITOR_RESULT_HASH:?}"',
    primary_due_monitor: { todo_id: "todo_mon_1", target_key: "pr:10807" },
  });
  const actions = monitorDue.next_cli_actions as string[];
  assert.equal(actions.length, 3);
  assert.match(actions[1], /quota monitor-poll --goal-id g1 --agent-id worker --antigravity_app --todo-id todo_mon_1 --target-key pr:10807/);

  const replan = projectInteractionNextCliActions({
    mode: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    goal_id: "g1",
    command_prefix: "loopx",
    scoped_cli_args: " --agent-id worker",
    lifecycle_actor_args: " --agent-id worker",
    settlement_args: " --todo-id todo_2 --turn-instance-id 2026-12-10T15:00:00Z",
    scheduler_args: " --antigravity_app",
    settlement_identity_todo_id: "todo_2",
    quota_spend_action: "loopx quota spend-slot --goal-id g1",
    agent_scope_frontier: { deferred_resume_candidates: [{ todo_id: "todo_2" }] },
  });
  const replanActions = replan.next_cli_actions as string[];
  assert.equal(replanActions.length, 3);
  assert.match(replanActions[0], /todo update --goal-id g1 --todo-id todo_2 --agent-id worker --status open/);
  assert.match(replanActions[1], /quota should-run --goal-id g1/);

  const wsRepair = projectInteractionNextCliActions({
    mode: "agent_workspace_repair",
    goal_id: "g1",
    command_prefix: "loopx",
    lifecycle_actor_args: " --agent-id worker",
    scheduler_args: " --antigravity_app",
    workspace_guard_missing_task_repository: true,
    selected_todo_id: "todo_9",
  });
  assert.match((wsRepair.next_cli_actions as string[])[0], /--todo-id todo_9 --agent-id worker --task-repository/);
});

test("interaction CLI channel policy owns spend policy, auxiliary monitor availability, response plan, and fail-closed validation", () => {
  assert.equal(interactionSpendAfterValidation("bounded_delivery"), true);
  assert.equal(interactionSpendAfterValidation("user_gate"), false);
  assert.equal(interactionSpendPolicy("agent_workspace_repair", false, null), "no spend for moving agent work into an independent worktree");
  assert.equal(interactionSpendPolicy("unknown_mode", false, "custom short policy"), "custom short policy");

  const gatePlan = buildInteractionResponsePlan(
    { action_required: true, non_gating_notice: false, notify: "NOTIFY" },
    { must_attempt: false, delivery_allowed: false, quiet_noop_allowed: false },
  );
  assert.equal(gatePlan?.schema_version, INTERACTION_RESPONSE_PLAN_SCHEMA_VERSION);
  assert.equal(gatePlan?.decision, "ask_user");

  const projected = projectInteractionCliChannel({
    mode: "bounded_delivery",
    goal_id: "g1",
    command_prefix: "loopx",
    host_shell_command_prefix: "loopx",
    scoped_cli_args: " --agent-id worker",
    scheduler_args: " --antigravity_app",
    goal_ref_arg: "",
    turn_instance_id: "2026-12-10T15:00:00Z",
    turn_instance_arg_concrete: "--turn-instance-id 2026-12-10T15:00:00Z",
    turn_instance_arg_default: '--turn-instance-id "${LOOPX_TURN:?}"',
    auxiliary_turn_instance_arg: "--turn-instance-id 2026-12-10T15:00:00Z",
    result_hash_env_arg: '"${LOOPX_MONITOR_RESULT_HASH:?}"',
    has_settlement_plan: true,
    has_open_user_gate_todos: true,
    primary_due_monitor: { todo_id: "todo_mon_1" },
    auxiliary_monitor: {
      selected_todo_id: "todo_aux_1",
      gate_scope: { state: "independent" },
      monitor_due_items: [{ todo_id: "todo_aux_1", target_key: "watch:1" }],
    },
    auxiliary_monitor_selected_todo_id: "todo_aux_1",
    execution_preparation_present: true,
    execution_preparation_state: "ready",
    post_writeback_actions: ["sync"],
    vision_wait_state: { state: "waiting", reason_code: "pending_merge", selected_todo_id: "todo_1", resume_when: "merged", automatic_resume: true },
  });
  const channel = projected.cli_channel as Record<string, unknown>;
  assert.equal(channel.spend_after_validation, false);
  assert.equal((channel.next_cli_actions as string[])[1], MONITOR_USER_GATE_NOTICE);
  const aux = channel.auxiliary_monitor_poll as Record<string, unknown>;
  assert.equal(aux.schema_version, AUXILIARY_MONITOR_POLL_CLI_SCHEMA_VERSION);
  assert.equal(aux.availability, "ready");
  assert.match(String(aux.material_change_command), /--material-change --execute$/);
  assert.deepEqual(channel.post_writeback_actions, ["sync"]);
  assert.equal((channel.vision_wait_state as Record<string, unknown>).automatic_resume, true);

  // Unready execution_preparation suppresses post_writeback_actions even when state is absent.
  const blockedPrep = projectInteractionCliChannel({
    mode: "bounded_delivery",
    goal_id: "g1",
    command_prefix: "loopx",
    execution_preparation_present: true,
    execution_preparation_state: null,
    post_writeback_actions: ["sync"],
  });
  assert.equal((blockedPrep.cli_channel as Record<string, unknown>).post_writeback_actions, undefined);

  assert.throws(() => projectInteractionNextCliActions("bad"), EffectRuntimeRequestError);
  assert.throws(() => projectInteractionCliChannel(null), EffectRuntimeRequestError);
});

test("unscoped automation prompt upgrade projects an identity retry, not a heartbeat rebuild", () => {
  const retry = projectInteractionNextCliActions({
    mode: "automation_prompt_upgrade",
    goal_id: "g1",
    command_prefix: "loopx",
    automation_prompt_upgrade: {
      upgrade_kind: "unscoped_query",
      registered_agents: ["agent-a", "agent-b"],
      identity_retry_commands: [
        { agent_id: "agent-a", command: "loopx --format json quota should-run --goal-id g1 --agent-id agent-a" },
        { agent_id: "agent-b", command: "loopx --format json quota should-run --goal-id g1 --agent-id agent-b" },
      ],
    },
  });
  assert.deepEqual(retry.next_cli_actions, [
    "loopx --format json quota should-run --goal-id g1 --agent-id agent-a",
    "loopx --format json quota should-run --goal-id g1 --agent-id agent-b",
  ]);

  // Without projected retry commands the fallback still closes the identity
  // gap with an explicitly identified rerun instead of a rebuild.
  const fallback = projectInteractionNextCliActions({
    mode: "automation_prompt_upgrade",
    goal_id: "g1",
    command_prefix: "loopx",
    automation_prompt_upgrade: { upgrade_kind: "unscoped_query", registered_agents: ["agent-a"] },
  });
  assert.deepEqual(fallback.next_cli_actions, [
    "loopx --format json quota should-run --goal-id g1 --agent-id <registered-agent>",
  ]);

  // The registry-migration side keeps the installed-heartbeat rebuild actions.
  const migration = projectInteractionNextCliActions({
    mode: "automation_prompt_upgrade",
    goal_id: "g1",
    command_prefix: "loopx",
    automation_prompt_upgrade: {
      upgrade_kind: "registry_migration",
      completion_command: "loopx configure-goal --goal-id g1 --ack-automation-prompt-migration m1 --execute",
    },
  });
  assert.deepEqual(migration.next_cli_actions, [
    "loopx configure-goal --goal-id g1 --ack-automation-prompt-migration m1 --execute",
  ]);
});
