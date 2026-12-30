import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { chmod, mkdir, mkdtemp, rm, stat, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { mutateGoalAcceptanceTree } from "../../loopx/control_plane/goals/acceptance_authority.ts";
import { projectGoalAcceptance } from "../../loopx/control_plane/goals/acceptance_contract.ts";
import {
  METRIC_POINT_STATUSES as BFQ_METRIC_POINT_STATUSES,
  METRIC_RUNNER_STRATEGIES as BFQ_METRIC_RUNNER_STRATEGIES,
} from "../../loopx/control_plane/capabilities/benchmark_frontier_qualification.ts";
import {
  METRIC_POINT_STATUSES,
  readGoalAcceptanceTree,
  projectGoalAcceptanceTree,
  METRIC_RUNNER_STRATEGIES,
} from "../../loopx/control_plane/goals/acceptance_tree.ts";
import {
  bootstrapAcceptanceTree,
  evaluateAcceptanceTree,
  evolveAcceptanceTree,
  freezeOutOfTreeSealedHoldout,
  probeMetricVariance,
  resolveAcceptanceTreeOwnerGate,
  runAdaptiveMetricLeaf,
  runPairedAbbaLeaf,
  verifyHeldOutVerifyTreeAttestation,
  verifyOutOfTreeSealedHoldout,
} from "../../loopx/control_plane/verify_tree/index.ts";
import { authorityProjectionFixture, todoFixtureRecord } from "./authority_projection_fixture.ts";

function buildSignedAttestation(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    schema_version: "held_out_verify_tree_attestation_v0",
    pack_id: "loopx-core-deep",
    tier: "L2_private_deep",
    candidate_core_sha: "a".repeat(40),
    pinned_tree_sha: "b".repeat(40),
    manifest_sha256: "c".repeat(64),
    passed_count: 14,
    failed_count: 0,
    skipped_count: 0,
    exit_code: 0,
    generated_at: "2026-12-10T08:00:00Z",
    ...overrides,
  };
  const keys = Object.keys(payload).filter((k) => k !== "attestation_sha256").sort();
  const canonical = `{${keys.map((k) => `${JSON.stringify(k)}:${JSON.stringify(payload[k])}`).join(",")}}`;
  payload.attestation_sha256 = createHash("sha256").update(canonical).digest("hex");
  return payload;
}

test("explicit inspection distinguishes a missing default command from an unverified result", () => {
  const input = { goal_id: "setup", objective: "Preserve the release behavior" };
  const bare = bootstrapAcceptanceTree(input);
  const inspect = (tree: typeof bare) =>
    projectGoalAcceptanceTree({ goal_acceptance_tree: tree }, input.goal_id, { inspectTree: true });
  const stored = structuredClone(bare);
  const view = inspect(bare);
  assert.match(String(view?.setup_hint), /evolve-tree.*update_gates.*check_argv/);
  assert.equal(view?.turn_guidance, undefined);
  assert.deepEqual(bare, stored);
  assert.equal(projectGoalAcceptanceTree({goal_acceptance_tree: bare}, input.goal_id)?.setup_hint, undefined);
  assert.equal(projectGoalAcceptanceTree({}, input.goal_id, {inspectTree: true}), null);
  const gate = { id: bare.gates[0].id, title: "Existing check" };
  for (const custom of [
    { ...gate, check_argv: ["verify"] },
    { ...gate, threshold: { operator: "<=", value: 1, unit: "ms" } },
    { ...gate, external_pack_id: "external" },
    { ...gate, added_by: "owner" },
    { ...gate, id: "gate.manual" },
  ]) {
    const tree = bootstrapAcceptanceTree({ ...input, gates: [custom] });
    assert.equal(tree.gates[0].verdict, "unverified");
    assert.equal(inspect(tree)?.setup_hint, undefined);
  }
});

test("cold-start bootstrapAcceptanceTree uses zero-regex deterministic skeleton and adapts climbing_curve vs compact_gates from structured metrics", () => {
  // Bare cold-start with numeric prose ("<= 15ms", "<=4 跳") never regex-guesses thresholds or metrics
  const bareProseTree = bootstrapAcceptanceTree({
    goal_id: "cli-retrieval-bare",
    objective: "Optimize <=4 跳 multi-hop retrieval: P99 <= 15ms, RSS <= 256MB, maximize recall",
    sealed_holdout_ref: `sha256:${"e".repeat(64)}`,
  });
  assert.equal(bareProseTree.capability_profile.first_screen_mode, "compact_gates");
  assert.equal(bareProseTree.capability_profile.out_of_tree_seal_active, true);
  assert.equal(bareProseTree.capability_profile.active_tier, "auto_escalated");
  assert.deepEqual(
    bareProseTree.gates.map((g) => g.id),
    ["gate.correctness_invariants", "gate.tier2_sealed_holdout"],
  );
  assert.equal(bareProseTree.metrics.length, 0);

  // Structured quantitative declaration turns on climbing_curve automatically without manual Research Mode
  const quantTree = bootstrapAcceptanceTree({
    goal_id: "cli-retrieval",
    objective: "Optimize composable CLI trajectory search latency <= 15ms while preserving recall",
    sealed_holdout_ref: `sha256:${"e".repeat(64)}`,
    gates: [
      { id: "gate.correctness_invariants", title: "Functional invariants pass" },
      {
        id: "gate.target_threshold",
        title: "P99 latency <= 15ms",
        threshold: { operator: "<=", value: 15, unit: "ms" },
      },
      {
        id: "gate.tier2_sealed_holdout",
        title: "Out-of-tree Tier-2 holdout integrity holds",
        sealed_holdout_ref: `sha256:${"e".repeat(64)}`,
      },
    ],
    metrics: [
      {
        id: "metric.latency",
        title: "End-to-end latency",
        metric: "latency_ms",
        unit: "ms",
        higher_is_better: false,
      },
    ],
  });
  assert.equal(quantTree.capability_profile.first_screen_mode, "climbing_curve");
  assert.equal(quantTree.capability_profile.out_of_tree_seal_active, true);
  assert.equal(quantTree.capability_profile.active_tier, "auto_escalated");
  assert.equal(quantTree.gates.length, 3);
  assert.equal(quantTree.metrics.length, 1);
  assert.equal(quantTree.metrics[0]!.higher_is_better, false);
  assert.deepEqual(
    quantTree.metrics[0]!.prerequisite_gate_ids,
    quantTree.gates.map((g) => g.id).sort(),
  );

  const bugfixTree = bootstrapAcceptanceTree({
    goal_id: "fix-crash",
    objective: "Fix null pointer crash when reloading empty configuration file",
  });
  assert.equal(bugfixTree.capability_profile.first_screen_mode, "compact_gates");
  assert.equal(bugfixTree.capability_profile.active_tier, "default_on");
  assert.equal(bugfixTree.metrics.length, 0);
  assert.equal(bugfixTree.gates.length, 1);
});

test("Meta-Invariant M1 degrades MetricNode readings to diagnostic_only whenever any prerequisite GateNode fails or is unverified", () => {
  const tree0 = bootstrapAcceptanceTree({
    goal_id: "kernel-opt",
    objective: "Optimize RMSNorm kernel latency <= 15ms",
    gates: [
      { id: "gate.correctness_invariants", title: "Functional invariants pass" },
      {
        id: "gate.target_threshold",
        title: "Latency <= 15ms",
        threshold: { operator: "<=", value: 15, unit: "ms" },
      },
    ],
    metrics: [
      {
        id: "metric.latency",
        title: "Kernel latency",
        metric: "latency_ms",
        unit: "ms",
        higher_is_better: false,
      },
    ],
  });
  const metricId = tree0.metrics[0]!.id;

  // Attempt metric promotion before gates pass -> M1 voids promotion to diagnostic_only
  const tree1 = evaluateAcceptanceTree(tree0, {
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: false, counterexample_ref: "nan_on_fp16_tail" },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 8.2 },
    ],
    metric_readings: [
      { metric_id: metricId, value: 8.2, candidate_ref: "cand-broken-fast", turn_index: 1 },
    ],
  });
  assert.equal(tree1.metrics[0]!.history[0]!.status, "diagnostic_only");
  assert.deepEqual(tree1.metrics[0]!.history[0]!.failing_gate_ids, ["gate.correctness_invariants"]);
  assert.equal(tree1.metrics[0]!.ratchet.best_value, null);
  assert.equal(tree1.milestone_status, "blocked_m1_prerequisite");

  const passingGates = [
    { gate_id: "gate.correctness_invariants", passed: true },
    { gate_id: "gate.target_threshold", passed: true, observed_value: 8.2 },
  ];

  // High-jitter (>1%) single_shot reading records truthful runner_strategy="single_shot" and waits for real paired_abba before promoting!
  const tree2NoisyProbe = evaluateAcceptanceTree(tree1, {
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 14.0 },
    ],
    metric_readings: [
      {
        metric_id: metricId,
        value: 14.0,
        candidate_ref: "cand-noisy-single",
        turn_index: 2,
        relative_variance: 0.025,
      },
    ],
  });
  assert.equal(tree2NoisyProbe.metrics[0]!.history.at(-1)!.runner_strategy, "single_shot");
  assert.equal(tree2NoisyProbe.metrics[0]!.history.at(-1)!.status, "diagnostic_only");
  assert.equal(tree2NoisyProbe.metrics[0]!.ratchet.best_value, null);
  assert.equal(tree2NoisyProbe.metrics[0]!.runner_strategy, "paired_abba");
  assert.equal(tree2NoisyProbe.capability_profile.paired_abba_active, true);
  assert.equal(tree2NoisyProbe.milestone_status, "gates_verified");

  // Real paired_abba execution promotes baseline & best_value and records runner_strategy="paired_abba"
  const tree2 = evaluateAcceptanceTree(tree2NoisyProbe, {
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 14.0 },
    ],
    metric_readings: [
      {
        metric_id: metricId,
        value: 14.0,
        candidate_ref: "cand-baseline",
        turn_index: 2,
        relative_variance: 0.004,
        runner_strategy: "paired_abba",
      },
    ],
  });
  assert.equal(tree2.metrics[0]!.history.at(-1)!.runner_strategy, "paired_abba");
  assert.equal(tree2.metrics[0]!.history.at(-1)!.status, "promoted");
  assert.equal(tree2.metrics[0]!.ratchet.baseline_value, 14.0);
  assert.equal(tree2.metrics[0]!.ratchet.best_value, 14.0);
  assert.equal(tree2.metrics[0]!.runner_strategy, "paired_abba");
  assert.equal(tree2.capability_profile.paired_abba_active, true);
  assert.equal(tree2.milestone_status, "ratchet_promoted");

  // Same-candidate M1 provenance invariant: a NEW candidate submitting a metric reading BEFORE its own gate checks
  // MUST NOT inherit cand-baseline's passing gates and MUST stay diagnostic_only!
  const treeUnverifiedNext = evaluateAcceptanceTree(tree2, {
    metric_readings: [
      {
        metric_id: metricId,
        value: 9.0,
        candidate_ref: "cand-unverified-b",
        turn_index: 3,
        runner_strategy: "paired_abba",
      },
    ],
  });
  assert.equal(treeUnverifiedNext.metrics[0]!.history.at(-1)!.status, "diagnostic_only");
  assert.equal(treeUnverifiedNext.metrics[0]!.ratchet.best_value, 14.0);
  assert.equal(treeUnverifiedNext.metrics[0]!.ratchet.best_candidate_ref, "cand-baseline");

  // Self-calibrating plateau (distinct_candidates >= 3): after a noise-cleared productive drop (14.0 -> 11.0),
  // two consecutive tail-decayed micro-steps (10.98, 10.97) with zero residual jitter trigger L4 counterfactual escalation,
  // while a subsequent breakthrough (8.5) resets stall state cleanly!
  const tree2b = evaluateAcceptanceTree(tree2, {
    gate_results: passingGates,
    metric_readings: [
      {
        metric_id: metricId,
        value: 11.0,
        candidate_ref: "cand-step-1",
        turn_index: 3,
        relative_variance: 0,
        runner_strategy: "paired_abba",
      },
    ],
  });
  assert.equal(tree2b.metrics[0]!.ratchet.best_value, 11.0);
  assert.equal(tree2b.metrics[0]!.ratchet.consecutive_stall_count, 0);
  assert.equal(tree2b.metrics[0]!.ratchet.l4_counterfactual_escalated, false);

  const tree3 = evaluateAcceptanceTree(tree2b, {
    gate_results: passingGates,
    metric_readings: [
      {
        metric_id: metricId,
        value: 10.98,
        candidate_ref: "cand-tiny-1",
        turn_index: 4,
        relative_variance: 0,
        runner_strategy: "paired_abba",
      },
    ],
  });
  assert.equal(tree3.metrics[0]!.ratchet.consecutive_stall_count, 1);
  assert.equal(tree3.metrics[0]!.ratchet.l4_counterfactual_escalated, false);

  const tree4 = evaluateAcceptanceTree(tree3, {
    gate_results: passingGates,
    metric_readings: [
      {
        metric_id: metricId,
        value: 10.97,
        candidate_ref: "cand-tiny-2",
        turn_index: 5,
        relative_variance: 0,
        runner_strategy: "paired_abba",
      },
    ],
  });
  assert.equal(tree4.metrics[0]!.ratchet.consecutive_stall_count, 2);
  assert.equal(tree4.metrics[0]!.ratchet.l4_counterfactual_escalated, true);
  assert.equal(tree4.milestone_status, "stalled_l4_branching");

  const tree5 = evaluateAcceptanceTree(tree4, {
    gate_results: passingGates,
    metric_readings: [
      {
        metric_id: metricId,
        value: 8.5,
        candidate_ref: "cand-breakthrough",
        turn_index: 6,
        relative_variance: 0,
        runner_strategy: "paired_abba",
      },
    ],
  });
  assert.equal(tree5.metrics[0]!.ratchet.best_value, 8.5);
  assert.equal(tree5.metrics[0]!.ratchet.best_candidate_ref, "cand-breakthrough");
  assert.equal(tree5.metrics[0]!.ratchet.consecutive_stall_count, 0);
  assert.equal(tree5.metrics[0]!.ratchet.l4_counterfactual_escalated, false);

  // Mixed-candidate single batch preserves earlier candidate's passing gates identically to sequential submission
  const batchBase = bootstrapAcceptanceTree({
    goal_id: "batch-parity",
    objective: "Optimize kernel latency <= 15ms",
    gates: [
      { id: "gate.correctness_invariants", title: "Functional invariants pass" },
      {
        id: "gate.target_threshold",
        title: "Latency <= 15ms",
        threshold: { operator: "<=", value: 15, unit: "ms" },
      },
    ],
    metrics: [
      { id: "metric.latency", metric: "latency_ms", unit: "ms", higher_is_better: false },
    ],
  });
  const batchMetricId = batchBase.metrics[0]!.id;
  const batched = evaluateAcceptanceTree(batchBase, {
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true, candidate_ref: "cand-fast-9" },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 9.0, candidate_ref: "cand-fast-9" },
      { gate_id: "gate.correctness_invariants", passed: true, candidate_ref: "cand-slow-12" },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 12.0, candidate_ref: "cand-slow-12" },
    ],
    metric_readings: [
      { metric_id: batchMetricId, value: 9.0, candidate_ref: "cand-fast-9", turn_index: 1 },
      { metric_id: batchMetricId, value: 12.0, candidate_ref: "cand-slow-12", turn_index: 2 },
    ],
  });
  assert.equal(batched.metrics[0]!.history[0]!.status, "promoted");
  assert.equal(batched.metrics[0]!.history[1]!.status, "regressed");
  assert.equal(batched.metrics[0]!.ratchet.best_value, 9.0);
  assert.equal(batched.metrics[0]!.ratchet.best_candidate_ref, "cand-fast-9");

  // Re-anchoring after acceptance basis tightening: first candidate passing ALL gates of the tightened basis
  // becomes the current-basis best even if slower than an incumbent verified only under the old basis
  const tightenedAfterBatch = evolveAcceptanceTree(
    batched,
    {
      append_gates: [{ id: "gate.strict_tail_nan", title: "Strict tail NaN check" }],
    },
    "antigravity-architect",
  );
  assert.equal(tightenedAfterBatch.status, "applied");
  const afterNewBasis = evaluateAcceptanceTree(tightenedAfterBatch.tree, {
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 11.0 },
      { gate_id: "gate.strict_tail_nan", passed: true },
    ],
    metric_readings: [
      { metric_id: batchMetricId, value: 11.0, candidate_ref: "cand-new-basis-11", turn_index: 3 },
    ],
  });
  assert.equal(afterNewBasis.metrics[0]!.history.at(-1)!.status, "promoted");
  assert.equal(afterNewBasis.metrics[0]!.ratchet.best_value, 11.0);
  assert.equal(afterNewBasis.metrics[0]!.ratchet.best_candidate_ref, "cand-new-basis-11");
  // Earlier 9.0ms reading remains preserved in trajectory history
  assert.equal(afterNewBasis.metrics[0]!.history[0]!.value, 9.0);
});

test("Asymmetric Autonomous Evolution Law permits Agent rightward tightening and blocks leftward relaxation behind an Owner Gate", () => {
  const base = bootstrapAcceptanceTree({
    goal_id: "prefix-sched",
    objective: "Optimize scheduler latency <= 15ms",
    gates: [
      { id: "gate.correctness_invariants", title: "Functional invariants pass" },
      {
        id: "gate.target_threshold",
        title: "Scheduler latency <= 15ms",
        threshold: { operator: "<=", value: 15, unit: "ms" },
      },
    ],
    metrics: [
      { id: "metric.latency", metric: "latency_ms", unit: "ms", higher_is_better: false },
    ],
  });

  // Rightward tightening by Agent succeeds automatically
  const tightened = evolveAcceptanceTree(
    base,
    {
      append_gates: [
        {
          id: "gate.crash_recovery_zero_dirty_read",
          title: "Crash restart produces zero dirty reads on replay",
        },
      ],
      update_gates: [
        {
          id: "gate.target_threshold",
          threshold: { operator: "<=", value: 12, unit: "ms" },
        },
      ],
      sealed_holdout_ref: `sha256:${"f".repeat(64)}`,
    },
    "antigravity-architect",
  );
  assert.equal(tightened.status, "applied");
  assert.ok(
    tightened.tree.metrics[0]!.prerequisite_gate_ids.includes(
      "gate.crash_recovery_zero_dirty_read",
    ),
  );
  assert.equal(
    tightened.tree.gates.find((g) => g.id === "gate.target_threshold")?.threshold?.value,
    12,
  );

  // Leftward relaxation by Agent is deterministically intercepted into pending_owner_gate
  const relaxedAttempt = evolveAcceptanceTree(
    tightened.tree,
    {
      remove_gate_ids: ["gate.crash_recovery_zero_dirty_read"],
      update_gates: [
        {
          id: "gate.target_threshold",
          threshold: { operator: "<=", value: 25, unit: "ms" },
        },
      ],
      reason: "Cannot hit 12ms budget under skewed load",
    },
    "antigravity-architect",
  );
  assert.equal(relaxedAttempt.status, "owner_gate_required");
  assert.equal(
    relaxedAttempt.reason_code,
    "acceptance_tree_relaxation_requires_owner_gate",
  );
  assert.equal(relaxedAttempt.violations.length, 2);
  // Active gates remain strictly unchanged while pending_owner_gate is surfaced
  assert.equal(relaxedAttempt.tree.gates.length, tightened.tree.gates.length);
  assert.equal(
    relaxedAttempt.tree.gates.find((g) => g.id === "gate.target_threshold")?.threshold?.value,
    12,
  );
  assert.equal(relaxedAttempt.tree.milestone_status, "awaiting_owner_gate");
  assert.ok(relaxedAttempt.tree.pending_owner_gate !== null);

  // Owner rejection keeps strict tree and clears pending_owner_gate
  const rejected = resolveAcceptanceTreeOwnerGate(relaxedAttempt.tree, "reject");
  assert.equal(rejected.pending_owner_gate, null);
  assert.equal(rejected.gates.length, tightened.tree.gates.length);

  // Owner approval applies the proposed relaxation cleanly
  const approved = resolveAcceptanceTreeOwnerGate(relaxedAttempt.tree, "approve");
  assert.equal(approved.pending_owner_gate, null);
  assert.equal(
    approved.gates.find((g) => g.id === "gate.target_threshold")?.threshold?.value,
    25,
  );
  assert.ok(!approved.gates.some((g) => g.id === "gate.crash_recovery_zero_dirty_read"));
});

test("external loopx-verify-trees held_out_verify_tree_attestation_v0 binds cryptographically without private path leaks", () => {
  const tree = bootstrapAcceptanceTree({
    goal_id: "loopx-release",
    objective: "Improve Turn dispatch latency <= 50ms",
    gates: [
      { id: "gate.l0_public", title: "Public L0 invariants pass" },
      {
        id: "gate.l2_private_deep",
        title: "Mounted private L2 deep pack passes",
        external_pack_id: "loopx-core-deep",
      },
    ],
    metrics: [
      { id: "metric.latency", metric: "latency_ms", unit: "ms", higher_is_better: false },
    ],
  });
  const metricId = tree.metrics[0]!.id;

  const failAttestation = buildSignedAttestation({ passed_count: 13, failed_count: 1, exit_code: 1 });
  const afterFail = evaluateAcceptanceTree(tree, {
    gate_results: [{ gate_id: "gate.l0_public", passed: true }],
    external_attestations: [failAttestation],
    metric_readings: [{ metric_id: metricId, value: 32.0, candidate_ref: "cand-regressed-l2" }],
  });
  assert.equal(
    afterFail.gates.find((g) => g.id === "gate.l2_private_deep")?.verdict,
    "failed",
  );
  assert.equal(afterFail.metrics[0]!.history[0]!.status, "diagnostic_only");
  assert.equal(afterFail.metrics[0]!.ratchet.best_value, null);

  const passAttestation = buildSignedAttestation({ passed_count: 14, failed_count: 0, exit_code: 0 });
  const afterPass = evaluateAcceptanceTree(afterFail, {
    gate_results: [{ gate_id: "gate.l0_public", passed: true }],
    external_attestations: [passAttestation],
    metric_readings: [{ metric_id: metricId, value: 33.5, candidate_ref: "cand-clean-l2" }],
  });
  assert.equal(
    afterPass.gates.find((g) => g.id === "gate.l2_private_deep")?.verdict,
    "passed",
  );
  assert.equal(afterPass.metrics[0]!.ratchet.best_value, 33.5);

  const pinned = bootstrapAcceptanceTree({
    goal_id: "separate-checks", objective: "Require the local gate",
    gates: [{ id: "gate.local", title: "Local", external_pack_id: "loopx-core-deep",
      check_argv: ["check"], validation_files: [{ path: "policy", sha256: "a".repeat(64) }] }],
  });
  assert.throws(() => evaluateAcceptanceTree(pinned, {
    external_attestations: [passAttestation],
  }), /bind external attestations separately/);

  // Reject dry-run verify-only and tampered/path-leaking attestations
  assert.throws(
    () => verifyHeldOutVerifyTreeAttestation({ ...passAttestation, verified_only: true }),
    /verify-only/,
  );
  assert.throws(
    () => verifyHeldOutVerifyTreeAttestation({ ...passAttestation, passed_count: 999 }),
    /digest mismatch/,
  );
  assert.throws(
    () =>
      verifyHeldOutVerifyTreeAttestation({
        ...passAttestation,
        pack_id: "/Users/secret/private-pack",
      }),
    /private local paths/,
  );
});

test("LeafRunner out_of_tree_seal freezes hardlinked read-only holdout and paired_abba cancels linear drift", async () => {
  const scratch = await mkdtemp(join(tmpdir(), "loopx-leaf-runner-"));
  const unfreezePermissions = async (dir: string) => {
    await chmod(dir, 0o755).catch(() => undefined);
  };
  try {
    const sourceDir = join(scratch, "raw-dataset");
    const solverDir = join(scratch, "solver-worktree");
    const sealParent = join(scratch, "out-of-tree-seals");
    await mkdir(join(sourceDir, "split"), { recursive: true });
    await mkdir(solverDir, { recursive: true });
    await writeFile(join(sourceDir, "split", "tier2.jsonl"), '{"id":1,"q":"test"}\n');

    // Refuse sealing inside solver writable workspace
    assert.throws(
      () =>
        freezeOutOfTreeSealedHoldout({
          sealId: "bad-inside-solver",
          sourceRoot: sourceDir,
          relativePaths: ["split/tier2.jsonl"],
          sealDestinationRoot: solverDir,
          solverWritableRoot: solverDir,
        }),
      /strictly outside/,
    );

    // Refuse symlink holdout sources
    await symlink(join(sourceDir, "split", "tier2.jsonl"), join(sourceDir, "link.jsonl"));
    assert.throws(
      () =>
        freezeOutOfTreeSealedHoldout({
          sealId: "bad-symlink",
          sourceRoot: sourceDir,
          relativePaths: ["link.jsonl"],
          sealDestinationRoot: sealParent,
          solverWritableRoot: solverDir,
        }),
      /symbolic links/,
    );

      // Mid-seal failure (first file executable 0755, second file missing) cleans up staging,
    // does NOT claim final sealId, and preserves caller source file 0755 mode across every step!
    const srcTier2 = join(sourceDir, "split", "tier2.jsonl");
    await chmod(srcTier2, 0o755);
    assert.equal((await stat(srcTier2)).mode & 0o777, 0o755);
    assert.throws(
      () =>
        freezeOutOfTreeSealedHoldout({
          sealId: "turn0-holdout",
          sourceRoot: sourceDir,
          relativePaths: ["split/tier2.jsonl", "split/missing-second.jsonl"],
          sealDestinationRoot: sealParent,
          solverWritableRoot: solverDir,
        }),
      /ENOENT/,
    );
    assert.equal((await stat(srcTier2)).mode & 0o777, 0o755);

    const manifest = freezeOutOfTreeSealedHoldout({
      sealId: "turn0-holdout",
      sourceRoot: sourceDir,
      relativePaths: ["split/tier2.jsonl"],
      sealDestinationRoot: sealParent,
      solverWritableRoot: solverDir,
    });
    assert.equal((await stat(srcTier2)).mode & 0o777, 0o755);
    assert.match(manifest.seal_digest, /^sha256:[0-9a-f]{64}$/);
    const verified = verifyOutOfTreeSealedHoldout(manifest, solverDir);
    assert.equal(verified.ok, true);

    assert.throws(
      () =>
        freezeOutOfTreeSealedHoldout({
          sealId: "turn0-holdout",
          sourceRoot: sourceDir,
          relativePaths: ["split/tier2.jsonl"],
          sealDestinationRoot: sealParent,
          solverWritableRoot: solverDir,
        }),
      /already exists and is immutable/,
    );
    assert.equal((await stat(srcTier2)).mode & 0o777, 0o755);

    // Deterministic metric -> single_shot
    const detProbe = await probeMetricVariance(async () => 42.0);
    assert.equal(detProbe.recommended_strategy, "single_shot");

    // High-jitter metric with linear thermal drift (t = 1..4: +10ms per step, B is 10ms faster than A)
    let step = 0;
    const abba = await runPairedAbbaLeaf({
      higherIsBetter: false,
      rounds: 1,
      measureBaseline: async () => {
        step += 1;
        return 100 + 10 * step;
      },
      measureCandidate: async () => {
        step += 1;
        return 90 + 10 * step;
      },
    });
    assert.deepEqual(abba.execution_order, ["A", "B", "B", "A"]);
    // A runs at step 1 (110) and step 4 (140) => mean 125
    // B runs at step 2 (110) and step 3 (120) => mean 115 => exact -10ms drift-cancelled delta!
    assert.equal(abba.mean_a, 125);
    assert.equal(abba.mean_b, 115);
    assert.equal(abba.paired_delta, -10);
    assert.equal(abba.improved, true);

    let jitterToggle = 0;
    const adaptive = await runAdaptiveMetricLeaf({
      strategy: "auto",
      higherIsBetter: false,
      sealedHoldout: { manifest, solverWritableRoot: solverDir },
      measureBaseline: async () => {
        jitterToggle += 1;
        return jitterToggle % 2 === 1 ? 100 : 105; // ~4.88% variance > 1%
      },
      measureCandidate: async () => 92,
    });
    assert.equal(adaptive.runner_strategy, "paired_abba");
    assert.equal(adaptive.seal_verified, true);
    assert.equal(adaptive.value, 92);

    await unfreezePermissions(join(manifest.sealed_root, "split"));
    await unfreezePermissions(manifest.sealed_root);
  } finally {
    await rm(scratch, { recursive: true, force: true });
  }
});

test("evolution preserves measured history and cannot seed new or redefined metrics", () => {
  const metric = {id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false};
  const base = bootstrapAcceptanceTree({goal_id: "metric-evolution", objective: "Measure latency",
    gates: [{id: "gate.check", title: "Check output"}], metrics: [metric]});
  const measured = evaluateAcceptanceTree(base, {
    gate_results: [{gate_id: "gate.check", passed: true, candidate_ref: "A"}],
    metric_readings: [{metric_id: metric.id, candidate_ref: "A", value: 5}],
  });
  const original = measured.metrics[0]!;
  const proposed = {ratchet: {...original.ratchet, best_value: 1, best_candidate_ref: "B"},
    history: original.history.map(point => ({...point, candidate_ref: "B"}))};
  const edit = (change: Record<string, unknown>) =>
    evolveAcceptanceTree(measured, {upsert_metrics: [{...metric, ...proposed, ...change}]}, "agent-a");
  assert.deepEqual(edit({}).tree.metrics[0], original);
  const added = edit({id: "metric.other", primary: false}).tree.metrics.find(m => m.id === "metric.other")!;
  const held = edit({metric: "duration"});
  assert.equal(held.status, "owner_gate_required");
  const revised = resolveAcceptanceTreeOwnerGate(held.tree, "approve").metrics[0]!;
  assert.deepEqual(revised.superseded_revisions?.at(-1)?.history, original.history);
  for (const fresh of [added, revised]) {
    assert.equal(fresh.ratchet.best_value, null);
    assert.equal(fresh.ratchet.historical_best_candidate_ref ?? null, null);
    assert.deepEqual(fresh.history, []);
  }
});

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: evolution preserves evaluator-owned candidate evidence across reload and replay`, async () => {
    const scratch = await mkdtemp(join(tmpdir(), "loopx-tree-evolve-"));
    try {
      const goal = "goal-evolve-evidence";
      const store = provider === "file" ? new FileAuthorityStore(scratch, goal) : new SqliteAuthorityStore(scratch, goal);
      await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: authorityProjectionFixture(goal, []), events: [], receipts: []});
      async function load() {
        const head = await store.loadAuthority();
        assert.equal(head.status, "loaded");
        return head;
      }
      async function apply(op: string, document: Record<string, unknown>) {
        const req = {goal_id: goal, operation_id: "op-" + op, tree_operation: op,
          actor_agent_id: op === "bootstrap" ? null : "agent-a", document,
          expected_provider_revision: (await load()).provider_revision};
        const result = await mutateGoalAcceptanceTree(store, req);
        assert.equal(result.status, "applied", JSON.stringify(result));
        assert.equal((await mutateGoalAcceptanceTree(store, req)).status, "replayed");
      }
      await apply("bootstrap", {objective: "Measure latency after checks",
        gates: [{id: "gate.check", title: "Check result"}],
        metrics: [{id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false}]});
      await apply("evaluate", {gate_results: [{gate_id: "gate.check", candidate_ref: "A", passed: true}]});
      const before = readGoalAcceptanceTree((await load()).head, goal)!;
      await apply("evolve", {update_gates: [{id: "gate.check", title: "Check output",
        verified_candidate_ref: "B", verified_candidate_refs: ["B"]}],
        upsert_metrics: [{id: "metric.time", ratchet: {best_candidate_ref: "B", best_value: 1}}]});
      const after = readGoalAcceptanceTree((await load()).head, goal)!;
      assert.deepEqual(after.metrics, before.metrics);
      const measure = (candidate_ref: string) => evaluateAcceptanceTree(after, {metric_readings: [
        {metric_id: "metric.time", value: 3, candidate_ref},
      ]}).metrics[0]!.ratchet.best_candidate_ref;
      assert.equal(measure("B"), null);
      assert.equal(measure("A"), "A");
      assert.deepEqual(after.gates[0], {...before.gates[0], title: "Check output"});
    } finally {
      await rm(scratch, {recursive: true, force: true});
    }
  });
}

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: AuthorityStore preserves default-off parity and persists AcceptanceTree CAS mutations + idempotent replay`, async () => {
    const scratch = await mkdtemp(join(tmpdir(), `loopx-tree-store-${provider}-`));
    try {
      const goalId = "goal-tree-cas";
      const store =
        provider === "file"
          ? new FileAuthorityStore(scratch, goalId)
          : new SqliteAuthorityStore(scratch, goalId);
      const seeded = await store.commitAuthority({
        operation_id: "seed",
        expected_provider_revision: null,
        next_projection: authorityProjectionFixture(goalId, [
          todoFixtureRecord(
            {
              todo_id: "todo_1",
              role: "agent",
              status: "open",
              done: false,
              text: "Implement cold-start AcceptanceTree",
              archive_state: "active",
            },
            "native",
          ),
        ]),
        events: [],
        receipts: [],
      });
      assert.equal(seeded.status, "applied");
      const loaded0 = await store.loadAuthority();
      assert.equal(loaded0.status, "loaded");
      // Default-off parity: empty contract projection before AcceptanceTree is bootstrapped
      assert.deepEqual(projectGoalAcceptance(loaded0.head, goalId), {});

      const bootReq = {
        goal_id: goalId,
        operation_id: "op-tree-boot-1",
        actor_agent_id: "antigravity-architect",
        expected_provider_revision: loaded0.provider_revision,
        tree_operation: "bootstrap",
        document: {
          objective: "Optimize retrieval search latency <= 15ms",
        },
      };
      const bootRes = await mutateGoalAcceptanceTree(store, bootReq);
      assert.equal(bootRes.status, "applied");
      const treeProj = (bootRes.goal_acceptance_contract as Record<string, unknown>)
        .acceptance_tree as Record<string, unknown>;
      assert.equal(treeProj.revision, 1);

      // Idempotent replay with same operation_id
      const replayRes = await mutateGoalAcceptanceTree(store, bootReq);
      assert.equal(replayRes.status, "replayed");

      // Agent cannot re-bootstrap an existing tree to wipe counterexample gates
      const loaded1 = await store.loadAuthority();
      assert.equal(loaded1.status, "loaded");
      const wipeAttempt = await mutateGoalAcceptanceTree(store, {
        ...bootReq,
        operation_id: "op-tree-wipe",
        expected_provider_revision: loaded1.provider_revision,
      });
      assert.equal(wipeAttempt.status, "failed");
      assert.equal(wipeAttempt.reason_code, "acceptance_tree_already_initialized");
    } finally {
      await rm(scratch, { recursive: true, force: true });
    }
  });
}

test("Strict inequality thresholds (<, <=, >, >=) preserve strictness at boundary values and guard against < -> <= relaxation", () => {
  const strictLt = bootstrapAcceptanceTree({
    goal_id: "strict-lt",
    objective: "Reduce latency < 15ms",
    gates: [
      { id: "gate.correctness_invariants", title: "Functional invariants pass" },
      {
        id: "gate.target_threshold",
        title: "Latency < 15ms",
        threshold: { operator: "<", value: 15, unit: "ms" },
      },
    ],
    metrics: [
      { id: "metric.latency", metric: "latency_ms", unit: "ms", higher_is_better: false },
    ],
  });
  const ltGate = strictLt.gates.find((g) => g.id === "gate.target_threshold")!;
  assert.deepEqual(ltGate.threshold, { operator: "<", value: 15, unit: "ms" });
  const ltMetricId = strictLt.metrics[0]!.id;

  // At exact boundary 15.0 ms, `< 15` MUST fail and degrade metric reading to diagnostic_only
  const atBoundary = evaluateAcceptanceTree(strictLt, {
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 15.0 },
    ],
    metric_readings: [{ metric_id: ltMetricId, value: 15.0, candidate_ref: "cand-eq-15", turn_index: 1 }],
  });
  assert.equal(atBoundary.gates.find((g) => g.id === "gate.target_threshold")!.verdict, "failed");
  assert.equal(atBoundary.metrics[0]!.history.at(-1)!.status, "diagnostic_only");
  assert.equal(atBoundary.metrics[0]!.ratchet.best_value, null);

  // Relaxing `< 15` to `<= 15` by an Agent requires an Owner Gate; tightening `<= 15` to `< 15` is allowed
  const relaxToLte = evolveAcceptanceTree(
    strictLt,
    { update_gates: [{ id: "gate.target_threshold", threshold: { operator: "<=", value: 15, unit: "ms" } }] },
    "antigravity-architect",
  );
  assert.equal(relaxToLte.status, "owner_gate_required");

  // Full matrix across <, <=, >, >= below, equal, and above threshold 10
  for (const [idx, [operator, belowPass, equalPass, abovePass]] of (
    [
      ["<", true, false, false],
      ["<=", true, true, false],
      [">", false, false, true],
      [">=", false, true, true],
    ] as const
  ).entries()) {
    const base = bootstrapAcceptanceTree({
      goal_id: `op-cmp-${idx}`,
      objective: "Verify threshold comparator",
      gates: [
        {
          id: "gate.bound",
          title: `Bound ${operator} 10`,
          threshold: { operator, value: 10, unit: "ms" },
        },
      ],
    });
    for (const [val, expected] of [
      [9.9, belowPass],
      [10.0, equalPass],
      [10.1, abovePass],
    ] as const) {
      const evaluated = evaluateAcceptanceTree(base, {
        candidate_ref: `c-${val}`,
        gate_results: [{ gate_id: "gate.bound", passed: true, observed_value: val }],
      });
      assert.equal(
        evaluated.gates[0]!.verdict,
        expected ? "passed" : "failed",
        `operator=${operator} observed=${val}`,
      );
    }
  }
});

test("Mixed-candidate batch matches sequential evaluation parity, rejects missing candidate_ref, redefines metrics cleanly, and tracks 64-point window_start_best_value", () => {
  const base = bootstrapAcceptanceTree({
    goal_id: "parity-and-redefine",
    objective: "Optimize kernel latency <= 20ms",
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
  const mid = base.metrics[0]!.id;
  const fixedTs = "2026-12-10T10:00:00Z";

  // 1. Mixed-candidate batch missing candidate_ref on gate_results fails closed without mutating base
  assert.throws(
    () =>
      evaluateAcceptanceTree(base, {
        recorded_at: fixedTs,
        gate_results: [{ gate_id: "gate.correctness_invariants", passed: true }],
        metric_readings: [
          { metric_id: mid, value: 9.0, candidate_ref: "cand-A", turn_index: 1 },
          { metric_id: mid, value: 12.0, candidate_ref: "cand-B", turn_index: 2 },
        ],
      }),
    /Mixed-candidate evaluation batch requires explicit candidate_ref/,
  );

  // 2. Sequential A=9ms then B=12ms vs single combined batch produce identical history, best_value, and candidate attribution
  const seq1 = evaluateAcceptanceTree(base, {
    recorded_at: fixedTs,
    candidate_ref: "cand-A",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 9.0 },
    ],
    metric_readings: [{ metric_id: mid, value: 9.0, candidate_ref: "cand-A", turn_index: 1, recorded_at: fixedTs }],
  });
  const seq2 = evaluateAcceptanceTree(seq1, {
    recorded_at: fixedTs,
    candidate_ref: "cand-B",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 12.0 },
    ],
    metric_readings: [{ metric_id: mid, value: 12.0, candidate_ref: "cand-B", turn_index: 2, recorded_at: fixedTs }],
  });

  const combined = evaluateAcceptanceTree(base, {
    recorded_at: fixedTs,
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true, candidate_ref: "cand-A" },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 9.0, candidate_ref: "cand-A" },
      { gate_id: "gate.correctness_invariants", passed: true, candidate_ref: "cand-B" },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 12.0, candidate_ref: "cand-B" },
    ],
    metric_readings: [
      { metric_id: mid, value: 9.0, candidate_ref: "cand-A", turn_index: 1, recorded_at: fixedTs },
      { metric_id: mid, value: 12.0, candidate_ref: "cand-B", turn_index: 2, recorded_at: fixedTs },
    ],
  });

  assert.deepEqual(combined.metrics[0]!.history, seq2.metrics[0]!.history);
  assert.deepEqual(combined.metrics[0]!.ratchet, seq2.metrics[0]!.ratchet);
  assert.deepEqual(combined.gates, seq2.gates);

  // 3. Redefining existing latency_ms (9 ms) to throughput (items/s, higher_is_better=true) via Agent -> Owner approval
  // opens a fresh unmeasured metric while archiving old 9 ms history under superseded_revisions!
  const proposedRedefine = evolveAcceptanceTree(
    combined,
    {
      upsert_metrics: [
        {
          id: mid,
          title: " sustained throughput",
          metric: "throughput",
          unit: "items/s",
          higher_is_better: true,
        },
      ],
      reason: "Switch primary yardstick from latency_ms to sustained throughput",
    },
    "antigravity-architect",
  );
  assert.equal(proposedRedefine.status, "owner_gate_required");
  const ownerApprovedRedefine = resolveAcceptanceTreeOwnerGate(proposedRedefine.tree, "approve");
  const redefinedMetric = ownerApprovedRedefine.metrics[0]!;
  assert.equal(redefinedMetric.metric, "throughput");
  assert.equal(redefinedMetric.unit, "items/s");
  assert.equal(redefinedMetric.higher_is_better, true);
  assert.equal(redefinedMetric.ratchet.best_value, null);
  assert.equal(redefinedMetric.ratchet.baseline_value, null);
  assert.equal(redefinedMetric.ratchet.best_candidate_ref, null);
  assert.deepEqual(redefinedMetric.history, []);
  assert.equal(redefinedMetric.superseded_revisions?.length, 1);
  assert.equal(redefinedMetric.superseded_revisions![0]!.metric, "latency_ms");
  assert.equal(redefinedMetric.superseded_revisions![0]!.unit, "ms");
  assert.equal(redefinedMetric.superseded_revisions![0]!.higher_is_better, false);
  assert.equal(redefinedMetric.superseded_revisions![0]!.ratchet.best_value, 9.0);
  assert.equal(redefinedMetric.superseded_revisions![0]!.history.length, 2);

  // 4. 64-point history truncation preserves window_start_best_value=1 when best=1 rolls out after 66 regressions of 10
  let rolling = bootstrapAcceptanceTree({
    goal_id: "window-truncation",
    objective: "Minimize tail latency <= 50ms",
    gates: [
      { id: "gate.correctness_invariants", title: "Functional invariants pass" },
      {
        id: "gate.target_threshold",
        title: "Latency <= 50ms",
        threshold: { operator: "<=", value: 50, unit: "ms" },
      },
    ],
    metrics: [
      { id: "metric.latency", metric: "latency_ms", unit: "ms", higher_is_better: false },
    ],
  });
  const rMid = rolling.metrics[0]!.id;
  rolling = evaluateAcceptanceTree(rolling, {
    candidate_ref: "cand-best-1",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 1.0 },
    ],
    metric_readings: [{ metric_id: rMid, value: 1.0, candidate_ref: "cand-best-1", turn_index: 0 }],
  });
  for (let i = 1; i <= 66; i += 1) {
    rolling = evaluateAcceptanceTree(rolling, {
      candidate_ref: `cand-reg-${i}`,
      gate_results: [
        { gate_id: "gate.correctness_invariants", passed: true },
        { gate_id: "gate.target_threshold", passed: true, observed_value: 10.0 },
      ],
      metric_readings: [{ metric_id: rMid, value: 10.0, candidate_ref: `cand-reg-${i}`, turn_index: i }],
    });
  }
  assert.equal(rolling.metrics[0]!.history.length, 64);
  assert.ok(rolling.metrics[0]!.history.every((pt) => pt.status === "regressed" && pt.value === 10.0));
  assert.equal(rolling.metrics[0]!.ratchet.best_value, 1.0);
  assert.equal(rolling.metrics[0]!.ratchet.window_start_best_value, 1.0);

  // 5. Tightening acceptance on one continuous chain (prior pass 9ms -> prior gate failure -> evolve -> inspect -> true new-basis failure -> first new-basis promotion 13ms):
  // Immediately retires BOTH prior-basis best (9 ms -> historical_best_value) AND prior-basis failed gate observation
  // so zero-evaluation inspect under the tightened basis reports cold_start_ready and all gates unverified!
  let transition = bootstrapAcceptanceTree({
    goal_id: "basis-transition",
    objective: "Reduce latency < 20ms",
    gates: [
      { id: "gate.correctness_invariants", title: "Functional invariants pass" },
      {
        id: "gate.target_threshold",
        title: "Latency < 20ms",
        threshold: { operator: "<", value: 20, unit: "ms" },
      },
    ],
    metrics: [
      { id: "metric.latency", metric: "latency_ms", unit: "ms", higher_is_better: false },
    ],
  });
  const tMid = transition.metrics[0]!.id;
  transition = evaluateAcceptanceTree(transition, {
    candidate_ref: "cand-A",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 9.0 },
    ],
    metric_readings: [{ metric_id: tMid, value: 9.0, candidate_ref: "cand-A", turn_index: 0 }],
  });
  assert.equal(transition.milestone_status, "ratchet_promoted");
  assert.equal(transition.metrics[0]!.ratchet.best_value, 9.0);

  // Subsequent candidate fails a gate under the OLD basis before tightening occurs
  transition = evaluateAcceptanceTree(transition, {
    candidate_ref: "cand-A2-old-fail",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: false, counterexample_ref: "old_basis_fp16_nan" },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 7.5 },
    ],
    metric_readings: [{ metric_id: tMid, value: 7.5, candidate_ref: "cand-A2-old-fail", turn_index: 1 }],
  });
  assert.equal(transition.milestone_status, "blocked_m1_prerequisite");
  assert.equal(transition.gates.find((g) => g.id === "gate.correctness_invariants")?.verdict, "failed");
  assert.equal(transition.metrics[0]!.ratchet.best_value, 9.0);

  const evolved = evolveAcceptanceTree(
    transition,
    {
      append_gates: [
        {
          id: "gate.memory_ceiling",
          title: "Peak RSS <= 256MB",
          verdict: "passed", // self-reported passed on append must still be forced to unverified
        },
      ],
    },
    "antigravity-architect",
  );
  assert.equal(evolved.status, "applied");
  const afterEvolve = evolved.tree;
  assert.ok(afterEvolve.gates.every((g) => g.verdict === "unverified" && g.counterexample_ref === null));
  assert.equal(afterEvolve.milestone_status, "cold_start_ready");
  assert.equal(afterEvolve.metrics[0]!.ratchet.best_value, null);
  assert.equal(afterEvolve.metrics[0]!.ratchet.best_candidate_ref, null);
  assert.equal(afterEvolve.metrics[0]!.ratchet.historical_best_value, 9.0);
  assert.equal(afterEvolve.metrics[0]!.ratchet.historical_best_candidate_ref, "cand-A");
  assert.equal(afterEvolve.metrics[0]!.history.length, 2);

  const afterDiag = evaluateAcceptanceTree(afterEvolve, {
    candidate_ref: "cand-B",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 7.0 },
      { gate_id: "gate.memory_ceiling", passed: false, counterexample_ref: "rss=310MB" },
    ],
    metric_readings: [{ metric_id: tMid, value: 7.0, candidate_ref: "cand-B", turn_index: 2 }],
  });
  assert.equal(afterDiag.milestone_status, "blocked_m1_prerequisite");
  assert.equal(afterDiag.gates.find((g) => g.id === "gate.memory_ceiling")?.verdict, "failed");
  assert.equal(afterDiag.metrics[0]!.history.at(-1)?.status, "diagnostic_only");
  assert.equal(afterDiag.metrics[0]!.ratchet.best_value, null);
  assert.equal(afterDiag.metrics[0]!.ratchet.historical_best_value, 9.0);

  const afterQual = evaluateAcceptanceTree(afterDiag, {
    candidate_ref: "cand-C",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.target_threshold", passed: true, observed_value: 13.0 },
      { gate_id: "gate.memory_ceiling", passed: true },
    ],
    metric_readings: [{ metric_id: tMid, value: 13.0, candidate_ref: "cand-C", turn_index: 3 }],
  });
  assert.equal(afterQual.milestone_status, "ratchet_promoted");
  assert.ok(afterQual.gates.every((g) => g.verdict === "passed"));
  assert.equal(afterQual.metrics[0]!.history.at(-1)?.status, "promoted");
  assert.equal(afterQual.metrics[0]!.ratchet.best_value, 13.0);
  assert.equal(afterQual.metrics[0]!.ratchet.best_candidate_ref, "cand-C");
  assert.equal(afterQual.metrics[0]!.ratchet.historical_best_value, 9.0);
  assert.equal(afterQual.metrics[0]!.history.length, 4);
});

test("AcceptanceTree converges onto self-calibrating plateau, theoretical_bound asymmetric protection, noise-limited ABBA de-noising, Token-ROI collapse, dead-end exclusions, and budget feasibility", async () => {
  const { projectAcceptanceTreeTurnGuidance, readGoalAcceptanceTree } = await import(
    "../../loopx/control_plane/goals/acceptance_tree.ts"
  );

  // 1. Canonical digest stability when theoretical_bound is omitted + asymmetric Owner Gate protection once bound
  const unbound = bootstrapAcceptanceTree({
    goal_id: "bounded-accuracy",
    objective: "Improve retrieval accuracy",
    gates: [{ id: "gate.correct", title: "Exact correctness" }],
    metrics: [{ id: "metric.acc", metric: "accuracy", unit: "ratio", higher_is_better: true }],
  });
  assert.equal(Object.hasOwn(unbound.metrics[0]!, "theoretical_bound"), false);
  const explicitNullBound = bootstrapAcceptanceTree({
    goal_id: "bounded-accuracy",
    objective: "Improve retrieval accuracy",
    gates: [{ id: "gate.correct", title: "Exact correctness" }],
    metrics: [
      {
        id: "metric.acc",
        metric: "accuracy",
        unit: "ratio",
        higher_is_better: true,
        theoretical_bound: null,
      },
    ],
  });
  assert.equal(unbound.digest, explicitNullBound.digest);

  // Promote 0.980 baseline, then autonomously attach theoretical_bound = 1.0 WITHOUT resetting ratchet!
  let accTree = evaluateAcceptanceTree(unbound, {
    candidate_ref: "cand-acc-0",
    gate_results: [{ gate_id: "gate.correct", passed: true }],
    metric_readings: [{ metric_id: "metric.acc", value: 0.98, candidate_ref: "cand-acc-0", turn_index: 1 }],
  });
  const boundApplied = evolveAcceptanceTree(
    accTree,
    { upsert_metrics: [{ id: "metric.acc", theoretical_bound: 1.0 }] },
    "antigravity-architect",
  );
  assert.equal(boundApplied.status, "applied");
  accTree = boundApplied.tree;
  assert.equal(accTree.metrics[0]!.theoretical_bound, 1.0);
  assert.equal(accTree.metrics[0]!.ratchet.best_value, 0.98);
  assert.equal(
    readGoalAcceptanceTree({ goal_acceptance_tree: accTree }, "bounded-accuracy")?.digest,
    accTree.digest,
  );

  // Agent attempting to modify (1.0 -> 0.99) or clear (1.0 -> null) theoretical_bound hits mandatory Owner Gate!
  const mutateBound = evolveAcceptanceTree(
    accTree,
    { upsert_metrics: [{ id: "metric.acc", theoretical_bound: 0.99 }] },
    "antigravity-architect",
  );
  assert.equal(mutateBound.status, "owner_gate_required");
  assert.equal(mutateBound.violations[0]!.code, "primary_metric_redefined");

  const clearBound = evolveAcceptanceTree(
    accTree,
    { upsert_metrics: [{ id: "metric.acc", theoretical_bound: null }] },
    "antigravity-architect",
  );
  assert.equal(clearBound.status, "owner_gate_required");
  assert.equal(clearBound.violations[0]!.code, "primary_metric_redefined");

  // Bounded remaining-gap exemption: 0.980 -> 0.990 -> 0.995 (<1.5% raw percentage, -50% error gap each step) stays productive!
  for (const [idx, val] of [
    [2, 0.99],
    [3, 0.995],
  ] as const) {
    accTree = evaluateAcceptanceTree(accTree, {
      candidate_ref: `cand-acc-${String(idx)}`,
      gate_results: [{ gate_id: "gate.correct", passed: true }],
      metric_readings: [
        { metric_id: "metric.acc", value: val, candidate_ref: `cand-acc-${String(idx)}`, turn_index: idx },
      ],
    });
  }
  assert.equal(accTree.milestone_status, "ratchet_promoted");
  assert.equal(accTree.metrics[0]!.ratchet.l4_counterfactual_escalated, false);
  assert.equal(projectAcceptanceTreeTurnGuidance(accTree), null);

  // 2. First-step huge cold-start dividend (100 -> 1000 -> 1050 -> 1100) AND high-base narrow-band progression
  // (49.59B -> 49.608B -> 49.621B -> 49.632B) remain healthy ratchet_promoted without false L4 stall!
  for (const [gid, series] of [
    ["cold-jump-tps", [100, 1000, 1050, 1100]],
    ["high-base-rev", [49_590_000_000, 49_608_000_000, 49_621_000_000, 49_632_000_000]],
  ] as const) {
    let t = bootstrapAcceptanceTree({
      goal_id: gid,
      objective: "Maximize sustained throughput",
      gates: [{ id: "gate.ok", title: "Invariants pass" }],
      metrics: [{ id: "metric.tps", metric: "throughput", unit: "ops/s", higher_is_better: true }],
    });
    series.forEach((val, idx) => {
      t = evaluateAcceptanceTree(t, {
        candidate_ref: `cand-${String(idx)}`,
        gate_results: [{ gate_id: "gate.ok", passed: true }],
        metric_readings: [{ metric_id: "metric.tps", value: val, candidate_ref: `cand-${String(idx)}`, turn_index: idx }],
      });
    });
    assert.equal(t.milestone_status, "ratchet_promoted");
    assert.equal(t.metrics[0]!.ratchet.l4_counterfactual_escalated, false);
    assert.equal(projectAcceptanceTreeTurnGuidance(t), null);
  }

  // 3. Noise-limited micro-gains: 0.8% jitter (<= 1% single_shot threshold) with +0.5% micro-gain inside 2*sigma
  // auto-escalates to paired_abba and guides repeat de-noising WITHOUT triggering stalled_l4_branching!
  let noisyTree = bootstrapAcceptanceTree({
    goal_id: "noisy-micro",
    objective: "Maximize kernel throughput",
    gates: [{ id: "gate.ok", title: "Reference oracle" }],
    metrics: [{ id: "metric.tps", metric: "throughput", unit: "ops/s", higher_is_better: true }],
  });
  noisyTree = evaluateAcceptanceTree(noisyTree, {
    candidate_ref: "cand-n0",
    gate_results: [{ gate_id: "gate.ok", passed: true }],
    metric_readings: [
      { metric_id: "metric.tps", value: 100.0, candidate_ref: "cand-n0", relative_variance: 0.008, turn_index: 1 },
    ],
  });
  noisyTree = evaluateAcceptanceTree(noisyTree, {
    candidate_ref: "cand-n1",
    gate_results: [{ gate_id: "gate.ok", passed: true }],
    metric_readings: [
      { metric_id: "metric.tps", value: 120.0, candidate_ref: "cand-n1", relative_variance: 0.008, turn_index: 2 },
    ],
  });
  assert.equal(noisyTree.metrics[0]!.runner_strategy, "single_shot");

  // +0.6 gain on 120.0 is < 2 * (0.008 * 120.6) = 1.93 -> noise_limited_micro_gains!
  const noiseHeld = evaluateAcceptanceTree(noisyTree, {
    candidate_ref: "cand-n2",
    gate_results: [{ gate_id: "gate.ok", passed: true }],
    metric_readings: [
      { metric_id: "metric.tps", value: 120.6, candidate_ref: "cand-n2", relative_variance: 0.008, turn_index: 3 },
    ],
  });
  assert.equal(noiseHeld.milestone_status, "ratchet_promoted");
  assert.equal(noiseHeld.metrics[0]!.runner_strategy, "paired_abba");
  assert.equal(noiseHeld.metrics[0]!.ratchet.best_value, 120.0);
  assert.equal(noiseHeld.metrics[0]!.ratchet.best_candidate_ref, "cand-n1");
  assert.equal(noiseHeld.metrics[0]!.ratchet.l4_counterfactual_escalated, false);
  const noiseGuidance = projectAcceptanceTreeTurnGuidance(noiseHeld);
  assert.notEqual(noiseGuidance, null);
  assert.equal(noiseGuidance!.kind, "noise_limited_micro_gains");
  assert.equal(noiseGuidance!.recommended_action, "verify_micro_gain_with_paired_abba");
  assert.equal(noiseGuidance!.noise_limited_metrics?.[0]!.probe_candidate_ref, "cand-n2");

  // Re-running cand-n2 with multi-round paired_abba de-noising (relative_variance = 0.001 -> 2*sigma = 0.24 < 0.65)
  // confirms the micro-gain and promotes the ratchet cleanly!
  const denoised = evaluateAcceptanceTree(noiseHeld, {
    candidate_ref: "cand-n2",
    gate_results: [{ gate_id: "gate.ok", passed: true }],
    metric_readings: [
      {
        metric_id: "metric.tps",
        value: 120.65,
        candidate_ref: "cand-n2",
        relative_variance: 0.001,
        runner_strategy: "paired_abba",
        turn_index: 4,
      },
    ],
  });
  assert.equal(denoised.metrics[0]!.ratchet.best_value, 120.65);
  assert.equal(denoised.metrics[0]!.ratchet.best_candidate_ref, "cand-n2");
  assert.equal(projectAcceptanceTreeTurnGuidance(denoised), null);

  // 4. Token-ROI collapse + post-checkpoint dead-end exclusions + budgeted_continuation feasibility check
  let roiTree = bootstrapAcceptanceTree({
    goal_id: "token-roi-stall",
    objective: "Maximize solver score",
    gates: [{ id: "gate.ok", title: "Valid certificate" }],
    metrics: [{ id: "metric.score", metric: "score", unit: "pts", higher_is_better: true }],
  });
  for (const [idx, cand, val, tok] of [
    [1, "cand-r0", 100, 1_000_000],
    [2, "cand-r1", 200, 1_000_000], // +100 / Mtok
    [3, "cand-dead-regress", 195, 2_000_000], // regressed dead-end
    [4, "cand-burn-1", 235, 60_000_000], // +0.58 / Mtok (<< 15% of 100/Mtok)
    [5, "cand-burn-2", 265, 60_000_000], // +0.50 / Mtok -> Token-ROI collapse!
  ] as const) {
    roiTree = evaluateAcceptanceTree(roiTree, {
      candidate_ref: cand,
      gate_results: [{ gate_id: "gate.ok", passed: true }],
      metric_readings: [
        { metric_id: "metric.score", value: val, candidate_ref: cand, token_cost: tok, turn_index: idx },
      ],
      ...(idx === 5
        ? {
            remaining_budget: {
              wall_minutes: 45,
              token_budget: 200_000_000,
              authoritative_eval_slots: 3,
              eval_duration_minutes: 5,
            },
          }
        : {}),
    });
  }
  assert.equal(roiTree.milestone_status, "stalled_l4_branching");
  assert.equal(roiTree.metrics[0]!.ratchet.plateau_reason, "token_roi_collapsed");
  const roiGuidance = projectAcceptanceTreeTurnGuidance(roiTree);
  assert.notEqual(roiGuidance, null);
  assert.equal(roiGuidance!.kind, "stalled_l4_branching");
  assert.equal(
    roiGuidance!.recommended_action,
    "probe_counterfactual_mechanism_before_switching",
  );
  const stalledEntry = roiGuidance!.stalled_metrics[0]!;
  assert.equal(stalledEntry.best_candidate_ref, "cand-burn-2");
  assert.equal(stalledEntry.plateau_reason, "token_roi_collapsed");
  assert.ok(stalledEntry.dead_end_exclusions.includes("cand-dead-regress"));
  assert.ok(stalledEntry.dead_end_exclusions.includes("cand-burn-1"));
  assert.ok(!stalledEntry.dead_end_exclusions.includes("cand-burn-2"));
  assert.equal(stalledEntry.budget_feasibility.status, "feasible");
  assert.equal(stalledEntry.budget_feasibility.remaining_work_window_minutes, 40);
  assert.equal(stalledEntry.budget_feasibility.switch_mechanism_disposition, "probe_then_decide");
  assert.equal(stalledEntry.budget_feasibility.reversible_probe_feasible, true);
  assert.equal(
    stalledEntry.budget_feasibility.recommended_action,
    "probe_counterfactual_mechanism_before_switching",
  );

  // Intermediate deadline (14m wall, 5m eval -> 9m work window): full 20m switch is deadline_infeasible,
  // but smaller 12.5m bounded diagnostic probe remains feasible -> downgrades to probe_counterfactual_mechanism_before_switching!
  const midBudgetGuidance = projectAcceptanceTreeTurnGuidance(roiTree, {
    remaining_budget: {
      wall_minutes: 14,
      token_budget: 200_000_000,
      authoritative_eval_slots: 2,
      eval_duration_minutes: 5,
    },
  });
  assert.equal(midBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.status, "deadline_infeasible");
  assert.equal(
    midBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.switch_mechanism_disposition,
    "reject_infeasible",
  );
  assert.equal(
    midBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.bounded_probe_status,
    "feasible",
  );
  assert.equal(
    midBudgetGuidance!.recommended_action,
    "probe_counterfactual_mechanism_before_switching",
  );

  // Exhausted deadline (6m wall, 5m eval -> 1m work window): both full switch and bounded probe are deadline_infeasible
  // -> stops unconfirmable branching and retains verified checkpoint!
  const tightBudgetGuidance = projectAcceptanceTreeTurnGuidance(roiTree, {
    remaining_budget: {
      wall_minutes: 6,
      token_budget: null,
      authoritative_eval_slots: null,
      eval_duration_minutes: 5,
    },
  });
  assert.equal(tightBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.status, "deadline_infeasible");
  assert.equal(
    tightBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.switch_mechanism_disposition,
    "reject_infeasible",
  );
  assert.equal(
    tightBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.bounded_probe_status,
    "deadline_infeasible",
  );
  assert.equal(
    tightBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.reversible_probe_feasible,
    false,
  );
  assert.equal(
    tightBudgetGuidance!.recommended_action,
    "retain_verified_checkpoint_budget_exhausted",
  );

  // Direct-switch budget without reversible fallback token slack (median observedEvalTokens = 2M:
  // 6.5M budget fits 4M switch + 2M eval = 6M, but not 4M probe + 2M baseline + 2M eval = 8M)
  // -> viable_direct_continuation -> branch_counterfactual_architecture_from_best_checkpoint!
  const directSwitchGuidance = projectAcceptanceTreeTurnGuidance(roiTree, {
    remaining_budget: {
      wall_minutes: 25,
      token_budget: 6_500_000,
      authoritative_eval_slots: 1,
      eval_duration_minutes: 5,
    },
  });
  assert.equal(
    directSwitchGuidance!.stalled_metrics[0]!.budget_feasibility.switch_mechanism_disposition,
    "viable_direct_continuation",
  );
  assert.equal(
    directSwitchGuidance!.recommended_action,
    "branch_counterfactual_architecture_from_best_checkpoint",
  );

  // Unknown budget preserves nulls without coercing bounds to zero -> branch_counterfactual_architecture_from_best_checkpoint
  const unknownBudgetGuidance = projectAcceptanceTreeTurnGuidance(roiTree, {
    remaining_budget: null,
  });
  assert.equal(
    unknownBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.status,
    "unknown_budget_bounds",
  );
  assert.equal(
    unknownBudgetGuidance!.stalled_metrics[0]!.budget_feasibility.remaining_work_window_minutes,
    null,
  );
  assert.equal(
    unknownBudgetGuidance!.recommended_action,
    "branch_counterfactual_architecture_from_best_checkpoint",
  );

  // 5. Multi-metric L4-ROUTE-SCOPE permutation control ([A, B] vs [B, A]):
  // Metric A (checkpoint sample-1, 60M tokens/eval) is token_infeasible under a 15M token budget
  // (both switch_mechanism and bounded_probe are reject_infeasible), whereas Metric B
  // (checkpoint sample-2, 1M tokens/eval) has a feasible probe_then_decide route.
  // Swapping declaration order [A, B] <-> [B, A] MUST select Metric B and sample-2 deterministically!
  const buildTwoMetricStalledTree = (order: "AB" | "BA") => {
    const metricA = {
      id: "metric.a",
      metric: "heavy_eval_score",
      unit: "pts",
      higher_is_better: true,
      primary: true,
    };
    const metricB = {
      id: "metric.b",
      metric: "light_eval_score",
      unit: "pts",
      higher_is_better: true,
      primary: false,
    };
    let tree = bootstrapAcceptanceTree({
      goal_id: `multi-metric-${order}`,
      objective: "Optimize dual metrics within shared token budget",
      gates: [{ id: "gate.ok", title: "Oracle invariants hold" }],
      metrics: order === "AB" ? [metricA, metricB] : [metricB, metricA],
    });
    for (const [idx, candA, valA] of [
      [1, "a-base", 100],
      [2, "sample-1", 200],
      [3, "a-flat-1", 198],
      [4, "a-flat-2", 199],
    ] as const) {
      tree = evaluateAcceptanceTree(tree, {
        candidate_ref: candA,
        gate_results: [{ gate_id: "gate.ok", passed: true }],
        metric_readings: [
          {
            metric_id: "metric.a",
            value: valA,
            candidate_ref: candA,
            token_cost: 60_000_000,
            turn_index: idx,
          },
        ],
      });
    }
    for (const [idx, candB, valB] of [
      [5, "b-base", 100],
      [6, "sample-2", 200],
      [7, "b-flat-1", 198],
      [8, "b-flat-2", 199],
    ] as const) {
      tree = evaluateAcceptanceTree(tree, {
        candidate_ref: candB,
        gate_results: [{ gate_id: "gate.ok", passed: true }],
        metric_readings: [
          {
            metric_id: "metric.b",
            value: valB,
            candidate_ref: candB,
            token_cost: 1_000_000,
            turn_index: idx,
          },
        ],
      });
    }
    return projectAcceptanceTreeTurnGuidance(tree, {
      remaining_budget: {
        wall_minutes: 45,
        token_budget: 15_000_000,
        authoritative_eval_slots: 4,
        eval_duration_minutes: 5,
      },
    });
  };

  const guidanceAB = buildTwoMetricStalledTree("AB")!;
  const guidanceBA = buildTwoMetricStalledTree("BA")!;
  for (const g of [guidanceAB, guidanceBA]) {
    assert.equal(g.kind, "stalled_l4_branching");
    assert.equal(g.recommended_action, "probe_counterfactual_mechanism_before_switching");
    assert.equal(g.selected_metric_id, "metric.b");
    assert.equal(g.stalled_metrics[0]!.id, "metric.b");
    assert.equal(g.stalled_metrics[0]!.best_candidate_ref, "sample-2");
    assert.equal(g.stalled_metrics[0]!.budget_feasibility.status, "feasible");
    assert.equal(g.stalled_metrics[1]!.id, "metric.a");
    assert.equal(g.stalled_metrics[1]!.best_candidate_ref, "sample-1");
    assert.equal(g.stalled_metrics[1]!.budget_feasibility.status, "token_infeasible");
    assert.equal(
      g.stalled_metrics[1]!.budget_feasibility.bounded_probe_disposition,
      "reject_infeasible",
    );
  }
  assert.deepEqual(guidanceAB, guidanceBA);

  // 6. TRAJECTORY-UNIT-SCALE invariance through real evaluateAcceptanceTree with noisy readings (1 vs 1e-13):
  // - Productive 5% step (20 -> 200 -> 210 at 0.8% relative_variance) promotes cand-u2 and keeps single_shot at BOTH scales.
  // - Noise-submerged 0.5% step (100 -> 120 -> 120.6 at 0.8% relative_variance) holds cand-u2 as diagnostic_only and escalates paired_abba at BOTH scales.
  // - Historical variance fallback (when latest point omits relative_variance) also scales proportionally without a fixed 1e-9 floor.
  const runScaledNoisyTrajectory = (
    baseValues: readonly [number, number, number],
    scale: number,
    omitLatestVariance = false,
  ) => {
    let t = bootstrapAcceptanceTree({
      goal_id: `unit-scale-${String(scale)}-${String(baseValues[2])}-${String(omitLatestVariance)}`,
      objective: "Preserve identical checkpoints and runner strategies across equivalent units",
      gates: [{ id: "gate.ok", title: "Exactness oracle holds" }],
      metrics: [{ id: "metric.m", metric: "signal", unit: "u", higher_is_better: true }],
    });
    baseValues.forEach((rawVal, idx) => {
      const cand = `cand-u${String(idx)}`;
      t = evaluateAcceptanceTree(t, {
        candidate_ref: cand,
        gate_results: [{ gate_id: "gate.ok", passed: true }],
        metric_readings: [
          {
            metric_id: "metric.m",
            value: rawVal * scale,
            candidate_ref: cand,
            ...(omitLatestVariance && idx === 2 ? {} : { relative_variance: 0.008 }),
            turn_index: idx + 1,
          },
        ],
      });
    });
    return t;
  };

  for (const omitLatest of [false, true] as const) {
    const prodUnscaled = runScaledNoisyTrajectory([20, 200, 210], 1, omitLatest);
    const prodSubNano = runScaledNoisyTrajectory([20, 200, 210], 1e-13, omitLatest);
    assert.equal(prodUnscaled.metrics[0]!.ratchet.best_candidate_ref, "cand-u2");
    assert.equal(prodSubNano.metrics[0]!.ratchet.best_candidate_ref, "cand-u2");
    assert.equal(prodUnscaled.metrics[0]!.history.at(-1)?.status, "promoted");
    assert.equal(prodSubNano.metrics[0]!.history.at(-1)?.status, "promoted");
    assert.equal(prodUnscaled.metrics[0]!.runner_strategy, "single_shot");
    assert.equal(prodSubNano.metrics[0]!.runner_strategy, "single_shot");
    assert.equal(projectAcceptanceTreeTurnGuidance(prodUnscaled), null);
    assert.equal(projectAcceptanceTreeTurnGuidance(prodSubNano), null);

    const microUnscaled = runScaledNoisyTrajectory([100, 120, 120.6], 1, omitLatest);
    const microSubNano = runScaledNoisyTrajectory([100, 120, 120.6], 1e-13, omitLatest);
    assert.equal(microUnscaled.metrics[0]!.ratchet.best_candidate_ref, "cand-u1");
    assert.equal(microSubNano.metrics[0]!.ratchet.best_candidate_ref, "cand-u1");
    assert.equal(microUnscaled.metrics[0]!.history.at(-1)?.status, "diagnostic_only");
    assert.equal(microSubNano.metrics[0]!.history.at(-1)?.status, "diagnostic_only");
    assert.equal(microUnscaled.metrics[0]!.runner_strategy, "paired_abba");
    assert.equal(microSubNano.metrics[0]!.runner_strategy, "paired_abba");
    assert.equal(
      projectAcceptanceTreeTurnGuidance(microUnscaled)?.recommended_action,
      "verify_micro_gain_with_paired_abba",
    );
    assert.equal(
      projectAcceptanceTreeTurnGuidance(microSubNano)?.recommended_action,
      "verify_micro_gain_with_paired_abba",
    );
  }
});

test("benchmark_frontier_qualification reuses AcceptanceTree single-owner metric vocabularies", () => {
  assert.strictEqual(BFQ_METRIC_RUNNER_STRATEGIES, METRIC_RUNNER_STRATEGIES);
  assert.strictEqual(BFQ_METRIC_POINT_STATUSES, METRIC_POINT_STATUSES);
});

for (const provider of ["file", "sqlite"] as const) {
  test(`${provider}: promotion uses the same retained gate evidence across a reload`, async () => {
    const scratch = await mkdtemp(join(tmpdir(), "gate-evidence-"));
    const goalId = "gate-reload";
    const open = () => provider === "file"
      ? new FileAuthorityStore(scratch, goalId)
      : new SqliteAuthorityStore(scratch, goalId);
    try {
      const seeded = await open().commitAuthority({
        operation_id: "seed",
        expected_provider_revision: null,
        next_projection: authorityProjectionFixture(goalId, []),
        events: [], receipts: [],
      });
      assert.equal(seeded.status, "applied");
      async function submit(operation_id: string, document: Record<string, unknown>) {
        const store = open();
        const loaded = await store.loadAuthority();
        assert.equal(loaded.status, "loaded");
        const result = await mutateGoalAcceptanceTree(store, {
          goal_id: goalId, operation_id, actor_agent_id: null, expected_provider_revision: loaded.provider_revision,
          tree_operation: operation_id === "bootstrap" ? "bootstrap" : "evaluate", document,
        });
        assert.equal(result.status, "applied", JSON.stringify(result));
        const reloaded = await open().loadAuthority();
        assert.equal(reloaded.status, "loaded");
        return readGoalAcceptanceTree(reloaded.head, goalId)!;
      }
      await submit("bootstrap", {
        objective: "Measure latency",
        gates: [{ id: "gate.check", title: "Correct output" }],
        metrics: [{ id: "metric.time", metric: "latency", unit: "ms", higher_is_better: false }],
      });
      const pass = (i: number) => ({ gate_id: "gate.check", passed: true, candidate_ref: `build-${i}` });
      const full = await submit("fill", { gate_results: Array.from({ length: 64 }, (_, i) => pass(i)) });
      const gate_results = [pass(64)];
      const metric_readings = [{ metric_id: "metric.time", candidate_ref: "build-0", value: 5, turn_index: 1 }];
      const together = evaluateAcceptanceTree(full, { gate_results, metric_readings });
      const evicted = await submit("evict", { gate_results });
      assert.equal(evicted.gates[0]!.verified_candidate_refs?.includes("build-0"), false);
      const separate = await submit("read", { metric_readings });
      for (const tree of [separate, together]) {
        const metric = tree.metrics[0]!;
        assert.equal(metric.history.at(-1)!.status, "diagnostic_only");
        assert.deepEqual(metric.history.at(-1)!.failing_gate_ids, ["gate.check"]);
        assert.equal(metric.ratchet.best_candidate_ref, null);
      }
      const fresh = await submit("recheck", { gate_results: [pass(0)], metric_readings });
      assert.equal(fresh.metrics[0]!.ratchet.best_candidate_ref, "build-0");
    } finally {
      await rm(scratch, { recursive: true, force: true });
    }
  });
}

test("gate-only milestones require the latest passes to agree on the candidate", () => {
  const base = bootstrapAcceptanceTree({
    goal_id: "rollout", objective: "Preserve restart and follow future policy changes",
    gates: [{ id: "gate.restart", title: "Restart" }, { id: "gate.policy", title: "Policy" }],
  });
  const restart = { gate_id: "gate.restart", passed: true };
  const policy = { gate_id: "gate.policy", passed: true };
  const first = evaluateAcceptanceTree(base, { candidate_ref: "a", gate_results: [restart] });
  const split = evaluateAcceptanceTree(first, { candidate_ref: "b", gate_results: [policy] });
  assert.deepEqual(split.gates.map(g => g.verdict), ["passed", "passed"]);
  assert.equal(split.milestone_status, "cold_start_ready");
  const same = evaluateAcceptanceTree(split, { candidate_ref: "b", gate_results: [restart] });
  assert.equal(same.milestone_status, "gates_verified");
  // A historical pass for B remains useful to metrics but is not the latest result.
  const changed = evaluateAcceptanceTree(same, { candidate_ref: "c", gate_results: [policy] });
  assert.equal(changed.milestone_status, "cold_start_ready");
  const mixed = evaluateAcceptanceTree(base, {
    gate_results: [{ ...policy, candidate_ref: "b" }, { ...restart, candidate_ref: "a" }],
  });
  assert.equal(mixed.milestone_status, "cold_start_ready");
  assert.equal(evaluateAcceptanceTree(first, { gate_results: [policy] }).milestone_status, "cold_start_ready");
  assert.equal(evaluateAcceptanceTree(base, { gate_results: [restart, policy] }).milestone_status, "gates_verified");
});
