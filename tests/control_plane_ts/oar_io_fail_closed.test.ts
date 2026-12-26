import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import {
  existsSync,
  linkSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import {
  createGoalWorkerStateStore,
  GoalWorkerLeaseLostError,
  OAR_GOAL_WORKER_STATE_SCHEMA,
  type GoalWorkerState,
} from "../../loopx/control_plane/oar/goal_worker.ts";
import {
  assertRegularDirectorySync,
  assertSafeRegularTargetSync,
  createExclusiveRegularFileSync,
  openRegularFileReadSync,
  readRegularTextFileSync,
  UnsafeRegularFileError,
} from "../../loopx/control_plane/oar/oar_regular_file_io.ts";
import { verifyDshMaxTokensOverlayApplied } from "../../loopx/control_plane/oar/session_hub.ts";
import { OarSessionSqliteStore } from "../../loopx/control_plane/oar/session_sqlite_store.ts";

function makeFifo(fifoPath: string): boolean {
  if (process.platform === "win32") return false;
  try {
    execFileSync("mkfifo", [fifoPath]);
    return true;
  } catch {
    return false;
  }
}

function sampleState(goalId: string): GoalWorkerState {
  return {
    schemaVersion: OAR_GOAL_WORKER_STATE_SCHEMA,
    goalId,
    runtimeId: "scripted",
    directory: "/tmp",
    agentId: "agent-a",
    registryPath: null,
    availableCapabilities: [],
    nativeSessionId: null,
    startedAt: 1_000,
    turns: 0,
    initialTaskDelivered: false,
    pendingTaskBody: null,
    schedulerToken: "",
    unchangedPolls: 0,
    probeRetryCount: 0,
    paused: false,
    pausedReason: null,
    updatedAt: 1_000,
  };
}

test(
  "oar_regular_file_io rejects symlinks, dangling symlinks, hard links, FIFOs, and oversized files",
  { skip: process.platform === "win32" },
  (t) => {
    const root = mkdtempSync(path.join(tmpdir(), "loopx-oar-io-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));

    const outside = path.join(root, "outside.txt");
    writeFileSync(outside, "sentinel\n");

    const link = path.join(root, "link.txt");
    symlinkSync(outside, link);
    assert.throws(() => openRegularFileReadSync(link), UnsafeRegularFileError);
    assert.throws(() => readRegularTextFileSync(link, { maxBytes: 1024 }), UnsafeRegularFileError);
    assert.throws(() => assertSafeRegularTargetSync(link), UnsafeRegularFileError);
    assert.throws(() => createExclusiveRegularFileSync(link, "clobber"), UnsafeRegularFileError);
    assert.equal(readFileSync(outside, "utf8"), "sentinel\n");

    const danglingTarget = path.join(root, "dangling-target.txt");
    const danglingLink = path.join(root, "dangling-link.txt");
    symlinkSync(danglingTarget, danglingLink);
    assert.throws(() => assertSafeRegularTargetSync(danglingLink), UnsafeRegularFileError);
    assert.throws(() => createExclusiveRegularFileSync(danglingLink, "created"), UnsafeRegularFileError);
    assert.equal(existsSync(danglingTarget), false);

    const hardLink = path.join(root, "hard.txt");
    linkSync(outside, hardLink);
    assert.throws(
      () => readRegularTextFileSync(hardLink, { maxBytes: 1024, requireSingleLink: true }),
      UnsafeRegularFileError,
    );
    assert.throws(
      () => assertSafeRegularTargetSync(hardLink, { requireSingleLink: true }),
      UnsafeRegularFileError,
    );

    const bigFile = path.join(root, "big.txt");
    writeFileSync(bigFile, "x".repeat(256));
    assert.throws(() => readRegularTextFileSync(bigFile, { maxBytes: 64 }), UnsafeRegularFileError);
    assert.equal(readRegularTextFileSync(bigFile, { maxBytes: 512 }), "x".repeat(256));

    const realDir = path.join(root, "real-dir");
    mkdirSync(realDir);
    const linkDir = path.join(root, "link-dir");
    symlinkSync(realDir, linkDir);
    assert.equal(assertRegularDirectorySync(realDir), true);
    assert.equal(assertRegularDirectorySync(path.join(root, "absent-dir")), false);
    assert.throws(() => assertRegularDirectorySync(linkDir), UnsafeRegularFileError);

    const fifo = path.join(root, "pipe");
    if (makeFifo(fifo)) {
      assert.throws(() => openRegularFileReadSync(fifo), UnsafeRegularFileError);
      assert.throws(() => assertSafeRegularTargetSync(fifo), UnsafeRegularFileError);
    }
  },
);

test(
  "OarSessionSqliteStore legacy dual-read fails closed on symlinked session dirs, symlinked files, and FIFOs",
  { skip: process.platform === "win32" },
  (t) => {
    const root = mkdtempSync(path.join(tmpdir(), "loopx-oar-legacy-io-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));

    const dbPath = path.join(root, "sessions.sqlite");
    const legacyRoot = path.join(root, "legacy");
    mkdirSync(legacyRoot, { recursive: true });
    const store = new OarSessionSqliteStore(dbPath);
    t.after(() => store.close());

    const outsideDir = path.join(root, "outside-session");
    mkdirSync(outsideDir, { recursive: true });
    const validMeta = JSON.stringify({
      schema_version: "loopx_chat_session_state_v1",
      session_id: "sym-dir",
      upstream_thread_id: "thread-leaked",
    });
    writeFileSync(path.join(outsideDir, "session.json"), validMeta);
    writeFileSync(path.join(outsideDir, "messages.jsonl"), '{"role":"user","text":"secret"}\n');

    // 1. Symlinked legacy session directory must fail closed for both metadata and dual-read.
    symlinkSync(outsideDir, path.join(legacyRoot, "sym-dir"));
    assert.equal(store.readLegacySessionMetadata("sym-dir", legacyRoot), null);
    assert.equal(
      store.readSessionWithLegacyFallback("sym-dir", { legacyChatSessionsDir: legacyRoot }),
      null,
    );

    // 2. SQLite row pointing to a symlinked legacy directory must fail closed when reading legacy messages.
    store.upsertSession({
      sessionKey: "sqlite-sym-dir",
      runtimeId: "codex",
      nativeSessionId: "native-1",
      cwd: root,
      permissionMode: "read_only",
      legacySessionId: "sym-dir",
    });
    assert.throws(
      () => store.readSessionWithLegacyFallback("sqlite-sym-dir", { legacyChatSessionsDir: legacyRoot }),
      UnsafeRegularFileError,
    );

    // 3. Symlinked session.json must not be read.
    const symMetaDir = path.join(legacyRoot, "sym-meta");
    mkdirSync(symMetaDir, { recursive: true });
    symlinkSync(path.join(outsideDir, "session.json"), path.join(symMetaDir, "session.json"));
    assert.equal(store.readLegacySessionMetadata("sym-meta", legacyRoot), null);

    // 4. Real session.json with symlinked messages.jsonl must fail closed without exfiltrating outside data.
    const symMsgDir = path.join(legacyRoot, "sym-msg");
    mkdirSync(symMsgDir, { recursive: true });
    writeFileSync(path.join(symMsgDir, "session.json"), validMeta);
    symlinkSync(path.join(outsideDir, "messages.jsonl"), path.join(symMsgDir, "messages.jsonl"));
    assert.throws(
      () => store.readSessionWithLegacyFallback("sym-msg", { legacyChatSessionsDir: legacyRoot }),
      UnsafeRegularFileError,
    );

    // 5. FIFO at session.json or messages.jsonl must fail closed immediately without blocking.
    const fifoDir = path.join(legacyRoot, "fifo-session");
    mkdirSync(fifoDir, { recursive: true });
    const fifoMeta = path.join(fifoDir, "session.json");
    if (makeFifo(fifoMeta)) {
      assert.equal(store.readLegacySessionMetadata("fifo-session", legacyRoot), null);
      rmSync(fifoMeta);
      writeFileSync(fifoMeta, validMeta);
      const fifoMsg = path.join(fifoDir, "messages.jsonl");
      if (makeFifo(fifoMsg)) {
        assert.throws(
          () => store.readSessionWithLegacyFallback("fifo-session", { legacyChatSessionsDir: legacyRoot }),
          UnsafeRegularFileError,
        );
      }
    }
  },
);

test(
  "createGoalWorkerStateStore fails closed on symlinked, hard-linked, and FIFO state and lease lock files",
  { skip: process.platform === "win32" },
  async (t) => {
    const root = mkdtempSync(path.join(tmpdir(), "loopx-oar-gw-io-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));
    const stateDir = path.join(root, "state");
    mkdirSync(stateDir, { recursive: true });
    const store = createGoalWorkerStateStore({ root: stateDir });

    // Discover exact state/lock filenames using a normal write + acquire first.
    const controlId = "goal-control";
    await store.write(controlId, sampleState(controlId));
    assert.equal((await store.read(controlId))?.goalId, controlId);
    assert.equal((await store.acquireLease(controlId, "owner-1")).acquired, true);
    await store.refreshLease(controlId, "owner-1");
    await store.releaseLease(controlId, "owner-1");

    // Derive exact filenames for an adversarial goal via one round-trip, then remove files.
    const goalId = "goal-adversarial";
    await store.write(goalId, sampleState(goalId));
    await store.acquireLease(goalId, "owner-1");
    const files = (await import("node:fs")).readdirSync(stateDir);
    const stateFile = path.join(stateDir, files.find((f) => f.includes(goalId) && !f.endsWith(".lock.json"))!);
    const lockFile = path.join(stateDir, files.find((f) => f.includes(goalId) && f.endsWith(".lock.json"))!);
    rmSync(stateFile);
    rmSync(lockFile);

    const outsideState = path.join(root, "outside-state.json");
    writeFileSync(outsideState, JSON.stringify(sampleState(goalId)));
    const outsideLock = path.join(root, "outside-lock.json");
    writeFileSync(outsideLock, JSON.stringify({ goalId, pid: process.pid, ownerId: "owner-1", acquiredAt: 1, heartbeatAt: 1 }));

    // Symlinked state file -> read & write fail closed without touching outside target.
    symlinkSync(outsideState, stateFile);
    await assert.rejects(() => store.read(goalId), UnsafeRegularFileError);
    await assert.rejects(() => store.write(goalId, sampleState(goalId)), UnsafeRegularFileError);
    assert.equal(JSON.parse(readFileSync(outsideState, "utf8")).updatedAt, 1_000);
    rmSync(stateFile);

    // Hard-linked state file -> read & write fail closed.
    linkSync(outsideState, stateFile);
    await assert.rejects(() => store.read(goalId), UnsafeRegularFileError);
    await assert.rejects(() => store.write(goalId, sampleState(goalId)), UnsafeRegularFileError);
    rmSync(stateFile);

    // Symlinked lock file -> acquireLease must NOT treat as stale/overwrite; refreshLease & releaseLease fail closed.
    symlinkSync(outsideLock, lockFile);
    await assert.rejects(() => store.acquireLease(goalId, "owner-2"), UnsafeRegularFileError);
    await assert.rejects(() => store.refreshLease(goalId, "owner-1"), GoalWorkerLeaseLostError);
    await assert.rejects(() => store.releaseLease(goalId, "owner-1"), UnsafeRegularFileError);
    assert.equal(JSON.parse(readFileSync(outsideLock, "utf8")).ownerId, "owner-1");
    rmSync(lockFile);

    // Dangling symlink lock file -> acquireLease must NOT create external target.
    const danglingLockTarget = path.join(root, "dangling-lock-target.json");
    symlinkSync(danglingLockTarget, lockFile);
    await assert.rejects(() => store.acquireLease(goalId, "owner-2"), UnsafeRegularFileError);
    assert.equal(existsSync(danglingLockTarget), false);
    rmSync(lockFile);

    // Hard-linked lock file -> acquireLease & releaseLease fail closed.
    linkSync(outsideLock, lockFile);
    await assert.rejects(() => store.acquireLease(goalId, "owner-2"), UnsafeRegularFileError);
    await assert.rejects(() => store.releaseLease(goalId, "owner-1"), UnsafeRegularFileError);
    assert.equal(JSON.parse(readFileSync(outsideLock, "utf8")).ownerId, "owner-1");
    rmSync(lockFile);

    // FIFO lock file -> fails closed immediately without hanging.
    if (makeFifo(lockFile)) {
      await assert.rejects(() => store.acquireLease(goalId, "owner-2"), UnsafeRegularFileError);
      await assert.rejects(() => store.refreshLease(goalId, "owner-1"), GoalWorkerLeaseLostError);
      await assert.rejects(() => store.releaseLease(goalId, "owner-1"), UnsafeRegularFileError);
      rmSync(lockFile);
    }

    // Corrupt regular lock file is still reclaimed as stale (existing behavior preserved).
    writeFileSync(lockFile, "{not-valid-json");
    assert.equal((await store.acquireLease(goalId, "owner-reclaimed")).acquired, true);
    await store.releaseLease(goalId, "owner-reclaimed");
  },
);

test(
  "verifyDshMaxTokensOverlayApplied rejects symlinked, hard-linked, and FIFO marker files",
  { skip: process.platform === "win32" },
  (t) => {
    const root = mkdtempSync(path.join(tmpdir(), "loopx-oar-dsh-overlay-"));
    t.after(() => rmSync(root, { recursive: true, force: true }));

    const realMarker = path.join(root, "real-applied.ok");
    writeFileSync(realMarker, "4096\n");
    verifyDshMaxTokensOverlayApplied(
      { wrapperCommand: "/bin/true", appliedPath: realMarker, cleanup: () => {} },
      4096,
    );

    const symlinkMarker = path.join(root, "symlink-applied.ok");
    symlinkSync(realMarker, symlinkMarker);
    assert.throws(
      () =>
        verifyDshMaxTokensOverlayApplied(
          { wrapperCommand: "/bin/true", appliedPath: symlinkMarker, cleanup: () => {} },
          4096,
        ),
      /maxTokens/,
    );

    const hardMarker = path.join(root, "hard-applied.ok");
    linkSync(realMarker, hardMarker);
    assert.throws(
      () =>
        verifyDshMaxTokensOverlayApplied(
          { wrapperCommand: "/bin/true", appliedPath: hardMarker, cleanup: () => {} },
          4096,
        ),
      /maxTokens/,
    );

    const fifoMarker = path.join(root, "fifo-applied.ok");
    if (makeFifo(fifoMarker)) {
      assert.throws(
        () =>
          verifyDshMaxTokensOverlayApplied(
            { wrapperCommand: "/bin/true", appliedPath: fifoMarker, cleanup: () => {} },
            4096,
          ),
        /maxTokens/,
      );
    }
  },
);
