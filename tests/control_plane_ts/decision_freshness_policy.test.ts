import assert from "node:assert/strict";
import test from "node:test";

import {
  DECISION_FRESHNESS_REQUEST_SCHEMA,
  DECISION_FRESHNESS_RESULT_SCHEMA,
  buildDecisionFreshnessSummary,
  buildDecisionFreshnessWarning,
  decisionFreshnessReason,
  evaluateDecisionFreshnessPolicy,
} from "../../loopx/control_plane/runtime/decision_freshness_policy.ts";

test("decisionFreshnessReason covers all four stale/newer combinations", () => {
  assert.match(decisionFreshnessReason(true, 2), /older than freshness window and newer/);
  assert.match(decisionFreshnessReason(true, 0), /older than freshness window; rebase/);
  assert.match(decisionFreshnessReason(false, 1), /newer sampled events exist after decision/);
  assert.equal(
    decisionFreshnessReason(false, 0),
    "no newer sampled events inside freshness window",
  );
});

test("buildDecisionFreshnessSummary computes stale, rebase_required, fresh, exact age_days, and sort order", () => {
  const dayUs = 86_400_000_000n;
  const nowUs = 1_766_620_800_000_000n;
  const cutoffUs = nowUs - 7n * dayUs;

  const summary = buildDecisionFreshnessSummary({
    indexedRuns: [
      {
        goal_id: "goal-a",
        generated_at_iso: "2026-12-15T00:00:00+00:00",
        generated_at_epoch_us: nowUs - 10n * dayUs,
        classification: "human_reward_recorded",
        decision_kinds: ["human_reward"],
        event_class: "decision",
      },
      {
        goal_id: "goal-a",
        generated_at_iso: "2026-12-23T00:00:00+00:00",
        generated_at_epoch_us: nowUs - 2n * dayUs,
        classification: "operator_gate_recorded",
        decision_kinds: ["operator_gate"],
        event_class: "decision",
      },
      {
        goal_id: "goal-a",
        generated_at_iso: "2026-12-24T00:00:00+00:00",
        generated_at_epoch_us: nowUs - 1n * dayUs,
        classification: "state_refreshed",
        decision_kinds: [],
        event_class: "state",
      },
      {
        goal_id: "goal-b",
        generated_at_iso: "2026-12-24T12:00:00+00:00",
        generated_at_epoch_us: nowUs - dayUs / 2n,
        classification: "human_reward_recorded",
        decision_kinds: ["human_reward"],
        event_class: "decision",
      },
    ],
    sampleRunCount: 4,
    nowIso: "2026-12-25T00:00:00+00:00",
    nowEpochUs: nowUs,
    cutoffEpochUs: cutoffUs,
    blankEventClassCounts: {decision: 0, state: 0},
    windowDays: 7,
    itemLimit: 12,
    proxyNote: "proxy note",
  });

  assert.deepEqual(summary.summary, {
    decision_count: 3,
    stale_count: 1,
    rebase_required_count: 2,
    fresh_count: 1,
  });
  const items = summary.items as Array<Record<string, unknown>>;
  assert.deepEqual(
    items.map((item) => [
      item.goal_id,
      item.freshness_state,
      item.age_days,
      item.newer_event_count_7d,
    ]),
    [
      ["goal-a", "stale_rebase_required", 10, 2],
      ["goal-a", "rebase_required", 2, 1],
      ["goal-b", "fresh", 0.5, 0],
    ],
  );
  assert.deepEqual(items[0].newer_event_classes_7d, {decision: 1, state: 1});
});

test("buildDecisionFreshnessSummary matches Python IEEE-754 float64 age_days rounding at truncation boundary", () => {
  const secUs = 1_000_000n;
  const dayUs = 86_400n * secUs;
  const nowUs = 1_766_620_800n * secUs;
  const cutoffUs = nowUs - 7n * dayUs;

  const oldRuns = Array.from({length: 11}, (_, idx) => ({
    goal_id: `goal-old-${idx}`,
    generated_at_iso: `2026-12-15T00:00:${String(idx).padStart(2, "0")}+00:00`,
    generated_at_epoch_us: nowUs - 10n * dayUs + BigInt(idx) * secUs,
    classification: "operator_gate_recorded",
    decision_kinds: ["operator_gate"],
    event_class: "decision",
  }));

  for (const [offsetSec, expectedAge, expectedLastGoal] of [
    [431n, 8, "goal-newer"],
    [432n, 8.01, "goal-target"],
    [433n, 8.01, "goal-target"],
  ] as const) {
    const summary = buildDecisionFreshnessSummary({
      indexedRuns: [
        ...oldRuns,
        {
          goal_id: "goal-target",
          generated_at_iso: "2026-12-16T23:52:48+00:00",
          generated_at_epoch_us: nowUs - (8n * dayUs + offsetSec * secUs),
          classification: "operator_gate_recorded",
          decision_kinds: ["operator_gate"],
          event_class: "decision",
        },
        {
          goal_id: "goal-newer",
          generated_at_iso: "2026-12-16T23:54:10+00:00",
          generated_at_epoch_us: nowUs - (8n * dayUs + 350n * secUs),
          classification: "operator_gate_recorded",
          decision_kinds: ["operator_gate"],
          event_class: "decision",
        },
      ],
      sampleRunCount: 13,
      nowIso: "2026-12-25T00:00:00+00:00",
      nowEpochUs: nowUs,
      cutoffEpochUs: cutoffUs,
      blankEventClassCounts: {decision: 0},
      windowDays: 7,
      itemLimit: 12,
      proxyNote: "proxy note",
    });
    const items = summary.items as Array<Record<string, unknown>>;
    assert.equal(items.length, 12);
    assert.equal(items[11].goal_id, expectedLastGoal);
    if (expectedLastGoal === "goal-target") {
      assert.equal(items[11].age_days, expectedAge);
    }
    const warning = buildDecisionFreshnessWarning({
      freshness: summary,
      goalId: "goal-target",
      itemLimit: 3,
      message: "rebase now",
    });
    assert.equal(warning !== null, expectedLastGoal === "goal-target");
  }
});

test("buildDecisionFreshnessWarning filters by goal_id and strict requires_decision_point_rebase === true", () => {
  const warning = buildDecisionFreshnessWarning({
    freshness: {
      source: "",
      window_days: 7,
      summary: {rebase_required_count: 2, stale_count: 1},
      items: [
        {
          goal_id: "goal-a",
          requires_decision_point_rebase: true,
          decision_kind: "human_reward",
          freshness_state: "stale_rebase_required",
          decision_at: "2026-12-15T00:00:00+00:00",
          classification: "human_reward",
          age_days: 10,
          newer_event_count_7d: 2,
          reason: "stale",
        },
        {
          goal_id: "goal-a",
          requires_decision_point_rebase: "true",
          decision_kind: "ignored_non_bool",
        },
        {
          goal_id: "goal-b",
          requires_decision_point_rebase: true,
          decision_kind: "other_goal",
        },
      ],
    },
    goalId: "goal-a",
    itemLimit: 3,
    message: "rebase now",
  });
  assert.ok(warning !== null);
  assert.equal(warning.source, "run_history");
  assert.equal(warning.rebase_required_count, 1);
  assert.equal(warning.global_stale_count, 1);
  assert.equal((warning.items as unknown[]).length, 1);

  assert.equal(
    buildDecisionFreshnessWarning({
      freshness: {items: [{goal_id: "goal-b", requires_decision_point_rebase: true}]},
      goalId: "goal-a",
      itemLimit: 3,
      message: "rebase now",
    }),
    null,
  );
});

test("handler validates schema and operations fail-closed", () => {
  const res = evaluateDecisionFreshnessPolicy({
    schema_version: DECISION_FRESHNESS_REQUEST_SCHEMA,
    operation: "decision_freshness_reason",
    stale_by_age: false,
    newer_event_count: 0,
  });
  assert.equal(res.schema_version, DECISION_FRESHNESS_RESULT_SCHEMA);
  assert.equal(res.reason, "no newer sampled events inside freshness window");

  assert.throws(
    () =>
      evaluateDecisionFreshnessPolicy({
        schema_version: "bad",
        operation: "decision_freshness_reason",
      }),
    /schema_version/,
  );
  assert.throws(
    () =>
      evaluateDecisionFreshnessPolicy({
        schema_version: DECISION_FRESHNESS_REQUEST_SCHEMA,
        operation: "unknown",
      }),
    /unsupported operation/,
  );
});
