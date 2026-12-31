import assert from "node:assert/strict";
import test from "node:test";
import {settlementPlanPayload} from "../../loopx/control_plane/effect_program.ts";
import {visionAuthoringContract} from "../../loopx/control_plane/goals/vision_checkpoint.ts";
import {projectMcpInteraction} from "../../loopx/control_plane/turn_driver/host_interaction.ts";
import {completeCliSettlementChannel, turnScopedCliSettlementPlan, turnScopedCliSettlementPlanPayload}
  from "../../loopx/control_plane/quota/settlement_plan.ts";
import {EXECUTION_PREPARATION_SCHEMA_VERSION} from "../../loopx/control_plane/work_items/execution_preparation.ts";
import {DELIVERY_OUTCOMES, decodeOptionalDeliveryOutcome, isTurnScopedSettlementOutcome}
  from "../../loopx/control_plane/work_items/delivery_outcome.ts";

const input = {
  identity: {goal_id: "goal", agent_id: "agent", todo_id: "todo", turn_instance_id: "turn"},
  delivery_batch_scale_choices: ["test_only", "single_surface", "multi_surface", "implementation"],
  command_templates: {
    todo_claim: "ordinary claim",
    todo_completion: "ordinary completion", durable_writeback: "writeback",
    quota_spend: "spend", terminal_closeout: "terminal completion",
  },
};

test("known advancement settlement carries only guidance for its own work", () => {
  const request = {...input, composed_settlement: true,
    command_templates: {...input.command_templates, semantic_closeout: "semantic writeback"}};
  const general = turnScopedCliSettlementPlanPayload(request);
  const advancement = turnScopedCliSettlementPlanPayload({...request, todo_task_class: "advancement_task"});
  const steps = general.ordered_steps as Record<string, unknown>[];
  const writeback = steps[1];
  const monitorGuidance = / For an admitted open continuous Monitor.*?An already committed Monitor poll needs neither refresh nor spend\./u;
  assert.match(String(writeback.precondition), monitorGuidance);
  assert.deepEqual(advancement, {...general, ordered_steps: steps.map(step => step === writeback
    ? {...step, precondition: String(step.precondition).replace(monitorGuidance, "")}
    : step)});
  assert.deepEqual(turnScopedCliSettlementPlanPayload({...request, todo_task_class: "continuous_monitor"}), general);
});

test("current Todo continuation composes the same plan and preserves historical rendering", () => {
  const original = settlementPlanPayload(turnScopedCliSettlementPlan(input));
  assert.deepEqual(turnScopedCliSettlementPlanPayload(input), original);
  assert.deepEqual(turnScopedCliSettlementPlanPayload({...input, composed_settlement: false}), original);
  const request = {...input, composed_settlement: true,
    command_templates: {...input.command_templates, semantic_closeout: "semantic writeback"}};
  const before = structuredClone(request);
  const plan = turnScopedCliSettlementPlanPayload(request);
  assert.equal(plan.schema_version, "quota_settlement_plan_v2");
  assert.deepEqual(plan.identity, original.identity);
  const steps = plan.ordered_steps as Record<string, unknown>[];
  assert.deepEqual(steps.map(step => step.kind), ["validation", "durable_writeback", "quota_spend", "terminal_closeout"]);
  assert.deepEqual(steps[0], (original.ordered_steps as object[])[0]);
  assert.deepEqual(steps[3], (original.ordered_steps as object[])[3]);
  assert.equal(steps[1].command_template, "writeback --settle-turn --settlement-receipt");
  assert.equal(steps[1].semantic_closeout_command_template, "semantic writeback --settle-turn --settlement-receipt");
  assert.equal(steps[2].owner, "runtime");
  assert.equal(steps[2].command_template, undefined);
  assert.deepEqual(request, before);
  for (const composed_settlement of [null, "true", 1])
    assert.throws(() => turnScopedCliSettlementPlanPayload({...input, composed_settlement}), /must be a boolean/);
});

test("complete consumers compose only the exact executable settlement plan", () => {
  const plan = settlementPlanPayload(turnScopedCliSettlementPlan(input));
  const cli = {settlement_plan: plan, spend_after_validation: true,
    next_cli_actions: ["supporting action", "writeback", "spend"]};
  const receipt = {status: "committed", closeout_required: true, turn_instance_id: "turn",
    settlement_identity: plan.identity};
  const interaction = {agent_channel: {delivery_allowed: true}, cli_channel: cli};
  const source = {goal_id: "goal", agent_identity: {agent_id: "agent"}, selected_todo: {todo_id: "todo"},
    should_run: true, effective_action: "normal_run", normal_delivery_allowed: true,
    interaction_contract: interaction, heartbeat_receipt: receipt};
  const before = structuredClone(source);
  const prepared = {schema_version: EXECUTION_PREPARATION_SCHEMA_VERSION, state: "ready",
    todo_id: "todo", agent_id: "agent", delivery_allowed: true};

  for (const status of ["committed", "upgraded", "replayed"]) {
    for (const channel of [cli, {...cli, execution_preparation: prepared}]) {
      const projected = completeCliSettlementChannel({...source,
        interaction_contract: {...interaction, cli_channel: channel}, heartbeat_receipt: {...receipt, status}});
      const projectedPlan = projected.settlement_plan as typeof plan;
      assert.equal(projectedPlan.schema_version, "quota_settlement_plan_v2");
      assert.deepEqual(projectedPlan.identity, plan.identity);
      assert.deepEqual(projected.next_cli_actions, ["supporting action", "writeback --settle-turn --settlement-receipt"]);
    }
  }

  for (const changed of [
    {goal_id: "other"}, {agent_identity: {agent_id: "other"}}, {selected_todo: {todo_id: "other"}},
    {normal_delivery_allowed: false}, {should_run: false}, {effective_action: "replan_required"},
    {interaction_contract: {...interaction, agent_channel: {delivery_allowed: false}}},
    {heartbeat_receipt: {...receipt, turn_instance_id: "other"}},
    {heartbeat_receipt: {...receipt, settlement_identity: {...plan.identity as object, effect_id: "changed"}}},
    {heartbeat_receipt: {...receipt, settlement_binding_owed: true}},
    {heartbeat_receipt: {...receipt, closeout_required: false}}, {heartbeat_receipt: {...receipt, status: "pending"}},
  ]) assert.equal(completeCliSettlementChannel({...source, ...changed}), cli);

  for (const changes of [
    {selection_required: true}, {spend_after_validation: false},
    {next_cli_actions: ["spend", "writeback"]}, {next_cli_actions: ["writeback", "spend", "spend"]},
    ...[null, "ready", {}, {...prepared, state: "claim_required"}, {...prepared, todo_id: "other"},
      {...prepared, agent_id: "other"}, {...prepared, delivery_allowed: false}]
      .map(execution_preparation => ({execution_preparation})),
  ]) {
    const channel = {...cli, ...changes};
    assert.equal(completeCliSettlementChannel({...source,
      interaction_contract: {...interaction, cli_channel: channel}}), channel);
  }
  assert.deepEqual(source, before);
});

test("wire outcomes are exact and blocker evidence requires scalar identifiers", () => {
  for (const outcome of [" outcome_progress ", ["outcome_progress"]]) {
    assert.throws(() => decodeOptionalDeliveryOutcome(outcome), /unsupported/);
  }
  const proof = {schema_version: "typed_progress_observation_v0", result_class: "blocked",
    work_item_id: "todo", blocker_id: "blocker", evidence_ids: ["proof"]};
  for (const malformed of [{work_item_id: ["todo"]}, {blocker_id: ["blocker"]}, {evidence_ids: [["proof"]]}]) {
    assert.equal(isTurnScopedSettlementOutcome("outcome_gap", {...proof, ...malformed}, "todo"), false);
  }
});

for (const lane of ["ordinary", "in_flight", "autonomous_replan"]) {
  test(`${lane} settlement offers only outcomes that its writer can qualify`, () => {
    const identity = lane === "autonomous_replan"
      ? {goal_id: "goal", agent_id: "agent", replan_obligation_id: "replan", turn_instance_id: "turn"}
      : input.identity;
    const plan = turnScopedCliSettlementPlan({...input, identity,
      ...(lane === "in_flight" ? {delivery_boundary: "in_flight_continuation"} : {}),
    });
    const guidance = plan.steps[1].precondition;
    const offered = guidance.match(/; outcome=([a-z_|]+)\./)?.[1].split("|");
    const binding = lane === "autonomous_replan" ? "replan" : "todo";
    const blocked = {schema_version: "typed_progress_observation_v0", result_class: "blocked",
      work_item_id: binding, blocker_id: "blocker", evidence_ids: ["evidence:failure"]};
    // The writer's qualification rule, rather than the projection's source list,
    // is the independent oracle for this Turn's advertised choices.
    assert.deepEqual(offered, DELIVERY_OUTCOMES.filter(outcome =>
      isTurnScopedSettlementOutcome(outcome, blocked, binding)));
    assert.equal(isTurnScopedSettlementOutcome("outcome_gap", undefined, binding), false);
    assert.equal(decodeOptionalDeliveryOutcome("surface_only"), "surface_only");
    assert.equal(isTurnScopedSettlementOutcome("surface_only", blocked, binding), false);
    assert.match(guidance, /do not relabel preparation-only work as progress/i);
  });
}

test("ordinary completion is conditional on deliverable acceptance, not Turn accounting", () => {
  const plan = turnScopedCliSettlementPlan(input);
  assert.deepEqual(plan.steps.map(step => step.kind),
    ["validation", "durable_writeback", "quota_spend", "terminal_closeout"]);
  assert.equal(plan.steps[0].command_template, "ordinary completion");
  assert.equal(plan.steps[0].command_condition, "todo_deliverable_complete");
  assert.equal(plan.steps[0].conditional, undefined); // Validation itself is never optional.
  assert.match(plan.steps[0].precondition, /original declaration and current lease/);
  assert.match(plan.steps[0].precondition, /If no check is declared, verify the outcome and close it with evidence/);
  assert.match(plan.steps[0].precondition, /Use --evidence for an artifact pointer/);
  assert.match(plan.steps[0].precondition,
    /--result-file requires approved Goal acceptance criteria bound to this Todo, not merely a Todo validator/);
  assert.match(plan.steps[0].precondition, /Todo done does not settle the Turn/);
  assert.match(plan.steps[0].precondition, /unfinished Todo open with its original declaration/);
  assert.doesNotMatch(plan.steps[0].precondition, /Prior-feedback|semantic_closeout/);
  assert.match(plan.steps[1].precondition, /new evidence from this admitted work.*artifact\/input/);
  assert.match(plan.steps[1].precondition,
    /prior-feedback readback, bookkeeping and deterministic repetition without new information to advance work before claiming progress/);
  assert.match(plan.steps[1].precondition, /Follow the remaining plan.*yield for freshly guarded continuation/);
  assert.doesNotMatch(plan.steps[0].precondition, /spend before the next decision/);
  assert.match(plan.steps[1].precondition, /--agent-vision-json/);
  assert.match(plan.steps[1].precondition, /path_delta.*evidence_refs/);
  assert.match(plan.steps[1].precondition, /acceptance_summary/);
  assert.match(plan.steps[1].precondition, /typed progress flags only when this Turn's evidence supports/);
  assert.match(plan.steps[1].precondition, /--progress-coverage-scope-id from verified scope coverage/);
  assert.match(plan.steps[1].precondition, /terminal closeout follows spend/);
  assert.doesNotMatch(plan.steps[1].command_template!, /--progress-coverage-scope-id/);
  assert.match(plan.steps[2].precondition, /declared completion validation/);
  assert.match(plan.steps[3].precondition, /matching writeback and quota spend receipts/);
  assert.equal(plan.steps[3].conditional, true);
  const wire = settlementPlanPayload(plan);
  assert.equal((wire.ordered_steps as Record<string, unknown>[])[0].command_condition,
    "todo_deliverable_complete");
  assert.deepEqual(input.command_templates, {
    todo_claim: "ordinary claim",
    todo_completion: "ordinary completion", durable_writeback: "writeback",
    quota_spend: "spend", terminal_closeout: "terminal completion",
  });
});

test("canonical hard-lease guidance carries execution preparation without changing other modes", () => {
  const original = turnScopedCliSettlementPlan(input);
  for (const handoff_mode of [undefined, null, "soft_claim", "legacy"]) {
    assert.deepEqual(turnScopedCliSettlementPlan({...input, handoff_mode}), original);
  }
  const hard = turnScopedCliSettlementPlan({...input, handoff_mode: "hard_lease"});
  assert.match(hard.steps[0].precondition, /ordinary Todo claim: `ordinary claim`/);
  assert.match(hard.steps[0].command_template!, /--claim-operation-id '<original claim_operation_id>'/);
  assert.match(hard.steps[3].command_template!, /--claim-operation-id '<original claim_operation_id>'/);
  assert.deepEqual(hard.identity, original.identity);
  assert.deepEqual(hard.steps.slice(1, 3), original.steps.slice(1, 3));
  const explicit = turnScopedCliSettlementPlan({...input, handoff_mode: "hard_lease",
    completion_proof_supplied: true});
  assert.equal(explicit.steps[0].command_template, original.steps[0].command_template);
  assert.equal(explicit.steps[3].command_template, original.steps[3].command_template);
  assert.throws(() => turnScopedCliSettlementPlan({...input, handoff_mode: "hard_lease",
    command_templates: {...input.command_templates, todo_claim: ""}}), /must be a non-empty string/);
});

test("in-flight validation offers completion only after original deliverable acceptance", () => {
  const plan = turnScopedCliSettlementPlan({...input, delivery_boundary: "in_flight_continuation"});
  assert.equal(plan.steps[0].command_template, "ordinary completion");
  assert.equal(plan.steps[0].command_condition, "todo_deliverable_complete");
  assert.equal(plan.steps[0].conditional, undefined);
  assert.match(plan.steps[0].precondition, /unfinished Todo open with its original declaration/);
  assert.match(plan.steps[1].precondition, /same Turn; no new guard or binding/);
  assert.match(plan.steps[1].precondition, /^validation succeeded/);
  assert.match(plan.steps[1].precondition, /Route elimination needs evidence/);
  assert.match(plan.steps[1].precondition, /failure alone is not progress/);
  assert.match(plan.steps[1].precondition, /semantic_closeout.*new decision evidence.*fresh Vision\/path_delta/i);
  assert.match(plan.steps[1].precondition, /including continue\/no_change when retaining the route/);
  assert.match(
    plan.steps[1].precondition,
    /outcome_gap requires semantic_closeout.*blocker\/evidence IDs.*continuation checks/,
  );
  assert.equal(plan.steps[1].command_template, "writeback");
  assert.equal(plan.steps[2].command_template, "spend");
  assert.equal(plan.identity.turn_instance_id, "turn");
  assert.equal(plan.steps[3].conditional, true);
});

test("semantic feedback checkpoint is an exact variant of the current writeback, not another plan", () => {
  for (const delivery_boundary of [undefined, "in_flight_continuation"]) {
    const before = turnScopedCliSettlementPlan({...input, delivery_boundary});
    const checkpoint = "same bound writeback --delivery-boundary semantic_closeout --agent-vision-json <file>";
    const plan = turnScopedCliSettlementPlan({...input, delivery_boundary,
      command_templates: {...input.command_templates, semantic_closeout: checkpoint}});
    assert.deepEqual(plan.identity, before.identity);
    assert.equal(plan.steps.length, before.steps.length);
    for (const i of [0, 2, 3]) assert.deepEqual(plan.steps[i], before.steps[i]);
    assert.equal(plan.steps[1].command_template, before.steps[1].command_template);
    assert.equal(plan.steps[1].semantic_closeout_command_template, checkpoint);
    if (delivery_boundary === "in_flight_continuation") {
      assert.match(plan.steps[1].precondition,
        /Use command_template for ordinary in_flight_continuation without new decision evidence/);
    }
    assert.match(plan.steps[1].precondition,
      /Use semantic_closeout_command_template with --agent-vision-json for new decision evidence, route change or Todo completion/);
    assert.deepEqual(plan.steps[1].vision_authoring, visionAuthoringContract());
    const serialized = settlementPlanPayload(plan).ordered_steps as Record<string, unknown>[];
    assert.equal(serialized[1].semantic_closeout_command_template, checkpoint);
    assert.match(String(serialized[2].precondition), /exact original-identity durable writeback receipt/);
    assert.match(String(serialized[2].precondition), /that receipt qualifies.*fresh open-Todo semantic checkpoint/);
    assert.match(String(serialized[2].precondition), /does not waive terminal completion validation/);
    assert.match(String(serialized[2].precondition), /skip this step after typed_blocked_writeback_no_spend/);
    assert.match(visionAuthoringContract().continuation_review as string,
      /candidate usability alone is not completion.*full marginal cost/);
    assert.match(visionAuthoringContract().continuation_review as string,
      /useful authorized work.*preserve Stop, budget\/permission limits and genuine waits/);
  }
  assert.throws(() => turnScopedCliSettlementPlan({...input,
    command_templates: {...input.command_templates, semantic_closeout: ""}}), /must be a non-empty string/);
});

test("Todo-bound semantic planning shares its exact autonomous authoring contract", () => {
  const ordinary = turnScopedCliSettlementPlan(input);
  assert.deepEqual(turnScopedCliSettlementPlan({...input, autonomous_replan: false}), ordinary);
  const replan = turnScopedCliSettlementPlan({...input, autonomous_replan: true});
  assert.deepEqual(replan.steps[1].vision_authoring, visionAuthoringContract(true));
  assert.match(replan.steps[1].precondition, /Autonomous replan uses --delivery-boundary semantic_closeout/);
  assert.doesNotMatch(replan.steps[1].precondition, /outcome_progress may use in_flight_continuation/);
  assert.deepEqual(replan.identity, ordinary.identity);
  for (const i of [0, 2, 3]) assert.deepEqual(replan.steps[i], ordinary.steps[i]);
  for (const autonomous_replan of [null, "true", 1]) {
    assert.throws(() => turnScopedCliSettlementPlan({...input, autonomous_replan}), /must be a boolean/);
  }
});

test("autonomous replan never manufactures a Todo completion step", () => {
  const plan = turnScopedCliSettlementPlan({...input,
    identity: {goal_id: "goal", agent_id: "agent", replan_obligation_id: "replan", turn_instance_id: "turn"},
    command_templates: {durable_writeback: "writeback", quota_spend: "spend"},
  });
  assert.deepEqual(plan.steps.map(step => step.kind), ["validation", "durable_writeback", "quota_spend"]);
  assert.equal(plan.steps[0].command_template, undefined);
  assert.equal(plan.identity.binding_kind, "autonomous_replan");
  assert.match(plan.steps[1].precondition, /Autonomous replan uses --delivery-boundary semantic_closeout/);
  assert.ok(plan.steps.every(step => step.vision_authoring === undefined));
  assert.match(plan.steps[1].precondition, /^validation succeeded/);
  assert.match(plan.steps[1].precondition, /Route elimination needs evidence/);
  assert.match(plan.steps[1].precondition, /failure alone is not progress/);
  assert.match(
    plan.steps[1].precondition,
    /outcome_gap requires semantic_closeout.*blocker\/evidence IDs.*continuation checks/,
  );
  assert.equal(plan.steps[1].command_template, "writeback");
  assert.equal(plan.steps[2].command_template, "spend");
  assert.equal(plan.identity.turn_instance_id, "turn");
});

test("incomplete command facts or ambiguous identity fail closed", () => {
  for (const choices of [undefined, [], [""], [1]]) {
    assert.throws(() => turnScopedCliSettlementPlan({...input, delivery_batch_scale_choices: choices}),
      /must be an array of strings|must be a non-empty string/);
  }
  for (const key of ["todo_completion", "durable_writeback", "quota_spend", "terminal_closeout"]) {
    assert.throws(() => turnScopedCliSettlementPlan({...input,
      command_templates: {...input.command_templates, [key]: ""},
    }), /must be a non-empty string/);
  }
  assert.throws(() => turnScopedCliSettlementPlan({...input,
    identity: {...input.identity, replan_obligation_id: "replan"},
  }), /cannot bind both/);
});


test("material CLI and MCP retain authoring while in-flight CLI omits material closeout guidance", () => {
  for (const delivery_boundary of [undefined, "in_flight_continuation"]) {
    const wire = settlementPlanPayload(turnScopedCliSettlementPlan({...input, delivery_boundary}));
    const steps = wire.ordered_steps as Record<string, unknown>[];
    const material = delivery_boundary === undefined;
    assert.equal(steps.filter(step => step.vision_authoring).length, material ? 1 : 0);
    assert.deepEqual(steps[1].vision_authoring, material ? visionAuthoringContract() : undefined);
    const mcp = projectMcpInteraction({ok: true, normal_delivery_allowed: true,
      selected_todo: {todo_id: "todo"}, interaction_contract: {cli_channel: {settlement_plan: wire}}});
    const contract = mcp.interaction_contract as Record<string, Record<string, unknown>>;
    assert.equal(contract.cli_channel.settlement_plan, undefined);
    // MCP complete_task is material completion even when the CLI can continue in-flight.
    assert.deepEqual(contract.mcp_channel.vision_authoring, visionAuthoringContract());
    assert.match(visionAuthoringContract().authoring_hint as string, /original committed Turn writeback/);
  }
});

test("manual periodic writeback carries only the admitted Todo lease", () => {
  const plan = settlementPlanPayload(turnScopedCliSettlementPlan(input));
  const preparation = {schema_version: EXECUTION_PREPARATION_SCHEMA_VERSION, state: "ready",
    todo_id: "todo", agent_id: "agent", delivery_allowed: true, handoff_mode: "hard_lease",
    lease_proof: {idempotency_key: "turn", expected_version: 3}};
  const cli = {settlement_plan: plan, spend_after_validation: true, execution_preparation: preparation,
    next_cli_actions: ["review", "spend"], replan_settlement_contract: {
      settlement_binding: {kind: "todo", id: "todo"},
      semantic_obligation: {id: "due", discharge: "todo_bound_writeback"}}};
  const receipt = {status: "upgraded", closeout_required: true, turn_instance_id: "turn",
    settlement_identity: plan.identity, semantic_replan_obligation_id: "due"};
  const source = {goal_id: "goal", agent_identity: {agent_id: "agent"},
    selected_todo: {todo_id: "todo", task_class: "advancement_task"},
    should_run: true, effective_action: "normal_run", normal_delivery_allowed: true,
    interaction_contract: {agent_channel: {delivery_allowed: true}, cli_channel: cli},
    heartbeat_receipt: receipt, replan_action_packet: {obligation_id: "due"},
    autonomous_replan_obligation: {obligation_id: "due", triggers: [{kind: "periodic_review_due"}]}};
  const result = completeCliSettlementChannel(source);
  const proof = " --task-lease-idempotency-key=turn --task-lease-expected-version 3";
  assert.deepEqual(result.next_cli_actions, ["review" + proof, "spend"]);
  const projected = result.settlement_plan as typeof plan;
  assert.equal(projected.schema_version, plan.schema_version);
  assert.equal((projected.ordered_steps as Record<string, unknown>[])[1].command_template, "writeback" + proof);
  for (const changed of [
    {heartbeat_receipt: {...receipt, semantic_replan_obligation_id: "other"}},
    {autonomous_replan_obligation: {...source.autonomous_replan_obligation, trigger_count: 2}},
    {autonomous_replan_obligation: {obligation_id: "due", triggers: [{kind: "long_todo_chain"}]}},
    {normal_delivery_allowed: false},
  ]) assert.equal(completeCliSettlementChannel({...source, ...changed}), cli);
  for (const changed of [
    {next_cli_actions: ["review", "foreign spend"]},
    {execution_preparation: {...preparation, handoff_mode: "soft_claim"}},
    {execution_preparation: {...preparation, todo_id: "other"}},
  ]) {
    const channel = {...cli, ...changed};
    assert.equal(completeCliSettlementChannel({...source,
      interaction_contract: {...source.interaction_contract, cli_channel: channel}}), channel);
  }
});
