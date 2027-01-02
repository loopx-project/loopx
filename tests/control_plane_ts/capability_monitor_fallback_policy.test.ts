import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA,
  CAPABILITY_MONITOR_FALLBACK_RESULT_SCHEMA,
  evaluateCapabilityMonitorFallbackPolicy,
} from "../../loopx/control_plane/work_items/capability_monitor_fallback_policy.ts";

test("selects due_monitor_attempt when due monitors exist under capability skip", () => {
  const res = evaluateCapabilityMonitorFallbackPolicy({
    schema_version: CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA,
    operation: "build_fallback_contract",
    capability_gate_action: "skip",
    work_lane_schema_version: "work_lane_contract_v0",
    fallback_schema_version: "capability_skip_monitor_fallback_v0",
    blocked_candidate_classes: ["advancement_task", "continuous_monitor"],
    monitor_open_count: 2,
    monitor_due_count: "2",
    monitor_due_items_count: 2,
    first_due_todo_id: "todo_mon_1",
    first_due_next_due_at: "2026-12-30T00:00:00Z",
    monitor_schedule_gap_count: 1,
    monitor_schedule_gap_items_count: 1,
    first_gap_todo_id: "todo_gap_1",
  });
  assert.equal(res.schema_version, CAPABILITY_MONITOR_FALLBACK_RESULT_SCHEMA);
  assert.equal(res.matched, true);
  assert.equal(res.mode, "due_monitor_attempt");
  const contract = res.contract as Record<string, unknown>;
  const fallback = res.fallback as Record<string, unknown>;
  assert.equal(contract.obligation, "attempt_due_monitor");
  assert.equal(contract.must_attempt_work, true);
  assert.equal(contract.monitor_due_count, 2);
  assert.equal(contract.selected_todo_id, "todo_mon_1");
  assert.deepEqual(contract.reason_codes, [
    "advancement_unavailable_by_capability",
    "monitor_due",
  ]);
  assert.equal(fallback.mode, "due_monitor_attempt");
  assert.equal(fallback.blocked_advancement_count, 1);
  assert.equal(fallback.blocked_due_monitor_count, 1);
  assert.match(String(fallback.reason), /advancement and due-monitor/);
});

test("selects schedule_metadata_repair and quiet_wait fallbacks accurately", () => {
  const gapRes = evaluateCapabilityMonitorFallbackPolicy({
    schema_version: CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA,
    operation: "build_fallback_contract",
    capability_gate_action: "skip",
    work_lane_schema_version: "work_lane_contract_v0",
    fallback_schema_version: "capability_skip_monitor_fallback_v0",
    blocked_candidate_classes: ["continuous_monitor"],
    monitor_open_count: 1,
    monitor_due_count: 0,
    monitor_due_items_count: 0,
    first_due_todo_id: null,
    first_due_next_due_at: null,
    monitor_schedule_gap_count: 1,
    monitor_schedule_gap_items_count: 1,
    first_gap_todo_id: "todo_gap_1",
  });
  assert.equal(gapRes.mode, "monitor_schedule_metadata_repair");
  const gapContract = gapRes.contract as Record<string, unknown>;
  assert.equal(gapContract.lane, "advancement_task");
  assert.equal(gapContract.obligation, "repair_monitor_schedule_metadata");
  assert.deepEqual(gapContract.reason_codes, [
    "due_monitor_unavailable_by_capability",
    "monitor_schedule_metadata_gap",
  ]);

  const quietRes = evaluateCapabilityMonitorFallbackPolicy({
    schema_version: CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA,
    operation: "build_fallback_contract",
    capability_gate_action: "skip",
    work_lane_schema_version: "work_lane_contract_v0",
    fallback_schema_version: "capability_skip_monitor_fallback_v0",
    blocked_candidate_classes: ["advancement_task"],
    monitor_open_count: 3,
    monitor_due_count: "not-an-int",
    monitor_due_items_count: 0,
    first_due_todo_id: null,
    first_due_next_due_at: null,
    monitor_schedule_gap_count: 0,
    monitor_schedule_gap_items_count: 0,
    first_gap_todo_id: null,
  });
  assert.equal(quietRes.mode, "monitor_quiet_wait");
  const quietContract = quietRes.contract as Record<string, unknown>;
  assert.equal(quietContract.must_attempt_work, false);
  assert.equal(quietContract.monitor_open_count, 3);
  assert.deepEqual(quietContract.reason_codes, [
    "advancement_unavailable_by_capability",
    "monitor_todo_present",
  ]);
});

test("returns unmatched for non-skip or empty monitors and fails closed on invalid schema", () => {
  const unmatched = evaluateCapabilityMonitorFallbackPolicy({
    schema_version: CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA,
    operation: "build_fallback_contract",
    capability_gate_action: "allow",
    monitor_open_count: 2,
  });
  assert.equal(unmatched.matched, false);
  assert.equal(unmatched.contract, null);

  assert.throws(
    () =>
      evaluateCapabilityMonitorFallbackPolicy({
        schema_version: "bad_schema",
        operation: "build_fallback_contract",
      }),
    EffectRuntimeRequestError,
  );
});
