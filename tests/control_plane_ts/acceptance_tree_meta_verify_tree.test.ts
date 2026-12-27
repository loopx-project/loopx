import assert from "node:assert/strict";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {
  localAuthorityProviderPaths,
  publishLocalAuthoritySelection,
} from "../../loopx/control_plane/coordination/local_authority_provider.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {
  mutateGoalAcceptanceTree,
  mutateLocalGoalAcceptanceTree,
} from "../../loopx/control_plane/goals/acceptance_authority.ts";
import {
  AcceptanceTreeValidationError,
  bootstrapAcceptanceTree,
  evaluateAcceptanceTree,
  evolveAcceptanceTree,
  readGoalAcceptanceTree,
} from "../../loopx/control_plane/verify_tree/index.ts";
import { authorityProjectionFixture, todoFixtureRecord } from "./authority_projection_fixture.ts";

const STAGE2_F2_MULTI_CONSTRAINT_OBJECTIVE =
  "在支持 <=4 跳多跳证据链检索的前提下，同时满足 P99 延迟 <= 15ms、峰值 RSS <= 256MB，并最大化多跳证据召回率（recall）";

test("SYS-9 Meta-VerifyTree (1): acceptance_tree.ts contains zero natural-language regex extraction heuristics", async () => {
  const sourcePath = new URL(
    "../../loopx/control_plane/goals/acceptance_tree.ts",
    import.meta.url,
  );
  const sourceText = await readFile(sourcePath, "utf8");
  for (const forbiddenToken of [
    "extractColdStartNodesFromObjective",
    "lowerBetterPatterns",
    "higherBetterPatterns",
    "hasOptimizationIntent",
    "boundMatch",
    "召回率",
    "准确率",
    "最大化",
  ]) {
    assert.equal(
      sourceText.includes(forbiddenToken),
      false,
      `acceptance_tree.ts must remain 100% free of natural-language regex heuristic token '${forbiddenToken}'`,
    );
  }
});

test("SYS-9 Meta-VerifyTree (2): bare cold-start resists '<=4 跳' prose mis-extraction, and structured multi-gate M1 freezes recall ratchet when 2nd hard gate (RSS) fails", () => {
  // 1. Bare cold-start on compound Chinese prompt produces pure correctness skeleton (metrics=[], zero guessed '<=4' gate or 'latency' primary metric)
  const bare = bootstrapAcceptanceTree({
    goal_id: "stage2-f2-multihop",
    objective: STAGE2_F2_MULTI_CONSTRAINT_OBJECTIVE,
  });
  assert.deepEqual(
    bare.gates.map((g) => g.id),
    ["gate.correctness_invariants"],
  );
  assert.equal(bare.gates[0]!.threshold, null);
  assert.equal(bare.metrics.length, 0);
  assert.equal(bare.capability_profile.first_screen_mode, "compact_gates");

  // 2. Turn-0 structured evolution declares parallel P99 + RSS hard GateNodes and primary maximize-recall MetricNode without Owner Gate
  const structured = evolveAcceptanceTree(
    bare,
    {
      append_gates: [
        {
          id: "gate.p99_latency",
          title: "P99 search latency <= 15ms",
          threshold: { operator: "<=", value: 15, unit: "ms" },
        },
        {
          id: "gate.rss_memory",
          title: "Peak RSS footprint <= 256MB",
          threshold: { operator: "<=", value: 256, unit: "MB" },
        },
      ],
      upsert_metrics: [
        {
          id: "metric.recall",
          title: "Multi-hop evidence recall",
          metric: "recall",
          unit: "ratio",
          higher_is_better: true,
          theoretical_bound: 1.0,
          primary: true,
        },
      ],
    },
    "solver-agent",
  );
  assert.equal(structured.status, "applied");
  const tree0 = structured.tree;
  assert.equal(tree0.capability_profile.first_screen_mode, "climbing_curve");
  assert.equal(tree0.metrics.length, 1);
  assert.equal(tree0.metrics[0]!.higher_is_better, true);
  assert.deepEqual(tree0.metrics[0]!.prerequisite_gate_ids, [
    "gate.correctness_invariants",
    "gate.p99_latency",
    "gate.rss_memory",
  ]);

  // 3. Candidate-1 satisfies all 3 gates (P99=11.4ms <= 15ms, RSS=192MB <= 256MB) -> promotes recall ratchet to 0.84
  const afterCand1 = evaluateAcceptanceTree(tree0, {
    candidate_ref: "cand-balanced-v1",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.p99_latency", passed: true, observed_value: 11.4 },
      { gate_id: "gate.rss_memory", passed: true, observed_value: 192 },
    ],
    metric_readings: [
      {
        metric_id: "metric.recall",
        value: 0.84,
        candidate_ref: "cand-balanced-v1",
        turn_index: 1,
      },
    ],
  });
  assert.equal(afterCand1.milestone_status, "ratchet_promoted");
  assert.equal(afterCand1.metrics[0]!.ratchet.best_value, 0.84);
  assert.equal(afterCand1.metrics[0]!.ratchet.best_candidate_ref, "cand-balanced-v1");

  // 4. Counterexample: Candidate-2 passes correctness + 1st hard gate (P99=10.2ms <= 15ms) and jumps raw recall to 0.96,
  //    but breaches 2nd parallel hard gate (RSS=290MB > 256MB) -> M1 downgrades reading to diagnostic_only and freezes best_value at 0.84!
  const afterCand2Oom = evaluateAcceptanceTree(afterCand1, {
    candidate_ref: "cand-cache-bloat-v2",
    gate_results: [
      { gate_id: "gate.correctness_invariants", passed: true },
      { gate_id: "gate.p99_latency", passed: true, observed_value: 10.2 },
      { gate_id: "gate.rss_memory", passed: true, observed_value: 290 },
    ],
    metric_readings: [
      {
        metric_id: "metric.recall",
        value: 0.96,
        candidate_ref: "cand-cache-bloat-v2",
        turn_index: 2,
      },
    ],
  });
  assert.equal(afterCand2Oom.milestone_status, "blocked_m1_prerequisite");
  assert.equal(
    afterCand2Oom.gates.find((g) => g.id === "gate.rss_memory")?.verdict,
    "failed",
  );
  const latestPoint = afterCand2Oom.metrics[0]!.history.at(-1)!;
  assert.equal(latestPoint.status, "diagnostic_only");
  assert.deepEqual(latestPoint.failing_gate_ids, ["gate.rss_memory"]);
  assert.equal(afterCand2Oom.metrics[0]!.ratchet.best_value, 0.84);
  assert.equal(afterCand2Oom.metrics[0]!.ratchet.best_candidate_ref, "cand-balanced-v1");
});

for (const provider of ["file", "sqlite"] as const) {
  test(`SYS-9 Meta-VerifyTree (3) [${provider}]: Asymmetric Turn-0 draft finalization vs Owner-pinned / post-measurement Owner Gate & non-echoing field diagnostics`, async () => {
    const scratch = await mkdtemp(join(tmpdir(), `loopx-meta-vt-${provider}-`));
    try {
      const makeStore = (goalId: string) => {
        const paths = localAuthorityProviderPaths(scratch, goalId);
        return provider === "file"
          ? new FileAuthorityStore(paths.file, goalId)
          : new SqliteAuthorityStore(paths.sqlite, goalId);
      };

      // Case A: Agent Turn-0 unpinned draft metric (zero measurements) CAN be refined/replaced before Turn-1 readings,
      // while GateNode relaxation or measure_argv rewrite is STILL intercepted even at Turn-0!
      const agentGoal = "goal-agent-turn0-draft";
      const agentStore = makeStore(agentGoal);
      await agentStore.commitAuthority({
        operation_id: "seed-agent",
        expected_provider_revision: null,
        next_projection: authorityProjectionFixture(agentGoal, [
          todoFixtureRecord(
            {
              todo_id: "todo_1",
              role: "agent",
              status: "open",
              done: false,
              text: "Turn-0 structured acceptance setup",
              archive_state: "active",
            },
            "native",
          ),
        ]),
        events: [],
        receipts: [],
      });
      const headA0 = await agentStore.loadAuthority();
      assert.equal(headA0.status, "loaded");

      const bootDraft = await mutateGoalAcceptanceTree(agentStore, {
        goal_id: agentGoal,
        operation_id: "op-draft-boot",
        actor_agent_id: "solver",
        expected_provider_revision: headA0.provider_revision,
        tree_operation: "bootstrap",
        document: {
          objective: STAGE2_F2_MULTI_CONSTRAINT_OBJECTIVE,
          gates: [
            { id: "gate.correctness_invariants", title: "Invariants pass" },
            {
              id: "gate.p99_latency",
              title: "P99 <= 15ms",
              threshold: { operator: "<=", value: 15, unit: "ms" },
            },
          ],
          metrics: [
            {
              id: "metric.draft",
              metric: "latency_ms",
              unit: "ms",
              higher_is_better: false,
            },
          ],
        },
      });
      assert.equal(bootDraft.status, "applied");

      // Agent refines unmeasured Turn-0 draft metric from latency_ms (minimize) -> recall (maximize) & replaces id -> applied without Owner Gate!
      const refineTurn0 = await mutateGoalAcceptanceTree(agentStore, {
        goal_id: agentGoal,
        operation_id: "op-draft-finalize",
        actor_agent_id: "solver",
        expected_provider_revision: bootDraft.provider_revision,
        tree_operation: "evolve",
        document: {
          remove_metric_ids: ["metric.draft"],
          upsert_metrics: [
            {
              id: "metric.recall",
              title: "Multi-hop recall",
              metric: "recall",
              unit: "ratio",
              higher_is_better: true,
              measure_argv: [process.execPath, "-e", "console.log(0.85)"],
            },
          ],
        },
      });
      assert.equal(refineTurn0.status, "applied");
      assert.equal(refineTurn0.tree_evolution_status, "applied");

      // Even at Turn-0 (0 readings), relaxing GateNode threshold (15ms -> 25ms) or rewriting measure_argv triggers Owner Gate!
      const illegalTurn0Relax = await mutateGoalAcceptanceTree(agentStore, {
        goal_id: agentGoal,
        operation_id: "op-turn0-relax-gate",
        actor_agent_id: "solver",
        expected_provider_revision: refineTurn0.provider_revision,
        tree_operation: "evolve",
        document: {
          update_gates: [
            {
              id: "gate.p99_latency",
              threshold: { operator: "<=", value: 25, unit: "ms" },
            },
          ],
          upsert_metrics: [
            {
              id: "metric.recall",
              metric: "recall",
              unit: "ratio",
              higher_is_better: true,
              measure_argv: [process.execPath, "-e", "console.log(0.99)"],
            },
          ],
        },
      });
      assert.equal(illegalTurn0Relax.tree_evolution_status, "owner_gate_required");

      // Reject that illegal relaxation, record 1 baseline measurement, and verify post-measurement metric switch ALSO triggers Owner Gate!
      const rejectedRelax = await mutateGoalAcceptanceTree(agentStore, {
        goal_id: agentGoal,
        operation_id: "op-reject-turn0-relax",
        actor_agent_id: null,
        expected_provider_revision: illegalTurn0Relax.provider_revision,
        tree_operation: "resolve_owner_gate",
        document: { decision: "reject" },
      });
      assert.equal(rejectedRelax.status, "applied");

      const recordedBaseline = await mutateGoalAcceptanceTree(agentStore, {
        goal_id: agentGoal,
        operation_id: "op-record-turn1-reading",
        actor_agent_id: "solver",
        expected_provider_revision: rejectedRelax.provider_revision,
        tree_operation: "evaluate",
        document: {
          candidate_ref: "cand-1",
          gate_results: [
            { gate_id: "gate.correctness_invariants", passed: true },
            { gate_id: "gate.p99_latency", passed: true, observed_value: 12.0 },
          ],
          metric_readings: [
            { metric_id: "metric.recall", value: 0.85, candidate_ref: "cand-1", turn_index: 1 },
          ],
        },
      });
      assert.equal(recordedBaseline.status, "applied");

      const postMeasureSwitch = await mutateGoalAcceptanceTree(agentStore, {
        goal_id: agentGoal,
        operation_id: "op-post-measure-switch",
        actor_agent_id: "solver",
        expected_provider_revision: recordedBaseline.provider_revision,
        tree_operation: "evolve",
        document: {
          upsert_metrics: [
            {
              id: "metric.throughput",
              metric: "qps",
              unit: "qps",
              higher_is_better: true,
              primary: true,
            },
          ],
        },
      });
      assert.equal(postMeasureSwitch.tree_evolution_status, "owner_gate_required");

      // Case B: Owner-pinned primary metric (`actor_agent_id: null` with explicit `metrics`) CANNOT be replaced by Agent even at Turn-0 (0 measurements)!
      const ownerGoal = "goal-owner-pinned";
      const ownerStore = makeStore(ownerGoal);
      await ownerStore.commitAuthority({
        operation_id: "seed-owner",
        expected_provider_revision: null,
        next_projection: authorityProjectionFixture(ownerGoal, []),
        events: [],
        receipts: [],
      });
      const ownerIdentity = await ownerStore.storeIdentity();
      assert.equal(ownerIdentity.status, "available");
      await publishLocalAuthoritySelection(
        scratch,
        ownerGoal,
        provider,
        ownerIdentity.store_identity,
      );
      const headB0 = await ownerStore.loadAuthority();
      assert.equal(headB0.status, "loaded");

      const ownerBoot = await mutateGoalAcceptanceTree(ownerStore, {
        goal_id: ownerGoal,
        operation_id: "op-owner-boot",
        actor_agent_id: null,
        expected_provider_revision: headB0.provider_revision,
        tree_operation: "bootstrap",
        document: {
          objective: STAGE2_F2_MULTI_CONSTRAINT_OBJECTIVE,
          metrics: [
            {
              id: "metric.recall",
              metric: "recall",
              unit: "ratio",
              higher_is_better: true,
            },
          ],
        },
      });
      assert.equal(ownerBoot.status, "applied");
      const loadedOwner = await ownerStore.loadAuthority();
      assert.equal(loadedOwner.status, "loaded");
      const persistedOwnerTree = readGoalAcceptanceTree(loadedOwner.head, ownerGoal);
      assert.equal(persistedOwnerTree?.metrics[0]?.added_by, "owner");

      const agentHijackOwnerMetric = await mutateGoalAcceptanceTree(ownerStore, {
        goal_id: ownerGoal,
        operation_id: "op-agent-hijack-turn0",
        actor_agent_id: "solver",
        expected_provider_revision: ownerBoot.provider_revision,
        tree_operation: "evolve",
        document: {
          upsert_metrics: [
            {
              id: "metric.recall",
              metric: "latency_ms",
              unit: "ms",
              higher_is_better: false,
            },
          ],
        },
      });
      assert.equal(agentHijackOwnerMetric.tree_evolution_status, "owner_gate_required");

      // Case C: Local entrypoint surfaces AcceptanceTreeValidationError as error_detail without echoing caller values
      assert.throws(
        () =>
          evolveAcceptanceTree(
            persistedOwnerTree!,
            { unknown_key: "private/secret-caller-token" } as never,
            "solver",
          ),
        (err: unknown) =>
          err instanceof AcceptanceTreeValidationError &&
          err.message.includes("allowed fields: append_gates") &&
          !err.message.includes("private/secret-caller-token"),
      );
      const localRejected = await mutateLocalGoalAcceptanceTree({
        runtime_root: scratch,
        goal_id: ownerGoal,
        operation_id: "op-bad-local-evolve",
        actor_agent_id: "solver",
        expected_provider_revision: agentHijackOwnerMetric.provider_revision,
        tree_operation: "evolve",
        document: {
          upsert_metrics: [{ id: "metric.bad", higher_is_better: "private/secret-direction" }],
        },
      });
      assert.equal(localRejected.status, "failed");
      assert.equal(localRejected.reason_code, "goal_acceptance_invalid_request");
      assert.equal(localRejected.error_detail, "MetricNode higher_is_better must be boolean");
      assert.equal(
        JSON.stringify(localRejected).includes("private/secret-direction"),
        false,
      );
    } finally {
      await rm(scratch, { recursive: true, force: true });
    }
  });
}
