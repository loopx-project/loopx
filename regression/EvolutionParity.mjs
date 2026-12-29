import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {
  bootstrapAcceptanceTree, evaluateAcceptanceTree, evolveAcceptanceTree, resolveAcceptanceTreeOwnerGate,
} from "../loopx/control_plane/goals/acceptance_tree.ts";

// Both spellings map to the same number. Lean uses their distinct fixture positions.
const refs = ["01", "1"];
const metric = {id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false};
const base = bootstrapAcceptanceTree({
  goal_id: "evolution", objective: "Check latency", metrics: [metric],
  gates: [{id: "gate.time", title: "Latency", threshold: {operator: "<", value: 10, unit: "ms"}}],
});
const checks = [];
for (const prior of [[], [0], [1], [0, 1]]) {
  const tree = evaluateAcceptanceTree(base, {gate_results: prior.map(id => ({
    gate_id: "gate.time", passed: true, observed_value: 5, candidate_ref: refs[id],
  }))});
  for (const proposed of [[], [0], [1], [1, 0]]) {
    const patch = {
      id: "gate.time", title: "Revised latency", verified_candidate_refs: proposed.map(id => refs[id]),
      verified_candidate_ref: proposed.length ? refs[proposed.at(-1)] : null,
      verdict: "passed", counterexample_ref: "unobserved",
    };
    const edit = value => evolveAcceptanceTree(tree, {update_gates: [{
      ...patch, threshold: {operator: "<", value, unit: "ms"},
    }]}, "agent-a");
    const held = edit(11);
    assert.equal(held.status, "owner_gate_required");
    for (const [result, changed] of [
      [edit(10).tree, false], [edit(9).tree, true], [held.tree, false],
      [resolveAcceptanceTreeOwnerGate(held.tree, "reject"), false],
      [resolveAcceptanceTreeOwnerGate(held.tree, "approve"), true],
    ]) {
      const gate = result.gates[0];
      assert.equal(gate.counterexample_ref, null);
      assert.equal(gate.verdict, changed ? "unverified" : tree.gates[0].verdict);
      // Probe prerequisite eligibility, independently of optional storage fields and score ranking.
      const actual = refs.flatMap((candidate_ref, id) => {
        const probe = evaluateAcceptanceTree(result, {
          metric_readings: [{metric_id: metric.id, candidate_ref, value: 5}],
        });
        const point = probe.metrics[0].history.at(-1);
        return point.failing_gate_ids.includes(gate.id) ? [] : [id];
      });
      checks.push(`example : evolve ${JSON.stringify(prior)} ⟨${changed}, ${JSON.stringify(proposed)}⟩ = ${JSON.stringify(actual)} := by decide`);
    }
  }
}
// Model a measured best as [candidate, value] and an empty ratchet as [].
for (const measured of [false, true]) {
  const tree = measured ? evaluateAcceptanceTree(base, {
    gate_results: [{gate_id: "gate.time", candidate_ref: refs[0], passed: true, observed_value: 5}],
    metric_readings: [{metric_id: metric.id, candidate_ref: refs[0], value: 5}],
  }) : base;
  for (const value of [1, 5, 9]) {
    const edit = changes => evolveAcceptanceTree(tree, {upsert_metrics: [{
      ...metric, ...changes, ratchet: {best_candidate_ref: refs[1], best_value: value},
    }]}, "agent-a");
    const revised = edit({metric: "duration"});
    const approved = revised.status === "owner_gate_required"
      ? resolveAcceptanceTreeOwnerGate(revised.tree, "approve") : revised.tree;
    for (const [item, changed] of [
      [edit({}).tree.metrics[0], false],
      [edit({id: "metric.other", primary: false}).tree.metrics.find(m => m.id === "metric.other"), true],
      [approved.metrics[0], true],
    ]) {
      const {best_candidate_ref: ref, best_value: best} = item.ratchet;
      assert.equal(ref === null, best === null);
      assert.ok(ref === null || refs.includes(ref));
      const observed = ref === null ? [] : [refs.indexOf(ref), best];
      checks.push(`example : evolve ${measured ? "[0,5]" : "[]"} ⟨${changed}, [1,${value}]⟩ = ${JSON.stringify(observed)} := by decide`);
    }
  }
}
const model = readFileSync(new URL("./EvolutionParity.lean", import.meta.url), "utf8");
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open EvolutionParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
console.log(`Lean checked ${checks.length} acceptance evolution observations`);
