import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import sqlite from "node:sqlite";
import test from "node:test";

import { readCollaborationInbox } from "../../loopx/control_plane/collaboration/inbox_read.ts";
import { peerMessage, peerMessageNames, withPeerMailbox } from "../../loopx/control_plane/collaboration/inbox_sqlite_reader.ts";

function storageScopeHash(goalId: string, agentId: string): string {
  const payload = JSON.stringify({ agent_id: agentId, goal_id: goalId })
    .replace(/":"/g, '": "')
    .replace(/","/g, '", "');
  return createHash("sha256").update(payload).digest("hex");
}

test("readFileRecord rejects overflowing JSON numbers including nested __proto__ keys without reviver fast-path drift", async () => {
  const runtimeRoot = mkdtempSync(join(tmpdir(), "loopx-inbox-fast-path-"));
  try {
    const goalId = "goal-fast-path";
    const agentId = "agent-a";
    const reqId = "a".repeat(64);
    const scopeDir = join(runtimeRoot, ".local", "manager-context", "entries", storageScopeHash(goalId, agentId));
    mkdirSync(scopeDir, { recursive: true });
    // Raw JSON with overflowing 1e999 nested inside an own "__proto__" key.
    writeFileSync(
      join(scopeDir, `${reqId}.json`),
      `{"schema_version":"loopx_manager_context_entry_v1","goal_id":"${goalId}","agent_id":"${agentId}","request_id":"${reqId}","__proto__":{"bad":1e999}}`,
      "utf8",
    );

    await assert.rejects(
      () =>
        readCollaborationInbox({
          schema_version: "collaboration_inbox_read_request_v0",
          operation: "pending",
          runtime_root: runtimeRoot,
          goal_id: goalId,
          agent_id: agentId,
          request_id: reqId,
          observed_at: "2026-12-08T18:00:00Z",
          scope: {
            schema_version: "collaboration_goal_scope_v0",
            profile_id: null,
            caller_goal_ref: null,
            goal_id: goalId,
          },
        }),
      /invalid manager context record/,
    );
  } finally {
    rmSync(runtimeRoot, { recursive: true, force: true });
  }
});

test("peer mailbox statement cache stays isolated across handles and rejects overflowing numbers in SQLite body", async () => {
  const root = mkdtempSync(join(tmpdir(), "loopx-peer-mailbox-fast-"));
  try {
    const folder = join(root, "peer-mailbox-v1");
    mkdirSync(folder, { recursive: true });
    const dbPath = join(folder, "messages.sqlite3");
    const db = new sqlite.DatabaseSync(dbPath);
    db.exec(`
      CREATE TABLE requests (
        request_id TEXT PRIMARY KEY,
        receiver_scope TEXT NOT NULL,
        sender_scope TEXT NOT NULL,
        operation TEXT NOT NULL,
        body TEXT NOT NULL,
        receiver_override TEXT,
        delivered_at TEXT
      );
      CREATE TABLE results (
        request_id TEXT NOT NULL,
        result_key TEXT NOT NULL,
        recipient_scope TEXT NOT NULL,
        operation TEXT NOT NULL,
        body TEXT NOT NULL,
        consumed TEXT,
        PRIMARY KEY (request_id, result_key)
      );
    `);
    const okId = "b".repeat(64);
    const badId = "c".repeat(64);
    const scope = "d".repeat(64);
    db.prepare(
      "INSERT INTO requests (request_id, receiver_scope, sender_scope, operation, body, delivered_at) VALUES (?, ?, ?, ?, ?, ?)",
    ).run(okId, scope, scope, okId, JSON.stringify({ request_id: okId, ok: true }), "2026-12-08T18:00:00Z");
    db.prepare(
      "INSERT INTO requests (request_id, receiver_scope, sender_scope, operation, body, delivered_at) VALUES (?, ?, ?, ?, ?, ?)",
    ).run(badId, scope, scope, badId, `{"request_id":"${badId}","nested":[1,-1e999]}`, null);
    db.close();

    // Two separate withPeerMailbox opens must each work cleanly with per-handle prepared statement caches.
    for (let run = 0; run < 2; run += 1) {
      await withPeerMailbox(root, false, async () => {
        const listed = peerMessageNames(join(root, "entries", scope));
        assert.deepEqual(listed.sort(), [`${okId}.json`, `${badId}.json`].sort());
        const okMsg = peerMessage(join(root, "entries", scope, `${okId}.json`));
        assert.equal(okMsg?.request_id, okId);
        assert.equal(okMsg?.delivered_at, "2026-12-08T18:00:00Z");
        assert.throws(
          () => peerMessage(join(root, "entries", scope, `${badId}.json`)),
          /invalid peer message body/,
        );
      });
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
