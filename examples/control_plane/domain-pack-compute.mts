// Local synthetic evidence. A read-only copy detects drift, but shares the user's permissions.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { chmodSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { isDeepStrictEqual } from "node:util";
import { planPerformanceDiagnosis, summarizePerformanceProfile } from "../../loopx/control_plane/capabilities/performance_diagnosis.ts";
import { freezeOutOfTreeSealedHoldout, runAdaptiveMetricLeaf } from "../../loopx/control_plane/verify_tree/leaf_runner.ts";

const worker = join(import.meta.dirname, "domain-pack-pipeline.mts");
const root = mkdtempSync(join(tmpdir(), "pipeline-"));
const solverWritableRoot = process.cwd();
const sealed = join(root, "exam");
try {
  // Fixed development cases plus a synthetic holdout that distinguishes the two linear scans.
  const cases: [number[], number[]][] = JSON.parse(readFileSync(0, "utf8"));
  cases.push([[0, 3, -1, 2], [1, 4, 5, 7]]);
  writeFileSync(join(root, "vectors.json"), JSON.stringify(cases));
  const manifest = freezeOutOfTreeSealedHoldout({
    sealId: "exam", sourceRoot: root, relativePaths: ["vectors.json"],
    sealDestinationRoot: root, solverWritableRoot,
  });
  const vectors = join(manifest.sealed_root, "vectors.json");
  const rows: typeof cases = JSON.parse(readFileSync(vectors, "utf8"));
  const input = JSON.stringify(rows.map(([ticks]) => ticks));
  const expected = rows.map(([, output]) => output);
  const execute = (argv: string[]) => JSON.parse(execFileSync(argv[0], argv.slice(1), {
    input, encoding: "utf8", timeout: 5000, env: { LOOPX_USAGE_PING: "0" },
  }));
  const baseline = [process.execPath, worker, "rescan"];
  const initial = execute(baseline);
  assert.deepEqual(initial.traces, expected);
  const plan = planPerformanceDiagnosis({
    tool: "node-cpu", command: baseline, output_directory: root, platform: process.platform,
  });
  assert.deepEqual(execute(plan.profile_argv), initial);
  const profile = summarizePerformanceProfile({
    profile: JSON.parse(readFileSync(plan.artifact, "utf8")), top: 3,
  });
  assert.ok(profile.profiles[0].observations > 0);
  const source = readFileSync(worker);
  const trials = [];
  for (const mode of ["prefix", "unclamped"]) {
    const checks = { baseline: true, candidate: true };
    const measure = async (arm: keyof typeof checks, variant: string) => {
      const result = execute([process.execPath, worker, variant]);
      checks[arm] &&= isDeepStrictEqual(result.traces, expected);
      return result.additions;
    };
    const start = performance.now();
    const leaf = await runAdaptiveMetricLeaf({
      strategy: "paired_abba", higherIsBetter: false, sealedHoldout: { manifest, solverWritableRoot },
      measureBaseline: () => measure("baseline", "rescan"),
      measureCandidate: () => measure("candidate", mode),
    });
    const duration_ms = performance.now() - start;
    assert.deepEqual(leaf.abba_detail?.execution_order, ["A", "B", "B", "A"]);
    assert.ok(leaf.seal_verified);
    assert.deepEqual(readFileSync(worker), source);
    // Count additions independently, never rely on a wall-clock threshold.
    const lengths = rows.map(([ticks]) => ticks.length);
    assert.equal(leaf.baseline_value, lengths.reduce((n, k) => n + k * (k + 1) / 2, 0));
    assert.equal(leaf.value, lengths.reduce((n, k) => n + k, 0));
    trials.push({
      mode, checks, duration_ms, candidate_ref: createHash("sha256").update(source).update(mode).digest("hex"),
      acceptance_basis_ref: manifest.seal_digest, value: leaf.value, baseline_value: leaf.baseline_value,
      runner_strategy: leaf.runner_strategy, relative_variance: leaf.relative_variance,
    });
  }
  // Change one byte and restore read-only mode. Refuse the next pair before any measurement.
  chmodSync(vectors, 0o600);
  writeFileSync(vectors, JSON.stringify(rows).replace("-1", "-2"));
  chmodSync(vectors, 0o444);
  const unexpected = async () => assert.fail("measured after seal drift");
  await assert.rejects(runAdaptiveMetricLeaf({
    strategy: "paired_abba", higherIsBetter: false, sealedHoldout: { manifest, solverWritableRoot },
    measureBaseline: unexpected, measureCandidate: unexpected,
  }), /content digest drifted/);
  console.log(JSON.stringify({ trials, profile: profile.format, tampering_rejected: true }));
} finally {
  if (existsSync(sealed)) chmodSync(sealed, 0o700);
  rmSync(root, { recursive: true, force: true });
}
