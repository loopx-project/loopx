import assert from "node:assert/strict";
import test from "node:test";

import {
  SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION,
  SETTLEMENT_BINDING_KINDS,
  deriveWorkLaneObligationId,
  settlementIdentity,
  settlementIdentityFromPlan,
  settlementIdentityPayload,
  type JsonObject,
} from "../../loopx/control_plane/effect_program.ts";
import {
  heartbeatReceiptBinding,
  heartbeatReceiptFactFromEvent,
} from "../../loopx/control_plane/quota/heartbeat_receipt_identity.ts";
import { receiptBoundReplayPhase } from "../../loopx/control_plane/quota/settlement_phase.ts";
import { resolveSettlementWorkspaceRequirement } from "../../loopx/control_plane/quota/settlement_workspace_causality.ts";
import {
  completePlanningFacts,
  composeCompleteTurnDecision,
  workLaneObligationIdFromDecision,
} from "../../loopx/control_plane/quota/turn_envelope.ts";
import { turnSessionPlan } from "../../loopx/control_plane/turn_driver/session_binding.ts";

function baseWorkLaneDecision(overrides: {
  effective_action: "lark_inbox_reply_due" | "operator_inbox_material_review_due";
  lane: string;
  obligation: string;
  material_review_page_ref?: string;
  oldest_pending_age_seconds?: number;
  withSettlementPlan?: boolean;
  turn_instance_id?: string;
  overrideObligationId?: string;
}): JsonObject {
  const workLaneContract: JsonObject = {
    schema_version: "work_lane_contract_v1",
    lane: overrides.lane,
    obligation: overrides.obligation,
    must_attempt_work: true,
    priority_preemption: true,
    pending_count: 1,
    ...(overrides.oldest_pending_age_seconds !== undefined
      ? { oldest_pending_age_seconds: overrides.oldest_pending_age_seconds }
      : {}),
    ...(overrides.material_review_page_ref
      ? {
          material_review_page_ref: overrides.material_review_page_ref,
          material_review_count: 2,
        }
      : {}),
  };
  const decision: JsonObject = {
    ok: true,
    goal_id: "fixture-goal",
    agent_id: "fixture-agent",
    should_run: true,
    decision: "run",
    effective_action: overrides.effective_action,
    state: "active",
    normal_delivery_allowed: true,
    requires_user_action: false,
    agent_identity: { agent_id: "fixture-agent", registered: true },
    work_lane_contract: workLaneContract,
    goal_boundary: {
      schema_version: "goal_boundary_v0",
      handoff_mode: "advisory",
      capabilities: {
        lark_event_inbox: {
          enabled: true,
          binding: {
            status: "verified",
            binding_verified: true,
            config_available: true,
            digest_recorded: true,
          },
          urgency:
            overrides.effective_action === "operator_inbox_material_review_due"
              ? {
                  reply_due: false,
                  material_review_due: true,
                  material_review_count: 2,
                  material_review_page_ref: overrides.material_review_page_ref ?? null,
                }
              : {
                  reply_due: true,
                  material_review_due: false,
                  pending_count: 1,
                },
        },
      },
    },
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "normal_run",
      user_channel: {
        action_required: false,
        notify: "DONT_NOTIFY",
      },
      agent_channel: {
        must_attempt: true,
        delivery_allowed: true,
        quiet_noop_allowed: false,
        recommended_action: "Drain configured inbox work lane before ordinary work.",
      },
      cli_channel: {},
    },
    replan_action_packet: {
      schema_version: "replan_action_packet_v0",
      selected_obligation_id: null,
    },
    scheduler_hint: {
      schema_version: "quota_scheduler_hint_v0",
      execution_mode: "isolated-headless",
      scheduler_owner: "outer_controller",
    },
  };

  if (overrides.withSettlementPlan !== false) {
    const derived =
      overrides.overrideObligationId ??
      workLaneObligationIdFromDecision(decision);
    assert.ok(derived, "expected canonical work_lane_obligation_id");
    const identityPayload = settlementIdentityPayload({
      goal_id: "fixture-goal",
      agent_id: "fixture-agent",
      todo_id: null,
      turn_instance_id: overrides.turn_instance_id ?? "turn-wl-fixture01",
      work_lane_obligation_id: derived,
    });
    ((decision.interaction_contract as JsonObject).cli_channel as JsonObject).settlement_plan = {
      schema_version: "settlement_plan_v0",
      identity: identityPayload,
      ordered_steps: [],
    };
  }
  return decision;
}

test("settlementIdentity supports work_lane binding kind and rejects conflicts or malformed ids", () => {
  assert.ok(SETTLEMENT_BINDING_KINDS.includes("work_lane"));
  const obligationId = deriveWorkLaneObligationId({
    goal_id: "fixture-goal",
    agent_id: "fixture-agent",
    effective_action: "lark_inbox_reply_due",
    lane: "lark_event_inbox",
    obligation: "drain_lark_inbox_reply_due",
  });
  assert.match(obligationId, /^work_lane-[a-f0-9]{16}$/);

  const identity = settlementIdentity({
    goal_id: "fixture-goal",
    agent_id: "fixture-agent",
    todo_id: null,
    turn_instance_id: "turn-wl-01",
    work_lane_obligation_id: obligationId,
  });
  assert.equal(identity.binding_kind, "work_lane");
  assert.equal(identity.binding_id, obligationId);
  assert.equal(identity.todo_id, null);
  assert.equal(identity.work_lane_obligation_id, obligationId);
  assert.equal(
    identity.effect_id,
    `fixture-goal:fixture-agent:work_lane:${obligationId}:turn-wl-01`,
  );

  const wire = settlementIdentityPayload(identity);
  assert.equal(wire.schema_version, SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION);
  assert.equal(wire.binding_kind, "work_lane");
  assert.equal(wire.work_lane_obligation_id, obligationId);

  const roundTripped = settlementIdentityFromPlan({ settlement_plan: { identity: wire } });
  assert.equal(roundTripped.failure, null);
  assert.equal(roundTripped.value?.effect_id, identity.effect_id);

  assert.throws(
    () =>
      settlementIdentity({
        goal_id: "fixture-goal",
        agent_id: "fixture-agent",
        todo_id: "todo_123",
        turn_instance_id: "turn-wl-01",
        work_lane_obligation_id: obligationId,
      }),
    /requires one Todo, replan obligation, request subject or work lane obligation/,
  );

  assert.throws(
    () =>
      settlementIdentity({
        goal_id: "fixture-goal",
        agent_id: "fixture-agent",
        todo_id: null,
        turn_instance_id: "turn-wl-01",
        work_lane_obligation_id: "not-a-valid-work-lane-id",
      }),
    /work_lane_obligation_id must match/,
  );
});

test("workLaneObligationIdFromDecision is stable across volatile age fields and binds material_review_page_ref", () => {
  const replyEarly = baseWorkLaneDecision({
    effective_action: "lark_inbox_reply_due",
    lane: "lark_event_inbox",
    obligation: "drain_lark_inbox_reply_due",
    oldest_pending_age_seconds: 12,
    withSettlementPlan: false,
  });
  const replyLater = baseWorkLaneDecision({
    effective_action: "lark_inbox_reply_due",
    lane: "lark_event_inbox",
    obligation: "drain_lark_inbox_reply_due",
    oldest_pending_age_seconds: 999,
    withSettlementPlan: false,
  });
  assert.equal(
    workLaneObligationIdFromDecision(replyEarly),
    workLaneObligationIdFromDecision(replyLater),
  );

  const pageA = "sha256:" + "a".repeat(64);
  const pageB = "sha256:" + "b".repeat(64);
  const matA = baseWorkLaneDecision({
    effective_action: "operator_inbox_material_review_due",
    lane: "operator_inbox_material_review",
    obligation: "drain_operator_inbox_material_review_due",
    material_review_page_ref: pageA,
    withSettlementPlan: false,
  });
  const matB = baseWorkLaneDecision({
    effective_action: "operator_inbox_material_review_due",
    lane: "operator_inbox_material_review",
    obligation: "drain_operator_inbox_material_review_due",
    material_review_page_ref: pageB,
    withSettlementPlan: false,
  });
  assert.notEqual(
    workLaneObligationIdFromDecision(matA),
    workLaneObligationIdFromDecision(matB),
  );
});

test("completePlanningFacts admits signed work_lane decisions and fails closed on tampering or unbound material preview", () => {
  const replyDecision = baseWorkLaneDecision({
    effective_action: "lark_inbox_reply_due",
    lane: "lark_event_inbox",
    obligation: "drain_lark_inbox_reply_due",
  });
  const replyComposed = composeCompleteTurnDecision({
    payload: replyDecision,
    scheduler_execution_args: "",
  });
  const replyFacts = completePlanningFacts({
    payload: replyComposed,
    turn_instance_id: "turn-wl-fixture01",
  });
  assert.equal(replyFacts.route, "ready_for_host");
  assert.equal(replyFacts.scoped_identity_error, null);
  assert.equal(
    (replyFacts.scoped_settlement_identity as JsonObject).binding_kind,
    "work_lane",
  );

  const page = "sha256:" + "c".repeat(64);
  const materialDecision = baseWorkLaneDecision({
    effective_action: "operator_inbox_material_review_due",
    lane: "operator_inbox_material_review",
    obligation: "drain_operator_inbox_material_review_due",
    material_review_page_ref: page,
  });
  const materialFacts = completePlanningFacts({
    payload: composeCompleteTurnDecision({
      payload: materialDecision,
      scheduler_execution_args: "",
    }),
    turn_instance_id: "turn-wl-fixture01",
  });
  assert.equal(materialFacts.route, "ready_for_host");
  assert.equal(materialFacts.scoped_identity_error, null);
  assert.equal(
    (materialFacts.scoped_settlement_identity as JsonObject).binding_kind,
    "work_lane",
  );

  const tampered = baseWorkLaneDecision({
    effective_action: "lark_inbox_reply_due",
    lane: "lark_event_inbox",
    obligation: "drain_lark_inbox_reply_due",
    overrideObligationId: "work_lane-0123456789abcdef",
  });
  assert.throws(
    () =>
      completePlanningFacts({
        payload: composeCompleteTurnDecision({
          payload: tampered,
          scheduler_execution_args: "",
        }),
        turn_instance_id: "turn-wl-fixture01",
      }),
    /work lane settlement identity does not match/,
  );

  const mismatchedInstance = completePlanningFacts({
    payload: replyComposed,
    turn_instance_id: "turn-wl-different",
  });
  assert.match(
    String(mismatchedInstance.scoped_identity_error),
    /work lane settlement identity does not match/,
  );

  const bareMaterial = baseWorkLaneDecision({
    effective_action: "operator_inbox_material_review_due",
    lane: "operator_inbox_material_review",
    obligation: "drain_operator_inbox_material_review_due",
    material_review_page_ref: page,
    withSettlementPlan: false,
  });
  const previewFacts = completePlanningFacts({
    payload: composeCompleteTurnDecision({
      payload: bareMaterial,
      scheduler_execution_args: "",
    }),
    inspect_material: true,
  });
  assert.equal(previewFacts.route, "blocked");
  assert.equal(previewFacts.scoped_settlement_identity, null);
  assert.equal(
    (previewFacts.material_review_source as JsonObject).material_review_page_ref,
    page,
  );
});

test("turnSessionPlan accepts agent-scoped work_lane lineage and rejects missing lineage or todo scope without todo_id", () => {
  const obligationId = "work_lane-0123456789abcdef";
  const agentStart = turnSessionPlan({
    session_scope: "agent",
    iteration_context_policy: "resume",
    route: "ready_for_host",
    lineage: {
      goal_id: "fixture-goal",
      agent_id: "fixture-agent",
      todo_id: "",
      work_lane_obligation_id: obligationId,
      action_hash: "sha256:" + "1".repeat(64),
    },
    session_binding: {},
    binding_identity_text: { goal_id: "", agent_id: "", todo_id: "" },
  });
  assert.equal(agentStart.error, null);
  assert.equal(agentStart.session.action, "start_new");

  const missingLineage = turnSessionPlan({
    session_scope: "agent",
    iteration_context_policy: "resume",
    route: "ready_for_host",
    lineage: {
      goal_id: "fixture-goal",
      agent_id: "fixture-agent",
      todo_id: "",
      action_hash: "sha256:" + "1".repeat(64),
    },
    session_binding: {},
    binding_identity_text: { goal_id: "", agent_id: "", todo_id: "" },
  });
  assert.equal(missingLineage.session.action, "reject");
  assert.equal(missingLineage.session.binding_status, "missing_turn_lineage");

  const todoScopeWithoutTodo = turnSessionPlan({
    session_scope: "todo",
    iteration_context_policy: "resume",
    route: "ready_for_host",
    lineage: {
      goal_id: "fixture-goal",
      agent_id: "fixture-agent",
      todo_id: "",
      work_lane_obligation_id: obligationId,
      action_hash: "sha256:" + "1".repeat(64),
    },
    session_binding: {},
    binding_identity_text: { goal_id: "", agent_id: "", todo_id: "" },
  });
  assert.equal(todoScopeWithoutTodo.session.action, "reject");
  assert.equal(todoScopeWithoutTodo.session.binding_status, "missing_turn_lineage");
});

test("work_lane heartbeat receipt binding, workspace requirement, and replay phase settle cleanly", () => {
  const obligationId = "work_lane-abcdef0123456789";
  const expectedEffectId = `fixture-goal:fixture-agent:work_lane:${obligationId}:turn-wl-1`;
  const fact = heartbeatReceiptFactFromEvent({
    event_id: "evt_1",
    run_id: "turn-wl-1",
    details: {
      todo_id: "",
      replan_obligation_id: "",
      work_lane_obligation_id: obligationId,
      settlement_effect_id: expectedEffectId,
    },
  });
  const binding = heartbeatReceiptBinding("fixture-goal", "fixture-agent", fact);
  assert.deepEqual(binding, {
    binding_kind: "work_lane",
    binding_id: obligationId,
    settlement_effect_id: expectedEffectId,
    identity_key: `work_lane\u0000${obligationId}\u0000${expectedEffectId}`,
  });

  const wsReq = resolveSettlementWorkspaceRequirement(null, "work_lane");
  assert.equal(wsReq.requirement, "not_required");
  assert.equal(wsReq.reason, "work_lane_is_non_repository_control_plane_work");

  assert.equal(
    receiptBoundReplayPhase({
      binding_kind: "work_lane",
      completion_receipt_present: false,
      durable_writeback_present: false,
      quota_spend_present: false,
    }),
    "open",
  );
  assert.equal(
    receiptBoundReplayPhase({
      binding_kind: "work_lane",
      completion_receipt_present: false,
      durable_writeback_present: true,
      quota_spend_present: false,
    }),
    "settlement_pending",
  );
  assert.equal(
    receiptBoundReplayPhase({
      binding_kind: "work_lane",
      completion_receipt_present: false,
      durable_writeback_present: true,
      quota_spend_present: true,
    }),
    "settled",
  );
});
