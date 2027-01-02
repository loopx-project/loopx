import assert from "node:assert/strict";
import { syncBuiltinESMExports } from "node:module";
import fs, { mkdir, mkdtemp, readFile, rm, stat, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { EffectRuntimeLockTimeoutError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import { acquireFileMutationLock, releaseFileMutationLock } from "../../loopx/control_plane/effect_runtime_io.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { OarSessionHub } from "../../loopx/control_plane/oar/session_hub.ts";
import {
  OarActivitySteps,
  VisibleResponseStreamFilter,
  maskSecrets,
  parseAgentResponse,
  publicActivityEvent,
  stripThinkingBoilerplate,
} from "../../loopx/control_plane/chat/chat_activity.ts";
import {
  coerceContextUsage,
  contextUsageFromCodexTokenUsage,
  contextUsageFromOarResult,
  contextUsageHasData,
  projectContextUsage,
  tokenCount,
} from "../../loopx/control_plane/chat/chat_context_usage.ts";
import {
  appendEventsBatch,
  eventsAfter,
  recoveryEvents,
} from "../../loopx/control_plane/chat/chat_event_store.ts";
import { checkpointTurnProgress } from "../../loopx/control_plane/chat/chat_turn_buffer.ts";
import {
  TsChatOarRuntime,
  TsChatOarRuntimeError,
  TurnEventBuffer,
  computeLockId,
  executionLockPath,
  inspectExecutionLockLiveness,
  lockHolderHostLabel,
  lockHolderMachineId,
  tryAcquireExecutionLock,
} from "../../loopx/control_plane/chat/chat_oar_runtime.ts";
import {
  acceptManagedTurn,
  createSession,
  loadSession,
  readMessages,
  recordContextUsage,
} from "../../loopx/control_plane/chat/chat_session_store.ts";
import {
  CHAT_EVENT_SCHEMA_VERSION,
  atomicWriteChatJson,
  chatStorePaths,
  eventPath,
  sessionPath,
  turnPath,
} from "../../loopx/control_plane/chat/chat_store_io.ts";
import { transactChatStore } from "../../loopx/control_plane/chat/chat_store_handler.ts";
import { loadTurn, updateTurn } from "../../loopx/control_plane/chat/chat_turn_store.ts";

async function withTempRuntime(
  fn: (ctx: { root: string; workDir: string }) => Promise<void>,
): Promise<void> {
  const prevAllow = process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
  process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = "1";
  const root = await mkdtemp(join(tmpdir(), "loopx-chat-oar-rt-"));
  const workDir = join(root, "workspace");
  await mkdir(workDir, { recursive: true });
  try {
    await fn({ root, workDir });
  } finally {
    if (prevAllow === undefined) {
      delete process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
    } else {
      process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = prevAllow;
    }
    await rm(root, { recursive: true, force: true });
  }
}

async function createManagedSession(
  root: string,
  workDir: string,
  overrides: JsonObject = {},
): Promise<JsonObject> {
  const res = await createSession({
    runtime_root: root,
    goal_id: "g-oar",
    agent_id: "oar-scripted",
    adapter_kind: "oar_runtime",
    upstream_thread_id: "placeholder-thread",
    upstream_mode: "chat",
    managed_agent_id: "agy-cli",
    managed_workspace_path: workDir,
    channel_id: "agent.agy-cli",
    ...overrides,
  });
  return res.session as JsonObject;
}

test("chat_context_usage parity: tokenCount, OAR & Codex extraction, recordContextUsage write-skip, >53-bit rejection", async () => {
  assert.equal(tokenCount(0), 0);
  assert.equal(tokenCount(42), 42);
  assert.equal(tokenCount(true), null);
  assert.equal(tokenCount(false), null);
  assert.equal(tokenCount(-1), null);
  assert.equal(tokenCount(1.5), null);
  assert.equal(tokenCount(Number.MAX_SAFE_INTEGER), Number.MAX_SAFE_INTEGER);
  assert.equal(tokenCount(Number.MAX_SAFE_INTEGER + 1), null);
  assert.equal(tokenCount("42"), null);

  const oarUsage = contextUsageFromOarResult({
    context_usage: { tokens: 12000, contextWindow: null, context_window: 200000 },
    usage: {
      total: {
        input: 50000,
        cacheRead: 32000,
        cacheWrite: 4000,
        output: 1200,
        totalTokens: 51200,
      },
    },
  });
  assert.deepEqual(oarUsage, {
    context_tokens: 12000,
    context_window: 200000,
    input_tokens: 50000,
    cached_input_tokens: 32000,
    cache_write_tokens: 4000,
    output_tokens: 1200,
    total_tokens: 51200,
    usage_scope: "session",
  });

  const codexUsage = contextUsageFromCodexTokenUsage({
    modelContextWindow: 128000,
    last: {
      inputTokens: 8000,
      cachedInputTokens: 6000,
      outputTokens: 500,
      totalTokens: 8500,
    },
  });
  assert.deepEqual(codexUsage, {
    context_tokens: 8500,
    context_window: 128000,
    input_tokens: 8000,
    cached_input_tokens: 6000,
    cache_write_tokens: null,
    output_tokens: 500,
    total_tokens: 8500,
    usage_scope: "request",
  });

  assert.equal(contextUsageHasData(coerceContextUsage({})), false);
  assert.equal(projectContextUsage({ context_tokens: null }), null);

  await withTempRuntime(async ({ root, workDir }) => {
    const session = await createManagedSession(root, workDir, { session_id: "sess-usage" });
    const sessionId = String(session.session_id);
    const originalUpdatedAt = String(session.updated_at);

    // Source >53-bit integer token rejected via recordContextUsage handler.
    const bigRes = await recordContextUsage({
      runtime_root: root,
      session_id: sessionId,
      value: { context_tokens: JSON.parse("9007199254740993"), usage_scope: "session" },
      source_number_tokens: [[["value", "context_tokens"], "9007199254740993"]],
    });
    const bigSession = bigRes.session as JsonObject;
    assert.equal((bigSession.latest_context_usage as JsonObject).context_tokens, null);

    // Valid write preserves updated_at.
    const written = await transactChatStore({
      op: "session.record_context_usage",
      runtime_root: root,
      session_id: sessionId,
      value: { context_tokens: 1500, context_window: 100000, usage_scope: "session" },
    });
    const s1 = written.session as JsonObject;
    assert.equal(s1.updated_at, originalUpdatedAt);
    assert.equal((s1.latest_context_usage as JsonObject).context_tokens, 1500);

    // Identical write skips rewrite without changing file bytes or mtime.
    const sFile = sessionPath(chatStorePaths(root), sessionId);
    const beforeBytes = await readFile(sFile, "utf8");
    const skipped = await recordContextUsage({
      runtime_root: root,
      session_id: sessionId,
      value: { context_tokens: 1500, context_window: 100000, usage_scope: "session" },
    });
    assert.equal((skipped.session as JsonObject).updated_at, originalUpdatedAt);
    assert.equal(await readFile(sFile, "utf8"), beforeBytes);

    // Missing session raises chat_key_error; invalid value raises chat_value_error.
    await assert.rejects(
      () =>
        recordContextUsage({
          runtime_root: root,
          session_id: "missing-sess",
          value: { context_tokens: 10 },
        }),
      (err: unknown) => (err as { code?: string }).code === "chat_key_error",
    );
    await assert.rejects(
      () =>
        recordContextUsage({
          runtime_root: root,
          session_id: sessionId,
          value: "not-an-object",
        }),
      (err: unknown) => (err as { code?: string }).code === "chat_value_error",
    );
  });
});

test("a busy progress lock preserves streamed events and close catches up without another provider", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const session_id = String((await createManagedSession(root, workDir)).session_id);
    const accepted = await acceptManagedTurn({ runtime_root: root, session_id,
      client_turn_id: "contention", message: "Review", origin: "web" });
    const turn_id = String((accepted.turn as JsonObject).turn_id);
    const target = { runtime_root: root, session_id, turn_id };
    await updateTurn({ ...target, changes: { status: "starting" } });
    const paths = chatStorePaths(root);
    const buffer = await TurnEventBuffer.create({ runtimeRoot: root, sessionId: session_id,
      turnId: turn_id, metadataCheckpointIntervalMs: 0 });
    try {
      await buffer.emit("turn.started", { upstream_turn_id: "original" });
      const reading = { ...target, value: { context_tokens: 234 } };
      const sessionFile = sessionPath(paths, session_id);
      await recordContextUsage(reading);
      const before = await readFile(sessionFile, "utf8");
      for (const foreign of ["retired", [turn_id], null]) {
        await assert.rejects(recordContextUsage({ ...reading, turn_id: foreign, value: { context_tokens: 1 } }),
          (err: unknown) => (err as { code?: string }).code === "chat_value_error");
      }
      assert.equal(await readFile(sessionFile, "utf8"), before);
      let count = 0;
      for (const path of [turnPath(paths, session_id, turn_id), sessionPath(paths, session_id)]) {
        const lock = await acquireFileMutationLock(path);
        try {
          await buffer.emit("answer.delta", { text: "step" });
          const events = await eventsAfter(paths, session_id, turn_id, null);
          assert.equal(events.filter((event) => event.kind === "answer.delta").length, ++count);
        } finally {
          assert.equal(await releaseFileMutationLock(path, lock.token), true);
        }
      }
      const turn = turnPath(paths, session_id, turn_id);
      const journal = eventPath(paths, session_id, turn_id);
      const lock = await acquireFileMutationLock(turn);
      try {
        const busy = await acquireFileMutationLock(journal);
        try {
          await buffer.emit("answer.delta", { text: "pending" });
          await assert.rejects(buffer.flush(true), EffectRuntimeLockTimeoutError);
        } finally {
          assert.equal(await releaseFileMutationLock(journal, busy.token), true);
        }
      } finally {
        assert.equal(await releaseFileMutationLock(turn, lock.token), true);
      }
    } finally {
      await buffer.close();
    }
    const saved = (await loadTurn(target)).turn as JsonObject;
    assert.equal(saved.upstream_turn_id, "original");
    assert.equal(saved.delta_count, 3);
    const events = await eventsAfter(paths, session_id, turn_id, null);
    assert.deepEqual(events.filter(e => e.kind === "answer.delta").map(e => (e.payload as JsonObject).text),
      ["step", "step", "pending"]);
    const session = (await loadSession({ runtime_root: root, session_id })).session as JsonObject;
    assert.equal(session.last_activity_at, saved.last_activity_at);
  });
});

test("a delayed first start cannot rewind progress or replace a later interrupt target", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const session_id = String((await createManagedSession(root, workDir)).session_id);
    const accepted = await acceptManagedTurn({ runtime_root: root, session_id,
      client_turn_id: "lost-start", message: "Review", origin: "web" });
    const target = { runtime_root: root, session_id, turn_id: (accepted.turn as JsonObject).turn_id };
    const start = { ...target, force: true, progress: { initial_start: true, upstream_turn_id: "first",
      last_activity_at: "2026-01-01T12:00:00Z", delta_count: 0 } };
    await updateTurn({ ...target, changes: { status: "starting" } });
    await checkpointTurnProgress(start);
    await updateTurn({ ...target, changes: { delta_count: 3 } });
    await checkpointTurnProgress(start);
    assert.equal(((await loadTurn(target)).turn as JsonObject).delta_count, 3);
    await checkpointTurnProgress({ ...start, progress: { ...start.progress, initial_start: false, upstream_turn_id: "next" } });
    for (const status of ["running", "interrupting"]) {
      await updateTurn({ ...target, changes: { status } });
      await assert.rejects(checkpointTurnProgress(start), /Turn start binding changed/);
      const saved = (await loadTurn(target)).turn as JsonObject;
      assert.equal(saved.status, status);
      assert.equal(saved.upstream_turn_id, "next");
    }
  });
});

test("a start racing stop binds the interrupt target without reopening the Turn", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const session_id = String((await createManagedSession(root, workDir)).session_id);
    const accepted = await acceptManagedTurn({ runtime_root: root, session_id,
      client_turn_id: "stop-race", message: "Review", origin: "web" });
    const turn_id = String((accepted.turn as JsonObject).turn_id);
    const target = { runtime_root: root, session_id, turn_id };
    const buffer = await TurnEventBuffer.create({ runtimeRoot: root, sessionId: session_id, turnId: turn_id });
    try {
      await updateTurn({ ...target, changes: { status: "interrupting" } });
      await buffer.emit("turn.started", { upstream_turn_id: "interrupt-target" });
      const saved = (await loadTurn(target)).turn as JsonObject;
      assert.equal(saved.status, "interrupting");
      assert.equal(saved.upstream_turn_id, "interrupt-target");
      await updateTurn({ ...target, changes: { status: "interrupted" } });
      await buffer.emit("turn.started", { upstream_turn_id: "late" });
      assert.equal(((await loadTurn(target)).turn as JsonObject).upstream_turn_id, "interrupt-target");
    } finally {
      await buffer.close();
    }
  });
});

test("only activity can wait for space, and a later checkpoint cannot rebind a Turn", async (t) => {
  await withTempRuntime(async ({ root, workDir }) => {
    const session = await createManagedSession(root, workDir);
    const session_id = String(session.session_id);
    const accepted = await acceptManagedTurn({ runtime_root: root, session_id,
      client_turn_id: "progress", message: "Review", origin: "web" });
    const turn_id = String((accepted.turn as JsonObject).turn_id);
    const target = { runtime_root: root, session_id, turn_id };
    await updateTurn({ ...target, changes: { status: "starting" } });
    const paths = chatStorePaths(root);
    const buffer = await TurnEventBuffer.create({ runtimeRoot: root, sessionId: session_id,
      turnId: turn_id, metadataCheckpointIntervalMs: 0 });
    const rename = fs.rename;
    let blocked = "";
    const hook = t.mock.method(fs, "rename", async (...args: Parameters<typeof rename>) => {
      if (args[1] === blocked) throw Object.assign(new Error("full"), { code: "ENOSPC" });
      return rename(...args);
    });
    syncBuiltinESMExports();
    try {
      await buffer.emit("turn.started", { upstream_turn_id: "initial" });
      await updateTurn({ ...target, changes: { upstream_turn_id: "current" } });
      for (const file of [turnPath(paths, session_id, turn_id), sessionPath(paths, session_id)]) {
        blocked = file;
        await buffer.emit("answer.delta", { text: "step" });
        await assert.rejects(buffer.checkpoint(true), { code: "ENOSPC" });
      }
      const events = await eventsAfter(paths, session_id, turn_id, null);
      assert.equal(events.filter((event) => event.kind === "answer.delta").length, 2);
    } finally {
      hook.mock.restore();
      syncBuiltinESMExports();
      await buffer.close();
    }
    const saved = (await loadTurn(target)).turn as JsonObject;
    assert.equal(saved.upstream_turn_id, "current");
    assert.equal(saved.delta_count, 2);
  });
});

test("eventsAfter cursor bisect, compacted terminal recovery, and recoveryEvents strictness", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const paths = chatStorePaths(root);
    const session = await createManagedSession(root, workDir, { session_id: "sess-ev" });
    const sessionId = String(session.session_id);
    const turnId = "turn-ev-1";

    await appendEventsBatch({
      runtime_root: root,
      session_id: sessionId,
      turn_id: turnId,
      events: [
        { kind: "turn.started", payload: { upstream_turn_id: "u1" }, _append_id: "a1" },
        { kind: "answer.delta", payload: { text: "hi" }, _append_id: "a2" },
        { kind: "turn.completed", payload: { response: { message: "hi" } }, _append_id: "a3" },
      ],
    });

    const all = await eventsAfter(paths, sessionId, turnId, null);
    assert.equal(all.length, 3);
    assert.equal(Object.hasOwn(all[0]!, "_append_id"), false);

    const suffix = await eventsAfter(paths, sessionId, turnId, "1");
    assert.deepEqual(
      suffix.map((e) => e.sequence),
      [2, 3],
    );

    // Invalid cursor treated as 0.
    const invalidCursor = await eventsAfter(paths, sessionId, turnId, "not-a-number");
    assert.equal(invalidCursor.length, 3);

    // Compacted terminal replay recovery when cursor > last compacted sequence.
    const recovered = await eventsAfter(paths, sessionId, turnId, "99", {
      terminalKind: "turn.completed",
      awaitingTerminal: false,
    });
    assert.equal(recovered.length, 1);
    assert.equal(recovered[0]!.kind, "turn.completed");
    assert.equal(recovered[0]!.replay_after, "99");

    // awaitingTerminal also recovers terminal row when cursor is past it.
    const evRes = await transactChatStore({
      op: "event.events_after",
      runtime_root: root,
      session_id: sessionId,
      turn_id: turnId,
      after_event_id: "3",
      terminal_kind: "turn.completed",
      awaiting_terminal: true,
    });
    const rpcEvents = evRes.events as JsonObject[];
    assert.equal(rpcEvents.length, 1);
    assert.equal(rpcEvents[0]!.kind, "turn.completed");
    assert.equal(rpcEvents[0]!.replay_after, "3");

    // Strict recoveryEvents returns full rows when valid and [] on revision mismatch.
    const strictRows = await recoveryEvents(paths, sessionId, turnId);
    assert.equal(strictRows.length, 3);
    const mismatchRows = await recoveryEvents(paths, sessionId, turnId, [1, 2, 3]);
    assert.deepEqual(mismatchRows, []);

    // Corrupt line causes strict recoveryEvents to return [].
    const eFile = eventPath(paths, sessionId, turnId);
    await writeFile(eFile, "{corrupt json\n", "utf8");
    assert.deepEqual(await recoveryEvents(paths, sessionId, turnId), []);
  });
});

test("chat_activity: publicActivityEvent, secret masking, protected path redaction, VisibleResponseStreamFilter, parseAgentResponse", () => {
  const unqual = publicActivityEvent({
    kind: "agent.phase",
    payload: {
      label: "Thinking",
      step: { id: "r1", kind: "reasoning", state: "running", title: "secret thought", detail: "raw", duration_ms: 42 },
    },
  });
  assert.deepEqual((unqual.payload as JsonObject).step, {
    id: "r1",
    kind: "reasoning",
    state: "running",
    duration_ms: 42,
    title: "",
  });

  const qual = publicActivityEvent({
    kind: "agent.phase",
    payload: {
      label: "Thinking",
      step: {
        id: "r2",
        kind: "reasoning",
        state: "running",
        reasoning_summary: true,
        title: "Summary",
        detail: "Plan next step",
      },
    },
  });
  assert.equal(((qual.payload as JsonObject).step as JsonObject).title, "Summary");

  assert.equal(
    stripThinkingBoilerplate("I'm thinking through how to approach this.\n\nChecking files."),
    "Checking files.",
  );
  const masked = maskSecrets(
    "Authorization" + ": Bearer " + "topsecret123 " + "sk-ant-" + "abcdefghijklmnopqrstuvwx",
  );
  assert.equal(masked.includes("topsecret123"), false);
  assert.equal(masked.includes("sk-ant-abcdef"), false);

  let nowMs = 1000;
  const steps = new OarActivitySteps({
    protectedPaths: ["/tmp/demo-project"],
    clock: () => nowMs,
  });
  const startedTool = steps.consume({
    kind: "tool_call_started",
    callId: "c1",
    toolName: "run_command",
    input: JSON.stringify({
      CommandLine: "cat /tmp/demo-project/src/app.ts --" + "token" + "=" + "supersecret999",
      toolSummary: "Inspect app",
    }),
  });
  assert.equal(startedTool.length, 1);
  const toolStep = startedTool[0]![1];
  assert.equal(toolStep.kind, "command");
  assert.equal(toolStep.title, "Inspect app");
  assert.equal(String(toolStep.detail).includes("supersecret999"), false);
  assert.equal(String(toolStep.detail).includes("/tmp/demo-project"), false);
  nowMs += 250;
  const endedTool = steps.consume({ kind: "tool_call_ended", callId: "c1", exitCode: 0 });
  assert.equal(endedTool[0]![1].state, "completed");
  assert.equal(endedTool[0]![1].duration_ms, 250);

  // VisibleResponseStreamFilter hides split <loopx-review-json> tag and redacts paths.
  const filter = new VisibleResponseStreamFilter({ protectedPaths: ["/tmp/demo-project"] });
  const out1 = filter.feed("Hello from /tmp/demo-project/README.md\n<loopx-re");
  const out2 = filter.feed('view-json>{"message":"","proposals":[]}</loopx-review-json>');
  const tail = filter.finish();
  const visible = out1 + out2 + tail;
  assert.equal(visible.includes("/tmp/demo-project"), false);
  assert.equal(visible.includes("README.md"), true);
  assert.equal(visible.includes("loopx-review-json"), false);

  const parsed = parseAgentResponse(
    'Done checking /tmp/demo-project/a.ts.\n<loopx-review-json>{"message":"","proposals":[{"kind":"todo","text":"Follow up"}],"gate":null,"protected_action":null}</loopx-review-json>',
    { protectedPaths: ["/tmp/demo-project"] },
  );
  assert.equal(parsed.message, "Done checking ./a.ts.");
  assert.equal((parsed.proposals as JsonObject[]).length, 1);

  // Unclosed broken JSON envelope salvages message and fails closed on proposals/gates.
  const unclosed = parseAgentResponse(
    'Safe answer.<loopx-review-json>{"message":"ignored","proposals":[{"kind":"todo","text":"bad"}]',
  );
  assert.equal(unclosed.message, "Safe answer.");
  assert.deepEqual(unclosed.proposals, []);
  assert.equal(unclosed.gate, null);
});

test("OAR Chat sends the full prompt again only after successful root compaction", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({ runtimeRoot: root, hub });
    try {
      const id = String((await createManagedSession(root, workDir)).session_id);
      const bound = await runtime.openOrResumeSession(id, {
        runtimeId: "scripted", cwd: workDir, scriptedTurns: Array.from({length: 4}, () => ({text: "Done."})),
      });
      const prompts: string[] = [];
      const send = hub.sendPrompt.bind(hub);
      const completed = {kind: "compaction_ended", outcome: "completed", sessionId: bound.nativeSessionId, agentPath: []};
      hub.sendPrompt = async (params, onEvent) => {
        prompts.push(String(params.input));
        if (prompts.length === 1) {
          for (const event of [
            {...completed, outcome: "failed"}, {...completed, outcome: "aborted"},
            {...completed, agentPath: ["child"]}, {...completed, sessionId: "foreign"},
            {...completed, kind: "context_compaction", agentPath: ["child"]},
            {kind: "compaction_ended", outcome: "completed"},
          ]) onEvent?.(event);
        }
        if (prompts.length === 2) onEvent?.(completed);
        return send(params, onEvent);
      };
      const epochs = [bound.contextGeneration];
      for (let i = 0; i < 4; i++) {
        const turn = await runtime.submitTurn(id, {clientTurnId: "compact-" + i, message: "Check"});
        assert.equal((await turn.completion)?.status, "completed");
        epochs.push(bound.contextGeneration);
      }
      assert.equal(epochs[1], epochs[0]);
      assert.notEqual(epochs[2], epochs[1]);
      assert.equal(epochs[4], epochs[2]);
      assert.match(prompts[0], /planning agent inside LoopX Chat/);
      assert.match(prompts[1], /^Continue under the active LoopX Chat contract/);
      assert.deepEqual(prompts.slice(2), prompts.slice(0, 2));
    } finally {
      await runtime.close();
    }
  });
});

test("TsChatOarRuntime: full streaming turn, activity steps, usage restore on Turn 1 rebind, eventsAfter replay", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({
      runtimeRoot: root,
      hub,
      eventFlushIntervalMs: 10,
      metadataCheckpointIntervalMs: 10,
    });
    try {
      const session = await createManagedSession(root, workDir, {
        session_id: "sess-stream",
        upstream_thread_id: "placeholder-1",
      });
      const sessionId = String(session.session_id);

      const submitted = await runtime.submitTurn(sessionId, {
        clientTurnId: "ct-stream-1",
        message: "Run check",
        openOptions: {
          runtimeId: "scripted",
          displayName: "Scripted",
          cwd: workDir,
          permissionMode: "read_only",
          scriptedTurns: [
            {
              thought: "Checking workspace layout",
              toolCall: { name: "run_command", input: JSON.stringify({ CommandLine: "echo ok", toolSummary: "Echo ok" }) },
              chunks: ["All ", "good.\n", '<loopx-review-json>{"message":"","proposals":[],"gate":null,"protected_action":null}</loopx-review-json>'],
            },
          ],
        },
      });
      assert.equal(submitted.created, true);
      const turn = await submitted.completion;
      assert.ok(turn);
      assert.equal(turn.status, "completed");
      assert.equal((turn.response as JsonObject).message, "All good.");

      // Active turn released and messages persisted.
      const reloadedSession = (await loadSession({ runtime_root: root, session_id: sessionId })).session as JsonObject;
      assert.equal(reloadedSession.active_turn_id, null);
      assert.equal(reloadedSession.status, "ready");
      assert.ok(typeof reloadedSession.upstream_thread_id === "string" && reloadedSession.upstream_thread_id !== "placeholder-1");

      const msgRes = await readMessages({ runtime_root: root, session_id: sessionId });
      const msgs = msgRes.messages as JsonObject[];
      assert.equal(msgs.some((m) => m.role === "user" && m.text === "Run check"), true);
      assert.equal(msgs.some((m) => m.role === "agent" && m.text === "All good."), true);

      // Events replay via native TS eventsAfter.
      const events = await eventsAfter(chatStorePaths(root), sessionId, String(turn.turn_id), null);
      const kinds = events.map((e) => e.kind);
      assert.equal(kinds.includes("turn.started"), true);
      assert.equal(kinds.includes("agent.phase"), true);
      assert.equal(kinds.includes("answer.delta"), true);
      assert.equal(kinds.includes("answer.final"), true);
      assert.equal(kinds.includes("turn.completed"), true);

      // Status & healthcheck & closeSession.
      const status = await runtime.getSessionOarStatus(sessionId);
      assert.ok(status);
      assert.equal(status.kind, "idle");
      assert.equal("session_key" in status, false);
      assert.equal(await runtime.healthcheckSession(sessionId), true);
      assert.equal(await runtime.closeSession(sessionId), true);
      assert.equal(await runtime.getSessionOarStatus(sessionId), null);

      // Turn 1 upstream_thread_id rebind preserves Turn 1's reported context_usage.
      const sUsageObj = await createManagedSession(root, workDir, {
        session_id: "sess-rebind-usage",
        upstream_thread_id: "placeholder-rebind",
      });
      const sUsageId = String(sUsageObj.session_id);
      const origSendPrompt = hub.sendPrompt.bind(hub);
      hub.sendPrompt = async (params, onEvent) => {
        const res = await origSendPrompt(params, onEvent);
        return {
          ...res,
          context_usage: { tokens: 4321, contextWindow: 128000 },
          usage: { total: { input: 4000, cacheRead: 1000, output: 321, totalTokens: 4321 } },
        };
      };
      try {
        const uSub = await runtime.submitTurn(sUsageId, {
          clientTurnId: "ct-rebind-usage",
          message: "Measure ring",
          openOptions: {
            runtimeId: "scripted",
            displayName: "Scripted",
            cwd: workDir,
            scriptedTurns: [{ text: "Measured." }],
          },
        });
        const uTurn = await uSub.completion;
        assert.equal(uTurn?.status, "completed");
        const uSession = (await loadSession({ runtime_root: root, session_id: sUsageId })).session as JsonObject;
        assert.notEqual(uSession.upstream_thread_id, "placeholder-rebind");
        assert.deepEqual(uSession.latest_context_usage, {
          context_tokens: 4321,
          context_window: 128000,
          input_tokens: 4000,
          cached_input_tokens: 1000,
          cache_write_tokens: null,
          output_tokens: 321,
          total_tokens: 4321,
          usage_scope: "session",
        });
      } finally {
        hub.sendPrompt = origSendPrompt;
      }
    } finally {
      await runtime.close();
      await hub.disposeAll();
    }
  });
});

test("TsChatOarRuntime: live steering outcomes (steered, queued, rejected/mismatch)", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({ runtimeRoot: root, hub });
    try {
      const session = await createManagedSession(root, workDir, { session_id: "sess-steer" });
      const sessionId = String(session.session_id);
      await runtime.openOrResumeSession(sessionId, {
        runtimeId: "scripted",
        cwd: workDir,
        scriptedTurns: [{ delayMs: 250, text: "Finished steered turn." }],
      });
      const bound = runtime.getBoundSession(sessionId)!;

      // Mismatch when no active turn.
      await assert.rejects(
        () =>
          runtime.steerActiveTurn(sessionId, {
            input: "extra",
            expectedTurnId: "nonexistent-turn",
          }),
        (err: unknown) => err instanceof TsChatOarRuntimeError && err.errorCode === "steer_turn_mismatch",
      );

      // Mock hub.steerOrQueue to verify honest steered/queued/rejected projection while a turn is active.
      const origSteer = hub.steerOrQueue.bind(hub);
      let nextMode: "steered" | "queued" | "rejected" = "steered";
      hub.steerOrQueue = async (params) => {
        if (nextMode === "rejected") {
          return {
            schema_version: "loopx_oar_steer_result_v0",
            session_key: params.sessionKey,
            turn_id: params.expectedTurnId ?? null,
            result: { landed: "rejected", reason: "busy" },
          };
        }
        return {
          schema_version: "loopx_oar_steer_result_v0",
          session_key: params.sessionKey,
          turn_id: params.expectedTurnId ?? null,
          result: { landed: nextMode },
        };
      };

      const submitted = await runtime.submitTurn(sessionId, {
        clientTurnId: "ct-steer-1",
        message: "Start long turn",
      });
      const turnId = String(submitted.turn.turn_id);
      // Wait briefly until activeUpstreamTurnId is bound.
      for (let i = 0; i < 50 && !bound.activeUpstreamTurnId; i += 1) {
        await new Promise((r) => setTimeout(r, 10));
      }
      assert.ok(bound.activeUpstreamTurnId);

      const steered = await runtime.steerActiveTurn(sessionId, {
        input: "Focus on tests",
        expectedTurnId: turnId,
      });
      assert.deepEqual(steered, {
        turn_id: turnId,
        landed: "steered",
        delivery_mode: "mid_turn_steer",
      });

      nextMode = "queued";
      const queued = await runtime.steerActiveTurn(sessionId, {
        input: "Follow-up",
        expectedTurnId: turnId,
      });
      assert.deepEqual(queued, {
        turn_id: turnId,
        landed: "queued",
        delivery_mode: "queued_next_turn",
      });

      nextMode = "rejected";
      await assert.rejects(
        () =>
          runtime.steerActiveTurn(sessionId, {
            input: "Denied",
            expectedTurnId: turnId,
          }),
        (err: unknown) => err instanceof TsChatOarRuntimeError && err.errorCode === "steer_rejected",
      );

      hub.steerOrQueue = origSteer;
      const done = await submitted.completion;
      assert.equal(done?.status, "completed");
    } finally {
      await runtime.close();
      await hub.disposeAll();
    }
  });
});

test("TsChatOarRuntime: interrupt queued, interrupt active, and unconfirmed abort barrier + retry clear", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({ runtimeRoot: root, hub });
    try {
      const session = await createManagedSession(root, workDir, { session_id: "sess-int" });
      const sessionId = String(session.session_id);

      // 1. Queued cancel before start.
      const queuedAccepted = await acceptManagedTurn({
        runtime_root: root,
        session_id: sessionId,
        client_turn_id: "ct-int-q",
        message: "Queued cancel",
        origin: "web",
      });
      const queuedTurnId = String((queuedAccepted.turn as JsonObject).turn_id);
      const cancelledQueued = await runtime.interruptTurn(sessionId, queuedTurnId);
      assert.equal(cancelledQueued.status, "interrupted");
      assert.equal(((await loadSession({ runtime_root: root, session_id: sessionId })).session as JsonObject).active_turn_id, null);

      // 2. Active running turn interrupt.
      await runtime.openOrResumeSession(sessionId, {
        runtimeId: "scripted",
        cwd: workDir,
        scriptedTurns: [{ delayMs: 5000, text: "should not finish" }],
      });
      const active = await runtime.submitTurn(sessionId, {
        clientTurnId: "ct-int-run",
        message: "Long work",
      });
      const activeTurnId = String(active.turn.turn_id);
      const bound = runtime.getBoundSession(sessionId)!;
      for (let i = 0; i < 50 && !bound.activeUpstreamTurnId; i += 1) {
        await new Promise((r) => setTimeout(r, 10));
      }
      const interrupted = await runtime.interruptTurn(sessionId, activeTurnId);
      assert.equal(interrupted.status, "interrupted");
      await active.completion;
      assert.equal(((await loadSession({ runtime_root: root, session_id: sessionId })).session as JsonObject).active_turn_id, null);
      const intEvents = await eventsAfter(chatStorePaths(root), sessionId, activeTurnId, null);
      assert.equal(intEvents.some((e) => e.kind === "turn.interrupted"), true);

      // 3. Unconfirmed abort barrier holds session and blocks new turns until retry clears it.
      const session2 = await createManagedSession(root, workDir, { session_id: "sess-unconf" });
      const s2 = String(session2.session_id);
      await runtime.openOrResumeSession(s2, {
        runtimeId: "scripted",
        cwd: workDir,
        scriptedTurns: [{ delayMs: 5000, text: "blocked" }],
      });
      const bound2 = runtime.getBoundSession(s2)!;
      const origAbort = hub.abortTurn.bind(hub);
      let failAbort = true;
      hub.abortTurn = async (key, expectedTurnId) => {
        if (failAbort) {
          throw new Error("transport dropped during abort");
        }
        return await origAbort(key, expectedTurnId);
      };

      const unconfSub = await runtime.submitTurn(s2, {
        clientTurnId: "ct-unconf-1",
        message: "Stuck turn",
      });
      const unconfTurnId = String(unconfSub.turn.turn_id);
      for (let i = 0; i < 50 && !bound2.activeUpstreamTurnId; i += 1) {
        await new Promise((r) => setTimeout(r, 10));
      }
      // Make interrupt fail with oar_abort_unconfirmed.
      await assert.rejects(
        () => runtime.interruptTurn(s2, unconfTurnId, { timeoutMs: 300 }),
        (err: unknown) => err instanceof TsChatOarRuntimeError && err.errorCode === "oar_abort_unconfirmed",
      );
      bound2.unconfirmedTurnId = unconfTurnId;
      bound2.unconfirmedUpstreamTurnId = bound2.activeUpstreamTurnId ?? "u-unconf";
      const heldTurn = (await loadTurn({ runtime_root: root, session_id: s2, turn_id: unconfTurnId })).turn as JsonObject;
      assert.equal(heldTurn.status, "interrupting");
      assert.equal(heldTurn.error_code, "oar_abort_unconfirmed");

      // New turns are rejected while barrier is held.
      await assert.rejects(
        () => runtime.submitTurn(s2, { clientTurnId: "ct-unconf-2", message: "Should block" }),
        (err: unknown) => err instanceof TsChatOarRuntimeError && err.errorCode === "oar_abort_unconfirmed",
      );

      // Retry interrupt clears the barrier.
      failAbort = false;
      hub.abortTurn = async () => ({
        schema_version: "loopx_oar_abort_result_v0",
        session_key: bound2.sessionKey,
        grant_revoked: false,
        outcome: { kind: "accepted" },
      });
      await origAbort(bound2.sessionKey, bound2.activeUpstreamTurnId ?? undefined).catch(() => {});
      await unconfSub.completion.catch(() => {});
      const cleared = await runtime.interruptTurn(s2, unconfTurnId, { timeoutMs: 2000 });
      assert.equal(cleared.status, "interrupted");
      assert.equal(bound2.unconfirmedTurnId, null);
      hub.abortTurn = origAbort;
    } finally {
      await runtime.close();
      await hub.disposeAll();
    }
  });
});

test("TsChatOarRuntime: idleTimeoutMs confirmed -> timed_out, unconfirmed -> oar_abort_unconfirmed", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({ runtimeRoot: root, hub });
    try {
      // Confirmed idle timeout -> timed_out.
      const s1Obj = await createManagedSession(root, workDir, { session_id: "sess-to-ok" });
      const s1 = String(s1Obj.session_id);
      const sub1 = await runtime.submitTurn(s1, {
        clientTurnId: "ct-to-1",
        message: "Hang",
        idleTimeoutMs: 60,
        openOptions: {
          runtimeId: "scripted",
          cwd: workDir,
          scriptedTurns: [{ delayMs: 5000, text: "never" }],
        },
      });
      const res1 = await sub1.completion;
      assert.equal(res1?.status, "timed_out");
      assert.equal(res1?.error_code, "idle_timeout");

      // Unconfirmed timeout -> oar_abort_unconfirmed barrier.
      const s2Obj = await createManagedSession(root, workDir, { session_id: "sess-to-unconf" });
      const s2 = String(s2Obj.session_id);
      await runtime.openOrResumeSession(s2, {
        runtimeId: "scripted",
        cwd: workDir,
        scriptedTurns: [{ delayMs: 5000, text: "never" }],
      });
      const origTel = hub.sessionTelemetry.bind(hub);
      hub.sessionTelemetry = async (key, statusOnly) => {
        const res = await origTel(key, statusOnly);
        return { ...res, status: { kind: "running", released: false } };
      };
      const sub2 = await runtime.submitTurn(s2, {
        clientTurnId: "ct-to-2",
        message: "Hang unconfirmed",
        idleTimeoutMs: 60,
      });
      const res2 = await sub2.completion;
      assert.equal(res2?.status, "interrupting");
      assert.equal(res2?.error_code, "oar_abort_unconfirmed");
      hub.sessionTelemetry = origTel;
    } finally {
      await runtime.close();
      await hub.disposeAll();
    }
  });
});

test("TsChatOarRuntime: crash recovery (completing, dead PID, live PID, foreign host) and FIFO queue drain", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const paths = chatStorePaths(root);
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({ runtimeRoot: root, hub });
    try {
      const localHost = lockHolderHostLabel();
      const localMid = lockHolderMachineId();

      // 1. Dead PID active turn -> recovered as server_restarted.
      const sDeadObj = await createManagedSession(root, workDir, { session_id: "sess-dead" });
      const sDead = String(sDeadObj.session_id);
      const tDeadRes = await acceptManagedTurn({
        runtime_root: root,
        session_id: sDead,
        client_turn_id: "ct-dead",
        message: "Crash mid-turn",
        origin: "web",
      });
      const tDeadId = String((tDeadRes.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: sDead,
        turn_id: tDeadId,
        expected_statuses: ["queued"],
        changes: { status: "running", started_at: new Date().toISOString() },
      });
      const deadLock = executionLockPath(paths, sDead, tDeadId);
      await atomicWriteChatJson(
        `${deadLock}.lock`,
        {
          schema_version: "file_lock_holder_v0",
          lock_id: computeLockId(deadLock),
          policy: "single_flight",
          host: localHost,
          ...(localMid ? { machine_id: localMid } : {}),
          pid: 999999,
          agent_id: "loopx-chat",
          operation: "execute_chat_turn",
          acquired_at: new Date().toISOString(),
        },
        { paths },
      );
      assert.equal((await inspectExecutionLockLiveness(deadLock)).state, "dead");

      // 2. Live PID active turn -> untouched.
      const sLiveObj = await createManagedSession(root, workDir, { session_id: "sess-live" });
      const sLive = String(sLiveObj.session_id);
      const tLiveRes = await acceptManagedTurn({
        runtime_root: root,
        session_id: sLive,
        client_turn_id: "ct-live",
        message: "Still alive",
        origin: "web",
      });
      const tLiveId = String((tLiveRes.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: sLive,
        turn_id: tLiveId,
        expected_statuses: ["queued"],
        changes: { status: "running", started_at: new Date().toISOString() },
      });
      await atomicWriteChatJson(
        `${executionLockPath(paths, sLive, tLiveId)}.lock`,
        {
          schema_version: "file_lock_holder_v0",
          lock_id: computeLockId(executionLockPath(paths, sLive, tLiveId)),
          policy: "single_flight",
          host: localHost,
          ...(localMid ? { machine_id: localMid } : {}),
          pid: process.pid,
          agent_id: "loopx-chat",
          operation: "execute_chat_turn",
          acquired_at: new Date().toISOString(),
        },
        { paths },
      );

      // 3. Foreign machine active turn -> untouched.
      const sForeignObj = await createManagedSession(root, workDir, { session_id: "sess-foreign" });
      const sForeign = String(sForeignObj.session_id);
      const tForeignRes = await acceptManagedTurn({
        runtime_root: root,
        session_id: sForeign,
        client_turn_id: "ct-foreign",
        message: "Foreign host",
        origin: "web",
      });
      const tForeignId = String((tForeignRes.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: sForeign,
        turn_id: tForeignId,
        expected_statuses: ["queued"],
        changes: { status: "running", started_at: new Date().toISOString() },
      });
      await atomicWriteChatJson(
        `${executionLockPath(paths, sForeign, tForeignId)}.lock`,
        {
          schema_version: "file_lock_holder_v0",
          lock_id: "foreign-lock-id",
          policy: "single_flight",
          host: "other-host",
          machine_id: "000000000000000000000000",
          pid: 999999,
          agent_id: "loopx-chat",
          operation: "execute_chat_turn",
          acquired_at: new Date().toISOString(),
        },
        { paths },
      );

      // 4. Completing turn with dead PID -> finalized to completed.
      const sCompObj = await createManagedSession(root, workDir, { session_id: "sess-comp" });
      const sComp = String(sCompObj.session_id);
      const tCompRes = await acceptManagedTurn({
        runtime_root: root,
        session_id: sComp,
        client_turn_id: "ct-comp",
        message: "Completing turn",
        origin: "web",
      });
      const tCompId = String((tCompRes.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: sComp,
        turn_id: tCompId,
        expected_statuses: ["queued"],
        changes: {
          status: "completing",
          started_at: new Date().toISOString(),
          completed_at: new Date().toISOString(),
          response: {
            schema_version: "loopx_chat_agent_response_v0",
            message: "Saved answer.",
            proposals: [],
            protected_action: null,
            gate: null,
          },
        },
      });
      await atomicWriteChatJson(
        `${executionLockPath(paths, sComp, tCompId)}.lock`,
        {
          schema_version: "file_lock_holder_v0",
          lock_id: computeLockId(executionLockPath(paths, sComp, tCompId)),
          policy: "single_flight",
          host: localHost,
          ...(localMid ? { machine_id: localMid } : {}),
          pid: 999998,
          agent_id: "loopx-chat",
          operation: "execute_chat_turn",
          acquired_at: new Date().toISOString(),
        },
        { paths },
      );

      const swept = await runtime.recoverDeadExecutionTurns();
      assert.equal(swept, 2);

      const deadTurn = (await loadTurn({ runtime_root: root, session_id: sDead, turn_id: tDeadId })).turn as JsonObject;
      assert.equal(deadTurn.status, "failed");
      assert.equal(deadTurn.error_code, "server_restarted");
      assert.equal(((await loadSession({ runtime_root: root, session_id: sDead })).session as JsonObject).active_turn_id, null);

      const liveTurn = (await loadTurn({ runtime_root: root, session_id: sLive, turn_id: tLiveId })).turn as JsonObject;
      assert.equal(liveTurn.status, "running");

      const foreignTurn = (await loadTurn({ runtime_root: root, session_id: sForeign, turn_id: tForeignId })).turn as JsonObject;
      assert.equal(foreignTurn.status, "running");

      const compTurn = (await loadTurn({ runtime_root: root, session_id: sComp, turn_id: tCompId })).turn as JsonObject;
      assert.equal(compTurn.status, "completed");
      assert.equal(((await loadSession({ runtime_root: root, session_id: sComp })).session as JsonObject).active_turn_id, null);

      // 5. FIFO queue drain executes multiple queued turns in order.
      const sQueueObj = await createManagedSession(root, workDir, { session_id: "sess-fifo" });
      const sQueue = String(sQueueObj.session_id);
      const q1 = await transactChatStore({
        op: "queue.create",
        runtime_root: root,
        session_id: sQueue,
        client_turn_id: "ct-q1",
        message: "First",
        origin: "web",
        max_pending: 4,
      });
      const q2 = await transactChatStore({
        op: "queue.create",
        runtime_root: root,
        session_id: sQueue,
        client_turn_id: "ct-q2",
        message: "Second",
        origin: "web",
        max_pending: 4,
      });
      const q1Id = String((q1.turn as JsonObject).turn_id);
      const q2Id = String((q2.turn as JsonObject).turn_id);
      const drained = await runtime.drainSessionQueue(sQueue, {
        openOptions: {
          runtimeId: "scripted",
          cwd: workDir,
          scriptedTurns: [{ text: "Reply 1" }, { text: "Reply 2" }],
        },
      });
      assert.equal(drained, 2);
      const d1 = (await loadTurn({ runtime_root: root, session_id: sQueue, turn_id: q1Id })).turn as JsonObject;
      const d2 = (await loadTurn({ runtime_root: root, session_id: sQueue, turn_id: q2Id })).turn as JsonObject;
      assert.equal(d1.status, "completed");
      assert.equal((d1.response as JsonObject).message, "Reply 1");
      assert.equal(d2.status, "completed");
      assert.equal((d2.response as JsonObject).message, "Reply 2");

      // Verify turnPath exists for reference consistency.
      assert.ok(turnPath(paths, sQueue, q1Id).endsWith(`${q1Id}.json`));
    } finally {
      await runtime.close();
      await hub.disposeAll();
    }
  });
});

test("review regressions P0/P1/P2: lock inode/fail-closed, recovery lock_id/pid, symlink lockId, barrier races, close drain, path traversal, protected_action, BigInt cursor", async () => {
  // P2: tokenCount(-0) normalizes to +0.
  assert.equal(Object.is(tokenCount(-0), 0), true);

  await withTempRuntime(async ({ root, workDir }) => {
    const paths = chatStorePaths(root);
    const localHost = lockHolderHostLabel();
    const localMid = lockHolderMachineId();

    // P0 #1: unreadable/corrupt holder JSON refuses acquisition fail-closed.
    const corruptLock = join(root, "corrupt.execution");
    await writeFile(`${corruptLock}.lock`, "{not-json", "utf8");
    assert.equal((await inspectExecutionLockLiveness(corruptLock)).state, "unreadable");
    assert.equal(await tryAcquireExecutionLock(corruptLock, { paths }), null);

    // P0 #1: symlinked .execution.lock refuses acquisition fail-closed.
    const realTarget = join(root, "outside.txt");
    await writeFile(realTarget, "x", "utf8");
    const symLock = join(root, "sym.execution");
    await symlink(realTarget, `${symLock}.lock`);
    assert.equal(await tryAcquireExecutionLock(symLock, { paths }), null);

    // P0 #1: in-place write preserves inode across acquire -> release.
    const inoLock = join(root, "ino.execution");
    const h1 = await tryAcquireExecutionLock(inoLock, { paths });
    assert.ok(h1);
    const inoBefore = (await stat(h1.holderPath)).ino;
    await h1.release();
    const inoAfter = (await stat(h1.holderPath)).ino;
    assert.equal(inoAfter, inoBefore);
    assert.equal((await inspectExecutionLockLiveness(inoLock)).state, "released");

    // P1 #1: pid <= 0 classifies as unreadable even with released_at set.
    const badPidLock = join(root, "badpid.execution");
    await writeFile(
      `${badPidLock}.lock`,
      JSON.stringify({ pid: 0, host: localHost, released_at: new Date().toISOString() }),
      "utf8",
    );
    assert.equal((await inspectExecutionLockLiveness(badPidLock)).state, "unreadable");
    await writeFile(
      `${badPidLock}.lock`,
      JSON.stringify({ pid: -1, host: localHost }),
      "utf8",
    );
    assert.equal((await inspectExecutionLockLiveness(badPidLock)).state, "unreadable");

    // P1 #1: symlinked directory computeLockId matches resolved real path.
    const symDir = join(root, "symdir");
    await symlink(workDir, symDir);
    assert.equal(
      computeLockId(join(symDir, "nonexistent.execution")),
      computeLockId(join(workDir, "nonexistent.execution")),
    );

    // P1 #1: wrong lock_id rejected by recoverExitedTurn.
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({ runtimeRoot: root, hub });
    try {
      const sWrongObj = await createManagedSession(root, workDir, { session_id: "sess-wrong-id" });
      const sWrong = String(sWrongObj.session_id);
      const tWrongRes = await acceptManagedTurn({
        runtime_root: root,
        session_id: sWrong,
        client_turn_id: "ct-wrong",
        message: "Wrong lock id",
        origin: "web",
      });
      const tWrongId = String((tWrongRes.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: sWrong,
        turn_id: tWrongId,
        expected_statuses: ["queued"],
        changes: { status: "running", started_at: new Date().toISOString() },
      });
      await atomicWriteChatJson(
        `${executionLockPath(paths, sWrong, tWrongId)}.lock`,
        {
          schema_version: "file_lock_holder_v0",
          lock_id: "0000000000000000",
          policy: "single_flight",
          host: localHost,
          ...(localMid ? { machine_id: localMid } : {}),
          pid: 999999,
          agent_id: "loopx-chat",
          operation: "execute_chat_turn",
          acquired_at: new Date().toISOString(),
        },
        { paths },
      );
      await runtime.recoverExitedTurn(sWrong, tWrongId);
      const stillRunning = (await loadTurn({ runtime_root: root, session_id: sWrong, turn_id: tWrongId })).turn as JsonObject;
      assert.equal(stillRunning.status, "running");

      // P1 #2: invalid abortReply.outcome on active abort sets in-memory barrier;
      // oar_turn_mismatch while running keeps barrier; slow inflight keeps barrier.
      const sBarObj = await createManagedSession(root, workDir, { session_id: "sess-bar2" });
      const sBar = String(sBarObj.session_id);
      await runtime.openOrResumeSession(sBar, {
        runtimeId: "scripted",
        cwd: workDir,
        scriptedTurns: [{ delayMs: 5000, text: "never" }],
      });
      const barBound = runtime.getBoundSession(sBar)!;
      const origAbort = hub.abortTurn.bind(hub);
      const origTel = hub.sessionTelemetry.bind(hub);
      hub.abortTurn = async () => ({
        schema_version: "loopx_oar_abort_result_v0",
        session_key: barBound.sessionKey,
        grant_revoked: false,
        outcome: { kind: "rejected", code: "busy" },
      });
      const barSub = await runtime.submitTurn(sBar, {
        clientTurnId: "ct-bar-1",
        message: "Active barrier test",
      });
      const barTurnId = String(barSub.turn.turn_id);
      for (let i = 0; i < 50 && !barBound.activeUpstreamTurnId; i += 1) {
        await new Promise((r) => setTimeout(r, 10));
      }
      await assert.rejects(
        () => runtime.interruptTurn(sBar, barTurnId, { timeoutMs: 200 }),
        (err: unknown) => err instanceof TsChatOarRuntimeError && err.errorCode === "oar_abort_unconfirmed",
      );
      assert.equal(barBound.unconfirmedTurnId, barTurnId);
      await assert.rejects(
        () => runtime.steerActiveTurn(sBar, { input: "x", expectedTurnId: barTurnId }),
        (err: unknown) => err instanceof TsChatOarRuntimeError && err.errorCode === "oar_abort_unconfirmed",
      );

      // oar_turn_mismatch while session still running keeps barrier.
      hub.abortTurn = async () => {
        const e = new Error("mismatch") as Error & { code: string };
        e.code = "oar_turn_mismatch";
        throw e;
      };
      hub.sessionTelemetry = async (k, so) => {
        const t = await origTel(k, so);
        return { ...t, status: { kind: "running", released: false } };
      };
      await assert.rejects(
        () => runtime.interruptTurn(sBar, barTurnId, { timeoutMs: 200 }),
        (err: unknown) => err instanceof TsChatOarRuntimeError && err.errorCode === "oar_abort_unconfirmed",
      );
      assert.equal(barBound.unconfirmedTurnId, barTurnId);

      // Slow-settling inflight keeps barrier intact on timeout.
      hub.abortTurn = async () => ({
        schema_version: "loopx_oar_abort_result_v0",
        session_key: barBound.sessionKey,
        grant_revoked: false,
        outcome: { kind: "accepted" },
      });
      await assert.rejects(
        () => runtime.interruptTurn(sBar, barTurnId, { timeoutMs: 50 }),
        (err: unknown) => err instanceof TsChatOarRuntimeError && err.errorCode === "oar_abort_unconfirmed",
      );
      assert.equal(barBound.unconfirmedTurnId, barTurnId);

      // P1 #3: inherited barrier on a second active turn fails cleanly with oar_previous_abort_unconfirmed
      // without trapping Turn 2 in interrupting/oar_abort_unconfirmed.
      const sBar2Obj = await createManagedSession(root, workDir, { session_id: "sess-bar-inherit" });
      const sBar2 = String(sBar2Obj.session_id);
      await runtime.openOrResumeSession(sBar2, {
        runtimeId: "scripted",
        cwd: workDir,
        scriptedTurns: [{ text: "never" }],
      });
      const bar2Bound = runtime.getBoundSession(sBar2)!;
      bar2Bound.unconfirmedTurnId = "older-unconfirmed-turn";
      bar2Bound.unconfirmedUpstreamTurnId = "older-upstream-turn";
      bar2Bound.unhealthy = true;
      const q2Bar = await acceptManagedTurn({
        runtime_root: root,
        session_id: sBar2,
        client_turn_id: "ct-bar-2",
        message: "Second turn during barrier",
        origin: "web",
      });
      const q2BarId = String((q2Bar.turn as JsonObject).turn_id);
      const q2Result = await runtime.runAcceptedTurn(sBar2, q2BarId);
      assert.equal(q2Result?.status, "failed");
      assert.equal(q2Result?.error_code, "oar_previous_abort_unconfirmed");
      assert.equal(runtime.getBoundSession(sBar2), bar2Bound);
      assert.equal(bar2Bound.unconfirmedTurnId, "older-unconfirmed-turn");
      const sBar2Reloaded = (await loadSession({ runtime_root: root, session_id: sBar2 })).session as JsonObject;
      assert.notEqual(sBar2Reloaded.status, "stale");
      bar2Bound.unconfirmedTurnId = null;
      bar2Bound.unconfirmedUpstreamTurnId = null;
      bar2Bound.unhealthy = false;

      // Clean up barSub.
      hub.abortTurn = origAbort;
      hub.sessionTelemetry = origTel;
      await origAbort(barBound.sessionKey, barBound.activeUpstreamTurnId ?? undefined).catch(() => {});
      await barSub.completion.catch(() => {});

      // P1 #3: interruptTurn arriving during openOrResumeSession prevents sendPrompt dispatch.
      const sRaceObj = await createManagedSession(root, workDir, { session_id: "sess-open-race" });
      const sRace = String(sRaceObj.session_id);
      let sendPromptCalled = false;
      const origOpen = runtime.openOrResumeSession.bind(runtime);
      const origSend = hub.sendPrompt.bind(hub);
      hub.sendPrompt = async (params, onEvent) => {
        sendPromptCalled = true;
        return await origSend(params, onEvent);
      };
      let releaseOpen!: () => void;
      let openEntered!: () => void;
      const enteredP = new Promise<void>((r) => { openEntered = r; });
      const gateP = new Promise<void>((r) => { releaseOpen = r; });
      runtime.openOrResumeSession = async (sid, opts) => {
        openEntered();
        await gateP;
        return await origOpen(sid, opts);
      };
      const raceSub = await runtime.submitTurn(sRace, {
        clientTurnId: "ct-open-race",
        message: "Cancel during open",
        openOptions: { runtimeId: "scripted", cwd: workDir, scriptedTurns: [{ text: "nope" }] },
      });
      await enteredP;
      const raceTurnId = String(raceSub.turn.turn_id);
      const intPromise = runtime.interruptTurn(sRace, raceTurnId, { timeoutMs: 2000 });
      for (let i = 0; i < 50; i += 1) {
        const cur = (await loadTurn({ runtime_root: root, session_id: sRace, turn_id: raceTurnId })).turn as JsonObject;
        if (cur?.status === "interrupting") break;
        await new Promise((r) => setTimeout(r, 5));
      }
      releaseOpen();
      const intResult = await intPromise;
      await raceSub.completion;
      assert.equal(intResult.status, "interrupted");
      assert.equal(sendPromptCalled, false);
      runtime.openOrResumeSession = origOpen;
      hub.sendPrompt = origSend;

      // P1 #4: concurrent TurnEventBuffer.close() calls both wait for final flush.
      const sBufObj = await createManagedSession(root, workDir, { session_id: "sess-buf" });
      const sBuf = String(sBufObj.session_id);
      const tBufRes = await acceptManagedTurn({
        runtime_root: root,
        session_id: sBuf,
        client_turn_id: "ct-buf",
        message: "Concurrent close",
        origin: "web",
      });
      const tBufId = String((tBufRes.turn as JsonObject).turn_id);
      const buf = await TurnEventBuffer.create({
        runtimeRoot: root,
        sessionId: sBuf,
        turnId: tBufId,
        eventFlushIntervalMs: 1000,
      });
      await buf.emit("answer.delta", { text: "chunk" });
      let c1Done = false;
      let c2Done = false;
      await Promise.all([
        buf.close().then(() => { c1Done = true; }),
        buf.close().then(() => { c2Done = true; }),
      ]);
      assert.equal(c1Done && c2Done, true);
      const bufEvents = await eventsAfter(paths, sBuf, tBufId, null);
      assert.equal(bufEvents.some((e) => e.kind === "answer.delta"), true);

      // P2: context_usage.updated is NOT written to <turn>.events.jsonl.
      const sNoEvObj = await createManagedSession(root, workDir, { session_id: "sess-no-usage-ev" });
      const sNoEv = String(sNoEvObj.session_id);
      const origSend2 = hub.sendPrompt.bind(hub);
      hub.sendPrompt = async (params, onEvent) => {
        const res = await origSend2(params, onEvent);
        return { ...res, context_usage: { tokens: 123, contextWindow: 1000 } };
      };
      const noEvSub = await runtime.submitTurn(sNoEv, {
        clientTurnId: "ct-no-ev",
        message: "Usage check",
        openOptions: { runtimeId: "scripted", cwd: workDir, scriptedTurns: [{ text: "ok" }] },
      });
      const noEvDone = await noEvSub.completion;
      hub.sendPrompt = origSend2;
      const noEvRows = await eventsAfter(paths, sNoEv, String(noEvDone!.turn_id), null);
      assert.equal(noEvRows.some((e) => e.kind === "context_usage.updated"), false);

      // P2: BigInt cursor > MAX_SAFE_INTEGER triggers compacted terminal recovery.
      const bigRecovered = await eventsAfter(paths, sNoEv, String(noEvDone!.turn_id), "99999999999999999999999999", {
        terminalKind: "turn.completed",
        awaitingTerminal: false,
      });
      assert.equal(bigRecovered.length, 1);
      assert.equal(bigRecovered[0]!.kind, "turn.completed");
      assert.equal(bigRecovered[0]!.replay_after, "99999999999999999999999999");

      // P1 #4: runtime.close() waits for inflight turn teardown.
      await runtime.close();
      await hub.disposeAll();
    } finally {
      await runtime.close().catch(() => {});
      await hub.disposeAll().catch(() => {});
    }

    // P1 #5: path traversal redaction & chunk-split protected root with spaces.
    const { redactLocalPaths } = await import("../../loopx/control_plane/chat/chat_activity.ts");
    const traversed1 = redactLocalPaths("/custom/proj/../other/secret", ["/custom/proj"], true);
    assert.equal(traversed1.includes("/custom/proj"), false);
    const traversed2 = redactLocalPaths("/custom/proj/sub/%2e%2e/src/app.ts", ["/custom/proj"], true);
    assert.equal(traversed2.includes("/custom/proj"), false);

    const spaceRoot = `/custom/my spaced project dir ${"segment-".repeat(22)}root`;
    const filter = new VisibleResponseStreamFilter({ protectedPaths: [spaceRoot] });
    const half = Math.floor(spaceRoot.length / 2);
    const f1 = filter.feed(spaceRoot.slice(0, half));
    const f2 = filter.feed(`${spaceRoot.slice(half)}/file.ts\n`);
    const f3 = filter.finish();
    assert.equal(f1, "");
    assert.equal((f1 + f2 + f3).includes(spaceRoot.slice(0, half)), false);
    assert.equal((f1 + f2 + f3).includes("file.ts"), true);

    // P1 #5 & P2: protected_action validation, proposals goal_id/priority, unfinished_work guard.
    const badPA1 = parseAgentResponse(
      'ok<loopx-review-json>{"message":"","protected_action":{"operation":"merge","summary":"no target"}}</loopx-review-json>',
    );
    assert.equal(badPA1.protected_action, null);
    const badPA2 = parseAgentResponse(
      'ok<loopx-review-json>{"message":"","protected_action":{"operation":"merge","target":"/tmp/local/file","summary":"bad"}}</loopx-review-json>',
    );
    assert.equal(badPA2.protected_action, null);
    const badPA3 = parseAgentResponse(
      'ok<loopx-review-json>{"message":"","protected_action":{"operation":"deploy","target":"svc","summary":"bad","admin_bypass":true}}</loopx-review-json>',
    );
    assert.equal(badPA3.protected_action, null);
    const goodPA = parseAgentResponse(
      'ok<loopx-review-json>{"message":"","protected_action":{"operation":"merge","target":"pr#42","summary":"merge it","admin_bypass":true}}</loopx-review-json>',
    );
    assert.deepEqual(goodPA.protected_action, {
      operation: "merge",
      target: "pr#42",
      summary: "merge it",
      admin_bypass: true,
    });
    const propRes = parseAgentResponse(
      'ok<loopx-review-json>{"message":"","proposals":[{"kind":"todo","goal_id":"bad id!","text":"drop"},{"kind":"todo","goal_id":"g-1","text":"keep","priority":"urgent"}]}</loopx-review-json>',
    );
    assert.deepEqual(propRes.proposals, [
      { kind: "todo", goal_id: "g-1", text: "keep", priority: "P1", rationale: "" },
    ]);
    const uwRes = parseAgentResponse(
      'ok<loopx-review-json>{"message":"","context_handoff":{"goal_id":"g-1"},"unfinished_work":{"remaining":"x","dependency":"y","effects_settled":true}}</loopx-review-json>',
    );
    assert.equal(uwRes.unfinished_work, undefined);
  });
});

test("interruptTurn during updateTurn before sendPrompt succeeds with zero upstream dispatch", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({
      runtimeRoot: root,
      hub,
      eventFlushIntervalMs: 10,
      metadataCheckpointIntervalMs: 25,
    });
    try {
      const sObj = await createManagedSession(root, workDir, {
        session_id: "sess-update-turn-race",
      });
      const sessionId = String(sObj.session_id);
      const bound = await runtime.openOrResumeSession(sessionId, {
        runtimeId: "scripted",
        cwd: workDir,
        scriptedTurns: [{ text: "must not dispatch" }],
      });

      let sendPromptCalls = 0;
      const origSend = hub.sendPrompt.bind(hub);
      hub.sendPrompt = async (params, onEvent) => {
        sendPromptCalls += 1;
        return await origSend(params, onEvent);
      };

      const abortOutcomes: unknown[] = [];
      const origAbort = hub.abortTurn.bind(hub);
      hub.abortTurn = async (sessionKey, expectedTurnId) => {
        const res = await origAbort(sessionKey, expectedTurnId);
        abortOutcomes.push(res.outcome);
        return res;
      };

      let enteredUpdate!: () => void;
      let releaseUpdate!: () => void;
      const updateEnteredP = new Promise<void>((r) => { enteredUpdate = r; });
      const updateGateP = new Promise<void>((r) => { releaseUpdate = r; });

      const runtimeInternal = runtime as unknown as {
        persistUpstreamTurnId: (
          sessionId: string,
          turnId: string,
          upstreamTurnId: string,
        ) => Promise<void>;
      };
      const origPersist = runtimeInternal.persistUpstreamTurnId.bind(runtime);
      runtimeInternal.persistUpstreamTurnId = async (sid, tid, upstreamId) => {
        enteredUpdate();
        await updateGateP;
        await origPersist(sid, tid, upstreamId);
      };

      const sub = await runtime.submitTurn(sessionId, {
        clientTurnId: "ct-update-race",
        message: "Cancel while recording upstream_turn_id",
        openOptions: {
          runtimeId: "scripted",
          cwd: workDir,
          scriptedTurns: [{ text: "must not dispatch" }],
        },
      });
      const turnId = String(sub.turn.turn_id);
      await updateEnteredP;

      // Bound turn ids are set, but hub has not received sendPrompt yet (no_active_turn).
      assert.equal(bound.activeTurnId, turnId);
      assert.ok(bound.activeUpstreamTurnId);

      const intPromise = runtime.interruptTurn(sessionId, turnId, { timeoutMs: 2000 });
      for (let i = 0; i < 100; i += 1) {
        const cur = (await loadTurn({ runtime_root: root, session_id: sessionId, turn_id: turnId })).turn as JsonObject;
        if (cur?.status === "interrupting" && abortOutcomes.length > 0) break;
        await new Promise((r) => setTimeout(r, 5));
      }
      assert.equal(abortOutcomes.length, 1);
      assert.equal((abortOutcomes[0] as JsonObject).code, "no_active_turn");

      // Release updateTurn; runtime must re-check cancellation and skip sendPrompt.
      releaseUpdate();
      const intResult = await intPromise;
      const execResult = await sub.completion;

      assert.equal(intResult.status, "interrupted");
      assert.ok(execResult?.status === "interrupting" || execResult?.status === "interrupted");
      assert.equal(sendPromptCalls, 0);
      assert.equal(bound.activeTurnId, null);
      assert.equal(bound.activeUpstreamTurnId, null);

      const reloadedSession = (await loadSession({ runtime_root: root, session_id: sessionId })).session as JsonObject;
      assert.equal(reloadedSession.active_turn_id, null);
      const reloadedTurn = (await loadTurn({ runtime_root: root, session_id: sessionId, turn_id: turnId })).turn as JsonObject;
      assert.equal(reloadedTurn.status, "interrupted");
      assert.ok(reloadedTurn.upstream_turn_id);

      const turnEvents = await eventsAfter(chatStorePaths(root), sessionId, turnId, null);
      assert.equal(turnEvents.some((e) => e.kind === "turn.started"), false);
      assert.equal(turnEvents.some((e) => e.kind === "turn.interrupted"), true);
    } finally {
      await runtime.close().catch(() => {});
      await hub.disposeAll().catch(() => {});
    }
  });
});

test("interruptTurn winning while post-updateTurn executionEnded awaits stale snapshot skips sendPrompt", async () => {
  await withTempRuntime(async ({ root, workDir }) => {
    const hub = new OarSessionHub();
    const runtime = new TsChatOarRuntime({
      runtimeRoot: root,
      hub,
      eventFlushIntervalMs: 10,
      metadataCheckpointIntervalMs: 25,
    });
    try {
      const sObj = await createManagedSession(root, workDir, {
        session_id: "sess-exec-ended-race",
      });
      const sessionId = String(sObj.session_id);
      const bound = await runtime.openOrResumeSession(sessionId, {
        runtimeId: "scripted",
        cwd: workDir,
        scriptedTurns: [{ text: "must not dispatch" }],
      });

      let sendPromptCalls = 0;
      const origSend = hub.sendPrompt.bind(hub);
      hub.sendPrompt = async (params, onEvent) => {
        sendPromptCalls += 1;
        return await origSend(params, onEvent);
      };

      const abortOutcomes: unknown[] = [];
      const origAbort = hub.abortTurn.bind(hub);
      hub.abortTurn = async (sessionKey, expectedTurnId) => {
        const res = await origAbort(sessionKey, expectedTurnId);
        abortOutcomes.push(res.outcome);
        return res;
      };

      const runtimeInternal = runtime as unknown as {
        persistUpstreamTurnId: (
          sessionId: string,
          turnId: string,
          upstreamTurnId: string,
        ) => Promise<void>;
        loadExecutionState: (
          sessionId: string,
          turnId: string,
        ) => Promise<{ session: JsonObject | null; turn: JsonObject | null }>;
      };
      let persisted = false;
      const origPersist = runtimeInternal.persistUpstreamTurnId.bind(runtime);
      runtimeInternal.persistUpstreamTurnId = async (sid, tid, upstreamId) => {
        await origPersist(sid, tid, upstreamId);
        persisted = true;
      };

      const intHolder: { promise: Promise<JsonObject> | null } = { promise: null };
      const origLoadState = runtimeInternal.loadExecutionState.bind(runtime);
      runtimeInternal.loadExecutionState = async (sid, tid) => {
        const staleSnapshot = await origLoadState(sid, tid);
        if (persisted && intHolder.promise === null) {
          // Pre-interrupt snapshot is still "starting"; interrupt wins BEFORE this await returns.
          assert.equal(staleSnapshot.turn?.status, "starting");
          intHolder.promise = runtime.interruptTurn(sid, tid, { timeoutMs: 2000 });
          for (let i = 0; i < 100; i += 1) {
            const cur = (await loadTurn({ runtime_root: root, session_id: sid, turn_id: tid })).turn as JsonObject;
            if (cur?.status === "interrupting" && abortOutcomes.length > 0) break;
            await new Promise((r) => setTimeout(r, 5));
          }
          assert.equal(abortOutcomes.length, 1);
          assert.equal((abortOutcomes[0] as JsonObject).code, "no_active_turn");
        }
        return staleSnapshot;
      };

      const sub = await runtime.submitTurn(sessionId, {
        clientTurnId: "ct-exec-ended-race",
        message: "Cancel while executionEnded awaits stale snapshot",
        openOptions: {
          runtimeId: "scripted",
          cwd: workDir,
          scriptedTurns: [{ text: "must not dispatch" }],
        },
      });
      const turnId = String(sub.turn.turn_id);
      const execResult = await sub.completion;
      assert.ok(intHolder.promise);
      const intResult = await intHolder.promise;

      assert.equal(intResult.status, "interrupted");
      assert.ok(execResult?.status === "interrupting" || execResult?.status === "interrupted");
      assert.equal(sendPromptCalls, 0);
      assert.equal(bound.activeTurnId, null);
      assert.equal(bound.activeUpstreamTurnId, null);

      const reloadedSession = (await loadSession({ runtime_root: root, session_id: sessionId })).session as JsonObject;
      assert.equal(reloadedSession.active_turn_id, null);
      const reloadedTurn = (await loadTurn({ runtime_root: root, session_id: sessionId, turn_id: turnId })).turn as JsonObject;
      assert.equal(reloadedTurn.status, "interrupted");
    } finally {
      await runtime.close().catch(() => {});
      await hub.disposeAll().catch(() => {});
    }
  });
});
