import assert from "node:assert/strict";
import { chmod, mkdtemp, readFile, readdir, rename, rm, symlink, writeFile, mkdir } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import {
  CHAT_EVENT_SCHEMA_VERSION,
  CHAT_INGRESS_SCHEMA_VERSION,
  CHAT_SESSION_SCHEMA_VERSION,
  CHAT_TURN_SCHEMA_VERSION,
  MAX_COMPACTED_STEP_OUTCOMES,
  assertContainedNonSymlink,
  atomicWriteChatJson,
  chatStorePaths,
  compareChronology,
  decodeChatJournalLines,
  eventPath,
  ingressPath,
  jsonDeepEqualWithNumbers,
  messagesPath,
  sessionPath,
  turnPath,
  withChatLocks,
  withQueueAdmission,
} from "../../loopx/control_plane/chat/chat_store_io.ts";
import { transactChatStore } from "../../loopx/control_plane/chat/chat_store_handler.ts";
import {
  acquireFileMutationLock,
  releaseFileMutationLock,
} from "../../loopx/control_plane/effect_runtime_io.ts";
import { compactedEventRows } from "../../loopx/control_plane/chat/chat_event_store.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";

async function withTempRuntime(fn: (root: string) => Promise<void>): Promise<void> {
  const root = await mkdtemp(join(tmpdir(), "loopx-chat-ts-store-"));
  try {
    await fn(root);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

async function seedSession(
  runtimeRoot: string,
  sessionId = "sess-1",
  overrides: JsonObject = {},
): Promise<JsonObject> {
  const paths = chatStorePaths(runtimeRoot);
  const now = new Date().toISOString();
  const session: JsonObject = {
    schema_version: CHAT_SESSION_SCHEMA_VERSION,
    session_id: sessionId,
    goal_id: "g-1",
    agent_id: "codex",
    executor_endpoint_id: "codex",
    adapter_kind: "codex_app_server",
    upstream_thread_id: "thread-1",
    upstream_mode: "default",
    session_mode: "managed_runtime",
    host_surface: null,
    attached_capabilities: {},
    channel_id: "goal.g-1",
    status: "ready",
    active_turn_id: null,
    last_error_code: null,
    created_at: now,
    updated_at: now,
    last_activity_at: now,
    ...overrides,
  };
  await atomicWriteChatJson(sessionPath(paths, sessionId), session, { paths });
  await mkdir(join(paths.sessionsRoot, sessionId, "turns"), { recursive: true, mode: 0o700 });
  return session;
}

test("queued turns: create, idempotent replay, conflict, capacity, mutate, steer, expire, fail", async () => {
  await withTempRuntime(async (root) => {
    await seedSession(root);
    const created = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-1",
      client_turn_id: "c-1",
      message: "first queued msg",
      origin: "web",
      max_pending: 1,
    });
    assert.equal(created.created, true);
    const turn = created.turn as JsonObject;
    assert.equal(turn.status, "queued");
    const turnId = String(turn.turn_id);

    // Idempotent replay returns same turn
    const replay = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-1",
      client_turn_id: "c-1",
      message: "first queued msg",
      origin: "web",
      max_pending: 1,
    });
    assert.equal(replay.created, false);
    assert.equal((replay.turn as JsonObject).turn_id, turnId);

    // Different message with same client_turn_id rejects
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.create",
          runtime_root: root,
          session_id: "sess-1",
          client_turn_id: "c-1",
          message: "mutated",
          origin: "web",
          max_pending: 1,
        }),
      /different request/,
    );

    // Capacity enforced
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.create",
          runtime_root: root,
          session_id: "sess-1",
          client_turn_id: "c-2",
          message: "overflow",
          origin: "web",
          max_pending: 1,
        }),
      /session_queue_full/,
    );

    // List returns queued turn
    const listed = await transactChatStore({
      op: "queue.list",
      runtime_root: root,
      session_id: "sess-1",
    });
    assert.equal((listed.turns as JsonObject[]).length, 1);

    // Edit queued turn
    const edited = await transactChatStore({
      op: "queue.mutate",
      runtime_root: root,
      session_id: "sess-1",
      turn_id: turnId,
      request: {
        operation_id: "op-edit-1",
        expected_revision: 0,
        action: "edit",
        message: "edited queued msg",
      },
    });
    assert.equal((edited.result as JsonObject).input_revision, 1);

    // Original message still matches replay via _queue_original_message
    const replayAfterEdit = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-1",
      client_turn_id: "c-1",
      message: "first queued msg",
      origin: "web",
      max_pending: 1,
    });
    assert.equal(replayAfterEdit.created, false);
    assert.equal((replayAfterEdit.turn as JsonObject).message, "edited queued msg");

    // Cancel queued turn
    const cancelled = await transactChatStore({
      op: "queue.mutate",
      runtime_root: root,
      session_id: "sess-1",
      turn_id: turnId,
      request: {
        operation_id: "op-cancel-1",
        expected_revision: 1,
        action: "cancel",
      },
    });
    assert.equal((cancelled.result as JsonObject).action, "cancel");

    const loaded = await transactChatStore({
      op: "turn.load",
      runtime_root: root,
      session_id: "sess-1",
      turn_id: turnId,
    });
    assert.equal((loaded.turn as JsonObject).status, "interrupted");

    // Create expiring turn and settle expiry
    const exp = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-1",
      client_turn_id: "c-exp",
      message: "expire me",
      origin: "external",
      ttl_seconds: 1,
      max_pending: 5,
    });
    const expId = String((exp.turn as JsonObject).turn_id);
    const settled = await transactChatStore({
      op: "queue.settle_expired",
      runtime_root: root,
      session_id: "sess-1",
      now: new Date(Date.now() + 10_000).toISOString(),
    });
    assert.equal((settled.turns as JsonObject[]).length, 0);
    const expLoaded = await transactChatStore({
      op: "turn.load",
      runtime_root: root,
      session_id: "sess-1",
      turn_id: expId,
    });
    assert.equal((expLoaded.turn as JsonObject).status, "timed_out");
    assert.equal((expLoaded.turn as JsonObject).error_code, "session_queue_expired");
  });
});

test("ingress receipts: create, idempotency, conflict, omitted-vs-null, update, live steer, symlink fail-closed", async () => {
  await withTempRuntime(async (root) => {
    await seedSession(root);
    const paths = chatStorePaths(root);
    const res = await transactChatStore({
      op: "receipt.create",
      runtime_root: root,
      session_id: "sess-1",
      client_ingress_id: "ing-1",
      mode: "live_steering",
      message: "steer now",
      expected_turn_id: "t-active",
    });
    assert.equal(res.created, true);
    const receipt = res.receipt as JsonObject;
    assert.equal(receipt.schema_version, CHAT_INGRESS_SCHEMA_VERSION);
    assert.equal(receipt.status, "pending");

    // Replay exact
    const replay = await transactChatStore({
      op: "receipt.create",
      runtime_root: root,
      session_id: "sess-1",
      client_ingress_id: "ing-1",
      mode: "live_steering",
      message: "steer now",
      expected_turn_id: "t-active",
    });
    assert.equal(replay.created, false);

    // Omitted expected_turn_id conflicts when existing receipt has expected_turn_id
    await assert.rejects(
      () =>
        transactChatStore({
          op: "receipt.create",
          runtime_root: root,
          session_id: "sess-1",
          client_ingress_id: "ing-1",
          mode: "live_steering",
          message: "steer now",
          expected_turn_id: null,
        }),
      /different request/,
    );

    // Update to delivered
    const updated = await transactChatStore({
      op: "receipt.update",
      runtime_root: root,
      session_id: "sess-1",
      client_ingress_id: "ing-1",
      changes: {
        status: "delivered",
        active_turn_id: "t-active",
        native_steering: { landed: "steered", delivery_mode: "mid_turn_steer" },
      },
    });
    assert.equal((updated.receipt as JsonObject).status, "delivered");

    // Live steer check returns true
    const live = await transactChatStore({
      op: "receipt.has_delivered_live_steer",
      runtime_root: root,
      session_id: "sess-1",
      turn_id: "t-active",
    });
    assert.equal(live.delivered, true);

    // Symlink receipt fails closed in strict read
    const linkTarget = ingressPath(paths, "sess-1", "ing-sym");
    await symlink("/nonexistent/target", linkTarget);
    await assert.rejects(
      () =>
        transactChatStore({
          op: "receipt.strict",
          runtime_root: root,
          session_id: "sess-1",
          client_ingress_id: "ing-sym",
        }),
      /unreadable/,
    );
  });
});

test("turn store: update, interrupt, attached completion, managed finalization, previous replies", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root, "sess-att", {
      session_mode: "attached_host",
      host_surface: "vscode",
      status: "busy",
      active_turn_id: "t-1",
    });
    const turn: JsonObject = {
      schema_version: CHAT_TURN_SCHEMA_VERSION,
      turn_id: "t-1",
      session_id: "sess-att",
      client_turn_id: "ct-1",
      status: "running",
      message: "hello",
      origin: "external",
      host_claim_id: "claim-1",
      upstream_turn_id: "up-1",
      response: null,
      error_code: null,
      error: null,
      created_at: new Date().toISOString(),
      started_at: new Date().toISOString(),
      first_event_at: null,
      completed_at: null,
      last_activity_at: new Date().toISOString(),
      delta_count: 0,
      sse_reconnect_count: 0,
    };
    await atomicWriteChatJson(turnPath(paths, "sess-att", "t-1"), turn, { paths });
    await writeFile(
      messagesPath(paths, "sess-att"),
      `${JSON.stringify({ schema_version: "loopx_chat_message_v1", message_id: "m-1", turn_id: "t-1", role: "user", text: "hello", created_at: new Date().toISOString() })}\n`,
      "utf8",
    );

    // Complete attached turn
    const completed = await transactChatStore({
      op: "turn.complete_attached",
      runtime_root: root,
      session_id: "sess-att",
      turn_id: "t-1",
      claim_id: "claim-1",
      completion_id: "comp-1",
      response: { schema_version: "loopx_chat_agent_response_v0", message: "done!", proposals: [], gate: null },
      agent_message: "done!",
    });
    assert.equal(completed.created, true);
    assert.equal((completed.turn as JsonObject).status, "completed");

    // Duplicate completion is idempotent
    const dup = await transactChatStore({
      op: "turn.complete_attached",
      runtime_root: root,
      session_id: "sess-att",
      turn_id: "t-1",
      claim_id: "claim-1",
      completion_id: "comp-1",
      response: { schema_version: "loopx_chat_agent_response_v0", message: "done!", proposals: [], gate: null },
      agent_message: "done!",
    });
    assert.equal(dup.created, false);

    // Previous reply returns completed turn
    const prev = await transactChatStore({
      op: "turn.previous_replies",
      runtime_root: root,
      session_id: "sess-att",
      limit: 1,
    });
    assert.equal((prev.turns as JsonObject[]).length, 1);
    assert.equal((prev.turns as JsonObject[])[0].turn_id, "t-1");

    // Begin interrupt on running turn
    await seedSession(root, "sess-int", { status: "busy", active_turn_id: "t-2" });
    await atomicWriteChatJson(turnPath(paths, "sess-int", "t-2"), { ...turn, session_id: "sess-int", turn_id: "t-2" }, { paths });
    const interrupted = await transactChatStore({
      op: "turn.begin_interrupt",
      runtime_root: root,
      session_id: "sess-int",
      turn_id: "t-2",
      expected_statuses: ["running"],
    });
    assert.equal((interrupted.turn as JsonObject).status, "interrupting");
    const evRaw = await readFile(eventPath(paths, "sess-int", "t-2"), "utf8");
    assert.match(evRaw, /turn\.interrupt_requested/);
  });
});

test("event compaction preserves up to MAX_COMPACTED_STEP_OUTCOMES and skips native prep", async () => {
  const rows: JsonObject[] = [];
  for (let i = 0; i < MAX_COMPACTED_STEP_OUTCOMES + 15; i += 1) {
    rows.push({
      schema_version: CHAT_EVENT_SCHEMA_VERSION,
      kind: "agent.phase",
      payload: {
        step: { id: `step_${i}`, kind: "command", state: "completed", exit_code: 0 },
      },
    });
  }
  // Secret-shaped step id (including auth-header prefix) must be excluded
  rows.push({
    schema_version: CHAT_EVENT_SCHEMA_VERSION,
    kind: "agent.phase",
    payload: {
      step: { id: "ghp_" + "1234567890abcdefghij", kind: "tool", state: "completed" },
    },
  });
  rows.push({
    schema_version: CHAT_EVENT_SCHEMA_VERSION,
    kind: "agent.phase",
    payload: {
      step: { id: "authorization" + ":mysecret123", kind: "tool", state: "completed" },
    },
  });
  rows.push({
    schema_version: CHAT_EVENT_SCHEMA_VERSION,
    kind: "turn.completed",
    payload: { response: { message: "ok" } },
  });
  const compacted = compactedEventRows(rows);
  assert.equal(compacted.length, 1);
  const outcomes = compacted[0].step_outcomes as JsonObject[];
  assert.equal(outcomes.length, MAX_COMPACTED_STEP_OUTCOMES);
  assert.equal(outcomes[0].id, "step_15");
  assert.equal(outcomes[outcomes.length - 1].id, `step_${MAX_COMPACTED_STEP_OUTCOMES + 14}`);

  // Disk compaction preserves native preparation turn and compacts ordinary old turn
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root, "sess-c");
    const oldAt = new Date(Date.now() - 48 * 3_600_000).toISOString();
    await atomicWriteChatJson(turnPath(paths, "sess-c", "t-old"), {
      schema_version: CHAT_TURN_SCHEMA_VERSION,
      turn_id: "t-old",
      session_id: "sess-c",
      client_turn_id: "c-old",
      status: "completed",
      completed_at: oldAt,
      delta_count: 1,
    }, { paths });
    await writeFile(
      eventPath(paths, "sess-c", "t-old"),
      `${JSON.stringify({ schema_version: CHAT_EVENT_SCHEMA_VERSION, sequence: 1, event_id: "1", kind: "assistant.delta", payload: { text: "a" } })}\n${JSON.stringify({ schema_version: CHAT_EVENT_SCHEMA_VERSION, sequence: 2, event_id: "2", kind: "turn.completed", payload: { ok: true } })}\n`,
      "utf8",
    );
    await atomicWriteChatJson(turnPath(paths, "sess-c", "t-prep"), {
      schema_version: CHAT_TURN_SCHEMA_VERSION,
      turn_id: "t-prep",
      session_id: "sess-c",
      client_turn_id: "c-prep",
      status: "failed",
      origin: "native_loopx",
      response: null,
      upstream_turn_id: null,
      loopx_request: { work_kind: "monitor" },
      completed_at: oldAt,
      delta_count: 0,
    }, { paths });
    await writeFile(
      eventPath(paths, "sess-c", "t-prep"),
      `${JSON.stringify({ schema_version: CHAT_EVENT_SCHEMA_VERSION, sequence: 1, event_id: "1", kind: "agent.phase", payload: { label: "prep" } })}\n${JSON.stringify({ schema_version: CHAT_EVENT_SCHEMA_VERSION, sequence: 2, event_id: "2", kind: "turn.failed", payload: { ok: false } })}\n`,
      "utf8",
    );

    const result = await transactChatStore({
      op: "event.compact_completed",
      runtime_root: root,
      older_than_hours: 24,
    });
    assert.equal(result.compacted, 1);
    const oldEvents = (await readFile(eventPath(paths, "sess-c", "t-old"), "utf8")).trim().split("\n");
    const prepEvents = (await readFile(eventPath(paths, "sess-c", "t-prep"), "utf8")).trim().split("\n");
    assert.equal(oldEvents.length, 1);
    assert.equal(prepEvents.length, 2);
  });
});

test("big-int preservation and held-lock witness verification", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root);
    const tPath = turnPath(paths, "sess-1", "t-big");
    const big = "9007199254740993123456";
    await writeFile(
      tPath,
      `{"schema_version":"${CHAT_TURN_SCHEMA_VERSION}","turn_id":"t-big","session_id":"sess-1","client_turn_id":"c-big","status":"running","upstream_turn_id":null,"response":{"big_id":${big}},"delta_count":0}\n`,
      "utf8",
    );
    await transactChatStore({
      op: "turn.update",
      runtime_root: root,
      session_id: "sess-1",
      turn_id: "t-big",
      changes: { delta_count: 1 },
    });
    const raw = await readFile(tPath, "utf8");
    assert.ok(raw.includes(`"big_id":${big}`), `expected exact big-int token in ${raw}`);

    // Held lock witness verification rejects mismatched token
    const lock = await acquireFileMutationLock(tPath);
    try {
      await assert.rejects(
        () =>
          withChatLocks(
            paths,
            [tPath],
            async () => "ok",
            { heldLocks: [{ target: tPath, pid: process.pid, token: "wrong-token" }] },
          ),
        /does not match live owner/,
      );
      const ok = await withChatLocks(
        paths,
        [tPath],
        async () => "ok",
        { heldLocks: [{ target: tPath, pid: process.pid, token: lock.token }] },
      );
      assert.equal(ok, "ok");
    } finally {
      await releaseFileMutationLock(tPath, lock.token);
    }
  });
});

test("event append repairs incomplete UTF-8 tail and deduplicates by _append_id", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root, "sess-ev");
    const evPath = eventPath(paths, "sess-ev", "t-ev");
    const validLine = `${JSON.stringify({ schema_version: CHAT_EVENT_SCHEMA_VERSION, sequence: 1, event_id: "1", kind: "assistant.delta", payload: { text: "ok" } })}\n`;
    await writeFile(evPath, Buffer.concat([Buffer.from(validLine, "utf8"), Buffer.from([0x7b, 0x22, 0x74, 0x22, 0x3a, 0x22, 0xe4])]));

    const first = await transactChatStore({
      op: "event.append_batch",
      runtime_root: root,
      session_id: "sess-ev",
      turn_id: "t-ev",
      events: [
        { kind: "assistant.delta", payload: { text: "same" }, _append_id: "aid-1" },
        { kind: "assistant.delta", payload: { text: "same" }, _append_id: "aid-2" },
      ],
    });
    assert.equal(first.appended_count, 2);

    // Retrying aid-1 with a new aid-3 keeps aid-1 idempotent and appends only aid-3
    const retry = await transactChatStore({
      op: "event.append_batch",
      runtime_root: root,
      session_id: "sess-ev",
      turn_id: "t-ev",
      events: [
        { kind: "assistant.delta", payload: { text: "same" }, _append_id: "aid-1" },
        { kind: "assistant.delta", payload: { text: "same" }, _append_id: "aid-3" },
      ],
    });
    assert.equal(retry.appended_count, 1);

    const lines = (await readFile(evPath, "utf8")).trim().split("\n").map((l) => JSON.parse(l) as JsonObject);
    assert.equal(lines.length, 4);
    assert.deepEqual(lines.map((l) => l.sequence), [1, 2, 3, 4]);
  });
});

test("managed turn finalization commits message, events, active-turn release, and completed status", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root, "sess-fin", {
      status: "busy",
      active_turn_id: "t-fin",
    });
    const tPath = turnPath(paths, "sess-fin", "t-fin");
    await atomicWriteChatJson(tPath, {
      schema_version: CHAT_TURN_SCHEMA_VERSION,
      turn_id: "t-fin",
      session_id: "sess-fin",
      client_turn_id: "ct-fin",
      status: "completing",
      origin: "web",
      message: "hi",
      response: {
        schema_version: "loopx_chat_agent_response_v0",
        message: "all done",
        proposals: [{ kind: "todo", text: "follow up" }],
        gate: null,
      },
      completed_at: new Date().toISOString(),
    }, { paths });
    const res = await transactChatStore({
      op: "turn.finalize_managed_completion",
      runtime_root: root,
      session_id: "sess-fin",
      turn_id: "t-fin",
    });
    assert.equal(res.finalized_now, true);
    assert.equal((res.turn as JsonObject).status, "completed");

    const sess = JSON.parse(await readFile(sessionPath(paths, "sess-fin"), "utf8")) as JsonObject;
    assert.equal(sess.status, "ready");
    assert.equal(sess.active_turn_id, null);

    const msgs = (await readFile(messagesPath(paths, "sess-fin"), "utf8")).trim().split("\n").map((l) => JSON.parse(l) as JsonObject);
    assert.equal(msgs.length, 1);
    assert.equal(msgs[0].message_id, "managed.t-fin.completed");

    const evs = (await readFile(eventPath(paths, "sess-fin", "t-fin"), "utf8")).trim().split("\n").map((l) => JSON.parse(l) as JsonObject);
    assert.deepEqual(evs.map((e) => e.kind), ["proposal.ready", "turn.completed"]);
  });
});

test("cross-operation lock serialization prevents lost queued turn capacity", async () => {
  await withTempRuntime(async (root) => {
    await seedSession(root, "sess-race");
    const outcomes = await Promise.allSettled([
      transactChatStore({
        op: "queue.create",
        runtime_root: root,
        session_id: "sess-race",
        client_turn_id: "race-1",
        message: "one",
        origin: "web",
        max_pending: 1,
      }),
      transactChatStore({
        op: "queue.create",
        runtime_root: root,
        session_id: "sess-race",
        client_turn_id: "race-2",
        message: "two",
        origin: "web",
        max_pending: 1,
      }),
    ]);
    const fulfilled = outcomes.filter((o) => o.status === "fulfilled");
    const rejected = outcomes.filter((o) => o.status === "rejected");
    assert.equal(fulfilled.length, 1);
    assert.equal(rejected.length, 1);
    assert.match(String(rejected[0].reason), /session_queue_full/);
  });
});

test("review regressions: tokens on spread/read, validate_session snapshot, corrupt retain, intra-batch dedup, integral float", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    const session = await seedSession(root, "sess-reg");

    // P0: loadTurn returns exact source_number_tokens for >53-bit ints on envelope path ["turn", ...]
    const tPath = turnPath(paths, "sess-reg", "t-num");
    const big = "9007199254740993123456";
    await writeFile(
      tPath,
      `{"schema_version":"${CHAT_TURN_SCHEMA_VERSION}","turn_id":"t-num","session_id":"sess-reg","client_turn_id":"c-num","status":"running","upstream_turn_id":"up-1","response":{"big_id":${big}},"delta_count":0}\n`,
      "utf8",
    );
    const loaded = await transactChatStore({
      op: "turn.load",
      runtime_root: root,
      session_id: "sess-reg",
      turn_id: "t-num",
    });
    const tokens = loaded.source_number_tokens as [(string | number)[], string][];
    assert.ok(
      tokens.some(([p, tok]) => JSON.stringify(p) === JSON.stringify(["turn", "response", "big_id"]) && tok === big),
      `expected envelope source_number_token, got ${JSON.stringify(tokens)}`,
    );

    // P1 #7: retainNativeResult fails closed on corrupt existing file
    const rDir = join(paths.sessionsRoot, "sess-reg", "native-results");
    await mkdir(rDir, { recursive: true, mode: 0o700 });
    await writeFile(join(rDir, "t-num.json"), "{corrupt", "utf8");
    await assert.rejects(
      () =>
        transactChatStore({
          op: "turn.retain_native_result",
          runtime_root: root,
          session_id: "sess-reg",
          turn_id: "t-num",
          result: { upstream_turn_id: "up-1", ok: true },
        }),
      /immutable/,
    );

    // P1 #3: require_validated_session forces retry when validated_session omitted or stale
    const retry1 = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-reg",
      client_turn_id: "c-val-1",
      message: "hi",
      origin: "web",
      max_pending: 5,
      require_validated_session: true,
      validated_session: null,
    });
    assert.equal(retry1.retry_validate_session, true);
    const okVal = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-reg",
      client_turn_id: "c-val-1",
      message: "hi",
      origin: "web",
      max_pending: 5,
      require_validated_session: true,
      validated_session: session,
    });
    assert.equal(okVal.created, true);

    // P2: intra-batch _append_id deduplication
    const dupBatch = await transactChatStore({
      op: "event.append_batch",
      runtime_root: root,
      session_id: "sess-reg",
      turn_id: "t-dedup",
      events: [
        { kind: "assistant.delta", payload: { text: "a" }, _append_id: "same-id" },
        { kind: "assistant.delta", payload: { text: "a" }, _append_id: "same-id" },
      ],
    });
    assert.equal(dupBatch.appended_count, 1);

    // P2: native_context_preparation rejects integral float token "1.0"
    const prepTurnId = String((okVal.turn as JsonObject).turn_id);
    await assert.rejects(
      () =>
        transactChatStore({
          op: "turn.update",
          runtime_root: root,
          session_id: "sess-reg",
          turn_id: prepTurnId,
          changes: {
            native_context_preparation: {
              schema_version: "codex_native_context_preparation_v0",
              planned_method: "thread/start",
              source_thread_id: "th-1",
              history_message_count: 1,
              manager_context_version: null,
              required_manager_context_version: 0,
              native_checkpoint_requested: false,
              working_checkpoint_available: false,
              manager_context_migration: false,
              provider_context_migration: false,
              project_context_migration: false,
              manager_profile_changed: false,
              settings_changed: false,
              executor_reallocated: false,
              isolated_answer_review: false,
            },
          },
          source_number_tokens: [[["native_context_preparation", "history_message_count"], "1.0"]],
        }),
      /immutable queued-Turn observation/,
    );
  });
});

test("concurrent queue writers share only the upgrade fence through the last exit", { timeout: 15000 }, async () => {
  await withTempRuntime(async root => {
    await seedSession(root, "left");
    await seedSession(root, "right");
    const paths = chatStorePaths(root);
    let entered!: () => void;
    let leave!: () => void;
    const inside = new Promise<void>(resolve => { entered = resolve; });
    const exit = new Promise<void>(resolve => { leave = resolve; });
    const left = withQueueAdmission(paths, "left", async () => {
      entered();
      await exit;
      return "saved";
    });
    const right = withQueueAdmission(paths, "right", async () => {
      await inside;
      throw new Error("right rejected");
    });
    try {
      await assert.rejects(right, /right rejected/);
      // Despite the other writer's failure, both exclusion boundaries are live.
      for (const path of [paths.runtimeActivationPath, sessionPath(paths, "left")]) {
        await assert.rejects(acquireFileMutationLock(path, process.pid, 0), { code: "mutation_lock_timeout" });
      }
    } finally {
      leave();
      assert.equal(await left, "saved");
    }
    const upgrade = await acquireFileMutationLock(paths.runtimeActivationPath, process.pid, 0);
    await releaseFileMutationLock(upgrade.targetPath, upgrade.token);
  });
});

test("a later session can finish during a long scan without letting upgrades in", async () => {
  await withTempRuntime(async root => {
    await seedSession(root, "slow");
    await seedSession(root, "short");
    const paths = chatStorePaths(root);
    let entered!: () => void;
    let release!: () => void;
    const inside = new Promise<void>(resolve => { entered = resolve; });
    const pause = new Promise<void>(resolve => { release = resolve; });
    const slow = withQueueAdmission(paths, "slow", async () => {
      entered();
      await pause;
    });
    await inside;
    const short = withQueueAdmission(paths, "short", async () => "saved");
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const stalled = new Promise(resolve => { timer = setTimeout(resolve, 5000, "stalled"); });
      assert.equal(await Promise.race([short, stalled]), "saved");
      await assert.rejects(acquireFileMutationLock(paths.runtimeActivationPath, process.pid, 0),
        { code: "mutation_lock_timeout" });
    } finally {
      clearTimeout(timer);
      release();
      await Promise.all([slow, short]);
    }
  });
});

test("failed admission preflight never runs a writer or poisons a retry", { skip: process.platform === "win32" }, async () => {
  await withTempRuntime(async root => {
    await seedSession(root);
    const paths = chatStorePaths(root);
    let calls = 0;
    const write = () => withQueueAdmission(paths, "sess-1", async () => ++calls);
    await symlink(sessionPath(paths, "sess-1"), paths.runtimeActivationPath);
    const denied = await Promise.allSettled([write(), write()]);
    assert.deepEqual(denied.map(r => r.status), ["rejected", "rejected"]);
    assert.equal(calls, 0);
    await rm(paths.runtimeActivationPath);
    assert.equal(await write(), 1);
  });
});

test("simultaneous submissions retain per-session replay identity and capacity", async () => {
  await withTempRuntime(async root => {
    await seedSession(root);
    const send = (id: string) => transactChatStore({ runtime_root: root, session_id: "sess-1",
      op: "queue.create", client_turn_id: id, origin: "web", message: "first", max_pending: 1 });
    const pair = await Promise.all([send("same"), send("same")]);
    assert.equal(pair.filter(r => r.created).length, 1);
    assert.deepEqual(pair[0].turn, pair[1].turn);
    await assert.rejects(send("other"), /session_queue_full/);
  });
});

test("terminal observations cannot hide a replay, replacement, unreadable file or capacity", async () => {
  await withTempRuntime(async root => {
    await seedSession(root);
    const paths = chatStorePaths(root);
    const input = { op: "queue.create", runtime_root: root, session_id: "sess-1",
      client_turn_id: "first", origin: "web", message: "original", max_pending: 1 };
    const queued = (await transactChatStore(input)).turn as JsonObject;
    const path = turnPath(paths, input.session_id, String(queued.turn_id));
    const done = { ...queued, status: "completed", response: { text: "finished" } };
    await writeFile(path, JSON.stringify(done));
    const list = () => transactChatStore({ ...input, op: "queue.list", strict: true });
    const next = { ...input, client_turn_id: "next" };
    assert.deepEqual((await list()).turns, []);
    assert.deepEqual((await list()).turns, []);
    const replay = await transactChatStore(input);
    assert.equal(replay.created, false);
    assert.deepEqual(replay.turn, done);
    await assert.rejects(transactChatStore({ ...input, message: "changed" }), /different request/);
    if (process.platform !== "win32" && process.getuid?.() !== 0) {
      await chmod(path, 0);
      try {
        await assert.rejects(transactChatStore(next), { code: "chat_turn_acceptance_read_error" });
      } finally {
        await chmod(path, 0o600);
      }
    }
    assert.deepEqual((await list()).turns, []);
    await writeFile(path + ".new", JSON.stringify({ ...done, session_id: "sess-2" }));
    await rename(path + ".new", path);
    await assert.rejects(list(), { code: "chat_os_error" });
    await assert.rejects(transactChatStore(next), { code: "chat_turn_acceptance_read_error" });
    await writeFile(path, JSON.stringify(done));
    assert.deepEqual((await list()).turns, []);
    await writeFile(path, JSON.stringify(queued));
    assert.deepEqual((await list()).turns, [queued]);
    await assert.rejects(transactChatStore(next), /session_queue_full/);
  });
});

test("unavailable Turn inventory never grants an empty queue or creates a duplicate", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root);
    const request = { runtime_root: root, session_id: "sess-1", client_turn_id: "original",
      origin: "web", message: "correct the plan", max_pending: 1 };
    const enqueue = { ...request, op: "queue.create" };
    const original = await transactChatStore(enqueue);
    const dir = join(paths.sessionsRoot, "sess-1", "turns");
    const before = await readdir(dir);
    const session = JSON.parse(await readFile(sessionPath(paths, request.session_id), "utf8"));
    const check = async () => {
      for (const op of ["queue.list", "session.prepared_turn_request"]) {
        await assert.rejects(transactChatStore({ ...request, op }), { code: "chat_os_error" });
      }
      await assert.rejects(transactChatStore({ ...request, op: "queue.list", strict: true }),
        { code: "chat_os_error" });
      await assert.rejects(transactChatStore(enqueue), { code: "chat_turn_acceptance_read_error" });
      await assert.rejects(transactChatStore({ ...request, op: "session.accept_managed_turn",
        client_turn_id: "next", expected_updated_at: session.updated_at }),
        { code: "chat_turn_acceptance_read_error" });
    };
    await rename(dir, dir + ".saved");
    await writeFile(dir, "not a directory");
    await check();
    await rm(dir);
    await rename(dir + ".saved", dir);

    if (process.platform !== "win32" && process.getuid?.() !== 0) {
      // Listing is denied while named writes are possible.
      await chmod(dir, 0o300);
      try {
        await check();
      } finally {
        await chmod(dir, 0o700);
      }
      const path = turnPath(paths, request.session_id, String((original.turn as JsonObject).turn_id));
      await chmod(path, 0);
      try {
        await check();
      } finally {
        await chmod(path, 0o600);
      }
    }
    assert.deepEqual(await readdir(dir), before);
    const replay = await transactChatStore(enqueue);
    assert.equal(replay.created, false);
    assert.deepEqual(replay.turn, original.turn);
  });
});

test("queue replay stops at a verified match but a fresh request must verify later rows", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root);
    const request = { op: "queue.create", runtime_root: root, session_id: "sess-1",
      client_turn_id: "original", origin: "web", message: "first", max_pending: 5 };
    const turns = [];
    for (const client_turn_id of ["a", "b"]) {
      const result = await transactChatStore({ ...request, client_turn_id });
      turns.push(result.turn as JsonObject);
    }
    const dir = join(paths.sessionsRoot, "sess-1", "turns");
    const files = (await readdir(dir)).filter(name => name.endsWith(".json") && !name.endsWith(".events.json"));
    assert.equal(files.length, 2);
    const first = turns.find(turn => files[0] === turn.turn_id + ".json")!;
    await writeFile(join(dir, files[1]), "{");
    const replay = await transactChatStore({ ...request, client_turn_id: first.client_turn_id });
    assert.equal(replay.created, false);
    assert.deepEqual(replay.turn, first);
    await assert.rejects(transactChatStore(request), { code: "chat_turn_acceptance_read_error" });
    const queue = await transactChatStore({ ...request, op: "queue.list" });
    assert.deepEqual(queue.turns, [first]);
  });
});

test("createQueuedTurn discovery error emits chat_turn_acceptance_read_error", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root, "sess-bad");
    await writeFile(turnPath(paths, "sess-bad", "corrupt-1"), "{not-json", "utf8");
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.create",
          runtime_root: root,
          session_id: "sess-bad",
          client_turn_id: "c-after",
          message: "hi",
          origin: "web",
          max_pending: 5,
        }),
      (err: unknown) =>
        err instanceof Error &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_turn_acceptance_read_error",
    );
  });
});

test("fatal UTF-8 decoding, ancestor symlink rejection, and compaction no-resurrection", async () => {
  // P1 #5: strict JSONL decoding must reject invalid UTF-8 bytes
  assert.throws(
    () => decodeChatJournalLines(Buffer.from([0x7b, 0x22, 0x74, 0x22, 0x3a, 0x22, 0xe4, 0x22, 0x7d, 0x0a]), true),
    /invalid Chat journal record/,
  );

  // P1 #4: ancestor symlink containment rejects symlinked session directory
  await withTempRuntime(async (root) => {
    const outside = await mkdtemp(join(tmpdir(), "loopx-chat-outside-"));
    try {
      const paths = chatStorePaths(root);
      await mkdir(paths.sessionsRoot, { recursive: true, mode: 0o700 });
      await symlink(outside, join(paths.sessionsRoot, "sess-link"));
      await assert.rejects(
        () => assertContainedNonSymlink(paths, sessionPath(paths, "sess-link")),
        /Symbolic link/,
      );
    } finally {
      await rm(outside, { recursive: true, force: true });
    }
  });

  // Compaction no-resurrection: retrying a batch where an earlier delta was compacted leaves disk clean
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root, "sess-nores");
    const evPath = eventPath(paths, "sess-nores", "t-nores");
    await writeFile(
      evPath,
      `${JSON.stringify({ schema_version: CHAT_EVENT_SCHEMA_VERSION, sequence: 2, event_id: "2", kind: "turn.completed", payload: {}, _append_id: "aid-term" })}\n`,
      "utf8",
    );
    const retry = await transactChatStore({
      op: "event.append_batch",
      runtime_root: root,
      session_id: "sess-nores",
      turn_id: "t-nores",
      events: [
        { kind: "assistant.delta", payload: { text: "dropped" }, _append_id: "aid-delta" },
        { kind: "turn.completed", payload: {}, _append_id: "aid-term" },
      ],
    });
    assert.equal(retry.appended_count, 0);
    const rows = (await readFile(evPath, "utf8")).trim().split("\n").map((l) => JSON.parse(l) as JsonObject);
    assert.equal(rows.length, 1);
    assert.equal(rows[0].kind, "turn.completed");
  });
});

test("Round 2 regressions: symlinked turns/ingress dirs and ULP-adjacent >53-bit int equality", async () => {
  // P1 #1: symlinked sessions/<sid>/turns and sessions/<sid>/ingress directories fail closed
  await withTempRuntime(async (root) => {
    const outside = await mkdtemp(join(tmpdir(), "loopx-chat-sub-outside-"));
    try {
      const paths = chatStorePaths(root);
      await seedSession(root, "sess-sym-sub");
      const symTurns = join(paths.sessionsRoot, "sess-sym-sub", "turns");
      await rm(symTurns, { recursive: true, force: true });
      await symlink(outside, symTurns);
      await assert.rejects(
        () =>
          transactChatStore({
            op: "queue.list",
            runtime_root: root,
            session_id: "sess-sym-sub",
          }),
        /Symbolic link/,
      );
      const symIngress = join(paths.sessionsRoot, "sess-sym-sub", "ingress");
      await symlink(outside, symIngress);
      await assert.rejects(
        () =>
          transactChatStore({
            op: "receipt.loopx",
            runtime_root: root,
            session_id: "sess-sym-sub",
          }),
        /Symbolic link/,
      );
    } finally {
      await rm(outside, { recursive: true, force: true });
    }
  });

  // P1 #2: >53-bit ints differing within IEEE-754 double ULP are detected as unequal
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    const bigA = "9007199254740993123456";
    const bigB = "9007199254740993123400"; // same JS float64!
    assert.equal(Number(bigA), Number(bigB));

    await seedSession(root, "sess-ulp");
    const tPath = turnPath(paths, "sess-ulp", "t-ulp");
    await writeFile(
      tPath,
      `{"schema_version":"${CHAT_TURN_SCHEMA_VERSION}","turn_id":"t-ulp","session_id":"sess-ulp","client_turn_id":"c-ulp","status":"completed","upstream_turn_id":"up-ulp","response":{"id":${bigA}}}\n`,
      "utf8",
    );

    // retainNativeResult rejects completed_turn with ULP-equal but token-different big int
    await assert.rejects(
      () =>
        transactChatStore({
          op: "turn.retain_native_result",
          runtime_root: root,
          session_id: "sess-ulp",
          turn_id: "t-ulp",
          result: { upstream_turn_id: "up-ulp", val: 0 },
          completed_turn: {
            schema_version: CHAT_TURN_SCHEMA_VERSION,
            turn_id: "t-ulp",
            session_id: "sess-ulp",
            client_turn_id: "c-ulp",
            status: "completed",
            upstream_turn_id: "up-ulp",
            response: { id: Number(bigB) },
          },
          source_number_tokens: [[["completed_turn", "response", "id"], bigB]],
        }),
      /original completed Turn changed/,
    );

    // createQueuedTurn require_validated_session retries when session token differs within ULP
    const sPath = sessionPath(paths, "sess-ulp");
    const baseSess = JSON.parse(await readFile(sPath, "utf8")) as JsonObject;
    await writeFile(
      sPath,
      `{"schema_version":"${CHAT_SESSION_SCHEMA_VERSION}","session_id":"sess-ulp","goal_id":"g-1","agent_id":"codex","status":"ready","active_turn_id":null,"epoch_ns":${bigA},"updated_at":"${baseSess.updated_at}"}\n`,
      "utf8",
    );
    const retry = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-ulp",
      client_turn_id: "c-ulp-q",
      message: "hi",
      origin: "web",
      max_pending: 5,
      require_validated_session: true,
      validated_session: {
        schema_version: CHAT_SESSION_SCHEMA_VERSION,
        session_id: "sess-ulp",
        goal_id: "g-1",
        agent_id: "codex",
        status: "ready",
        active_turn_id: null,
        epoch_ns: Number(bigB),
        updated_at: baseSess.updated_at,
      },
      source_number_tokens: [[["validated_session", "epoch_ns"], bigB]],
    });
    assert.equal(retry.retry_validate_session, true);
  });
});

test("jsonDeepEqualWithNumbers matches Python == and event/queue/turn replay rejects >53-bit ULP conflicts", async () => {
  const bigA = "9007199254740993123456";
  const bigB = "9007199254740993123400";
  const mkNum = (v: number, tok: string): { obj: JsonObject; nums: WeakMap<object, Map<string, string>> } => {
    const obj: JsonObject = { n: v };
    const nums = new WeakMap<object, Map<string, string>>();
    nums.set(obj, new Map([["n", tok]]));
    return { obj, nums };
  };
  const one = mkNum(1, "1");
  const oneFloat = mkNum(1, "1.0");
  const negZero = mkNum(-0, "-0.0");
  const zero = mkNum(0, "0");
  const hundred = mkNum(100, "100");
  const hundredExp = mkNum(100, "1e2");
  const aBig = mkNum(Number(bigA), bigA);
  const bBig = mkNum(Number(bigB), bigB);
  assert.equal(jsonDeepEqualWithNumbers(one.obj, one.nums, oneFloat.obj, oneFloat.nums), true);
  assert.equal(jsonDeepEqualWithNumbers(negZero.obj, negZero.nums, zero.obj, zero.nums), true);
  assert.equal(jsonDeepEqualWithNumbers(hundred.obj, hundred.nums, hundredExp.obj, hundredExp.nums), true);
  assert.equal(jsonDeepEqualWithNumbers(aBig.obj, aBig.nums, bBig.obj, bBig.nums), false);
  assert.equal(jsonDeepEqualWithNumbers({ n: true }, undefined, one.obj, one.nums), false);

  await withTempRuntime(async (root) => {
    await seedSession(root, "sess-eq");
    // event.append_completed_response accepts 1 == 1.0 and rejects bigA != bigB
    const firstEv = await transactChatStore({
      op: "event.append_completed_response",
      runtime_root: root,
      session_id: "sess-eq",
      turn_id: "t-ev-eq",
      idempotent: true,
      response: { message: "ok", count: 1, big_id: Number(bigA) },
      source_number_tokens: [
        [["count"], "1"],
        [["big_id"], bigA],
      ],
    });
    assert.equal(firstEv.appended_count, 1);

    const replaySame = await transactChatStore({
      op: "event.append_completed_response",
      runtime_root: root,
      session_id: "sess-eq",
      turn_id: "t-ev-eq",
      idempotent: true,
      response: { message: "ok", count: 1, big_id: Number(bigA) },
      source_number_tokens: [
        [["count"], "1.0"],
        [["big_id"], bigA],
      ],
    });
    assert.equal(replaySame.appended_count, 0);

    await assert.rejects(
      () =>
        transactChatStore({
          op: "event.append_completed_response",
          runtime_root: root,
          session_id: "sess-eq",
          turn_id: "t-ev-eq",
          idempotent: true,
          response: { message: "ok", count: 1, big_id: Number(bigB) },
          source_number_tokens: [
            [["count"], "1"],
            [["big_id"], bigB],
          ],
        }),
      /conflicts with response/,
    );

    // queue.create replay rejects >53-bit ULP difference in external_agent_target
    const created = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-eq",
      client_turn_id: "c-eq-big",
      message: "hi",
      origin: "external",
      max_pending: 5,
      external_agent_target: { id: Number(bigA) },
      source_number_tokens: [[["external_agent_target", "id"], bigA]],
    });
    assert.equal(created.created, true);

    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.create",
          runtime_root: root,
          session_id: "sess-eq",
          client_turn_id: "c-eq-big",
          message: "hi",
          origin: "external",
          max_pending: 5,
          external_agent_target: { id: Number(bigB) },
          source_number_tokens: [[["external_agent_target", "id"], bigB]],
        }),
      /different request/,
    );

    // turn.update allows FIRST write of collaboration_answer with >53-bit int,
    // allows identical replay, and rejects >53-bit ULP conflict
    const paths = chatStorePaths(root);
    const peerPath = turnPath(paths, "sess-eq", "t-peer-eq");
    await writeFile(
      peerPath,
      `{"schema_version":"${CHAT_TURN_SCHEMA_VERSION}","turn_id":"t-peer-eq","session_id":"sess-eq","client_turn_id":"cp-1","status":"completed","origin":"peer","collaboration_request":{"id":"r1"}}\n`,
      "utf8",
    );
    const firstWrite = await transactChatStore({
      op: "turn.update",
      runtime_root: root,
      session_id: "sess-eq",
      turn_id: "t-peer-eq",
      changes: { collaboration_answer: { id: Number(bigA) } },
      source_number_tokens: [[["collaboration_answer", "id"], bigA]],
    });
    assert.ok(firstWrite.turn);
    const replayWrite = await transactChatStore({
      op: "turn.update",
      runtime_root: root,
      session_id: "sess-eq",
      turn_id: "t-peer-eq",
      changes: { collaboration_answer: { id: Number(bigA) } },
      source_number_tokens: [[["collaboration_answer", "id"], bigA]],
    });
    assert.ok(replayWrite.turn);
    await assert.rejects(
      () =>
        transactChatStore({
          op: "turn.update",
          runtime_root: root,
          session_id: "sess-eq",
          turn_id: "t-peer-eq",
          changes: { collaboration_answer: { id: Number(bigB) } },
          source_number_tokens: [[["collaboration_answer", "id"], bigB]],
        }),
      /immutable/,
    );
  });
});

test("compareChronology sorts mixed microsecond and millisecond ISO timestamps identically to Python", () => {
  assert.ok(compareChronology("2026-12-26T06:00:00.123001Z", "2026-12-26T06:00:00.123Z") > 0);
  assert.ok(compareChronology("2026-12-26T06:00:00.123455Z", "2026-12-26T06:00:00.123456Z") < 0);
  // Identical instants fall back to raw string tiebreak, matching Python chronology_key(value)
  assert.ok(compareChronology("2026-12-26T06:00:00.123000Z", "2026-12-26T06:00:00.123Z") < 0);
  assert.ok(compareChronology("2026-12-26T06:00:00.500+00:00", "2026-12-26T06:00:00.5Z") < 0);
  assert.equal(compareChronology("2026-12-26T06:00:00.123456Z", "2026-12-26T06:00:00.123456Z"), 0);
});

test("withChatLocks checks containment before creating lock markers and handler rejects missing required params", async () => {
  await withTempRuntime(async (root) => {
    const outside = await mkdtemp(join(tmpdir(), "loopx-chat-outside-"));
    try {
      const paths = chatStorePaths(root);
      const escapedTarget = join(outside, "escape.json");
      await assert.rejects(
        () => withChatLocks(paths, [escapedTarget], async () => "bad"),
        /escapes runtime root/,
      );
      await assert.rejects(
        () => readFile(`${escapedTarget}.ts-effect.lock`, "utf8"),
        { code: "ENOENT" },
      );

      await assert.rejects(
        () => transactChatStore({ op: "queue.list", session_id: "sess-1" }),
        /runtime_root/,
      );
      await assert.rejects(
        () => transactChatStore({ op: "queue.list", runtime_root: root }),
        /session_id/,
      );
      await assert.rejects(
        () => transactChatStore({ op: "turn.load", runtime_root: root, session_id: "sess-1" }),
        /turn_id/,
      );
    } finally {
      await rm(outside, { recursive: true, force: true });
    }
  });
});

test("queue.reorder persists FIFO order, preserves concurrent non-web tail, and maps validation/conflict errors", async () => {
  await withTempRuntime(async (root) => {
    await transactChatStore({
      op: "session.create",
      runtime_root: root,
      session_id: "sess-reorder",
      goal_id: "g-reorder",
      agent_id: "codex",
      adapter_kind: "codex_app_server",
      upstream_thread_id: "thr-reorder",
    });

    const active = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-reorder",
      client_turn_id: "c-active",
      message: "active",
      origin: "web",
      max_pending: 10,
    });
    const activeId = String((active.turn as { turn_id: string }).turn_id);
    const claimed = await transactChatStore({
      op: "session.claim_next_queued_turn",
      runtime_root: root,
      session_id: "sess-reorder",
      host_claim_id: "claim-active",
    });
    assert.equal((claimed.turn as { turn_id: string }).turn_id, activeId);

    const createTurn = async (clientId: string, origin = "web") => {
      const res = await transactChatStore({
        op: "queue.create",
        runtime_root: root,
        session_id: "sess-reorder",
        client_turn_id: clientId,
        message: clientId,
        origin,
        max_pending: 10,
      });
      return String((res.turn as { turn_id: string }).turn_id);
    };
    const id1 = await createTurn("q-1");
    const id2 = await createTurn("q-2");
    const id3 = await createTurn("q-3");

    const listIds = async () => {
      const res = await transactChatStore({
        op: "queue.list",
        runtime_root: root,
        session_id: "sess-reorder",
      });
      return (res.turns as Array<{ turn_id: string }>).map((t) => t.turn_id);
    };
    assert.deepEqual(await listIds(), [id1, id2, id3]);

    const reordered = await transactChatStore({
      op: "queue.reorder",
      runtime_root: root,
      session_id: "sess-reorder",
      request: { turn_ids: [id3, id1, id2] },
    });
    assert.deepEqual(reordered.result, { session_id: "sess-reorder", turn_ids: [id3, id1, id2] });
    assert.deepEqual(await listIds(), [id3, id1, id2]);

    // Concurrent non-web arrival not in request stays untouched at the tail.
    const larkId = await createTurn("q-lark", "lark");
    const partial = await transactChatStore({
      op: "queue.reorder",
      runtime_root: root,
      session_id: "sess-reorder",
      request: { turn_ids: [id2, id3, id1] },
    });
    assert.deepEqual(partial.result, { session_id: "sess-reorder", turn_ids: [id2, id3, id1, larkId] });
    assert.deepEqual(await listIds(), [id2, id3, id1, larkId]);

    // Reordering a non-web turn explicitly fails with queue_mutation_source_unavailable.
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [larkId, id2] },
        }),
      /queue_mutation_source_unavailable/,
    );

    // Omitting a protected head turn (pending _acceptance / _queue_mutation / _queue_steering)
    // must NOT push it behind a later requested web turn.
    const paths = chatStorePaths(root);
    const t2Path = turnPath(paths, "sess-reorder", id2);
    const t2Raw = JSON.parse(await readFile(t2Path, "utf8")) as Record<string, unknown>;
    await writeFile(t2Path, JSON.stringify({ ...t2Raw, _acceptance: { state: "pending" } }), "utf8");
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [id2, id3] },
        }),
      /queue_mutation_source_unavailable/,
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [id3] },
        }),
      /queue_mutation_source_unavailable/,
    );
    await writeFile(
      t2Path,
      JSON.stringify({
        ...t2Raw,
        _queue_mutation: { operation_id: "op-mut", action: "edit", expected_revision: 0, input_revision: 1, message: "edited" },
      }),
      "utf8",
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [id2, id3] },
        }),
      /queue_mutation_in_progress/,
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [id3] },
        }),
      /queue_mutation_in_progress/,
    );
    await writeFile(
      t2Path,
      JSON.stringify({
        ...t2Raw,
        _queue_steering: {
          schema_version: "loopx_chat_queue_steering_v1",
          status: "pending",
          client_ingress_id: "ing-1",
          target_turn_id: activeId,
          operation_id: "op-steer",
        },
      }),
      "utf8",
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [id3] },
        }),
      /queue_steering_in_progress/,
    );
    await writeFile(t2Path, JSON.stringify(t2Raw), "utf8");

    // Reordering a web turn past an omitted non-web head turn must be rejected too.
    const headLarkOrder = [larkId, id2, id3, id1];
    const sPath = sessionPath(paths, "sess-reorder");
    const sessBeforeHead = JSON.parse(await readFile(sPath, "utf8")) as Record<string, unknown>;
    await writeFile(sPath, JSON.stringify({ ...sessBeforeHead, queue_order: headLarkOrder }), "utf8");
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [id2] },
        }),
      /queue_mutation_source_unavailable/,
    );
    // Restore original order and verify exact numeric tokens (>53-bit int & float) survive queue.reorder.
    const bigIntToken = "9007199254740993";
    const floatToken = "1.0";
    const sessBaseJson = JSON.stringify({ ...sessBeforeHead, queue_order: [id2, id3, id1, larkId] });
    await writeFile(
      sPath,
      `${sessBaseJson.slice(0, -1)},"big_id":${bigIntToken},"ratio":${floatToken}}\n`,
      "utf8",
    );
    await transactChatStore({
      op: "queue.reorder",
      runtime_root: root,
      session_id: "sess-reorder",
      request: { turn_ids: [id2, id3, id1] },
    });
    const rawAfterReorder = await readFile(sPath, "utf8");
    assert.match(rawAfterReorder, new RegExp(`"big_id":\\s*${bigIntToken}(?:,|})`));
    assert.match(rawAfterReorder, /"ratio":\s*1\.0(?:,|})/);

    // Invalid requests map to chat value errors (HTTP 400).
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [id1, id1] },
        }),
      (err: unknown) =>
        err instanceof Error &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_value_error",
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [] },
        }),
      (err: unknown) =>
        err instanceof Error &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_value_error",
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: ["   "] },
        }),
      (err: unknown) =>
        err instanceof Error &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_value_error",
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [` ${id1}`] },
        }),
      (err: unknown) =>
        err instanceof Error &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_value_error",
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [id1], extra: true },
        }),
      (err: unknown) =>
        err instanceof Error &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_value_error",
    );

    // Missing session maps to chat key error (HTTP 404).
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-missing",
          request: { turn_ids: [id1] },
        }),
      (err: unknown) =>
        err instanceof Error &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_key_error",
    );

    // Active turn is rejected with queue_turn_already_started (HTTP 409).
    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.reorder",
          runtime_root: root,
          session_id: "sess-reorder",
          request: { turn_ids: [activeId, id2] },
        }),
      /queue_turn_already_started/,
    );

    // Finishing active turn lets claim_next_queued_turn honor the persisted order.
    await transactChatStore({
      op: "session.release_active_turn",
      runtime_root: root,
      session_id: "sess-reorder",
      turn_id: activeId,
    });
    await transactChatStore({
      op: "turn.update",
      runtime_root: root,
      session_id: "sess-reorder",
      turn_id: activeId,
      changes: { status: "completed" },
    });
    const nextClaimed = await transactChatStore({
      op: "session.claim_next_queued_turn",
      runtime_root: root,
      session_id: "sess-reorder",
      host_claim_id: "claim-next",
    });
    assert.equal((nextClaimed.turn as { turn_id: string }).turn_id, id2);
    assert.deepEqual(await listIds(), [id3, id1, larkId]);
  });
});

test("queue.list returns TS-selected input_mutation_allowed_ids for owner_instruction, reserved, malformed, and closed sessions", async () => {
  await withTempRuntime(async (root) => {
    const paths = chatStorePaths(root);
    await seedSession(root, "sess-mut", { status: "ready" });
    const makeManagedTurn = async (clientId: string, workKind: string) => {
      const created = await transactChatStore({
        op: "queue.create",
        runtime_root: root,
        session_id: "sess-mut",
        client_turn_id: clientId,
        message: `msg-${clientId}`,
        origin: "web",
        managed_instruction: {
          operation: "native_turn",
          work_kind: workKind,
        },
        max_pending: 10,
      });
      return created.turn as JsonObject;
    };

    const ownerTurn = await makeManagedTurn("owner-1", "owner_instruction");
    const nonOwnerTurn = await makeManagedTurn("adv-1", "goal_advance");
    const pendingSteer = await makeManagedTurn("owner-steer", "owner_instruction");
    const pendingMut = await makeManagedTurn("owner-mut", "owner_instruction");
    const nullFlagTurn = await makeManagedTurn("owner-null", "owner_instruction");

    const ownerId = String(ownerTurn.turn_id);
    const nonOwnerId = String(nonOwnerTurn.turn_id);
    const pendingSteerId = String(pendingSteer.turn_id);
    const pendingMutId = String(pendingMut.turn_id);
    const nullFlagId = String(nullFlagTurn.turn_id);

    await atomicWriteChatJson(
      turnPath(paths, "sess-mut", pendingSteerId),
      {
        ...pendingSteer,
        _queue_steering: {
          schema_version: "loopx_chat_queue_steering_v1",
          status: "pending",
          target_turn_id: "active-1",
          client_ingress_id: "s-1",
          operation_id: "op-steer-1",
        },
      },
      { paths },
    );
    await atomicWriteChatJson(
      turnPath(paths, "sess-mut", pendingMutId),
      { ...pendingMut, _queue_mutation: { action: "edit", expected_revision: 0, operation_id: "m-1", input_revision: 1, message: "pending" } },
      { paths },
    );
    await atomicWriteChatJson(
      turnPath(paths, "sess-mut", nullFlagId),
      { ...nullFlagTurn, loopx_execution: null },
      { paths },
    );

    const listed = await transactChatStore({
      op: "queue.list",
      runtime_root: root,
      session_id: "sess-mut",
      include_reserved: true,
    });
    assert.deepEqual(
      new Set((listed.turns as JsonObject[]).map((row) => row.turn_id)),
      new Set([ownerId, nonOwnerId, pendingSteerId, pendingMutId, nullFlagId]),
    );
    assert.deepEqual(listed.input_mutation_allowed_ids, [ownerId]);

    const edited = await transactChatStore({
      op: "queue.mutate",
      runtime_root: root,
      session_id: "sess-mut",
      turn_id: ownerId,
      request: { operation_id: "edit-owner-1", expected_revision: 0, action: "edit", message: "updated owner" },
    });
    assert.equal((edited.result as JsonObject).input_revision, 1);

    await assert.rejects(
      () =>
        transactChatStore({
          op: "queue.mutate",
          runtime_root: root,
          session_id: "sess-mut",
          turn_id: nonOwnerId,
          request: { operation_id: "edit-non-owner-1", expected_revision: 0, action: "edit", message: "nope" },
        }),
      /queue_mutation_source_unavailable/,
    );

    await transactChatStore({
      op: "session.update",
      runtime_root: root,
      session_id: "sess-mut",
      changes: { status: "closed" },
    });
    const closedList = await transactChatStore({
      op: "queue.list",
      runtime_root: root,
      session_id: "sess-mut",
      include_reserved: true,
    });
    assert.deepEqual(closedList.input_mutation_allowed_ids, []);
  });
});
