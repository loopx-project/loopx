import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";

import { readAuthoritySnapshot } from "../../loopx/control_plane/coordination/authority_store.ts";
import {
  evictVerifiedSqliteHead,
  matchVerifiedSqliteHead,
  recordVerifiedSqliteHead,
} from "../../loopx/control_plane/coordination/sqlite_authority_head_cache.ts";
import { closeSqliteAuthorityHandles } from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";

function makeTempDir(prefix: string): string {
  return mkdtempSync(join(tmpdir(), prefix));
}

test("verified SQLite head cache isolates caller mutations and fails closed on in-place tampering", async () => {
  const dir = makeTempDir("loopx-sqlite-head-cache-");
  try {
    const goalId = "goal-head-cache-test";
    const writer = new SqliteAuthorityStore(dir, goalId);
    const commit1 = await writer.commitAuthority({
      operation_id: "op-1",
      expected_provider_revision: null,
      next_projection: {goal_id: goalId, todos: [{todo_id: "todo_a", status: "open"}], leases: []},
      events: [{kind: "created"}],
      receipts: [{operation_id: "op-1", ok: true}],
    });
    assert.equal(commit1.status, "applied");

    const reader = new SqliteAuthorityStore(dir, goalId, {existingOnly: true});
    const cold = await readAuthoritySnapshot(reader);
    assert.equal(cold.authority.status, "loaded");
    const warm = await readAuthoritySnapshot(reader);
    assert.equal(warm.authority.status, "loaded");
    assert.deepEqual(warm, cold);
    assert.notEqual(warm.authority.head, cold.authority.head);

    // Mutating the caller's returned object must never pollute the cache.
    (warm.authority.head as Record<string, unknown>).tampered = true;
    const afterCallerMutation = await readAuthoritySnapshot(reader);
    assert.equal(afterCallerMutation.authority.status, "loaded");
    assert.equal((afterCallerMutation.authority.head as Record<string, unknown>).tampered, undefined);

    // A legitimate commit advances cursor and stays readable.
    const commit2 = await writer.commitAuthority({
      operation_id: "op-2",
      expected_provider_revision: commit1.provider_revision,
      next_projection: {goal_id: goalId, todos: [{todo_id: "todo_a", status: "done"}], leases: []},
      events: [{kind: "updated"}],
      receipts: [{operation_id: "op-2", ok: true}],
    });
    assert.equal(commit2.status, "applied");
    const afterCommit2 = await readAuthoritySnapshot(reader);
    assert.equal(afterCommit2.authority.status, "loaded");
    assert.equal(afterCommit2.authority.cursor, "2");
    assert.equal(
      ((afterCommit2.authority.head.todos as Record<string, unknown>[])[0]!).status,
      "done",
    );

    // Prime cache at cursor 2, then tamper head.projection in place without closing handles.
    const primed = await readAuthoritySnapshot(reader);
    assert.equal(primed.authority.status, "loaded");
    const rawDb = new DatabaseSync(writer.path);
    try {
      rawDb.prepare("UPDATE head SET projection = ? WHERE singleton = 1").run(
        JSON.stringify({goal_id: goalId, todos: [{todo_id: "todo_a", status: "forged"}], leases: []}),
      );
    } finally {
      rawDb.close();
    }
    const tamperedRead = await readAuthoritySnapshot(reader);
    assert.equal(tamperedRead.authority.status, "failed");
    assert.match(tamperedRead.authority.reason, /digest mismatch/i);
  } finally {
    closeSqliteAuthorityHandles(dir);
    rmSync(dir, {recursive: true, force: true});
  }
});

test("verified SQLite head cache enforces LRU bound and prefix eviction", () => {
  evictVerifiedSqliteHead();
  const base = makeTempDir("loopx-sqlite-head-lru-");
  try {
    const makeProof = (index: number) => ({
      identity: `sqlite:${String(index).padStart(32, "a")}`,
      sequence: "1",
      stateDigest: "b".repeat(64),
      rawProjection: `{"n":${index}}`,
      operationId: `op-${index}`,
      commitDigest: "c".repeat(64),
      parentStateDigest: null,
      rawDelta: "{}",
      rawEvents: "[]",
      rawReceipts: "[]",
    });
    const retainedFor = (proof: ReturnType<typeof makeProof>) => ({
      sequence: proof.sequence,
      state_digest: proof.stateDigest,
      operation_id: proof.operationId,
      commit_digest: proof.commitDigest,
      parent_state_digest: proof.parentStateDigest,
      delta: proof.rawDelta,
      events: proof.rawEvents,
      receipts: proof.rawReceipts,
    });

    for (let index = 0; index < 20; index++) {
      recordVerifiedSqliteHead(join(base, `db-${index}.sqlite`), makeProof(index));
    }
    // Oldest entries (0..3) were evicted by the 16-entry LRU bound; newest remain.
    const p0 = makeProof(0);
    const p19 = makeProof(19);
    assert.equal(
      matchVerifiedSqliteHead(join(base, "db-0.sqlite"), p0.identity, p0.sequence, p0.stateDigest, p0.rawProjection, retainedFor(p0)),
      false,
    );
    assert.equal(
      matchVerifiedSqliteHead(join(base, "db-19.sqlite"), p19.identity, p19.sequence, p19.stateDigest, p19.rawProjection, retainedFor(p19)),
      true,
    );
    // Prefix eviction clears all entries under base.
    closeSqliteAuthorityHandles(base);
    assert.equal(
      matchVerifiedSqliteHead(join(base, "db-19.sqlite"), p19.identity, p19.sequence, p19.stateDigest, p19.rawProjection, retainedFor(p19)),
      false,
    );
  } finally {
    evictVerifiedSqliteHead();
    rmSync(base, {recursive: true, force: true});
  }
});

test("verified SQLite head cache enforces UTF-8 projection and total proof byte budgets", () => {
  evictVerifiedSqliteHead();
  const base = makeTempDir("loopx-sqlite-head-byte-budget-");
  const projectionLimit = 2 * 1024 * 1024;
  const proofLimit = 4 * 1024 * 1024;
  const makeProof = (rawProjection: string, rawDelta = "{}") => ({
    identity: `sqlite:${"a".repeat(32)}`,
    sequence: "1",
    stateDigest: "b".repeat(64),
    rawProjection,
    operationId: "op-byte-budget",
    commitDigest: "c".repeat(64),
    parentStateDigest: null,
    rawDelta,
    rawEvents: "[]",
    rawReceipts: "[]",
  });
  const bytes = (proof: ReturnType<typeof makeProof>): number =>
    [
      proof.identity,
      proof.sequence,
      proof.stateDigest,
      proof.rawProjection,
      proof.operationId,
      proof.commitDigest,
      proof.parentStateDigest,
      proof.rawDelta,
      proof.rawEvents,
      proof.rawReceipts,
    ].reduce<number>((total, value) => total + (value === null ? 0 : Buffer.byteLength(value, "utf8")), 0);
  const retainedFor = (proof: ReturnType<typeof makeProof>) => ({
    sequence: proof.sequence,
    state_digest: proof.stateDigest,
    operation_id: proof.operationId,
    commit_digest: proof.commitDigest,
    parent_state_digest: proof.parentStateDigest,
    delta: proof.rawDelta,
    events: proof.rawEvents,
    receipts: proof.rawReceipts,
  });
  const recordsAndMatches = (name: string, proof: ReturnType<typeof makeProof>): boolean => {
    evictVerifiedSqliteHead();
    const dbPath = join(base, `${name}.sqlite`);
    recordVerifiedSqliteHead(dbPath, proof);
    return matchVerifiedSqliteHead(
      dbPath,
      proof.identity,
      proof.sequence,
      proof.stateDigest,
      proof.rawProjection,
      retainedFor(proof),
    );
  };
  try {
    const exactProjection = "a".repeat(projectionLimit);
    assert.equal(recordsAndMatches("projection-exact", makeProof(exactProjection)), true);
    assert.equal(recordsAndMatches("projection-over", makeProof(`${exactProjection}a`)), false);

    // 699,050 * 3 + 2 = 2 MiB; its UTF-16 length is far below the byte limit.
    const multibyteExact = `${"界".repeat(699_050)}aa`;
    assert.equal(Buffer.byteLength(multibyteExact, "utf8"), projectionLimit);
    assert.equal(recordsAndMatches("projection-multibyte-exact", makeProof(multibyteExact)), true);
    assert.equal(recordsAndMatches("projection-multibyte-over", makeProof(`${multibyteExact}a`)), false);

    const exactTotalBase = makeProof("{}", "");
    const exactDelta = "x".repeat(proofLimit - bytes(exactTotalBase));
    const exactTotalProof = makeProof("{}", exactDelta);
    assert.equal(bytes(exactTotalProof), proofLimit);
    assert.equal(recordsAndMatches("proof-exact", exactTotalProof), true);
    assert.equal(recordsAndMatches("proof-over", makeProof("{}", `${exactDelta}x`)), false);
  } finally {
    evictVerifiedSqliteHead();
    rmSync(base, { recursive: true, force: true });
  }
});
