import assert from "node:assert/strict";
import { renameSync } from "node:fs";
import { mkdtemp, rename, rm } from "node:fs/promises";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { setTimeout as sleep } from "node:timers/promises";

import {
  acquireSqliteAuthorityHandle,
  closeAllSqliteAuthorityHandles,
  closeSqliteAuthorityHandles,
  configureSqliteAuthorityPool,
  resetSqliteAuthorityPool,
  sqliteAuthorityPoolStats,
} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { authorityStoreCommitFixture } from "./authority_store_conformance.ts";

async function tempDir(t: test.TestContext, prefix = "sqlite-pool-"): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), prefix));
  t.after(async () => {
    resetSqliteAuthorityPool();
    await rm(dir, { recursive: true, force: true });
  });
  return dir;
}

test("existing v2 store executes single write transaction and skips redundant WAL switches", async t => {
  const dir = await tempDir(t);
  const store = new SqliteAuthorityStore(dir, "single-tx-goal");
  const seeded = await store.commitAuthority(authorityStoreCommitFixture(null, "seed", 1, 1));
  assert.equal(seeded.status, "applied");
  if (seeded.status !== "applied") return;

  const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite");
  const originalExec = DatabaseSync.prototype.exec;
  const seenSql: string[] = [];
  DatabaseSync.prototype.exec = function(this: import("node:sqlite").DatabaseSync, sql: string) {
    seenSql.push(sql);
    return originalExec.call(this, sql);
  };
  try {
    const second = await store.commitAuthority(
      authorityStoreCommitFixture(seeded.provider_revision, "op-2", 2, 2),
    );
    assert.equal(second.status, "applied");
    const begins = seenSql.filter(s => s === "BEGIN IMMEDIATE").length;
    const commits = seenSql.filter(s => s === "COMMIT").length;
    const walSwitches = seenSql.filter(s => /PRAGMA\s+journal_mode\s*=\s*WAL/i.test(s)).length;
    assert.equal(begins, 1, `expected 1 BEGIN IMMEDIATE, saw ${begins}`);
    assert.equal(commits, 1, `expected 1 COMMIT, saw ${commits}`);
    assert.equal(walSwitches, 0, `expected 0 WAL switches on existing WAL store, saw ${walSwitches}`);

    seenSql.length = 0;
    const id = await store.storeIdentity();
    assert.equal(id.status, "available");
    assert.equal(seenSql.filter(s => s === "COMMIT").length, 0);
    assert.equal(seenSql.filter(s => s === "ROLLBACK").length, 1);

    seenSql.length = 0;
    const checkpoint = await store.withCheckpointHead((head) => ({ cursor: head.cursor }));
    assert.equal(checkpoint.cursor, "2");
    assert.equal(seenSql.filter(s => s === "BEGIN IMMEDIATE").length, 1);
    assert.equal(seenSql.filter(s => s === "COMMIT").length, 0);
    assert.equal(seenSql.filter(s => s === "ROLLBACK").length, 1);
  } finally {
    DatabaseSync.prototype.exec = originalExec;
  }
});

test("ensureWalMode switches a delete-mode v2 store back to WAL", async t => {
  const dir = await tempDir(t);
  const store = new SqliteAuthorityStore(dir, "delete-mode-goal");
  const seeded = await store.commitAuthority(authorityStoreCommitFixture(null, "seed", 1, 1));
  assert.equal(seeded.status, "applied");
  if (seeded.status !== "applied") return;

  const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite");
  const raw = new DatabaseSync(store.path);
  try {
    raw.exec("PRAGMA journal_mode = DELETE;");
    assert.equal(String(raw.prepare("PRAGMA journal_mode").get()?.journal_mode).toLowerCase(), "delete");
  } finally {
    raw.close();
  }

  const next = await store.commitAuthority(
    authorityStoreCommitFixture(seeded.provider_revision, "after-delete-mode", 2, 2),
  );
  assert.equal(next.status, "applied");

  const verify = new DatabaseSync(store.path, { readOnly: true });
  try {
    assert.equal(String(verify.prepare("PRAGMA journal_mode").get()?.journal_mode).toLowerCase(), "wal");
  } finally {
    verify.close();
  }
});

test("conflicting first commit on uninitialized store still leaves valid empty v2 store", async t => {
  const dir = await tempDir(t);
  const store = new SqliteAuthorityStore(dir, "fresh-conflict-goal");
  const stale = `sqlite:${"a".repeat(32)}:1`;
  const conflict = await store.commitAuthority(authorityStoreCommitFixture(stale, "conflict-first", 1, 1));
  assert.equal(conflict.status, "conflict");
  if (conflict.status === "conflict") {
    assert.equal(conflict.conflict_kind, "provider_revision_mismatch");
    assert.equal(conflict.current_provider_revision, null);
    assert.equal(conflict.current_cursor, null);
  }
  const loaded = await store.loadAuthority();
  assert.deepEqual(loaded, { status: "missing" });
  const applied = await store.commitAuthority(authorityStoreCommitFixture(null, "first-real", 1, 1));
  assert.equal(applied.status, "applied");
});

test("pooled handles reuse rw/ro connections across reads and writes without blocking external writers", async t => {
  const dir = await tempDir(t);
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 16, idleTtlMs: 30_000 });

  const store = new SqliteAuthorityStore(dir, "pooled-goal");
  const reader = new SqliteAuthorityStore(dir, "pooled-goal", { existingOnly: true });
  let rev: string | null = null;
  for (let i = 1; i <= 10; i++) {
    const res = await store.commitAuthority(authorityStoreCommitFixture(rev, `op-${i}`, i, i));
    assert.equal(res.status, "applied");
    if (res.status !== "applied") return;
    rev = res.provider_revision;
  }
  for (let i = 0; i < 5; i++) {
    const snap = await reader.readAuthoritySnapshot!();
    assert.equal(snap.identity.status, "available");
    assert.equal(snap.authority.status, "loaded");
    if (snap.authority.status === "loaded") assert.equal(snap.authority.cursor, "10");
  }
  assert.equal((await store.loadAuthority()).status, "loaded");
  assert.equal((await store.readReceipt("op-5")).status, "found");
  assert.equal((await store.scanCommitted(null, 5)).status, "page");
  assert.equal((await store.verifyAuthorityHistory()).status, "verified");
  assert.equal((await store.boundedProfile()).status, "available");

  const stats = sqliteAuthorityPoolStats();
  assert.equal(stats.enabled, true);
  assert.equal(stats.misses, 2, "only 1 rw + 1 ro handle should be opened");
  assert.ok(stats.hits >= 18, `expected >=18 pool hits, got ${stats.hits}`);
  assert.equal(stats.idleCount, 2);

  // An external contender must not be blocked by idle pooled handles.
  const contender = new SqliteAuthorityStore(dir, "pooled-goal");
  const next = await contender.commitAuthority(authorityStoreCommitFixture(rev, "op-11", 11, 11));
  assert.equal(next.status, "applied");
  const refreshed = await reader.loadAuthority();
  assert.equal(refreshed.status, "loaded");
  if (refreshed.status === "loaded") assert.equal(refreshed.cursor, "11");
});

test("pooled handles detect atomic file replacement and deletion via inode check", async t => {
  const dirA = await tempDir(t, "sqlite-pool-a-");
  const dirB = await tempDir(t, "sqlite-pool-b-");
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 16, idleTtlMs: 30_000 });

  const storeA = new SqliteAuthorityStore(dirA, "swap-goal");
  const storeB = new SqliteAuthorityStore(dirB, "swap-goal");
  const commitA = await storeA.commitAuthority(authorityStoreCommitFixture(null, "op-a", 1, 1));
  const commitB = await storeB.commitAuthority(authorityStoreCommitFixture(null, "op-b", 2, 2));
  assert.equal(commitA.status, "applied");
  assert.equal(commitB.status, "applied");

  const idA = await storeA.storeIdentity();
  const idB = await storeB.storeIdentity();
  assert.equal(idA.status, "available");
  assert.equal(idB.status, "available");
  if (idA.status !== "available" || idB.status !== "available") return;
  assert.notEqual(idA.store_identity, idB.store_identity);

  // Warm the read-only handle for storeA.
  const readerA = new SqliteAuthorityStore(dirA, "swap-goal", { existingOnly: true });
  const before = await readerA.readAuthoritySnapshot!();
  assert.equal(before.identity.status, "available");
  if (before.identity.status === "available") assert.equal(before.identity.store_identity, idA.store_identity);

  // Close storeB's handle so its WAL checkpoints into the main DB file before atomic rename.
  closeSqliteAuthorityHandles(storeB.path);
  await rm(`${storeA.path}-wal`, { force: true });
  await rm(`${storeA.path}-shm`, { force: true });
  await rename(storeB.path, storeA.path);

  // Without explicit pool invalidation, inode mismatch must evict stale handle and read storeB.
  const after = await readerA.readAuthoritySnapshot!();
  assert.equal(after.identity.status, "available");
  if (after.identity.status === "available") {
    assert.equal(after.identity.store_identity, idB.store_identity);
  }
  const afterId = await storeA.storeIdentity();
  assert.equal(afterId.status, "available");
  if (afterId.status === "available") {
    assert.equal(afterId.store_identity, idB.store_identity);
  }

  // Deleting the backing file must immediately report missing instead of serving stale inode.
  await rm(storeA.path, { force: true });
  await rm(`${storeA.path}-wal`, { force: true });
  await rm(`${storeA.path}-shm`, { force: true });
  assert.deepEqual(await readerA.loadAuthority(), { status: "missing" });
});

test("a fresh pool handle without a known pre-open inode is never cached", async t => {
  const dir = await tempDir(t);
  const file = join(dir, "new.sqlite");
  const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite");
  configureSqliteAuthorityPool({ enabled: true });
  const first = acquireSqliteAuthorityHandle(file, "rw", () => new DatabaseSync(file))!;
  first.db.exec("CREATE TABLE sample (value TEXT)");
  first.release(true);
  assert.equal(sqliteAuthorityPoolStats().idleCount, 0);

  const second = acquireSqliteAuthorityHandle(file, "rw", () => new DatabaseSync(file))!;
  second.release(true);
  assert.equal(sqliteAuthorityPoolStats().idleCount, 1);
});

for (const reuse of [false, true]) {
  test(`pool discards a ${reuse ? "reused" : "fresh"} handle when its file is replaced before release`, async t => {
    const dir = await tempDir(t);
    const path = join(dir, "live.sqlite");
    const replacement = join(dir, "replacement.sqlite");
    const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite");
    for (const [file, value] of [[path, "old"], [replacement, "replacement"]] as const) {
      const db = new DatabaseSync(file);
      try {
        db.exec("CREATE TABLE sample (value TEXT)");
        db.prepare("INSERT INTO sample VALUES (?)").run(value);
      } finally { db.close(); }
    }
    configureSqliteAuthorityPool({ enabled: true });
    const acquire = () => acquireSqliteAuthorityHandle(path, "ro",
      () => new DatabaseSync(path, { readOnly: true }))!;
    if (reuse) acquire().release(true);
    const borrowed = acquire();
    assert.equal(borrowed.reused, reuse);
    assert.equal(borrowed.db.prepare("SELECT value FROM sample").get()?.value, "old");
    await rename(replacement, path);
    borrowed.release(true);

    const next = acquire();
    try {
      assert.equal(next.reused, false, "a replaced inode must never be relabeled as the live file");
      assert.equal(next.db.prepare("SELECT value FROM sample").get()?.value, "replacement");
    } finally { next.release(true); }
  });
}

test("authority reads reopen a replacement installed between rollback and pool release", async t => {
  const dir = await tempDir(t);
  const live = join(dir, "live"), replacement = join(dir, "replacement");
  const oldStore = new SqliteAuthorityStore(live, "read-replacement");
  const newStore = new SqliteAuthorityStore(replacement, "read-replacement");
  const oldCommit = await oldStore.commitAuthority(authorityStoreCommitFixture(null, "old", 1, 1));
  const newCommit = await newStore.commitAuthority(authorityStoreCommitFixture(null, "new", 2, 2));
  assert.equal(oldCommit.status, "applied");
  assert.equal(newCommit.status, "applied");
  if (oldCommit.status !== "applied" || newCommit.status !== "applied") return;
  configureSqliteAuthorityPool({ enabled: true });
  const reader = new SqliteAuthorityStore(live, "read-replacement", { existingOnly: true });
  const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite");
  const originalExec = DatabaseSync.prototype.exec;
  let replaced = false;
  // Inject a filesystem replacement after the read transaction has ended;
  // no concurrent live transaction or fabricated database result is needed.
  DatabaseSync.prototype.exec = function(this: import("node:sqlite").DatabaseSync, sql: string) {
    const result = originalExec.call(this, sql);
    if (sql === "ROLLBACK" && !replaced) {
      renameSync(live, join(dir, "retired"));
      renameSync(replacement, live);
      replaced = true;
    }
    return result;
  };
  try {
    const before = await reader.loadAuthority();
    assert.equal(before.status, "loaded");
    if (before.status === "loaded") assert.equal(before.provider_revision, oldCommit.provider_revision);
  } finally { DatabaseSync.prototype.exec = originalExec; }
  assert.equal(replaced, true);
  const after = await reader.loadAuthority();
  assert.equal(after.status, "loaded");
  if (after.status === "loaded") assert.equal(after.provider_revision, newCommit.provider_revision);
});

test("pool evicts poisoned handles on protocol error, enforces LRU/TTL, and drains by prefix", async t => {
  const dir1 = await tempDir(t, "sqlite-pool-p1-");
  const dir2 = await tempDir(t, "sqlite-pool-p2-");
  resetSqliteAuthorityPool();
  configureSqliteAuthorityPool({ enabled: true, maxEntries: 2, idleTtlMs: 80 });

  const s1 = new SqliteAuthorityStore(dir1, "g1");
  const s2 = new SqliteAuthorityStore(dir2, "g2");
  assert.equal((await s1.commitAuthority(authorityStoreCommitFixture(null, "a1", 1, 1))).status, "applied");
  assert.equal((await s2.commitAuthority(authorityStoreCommitFixture(null, "b1", 1, 1))).status, "applied");
  assert.equal(sqliteAuthorityPoolStats().idleCount, 2);

  // Opening a 3rd entry (ro on s1) evicts the oldest entry (rw on s1) to respect maxEntries=2.
  assert.equal((await s1.loadAuthority()).status, "loaded");
  assert.equal(sqliteAuthorityPoolStats().idleCount, 2);
  assert.ok(sqliteAuthorityPoolStats().evictions >= 1);

  // Prefix invalidation closes only handles inside dir2.
  const closedDir2 = closeSqliteAuthorityHandles(dirname(s2.path));
  assert.equal(closedDir2, 1);
  assert.equal(sqliteAuthorityPoolStats().idleCount, 1);

  // Protocol failure on wrong expectedIdentity must evict handle rather than retaining it.
  const bad = new SqliteAuthorityStore(dir1, "g1", {
    existingOnly: true,
    expectedIdentity: `sqlite:${"0".repeat(32)}`,
  });
  const failed = await bad.loadAuthority();
  assert.equal(failed.status, "failed");
  assert.equal(sqliteAuthorityPoolStats().idleCount, 0);

  // Idle TTL closes handles automatically.
  assert.equal((await s1.loadAuthority()).status, "loaded");
  assert.equal(sqliteAuthorityPoolStats().idleCount, 1);
  await sleep(150);
  assert.equal(sqliteAuthorityPoolStats().idleCount, 0);
  assert.equal(closeAllSqliteAuthorityHandles(), 0);
});

test("SQLite waits for a writer without blocking its release or yielding a live transaction", async t => {
  const store = new SqliteAuthorityStore(await tempDir(t), "busy-goal");
  const seed = await store.commitAuthority(authorityStoreCommitFixture(null, "seed", 1, 1));
  assert.equal(seed.status, "applied");
  const { DatabaseSync } = createRequire(import.meta.url)("node:sqlite");
  const holder = new DatabaseSync(store.path);
  try {
    holder.exec("PRAGMA busy_timeout = 0; BEGIN IMMEDIATE");
    const pending = store.commitAuthority(authorityStoreCommitFixture(seed.provider_revision, "wait", 2, 2));
    // A synchronous busy wait cannot service this release on the same event loop.
    await sleep(0);
    holder.exec("ROLLBACK");
    const committed = await pending;
    assert.equal(committed.status, "applied");
    const next = store.commitAuthority(authorityStoreCommitFixture(committed.provider_revision, "next", 3, 3));
    // Uncontended BEGIN through COMMIT must stay in the same synchronous section.
    holder.exec("BEGIN IMMEDIATE");
    holder.exec("ROLLBACK");
    assert.equal((await next).status, "applied");
    const loaded = await store.loadAuthority();
    assert.equal(loaded.status, "loaded");
    assert.equal(loaded.cursor, "3");
  } finally {
    holder.close();
  }
});
