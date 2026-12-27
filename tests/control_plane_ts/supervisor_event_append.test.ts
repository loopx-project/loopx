import assert from "node:assert/strict";
import test from "node:test";
import {planSupervisorEventAppend as plan} from "../../loopx/control_plane/agents/supervisor_event_append.ts";
const event = {event_id: "receipt-1", fingerprint: "a".repeat(64)};
const request = {schema_version: "loopx_supervisor_event_append_plan_v0", last_sequence: 7,
  existing: null, event};
test("one new receipt advances the sequence; replay preserves the original slot", () => {
  assert.deepEqual(plan(request), {status: "planned", kind: "append", append_sequence: 8});
  assert.deepEqual(plan({...request, existing: {...event, append_sequence: 3}}),
    {status: "planned", kind: "replay", append_sequence: 3});
});
test("changed content for an existing id is rejected", () => {
  assert.equal(plan({...request, existing: {...event, fingerprint: "b".repeat(64),
    append_sequence: 3}}).reason_code, "event_id_conflict");
});
test("sequence exhaustion rejects new writes but permits replay", () => {
  const full = {...request, last_sequence: Number.MAX_SAFE_INTEGER};
  assert.equal(plan(full).reason_code, "event_sequence_exhausted");
  assert.equal(plan({...full, existing: {...event, append_sequence: 3}}).kind, "replay");
  for (const last_sequence of [true, -1, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
    assert.throws(() => plan({...request, last_sequence}));
  }
});
test("stored identities must refer to the requested event and a real sequence", () => {
  for (const existing of [{...event, append_sequence: 8}, {...event, append_sequence: 0},
    {...event, event_id: "other", append_sequence: 3}]) assert.throws(() => plan({...request, existing}));
});

import {evaluateSupervisorPolicy} from "../../loopx/control_plane/agents/supervisor_policy.ts";

test("log receipts rely on host evidence, and a replay cannot overwrite a later result", () => {
  const context = {operation: "event_log", goal_id: "sample", recorded_at: "2026-10-01", events: []};
  const decision = {decision_id: "d1", kind: "inject", target_agent_id: "peer", message: "Check evidence",
    reason_codes: ["check"], evidence_refs: ["work:1"]};
  const proposal = evaluateSupervisorPolicy({...context, action: "propose", decision,
    supervisor: {agent_id: "lead", supervised_agents: ["peer"]}});
  const receipt = {decision_id: "d1", receipt_id: "r1", adapter_id: "adapter", outcome: "rejected",
    evidence_refs: ["host:1"], reason_codes: ["check"]};
  const request = {...context, action: "receipt", events: [proposal.event], receipt};
  const refusal = evaluateSupervisorPolicy(request);
  const executed = {...receipt, receipt_id: "r2", outcome: "executed", authority_ref: "owner:1",
    capabilities: ["session_message_injection"],
    rollback_boundary: {mode: "not_reversible", automatic: false, ref: "guard:1"}};
  const attempt = {...request, receipt: executed, events: [...request.events, refusal.event]};
  assert.throws(() => evaluateSupervisorPolicy(attempt), /missing required host capabilities/);
  const success = evaluateSupervisorPolicy({...attempt, host_capabilities: executed.capabilities});
  const events = [...attempt.events, success.event];
  const replay = evaluateSupervisorPolicy({...request, events, recorded_at: "2026-10-02"});
  assert.deepEqual(replay.event, refusal.event);
  assert.deepEqual(replay.projection, success.projection);
  assert.deepEqual(evaluateSupervisorPolicy({...context, events, action: "list"}).projection, success.projection);
  assert.throws(() => evaluateSupervisorPolicy({...request, events, goal_id: "other"}), /Goal/);
});
