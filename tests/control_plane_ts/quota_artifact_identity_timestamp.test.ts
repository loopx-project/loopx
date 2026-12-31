import assert from "node:assert/strict";
import { mkdtemp, mkdir, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { readQuotaSpendEventFromRun, readQuotaVoidEventFromRun } from "../../loopx/control_plane/quota/accounting_artifact_transaction.ts";
import {
  evaluateQuotaVoidCommit,
  QUOTA_VOID_COMMIT_REQUEST_SCHEMA,
} from "../../loopx/control_plane/quota/void_commit.ts";

const goalId = "quota-artifact-identity-timestamp";
const indexGeneratedAt = "2026-08-25T11:59:00+00:00";

function beforeDecision(): Record<string, unknown> {
  return {
    should_run: false,
    normal_delivery_allowed: false,
    recovery_delivery_allowed: false,
    effective_action: "wait_for_quota",
    self_repair_allowed: false,
    capability_repair_allowed: false,
    workspace_repair_allowed: false,
    state: "throttled",
    safe_bypass_allowed: false,
    safe_bypass_kind: null,
    blocked_action_scope: "normal_delivery",
    agent_identity: { agent_id: "codex-main-control" },
    quota: {
      compute: 1,
      window_hours: 24,
      slot_minutes: 1,
      spent_slots: 2,
      allowed_slots: 5,
    },
  };
}

async function writeFixture(
  t: test.TestContext,
  artifactGeneratedAt: string,
  classification: "quota_slot_spent" | "quota_slot_voided" = "quota_slot_spent",
): Promise<{
  runtimeRoot: string;
  runsDir: string;
  row: Record<string, unknown>;
}> {
  const runtimeRoot = await mkdtemp(join(tmpdir(), "quota-artifact-identity-"));
  t.after(async () => {
    const { rm } = await import("node:fs/promises");
    await rm(runtimeRoot, { recursive: true, force: true });
  });
  const runsDir = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runsDir, { recursive: true });
  const jsonPath = join(runsDir, classification + ".json");
  await writeFile(
    jsonPath,
    `${JSON.stringify({
      generated_at: artifactGeneratedAt,
      goal_id: goalId,
      classification,
      quota_event: {
        event_type: classification,
        ...(classification === "quota_slot_voided" ? { voided_run_generated_at: "2026-08-25T11:50:00Z" } : {}),
        source: "heartbeat",
        slots: 2,
      },
    })}\n`,
    "utf8",
  );
  const row = {
    generated_at: indexGeneratedAt,
    goal_id: goalId,
    classification,
    json_path: jsonPath,
  };
  await writeFile(join(runsDir, "index.jsonl"), `${JSON.stringify(row)}\n`, "utf8");
  return { runtimeRoot, runsDir, row };
}

test("spend artifact identity accepts equivalent generated_at spellings", async (t) => {
  for (const artifactGeneratedAt of [
    "2026-08-25T11:59:00Z",
    "2026-08-25T19:59:00+08:00",
    "2026-08-25T11:59:00Z ",
  ]) {
    const fixture = await writeFixture(t, artifactGeneratedAt);
    const event = await readQuotaSpendEventFromRun(
      fixture.runsDir,
      fixture.row,
      goalId,
    );
    assert.equal(event?.event_type, "quota_slot_spent");
    assert.equal(event?.slots, 2);

    const preview = await evaluateQuotaVoidCommit({
      schema_version: QUOTA_VOID_COMMIT_REQUEST_SCHEMA,
      effect_id: "quota-void-effect-identity",
      runtime_root: fixture.runtimeRoot,
      goal_id: goalId,
      voided_run_generated_at: indexGeneratedAt,
      source: "heartbeat",
      generated_at: "2026-08-25T12:00:00+00:00",
      execute: false,
      before: beforeDecision(),
    });
    assert.equal(preview.status, "preview");
    assert.equal(preview.payload.slots, 2);
  }
});

test("spend artifact identity still rejects a different generated_at instant", async (t) => {
  const fixture = await writeFixture(t, "2026-08-25T12:00:00Z");
  await assert.rejects(
    () => readQuotaSpendEventFromRun(fixture.runsDir, fixture.row, goalId),
    /quota spend JSON artifact identity does not match its index row/,
  );
});

test("spend artifact identity still rejects a one-microsecond timestamp gap", async (t) => {
  const fixture = await writeFixture(t, "2026-08-25T11:59:00.000001Z");
  await assert.rejects(
    () => readQuotaSpendEventFromRun(fixture.runsDir, fixture.row, goalId),
    /quota spend JSON artifact identity does not match its index row/,
  );
});

test("void readback compares instants without rounding the correction time", async (t) => {
  const { runsDir, row } = await writeFixture(t, "2026-08-25T19:59:00+08:00", "quota_slot_voided");
  const event = await readQuotaVoidEventFromRun(runsDir, row, goalId);
  assert.equal(event?.voided_run_generated_at, "2026-08-25T11:50:00Z");
  await assert.rejects(
    () => readQuotaVoidEventFromRun(runsDir, { ...row, generated_at: "2026-08-25T11:59:00.000001Z" }, goalId),
    /identity does not match its index row/,
  );
});
