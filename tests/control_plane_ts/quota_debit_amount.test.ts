import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";

import { readQuotaSpendEventFromRun } from "../../loopx/control_plane/quota/accounting_artifact_transaction.ts";
import {
  evaluateQuotaSpendCommit,
  QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
} from "../../loopx/control_plane/quota/spend_commit.ts";

const goalId = "quota-debit-amount";

function decision(spentSlots: number): Record<string, unknown> {
  return {
    should_run: true,
    normal_delivery_allowed: true,
    recovery_delivery_allowed: false,
    effective_action: "advance",
    self_repair_allowed: false,
    capability_repair_allowed: false,
    workspace_repair_allowed: false,
    state: "eligible",
    safe_bypass_allowed: false,
    safe_bypass_kind: null,
    blocked_action_scope: null,
    compute: 1,
    window_hours: 24,
    slot_minutes: 1,
    spent_slots: spentSlots,
    allowed_slots: 1440,
  };
}

function preview(extra: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    ok: true,
    mode: "spend-slot",
    dry_run: true,
    goal_id: goalId,
    slots: 1,
    agent_id: "codex-main-control",
    appended: false,
    registry_mutated: false,
    before: decision(0),
    after: decision(1),
    after_recommended_action: "inspect next quota should-run decision",
    would_throttle: false,
    delivery_completion_spend: false,
    safe_bypass_spend: false,
    delivery_workspace_validated: false,
    ...extra,
  };
}

function request(runtimeRoot: string, extra: Record<string, unknown> = {}): Record<string, unknown> {
  const value = preview();
  return {
    schema_version: QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
    effect_id: "quota-debit-amount-effect",
    runtime_root: runtimeRoot,
    goal_id: goalId,
    source: "heartbeat",
    generated_at: "2026-08-25T12:00:00+08:00",
    execute: true,
    expected_index_digest: null,
    preview: value,
    before: value.before,
    after: value.after,
    resolved_agent_id: "codex-main-control",
    ...extra,
  };
}

async function tempRuntime(t: test.TestContext): Promise<string> {
  const runtimeRoot = await mkdtemp(join(tmpdir(), "loopx-quota-debit-amount-"));
  t.after(() => rm(runtimeRoot, { recursive: true, force: true }));
  return runtimeRoot;
}

test("native debit row states exactly the requested amount", async (t) => {
  const observations: string[] = [];
  for (const amount of [1, 2, 3]) {
    const root = await tempRuntime(t);
    const after = decision(amount);
    const written = await evaluateQuotaSpendCommit(request(root, {
      after, preview: preview({slots: amount, after}),
    }));
    assert.equal(written.status, "written");
    const index = join(root, "goals", goalId, "runs", "index.jsonl");
    const rows = (await readFile(index, "utf8")).trim().split("\n").map(row => JSON.parse(row));
    assert.equal(rows.length, 1);
    const event = await readQuotaSpendEventFromRun(dirname(index), rows[0], goalId);
    // The ledger sums stored numbers, so the row must hold the integer itself.
    assert.equal(typeof event?.slots, "number");
    assert.equal(event?.slots, amount);
    assert.equal(event?.slots, (after.spent_slots as number) - (decision(0).spent_slots as number));
    observations.push(
      `example : read (.whole ${amount}) = some ${amount} := by decide`,
      `example : Commits 0 ${amount} ${amount} (.whole ${amount}) := ⟨by decide, by decide⟩`,
    );
  }
  // No unreadable or inconsistent amount reaches the index.
  const refusals: [Record<string, unknown>, RegExp][] = [];
  for (const slots of [0, -1, 1.5, "2", null]) {
    refusals.push([{preview: preview({slots, after: decision(1)})}, /positive integer/]);
  }
  refusals.push([{after: decision(3), preview: preview({slots: 2, after: decision(3)})}, /spent_slots must equal/]);
  for (const [extra, reason] of refusals) {
    const root = await tempRuntime(t);
    await assert.rejects(evaluateQuotaSpendCommit(request(root, extra)), reason);
    await assert.rejects(readFile(join(root, "goals", goalId, "runs", "index.jsonl")), {code: "ENOENT"});
  }
  if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
    const model = await readFile(new URL("../../regression/DebitClaims.lean", import.meta.url), "utf8");
    const check = (lines: string[]) => execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
      input: [model, "open DebitClaims.Amount", ...lines, ""].join("\n"), timeout: 60000, stdio: ["pipe", "pipe", "pipe"],
    });
    check(observations);
    // A row that states one more slot than was debited must be rejected.
    assert.throws(() => check([`example : Commits 0 1 1 (.whole 2) := ⟨by decide, by decide⟩`]));
    assert.throws(() => check([`example : read .opaque = some 0 := by decide`]));
  }
});
