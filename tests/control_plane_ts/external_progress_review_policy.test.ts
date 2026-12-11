import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {evaluateExternalProgressReviewPolicy} from "../../loopx/control_plane/work_items/external_progress_review_policy.ts";

function makeRun(
  sequence: number,
  options: {
    readonly agent?: string;
    readonly todo?: string;
    readonly turn?: string | null;
    readonly ack?: boolean;
    readonly fingerprint?: string | null;
  } = {},
) {
  const agent = options.agent ?? "worker";
  const fp = options.fingerprint === undefined ? `fp-${sequence}` : options.fingerprint;
  return {
    generated_at: `2026-09-21T00:00:0${sequence}Z`,
    agent_id: agent,
    todo_id: options.todo ?? "",
    classification: "bounded_delivery",
    turn_instance_id: options.turn ?? null,
    settlement_identity: null,
    ack_recorded: options.ack === true,
    progress_observation: fp
      ? {
          schema_version: "typed_progress_observation_v0",
          result_class: "advanced",
          hypothesis_id: `hypothesis-${sequence}`,
          fingerprint: fp,
        }
      : null,
  };
}

function makeReceipt(
  sequence: number,
  options: {
    readonly turn?: string | null;
    readonly agent?: string;
    readonly todo?: string;
    readonly status?: string;
    readonly reason?: string | null;
    readonly noul?: boolean | null;
    readonly recordedAt?: number;
    readonly evidenceId?: string;
    readonly contract?: string;
  } = {},
) {
  return {
    receipt_id: `rec-${sequence}`,
    evidence_id: options.evidenceId ?? `ev-${sequence}`,
    contract_revision: options.contract ?? "rev-1",
    sequence,
    recorded_at: options.recordedAt ?? sequence,
    status: options.status ?? "completed",
    reason: options.reason ?? null,
    run: {
      turn_instance_id: options.turn ?? null,
      generated_at: `2026-09-21T00:00:0${sequence}Z`,
      agent_id: options.agent ?? "worker",
      todo_id: options.todo ?? "",
    },
    judgments: {choice: null, noul: null},
    drift_signal: {noul: options.noul === undefined ? true : options.noul, choice: false},
  };
}

test("index_receipts orders by recorded_at clock and nulls conflicting turn or fallback keys", () => {
  const result = evaluateExternalProgressReviewPolicy({
    action: "index_receipts",
    receipts: [
      makeReceipt(9, {turn: "t2", noul: false, recordedAt: 10}),
      makeReceipt(0, {turn: "t2", noul: true, recordedAt: 20}),
      makeReceipt(1, {turn: "t-conflict", agent: "worker"}),
      makeReceipt(2, {turn: "t-conflict", agent: "peer"}),
      makeReceipt(3, {evidenceId: "ev-a"}),
      makeReceipt(4, {evidenceId: "ev-b", recordedAt: 99}),
    ],
  });
  const byTurn = result.by_turn_indices as Record<string, number | null>;
  assert.equal(byTurn.t2, 1);
  assert.equal(byTurn["t-conflict"], null);
  const byKey = result.by_key_entries as Array<{key: string[]; index: number | null}>;
  assert.equal(byKey.length, 2);
  assert.deepEqual(
    byKey.map((entry) => entry.index),
    [4, 5],
  );

  const fallbackConflict = evaluateExternalProgressReviewPolicy({
    action: "index_receipts",
    receipts: [
      makeReceipt(3, {evidenceId: "ev-a"}),
      {...makeReceipt(4, {evidenceId: "ev-b"}), run: {generated_at: "2026-09-21T00:00:03Z", agent_id: "worker", todo_id: ""}},
    ],
  });
  const fallbackEntries = fallbackConflict.by_key_entries as Array<{key: string[]; index: number | null}>;
  assert.equal(fallbackEntries[0].index, null);
});

test("evaluate_trigger preserves formed drift streak across newer unevaluated rows and ends on condition_not_met", () => {
  const runs = [makeRun(3, {turn: "t3"}), makeRun(2, {turn: "t2"}), makeRun(1, {turn: "t1"})];
  const pendingReceipt = makeReceipt(3, {
    turn: "t3",
    status: "not_evaluated",
    reason: "pending_evaluation",
    noul: null,
  });
  const streakReceipts = [makeReceipt(2, {turn: "t2"}), makeReceipt(1, {turn: "t1"})];

  const openResult = evaluateExternalProgressReviewPolicy({
    action: "evaluate_trigger",
    runs,
    receipts: [pendingReceipt, ...streakReceipts],
    agent_id: "worker",
    threshold: 2,
    signal: "noul",
    contract_revision: "rev-1",
    neutral_classifications: [],
  });
  const trigger = openResult.trigger as Record<string, unknown>;
  assert.ok(trigger);
  assert.equal(trigger.run_count, 2);
  assert.equal(trigger.consecutive_drift, 2);
  assert.equal(trigger.frontier_identity, "progress_review:ev-2");
  assert.deepEqual(trigger.unevaluated_transitions, {
    total: 1,
    newer_than_latest_drift: 1,
    by_reason: {pending: 1},
  });

  const clearedResult = evaluateExternalProgressReviewPolicy({
    action: "evaluate_trigger",
    runs,
    receipts: [makeReceipt(3, {turn: "t3", noul: false}), ...streakReceipts],
    agent_id: "worker",
    threshold: 2,
    signal: "noul",
    contract_revision: "rev-1",
    neutral_classifications: [],
  });
  assert.equal(clearedResult.trigger, null);
});

test("evaluate_trigger deduplicates same-turn retries while preserving retry observations and hardens malformed threshold", () => {
  const retryRuns = [
    makeRun(3, {turn: "t2", fingerprint: null}),
    makeRun(2, {turn: "t2", fingerprint: "fp-2"}),
    makeRun(1, {turn: "t1", fingerprint: "fp-1"}),
  ];
  const result = evaluateExternalProgressReviewPolicy({
    action: "evaluate_trigger",
    runs: retryRuns,
    receipts: [makeReceipt(2, {turn: "t2"}), makeReceipt(1, {turn: "t1"})],
    agent_id: "worker",
    policy: {
      mode: "assist",
      drift_threshold: true,
      signal: "noul",
      contract_revision: "rev-1",
    },
    neutral_classifications: [],
  });
  const trigger = result.trigger as Record<string, unknown>;
  assert.ok(trigger);
  assert.equal(trigger.run_count, 2);
  assert.equal(trigger.threshold, 2);
  assert.equal((trigger.progress_window as Array<unknown>).length, 2);
});

test("evaluateExternalProgressReviewPolicy rejects unsupported action and invalid payload", () => {
  assert.throws(
    () => evaluateExternalProgressReviewPolicy({action: "unknown"}),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () => evaluateExternalProgressReviewPolicy({action: "index_receipts", receipts: "bad"}),
    EffectRuntimeRequestError,
  );
});
