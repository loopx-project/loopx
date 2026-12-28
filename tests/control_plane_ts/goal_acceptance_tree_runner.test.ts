import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  bootstrapAcceptanceTree,
  evaluateAcceptanceTree,
  evolveAcceptanceTree,
  projectAcceptanceTreeTurnGuidance,
  readGoalAcceptanceTree,
  repeatedBlockedMetrics,
  resolveAcceptanceTreeOwnerGate,
} from "../../loopx/control_plane/goals/acceptance_tree.ts";
import {
  parseNumericStdoutValue,
  runAcceptanceTreeLeaves,
} from "../../loopx/control_plane/goals/acceptance_tree_runner.ts";

test("MetricNode.measure_argv enforces Asymmetric Autonomous Evolution Law (initial attach auto-applies; rewrite/clear requires Owner Gate)", () => {
  const base = bootstrapAcceptanceTree({
    goal_id: "measure-guard",
    objective: "Minimize retrieval latency < 15ms",
    metrics: [
      { id: "metric.latency", metric: "latency_ms", unit: "ms", higher_is_better: false },
    ],
  });
  const mid = base.metrics[0]!.id;
  assert.equal(base.metrics[0]!.measure_argv, undefined);

  // 1. Rightward tightening: Agent attaches executable measure_argv where none existed -> auto-applied
  const attached = evolveAcceptanceTree(
    base,
    {
      upsert_metrics: [
        {
          id: mid,
          higher_is_better: false,
          measure_argv: [process.execPath, "-e", "console.log(JSON.stringify({value: 11.4}))"],
          timeout_seconds: 10,
        },
      ],
    },
    "antigravity-architect",
  );
  assert.equal(attached.status, "applied");
  assert.deepEqual(attached.tree.metrics[0]!.measure_argv, [
    process.execPath,
    "-e",
    "console.log(JSON.stringify({value: 11.4}))",
  ]);

  // 2. Leftward relaxation: Agent attempts to rewrite measure_argv to trivial constant -> blocked behind Owner Gate
  const rewriteAttempt = evolveAcceptanceTree(
    attached.tree,
    {
      upsert_metrics: [
        {
          id: mid,
          higher_is_better: false,
          measure_argv: [process.execPath, "-e", "console.log(0.1)"],
        },
      ],
      reason: "Attempt swapping benchmark timer",
    },
    "antigravity-architect",
  );
  assert.equal(rewriteAttempt.status, "owner_gate_required");
  assert.ok(
    rewriteAttempt.violations.some((v) => v.code === "metric_measure_rewritten"),
  );
  // Active measure_argv stays untouched until Owner approves
  assert.deepEqual(rewriteAttempt.tree.metrics[0]!.measure_argv, attached.tree.metrics[0]!.measure_argv);

  const rejected = resolveAcceptanceTreeOwnerGate(rewriteAttempt.tree, "reject");
  assert.deepEqual(rejected.metrics[0]!.measure_argv, attached.tree.metrics[0]!.measure_argv);
});

test("No-Harm Gate projectAcceptanceTreeTurnGuidance stays silent during healthy progress and emits structured guidance on M1/L4/OwnerGate anomalies", () => {
  const tree0 = bootstrapAcceptanceTree({
    goal_id: "no-harm-guidance",
    objective: "Optimize query latency <= 20ms",
    gates: [
      { id: "gate.correctness_invariants", title: "Functional invariants pass" },
      {
        id: "gate.target_threshold",
        title: "Latency <= 20ms",
        threshold: { operator: "<=", value: 20, unit: "ms" },
      },
    ],
    metrics: [
      { id: "metric.latency", metric: "latency_ms", unit: "ms", higher_is_better: false },
    ],
  });
  // Cold-start: silent
  assert.equal(projectAcceptanceTreeTurnGuidance(tree0), null);

  const mid = tree0.metrics[0]!.id;
  // Healthy ratchet promotion: silent (zero extra turn-context token tax)
  const healthy = evaluateAcceptanceTree(tree0, {
    candidate_ref: "cand-1",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 12.0 },
    ],
    metric_readings: [{ metric_id: mid, value: 12.0, candidate_ref: "cand-1", turn_index: 1 }],
  });
  assert.equal(healthy.milestone_status, "ratchet_promoted");
  assert.equal(projectAcceptanceTreeTurnGuidance(healthy), null);

  // M1 gate failure: emits blocked_m1_prerequisite with failing gate details
  const m1Blocked = evaluateAcceptanceTree(healthy, {
    candidate_ref: "cand-broken",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: false, counterexample_ref: "corrupt_index" },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 8.0 },
    ],
    metric_readings: [{ metric_id: mid, value: 8.0, candidate_ref: "cand-broken", turn_index: 2 }],
  });
  const m1Guidance = projectAcceptanceTreeTurnGuidance(m1Blocked);
  assert.notEqual(m1Guidance, null);
  assert.equal(m1Guidance!.kind, "blocked_m1_prerequisite");
  assert.equal(m1Guidance!.failing_gates[0]!.id, "gate.correctness_invariants");
  assert.equal(m1Guidance!.failing_gates[0]!.counterexample_ref, "corrupt_index");

  const candidate = "cand-broken";
  const receipt = {gate_id: "gate.correctness_invariants", candidate_ref: candidate,
    passed: false, counterexample_ref: "corrupt_index"};
  assert.deepEqual([...repeatedBlockedMetrics(m1Blocked, candidate, [receipt])], [mid]);
  for (const receipts of [[], [{...receipt, passed: true}], [{...receipt, counterexample_ref: "new_failure"}],
    [{...receipt, candidate_ref: "different"}]]) {
    assert.equal(repeatedBlockedMetrics(m1Blocked, candidate, receipts).size, 0);
  }
  const stale = structuredClone(m1Blocked);
  stale.metrics[0]!.history.at(-1)!.basis_digest = "a".repeat(64);
  assert.equal(repeatedBlockedMetrics(stale, candidate, [receipt]).size, 0);

  // L4 self-calibrated plateau (distinct_candidates >= 3): after baseline 12.0, two non-advancing attempts
  // emit stalled_l4_branching anchored to best verified checkpoint + dead-end exclusions + budget feasibility
  const stall1 = evaluateAcceptanceTree(healthy, {
    candidate_ref: "cand-stall-1",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 12.2 },
    ],
    metric_readings: [{ metric_id: mid, value: 12.2, candidate_ref: "cand-stall-1", turn_index: 2 }],
  });
  assert.equal(projectAcceptanceTreeTurnGuidance(stall1), null);
  const stall2 = evaluateAcceptanceTree(stall1, {
    candidate_ref: "cand-stall-2",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 12.1 },
    ],
    metric_readings: [{ metric_id: mid, value: 12.1, candidate_ref: "cand-stall-2", turn_index: 3 }],
  });
  const l4Guidance = projectAcceptanceTreeTurnGuidance(stall2);
  assert.notEqual(l4Guidance, null);
  assert.equal(l4Guidance!.kind, "stalled_l4_branching");
  assert.equal(
    l4Guidance!.recommended_action,
    "branch_counterfactual_architecture_from_best_checkpoint",
  );
  assert.equal(l4Guidance!.stalled_metrics[0]!.best_candidate_ref, "cand-1");
  assert.deepEqual(l4Guidance!.stalled_metrics[0]!.dead_end_exclusions, [
    "cand-stall-1",
    "cand-stall-2",
  ]);
  assert.equal(
    l4Guidance!.stalled_metrics[0]!.budget_feasibility.status,
    "unknown_budget_bounds",
  );
});

test("paired measurement rejects different programs but allows different input data", async t => {
  const root = await mkdtemp(join(tmpdir(), "loopx-measure-"));
  t.after(() => rm(root, {recursive: true, force: true}));
  const baseline = join(root, "baseline"), candidate = join(root, "candidate");
  const source = 'import {readFileSync} from "node:fs"; console.log(Number(readFileSync(process.argv[2], "utf8")))';
  for (const cwd of [baseline, candidate]) {
    await mkdir(cwd);
    await writeFile(join(cwd, "input"), "10");
    await writeFile(join(cwd, "measure.mjs"), source);
  }
  const measure = (measure_argv: string[]) => runAcceptanceTreeLeaves({
    tree: bootstrapAcceptanceTree({
      goal_id: "measure", objective: "Compare latency",
      metrics: [{id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false, measure_argv}],
    }),
    workspaceRoot: candidate, baselineWorkspaceRoot: baseline, candidateRef: "candidate",
  });
  const argv = [process.execPath, "measure.mjs", "input"];
  const file = join(candidate, "measure.mjs");
  await writeFile(file, source.replace('utf8"))', 'utf8")) / 2'));
  await assert.rejects(measure(argv), /measurement program/i);
  await assert.rejects(measure([process.execPath, file, "input"]), /outside the candidate/);
  await assert.rejects(measure([process.execPath, "../candidate/measure.mjs"]), /outside the candidate/);
  await assert.rejects(measure(["python3", "measure.py"]), /must exist in both/);
  await assert.rejects(measure(["python3", "-m", "measure"]), /immediate script/);
  await assert.rejects(measure(["./measure.mjs"]), /differs between workspaces/);
  await writeFile(file, source);
  await writeFile(join(candidate, "input"), "7");
  const result = await measure(argv);
  assert.equal(result.metric_readings[0]?.value, 7);
  assert.equal(result.metric_readings[0]?.runner_strategy, "paired_abba");
  const drift = 'import {appendFileSync} from "node:fs"; appendFileSync(process.argv[1], " "); console.log(5)';
  for (const cwd of [baseline, candidate]) await writeFile(join(cwd, "measure.mjs"), drift);
  await assert.rejects(measure(argv), /measurement program/i);
});

test("paired measurement keeps its program identity across reload and history eviction", async t => {
  const root = await mkdtemp(join(tmpdir(), "loopx-rounds-"));
  t.after(() => rm(root, {recursive: true, force: true}));
  const baseline = join(root, "baseline"), candidate = join(root, "candidate");
  for (const dir of [baseline, candidate]) await mkdir(dir);
  const base = bootstrapAcceptanceTree({
    goal_id: "rounds", objective: "Compare cost",
    gates: [{id: "gate.valid", title: "Correct", check_argv: [process.execPath, "-e", "process.exit(0)"]}],
    metrics: [{id: "metric.cost", metric: "cost", unit: "ms", higher_is_better: false,
      measure_argv: [process.execPath, "measure.mjs"]}],
  });
  async function collect(value: number) {
    for (const dir of [baseline, candidate]) await writeFile(join(dir, "measure.mjs"), `console.log(${value})`);
    return runAcceptanceTreeLeaves({tree: base, workspaceRoot: candidate, baselineWorkspaceRoot: baseline,
      candidateRef: "candidate-" + value});
  }
  const first = await collect(10);
  const prior = evaluateAcceptanceTree(base, first);
  const reload = (tree: typeof base) => readGoalAcceptanceTree(JSON.parse(JSON.stringify({goal_acceptance_tree: tree})), "rounds")!;
  const changed = await collect(5);
  assert.equal(changed.metric_readings[0]!.value, 5);
  assert.throws(() => evaluateAcceptanceTree(reload(prior), changed), /measurement program/i);
  assert.throws(() => evaluateAcceptanceTree(base, {gate_results: [...first.gate_results, ...changed.gate_results],
    metric_readings: [...first.metric_readings, ...changed.metric_readings]}), /measurement program/i);
  const rolled = evaluateAcceptanceTree(reload(prior), {metric_readings: Array(66).fill(first.metric_readings[0])});
  assert.equal(rolled.metrics[0]!.history.length, 64);
  assert.throws(() => evaluateAcceptanceTree(reload(rolled), changed), /measurement program/i);
  assert.equal(rolled.metrics[0]!.ratchet.best_value, 10);
  assert.throws(() => evaluateAcceptanceTree(base, {metric_readings: [
    {...first.metric_readings[0]!, measurement_program_digest: "invalid"},
  ]}), /invalid measurement program digest/);
  const revised = evolveAcceptanceTree(prior, {
    upsert_metrics: [{id: "metric.cost", metric: "revised_cost"}],
  }, null).tree;
  const restarted = evaluateAcceptanceTree(reload(revised), changed).metrics[0]!;
  assert.equal(restarted.ratchet.best_value, 5);
  assert.equal(restarted.superseded_revisions?.at(-1)?.ratchet.best_value, 10);
});

test("runAcceptanceTreeLeaves enforces two-arm baseline preconditions before recording paired_abba and rejects invalid explicit baseline paths", async () => {
  const scratch = await mkdtemp(join(tmpdir(), "loopx-tree-runner-"));
  try {
    assert.equal(parseNumericStdoutValue('{"observed_value": 12.75}\n'), 12.75);
    assert.equal(parseNumericStdoutValue("benchmark completed: 9.5 ms\n"), 9.5);
    assert.equal(parseNumericStdoutValue("no numbers here"), null);

    const candidateDir = join(scratch, "candidate");
    const baselineDir = join(scratch, "baseline");
    await mkdir(candidateDir, { recursive: true });
    await mkdir(baselineDir, { recursive: true });

    // Script logs process.cwd() to traceFile and alternates 10.0 vs 12.0 (~18% jitter > 1%)
    const traceFile = join(scratch, "samples.log");
    const jitterScript = join(scratch, "measure_jitter.mjs");
    await writeFile(
      jitterScript,
      [
        'import { appendFileSync, existsSync, readFileSync } from "node:fs";',
        `const f = ${JSON.stringify(traceFile)};`,
        'const lines = existsSync(f) ? readFileSync(f, "utf8").trim().split("\\n").filter(Boolean) : [];',
        "const n = lines.length + 1;",
        'appendFileSync(f, process.cwd() + "\\n");',
        "const val = n % 2 === 1 ? 10.0 : 12.0;",
        "console.log(JSON.stringify({ value: val }));",
      ].join("\n"),
    );

    const tree = bootstrapAcceptanceTree({
      goal_id: "runner-auto-abba",
      objective: "Reduce query latency < 15ms",
      gates: [
        {
          id: "gate.correctness",
          title: "Unit check passes",
          check_argv: [process.execPath, "-e", "process.exit(0)"],
        },
        {
          id: "gate.strict_bound",
          title: "Latency strictly < 15ms",
          threshold: { operator: "<", value: 15, unit: "ms" },
          check_argv: [process.execPath, "-e", "console.log(10.5)"],
        },
      ],
      metrics: [
        {
          id: "metric.latency",
          title: "Query latency",
          metric: "latency_ms",
          unit: "ms",
          higher_is_better: false,
          measure_argv: [process.execPath, jitterScript],
        },
      ],
    });

    // 1. Omitted baselineWorkspaceRoot with >1% jitter (10 vs 12):
    // Runs 2 probe samples in candidateDir, records truthful single_shot, and evaluateAcceptanceTree
    // escalates metric.runner_strategy to paired_abba while holding this point as diagnostic_only (no fake promotion)!
    const noBaselineReceipts = await runAcceptanceTreeLeaves({
      tree,
      workspaceRoot: candidateDir,
      candidateRef: "cand-no-baseline",
    });
    assert.deepEqual(noBaselineReceipts.executed_gate_ids, ["gate.correctness", "gate.strict_bound"]);
    assert.deepEqual(noBaselineReceipts.executed_metric_ids, ["metric.latency"]);
    assert.equal(noBaselineReceipts.gate_results[1]!.observed_value, 10.5);
    assert.equal(noBaselineReceipts.metric_readings[0]!.runner_strategy, "single_shot");
    const samplesAfterNoBase = (await readFile(traceFile, "utf8")).trim().split("\n");
    assert.equal(samplesAfterNoBase.length, 2);

    const afterNoBase = evaluateAcceptanceTree(tree, noBaselineReceipts);
    assert.equal(afterNoBase.metrics[0]!.runner_strategy, "paired_abba");
    assert.equal(afterNoBase.metrics[0]!.history[0]!.runner_strategy, "single_shot");
    assert.equal(afterNoBase.metrics[0]!.history[0]!.status, "diagnostic_only");
    assert.equal(afterNoBase.metrics[0]!.ratchet.best_value, null);

    // 2. Explicit non-existent baselineWorkspaceRoot OR identical directory fails closed with readable error
    await assert.rejects(
      () =>
        runAcceptanceTreeLeaves({
          tree: afterNoBase,
          workspaceRoot: candidateDir,
          baselineWorkspaceRoot: join(scratch, "does-not-exist"),
          candidateRef: "cand-bad-base",
        }),
      /does not exist/,
    );
    await assert.rejects(
      () =>
        runAcceptanceTreeLeaves({
          tree: afterNoBase,
          workspaceRoot: candidateDir,
          baselineWorkspaceRoot: candidateDir,
          candidateRef: "cand-same-base",
        }),
      /distinct baseline workspace/,
    );

    // 3. Valid distinct baselineWorkspaceRoot executes genuine 2-arm ABBA (2 samples in baselineDir, 2 in candidateDir) and promotes!
    await writeFile(traceFile, "");
    const pairedReceipts = await runAcceptanceTreeLeaves({
      tree: afterNoBase,
      workspaceRoot: candidateDir,
      baselineWorkspaceRoot: baselineDir,
      candidateRef: "cand-paired-1",
    });
    assert.equal(pairedReceipts.metric_readings[0]!.runner_strategy, "paired_abba");
    const pairedCwds = (await readFile(traceFile, "utf8")).trim().split("\n");
    assert.equal(pairedCwds.length, 4);
    assert.equal(pairedCwds.filter((p) => p.endsWith("baseline")).length, 2);
    assert.equal(pairedCwds.filter((p) => p.endsWith("candidate")).length, 2);

    const evaluated = evaluateAcceptanceTree(afterNoBase, pairedReceipts);
    assert.equal(evaluated.metrics[0]!.runner_strategy, "paired_abba");
    assert.equal(evaluated.metrics[0]!.history.at(-1)!.runner_strategy, "paired_abba");
    assert.equal(evaluated.metrics[0]!.history.at(-1)!.status, "promoted");
    assert.notEqual(evaluated.metrics[0]!.ratchet.best_value, null);
  } finally {
    await rm(scratch, { recursive: true, force: true });
  }
});
