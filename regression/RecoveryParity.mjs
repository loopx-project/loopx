// Run from the repository root with Node 24 and Lean 4.22. The comparison
// covers these finite input partitions, not the storage or clock decoders.
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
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

// Supply the same mutation on the original and the retry. A changed mutation
// would be rejected earlier and would not exercise additive-only recovery.
for (let n = 0; n < 64; n++) {
  const [missing, unsatisfied, later, mutation, workspace, receipt] =
    Array.from({length: 6}, (_, i) => Boolean(n & (1 << i)));
  const original = decodeRefreshRetry({
    vision: null, unchanged_reason: null, merge_patch: false, workspace_requested: false,
    mutation: mutation ? {next_action: "Review the result."} : {},
    delivery_outcome: "outcome_progress", delivery_batch_scale: "implementation",
    delivery_boundary: null, progress_observation: null,
  });
  const record = {
    delivery_outcome: original.delivery_outcome, delivery_batch_scale: original.delivery_batch_scale,
    refresh_recovery: refreshRecovery(original, null, false, undefined, false),
    vision_checkpoint: {
      decision: missing ? "missing_required" : "unchanged_with_reason", satisfied: !unsatisfied,
    },
  };
  const retry = {...original, unchanged_reason: "Scope unchanged.", workspace_requested: workspace};
  const {decision} = refreshRecovery(retry, record, receipt, undefined, later);
  assert(["reject", "supplement_checkpoint"].includes(decision));
  rows.push(`example : checkpoint ${missing} ${unsatisfied} ${later} ${mutation} ${workspace} = .${decision} := by decide`);
}

function check(cases) {
  const output = execFileSync("lean", ["--stdin"], {
    input: model + cases.join("\n") + "\n", encoding: "utf8", timeout: 60000,
  });
  assert.doesNotMatch(output, /declaration uses 'sorry'/);
}
assert.equal(rows.length, 656);
check(rows);
for (const fault of ["eligible 2 = true", "admits 256 = true", "recovery true false false false = .append",
  "checkpoint true true false true false = .supplement_checkpoint"]) {
  assert.throws(() => check([`example : ${fault} := by decide`]),
    e => e.status === 1 && e.stdout.includes("is false"));
}
console.log(`Lean checked ${rows.length} observations and rejected four negative controls.`);
