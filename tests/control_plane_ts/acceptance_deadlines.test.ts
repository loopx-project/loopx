import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { mutateGoalAcceptanceTree } from "../../loopx/control_plane/goals/acceptance_authority.ts";
import { readGoalAcceptanceTree } from "../../loopx/control_plane/goals/acceptance_tree.ts";
import { authorityProjectionFixture } from "./authority_projection_fixture.ts";

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  for (const leaf of ["gate", "metric"]) {
    test(`${Store.name}: ${leaf} deadline edits cannot reset a candidate's baseline`, async () => {
      const root = await mkdtemp(join(tmpdir(), "tree-deadline-"));
      try {
        const goal = "deadline";
        const store = new Store(root, goal);
        await store.commitAuthority({operation_id: "seed", expected_provider_revision: null,
          next_projection: authorityProjectionFixture(goal, []), events: [], receipts: []});
        async function load() {
          const result = await store.loadAuthority();
          assert.equal(result.status, "loaded");
          return result;
        }
        const read = async () => readGoalAcceptanceTree((await load()).head, goal)!;
        async function apply(tree_operation: string, document: Record<string, unknown>, actor: string | null = "worker") {
          const head = await load();
          const request = {goal_id: goal, operation_id: `op-${tree_operation}-${head.provider_revision}`,
            expected_provider_revision: head.provider_revision, actor_agent_id: actor, tree_operation, document};
          const result = await mutateGoalAcceptanceTree(store, request);
          assert.equal(result.status, "applied");
          assert.equal((await mutateGoalAcceptanceTree(store, request)).status, "replayed");
          return read();
        }
        await apply("bootstrap", {objective: "Measure latency under fixed limits",
          gates: [{id: "check", title: "Check output", check_argv: ["check"], timeout_seconds: 10}],
          metrics: [{id: "time", metric: "latency", unit: "ms", higher_is_better: false,
            measure_argv: ["measure"], timeout_seconds: 10}]}, null);
        const baseline = await apply("evaluate", {
          gate_results: [{gate_id: "check", candidate_ref: "A", passed: true}],
          metric_readings: [{metric_id: "time", candidate_ref: "A", value: 5}],
        });
        assert.equal(baseline.metrics[0]!.ratchet.baseline_value, 5);
        const edit = (timeout_seconds: number) => leaf === "gate"
          ? {update_gates: [{id: "check", timeout_seconds}]}
          : {upsert_metrics: [{id: "time", timeout_seconds}]};
        let current = await apply("evolve", edit(10));
        assert.equal(current.pending_owner_gate, null);
        assert.equal(current.digest, baseline.digest);
        for (const seconds of [60, 1]) {
          const held = await apply("evolve", edit(seconds));
          assert.equal(held.revision, current.revision + 1);
          assert.equal(held.metrics[0]!.ratchet.baseline_value, 5);
          assert.equal(held.pending_owner_gate?.violations[0]?.code,
            leaf === "gate" ? "gate_check_rewritten" : "metric_measure_rewritten");
          assert.equal(held.digest, baseline.digest);
          assert.deepEqual(held.gates, baseline.gates);
          assert.deepEqual(held.metrics, baseline.metrics);
          current = await apply("resolve_owner_gate", {decision: seconds === 1 ? "approve" : "reject"}, null);
          assert.equal(current.revision, held.revision + 1);
          assert.equal(current.pending_owner_gate, null);
          if (seconds === 60) assert.equal(current.digest, baseline.digest);
        }
        assert.notEqual(current.digest, baseline.digest);
        assert.equal(current.metrics[0]!.ratchet.baseline_value, null);
        assert.equal(current.metrics[0]!.ratchet.historical_best_value, 5);
      } finally {
        await rm(root, {recursive: true, force: true});
      }
    });
  }
}
