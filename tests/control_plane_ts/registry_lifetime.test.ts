import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  registryLifetimeTransition,
  sameRegistryLifetime,
} from "../../loopx/control_plane/goals/registry_lifetime.ts";
import {
  evaluateQuotaSpendCommit,
  QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
} from "../../loopx/control_plane/quota/spend_commit.ts";

const GOAL_ID = "goal-lifetime-parity";
const SOURCE_ID = "source-registry-abc123";
const VALID_INSTANCE_A = "ginst_0123456789abcdef0123456789abcdef";
const VALID_INSTANCE_B = "ginst_fedcba9876543210fedcba9876543210";

function spendRequest(runtimeRoot: string, effectId: string, authority: Record<string, unknown>) {
  const before = {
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
    spent_slots: 0,
    allowed_slots: 1440,
  };
  const after = { ...before, spent_slots: 1 };
  const preview = {
    ok: true,
    mode: "spend-slot",
    dry_run: true,
    goal_id: GOAL_ID,
    slots: 1,
    agent_id: "codex-main-control",
    appended: false,
    registry_mutated: false,
    before,
    after,
    after_recommended_action: "inspect next quota should-run decision",
    would_throttle: false,
    delivery_completion_spend: false,
    safe_bypass_spend: false,
    delivery_workspace_validated: false,
  };
  return {
    schema_version: QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
    runtime_root: runtimeRoot,
    goal_id: GOAL_ID,
    execute: true,
    source: "heartbeat",
    generated_at: "2026-12-31T05:00:00Z",
    effect_id: effectId,
    expected_index_digest: null,
    resolved_agent_id: "codex-main-control",
    registry_authority: authority,
    preview,
    before,
    after,
  };
}

test("retire advances watermark once when present and is idempotent when already absent", () => {
  assert.deepEqual(
    registryLifetimeTransition({
      operation: "retire",
      goal_id: GOAL_ID,
      current: { present: true, watermark: 0 },
    }),
    { watermark: 1 },
  );
  // Omitted present retains compatibility with deletion_basis callers that already verified presence.
  assert.deepEqual(
    registryLifetimeTransition({
      operation: "retire",
      goal_id: GOAL_ID,
      current: { watermark: 0 },
    }),
    { watermark: 1 },
  );
  // Absent Goal retire must not advance watermark (matches Lifetime.lean double-delete idempotence).
  assert.deepEqual(
    registryLifetimeTransition({
      operation: "retire",
      goal_id: GOAL_ID,
      current: { present: false, watermark: 1 },
    }),
    { watermark: 1 },
  );
  assert.deepEqual(
    registryLifetimeTransition({
      operation: "retire",
      goal_id: GOAL_ID,
      current: { present: false },
    }),
    { watermark: 0 },
  );
  // Invariant checks still fail closed on absent or malformed records.
  assert.throws(
    () =>
      registryLifetimeTransition({
        operation: "retire",
        goal_id: GOAL_ID,
        current: { present: false, watermark: 2, lifetime: 1 },
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      registryLifetimeTransition({
        operation: "retire",
        goal_id: GOAL_ID,
        current: { present: "yes", watermark: 0 },
      }),
    EffectRuntimeRequestError,
  );
});

test("sameRegistryLifetime treats omitted watermark as zero for legacy null tickets and fails closed on undefined", () => {
  assert.equal(sameRegistryLifetime(GOAL_ID, null, { present: true, source: SOURCE_ID }), true);
  assert.equal(
    sameRegistryLifetime(GOAL_ID, null, { present: true, source: SOURCE_ID, watermark: 0 }),
    true,
  );
  assert.equal(
    sameRegistryLifetime(GOAL_ID, null, { present: true, source: SOURCE_ID, watermark: 1 }),
    false,
  );
  assert.equal(
    sameRegistryLifetime(GOAL_ID, null, { present: false, source: SOURCE_ID, watermark: 0 }),
    false,
  );
  assert.equal(
    sameRegistryLifetime(GOAL_ID, null, {
      present: true,
      source: SOURCE_ID,
      watermark: 0,
      goal_instance_id: VALID_INSTANCE_A,
    }),
    false,
  );
  assert.equal(
    sameRegistryLifetime(GOAL_ID, null, {
      present: true,
      source: SOURCE_ID,
      watermark: 0,
      provenance: { goal_instance_id: VALID_INSTANCE_A, lifetime: 0 },
    }),
    false,
  );
  assert.throws(
    () => sameRegistryLifetime(GOAL_ID, undefined, { present: true, source: SOURCE_ID, watermark: 0 }),
    EffectRuntimeRequestError,
  );
});

test("registry lifetime activation and comparison enforce canonical goal_instance_id format", () => {
  const baseFacts = { present: true, source: SOURCE_ID, watermark: 0 };
  const derived = registryLifetimeTransition({
    operation: "activate",
    goal_id: GOAL_ID,
    ticket: baseFacts,
    current: baseFacts,
  });
  assert.match(String(derived.goal_instance_id), /^ginst_[0-9a-f]{32}$/u);
  assert.equal(derived.lifetime, 0);

  const explicitValid = { ...baseFacts, goal_instance_id: VALID_INSTANCE_A };
  assert.deepEqual(
    registryLifetimeTransition({
      operation: "activate",
      goal_id: GOAL_ID,
      ticket: explicitValid,
      current: explicitValid,
    }),
    { goal_instance_id: VALID_INSTANCE_A, lifetime: 0 },
  );
  assert.equal(
    sameRegistryLifetime(GOAL_ID, explicitValid, {
      ...baseFacts,
      goal_instance_id: VALID_INSTANCE_B,
    }),
    false,
  );

  for (const badInstance of [
    "not-a-valid-ginst",
    "ginst_short",
    "ginst_0123456789ABCDEF0123456789ABCDEF",
    "goal_0123456789abcdef0123456789abcdef",
    "ginst_0123456789abcdef0123456789abcdef00",
  ]) {
    const badFacts = { ...baseFacts, goal_instance_id: badInstance };
    assert.throws(
      () =>
        registryLifetimeTransition({
          operation: "activate",
          goal_id: GOAL_ID,
          ticket: badFacts,
          current: badFacts,
        }),
      EffectRuntimeRequestError,
    );
    const badProvenance = {
      ...baseFacts,
      provenance: { goal_instance_id: badInstance, lifetime: 0 },
    };
    assert.throws(
      () => sameRegistryLifetime(GOAL_ID, badProvenance, badProvenance),
      EffectRuntimeRequestError,
    );
  }
});

test("real-disk spend commits and lifetime transitions match regression/Lifetime.lean", async (t) => {
  const runtimeRoot = await mkdtemp(join(tmpdir(), "loopx-registry-lifetime-"));
  t.after(() => rm(runtimeRoot, { recursive: true, force: true }));

  let present = true;
  let watermark = 0;
  const snapshot = () => ({ present, source: SOURCE_ID, watermark });
  const ticket0 = snapshot();

  // commit(0, 1) -> written
  const first = await evaluateQuotaSpendCommit(
    spendRequest(runtimeRoot, "lifetime-0-key-1", {
      ticket: ticket0,
      current: snapshot(),
      expected_agent: 0,
      current_agent: 0,
    }),
  );
  assert.equal(first.status, "written");

  // delete -> watermark becomes 1, present = false
  watermark = Number(
    registryLifetimeTransition({ operation: "retire", goal_id: GOAL_ID, current: snapshot() }).watermark,
  );
  present = false;
  assert.equal(watermark, 1);

  // second delete while absent -> watermark remains 1 (idempotent)
  watermark = Number(
    registryLifetimeTransition({ operation: "retire", goal_id: GOAL_ID, current: snapshot() }).watermark,
  );
  assert.equal(watermark, 1);

  // commit(0, 2) while absent -> conflict
  const whileAbsent = await evaluateQuotaSpendCommit(
    spendRequest(runtimeRoot, "lifetime-0-key-2", {
      ticket: ticket0,
      current: snapshot(),
      expected_agent: 0,
      current_agent: 0,
    }),
  );
  assert.equal(whileAbsent.status, "conflict");
  assert.equal(whileAbsent.reason_code, "stale_goal_authority");

  // create -> present = true, watermark = 1
  present = true;
  const ticket1 = snapshot();
  const activated1 = registryLifetimeTransition({
    operation: "activate",
    goal_id: GOAL_ID,
    ticket: ticket1,
    current: snapshot(),
  });
  assert.equal(activated1.lifetime, 1);

  // stale ticket0 commit(0, 2) after recreate -> conflict
  const staleAfterRecreate = await evaluateQuotaSpendCommit(
    spendRequest(runtimeRoot, "lifetime-0-key-2", {
      ticket: ticket0,
      current: snapshot(),
      expected_agent: 0,
      current_agent: 0,
    }),
  );
  assert.equal(staleAfterRecreate.status, "conflict");
  assert.equal(staleAfterRecreate.reason_code, "stale_goal_authority");

  // fresh ticket1 commit(1, 1) -> written; duplicate commit(1, 1) -> replayed
  const req1 = {
    ...spendRequest(runtimeRoot, "lifetime-1-key-1", {
      ticket: ticket1,
      current: snapshot(),
      expected_agent: 0,
      current_agent: 0,
    }),
    expected_index_digest: first.index_digest,
  };
  const second = await evaluateQuotaSpendCommit(req1);
  assert.equal(second.status, "written");
  const replay = await evaluateQuotaSpendCommit({
    ...req1,
    expected_index_digest: second.index_digest,
  });
  assert.equal(replay.status, "replayed");

  // Verify exact physical debit rows on disk: (0, 1) historical + (1, 1) active, no stale row.
  const indexPath = String(second.payload.index_path);
  const rows = (await readFile(indexPath, "utf8"))
    .trim()
    .split("\n")
    .map((line) => JSON.parse(line) as { quota_spend_commit?: { effect_id?: string } });
  assert.deepEqual(
    rows.map((row) => row.quota_spend_commit?.effect_id),
    ["lifetime-0-key-1", "lifetime-1-key-1"],
  );

  if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
    const model = await readFile(new URL("../../regression/Lifetime.lean", import.meta.url), "utf8");
    const trace = [
      "open Lifetime",
      "example : let s := [Command.commit 0 1, .delete, .delete, .commit 0 2, .create, .commit 0 2, .commit 1 1, .commit 1 1].foldl run {}",
      "  s.lifetime = 1 ∧ s.present = true ∧ s.rows = [(1, 1), (0, 1)] ∧ visible s = [(1, 1)] := by decide",
    ].join("\n");
    execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
      input: `${model}\n${trace}\n`,
      timeout: 30000,
      stdio: ["pipe", "inherit", "inherit"],
    });
  }
});
