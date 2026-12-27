import assert from "node:assert/strict";
import {mkdir, mkdtemp, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";

import {
  settlementIdentity,
  settlementIdentityPayload,
  type JsonObject,
} from "../../loopx/control_plane/effect_program.ts";
import {verifyReentrySettlement} from "../../loopx/control_plane/coordination/todo_terminal_reentry.ts";
import {
  QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
  readQuotaSettlementFromSnapshot,
  readQuotaSettlementSnapshot,
} from "../../loopx/control_plane/quota/settlement_readback.ts";
import {jsonObject} from "../../loopx/control_plane/runtime_decode.ts";
import type {CoordinationTodoTerminalLifecycleInput} from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";

const GOAL_ID = "reentry-goal";
const AGENT_ID = "agent-a";
const TODO_ID = "todo_historical_replan";
const TURN_ID = "2026-12-08T10:08:33Z";
const IDENTITY = settlementIdentity({
  goal_id: GOAL_ID,
  agent_id: AGENT_ID,
  todo_id: TODO_ID,
  turn_instance_id: TURN_ID,
});

function lifecycleInput(): CoordinationTodoTerminalLifecycleInput {
  return {
    goal_id: GOAL_ID,
    todo_id: TODO_ID,
    expected_role: "agent",
    command: "complete",
    operation_identity: {kind: "explicit", operation_id: "reentry-closeout"},
    actor_agent_id: AGENT_ID,
    registered_agents: [AGENT_ID],
    lifecycle_grants: [],
    authority_reason: null,
    decision_outcome: null,
    lease_idempotency_key: null,
    lease_expected_version: null,
    allow_user_gate_auto_acquire: false,
    requested_no_followup: true,
    requested_completion_turn_key: IDENTITY.effect_id,
    requested_completion_identity_source: "lifecycle_reentry",
    linked_successor_todo_ids: [],
    successor_intents: [],
    note: null,
    evidence: null,
    reason: null,
    clear_claim: false,
    validation_declaration: null,
    validation_receipt: null,
    completion_policy_request: null,
    dry_run: false,
    now: new Date("2026-12-08T14:00:00Z"),
  };
}

function baseSuccessorReplanGuard(extraDetails: JsonObject = {}, status = "successor_replan_required"): JsonObject {
  return {
    schema_version: "loopx_rollout_event_v0",
    event_id: "evt_guard_01",
    goal_id: GOAL_ID,
    event_kind: "quota_should_run",
    agent_id: AGENT_ID,
    run_id: TURN_ID,
    status,
    recorded_at: "2026-12-08T10:08:40Z",
    summary: "heartbeat quota receipt committed",
    details: {
      ok: true,
      should_run: true,
      must_attempt_work: true,
      delivery_allowed: false,
      closeout_required: false,
      quiet_noop_allowed: false,
      interaction_mode: "successor_replan_required",
      todo_id: TODO_ID,
      selected_todo_id: TODO_ID,
      turn_instance_id: TURN_ID,
      settlement_effect_id: IDENTITY.effect_id,
      ...extraDetails,
    },
  };
}

function baseCompletionEvent(overrides: JsonObject = {}, extraDetails: JsonObject = {}): JsonObject {
  return {
    schema_version: "loopx_rollout_event_v0",
    event_id: "evt_complete_01",
    goal_id: GOAL_ID,
    event_kind: "todo_complete",
    agent_id: AGENT_ID,
    todo_id: TODO_ID,
    run_id: TURN_ID,
    status: "done",
    recorded_at: "2026-12-08T10:12:54Z",
    summary: `todo complete recorded for ${TODO_ID}`,
    details: {
      command: "todo",
      todo_command: "complete",
      role: "agent",
      changed: true,
      no_followup: false,
      completion_continuation: "active_goal",
      settlement_effect_id: IDENTITY.effect_id,
      ...extraDetails,
    },
    ...overrides,
  };
}

async function writeRuntimeHistory(
  t: test.TestContext,
  events: readonly JsonObject[],
  runs: readonly JsonObject[] = [],
): Promise<string> {
  const root = await mkdtemp(join(tmpdir(), "loopx-reentry-settlement-"));
  t.after(async () => {
    await rm(root, {recursive: true, force: true});
  });
  const goalDir = join(root, "goals", GOAL_ID);
  await mkdir(join(goalDir, "runs"), {recursive: true});
  await writeFile(
    join(goalDir, "rollout-event-log.jsonl"),
    events.map(event => JSON.stringify(event)).join("\n") + (events.length > 0 ? "\n" : ""),
    "utf8",
  );
  if (runs.length > 0) {
    await writeFile(
      join(goalDir, "runs", "index.jsonl"),
      runs.map(run => JSON.stringify(run)).join("\n") + "\n",
      "utf8",
    );
  }
  return root;
}

test("verifyReentrySettlement accepts historical non-closeout successor_replan_required completion", async t => {
  const runtimeRoot = await writeRuntimeHistory(t, [
    baseSuccessorReplanGuard(),
    baseCompletionEvent(),
  ]);
  const resolved = await verifyReentrySettlement(runtimeRoot, lifecycleInput());
  assert.deepEqual(
    resolved,
    settlementIdentityPayload({
      goal_id: GOAL_ID,
      agent_id: AGENT_ID,
      todo_id: TODO_ID,
      turn_instance_id: TURN_ID,
    }),
  );

  // Before terminal_no_followup closeout, both settlement and terminal_settlement stay non-ok.
  const beforeSnapshot = await readQuotaSettlementSnapshot(runtimeRoot, GOAL_ID);
  const beforeReadback = readQuotaSettlementFromSnapshot({
    schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
    runtime_root: runtimeRoot,
    goal_id: GOAL_ID,
    agent_id: AGENT_ID,
    todo_id: TODO_ID,
    turn_instance_id: TURN_ID,
    infer_turn_instance_id: false,
    allow_unbound_binding: false,
  }, beforeSnapshot);
  assert.equal(jsonObject(jsonObject(beforeReadback.settlement)?.payload)?.ok, false);
  assert.equal(jsonObject(jsonObject(beforeReadback.terminal_settlement)?.payload)?.ok, false);

  // After terminal_no_followup closeout commits, terminal_settlement becomes ok
  // while ordinary settlement remains non-ok (never fabricating writeback/spend).
  const afterRoot = await writeRuntimeHistory(t, [
    baseSuccessorReplanGuard(),
    baseCompletionEvent(),
    baseCompletionEvent(
      {event_id: "evt_complete_closeout", status: "terminal_no_followup", recorded_at: "2026-12-08T14:00:01Z"},
      {no_followup: true, completion_continuation: "no_followup"},
    ),
  ]);
  const afterSnapshot = await readQuotaSettlementSnapshot(afterRoot, GOAL_ID);
  const afterReadback = readQuotaSettlementFromSnapshot({
    schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
    runtime_root: afterRoot,
    goal_id: GOAL_ID,
    agent_id: AGENT_ID,
    todo_id: TODO_ID,
    turn_instance_id: TURN_ID,
    infer_turn_instance_id: false,
    allow_unbound_binding: false,
  }, afterSnapshot);
  assert.equal(jsonObject(jsonObject(afterReadback.settlement)?.payload)?.ok, false);
  assert.equal(jsonObject(jsonObject(afterReadback.terminal_settlement)?.payload)?.ok, true);
});

test("verifyReentrySettlement still fails closed for delivery, requalified, dispatched, or incomplete turns", async t => {
  const counterexamples: Array<{name: string; events: JsonObject[]; runs?: JsonObject[]}> = [
    {
      name: "normal_run delivery turn without writeback or spend",
      events: [
        baseSuccessorReplanGuard(
          {delivery_allowed: true, closeout_required: true, interaction_mode: "bounded_delivery"},
          "normal_run",
        ),
        baseCompletionEvent(),
      ],
    },
    {
      name: "successor_replan turn later requalified to normal_run",
      events: [
        baseSuccessorReplanGuard(),
        {
          ...baseSuccessorReplanGuard(
            {delivery_allowed: true, closeout_required: true, interaction_mode: "bounded_delivery"},
            "normal_run",
          ),
          event_id: "evt_guard_02",
          recorded_at: "2026-12-08T10:09:00Z",
        },
        baseCompletionEvent(),
      ],
    },
    {
      name: "successor_replan turn with closeout_required=true",
      events: [
        baseSuccessorReplanGuard({closeout_required: true}),
        baseCompletionEvent(),
      ],
    },
    {
      name: "successor_replan turn with host_dispatch_turn_key",
      events: [
        baseSuccessorReplanGuard({host_dispatch_turn_key: "dispatch-turn-1"}),
        baseCompletionEvent(),
      ],
    },
    {
      name: "successor_replan turn without committed todo_complete receipt",
      events: [baseSuccessorReplanGuard()],
    },
    {
      name: "successor_replan turn with mismatched completion effect id",
      events: [
        baseSuccessorReplanGuard(),
        baseCompletionEvent({}, {settlement_effect_id: `${IDENTITY.effect_id}-other`}),
      ],
    },
    {
      name: "successor_replan turn with partial refresh_state writeback and no spend",
      events: [
        baseSuccessorReplanGuard(),
        baseCompletionEvent(),
        {
          schema_version: "loopx_rollout_event_v0",
          event_id: "evt_refresh_01",
          goal_id: GOAL_ID,
          event_kind: "refresh_state",
          agent_id: AGENT_ID,
          todo_id: TODO_ID,
          run_id: TURN_ID,
          status: "ok",
          recorded_at: "2026-12-08T10:13:00Z",
          summary: "refresh recorded",
          details: {settlement_effect_id: IDENTITY.effect_id},
        },
      ],
    },
  ];

  for (const variant of counterexamples) {
    const runtimeRoot = await writeRuntimeHistory(t, variant.events, variant.runs ?? []);
    await assert.rejects(
      verifyReentrySettlement(runtimeRoot, lifecycleInput()),
      /Lifecycle closeout requires matching writeback and quota spend receipts/,
      variant.name,
    );
  }
});

test("verifyReentrySettlement inspects prior same-turn quota_should_run receipts when latest guard is successor_replan_required", async t => {
  const laterGuard = (overrides: JsonObject = {}): JsonObject => ({
    ...baseSuccessorReplanGuard(),
    event_id: "evt_guard_02",
    recorded_at: "2026-12-08T10:09:00Z",
    ...overrides,
  });

  const priorAdmissionCounterexamples: Array<{name: string; events: JsonObject[]}> = [
    {
      name: "prior normal_run guard followed by successor_replan_required guard",
      events: [
        baseSuccessorReplanGuard(
          {delivery_allowed: true, closeout_required: true, interaction_mode: "bounded_delivery"},
          "normal_run",
        ),
        laterGuard(),
        baseCompletionEvent(),
      ],
    },
    {
      name: "prior delivery_allowed=true guard followed by successor_replan_required guard",
      events: [
        baseSuccessorReplanGuard({delivery_allowed: true}),
        laterGuard(),
        baseCompletionEvent(),
      ],
    },
    {
      name: "prior closeout_required=true guard followed by successor_replan_required guard",
      events: [
        baseSuccessorReplanGuard({closeout_required: true}),
        laterGuard(),
        baseCompletionEvent(),
      ],
    },
    {
      name: "prior host_dispatch_turn_key guard followed by successor_replan_required guard",
      events: [
        baseSuccessorReplanGuard({host_dispatch_turn_key: "dispatch-turn-1"}),
        laterGuard(),
        baseCompletionEvent(),
      ],
    },
    {
      name: "prior malformed quota_should_run guard without details followed by successor_replan_required guard",
      events: [
        {
          schema_version: "loopx_rollout_event_v0",
          event_id: "evt_guard_01",
          goal_id: GOAL_ID,
          event_kind: "quota_should_run",
          agent_id: AGENT_ID,
          run_id: TURN_ID,
          status: "successor_replan_required",
          recorded_at: "2026-12-08T10:08:40Z",
          summary: "malformed prior guard",
        },
        laterGuard(),
        baseCompletionEvent(),
      ],
    },
  ];

  for (const variant of priorAdmissionCounterexamples) {
    const runtimeRoot = await writeRuntimeHistory(t, variant.events);
    await assert.rejects(
      verifyReentrySettlement(runtimeRoot, lifecycleInput()),
      /Lifecycle closeout requires matching writeback and quota spend receipts/,
      variant.name,
    );

    // Parity with settlement readback even if a terminal_no_followup event exists.
    const withTerminalRoot = await writeRuntimeHistory(t, [
      ...variant.events,
      baseCompletionEvent(
        {event_id: "evt_complete_closeout", status: "terminal_no_followup", recorded_at: "2026-12-08T14:00:01Z"},
        {no_followup: true, completion_continuation: "no_followup"},
      ),
    ]);
    const snapshot = await readQuotaSettlementSnapshot(withTerminalRoot, GOAL_ID);
    const readback = readQuotaSettlementFromSnapshot({
      schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
      runtime_root: withTerminalRoot,
      goal_id: GOAL_ID,
      agent_id: AGENT_ID,
      todo_id: TODO_ID,
      turn_instance_id: TURN_ID,
      infer_turn_instance_id: false,
      allow_unbound_binding: false,
    }, snapshot);
    assert.equal(jsonObject(jsonObject(readback.terminal_settlement)?.payload)?.ok, false, variant.name);
  }

  // Positive control: a normal_run guard on a different turn or different agent must not block this turn.
  const otherTurnIdentity = settlementIdentity({
    goal_id: GOAL_ID,
    agent_id: AGENT_ID,
    todo_id: TODO_ID,
    turn_instance_id: "2026-12-08T09:00:00Z",
  });
  const otherAgentIdentity = settlementIdentity({
    goal_id: GOAL_ID,
    agent_id: "agent-b",
    todo_id: TODO_ID,
    turn_instance_id: TURN_ID,
  });
  const isolatedRoot = await writeRuntimeHistory(t, [
    {
      ...baseSuccessorReplanGuard(
        {
          delivery_allowed: true,
          closeout_required: true,
          interaction_mode: "bounded_delivery",
          turn_instance_id: otherTurnIdentity.turn_instance_id,
          settlement_effect_id: otherTurnIdentity.effect_id,
        },
        "normal_run",
      ),
      event_id: "evt_other_turn_guard",
      run_id: otherTurnIdentity.turn_instance_id,
    },
    {
      ...baseSuccessorReplanGuard(
        {
          delivery_allowed: true,
          closeout_required: true,
          interaction_mode: "bounded_delivery",
          settlement_effect_id: otherAgentIdentity.effect_id,
        },
        "normal_run",
      ),
      event_id: "evt_other_agent_guard",
      agent_id: "agent-b",
    },
    baseSuccessorReplanGuard(),
    baseCompletionEvent(),
  ]);
  const resolved = await verifyReentrySettlement(isolatedRoot, lifecycleInput());
  assert.deepEqual(
    resolved,
    settlementIdentityPayload({
      goal_id: GOAL_ID,
      agent_id: AGENT_ID,
      todo_id: TODO_ID,
      turn_instance_id: TURN_ID,
    }),
  );
});
