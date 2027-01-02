import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {mkdtempSync, readFileSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {FileAuthorityStore} from "../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeSqliteAuthorityHandles} from "../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {matchesTreeRunPlan, mutateGoalAcceptanceTree} from "../loopx/control_plane/goals/acceptance_authority.ts";
import {authorityProjectionFixture} from "../tests/control_plane_ts/authority_projection_fixture.ts";

const model = readFileSync(new URL("./TreeRunParity.lean", import.meta.url), "utf8");
const checks = [];
const states = [];
for (const cold of [true, false]) {
  for (const digest of [0, 1]) {
    for (const revision of cold ? [1] : [1, 2, 3]) {
      for (const [index, life] of [null, "ginst_" + "a".repeat(32), "ginst_" + "b".repeat(32)].entries()) {
        states.push({life, cold, digest, revision, lean: `⟨${index}, ${cold}, ${digest}, ${revision}⟩`});
      }
    }
  }
}
const hash = id => String(id).repeat(64);
for (const current of states) {
  const tree = {digest: hash(current.digest), revision: current.revision};
  for (const plan of states) {
    const doc = {
      expected_goal_instance_id: plan.life,
      auto_bootstrap: plan.cold, expected_tree_digest: hash(plan.digest), expected_tree_revision: plan.revision,
    };
    const accepted = matchesTreeRunPlan(doc, tree, current.cold, current.life);
    checks.push(`example : admit ${plan.lean} ${current.lean} = ${accepted} := by decide`);
    for (const key of Object.keys(doc)) {
      const partial = {...doc};
      delete partial[key];
      assert.equal(matchesTreeRunPlan(partial, tree, current.cold, current.life), false);
    }
  }
}

const pairs = checks.length;
for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  const dir = mkdtempSync(join(tmpdir(), "tree-run-"));
  const goal = "tree-run";
  const reopen = () => {
    closeSqliteAuthorityHandles(dir);
    return new Store(dir, goal);
  };
  try {
    const seed = await reopen().commitAuthority({operation_id: "seed", expected_provider_revision: null,
      events: [], receipts: [], next_projection: authorityProjectionFixture(goal, [])});
    assert.equal(seed.status, "applied");
    const base = {goal_id: goal, actor_agent_id: null};
    const bootstrap = await mutateGoalAcceptanceTree(reopen(), {...base, operation_id: "bootstrap",
      tree_operation: "bootstrap", expected_provider_revision: seed.provider_revision,
      document: {objective: "Check result", gates: [{id: "gate.check", title: "Check result"}]}});
    assert.equal(bootstrap.status, "applied");
    const tree = bootstrap.goal_acceptance_contract.acceptance_tree;
    const verdict = passed => [{gate_id: "gate.check", candidate_ref: "candidate", passed}];
    const request = {...base, operation_id: "run", tree_operation: "run_commit",
      expected_provider_revision: bootstrap.provider_revision, document: {
        auto_bootstrap: false, expected_goal_instance_id: null, expected_tree_digest: tree.digest,
        expected_tree_revision: tree.revision, candidate_ref: "candidate", gate_results: verdict(true)}};
    const first = await mutateGoalAcceptanceTree(reopen(), request);
    assert.equal(first.status, "applied");
    const saved = reopen();
    const original = await saved.readReceipt("run");
    assert.equal(original.status, "found");
    assert.equal(original.receipts.length, 1);
    assert.equal(original.receipts[0].result.tree_execution_receipt.candidate_ref, "candidate");
    assert.equal((await saved.loadAuthority()).head.goal_acceptance_tree.gates[0].verdict, "passed");

    // A later failure supersedes the verdict without changing the contract.
    const peer = await mutateGoalAcceptanceTree(reopen(), {...base, operation_id: "peer",
      tree_operation: "evaluate", expected_provider_revision: first.provider_revision,
      document: {gate_results: verdict(false)}});
    assert.equal(peer.status, "applied");
    const latest = reopen();
    const head = await latest.loadAuthority();
    const current = head.head.goal_acceptance_tree;
    assert.equal(current.digest, tree.digest);
    assert.equal(current.gates[0].verdict, "failed");
    assert.ok(current.revision > first.goal_acceptance_contract.acceptance_tree.revision);
    const history = await latest.scanCommitted(null, 8);
    assert.equal(history.status, "page");
    assert.equal(history.has_more, false);
    assert.deepEqual(history.transactions.map(t => t.operation_id), ["seed", "bootstrap", "run", "peer"]);

    // Project one warm Goal and digest as 0. The provider CAS is refreshed
    // only for the new operation so it reaches tree admission.
    const basis = revision => `⟨0, false, 0, ${revision}⟩`;
    for (const retry of [
      request,
      {...request, document: {...request.document, gate_results: verdict(false)}},
      {...request, operation_id: "fresh", expected_provider_revision: head.provider_revision},
    ]) {
      const result = await mutateGoalAcceptanceTree(reopen(), retry);
      const recorded = retry.operation_id === "run" ? "(some true)" : "none";
      const passed = retry.document.gate_results[0].passed;
      const outcome = result.reason_code === "coordination_operation_identity_mismatch" ? "mismatch"
        : result.reason_code === "acceptance_tree_digest_mismatch" ? "stale" : result.status;
      checks.push(`example : resolve ${recorded} ${passed} ${basis(tree.revision)} ${basis(current.revision)} = .${outcome} := by decide`);
      assert.equal(result.changed, false);
      if (retry === request) {
        assert.equal(result.cursor, original.cursor);
        assert.equal(result.provider_revision, original.provider_revision);
        assert.deepEqual(result.tree_execution_receipt, original.receipts[0].result.tree_execution_receipt);
        assert.deepEqual(result.goal_acceptance_contract, peer.goal_acceptance_contract);
      } else {
        assert.equal(result.status, "failed");
        assert.equal(result.tree_execution_receipt, undefined);
      }
      const after = reopen();
      assert.deepEqual(await after.loadAuthority(), head);
      assert.deepEqual(await after.readReceipt("run"), original);
      assert.deepEqual(await after.scanCommitted(null, 8), history);
      assert.equal((await after.readReceipt("fresh")).status, "missing");
    }
  } finally {
    closeSqliteAuthorityHandles(dir);
    rmSync(dir, {recursive: true, force: true});
  }
}

execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open TreeRunParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
console.log(`Lean checked ${pairs} tree admission pairs and ${checks.length - pairs} reopened decisions`);
