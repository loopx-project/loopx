import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import {
  bootstrapAcceptanceTree, evaluateAcceptanceTree, projectAcceptanceTreeTurnGuidance,
} from "../loopx/control_plane/goals/acceptance_tree.ts";

let tree = bootstrapAcceptanceTree({
  goal_id: "checkpoint", objective: "Keep correct output fast",
  sealed_holdout_ref: "sha256:" + "e".repeat(64),
  gates: [{ id: "check", title: "Correct" }, { id: "format", title: "Valid format" }],
  metrics: [{ id: "speed", metric: "latency", unit: "ms", higher_is_better: false }],
});
for (const [index, value] of [12, 12.2, 12.1].entries()) {
  const candidate_ref = "ABC"[index];
  tree = evaluateAcceptanceTree(tree, {
    candidate_ref,
    gate_results: tree.gates.map(({ id }) => ({ gate_id: id, passed: true })),
    metric_readings: [{ metric_id: "speed", candidate_ref, value, turn_index: index + 1 }],
  });
}
assert.equal(tree.milestone_status, "stalled_l4_branching");
const [metric] = tree.metrics;
const basis = metric.ratchet.best_basis_digest;
assert.ok(basis);
const stale = "0".repeat(64);
const observations = [];
let positives = 0;
for (const best_value of [12, null])
for (const best_candidate_ref of ["A", null])
for (const best_basis_digest of [null, basis, stale])
for (const first of [[], ["A"], ["B"], ["A", "B"]])
for (const second of [[], ["A"], ["B"]])
for (const current of [true, false]) {
  const gates = tree.gates.map((gate, i) => ({
    ...gate, verified_candidate_ref: null, verified_candidate_refs: i ? second : first,
    verified_basis_digest: i || current ? basis : stale,
  }));
  const ratchet = { ...metric.ratchet, best_value, best_candidate_ref, best_basis_digest };
  const state = { ...tree, gates, metrics: [{ ...metric, ratchet }] };
  const allowed = projectAcceptanceTreeTurnGuidance(state)?.kind === "stalled_l4_branching";
  positives += Number(allowed);
  const noise = projectAcceptanceTreeTurnGuidance({
    ...state, milestone_status: "ratchet_promoted",
    metrics: [{ ...metric, ratchet: { ...ratchet, noise_limited_candidate_ref: "B" } }],
  });
  assert.equal(noise?.kind === "noise_limited_micro_gains", allowed);
  const refs = (xs) => JSON.stringify(xs.map((ref) => ref === "A" ? 0 : 1));
  const candidate = best_candidate_ref ? "(some 0)" : "none";
  const digest = best_basis_digest ? `(some ${best_basis_digest === basis})` : "none";
  const prerequisites = `[(${current}, ${refs(first)}), (true, ${refs(second)})]`;
  observations.push(`example : usable ${best_value !== null} ${candidate} ${digest} ${prerequisites} = ${allowed} := by decide`);
}
assert.equal(positives, 4);
const model = readFileSync(new URL("./CheckpointParity.lean", import.meta.url), "utf8");
const result = spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open CheckpointParity", ...observations].join("\n"), encoding: "utf8", timeout: 60000,
});
assert.equal(result.status, 0, result.error?.message ?? result.stdout + result.stderr);
console.log(`Checked ${observations.length} checkpoint states against Lean for branching and noise guidance`);
