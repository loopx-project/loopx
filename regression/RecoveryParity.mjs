// Run from the repository root with Node 24 and Lean 4.22. The comparison
// covers these finite input partitions, not the storage or clock decoders.
import {quotaInferenceRuns, turnLifetime} from "../loopx/control_plane/quota/source_admission.ts";
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {mkdtempSync, readFileSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {lookupQuotaAccountingReplay} from "../loopx/control_plane/quota/accounting_artifact_transaction.ts";
import {evaluateCanonicalTaskLeaseProof} from "../loopx/control_plane/coordination/task_lease_proof.ts";
import {leaseOwnerRejection} from "../loopx/control_plane/work_items/task_lease_eligibility.ts";
import {decodeRefreshRetry, refreshRecovery} from "../loopx/control_plane/quota/refresh_recovery.ts";

const model = readFileSync("regression/RecoveryParity.lean", "utf8") + "\nopen RecoveryParity\n";
const rows = [];
const now = new Date("2026-01-01T00:00:00Z");
for (let n = 0; n < 512; n++) {
  const fault = bit => Boolean(n & (1 << bit));
  const todo = {
    todo_id: "item", role: "agent", status: fault(0) ? "done" : "open",
    excluded_agents: fault(1) ? ["worker"] : [], claimed_by: fault(2) ? "peer" : "worker",
    task_class: fault(3) ? "user_action" : "advancement_task",
  };
  const registered_agents = fault(4) ? ["peer"] : ["worker", "peer"];
  if (n < 32) {
    const allowed = leaseOwnerRejection(todo, "worker", registered_agents) === null;
    rows.push(`example : eligible ${n} = ${allowed} := by decide`);
  }
  const proof = evaluateCanonicalTaskLeaseProof({
    todo, registered_agents, handoff_mode: "hard_lease", now,
    lease: {status: "active", owner: "worker", version: 4, lease_epoch: 2,
      idempotency_key: "current", expires_at: fault(5) ? now.toISOString() : "2026-01-02T00:00:00Z"},
    actor_agent_id: fault(6) ? "peer" : "worker",
    lease_idempotency_key: fault(7) ? "previous" : "current",
    lease_expected_version: fault(8) ? 3 : 4,
  });
  assert(["apply", "conflict", "rejected"].includes(proof.outcome));
  rows.push(`example : admits ${n} = ${proof.outcome === "apply"} := by decide`);
}

for (let n = 0; n < 64; n++) {
  const [prior, receipt, changed, mutation, workspace, waived] =
    Array.from({length: 6}, (_, i) => Boolean(n & (1 << i)));
  // Receipt without a writeback belongs to reconciliation upstream.
  if (receipt && !prior) continue;
  const request = decodeRefreshRetry({
    vision: null, unchanged_reason: null, merge_patch: false, workspace_requested: workspace,
    mutation: mutation ? {next_action: "different"} : {},
    delivery_outcome: changed ? "blocked" : "outcome_progress",
    delivery_batch_scale: null, delivery_boundary: null, progress_observation: null,
  });
  const record = prior ? {delivery_outcome: "outcome_progress"} : null;
  const {decision} = refreshRecovery(request, record, receipt, waived ? "not_required" : undefined, false);
  assert(["append", "reject", "supplement_workspace", "replay", "repair_receipt"].includes(decision));
  rows.push(`example : recovery ${prior} ${receipt} ${changed || mutation} ${workspace && !waived} = .${decision} := by decide`);
}

function check(cases) {
  const output = execFileSync("lean", ["--stdin"], {
    input: model + cases.join("\n") + "\n", encoding: "utf8", timeout: 60000,
  });
  assert.doesNotMatch(output, /declaration uses 'sorry'/);
}
assert.equal(rows.length, 592);
// Enumerate all histories through three records over the original lifetime
// and two recreations. An exact-source row must never enter an alias view.
for (let current = 0; current < 3; current++) {
  const tag = n => n ? "lifetime-" + n : undefined;
  function observe(history) {
    const records = history.map(n => ({goal_lifetime_id: tag(n), lifetime: n}));
    records.push({goal_ref: {}, lifetime: 99});
    const visible = quotaInferenceRuns({kind: "alias"}, records, tag(current));
    rows.push(`example : visibleRuns ${current} [${history}] = [${visible.map(r => r.lifetime)}] := by decide`);
    if (history.length < 3) for (let n = 0; n < 3; n++) observe([...history, n]);
  }
  observe([]);
}
assert.equal(rows.length, 712);
check(rows);
for (const fault of ["visibleRuns 0 [0, 1] = [0]", "visibleRuns 2 [1, 2] = [1, 2]", "eligible 2 = true", "admits 256 = true", "recovery true false false false = .append"]) {
  assert.throws(() => check([`example : ${fault} := by decide`]),
    e => e.status === 1 && e.stdout.includes("is false"));
}
console.log(`Lean checked ${rows.length} observations and rejected five negative controls.`);

// Compare the TS classification with the protocol on distinct rebuilds.
// Unmarked guards are historical. An untagged Run names lifetime zero.
{
  const cases = [readFileSync("regression/CrashRecovery.lean", "utf8"), "open CrashRecovery.Window"];
  const ids = [null, "sha256:" + "1".repeat(64), "sha256:" + "2".repeat(64)];
  const choices = [undefined, 0, 1, 2];
  for (const current of [1, 2]) for (const first of choices) for (const later of choices) {
    for (const run of choices) for (const paired of run === undefined ? [false] : [false, true]) {
      const runs = run === undefined ? [] : [{goal_lifetime_id: ids[run] ?? undefined}];
      const actual = turnLifetime(ids[current], [ids[first], ids[later]], runs, paired);
      const tags = [first, later, run].filter(n => n !== undefined);
      const bound = first !== undefined || paired;
      cases.push(`#guard scope ${current} ${bound} [${tags}] == .${actual}`);
    }
  }
  for (const invalid of ["", false, 0, {}, "not-a-lifetime"]) {
    assert.equal(turnLifetime(ids[1], [invalid], [], false), "conflict");
  }
  assert.equal(cases.length - 2, 224);
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {input: cases.join("\n") + "\n", encoding: "utf8"});
  console.log("Lean checked 224 Turn ownership observations.");
}

// Compare the actual streaming ledger reader with the newest-first model.
// Cover key reuse, repeated rows, and interleavings of two lifetime tags.
const dir = mkdtempSync(join(tmpdir(), "quota-replay-"));
try {
  const path = join(dir, "index.jsonl");
  const tag = n => n ? "sha256:" + "a".repeat(64) : null;
  const cases = [readFileSync("regression/SettlementReplay.lean", "utf8"), "open SettlementReplay"];
  async function observe(rows) {
    writeFileSync(path, rows.map(([lifetime, effect], position) => JSON.stringify({
      classification: "quota_slot_spent", effect_ref: String(effect), position,
      ...(lifetime ? {goal_lifetime_id: tag(lifetime)} : {}),
    }) + "\n").join(""));
    const history = rows.map(([l, e], i) => `⟨${l},${e},${i}⟩`).reverse();
    for (const lifetime of [0, 1]) for (const effect of [0, 1]) {
      const {resolution} = await lookupQuotaAccountingReplay(
        "spend", path, String(effect), true, null, false, tag(lifetime),
      );
      assert.notEqual(resolution.kind, "conflict");
      const hit = resolution.kind === "matched" ? "some " + resolution.record.position : "none";
      cases.push(`example : lookup ${lifetime} ${effect} [${history}] = ${hit} := by decide`);
    }
    if (rows.length < 3) {
      for (const l of [0, 1]) for (const e of [0, 1]) await observe([...rows, [l, e]]);
    }
  }
  await observe([]);
  assert.equal(cases.length - 2, 340);
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {input: cases.join("\n") + "\n", encoding: "utf8"});
  console.log("Lean checked 340 streaming replay observations.");
} finally {
  rmSync(dir, {recursive: true, force: true});
}
