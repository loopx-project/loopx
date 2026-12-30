import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import {
  bootstrapAcceptanceTree, evaluateAcceptanceTree, evolveAcceptanceTree,
} from "../loopx/control_plane/goals/acceptance_tree.ts";

const base = bootstrapAcceptanceTree({
  goal_id: "parity", objective: "Compare latency",
  gates: [{ id: "gate.output", title: "Correct output" }],
  metrics: [{ id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false }],
});
const pass = (id, i) => ({ gate_id: id, candidate_ref: `build-${i}`, passed: true });
const checks = [];
function observe(tree, gate_results, candidate, basis, evidence) {
  const metric_readings = [{
    metric_id: "metric.time", candidate_ref: `build-${candidate}`, value: 5, turn_index: 1,
  }];
  const gates = evaluateAcceptanceTree(tree, { gate_results });
  for (const result of [
    evaluateAcceptanceTree(tree, { gate_results, metric_readings }),
    evaluateAcceptanceTree(JSON.parse(JSON.stringify(gates)), { metric_readings }),
  ]) {
    const metric = result.metrics[0];
    const promoted = metric.history.at(-1).status === "promoted";
    assert.equal(metric.ratchet.best_candidate_ref, promoted ? `build-${candidate}` : null);
    checks.push(`example : ready ${basis} ${candidate} ${evidence} = ${promoted} := by decide`);
  }
}

// Derive the model from submitted observations, independently of the TS gate list.
for (const n of [0, 1, 63, 64, 65, 66]) {
  const results = Array.from({ length: n }, (_, i) => pass("gate.output", i));
  for (const candidate of [0, 1, 63, 64, 65]) {
    observe(base, results, candidate, 0, `[(0, List.range ${n})]`);
  }
}

const prior = evaluateAcceptanceTree(base, { gate_results: [pass("gate.output", 0)] });
const tightened = evolveAcceptanceTree(prior, {
  append_gates: [{ id: "gate.tail", title: "Correct tail" }],
}, "worker");
assert.equal(tightened.status, "applied");
for (const output of [null, 0, 1]) {
  for (const tail of [null, 0, 1]) {
    const results = [];
    if (output !== null) results.push(pass("gate.output", output));
    if (tail !== null) results.push(pass("gate.tail", tail));
    const first = output === null ? "(0, [0])" : `(1, [${output}])`;
    const second = tail === null ? "(1, [])" : `(1, [${tail}])`;
    observe(tightened.tree, results, 0, 1, `[${first}, ${second}]`);
  }
}

const model = readFileSync("regression/AcceptanceParity.lean", "utf8");
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open AcceptanceParity", ...checks].join("\n"), timeout: 60000, stdio: ["pipe", "inherit", "inherit"],
});
console.log(`Lean checked ${checks.length} acceptance observations.`);
