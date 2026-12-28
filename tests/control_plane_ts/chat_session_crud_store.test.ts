import assert from "node:assert/strict";
import { mkdir, mkdtemp, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { transactChatStore } from "../../loopx/control_plane/chat/chat_store_handler.ts";
import {
  CHAT_TURN_SCHEMA_VERSION,
  atomicWriteChatJson,
  chatStorePaths,
  eventPath,
  messagesPath,
  sessionPath,
  turnPath,
} from "../../loopx/control_plane/chat/chat_store_io.ts";
import { CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA } from "../../loopx/control_plane/turn_driver/chat_turn_acceptance.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";

async function withTempRuntime(fn: (root: string) => Promise<void>): Promise<void> {
  const root = await mkdtemp(join(tmpdir(), "loopx-chat-crud-ts-"));
  try {
    await fn(root);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

async function createManagedSession(
  root: string,
  overrides: JsonObject = {},
): Promise<JsonObject> {
  const res = await transactChatStore({
    op: "session.create",
    runtime_root: root,
    goal_id: "g-1",
    agent_id: "codex",
    adapter_kind: "codex_app_server",
    upstream_thread_id: "thread-1",
    upstream_mode: "chat",
    ...overrides,
  });
  return res.session as JsonObject;
}

test("session CRUD: create with initial_input, load, public, snapshot, consume initial_input", async () => {
  await withTempRuntime(async (root) => {
    const workDir = join(root, "workspace");
    await mkdir(workDir, { recursive: true });
    const created = await createManagedSession(root, {
      session_id: "sess-init",
      managed_agent_id: "codex",
      managed_workspace_path: workDir,
      channel_id: "agent.codex",
      initial_input: { text: "hello initial", attachments: [] },
    });
    assert.equal(created.session_id, "sess-init");
    assert.equal(created.status, "ready");
    assert.equal(created.channel_id, "agent.codex");

    const init = await transactChatStore({
      op: "session.load_initial_input",
      runtime_root: root,
      session_id: "sess-init",
    });
    assert.deepEqual(init.initial_input, { text: "hello initial", attachments: [] });

    await transactChatStore({
      op: "session.consume_initial_input",
      runtime_root: root,
      session_id: "sess-init",
      turn_id: "turn-1",
    });
    const afterConsume = await transactChatStore({
      op: "session.load_initial_input",
      runtime_root: root,
      session_id: "sess-init",
    });
    assert.equal(afterConsume.initial_input, null);

    // Invalid project/steward context rejected directly in-process
    await assert.rejects(
      () =>
        createManagedSession(root, {
          goal_id: "should-be-null",
          project_context: {
            kind: "project_workspace",
            project_ref: "a".repeat(24),
            workspace_path: workDir,
            audience: "local_owner",
            grant: "workspace_write",
          },
          channel_id: `project.${"a".repeat(24)}`,
        }),
      /exact channel and no Goal/,
    );

    const loaded = await transactChatStore({
      op: "session.load",
      runtime_root: root,
      session_id: "sess-init",
    });
    assert.equal((loaded.session as JsonObject).session_id, "sess-init");

    const pub = await transactChatStore({
      op: "session.public",
      runtime_root: root,
      session: created,
    });
    const pubSess = pub.session as JsonObject;
    assert.equal(pubSess.resumable, true);
    assert.equal(pubSess.transcript_revision, null);

    const snap = await transactChatStore({
      op: "session.snapshot",
      runtime_root: root,
      session_id: "sess-init",
      strict_messages: true,
    });
    assert.equal(snap.ok, true);
    assert.deepEqual(snap.messages, []);
    assert.equal(snap.active_turn, null);
  });
});

test("session.update enforces conflicts, unknown fields, and prefix immutability", async () => {
  await withTempRuntime(async (root) => {
    const sess = await createManagedSession(root, { session_id: "sess-upd" });
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.update",
          runtime_root: root,
          session_id: "sess-upd",
          changes: { nope_field: 1 },
        }),
      /unsupported chat session fields/,
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.update",
          runtime_root: root,
          session_id: "sess-upd",
          expected_updated_at: "1999-01-01T00:00:00.000Z",
          changes: { last_error_code: "x" },
        }),
      /changed before update/,
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.update",
          runtime_root: root,
          session_id: "sess-upd",
          expected_agent_id: "other-agent",
          changes: { last_error_code: "x" },
        }),
      /executor changed before update/,
    );
    const updated = await transactChatStore({
      op: "session.update",
      runtime_root: root,
      session_id: "sess-upd",
      expected_updated_at: sess.updated_at,
      changes: {
        upstream_context_history: [
          { thread_id: "t-old", manager_context_version: 1 },
        ],
      },
    });
    assert.equal(
      ((updated.session as JsonObject).upstream_context_history as unknown[]).length,
      1,
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.update",
          runtime_root: root,
          session_id: "sess-upd",
          changes: { upstream_context_history: [] },
        }),
      /preserve its prior prefix/,
    );
  });
});

test("session.reserve_outcome_request preserves >53-bit ints and detects conflicts", async () => {
  await withTempRuntime(async (root) => {
    await createManagedSession(root, { session_id: "sess-res" });
    const bigIntStr = "9007199254740993";
    const reqPayload: JsonObject = {
      id: 9007199254740992,
      work_kind: "task",
    };
    const first = await transactChatStore({
      op: "session.reserve_outcome_request",
      runtime_root: root,
      session_id: "sess-res",
      turn_id: "turn-1",
      operation_id: "op-1",
      request: reqPayload,
      source_number_tokens: [[["request", "id"], bigIntStr]],
    });
    const tokens = first.source_number_tokens as [[string[], string]];
    assert.ok(tokens.some(([, tok]) => tok === bigIntStr));

    const replay = await transactChatStore({
      op: "session.reserve_outcome_request",
      runtime_root: root,
      session_id: "sess-res",
      turn_id: "turn-1",
      operation_id: "op-1",
      request: reqPayload,
      source_number_tokens: [[["request", "id"], bigIntStr]],
    });
    assert.equal(
      (replay.reservation as JsonObject).source_ref,
      (first.reservation as JsonObject).source_ref,
    );

    // Adjacent >53-bit integer rounds to the same IEEE-754 double (9007199254740992) -> must conflict
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.reserve_outcome_request",
          runtime_root: root,
          session_id: "sess-res",
          turn_id: "turn-1",
          operation_id: "op-1",
          request: reqPayload,
          source_number_tokens: [[["request", "id"], "9007199254740992"]],
        }),
      /conflict/,
    );
  });
});

test("interleaved sessions decode an unchanged return journal only once", async (t) => {
  await withTempRuntime(async (root) => {
    for (const session_id of ["origin", "other"]) {
      await createManagedSession(root, { session_id });
      await transactChatStore({
        op: "session.append_message", runtime_root: root, session_id, role: "agent", text: session_id,
      });
    }
    const original = (await readFile(messagesPath(chatStorePaths(root), "origin"), "utf8")).trim();
    const decode = t.mock.method(TextDecoder.prototype, "decode");
    for (const session_id of ["origin", "other", "origin"]) {
      const result = await transactChatStore({
        op: "session.messages", runtime_root: root, session_id, strict: true,
      });
      assert.equal((result.messages as JsonObject[])[0]?.text, session_id);
    }
    assert.equal(decode.mock.calls.filter(call => call.result === original).length, 1);
  });
});

test("messages: append, idempotent replay, >53-bit conflict, read_history_message, cache", async () => {
  await withTempRuntime(async (root) => {
    await createManagedSession(root, { session_id: "sess-msg" });
    const m1 = await transactChatStore({
      op: "session.append_message",
      runtime_root: root,
      session_id: "sess-msg",
      role: "agent",
      text: "draft",
      message_id: "m-1",
      goal_draft: { seq: 9007199254740992 },
      source_number_tokens: [[["goal_draft", "seq"], "9007199254740993"]],
    });
    assert.equal((m1.message as JsonObject).message_id, "m-1");

    const replay = await transactChatStore({
      op: "session.append_message",
      runtime_root: root,
      session_id: "sess-msg",
      role: "agent",
      text: "draft",
      message_id: "m-1",
      goal_draft: { seq: 9007199254740992 },
      source_number_tokens: [[["goal_draft", "seq"], "9007199254740993"]],
    });
    assert.equal(
      (replay.message as JsonObject).created_at,
      (m1.message as JsonObject).created_at,
    );

    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.append_message",
          runtime_root: root,
          session_id: "sess-msg",
          role: "agent",
          text: "draft",
          message_id: "m-1",
          goal_draft: { seq: 9007199254740992 },
          source_number_tokens: [[["goal_draft", "seq"], "9007199254740992"]],
        }),
      /conflicts/,
    );

    const listed = await transactChatStore({
      op: "session.messages",
      runtime_root: root,
      session_id: "sess-msg",
      strict: true,
    });
    assert.equal((listed.messages as unknown[]).length, 1);
    assert.equal(typeof listed.journal_sha256, "string");
    assert.equal((listed.journal_sha256 as string).length, 64);

    const single = await transactChatStore({
      op: "session.read_history_message",
      runtime_root: root,
      session_id: "sess-msg",
      message_id: "m-1",
    });
    assert.equal((single.message as JsonObject).message_id, "m-1");

    // git_changes participates in explicit message_id replay conflict detection
    const g1 = await transactChatStore({
      op: "session.append_message",
      runtime_root: root,
      session_id: "sess-msg",
      role: "agent",
      text: "done",
      message_id: "m-git",
      git_changes: { branch: "main", added: 2, removed: 0 },
    });
    const gReplay = await transactChatStore({
      op: "session.append_message",
      runtime_root: root,
      session_id: "sess-msg",
      role: "agent",
      text: "done",
      message_id: "m-git",
      git_changes: { branch: "main", added: 2, removed: 0 },
    });
    assert.equal(
      (gReplay.message as JsonObject).created_at,
      (g1.message as JsonObject).created_at,
    );
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.append_message",
          runtime_root: root,
          session_id: "sess-msg",
          role: "agent",
          text: "done",
          message_id: "m-git",
          git_changes: { branch: "main", added: 9, removed: 1 },
        }),
      (err: unknown) => {
        const record = err as { code?: string; message?: string };
        return record?.code === "chat_message_conflict" && /git_changes/.test(String(record?.message));
      },
    );

    // Empty {} git_changes normalizes to null on replay (no false conflict vs omitted or historical {})
    const gOmitted = await transactChatStore({
      op: "session.append_message",
      runtime_root: root,
      session_id: "sess-msg",
      role: "agent",
      text: "no-diff",
      message_id: "m-git-empty",
    });
    assert.equal("git_changes" in (gOmitted.message as JsonObject), false);
    const gEmptyReplay = await transactChatStore({
      op: "session.append_message",
      runtime_root: root,
      session_id: "sess-msg",
      role: "agent",
      text: "no-diff",
      message_id: "m-git-empty",
      git_changes: {},
    });
    assert.equal(
      (gEmptyReplay.message as JsonObject).created_at,
      (gOmitted.message as JsonObject).created_at,
    );

    // On-disk invalid JSONL triggers strict error, lenient skips
    const paths = chatStorePaths(root);
    await writeFile(messagesPath(paths, "sess-msg"), '{"message_id":"ok"}\nnot-json\n', "utf8");
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.messages",
          runtime_root: root,
          session_id: "sess-msg",
          strict: true,
        }),
      /invalid Chat journal record/,
    );
    const lenient = await transactChatStore({
      op: "session.messages",
      runtime_root: root,
      session_id: "sess-msg",
      strict: false,
    });
    assert.equal((lenient.messages as unknown[]).length, 1);
  });
});

test("accept_managed_turn runs in-process planner: create, replay, conflict, repair, active conflict", async () => {
  await withTempRuntime(async (root) => {
    await createManagedSession(root, { session_id: "sess-acc" });
    const first = await transactChatStore({
      op: "session.accept_managed_turn",
      runtime_root: root,
      session_id: "sess-acc",
      client_turn_id: "c-1",
      message: "run this",
      origin: "web",
    });
    assert.equal(first.created, true);
    assert.equal(first.dispatch_required, true);
    const turn = first.turn as JsonObject;
    const tid = String(turn.turn_id);
    assert.equal(turn.status, "queued");
    assert.equal(Object.hasOwn(turn, "_acceptance"), false);

    // Idempotent replay
    const replay = await transactChatStore({
      op: "session.accept_managed_turn",
      runtime_root: root,
      session_id: "sess-acc",
      client_turn_id: "c-1",
      message: "run this",
      origin: "web",
    });
    assert.equal(replay.created, false);
    assert.equal(replay.dispatch_required, true);
    assert.equal((replay.turn as JsonObject).turn_id, tid);

    // Request conflict
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.accept_managed_turn",
          runtime_root: root,
          session_id: "sess-acc",
          client_turn_id: "c-1",
          message: "different",
          origin: "web",
        }),
      /different request/,
    );

    // Active turn conflict
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.accept_managed_turn",
          runtime_root: root,
          session_id: "sess-acc",
          client_turn_id: "c-2",
          message: "second",
          origin: "web",
        }),
      new RegExp(tid),
    );

    // Verify transcript + turn.queued event written durably
    const paths = chatStorePaths(root);
    const msgText = await readFile(messagesPath(paths, "sess-acc"), "utf8");
    assert.match(msgText, /run this/);
    const evText = await readFile(eventPath(paths, "sess-acc", tid), "utf8");
    assert.match(evText, /turn\.queued/);

    // Release active turn after completing it, then verify prepared capsule check
    await atomicWriteChatJson(
      turnPath(paths, "sess-acc", tid),
      { ...turn, status: "completed", completed_at: new Date().toISOString() },
      { paths },
    );
    const rel = await transactChatStore({
      op: "session.release_active_turn",
      runtime_root: root,
      session_id: "sess-acc",
      turn_id: tid,
    });
    assert.equal(rel.released, true);

    const prepTurnId = "prep-turn-1";
    await atomicWriteChatJson(
      turnPath(paths, "sess-acc", prepTurnId),
      {
        schema_version: CHAT_TURN_SCHEMA_VERSION,
        turn_id: prepTurnId,
        session_id: "sess-acc",
        client_turn_id: "c-prep",
        status: "queued",
        message: "prep msg",
        origin: "web",
        _acceptance: {
          schema_version: CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA,
          phase: "prepared",
          request_sha256: `sha256:${"0".repeat(64)}`,
          message_id: "m-prep",
          display_message: "prep msg",
          attachments: null,
        },
      },
      { paths },
    );
    const prepReq = await transactChatStore({
      op: "session.prepared_turn_request",
      runtime_root: root,
      session_id: "sess-acc",
    });
    assert.equal((prepReq.request as JsonObject).client_turn_id, "c-prep");
  });
});

test("claim_next_queued_turn and close_if_idle and prepare/restore lifecycle", async () => {
  await withTempRuntime(async (root) => {
    await createManagedSession(root, {
      session_id: "sess-att",
      session_mode: "attached_host",
      host_surface: "cli",
    });
    const q1 = await transactChatStore({
      op: "queue.create",
      runtime_root: root,
      session_id: "sess-att",
      client_turn_id: "qc-1",
      message: "queued work",
      origin: "web",
      max_pending: 4,
    });
    const tid = String((q1.turn as JsonObject).turn_id);

    // Cannot close with pending queue
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.close_if_idle",
          runtime_root: root,
          session_id: "sess-att",
          expected_mode: "attached_host",
          queue_error: "attached_session_queue_pending",
        }),
      /attached_session_queue_pending/,
    );

    const claimed = await transactChatStore({
      op: "session.claim_next_queued_turn",
      runtime_root: root,
      session_id: "sess-att",
      host_claim_id: "claim-1",
    });
    assert.equal((claimed.turn as JsonObject).turn_id, tid);
    assert.equal((claimed.turn as JsonObject).status, "running");

    // Duplicate claim replay
    const replayed = await transactChatStore({
      op: "session.claim_next_queued_turn",
      runtime_root: root,
      session_id: "sess-att",
      host_claim_id: "claim-1",
    });
    assert.equal((replayed.turn as JsonObject).turn_id, tid);

    // Complete and close
    await transactChatStore({
      op: "turn.update",
      runtime_root: root,
      session_id: "sess-att",
      turn_id: tid,
      changes: { status: "completed", completed_at: new Date().toISOString() },
    });
    const closed = await transactChatStore({
      op: "session.close_if_idle",
      runtime_root: root,
      session_id: "sess-att",
      expected_mode: "attached_host",
    });
    assert.equal(closed.closed, true);
  });
});

test("ancestor symlink fails closed and concurrent session updates serialize", async () => {
  await withTempRuntime(async (root) => {
    const outside = await mkdtemp(join(tmpdir(), "loopx-chat-outside-"));
    try {
      await createManagedSession(root, { session_id: "sess-safe" });
      const paths = chatStorePaths(root);
      const linkPath = join(paths.sessionsRoot, "sess-link");
      await symlink(outside, linkPath);

      await assert.rejects(
        () =>
          transactChatStore({
            op: "session.load",
            runtime_root: root,
            session_id: "sess-link",
          }),
        /Symbolic link/,
      );
      await assert.rejects(
        () =>
          transactChatStore({
            op: "session.messages",
            runtime_root: root,
            session_id: "sess-link",
            strict: true,
          }),
        /Symbolic link/,
      );

      // Concurrent accept_managed_turn: exactly 1 succeeds, 1 hits active conflict
      const results = await Promise.allSettled([
        transactChatStore({
          op: "session.accept_managed_turn",
          runtime_root: root,
          session_id: "sess-safe",
          client_turn_id: "race-1",
          message: "one",
          origin: "web",
        }),
        transactChatStore({
          op: "session.accept_managed_turn",
          runtime_root: root,
          session_id: "sess-safe",
          client_turn_id: "race-2",
          message: "two",
          origin: "web",
        }),
      ]);
      assert.equal(results.filter((r) => r.status === "fulfilled").length, 1);
      assert.equal(results.filter((r) => r.status === "rejected").length, 1);

      // Verify candidate/list/iter_metadata work alongside a symlinked entry
      const listRes = await transactChatStore({
        op: "session.list",
        runtime_root: root,
        goal_id: "g-1",
      });
      assert.equal((listRes.sessions as unknown[]).length, 1);
      const meta = await transactChatStore({
        op: "session.iter_metadata",
        runtime_root: root,
      });
      assert.equal((meta.entries as unknown[]).length, 1);
      assert.ok((meta.errors as unknown[]).length >= 0);
      assert.ok(sessionPath(paths, "sess-safe").endsWith("session.json"));
    } finally {
      await rm(outside, { recursive: true, force: true });
    }
  });
});

test("accept_managed_turn fails closed on corrupt turn JSON with acceptance read error", async () => {
  await withTempRuntime(async (root) => {
    await createManagedSession(root, { session_id: "sess-corrupt" });
    const paths = chatStorePaths(root);
    await writeFile(turnPath(paths, "sess-corrupt", "bad-turn"), "{", "utf8");
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.accept_managed_turn",
          runtime_root: root,
          session_id: "sess-corrupt",
          client_turn_id: "c-new",
          message: "should fail closed",
          origin: "web",
        }),
      (err: unknown) =>
        typeof err === "object" &&
        err !== null &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_turn_acceptance_read_error",
    );
  });
});

test("review regressions: top-level update tokens, archive_check tokens, source_ref parity, symlinks, public null sub", async () => {
  const { createHash } = await import("node:crypto");
  await withTempRuntime(async (root) => {
    await createManagedSession(root, { session_id: "sess-rev" });

    // P1 #3: top-level source_number_tokens on updateSession changes
    const upd = await transactChatStore({
      op: "session.update",
      runtime_root: root,
      session_id: "sess-rev",
      changes: { manager_context_version: 9007199254740992, coordination_context_version: 10 },
      source_number_tokens: [
        [["manager_context_version"], "9007199254740993"],
        [["coordination_context_version"], "10.0"],
      ],
    });
    const updTokens = upd.source_number_tokens as [[string[], string]];
    assert.ok(updTokens.some(([p, t]) => p.join(".") === "session.manager_context_version" && t === "9007199254740993"));
    assert.ok(updTokens.some(([p, t]) => p.join(".") === "session.coordination_context_version" && t === "10.0"));
    const paths = chatStorePaths(root);
    const rawSess = await readFile(sessionPath(paths, "sess-rev"), "utf8");
    assert.match(rawSess, /9007199254740993/);
    assert.match(rawSess, /10\.0/);

    // Round 2 P1 #1: overwriting a tokenized top-level field with a plain int then null clears stale tokens
    const updPlain = await transactChatStore({
      op: "session.update",
      runtime_root: root,
      session_id: "sess-rev",
      changes: { manager_context_version: 1 },
    });
    const plainTokens = updPlain.source_number_tokens as [[string[], string]];
    assert.ok(!plainTokens.some(([p]) => p.join(".") === "session.manager_context_version"));
    const rawPlain = await readFile(sessionPath(paths, "sess-rev"), "utf8");
    assert.match(rawPlain, /"manager_context_version":1\b/);
    assert.doesNotMatch(rawPlain, /9007199254740993/);

    const updNull = await transactChatStore({
      op: "session.update",
      runtime_root: root,
      session_id: "sess-rev",
      changes: { manager_context_version: null },
    });
    const nullTokens = updNull.source_number_tokens as [[string[], string]];
    assert.ok(!nullTokens.some(([p]) => p.join(".") === "session.manager_context_version"));
    const rawNull = await readFile(sessionPath(paths, "sess-rev"), "utf8");
    assert.match(rawNull, /"manager_context_version":null\b/);
    assert.doesNotMatch(rawNull, /9007199254740993/);

    // P1 #4: needs_archive_check preserves source_number_tokens
    const archCheck = await transactChatStore({
      op: "session.append_message",
      runtime_root: root,
      session_id: "sess-rev",
      role: "agent",
      text: "ret",
      origin: "manager_followup",
      message_id: "ret-1",
      return_source_message_id: "missing-src",
      goal_draft: { seq: 9007199254740992 },
      source_number_tokens: [[["goal_draft", "seq"], "9007199254740993"]],
    });
    assert.equal(archCheck.needs_archive_check, true);
    const archTokens = archCheck.source_number_tokens as [[string[], string]];
    assert.ok(archTokens.some(([, t]) => t === "9007199254740993"));

    // P1 #5: source_ref hash uses Python default ", " separator & ensure_ascii=True (0x7f, BMP, astral)
    const reserved = await transactChatStore({
      op: "session.reserve_outcome_request",
      runtime_root: root,
      session_id: "sess-rev",
      turn_id: "turn-1",
      operation_id: "op-space",
      request: { ok: true },
    });
    const expectedScope = createHash("sha256")
      .update('["sess-rev", "op-space"]', "utf8")
      .digest("hex")
      .slice(0, 16);
    assert.equal(
      (reserved.reservation as JsonObject).source_ref,
      `turn:turn-1:${expectedScope}`,
    );

    const reservedUnicode = await transactChatStore({
      op: "session.reserve_outcome_request",
      runtime_root: root,
      session_id: "sess-rev",
      turn_id: "turn-1",
      operation_id: "op-\x7f你好😀",
      request: { ok: true },
    });
    const expectedUnicodeScope = createHash("sha256")
      .update('["sess-rev", "op-\\u007f\\u4f60\\u597d\\ud83d\\ude00"]', "utf8")
      .digest("hex")
      .slice(0, 16);
    assert.equal(
      (reservedUnicode.reservation as JsonObject).source_ref,
      `turn:turn-1:${expectedUnicodeScope}`,
    );

    // Cleanup: managed_subscription: null fails closed in session.public
    await assert.rejects(
      () =>
        transactChatStore({
          op: "session.public",
          runtime_root: root,
          session: { session_id: "sess-rev", managed_subscription: null },
        }),
      /subscription/,
    );
  });

  // P1 #6: symlinked turns/, sessions/, initial_input.json, and .events.jsonl fail closed
  await withTempRuntime(async (root) => {
    const outside = await mkdtemp(join(tmpdir(), "loopx-chat-sym-out-"));
    try {
      const paths = chatStorePaths(root);
      await createManagedSession(root, { session_id: "sess-sym" });
      await rm(join(paths.sessionsRoot, "sess-sym", "turns"), { recursive: true, force: true });
      await symlink(outside, join(paths.sessionsRoot, "sess-sym", "turns"));
      await assert.rejects(
        () =>
          transactChatStore({
            op: "session.prepared_turn_request",
            runtime_root: root,
            session_id: "sess-sym",
          }),
        /Symbolic link/,
      );

      await symlink(join(outside, "fake.json"), join(paths.sessionsRoot, "sess-sym", "initial_input.json"));
      await assert.rejects(
        () =>
          transactChatStore({
            op: "session.load_initial_input",
            runtime_root: root,
            session_id: "sess-sym",
          }),
        /Symbolic link/,
      );
      await assert.rejects(
        () =>
          transactChatStore({
            op: "session.consume_initial_input",
            runtime_root: root,
            session_id: "sess-sym",
            turn_id: "t-1",
          }),
        /Symbolic link/,
      );

      // Symlinked sessions/ root fails closed in iter_metadata and candidates
      await rm(paths.sessionsRoot, { recursive: true, force: true });
      await symlink(outside, paths.sessionsRoot);
      const meta = await transactChatStore({ op: "session.iter_metadata", runtime_root: root });
      assert.equal((meta.entries as unknown[]).length, 0);
      assert.equal((meta.errors as unknown[]).length, 1);
      await assert.rejects(
        () =>
          transactChatStore({
            op: "session.candidates",
            runtime_root: root,
            goal_id: "g-1",
            agent_id: "codex",
          }),
        /Symbolic link/,
      );
    } finally {
      await rm(outside, { recursive: true, force: true });
    }
  });

  // P1 #7: initial_input createSession rolls back cleanly when destination exists
  await withTempRuntime(async (root) => {
    const workDir = join(root, "ws");
    await mkdir(workDir, { recursive: true });
    const paths = chatStorePaths(root);
    await mkdir(join(paths.sessionsRoot, "sess-collide"), { recursive: true });
    await assert.rejects(
      () =>
        createManagedSession(root, {
          session_id: "sess-collide",
          managed_agent_id: "codex",
          managed_workspace_path: workDir,
          channel_id: "agent.codex",
          initial_input: { text: "rollback", attachments: [] },
        }),
      (err: unknown) =>
        typeof err === "object" &&
        err !== null &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_file_exists",
    );
    const left = await (await import("node:fs/promises")).readdir(join(paths.sessionsRoot, "sess-collide"));
    assert.deepEqual(left, []);

    // Blocking P1 #1: duplicate createSession WITHOUT initial_input also throws chat_file_exists
    await createManagedSession(root, { session_id: "sess-dup-plain" });
    await assert.rejects(
      () => createManagedSession(root, { session_id: "sess-dup-plain" }),
      (err: unknown) =>
        typeof err === "object" &&
        err !== null &&
        "code" in err &&
        (err as { code?: unknown }).code === "chat_file_exists",
    );
  });

  // Blocking P1 #2: decimal float canonical digest parity with Python json.dumps
  await withTempRuntime(async (root) => {
    await createManagedSession(root, { session_id: "sess-float" });
    const req: JsonObject = {
      x: 1e-5,
      y: 1.5e-5,
      z: 10,
      a: 1e-4,
      b: 1e16,
      c: 1e20,
      d: 1e-7,
      e: -0,
    };
    const reserved = await transactChatStore({
      op: "session.reserve_outcome_request",
      runtime_root: root,
      session_id: "sess-float",
      turn_id: "turn-f",
      operation_id: "op-float",
      request: req,
      source_number_tokens: [
        [["request", "z"], "10.0"],
        [["request", "b"], "1e+16"],
        [["request", "c"], "1e+20"],
        [["request", "e"], "-0.0"],
      ],
    });
    const expectedCanonical =
      '{"a":0.0001,"b":1e+16,"c":1e+20,"d":1e-07,"e":-0.0,"x":1e-05,"y":1.5e-05,"z":10.0}';
    const expectedSha = createHash("sha256").update(expectedCanonical, "utf8").digest("hex");
    assert.equal((reserved.reservation as JsonObject).request_sha256, expectedSha);
  });

  // P2 #2: initial_input.json omitting consumed_turn_id is treated as UNCONSUMED
  await withTempRuntime(async (root) => {
    await createManagedSession(root, { session_id: "sess-unconsumed" });
    const paths = chatStorePaths(root);
    await atomicWriteChatJson(
      join(paths.sessionsRoot, "sess-unconsumed", "initial_input.json"),
      {
        schema_version: "loopx_managed_initial_input_v0",
        text: "still pending",
        attachments: [],
      },
      { paths },
    );
    const loaded = await transactChatStore({
      op: "session.load_initial_input",
      runtime_root: root,
      session_id: "sess-unconsumed",
    });
    assert.deepEqual(loaded.initial_input, { text: "still pending", attachments: [] });
    await transactChatStore({
      op: "session.consume_initial_input",
      runtime_root: root,
      session_id: "sess-unconsumed",
      turn_id: "t-consume",
    });
    const after = await transactChatStore({
      op: "session.load_initial_input",
      runtime_root: root,
      session_id: "sess-unconsumed",
    });
    assert.equal(after.initial_input, null);
  });

  // Cleanup: symlinked .events.jsonl fails closed in accept_managed_turn even without resume_queued_turn_id
  await withTempRuntime(async (root) => {
    const outside = await mkdtemp(join(tmpdir(), "loopx-chat-ev-sym-"));
    try {
      const paths = chatStorePaths(root);
      await createManagedSession(root, { session_id: "sess-evsym" });
      const created = await transactChatStore({
        op: "session.accept_managed_turn",
        runtime_root: root,
        session_id: "sess-evsym",
        client_turn_id: "c-ev",
        message: "hello",
        origin: "web",
      });
      const tid = String((created.turn as JsonObject).turn_id);
      const evPath = eventPath(paths, "sess-evsym", tid);
      await rm(evPath, { force: true });
      await symlink(join(outside, "ev.jsonl"), evPath);
      await assert.rejects(
        () =>
          transactChatStore({
            op: "session.accept_managed_turn",
            runtime_root: root,
            session_id: "sess-evsym",
            client_turn_id: "c-ev",
            message: "hello",
            origin: "web",
          }),
        /Symbolic link/,
      );
    } finally {
      await rm(outside, { recursive: true, force: true });
    }
  });
});
