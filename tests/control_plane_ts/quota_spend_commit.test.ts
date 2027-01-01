import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";
import { promisify } from "node:util";
import { execFile, execFileSync, fork, spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { createHash } from "node:crypto";
import {
  cp,
  link,
  lstat,
  readFile,
  mkdir,
  mkdtemp,
  readdir,
  rename,
  rm,
  symlink,
  unlink,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { basename, dirname, join } from "node:path";
import test from "node:test";

import {
  acquireFileMutationLock,
  releaseFileMutationLock,
} from "../../loopx/control_plane/effect_runtime_io.ts";
import {
  EffectRuntimeConflictError,
  EffectRuntimeLockTimeoutError,
  EffectRuntimeRequestError,
} from "../../loopx/control_plane/effect_runtime_errors.ts";
import { requireJsonObject } from "../../loopx/control_plane/runtime_decode.ts";
import { settlementIdentityPayload } from "../../loopx/control_plane/effect_program.ts";
import {
  parseQuotaAccountingOwner,
  withQuotaAccountingOwner,
} from "../../loopx/control_plane/quota/source_admission.ts";
import {
  evaluateQuotaSpendCommit,
  quotaSpendIndexDigest,
  QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
  QUOTA_SPEND_SOURCES,
} from "../../loopx/control_plane/quota/spend_commit.ts";
import {
  readQuotaSpendEventFromRun,
} from "../../loopx/control_plane/quota/accounting_artifact_transaction.ts";

const goalId = "quota-spend-transaction";
const instanceA = "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const instanceB = "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

interface TestSourceAdmission extends Record<string, unknown> {
  locks: [Record<string, unknown>, Record<string, unknown>];
}

function decision(
  spentSlots: number,
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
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
    ...extra,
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

function request(
  runtimeRoot: string | null,
  extra: Record<string, unknown> = {},
): Record<string, unknown> {
  const value = preview();
  return {
    schema_version: QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
    effect_id: "quota-spend-effect-1",
    runtime_root: runtimeRoot,
    goal_id: goalId,
    source: "heartbeat",
    generated_at: "2026-08-25T12:00:00+08:00",
    execute: runtimeRoot !== null,
    expected_index_digest: null,
    preview: value,
    before: value.before,
    after: value.after,
    resolved_agent_id: "codex-main-control",
    ...extra,
  };
}

async function tempRuntime(t: test.TestContext): Promise<string> {
  const runtimeRoot = await mkdtemp(join(tmpdir(), "loopx-quota-spend-commit-"));
  t.after(() => rm(runtimeRoot, { recursive: true, force: true }));
  return runtimeRoot;
}

function sourceGuardPath(registryPath: string): string {
  const digest = createHash("sha256").update(goalId, "utf8").digest("hex");
  return join(
    dirname(registryPath),
    ".loopx",
    "lifecycle",
    "goal-instance",
    "guards",
    `${digest}.guard`,
  );
}

async function withSourceAdmission<T>(
  runtimeRoot: string,
  plannedInstanceId: string,
  currentInstanceId: string,
  run: (binding: Record<string, unknown>) => Promise<T>,
  mutateAdmission?: (admission: TestSourceAdmission) => void,
  ownerPid = process.pid,
): Promise<T> {
  const indexPath = join(runtimeRoot, "goals", goalId, "runs", "index.jsonl");
  const registryPath = join(runtimeRoot, "project", ".loopx", "registry.json");
  const guardPath = sourceGuardPath(registryPath);
  const indexLock = await acquireFileMutationLock(indexPath, ownerPid);
  const guardLock = await acquireFileMutationLock(guardPath, ownerPid);
  const admission: TestSourceAdmission = {
    schema_version: "loopx_quota_source_admission_v0",
    profile_id: "source_session_v1",
    registry_path: registryPath,
    planned_goal_ref: {
      goal_id: goalId,
      goal_instance_id: plannedInstanceId,
    },
    authority: {
      kind: "present",
      goal_ref: {
        goal_id: goalId,
        goal_instance_id: currentInstanceId,
      },
    },
    locks: [
      {
        role: "run_index",
        target: indexPath,
        pid: ownerPid,
        token: indexLock.token,
      },
      {
        role: "source_guard",
        target: guardPath,
        pid: ownerPid,
        token: guardLock.token,
      },
    ],
  };
  mutateAdmission?.(admission);
  try {
    return await run({
      goal_ref: {
        goal_id: goalId,
        goal_instance_id: plannedInstanceId,
      },
      source_admission: admission,
    });
  } finally {
    await releaseFileMutationLock(guardPath, guardLock.token, null, true);
    await releaseFileMutationLock(indexPath, indexLock.token, null, true);
  }
}

function replayRequest(runtimeRoot: string, effectId: string) {
  return {
    schema_version: QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
    operation: "replay",
    runtime_root: runtimeRoot,
    goal_id: goalId,
    effect_id: effectId,
    resolved_agent_id: "codex-main-control",
  };
}

function assertConflictReplay(
  replay: Record<string, any>,
  indexPath: string,
  original: Record<string, unknown>,
) {
  assert.equal(replay.status, "conflict");
  assert.equal(replay.conflict, true);
  assert.equal(replay.replayed, false);
  assert.equal(replay.reason_code, "effect_id_conflict");
  return readFile(indexPath, "utf8").then((value) =>
    assert.equal(value, `${JSON.stringify(original)}\n`)
  );
}

async function previewForUnrelatedEffect(
  runtimeRoot: string,
  quotaSpendCommit: unknown,
  effectRef: string,
) {
  const runsDir = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runsDir, { recursive: true });
  const indexPath = join(runsDir, "index.jsonl");
  await writeFile(
    indexPath,
    `${JSON.stringify({
      classification: "quota_slot_spent",
      goal_id: goalId,
      agent_id: "codex-main-control",
      quota_spend_commit: quotaSpendCommit,
      effect_ref: effectRef,
    })}\n`,
  );
  return evaluateQuotaSpendCommit(
    replayRequest(runtimeRoot, "requested-effect"),
  );
}

test("lease and spend replay identities survive a host locale change", () => {
  const root = new URL("../../loopx/control_plane/", import.meta.url);
  const spend = new URL("quota/spend_commit.ts", root);
  const lease = new URL("work_items/task_lease_operation_identity.ts", root);
  const input = request(null, { preview: preview({ checkpoint_required: true }) });
  const script = `import {evaluateQuotaSpendCommit} from ${JSON.stringify(spend.href)};
    import {taskLeaseDigest} from ${JSON.stringify(lease.href)};
    const result = await evaluateQuotaSpendCommit(${JSON.stringify(input)});
    console.log(taskLeaseDigest({k_1: [], aa_: -271}), result.request_digest);`;
  const digest = (locale: string) => execFileSync(process.execPath,
    ["--input-type=module", "-e", script],
    { encoding: "utf8", env: { ...process.env, LC_ALL: locale, LANG: locale } });
  const baseline = digest("en_US.UTF-8");
  assert.equal(digest("da_DK.UTF-8"), baseline);
  assert.equal(digest("cs_CZ.UTF-8"), baseline);
});

test("read-time decision envelopes do not change debit identity", async (t) => {
  const root = await tempRuntime(t);
  const observed = (at: string) => preview({
    before: decision(0, { projection_envelope: { observed_at: at } }),
    after: decision(1, { projection_envelope: { served_at: at } }),
  });
  const original = await evaluateQuotaSpendCommit(request(root, {
    preview: observed("2026-08-25T12:00:00Z"),
  }));
  assert.equal(original.status, "written");
  const later = observed("2026-08-25T12:01:00Z");
  const retry = await evaluateQuotaSpendCommit(request(root, { preview: later }));
  assert.equal(retry.status, "replayed");
  assert.equal(retry.request_digest, original.request_digest);
  for (const change of [
    { source: "adapter" },
    { preview: { ...later, slots: 2, after: decision(2) }, after: decision(2) },
    { preview: { ...later, before: decision(0, { checkpoint_required: true }) } },
    { preview: { ...later, after: decision(1, { allowed_slots: 10 }) } },
  ]) {
    const refused = await evaluateQuotaSpendCommit(request(root, { preview: later, ...change }));
    assert.equal(refused.reason_code, "effect_id_conflict");
  }
  assert.equal((await readFile(String(original.payload.index_path), "utf8")).trim().split("\n").length, 1);
});

test("a pre-upgrade Czech receipt replays only the original spend", async (t) => {
  const runtime = await tempRuntime(t);
  const spend = new URL("../../loopx/control_plane/quota/spend_commit.ts", import.meta.url);
  const input = request(runtime, { preview: preview({ checkpoint_required: true }) });
  const script = `import {evaluateQuotaSpendCommit} from ${JSON.stringify(spend.href)};
    const input = ${JSON.stringify(input)};
    // Recreate the old default collation only inside the disposable writer.
    const compare = String.prototype.localeCompare;
    String.prototype.localeCompare = function (other) { return compare.call(this, other); };
    const original = await evaluateQuotaSpendCommit(input);
    String.prototype.localeCompare = compare;
    const retry = await evaluateQuotaSpendCommit(input);
    input.preview.checkpoint_required = false;
    const changed = await evaluateQuotaSpendCommit(input);
    console.log(original.status, retry.status, changed.status,
      original.request_digest !== retry.request_digest);`;
  const env = { ...process.env, LANG: "cs_CZ.UTF-8", LC_ALL: "cs_CZ.UTF-8" };
  const result = execFileSync(process.execPath, ["--input-type=module", "-e", script],
    { encoding: "utf8", env });
  assert.equal(result.trim(), "written replayed conflict true");
  const index = await readFile(join(runtime, "goals", goalId, "runs", "index.jsonl"), "utf8");
  assert.equal(index.trim().split("\n").length, 1);
});

test("preview constructs the typed public-safe spend record without writing", async () => {
  const result = await evaluateQuotaSpendCommit(request(null));
  assert.equal(result.status, "preview");
  assert.equal(result.written, false);
  assert.equal(result.record?.classification, "quota_slot_spent");
  assert.equal(result.record?.agent_id, "codex-main-control");
  const event = result.record?.quota_event as Record<string, unknown>;
  assert.equal(event.source, "heartbeat");
  assert.equal(event.slots, 1);
  assert.equal(
    (event.after as Record<string, unknown>).spent_slots,
    1,
  );
});

test("illegal spend transitions fail before any durable effect", async () => {
  const value = preview({ safe_bypass_spend: false });
  const rejected = request(null, {
    preview: value,
    before: decision(0, {
      should_run: false,
      normal_delivery_allowed: false,
      state: "waiting",
    }),
    after: decision(1, {
      should_run: false,
      normal_delivery_allowed: false,
      state: "waiting",
    }),
  });
  await assert.rejects(
    () => evaluateQuotaSpendCommit(rejected),
    /requires an eligible, safe-bypass/,
  );
  await assert.rejects(
    () => evaluateQuotaSpendCommit(request(null, { after: decision(2) })),
    /after\.spent_slots must equal before\.spent_slots \+ slots/,
  );
  await assert.rejects(
    () => evaluateQuotaSpendCommit(request(null, { source: "unknown" })),
    /quota slot spend source must be one of/,
  );
});

test("delivery completion attribution survives later repair frontiers", async () => {
  const repairFrontiers = [
    {
      effective_action: "capability_bridge_repair",
      capability_repair_allowed: true,
    },
    {
      effective_action: "control_plane_projection_repair",
      self_repair_allowed: true,
    },
  ];
  for (const repairFrontier of repairFrontiers) {
    const before = decision(0, repairFrontier);
    const after = decision(1, repairFrontier);
    const value = preview({
      delivery_completion_spend: true,
      delivery_run_classification: "state_refreshed",
      delivery_run_recommended_action: "inspect the next delivery frontier",
    });
    const result = await evaluateQuotaSpendCommit(request(null, {
      source: "visible-goal",
      preview: value,
      before,
      after,
    }));

    assert.equal(
      result.record?.health_check,
      "quota validated delivery completion; quota slot spend event public-safe",
    );
    const event = result.record?.quota_event as Record<string, unknown>;
    assert.match(
      String(event.reason_summary),
      /accounted after validated delivery state_refreshed/,
    );
    assert.equal(
      result.record?.recommended_action,
      "inspect the next delivery frontier",
    );
  }
});

test("commit owns JSON, Markdown, index, and exact-effect replay", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot);
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  assert.equal(written.written, true);
  assert.equal(written.payload.appended, true);

  const jsonPath = String(written.payload.json_path);
  const markdownPath = String(written.payload.markdown_path);
  const indexPath = String(written.payload.index_path);
  const record = JSON.parse(await readFile(jsonPath, "utf8")) as Record<string, unknown>;
  assert.equal(record.classification, "quota_slot_spent");
  assert.match(await readFile(markdownPath, "utf8"), /LoopX Quota Slot Preview/);
  const rows = (await readFile(indexPath, "utf8")).trim().split("\n");
  assert.equal(rows.length, 1);

  const replayed = await evaluateQuotaSpendCommit(params);
  assert.equal(replayed.status, "replayed");
  assert.equal(replayed.replayed, true);
  assert.equal(replayed.payload.appended, false);
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 1);
});

test("source owner rejects stale Goal A before writes and stamps Goal B", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  await assert.rejects(
    withSourceAdmission(runtimeRoot, instanceA, instanceB, async (binding) =>
      await evaluateQuotaSpendCommit({
        ...request(runtimeRoot),
        ...binding,
      })
    ),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeConflictError);
      assert.equal(error.code, "stale_goal_instance");
      return true;
    },
  );
  const runsDir = join(runtimeRoot, "goals", goalId, "runs");
  await assert.rejects(readFile(join(runsDir, "index.jsonl")), { code: "ENOENT" });
  await assert.rejects(readdir(join(runsDir, ".transactions")), { code: "ENOENT" });

  const written = await withSourceAdmission(
    runtimeRoot,
    instanceB,
    instanceB,
    async (binding) => await evaluateQuotaSpendCommit({
      ...request(runtimeRoot),
      ...binding,
    }),
  );
  const expectedGoalRef = {
    goal_id: goalId,
    goal_instance_id: instanceB,
  };
  assert.deepEqual(written.payload.goal_ref, expectedGoalRef);
  const record = requireJsonObject(
    JSON.parse(await readFile(String(written.payload.json_path), "utf8")),
    "quota spend record",
  );
  const event = requireJsonObject(record.quota_event, "quota spend event");
  const row = requireJsonObject(
    JSON.parse(await readFile(String(written.payload.index_path), "utf8")),
    "quota spend index row",
  );
  const receiptDirectory = join(runsDir, ".transactions", "quota-spend");
  const [receiptName] = await readdir(receiptDirectory);
  const receipt = requireJsonObject(
    JSON.parse(await readFile(join(receiptDirectory, receiptName), "utf8")),
    "quota spend receipt",
  );
  assert.deepEqual(record.goal_ref, expectedGoalRef);
  assert.deepEqual(event.goal_ref, expectedGoalRef);
  assert.deepEqual(row.goal_ref, expectedGoalRef);
  assert.deepEqual(receipt.goal_ref, expectedGoalRef);
});

test("source owner validates every witness target before claiming locks", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  await assert.rejects(
    withSourceAdmission(
      runtimeRoot,
      instanceA,
      instanceA,
      async (binding) => await evaluateQuotaSpendCommit({
        ...request(runtimeRoot),
        ...binding,
      }),
      (admission) => {
        admission.locks[1].target = join(runtimeRoot, "wrong-source.guard");
      },
    ),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "quota_source_admission_invalid");
      return true;
    },
  );
  await assert.rejects(
    readFile(join(runtimeRoot, "goals", goalId, "runs", "index.jsonl")),
    { code: "ENOENT" },
  );
});

test("source owner rejects an expired lock handoff", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const indexPath = join(runtimeRoot, "goals", goalId, "runs", "index.jsonl");
  const registryPath = join(runtimeRoot, "project", ".loopx", "registry.json");
  const guardPath = sourceGuardPath(registryPath);
  const indexLock = await acquireFileMutationLock(indexPath);
  const guardLock = await acquireFileMutationLock(guardPath);
  await releaseFileMutationLock(guardPath, guardLock.token, null, true);
  await releaseFileMutationLock(indexPath, indexLock.token, null, true);

  await assert.rejects(
    evaluateQuotaSpendCommit({
      ...request(runtimeRoot),
      goal_ref: {
        goal_id: goalId,
        goal_instance_id: instanceA,
      },
      source_admission: {
        schema_version: "loopx_quota_source_admission_v0",
        profile_id: "source_session_v1",
        registry_path: registryPath,
        planned_goal_ref: {
          goal_id: goalId,
          goal_instance_id: instanceA,
        },
        authority: {
          kind: "present",
          goal_ref: {
            goal_id: goalId,
            goal_instance_id: instanceA,
          },
        },
        locks: [
          {
            role: "run_index",
            target: indexPath,
            pid: process.pid,
            token: indexLock.token,
          },
          {
            role: "source_guard",
            target: guardPath,
            pid: process.pid,
            token: guardLock.token,
          },
        ],
      },
    }),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeConflictError);
      assert.equal(error.code, "quota_source_admission_expired");
      return true;
    },
  );
});

test("source owner keeps both claims through durable completion after parent loss", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const indexPath = join(runtimeRoot, "goals", goalId, "runs", "index.jsonl");
  const registryPath = join(runtimeRoot, "project", ".loopx", "registry.json");
  const guardPath = sourceGuardPath(registryPath);
  const durableResult = join(runtimeRoot, "durable-result.json");
  const deadOwnerPid = 2_147_483_647;

  await withSourceAdmission(
    runtimeRoot,
    instanceA,
    instanceA,
    async (binding) => {
      const owner = parseQuotaAccountingOwner({
        goalRefValue: binding.goal_ref,
        sourceAdmissionValue: binding.source_admission,
        runtimeRoot,
        goalId,
      });
      await withQuotaAccountingOwner(owner, async (indexLockHeld) => {
        assert.equal(indexLockHeld, true);
        await writeFile(durableResult, "{\"status\":\"committed\"}\n", "utf8");
        for (const target of [indexPath, guardPath]) {
          await assert.rejects(
            acquireFileMutationLock(target, process.pid, 0),
            EffectRuntimeLockTimeoutError,
          );
        }
      });
    },
    undefined,
    deadOwnerPid,
  );

  assert.deepEqual(
    JSON.parse(await readFile(durableResult, "utf8")),
    { status: "committed" },
  );
  const reacquiredIndex = await acquireFileMutationLock(indexPath);
  const reacquiredGuard = await acquireFileMutationLock(guardPath);
  await releaseFileMutationLock(
    guardPath,
    reacquiredGuard.token,
    null,
    true,
  );
  await releaseFileMutationLock(
    indexPath,
    reacquiredIndex.token,
    null,
    true,
  );
});

test("unscoped replay cannot consume an exact source-owned spend", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot);
  await withSourceAdmission(
    runtimeRoot,
    instanceA,
    instanceA,
    async (binding) => await evaluateQuotaSpendCommit({
      ...params,
      ...binding,
    }),
  );

  const replay = await evaluateQuotaSpendCommit(params);

  assert.equal(replay.status, "conflict");
  assert.equal(replay.reason_code, "goal_instance_conflict");
});

test("native replay requires the exact source GoalRef", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const effectId = "quota-spend-source-replay";
  await withSourceAdmission(
    runtimeRoot,
    instanceA,
    instanceA,
    async (binding) =>
      await evaluateQuotaSpendCommit({
        ...request(runtimeRoot, { effect_id: effectId }),
        ...binding,
      }),
  );

  const unscoped = await evaluateQuotaSpendCommit(
    replayRequest(runtimeRoot, effectId),
  );
  assert.equal(unscoped.status, "conflict");
  assert.equal(unscoped.reason_code, "goal_instance_conflict");

  const replayed = await withSourceAdmission(
    runtimeRoot,
    instanceA,
    instanceA,
    async (binding) =>
      await evaluateQuotaSpendCommit({
        ...replayRequest(runtimeRoot, effectId),
        ...binding,
      }),
  );
  assert.equal(replayed.status, "replayed");
  assert.equal(replayed.payload.replay_found, true);
});

test("legacy spend artifacts keep the alias-only wire shape", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const written = await evaluateQuotaSpendCommit(request(runtimeRoot));
  const record = requireJsonObject(
    JSON.parse(await readFile(String(written.payload.json_path), "utf8")),
    "quota spend record",
  );
  const event = requireJsonObject(record.quota_event, "quota spend event");
  const row = requireJsonObject(
    JSON.parse(await readFile(String(written.payload.index_path), "utf8")),
    "quota spend index row",
  );
  const receiptDirectory = join(
    runtimeRoot,
    "goals",
    goalId,
    "runs",
    ".transactions",
    "quota-spend",
  );
  const [receiptName] = await readdir(receiptDirectory);
  const receipt = requireJsonObject(
    JSON.parse(await readFile(join(receiptDirectory, receiptName), "utf8")),
    "quota spend receipt",
  );

  for (const value of [
    written.payload,
    record,
    event,
    row,
    receipt,
  ]) {
    assert.equal(Object.hasOwn(value, "goal_ref"), false);
  }
});

test("native replay validates legacy rows by goal and agent", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runsDir = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runsDir, { recursive: true });
  await writeFile(
    join(runsDir, "index.jsonl"),
    `${JSON.stringify({
      classification: "quota_slot_spent",
      goal_id: goalId,
      agent_id: "codex-main-control",
      effect_ref: "legacy-effect-1",
    })}\n`,
  );

  const replay = await evaluateQuotaSpendCommit({
    schema_version: QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
    operation: "replay",
    runtime_root: runtimeRoot,
    goal_id: goalId,
    effect_id: "legacy-effect-1",
    resolved_agent_id: "codex-main-control",
  });
  assert.equal(replay.status, "replayed");
  assert.equal(replay.payload.idempotent_replay, true);

  for (const resolvedAgentId of [null, "codex-other-control"]) {
    const rejected = await evaluateQuotaSpendCommit({
      schema_version: QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
      operation: "replay",
      runtime_root: runtimeRoot,
      goal_id: goalId,
      effect_id: "legacy-effect-1",
      resolved_agent_id: resolvedAgentId,
    });
    assert.equal(rejected.payload.ok, false);
    assert.equal(rejected.payload.replay_found, true);
    assert.match(rejected.reason, /same valid agent identity/);
  }
});

test("read-only replay returns the digest of the index that supplied its record", async (t) => {
  const root = await tempRuntime(t);
  const runsDir = join(root, "goals", goalId, "runs");
  await mkdir(runsDir, { recursive: true });
  const index = join(runsDir, "index.jsonl");
  const effect = "replayed-effect";
  const revisions = ["first", "second"].map((revision) => {
    const row = {
      classification: "quota_slot_spent",
      goal_id: goalId,
      agent_id: "codex-main-control",
      effect_ref: effect,
      revision,
    };
    const content = JSON.stringify(row) + "\r\n";
    const digest = "sha256:" + createHash("sha256").update(content).digest("hex");
    return { revision, content, digest };
  });
  await writeFile(index, revisions[0].content);
  const publish = async () => {
    for (let i = 1; i <= 32; i++) {
      await writeFile(index + ".next", revisions[i % 2].content);
      await rename(index + ".next", index);
    }
  };
  const replay = async () => {
    for (let i = 0; i < 32; i++) {
      const result = await evaluateQuotaSpendCommit({
        ...replayRequest(root, effect), read_only: true,
      });
      assert.equal(result.status, "replayed");
      const observed = revisions.find((entry) => entry.revision === result.record?.revision);
      assert.ok(observed);
      assert.equal(result.index_digest, observed.digest);
    }
  };
  // Finish both filesystem users before the fixture is removed, even on failure.
  const [writer, reader] = await Promise.allSettled([publish(), replay()]);
  if (writer.status === "rejected") throw writer.reason;
  if (reader.status === "rejected") throw reader.reason;
});

test("verified debit replay binds amount and any restated source", async (t) => {
  const observations = ["open SettlementReplay"];
  for (const [id, source] of QUOTA_SPEND_SOURCES.entries()) {
    for (const amount of [1, 2]) {
      const root = await tempRuntime(t);
      const after = decision(amount);
      const written = await evaluateQuotaSpendCommit(request(root, {
        source, after, preview: preview({slots: amount, after}),
      }));
      assert.equal(written.status, "written");
      const index = join(root, "goals", goalId, "runs", "index.jsonl");
      const before = await readFile(index, "utf8");
      const event = await readQuotaSpendEventFromRun(dirname(index), JSON.parse(before), goalId);
      assert.equal(event?.source, source);
      assert.equal(event?.slots, amount);
      for (const slots of [1, 2, 3]) {
        for (const stated of [undefined, null, ...QUOTA_SPEND_SOURCES]) {
          const result = await evaluateQuotaSpendCommit({
            ...replayRequest(root, written.effect_id), read_only: true,
            spend_request: stated === undefined ? {slots} : {slots, source: stated},
          });
          const matches = slots === amount && (stated == null || stated === source);
          assert.equal(result.status, matches ? "replayed" : "conflict");
          if (!matches) assert.equal(result.reason_code, "effect_id_conflict");
          assert.equal(result.written, false);
          const ref = stated == null ? "none" : `some ${QUOTA_SPEND_SOURCES.indexOf(stated)}`;
          observations.push(
            `example : matchesDebit ⟨${amount}, ${id}⟩ ⟨${slots}, ${ref}⟩ = ${result.replayed} := by decide`,
          );
        }
      }
      assert.equal(await readFile(index, "utf8"), before);
    }
  }
  if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
    const model = await readFile(new URL("../../regression/SettlementReplay.lean", import.meta.url), "utf8");
    execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
      input: [model, ...observations, ""].join("\n"), timeout: 60000, stdio: ["pipe", "inherit", "inherit"],
    });
  }
});

test("native replay rejects incomplete transaction metadata", async (t) => {
  for (const quotaSpendCommit of [{}, { effect_id: "" }, { effect_id: null }]) {
    const runtimeRoot = await tempRuntime(t);
    const runsDir = join(runtimeRoot, "goals", goalId, "runs");
    await mkdir(runsDir, { recursive: true });
    const indexPath = join(runsDir, "index.jsonl");
    const original = {
      classification: "quota_slot_spent",
      goal_id: goalId,
      agent_id: "codex-main-control",
      quota_spend_commit: quotaSpendCommit,
      effect_ref: "incomplete-metadata-effect",
    };
    await writeFile(indexPath, `${JSON.stringify(original)}\n`);

    const replay = await evaluateQuotaSpendCommit({
      schema_version: QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
      operation: "replay",
      runtime_root: runtimeRoot,
      goal_id: goalId,
      effect_id: "incomplete-metadata-effect",
      resolved_agent_id: "codex-main-control",
    });

    await assertConflictReplay(replay, indexPath, original);
  }
});

test("native replay ignores non-quota rows that reuse an effect identity", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runsDir = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runsDir, { recursive: true });
  await writeFile(
    join(runsDir, "index.jsonl"),
    `${JSON.stringify({
      classification: "state_refreshed",
      goal_id: goalId,
      agent_id: "codex-main-control",
      effect_ref: "cross-classification-effect",
      quota_spend_commit: { effect_id: "cross-classification-effect" },
    })}\n`,
  );

  const replay = await evaluateQuotaSpendCommit({
    schema_version: QUOTA_SPEND_COMMIT_REQUEST_SCHEMA,
    operation: "replay",
    runtime_root: runtimeRoot,
    goal_id: goalId,
    effect_id: "cross-classification-effect",
    resolved_agent_id: "codex-main-control",
  });

  assert.equal(replay.status, "preview");
  assert.equal(replay.replayed, false);
  assert.equal(replay.payload.replay_found, false);
  assert.match(replay.reason, /replay was not found/);
});

test("read-only replay misses do not create a runtime directory", async (t) => {
  const runtimeRoot = await tempRuntime(t);

  const replay = await evaluateQuotaSpendCommit({
    ...replayRequest(runtimeRoot, "missing-effect"),
    read_only: true,
  });

  assert.equal(replay.status, "preview");
  assert.deepEqual(await readdir(runtimeRoot), []);
});

test("native replay rejects either conflicting effect identity direction", async (t) => {
  for (const [label, row] of [
    ["metadata-first", {
      quota_spend_commit: { effect_id: "replay-conflict-effect" },
      effect_ref: "different-effect",
    }],
    ["ref-first", {
      quota_spend_commit: { effect_id: "different-effect" },
      effect_ref: "replay-conflict-effect",
    }],
  ] as const) {
    const runtimeRoot = await tempRuntime(t);
    const runsDir = join(runtimeRoot, "goals", goalId, "runs");
    await mkdir(runsDir, { recursive: true });
    const indexPath = join(runsDir, "index.jsonl");
    const original = {
      classification: "quota_slot_spent",
      goal_id: goalId,
      agent_id: "codex-main-control",
      ...row,
    };
    await writeFile(indexPath, `${JSON.stringify(original)}\n`);

    const replay = await evaluateQuotaSpendCommit(
      replayRequest(runtimeRoot, "replay-conflict-effect"),
    );

    assert.equal(label.length > 0, true);
    await assertConflictReplay(replay, indexPath, original);
  }
});

test("native replay ignores conflicting effect identities unrelated to its effect", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const replay = await previewForUnrelatedEffect(
    runtimeRoot,
    { effect_id: "unrelated-first" },
    "unrelated-second",
  );

  assert.equal(replay.status, "preview");
  assert.equal(replay.conflict, false);
  assert.equal(replay.payload.replay_found, false);
});

test("native replay ignores malformed metadata unrelated to its effect", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const replay = await previewForUnrelatedEffect(
    runtimeRoot,
    [],
    "unrelated-effect",
  );

  assert.equal(replay.status, "preview");
  assert.equal(replay.conflict, false);
  assert.equal(replay.payload.replay_found, false);
});

// Kill only a disposable child. Intercept the real filesystem rename so the
// parent must reclaim a dead writer's lock and read actual partial artifacts.
async function killSpend(
  params: Record<string, unknown>,
  boundary: "prepared" | "artifacts" | "indexed" | "opened" | "partial" | "replace",
) {
  const worker = new URL("./quota_spend_interruption.mjs", import.meta.url);
  const child = spawnSync(process.execPath, [fileURLToPath(worker)], {
    input: JSON.stringify({ params, boundary }), encoding: "utf8", timeout: 15000,
  });
  assert.equal(child.signal, "SIGKILL", child.stderr);
  const dir = join(String(params.runtime_root), "goals", goalId, "runs", ".transactions", "quota-spend");
  const receipts = await Promise.all((await readdir(dir)).filter(name => name.endsWith(".json")).map(async name => {
    const path = join(dir, name);
    return { path, receipt: JSON.parse(await readFile(path, "utf8")) };
  }));
  const matches = receipts.filter(item => item.receipt.effect_id === params.effect_id);
  assert.equal(matches.length, 1);
  const [{ path, receipt }] = matches;
  assert.equal(receipt.status, "prepared");
  assert.equal(receipt.effect_id, params.effect_id);
  return { path, receipt };
}

for (const boundary of ["prepared", "artifacts", "indexed"] as const) {
  test(`native spend crash at ${boundary} preserves the index CAS`, async (t) => {
    const root = await tempRuntime(t);
    const pending = request(root);
    const { path, receipt } = await killSpend(pending, boundary);
    const index = receipt.index_path;
    const digest = await quotaSpendIndexDigest(index);
    assert.equal(digest !== null, boundary === "indexed");
    const winner = await evaluateQuotaSpendCommit(request(root, {
      effect_id: "quota-spend-other",
      generated_at: "2026-08-25T12:01:00+08:00",
      expected_index_digest: digest,
    }));
    assert.equal(winner.status, "written");
    const before = await readFile(index, "utf8");
    for (let retry = 0; retry < 2; retry++) {
      const result = await evaluateQuotaSpendCommit(pending);
      if (boundary === "indexed") {
        assert.equal(result.status, "replayed");
      } else {
        assert.equal(result.status, "conflict");
        assert.equal(result.reason_code, "index_digest_conflict");
        assert.equal(result.index_digest, await quotaSpendIndexDigest(index));
        assert.equal(result.payload.appended, false);
      }
      assert.equal(await readFile(index, "utf8"), before);
      assert.equal(JSON.parse(await readFile(path, "utf8")).status,
        boundary === "indexed" ? "committed" : "prepared");
    }
  });
}

for (const prefix of ["", "{}"]) {
  for (const boundary of ["opened", "partial"] as const) {
    test(`native spend crash at ${boundary} preserves ${prefix ? "unterminated" : "absent"} prefix`, async (t) => {
      const root = await tempRuntime(t);
      const runs = join(root, "goals", goalId, "runs");
      const index = join(runs, "index.jsonl");
      await mkdir(runs, { recursive: true });
      if (prefix) await writeFile(index, prefix);
      const params = request(root, { expected_index_digest: await quotaSpendIndexDigest(index) });
      await killSpend(params, boundary);
      const initial = prefix ? prefix + "\n" : "";
      assert.equal((await readFile(index)).length, initial.length + (boundary === "partial" ? 10 : 0));
      assert.equal((await evaluateQuotaSpendCommit(params)).status, "repaired");
      assert.equal((await evaluateQuotaSpendCommit(params)).status, "replayed");
      const rows = (await readFile(index, "utf8")).trim().split("\n");
      assert.equal(rows.length, prefix ? 2 : 1);
      if (prefix) assert.equal(rows[0], prefix);
    });
  }
}

for (const boundary of ["prepared", "artifacts", "indexed", "partial"] as const) {
  test(`expired spend recovery at ${boundary} preserves only indexed time`, async (t) => {
    const params = request(await tempRuntime(t));
    const { receipt } = await killSpend(params, boundary);
    const now = "2026-08-26T04:00:00.000001Z";
    const retry = { ...params, generated_at: now };
    if (boundary === "partial") {
      const torn = await readFile(receipt.index_path);
      const stale = await evaluateQuotaSpendCommit({
        ...retry, expected_index_digest: "sha256:" + "1".repeat(64),
      });
      assert.equal(stale.reason_code, "index_digest_conflict");
      assert.deepEqual(await readFile(receipt.index_path), torn);
    }
    const result = await evaluateQuotaSpendCommit(retry);
    assert.equal(result.status, boundary === "indexed" ? "replayed" : "repaired");
    const row = JSON.parse(await readFile(receipt.index_path, "utf8"));
    assert.equal(row.generated_at, boundary === "indexed" ? params.generated_at : now);
    assert.equal(JSON.parse(await readFile(row.json_path, "utf8")).generated_at, row.generated_at);
    assert.equal((await evaluateQuotaSpendCommit(retry)).status, "replayed");
    assert.deepEqual(JSON.parse(await readFile(receipt.index_path, "utf8")), row);
  });
}

// Project only the synthetic second shared by the interrupted spend and peer.
const stampChecks: string[] = [];
function observeStamp(before: string, published: string) {
  const offsets = (text: string) => text.trim().split("\n").filter(Boolean).flatMap(line => {
    const row = JSON.parse(line);
    if (row.classification !== "quota_slot_spent") return [];
    const match = /^2026-08-27T04:00:00(?:\.(\d{6}))?Z$/.exec(row.generated_at);
    assert(match);
    return [Number(match[1] ?? 0)];
  });
  const occupied = offsets(before);
  const selected = offsets(published);
  assert.equal(selected.length, 1);
  // With N occupied times, one of the first N+1 candidates must be free.
  stampChecks.push(`#guard choose [${occupied.join(",")}] (List.range ${occupied.length + 1}) == some ${selected[0]}`);
}

test.after(async () => {
  if (process.env.LOOPX_TEST_NATIVE_LEAN !== "1" || !stampChecks.length) return;
  const model = await readFile(new URL("../../regression/CrashRecovery.lean", import.meta.url), "utf8");
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
    input: model + "\nopen CrashRecovery.SpendTime\n" + stampChecks.join("\n"), timeout: 90000,
  });
});

// Interrupt a second process after it restores the expired preparation's
// prefix. No new preparation or debit may survive this second interruption.
async function interruptRestoration(params: Record<string, unknown>, index: string, prefix: string) {
  const worker = new URL("./quota_spend_interruption.mjs", import.meta.url);
  const child = fork(worker, [], { silent: true, execArgv: [], timeout: 15000 });
  const exit = once(child, "exit");
  const ready = once(child, "message");
  child.stdin!.end(JSON.stringify({ params, boundary: "restored" }));
  try {
    const [message] = await Promise.race([ready, exit]);
    assert.equal(message, "restored");
    assert.equal(await readFile(index, "utf8"), prefix);
    await assert.rejects(acquireFileMutationLock(index, process.pid, 0), EffectRuntimeLockTimeoutError);
  } finally {
    child.kill("SIGKILL");
    await exit;
  }
  assert.equal(child.signalCode, "SIGKILL");
}

for (const prefix of ["", '{"label":"原"}']) {
  for (const compete of [false, true]) {
    test(`expired torn debit interrupted after restoring ${prefix ? "UTF-8" : "empty"} prefix, compete=${compete}`, async (t) => {
      const root = await tempRuntime(t);
      const runs = join(root, "goals", goalId, "runs");
      const index = join(runs, "index.jsonl");
      await mkdir(runs, { recursive: true });
      if (prefix) await writeFile(index, prefix);
      const original = await quotaSpendIndexDigest(index);
      const params = request(root, { expected_index_digest: original });
      const { path } = await killSpend(params, "partial");
      const prepared = await readFile(path, "utf8");
      const torn = await quotaSpendIndexDigest(index);
      const now = "2026-08-27T04:00:00Z";
      const retry = { ...params, generated_at: now, expected_index_digest: torn };
      await interruptRestoration(retry, index, prefix);
      assert.equal(await readFile(path, "utf8"), prepared);
      const restored = await quotaSpendIndexDigest(index);
      if (compete) {
        const winner = await evaluateQuotaSpendCommit(request(root, {
          effect_id: "quota-spend-other", generated_at: now, expected_index_digest: restored,
        }));
        assert.equal(winner.status, "written");
      }
      const before = await readFile(index, "utf8");
      const current = await quotaSpendIndexDigest(index);
      for (const observation of compete ? [torn, original, restored] : [torn]) {
        const stale = await evaluateQuotaSpendCommit({ ...retry, expected_index_digest: observation });
        assert.equal(stale.reason_code, "index_digest_conflict");
        assert.equal(stale.index_digest, current);
        assert.equal(await readFile(index, "utf8"), before);
        assert.equal(await readFile(path, "utf8"), prepared);
      }
      const result = await evaluateQuotaSpendCommit({ ...retry, expected_index_digest: current });
      assert.equal(result.status, "repaired");
      const after = await readFile(index, "utf8");
      assert(after.startsWith(before));
      observeStamp(before, after.slice(before.length));
      const row = JSON.parse(after.slice(before.length));
      assert.equal(row.quota_spend_commit.effect_id, params.effect_id);
      assert.equal(row.generated_at, compete ? "2026-08-27T04:00:00.000001Z" : now);
      assert.equal((await evaluateQuotaSpendCommit(retry)).status, "replayed");
      assert.equal(await readFile(index, "utf8"), after);
    });
  }
}

test("expired torn preparation respects timestamps already in its restored prefix", async (t) => {
  const root = await tempRuntime(t);
  const now = "2026-08-27T04:00:00Z";
  // A delayed preparation carries an older observation than the existing row.
  const peer = await evaluateQuotaSpendCommit(request(root, {
    effect_id: "quota-spend-other", generated_at: now,
  }));
  assert.equal(peer.status, "written");
  const index = join(root, "goals", goalId, "runs", "index.jsonl");
  const before = await readFile(index, "utf8");
  const params = request(root, { expected_index_digest: await quotaSpendIndexDigest(index) });
  await killSpend(params, "partial");
  const retry = { ...params, generated_at: now, expected_index_digest: await quotaSpendIndexDigest(index) };
  const result = await evaluateQuotaSpendCommit(retry);
  assert.equal(result.status, "repaired");
  const after = await readFile(index, "utf8");
  assert(after.startsWith(before));
  observeStamp(before, after.slice(before.length));
  const row = JSON.parse(after.slice(before.length));
  assert.equal(row.generated_at, "2026-08-27T04:00:00.000001Z");
  assert.equal(JSON.parse(await readFile(row.json_path, "utf8")).generated_at, row.generated_at);
  assert.equal((await evaluateQuotaSpendCommit(retry)).status, "replayed");
  assert.equal(await readFile(index, "utf8"), after);
});

test("a fresh digest of the verified torn row permits expired debit recovery", async (t) => {
  const params = request(await tempRuntime(t));
  const { receipt } = await killSpend(params, "partial");
  const retry = {
    ...params,
    generated_at: "2026-08-27T04:00:00Z",
    expected_index_digest: await quotaSpendIndexDigest(receipt.index_path),
  };
  const result = await evaluateQuotaSpendCommit(retry);
  assert.equal(result.status, "repaired");
  const row = JSON.parse(await readFile(receipt.index_path, "utf8"));
  assert.equal(row.generated_at, retry.generated_at);
  assert.equal((await evaluateQuotaSpendCommit(retry)).status, "replayed");
  assert.deepEqual(JSON.parse(await readFile(receipt.index_path, "utf8")), row);
});

test("prepared debit at the inclusive cutoff keeps its original time", async (t) => {
  const params = request(await tempRuntime(t));
  const { receipt } = await killSpend(params, "artifacts");
  const result = await evaluateQuotaSpendCommit({ ...params, generated_at: "2026-08-26T04:00:00Z" });
  assert.equal(result.status, "repaired");
  assert.equal(JSON.parse(await readFile(receipt.index_path, "utf8")).generated_at, params.generated_at);
});

test("native spend crash before append can still repair an unchanged index", async (t) => {
  const params = request(await tempRuntime(t));
  const { receipt } = await killSpend(params, "artifacts");
  assert.equal((await evaluateQuotaSpendCommit(params)).status, "repaired");
  assert.equal((await evaluateQuotaSpendCommit(params)).status, "replayed");
  assert.equal((await readFile(receipt.index_path, "utf8")).trim().split("\n").length, 1);
});

for (const prefix of ["", '{"label":"原"}']) {
  test(`opened ${prefix ? "separator" : "empty file"} permits only its original or current preview`, async (t) => {
    const root = await tempRuntime(t);
    const runs = join(root, "goals", goalId, "runs");
    const index = join(runs, "index.jsonl");
    await mkdir(runs, { recursive: true });
    if (prefix) await writeFile(index, prefix);
    const original = await quotaSpendIndexDigest(index);
    const params = request(root, { expected_index_digest: original });
    const { path } = await killSpend(params, "opened");
    const opened = await quotaSpendIndexDigest(index);
    assert.notEqual(opened, original);
    assert.equal(await readFile(index, "utf8"), prefix ? prefix + "\n" : "");
    const prepared = await readFile(path, "utf8");

    async function reject(observation: string | null) {
      const before = await readFile(index, "utf8");
      const retry = await evaluateQuotaSpendCommit({ ...params, expected_index_digest: observation });
      assert.equal(retry.status, "conflict");
      assert.equal(retry.reason_code, "index_digest_conflict");
      assert.equal(retry.index_digest, await quotaSpendIndexDigest(index));
      assert.equal(await readFile(index, "utf8"), before);
      assert.equal(await readFile(path, "utf8"), prepared);
    }

    await reject("sha256:" + "a".repeat(64));
    if (prefix) {
      // A fresh preview cannot authorize replacing even one retained character.
      const replaced = prefix.replace("原", "新") + "\n";
      await writeFile(index, replaced);
      const fresh = await quotaSpendIndexDigest(index);
      await assert.rejects(
        () => evaluateQuotaSpendCommit({ ...params, expected_index_digest: fresh }),
        /quota spend run index no longer retains its transaction prefix/,
      );
      assert.equal(await readFile(index, "utf8"), replaced);
      assert.equal(await readFile(path, "utf8"), prepared);
      await writeFile(index, prefix + "\n");
    }
    const winner = await evaluateQuotaSpendCommit(request(root, {
      effect_id: "quota-spend-other",
      generated_at: "2026-08-25T12:01:00+08:00",
      expected_index_digest: opened,
    }));
    assert.equal(winner.status, "written");
    await reject(original);
    await reject(opened);
    const before = await readFile(index, "utf8");
    const refreshed = { ...params, expected_index_digest: await quotaSpendIndexDigest(index) };
    assert.equal((await evaluateQuotaSpendCommit(refreshed)).status, "repaired");
    const repaired = await readFile(index, "utf8");
    assert(repaired.startsWith(before));
    assert.equal(JSON.parse(repaired.slice(before.length)).quota_spend_commit.effect_id, params.effect_id);
    assert.equal((await evaluateQuotaSpendCommit(params)).status, "replayed");
    assert.equal(await readFile(index, "utf8"), repaired);
  });
}

test("prepared transaction repairs partial artifacts exactly once", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot);
  const written = await evaluateQuotaSpendCommit(params);
  const markdownPath = String(written.payload.markdown_path);
  const indexPath = String(written.payload.index_path);
  await unlink(markdownPath);
  await unlink(indexPath);

  const repaired = await evaluateQuotaSpendCommit(params);
  assert.equal(repaired.status, "repaired");
  assert.equal(repaired.repaired, true);
  assert.equal(repaired.payload.transaction_repaired, true);
  assert.match(await readFile(markdownPath, "utf8"), /quota_slot_spent/);
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 1);

  const replayed = await evaluateQuotaSpendCommit(params);
  assert.equal(replayed.status, "replayed");
});

test("prepared source transaction repairs only for its current GoalRef", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot);
  const written = await withSourceAdmission(
    runtimeRoot,
    instanceA,
    instanceA,
    async (binding) =>
      await evaluateQuotaSpendCommit({
        ...params,
        ...binding,
      }),
  );
  const indexPath = String(written.payload.index_path);
  const markdownPath = String(written.payload.markdown_path);
  const transactionDir = join(
    dirname(indexPath),
    ".transactions",
    "quota-spend",
  );
  const [receiptName] = await readdir(transactionDir);
  assert.ok(receiptName);
  const receiptPath = join(transactionDir, receiptName);
  const receipt = requireJsonObject(
    JSON.parse(await readFile(receiptPath, "utf8")),
    "prepared quota spend receipt",
  );
  receipt.status = "prepared";
  await Promise.all([
    writeFile(receiptPath, `${JSON.stringify(receipt, null, 2)}\n`, "utf8"),
    unlink(markdownPath),
  ]);

  const repaired = await withSourceAdmission(
    runtimeRoot,
    instanceA,
    instanceA,
    async (binding) =>
      await evaluateQuotaSpendCommit({
        ...params,
        ...binding,
      }),
  );
  assert.equal(repaired.status, "repaired");
  assert.match(await readFile(markdownPath, "utf8"), /quota_slot_spent/);

  receipt.status = "prepared";
  await Promise.all([
    writeFile(receiptPath, `${JSON.stringify(receipt, null, 2)}\n`, "utf8"),
    unlink(markdownPath),
  ]);
  await assert.rejects(
    withSourceAdmission(
      runtimeRoot,
      instanceA,
      instanceB,
      async (binding) =>
        await evaluateQuotaSpendCommit({
          ...params,
          ...binding,
        }),
    ),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeConflictError);
      assert.equal(error.code, "stale_goal_instance");
      return true;
    },
  );
  await assert.rejects(readFile(markdownPath), { code: "ENOENT" });

  const foreign = await withSourceAdmission(
    runtimeRoot,
    instanceB,
    instanceB,
    async (binding) =>
      await evaluateQuotaSpendCommit({
        ...params,
        ...binding,
      }),
  );
  assert.equal(foreign.status, "conflict");
  assert.equal(foreign.reason_code, "goal_instance_conflict");
  await assert.rejects(readFile(markdownPath), { code: "ENOENT" });
  const foreignReceipt = requireJsonObject(
    JSON.parse(await readFile(receiptPath, "utf8")),
    "foreign quota spend receipt",
  );
  assert.equal(foreignReceipt.status, "prepared");
});

test("prepared transactions keep artifact paths reserved across later spends", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const firstParams = request(runtimeRoot);
  const first = await evaluateQuotaSpendCommit(firstParams);
  const firstJsonPath = String(first.payload.json_path);
  const firstMarkdownPath = String(first.payload.markdown_path);
  const indexPath = String(first.payload.index_path);
  const transactionDir = join(dirname(indexPath), ".transactions", "quota-spend");
  const receiptPaths = (await readdir(transactionDir)).map((name) =>
    join(transactionDir, name)
  );
  const firstReceiptPath = receiptPaths[0];
  assert.ok(firstReceiptPath);
  const firstReceipt = JSON.parse(
    await readFile(firstReceiptPath, "utf8"),
  ) as Record<string, unknown>;
  firstReceipt.status = "prepared";
  await writeFile(firstReceiptPath, `${JSON.stringify(firstReceipt, null, 2)}\n`, "utf8");
  await Promise.all([
    unlink(firstJsonPath),
    unlink(firstMarkdownPath),
    unlink(indexPath),
  ]);

  const second = await evaluateQuotaSpendCommit(request(runtimeRoot, {
    effect_id: "quota-spend-effect-2",
  }));
  assert.equal(second.status, "written");
  assert.notEqual(second.payload.json_path, firstJsonPath);
  assert.notEqual(second.payload.markdown_path, firstMarkdownPath);

  const repaired = await evaluateQuotaSpendCommit({
    ...firstParams,
    expected_index_digest: await quotaSpendIndexDigest(indexPath),
  });
  assert.equal(repaired.status, "repaired");
  assert.equal(repaired.payload.transaction_repaired, true);
});

for (const first of ["file", "directory", "receipt"]) {
  test(`spend retry must sync a visible index after ${first} sync fails`, { skip: process.platform === "win32" }, async t => {
    const params = request(await tempRuntime(t));
    const worker = join(import.meta.dirname, "quota_sync_fault.mjs");
    execFileSync(process.execPath, [worker, "spend"], {
      input: JSON.stringify({ params, first }), timeout: 15000,
    });
  });
}

test("prepared transaction repairs its own truncated final index row", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const firstParams = request(runtimeRoot);
  const first = await evaluateQuotaSpendCommit(firstParams);
  const indexPath = String(first.payload.index_path);
  const firstRow = (await readFile(indexPath, "utf8")).trim();
  const params = request(runtimeRoot, {
    effect_id: "quota-spend-effect-2",
    generated_at: "2026-08-25T12:02:00+08:00",
    expected_index_digest: await quotaSpendIndexDigest(indexPath),
  });
  await evaluateQuotaSpendCommit(params);
  const transactionDir = join(dirname(indexPath), ".transactions", "quota-spend");
  const receiptPaths = (await readdir(transactionDir)).map((name) =>
    join(transactionDir, name)
  );
  const receipts = await Promise.all(receiptPaths.map(async (path) => ({
    path,
    value: JSON.parse(
      await readFile(path, "utf8"),
    ) as Record<string, unknown>,
  })));
  const selected = receipts.find(({ value }) => value.effect_id === params.effect_id);
  assert.ok(selected);
  const receipt = selected.value;
  receipt.status = "prepared";
  await writeFile(selected.path, `${JSON.stringify(receipt, null, 2)}\n`, "utf8");

  const expectedLine = JSON.stringify(receipt.index_record);
  await writeFile(
    indexPath,
    `${firstRow}\n${
      expectedLine.slice(0, Math.floor(expectedLine.length / 2))
    }`,
    "utf8",
  );

  const repaired = await evaluateQuotaSpendCommit(params);
  assert.equal(repaired.status, "repaired");
  assert.equal(repaired.payload.transaction_repaired, true);
  const rows = (await readFile(indexPath, "utf8")).trim().split("\n");
  assert.equal(rows.length, 2);
  assert.equal(rows[0], firstRow);
  assert.equal(
    (JSON.parse(rows[1]).quota_spend_commit as Record<string, unknown>).effect_id,
    params.effect_id,
  );

  const replayed = await evaluateQuotaSpendCommit(params);
  assert.equal(replayed.status, "replayed");

  await writeFile(indexPath, `${firstRow}\n{\"different\":`, "utf8");
  await assert.rejects(
    () => evaluateQuotaSpendCommit(params),
    /quota run index line 2 is malformed/,
  );
});

test("shared receipt replay rejects a replaced spend index prefix", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const first = await evaluateQuotaSpendCommit(request(runtimeRoot));
  const indexPath = String(first.payload.index_path);
  const params = request(runtimeRoot, {
    effect_id: "quota-spend-effect-prefix-fence",
    generated_at: "2026-08-25T12:02:00+08:00",
    expected_index_digest: await quotaSpendIndexDigest(indexPath),
  });
  await evaluateQuotaSpendCommit(params);
  const replacement = `${JSON.stringify({
    generated_at: "2026-08-25T12:03:00+08:00",
    goal_id: "quota-spend-commit",
    classification: "unrelated",
  })}\n`;
  await writeFile(indexPath, replacement, "utf8");

  await assert.rejects(
    () => evaluateQuotaSpendCommit(params),
    /quota spend run index no longer retains its transaction prefix/,
  );
  assert.equal(await readFile(indexPath, "utf8"), replacement);
});

test("shared receipt replay tolerates a legal prefix rewrite that preserves its row", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const first = await evaluateQuotaSpendCommit(request(runtimeRoot));
  const indexPath = String(first.payload.index_path);
  const params = request(runtimeRoot, {
    effect_id: "quota-spend-effect-preserved-after-repair",
    generated_at: "2026-08-25T12:02:00+08:00",
    expected_index_digest: await quotaSpendIndexDigest(indexPath),
  });
  await evaluateQuotaSpendCommit(params);
  const rows = (await readFile(indexPath, "utf8")).trim().split("\n");
  assert.equal(rows.length, 2);

  await writeFile(indexPath, `${rows[1]}\n`, "utf8");

  const replayed = await evaluateQuotaSpendCommit(params);
  assert.equal(replayed.status, "replayed");
  assert.equal(await readFile(indexPath, "utf8"), `${rows[1]}\n`);
});

test("shared receipt replay rejects a mutated matching spend index row", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot);
  const written = await evaluateQuotaSpendCommit(params);
  const indexPath = String(written.payload.index_path);
  const row = JSON.parse(await readFile(indexPath, "utf8")) as Record<string, unknown>;
  const mutated = `${JSON.stringify({
    ...row,
    goal_id: "other-goal",
    json_path: "bogus.json",
  })}\n`;
  await writeFile(indexPath, mutated, "utf8");

  await assert.rejects(
    () => evaluateQuotaSpendCommit(params),
    /quota spend index record conflicts with its transaction receipt/,
  );
  assert.equal(await readFile(indexPath, "utf8"), mutated);
});

test("effect identity and index CAS reject drift and racing writers", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot);
  const first = await evaluateQuotaSpendCommit(params);
  const changed = await evaluateQuotaSpendCommit({
    ...params,
    source: "controller",
  });
  assert.equal(changed.status, "conflict");
  assert.equal(changed.reason_code, "effect_id_conflict");

  const stale = await evaluateQuotaSpendCommit(request(runtimeRoot, {
    effect_id: "quota-spend-effect-stale",
  }));
  assert.equal(stale.status, "conflict");
  assert.equal(stale.reason_code, "index_digest_conflict");

  const indexPath = String(first.payload.index_path);
  const currentDigest = await quotaSpendIndexDigest(indexPath);
  const fresh = await evaluateQuotaSpendCommit(request(runtimeRoot, {
    effect_id: "quota-spend-effect-2",
    generated_at: "2026-08-25T12:02:00+08:00",
    expected_index_digest: currentDigest,
  }));
  assert.equal(fresh.status, "written");
});

test("concurrent settlement retries share one debit across quota observation changes", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const identity = settlementIdentityPayload({
    goal_id: goalId, agent_id: "codex-main-control", todo_id: "todo_original",
    turn_instance_id: "turn-original",
  });
  const stable = {
    settlement_identity: identity,
    turn_instance_id: identity.turn_instance_id,
    todo_id: identity.todo_id,
    delivery_completion_spend: true,
    delivery_run_generated_at: "2026-08-25T11:59:00+08:00",
    delivery_run_classification: "validated_progress",
    delivery_run_agent_id: identity.agent_id,
    delivery_workspace: {workspace_identity: "git:github.com/example/fixture"},
    delivery_workspace_validated: true,
  };
  const spendRequest = (spentSlots: number, slots = 1) => request(runtimeRoot, {
    effect_id: null,
    preview: preview({...stable, slots, would_throttle: spentSlots > 0}),
    before: decision(spentSlots),
    after: decision(spentSlots + slots),
  });
  const outcomes = await Promise.all([
    evaluateQuotaSpendCommit(spendRequest(0)),
    evaluateQuotaSpendCommit(spendRequest(1)),
  ]);
  assert.deepEqual(outcomes.map((result) => result.status).sort(), ["replayed", "written"]);
  const committed = outcomes.find((result) => result.written)!;
  const ref = `${identity.effect_id}#quota_spend`;
  assert.equal(committed.record?.effect_ref, ref);
  assert.equal(requireJsonObject(committed.record?.quota_event, "event").effect_ref, ref);
  const mismatched = await evaluateQuotaSpendCommit(request(null, {
    effect_id: ref, preview: preview({...stable, todo_id: "todo_other"}),
  }));
  assert.equal(mismatched.record?.effect_ref, undefined);
  const indexPath = String(committed.payload.index_path);
  const originalRows = await readFile(indexPath, "utf8");
  assert.equal(originalRows.trim().split("\n").length, 1);
  assert.deepEqual(outcomes[0]?.record, outcomes[1]?.record);

  const changedSpend = await evaluateQuotaSpendCommit(spendRequest(1, 2));
  assert.equal(changedSpend.reason_code, "effect_id_conflict");
  const changedSource = await evaluateQuotaSpendCommit({...spendRequest(1), source: "visible-goal"});
  assert.equal(changedSource.reason_code, "effect_id_conflict");
  const replacedWriteback = await evaluateQuotaSpendCommit({
    ...spendRequest(1),
    preview: preview({...stable, delivery_run_generated_at: "2026-08-25T11:58:00+08:00"}),
  });
  assert.equal(replacedWriteback.reason_code, "effect_id_conflict");
  assert.equal(await readFile(indexPath, "utf8"), originalRows);
});

// Both contenders must observe the dead writer's lock before either can
// reclaim it. Only the rendezvous is instrumented, never lock ownership.
async function competeForRecovery(params: Record<string, unknown>, id: number) {
  const worker = `
    import fs from "node:fs/promises";
    import { syncBuiltinESMExports } from "node:module";
    import { join } from "node:path";
    import { setTimeout as delay } from "node:timers/promises";
    const params = JSON.parse(process.argv[2]);
    const id = Number(process.argv[3]);
    const marker = n => join(params.runtime_root, "waiting-" + n);
    const open = fs.open;
    let waited = false;
    fs.open = async (path, ...args) => {
      try { return await open(path, ...args); }
      catch (error) {
        if (!waited && error.code === "EEXIST" && String(path).endsWith("index.jsonl.ts-effect.lock")) {
          waited = true;
          await fs.writeFile(marker(id), "");
          for (;;) {
            try { await fs.access(marker(1 - id)); break; }
            catch (e) { if (e.code !== "ENOENT") throw e; }
            await delay(5);
          }
        }
        throw error;
      }
    };
    syncBuiltinESMExports();
    const { evaluateQuotaSpendCommit } = await import(process.argv[1]);
    const result = await evaluateQuotaSpendCommit(params);
    console.log(JSON.stringify({ waited, status: result.status, digest: result.index_digest }));
  `;
  const module = new URL("../../loopx/control_plane/quota/spend_commit.ts", import.meta.url);
  const { stdout } = await promisify(execFile)(process.execPath, [
    "--input-type=module", "-e", worker, module.href, JSON.stringify(params), String(id),
  ], { timeout: 15000 });
  return JSON.parse(stdout);
}

test("two processes recover one debit after a writer crash", async t => {
  const checks = ["open CrashRecovery.PreparedAppend"];
  for (const cut of ["prepared", "partial", "indexed"] as const) {
    const params = request(await tempRuntime(t));
    const { path, receipt } = await killSpend(params, cut);
    const outcomes = await Promise.allSettled([0, 1].map(id => competeForRecovery(params, id)));
    const results = outcomes.map(result => {
      if (result.status === "rejected") throw result.reason;
      return result.value;
    });
    const digest = await quotaSpendIndexDigest(receipt.index_path);
    assert.ok(digest && results.every(result => result.waited && result.digest === digest), cut);
    assert.deepEqual(results.map(result => result.status).sort(),
      [cut === "indexed" ? "replayed" : "repaired", "replayed"], cut);
    const rows = (await readFile(receipt.index_path, "utf8")).trim().split("\n").map(line => JSON.parse(line));
    assert.deepEqual(rows, [receipt.index_record], cut);
    const event = await readQuotaSpendEventFromRun(dirname(receipt.index_path), rows[0], goalId);
    assert.equal(event?.slots, 1, cut);
    const final = JSON.parse(await readFile(path, "utf8"));
    assert.deepEqual(final, { ...receipt, status: "committed" }, cut);
    const ops = cut === "indexed" ? "[Op.publish, .crash]" : "[Op.crash]";
    checks.push(
      `-- ${cut}`,
      `example : complete 0 (complete 0 (${ops}.foldl (step 0) ⟨0, none, false⟩))`,
      `    = ⟨${rows.length}, some 0, ${final.status === "committed"}⟩ := by rfl`,
    );
  }
  if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
    const model = await readFile(new URL("../../regression/CrashRecovery.lean", import.meta.url), "utf8");
    execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
      input: model + "\n" + checks.join("\n") + "\n", timeout: 90000,
    });
  }
});

test("an unlocated Turn debit blocks repair and cannot certify replay", t =>
  checkUnlocatedDebit(t, {todo_id: "todo_original"}));

test("an unlocated work lane debit blocks repair and cannot certify replay", t =>
  checkUnlocatedDebit(t, {work_lane_obligation_id: "work_lane-0123456789abcdef"}));

async function checkUnlocatedDebit(t: test.TestContext, scope: {todo_id: string} | {work_lane_obligation_id: string}) {
  const root = await tempRuntime(t);
  const binding = {
    goal_id: goalId, agent_id: "codex-main-control", turn_instance_id: "turn-original", ...scope,
  };
  const identity = settlementIdentityPayload(binding);
  const effect = `${identity.effect_id}#quota_spend`;
  const params = request(root, {
    effect_id: effect, preview: preview({...binding, settlement_identity: identity}),
  });
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  const path = String(written.payload.index_path);
  const one = await readFile(path, "utf8");
  const row = requireJsonObject(JSON.parse(one), "indexed spend");
  delete row.effect_ref;
  delete row.quota_spend_commit;
  const line = (fields: Record<string, unknown>) => JSON.stringify(fields) + "\n";
  const replay = () => evaluateQuotaSpendCommit(replayRequest(root, effect));
  const stripped = line({...row, effect_ref: effect});
  await writeFile(path, stripped);
  assert.equal((await replay()).reason_code, "effect_id_conflict");
  assert.equal(await readFile(path, "utf8"), stripped);
  for (const legacy of [
    line({...row, turn_instance_id: undefined}),
    line({...row, goal_ref: null}),
    line({...row, goal_ref: "invalid"}),
    line({...row, effect_ref: 123, quota_spend_commit: {}}),
    line({...row, settlement_identity: undefined}),
  ]) {
    for (const content of [legacy, legacy + one, one + legacy]) {
      await writeFile(path, content);
      await assert.rejects(evaluateQuotaSpendCommit(params), {code: "effect_id_conflict"});
      assert.equal((await replay()).reason_code, "effect_id_conflict");
      assert.equal((await evaluateQuotaSpendCommit({...params, operation: "verify_committed"})).reason_code,
        "effect_id_conflict");
      assert.equal(await readFile(path, "utf8"), content);
    }
  }
  const other = line({...row, turn_instance_id: "another", settlement_identity: undefined});
  const foreign = line({...row, goal_ref: {goal_id: goalId, goal_instance_id: instanceB}});
  const malformed = line({...row, work_lane_obligation_id: "invalid", settlement_identity: undefined});
  const unrelated = other + foreign + malformed + one;
  await writeFile(path, unrelated);
  assert.equal((await replay()).status, "replayed");
  assert.equal((await evaluateQuotaSpendCommit(params)).status, "replayed");
  assert.equal(await readFile(path, "utf8"), unrelated);
}

test("a replan claim prevents fresh debit creation after the digest check", async t => {
  const root = await tempRuntime(t);
  const row = {
    classification: "quota_slot_spent", goal_id: goalId, agent_id: "codex-main-control",
    replan_obligation_id: "replan-0123456789abcdef", turn_instance_id: "turn-replan",
  };
  const ref = `${settlementIdentityPayload(row).effect_id}#quota_spend`;
  const index = join(spendRunsDir(root), "index.jsonl");
  await mkdir(spendRunsDir(root), { recursive: true });
  const content = JSON.stringify(row) + "\n";
  await writeFile(index, content);
  const params = request(root, {effect_id: ref});
  const stale = await evaluateQuotaSpendCommit(params);
  assert.equal(stale.reason_code, "index_digest_conflict");
  const fresh = await evaluateQuotaSpendCommit({...params, expected_index_digest: stale.index_digest});
  assert.equal(fresh.reason_code, "effect_id_conflict");
  assert.equal(await readFile(index, "utf8"), content);

  // A historical explicit lookup without a transaction still uses its last match.
  await writeFile(index, content + JSON.stringify({...row, effect_ref: ref}) + "\n");
  assert.equal((await evaluateQuotaSpendCommit(replayRequest(root, ref))).status, "replayed");
});

test("concurrent exact-effect retries serialize to one spend", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot);
  const results = await Promise.all([
    evaluateQuotaSpendCommit(params),
    evaluateQuotaSpendCommit(params),
  ]);
  assert.deepEqual(
    results.map((item) => item.status).sort(),
    ["replayed", "written"],
  );
  const indexPath = String(results[0].payload.index_path);
  assert.equal((await readFile(indexPath, "utf8")).trim().split("\n").length, 1);
});

test("readQuotaSpendEventFromRun resolves checkpoint-relocated run json_path and rejects arbitrary outside paths", async (t) => {
  const originalRoot = await tempRuntime(t);
  const relocatedRoot = await tempRuntime(t);
  const originalRunsDir = join(originalRoot, "goals", goalId, "runs");
  const relocatedRunsDir = join(relocatedRoot, "goals", goalId, "runs");
  await mkdir(originalRunsDir, { recursive: true });
  await mkdir(relocatedRunsDir, { recursive: true });

  const fileName = "2026-08-25T12-00-00Z-quota-spend.json";
  const originalJson = join(originalRunsDir, fileName);
  const relocatedJson = join(relocatedRunsDir, fileName);
  await writeFile(
    originalJson,
    JSON.stringify({
      classification: "quota_slot_spent",
      goal_id: goalId,
      effect_ref: "stale-original",
      quota_event: { schema_version: "quota_event_v0", effect_id: "stale-original" },
    }),
    "utf8",
  );
  await writeFile(
    relocatedJson,
    JSON.stringify({
      classification: "quota_slot_spent",
      goal_id: goalId,
      effect_ref: "quota-spend-effect-1",
      quota_event: { schema_version: "quota_event_v0", effect_id: "quota-spend-effect-1" },
    }),
    "utf8",
  );

  const event = await readQuotaSpendEventFromRun(
    relocatedRunsDir,
    { effect_ref: "quota-spend-effect-1", json_path: originalJson },
    goalId,
  );
  assert.equal(event?.effect_id, "quota-spend-effect-1");

  const otherGoalRuns = join(originalRoot, "goals", "other-goal", "runs");
  await mkdir(otherGoalRuns, { recursive: true });
  const otherGoalJson = join(otherGoalRuns, fileName);
  const outsideJson = join(originalRoot, "outside.json");
  await writeFile(
    otherGoalJson,
    JSON.stringify({ classification: "quota_slot_spent", goal_id: goalId, effect_ref: "quota-spend-effect-1" }),
    "utf8",
  );
  await writeFile(
    outsideJson,
    JSON.stringify({ classification: "quota_slot_spent", goal_id: goalId, effect_ref: "quota-spend-effect-1" }),
    "utf8",
  );

  for (const unsafePath of [otherGoalJson, outsideJson]) {
    await assert.rejects(
      () => readQuotaSpendEventFromRun(relocatedRunsDir, { effect_ref: "quota-spend-effect-1", json_path: unsafePath }, goalId),
      /quota spend json_path must stay inside the goal runs directory/,
    );
  }
});

function spendRunsDir(runtimeRoot: string): string {
  return join(runtimeRoot, "goals", goalId, "runs");
}

function spendReceiptPath(runsDir: string, effectId: string): string {
  const digest = createHash("sha256").update(effectId, "utf8").digest("hex").slice(0, 24);
  return join(runsDir, ".transactions", "quota-spend", `${digest}.json`);
}

function retargetReceiptPath(
  receipt: Record<string, unknown>,
  key: "json_path" | "markdown_path" | "index_path",
  next: string,
): void {
  receipt[key] = next;
  for (const projection of ["index_record", "payload"] as const) {
    const record = receipt[projection];
    if (record && typeof record === "object") {
      (record as Record<string, unknown>)[key] = next;
    }
  }
}

test("spend receipt replay follows a copied runtime and keeps the original tree untouched", async (t) => {
  const originalRoot = await tempRuntime(t);
  const copiedRoot = await tempRuntime(t);
  const params = request(originalRoot);
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  const originalRuns = spendRunsDir(originalRoot);
  const copiedRuns = spendRunsDir(copiedRoot);
  const originalJson = String(written.payload.json_path);
  const originalMarkdown = String(written.payload.markdown_path);
  const originalIndex = await readFile(join(originalRuns, "index.jsonl"), "utf8");
  const originalJsonBytes = await readFile(originalJson);
  await cp(originalRuns, copiedRuns, { recursive: true });

  const preview = await evaluateQuotaSpendCommit(request(copiedRoot, { execute: false }));
  assert.equal(preview.status, "preview");
  assert.equal(preview.written, false);

  const copiedParams = request(copiedRoot);
  const replayed = await evaluateQuotaSpendCommit(copiedParams);
  assert.equal(replayed.status, "replayed");
  assert.equal(replayed.replayed, true);
  assert.equal(replayed.payload.json_path, join(copiedRuns, basename(originalJson)));
  assert.equal(replayed.payload.markdown_path, join(copiedRuns, basename(originalMarkdown)));
  assert.equal(replayed.payload.index_path, join(copiedRuns, "index.jsonl"));
  assert.equal(await readFile(join(copiedRuns, "index.jsonl"), "utf8"), originalIndex);
  assert.deepEqual(await readFile(originalJson), originalJsonBytes);
  const copiedReceiptPath = spendReceiptPath(copiedRuns, String(params.effect_id));
  const storedReceipt = JSON.parse(await readFile(copiedReceiptPath, "utf8")) as Record<string, unknown>;
  assert.equal(storedReceipt.json_path, originalJson);
  assert.equal(storedReceipt.request_digest, written.request_digest);

  const repeated = await evaluateQuotaSpendCommit(copiedParams);
  assert.equal(repeated.status, "replayed");
  assert.equal(repeated.payload.json_path, replayed.payload.json_path);
  assert.equal(await readFile(join(originalRuns, "index.jsonl"), "utf8"), originalIndex);
  const changedSource = await evaluateQuotaSpendCommit(request(copiedRoot, { source: "visible-goal" }));
  assert.equal(changedSource.status, "conflict");
  assert.equal(changedSource.reason_code, "effect_id_conflict");
  assert.equal(await readFile(join(copiedRuns, "index.jsonl"), "utf8"), originalIndex);

  const copiedIndex = await readFile(join(copiedRuns, "index.jsonl"));
  const truncated = copiedIndex.subarray(0, Math.max(1, Math.floor(copiedIndex.length / 2)));
  await writeFile(join(copiedRuns, "index.jsonl"), truncated);
  const repaired = await evaluateQuotaSpendCommit(copiedParams);
  assert.equal(repaired.status, "repaired");
  assert.equal(repaired.payload.index_path, join(copiedRuns, "index.jsonl"));
  assert.equal(await readFile(join(copiedRuns, "index.jsonl"), "utf8"), originalIndex);
  assert.equal(await readFile(join(originalRuns, "index.jsonl"), "utf8"), originalIndex);
  const repairedReceipt = JSON.parse(await readFile(copiedReceiptPath, "utf8")) as Record<string, unknown>;
  assert.equal(repairedReceipt.status, "committed");
  assert.equal(repairedReceipt.json_path, originalJson);
  assert.equal(repairedReceipt.request_digest, written.request_digest);
  assert.equal(
    (repairedReceipt.index_record as Record<string, unknown>).json_path,
    originalJson,
  );
  const replayedAfterRepair = await evaluateQuotaSpendCommit(copiedParams);
  assert.equal(replayedAfterRepair.status, "replayed");
  assert.equal(replayedAfterRepair.payload.json_path, join(copiedRuns, basename(originalJson)));
  assert.equal(replayedAfterRepair.payload.index_path, join(copiedRuns, "index.jsonl"));
  assert.equal(await readFile(join(copiedRuns, "index.jsonl"), "utf8"), originalIndex);
  assert.equal(
    (JSON.parse(await readFile(copiedReceiptPath, "utf8")) as Record<string, unknown>).json_path,
    originalJson,
  );
});

test("copied spend receipts still reject other goals, outside paths, symlinks, and missing files", async (t) => {
  const originalRoot = await tempRuntime(t);
  const copiedRoot = await tempRuntime(t);
  const params = request(originalRoot, { effect_id: "quota-spend-effect-copied-reject" });
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  const originalRuns = spendRunsDir(originalRoot);
  const copiedRuns = spendRunsDir(copiedRoot);
  await cp(originalRuns, copiedRuns, { recursive: true });
  const originalJson = String(written.payload.json_path);
  const originalJsonBytes = await readFile(originalJson);
  const fileName = basename(originalJson);
  const copiedJson = join(copiedRuns, fileName);
  const receiptPath = spendReceiptPath(copiedRuns, String(params.effect_id));
  const copiedParams = request(copiedRoot, { effect_id: params.effect_id });

  const rejectOutside = async (nextJson: string) => {
    const receipt = JSON.parse(await readFile(receiptPath, "utf8")) as Record<string, unknown>;
    retargetReceiptPath(receipt, "json_path", nextJson);
    await writeFile(receiptPath, `${JSON.stringify(receipt)}\n`, "utf8");
    await assert.rejects(
      () => evaluateQuotaSpendCommit(copiedParams),
      (error: unknown) => {
        assert.ok(error instanceof EffectRuntimeRequestError);
        assert.equal(error.code, "malformed_transaction_receipt");
        assert.match(error.message, /JSON path is outside its run directory/);
        return true;
      },
    );
    assert.deepEqual(await readFile(originalJson), originalJsonBytes);
  };

  const otherGoalRuns = join(copiedRoot, "goals", "other-goal", "runs");
  await mkdir(otherGoalRuns, { recursive: true });
  const otherGoalJson = join(otherGoalRuns, fileName);
  await writeFile(otherGoalJson, originalJsonBytes);
  await rejectOutside(otherGoalJson);

  const outsideJson = join(copiedRoot, fileName);
  await writeFile(outsideJson, originalJsonBytes);
  await rejectOutside(outsideJson);

  const receipt = JSON.parse(await readFile(receiptPath, "utf8")) as Record<string, unknown>;
  retargetReceiptPath(receipt, "json_path", originalJson);
  await writeFile(receiptPath, `${JSON.stringify(receipt)}\n`, "utf8");
  await unlink(copiedJson);
  await assert.rejects(
    () => evaluateQuotaSpendCommit(copiedParams),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_transaction_receipt");
      return true;
    },
  );
  assert.deepEqual(await readFile(originalJson), originalJsonBytes);
  await assert.rejects(() => readFile(copiedJson), { code: "ENOENT" });

  await symlink(originalJson, copiedJson);
  await assert.rejects(
    () => evaluateQuotaSpendCommit(copiedParams),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_transaction_receipt");
      return true;
    },
  );
  assert.deepEqual(await readFile(originalJson), originalJsonBytes);
});

const spendCommit = {
  schema_version: "quota_spend_commit_receipt_v0",
  effect_id: "effect-spend",
  request_digest: "digest-spend-original",
};

function quotaSpendRecord(slots: number): Record<string, unknown> {
  return {
    generated_at: "2026-08-25T12:00:00Z",
    goal_id: goalId,
    classification: "quota_slot_spent",
    quota_event: {
      event_type: "quota_slot_spent",
      slots,
      run_generated_at: "2026-08-25T12:00:00Z",
    },
    quota_spend_commit: spendCommit,
  };
}

function quotaSpendIndexRow(jsonPath: string): Record<string, unknown> {
  return {
    generated_at: "2026-08-25T12:00:00Z",
    goal_id: goalId,
    classification: "quota_slot_spent",
    json_path: jsonPath,
    quota_spend_commit: spendCommit,
  };
}

async function assertSharedHardLink(artifact: string, outside: string): Promise<void> {
  const linked = await lstat(artifact);
  const target = await lstat(outside);
  assert.equal(linked.isSymbolicLink(), false);
  assert.equal(linked.isFile(), true);
  assert.equal(linked.nlink, 2);
  assert.equal(linked.ino, target.ino);
}

test("readQuotaSpendEventFromRun does not accept an in-directory hard link as a zero spend", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runsDir = join(runtimeRoot, "goals", goalId, "runs");
  await mkdir(runsDir, { recursive: true });
  const artifact = join(runsDir, "spend.json");
  const record = quotaSpendRecord(2);
  await writeFile(artifact, JSON.stringify(record), "utf8");
  const row = quotaSpendIndexRow(artifact);

  const counted = await readQuotaSpendEventFromRun(runsDir, row, goalId);
  assert.equal(counted?.slots, 2);

  const outside = join(runtimeRoot, "outside-zero.json");
  const outsideBytes = Buffer.from(JSON.stringify(quotaSpendRecord(0)));
  await writeFile(outside, outsideBytes);
  await unlink(artifact);
  await link(outside, artifact);

  assert.equal(await readQuotaSpendEventFromRun(runsDir, row, goalId), null);
  assert.deepEqual(await readFile(outside), outsideBytes);
  await assertSharedHardLink(artifact, outside);
});

test("readQuotaSpendEventFromRun does not accept a relocated hard link as a zero spend", async (t) => {
  const originalRoot = await tempRuntime(t);
  const relocatedRoot = await tempRuntime(t);
  const fileName = "spend.json";
  const originalRunsDir = join(originalRoot, "goals", goalId, "runs");
  const relocatedRunsDir = join(relocatedRoot, "goals", goalId, "runs");
  await mkdir(originalRunsDir, { recursive: true });
  await mkdir(relocatedRunsDir, { recursive: true });
  const originalJson = join(originalRunsDir, fileName);
  const originalBytes = Buffer.from(JSON.stringify(quotaSpendRecord(2)));
  await writeFile(originalJson, originalBytes);
  const outside = join(relocatedRoot, "outside-zero.json");
  const outsideBytes = Buffer.from(JSON.stringify(quotaSpendRecord(0)));
  await writeFile(outside, outsideBytes);
  const relocatedJson = join(relocatedRunsDir, fileName);
  await link(outside, relocatedJson);

  assert.equal(
    await readQuotaSpendEventFromRun(relocatedRunsDir, quotaSpendIndexRow(originalJson), goalId),
    null,
  );
  assert.deepEqual(await readFile(outside), outsideBytes);
  assert.deepEqual(await readFile(originalJson), originalBytes);
  await assertSharedHardLink(relocatedJson, outside);
});

test("spend receipt replay rejects an in-directory hard link to an outside alias", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot, { effect_id: "quota-spend-effect-hardlink" });
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  const artifact = String(written.payload.json_path);
  const artifactBytes = await readFile(artifact);
  const outside = join(runtimeRoot, "outside-quota-spend.json");
  await writeFile(outside, artifactBytes);
  await unlink(artifact);
  await link(outside, artifact);

  await assert.rejects(
    () => evaluateQuotaSpendCommit(params),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_transaction_receipt");
      assert.match(error.message, /must not be a hard link/);
      return true;
    },
  );
  assert.deepEqual(await readFile(outside), artifactBytes);
  await assertSharedHardLink(artifact, outside);
});

test("spend receipt replay does not adopt a relocated hard link to an outside alias", async (t) => {
  const originalRoot = await tempRuntime(t);
  const copiedRoot = await tempRuntime(t);
  const params = request(originalRoot, { effect_id: "quota-spend-effect-relocated-hardlink" });
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  const originalJson = String(written.payload.json_path);
  const originalBytes = await readFile(originalJson);
  const copiedRuns = spendRunsDir(copiedRoot);
  await cp(spendRunsDir(originalRoot), copiedRuns, { recursive: true });
  const copiedJson = join(copiedRuns, basename(originalJson));
  const outside = join(copiedRoot, "outside-quota-spend.json");
  await writeFile(outside, originalBytes);
  await unlink(copiedJson);
  await link(outside, copiedJson);

  await assert.rejects(
    () => evaluateQuotaSpendCommit(request(copiedRoot, { effect_id: params.effect_id })),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_transaction_receipt");
      assert.match(error.message, /outside its run directory/);
      return true;
    },
  );
  assert.deepEqual(await readFile(outside), originalBytes);
  assert.deepEqual(await readFile(originalJson), originalBytes);
  await assertSharedHardLink(copiedJson, outside);
});

test("streaming index scan preserves exact SHA-256 across 256KiB chunk boundaries, UTF-8, CRLF, and missing trailing newline", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runsDir = spendRunsDir(runtimeRoot);
  await mkdir(runsDir, { recursive: true });
  const indexPath = join(runsDir, "index.jsonl");
  // Craft rows exceeding the 256 KiB streaming chunk size with multi-byte UTF-8 and CRLF
  // straddling the 256 KiB boundary, plus omit the trailing newline on the final row.
  const rows: string[] = [];
  const utf8Pad = "边界测试🚀".repeat(250);
  for (let i = 0; i < 95; i += 1) {
    rows.push(JSON.stringify({
      generated_at: "2026-12-08T00:00:00Z",
      goal_id: "quota-spend-test",
      classification: "refresh_state",
      agent_id: "codex-main-control",
      note: `${i}:${utf8Pad}`,
    }));
  }
  const initialContent = `${rows.slice(0, -1).join("\r\n")}\r\n${rows[rows.length - 1]}`;
  assert.ok(Buffer.byteLength(initialContent, "utf8") > 256 * 1024);
  await writeFile(indexPath, initialContent, "utf8");
  const expectedDigest = `sha256:${createHash("sha256").update(Buffer.from(initialContent, "utf8")).digest("hex")}`;
  assert.equal(await quotaSpendIndexDigest(indexPath), expectedDigest);

  const params = request(runtimeRoot, {
    effect_id: "quota-spend-stream-boundary",
    expected_index_digest: expectedDigest,
  });
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  const actualAfterBytes = await readFile(indexPath);
  const actualAfterDigest = `sha256:${createHash("sha256").update(actualAfterBytes).digest("hex")}`;
  assert.equal(written.index_digest, actualAfterDigest);
  assert.equal(await quotaSpendIndexDigest(indexPath), actualAfterDigest);

  const verified = await evaluateQuotaSpendCommit({
    ...params,
    operation: "verify_committed",
  });
  assert.equal(verified.status, "replayed");
  assert.equal(verified.index_digest, actualAfterDigest);
  assert.equal(verified.payload.ok, true);
  assert.equal(verified.payload.appended, false);
  assert.equal(verified.payload.idempotent_replay, true);
});

test("verify_committed fails closed on absent, prepared-only, incomplete, or conflicting receipts", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot, { effect_id: "quota-spend-verify-committed-cases" });

  // 1) Absent receipt returns preview/not-found without creating files.
  const absent = await evaluateQuotaSpendCommit({ ...params, operation: "verify_committed" });
  assert.equal(absent.status, "preview");
  assert.equal(absent.payload.replay_found, false);

  // 2) Committed receipt verifies cleanly without appending a second row.
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  const indexPath = String(written.payload.index_path);
  const beforeLines = (await readFile(indexPath, "utf8")).trim().split("\n");
  const okVerify = await evaluateQuotaSpendCommit({ ...params, operation: "verify_committed" });
  assert.equal(okVerify.status, "replayed");
  assert.equal(okVerify.payload.ok, true);
  assert.equal(okVerify.payload.appended, false);
  assert.deepEqual((await readFile(indexPath, "utf8")).trim().split("\n"), beforeLines);

  // 3) Conflicting request digest for the same effect_id returns conflict.
  const conflicting = await evaluateQuotaSpendCommit({
    ...request(runtimeRoot, {
      effect_id: "quota-spend-verify-committed-cases",
      preview: preview({ slots: 2 }),
      after: decision(2),
    }),
    operation: "verify_committed",
  });
  assert.equal(conflicting.status, "conflict");
  assert.equal(conflicting.reason_code, "effect_id_conflict");

  // 4) Missing artifact fails closed as not-found (never claims committed).
  const mdPath = String(written.payload.markdown_path);
  const savedMd = await readFile(mdPath, "utf8");
  await unlink(mdPath);
  const missingArtifact = await evaluateQuotaSpendCommit({ ...params, operation: "verify_committed" });
  assert.equal(missingArtifact.status, "preview");
  assert.equal(missingArtifact.payload.replay_found, false);
  await writeFile(mdPath, savedMd, "utf8");

  // 5) Prepared-only (uncommitted) receipt fails closed as not-found.
  const receiptDigest = createHash("sha256")
    .update("quota-spend-verify-committed-cases", "utf8")
    .digest("hex")
    .slice(0, 24);
  const receiptPath = join(spendRunsDir(runtimeRoot), ".transactions", "quota-spend", `${receiptDigest}.json`);
  const receiptObj = JSON.parse(await readFile(receiptPath, "utf8"));
  receiptObj.status = "prepared";
  await writeFile(receiptPath, JSON.stringify(receiptObj), "utf8");
  const preparedOnly = await evaluateQuotaSpendCommit({ ...params, operation: "verify_committed" });
  assert.equal(preparedOnly.status, "preview");
  assert.equal(preparedOnly.payload.replay_found, false);

  // The marker alone cannot confirm transport success. The independently
  // indexed debit can still prove its exact terms without promoting it.
  const replay = (slots = 1, source = "heartbeat", read_only = true) => evaluateQuotaSpendCommit({
    ...replayRequest(runtimeRoot, receiptObj.effect_id),
    read_only,
    spend_request: { slots, source },
  });
  assert.equal((await replay()).status, "replayed");
  assert.equal((await replay(2)).status, "conflict");
  assert.equal((await replay(1, "adapter")).status, "conflict");
  assert.equal((await replay(2, "heartbeat", false)).status, "conflict");
  assert.equal((await replay(1, "heartbeat", false)).status, "replayed");
  assert.equal(await readFile(receiptPath, "utf8"), JSON.stringify(receiptObj));
  assert.deepEqual((await readFile(indexPath, "utf8")).trim().split("\n"), beforeLines);
  await unlink(mdPath);
  assert.equal((await replay()).status, "conflict");
  await writeFile(mdPath, savedMd, "utf8");
  await writeFile(String(written.payload.json_path), "{}", "utf8");
  assert.equal((await replay()).status, "conflict");
  await unlink(indexPath);
  assert.equal((await replay()).payload.replay_found, false);
});

test("stale CAS digest returns index_digest_conflict before malformed_run_index on partial trailing row", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const runsDir = spendRunsDir(runtimeRoot);
  await mkdir(runsDir, { recursive: true });
  const indexPath = join(runsDir, "index.jsonl");
  const validRow = JSON.stringify({
    generated_at: "2026-12-08T00:00:00Z",
    goal_id: goalId,
    classification: "refresh_state",
    agent_id: "codex-main-control",
  });
  const staleDigest = `sha256:${createHash("sha256").update(`${validRow}\n`, "utf8").digest("hex")}`;
  const truncatedContent = `${validRow}\n{"generated_at":"2026-12-08T00:01:00Z","partial":`;
  await writeFile(indexPath, truncatedContent, "utf8");
  const beforeBytes = await readFile(indexPath);
  const currentDigest = `sha256:${createHash("sha256").update(beforeBytes).digest("hex")}`;
  assert.notEqual(staleDigest, currentDigest);

  // Stale expected_index_digest must preserve structured CAS conflict with current digest.
  const staleConflict = await evaluateQuotaSpendCommit(
    request(runtimeRoot, {
      effect_id: "quota-spend-stale-cas-truncated-tail",
      expected_index_digest: staleDigest,
    }),
  );
  assert.equal(staleConflict.status, "conflict");
  assert.equal(staleConflict.reason_code, "index_digest_conflict");
  assert.equal(staleConflict.index_digest, currentDigest);
  assert.deepEqual(await readFile(indexPath), beforeBytes);

  // Matching expected_index_digest must still reject the malformed trailing row.
  await assert.rejects(
    () =>
      evaluateQuotaSpendCommit(
        request(runtimeRoot, {
          effect_id: "quota-spend-matching-cas-truncated-tail",
          expected_index_digest: currentDigest,
        }),
      ),
    (error: unknown) => {
      assert.ok(error instanceof EffectRuntimeRequestError);
      assert.equal(error.code, "malformed_run_index");
      assert.match(error.message, /line 2 is malformed/);
      return true;
    },
  );
  assert.deepEqual(await readFile(indexPath), beforeBytes);
});

test("same-effect GoalRef validation follows CAS and only inspects the latest matching row", async (t) => {
  const root = await tempRuntime(t);
  await mkdir(spendRunsDir(root), { recursive: true });
  const index = join(spendRunsDir(root), "index.jsonl");
  const id = "quota-cas-owner";
  const current = {
    classification: "quota_slot_spent",
    goal_id: goalId, agent_id: "codex-main-control", effect_ref: id,
  };
  const invalid = { ...current, goal_ref: { goal_id: goalId } };
  const unrelated = { ...invalid, effect_ref: "another-accounting-effect" };
  const malformed = (e: unknown) => e instanceof EffectRuntimeRequestError
    && e.code === "malformed_transaction_receipt";
  const replay = () => evaluateQuotaSpendCommit({ ...replayRequest(root, id), read_only: true });

  for (const [latest, earlier] of [[invalid, current], [current, invalid]]) {
    const content = [earlier, latest, unrelated].map(row => JSON.stringify(row)).join("\n");
    await writeFile(index, content);
    const digest = `sha256:${createHash("sha256").update(content).digest("hex")}`;
    const stale = await evaluateQuotaSpendCommit(request(root, { effect_id: id }));
    assert.equal(stale.reason_code, "index_digest_conflict");
    assert.equal(stale.index_digest, digest);
    const commit = () => evaluateQuotaSpendCommit(request(root, { effect_id: id, expected_index_digest: digest }));
    if (latest === invalid) {
      await assert.rejects(commit, malformed);
      await assert.rejects(replay, malformed);
    } else {
      assert.equal((await commit()).reason_code, "effect_id_conflict");
      assert.equal((await replay()).payload.idempotent_replay, true);
    }
    assert.equal(await readFile(index, "utf8"), content);
  }
});

test("a repeated indexed transaction cannot certify a unique spend", async (t) => {
  const runtimeRoot = await tempRuntime(t);
  const params = request(runtimeRoot, {effect_id: "same-debit"});
  const written = await evaluateQuotaSpendCommit(params);
  assert.equal(written.status, "written");
  const path = String(written.payload.index_path);
  const one = await readFile(path, "utf8");
  const other = JSON.parse(one);
  other.effect_ref = other.quota_spend_commit.effect_id = "independent";
  const unrelated = JSON.stringify(other) + "\n";
  const verify = {...params, operation: "verify_committed"};
  const scoped = (goal_ref: unknown) => JSON.stringify({...JSON.parse(one), goal_ref}) + "\n";
  for (const content of [one + one, one + unrelated + one, one + one + one,
    scoped(null) + one, scoped("invalid") + one, scoped([]) + one]) {
    await writeFile(path, content);
    for (const input of [verify, replayRequest(runtimeRoot, "same-debit")]) {
      const outcome = await evaluateQuotaSpendCommit(input);
      assert.equal(outcome.status, "conflict");
      assert.equal(outcome.reason_code, "effect_id_conflict");
    }
    await assert.rejects(evaluateQuotaSpendCommit(params), {code: "effect_id_conflict"});
    assert.equal(await readFile(path, "utf8"), content);
  }
  for (const content of [one + unrelated, scoped({goal_id: goalId, goal_instance_id: instanceA}) + one]) {
    await writeFile(path, content);
    assert.equal((await evaluateQuotaSpendCommit(verify)).status, "replayed");
  }
  await writeFile(path, scoped(null));
  await assert.rejects(evaluateQuotaSpendCommit(verify), {code: "malformed_transaction_receipt"});
});

// Both workers carry the original pre-crash digest. Hold them at a barrier
// until both have loaded the real writer, then race to reclaim the dead writer's lock.
async function raceSpend(params: Record<string, unknown>) {
  const module = new URL("../../loopx/control_plane/quota/spend_commit.ts", import.meta.url);
  const worker = `
    const { evaluateQuotaSpendCommit } = await import(process.argv[1]);
    process.once("message", async params => {
      const result = await evaluateQuotaSpendCommit(params);
      process.send({status: result.status, digest: result.index_digest});
    });
    process.send("ready");
  `;
  const children = [0, 1].map(() => spawn(process.execPath,
    ["--input-type=module", "-e", worker, module.href],
    {stdio: ["ignore", "ignore", "inherit", "ipc"], timeout: 20000}));
  type Reply = {status: string; digest: string};
  let ready = 0;
  const finished = children.map(child => new Promise<Reply>((resolve, reject) => {
    let result: Reply | undefined;
    child.on("error", reject);
    child.on("message", (value: "ready" | Reply) => {
      if (value === "ready") {
        if (++ready === children.length) for (const peer of children) peer.send(params);
      } else result = value;
    });
    child.on("exit", code => code === 0 && result ? resolve(result) : reject(new Error("retry worker failed")));
  }));
  return Promise.all(finished);
}

test("two native writers recover one physical debit after every spend cut", async t => {
  const checks: string[] = [];
  for (const cut of ["prepared", "artifacts", "opened", "partial", "indexed"] as const) {
    const params = request(await tempRuntime(t));
    const {path, receipt} = await killSpend(params, cut);
    if (cut === "partial") await killSpend(params, "replace");
    if (cut === "indexed") await killSpend(params, "indexed");
    const prefix = await readFile(receipt.index_path, "utf8").catch(error => {
      if (error.code === "ENOENT") return "";
      throw error;
    });
    const initial = prefix.split("\n").length - 1;
    assert.equal(initial, cut === "indexed" ? 1 : 0);
    const outcomes = await raceSpend(params);
    const index = receipt.index_path;
    const rows = (await readFile(index, "utf8")).trim().split("\n");
    assert.deepEqual(rows.map(row => JSON.parse(row)), [receipt.index_record], cut);
    assert.equal(JSON.parse(await readFile(path, "utf8")).status, "committed");
    const digest = await quotaSpendIndexDigest(index);
    for (const result of outcomes) assert.equal(result.digest, digest, cut);
    assert.deepEqual(outcomes.map(r => r.status).sort(),
      cut === "indexed" ? ["replayed", "replayed"] : ["repaired", "replayed"], cut);
    const repairs = outcomes.filter(r => r.status === "repaired").length;
    checks.push(`example :
      let start : Store := {rows := ${initial}}
      let stop := (retry 1 ++ retry 2).foldl step start
      stop.rows = ${rows.length} ∧ stop.committed = true ∧
        writes start (retry 1 ++ retry 2) = ${repairs} := by decide`);
  }
  if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
    const model = await readFile(new URL("../../regression/DebitClaims.lean", import.meta.url), "utf8");
    execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
      input: model + "\nopen DebitClaims.Writer\n" + checks.join("\n"), timeout: 30000,
    });
  }
});

test("registry_authority validates agent generations fail-closed and blocks stale authority", async (t) => {
  const validCurrent = { present: true, source: "source-registry-1", watermark: 0 };

  for (const badGate of [
    { ticket: validCurrent, current: validCurrent },
    { ticket: validCurrent, current: validCurrent, expected_agent: null, current_agent: null },
    { ticket: validCurrent, current: validCurrent, expected_agent: "0", current_agent: "0" },
    { ticket: validCurrent, current: validCurrent, expected_agent: -1, current_agent: -1 },
    { ticket: validCurrent, current: validCurrent, expected_agent: 1.5, current_agent: 1.5 },
    { ticket: validCurrent, current: validCurrent, expected_agent: true, current_agent: true },
    { ticket: validCurrent, current: validCurrent, expected_agent: Number.MAX_SAFE_INTEGER + 1, current_agent: Number.MAX_SAFE_INTEGER + 1 },
    { current: validCurrent, expected_agent: 0, current_agent: 0 },
  ]) {
    const runtimeRoot = await tempRuntime(t);
    await assert.rejects(
      evaluateQuotaSpendCommit({
        ...request(runtimeRoot, { effect_id: "bad-authority" }),
        registry_authority: badGate,
      }),
      EffectRuntimeRequestError,
    );
    await assert.rejects(readFile(join(runtimeRoot, "goals", goalId, "runs", "index.jsonl"), "utf8"), {
      code: "ENOENT",
    });
  }

  for (const staleGate of [
    { ticket: validCurrent, current: validCurrent, expected_agent: 0, current_agent: 1 },
    { ticket: validCurrent, current: { ...validCurrent, present: false }, expected_agent: 0, current_agent: 0 },
    { ticket: validCurrent, current: { ...validCurrent, watermark: 1 }, expected_agent: 0, current_agent: 0 },
    {
      ticket: { ...validCurrent, goal_instance_id: instanceA },
      current: { ...validCurrent, goal_instance_id: instanceB },
      expected_agent: 0,
      current_agent: 0,
    },
  ]) {
    const runtimeRoot = await tempRuntime(t);
    const outcome = await evaluateQuotaSpendCommit({
      ...request(runtimeRoot, { effect_id: "stale-authority" }),
      registry_authority: staleGate,
    });
    assert.equal(outcome.status, "conflict");
    assert.equal(outcome.reason_code, "stale_goal_authority");
    await assert.rejects(readFile(join(runtimeRoot, "goals", goalId, "runs", "index.jsonl"), "utf8"), {
      code: "ENOENT",
    });
  }

  // Legacy null ticket succeeds with omitted watermark and matching non-negative integer generation.
  const runtimeRoot = await tempRuntime(t);
  const legacyOk = await evaluateQuotaSpendCommit({
    ...request(runtimeRoot, { effect_id: "legacy-null-ticket" }),
    registry_authority: {
      ticket: null,
      current: { present: true, source: "source-registry-1" },
      expected_agent: 0,
      current_agent: 0,
    },
  });
  assert.equal(legacyOk.status, "written");
});
