import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {linkSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {DatabaseSync} from "node:sqlite";
import test from "node:test";
import {readCollaborationInbox} from "../../loopx/control_plane/collaboration/inbox_read.ts";
import {withPeerMailbox} from "../../loopx/control_plane/collaboration/inbox_sqlite_reader.ts";
import {SqliteHardeningError} from "../../loopx/control_plane/coordination/sqlite_file_hardening.ts";

const IS_WINDOWS = process.platform === "win32";

function hashId(label: string): string {
  return createHash("sha256").update(label).digest("hex");
}

function storageHash(obj: Record<string, unknown>): string {
  const keys = Object.keys(obj).sort();
  const encoded = `{${keys.map(k => `${JSON.stringify(k)}: ${JSON.stringify(obj[k])}`).join(", ")}}`;
  return createHash("sha256").update(encoded).digest("hex");
}

test("inbox_read fails closed on symlinked, dangling, hard-linked records and symlinked owned dirs", {skip: IS_WINDOWS}, async () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-collab-inbox-io-"));
  try {
    const runtime = join(dir, "runtime");
    const mc = join(runtime, ".local", "manager-context");
    const goalId = "goal-io";
    const agentId = "agent-io";
    const scopeHash = storageHash({agent_id: agentId, goal_id: goalId});
    const entriesDir = join(mc, "entries", scopeHash);
    const readsDir = join(mc, "reads");
    const decisionsDir = join(mc, "decisions");
    mkdirSync(entriesDir, {recursive: true});
    mkdirSync(readsDir, {recursive: true});
    mkdirSync(decisionsDir, {recursive: true});

    const scope = {profile_id: null, caller_goal_ref: null, current_goal_ref: null};
    const reqId = hashId("req-hardlink");
    const validRecord = {
      schema_version: "loopx_manager_context_entry_v1",
      request_id: reqId,
      goal_id: goalId,
      agent_id: agentId,
      source_id: "src-1",
      message: "hello",
      created_at: "2026-12-26T00:00:00Z",
    };

    const call = (operation: string, extra: Record<string, unknown> = {}) => readCollaborationInbox({
      operation,
      runtime_root: runtime,
      goal_id: goalId,
      agent_id: agentId,
      scope,
      observed_at: "2026-12-26T00:00:01Z",
      read_command: "loopx manager-inbox read",
      ...extra,
    });

    // 1. Live symlink entry fails closed on named read
    const outsideEntry = join(dir, "outside-entry.json");
    writeFileSync(outsideEntry, JSON.stringify(validRecord), "utf8");
    const entryFile = join(entriesDir, `${reqId}.json`);
    symlinkSync(outsideEntry, entryFile);

    await assert.rejects(
      () => call("receiver_read", {request_id: reqId}),
      /ELOOP|invalid manager context record/i,
    );

    // 2. Hard-linked entry fails closed on named read
    rmSync(entryFile);
    linkSync(outsideEntry, entryFile);
    await assert.rejects(
      () => call("receiver_read", {request_id: reqId}),
      /invalid manager context record/i,
    );

    // 3. Regular entry works, and record_read refuses to overwrite a dangling symlink at reads/<id>.json
    rmSync(entryFile);
    writeFileSync(entryFile, JSON.stringify(validRecord), "utf8");
    const okRead = await call("receiver_read", {request_id: reqId});
    const page = okRead.result as Record<string, unknown>;
    assert.equal(page.ok, true);
    assert.equal((page.items as unknown[]).length, 1);

    const readFile = join(readsDir, `${reqId}.json`);
    rmSync(readFile, {force: true});
    symlinkSync(join(dir, "missing-read-target.json"), readFile);
    await assert.rejects(
      () => call("record_read", {items: [validRecord], deliveries: []}),
      /invalid manager context record/i,
    );

    // 4. Symlinked entries/<scope> directory fails closed
    rmSync(readFile);
    rmSync(entriesDir, {recursive: true, force: true});
    const externalEntries = join(dir, "external-entries");
    mkdirSync(externalEntries, {recursive: true});
    writeFileSync(join(externalEntries, `${reqId}.json`), JSON.stringify(validRecord), "utf8");
    symlinkSync(externalEntries, entriesDir);
    await assert.rejects(
      () => call("pending"),
      /invalid manager context directory/i,
    );
  } finally {
    rmSync(dir, {recursive: true, force: true});
  }
});

test("inbox_sqlite_reader fails closed on hard-linked DB/sidecars, tampered marker, and symlinked root", {skip: IS_WINDOWS}, async () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-collab-sqlite-io-"));
  try {
    const runtime = join(dir, "runtime");
    const mc = join(runtime, ".local", "manager-context");
    const mailboxDir = join(mc, "peer-mailbox-v1");
    mkdirSync(mailboxDir, {recursive: true});
    const dbPath = join(mailboxDir, "messages.sqlite3");
    const db = new DatabaseSync(dbPath);
    db.exec("CREATE TABLE t(x INTEGER);");
    db.close();
    const markerPath = join(mc, "peer-mailbox-v1.initialized");
    writeFileSync(markerPath, "SQLite peer mailbox initialized\n", "utf8");

    // 1. Valid regular single-link DB opens cleanly
    const ok = await withPeerMailbox(mc, false, async () => "ok");
    assert.equal(ok, "ok");

    // 2. Hard-linked DB fails closed with EMLINK
    const dbHard = join(dir, "db-hardlink.sqlite3");
    linkSync(dbPath, dbHard);
    await assert.rejects(
      () => withPeerMailbox(mc, false, async () => "nope"),
      (err: unknown) => err instanceof SqliteHardeningError && err.code === "EMLINK",
    );
    rmSync(dbHard);

    // 3. Hard-linked -wal sidecar fails closed with EMLINK
    const walSrc = join(dir, "outside.wal");
    writeFileSync(walSrc, "", "utf8");
    const walPath = `${dbPath}-wal`;
    linkSync(walSrc, walPath);
    await assert.rejects(
      () => withPeerMailbox(mc, false, async () => "nope"),
      (err: unknown) => err instanceof SqliteHardeningError && err.code === "EMLINK",
    );
    rmSync(walPath);

    // 4. Symlinked initialized marker fails closed with ELOOP
    rmSync(markerPath);
    symlinkSync(join(dir, "dangling-marker"), markerPath);
    await assert.rejects(
      () => withPeerMailbox(mc, false, async () => "nope"),
      (err: unknown) => err instanceof SqliteHardeningError && err.code === "ELOOP",
    );
    rmSync(markerPath);
    writeFileSync(markerPath, "SQLite peer mailbox initialized\n", "utf8");

    // 5. Symlinked .local/manager-context root fails closed with ELOOP
    const runtime2 = join(dir, "runtime2");
    mkdirSync(join(runtime2, ".local"), {recursive: true});
    symlinkSync(mc, join(runtime2, ".local", "manager-context"));
    await assert.rejects(
      () => withPeerMailbox(join(runtime2, ".local", "manager-context"), false, async () => "nope"),
      (err: unknown) => err instanceof SqliteHardeningError && err.code === "ELOOP",
    );
  } finally {
    rmSync(dir, {recursive: true, force: true});
  }
});
