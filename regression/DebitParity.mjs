// Compare the real streaming index reader to the Lean fold after projecting
// one Goal and one effect. Each write is a fresh synthetic history.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { lookupQuotaAccountingReplay } from "../loopx/control_plane/quota/accounting_artifact_transaction.ts";

const dir = mkdtempSync(join(tmpdir(), "debit-claims-"));
const path = join(dir, "index.jsonl");
const model = readFileSync("regression/DebitClaims.lean", "utf8");
const checks = [];
const legacy = {classification: "quota_slot_spent", effect_ref: "a"};
const metadata = {quota_spend_commit: {effect_id: "a"}};
const alphabet = [
  [legacy, false],
  [{...legacy, ...metadata}, true],
  [{classification: legacy.classification, ...metadata}, true],
  [{...legacy, effect_ref: "b"}, null],
];

async function observe(rows, claims) {
  writeFileSync(path, rows.map(row => JSON.stringify(row) + "\n").join(""));
  const {resolution} = await lookupQuotaAccountingReplay("spend", path, "a", true);
  assert.equal(resolution.kind === "absent", claims.length === 0);
  if (resolution.kind === "conflict") assert.equal(resolution.reasonCode, "effect_id_conflict");
  checks.push(`example : ambiguous ([${claims}].foldl add {}) = ${resolution.kind === "conflict"} := by decide`);
}

async function explore(rows, claims) {
  await observe(rows, claims);
  if (rows.length === 4) return;
  for (const [row, bit] of alphabet) {
    await explore([...rows, row], bit === null ? claims : [...claims, bit]);
  }
}

try {
  await explore([], []);
  // A non-object scope contributes to the alias ledger. It cannot authorize
  // replay, so use a valid final row to isolate the duplicate veto.
  const debit = {...legacy, ...metadata};
  for (const goal_ref of [null, [], "invalid"]) {
    await observe([{...debit, goal_ref}, debit], [true, true]);
  }
  const other = {goal_id: "goal", goal_instance_id: "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"};
  await observe([{...debit, goal_ref: other}, debit], [true]);
  assert.equal(checks.length, 345);
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
    input: model + "\nopen DebitClaims\n" + checks.join("\n"), encoding: "utf8",
  });
  console.log("Lean checked", checks.length, "physical debit histories.");
} finally {
  rmSync(dir, {recursive: true, force: true});
}
