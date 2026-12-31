import assert from "node:assert/strict";
import test from "node:test";
import {
  bootstrapAcceptanceTree, evaluateAcceptanceTree, evolveAcceptanceTree,
  readGoalAcceptanceTree, resolveAcceptanceTreeOwnerGate,
} from "../../loopx/control_plane/goals/acceptance_tree.ts";

const base = { goal_id: "build", objective: "Help an engineer finish a repair." };
const metric = (id: string) => ({ id, unit: "points", higher_is_better: true });
const sum = { kind: "sum", metric_ids: ["search", "delivery"] };
const weighted = { ...sum, kind: "weighted_mean", weights: [1, 3] };
const external = { ...sum, kind: "external", rule: "Both checks pass for the same item." };
const tree = (composition: unknown = sum) => bootstrapAcceptanceTree({
  ...base,
  metrics: [{ ...metric("total"), composition }, metric("search"), metric("delivery")],
});
const gates = [{ gate_id: "gate.correctness_invariants", passed: true }];
const root = { metric_id: "total", candidate_ref: "a" };
const a = { ...root, metric_id: "search", value: 4 };
const b = { ...root, metric_id: "delivery", value: 8 };
const observation = { gate_results: gates, metric_readings: [root, b, a] };

test("qualitative objectives stay unscored until the owner defines a measure", () => {
  const goal = bootstrapAcceptanceTree(base);
  assert.equal(goal.metrics.length, 0);
  assert.equal(goal.objective, base.objective);
  assert.equal(goal.capability_profile.first_screen_mode, "compact_gates");
});

test("derive parents from aligned current readings, preserving order and persistence", () => {
  for (const [formula, expected] of [[sum, 12], [weighted, 7]] as const) {
    const result = evaluateAcceptanceTree(tree(formula), observation);
    assert.equal(result.metrics[0]!.ratchet.best_value, expected);
    assert.equal(result.metrics[1]!.ratchet.best_value, 4);
    assert.equal(result.metrics[2]!.ratchet.best_value, 8);
    const restored = readGoalAcceptanceTree({ goal_acceptance_tree: result }, base.goal_id)!;
    assert.deepEqual(restored.metrics, result.metrics);
    assert.throws(() => evaluateAcceptanceTree(restored, { metric_readings: [root, a] }));
    assert.throws(() => evaluateAcceptanceTree(restored, {
      metric_readings: [{ ...root, value: expected }, a, b],
    }));
  }
  assert.notEqual(tree(sum).digest, tree(weighted).digest);
});

test("reject missing, duplicate, cross-candidate and cross-turn operands", () => {
  for (const metric_readings of [
    [a, root], [a, a, b, root], [a, { ...b, candidate_ref: "b" }, root],
    [a, { ...b, turn_index: 1 }, root],
  ]) {
    assert.throws(() => evaluateAcceptanceTree(tree(), { metric_readings }), /matching component/);
  }
  for (const composition of [
    { ...sum, metric_ids: ["total", "search"] }, { ...sum, metric_ids: ["search", "search"] },
    { ...sum, metric_ids: ["missing", "search"] }, { ...weighted, weights: [0, 1] },
    { ...weighted, weights: [2] }, { ...external, rule: "" }, { ...sum, kind: "unknown" },
  ]) assert.throws(() => tree(composition));
  assert.throws(() => bootstrapAcceptanceTree({
    ...base, metrics: [{ ...metric("total"), composition: sum }, metric("search"),
      { ...metric("delivery"), unit: "seconds" }],
  }), /units/);
});

test("a diagnostic child cannot promote an external score even with passing parent gates", () => {
  const t = bootstrapAcceptanceTree({
    ...base, gates: [{ id: "ok", title: "Ready" }, { id: "held", title: "Independent review" }],
    metrics: [{ ...metric("total"), composition: external, prerequisite_gate_ids: ["ok"] },
      metric("search"), metric("delivery")],
  });
  const result = evaluateAcceptanceTree(t, {
    gate_results: [{ gate_id: "ok", passed: true }],
    metric_readings: [a, { ...root, value: 1 }, b],
  });
  const parent = result.metrics[0]!;
  assert.equal(parent.ratchet.best_value, null);
  assert.deepEqual(parent.history[0]!.failing_gate_ids, ["held"]);
  assert.equal(parent.history[0]!.status, "diagnostic_only");
  assert.throws(() => evaluateAcceptanceTree(t, {metric_readings: [root, a, b]}));
});

test("measured composition changes require the owner and preserve prior calibration", () => {
  const measured = evaluateAcceptanceTree(tree(), observation);
  const result = evolveAcceptanceTree(measured, {
    upsert_metrics: [{ id: "total", composition: weighted }],
  }, "builder");
  assert.equal(result.status, "owner_gate_required");
  const accepted = resolveAcceptanceTreeOwnerGate(result.tree, "approve");
  assert.equal(accepted.metrics[0]!.history.length, 0);
  assert.deepEqual(accepted.metrics[0]!.superseded_revisions![0]!.composition, sum);
  assert.equal(evaluateAcceptanceTree(accepted, observation).metrics[0]!.ratchet.best_value, 7);
});

test("nested parents use the current sample even when a child regresses", () => {
  const t = bootstrapAcceptanceTree({
    ...base,
    metrics: [
      { ...metric("score"), composition: { kind: "sum", metric_ids: ["total", "bonus"] } },
      { ...metric("total"), composition: sum }, metric("search"), metric("delivery"), metric("bonus"),
    ],
  });
  const readings = [{ ...root, metric_id: "score" }, root, a, b, { ...a, metric_id: "bonus" }];
  const first = evaluateAcceptanceTree(t, { gate_results: gates, metric_readings: readings });
  assert.equal(first.metrics[0]!.ratchet.best_value, 16);
  const next = evaluateAcceptanceTree(first, {
    gate_results: gates,
    metric_readings: readings.map((r) => ({ ...r, candidate_ref: "b", ...(r === a ? { value: 1 } : {}) })),
  });
  assert.equal(next.metrics[0]!.history.at(-1)!.value, 13);
  assert.equal(next.metrics[0]!.ratchet.best_value, 16);
  assert.throws(() => evaluateAcceptanceTree(t, { metric_readings: [...readings, root] }));
});
