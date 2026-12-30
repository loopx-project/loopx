import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
  SUBAGENT_RECONCILIATION_RESULT_SCHEMA,
  evaluateSubagentExecutionReconciliationPolicy,
} from "../../loopx/control_plane/turn_driver/subagent_execution_reconciliation_policy.ts";

function sampleReceipt(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema_version: "subagent_host_execution_receipt_v0",
    bundle_id: "bundle_1234567890abcdef",
    lane_id: "lane_1234567890abcdef",
    goal_id: "goal-demo",
    todo_id: "todo_alpha123",
    execution_kind: "ephemeral_child",
    runtime_id: "codex",
    worker_ref: "worker-1",
    source_state_ref: "state:v1",
    task_packet_digest: "sha256:abcdef0123456789",
    context_mode: "fresh",
    workspace_ref: "worktree:lane-1",
    status: "completed",
    effect_classes: ["held_workspace_write", "local_read", "local_read"],
    evidence_refs: ["ev:2", "ev:1", "ev:1"],
    raw_transcript_copied: false,
    ...overrides,
  };
}

test("normalize_receipts validates fields, trims Python whitespace, sorts/dedups refs, and fails closed", () => {
  const res = evaluateSubagentExecutionReconciliationPolicy({
    schema_version: SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
    operation: "normalize_receipts",
    value: [sampleReceipt({status: "\u00a0completed\u00a0", workspace_ref: ""})],
  });
  assert.equal(res.schema_version, SUBAGENT_RECONCILIATION_RESULT_SCHEMA);
  const receipts = res.receipts as Array<Record<string, unknown>>;
  assert.equal(receipts.length, 1);
  assert.equal(receipts[0]?.status, "completed");
  assert.equal(receipts[0]?.workspace_ref, null);
  assert.deepEqual(receipts[0]?.effect_classes, ["held_workspace_write", "local_read"]);
  assert.deepEqual(receipts[0]?.evidence_refs, ["ev:1", "ev:2"]);

  assert.throws(
    () =>
      evaluateSubagentExecutionReconciliationPolicy({
        schema_version: SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
        operation: "normalize_receipts",
        value: [sampleReceipt({raw_transcript_copied: true})],
      }),
    /raw_transcript_copied must be false/,
  );
  assert.throws(
    () =>
      evaluateSubagentExecutionReconciliationPolicy({
        schema_version: SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
        operation: "normalize_receipts",
        value: [sampleReceipt({extra_bad: 1})],
      }),
    /unsupported fields: extra_bad/,
  );
});

test("reconcile detects aligned, drifted, duplicate, and unadmitted orphaned receipts", () => {
  const topology = {
    bundle_id: "bundle_1234567890abcdef",
    goal_id: "goal-demo",
    source_state_ref: "state:v1",
    lanes: [
      {
        lane_id: "lane_1234567890abcdef",
        todo_id: "todo_alpha123",
        execution_kind: "ephemeral_child",
        task_packet_digest: "sha256:abcdef0123456789",
        expected_context_mode: "fresh",
        allowed_effect_classes: ["local_read", "held_workspace_write"],
        workspace_requirement: "independent_git_worktree",
        workspace_ref: "worktree:lane-1",
        fallback_actions: ["retry_fresh"],
      },
    ],
    pre_spawn_rejections: [],
  };

  const aligned = evaluateSubagentExecutionReconciliationPolicy({
    schema_version: SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
    operation: "reconcile",
    topology_present: true,
    topology,
    receipts: [sampleReceipt()],
  }).reconciliation as Record<string, unknown>;
  assert.equal(aligned.status, "reconciled");
  assert.equal((aligned.counts as Record<string, unknown>).aligned, 1);

  const drifted = evaluateSubagentExecutionReconciliationPolicy({
    schema_version: SUBAGENT_RECONCILIATION_REQUEST_SCHEMA,
    operation: "reconcile",
    topology_present: true,
    topology,
    receipts: [
      sampleReceipt({
        effect_classes: ["external_write"],
        evidence_refs: [],
        workspace_ref: "worktree:wrong",
      }),
      sampleReceipt({worker_ref: "worker-dup"}),
      sampleReceipt({lane_id: "lane_unadmitted", worker_ref: "worker-orphan"}),
    ],
  }).reconciliation as Record<string, unknown>;
  assert.equal(drifted.status, "drifted");
  const lanes = drifted.lanes as Array<Record<string, unknown>>;
  assert.deepEqual(lanes[0]?.reason_codes, [
    "aggregate_settlement_without_lane_evidence",
    "orphaned_worker_result",
    "side_effect_boundary_exceeded",
    "workspace_mismatch",
  ]);
  const orphans = drifted.orphaned_receipts as Array<Record<string, unknown>>;
  assert.equal(orphans.length, 2);
  assert.deepEqual(orphans[0]?.reason_codes, [
    "unadmitted_child_spawn",
    "orphaned_worker_result",
  ]);
  assert.deepEqual(orphans[1]?.reason_codes, ["orphaned_worker_result"]);

  assert.throws(
    () =>
      evaluateSubagentExecutionReconciliationPolicy({
        schema_version: "wrong",
        operation: "reconcile",
      }),
    EffectRuntimeRequestError,
  );
});
