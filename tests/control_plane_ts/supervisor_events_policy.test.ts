import test from "node:test";
import assert from "node:assert/strict";

import {
  buildSupervisorEventProjection,
  evaluateSupervisorEventsPolicy,
  normalizeSupervisorReceipt,
  planSupervisorReceiptPrecheck,
  rejectInlineSecrets,
  renderSupervisorEventMarkdown,
} from "../../loopx/control_plane/agents/supervisor_events_policy.ts";

const VALID_OUTCOMES = ["executed", "rejected", "failed"];
const VALID_ROLLBACK_MODES = ["compensating_action", "not_reversible"];

const PROPOSAL_PAYLOAD = {
  decision: {
    decision_id: "inject-1",
    kind: "inject",
    target_agent_id: "agent-b",
    required_host_capabilities: ["session_message_injection"],
  },
};

test("normalizeSupervisorReceipt enforces capabilities, rollback boundary, and inline secret guard", () => {
  const receipt = normalizeSupervisorReceipt({
    raw: {
      receipt_id: "receipt-1",
      decision_id: "inject-1",
      adapter_id: "fixture-host",
      outcome: "executed",
      authority_ref: "owner:1",
      rollback_boundary: {
        mode: "compensating_action",
        ref: "policy:1",
        automatic: false,
      },
      evidence_refs: ["effect:1", "effect:1"],
      reason_codes: ["adapter-success"],
    },
    proposal: PROPOSAL_PAYLOAD,
    host_capabilities: ["session_message_injection"],
    valid_outcomes: VALID_OUTCOMES,
    valid_rollback_modes: VALID_ROLLBACK_MODES,
  });
  assert.equal(receipt.outcome, "executed");
  assert.equal(receipt.capability_match, true);
  assert.deepEqual(receipt.missing_capabilities, []);
  assert.deepEqual(receipt.evidence_refs, ["effect:1"]);

  assert.throws(
    () =>
      normalizeSupervisorReceipt({
        raw: {
          receipt_id: "receipt-2",
          decision_id: "inject-1",
          adapter_id: "fixture-host",
          outcome: "executed",
          authority_ref: "owner:1",
          rollback_boundary: { mode: "compensating_action", ref: "policy:1", automatic: false },
          evidence_refs: ["effect:1"],
          reason_codes: ["adapter-success"],
        },
        proposal: PROPOSAL_PAYLOAD,
        host_capabilities: [],
        valid_outcomes: VALID_OUTCOMES,
        valid_rollback_modes: VALID_ROLLBACK_MODES,
      }),
    /missing required host capabilities/,
  );

  assert.throws(
    () => rejectInlineSecrets({ message: "ak=must-not-be-recorded" }, "decision"),
    /inline credential/,
  );
});

test("planSupervisorReceiptPrecheck blocks duplicate executed receipts and missing proposals", () => {
  const proposalEvent = {
    event_id: "supervisor-proposal-inject-1",
    event_type: "supervisor.proposed",
    goal_id: "g-1",
    refs: { decision_id: "inject-1" },
    payload: PROPOSAL_PAYLOAD,
  };
  const executedEvent = {
    event_id: "supervisor-receipt-receipt-1",
    event_type: "supervisor.receipt_recorded",
    goal_id: "g-1",
    refs: { decision_id: "inject-1", receipt_id: "receipt-1" },
    payload: { receipt: { outcome: "executed" } },
  };

  assert.throws(
    () =>
      planSupervisorReceiptPrecheck({
        events: [],
        receipt: { decision_id: "inject-1" },
        valid_outcomes: VALID_OUTCOMES,
        valid_rollback_modes: VALID_ROLLBACK_MODES,
      }),
    /no recorded supervisor proposal/,
  );

  assert.throws(
    () =>
      planSupervisorReceiptPrecheck({
        events: [proposalEvent, executedEvent],
        receipt: {
          receipt_id: "receipt-2",
          decision_id: "inject-1",
          adapter_id: "fixture-host",
          outcome: "executed",
          authority_ref: "owner:1",
          rollback_boundary: { mode: "compensating_action", ref: "policy:1", automatic: false },
          evidence_refs: ["effect:1"],
          reason_codes: ["adapter-success"],
        },
        host_capabilities: ["session_message_injection"],
        valid_outcomes: VALID_OUTCOMES,
        valid_rollback_modes: VALID_ROLLBACK_MODES,
      }),
    /already has an executed receipt/,
  );
});

test("projection, orphan counting, and markdown rendering match Python parity", () => {
  const projection = buildSupervisorEventProjection({
    goal_id: "g-1",
    events: [
      {
        append_sequence: 2,
        event_id: "supervisor-receipt-r1",
        event_type: "supervisor.receipt_recorded",
        goal_id: "g-1",
        refs: { decision_id: "inject-1", receipt_id: "r1" },
        payload: { receipt: { outcome: "executed" } },
      },
      {
        append_sequence: 1,
        event_id: "supervisor-proposal-inject-1",
        event_type: "supervisor.proposed",
        goal_id: "g-1",
        recorded_at: "2026-10-01T00:00:00Z",
        refs: { decision_id: "inject-1" },
        payload: PROPOSAL_PAYLOAD,
      },
      {
        append_sequence: 3,
        event_id: "supervisor-receipt-orphan",
        event_type: "supervisor.receipt_recorded",
        goal_id: "g-1",
        refs: { decision_id: "missing-1", receipt_id: "r-orphan" },
        payload: { receipt: { outcome: "failed" } },
      },
    ],
  });
  assert.equal(projection.proposal_count, 1);
  assert.equal(projection.receipt_count, 2);
  assert.equal(projection.orphan_receipt_count, 1);
  const items = projection.items as Array<Record<string, unknown>>;
  assert.equal(items[0]?.execution_status, "executed");

  const md = renderSupervisorEventMarkdown({ payload: { ok: true, projection } });
  assert.match(md, /# LoopX Supervisor Events/);
  assert.match(md, /- `inject-1` kind=`inject` status=`executed`/);

  const errMd = renderSupervisorEventMarkdown({ payload: { ok: false, error: "boom" } });
  assert.match(errMd, /- ok: `False`/);
  assert.match(errMd, /- error: boom/);

  assert.throws(
    () => evaluateSupervisorEventsPolicy({ operation: "unknown_op" }),
    /unsupported supervisor events operation/,
  );
});
