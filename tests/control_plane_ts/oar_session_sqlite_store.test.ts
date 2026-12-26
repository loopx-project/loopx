import assert from "node:assert/strict";
import { mkdir, mkdtemp, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import type { Frame, RawEvent } from "@botiverse/oar";
import type { ConversationState, SessionView, TaskState } from "@botiverse/oar/observe";
import { scriptedRuntime } from "@botiverse/oar/testing";

import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { LoopxControlPlaneMcpBridge } from "../../loopx/control_plane/oar/control_plane_mcp.ts";
import { decodeSendPromptParams, OarSessionHub } from "../../loopx/control_plane/oar/session_hub.ts";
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

test("a failed open does not discard a legacy identity, another writer's claim or a degraded archive", async t => {
  const dir = await tempDir(t);
  const dbPath = path.join(dir, "sessions.sqlite");
  const owner = new OarSessionSqliteStore(dbPath);
  const other = new OarSessionSqliteStore(dbPath);
  t.after(() => { other.close(); owner.close(); });
  const base = { runtimeId: "scripted", nativeSessionId: "native", cwd: dir, permissionMode: "read_only" };
  const healthy = { degraded: false, failedRecordCount: 0, failedRecordSeqs: [], lastError: null };

  owner.upsertSession({ ...base, sessionKey: "foreign", openStream: true });
  // Verify both an unleased reader and an active second writer (different owner_slot) cannot release owner's row.
  assert.equal(other.releaseFailedOpen("foreign", healthy), false);
  other.upsertSession({ ...base, sessionKey: "other-own", openStream: true });
  assert.equal(other.releaseFailedOpen("foreign", healthy), false);
  assert.equal(owner.getSession("foreign")?.status, "open");
  assert.equal(other.releaseFailedOpen("other-own", healthy), true);
  assert.equal(other.getSession("other-own"), null);

  owner.upsertSession({ ...base, sessionKey: "legacy", legacySessionId: "legacy" });
  owner.upsertSession({ ...base, sessionKey: "legacy", openStream: true });
  assert.equal(owner.releaseFailedOpen("legacy", healthy), true);
  assert.equal(owner.getSession("legacy")?.legacy_session_id, "legacy");
  assert.equal(owner.getSession("legacy")?.status, "closed");

  owner.upsertSession({ ...base, sessionKey: "with-record", openStream: true });
  owner.appendRecord("with-record", "native", {
    seq: 0, receivedAt: 0, sessionId: "native", agentPath: [], kind: "frame",
    body: { type: "frame", native: {}, events: [] },
  } as never);
  assert.equal(owner.releaseFailedOpen("with-record", healthy), true);
  assert.equal(owner.getSession("with-record")?.status, "closed");
  assert.equal(owner.readRecords("with-record").records.length, 1);

  owner.upsertSession({ ...base, sessionKey: "degraded", openStream: true });
  const degraded = { degraded: true, failedRecordCount: 1, failedRecordSeqs: [0], lastError: "write failed" };
  assert.equal(owner.releaseFailedOpen("degraded", degraded), true);
  assert.deepEqual(owner.archiveHealth("degraded"), degraded);

  // Already-persisted failure evidence must not be deleted even if a caller passes healthy.
  owner.upsertSession({ ...base, sessionKey: "persisted-health", openStream: true });
  owner.savePersistenceFailure("persisted-health", degraded);
  assert.equal(owner.releaseFailedOpen("persisted-health", healthy), true);
  assert.equal(owner.getSession("persisted-health")?.status, "closed");
  assert.deepEqual(owner.archiveHealth("persisted-health"), degraded);
});

test("OarSessionSqliteStore persists sessions, records, tolerates legacy steering tables, and dual-reads legacy JSONL", async (t) => {
  const dir = await tempDir(t);
  const dbPath = path.join(dir, "state", "sessions.sqlite");
  const legacyDir = path.join(dir, "legacy-chat-sessions");
  await mkdir(path.dirname(dbPath), { mode: 0o755 });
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
    for (const file of [dbPath, dbPath + "-wal", dbPath + "-shm"]) {
      assert.equal((await stat(file)).mode & 0o777, 0o600);
    }
  }

  store.appendRecord("sess-wal-1", "thr_01", {
    seq: 0,
    at: "2026-12-03T00:00:00.000Z",
    kind: "frame",
    body: { type: "test/event", text: "persisted hello" },
  } as never);

  store.markSessionClosed("sess-wal-1");
  const persisted = store.getSession("sess-wal-1");
  assert.ok(persisted);
  assert.equal(persisted.status, "closed");
  assert.equal(persisted.model, "gpt-5.4");

  // Opening an existing DB that still has a legacy oar_steering_reservations table must succeed cleanly.
  store.close();
  const legacyTableDb = new DatabaseSync(dbPath);
  try {
    legacyTableDb.exec(`
      CREATE TABLE IF NOT EXISTS oar_steering_reservations (
        reservation_id TEXT PRIMARY KEY,
        session_key TEXT NOT NULL,
        status TEXT NOT NULL,
        created_at_ms INTEGER NOT NULL
      );
    `);
  } finally {
    legacyTableDb.close();
  }
  assert.equal(store.getSession("sess-wal-1")?.status, "closed");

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

  // The original store marked this metadata-only row open. Reopening upgrades it.
  store.close();
  const oldDatabase = new DatabaseSync(dbPath);
  try {
    oldDatabase.exec("PRAGMA user_version = 1");
    oldDatabase.prepare("UPDATE oar_sessions SET status = 'open', closed_at_ms = NULL WHERE session_key = ?")
      .run(legacySessionId);
  } finally {
    oldDatabase.close();
  }
  assert.equal(store.getSession(legacySessionId)?.status, "closed");
  const stream = {
    sessionKey: legacySessionId,
    runtimeId: "codex",
    nativeSessionId: upgraded.native_session_id,
    cwd: dir,
    permissionMode: "read_only",
    openStream: true,
  };
  store.upsertSession(stream);
  const concurrentStore = new OarSessionSqliteStore(dbPath);
  try {
    assert.throws(() => concurrentStore.upsertSession(stream), { code: "oar_session_exists" });
  } finally {
    concurrentStore.close();
  }
  const nextRecord: RawEvent = {
    seq: 0, receivedAt: 0, agentPath: [], sessionId: upgraded.native_session_id,
    kind: "frame", body: { type: "model", native: {}, events: [{ kind: "model", model: "model-after-upgrade" }] },
  };
  store.appendRecord(legacySessionId, upgraded.native_session_id, nextRecord);
  const afterUpgrade = store.readSessionWithLegacyFallback(legacySessionId, {
    legacyChatSessionsDir: legacyDir,
  });
  assert.ok(afterUpgrade);
  assert.equal(afterUpgrade.source, "sqlite");
  assert.deepEqual(afterUpgrade.legacy_messages, dualRead.legacy_messages);
  assert.deepEqual(afterUpgrade.records, [nextRecord]);

  const unbound = "chat-without-upstream";
  await mkdir(path.join(legacyDir, unbound));
  await writeFile(path.join(legacyDir, unbound, "session.json"), JSON.stringify({
    schema_version: "loopx_chat_session_state_v1", session_id: unbound,
  }));
  assert.equal(store.importLegacySessionMetadata(unbound, {
    legacyChatSessionsDir: legacyDir, runtimeId: "codex", cwd: dir,
  }), null);
  assert.equal(store.readSessionWithLegacyFallback(unbound, {
    legacyChatSessionsDir: legacyDir,
  })?.resumable_thread_id, null);

  // Path traversal session key is strictly rejected on legacy fallback.
  assert.equal(
    store.readSessionWithLegacyFallback("../escape", { legacyChatSessionsDir: legacyDir }),
    null,
  );
});

test("OarSessionHub persists records to sessions.sqlite and supports cold readback", async (t) => {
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

    // Steering on idle scripted session queues or rejects cleanly without writing dead reservation rows.
    await hub1.steerOrQueue({ sessionKey: "persist-1", input: "queued followup" }).catch(() => {});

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
  assert.equal((coldRecords.view as SessionView).exited?.code, 0);

  const persisted = hub2.readPersistedSession("persist-1");
  assert.equal(persisted.source, "sqlite");
  assert.equal(persisted.session_key, "persist-1");
});

test("live cursor pages retain persisted records evicted from the memory buffer", async t => {
  const dir = await tempDir(t);
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  const runtime = scriptedRuntime({ turn: turn => {
    for (let i = 0; i < 80; i++) turn.say(String(i));
  } });
  const hub = new OarSessionHub({ sessionStore: store, runtimeResolver: async () => runtime, maxBufferedRecords: 64 });
  t.after(async () => { await hub.disposeAll(); store.close(); });
  const sessionKey = "long-live-session";
  await hub.openSession({ sessionKey, runtimeId: runtime.id, cwd: dir });
  await hub.sendPrompt({ sessionKey, input: "count" });
  const { records, lastSeq } = store.readRecords(sessionKey);
  assert.ok(records.length > 64);
  const firstBufferedSeq = records.at(-64)!.seq;
  for (const afterSeq of [-1, firstBufferedSeq - 2, firstBufferedSeq]) {
    const page = hub.readRecords({ sessionKey, afterSeq, limit: 4 });
    assert.deepEqual(page.records, records.filter(record => record.seq > afterSeq).slice(0, 4));
    assert.equal(page.last_seq, lastSeq);
  }
});

test("persisted session keys keep their original transcript across new opens and resumes", async t => {
  const dir = await tempDir(t);
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  const runtime = scriptedRuntime({ turn: turn => { turn.say(turn.input); } });
  const resolveRuntime = t.mock.fn(async () => runtime);
  const hub = new OarSessionHub({ sessionStore: store, runtimeResolver: resolveRuntime });
  t.after(async () => { await hub.disposeAll(); store.close(); });
  const open = { sessionKey: "saved", runtimeId: runtime.id, cwd: dir };
  const first = await hub.openSession(open);
  await hub.sendPrompt({ sessionKey: open.sessionKey, input: "first turn" });
  await hub.closeSession(open.sessionKey);
  const original = hub.readPersistedSession(open.sessionKey);
  for (const options of [open, { ...open, resume: String(first.native_session_id) }]) {
    await assert.rejects(hub.openSession(options), { code: "oar_session_exists" });
    assert.deepEqual(hub.readPersistedSession(open.sessionKey), original);
  }
  assert.equal(resolveRuntime.mock.callCount(), 1);
  // A recordless imported thread can resume under its key, but a child needs a new archive.
  store.upsertSession({ sessionKey: "imported", runtimeId: runtime.id, cwd: dir, permissionMode: "read_only",
    nativeSessionId: "parent", legacySessionId: "imported" });
  const imported = store.getSession("imported");
  await assert.rejects(hub.openSession({ ...open, sessionKey: "imported", resume: "parent", fork: {} }),
    { code: "oar_session_exists" });
  assert.equal(resolveRuntime.mock.callCount(), 1);
  assert.deepEqual(store.getSession("imported"), imported);
  const resumed = await hub.openSession({ ...open, sessionKey: "resumed", resume: String(first.native_session_id) });
  assert.equal(resumed.native_session_id, first.native_session_id);
});

test("cold projections include records beyond the first 2,000 while the response remains paginated", async t => {
  const dir = await tempDir(t);
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  t.after(() => store.close());
  const sessionKey = "long-stream";
  const nativeSessionId = "long-thread";
  store.upsertSession({ sessionKey, runtimeId: "scripted", nativeSessionId, cwd: dir, permissionMode: "read_only" });
  const appendFrame = (seq: number, events: Frame["body"]["events"]) => {
    store.appendRecord(sessionKey, nativeSessionId, {
      sessionId: nativeSessionId, seq, receivedAt: seq, agentPath: [], kind: "frame",
      body: { type: "frame", native: {}, events },
    });
  };
  appendFrame(0, [{ kind: "task_started", taskType: "tool", taskId: "tool" }]);
  for (let seq = 1; seq < 2_000; seq++) appendFrame(seq, []);
  appendFrame(2_000, [
    { kind: "task_ended", taskId: "tool", status: "completed" },
    { kind: "model", model: "final-model" },
  ]);
  const hub = new OarSessionHub({ sessionStore: store });
  for (const afterSeq of [-1, 1_999, 2_000]) {
    const page = hub.readRecords({ sessionKey, afterSeq, limit: 1, includeView: true, includeTasks: true });
    assert.deepEqual((page.records as RawEvent[]).map(record => record.seq), afterSeq < 2_000 ? [afterSeq + 1] : []);
    assert.equal(page.last_seq, 2_000);
    assert.equal((page.view as SessionView).model, "final-model");
    assert.equal((page.conversation as ConversationState).cursors.get(nativeSessionId), 2_000);
    assert.equal((page.tasks as TaskState).tasks.get("tool")?.status, "completed");
  }
});

test("steering reports the native delivery directly without reservation table writes", async t => {
  const dir = await tempDir(t);
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  let signalActive!: () => void;
  const active = new Promise<void>(resolve => { signalActive = resolve; });
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const runtime = scriptedRuntime({ turn: async turn => {
    signalActive();
    await gate;
    turn.say(turn.steered.join(" "));
  } });
  const hub = new OarSessionHub({ sessionStore: store, runtimeResolver: async () => runtime });
  t.after(async () => { release(); await hub.disposeAll(); store.close(); });
  const sessionKey = "steering";
  await hub.openSession({ sessionKey, runtimeId: runtime.id, cwd: dir });
  const prompt = hub.sendPrompt({ sessionKey, turnId: "turn", input: "start" });
  await active;
  try {
    for (const [input, requireSteer] of [["one", true], ["two", false]] as const) {
      const response = await hub.steerOrQueue({ sessionKey, input, requireSteer, expectedTurnId: "turn" });
      assert.equal((response.result as { landed: string }).landed, "steered");
    }
  } finally {
    release();
  }
  assert.equal((await prompt).text, "one two");
  const liveConversationOnly = hub.readRecords({ sessionKey, includeConversation: true });
  assert.ok(liveConversationOnly.conversation);
  assert.equal("view" in liveConversationOnly, false);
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

  const inactive = await callTool(12, "loopx_turn_grant_status", {});
  assert.equal(inactive.isError, true);
  assert.equal(inactive.payload.error_code, "turn_capability_grant_revoked");

  // 1) Read-only turn grant MUST reject authority mutations fail-closed.
  bridge.issueTurnGrant({
    goalId,
    turnId: "turn-ro",
    actorId: "worker-1",
    allowWrite: false,
    sqliteAuthorityDir: dir,
  });
  const writeStatus = async () => (await callTool(11, "loopx_turn_grant_status", {})).payload.allow_write;
  assert.equal(await writeStatus(), false);
  const roDenied = await callTool(2, "loopx_authority_claim_todo", {
    todo_id: "todo_alpha",
    operation_id: "op-claim-ro",
  });
  assert.equal(roDenied.isError, true);
  assert.equal(roDenied.payload.error_code, "turn_write_not_permitted");

  const hostGrant = {
    goal_id: goalId, turn_id: "turn-rw", actor_id: "worker-1",
    allow_write: true, sqlite_authority_dir: dir,
  };
  function registerGrant(registeredAgents?: string[]) {
    const { grant } = decodeSendPromptParams({
      session_key: "write-tools", input: "Check authority",
      grant: { ...hostGrant, registered_agents: registeredAgents },
    });
    assert.ok(grant);
    bridge.issueTurnGrant(grant);
  }
  bridge.issueTurnGrant({
    goalId, turnId: "turn-no-store", actorId: "worker-1",
    allowWrite: true, registeredAgents: ["worker-1"],
  });
  assert.equal(await writeStatus(), false);
  registerGrant();
  assert.equal(await writeStatus(), false);
  const unregistered = await callTool(7, "loopx_authority_claim_todo", {
    todo_id: "todo_alpha", operation_id: "op-unregistered",
  });
  assert.equal(unregistered.isError, true);
  assert.equal(unregistered.payload.error_code, "turn_actor_not_registered");
  registerGrant(["worker-1"]);
  assert.equal(await writeStatus(), true);

  const leaseRes = await callTool(3, "loopx_authority_acquire_task_lease", {
    todo_id: "todo_alpha",
    idempotency_key: "lease-key-1",
    write_scopes: ["loopx/control_plane/oar/**"],
    ttl_seconds: 300,
  });
  assert.equal(leaseRes.isError, false, JSON.stringify(leaseRes.payload));
  assert.equal(leaseRes.payload.ok, true);
  const acquired = leaseRes.payload.result as {status: string; lease: {owner: string}};
  assert.equal(acquired.status, "applied");
  assert.equal(acquired.lease.owner, "worker-1");

  const preview = await callTool(8, "loopx_authority_claim_todo", {
    todo_id: "todo_alpha", operation_id: "preview-claim", dry_run: true,
  });
  assert.equal(preview.isError, false, JSON.stringify(preview.payload));
  assert.equal((preview.payload.result as Record<string, unknown>).status, "planned");

  const claimRes = await callTool(4, "loopx_authority_claim_todo", {
    todo_id: "todo_alpha",
    operation_id: "op-claim-1",
  });
  assert.equal(claimRes.isError, false, JSON.stringify(claimRes.payload));
  assert.equal(claimRes.payload.ok, true);
  const claimed = claimRes.payload.result as {status: string; claimed_by: string};
  assert.equal(claimed.status, "applied");
  assert.equal(claimed.claimed_by, "worker-1");

  const repeatedClaim = await callTool(9, "loopx_authority_claim_todo", {
    todo_id: "todo_alpha", operation_id: "op-claim-already-held",
  });
  assert.equal(repeatedClaim.isError, false, JSON.stringify(repeatedClaim.payload));
  assert.equal((repeatedClaim.payload.result as Record<string, unknown>).status, "no_change");

  const settlement = {
    todo_id: "todo_alpha",
    command: "complete",
    operation_id: "op-complete-1",
    lease_idempotency_key: "lease-key-1",
    lease_expected_version: 1,
    note: "Completed via in-process MCP tool",
    evidence: "tests passed",
  };
  const settlementPreview = await callTool(10, "loopx_authority_settle_todo_terminal", {
    ...settlement, dry_run: true,
  });
  assert.equal(settlementPreview.isError, false, JSON.stringify(settlementPreview.payload));
  assert.equal((settlementPreview.payload.result as Record<string, unknown>).status, "planned");
  const settleRes = await callTool(5, "loopx_authority_settle_todo_terminal", settlement);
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

test("closed healthy sessions release their persistence state with and without SQLite", async (t) => {
  const dir = await tempDir(t, "oar-session-retention-");
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  t.after(() => store.close());
  const runtime = scriptedRuntime({ turn: async turn => { turn.say("ok"); } });
  for (const sessionStore of [null, store]) {
    const hub = new OarSessionHub({ sessionStore, runtimeResolver: async () => runtime });
    for (let i = 0; i < 16; i++) {
      const opened = await hub.openSession({ runtimeId: "scripted", cwd: dir, permissionMode: "read_only" });
      await hub.closeSession(String(opened.session_key));
    }
    assert.equal(hub.activeSessionCount, 0);
    assert.equal(hub["degradedPersistenceBySession"].size, 0);
  }
});

test("OarSessionHub exposes persistence degradation and failed record seqs when SQLite appendRecord fails", async (t) => {
  const dir = await tempDir(t, "oar-sqlite-degraded-");
  const dbPath = path.join(dir, "sessions.sqlite");
  const store = new OarSessionSqliteStore(dbPath);
  const failingStore = Object.assign(Object.create(Object.getPrototypeOf(store)), store, {
    appendRecord() {
      throw new Error("simulated SQLITE_FULL write failure");
    },
  }) as OarSessionSqliteStore;

  const runtime = scriptedRuntime({
    turn: async (turn) => {
      turn.say("live answer visible despite sqlite write failure");
    },
  });
  const hub = new OarSessionHub({
    runtimeResolver: async () => runtime,
    sessionStore: failingStore,
  });
  t.after(async () => {
    await hub.disposeAll();
    store.close();
  });

  await hub.openSession({
    sessionKey: "degraded-sess",
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "read_only",
  });
  const res = await hub.sendPrompt({
    sessionKey: "degraded-sess",
    input: "hello",
  });
  assert.equal(res.text, "live answer visible despite sqlite write failure");
  const persistence = res.persistence as {
    degraded: boolean;
    failed_record_count: number;
    failed_record_seqs: number[];
    turn_failed_record_seqs: number[];
    last_error: string | null;
  };
  assert.equal(persistence.degraded, true);
  assert.ok(persistence.failed_record_count > 0);
  assert.ok(persistence.failed_record_seqs.length > 0);
  assert.ok(persistence.turn_failed_record_seqs.length > 0);
  assert.match(String(persistence.last_error), /SQLITE_FULL/);

  const telemetry = await hub.sessionTelemetry("degraded-sess");
  assert.equal((telemetry.persistence as { degraded: boolean }).degraded, true);

  const status = await hub.sessionTelemetry("degraded-sess", true);
  assert.deepEqual(status.persistence, { degraded: true, failed_record_count: persistence.failed_record_count });

  await hub.closeSession("degraded-sess");
  const replay = hub.readRecords({ sessionKey: "degraded-sess" });
  assert.equal(replay.source, "sqlite");
  assert.equal((replay.persistence as { degraded: boolean }).degraded, true);
  assert.ok((replay.persistence as { failed_record_count: number }).failed_record_count > 0);
});

test("a saturated session failure sample does not hide failures in later turns", async (t) => {
  const dir = await tempDir(t, "oar-sqlite-turn-degraded-");
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  const failed: number[] = [];
  t.mock.method(store, "appendRecord", (_key: string, _nativeId: string, record: RawEvent) => {
    failed.push(record.seq);
    throw new Error("simulated SQLITE_FULL");
  });
  let turnNumber = 0;
  const runtime = scriptedRuntime({
    turn: async (turn) => {
      turnNumber += 1;
      for (let i = 0; i < (turnNumber === 1 ? 1_100 : 1); i++) turn.say("answer");
    },
  });
  const hub = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store });
  t.after(async () => { await hub.disposeAll(); store.close(); });
  await hub.openSession({ sessionKey: "saturated", runtimeId: "scripted", cwd: dir, permissionMode: "read_only" });
  type Health = {
    failed_record_count: number;
    failed_record_seqs: number[];
    turn_failed_record_count: number;
    turn_failed_record_seqs: number[];
    turn_failed_record_seqs_truncated: boolean;
  };
  const firstStart = failed.length;
  const first = (await hub.sendPrompt({ sessionKey: "saturated", input: "first" })).persistence as Health;
  assert.ok(first.turn_failed_record_count > 1_000);
  assert.equal(first.failed_record_seqs.length, 1_000);
  assert.equal(first.turn_failed_record_count, failed.length - firstStart);
  assert.deepEqual(first.turn_failed_record_seqs, failed.slice(firstStart, firstStart + 1_000));
  assert.equal(first.turn_failed_record_seqs_truncated, true);
  const secondStart = failed.length;
  const second = (await hub.sendPrompt({ sessionKey: "saturated", input: "second" })).persistence as Health;
  assert.deepEqual(second.failed_record_seqs, first.failed_record_seqs);
  assert.ok(second.turn_failed_record_count > 0);
  assert.equal(second.turn_failed_record_count, failed.length - secondStart);
  assert.deepEqual(second.turn_failed_record_seqs, failed.slice(secondStart));
  assert.equal(second.turn_failed_record_seqs_truncated, false);
});

test("a transient record failure remains visible after closing and cold-reading the archive", async (t) => {
  const dir = await tempDir(t);
  const dbPath = path.join(dir, "sessions.sqlite");
  const store = new OarSessionSqliteStore(dbPath);
  const append = store.appendRecord.bind(store);
  let failOnce = true;
  t.mock.method(store, "appendRecord", (...args: Parameters<typeof append>) => {
    if (failOnce) {
      failOnce = false;
      throw new Error("SQLITE_FULL");
    }
    append(...args);
  });
  const runtime = scriptedRuntime({ turn: (turn) => { turn.say("ok"); } });
  const hub = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: store });
  const sessionKey = "partial-archive";
  t.after(async () => { await hub.disposeAll(); store.close(); });
  await hub.openSession({ sessionKey, runtimeId: "scripted", cwd: dir });
  await hub.sendPrompt({ sessionKey, input: "go" });
  await hub.closeSession(sessionKey);
  const hot = hub.readRecords({ sessionKey });
  assert.equal(hot.persistence.degraded, true);
  assert.deepEqual(hot.persistence.failed_record_seqs, [0]);
  store.close();

  const reopened = new OarSessionSqliteStore(dbPath);
  t.after(() => reopened.close());
  const fresh = new OarSessionHub({ sessionStore: reopened });
  const cold = fresh.readRecords({ sessionKey });
  assert.ok(cold.records.length > 0 && cold.records.every(r => r.seq > 0));
  assert.deepEqual(cold.persistence, hot.persistence);
  assert.deepEqual(fresh.readPersistedSession(sessionKey).persistence, hot.persistence);
});

test("a recordless legacy stream changes owners on resume and carries its archive health forward", async (t) => {
  const dir = await tempDir(t);
  const file = path.join(dir, "sessions.sqlite");
  const first = new OarSessionSqliteStore(file);
  const second = new OarSessionSqliteStore(file);
  t.after(() => { first.close(); second.close(); });
  const stream = { sessionKey: "legacy", legacySessionId: "legacy", runtimeId: "scripted",
    nativeSessionId: "native", cwd: dir, permissionMode: "read_only", openStream: true };
  first.upsertSession(stream);
  const failure = { degraded: true, failedRecordCount: 1, failedRecordSeqs: [0], lastError: "SQLITE_FULL" };
  first.markSessionClosed("legacy", Date.now(), failure);
  assert.deepEqual(second.upsertSession(stream), failure);
  assert.equal(first.getSession("legacy")?.status, "open");
  assert.throws(() => first.upsertSession(stream), { code: "oar_session_exists" });
  assert.deepEqual(first.archiveHealth("legacy"), failure);
  assert.equal(first.markSessionClosed("legacy"), false);
  second.markSessionClosed("legacy");
  assert.deepEqual(first.archiveHealth("legacy"), failure);

  first.upsertSession({ ...stream, sessionKey: "interrupted", legacySessionId: "interrupted" });
  first.close();
  assert.equal(second.getSession("interrupted")?.status, "closed");
  const unverified = second.upsertSession({ ...stream, sessionKey: "interrupted", legacySessionId: "interrupted" });
  assert.equal(unverified?.degraded, null);
  assert.equal(unverified?.failedRecordCount, null);
});

test("migration preserves an older unverified open session until its original writer closes it", async (t) => {
  const dir = await tempDir(t);
  const file = path.join(dir, "sessions.sqlite");
  const store = new OarSessionSqliteStore(file);
  t.after(() => store.close());
  store.upsertSession({ sessionKey: "legacy-open", runtimeId: "scripted", nativeSessionId: "native",
    cwd: dir, permissionMode: "read_only" });
  store.close();
  const legacy = new DatabaseSync(file);
  try {
    legacy.exec("DROP TRIGGER oar_session_owner_transition; DROP INDEX idx_oar_open_owner; ALTER TABLE oar_sessions DROP COLUMN owner_slot; ALTER TABLE oar_sessions DROP COLUMN archive_health; PRAGMA user_version = 2");
    assert.equal(store.getSession("legacy-open")?.status, "unknown");
    assert.deepEqual(store.listSessions({ status: "open" }), []);
    assert.equal(store.listSessions({ status: "unknown" })[0]?.session_key, "legacy-open");
    legacy.prepare("UPDATE oar_sessions SET status = 'closed' WHERE session_key = ?").run("legacy-open");
    assert.equal(store.getSession("legacy-open")?.status, "closed");

    // The same v2 connection can also resume a recordless archive after a v3
    // writer closes it. Its SQL has no owner_slot or archive_health columns.
    for (const degraded of [false, true]) {
      const key = "legacy-resume-" + degraded;
      store.upsertSession({ sessionKey: key, runtimeId: "scripted", nativeSessionId: "native",
        cwd: dir, permissionMode: "read_only", legacySessionId: key, openStream: true });
      const sealed = { degraded, failedRecordCount: degraded ? 1 : 0, failedRecordSeqs: degraded ? [0] : [],
        lastError: degraded ? "SQLITE_FULL" : null };
      store.markSessionClosed(key, Date.now(), sealed);
      assert.equal(legacy.prepare("SELECT owner_slot FROM oar_sessions WHERE session_key = ?").get(key)?.owner_slot, null);
      legacy.prepare(`INSERT INTO oar_sessions (session_key, runtime_id, native_session_id, cwd, permission_mode,
        status, opened_at_ms, updated_at_ms, legacy_session_id) VALUES (?, 'scripted', 'native', '.', 'read_only', 'open', 1, 1, ?)
        ON CONFLICT(session_key) DO UPDATE SET status = excluded.status, closed_at_ms = NULL
        WHERE oar_sessions.status = 'closed' AND oar_sessions.legacy_session_id IS NOT NULL AND NOT EXISTS
          (SELECT 1 FROM oar_records WHERE session_key = excluded.session_key)`).run(key, key);
      assert.equal(store.getSession(key)?.status, "unknown");
      assert.deepEqual(store.archiveHealth(key), degraded ? sealed : null);
      legacy.prepare("UPDATE oar_sessions SET status = 'closed' WHERE session_key = ?").run(key);
      assert.equal(store.getSession(key)?.status, "closed");
      assert.deepEqual(store.archiveHealth(key), degraded ? sealed : null);
    }
  } finally { legacy.close(); }
});

test("OarSessionSqliteStore enforces WAL journal_size_limit, allowExtension=false, drops redundant index, and preserves 0400 read-only files", async (t) => {
  const dir = await tempDir(t, "oar-sqlite-hardening-");
  const file = path.join(dir, "sessions.sqlite");
  const store = new OarSessionSqliteStore(file);
  t.after(() => store.close());

  store.upsertSession({
    sessionKey: "s-harden",
    runtimeId: "scripted",
    nativeSessionId: "nat-1",
    cwd: dir,
    permissionMode: "read_only",
  });
  store.appendRecord("s-harden", "nat-1", {
    seq: 1,
    sessionId: "nat-1",
    kind: "event",
    direction: "fromRuntime",
    agentPath: [],
    body: { kind: "text_delta", text: "atomic-txn-record" },
  } as unknown as Parameters<OarSessionSqliteStore["appendRecord"]>[2]);

  const internalDb = (store as unknown as { db: DatabaseSync }).db;
  assert.equal(Number(internalDb.prepare("PRAGMA journal_size_limit").get()?.journal_size_limit), 67_108_864);
  assert.equal(Number(internalDb.prepare("PRAGMA temp_store").get()?.temp_store), 2);
  assert.throws(() => internalDb.enableLoadExtension(true));
  const redundantIdx = internalDb
    .prepare("SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_oar_records_session_seq'")
    .get();
  assert.equal(redundantIdx, undefined, "redundant index duplicating PRIMARY KEY must not exist");

  if (process.platform !== "win32") {
    store.close();
    const { chmodSync, statSync } = await import("node:fs");
    chmodSync(file, 0o400);
    // Reopening a 0400 database must NOT silently add write bits back via preparePrivateDatabase.
    const readonlyCheck = new OarSessionSqliteStore(file);
    try {
      try { readonlyCheck.getSession("s-harden"); } catch { /* read-only sqlite write open fails cleanly */ }
      assert.equal(statSync(file).mode & 0o7777, 0o400, "preparePrivateDatabase must preserve 0400 mode");
    } finally {
      readonlyCheck.close();
      chmodSync(file, 0o600);
    }
  }
});

test("OarSessionSqliteStore batches buffered delta writes, guarantees read-your-own-writes, and surfaces deferred flush errors", async (t) => {
  const dir = await tempDir(t, "oar-sqlite-batch-");
  const file = path.join(dir, "sessions.sqlite");
  const flushErrors: Array<{ sessionKey: string; seq: number; streamEpoch: number; message: string }> = [];
  const store = new OarSessionSqliteStore(file, {
    flushIntervalMs: 50,
    maxBatchSize: 64,
    onFlushError: (err) => {
      flushErrors.push({
        sessionKey: err.sessionKey,
        seq: err.seq,
        streamEpoch: err.streamEpoch,
        message: err.error instanceof Error ? err.error.message : String(err.error),
      });
    },
  });
  t.after(() => store.close());

  const makeDelta = (seq: number, text: string): RawEvent => ({
    seq,
    receivedAt: seq,
    sessionId: "nat-batch",
    agentPath: [],
    kind: "frame",
    body: { type: "frame", native: {}, events: [{ kind: "text_delta", text }] },
  });

  store.upsertSession({
    sessionKey: "s-batch",
    runtimeId: "scripted",
    nativeSessionId: "nat-batch",
    cwd: dir,
    permissionMode: "read_only",
  });

  const internalDb = (store as unknown as { db: DatabaseSync }).db;
  const origExec = internalDb.exec.bind(internalDb);
  let beginCount = 0;
  internalDb.exec = ((sql: string) => {
    if (sql === "BEGIN IMMEDIATE") beginCount += 1;
    return origExec(sql);
  }) as typeof internalDb.exec;

  // 150 buffered delta records with maxBatchSize=64 => 2 full batch flushes + 1 read-triggered flush = 3 transactions.
  for (let seq = 0; seq < 150; seq += 1) {
    store.appendRecord("s-batch", "nat-batch", makeDelta(seq, `tok-${seq}`), { buffered: true });
  }
  assert.equal(beginCount, 2, "expected only 2 batch transactions before final flush");

  // Pending in-memory conflict check MUST throw synchronously even before flush.
  assert.throws(
    () => store.appendRecord("s-batch", "nat-batch", makeDelta(149, "conflicting-tok"), { buffered: true }),
    /OAR record conflicts with the persisted stream/,
  );
  // Pending identical record MUST be an idempotent no-op.
  store.appendRecord("s-batch", "nat-batch", makeDelta(149, "tok-149"), { buffered: true });

  // Read-your-own-writes: readRecords flushes pending records synchronously without waiting for the timer.
  const page = store.readRecords("s-batch", { limit: 200 });
  assert.equal(beginCount, 3, "expected 3 total transactions for 150 delta records");
  assert.equal(page.lastSeq, 149);
  assert.equal(page.records.length, 150);

  // Deferred batch error isolation: one failing row triggers onFlushError while healthy siblings commit.
  internalDb.exec(`
    CREATE TRIGGER fail_seq_152 BEFORE INSERT ON oar_records
    WHEN NEW.session_key = 's-batch' AND NEW.seq = 152
    BEGIN SELECT RAISE(ABORT, 'simulated disk error on 152'); END;
  `);
  store.appendRecord("s-batch", "nat-batch", makeDelta(151, "ok-151"), { buffered: true });
  store.appendRecord("s-batch", "nat-batch", makeDelta(152, "bad-152"), { buffered: true });
  store.appendRecord("s-batch", "nat-batch", makeDelta(153, "ok-153"), { buffered: true });
  store.flush();

  assert.equal(flushErrors.length, 1);
  assert.equal(flushErrors[0]?.sessionKey, "s-batch");
  assert.equal(flushErrors[0]?.seq, 152);
  assert.equal(flushErrors[0]?.streamEpoch, 0);
  assert.match(flushErrors[0]?.message ?? "", /simulated disk error on 152/);

  const afterPartial = store.readRecords("s-batch", { afterSeq: 150 });
  assert.deepEqual(afterPartial.records.map((r) => r.seq), [151, 153]);

  // close() cancels timer and flushes buffered records synchronously before closing SQLite.
  store.appendRecord("s-batch", "nat-batch", makeDelta(154, "flushed-on-close"), { buffered: true });
  store.close();
  const reopened = new OarSessionSqliteStore(file);
  t.after(() => reopened.close());
  assert.equal(reopened.lastRecordSeq("s-batch"), 154);

  // OarSessionHub wires onFlushError to PersistenceHealth for deferred delta failures.
  const hubStore = new OarSessionSqliteStore(path.join(dir, "hub-sessions.sqlite"), {
    flushIntervalMs: 50,
    maxBatchSize: 64,
  });
  t.after(() => hubStore.close());
  const runtime = scriptedRuntime({
    turn: async (turn) => {
      turn.say("alpha");
      turn.say("beta");
    },
  });
  const hub = new OarSessionHub({ runtimeResolver: async () => runtime, sessionStore: hubStore });
  t.after(() => hub.disposeAll());
  await hub.openSession({ sessionKey: "hub-batch", runtimeId: "scripted", cwd: dir, permissionMode: "read_only" });
  const hubDb = (hubStore as unknown as { db: DatabaseSync }).db;
  hubDb.exec(`
    CREATE TRIGGER fail_delta_hub BEFORE INSERT ON oar_records
    WHEN NEW.session_key = 'hub-batch' AND instr(NEW.record_json, '"text_delta"') > 0
    BEGIN SELECT RAISE(ABORT, 'deferred delta write failed'); END;
  `);
  const promptRes = await hub.sendPrompt({ sessionKey: "hub-batch", input: "go" });
  const persistence = promptRes.persistence as {
    degraded: boolean;
    failed_record_count: number;
    failed_record_seqs: number[];
    last_error: string | null;
  };
  assert.equal(persistence.degraded, true);
  assert.ok(persistence.failed_record_count >= 1);
  assert.ok(persistence.failed_record_seqs.length >= 1);
  assert.match(String(persistence.last_error), /deferred delta write failed/);
  await hub.closeSession("hub-batch");
  assert.equal(hubStore.archiveHealth("hub-batch")?.degraded, true);

  // flushIntervalMs <= 0 writes immediately on every append.
  const unbuffered = new OarSessionSqliteStore(path.join(dir, "sync.sqlite"), { flushIntervalMs: 0 });
  t.after(() => unbuffered.close());
  unbuffered.upsertSession({
    sessionKey: "s-sync",
    runtimeId: "scripted",
    nativeSessionId: "nat-sync",
    cwd: dir,
    permissionMode: "read_only",
  });
  unbuffered.appendRecord("s-sync", "nat-sync", makeDelta(0, "sync-0"), { buffered: true });
  assert.equal((unbuffered as unknown as { pendingRecords: unknown[] }).pendingRecords.length, 0);
  const directCheck = new DatabaseSync(path.join(dir, "sync.sqlite"));
  try {
    assert.equal(directCheck.prepare("SELECT COUNT(*) AS c FROM oar_records WHERE session_key = 's-sync'").get()?.c, 1);
  } finally {
    directCheck.close();
  }
});

test("OarSessionSqliteStore migrates legacy v3 schema without stream_epoch and supports multi-epoch resume", async (t) => {
  const dir = await tempDir(t, "oar-sqlite-epoch-");
  const file = path.join(dir, "legacy-v3.sqlite");

  // Build a pre-existing v3 database with OLD PRIMARY KEY (session_key, seq) and no stream_epoch column.
  const v3 = new DatabaseSync(file);
  try {
    v3.exec(`
      CREATE TABLE oar_sessions (
        session_key TEXT PRIMARY KEY,
        runtime_id TEXT NOT NULL,
        native_session_id TEXT NOT NULL,
        cwd TEXT NOT NULL,
        permission_mode TEXT NOT NULL,
        model TEXT,
        effort TEXT,
        service_tier TEXT,
        status TEXT NOT NULL CHECK(status IN ('open', 'closed')),
        opened_at_ms INTEGER NOT NULL,
        updated_at_ms INTEGER NOT NULL,
        closed_at_ms INTEGER,
        legacy_session_id TEXT,
        owner_slot INTEGER,
        archive_health TEXT
      );
      CREATE TABLE oar_records (
        session_key TEXT NOT NULL,
        seq INTEGER NOT NULL,
        native_session_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        record_json TEXT NOT NULL,
        recorded_at_ms INTEGER NOT NULL,
        PRIMARY KEY (session_key, seq)
      );
      PRAGMA user_version = 3;
    `);
    v3.prepare(
      `INSERT INTO oar_sessions (session_key, runtime_id, native_session_id, cwd, permission_mode, status, opened_at_ms, updated_at_ms)
       VALUES (?, 'codex', 'nat-ep', ?, 'read_only', 'closed', 100, 105)`,
    ).run("ep-sess", dir);
    const ins = v3.prepare(
      "INSERT INTO oar_records (session_key, seq, native_session_id, kind, record_json, recorded_at_ms) VALUES (?, ?, 'nat-ep', 'frame', ?, ?)",
    );
    for (let seq = 0; seq < 5; seq += 1) {
      const rec: RawEvent = {
        seq,
        receivedAt: seq,
        sessionId: "nat-ep",
        agentPath: [],
        kind: "frame",
        body: { type: "frame", native: {}, events: [{ kind: "text_delta", text: `e0-${seq}` }] },
      };
      ins.run("ep-sess", seq, JSON.stringify(rec), 100 + seq);
    }
  } finally {
    v3.close();
  }

  const store = new OarSessionSqliteStore(file);
  t.after(() => store.close());

  // Existing v3 rows are retained under stream_epoch = 0 with user_version upgraded to 4.
  assert.equal(store.activeStreamEpoch("ep-sess"), 0);
  const internalDb = (store as unknown as { db: DatabaseSync }).db;
  assert.equal(internalDb.prepare("PRAGMA user_version").get()?.user_version, 4);
  const pkCols = internalDb
    .prepare("PRAGMA table_info(oar_records)")
    .all()
    .filter((row) => Number(row.pk) > 0)
    .sort((a, b) => Number(a.pk) - Number(b.pk))
    .map((row) => row.name);
  assert.deepEqual(pkCols, ["session_key", "stream_epoch", "seq"]);
  assert.equal(store.lastRecordSeq("ep-sess"), 4);

  // Same-epoch conflict STILL fails closed.
  const makeEpochRec = (seq: number, label: string): RawEvent => ({
    seq,
    receivedAt: seq,
    sessionId: "nat-ep",
    agentPath: [],
    kind: "frame",
    body: { type: "frame", native: {}, events: [{ kind: "text_delta", text: label }] },
  });
  assert.throws(
    () => store.appendRecord("ep-sess", "nat-ep", makeEpochRec(0, "tampered")),
    /OAR record conflicts with the persisted stream/,
  );
  // Same-epoch identical record stays idempotent.
  store.appendRecord("ep-sess", "nat-ep", makeEpochRec(0, "e0-0"));

  // Unowned closed legacy session MUST reject advanceStreamEpoch() until owned by a writer.
  assert.throws(
    () => store.advanceStreamEpoch("ep-sess"),
    /not owned by this writer/,
  );
  // Acquire this writer's slot via a sibling session and assign ep-sess to this writer for epoch resume testing.
  store.upsertSession({
    sessionKey: "ep-owner-anchor",
    runtimeId: "codex",
    nativeSessionId: "nat-anchor",
    cwd: dir,
    permissionMode: "read_only",
  });
  const ownerSlot = (store as unknown as { ownerLease: { slot: number } }).ownerLease.slot;
  internalDb.prepare("UPDATE oar_sessions SET status = 'open', owner_slot = ? WHERE session_key = ?").run(ownerSlot, "ep-sess");

  // Resume starts a new epoch where seq restarts at 0 without conflict.
  assert.equal(store.advanceStreamEpoch("ep-sess"), 1);
  assert.equal(store.activeStreamEpoch("ep-sess"), 1);
  for (let seq = 0; seq < 3; seq += 1) {
    store.appendRecord("ep-sess", "nat-ep", makeEpochRec(seq, `e1-${seq}`));
  }
  // Conflict within epoch 1 STILL fails closed.
  assert.throws(
    () => store.appendRecord("ep-sess", "nat-ep", makeEpochRec(1, "e1-tampered")),
    /OAR record conflicts with the persisted stream/,
  );
  assert.equal(store.lastRecordSeq("ep-sess"), 7);

  // Paginate across both epochs with limit=2 and limit=3 and verify zero loss / exact order / original seq preserved.
  const expectedLabels = ["e0-0", "e0-1", "e0-2", "e0-3", "e0-4", "e1-0", "e1-1", "e1-2"];
  const expectedNativeSeqs = [0, 1, 2, 3, 4, 0, 1, 2];
  for (const limit of [2, 3]) {
    const collectedLabels: string[] = [];
    const collectedSeqs: number[] = [];
    let afterSeq = -1;
    let guard = 0;
    while (guard++ < 20) {
      const page = store.readRecords("ep-sess", { afterSeq, limit });
      for (const rec of page.records) {
        collectedSeqs.push(rec.seq);
        const ev = (rec as Frame).body.events[0] as { text: string };
        collectedLabels.push(ev.text);
      }
      if (page.next_after_seq === null) break;
      assert.ok(page.next_after_seq > afterSeq, "next_after_seq must strictly increase");
      afterSeq = page.next_after_seq;
    }
    assert.deepEqual(collectedLabels, expectedLabels);
    assert.deepEqual(collectedSeqs, expectedNativeSeqs);
  }

  // Cold OarSessionHub readRecords paginates cleanly across both epochs too.
  const hub = new OarSessionHub({ sessionStore: store });
  const hubLabels: string[] = [];
  let cursor = -1;
  while (true) {
    const page = hub.readRecords({ sessionKey: "ep-sess", afterSeq: cursor, limit: 3 });
    for (const rec of page.records as Frame[]) {
      hubLabels.push((rec.body.events[0] as { text: string }).text);
    }
    if (page.next_after_seq === null) break;
    assert.ok(page.next_after_seq > cursor);
    cursor = page.next_after_seq;
  }
  assert.deepEqual(hubLabels, expectedLabels);

  // Epoch survives close & reopen.
  store.close();
  const reopened = new OarSessionSqliteStore(file);
  t.after(() => reopened.close());
  assert.equal(reopened.activeStreamEpoch("ep-sess"), 1);
  assert.equal(reopened.lastRecordSeq("ep-sess"), 7);
});

test("review regressions: BEGIN IMMEDIATE failure, DB-level fast-fail, re-entrancy, ownership, immutable epochs, interleaved iterators, and live multi-epoch eviction", async (t) => {
  const dir = await tempDir(t, "oar-sqlite-review-fixes-");
  const makeDelta = (sessionId: string, seq: number, text: string): RawEvent => ({
    seq,
    receivedAt: seq,
    sessionId,
    agentPath: [],
    kind: "frame",
    body: { type: "frame", native: {}, events: [{ kind: "text_delta", text }] },
  });

  // 1) P0 + P1: BEGIN IMMEDIATE throwing SQLITE_BUSY emits ONE aggregated error for the entire batch without retrying N times or throwing uncaught.
  {
    const file = path.join(dir, "busy.sqlite");
    const errors: Array<{ seq: number; failedCount: number; failedSeqs: readonly number[]; message: string }> = [];
    const store = new OarSessionSqliteStore(file, {
      flushIntervalMs: 15,
      maxBatchSize: 10,
      onFlushError: (err) => {
        errors.push({
          seq: err.seq,
          failedCount: err.failedCount,
          failedSeqs: err.failedSeqs,
          message: err.error instanceof Error ? err.error.message : String(err.error),
        });
      },
    });
    t.after(() => store.close());
    store.upsertSession({
      sessionKey: "busy-sess",
      runtimeId: "scripted",
      nativeSessionId: "nat-busy",
      cwd: dir,
      permissionMode: "read_only",
    });
    const db = (store as unknown as { db: DatabaseSync }).db;
    const origExec = db.exec.bind(db);
    let beginAttempts = 0;
    db.exec = ((sql: string) => {
      if (sql === "BEGIN IMMEDIATE") {
        beginAttempts += 1;
        const err = new Error("database is locked") as Error & { errcode: number };
        err.errcode = 5; // SQLITE_BUSY
        throw err;
      }
      return origExec(sql);
    }) as typeof db.exec;

    for (let seq = 0; seq < 10; seq += 1) {
      store.appendRecord("busy-sess", "nat-busy", makeDelta("nat-busy", seq, `b-${seq}`), { buffered: true });
    }
    assert.equal(beginAttempts, 1, "DB/lock-level error must fast-fail the whole batch with 1 BEGIN IMMEDIATE attempt");
    assert.equal(errors.length, 1, "DB/lock-level error must emit ONE aggregated callback per session");
    assert.equal(errors[0]?.failedCount, 10);
    assert.deepEqual(errors[0]?.failedSeqs, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
    db.exec = origExec;

    // Also verify timer-triggered BEGIN IMMEDIATE failure does not throw uncaught or drop errors.
    errors.length = 0;
    beginAttempts = 0;
    db.exec = ((sql: string) => {
      if (sql === "BEGIN IMMEDIATE") {
        beginAttempts += 1;
        const err = new Error("SQLITE_FULL: disk full") as Error & { errcode: number };
        err.errcode = 13; // SQLITE_FULL
        throw err;
      }
      return origExec(sql);
    }) as typeof db.exec;
    store.appendRecord("busy-sess", "nat-busy", makeDelta("nat-busy", 20, "timer-20"), { buffered: true });
    store.appendRecord("busy-sess", "nat-busy", makeDelta("nat-busy", 21, "timer-21"), { buffered: true });
    await new Promise((resolve) => setTimeout(resolve, 40));
    assert.equal(beginAttempts, 1);
    assert.equal(errors.length, 1);
    assert.equal(errors[0]?.failedCount, 2);
    assert.deepEqual(errors[0]?.failedSeqs, [20, 21]);
    db.exec = origExec;
  }

  // 2) P1: Re-entrant close() and appendRecord() inside onFlushError.
  {
    const file = path.join(dir, "reentrant.sqlite");
    const reported: number[] = [];
    let triggered = false;
    const store = new OarSessionSqliteStore(file, {
      flushIntervalMs: 50,
      maxBatchSize: 4,
      onFlushError: (err) => {
        reported.push(err.seq);
        if (!triggered) {
          triggered = true;
          // Re-entrant buffered + sync appends + close() must execute safely in FIFO order without closing db mid-flush.
          store.appendRecord("re-sess", "nat-re", makeDelta("nat-re", 10, "re-buf"), { buffered: true });
          store.appendRecord("re-sess", "nat-re", makeDelta("nat-re", 11, "re-sync"), { buffered: false });
          store.close();
        }
      },
    });
    store.upsertSession({
      sessionKey: "re-sess",
      runtimeId: "scripted",
      nativeSessionId: "nat-re",
      cwd: dir,
      permissionMode: "read_only",
    });
    const db = (store as unknown as { db: DatabaseSync }).db;
    db.exec(`
      CREATE TRIGGER fail_re_1 BEFORE INSERT ON oar_records
      WHEN NEW.session_key = 're-sess' AND NEW.seq = 1
      BEGIN SELECT RAISE(ABORT, 'row abort on 1'); END;
    `);
    store.appendRecord("re-sess", "nat-re", makeDelta("nat-re", 0, "ok-0"), { buffered: true });
    store.appendRecord("re-sess", "nat-re", makeDelta("nat-re", 1, "bad-1"), { buffered: true });
    store.appendRecord("re-sess", "nat-re", makeDelta("nat-re", 2, "ok-2"), { buffered: true });
    store.flush();
    assert.deepEqual(reported, [1]);
    assert.equal((store as unknown as { db: DatabaseSync | null }).db, null, "deferred close() must finish after flush drains");

    const check = new OarSessionSqliteStore(file);
    t.after(() => check.close());
    assert.deepEqual(check.readRecords("re-sess").records.map((r) => r.seq), [0, 2, 10, 11]);
  }

  // 3) P1: Interleaved recordJsonBetween() iterators, advanceStreamEpoch() ownership, immutable prior epochs, pinned maxSeq.
  {
    const file = path.join(dir, "ownership.sqlite");
    const owner = new OarSessionSqliteStore(file);
    const other = new OarSessionSqliteStore(file);
    t.after(() => { other.close(); owner.close(); });
    owner.upsertSession({
      sessionKey: "own-sess",
      runtimeId: "scripted",
      nativeSessionId: "nat-own",
      cwd: dir,
      permissionMode: "read_only",
    });
    for (let seq = 0; seq < 4; seq += 1) {
      owner.appendRecord("own-sess", "nat-own", makeDelta("nat-own", seq, `o0-${seq}`));
    }

    // Interleaved iteration must never throw ERR_INVALID_STATE.
    const itA = owner.recordJsonBetween("own-sess", -1, 3)[Symbol.iterator]();
    const itB = owner.recordJsonBetween("own-sess", 0, 3)[Symbol.iterator]();
    assert.equal((JSON.parse(itA.next().value as string) as RawEvent).seq, 0);
    assert.equal((JSON.parse(itB.next().value as string) as RawEvent).seq, 1);
    assert.equal((JSON.parse(itA.next().value as string) as RawEvent).seq, 1);
    assert.equal((JSON.parse(itB.next().value as string) as RawEvent).seq, 2);
    assert.equal((JSON.parse(itA.next().value as string) as RawEvent).seq, 2);
    assert.equal((JSON.parse(itB.next().value as string) as RawEvent).seq, 3);
    assert.equal((JSON.parse(itA.next().value as string) as RawEvent).seq, 3);
    assert.equal(itA.next().done, true);
    assert.equal(itB.next().done, true);

    // Non-owning store (both unleased and with its own slot on another session) cannot bump owner's epoch.
    assert.throws(() => other.advanceStreamEpoch("own-sess"), /not owned by this writer/);
    other.upsertSession({
      sessionKey: "other-sess",
      runtimeId: "scripted",
      nativeSessionId: "nat-other",
      cwd: dir,
      permissionMode: "read_only",
    });
    assert.throws(() => other.advanceStreamEpoch("own-sess"), /not owned by this writer/);
    assert.equal(owner.activeStreamEpoch("own-sess"), 0);

    // Owner advances epoch; appending to prior epoch 0 MUST fail closed.
    assert.equal(owner.advanceStreamEpoch("own-sess"), 1);
    assert.throws(
      () => owner.appendRecord("own-sess", "nat-own", makeDelta("nat-own", 9, "late-epoch-0"), { streamEpoch: 0 }),
      /stream_epoch precedes the active session epoch/,
    );
    owner.appendRecord("own-sess", "nat-own", makeDelta("nat-own", 0, "o1-0"));
    owner.appendRecord("own-sess", "nat-own", makeDelta("nat-own", 1, "o1-1"));

    // Pinned maxSeq prevents next_after_seq from exceeding caller's snapshot lastSeq.
    const pinned = owner.readRecords("own-sess", { afterSeq: -1, limit: 2, maxSeq: 1 });
    assert.deepEqual(pinned.records.map((r) => r.seq), [0, 1]);
    assert.equal(pinned.lastSeq, 1);
    assert.equal(pinned.next_after_seq, null);

    // Closed session must not stay cached in activeEpochs.
    owner.markSessionClosed("own-sess");
    assert.equal(owner.activeStreamEpoch("own-sess"), 1);
    assert.equal((owner as unknown as { activeEpochs: Map<string, number> }).activeEpochs.has("own-sess"), false);
  }

  // 4) P1: Live OarSessionHub readRecords across multiple epochs (before and after live buffer eviction).
  {
    const file = path.join(dir, "live-epoch.sqlite");
    const store = new OarSessionSqliteStore(file, { flushIntervalMs: 50, maxBatchSize: 64 });
    t.after(() => store.close());
    store.upsertSession({
      sessionKey: "live-ep",
      runtimeId: "scripted",
      nativeSessionId: "nat-live",
      cwd: dir,
      permissionMode: "read_only",
    });
    for (let seq = 0; seq < 5; seq += 1) {
      store.appendRecord("live-ep", "nat-live", makeDelta("nat-live", seq, `e0-${seq}`));
    }
    assert.equal(store.advanceStreamEpoch("live-ep"), 1);
    assert.equal(store.epochCursorBase("live-ep", 1), 5);
    const e1Records = [0, 1, 2, 3, 4].map((seq) => {
      const rec = makeDelta("nat-live", seq, `e1-${seq}`);
      store.appendRecord("live-ep", "nat-live", rec);
      return rec;
    });
    const hub = new OarSessionHub({ sessionStore: store });
    const liveEntry = {
      sessionKey: "live-ep",
      runtimeId: "scripted",
      session: {
        id: "nat-live",
        status: () => ({ value: "idle" }),
        usage: () => ({ value: null }),
        contextUsage: () => ({ value: null }),
        dispose: async () => {},
      },
      mcpBridge: null,
      mcpAttached: false,
      unsubscribe: () => {},
      records: [...e1Records],
      recordHead: 0,
      maxBufferedRecords: 64,
      view: { conversation: { inputs: new Map(), cursors: new Map() } },
      tasks: { tasks: new Map(), exitErrors: [] },
      openedAtMs: Date.now(),
      lastActivityMs: Date.now(),
      activeTurnAbort: null,
      activeTurnAbortOutcome: null,
      activeTurnId: null,
      turnBudgetError: null,
      persistence: { degraded: false, failedRecordCount: 0, failedRecordSeqs: [], lastError: null },
      activeTurnPersistence: null,
      epochBase: 5,
    };
    (hub as unknown as { sessions: Map<string, unknown> }).sessions.set("live-ep", liveEntry);

    const expectedLabels = ["e0-0", "e0-1", "e0-2", "e0-3", "e0-4", "e1-0", "e1-1", "e1-2", "e1-3", "e1-4"];
    const expectedSeqs = [0, 1, 2, 3, 4, 0, 1, 2, 3, 4];

    for (const recordHead of [0, 3]) {
      liveEntry.recordHead = recordHead;
      const gotLabels: string[] = [];
      const gotSeqs: number[] = [];
      let cursor = -1;
      let guard = 0;
      while (guard++ < 20) {
        const page = hub.readRecords({ sessionKey: "live-ep", afterSeq: cursor, limit: 3 });
        assert.equal(page.source, "live");
        assert.equal(page.last_seq, 9);
        for (const rec of page.records as Frame[]) {
          gotSeqs.push(rec.seq);
          gotLabels.push((rec.body.events[0] as { text: string }).text);
        }
        if (page.next_after_seq === null) break;
        assert.ok(page.next_after_seq > cursor, "live multi-epoch cursor must strictly increase");
        cursor = page.next_after_seq;
      }
      assert.deepEqual(gotLabels, expectedLabels);
      assert.deepEqual(gotSeqs, expectedSeqs);
    }

    // disposeAll detaches flush listener from the shared store.
    assert.equal((store as unknown as { flushErrorListeners: Set<unknown> }).flushErrorListeners.size, 1);
    await hub.disposeAll();
    assert.equal((store as unknown as { flushErrorListeners: Set<unknown> }).flushErrorListeners.size, 0);
  }

  // 5) P1: openSession failure keeps flush error handler active until releaseFailedOpen flushes.
  {
    const file = path.join(dir, "open-fail.sqlite");
    const store = new OarSessionSqliteStore(file, { flushIntervalMs: 50, maxBatchSize: 64 });
    t.after(() => store.close());
    const badRuntime = {
      id: "scripted",
      execution: "in-process",
      probe: async () => ({ kind: "available", via: "builtin", command: "scripted" }),
      session: async () => ({
        id: "nat-open-fail",
        placement: { kind: "local" },
        capabilities: {},
        model: () => ({ value: null }),
        effort: () => ({ value: null }),
        serviceTier: () => ({ value: null }),
        status: () => ({ value: "idle" }),
        usage: () => ({ value: null }),
        contextUsage: () => ({ value: null }),
        rawEvents: (cb: (rec: RawEvent) => void) => {
          const db = (store as unknown as { db: DatabaseSync }).db;
          db.exec(`
            CREATE TRIGGER fail_open_delta BEFORE INSERT ON oar_records
            WHEN NEW.session_key = 'open-fail' AND NEW.seq = 0
            BEGIN SELECT RAISE(ABORT, 'open delta failed'); END;
          `);
          cb(makeDelta("nat-open-fail", 0, "lost-during-open"));
          throw new Error("boom during subscribe");
        },
        dispose: async () => {},
      }),
    };
    const hub = new OarSessionHub({
      runtimeResolver: async () => badRuntime as never,
      sessionStore: store,
    });
    t.after(() => hub.disposeAll());
    await assert.rejects(
      hub.openSession({ sessionKey: "open-fail", runtimeId: "scripted", cwd: dir, permissionMode: "read_only" }),
      /boom during subscribe/,
    );
    const health = store.archiveHealth("open-fail");
    assert.equal(health?.degraded, true, "flush error during releaseFailedOpen must be recorded in archive_health");
    assert.deepEqual(health?.failedRecordSeqs, [0]);
  }
});

test("PR #12504 review fixes: real 2-conn SQLITE_BUSY aggregation, fail-fast health UPDATE, strict active epoch enforcement, and close during abortDrain", async (t) => {
  const dir = await tempDir(t, "oar-sqlite-pr12504-");
  const makeDelta = (sessionId: string, seq: number, text: string): RawEvent => ({
    seq,
    receivedAt: seq,
    sessionId,
    agentPath: [],
    kind: "frame",
    body: { type: "frame", native: {}, events: [{ kind: "text_delta", text }] },
  });

  // 1) Real 2-connection SQLite write lock + OarSessionHub:
  //    12 queued delta records must trigger ONE aggregated callback, fail fast on savePersistenceFailure,
  //    and finish in ~1x busyTimeoutMs (NOT 12x busyTimeoutMs).
  {
    const file = path.join(dir, "real-lock.sqlite");
    const busyTimeoutMs = 120;
    const flushEvents: Array<{ failedCount: number; failedSeqs: readonly number[] }> = [];
    const store = new OarSessionSqliteStore(file, {
      busyTimeoutMs,
      flushIntervalMs: 50,
      maxBatchSize: 64,
      onFlushError: (err) => {
        flushEvents.push({ failedCount: err.failedCount, failedSeqs: err.failedSeqs });
      },
    });
    let emitRaw!: (rec: RawEvent) => void;
    const lockRuntime = {
      id: "scripted",
      execution: "in-process",
      probe: async () => ({ kind: "available", via: "builtin", command: "scripted" }),
      session: async () => ({
        id: "nat-lock",
        placement: { kind: "local" },
        capabilities: {},
        model: () => ({ value: null }),
        effort: () => ({ value: null }),
        serviceTier: () => ({ value: null }),
        status: () => ({ value: "idle" }),
        usage: () => ({ value: null }),
        contextUsage: () => ({ value: null }),
        rawEvents: (cb: (rec: RawEvent) => void) => {
          emitRaw = cb;
          return () => {};
        },
        dispose: async () => {},
      }),
    };
    const hub = new OarSessionHub({
      runtimeResolver: async () => lockRuntime as never,
      sessionStore: store,
    });
    await hub.openSession({ sessionKey: "lock-sess", runtimeId: "scripted", cwd: dir, permissionMode: "read_only" });

    // Hold a real SQLite write lock from a second connection.
    const locker = new DatabaseSync(file);
    locker.exec("BEGIN IMMEDIATE");
    try {
      for (let seq = 0; seq < 12; seq += 1) {
        emitRaw(makeDelta("nat-lock", seq, `locked-${seq}`));
      }
      const started = Date.now();
      store.flush();
      const elapsedMs = Date.now() - started;

      assert.equal(flushEvents.length, 1, "DB-level SQLITE_BUSY must emit ONE aggregated callback");
      assert.equal(flushEvents[0]?.failedCount, 12);
      assert.deepEqual(flushEvents[0]?.failedSeqs, Array.from({ length: 12 }, (_, i) => i));
      assert.ok(
        elapsedMs < busyTimeoutMs * 4,
        `expected ~1x busyTimeoutMs (${busyTimeoutMs}ms), got ${elapsedMs}ms`,
      );
      const liveRecords = hub.readRecords({ sessionKey: "lock-sess" });
      const persistence = liveRecords.persistence as { degraded: boolean; failed_record_count: number; failed_record_seqs: number[] };
      assert.equal(persistence.degraded, true);
      assert.equal(persistence.failed_record_count, 12);
      assert.deepEqual(persistence.failed_record_seqs, Array.from({ length: 12 }, (_, i) => i));
      const internalDb = (store as unknown as { db: DatabaseSync }).db;
      assert.equal(
        Number(internalDb.prepare("PRAGMA busy_timeout").get()?.timeout),
        busyTimeoutMs,
        "savePersistenceFailure must restore PRAGMA busy_timeout after failing fast",
      );
    } finally {
      try { locker.exec("ROLLBACK"); } catch { /* ignore */ }
      locker.close();
      await hub.disposeAll();
      store.close();
    }
  }

  // 2) Strict streamEpoch === activeEpoch: reject future epochs and stale cross-instance activeEpochs cache.
  {
    const file = path.join(dir, "strict-epoch.sqlite");
    const storeA = new OarSessionSqliteStore(file, { flushIntervalMs: 50, maxBatchSize: 64 });
    const peerDb = new DatabaseSync(file);
    t.after(() => { peerDb.close(); storeA.close(); });
    storeA.upsertSession({
      sessionKey: "strict-sess",
      runtimeId: "scripted",
      nativeSessionId: "nat-strict",
      cwd: dir,
      permissionMode: "read_only",
    });
    storeA.appendRecord("strict-sess", "nat-strict", makeDelta("nat-strict", 0, "e0-0"));
    assert.throws(
      () => storeA.appendRecord("strict-sess", "nat-strict", makeDelta("nat-strict", 1, "future-e1"), { streamEpoch: 1 }),
      /stream_epoch exceeds the active session epoch/,
    );
    // Simulate another writer/instance advancing stream_epoch behind storeA's activeEpochs cache.
    assert.equal((storeA as unknown as { activeEpochs: Map<string, number> }).activeEpochs.get("strict-sess"), 0);
    peerDb.prepare("UPDATE oar_sessions SET stream_epoch = 1 WHERE session_key = ?").run("strict-sess");
    assert.throws(
      () => storeA.appendRecord("strict-sess", "nat-strict", makeDelta("nat-strict", 1, "stale-e0")),
      /stream_epoch precedes the active session epoch/,
    );
    assert.equal((storeA as unknown as { activeEpochs: Map<string, number> }).activeEpochs.get("strict-sess"), 1);
    storeA.appendRecord("strict-sess", "nat-strict", makeDelta("nat-strict", 0, "e1-0"), { streamEpoch: 1 });
    assert.equal(storeA.readRecords("strict-sess").records.length, 2);
  }

  // 3) close() during abortDrain must not silently drop queued pending records.
  {
    const file = path.join(dir, "abort-drain-close.sqlite");
    const seen: Array<{ failedCount: number; failedSeqs: readonly number[] }> = [];
    let reentered = false;
    const store = new OarSessionSqliteStore(file, {
      busyTimeoutMs: 50,
      flushIntervalMs: 50,
      maxBatchSize: 64,
      onFlushError: (err) => {
        seen.push({ failedCount: err.failedCount, failedSeqs: err.failedSeqs });
        if (!reentered) {
          reentered = true;
          // Enqueue a new record and close while abortDrain is active.
          store.appendRecord("drain-sess", "nat-drain", makeDelta("nat-drain", 99, "queued-during-abort"), { buffered: true });
          store.close();
        }
      },
    });
    store.upsertSession({
      sessionKey: "drain-sess",
      runtimeId: "scripted",
      nativeSessionId: "nat-drain",
      cwd: dir,
      permissionMode: "read_only",
    });
    const locker = new DatabaseSync(file);
    locker.exec("BEGIN IMMEDIATE");
    try {
      store.appendRecord("drain-sess", "nat-drain", makeDelta("nat-drain", 0, "blocked-0"), { buffered: true });
      store.appendRecord("drain-sess", "nat-drain", makeDelta("nat-drain", 1, "blocked-1"), { buffered: true });
      store.flush();
    } finally {
      try { locker.exec("ROLLBACK"); } catch { /* ignore */ }
      locker.close();
    }
    assert.equal((store as unknown as { pendingRecords: unknown[] }).pendingRecords.length, 0);
    assert.equal((store as unknown as { db: DatabaseSync | null }).db, null);
    assert.deepEqual(
      seen.flatMap((e) => e.failedSeqs),
      [0, 1, 99],
      "no pending record queued during abortDrain+close may be silently dropped",
    );
  }
});
