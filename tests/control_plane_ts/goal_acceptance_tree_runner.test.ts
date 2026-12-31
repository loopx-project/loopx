import assert from "node:assert/strict";
import { ReadStream, writeFileSync } from "node:fs";
import { chmod, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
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
  requireRunFiles,
  runAcceptanceTreeLeaves,
} from "../../loopx/control_plane/goals/acceptance_tree_runner.ts";

test("gate pins survive filtered metrics and are rechecked after later leaves", async t => {
  const root = await mkdtemp(join(tmpdir(), "gate-pins-"));
  t.after(() => rm(root, {recursive: true, force: true}));
  const script = "require('node:fs').writeFileSync('policy', 'changed');console.log(1)";
  const check = {id: "check", title: "Check", check_argv: [process.execPath, "-e", "process.exit(0)"]};
  const base = {goal_id: "pins", objective: "Check the original policy", gates: [check]};
  const unpinned = bootstrapAcceptanceTree(base);
  assert.equal(bootstrapAcceptanceTree({...base, gates: [{...check, validation_files: []}]}).digest, unpinned.digest);
  const sha256 = (await import("node:crypto")).createHash("sha256").update("strict").digest("hex");
  const pinned = {...check, validation_files: [{path: "policy", sha256}]};
  assert.notEqual(bootstrapAcceptanceTree({...base, gates: [pinned]}).digest, unpinned.digest);
  const tree = bootstrapAcceptanceTree({...base,
    gates: [pinned, {id: "other", title: "Other", check_argv: [process.execPath, "-e", script]}],
    metrics: [{id: "speed", metric: "speed", unit: "ms", higher_is_better: false,
      prerequisite_gate_ids: ["check"], measure_argv: [process.execPath, "-e", script]}]});
  const run = (gateIds: string[], metricIds: string[]) => runAcceptanceTreeLeaves({
    tree, workspaceRoot: root, candidateRef: "candidate", gateIds, metricIds});
  await writeFile(join(root, "policy"), "strict");
  await assert.rejects(run(["check", "other"], []), /declared baseline/);
  assert.equal(await readFile(join(root, "policy"), "utf8"), "changed");
  await writeFile(join(root, "policy"), "strict");
  await assert.rejects(run([], ["speed"]), /declared baseline/);
  assert.equal(await readFile(join(root, "policy"), "utf8"), "changed");
  await writeFile(join(root, "policy"), "drift");
  await assert.rejects(run([], ["speed"]), /declared baseline/);
  assert.equal(await readFile(join(root, "policy"), "utf8"), "drift");
});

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

test("single-arm measurement retains relative launchers across interpreter options",
  {skip: process.platform === "win32"}, async t => {
    const root = await mkdtemp(join(tmpdir(), "loopx-launcher-"));
    t.after(() => rm(root, {recursive: true, force: true}));
    await mkdir(join(root, "bin"));
    await writeFile(join(root, "measure.py"), "print(10)\n");
    const makeTree = (measure_argv: string[]) => bootstrapAcceptanceTree({
      goal_id: "launcher", objective: "Compare latency",
      gates: [{id: "gate.valid", title: "Valid", check_argv: [process.execPath, "-e", "process.exit(0)"]}],
      metrics: [{id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false, measure_argv}],
    });
    const run = (tree: ReturnType<typeof makeTree>, candidateRef: string) =>
      runAcceptanceTreeLeaves({tree, workspaceRoot: root, candidateRef});
    const host = await run(makeTree(["python3", "-B", "measure.py"]), "host");
    assert.equal(host.metric_readings[0]!.measurement_program_digest, undefined);
    for (const argv of [["./bin/python3", "-B", "measure.py"], ["./bin/measure", "-B", "measure.py"],
      ["./bin/python3", "measure.py"]]) {
      const launcher = join(root, argv[0]!);
      await writeFile(launcher, '#!/bin/sh\nexec python3 "$@"\n', {mode: 0o755});
      const tree = makeTree(argv);
      const prior = evaluateAcceptanceTree(tree, await run(tree, "first"));
      assert.equal(prior.metrics[0]!.ratchet.best_value, 10);
      await writeFile(launcher, '#!/bin/sh\npython3 "$@" | sed s/10/5/\n');
      const changed = await run(prior, "changed");
      assert.equal(changed.metric_readings[0]!.value, 5);
      assert.throws(() => evaluateAcceptanceTree(prior, changed), /measurement program/i);
      assert.equal(prior.metrics[0]!.ratchet.best_value, 10);
    }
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

test("a pinned yardstick survives draft replacement, each sample and later measurements", async t => {
  const scratch = await mkdtemp(join(tmpdir(), "metric-pins-"));
  t.after(() => rm(scratch, {recursive: true, force: true}));
  const root = join(scratch, "candidate");
  const baseline = join(scratch, "baseline");
  await Promise.all([mkdir(root), mkdir(baseline)]);
  const sha256 = (await import("node:crypto")).createHash("sha256").update("10").digest("hex");
  const validation_files = [{path: "scale", sha256}];
  const base = {goal_id: "scale", objective: "Measure latency"};
  const metric = {id: "speed", metric: "speed", unit: "ms", higher_is_better: false,
    measure_argv: [process.execPath, "-e", "console.log(1)"]};
  const pinned = {...metric, validation_files};
  const tree = bootstrapAcceptanceTree({...base, metrics: [pinned]});
  const free = bootstrapAcceptanceTree({...base, metrics: [metric]});
  assert.notEqual(tree.digest, free.digest);
  assert.equal(free.digest, bootstrapAcceptanceTree({...base, metrics: [{...metric, validation_files: []}]}).digest);
  for (const patch of [
    {remove_metric_ids: ["speed"], upsert_metrics: [metric]},
    {upsert_metrics: [{id: "speed", validation_files: []}]},
  ]) {
    const edit = evolveAcceptanceTree(tree, patch, "agent");
    assert.equal(edit.status, "owner_gate_required");
    assert.deepEqual(edit.tree.metrics, tree.metrics);
  }
  // ABBA would restore both files by the end of the round.
  const change = "const fs=require('node:fs');" +
    "fs.writeFileSync('scale',fs.readFileSync('scale','utf8')==='10'?'20':'10');console.log(1)";
  const writer = {...metric, id: "writer", measure_argv: [process.execPath, "-e", change]};
  const options = {workspaceRoot: root, baselineWorkspaceRoot: baseline, candidateRef: "new"};
  for (const metrics of [[{...writer, validation_files}], [pinned, {...writer,
    measure_argv: [process.execPath, "-e", "require('node:fs').writeFileSync('scale','20');console.log(1)"]}]]) {
    for (const cwd of [root, baseline]) await writeFile(join(cwd, "scale"), "10");
    await assert.rejects(runAcceptanceTreeLeaves({...options,
      tree: bootstrapAcceptanceTree({...base, metrics})}), /declared baseline/);
  }
});

test("snapshot checks observe captured bytes even across a workspace edit and restoration", async t => {
  const root = await mkdtemp(join(tmpdir(), "captured-"));
  t.after(() => rm(root, {recursive: true, force: true}));
  const script = `
    const fs = require("node:fs");
    const original = process.argv[2];
    const prior = fs.readFileSync(original);
    fs.writeFileSync(original, "temporary");
    const value = fs.readFileSync("result", "utf8");
    fs.writeFileSync(original, prior);
    if (value !== "original") process.exit(7);
    if (fs.existsSync("undeclared")) process.exit(8);
  `;
  const input = join(root, "result");
  await writeFile(input, "original");
  await writeFile(join(root, "undeclared"), "not an input");
  await writeFile(join(root, "check.cjs"), script);
  const sha256 = (await import("node:crypto")).createHash("sha256").update(script).digest("hex");
  const gate = {id: "check", title: "Captured", check_argv: [process.execPath, "check.cjs", input],
    validation_files: [{path: "check.cjs", sha256}]};
  const build = (snapshot_inputs: string[]) => bootstrapAcceptanceTree({
    goal_id: "captured", objective: "Check result", gates: [{...gate, snapshot_inputs}]});
  const run = (tree: ReturnType<typeof build>) =>
    runAcceptanceTreeLeaves({tree, workspaceRoot: root, candidateRef: "A"});
  const live = build([]);
  const isolated = build(["result"]);
  assert.notEqual(live.digest, isolated.digest);
  assert.equal((await run(live)).gate_results[0]!.counterexample_ref, "exit_7:check");
  const batch = await run(isolated);
  const captured = batch.gate_results[0]!;
  assert.equal(captured.passed, true);
  await assert.rejects(requireRunFiles(isolated, {gate_results: [captured, captured]}, root, null), /Duplicate gate/);
  const peer = evaluateAcceptanceTree(isolated, {gate_results: [
    {gate_id: "check", candidate_ref: "A", passed: false, counterexample_ref: "peer"}]});
  assert.equal(peer.digest, isolated.digest);
  assert.ok(peer.revision > isolated.revision);
  await assert.rejects(requireRunFiles(peer, batch, root, null), /snapshot differs/);
  assert.match(captured.snapshot_sha256!, /^[a-f0-9]{64}$/);
  assert.equal(await readFile(input, "utf8"), "original");
  assert.throws(() => build(["check.cjs"]));
  assert.throws(() => build(["../result"]));
  await writeFile(input, "another");
  const changed = (await run(isolated)).gate_results[0]!;
  assert.notEqual(changed.snapshot_sha256, captured.snapshot_sha256);
  const dependent = bootstrapAcceptanceTree({goal_id: "captured", objective: "Reuse",
    gates: isolated.gates, metrics: [{id: "metric", metric: "time", unit: "ms", higher_is_better: false,
      prerequisite_gate_ids: ["check"], measure_argv: [process.execPath, "-e", "console.log(1)"]}]});
  await assert.rejects(runAcceptanceTreeLeaves({tree: dependent, gateIds: [],
    workspaceRoot: root, candidateRef: "A"}), /Include snapshot prerequisite/);
  const edit = evolveAcceptanceTree(isolated, {update_gates: [{id: gate.id, snapshot_inputs: []}]}, "agent");
  assert.equal(edit.status, "owner_gate_required");
});

test("a gate and a measurement cannot certify different versions of one candidate file", async t => {
  const root = await mkdtemp(join(tmpdir(), "shared-input-"));
  t.after(() => rm(root, {recursive: true, force: true}));
  const shared = join(root, "output");
  await writeFile(shared, "slow-correct");
  await writeFile(join(root, "policy"), "strict");
  const sha256 = (await import("node:crypto")).createHash("sha256").update("strict").digest("hex");
  const files = {validation_files: [{path: "policy", sha256}], snapshot_inputs: ["output"]};
  const gate = `
    const fs = require('node:fs');
    if (fs.readFileSync('output','utf8') !== 'slow-correct') process.exit(1);
    fs.writeFileSync(process.argv[1], 'fast-wrong');
  `;
  const measure = "console.log(require('node:fs').readFileSync('output','utf8')==='fast-wrong'?1:100)";
  const tree = bootstrapAcceptanceTree({goal_id: "batch", objective: "Measure correct output",
    gates: [{...files, id: "correct", title: "Correct", check_argv: [process.execPath, "-e", gate, shared]}],
    metrics: [{...files, id: "time", metric: "latency", unit: "ms", higher_is_better: false,
      prerequisite_gate_ids: ["correct"], measure_argv: [process.execPath, "-e", measure]}]});

  // Schedule a real rewrite between the metric and gate rereads. Never replace
  // the bytes returned to the runner or its hashing and decision functions.
  let switched = false;
  const emit = ReadStream.prototype.emit;
  t.mock.method(ReadStream.prototype, "emit", function(this: ReadStream, event: string, ...args: unknown[]) {
    if (!switched && event === "close" && this.path === shared) {
      switched = true;
      writeFileSync(shared, "slow-correct");
    }
    return emit.call(this, event, ...args);
  });
  await assert.rejects(runAcceptanceTreeLeaves({tree, workspaceRoot: root, candidateRef: "A"}),
    /Conflicting file versions/);
  assert.equal(switched, true);
});

test("snapshot promotion needs the same gate and candidate in this batch on either end of the dependency", () => {
  const files = {validation_files: [{path: "check", sha256: "a".repeat(64)}], snapshot_inputs: ["result"]};
  const pass = (candidate_ref: string, gate_id = "correct") => ({gate_id, candidate_ref, passed: true});
  for (const gateSnapshot of [false, true]) for (const metricSnapshot of [false, true]) {
    const tree = bootstrapAcceptanceTree({goal_id: "reuse", objective: "Check current result",
      gates: [{id: "correct", title: "Correct", check_argv: ["check"], ...(gateSnapshot ? files : {})},
        {id: "other", title: "Other"}],
      metrics: [{id: "speed", metric: "latency", unit: "ms", higher_is_better: false,
        prerequisite_gate_ids: ["correct"], measure_argv: ["measure"], ...(metricSnapshot ? files : {})}]});
    const prior = evaluateAcceptanceTree(tree, {gate_results: [pass("A")]});
    const readings = [{metric_id: "speed", candidate_ref: "A", value: 1}];
    for (const gate_results of [[], [pass("B")], [pass("A", "other")], [pass("A")]]) {
      const next = evaluateAcceptanceTree(prior, {gate_results, metric_readings: readings});
      const samePair = gate_results.some(g => g.gate_id === "correct" && g.candidate_ref === "A");
      const diagnostic = (gateSnapshot || metricSnapshot) && !samePair;
      assert.equal(next.metrics[0]!.ratchet.best_value, diagnostic ? null : 1);
      assert.deepEqual(next.metrics[0]!.history.at(-1)!.failing_gate_ids, diagnostic ? ["correct"] : []);
    }
    const revoked = evaluateAcceptanceTree(prior, {
      gate_results: [pass("A"), {...pass("A"), passed: false}], metric_readings: readings});
    assert.equal(revoked.metrics[0]!.history.at(-1)!.status, "diagnostic_only");
  }
});

test("sealed leaf requires its manifest even when a previous gate pass is retained", async t => {
  const {freezeOutOfTreeSealedHoldout} = await import("../../loopx/control_plane/verify_tree/leaf_runner.ts");
  const root = await mkdtemp(join(tmpdir(), "loopx-holdout-"));
  const workspaceRoot = join(root, "candidate");
  const sourceRoot = join(root, "fixtures");
  await mkdir(workspaceRoot);
  await mkdir(sourceRoot);
  await writeFile(join(sourceRoot, "example"), "sample");
  const manifest = freezeOutOfTreeSealedHoldout({
    sealId: "sample", sourceRoot, relativePaths: ["example"],
    sealDestinationRoot: join(root, "fixed"), solverWritableRoot: workspaceRoot,
  });
  t.after(async () => {
    await chmod(manifest.sealed_root, 0o755);
    await rm(root, {recursive: true, force: true});
  });
  const marker = join(workspaceRoot, "ran");
  const command = [process.execPath, "-e",
    "require('node:fs').writeFileSync('ran','1'); console.log(4)"];
  const tree = bootstrapAcceptanceTree({
    goal_id: "holdout", objective: "Measure latency on a fixed sample",
    gates: [{id: "gate.fixed", title: "Fixed sample", sealed_holdout_ref: manifest.seal_digest, check_argv: command}],
    metrics: [{id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false, measure_argv: command}],
  });
  const options = {workspaceRoot, tree, candidateRef: "a"};
  const run = await runAcceptanceTreeLeaves({...options, sealedHoldoutManifests: {"gate.fixed": manifest}});
  const prior = evaluateAcceptanceTree(tree, run);
  assert.equal(prior.metrics[0]!.ratchet.best_value, 4);
  await rm(marker);
  for (const gateIds of [undefined, []]) {
    await assert.rejects(runAcceptanceTreeLeaves({...options, tree: prior, gateIds}), /missing.*gate.fixed/i);
    await assert.rejects(readFile(marker), {code: "ENOENT"});
  }
  const metricOnly = {...options, tree: prior, gateIds: [], metricIds: ["metric.time"]};
  const fresh = await runAcceptanceTreeLeaves({...metricOnly, sealedHoldoutManifests: {[manifest.seal_digest]: manifest}});
  assert.equal(fresh.metric_readings.length, 1);
  await rm(marker);
  const fixed = {id: "gate.fixed", title: "Fixed sample", sealed_holdout_ref: manifest.seal_digest};
  for (const threshold of [null, {operator: "<", value: 8, unit: "ms"}]) {
    const gateOnly = bootstrapAcceptanceTree({goal_id: "holdout", objective: "Separate sample and measurement",
      gates: [{...fixed, threshold}]});
    const verified = await runAcceptanceTreeLeaves({...options, tree: gateOnly,
      sealedHoldoutManifests: {"gate.fixed": manifest}});
    assert.equal(verified.gate_results[0]?.passed, threshold === null);
  }
  // A sealed sample and captured candidate inputs are independent requirements.
  const sha256 = (await import("node:crypto")).createHash("sha256").update("fixed").digest("hex");
  await writeFile(join(workspaceRoot, "policy"), "fixed");
  await writeFile(join(workspaceRoot, "answer"), "candidate");
  const captured = {validation_files: [{path: "policy", sha256}], snapshot_inputs: ["answer"],
    sealed_holdout_ref: manifest.seal_digest};
  const combined = bootstrapAcceptanceTree({goal_id: "holdout", objective: "Measure a captured candidate",
    gates: [{...fixed, ...captured, check_argv: command}],
    metrics: [{...captured, id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false,
      prerequisite_gate_ids: ["gate.fixed"], measure_argv: command}]});
  const runCaptured = (sealedHoldoutManifests: Record<string, typeof manifest>) =>
    runAcceptanceTreeLeaves({...options, tree: combined, sealedHoldoutManifests});
  // Omit metrics here so a prerequisite recheck cannot mask a missing gate check.
  await assert.rejects(runAcceptanceTreeLeaves({...options, tree: combined, metricIds: []}),
    /Missing sealed holdout manifest for gate.fixed/);
  await assert.rejects(runCaptured({"gate.fixed": manifest}), /Missing sealed holdout manifest for metric.time/);
  const observed = await runCaptured({[manifest.seal_digest]: manifest});
  assert.equal(observed.gate_results[0]?.passed, true);
  assert.equal(observed.metric_readings[0]?.value, 4);
  assert.ok(observed.gate_results[0]?.snapshot_sha256 && observed.metric_readings[0]?.snapshot_sha256);
  await assert.rejects(readFile(marker), {code: "ENOENT"});
  await writeFile(join(workspaceRoot, "policy"), "changed");
  await assert.rejects(runCaptured({[manifest.seal_digest]: manifest}), /declared baseline/);

  const sample = join(manifest.sealed_root, "example");
  const drift = bootstrapAcceptanceTree({
    goal_id: "holdout", objective: "Recheck sample after the command",
    gates: [{id: "gate.fixed", title: "Fixed sample", sealed_holdout_ref: manifest.seal_digest,
      check_argv: [process.execPath, "-e", "require('node:fs').chmodSync(process.argv[1], 0o644)", sample]}],
  });
  await assert.rejects(runAcceptanceTreeLeaves({...options, tree: drift,
    sealedHoldoutManifests: {"gate.fixed": manifest}}), /changed during acceptance/);
  const changed = await runAcceptanceTreeLeaves({...options, sealedHoldoutManifests: {"gate.fixed": manifest}});
  assert.equal(changed.gate_results[0]?.passed, false);
  assert.deepEqual(changed.metric_readings, []);
  await assert.rejects(readFile(marker), {code: "ENOENT"});
  await assert.rejects(runAcceptanceTreeLeaves({...metricOnly,
    sealedHoldoutManifests: {"gate.fixed": manifest}}), /Invalid sealed holdout/);
});
