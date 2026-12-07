import assert from "node:assert/strict";
import test from "node:test";
import { projectMcpInteraction, projectUnboundMcpReplan } from "../../loopx/control_plane/turn_driver/host_interaction.ts";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";

function guard(overrides: JsonObject = {}): JsonObject {
  return {ok: true, normal_delivery_allowed: true, selected_todo: {todo_id: "todo_example"},
    interaction_contract: {mode: "bounded_delivery", agent_channel: {must_attempt: true},
      cli_channel: {next_cli_actions: ["refresh-state", "spend-slot"],
        settlement_plan: {steps: ["validation", "durable_writeback", "quota_spend"]},
        required_reads: ["acceptance"], delivery_workspace_causality: {requirement: "required"}}},
    ...overrides};
}

test("MCP delivery replaces duplicate CLI procedure, preserving admission and scope facts", () => {
  const source = guard();
  const before = structuredClone(source);
  const projected = projectMcpInteraction(source);
  const contract = projected.interaction_contract as JsonObject;
  const cli = contract.cli_channel as JsonObject;
  assert.deepEqual(cli.next_cli_actions, []);
  assert.equal(cli.settlement_plan, undefined);
  assert.deepEqual(cli.delivery_workspace_causality, {requirement: "required"});
  assert.deepEqual(cli.required_reads, ["acceptance"]);
  assert.deepEqual(contract.agent_channel, {must_attempt: true});
  assert.equal(projected.normal_delivery_allowed, true);
  assert.equal((contract.mcp_channel as JsonObject).delivery_todo_id, "todo_example");
  assert.deepEqual(source, before);
});

test("replan, blocked and unavailable guards never lose their actual actions", () => {
  for (const overrides of [{normal_delivery_allowed: false}, {selected_todo: null}]) {
    const source = guard(overrides);
    assert.deepEqual((projectMcpInteraction(source).interaction_contract as JsonObject).cli_channel,
      (source.interaction_contract as JsonObject).cli_channel);
  }
  const failed = guard({ok: false});
  assert.deepEqual(projectMcpInteraction(failed), failed);
  assert.deepEqual(projectMcpInteraction({ok: true}), {ok: true});
});

test("the Claude opening preserves one exact unbound action and keeps other guards complete", () => {
  const action = "loopx quota should-run --turn-instance-id '<same-retry-id>'";
  const agent = {must_attempt: true, delivery_allowed: false, quiet_noop_allowed: false,
    required_reads: [], primary_action: action};
  const cli = {turn_binding_required: true, spend_allowed_now: false, next_cli_actions: [action]};
  const contract = {schema_version: "loopx_interaction_contract_v0", mode: "autonomous_replan",
    user_channel: {action_required: false}, agent_channel: agent, cli_channel: cli};
  const source = {
    schema_version: "loopx_turn_envelope_v1", ok: true, should_run: true,
    effective_action: "autonomous_replan_required", selected_todo: null,
    normal_delivery_allowed: false, recovery_delivery_allowed: false, self_repair_allowed: false,
    workspace_repair_allowed: false, capability_repair_allowed: false, safe_bypass_allowed: false,
    interaction_contract: contract,
    replan_action_packet: {schema_version: "replan_action_packet_v0", decision: "replan_required", obligation_id: "replan-owned"},
    autonomous_replan_obligation: {schema_version: "autonomous_replan_obligation_v0", obligation_id: "replan-owned"},
  };
  const opening = projectUnboundMcpReplan(source);
  assert.deepEqual((opening?.interaction_contract as JsonObject).cli_channel, cli);
  assert.equal((opening?.autonomous_replan_obligation as JsonObject).obligation_id, "replan-owned");
  for (const change of [
    {selected_todo: {todo_id: "todo_bound"}},
    {interaction_contract: {...contract, agent_channel: {...agent, required_reads: [{command: "read inbox"}]}}},
    {interaction_contract: {...contract, cli_channel: {...cli, settlement_plan: {identity: {turn_instance_id: "bound"}}}}},
    {interaction_contract: {...contract, user_channel: {action_required: true}}},
    {autonomous_replan_obligation: {...source.autonomous_replan_obligation, obligation_id: "replan-other"}},
  ]) assert.equal(projectUnboundMcpReplan({...source, ...change}), undefined);
});
