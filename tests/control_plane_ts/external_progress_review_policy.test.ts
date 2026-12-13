import assert from "node:assert/strict";
import test from "node:test";

import {
  EXTERNAL_PROGRESS_REVIEW_FRONTIER_PREFIX,
  EXTERNAL_PROGRESS_REVIEW_TRIGGER_KIND,
  EXTERNAL_PROGRESS_REVIEW_TRIGGER_SCHEMA_VERSION,
  evaluateExternalProgressReview,
  externalProgressReviewTrigger,
  indexProgressReviewReceipts,
} from "../../loopx/control_plane/work_items/external_progress_review_policy.ts";

test("indexProgressReviewReceipts orders same-identity recency and nulls conflicts", () => {
  const {byTurn, byKey} = indexProgressReviewReceipts([
    {
      sequence: 1,
      recorded_at: 100,
      evidence_id: "ev-1",
      run: {turn_instance_id: "turn-1", agent_id: "agent-a", todo_id: "todo_1"},
    },
    {
      sequence: 2,
      recorded_at: 200,
      evidence_id: "ev-1",
      run: {turn_instance_id: "turn-1", agent_id: "agent-a", todo_id: "todo_1"},
    },
    {
      sequence: 1,
      recorded_at: 100,
      evidence_id: "ev-conflict",
      run: {turn_instance_id: "turn-2", agent_id: "agent-a", todo_id: "todo_1"},
    },
    {
      sequence: 2,
      recorded_at: 200,
      evidence_id: "ev-conflict-2",
      run: {turn_instance_id: "turn-2", agent_id: "agent-b", todo_id: "todo_1"},
    },
    {
      sequence: 1,
      recorded_at: 100,
      evidence_id: "ev-fb",
      run: {generated_at: "2026-10-01T00:00:00Z", agent_id: "agent-a", todo_id: "todo_1"},
    },
  ]);

  assert.equal(byTurn.get("turn-1")?.sequence, 2);
  assert.equal(byTurn.get("turn-2"), null);
  assert.equal(byKey.size, 1);
});

test("externalProgressReviewTrigger detects drift streak across newer unevaluated rows and respects ack boundary", () => {
  const runs = [
    {generated_at: "2026-10-01T00:03:00Z", agent_id: "agent-a", todo_id: "todo_1", turn_instance_id: "t3"},
    {generated_at: "2026-10-01T00:02:00Z", agent_id: "agent-a", todo_id: "todo_1", turn_instance_id: "t2"},
    {generated_at: "2026-10-01T00:01:00Z", agent_id: "agent-a", todo_id: "todo_1", turn_instance_id: "t1"},
  ];
  const receipts = [
    {
      sequence: 3,
      recorded_at: 300,
      status: "not_evaluated",
      reason: "pending_evaluation",
      evidence_id: "ev-3",
      receipt_id: "rcpt-3",
      run: {turn_instance_id: "t3", agent_id: "agent-a", todo_id: "todo_1"},
    },
    {
      sequence: 2,
      recorded_at: 200,
      status: "completed",
      contract_revision: "rev-1",
      drift_signal: {noul: true},
      evidence_id: "ev-2",
      receipt_id: "rcpt-2",
      run: {turn_instance_id: "t2", agent_id: "agent-a", todo_id: "todo_1"},
    },
    {
      sequence: 1,
      recorded_at: 100,
      status: "completed",
      contract_revision: "rev-1",
      drift_signal: {noul: true},
      evidence_id: "ev-1",
      receipt_id: "rcpt-1",
      run: {turn_instance_id: "t1", agent_id: "agent-a", todo_id: "todo_1"},
    },
  ];
  const observations = [
    {fingerprint: "fp-3", result_class: "unchanged"},
    {fingerprint: "fp-2", result_class: "unchanged"},
    {fingerprint: "fp-1", result_class: "unchanged"},
  ];

  const trigger = externalProgressReviewTrigger({
    newest_first_runs: runs,
    receipts,
    agent_id: "agent-a",
    threshold: 2,
    signal: "noul",
    contract_revision: "rev-1",
    ack_recorded_flags: [false, false, false],
    progress_observations: observations,
    neutral_classifications: [],
    allowed_signals: ["noul", "choice"],
    pending_reason: "pending_evaluation",
  });
  assert.ok(trigger);
  assert.equal(trigger.kind, EXTERNAL_PROGRESS_REVIEW_TRIGGER_KIND);
  assert.equal(trigger.schema_version, EXTERNAL_PROGRESS_REVIEW_TRIGGER_SCHEMA_VERSION);
  assert.equal(trigger.consecutive_drift, 2);
  assert.equal(trigger.frontier_identity, `${EXTERNAL_PROGRESS_REVIEW_FRONTIER_PREFIX}ev-2`);
  assert.equal((trigger.unevaluated_transitions as Record<string, unknown>).newer_than_latest_drift, 1);
  assert.equal(trigger.progress_fingerprint, "fp-3");

  const routed = evaluateExternalProgressReview({
    operation: "trigger",
    newest_first_runs: runs,
    receipts,
    agent_id: "agent-a",
    threshold: 2,
    signal: "noul",
    contract_revision: "rev-1",
    ack_recorded_flags: [false, true, false],
    progress_observations: observations,
    neutral_classifications: [],
    allowed_signals: ["noul", "choice"],
    pending_reason: "pending_evaluation",
  });
  assert.equal(routed.trigger, null);
});
