import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { setTimeout as sleep } from "node:timers/promises";

import { scriptedRuntime } from "@botiverse/oar/testing";

import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { LoopxControlPlaneMcpBridge } from "../../loopx/control_plane/oar/control_plane_mcp.ts";
import {
  OAR_BUILTIN_RUNTIME_IDS,
  loadedOarRuntimeIds,
  probeOarRuntime,
  resolveOarRuntimeId,
} from "../../loopx/control_plane/oar/runtime_loader.ts";
import {
  OarSessionHub,
  decodeAnswerQuestionParams,
  decodeOpenSessionParams,
  decodeSendPromptParams,
} from "../../loopx/control_plane/oar/session_hub.ts";
import {
  DEFAULT_RETAINED_BYTES,
  buildLoopxSessionOptions,
} from "../../loopx/control_plane/oar/session_policy.ts";

async function tempDir(t: test.TestContext, prefix = "oar-hub-"): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), prefix));
  t.after(() => rm(dir, { recursive: true, force: true }));
  return dir;
}

async function mcpRpc(
  url: string,
  headers: Readonly<Record<string, string>> | undefined,
  method: string,
  params: Record<string, unknown> = {},
): Promise<Record<string, unknown>> {
  const res = await fetch(url, {
    method: "POST",
    headers: {
      "content-type": "application/json",
      accept: "application/json, text/event-stream",
      ...(headers ?? {}),
    },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
  });
  assert.equal(res.status, 200, `MCP ${method} returned HTTP ${res.status}`);
  return (await res.json()) as Record<string, unknown>;
}

test("runtime_loader resolves built-in runtime IDs and legacy LoopX aliases", () => {
  assert.ok(OAR_BUILTIN_RUNTIME_IDS.includes("codex"));
  assert.ok(OAR_BUILTIN_RUNTIME_IDS.includes("dsh"));
  assert.ok(OAR_BUILTIN_RUNTIME_IDS.includes("claude"));
  assert.ok(OAR_BUILTIN_RUNTIME_IDS.includes("pi"));
  assert.ok(OAR_BUILTIN_RUNTIME_IDS.includes("antigravity"));
  assert.equal(resolveOarRuntimeId("deepseek_harness_segment"), "dsh");
  assert.equal(resolveOarRuntimeId("agy"), "antigravity");
  assert.equal(resolveOarRuntimeId("claude-code"), "claude");
  assert.equal(resolveOarRuntimeId("codex_cli"), "codex");
  assert.equal(resolveOarRuntimeId("opencode2"), "opencode");
  assert.equal(resolveOarRuntimeId("nonexistent-runtime"), null);
});

test("buildLoopxSessionOptions overrides OAR YOLO defaults for Codex and DSH", async () => {
  const { codexRuntime } = await import("@botiverse/oar/runtimes/codex");
  const { dshRuntime } = await import("@botiverse/oar/runtimes/dsh");

  const codexReadOnly = buildLoopxSessionOptions(codexRuntime, {
    cwd: "/tmp/workspace",
    permissionMode: "read_only",
  });
  assert.equal(codexReadOnly.securityBoundary.yolo_overridden, true);
  assert.equal(codexReadOnly.securityBoundary.retained_bytes, DEFAULT_RETAINED_BYTES);
  assert.ok(
    codexReadOnly.sessionOptions.launchArgs?.includes('sandbox_mode="read-only"'),
    `expected read-only sandbox flag, got ${JSON.stringify(codexReadOnly.sessionOptions.launchArgs)}`,
  );
  if (process.platform !== "win32") {
    assert.equal(codexReadOnly.sessionOptions.endTurnProcessesOnAbort, true);
  }

  const codexWrite = buildLoopxSessionOptions(codexRuntime, {
    cwd: "/tmp/workspace",
    permissionMode: "workspace_write",
  });
  assert.ok(codexWrite.sessionOptions.launchArgs?.includes('sandbox_mode="workspace-write"'));

  const dshReadOnly = buildLoopxSessionOptions(dshRuntime, {
    cwd: "/tmp/workspace",
    permissionMode: "read_only",
  });
  assert.equal(dshReadOnly.securityBoundary.yolo_overridden, true);
  assert.equal(dshReadOnly.sessionOptions.env?.DSH_PERMISSION_MODE, "plan");

  // Explicitly refusing unsupported options fails closed before opening.
  assert.throws(
    () =>
      buildLoopxSessionOptions(dshRuntime, {
        cwd: "/tmp/workspace",
        permissionMode: "workspace_write",
        outputSchema: { type: "object" },
      }),
    /refuses session option 'outputSchema'/,
  );
});

test("LoopxControlPlaneMcpBridge serves in-process SQLite authority tools and enforces per-turn grant revocation", async t => {
  const dir = await tempDir(t, "oar-mcp-");
  const store = new SqliteAuthorityStore(dir, "goal-alpha");
  const seeded = await store.commitAuthority({
    expected_provider_revision: null,
    operation_id: "seed-1",
    next_projection: {
      goal_id: "goal-alpha",
      todos: [
        { todo_id: "todo-1", status: "open", text: "first" },
        { todo_id: "todo-2", status: "done", text: "second" },
      ],
    },
    events: [],
    receipts: [],
  });
  assert.equal(seeded.status, "applied");

  const bridge = new LoopxControlPlaneMcpBridge({ serverName: "loopx_test_cp" });
  t.after(() => bridge.close());
  const served = await bridge.start();
  assert.equal(served.server.type, "http");
  assert.ok(served.server.url.startsWith("http://127.0.0.1:"));

  await mcpRpc(served.server.url, served.server.headers, "initialize", {
    protocolVersion: "2025-03-26",
    capabilities: {},
    clientInfo: { name: "test", version: "0.0.0" },
  });

  // Before any turn grant is issued, every tool call must fail closed.
  const denied = await mcpRpc(served.server.url, served.server.headers, "tools/call", {
    name: "loopx_turn_grant_status",
    arguments: {},
  });
  const deniedResult = denied.result as { isError?: boolean; content: Array<{ text: string }> };
  assert.equal(deniedResult.isError, true);
  assert.match(deniedResult.content[0]!.text, /turn_capability_grant_revoked/);

  // Issue a scoped turn grant bound to the live SQLite authority directory.
  const grant = bridge.issueTurnGrant({
    goalId: "goal-alpha",
    goalInstanceId: "gi-1",
    turnId: "turn-1",
    actorId: "worker-a",
    leaseEpoch: 3,
    allowWrite: false,
    sqliteAuthorityDir: dir,
  });

  const statusResp = await mcpRpc(served.server.url, served.server.headers, "tools/call", {
    name: "loopx_authority_status",
    arguments: {},
  });
  const statusResult = statusResp.result as { isError?: boolean; content: Array<{ text: string }> };
  assert.notEqual(statusResult.isError, true);
  const parsed = JSON.parse(statusResult.content[0]!.text) as Record<string, unknown>;
  assert.equal(parsed.ok, true);
  assert.equal(parsed.goal_id, "goal-alpha");
  assert.equal(parsed.cursor, "1");
  assert.equal(parsed.todo_count, 2);

  // Revoking the grant immediately blocks late tool calls on the same MCP server.
  assert.equal(bridge.revokeActiveGrant("turn_completed"), true);
  assert.equal(grant.revoked, true);
  const afterRevoke = await mcpRpc(served.server.url, served.server.headers, "tools/call", {
    name: "loopx_authority_status",
    arguments: {},
  });
  const afterResult = afterRevoke.result as { isError?: boolean; content: Array<{ text: string }> };
  assert.equal(afterResult.isError, true);
  assert.match(afterResult.content[0]!.text, /turn_capability_grant_revoked/);
});

test("OarSessionHub runs persistent multi-turn scripted session, steering, abort, and view folds", async t => {
  const dir = await tempDir(t, "oar-scripted-");
  let turnIndex = 0;
  const runtime = scriptedRuntime({
    id: "scripted-loopx",
    model: "scripted-v1",
    turn: async (turn) => {
      turnIndex += 1;
      if (turn.input === "slow-abort") {
        turn.say("starting slow work");
        await sleep(5_000, undefined, { signal: turn.signal }).catch(() => {});
        return;
      }
      if (turn.input === "steer-target") {
        turn.say("working");
        await sleep(60);
        turn.say(` steered=${turn.steered.join(",")}`);
        return;
      }
      turn.say(`turn-${turnIndex}:${turn.input}`);
    },
  });

  const hub = new OarSessionHub({
    runtimeResolver: async () => runtime,
  });
  t.after(() => hub.disposeAll());

  const probed = await probeOarRuntime(runtime);
  assert.equal(probed.probe.available, true);
  assert.equal(probed.probe.runtime_id, "scripted-loopx");

  const opened = await hub.openSession({
    sessionKey: "sess-1",
    runtimeId: "scripted-loopx",
    cwd: dir,
    permissionMode: "workspace_write",
  });
  assert.equal(opened.session_key, "sess-1");
  assert.equal(hub.activeSessionCount, 1);

  // Turn 1
  const r1 = await hub.sendPrompt({
    sessionKey: "sess-1",
    input: "hello",
    inputId: "ingress-1",
  });
  assert.equal(r1.kind, "ended");
  assert.equal(r1.text, "turn-1:hello");

  // Turn 2 on the SAME persistent session (zero cold start!)
  const r2 = await hub.sendPrompt({
    sessionKey: "sess-1",
    input: "follow-up",
    inputId: "ingress-2",
  });
  assert.equal(r2.kind, "ended");
  assert.equal(r2.text, "turn-2:follow-up");

  // Turn 3 with live steerOrQueue while running
  const steerTurnPromise = hub.sendPrompt({
    sessionKey: "sess-1",
    input: "steer-target",
    inputId: "ingress-3",
  });
  await sleep(15);
  const steered = await hub.steerOrQueue({
    sessionKey: "sess-1",
    input: "pivot-now",
    inputId: "ingress-steer-1",
  });
  assert.equal((steered.result as { landed: string }).landed, "steered");
  const r3 = await steerTurnPromise;
  assert.equal(r3.kind, "ended");
  assert.match(String(r3.text), /steered=pivot-now/);

  // Turn 4 aborted cleanly while keeping session alive for Turn 5
  const abortPromise = hub.sendPrompt({
    sessionKey: "sess-1",
    input: "slow-abort",
    inputId: "ingress-4",
  });
  await sleep(20);
  const aborted = await hub.abortTurn("sess-1");
  assert.equal((aborted.outcome as { kind: string }).kind, "accepted");
  const r4 = await abortPromise;
  assert.ok(r4.kind === "interrupted" || r4.kind === "ended");

  // Turn 5 proves the session stayed usable after abort
  const r5 = await hub.sendPrompt({
    sessionKey: "sess-1",
    input: "after-abort",
    inputId: "ingress-5",
  });
  assert.equal(r5.kind, "ended");
  assert.equal(r5.text, "turn-5:after-abort");

  // Records & reduced SessionView/Conversation projection
  const records = hub.readRecords({ sessionKey: "sess-1", afterSeq: -1, includeView: true });
  assert.ok(Array.isArray(records.records) && records.records.length > 0);
  assert.ok(records.view && typeof records.view === "object");
  assert.ok(records.conversation && typeof records.conversation === "object");

  const closed = await hub.closeSession("sess-1");
  assert.equal(closed.closed, true);
  assert.equal(hub.activeSessionCount, 0);
  assert.ok(Array.isArray(loadedOarRuntimeIds()));
});

test("OarSessionHub rejects overlapping prompts before replacing active turn authorization", async t => {
  const dir = await tempDir(t, "oar-overlap-");
  const runtime = scriptedRuntime({
    id: "scripted-overlap",
    model: "scripted-v1",
    turn: async (turn) => {
      await sleep(120);
      turn.say(`completed:${turn.input}`);
    },
  });

  const hub = new OarSessionHub({
    runtimeResolver: async () => runtime,
  });
  t.after(() => hub.disposeAll());

  await hub.openSession({
    sessionKey: "sess-overlap",
    runtimeId: "scripted-overlap",
    cwd: dir,
    permissionMode: "workspace_write",
    attachControlPlaneMcp: true,
  });

  const firstPromise = hub.sendPrompt({
    sessionKey: "sess-overlap",
    input: "first-turn",
    grant: {
      goalId: "goal-first",
      turnId: "turn-first",
      actorId: "actor-first",
      allowWrite: true,
    },
  });

  await sleep(20);

  // Overlapping second prompt must fail with oar_session_busy WITHOUT revoking
  // or replacing the first turn's active grant or abort controller.
  await assert.rejects(
    () =>
      hub.sendPrompt({
        sessionKey: "sess-overlap",
        input: "second-turn",
        grant: {
          goalId: "goal-second",
          turnId: "turn-second",
          actorId: "actor-second",
          allowWrite: false,
        },
      }),
    (err: unknown) => {
      assert.equal((err as { code?: string }).code, "oar_session_busy");
      return true;
    },
  );

  const firstResult = await firstPromise;
  assert.equal(firstResult.kind, "ended");
  assert.equal(firstResult.text, "completed:first-turn");
});

test("OAR RPC decoders translate snake_case payloads and validate answer_question", () => {
  const opened = decodeOpenSessionParams({
    runtime_id: "codex",
    session_key: "sess-snake",
    cwd: "/tmp/ws",
    permission_mode: "read_only",
    service_tier: "priority",
    system_prompt: "sys",
    append_system_prompt: "more",
    additional_directories: ["/tmp/extra"],
    disallowed_tools: ["Bash"],
    launch_args: ["--flag"],
    attach_control_plane_mcp: true,
    retained_bytes: 2048,
    user_questions: "host",
    end_turn_processes_on_abort: true,
  });
  assert.equal(opened.runtimeId, "codex");
  assert.equal(opened.sessionKey, "sess-snake");
  assert.equal(opened.permissionMode, "read_only");
  assert.equal(opened.serviceTier, "priority");
  assert.equal(opened.systemPrompt, "sys");
  assert.equal(opened.appendSystemPrompt, "more");
  assert.deepEqual(opened.additionalDirectories, ["/tmp/extra"]);
  assert.deepEqual(opened.disallowedTools, ["Bash"]);
  assert.deepEqual(opened.launchArgs, ["--flag"]);
  assert.equal(opened.attachControlPlaneMcp, true);
  assert.equal(opened.retainedBytes, 2048);
  assert.equal(opened.userQuestions, "host");
  assert.equal(opened.endTurnProcessesOnAbort, true);

  const prompt = decodeSendPromptParams({
    session_key: "sess-snake",
    input: "hello",
    input_id: "req-1",
    timeout_ms: 45_000,
    grant: {
      goal_id: "goal-1",
      goal_instance_id: "gi-1",
      turn_id: "turn-1",
      actor_id: "agent-1",
      lease_epoch: 2,
      allow_write: true,
      sqlite_authority_dir: "/tmp/auth",
    },
  });
  assert.equal(prompt.sessionKey, "sess-snake");
  assert.equal(prompt.inputId, "req-1");
  assert.equal(prompt.timeoutMs, 45_000);
  assert.equal(prompt.grant?.goalId, "goal-1");
  assert.equal(prompt.grant?.turnId, "turn-1");
  assert.equal(prompt.grant?.actorId, "agent-1");
  assert.equal(prompt.grant?.allowWrite, true);

  const answered = decodeAnswerQuestionParams({
    session_key: "sess-snake",
    request_id: "q-1",
    answer: { kind: "answered", answers: { env: { selected: ["prod"], text: "us-east" } } },
  });
  assert.equal(answered.sessionKey, "sess-snake");
  assert.equal(answered.requestId, "q-1");
  assert.equal(answered.answer.kind, "answered");

  const declined = decodeAnswerQuestionParams({
    session_key: "sess-snake",
    request_id: "q-2",
    answer: { kind: "declined", reason: "cancelled" },
  });
  assert.equal(declined.answer.kind, "declined");

  assert.throws(
    () => decodeAnswerQuestionParams({ session_key: "sess-snake", request_id: "q-3", answer: { kind: "bad" } }),
    /answer\.kind/,
  );
});
