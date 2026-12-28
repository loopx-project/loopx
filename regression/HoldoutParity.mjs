import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {chmod, mkdir, mkdtemp, readFile, rm, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {freezeOutOfTreeSealedHoldout} from "../loopx/control_plane/verify_tree/leaf_runner.ts";
import {bootstrapAcceptanceTree, evaluateAcceptanceTree} from "../loopx/control_plane/goals/acceptance_tree.ts";
import {runAcceptanceTreeLeaves} from "../loopx/control_plane/goals/acceptance_tree_runner.ts";

const root = await mkdtemp(join(tmpdir(), "loopx-sample-"));
const workspaceRoot = join(root, "candidate");
const sourceRoot = join(root, "source");
const checks = [];
let manifest;
try {
  await mkdir(workspaceRoot);
  await mkdir(sourceRoot);
  await writeFile(join(sourceRoot, "sample"), "fixed");
  manifest = freezeOutOfTreeSealedHoldout({
    sealId: "fixed", sourceRoot, relativePaths: ["sample"],
    sealDestinationRoot: join(root, "sealed"), solverWritableRoot: workspaceRoot,
  });
  const ref = manifest.seal_digest;
  const command = [process.execPath, "-e", "console.log(5)"];
  const cases = ["plain", "valid", "missing", "other"];
  for (const gate of cases) {
    for (const metric of cases) {
      const evidence = [];
      const manifests = {};
      function bind(id, state) {
        if (state === "plain") return null;
        if (state !== "missing") manifests[id] = manifest;
        const seen = state === "missing" ? "none" : "some 0";
        evidence.push(`⟨${state === "other" ? 1 : 0}, ${seen}, ${seen}⟩`);
        return state === "other" ? "sha256:" + "1".repeat(64) : ref;
      }
      const base = bootstrapAcceptanceTree({
        goal_id: "fixed", objective: "Measure latency",
        gates: [{id: "gate.test", title: "Verify", check_argv: command,
          sealed_holdout_ref: bind("gate.test", gate)}],
        metrics: [{id: "metric.time", metric: "time", unit: "ms", higher_is_better: false,
          measure_argv: command, sealed_holdout_ref: bind("metric.time", metric)}],
      });
      const tree = evaluateAcceptanceTree(base, {
        gate_results: [{gate_id: "gate.test", passed: true, candidate_ref: "A"}],
      });
      for (const gateIds of [undefined, []]) {
        let measured = false;
        try {
          const result = await runAcceptanceTreeLeaves({
            tree, workspaceRoot, candidateRef: "A", gateIds,
            metricIds: ["metric.time"], sealedHoldoutManifests: manifests,
          });
          measured = result.metric_readings.length === 1;
        } catch (error) {
          assert.match(error.message, /^(Missing|Invalid) sealed holdout/);
        }
        checks.push(`example : ready [${evidence.join(",")}] = ${measured} := by decide`);
      }
    }
  }
} finally {
  if (manifest) await chmod(manifest.sealed_root, 0o755);
  await rm(root, {recursive: true, force: true});
}
const model = await readFile(new URL("./HoldoutParity.lean", import.meta.url), "utf8");
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open HoldoutParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
console.log(`Lean checked ${checks.length} holdout decisions`);
