import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { scriptedRuntime } from "@botiverse/oar/testing";

import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { LoopxControlPlaneMcpBridge } from "../../loopx/control_plane/oar/control_plane_mcp.ts";
import { OarSessionHub } from "../../loopx/control_plane/oar/session_hub.ts";
import {
  OAR_SESSIONS_SQLITE_SCHEMA,
  OarSessionSqliteStore,
} from "../../loopx/control_plane/oar/session_sqlite_store.ts";
import { authorityProjectionFixture } from "./authority_projection_fixture.ts";

async function tempDir(t: test.TestContext, prefix = "oar-sqlite-"): Promise<string> {
  const dir = await mkdtemp(path.join(tmpdir(), prefix));
  t.after(() => rm(dir, { recursive: true, force: true }));
  return dir;
}

test("OarSessionSqliteStore persists sessions, records, steering reservations, and dual-reads legacy JSONL", async (t) => {
  const dir = await tempDir(t);
  const dbPath = path.join(dir, "state", "sessions.sqlite");
  const legacyDir = path.join(dir, "legacy-chat-sessions");
  const store = new OarSessionSqliteStore(dbPath);
  t.after(() => store.close());

  store.upsertSession({
    sessionKey: "sess-wal-1",
    runtimeId: "codex",
    nativeSessionId: "thr_01",
    cwd: dir,
    permissionMode: "workspace_write",
    model: "gpt-5.4",
    effort: "high",
  });

  if (process.platform !== "win32") {
    const info = await stat(dbPath);
    assert.equal(info.mode & 0o777, 0o600);
  }

  store.appendRecord("sess-wal-1", "thr_01", {
    seq: 0,
    at: "2026-12-03T00:00:00.000Z",
    kind: "frame",
    body: { type: "test/event", text: "persisted hello" },
  } as never);

  const resId = store.createSteeringReservation({
    sessionKey: "sess-wal-1",
    inputId: "in-1",
    expectedTurnId: "turn-1",
  });
  store.settleSteeringReservation(resId, "steered");
  const reservations = store.listSteeringReservations("sess-wal-1");
  assert.equal(reservations.length, 1);
  assert.equal(reservations[0]?.status, "steered");
  assert.ok(typeof reservations[0]?.settled_at_ms === "number");

  store.markSessionClosed("sess-wal-1");
  const persisted = store.getSession("sess-wal-1");
  assert.ok(persisted);
  assert.equal(persisted.status, "closed");
  assert.equal(persisted.model, "gpt-5.4");

  const readBack = store.readRecords("sess-wal-1");
  assert.equal(readBack.lastSeq, 0);
  assert.equal(readBack.records.length, 1);

  // Dual-Read fallback for legacy `~/.loopx/chat/sessions/<id>/session.json` + `messages.jsonl`.
  const legacySessionId = "chat-legacy-42";
  const legacySessionFolder = path.join(legacyDir, legacySessionId);
  await mkdir(legacySessionFolder, { recursive: true });
  await writeFile(
    path.join(legacySessionFolder, "session.json"),
    JSON.stringify({
      schema_version: "loopx_chat_session_v1",
      session_id: legacySessionId,
      upstream_thread_id: "thread_legacy_99",
      agent_model_id: "gpt-5.4",
      agent_reasoning_effort: "medium",
    }),
    "utf8",
  );
  await writeFile(
    path.join(legacySessionFolder, "messages.jsonl"),
    [
      JSON.stringify({ role: "user", text: "old question" }),
      JSON.stringify({ role: "assistant", text: "old answer" }),
      "{corrupted-trailing-line",
    ].join("\n"),
    "utf8",
  );

  const dualRead = store.readSessionWithLegacyFallback(legacySessionId, {
    legacyChatSessionsDir: legacyDir,
  });
  assert.ok(dualRead);
  assert.equal(dualRead.schema_version, OAR_SESSIONS_SQLITE_SCHEMA);
  assert.equal(dualRead.source, "legacy_jsonl");
  assert.equal(dualRead.resumable_thread_id, "thread_legacy_99");
  assert.equal(dualRead.legacy_messages.length, 2);

  // Single-Write upgrade imports legacy metadata into SQLite.
  const upgraded = store.importLegacySessionMetadata(legacySessionId, {
    legacyChatSessionsDir: legacyDir,
    runtimeId: "codex",
    cwd: dir,
    permissionMode: "read_only",
  });
  assert.ok(upgraded);
  assert.equal(upgraded.native_session_id, "thread_legacy_99");
  assert.equal(upgraded.legacy_session_id, legacySessionId);
  assert.equal(upgraded.model, "gpt-5.4");
  assert.equal(upgraded.effort, "medium");

  const afterUpgrade = store.readSessionWithLegacyFallback(legacySessionId, {
    legacyChatSessionsDir: legacyDir,
  });
  assert.ok(afterUpgrade);
  assert.equal(afterUpgrade.source, "sqlite");

  // Path traversal session key is strictly rejected on legacy fallback.
  assert.equal(
    store.readSessionWithLegacyFallback("../escape", { legacyChatSessionsDir: legacyDir }),
    null,
  );
});

test("OarSessionHub persists records and steering reservations to sessions.sqlite and supports cold readback", async (t) => {
  const dir = await tempDir(t);
  const dbPath = path.join(dir, "sessions.sqlite");
  const store1 = new OarSessionSqliteStore(dbPath);
  const fakeRuntime = scriptedRuntime({
    id: "scripted",
    turn: async (turn) => {
      turn.say(`ack:${turn.input}`);
    },
  });
  const hub1 = new OarSessionHub({
    runtimeResolver: async () => fakeRuntime,
    sessionStore: store1,
  });

  try {
    const health = hub1.health();
    assert.equal(health.sessions_db_path, path.resolve(dbPath));

    await hub1.openSession({
      sessionKey: "persist-1",
      runtimeId: "scripted",
      cwd: dir,
      permissionMode: "read_only",
    });
    const promptRes = await hub1.sendPrompt({
      sessionKey: "persist-1",
      input: "hello sqlite",
    });
    assert.equal(promptRes.kind, "ended");
    assert.equal((promptRes.outcome as Record<string, unknown>).kind, "completed");

    // Steering on idle scripted session queues or rejects cleanly and records reservation.
    await hub1.steerOrQueue({ sessionKey: "persist-1", input: "queued followup" }).catch(() => {});
    const reservations = store1.listSteeringReservations("persist-1");
    assert.equal(reservations.length, 1);
    assert.notEqual(reservations[0]?.status, "pending");

    await hub1.closeSession("persist-1");
  } finally {
    await hub1.disposeAll();
    store1.close();
  }

  // Reopen a fresh hub over the same SQLite DB to verify cold readback after restart.
  const store2 = new OarSessionSqliteStore(dbPath);
  const hub2 = new OarSessionHub({ sessionStore: store2 });
  t.after(() => store2.close());

  const listed = hub2.listPersistedSessions({ status: "closed" });
  assert.equal(listed.store_enabled, true);
  assert.equal(listed.count, 1);

  const coldRecords = hub2.readRecords({
    sessionKey: "persist-1",
    includeView: true,
    includeConversation: true,
    includeTasks: true,
  });
  assert.equal(coldRecords.source, "sqlite");
  assert.equal(coldRecords.status, "closed");
  assert.ok(Array.isArray(coldRecords.records) && coldRecords.records.length > 0);
  assert.ok(coldRecords.view && typeof coldRecords.view === "object");

  const persisted = hub2.readPersistedSession("persist-1");
  assert.equal(persisted.source, "sqlite");
  assert.equal(persisted.session_key, "persist-1");
});

test("LoopxControlPlaneMcpBridge enforces write grants and commits claim, task lease, and terminal settlement in-process", async (t) => {
  const dir = await tempDir(t, "oar-mcp-write-");
  const goalId = "goal-inproc-mcp";
  const authorityStore = new SqliteAuthorityStore(dir, goalId);
  const initialProjection = authorityProjectionFixture(
    goalId,
    [
      {
        todo_id: "todo_alpha",
        text: "Verify in-process MCP write tools",
        status: "open",
        done: false,
        role: "agent",
        archive_state: "active",
      },
    ],
    [],
    "native",
    { handoff_mode: "hard_lease" },
  );
  const seeded = await authorityStore.commitAuthority({
    expected_provider_revision: null,
    operation_id: "seed-inproc-mcp",
    next_projection: initialProjection,
    events: [],
    receipts: [],
  });
  assert.equal(seeded.status, "applied");

  const bridge = new LoopxControlPlaneMcpBridge();
  const served = await bridge.start();
  t.after(() => bridge.close());

  const baseHeaders: Record<string, string> = {
    "content-type": "application/json",
    accept: "application/json, text/event-stream",
    ...(served.server.headers ?? {}),
  };
  const initResp = await fetch(served.server.url, {
    method: "POST",
    headers: baseHeaders,
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: {
        protocolVersion: "2025-03-26",
        capabilities: {},
        clientInfo: { name: "test-write-mcp", version: "1" },
      },
    }),
  });
  assert.equal(initResp.status, 200);
  const mcpSessionId = initResp.headers.get("mcp-session-id");
  const headers = mcpSessionId ? { ...baseHeaders, "mcp-session-id": mcpSessionId } : baseHeaders;

  const callTool = async (id: number, name: string, args: Record<string, unknown>) => {
    const resp = await fetch(served.server.url, {
      method: "POST",
      headers,
      body: JSON.stringify({
        jsonrpc: "2.0",
        id,
        method: "tools/call",
        params: { name, arguments: args },
      }),
    });
    const text = await resp.text();
    const dataLine = text.split("\n").find((line) => line.startsWith("data:"));
    const rpc = JSON.parse(dataLine ? dataLine.slice(5).trim() : text) as {
      result: { isError?: boolean; content: { text: string }[] };
    };
    return {
      isError: rpc.result.isError === true,
      payload: JSON.parse(rpc.result.content[0]!.text) as Record<string, unknown>,
    };
  };

  // 1) Read-only turn grant MUST reject authority mutations fail-closed.
  bridge.issueTurnGrant({
    goalId,
    turnId: "turn-ro",
    actorId: "worker-1",
    allowWrite: false,
    sqliteAuthorityDir: dir,
  });
  const roDenied = await callTool(2, "loopx_authority_claim_todo", {
    todo_id: "todo_alpha",
    operation_id: "op-claim-ro",
  });
  assert.equal(roDenied.isError, true);
  assert.equal(roDenied.payload.error_code, "turn_write_not_permitted");

  // 2) Active write turn grant claims Todo, acquires write-scope lease, and settles terminal completion in-process.
  bridge.issueTurnGrant({
    goalId,
    turnId: "turn-rw",
    actorId: "worker-1",
    allowWrite: true,
    sqliteAuthorityDir: dir,
  });

  const leaseRes = await callTool(3, "loopx_authority_acquire_task_lease", {
    todo_id: "todo_alpha",
    idempotency_key: "lease-key-1",
    write_scopes: ["loopx/control_plane/oar/**"],
    ttl_seconds: 300,
  });
  assert.equal(leaseRes.isError, false, JSON.stringify(leaseRes.payload));
  assert.equal(leaseRes.payload.ok, true);
  assert.equal((leaseRes.payload.result as Record<string, unknown>).status, "applied");

  const claimRes = await callTool(4, "loopx_authority_claim_todo", {
    todo_id: "todo_alpha",
    operation_id: "op-claim-1",
  });
  assert.equal(claimRes.isError, false, JSON.stringify(claimRes.payload));
  assert.equal(claimRes.payload.ok, true);
  assert.equal((claimRes.payload.result as Record<string, unknown>).status, "applied");

  const settleRes = await callTool(5, "loopx_authority_settle_todo_terminal", {
    todo_id: "todo_alpha",
    command: "complete",
    operation_id: "op-complete-1",
    lease_idempotency_key: "lease-key-1",
    lease_expected_version: 1,
    note: "Completed via in-process MCP tool",
    evidence: "tests passed",
  });
  assert.equal(settleRes.isError, false, JSON.stringify(settleRes.payload));
  assert.equal(settleRes.payload.ok, true);
  assert.equal((settleRes.payload.result as Record<string, unknown>).status, "applied");

  // Verify SQLite authority head actually persisted the terminal transition.
  const verifyStore = new SqliteAuthorityStore(dir, goalId, { existingOnly: true });
  const snapshot = await verifyStore.readAuthoritySnapshot!();
  assert.equal(snapshot.authority.status, "loaded");
  const todos = (snapshot.authority.head as { todos: { todo_id: string; status: string }[] }).todos;
  const todoAlpha = todos.find((item) => item.todo_id === "todo_alpha");
  assert.ok(todoAlpha);
  assert.equal(todoAlpha.status, "done");

  // 3) Revoking the write grant immediately blocks subsequent write tool calls.
  assert.equal(bridge.revokeActiveGrant("turn_completed"), true);
  const afterRevoke = await callTool(6, "loopx_authority_acquire_task_lease", {
    todo_id: "todo_alpha",
    idempotency_key: "lease-key-2",
    write_scopes: ["README.md"],
  });
  assert.equal(afterRevoke.isError, true);
  assert.equal(afterRevoke.payload.error_code, "turn_capability_grant_revoked");
});
