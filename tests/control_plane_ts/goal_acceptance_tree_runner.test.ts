import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import {
  bootstrapAcceptanceTree,
  evaluateAcceptanceTree,
  evolveAcceptanceTree,
  projectAcceptanceTreeTurnGuidance,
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

  // L4 consecutive <1.5% stalls: emits stalled_l4_branching anchored to best verified checkpoint
  const stall1 = evaluateAcceptanceTree(healthy, {
    candidate_ref: "cand-stall-1",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 11.95 },
    ],
    metric_readings: [{ metric_id: mid, value: 11.95, candidate_ref: "cand-stall-1", turn_index: 2 }],
  });
  const stall2 = evaluateAcceptanceTree(stall1, {
    candidate_ref: "cand-stall-2",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 11.9 },
    ],
    metric_readings: [{ metric_id: mid, value: 11.9, candidate_ref: "cand-stall-2", turn_index: 3 }],
  });
  const l4Guidance = projectAcceptanceTreeTurnGuidance(stall2);
  assert.notEqual(l4Guidance, null);
  assert.equal(l4Guidance!.kind, "stalled_l4_branching");
  assert.equal(
    l4Guidance!.recommended_action,
    "branch_counterfactual_architecture_from_best_checkpoint",
  );
  assert.equal(l4Guidance!.stalled_metrics[0]!.best_candidate_ref, "cand-stall-2");
});

test("runAcceptanceTreeLeaves executes non-shell GateNode check_argv, parses strict threshold output, and auto-escalates >1% jitter MetricNode to paired_abba", async () => {
  const scratch = await mkdtemp(join(tmpdir(), "loopx-tree-runner-"));
  try {
    assert.equal(parseNumericStdoutValue('{"observed_value": 12.75}\n'), 12.75);
    assert.equal(parseNumericStdoutValue("benchmark completed: 9.5 ms\n"), 9.5);
    assert.equal(parseNumericStdoutValue("no numbers here"), null);

    // Script emitting alternating values (10.0 vs 11.0 -> ~9.5% jitter > 1%) to trigger Turn-0 auto paired_abba
    const counterFile = join(scratch, "counter.txt");
    const jitterScript = join(scratch, "measure_jitter.mjs");
    await writeFile(
      jitterScript,
      [
        'import { readFileSync, writeFileSync, existsSync } from "node:fs";',
        `const f = ${JSON.stringify(counterFile)};`,
        'const n = existsSync(f) ? Number(readFileSync(f, "utf8")) + 1 : 1;',
        "writeFileSync(f, String(n));",
        "const val = n % 2 === 1 ? 10.0 : 11.0;",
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

    const receipts = await runAcceptanceTreeLeaves({
      tree,
      workspaceRoot: scratch,
      candidateRef: "cand-run-1",
    });
    assert.deepEqual(receipts.executed_gate_ids, ["gate.correctness", "gate.strict_bound"]);
    assert.deepEqual(receipts.executed_metric_ids, ["metric.latency"]);
    assert.equal(receipts.gate_results[1]!.observed_value, 10.5);
    // Because Turn-0 probe saw >1% jitter (10 vs 11), runner automatically executed paired_abba in the same run!
    assert.equal(receipts.metric_readings[0]!.runner_strategy, "paired_abba");

    const evaluated = evaluateAcceptanceTree(tree, receipts);
    assert.equal(evaluated.metrics[0]!.runner_strategy, "paired_abba");
    assert.equal(evaluated.metrics[0]!.history[0]!.runner_strategy, "paired_abba");
    assert.equal(evaluated.metrics[0]!.history[0]!.status, "promoted");
    assert.equal(evaluated.metrics[0]!.ratchet.best_value, 10.5);
  } finally {
    await rm(scratch, { recursive: true, force: true });
  }
});
