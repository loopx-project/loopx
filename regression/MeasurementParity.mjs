import assert from "node:assert/strict";
import {execFileSync, spawnSync} from "node:child_process";
import {mkdtemp, mkdir, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {bootstrapAcceptanceTree, evaluateAcceptanceTree} from "../loopx/control_plane/goals/acceptance_tree.ts";
import {runAcceptanceTreeLeaves} from "../loopx/control_plane/goals/acceptance_tree_runner.ts";
import {runPairedAbbaRounds, runAdaptivePairedLeaf} from "../loopx/control_plane/verify_tree/paired_abba.ts";

const root = await mkdtemp(join(tmpdir(), "paired-program-"));
const checks = [];
try {
  const baseline = join(root, "A"), candidate = join(root, "B");
  for (const cwd of [baseline, candidate]) await mkdir(cwd);
  const trace = join(root, "order");
  const program = `
    import {appendFileSync, readFileSync} from "node:fs";
    import {basename} from "node:path";
    appendFileSync(process.argv[2], basename(process.cwd()));
    const index = readFileSync(process.argv[2], "utf8").length;
    if (index === Number(process.argv[3])) appendFileSync(process.argv[1], " ");
    console.log(10);
  `;
  for (const rounds of [1, 2]) {
    // -1 changes the program before admission, 0 leaves every sample unchanged.
    for (let change = -1; change <= rounds * 4; change++) {
      await writeFile(trace, "");
      await writeFile(join(baseline, "measure.mjs"), program);
      await writeFile(join(candidate, "measure.mjs"), change === -1 ? program.replace("10", "5") : program);
      const tree = bootstrapAcceptanceTree({
        goal_id: "comparison", objective: "Compare cost",
        metrics: [{id: "metric.cost", metric: "cost", unit: "ms", higher_is_better: false,
          measure_argv: [process.execPath, "measure.mjs", trace, String(change)]}],
      });
      let measured = false;
      try {
        const result = await runAcceptanceTreeLeaves({
          tree, workspaceRoot: candidate, baselineWorkspaceRoot: baseline, candidateRef: "B", abbaRounds: rounds,
        });
        measured = result.metric_readings[0]?.runner_strategy === "paired_abba";
      } catch (error) {
        assert.match(error.message, /measurement program (changed|differs)/i);
      }
      const order = await readFile(trace, "utf8");
      const expected = "ABBA".repeat(rounds);
      assert.equal(order, expected.slice(0, change < 0 ? 0 : change || expected.length));
      const samples = Array.from(order, (_, i) => i + 1 === change ? "⟨0,1⟩" : "⟨0,0⟩");
      checks.push(`example : ready 0 ${change === -1 ? 1 : 0} [${samples.join(",")}] = ${measured} := by decide`);
    }
  }
} finally {
  await rm(root, {recursive: true, force: true});
}
const tree = bootstrapAcceptanceTree({
  goal_id: "rounds", objective: "Compare cost", gates: [{id: "gate.valid", title: "Valid"}],
  metrics: [{id: "metric.cost", metric: "cost", unit: "ms", higher_is_better: false}],
});
const ids = [null, 0, 1];
const term = id => id === null ? "none" : `(some ${id})`;
const reading = id => ({metric_id: "metric.cost", candidate_ref: "A", value: 10,
  ...(id === null ? {} : {measurement_program_digest: String(id).repeat(64)})});
for (const previous of ids) {
  for (const best of [false, true]) {
    const prior = evaluateAcceptanceTree(tree, {
      gate_results: [{gate_id: "gate.valid", candidate_ref: "A", passed: best}],
      metric_readings: [reading(previous)],
    });
    assert.equal(prior.metrics[0].ratchet.best_value !== null, best);
    for (const next of ids) {
      let accepted = true;
      try {
        evaluateAcceptanceTree(prior, {metric_readings: [reading(next)]});
      } catch (error) {
        assert.match(error.message, /Incomparable measurement program/);
        accepted = false;
      }
      checks.push(`example : comparable ${term(previous)} ${best} ${term(next)} = ${accepted} := by decide`);
    }
  }
}
const leanInt = n => n < 0 ? `(${n})` : `${n}`;
const leanVerdict = v => v === "improved" ? ".improved" : v === "regressed" ? ".regressed" : ".inconclusive";
const exceeds = s => Math.abs(s.mean_improvement) > 1e-12 &&
  (s.confidence_margin === 0 || Math.abs(s.mean_improvement) > s.confidence_margin);
const checkVerdict = s => {
  const rs = s.rounds.map(r => leanInt(Math.round(r.signed_improvement * 1000))).join(",");
  checks.push(`example : abbaVerdict ${s.timestamps_comparable} ${exceeds(s)} [${rs}] = ${leanVerdict(s.verdict)} := by decide`);
};

for (const [delta, higherIsBetter, wantVerdict, wantImp] of [
  [0, true, "inconclusive_noise", 0],
  [5, true, "improved", 5],
  [-5, false, "improved", 5],
  [-5, true, "regressed", -5],
]) {
  let t = 0;
  const s = await runPairedAbbaRounds({
    rounds: 2, higherIsBetter, nowMs: () => t,
    measureBaseline: async () => { t += 10; return 100 + 2 * t; },
    measureCandidate: async () => { t += 40; return 100 + 2 * t + delta; },
  });
  if (delta === 0) {
    assert.equal(s.mean_b - s.mean_a, 30);
    assert.equal(s.aligned_mean_a, s.mean_b);
  }
  assert(Math.abs(s.mean_improvement - wantImp) <= 1e-9);
  assert.equal(s.verdict, wantVerdict);
  for (const r of s.rounds) {
    const span = r.timestamps_ms.a2 - r.timestamps_ms.a1;
    for (const [yb, tb] of [[r.b1, r.timestamps_ms.b1], [r.b2, r.timestamps_ms.b2]]) {
      checks.push(`example : alignedResidual ${leanInt(r.a1)} ${leanInt(r.a2)} ${leanInt(yb)} ${r.timestamps_ms.a1} ${r.timestamps_ms.a2} ${tb} = ${leanInt(delta * span)} := by decide`);
    }
  }
  checkVerdict(s);
}

for (const deltas of [[10, -1, 10], [100, -1, 100, 100, 100]]) {
  let t = 0, idx = 0;
  const bVals = deltas.flatMap(d => [100 + d, 100 + d]);
  const sMix = await runPairedAbbaRounds({
    rounds: deltas.length, higherIsBetter: true, nowMs: () => t,
    measureBaseline: async () => { t += 10; return 100; },
    measureCandidate: async () => { t += 10; return bVals[idx++]; },
  });
  assert.equal(sMix.all_rounds_agree_direction, false);
  assert.equal(sMix.verdict, "inconclusive_noise");
  checkVerdict(sMix);
}

let tBack = 100, backStep = 0;
const sBack = await runPairedAbbaRounds({
  rounds: 2, higherIsBetter: true,
  nowMs: () => (tBack += ++backStep === 4 ? -25 : 10),
  measureBaseline: async () => 100,
  measureCandidate: async () => 150,
});
assert.equal(sBack.timestamps_comparable, false);
assert.equal(sBack.verdict, "inconclusive_noise");
checkVerdict(sBack);

let tLag = 0;
const sLag = await runPairedAbbaRounds({
  rounds: 2, higherIsBetter: false, nowMs: () => tLag,
  measureBaseline: Object.assign(async () => { const v = 100 + 2 * tLag; tLag += 10; return v; }, {sampledDuringExecution: true}),
  measureCandidate: Object.assign(async () => { const v = 100 + 2 * tLag; tLag += 100; return v; }, {sampledDuringExecution: true}),
});
assert(sLag.mean_improvement > 0 && sLag.confidence_margin >= sLag.mean_improvement);
assert.equal(sLag.verdict, "inconclusive_noise");
checkVerdict(sLag);

let tEsc = 0;
const esc = await runAdaptivePairedLeaf({
  strategy: "auto", higherIsBetter: true, rounds: 2, nowMs: () => tEsc,
  measureBaseline: async () => { tEsc += 10; return 10000 + tEsc; },
  measureCandidate: async () => { tEsc += 10; return 10000 + tEsc; },
});
assert.equal(esc.escalated_from_single_shot, true);
assert.equal(esc.executed_strategy, "paired_abba");
assert.equal(esc.verdict, "inconclusive_noise");
checkVerdict(esc.abba_summary);

const model = await readFile(new URL("./MeasurementParity.lean", import.meta.url), "utf8");
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open MeasurementParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
for (const mutant of [
  "example : ready 0 0 [⟨0,1⟩] = true := by decide",
  "example : comparable (some 0) false (some 1) = true := by decide",
  "example : abbaVerdict false true [5, 5] = .improved := by decide",
  "example : abbaVerdict true true [10, (-1), 10] = .improved := by decide",
]) {
  const res = spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
    input: [model, "open MeasurementParity", mutant].join("\n"), encoding: "utf8", timeout: 60000,
  });
  assert.equal(res.status, 1);
  assert.match(res.stdout + res.stderr, /is false/);
}
console.log(`Lean checked ${checks.length} measurement decisions and 4 negative controls`);
