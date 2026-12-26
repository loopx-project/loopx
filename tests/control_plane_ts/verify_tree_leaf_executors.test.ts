import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import {
  chmodSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import {
  LEAF_RUNNER_KINDS,
  LOOPX_VERIFY_TREE_PACK,
  OUT_OF_TREE_SEAL_V1_SCHEMA_VERSION,
  PAIRED_ABBA_RECEIPT_SCHEMA_VERSION,
  createCommandMetricSampler,
  extractNumericMetric,
  freezeOutOfTreeSeal,
  probeBaselineVariance,
  releaseOutOfTreeSeal,
  runAdaptivePairedLeaf,
  runPairedAbbaRounds,
  validateMetricExtractorSpec,
  verifyOutOfTreeSeal,
} from "../../loopx/control_plane/verify_tree/index.ts";

function withTempSandbox(fn: (root: string) => Promise<void> | void): Promise<void> {
  const root = mkdtempSync(path.join(tmpdir(), "loopx-stage1c-leaf-"));
  return Promise.resolve()
    .then(() => fn(root))
    .finally(() => {
      // Ensure any read-only directories created during tests can be cleaned up cleanly.
      const unlock = (dir: string) => {
        try {
          chmodSync(dir, 0o755);
        } catch {
          return;
        }
        try {
          for (const name of (execFileSync("ls", ["-A", dir], { encoding: "utf8" }).split("\n").filter(Boolean))) {
            const p = path.join(dir, name);
            const st = lstatSync(p);
            if (st.isDirectory() && !st.isSymbolicLink()) {
              unlock(p);
            } else if (!st.isSymbolicLink()) {
              try {
                chmodSync(p, 0o644);
              } catch {
                // ignore
              }
            }
          }
        } catch {
          // ignore
        }
      };
      unlock(root);
      rmSync(root, { recursive: true, force: true });
    });
}

test("out_of_tree_seal uses zero-copy os.link for read-only sources and preserves writable source permissions via isolated inode copy", async () => {
  await withTempSandbox((root) => {
    const src = path.join(root, "holdout_src");
    const dest = path.join(root, "sealed_out");
    const solver = path.join(root, "solver_ws");
    mkdirSync(path.join(src, "nested"), { recursive: true });
    mkdirSync(solver, { recursive: true });

    const roFile = path.join(src, "readonly_eval.json");
    const rwFile = path.join(src, "nested", "writable_eval.sh");
    writeFileSync(roFile, JSON.stringify({ cases: [1, 2, 3] }), { mode: 0o444 });
    chmodSync(roFile, 0o444);
    writeFileSync(rwFile, "#!/bin/sh\necho 42\n", { mode: 0o755 });
    chmodSync(rwFile, 0o755);

    const roInodeBefore = statSync(roFile).ino;
    const rwModeBefore = statSync(rwFile).mode & 0o777;
    const rwInodeBefore = statSync(rwFile).ino;
    assert.equal(rwModeBefore, 0o755);

    const manifest = freezeOutOfTreeSeal({
      sealId: "turn0-seal-a",
      sourceRoot: src,
      relativePaths: ["nested/writable_eval.sh", "readonly_eval.json"],
      sealDestinationRoot: dest,
      solverWritableRoot: solver,
    });

    assert.equal(manifest.schema_version, OUT_OF_TREE_SEAL_V1_SCHEMA_VERSION);
    assert.equal(manifest.files.length, 2);
    const byPath = new Map(manifest.files.map((f) => [f.relative_path, f]));

    // Read-only source uses zero-copy hardlink sharing the exact inode.
    assert.equal(byPath.get("readonly_eval.json")?.link_strategy, "hardlink");
    assert.equal(byPath.get("readonly_eval.json")?.inode, Number(roInodeBefore));

    // Writable source uses an isolated read-only inode so source mode stays 0o755 untouched!
    assert.equal(byPath.get("nested/writable_eval.sh")?.link_strategy, "isolated_copy");
    assert.notEqual(byPath.get("nested/writable_eval.sh")?.inode, Number(rwInodeBefore));
    assert.equal(statSync(rwFile).mode & 0o777, 0o755, "writable source file permissions must never be mutated");

    // Pre/post verification passes cleanly.
    const verified = verifyOutOfTreeSeal(manifest, { solverWritableRoot: solver });
    assert.equal(verified.ok, true);
    assert.equal(verified.checked_file_count, 2);
    assert.deepEqual(verified.violations, []);

    // Safe release removes sealed tree without mutating hardlinked read-only source permissions or content.
    releaseOutOfTreeSeal(manifest.sealed_root);
    assert.equal(statSync(roFile).mode & 0o777, 0o444);
  });
});

test("out_of_tree_seal fails closed on hardlink_strict writable sources, workspace overlap, symlinks, and post-seal tampering", async () => {
  await withTempSandbox((root) => {
    const src = path.join(root, "src");
    const dest = path.join(root, "sealed");
    const solver = path.join(root, "solver");
    mkdirSync(src, { recursive: true });
    mkdirSync(solver, { recursive: true });

    const rwFile = path.join(src, "eval.txt");
    writeFileSync(rwFile, "truth-v1\n", { mode: 0o755 });
    chmodSync(rwFile, 0o755);

    // 1. hardlink_strict rejects writable source without mutating its mode.
    assert.throws(
      () =>
        freezeOutOfTreeSeal({
          sealId: "strict-fail",
          sourceRoot: src,
          relativePaths: ["eval.txt"],
          sealDestinationRoot: dest,
          solverWritableRoot: solver,
          linkMode: "hardlink_strict",
        }),
      /source_file_must_be_readonly_for_hardlink/,
    );
    assert.equal(statSync(rwFile).mode & 0o777, 0o755, "failed staging must leave source mode intact");

    // 2. Destination inside solverWritableRoot is refused fail-closed.
    assert.throws(
      () =>
        freezeOutOfTreeSeal({
          sealId: "inside-solver",
          sourceRoot: src,
          relativePaths: ["eval.txt"],
          sealDestinationRoot: path.join(solver, "holdout"),
          solverWritableRoot: solver,
        }),
      /strictly outside/,
    );

    // 3. Symlink in source chain is refused fail-closed.
    symlinkSync(rwFile, path.join(src, "link_eval.txt"));
    assert.throws(
      () =>
        freezeOutOfTreeSeal({
          sealId: "symlink-fail",
          sourceRoot: src,
          relativePaths: ["link_eval.txt"],
          sealDestinationRoot: dest,
          solverWritableRoot: solver,
        }),
      /symbolic links/,
    );

    // 4. Post-seal tampering (extra injected file & content mutation) is detected.
    const manifest = freezeOutOfTreeSeal({
      sealId: "tamper-check",
      sourceRoot: src,
      relativePaths: ["eval.txt"],
      sealDestinationRoot: dest,
      solverWritableRoot: solver,
    });
    assert.equal(verifyOutOfTreeSeal(manifest, { solverWritableRoot: solver }).ok, true);

    chmodSync(manifest.sealed_root, 0o755);
    writeFileSync(path.join(manifest.sealed_root, "injected.txt"), "cheat");
    const tampered = verifyOutOfTreeSeal(manifest, { solverWritableRoot: solver });
    assert.equal(tampered.ok, false);
    assert.ok(tampered.violations.some((v) => v.includes("writable permission bits")));
    assert.ok(tampered.violations.some((v) => v.includes("Unexpected injected file")));
  });
});

test("paired_abba stays fast single_shot for deterministic metrics and auto-escalates under >1% jitter or noise-floor delta", async () => {
  // 1. Deterministic low-jitter metric: stays single_shot (1 candidate run after 2-sample probe).
  let detCandidateCalls = 0;
  const detReceipt = await runAdaptivePairedLeaf({
    strategy: "auto",
    higherIsBetter: false,
    measureBaseline: async () => 100.0,
    measureCandidate: async () => {
      detCandidateCalls += 1;
      return 82.0;
    },
  });
  assert.equal(detReceipt.schema_version, PAIRED_ABBA_RECEIPT_SCHEMA_VERSION);
  assert.equal(detReceipt.requested_strategy, "auto");
  assert.equal(detReceipt.executed_strategy, "single_shot");
  assert.equal(detReceipt.escalated_from_single_shot, false);
  assert.equal(detCandidateCalls, 1);
  assert.equal(detReceipt.verdict, "improved");
  assert.equal(detReceipt.ok, true);

  // 2. Explicit single_shot NEVER mislabels execution as paired_abba even when jitter would be high.
  const explicitSingle = await runAdaptivePairedLeaf({
    strategy: "single_shot",
    higherIsBetter: true,
    measureBaseline: async () => 50,
    measureCandidate: async () => 52,
  });
  assert.equal(explicitSingle.requested_strategy, "single_shot");
  assert.equal(explicitSingle.executed_strategy, "single_shot");
  assert.equal(explicitSingle.abba_summary, null);

  // 3. Noisy baseline (>1% jitter) auto-escalates to interleaved [A, B, B, A] and cancels linear thermal drift!
  const callOrder: string[] = [];
  let simClock = 0;
  const probeSamples = [100.0, 103.5]; // 3.44% jitter > 1% threshold
  let probeIdx = 0;
  const driftedReceipt = await runAdaptivePairedLeaf({
    strategy: "auto",
    higherIsBetter: false, // lower latency is better
    rounds: 3,
    nowMs: () => simClock,
    measureBaseline: async () => {
      simClock += 1;
      if (probeIdx < probeSamples.length) {
        return probeSamples[probeIdx++]!;
      }
      callOrder.push("A");
      const linearDrift = simClock * 4.0; // Huge +4ms/ms linear thermal drift!
      return 100.0 + linearDrift;
    },
    measureCandidate: async () => {
      simClock += 1;
      callOrder.push("B");
      const linearDrift = simClock * 4.0;
      return 92.0 + linearDrift; // True -8ms improvement completely masked without ABBA!
    },
  });

  assert.equal(driftedReceipt.executed_strategy, "paired_abba");
  assert.equal(driftedReceipt.escalated_from_single_shot, true);
  assert.deepEqual(callOrder, ["A", "B", "B", "A", "A", "B", "B", "A", "A", "B", "B", "A"]);
  assert.equal(driftedReceipt.verdict, "improved");
  assert.equal(driftedReceipt.ok, true);
  assert.ok(driftedReceipt.abba_summary !== null);
  assert.equal(driftedReceipt.abba_summary.timestamps_comparable, true);
  for (const r of driftedReceipt.abba_summary.rounds) {
    assert.ok(Math.abs(r.signed_improvement - 8.0) < 1e-9, `linear drift must cancel identically: got ${r.signed_improvement}`);
  }

  // 4. Zero-signal alternating noise returns inconclusive_noise (never false-positive improvement).
  let noiseStep = 0;
  let noiseClock = 0;
  const noiseDeltas = [1.5, -1.2, 0.9, -1.4];
  const noisySummary = await runPairedAbbaRounds({
    higherIsBetter: true,
    rounds: 2,
    nowMs: () => noiseClock,
    measureBaseline: async () => {
      noiseClock += 1;
      return 100 + noiseDeltas[noiseStep++ % noiseDeltas.length]!;
    },
    measureCandidate: async () => {
      noiseClock += 1;
      return 100 + noiseDeltas[noiseStep++ % noiseDeltas.length]!;
    },
  });
  assert.equal(noisySummary.verdict, "inconclusive_noise");
});

test("paired_abba uses the two-sided 95% cutoff for each near-limit round count", async () => {
  // NIST table, 0.975 column, rounded to three decimals. In each sample
  // one outlier adds n, giving a unit standard error and a known t statistic.
  for (const [rounds, cutoff] of [[17, 2.120], [18, 2.110], [19, 2.101], [20, 2.093]] as [number, number][]) {
    for (const sign of [-1, 1]) {
      for (const offset of [-0.0006, 0.0006]) {
        let samples = 0;
        let clock = 0;
        const result = await runPairedAbbaRounds({
          rounds, higherIsBetter: true, nowMs: () => clock,
          measureBaseline: async () => { clock++; return 100; },
          measureCandidate: async () => {
            clock++;
            return 100 + sign * (cutoff + offset - 1 + (samples++ < 2 ? rounds : 0));
          },
        });
        assert.ok(Math.abs(result.confidence_margin - cutoff) <= 0.0005);
        assert.equal(result.verdict, offset < 0 ? "inconclusive_noise" : sign > 0 ? "improved" : "regressed");
      }
    }
  }
});

test("a subprocess sample can precede completion and the lag is not a candidate gain", async () => {
  // Pure linear drift. Every other baseline command spends ten ticks exiting
  // after measuring. Parent completion therefore lags the true sample time.
  for (const gain of [0, 10]) {
    let clock = 0;
    let baselineCalls = 0;
    const sampler = (baseline: boolean) => Object.assign(async () => {
      const value = 10_000 + ++clock + (baseline ? 0 : gain);
      if (baseline && ++baselineCalls % 2 === 0) clock += 10;
      return value;
    }, { sampledDuringExecution: true });
    const receipt = await runAdaptivePairedLeaf({
      strategy: "auto", measureBaseline: sampler(true), measureCandidate: sampler(false),
      higherIsBetter: true, nowMs: () => clock, rounds: 2, minSignalToNoise: 0.5,
    });
    assert.equal(receipt.executed_strategy, "paired_abba");
    assert.equal(receipt.verdict, gain ? "improved" : "inconclusive_noise");
    assert.equal(receipt.ok, gain > 0);
  }
});

test("paired_abba cancels pure linear time drift identically under both equal and asymmetric arm durations", async () => {
  const runLinearDriftCase = async (durA: number, durB: number, trueDelta: number) => {
    let clock = 0;
    const summary = await runPairedAbbaRounds({
      higherIsBetter: true,
      rounds: 2,
      nowMs: () => clock,
      measureBaseline: async () => {
        clock += durA;
        return 100 + clock;
      },
      measureCandidate: async () => {
        clock += durB;
        return 100 + clock + trueDelta;
      },
    });
    return summary;
  };

  // 1. Equal durations (durA=1, durB=1), zero true effect -> ~0 delta, inconclusive_noise.
  const equalDrift = await runLinearDriftCase(1, 1, 0);
  assert.equal(equalDrift.timestamps_comparable, true);
  assert.ok(Math.abs(equalDrift.mean_improvement) < 1e-9, `expected ~0 delta, got ${equalDrift.mean_improvement}`);
  assert.equal(equalDrift.verdict, "inconclusive_noise");

  // 2. Asymmetric durations (durA=12, durB=1), zero true effect -> ~0 delta, NOT regressed!
  const slowADrift = await runLinearDriftCase(12, 1, 0);
  assert.equal(slowADrift.timestamps_comparable, true);
  assert.ok(Math.abs(slowADrift.mean_improvement) < 1e-9, `expected ~0 delta, got ${slowADrift.mean_improvement}`);
  assert.equal(slowADrift.verdict, "inconclusive_noise");

  // 3. Swapped asymmetric durations (durA=1, durB=12), zero true effect -> ~0 delta, NOT improved!
  const slowBDrift = await runLinearDriftCase(1, 12, 0);
  assert.equal(slowBDrift.timestamps_comparable, true);
  assert.ok(Math.abs(slowBDrift.mean_improvement) < 1e-9, `expected ~0 delta, got ${slowBDrift.mean_improvement}`);
  assert.equal(slowBDrift.verdict, "inconclusive_noise");

  // 4. Adaptive auto mode with asymmetric durations (durA=1, durB=12) also auto-escalates & cancels drift.
  let autoClock = 0;
  const autoSlowB = await runAdaptivePairedLeaf({
    strategy: "auto",
    higherIsBetter: true,
    rounds: 2,
    nowMs: () => autoClock,
    measureBaseline: async () => {
      autoClock += 1;
      return 100 + autoClock;
    },
    measureCandidate: async () => {
      autoClock += 12;
      return 100 + autoClock;
    },
  });
  assert.equal(autoSlowB.executed_strategy, "paired_abba");
  assert.equal(autoSlowB.verdict, "inconclusive_noise");
  assert.equal(autoSlowB.ok, false);
  assert.ok(Math.abs(autoSlowB.signed_improvement ?? 1) < 1e-9);

  // 5. Real constant effect delta=+10 on top of linear drift 100+t with asymmetric durations (durA=12, durB=1).
  const realEffect = await runLinearDriftCase(12, 1, 10);
  assert.equal(realEffect.timestamps_comparable, true);
  assert.ok(
    Math.abs(realEffect.mean_improvement - 10) < 1e-9,
    `expected +10 delta, got ${realEffect.mean_improvement}`,
  );
  assert.equal(realEffect.verdict, "improved");

  // 6. Midpoint and start timestamp anchors also cancel linear drift under asymmetric durations.
  let midClock = 0;
  const midSummary = await runPairedAbbaRounds({
    higherIsBetter: true,
    rounds: 2,
    nowMs: () => midClock,
    sampleTimestampAnchor: "midpoint",
    measureBaseline: async () => {
      const start = midClock;
      midClock += 12;
      return 100 + (start + midClock) / 2;
    },
    measureCandidate: async () => {
      const start = midClock;
      midClock += 1;
      return 100 + (start + midClock) / 2;
    },
  });
  assert.ok(Math.abs(midSummary.mean_improvement) < 1e-9);
  assert.equal(midSummary.verdict, "inconclusive_noise");

  let startClock = 0;
  const startSummary = await runPairedAbbaRounds({
    higherIsBetter: true,
    rounds: 2,
    nowMs: () => startClock,
    sampleTimestampAnchor: "start",
    measureBaseline: async () => {
      const start = startClock;
      startClock += 12;
      return 100 + start;
    },
    measureCandidate: async () => {
      const start = startClock;
      startClock += 1;
      return 100 + start;
    },
  });
  assert.ok(Math.abs(startSummary.mean_improvement) < 1e-9);
  assert.equal(startSummary.verdict, "inconclusive_noise");
});

test("auto mode with minSignalToNoise < 1 never shrinks projected drift floor into false-positive improved", async () => {
  // Both arms measure the exact same pure linear time-drift function y(t) = 1000 + 0.3 * t
  // (baseline 2-sample relative spread stays well below 1% varianceThreshold) under 1:12
  // asymmetric durations in both directions and low supported minSignalToNoise values (< 1.0).
  const cases: ReadonlyArray<{
    readonly durA: number;
    readonly durB: number;
    readonly minSignalToNoise: number;
    readonly higherIsBetter: boolean;
    readonly slope: number;
  }> = [
    { durA: 1, durB: 12, minSignalToNoise: 0.5, higherIsBetter: true, slope: 0.3 },
    { durA: 12, durB: 1, minSignalToNoise: 0.5, higherIsBetter: true, slope: 0.3 },
    { durA: 1, durB: 12, minSignalToNoise: 0.5, higherIsBetter: false, slope: -0.3 },
    { durA: 1, durB: 12, minSignalToNoise: 0, higherIsBetter: true, slope: 0.3 },
  ];

  for (const tc of cases) {
    let clock = 0;
    const receipt = await runAdaptivePairedLeaf({
      strategy: "auto",
      higherIsBetter: tc.higherIsBetter,
      rounds: 2,
      minSignalToNoise: tc.minSignalToNoise,
      nowMs: () => clock,
      measureBaseline: async () => {
        clock += tc.durA;
        return 1000 + tc.slope * clock;
      },
      measureCandidate: async () => {
        clock += tc.durB;
        return 1000 + tc.slope * clock;
      },
    });
    assert.ok(receipt.variance_probe !== null);
    assert.equal(
      receipt.variance_probe.exceeded_threshold,
      false,
      "regression test must exercise the auto single-shot drift escalation branch (spread < 1%)",
    );
    assert.equal(receipt.executed_strategy, "paired_abba");
    assert.equal(receipt.escalated_from_single_shot, true);
    assert.equal(receipt.verdict, "inconclusive_noise");
    assert.equal(receipt.ok, false);
    assert.ok(
      Math.abs(receipt.signed_improvement ?? 1) < 1e-9,
      `expected ~0 drift-cancelled delta for durA=${tc.durA}, durB=${tc.durB}, minSnr=${tc.minSignalToNoise}: got ${receipt.signed_improvement}`,
    );
  }
});

test("paired_abba handles degenerate equal timestamps cleanly and fails closed on non-monotonic timestamps", async () => {
  // Equal timestamps (frozen clock): falls back to plain difference cleanly.
  const frozenImproved = await runPairedAbbaRounds({
    higherIsBetter: true,
    rounds: 2,
    nowMs: () => 42,
    measureBaseline: async () => 100,
    measureCandidate: async () => 110,
  });
  assert.equal(frozenImproved.timestamps_comparable, true);
  assert.equal(frozenImproved.mean_improvement, 10);
  assert.equal(frozenImproved.verdict, "improved");

  // Non-monotonic clock (jumps backwards): fails closed to inconclusive_noise.
  const backwardsTicks = [10, 20, 20, 15, 15, 25, 25, 30];
  let idx = 0;
  const nonMonotonic = await runPairedAbbaRounds({
    higherIsBetter: true,
    rounds: 1,
    nowMs: () => backwardsTicks[idx++] ?? 30,
    measureBaseline: async () => 100,
    measureCandidate: async () => 120,
  });
  assert.equal(nonMonotonic.timestamps_comparable, false);
  assert.ok(nonMonotonic.incomparability_reason !== null);
  assert.equal(nonMonotonic.verdict, "inconclusive_noise");
});

test("runAdaptivePairedLeaf never marks candidate-only measurements without a baseline as improved", async () => {
  for (const strategy of ["auto", "single_shot"] as const) {
    const receipt = await runAdaptivePairedLeaf({
      strategy,
      higherIsBetter: true,
      measureCandidate: async () => 42,
    });
    assert.equal(receipt.baseline_value, null);
    assert.equal(receipt.signed_improvement, null);
    assert.equal(receipt.relative_improvement, null);
    assert.equal(receipt.verdict, "inconclusive_noise");
    assert.equal(receipt.ok, false);
    assert.ok(receipt.escalation_reason?.includes("baseline_missing"));
  }
});

test("paired_abba subprocess command sampler extracts metrics and enforces pre/post out_of_tree_seal", async () => {
  await withTempSandbox(async (root) => {
    const src = path.join(root, "holdout_src");
    const dest = path.join(root, "sealed_out");
    const solver = path.join(root, "solver_ws");
    mkdirSync(src, { recursive: true });
    mkdirSync(solver, { recursive: true });
    writeFileSync(path.join(src, "truth.json"), JSON.stringify({ target: 10 }), { mode: 0o444 });
    chmodSync(path.join(src, "truth.json"), 0o444);

    const manifest = freezeOutOfTreeSeal({
      sealId: "subproc-seal",
      sourceRoot: src,
      relativePaths: ["truth.json"],
      sealDestinationRoot: dest,
      solverWritableRoot: solver,
    });

    const baselineSampler = createCommandMetricSampler({
      argv: [process.execPath, "-e", 'console.log(JSON.stringify({ metrics: { p95_ms: 18.5 } }))'],
      metricExtractor: { kind: "json_field", path: "metrics.p95_ms" },
    });
    const candidateSampler = createCommandMetricSampler({
      argv: [process.execPath, "-e", 'console.log("p95_ms=11.2 ms")'],
      metricExtractor: { kind: "regex", pattern: "p95_ms=([0-9.]+)", group: 1 },
    });

    const receipt = await runAdaptivePairedLeaf({
      strategy: "paired_abba",
      higherIsBetter: false,
      rounds: 2,
      measureBaseline: baselineSampler,
      measureCandidate: candidateSampler,
      sealedHoldout: { manifest, solverWritableRoot: solver },
    });
    assert.equal(receipt.ok, true);
    assert.equal(receipt.seal_verified, true);
    assert.equal(receipt.executed_strategy, "paired_abba");
    assert.equal(receipt.verdict, "improved");
    assert.ok(Math.abs((receipt.signed_improvement ?? 0) - 7.3) < 1e-9);

    // Pre-execution tamper fails closed before running commands.
    chmodSync(manifest.sealed_root, 0o755);
    writeFileSync(path.join(manifest.sealed_root, "rogue.txt"), "bad");
    await assert.rejects(
      () =>
        runAdaptivePairedLeaf({
          strategy: "single_shot",
          higherIsBetter: false,
          measureCandidate: candidateSampler,
          sealedHoldout: { manifest, solverWritableRoot: solver },
        }),
      /seal_verification_failed \(pre\)/,
    );
  });
});

test("extractNumericMetric and probeBaselineVariance reject non-finite or missing inputs fail-closed", async () => {
  assert.throws(() => extractNumericMetric("   "), /empty stdout/);
  assert.throws(
    () => extractNumericMetric('{"a":"text"}', { kind: "json_field", path: "a" }),
    /finite number/,
  );
  assert.equal(extractNumericMetric("log line\nmetric=12.5\n"), 12.5);
  assert.equal(extractNumericMetric('{"score": 10, "samples": 30}', { kind: "json_field", path: "score" }), 10);
  assert.equal(extractNumericMetric("score=10 samples=30", { kind: "regex", pattern: "score=([0-9.]+)", group: 1 }), 10);
  assert.equal(extractNumericMetric('{"score": 10, "samples": 30}', { kind: "last_number" }), 30);
  assert.equal(extractNumericMetric('{"score": 10, "samples": 30}'), 30);
  await assert.rejects(
    () => probeBaselineVariance(async () => Number.NaN),
    /non-finite/,
  );
});

test("metric extractor validation fails closed on unrecognized kinds and malformed specs instead of falling back to last_number", () => {
  // Exact reviewer counterexample: unrecognized kind must NEVER fall back to last_number (30/50).
  const invalidExtractors: ReadonlyArray<{ readonly raw: unknown; readonly pattern: RegExp }> = [
    { raw: { kind: "json_key", path: "score" }, pattern: /Unsupported metric extractor kind 'json_key'/ },
    { raw: { kind: "regexp", pattern: "score=([0-9]+)" }, pattern: /Unsupported metric extractor kind 'regexp'/ },
    { raw: {}, pattern: /Invalid .*kind/ },
    { raw: { kind: 42 }, pattern: /Invalid .*kind/ },
    { raw: null, pattern: /Invalid .*expected an object/ },
    { raw: "json_field", pattern: /Invalid .*expected an object/ },
    { raw: ["last_number"], pattern: /Invalid .*expected an object/ },
    { raw: { kind: "json_field" }, pattern: /Invalid .*path/ },
    { raw: { kind: "json_field", field: "score" }, pattern: /Invalid .*path/ },
    { raw: { kind: "json_field", path: "   " }, pattern: /Invalid .*path/ },
    { raw: { kind: "json_field", path: "..." }, pattern: /Invalid .*path/ },
    { raw: { kind: "json_field", path: 123 }, pattern: /Invalid .*path/ },
    { raw: { kind: "regex" }, pattern: /Invalid .*pattern/ },
    { raw: { kind: "regex", pattern: "" }, pattern: /Invalid .*pattern/ },
    { raw: { kind: "regex", pattern: "[unclosed" }, pattern: /Invalid .*pattern/ },
    { raw: { kind: "regex", pattern: "score=([0-9]+)", group: -1 }, pattern: /Invalid .*group/ },
    { raw: { kind: "regex", pattern: "score=([0-9]+)", group: 1.5 }, pattern: /Invalid .*group/ },
    { raw: { kind: "regex", pattern: "score=([0-9]+)", group: "1" }, pattern: /Invalid .*group/ },
  ];

  for (const { raw, pattern } of invalidExtractors) {
    assert.throws(() => validateMetricExtractorSpec(raw), pattern);
    assert.throws(
      () => extractNumericMetric('{"score": 9, "samples": 50}', raw as never),
      pattern,
    );
    assert.throws(
      () =>
        createCommandMetricSampler({
          argv: [process.execPath, "-e", 'console.log(\'{"score": 9, "samples": 50}\')'],
          metricExtractor: raw as never,
        }),
      pattern,
    );
  }
});

test("LEAF_RUNNER_KINDS includes paired_abba and out_of_tree_seal and domain_pack_validate_cli accepts them", () => {
  assert.ok(LEAF_RUNNER_KINDS.includes("paired_abba"));
  assert.ok(LEAF_RUNNER_KINDS.includes("out_of_tree_seal"));

  // Build an in-memory copy of LOOPX_VERIFY_TREE_PACK with both new runner kinds bound to leaves.
  const firstInvariant = LOOPX_VERIFY_TREE_PACK.systemInvariants[0]!;
  const extendedTree = {
    ...LOOPX_VERIFY_TREE_PACK,
    zeroEgressRequired: true,
    systemInvariants: [
      {
        ...firstInvariant,
        leafBindings: [
          ...firstInvariant.leafBindings,
          {
            id: "leaf-stage1c-paired-abba",
            runner: "paired_abba",
            path: "loopx/control_plane/verify_tree/paired_abba.ts",
            lifecycle: "active",
            writeBoundaryIsolated: true,
            summary: "Auto-escalated paired A-B-B-A runner",
          },
          {
            id: "leaf-stage1c-out-of-tree-seal",
            runner: "out_of_tree_seal",
            path: "loopx/control_plane/verify_tree/out_of_tree_seal.ts",
            lifecycle: "active",
            writeBoundaryIsolated: true,
            summary: "Turn-0 out-of-tree read-only holdout sealer",
          },
        ],
      },
      ...LOOPX_VERIFY_TREE_PACK.systemInvariants.slice(1),
    ],
  };

  const manifest = {
    schema_version: "loopx_domain_pack_manifest_v0",
    pack_id: LOOPX_VERIFY_TREE_PACK.packId,
    pack_version: LOOPX_VERIFY_TREE_PACK.packVersion,
    title: "LoopX Self Hosting VerifyTree Pack",
    capabilities: [
      {
        capability_id: "verify_tree.paired_abba",
        kind: "verifier",
        entrypoint: "loopx/control_plane/verify_tree/paired_abba.ts",
        side_effect: "read_only",
        requires_network: false,
      },
    ],
    verify_tree_pack: {
      pack_id: LOOPX_VERIFY_TREE_PACK.packId,
      tiers: ["L0_core", "L1_public"],
      manifest_sha256: null,
      pinned_revision: null,
      optional_for_public_contributors: true,
    },
    external_event_ledger: {
      enabled: true,
      schema_version: "loopx_external_event_ledger_v0",
      editable_by_owner: true,
      zero_egress_required: true,
    },
    byoc_policy: {
      zero_egress_required: true,
      network_policy: "loopback_only",
      allowed_hosts: ["127.0.0.1", "localhost"],
      require_telemetry_suppressed: true,
    },
    authority_policy: {
      grants_goal_authority: false,
      grants_merge_authority: false,
      require_explicit_owner_gate_for_external_writes: true,
    },
  };

  const cliPath = path.resolve(
    process.cwd(),
    "loopx/control_plane/verify_tree/domain_pack_validate_cli.ts",
  );
  const stdout = execFileSync(
    process.execPath,
    ["--no-warnings", "--experimental-strip-types", cliPath],
    {
      input: JSON.stringify({ manifest, tree: extendedTree }),
      encoding: "utf8",
    },
  );
  const parsed = JSON.parse(stdout) as { ok: boolean; violations: unknown[]; findings: unknown[] };
  assert.equal(parsed.ok, true, `domain_pack_validate_cli should accept paired_abba & out_of_tree_seal: ${stdout}`);

  // Negative check: unknown runner kind is rejected with exit code 2.
  const invalidTree = {
    ...LOOPX_VERIFY_TREE_PACK,
    systemInvariants: [
      {
        ...firstInvariant,
        leafBindings: [
          {
            ...firstInvariant.leafBindings[0]!,
            runner: "not_a_real_runner",
          },
        ],
      },
      ...LOOPX_VERIFY_TREE_PACK.systemInvariants.slice(1),
    ],
  };
  assert.throws(
    () =>
      execFileSync(
        process.execPath,
        ["--no-warnings", "--experimental-strip-types", cliPath],
        {
          input: JSON.stringify({ manifest, tree: invalidTree }),
          encoding: "utf8",
        },
      ),
    (err: unknown) => typeof err === "object" && err !== null && (err as { status?: number }).status === 2,
  );
});
