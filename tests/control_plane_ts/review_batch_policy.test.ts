import test from "node:test";
import assert from "node:assert/strict";

import {
  REVIEW_BATCH_DECISION_RECEIPT_SCHEMA,
  REVIEW_BATCH_DECISIONS_SCHEMA,
  REVIEW_BATCH_REQUEST_SCHEMA,
  REVIEW_BATCH_SCHEMA,
  bindReviewBatchDecisions,
  buildReviewBatch,
  evaluateReviewBatchPolicy,
} from "../../loopx/control_plane/handoff/review_batch_policy.ts";

function sampleRequest() {
  return {
    schema_version: REVIEW_BATCH_REQUEST_SCHEMA,
    batch_id: "batch_2026_01",
    generated_at: "2026-10-01T00:00:00Z",
    policy: {
      soft_limit: 2,
      hard_limit: 3,
      priority_reason_order: ["urgent", "impact", "fresh"],
      decision_values: ["approve", "revise", "hold", "skip"],
    },
    candidate_sources: [
      {
        source_id: "src_a",
        source_kind: "issue_tracker",
        candidates: [
          {
            candidate_id: "cand_b",
            source_ref: "issue:2",
            title: "Second priority",
            summary: "Lower priority item",
            priority_tier: 2,
            priority_reasons: ["fresh"],
            evidence_status: "verified",
            proposal: {action: "Update docs"},
          },
          {
            candidate_id: "cand_a",
            source_ref: "issue:1",
            title: "Top priority",
            summary: "Highest priority item",
            priority_tier: 0,
            priority_reasons: [{code: "urgent", detail: "blocks release"}],
            evidence_status: "verified",
            proposal: {action: "Fix bug"},
          },
        ],
      },
    ],
  };
}

test("buildReviewBatch is deterministic, bounded, and rejects forbidden raw keys", () => {
  const req = sampleRequest();
  const first = buildReviewBatch(req);
  const reversed = {
    ...req,
    candidate_sources: [
      {
        ...req.candidate_sources[0],
        candidates: [...req.candidate_sources[0].candidates].reverse(),
      },
    ],
  };
  const second = buildReviewBatch(reversed);
  assert.deepEqual(first, second);
  assert.equal(first.schema_version, REVIEW_BATCH_SCHEMA);
  const candidates = first.candidates as Array<Record<string, unknown>>;
  assert.deepEqual(
    candidates.map((c) => c.candidate_id),
    ["cand_a", "cand_b"],
  );

  assert.throws(
    () =>
      buildReviewBatch({
        ...req,
        raw_body: "forbidden",
      }),
    /forbidden raw\/private field 'raw_body'/,
  );
});

test("bindReviewBatchDecisions enforces exact batch and candidate digest integrity", () => {
  const batch = buildReviewBatch(sampleRequest());
  const candidates = batch.candidates as Array<Record<string, unknown>>;
  const decisions = {
    schema_version: REVIEW_BATCH_DECISIONS_SCHEMA,
    decision_digest: batch.decision_digest,
    decisions: [
      {
        candidate_id: candidates[0].candidate_id,
        candidate_decision_digest: candidates[0].decision_digest,
        decision: "approve",
        note: "looks good",
      },
    ],
  };
  const receipt = bindReviewBatchDecisions(batch, decisions);
  assert.equal(receipt.schema_version, REVIEW_BATCH_DECISION_RECEIPT_SCHEMA);
  assert.match(String(receipt.receipt_id), /^decision_receipt_[0-9a-f]{24}$/);

  assert.throws(
    () =>
      bindReviewBatchDecisions(batch, {
        ...decisions,
        decision_digest: "batch_stale",
      }),
    /decision batch digest does not match/,
  );

  assert.throws(
    () =>
      bindReviewBatchDecisions(
        {
          ...batch,
          candidates: [{...candidates[0], title: "tampered"}, candidates[1]],
        },
        decisions,
      ),
    /batch candidate digest does not match/,
  );

  assert.throws(
    () => evaluateReviewBatchPolicy({operation: "invalid_op"}),
    /unsupported review batch operation/,
  );
});

test("requireText uses Unicode code points and Python whitespace stripping for digest parity", () => {
  const req = sampleRequest();
  const c0 = req.candidate_sources[0].candidates[0];
  c0.title = `${"x".repeat(299)}\u{20BB7}`;
  c0.summary = "\u0085\uFEFFsummary with nel and bom\u0085";
  const batch = buildReviewBatch(req);
  const candidates = batch.candidates as Array<Record<string, unknown>>;
  const target = candidates.find((c) => c.candidate_id === c0.candidate_id)!;
  assert.equal(target.summary, "\uFEFFsummary with nel and bom");

  const receipt = bindReviewBatchDecisions(batch, {
    schema_version: REVIEW_BATCH_DECISIONS_SCHEMA,
    decision_digest: batch.decision_digest,
    decisions: [
      {
        candidate_id: target.candidate_id,
        candidate_decision_digest: target.decision_digest,
        decision: "approve",
        note: `${"n".repeat(599)}\u{1F600}`,
      },
    ],
  });
  assert.equal(receipt.schema_version, REVIEW_BATCH_DECISION_RECEIPT_SCHEMA);

  c0.title = `${"x".repeat(300)}\u{20BB7}`;
  assert.throws(() => buildReviewBatch(req), /exceeds 300 characters/);
});
