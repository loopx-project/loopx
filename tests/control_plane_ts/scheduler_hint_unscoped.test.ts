import assert from "node:assert/strict";
import test from "node:test";

import { projectSchedulerHint } from "../../loopx/control_plane/scheduler/hint.ts";
import type { JsonObject } from "../../loopx/control_plane/runtime_decode.ts";

function buildHint(options: {
  context?: JsonObject;
  agentIdentity?: JsonObject;
  observedHostRrule?: string | null;
} = {}): JsonObject {
  const payload: JsonObject = {
    goal_id: "unscoped-goal",
    should_run: true,
    effective_action: "normal_run",
    recommended_action: "Advance the active work item.",
    heartbeat_recommendation: {
      recommended_mode: "normal_run",
      spend_policy: "spend once only after validation and durable writeback",
    },
    execution_obligation: {
      must_attempt_work: true,
      spend_policy: "spend once only after validation and durable writeback",
    },
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "normal_run",
      user_channel: { action_required: false, notify: "DONT_NOTIFY" },
      agent_channel: { must_attempt: true, delivery_allowed: true, quiet_noop_allowed: false },
      cli_channel: { next_cli_actions: [], spend_allowed_now: false },
    },
    ...(options.agentIdentity ? { agent_identity: options.agentIdentity } : {}),
  };
  const rawAgent = options.agentIdentity?.agent_id ?? null;
  const result = projectSchedulerHint({
    operation: "hint",
    payload,
    identity_json: {
      goal_id: JSON.stringify("unscoped-goal"),
      "agent_identity.agent_id": JSON.stringify(rawAgent),
      effective_action: JSON.stringify("normal_run"),
      "heartbeat_recommendation.recommended_mode": JSON.stringify("normal_run"),
      "interaction_contract.mode": JSON.stringify("normal_run"),
      recommended_action: JSON.stringify("Advance the active work item."),
    },
    timestamps: {},
    frontier_deadlines: [],
    scheduler_state: null,
    include_detail: true,
    current_time: "2026-12-14T04:30:00Z",
    generated_at: "2026-12-14T04:30:00Z",
    observed_host_rrule: options.observedHostRrule ?? null,
    arbitration: {
      disposition: "active_work",
      reason_code: "interaction_agent_attempt_required",
      mode: "normal_run",
      errors: [],
    },
    context: options.context ?? {
      valid: true,
      source: "runtime_profile:antigravity_app",
      host_surface: "antigravity_app",
      scheduler_owner: "host_automation",
      app_automation_applicability: "applicable",
    },
  });
  return result.hint as JsonObject;
}

test("unscoped goals without agent_id never require scheduler-ack on apply", () => {
  for (const agentIdentity of [undefined, { agent_id: null }, { agent_id: "   " }]) {
    const hint = buildHint({ agentIdentity });
    const app = hint.app_automation as JsonObject;
    const backoff = app.stateful_backoff as JsonObject;
    const phase = (hint.cold_path_detail as JsonObject).execution_phase as JsonObject;

    assert.equal(backoff.apply_needed, true);
    assert.equal(backoff.ack_needed, false);
    assert.equal(app.host_action, "update_current_heartbeat_rrule");
    assert.equal(app.host_action_contract, "automation_update_rrule_without_quota_scheduler_ack");
    assert.equal("ack_hint" in app, false);
    assert.equal("failure_hint" in app, false);
    assert.equal(phase.apply_needed, true);
    assert.equal(phase.ack_needed, false);
    assert.equal(phase.completed, false);
  }
});

test("unscoped goals with matching host rrule complete without requiring scheduler-ack", () => {
  const hint = buildHint({ observedHostRrule: "FREQ=MINUTELY;INTERVAL=3" });
  const app = hint.app_automation as JsonObject;
  const backoff = app.stateful_backoff as JsonObject;
  const phase = (hint.cold_path_detail as JsonObject).execution_phase as JsonObject;

  assert.equal(backoff.apply_needed, false);
  assert.equal(backoff.ack_needed, false);
  assert.equal(app.host_action, "none");
  assert.equal(app.host_action_contract, "skip_automation_update_when_apply_needed_false");
  assert.equal("ack_hint" in app, false);
  assert.equal(phase.apply_needed, false);
  assert.equal(phase.ack_needed, false);
  assert.equal(phase.completed, true);
});

test("agent-scoped goals retain scheduler-ack contract on apply and matching host rrule", () => {
  const applyHint = buildHint({ agentIdentity: { agent_id: "agent-a" } });
  const applyApp = applyHint.app_automation as JsonObject;
  const applyBackoff = applyApp.stateful_backoff as JsonObject;
  assert.equal(applyBackoff.apply_needed, true);
  assert.equal(applyBackoff.ack_needed, true);
  assert.equal(applyApp.host_action, "update_current_heartbeat_rrule");
  assert.equal(applyApp.host_action_contract, "automation_update_rrule_then_quota_scheduler_ack");
  assert.ok(applyApp.ack_hint);
  assert.ok(applyApp.failure_hint);

  const matchHint = buildHint({
    agentIdentity: { agent_id: "agent-a" },
    observedHostRrule: "FREQ=MINUTELY;INTERVAL=3",
  });
  const matchApp = matchHint.app_automation as JsonObject;
  const matchBackoff = matchApp.stateful_backoff as JsonObject;
  assert.equal(matchBackoff.apply_needed, false);
  assert.equal(matchBackoff.ack_needed, true);
  assert.equal(matchApp.host_action, "ack_observed_rrule_without_update");
  assert.equal(matchApp.host_action_contract, "quota_scheduler_ack_from_matching_host_observation");
  assert.ok(matchApp.ack_hint);
});

test("a Turn settles the same owner phase as Quota without planning another wake", () => {
  const context = {valid: true, source: "loopx_turn", host_surface: "generic_cli",
    codex_app_applicability: "not_applicable", scheduler_owner: "outer_controller", execution_mode: "isolated_headless"};
  const phase = (value: JsonObject) => projectSchedulerHint({operation: "turn_phase", context: value}).hint;
  for (const scheduler_owner of ["outer_controller", "agent_cli_loop", "none"]) {
    const current = {...context, scheduler_owner,
      execution_mode: scheduler_owner === "outer_controller" ? "isolated_headless" : "interactive"};
    const expected = buildHint({context: current}).execution_phase as JsonObject;
    assert.equal(expected.disposition, scheduler_owner + "_owned");
    assert.equal(expected.completed, true);
    assert.equal(expected.acknowledged, false);
    assert.deepEqual(phase(current), expected);
  }
  for (const change of [{valid: false}, {source: "explicit"}, {scheduler_owner: "host_automation"},
    {scheduler_owner: "goal_runtime"}, {scheduler_owner: null}, {scheduler_owner: ["outer_controller"]},
    {codex_app_applicability: "applicable"}, {app_automation_applicability: "applicable"}]) {
    assert.throws(() => phase({...context, ...change}), /validated non-App/);
  }
});
