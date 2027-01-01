import assert from "node:assert/strict";
import { appendFile, copyFile, link, mkdir, mkdtemp, open, rename, rm, stat, symlink, utimes, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import fs from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  DEFAULT_MAX_RETAINED_BYTES,
  DEFAULT_MAX_RETAINED_LOGS,
  isDeeplyFrozenReceiptLogRecords,
  readReceiptLogSnapshot as read,
  readReceiptLogSnapshotWithStat as readWithStat,
  statReceiptLog,
} from "../../loopx/control_plane/runtime/receipt_log_snapshot.ts";

function deferred(): { promise: Promise<void>; resolve: () => void } {
  let resolve!: () => void;
  const promise = new Promise<void>((res) => { resolve = res; });
  return { promise, resolve };
}

async function fixture(run: (path: string) => Promise<void>): Promise<void> {
  const root = await mkdtemp(join(tmpdir(), "loopx-receipt-history-"));
  try { await run(join(root, "history.jsonl")); }
  finally { await rm(root, {recursive: true, force: true}); }
}

test("overlapping reads share only identical bytes and decoding rules", { timeout: 15000 }, async (t) => {
  const originalOpen = fs.open;
  for (const scenario of ["identical", "rewritten tail", "different schema"]) {
    await fixture(async (path) => {
      // A complete row large enough to yield during decoding, then a torn tail.
      const prefix = JSON.stringify({ schema_version: "v0", pad: "x".repeat(1024 * 1024) }) + "\n";
      const tail = (id: string) => JSON.stringify({ schema_version: "v0", id });
      await writeFile(path, prefix + tail("a"));
      const firstRead = deferred();
      const bothRead = deferred();
      let reads = 0;
      // Release both readers after the real descriptor closes. A barrier at
      // readFile can still let one decode finish while the other awaits close.
      const hook = t.mock.method(fs, "open", async (...args: Parameters<typeof originalOpen>) => {
        const handle = await originalOpen(...args);
        if (args[0] !== path) return handle;
        const close = handle.close.bind(handle);
        handle.close = async () => {
          await close();
          if (++reads === 1) firstRead.resolve();
          else bothRead.resolve();
          await bothRead.promise;
        };
        return handle;
      });
      syncBuiltinESMExports();
      try {
        const a = read(path, "v0");
        await firstRead.promise;
        if (scenario === "rewritten tail") await writeFile(path, prefix + tail("b"));
        const b = read(path, scenario === "different schema" ? "v1" : "v0");
        const [first, second] = await Promise.all([a, b]);
        assert.equal(reads, 2);
        assert.equal(first!.records[1].id, "a");
        assert.equal(first!.unterminatedRecordLine, 2);
        if (scenario === "identical") {
          assert.equal(first!.records[1], second!.records[1]);
          const later = (await read(path, "v0"))!;
          assert.notEqual(later.records[1], first!.records[1]);
          assert.deepEqual(later.records[1], first!.records[1]);
        } else if (scenario === "rewritten tail") {
          assert.equal(second!.records[1].id, "b");
          assert.equal(second!.unterminatedRecordLine, 2);
        } else {
          assert.deepEqual(second!.records, []);
          assert.equal(second!.firstErrorLine, 1);
        }
      } finally {
        bothRead.resolve();
        hook.mock.restore();
        syncBuiltinESMExports();
      }
    });
  }
});

test("fresh disk bytes own reuse: append retains old records without changing old snapshots", async () => {
  await fixture(async (path) => {
    await writeFile(path, '{"turn":"old","nested":{"value":1}}\n');
    const before = (await read(path))!;
    const again = (await read(path))!;
    assert.equal(again.records, before.records);
    assert.throws(() => { before.records[0].turn = "poison"; }, TypeError);
    assert.throws(() => { (before.records[0].nested as {value: number}).value = 2; }, TypeError);
    await appendFile(path, '{"turn":"new"}\n');
    const after = (await read(path))!;
    assert.deepEqual(after.records.map((r) => r.turn), ["old", "new"]);
    assert.equal(after.records[0], before.records[0]);
    assert.equal(before.records.length, 1);
    assert.equal(after.firstErrorLine, null);
  });
});

test("same-size rewrite with restored mtime cannot hide a changed old receipt", async () => {
  await fixture(async (path) => {
    await writeFile(path, '{"binding":"aaa"}\n');
    const metadata = await stat(path);
    await read(path);
    await writeFile(path, '{"binding":"bbb"}\n');
    await utimes(path, metadata.atime, metadata.mtime);
    assert.deepEqual((await read(path))!.records, [{binding: "bbb"}]);
    // Growth is not proof of append-only history either.
    await writeFile(path, '{"binding":"ccc"}\n{"later":true}\n');
    assert.deepEqual((await read(path))!.records, [{binding: "ccc"}, {later: true}]);
  });
});

test("truncation, replacement, deletion and recreation discard stale facts", async () => {
  await fixture(async (path) => {
    await writeFile(path, '{"old":true}\n{"old":2}\n');
    await read(path);
    await writeFile(path, "");
    assert.deepEqual((await read(path))!.records, []);
    await writeFile(path + ".next", '{"replacement":true}\n');
    await rename(path + ".next", path);
    assert.deepEqual((await read(path))!.records, [{replacement: true}]);
    await rm(path);
    assert.equal(await read(path), null);
    await writeFile(path, '{"recreated":true}\n');
    assert.deepEqual((await read(path))!.records, [{recreated: true}]);
  });
});

test("unfinished JSON and split UTF-8 tails are reparsed when completed", async () => {
  await fixture(async (path) => {
    const full = Buffer.from('{"label":"界"}\n');
    const split = full.indexOf(Buffer.from("界")) + 1;
    await writeFile(path, full.subarray(0, split));
    assert.equal((await read(path))!.firstErrorLine, 1);
    await appendFile(path, full.subarray(split));
    assert.deepEqual(await read(path).then((s) => s!.records), [{label: "界"}]);
    assert.equal((await read(path))!.firstErrorLine, null);
    await appendFile(path, '{"last":1}');
    const unterminated = (await read(path))!;
    assert.equal(unterminated.records.length, 2);
    await appendFile(path, 'broken\n');
    const malformed = (await read(path))!;
    assert.equal(malformed.records.length, 1);
    assert.equal(malformed.firstErrorLine, 2);
    assert.equal(unterminated.records.length, 2);
  });
});

test("schema, malformed line numbers and tolerant valid rows survive reuse", async () => {
  await fixture(async (path) => {
    await writeFile(path, '\r\n {"schema_version":"v1"}\r\n[]\n{"schema_version":"v2"}\n');
    const strict = (await read(path, "v1"))!;
    assert.deepEqual(strict.records, [{schema_version: "v1"}]);
    assert.equal(strict.firstErrorLine, 3);
    assert.equal((await read(path))!.records.length, 2);
    await appendFile(path, '{"schema_version":"v1","new":true}\n');
    const appended = (await read(path, "v1"))!;
    assert.equal(appended.firstErrorLine, 3);
    assert.equal(appended.records.length, 2);
    await writeFile(path, '{"schema_version":"v1","repaired":true}\n');
    assert.equal((await read(path, "v1"))!.firstErrorLine, null);
  });
});

test("invalid UTF-8 rows are malformed, never receipts", async () => {
  await fixture(async (path) => {
    const valid = Buffer.from('{"run_id":"turn-1"}\n');
    const bad = Buffer.concat([
      Buffer.from('{"run_id":"turn-2","summary":"'),
      Buffer.from([0xff]),
      Buffer.from('"}\n'),
    ]);
    await writeFile(path, Buffer.concat([valid, bad]));
    const snapshot = (await read(path))!;
    assert.deepEqual(snapshot.records.map((r) => r.run_id), ["turn-1"]);
    assert.equal(snapshot.firstErrorLine, 2);
    // Cached prefix reuse must not resurrect or forget the bad row.
    const reused = (await read(path))!;
    assert.equal(reused.firstErrorLine, 2);
    assert.deepEqual(reused.records.map((r) => r.run_id), ["turn-1"]);
    // An unterminated tail with invalid bytes is malformed, never a record.
    await writeFile(path, Buffer.concat([
      valid,
      Buffer.from('{"run_id":"turn-3","summary":"'),
      Buffer.from([0xff]),
    ]));
    const tail = (await read(path))!;
    assert.deepEqual(tail.records.map((r) => r.run_id), ["turn-1"]);
    assert.equal(tail.firstErrorLine, 2);
    // Terminating the damaged tail keeps it malformed but never hides a later row.
    await appendFile(path, Buffer.from('\n{"run_id":"turn-4"}\n'));
    const completed = (await read(path))!;
    assert.deepEqual(
      completed.records.map((r) => r.run_id),
      ["turn-1", "turn-4"],
    );
    assert.equal(completed.firstErrorLine, 2);
  });
});

test("a damaged row still yields the named members its writer finished", async () => {
  await fixture(async (path) => {
    await writeFile(path, Buffer.concat([
      Buffer.from('{"agent_id":"a","details":{"todo_id":"'),
      Buffer.from([0xff]),
      Buffer.from('"},"event_id":"e","event_kind":"quota_should_run",' +
        '"goal_id":"g","run_id":"turn-2","schema_version":"v0"}\n'),
    ]));
    const snapshot = (await read(path, "v0", ["event_kind", "run_id", "goal_id"]))!;
    assert.deepEqual(snapshot.records, []);
    assert.equal(snapshot.firstErrorLine, 1);
    assert.deepEqual(
      Object.fromEntries(snapshot.malformedLines[0].members),
      { event_kind: "quota_should_run", goal_id: "g", run_id: "turn-2" },
    );
    assert.deepEqual(snapshot.malformedLines[0].unreadable, []);
    // A damaged value is unreadable, never absent and never guessed.
    await writeFile(path, Buffer.concat([
      Buffer.from('{"run_id":"turn-'),
      Buffer.from([0xff]),
      Buffer.from('","schema_version":"v0"}\n'),
    ]));
    const damaged = (await read(path, "v0", ["run_id"]))!;
    assert.deepEqual(damaged.malformedLines[0].members, []);
    assert.deepEqual(damaged.malformedLines[0].unreadable, ["run_id"]);
    // Members nobody asked for are not recovered at all.
    assert.deepEqual((await read(path, "v0"))!.malformedLines, []);
  });
});

test("uncommitted bytes the writer drops leave no trace in history", async () => {
  await fixture(async (path) => {
    // A torn write can hold a complete JSON object and still be missing its
    // committing newline.  The append owner drops those bytes before writing
    // its own row, so no reader ever sees the half-write.
    await writeFile(path, '{"run_id":"turn-lost","schema_version":"v0"}');
    await writeFile(path, '{"run_id":"kept","schema_version":"v0"}\n');
    const snapshot = (await read(path, "v0", ["run_id"]))!;
    assert.equal(snapshot.firstErrorLine, null);
    assert.deepEqual(snapshot.records.map((record) => record.run_id), ["kept"]);
    await appendFile(path, '{"run_id":"turn-2","schema_version":"v0"}\n');
    const grown = (await read(path, "v0", ["run_id"]))!;
    assert.deepEqual(grown.records.map((record) => record.run_id), ["kept", "turn-2"]);
  });
});

test("a readable row stays a record beside a blank history line", async () => {
  await fixture(async (path) => {
    await writeFile(path, '{"run_id":"kept","schema_version":"v0"}\n\n');
    const snapshot = (await read(path, "v0", ["run_id"]))!;
    assert.deepEqual(snapshot.records.map((record) => record.run_id), ["kept"]);
    await appendFile(path, '{"run_id":"later","schema_version":"v0"}\n');
    const grown = (await read(path, "v0", ["run_id"]))!;
    assert.deepEqual(grown.records.map((record) => record.run_id), ["kept", "later"]);
  });
});

test("eviction and concurrent cold readers affect cost, never evidence", async () => {
  await fixture(async (path) => {
    const row = JSON.stringify({payload: "x".repeat(2048)}) + "\n";
    await writeFile(path, row.repeat(1024));
    const opts = { maxRetainedLogs: 4 };
    const [a, b] = await Promise.all([read(path, undefined, [], opts), read(path, undefined, [], opts)]);
    assert.deepEqual(a!.records, b!.records);
    for (let index = 0; index < 5; index++) {
      const other = path + index;
      await writeFile(other, '{"other":true}\n');
      await read(other, undefined, [], opts);
    }
    const evicted = (await read(path, undefined, [], opts))!;
    assert.deepEqual(evicted.records, a!.records);
    assert.notEqual(evicted.records, a!.records);
  });
});

test("alternating large logs reuse verified records and still reread both sides of the cutoff", async () => {
  await fixture(async (path) => {
    const peer = path + ".peer";
    const marker = '{"id":"start"}\n';
    const paddingBlocks = 3;
    const padding = Buffer.alloc(1024 * 1024, 32);
    padding[padding.length - 1] = 10;
    const log = await open(path, "w");
    try {
      await log.writeFile(marker);
      for (let i = 0; i < paddingBlocks; i++) await log.writeFile(padding);
      await log.writeFile('{"id":"last"}\n');
    } finally {
      await log.close();
    }
    const opts = { maxRetainedBytes: 4 * 1024 * 1024 };
    await copyFile(path, peer);
    await read(path, undefined, [], opts);
    await read(peer, undefined, [], opts);
    const first = (await read(path, undefined, [], opts))!;
    const second = (await read(peer, undefined, [], opts))!;
    const updated = await open(path, "r+");
    try {
      await updated.write('{"id":"edit"}\n', marker.length + paddingBlocks * padding.length, "utf8");
    } finally {
      await updated.close();
    }
    const changedTail = (await read(path, undefined, [], opts))!;
    assert.equal(changedTail.records[0], first.records[0]);
    assert.deepEqual(changedTail.records.map(record => record.id), ["start", "edit"]);
    assert.equal((await read(peer, undefined, [], opts))!.records[0], second.records[0]);
    const rewritten = await open(path, "r+");
    try {
      await rewritten.write('{"id":"other"}\n', 0, "utf8");
    } finally {
      await rewritten.close();
    }
    assert.deepEqual((await read(path, undefined, [], opts))!.records.map(record => record.id), ["other", "edit"]);
    assert.deepEqual(first.records.map(record => record.id), ["start", "last"]);
  });
});

test("peer-preserving retention keeps alternating logs warm without thrashing or hiding rewrites", async () => {
  await fixture(async (path) => {
    for (let i = 0; i < DEFAULT_MAX_RETAINED_LOGS; i++) {
      const clearPath = `${path}.clear-${i}`;
      await writeFile(clearPath, `{"clear":${i}}\n`);
      await read(clearPath);
    }
    const peer = path + ".peer";
    const row = Buffer.from(JSON.stringify({ pad: "x".repeat(512 * 1024 - 24) }) + "\n");
    const writeLog = async (target: string, count: number, tag: string) => {
      const handle = await open(target, "w");
      try {
        for (let i = 0; i < count; i++) await handle.writeFile(row);
        await handle.writeFile(JSON.stringify({ id: tag }) + "\n");
      } finally {
        await handle.close();
      }
    };
    await writeLog(path, 5, "primary-tail");
    await writeLog(peer, 5, "peer-tail");

    // 1) With sufficient total budget (> a + b), alternating logs keep 100% of
    // both snapshots resident (exact .records reference reuse).
    const comfy = { maxRetainedBytes: 6 * 1024 * 1024 };
    const comfyPrimary1 = (await read(path, undefined, [], comfy))!;
    const comfyPeer1 = (await read(peer, undefined, [], comfy))!;
    const comfyPrimary2 = (await read(path, undefined, [], comfy))!;
    const comfyPeer2 = (await read(peer, undefined, [], comfy))!;
    assert.equal(comfyPrimary2.records, comfyPrimary1.records);
    assert.equal(comfyPeer2.records, comfyPeer1.records);
    assert.equal(comfyPrimary1.records.length, 6);

    // 2) Under a tight 4 MiB budget where resident primary (~2.5 MiB) + new
    // peer (~2.5 MiB) exceed the cap, peer fits into the 1.5 MiB headroom
    // instead of evicting primary; appends remain immediately visible.
    const tight = { maxRetainedBytes: 4 * 1024 * 1024 };
    for (let i = 0; i < DEFAULT_MAX_RETAINED_LOGS; i++) {
      const resetPath = `${path}.tight-reset-${i}`;
      await writeFile(resetPath, `{"reset":${i}}\n`);
      await read(resetPath, undefined, [], tight);
    }
    const tightPrimary1 = (await read(path, undefined, [], tight))!;
    const tightPeer1 = (await read(peer, undefined, [], tight))!;
    const tightPrimary2 = (await read(path, undefined, [], tight))!;
    const tightPeer2 = (await read(peer, undefined, [], tight))!;
    assert.equal(tightPrimary2.records, tightPrimary1.records);
    assert.equal(tightPeer2.records[0], tightPeer1.records[0]);
    assert.equal(tightPeer2.records.at(-1)?.id, "peer-tail");

    await appendFile(peer, JSON.stringify({ id: "peer-new" }) + "\n");
    const grownPeer = (await read(peer, undefined, [], tight))!;
    assert.equal(grownPeer.records[0], tightPeer1.records[0]);
    assert.equal(grownPeer.records.at(-1)?.id, "peer-new");
  });
});

test("certifies only reader-owned deeply frozen record arrays", async () => {
  await fixture(async (path) => {
    await writeFile(path, JSON.stringify({ code_refs: { pr_ref: "owner/repo#7" } }) + "\n");
    const committed = (await read(path))!;
    assert.equal(isDeeplyFrozenReceiptLogRecords(committed.records), true);
    assert.equal(Object.isFrozen(committed.records[0].code_refs), true);

    const shallowCopy = Object.freeze([...committed.records]);
    assert.equal(isDeeplyFrozenReceiptLogRecords(shallowCopy), false);

    const externalShallowFrozen = Object.freeze([
      Object.freeze({ code_refs: { pr_ref: "owner/repo#7" } }),
    ]);
    assert.equal(isDeeplyFrozenReceiptLogRecords(externalShallowFrozen), false);

    // Unterminated valid tail rows are also recursively frozen by decodeLine.
    await appendFile(path, JSON.stringify({ code_refs: { pr_ref: "owner/repo#8" } }));
    const withTail = (await read(path))!;
    assert.equal(withTail.unterminatedRecordLine, 2);
    assert.equal(isDeeplyFrozenReceiptLogRecords(withTail.records), true);
    assert.equal(Object.isFrozen(withTail.records[1].code_refs), true);
  });
});

test("multi-goal LRU keeps hot logs resident and evicts the least-recently-used log", async () => {
  await fixture(async (path) => {
    assert.ok(DEFAULT_MAX_RETAINED_LOGS >= 8);
    assert.ok(DEFAULT_MAX_RETAINED_BYTES >= 384 * 1024 * 1024);
    const hotPaths = Array.from({ length: 8 }, (_, index) => `${path}.hot-${index}`);
    const firstReads: NonNullable<Awaited<ReturnType<typeof read>>>[] = [];
    for (const [index, target] of hotPaths.entries()) {
      await writeFile(target, JSON.stringify({ goal: index }) + "\n");
      firstReads.push((await read(target))!);
    }
    for (const [index, target] of hotPaths.entries()) {
      const warm = (await read(target))!;
      assert.equal(warm.records, firstReads[index]!.records);
    }

    // Under a bounded slot limit of 3, touching 0 promotes it ahead of 1 and 2,
    // so adding slot 3 evicts slot 1 (oldest) rather than slot 0.
    const bounded = { maxRetainedLogs: 3 };
    const slotPaths = Array.from({ length: 4 }, (_, index) => `${path}.lru-${index}`);
    for (const [index, target] of slotPaths.entries()) {
      await writeFile(target, JSON.stringify({ slot: index }) + "\n");
    }
    const s0 = (await read(slotPaths[0]!, undefined, [], bounded))!;
    const s1 = (await read(slotPaths[1]!, undefined, [], bounded))!;
    const s2 = (await read(slotPaths[2]!, undefined, [], bounded))!;
    assert.equal((await read(slotPaths[0]!, undefined, [], bounded))!.records, s0.records);
    await read(slotPaths[3]!, undefined, [], bounded);
    assert.equal((await read(slotPaths[0]!, undefined, [], bounded))!.records, s0.records);
    assert.equal((await read(slotPaths[2]!, undefined, [], bounded))!.records, s2.records);
    const s1Rebuilt = (await read(slotPaths[1]!, undefined, [], bounded))!;
    assert.deepEqual(s1Rebuilt.records, s1.records);
    assert.notEqual(s1Rebuilt.records, s1.records);
  });
});

test("warm streaming fast path avoids fs.readFile while preserving incremental append, stat, and rewrite checks", async (t) => {
  await fixture(async (path) => {
    const opts = { warmStreamThresholdBytes: 1 };
    await writeFile(path, '{"turn":"t1","nested":{"v":1}}\n');
    const cold = (await read(path, undefined, [], opts))!;
    assert.deepEqual(cold.records, [{ turn: "t1", nested: { v: 1 } }]);

    let readFileCalls = 0;
    const originalReadFile = fs.readFile;
    const hook = t.mock.method(fs, "readFile", async (...args: Parameters<typeof originalReadFile>) => {
      readFileCalls += 1;
      return originalReadFile(...args);
    });
    syncBuiltinESMExports();
    try {
      // Unchanged warm read streams without fs.readFile and returns the exact frozen snapshot.
      const warmSame = (await read(path, undefined, [], opts))!;
      assert.equal(warmSame.records, cold.records);
      assert.equal(readFileCalls, 0);

      // Incremental append + readWithStat verifies suffix parsing, stat binding, and zero fs.readFile.
      await appendFile(path, '{"turn":"t2"}\n');
      const expectedStat = await stat(path);
      const warmWithStat = await readWithStat(path, undefined, [], opts);
      assert.equal(warmWithStat.stable, true);
      assert.equal(warmWithStat.stat.size, expectedStat.size);
      assert.equal(warmWithStat.snapshot!.records[0], cold.records[0]);
      assert.deepEqual(warmWithStat.snapshot!.records.map((r) => r.turn), ["t1", "t2"]);
      assert.equal(readFileCalls, 0);

      // Same-size prefix rewrite with restored mtime triggers digest mismatch fallback to cold decode.
      const meta = await stat(path);
      await writeFile(path, '{"turn":"xx","nested":{"v":1}}\n{"turn":"t2"}\n');
      await utimes(path, meta.atime, meta.mtime);
      const rewritten = (await read(path, undefined, [], opts))!;
      assert.deepEqual(rewritten.records.map((r) => r.turn), ["xx", "t2"]);
      assert.equal(readFileCalls, 1);

      // Truncation falls back cleanly and updates cached snapshot.
      await writeFile(path, '{"turn":"small"}\n');
      const truncated = (await read(path, undefined, [], opts))!;
      assert.deepEqual(truncated.records.map((r) => r.turn), ["small"]);
      assert.equal(readFileCalls, 2);

      // Unterminated valid JSON tail via streaming append preserves prior frozen record.
      await appendFile(path, '{"turn":"tail"}');
      const unterminated = (await read(path, undefined, [], opts))!;
      assert.equal(unterminated.unterminatedRecordLine, 2);
      assert.equal(unterminated.records[0], truncated.records[0]);
      assert.equal(isDeeplyFrozenReceiptLogRecords(unterminated.records), true);
      assert.equal(readFileCalls, 2);
    } finally {
      hook.mock.restore();
      syncBuiltinESMExports();
    }
  });
});

test("warm streaming bounds tail reads strictly to fdStat.size under concurrent appends", async (t) => {
  await fixture(async (path) => {
    const opts = { warmStreamThresholdBytes: 1 };
    const initial = '{"turn":"t1","pad":"' + "a".repeat(256) + '"}\n';
    await writeFile(path, initial);
    const cold = await readWithStat(path, undefined, [], opts);
    assert.equal(cold.stable, true);
    const prefixBytes = Buffer.byteLength(initial, "utf8");

    // Append a >64KiB tail so the tail loop performs multiple reads and clamps the final chunk to fdStat.size.
    const multiChunkTail = '{"turn":"t2","pad":"' + "b".repeat(70 * 1024) + '"}\n';
    await appendFile(path, multiChunkTail);
    const probeHandle = await open(path, "r");
    const fileHandleProto = Object.getPrototypeOf(probeHandle) as {
      read: (...args: unknown[]) => Promise<{ bytesRead: number }>;
    };
    await probeHandle.close();

    const originalProtoRead = fileHandleProto.read;
    let injectedConcurrentAppends = false;
    let tailReadCount = 0;
    const readHook = t.mock.method(
      fileHandleProto,
      "read",
      async function (this: unknown, buffer: Buffer, offset: number, length: number, position: number | null) {
        if (typeof position === "number" && position >= prefixBytes) {
          tailReadCount += 1;
          if (!injectedConcurrentAppends) {
            injectedConcurrentAppends = true;
            const concurrentRows = Array.from({ length: 24 }, (_, idx) =>
              JSON.stringify({ turn: `concurrent-${idx}` }) + "\n"
            ).join("");
            await appendFile(path, concurrentRows);
          }
        }
        return originalProtoRead.call(this, buffer, offset, length, position);
      },
    );
    try {
      const result = await readWithStat(path, undefined, [], opts);
      assert.equal(injectedConcurrentAppends, true);
      assert.equal(tailReadCount, 2);
      assert.equal(result.stable, false);
      assert.deepEqual(
        result.snapshot!.records.map((r) => r.turn),
        ["t1", "t2"],
      );
      // Following full read observes the concurrently appended records cleanly.
      const settled = await readWithStat(path, undefined, [], opts);
      assert.equal(settled.stable, true);
      assert.equal(settled.snapshot!.records.length, 26);
    } finally {
      readHook.mock.restore();
    }
  });
});

for (const kind of ["symlink", "dangling", "hard link", "directory"]) {
  test(`receipt log refuses ${kind} across reads, cache and stat`, async (t) => {
    await fixture(async (path) => {
      const other = path + ".other";
      const opts = {warmStreamThresholdBytes: 1};
      await writeFile(path, '{"turn":"original"}\n');
      const warm = await read(path, undefined, [], opts);
      assert.deepEqual(warm!.records, [{turn: "original"}]);
      await rm(path);
      if (kind !== "dangling") await writeFile(other, '{"turn":"foreign"}\n');
      try {
        if (kind === "directory") await mkdir(path);
        else if (kind === "hard link") await link(other, path);
        else await symlink(other, path);
      } catch (error) {
        const code = (error as NodeJS.ErrnoException).code;
        if (kind !== "directory" && code && ["EPERM", "ENOTSUP", "EOPNOTSUPP", "ENOSYS"].includes(code))
          return t.skip(`link creation unavailable (${code})`);
        throw error;
      }
      for (const op of [
        () => read(path, undefined, [], opts), () => read(path, "v0"),
        () => readWithStat(path), () => statReceiptLog(path),
      ]) {
        await assert.rejects(op, (error: unknown) => {
          if (kind === "directory") return (error as NodeJS.ErrnoException).code === "EISDIR";
          assert.ok(error instanceof EffectRuntimeRequestError);
          return error.code === "receipt_log_path_unsafe";
        });
      }
      await rm(path, {recursive: true});
      await writeFile(path, '{"turn":"fresh"}\n');
      assert.deepEqual((await read(path, undefined, [], opts))!.records, [{turn: "fresh"}]);
    });
  });
}

test("damaged member recovery requires post-value delimiters and preserves JSON whitespace", async () => {
  await fixture(async (path) => {
    const keys = ["agent_id", "event_kind", "goal_id", "run_id", "schema_version"];
    // 1. Stray inner quote in a value must mark the member unreadable + row ambiguous,
    //    never emitting the truncated prefix as an intact identity.
    await writeFile(path,
      '{"agent_id":"agent"x","event_kind":"quota_should_run","goal_id":"g",' +
      '"run_id":"turn-2","schema_version":"v0"}\n');
    const strayAgent = (await read(path, "v0", keys))!.malformedLines[0];
    assert.equal(Object.hasOwn(Object.fromEntries(strayAgent.members), "agent_id"), false);
    assert.deepEqual(strayAgent.unreadable, ["agent_id"]);
    assert.equal(strayAgent.ambiguous, true);

    await writeFile(path,
      '{"agent_id":"a","event_kind":"quota_should_run","goal_id":"g",' +
      '"run_id":"turn-1"next","schema_version":"v0"}\n');
    const strayRun = (await read(path, "v0", keys))!.malformedLines[0];
    assert.deepEqual(Object.fromEntries(strayRun.members), {
      agent_id: "a",
      event_kind: "quota_should_run",
      goal_id: "g",
    });
    assert.deepEqual(strayRun.unreadable, ["run_id"]);
    assert.equal(strayRun.ambiguous, true);

    // 2. Corrupted scalar literal/number or damaged separator byte after a value
    //    must be rejected into unreadable instead of accepted as a valid value.
    await writeFile(path, Buffer.concat([
      Buffer.from('{"agent_id":"agent-a"'),
      Buffer.from([0xff]),
      Buffer.from('"goal_id":nullx,"run_id":123abc,"schema_version":"v0"}\n'),
    ]));
    const badDelims = (await read(path, "v0", keys))!.malformedLines[0];
    assert.deepEqual(Object.fromEntries(badDelims.members), { schema_version: "v0" });
    assert.deepEqual(
      [...badDelims.unreadable].sort(),
      ["agent_id", "goal_id", "run_id"],
    );

    // 3. Truncated trailing scalar without closing `}` or `,` is unreadable.
    await writeFile(path, '{"goal_id":"g","run_id":123\n');
    const truncated = (await read(path, "v0", keys))!.malformedLines[0];
    assert.deepEqual(Object.fromEntries(truncated.members), { goal_id: "g" });
    assert.deepEqual(truncated.unreadable, ["run_id"]);
    assert.equal(truncated.ambiguous, true);

    // 4. Phase-shifted stray quotes in display fields must mark the row ambiguous
    //    so a skipped identity member cannot be mistaken for absent.
    await writeFile(path,
      '{"agent_id":"a","event_kind":"quota_should_run","goal_id":"g",' +
      '"schema_version":"v0","note":"foo"bar","run_id":"turn-2","summary":"x"y"}\n');
    const phaseShifted = (await read(path, "v0", keys))!.malformedLines[0];
    assert.equal(phaseShifted.ambiguous, true);

    // 5. Python json.dumps default spacing (`": "`, `", "`) must preserve key/value
    //    context across damaged UTF-8 bytes inside non-identity fields.
    await writeFile(path, Buffer.concat([
      Buffer.from('{"agent_id": "a", "note": "'),
      Buffer.from([0xff]),
      Buffer.from('", "details": {"run_id": "nested"}, "event_kind": "quota_should_run", ' +
        '"goal_id": "g", "schema_version": "v0"}\n'),
    ]));
    const spacedAudit = (await read(path, "v0", keys))!.malformedLines[0];
    assert.deepEqual(Object.fromEntries(spacedAudit.members), {
      agent_id: "a",
      event_kind: "quota_should_run",
      goal_id: "g",
      schema_version: "v0",
    });
    assert.deepEqual(spacedAudit.unreadable, []);
    assert.equal(spacedAudit.lostKeyName, false);
    assert.equal(spacedAudit.ambiguous, false);
  });
});
