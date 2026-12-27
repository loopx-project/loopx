import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  link,
  mkdtemp,
  readFile,
  rm,
  stat,
  symlink,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { ROLLOUT_EVENT_SCHEMA_VERSION } from "../../loopx/control_plane/rollout_receipt_log.ts";
import {
  executeRuntimeLogColdArchive,
  LOG_COLD_ARCHIVE_MANIFEST_SCHEMA,
  LOG_COLD_ARCHIVE_REQUEST_SCHEMA,
  LOG_COLD_ARCHIVE_RESULT_SCHEMA,
  partitionRolloutEventRows,
  partitionRunIndexRows,
} from "../../loopx/control_plane/runtime/log_cold_archive_policy.ts";
import {
  readReceiptLogSnapshot,
  readReceiptLogSnapshotWithStat,
} from "../../loopx/control_plane/runtime/receipt_log_snapshot.ts";

function makeRunRow(
  index: number,
  generatedAt: string,
  extra: JsonObject = {},
): JsonObject {
  return {
    generated_at: generatedAt,
    goal_id: "demo-goal",
    classification: "quota_slot_spent",
    json_path: `runs/run-${index}.json`,
    markdown_path: `runs/run-${index}.md`,
    ...extra,
  };
}

function makeRolloutEvent(
  index: number,
  recordedAt: string,
  extra: JsonObject = {},
): JsonObject {
  return {
    schema_version: ROLLOUT_EVENT_SCHEMA_VERSION,
    event_id: `evt-${index}`,
    recorded_at: recordedAt,
    goal_id: "demo-goal",
    event_kind: "quota_should_run",
    status: "ok",
    ...extra,
  };
}

function toJsonl(rows: readonly JsonObject[]): Buffer {
  return Buffer.from(
    rows.map((row) => JSON.stringify(row)).join("\n") + "\n",
    "utf-8",
  );
}

test("partitionRunIndexRows preserves active window, anchors, blocked_retry superseder, and atomic group closure", () => {
  const retainAfterMs = Date.parse("2026-12-18T00:00:00Z");
  const rows: JsonObject[] = [
    // 0: old archivable quota spend
    makeRunRow(0, "2026-11-01T00:00:00Z"),
    // 1: old base run with reward overlay at row 2 (same index_identity)
    makeRunRow(1, "2026-11-02T00:00:00Z", {
      classification: "progress",
      agent_id: "codex",
      json_path: "runs/reward-target.json",
      markdown_path: "runs/reward-target.md",
    }),
    // 2: human_reward overlay (semantic anchor) -> pulls row 1 via index_identity closure!
    makeRunRow(1, "2026-11-02T00:00:00Z", {
      classification: "progress",
      agent_id: "codex",
      json_path: "runs/reward-target.json",
      markdown_path: "runs/reward-target.md",
      human_reward: { decision: "approve", recorded_at: "2026-11-02T01:00:00Z" },
    }),
    // 3: old row carrying BOTH agent_vision (anchor) AND blocked_retry for todo_superseded
    makeRunRow(3, "2026-11-03T00:00:00Z", {
      classification: "progress",
      agent_id: "codex",
      todo_id: "todo_superseded",
      agent_vision: { agent_id: "codex", summary: "old vision" },
      blocked_retry: { schema_version: "blocked_retry_v0", todo_id: "todo_superseded" },
    }),
    // 4: old row superseding blocked_retry for todo_superseded -> MUST be retained so row 3 cannot resurrect!
    makeRunRow(4, "2026-11-04T00:00:00Z", {
      classification: "progress",
      agent_id: "codex",
      todo_id: "todo_superseded",
    }),
    // 5: old row sharing turn_instance_id with row 8 (active window) -> pulled by group closure!
    makeRunRow(5, "2026-11-05T00:00:00Z", {
      classification: "quota_slot_spent",
      turn_instance_id: "turn-shared-1",
    }),
    // 6: old row referencing active todo_open -> retained via active_todo
    makeRunRow(6, "2026-11-06T00:00:00Z", {
      classification: "quota_slot_spent",
      todo_id: "todo_open",
    }),
    // 7: old plain archivable quota spend
    makeRunRow(7, "2026-11-07T00:00:00Z"),
    // 8: active-window row sharing turn-shared-1
    makeRunRow(8, "2026-12-20T00:00:00Z", {
      classification: "progress",
      agent_id: "codex",
      turn_instance_id: "turn-shared-1",
      replan_obligation_id: "replan-1",
      run_id: "run-active-8",
    }),
  ];

  const outcome = partitionRunIndexRows(rows, {
    retainAfterMs,
    retainMinRecords: 1,
    activeTodoIds: new Set(["todo_open"]),
  });

  const retained = new Set(outcome.retainedIndexes);
  const archived = new Set(outcome.archivedIndexes);

  assert.equal(archived.has(0), true);
  assert.equal(archived.has(7), true);

  assert.equal(retained.has(1), true, "base run for retained reward overlay must stay via group closure");
  assert.equal(retained.has(2), true, "latest human_reward anchor must stay");
  assert.equal(retained.has(3), true, "latest agent_vision anchor must stay");
  assert.equal(retained.has(4), true, "superseder of retained blocked_retry row must stay");
  assert.equal(retained.has(5), true, "shared turn_instance_id peer must stay via group closure");
  assert.equal(retained.has(6), true, "active todo row must stay");
  assert.equal(retained.has(8), true, "active window row must stay");
  assert.deepEqual(outcome.retainedGroupIds.turn_instance_ids, ["turn-shared-1"]);
  assert.deepEqual(outcome.retainedGroupIds.replan_obligation_ids, ["replan-1"]);
  assert.deepEqual(outcome.retainedGroupIds.run_ids, ["run-active-8"]);
});

test("partitionRolloutEventRows preserves cross-log references, kind anchors, and atomic closure", () => {
  const retainAfterMs = Date.parse("2026-12-18T00:00:00Z");
  const rows: JsonObject[] = [
    makeRolloutEvent(0, "2026-11-01T00:00:00Z", { event_kind: "quota_should_run", agent_id: "codex" }),
    makeRolloutEvent(1, "2026-11-02T00:00:00Z", {
      event_kind: "refresh_state",
      agent_id: "codex",
      causality: { turn_instance_id: "turn-shared-1" },
    }),
    makeRolloutEvent(2, "2026-11-03T00:00:00Z", {
      event_kind: "quota_spend",
      agent_id: "codex",
      causality: { turn_instance_id: "turn-shared-1" },
    }),
    makeRolloutEvent(3, "2026-11-04T00:00:00Z", {
      event_kind: "todo_update",
      agent_id: "codex",
      todo_id: "todo_open",
    }),
    makeRolloutEvent(4, "2026-11-05T00:00:00Z", {
      event_kind: "quota_should_run",
      agent_id: "codex",
    }),
    makeRolloutEvent(5, "2026-12-20T00:00:00Z", {
      event_kind: "quota_should_run",
      agent_id: "codex",
    }),
  ];

  const outcome = partitionRolloutEventRows(rows, {
    retainAfterMs,
    retainMinRecords: 1,
    activeTodoIds: new Set(["todo_open"]),
    requiredTurnInstanceIds: new Set(["turn-shared-1"]),
    requiredReplanObligationIds: new Set(),
    requiredRunIds: new Set(),
  });

  assert.deepEqual(outcome.archivedIndexes, [0, 4]);
  assert.deepEqual(outcome.retainedIndexes, [1, 2, 3, 5]);
});

test("executeRuntimeLogColdArchive writes immutable segment, manifest, bounded active log, and invalidates receipt_log_snapshot cache", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-cold-archive-ts-"));
  try {
    const rolloutPath = join(root, "rollout-event-log.jsonl");
    const archiveDir = join(root, "rollout-archive");
    const rows: JsonObject[] = [];
    for (let i = 0; i < 30; i += 1) {
      rows.push(
        makeRolloutEvent(i, `2026-10-${String((i % 25) + 1).padStart(2, "0")}T00:00:00Z`, {
          agent_id: "codex",
        }),
      );
    }
    for (let i = 30; i < 35; i += 1) {
      rows.push(
        makeRolloutEvent(i, `2026-12-2${i - 30}T00:00:00Z`, {
          agent_id: "codex",
        }),
      );
    }
    await writeFile(rolloutPath, toJsonl(rows));

    // Warm receipt_log_snapshot prefix cache BEFORE cold archival.
    const preSnap = await readReceiptLogSnapshot(rolloutPath, ROLLOUT_EVENT_SCHEMA_VERSION);
    assert.equal(preSnap?.records.length, 35);

    // Dry-run must not write anything.
    const dryRun = await executeRuntimeLogColdArchive({
      schema_version: LOG_COLD_ARCHIVE_REQUEST_SCHEMA,
      source_kind: "rollout_event_log",
      target_path: rolloutPath,
      archive_dir: archiveDir,
      retain_after_iso: "2026-12-18T00:00:00Z",
      now_iso: "2026-12-25T12:00:00Z",
      retain_min_records: 5,
      execute: false,
    });
    assert.equal(dryRun.schema_version, LOG_COLD_ARCHIVE_RESULT_SCHEMA);
    assert.equal(dryRun.dry_run, true);
    assert.equal(dryRun.executed, false);
    assert.equal(dryRun.archived_record_count, 30);
    assert.equal(dryRun.retained_record_count, 5);
    await assert.rejects(() => stat(archiveDir));

    // Execute archival.
    const executed = await executeRuntimeLogColdArchive({
      schema_version: LOG_COLD_ARCHIVE_REQUEST_SCHEMA,
      source_kind: "rollout_event_log",
      target_path: rolloutPath,
      archive_dir: archiveDir,
      retain_after_iso: "2026-12-18T00:00:00Z",
      now_iso: "2026-12-25T12:00:00Z",
      retain_min_records: 5,
      execute: true,
    });
    assert.equal(executed.executed, true);
    assert.equal(executed.archived, true);
    assert.equal(executed.verified_readback, true);
    assert.equal(executed.archived_record_count, 30);
    assert.equal(executed.retained_record_count, 5);
    assert.ok(Number(executed.after_bytes) < Number(executed.before_bytes));

    const manifest = JSON.parse(
      await readFile(join(archiveDir, "manifest.json"), "utf-8"),
    ) as JsonObject;
    assert.equal(manifest.schema_version, LOG_COLD_ARCHIVE_MANIFEST_SCHEMA);
    assert.equal(manifest.source_kind, "rollout_event_log");
    const segments = manifest.segments as JsonObject[];
    assert.equal(segments.length, 1);
    const segmentFile = String(segments[0].segment_file);
    const segmentBytes = await readFile(join(archiveDir, segmentFile));
    assert.equal(
      createHash("sha256").update(segmentBytes).digest("hex"),
      segments[0].sha256,
    );

    // receipt_log_snapshot MUST invalidate its old prefix cache and read exact 5 active rows.
    const postSnap = await readReceiptLogSnapshotWithStat(
      rolloutPath,
      ROLLOUT_EVENT_SCHEMA_VERSION,
    );
    assert.equal(postSnap.snapshot?.records.length, 5);
    assert.equal(postSnap.snapshot?.records[0]?.event_id, "evt-30");
    assert.equal(postSnap.snapshot?.records[4]?.event_id, "evt-34");

    // Re-running execute is an idempotent no-op.
    const secondRun = await executeRuntimeLogColdArchive({
      schema_version: LOG_COLD_ARCHIVE_REQUEST_SCHEMA,
      source_kind: "rollout_event_log",
      target_path: rolloutPath,
      archive_dir: archiveDir,
      retain_after_iso: "2026-12-18T00:00:00Z",
      now_iso: "2026-12-25T12:05:00Z",
      retain_min_records: 5,
      execute: true,
    });
    assert.equal(secondRun.executed, false);
    assert.equal(secondRun.archived_record_count, 0);
    assert.equal(secondRun.retained_record_count, 5);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("executeRuntimeLogColdArchive fails closed on symlinks, hard links, corrupt JSON/UTF-8, and unterminated lines without mutation", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-cold-archive-neg-"));
  try {
    const baseReq = {
      schema_version: LOG_COLD_ARCHIVE_REQUEST_SCHEMA,
      source_kind: "run_index",
      retain_after_iso: "2026-12-18T00:00:00Z",
      now_iso: "2026-12-25T12:00:00Z",
      retain_min_records: 1,
      execute: true,
    };

    // 1. Symlink active target
    const realFile = join(root, "real.jsonl");
    const symFile = join(root, "sym.jsonl");
    await writeFile(realFile, toJsonl([makeRunRow(0, "2026-10-01T00:00:00Z")]));
    await symlink(realFile, symFile);
    await assert.rejects(
      () =>
        executeRuntimeLogColdArchive({
          ...baseReq,
          target_path: symFile,
          archive_dir: join(root, "arch-sym"),
        }),
      /symlink/i,
    );

    // 2. Hard-linked active target
    const hardSrc = join(root, "hard-src.jsonl");
    const hardLink = join(root, "hard-link.jsonl");
    await writeFile(hardSrc, toJsonl([makeRunRow(0, "2026-10-01T00:00:00Z")]));
    await link(hardSrc, hardLink);
    await assert.rejects(
      () =>
        executeRuntimeLogColdArchive({
          ...baseReq,
          target_path: hardLink,
          archive_dir: join(root, "arch-hard"),
        }),
      /exclusive regular file/i,
    );

    // 3. Corrupt JSON active log -> fail closed, bytes untouched
    const corruptJson = join(root, "corrupt-json.jsonl");
    const corruptJsonBytes = Buffer.from(
      `${JSON.stringify(makeRunRow(0, "2026-10-01T00:00:00Z"))}\n{broken json\n`,
      "utf-8",
    );
    await writeFile(corruptJson, corruptJsonBytes);
    await assert.rejects(
      () =>
        executeRuntimeLogColdArchive({
          ...baseReq,
          target_path: corruptJson,
          archive_dir: join(root, "arch-cjson"),
        }),
      /not valid JSON/i,
    );
    assert.deepEqual(await readFile(corruptJson), corruptJsonBytes);

    // 4. Invalid UTF-8 bytes -> fail closed, bytes untouched
    const badUtf8 = join(root, "bad-utf8.jsonl");
    const badUtf8Bytes = Buffer.concat([
      Buffer.from(`${JSON.stringify(makeRunRow(0, "2026-10-01T00:00:00Z"))}\n`, "utf-8"),
      Buffer.from([0x7b, 0xff, 0xfe, 0x7d, 0x0a]),
    ]);
    await writeFile(badUtf8, badUtf8Bytes);
    await assert.rejects(
      () =>
        executeRuntimeLogColdArchive({
          ...baseReq,
          target_path: badUtf8,
          archive_dir: join(root, "arch-utf8"),
        }),
      /invalid UTF-8/i,
    );
    assert.deepEqual(await readFile(badUtf8), badUtf8Bytes);

    // 5. Unterminated trailing line -> fail closed, bytes untouched
    const tornFile = join(root, "torn.jsonl");
    const tornBytes = Buffer.from(
      `${JSON.stringify(makeRunRow(0, "2026-10-01T00:00:00Z"))}\n${JSON.stringify(makeRunRow(1, "2026-12-20T00:00:00Z"))}`,
      "utf-8",
    );
    await writeFile(tornFile, tornBytes);
    await assert.rejects(
      () =>
        executeRuntimeLogColdArchive({
          ...baseReq,
          target_path: tornFile,
          archive_dir: join(root, "arch-torn"),
        }),
      /unterminated line/i,
    );
    assert.deepEqual(await readFile(tornFile), tornBytes);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
