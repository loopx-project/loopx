// Synthetic approval quality check. Only events cross the operator boundary.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { isDeepStrictEqual } from "node:util";
import { freezeOutOfTreeSealedHoldout, runAdaptiveMetricLeaf } from "../../loopx/control_plane/verify_tree/leaf_runner.ts";

const operator = join(import.meta.dirname, "domain-pack-local-worktree-smoke.py");
const python = process.argv[2];
assert.ok(python);
const source = readFileSync(operator);
const judge = readFileSync(import.meta.filename);
const root = mkdtempSync(join(tmpdir(), "approvals-"));
const solverWritableRoot = process.cwd();
const sealed = join(root, "exam");
try {
  // Two explicit calls after approval must both run. The second consumes no new grant.
  const fixture = [
    ["revise", 0, 0], ["approve", 1, 0], ["revise", 1, 0], ["apply", 1, 0],
    ["approve", 2, 0], ["apply", 2, 1], ["apply", 2, 1],
  ];
  writeFileSync(join(root, "steps.json"), JSON.stringify(fixture));
  const manifest = freezeOutOfTreeSealedHoldout({
    sealId: "exam", sourceRoot: root, relativePaths: ["steps.json"],
    sealDestinationRoot: root, solverWritableRoot,
  });
  const steps = join(manifest.sealed_root, "steps.json");
  const rows: [string, number, number][] = JSON.parse(readFileSync(steps, "utf8"));
  assert.deepEqual(rows, fixture);
  const requested = rows.filter(([action]) => action === "apply").length;
  assert.equal(requested, 3);
  const trials = [];
  for (const mode of ["strict", "stale", "retry"]) {
    const checks = { baseline: true, candidate: true };
    const measure = async (arm: keyof typeof checks, policy: string) => {
      // Count actual dispatches here. A repeated owner request is never a retry.
      const calls = rows.flatMap(row => policy === "retry" && row[0] === "apply" ? [row, row] : [row]);
      const argv = ["-I", "-S", operator, "--operator", "interaction"];
      if (policy === "stale") argv.push("--defect");
      const trace = JSON.parse(execFileSync(python, argv, {
        input: JSON.stringify(calls.map(([action, target]) => [action, target])),
        encoding: "utf8", timeout: 3000, env: { LOOPX_USAGE_PING: "0" },
      }));
      checks[arm] &&= isDeepStrictEqual(trace, calls.map(([, , commits]) => commits));
      return (calls.length - rows.length) / requested;
    };
    const start = performance.now();
    const leaf = await runAdaptiveMetricLeaf({
      strategy: "paired_abba", higherIsBetter: false, sealedHoldout: { manifest, solverWritableRoot },
      measureBaseline: () => measure("baseline", "retry"),
      measureCandidate: () => measure("candidate", mode),
    });
    assert.deepEqual(leaf.abba_detail?.execution_order, ["A", "B", "B", "A"]);
    assert.ok(leaf.seal_verified);
    assert.deepEqual(readFileSync(operator), source);
    assert.deepEqual(readFileSync(import.meta.filename), judge);
    trials.push({
      mode, checks, duration_ms: performance.now() - start,
      candidate_ref: createHash("sha256").update(source).update(judge).update(mode).digest("hex"),
      acceptance_basis_ref: manifest.seal_digest, value: leaf.value, baseline_value: leaf.baseline_value,
      runner_strategy: leaf.runner_strategy, relative_variance: leaf.relative_variance,
    });
  }
  // A changed case during a pair invalidates even an apparently better score.
  const drift = async () => {
    chmodSync(steps, 0o600);
    writeFileSync(steps, JSON.stringify(rows.slice(0, -1)));
    chmodSync(steps, 0o444);
    return 0;
  };
  await assert.rejects(runAdaptiveMetricLeaf({
    strategy: "paired_abba", higherIsBetter: false, sealedHoldout: { manifest, solverWritableRoot },
    measureBaseline: async () => 1, measureCandidate: drift,
  }), /Post-execution sealed holdout integrity check failed/);
  console.log(JSON.stringify({ trials, requested, tampering_rejected: true }));
} finally {
  if (existsSync(sealed)) chmodSync(sealed, 0o700);
  rmSync(root, { recursive: true, force: true });
}
