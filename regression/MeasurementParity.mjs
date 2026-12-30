import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {mkdtemp, mkdir, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {bootstrapAcceptanceTree, evaluateAcceptanceTree} from "../loopx/control_plane/goals/acceptance_tree.ts";
import {runAcceptanceTreeLeaves} from "../loopx/control_plane/goals/acceptance_tree_runner.ts";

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
const model = await readFile(new URL("./MeasurementParity.lean", import.meta.url), "utf8");
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open MeasurementParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
console.log(`Lean checked ${checks.length} measurement decisions`);
