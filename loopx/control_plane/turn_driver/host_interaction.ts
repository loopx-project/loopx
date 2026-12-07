import type { JsonObject } from "../effect_program.ts";
import { visionAuthoringContract } from "../goals/vision_checkpoint.ts";
import { EffectiveAction } from "../quota/effective_action.generated.ts";
import { projectReplanSettlementContract, REPLAN_SETTLEMENT_REQUEST_SCHEMA } from "../work_items/replan_settlement.ts";

function object(value: unknown): JsonObject | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as JsonObject : null;
}

/** A transport lens, never a replacement for quota admission or vision rules. */
export function projectMcpInteraction(guard: JsonObject): JsonObject {
  const contract = object(guard.interaction_contract);
  if (guard.ok !== true || !contract) return guard;
  const selected = object(guard.selected_todo);
  const ownsDelivery = guard.normal_delivery_allowed === true &&
    typeof selected?.todo_id === "string";
  const cli = object(contract.cli_channel);
  // The raw CLI sequence is the implementation of complete_task, not a second
  // obligation. Replan-only and blocked lanes retain their actual CLI actions.
  let channel = cli;
  if (ownsDelivery && cli) {
    const {settlement_plan: _plan, next_cli_actions: _actions, ...facts} = cli;
    channel = {...facts, next_cli_actions: [], executor: "mcp_complete_task"};
  }
  return {...guard, interaction_contract: {...contract,
    ...(channel ? {cli_channel: channel} : {}),
    mcp_channel: {
      schema_version: "host_mcp_interaction_v0",
      delivery_executor: "complete_task",
      delivery_todo_id: ownsDelivery ? selected!.todo_id : null,
      rule: "For verified Todo delivery, call complete_task INSTEAD OF manual refresh/spend. It owns lifecycle, writeback and accounting. For independent replan, follow the live CLI binding/actions; do not replay an old completion.",
      vision_authoring: visionAuthoringContract(),
      checkpoint_recovery_tool: "review_task_vision",
    },
  }};
}

/** Expose a pre-admission replan action without creating or rebinding a Turn. */
export function projectUnboundMcpReplan(guard: JsonObject): JsonObject | undefined {
  const contract = object(guard.interaction_contract);
  const agent = object(contract?.agent_channel), cli = object(contract?.cli_channel);
  const user = object(contract?.user_channel), replan = object(guard.replan_action_packet);
  const obligation = object(guard.autonomous_replan_obligation);
  const actions = cli?.next_cli_actions;
  const deliveryFlags = ["normal_delivery_allowed", "recovery_delivery_allowed", "self_repair_allowed",
    "workspace_repair_allowed", "capability_repair_allowed", "safe_bypass_allowed"];
  if (guard.schema_version !== "loopx_turn_envelope_v1" || guard.ok !== true || guard.should_run !== true ||
      guard.effective_action !== EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED || guard.selected_todo !== null ||
      !deliveryFlags.every(key => guard[key] === false) || guard.blocked_action_scope != null ||
      contract?.schema_version !== "loopx_interaction_contract_v0" || contract.mode !== "autonomous_replan" ||
      agent?.must_attempt !== true || agent.delivery_allowed !== false || agent.quiet_noop_allowed !== false ||
      !Array.isArray(agent.required_reads) || agent.required_reads.length !== 0 ||
      user?.action_required !== false || cli?.turn_binding_required !== true ||
      cli.spend_allowed_now !== false || cli.settlement_plan != null ||
      !Array.isArray(actions) || actions.length !== 1 || typeof actions[0] !== "string" ||
      !actions[0].trim() || actions[0] !== agent.primary_action ||
      replan?.schema_version !== "replan_action_packet_v0" || replan.decision !== "replan_required" ||
      replan.settlement_only === true || typeof replan.obligation_id !== "string" || !replan.obligation_id.trim() ||
      obligation?.schema_version !== "autonomous_replan_obligation_v0" ||
      obligation.obligation_id !== replan.obligation_id) return undefined;

  const { settlement_binding: binding } = projectReplanSettlementContract({
    schema_version: REPLAN_SETTLEMENT_REQUEST_SCHEMA,
    selected_todo_id: null,
    semantic_replan_obligation_id: obligation.obligation_id,
    turn_observation: {effective_action: guard.effective_action, must_attempt: agent.must_attempt,
      delivery_allowed: agent.delivery_allowed},
  });
  const facts = ["ok", "goal_id", "goal_ref", "agent_identity", "decision", "reason", "should_run", "effective_action",
    ...deliveryFlags, "selected_todo", "blocked_action_scope", "goal_boundary", "scheduler_hint"];
  return {
    ...Object.fromEntries(facts.filter(key => Object.hasOwn(guard, key)).map(key => [key, guard[key]])),
    interaction_contract: {
      schema_version: contract.schema_version,
      mode: contract.mode,
      user_channel: user,
      agent_channel: {delivery_allowed: agent.delivery_allowed, must_attempt: agent.must_attempt,
        quiet_noop_allowed: agent.quiet_noop_allowed, primary_action: agent.primary_action,
        required_reads: agent.required_reads},
      cli_channel: {turn_binding_required: cli.turn_binding_required, spend_allowed_now: cli.spend_allowed_now,
        next_cli_actions: actions},
    },
    autonomous_replan_obligation: {schema_version: obligation.schema_version, obligation_id: binding.id,
      stop_condition: obligation.stop_condition},
    replan_action_packet: {schema_version: replan.schema_version, decision: replan.decision,
      obligation_id: binding.id, required_outcome: replan.required_outcome},
  };
}
