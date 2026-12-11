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

test("cold-start bootstrapAcceptanceTree adapts between climbing_curve and compact_gates without manual Research Mode", () => {
  const quantTree = bootstrapAcceptanceTree({
    goal_id: "cli-retrieval",
    objective: "Optimize composable CLI trajectory search latency <= 15ms while preserving recall",
    sealed_holdout_ref: `sha256:${"e".repeat(64)}`,
  });
  assert.equal(quantTree.capability_profile.first_screen_mode, "climbing_curve");
  assert.equal(quantTree.capability_profile.out_of_tree_seal_active, true);
  assert.equal(quantTree.capability_profile.active_tier, "auto_escalated");
  assert.ok(quantTree.gates.length >= 3);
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

test("benchmark_frontier_qualification reuses AcceptanceTree single-owner metric vocabularies", () => {
  assert.strictEqual(BFQ_METRIC_RUNNER_STRATEGIES, METRIC_RUNNER_STRATEGIES);
  assert.strictEqual(BFQ_METRIC_POINT_STATUSES, METRIC_POINT_STATUSES);
});
