import assert from "node:assert/strict";
import test from "node:test";

import {
  COMPLETE_TURN_DECISION_VERSION,
  COMPLETE_TURN_HASH_CODEC,
  completeSourceHash,
} from "../../loopx/control_plane/quota/turn_envelope_codec.ts";
import { controllerRequest } from "../../loopx/control_plane/turn_driver/loop_controller.ts";
import type { JsonObject } from "../../loopx/control_plane/runtime_decode.ts";

function signDecision(source: JsonObject): JsonObject {
  const unsignedBinding: JsonObject = {
    hash_codec: COMPLETE_TURN_HASH_CODEC,
    source_decision_hash: completeSourceHash(source),
    scheduler_execution_args: "",
  };
  const content: JsonObject = {
    ...source,
    schema_version: COMPLETE_TURN_DECISION_VERSION,
    contract_binding: unsignedBinding,
  };
  return {
    ...content,
    contract_binding: { ...unsignedBinding, content_hash: completeSourceHash(content) },
  };
}

function buildStopCase(overrides: JsonObject = {}) {
  const identity = {
    goal_id: "demo-goal",
    agent_id: "worker-a",
    todo_id: "todo_111111111111",
  };
  const turnKey = "sha256:" + "a".repeat(64);
  const receipt: JsonObject = {
    ok: true,
    schema_version: "loopx_turn_receipt_validation_v0",
    turn_key: turnKey,
    lineage: identity,
    settlement_effect_id: "eff-stop-1",
    result_kind: "wait",
    completed_phases: ["host_execute", "typed_result", "validation"],
    failed_phase: null,
    status: "stopped",
    next_phase: null,
    commit_eligibility: {
      writeback: false,
      quota_spend: false,
      scheduler_ack: false,
    },
    errors: [],
  };
  const execution: JsonObject = {
    ok: true,
    schema_version: "loopx_turn_execution_v0",
    mode: "run_once",
    execution_mode: "isolated-headless",
    dry_run: false,
    replayed: false,
    resume_turn_key: turnKey,
    status: "stopped",
    result_kind: "wait",
    receipt,
    validation: {
      ok: true,
      status: "not_required",
      validator_kind: "stop_result",
    },
    effects: {
      host_invoked: true,
      state_written: true,
      quota_spent: false,
      scheduler_acknowledged: false,
    },
    quota_slot_spend_count: 0,
    stop_writeback: {
      ok: true,
      changed: true,
      status: "resume_when_written",
      todo_id: identity.todo_id,
      resume_when: "pr_merged:owner/repo#42",
    },
    ...overrides,
  };
  const decision = signDecision({
    ok: true,
    goal_id: identity.goal_id,
    agent_id: identity.agent_id,
    agent_identity: { agent_id: identity.agent_id },
    should_run: true,
    effective_action: "normal_run",
    selected_todo: {
      todo_id: identity.todo_id,
      claimed_by: identity.agent_id,
      status: "open",
      task_class: "advancement_task",
    },
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "normal_run",
      agent_channel: {
        must_attempt: true,
        delivery_allowed: true,
        quiet_noop_allowed: false,
        primary_action: "execute selected todo",
      },
      cli_channel: {
        spend_allowed_now: false,
        spend_after_validation: true,
        spend_policy: "validate_before_spend",
        next_cli_actions: [],
      },
      user_channel: { action_required: false, notify: "DONT_NOTIFY" },
    },
    scheduler_hint: {
      action: "run_now",
      execution_context: { valid: true, scheduler_owner: "outer_controller" },
    },
    automation_cadence_readback: {
      goal_id: identity.goal_id,
      agent_id: identity.agent_id,
      min_interval_minutes: 3,
      configuration_revision: 1,
      automation_id: null,
      eligibility: {
        state: "eligible",
        reason: "owner_minimum_interval",
        eligible_now: true,
        next_eligible_at_ms: null,
      },
    },
  });
  return { identity, execution, decision };
}

test("unspentStop accepts wait and user_action_required turns with verified stop_writeback", () => {
  for (const kind of ["wait", "user_action_required"] as const) {
    const base = buildStopCase();
    const { identity, execution } = buildStopCase({
      result_kind: kind,
      receipt: {
        ...(base.execution.receipt as JsonObject),
        result_kind: kind,
      },
    });
    const reply = controllerRequest({
      operation: "progress_history",
      executions: [execution],
      budget: { lineage: identity, max_turns: "2", completed_turns: "1" },
    });
    assert.equal(reply.ok, true);
    assert.equal(((reply.value as JsonObject).latest as JsonObject[]).length, 1);
  }
});

test("unspentStop rejects state_written=true when stop_writeback is missing, failed, or mismatched", () => {
  const badCases: JsonObject[] = [
    { stop_writeback: null },
    {
      stop_writeback: {
        ok: false,
        changed: false,
        todo_id: "todo_111111111111",
        resume_when: "pr_merged:owner/repo#42",
      },
    },
    {
      stop_writeback: {
        ok: true,
        changed: true,
        todo_id: "todo_other_999999",
        resume_when: "pr_merged:owner/repo#42",
      },
    },
    {
      stop_writeback: {
        ok: true,
        changed: true,
        todo_id: "todo_111111111111",
        resume_when: "",
      },
    },
  ];
  for (const bad of badCases) {
    const { identity, execution } = buildStopCase(bad);
    const reply = controllerRequest({
      operation: "progress_history",
      executions: [execution],
      budget: { lineage: identity, max_turns: "2", completed_turns: "1" },
    });
    assert.equal(reply.ok, false);
  }
});
