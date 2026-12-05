import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createConnection, createServer as createNetServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { scriptedRuntime } from "@botiverse/oar/testing";

import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {
  buildStdioMcpServerSpec,
  createLoopbackCallbackTool,
  LoopxControlPlaneMcpBridge,
} from "../../loopx/control_plane/oar/control_plane_mcp.ts";
import {
  mapOarTurnOutcomeToLoopxFailure,
  normalizeOarError,
} from "../../loopx/control_plane/oar/error_mapping.ts";
import {
  clearPiDurableRuntime,
  listOarRuntimeCatalog,
  loadOarRuntime,
  loadWorkbenchCursorRuntime,
  OAR_BUILTIN_RUNTIME_IDS,
  probeOarRuntime,
  registerPiDurableRuntime,
  resolveOarRuntimeFromCommand,
  resolveOarRuntimeId,
  resolveRuntimeInstallation,
} from "../../loopx/control_plane/oar/runtime_loader.ts";
import {
  OarSessionHub,
  decodeAnswerQuestionParams,
  decodeOpenSessionParams,
  decodeSendPromptParams,
} from "../../loopx/control_plane/oar/session_hub.ts";
import { postLoopbackJson } from "../../loopx/control_plane/oar/loopback_http.ts";
import { buildLoopxSessionOptions } from "../../loopx/control_plane/oar/session_policy.ts";

async function tempDir(t: test.TestContext, prefix = "oar-hub-"): Promise<string> {
  const dir = await mkdtemp(path.join(tmpdir(), prefix));
  t.after(() => rm(dir, { recursive: true, force: true }));
  return dir;
}

test("runtime_loader resolves built-in runtime IDs, legacy aliases, catalog, and ACP commands", () => {
  assert.equal(resolveOarRuntimeId("codex-cli"), "codex");
  assert.equal(resolveOarRuntimeId("claude-code"), "claude");
  assert.equal(resolveOarRuntimeId("deepseek-harness"), "dsh");
  assert.equal(resolveOarRuntimeId("deepseek_harness_segment"), "dsh");
  assert.equal(resolveOarRuntimeId("agy"), "antigravity");
  assert.equal(resolveOarRuntimeId("opencode2"), "opencode");
  assert.equal(resolveOarRuntimeId("droid"), "factory");
  assert.equal(resolveOarRuntimeId("unknown-host"), null);

  assert.equal(resolveOarRuntimeFromCommand(["kimi", "acp"]), "kimi");
  assert.equal(resolveOarRuntimeFromCommand(["/usr/local/bin/opencode", "acp"]), "opencode");
  assert.equal(resolveOarRuntimeFromCommand(["agy", "acp"]), "antigravity");
  assert.equal(resolveOarRuntimeFromCommand(["kiro-cli", "acp"]), null);

  const catalog = listOarRuntimeCatalog();
  assert.ok(catalog.length >= 14);
  const dshEntry = catalog.find((entry) => entry.runtime_id === "dsh");
  assert.ok(dshEntry);
  assert.equal(dshEntry.bin_env_var, "OAR_DSH_BIN");
  assert.ok(dshEntry.aliases.includes("deepseek-harness"));
});

test("buildLoopxSessionOptions overrides OAR YOLO defaults for Codex, Claude, and DSH", async () => {
  const codex = await loadOarRuntime("codex");
  const codexReadOnly = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/loopx-work",
    permissionMode: "read_only",
    model: "gpt-5.4",
    effort: "high",
  });
  assert.equal(codexReadOnly.securityBoundary.yolo_overridden, true);
  assert.equal(codexReadOnly.securityBoundary.native_permissions_inherited, true);
  assert.equal(codexReadOnly.securityBoundary.codex_sandbox_mode, "read-only");
  assert.equal(codexReadOnly.sessionOptions.nativePermissions, "inherit");
  assert.ok(codexReadOnly.sessionOptions.launchArgs?.includes('sandbox_mode="read-only"'));
  assert.ok(codexReadOnly.sessionOptions.launchArgs?.includes('approval_policy="never"'));

  const codexScopedWrite = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/loopx-work",
    permissionMode: "workspace_write",
    writeDirectory: "/tmp/loopx-work/src",
  });
  assert.equal(codexScopedWrite.securityBoundary.codex_sandbox_mode, "directory:/tmp/loopx-work/src");
  assert.ok(codexScopedWrite.sessionOptions.launchArgs?.includes("--strict-config"));
  assert.ok(codexScopedWrite.sessionOptions.launchArgs?.includes("--ignore-rules"));

  const dsh = await loadOarRuntime("dsh");
  const dshReadOnly = buildLoopxSessionOptions(dsh, {
    cwd: "/tmp/loopx-work",
    permissionMode: "read_only",
    provider: "deepseek-official",
    model: "deepseek-reasoner",
    env: { DSH_PERMISSION_MODE: "danger-full-access" },
  });
  assert.equal(dshReadOnly.sessionOptions.model, "deepseek-official/deepseek-reasoner");
  assert.equal(dshReadOnly.sessionOptions.env?.DSH_PERMISSION_MODE, "read-only");
  assert.equal(dshReadOnly.securityBoundary.dsh_permission_mode, "read-only");

  const dshWorkspaceWrite = buildLoopxSessionOptions(dsh, {
    cwd: "/tmp/loopx-work",
    permissionMode: "workspace_write",
    model: "deepseek/deepseek-reasoner",
  });
  assert.equal(dshWorkspaceWrite.sessionOptions.env?.DSH_PERMISSION_MODE, "workspace-write");
  assert.equal(dshWorkspaceWrite.securityBoundary.dsh_permission_mode, "workspace-write");

  const claude = await loadOarRuntime("claude");
  const claudeReadOnly = buildLoopxSessionOptions(claude, {
    cwd: "/tmp/loopx-work",
    permissionMode: "read_only",
    toolScope: "read_only",
  });
  assert.equal(claudeReadOnly.securityBoundary.claude_permission_mode, "plan");
  assert.ok(claudeReadOnly.sessionOptions.launchArgs?.includes("--permission-mode"));
  assert.ok(claudeReadOnly.sessionOptions.launchArgs?.includes("plan"));
  assert.ok(claudeReadOnly.sessionOptions.launchArgs?.includes("--disable-slash-commands"));
  assert.ok(claudeReadOnly.sessionOptions.launchArgs?.includes("Read,Glob,Grep"));
  assert.ok(claudeReadOnly.sessionOptions.disallowedTools?.includes("Bash"));
});

test("restricted session options reject caller arguments that replace permission boundaries", async () => {
  const codex = await loadOarRuntime("codex");
  for (const launchArgs of [
    ["-c", 'sandbox_mode="danger-full-access"'],
    ["--config=default_permissions=\"unrestricted\""],
    ["-cpermissions.custom={filesystem={\"/\"=\"write\"}}"],
    ["--sandbox", "danger-full-access"], ["-sdanger-full-access"], ["--profile", "unrestricted"],
    ["--dangerously-bypass-approvals-and-sandbox"],
  ]) {
    assert.throws(() => buildLoopxSessionOptions(codex, {
      cwd: "/tmp", permissionMode: "read_only", launchArgs,
    }), /cannot override LoopX/);
  }
  const benign = buildLoopxSessionOptions(codex, {
    cwd: "/tmp", permissionMode: "read_only", launchArgs: ["-c", "check_for_update_on_startup=false"],
  });
  assert.ok(benign.sessionOptions.launchArgs?.includes("check_for_update_on_startup=false"));
  const explicit = buildLoopxSessionOptions(codex, {
    cwd: "/tmp", permissionMode: "unrestricted_explicit", launchArgs: ["--sandbox", "danger-full-access"],
  });
  assert.deepEqual(explicit.sessionOptions.launchArgs, ["--sandbox", "danger-full-access"]);
  const claude = await loadOarRuntime("claude");
  for (const launchArgs of [["--permission-mode=acceptEdits"], ["--tools", "Bash"], ["--dangerously-skip-permissions"]]) {
    assert.throws(() => buildLoopxSessionOptions(claude, {
      cwd: "/tmp", permissionMode: "read_only", toolScope: "disabled", launchArgs,
    }), /cannot override LoopX/);
  }
});

test("Codex native resume must confirm a read-only sandbox before model input", { skip: process.platform === "win32" }, async t => {
  const dir = await tempDir(t, "oar-codex-permissions-");
  for (const sandboxType of ["dangerFullAccess", "readOnly", null]) {
    const executablePath = path.join(dir, `codex-${String(sandboxType)}.mjs`);
    const requestLog = path.join(dir, `requests-${String(sandboxType)}.jsonl`);
    await writeFile(executablePath, `#!${process.execPath}\n` + `
import { createInterface } from "node:readline";
import { appendFileSync } from "node:fs";
if (process.argv.includes("--version")) { console.log("codex-cli 0.169.1"); process.exit(0); }
if (process.argv.includes("--help")) { console.log("Usage: codex app-server [OPTIONS]"); process.exit(0); }
const lines = createInterface({ input: process.stdin });
lines.on("line", (line) => {
  const request = JSON.parse(line);
  appendFileSync(${JSON.stringify(requestLog)}, JSON.stringify(request) + "\\n");
  if (request.id === undefined) return;
  const result = request.method === "initialize" ? { userAgent: "codex-cli/0.169.1" }
    : request.method === "thread/resume" ? {
      thread: { id: request.params.threadId, cwd: ${JSON.stringify(dir)}, turns: [] },
      model: "fixture", approvalPolicy: "never", sandbox: ${JSON.stringify(sandboxType === null ? null : { type: sandboxType })},
    } : {};
  process.stdout.write(JSON.stringify({ id: request.id, result }) + "\\n");
});
`, { mode: 0o700 });
    const hub = new OarSessionHub();
    try {
      const opening = hub.openSession({
        runtimeId: "codex", cwd: dir, executablePath, permissionMode: "read_only",
        resume: "00000000-0000-4000-8000-000000000001", endTurnProcessesOnAbort: false,
      });
      if (sandboxType === "readOnly") {
        const opened = await opening;
        assert.equal(opened.native_session_id, "00000000-0000-4000-8000-000000000001");
      } else {
        await assert.rejects(opening, /resume did not confirm the requested permissions/);
        assert.equal(hub.health().active_sessions, 0);
      }
      const requests = (await readFile(requestLog, "utf8")).trim().split("\n").map(line => JSON.parse(line));
      assert.ok(requests.some(request => request.method === "thread/resume"));
      assert.equal(requests.some(request => request.method === "turn/start"), false);
    } finally {
      await hub.disposeAll();
    }
  }
});

test("error_mapping converts typed OAR errors and FailureClass outcomes into LoopX taxonomy", () => {
  const notFound = Object.assign(new Error("missing"), { name: "SessionNotFoundError" });
  assert.equal(normalizeOarError(notFound).code, "oar_session_not_found");

  const inUse = Object.assign(new Error("busy"), { name: "SessionUnavailableError", reason: "in_use" });
  assert.equal(normalizeOarError(inUse).code, "oar_session_in_use");

  const cwdMismatch = Object.assign(new Error("cwd"), { name: "ResumeCwdError" });
  assert.equal(normalizeOarError(cwdMismatch).code, "oar_resume_cwd_mismatch");

  const unsupported = Object.assign(new Error("nope"), { name: "UnsupportedOptionError", option: "fork" });
  assert.equal(normalizeOarError(unsupported).code, "oar_unsupported_session_option");

  const quota = mapOarTurnOutcomeToLoopxFailure({
    kind: "failed",
    failure: "quota",
    reason: "monthly cap hit",
    resetsAt: "2026-12-03T00:00:00Z" as never,
    status: 429,
  });
  assert.ok(quota);
  assert.equal(quota.failure_kind, "quota_exhausted");
  assert.equal(quota.resets_at, "2026-12-03T00:00:00Z");

  const rateLimited = mapOarTurnOutcomeToLoopxFailure({
    kind: "failed",
    failure: "rate_limited",
    reason: "429",
    status: 429,
  });
  assert.ok(rateLimited);
  assert.equal(rateLimited.failure_kind, "rate_limited");
  assert.equal(rateLimited.retryable, true);
  assert.equal(rateLimited.recovery_kind, "resume_session");

  const schemaFail = mapOarTurnOutcomeToLoopxFailure({
    kind: "failed",
    failure: "output_schema",
    reason: "invalid schema",
  });
  assert.ok(schemaFail);
  assert.equal(schemaFail.failure_kind, "contract_rejected");
  assert.equal(schemaFail.session_invalidated, true);
  assert.equal(schemaFail.recovery_kind, "invalidate_session");
});

test("LoopxControlPlaneMcpBridge serves SQLite authority tools, loopback callbacks, and enforces grant revocation", async () => {
  const dir = await mkdtemp(path.join(tmpdir(), "loopx-oar-mcp-"));
  const store = new SqliteAuthorityStore(dir, "goal-mcp-test");
  const seeded = await store.commitAuthority({
    expected_provider_revision: null,
    operation_id: "seed-1",
    next_projection: {
      goal_id: "goal-mcp-test",
      todos: [{ todo_id: "todo-1", status: "open", text: "verify in-process mcp" }],
    },
    events: [],
    receipts: [],
  });
  assert.equal(seeded.status, "applied");

  const callbackToken = "cb-secret-123";
  const callbackServer = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.on("end", () => {
      if (req.headers["x-loopx-callback-token"] !== callbackToken) {
        res.writeHead(403);
        res.end("forbidden");
        return;
      }
      const parsed = JSON.parse(Buffer.concat(chunks).toString("utf8")) as {
        tool: string;
        arguments: Record<string, unknown>;
      };
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ ok: true, echoed_tool: parsed.tool, action: parsed.arguments.action }));
    });
  });
  await new Promise<void>((resolve) => callbackServer.listen(0, "127.0.0.1", resolve));
  const cbAddr = callbackServer.address();
  assert.ok(cbAddr && typeof cbAddr !== "string");

  const stdioSpec = buildStdioMcpServerSpec({
    name: "loopx_fallback",
    command: "node",
    args: ["proxy.mjs"],
    env: { LOOPX_SCOPE: "turn-1" },
  });
  assert.equal(stdioSpec.name, "loopx_fallback");

  const callbackTool = createLoopbackCallbackTool({
    name: "loopx_operation",
    description: "loopback operation tool",
    inputSchema: { type: "object", properties: { action: { type: "string" } } },
    callbackUrl: `http://127.0.0.1:${cbAddr.port}/op`,
    callbackToken,
  });

  const bridge = new LoopxControlPlaneMcpBridge({
    extraTools: [callbackTool],
    usageProvider: () => ({ usage: { total: null }, context_usage: null }),
  });
  try {
    const served = await bridge.start();
    const headers: Record<string, string> = {
      "content-type": "application/json",
      accept: "application/json, text/event-stream",
      ...(served.server.headers ?? {}),
    };

    const initResp = await fetch(served.server.url, {
      method: "POST",
      headers,
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: { protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "test", version: "1" } },
      }),
    });
    assert.equal(initResp.status, 200);
    const mcpSessionId = initResp.headers.get("mcp-session-id");
    const callHeaders = mcpSessionId ? { ...headers, "mcp-session-id": mcpSessionId } : headers;

    const callTool = async (id: number, name: string, args: Record<string, unknown> = {}) => {
      const resp = await fetch(served.server.url, {
        method: "POST",
        headers: callHeaders,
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

    // Denied before grant.
    const denied = await callTool(2, "loopx_authority_status");
    assert.equal(denied.isError, true);
    assert.equal(denied.payload.error_code, "turn_capability_grant_revoked");

    // Active turn grant authorizes authority status, usage, and loopback callback tool.
    bridge.issueTurnGrant({
      goalId: "goal-mcp-test",
      turnId: "turn-42",
      actorId: "worker-1",
      leaseEpoch: 3,
      allowWrite: true,
      sqliteAuthorityDir: dir,
    });
    const allowed = await callTool(3, "loopx_authority_status");
    assert.equal(allowed.isError, false);
    assert.equal(allowed.payload.ok, true);
    assert.equal(allowed.payload.todo_count, 1);

    const cbResult = await callTool(4, "loopx_operation", { action: "context" });
    assert.equal(cbResult.isError, false);
    assert.equal(cbResult.payload.ok, true);
    assert.equal(cbResult.payload.echoed_tool, "loopx_operation");
    assert.equal(cbResult.payload.action, "context");

    // Revoking immediately blocks late calls.
    assert.equal(bridge.revokeActiveGrant("turn_aborted"), true);
    const revoked = await callTool(5, "loopx_operation", { action: "context" });
    assert.equal(revoked.isError, true);
    assert.equal(revoked.payload.error_code, "turn_capability_grant_revoked");
  } finally {
    await bridge.close();
    await new Promise<void>((resolve) => callbackServer.close(() => resolve()));
    await rm(dir, { recursive: true, force: true });
  }
});

test("Workbench owner loss disposes a pending native open and status reads avoid native discovery", async (t) => {
  let markStarted!: () => void;
  let finishOpen!: () => void;
  const started = new Promise<void>(resolve => { markStarted = resolve; });
  const finish = new Promise<void>(resolve => { finishOpen = resolve; });
  const runtime = scriptedRuntime({ id: "scripted", turn: turn => { turn.say("fixture"); } });
  let disposed = 0;
  let resourceReads = 0;
  const hub = new OarSessionHub({ runtimeResolver: async () => ({
    ...runtime,
    session: async (...args: Parameters<typeof runtime.session>) => {
      markStarted();
      await finish;
      const session = await runtime.session(...args);
      return new Proxy(session, { get(target, key) {
        if (key === "dispose") return async () => { disposed++; await target.dispose(); };
        if (key === "resources" || key === "nativeSessionFile") resourceReads++;
        return Reflect.get(target, key, target);
      } });
    },
  }) });
  t.after(() => hub.disposeAll());
  const options = { runtimeId: "scripted", cwd: "/tmp" };
  const lost = new AbortController();
  const opening = hub.openSession(options, lost.signal);
  await started;
  lost.abort();
  finishOpen();
  await assert.rejects(opening);
  assert.equal(disposed, 1);
  assert.equal(hub.activeSessionCount, 0);

  const owner = new AbortController();
  const opened = await hub.openSession(options, owner.signal);
  const key = String(opened.session_key);
  const status = await hub.sessionTelemetry(key, true);
  assert.deepEqual(Object.keys(status).sort(), ["context_usage", "effort", "model", "session_key", "status"]);
  assert.equal(resourceReads, 0);
  await hub.sessionTelemetry(key);
  assert.ok(resourceReads > 0);
  owner.abort();
  assert.equal(disposed, 2);
  assert.equal(hub.activeSessionCount, 0);
});

test("OarSessionHub runs persistent multi-turn scripted session with live streaming, steering, abort, and telemetry", async () => {
  let turnIndex = 0;
  let releaseSecondTurn!: () => void;
  const secondTurnStarted = new Promise<void>((resolve) => {
    releaseSecondTurn = resolve;
  });

  const fakeRuntime = scriptedRuntime({
    id: "scripted",
    turn: async (turn) => {
      turnIndex += 1;
      if (turnIndex === 1) {
        turn.think("analyzing request");
        turn.say(`echo:${turn.input}`);
        return;
      }
      releaseSecondTurn();
      await new Promise<void>((resolve) => {
        if (turn.signal.aborted) {
          resolve();
          return;
        }
        turn.signal.addEventListener("abort", () => resolve(), { once: true });
      });
    },
  });

  const hub = new OarSessionHub({
    runtimeResolver: async () => fakeRuntime,
  });

  try {
    const opened = await hub.openSession({
      sessionKey: "sess-1",
      runtimeId: "scripted",
      cwd: "/tmp",
      permissionMode: "read_only",
    });
    assert.equal(opened.session_key, "sess-1");
    assert.equal(hub.activeSessionCount, 1);
    assert.equal((hub.listSessions().active_sessions as number), 1);

    const streamed: Record<string, unknown>[] = [];
    const first = await hub.sendPrompt(
      {
        sessionKey: "sess-1",
        input: "hello oar",
        inputId: "client-ingress-001",
      },
      (event) => streamed.push(event),
    );
    assert.equal(first.kind, "ended");
    assert.equal(first.text, "echo:hello oar");
    assert.equal(first.loopx_failure, null);
    assert.ok(streamed.length > 0);

    const telemetry = await hub.sessionTelemetry("sess-1");
    assert.equal(telemetry.session_key, "sess-1");
    assert.equal(telemetry.runtime_id, "scripted");

    const records = hub.readRecords({
      sessionKey: "sess-1",
      afterSeq: -1,
      includeView: true,
      includeTasks: true,
    });
    assert.ok(Array.isArray(records.records));
    assert.ok((records.records as unknown[]).length > 0);
    assert.ok(records.view);
    assert.ok(records.tasks);

    const secondPromise = hub.sendPrompt({
      sessionKey: "sess-1",
      input: "long running turn",
      inputId: "client-ingress-002",
    });
    await secondTurnStarted;

    const steered = await hub.steerOrQueue({
      sessionKey: "sess-1",
      input: "adjust plan",
      inputId: "client-ingress-003",
    });
    assert.equal((steered.result as { landed: string }).landed, "steered");

    const aborted = await hub.abortTurn("sess-1");
    assert.equal((aborted.outcome as { kind: string }).kind, "accepted");

    const second = await secondPromise;
    assert.ok(second.kind === "ended" || second.kind === "interrupted");

    const closed = await hub.closeSession("sess-1");
    assert.equal(closed.closed, true);
    assert.equal(hub.activeSessionCount, 0);
  } finally {
    await hub.disposeAll();
  }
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

  assert.equal(decodeSendPromptParams({session_key: "with-image", input: "", images: [{ path: "/test/image.png" }]}).input, "");
  assert.throws(() => decodeSendPromptParams({session_key: "without-image", input: "", images: []}), /non-empty string/);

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

test("resolveRuntimeInstallation serializes concurrent executable overrides and default probes", async () => {
  const previous = process.env.OAR_CODEX_BIN;
  process.env.OAR_CODEX_BIN = "/orig/codex";
  let activeProbes = 0;
  let maxConcurrent = 0;
  const observedEnv: (string | undefined)[] = [];

  const mockRuntime = {
    id: "codex",
    execution: "process",
    installation: async () => {
      activeProbes += 1;
      maxConcurrent = Math.max(maxConcurrent, activeProbes);
      const beforeSleep = process.env.OAR_CODEX_BIN;
      await sleep(30);
      const afterSleep = process.env.OAR_CODEX_BIN;
      assert.equal(beforeSleep, afterSleep, "env var changed mid-probe");
      observedEnv.push(afterSleep);
      activeProbes -= 1;
      return {
        kind: "available" as const,
        via: "executable" as const,
        command: afterSleep ?? "/default/codex",
        version: "0.120.0",
      };
    },
  } as unknown as Parameters<typeof resolveRuntimeInstallation>[0];

  try {
    const [resA, resDefault, resB] = await Promise.all([
      resolveRuntimeInstallation(mockRuntime, "/override/codex-a"),
      resolveRuntimeInstallation(mockRuntime),
      resolveRuntimeInstallation(mockRuntime, "/override/codex-b"),
    ]);

    assert.equal(maxConcurrent, 1, "probes for the same runtime must be serialized");
    assert.equal(resA.kind === "available" && resA.via === "executable" ? resA.command : null, "/override/codex-a");
    assert.equal(resDefault.kind === "available" && resDefault.via === "executable" ? resDefault.command : null, "/orig/codex");
    assert.equal(resB.kind === "available" && resB.via === "executable" ? resB.command : null, "/override/codex-b");
    assert.deepEqual(observedEnv, ["/override/codex-a", "/orig/codex", "/override/codex-b"]);
    assert.equal(process.env.OAR_CODEX_BIN, "/orig/codex");
  } finally {
    if (previous === undefined) delete process.env.OAR_CODEX_BIN;
    else process.env.OAR_CODEX_BIN = previous;
  }
});

test("OarSessionHub.openSession surfaces real ACP config_options and confirmed model/effort", async () => {
  const fakeConfigOptions = [
    {
      id: "model",
      name: "Model",
      type: "select",
      category: "model",
      currentValue: "kimi-k2.5",
      options: [
        { value: "kimi-k2", name: "Kimi K2" },
        { value: "kimi-k2.5", name: "Kimi K2.5" },
      ],
    },
    {
      id: "thinking",
      name: "Thinking",
      type: "select",
      category: "thought_level",
      currentValue: "high",
      options: [
        { value: "low", name: "Low" },
        { value: "high", name: "High" },
      ],
    },
  ];
  const fakeRecords = [
    {
      seq: 0,
      kind: "frame",
      body: {
        type: "initialize",
        native: { agentCapabilities: { loadSession: true, sessionCapabilities: { resume: {} } } },
      },
    },
    {
      seq: 1,
      kind: "frame",
      body: {
        type: "session/new",
        native: { sessionId: "acp-native-1", configOptions: fakeConfigOptions },
      },
    },
  ];
  const fakeSession = {
    id: "acp-native-1",
    placement: { kind: "isolated" },
    capabilities: { queue: { durable: false }, attribution: "opaque" },
    model: () => ({ seq: 1, value: "kimi-k2.5" }),
    effort: () => ({ seq: 1, value: "high" }),
    serviceTier: () => ({ seq: 1, value: null }),
    status: () => ({ seq: 1, value: { kind: "idle" } }),
    usage: () => ({ seq: 1, value: { total: null } }),
    contextUsage: () => ({ seq: 1, value: null }),
    graph: () => ({ root: "acp-native-1", nodes: [] }),
    records: () => fakeRecords,
    rawEvents: () => () => {},
    dispose: async () => {},
  };
  const fakeRuntime = {
    id: "kimi",
    execution: "process",
    installation: async () => ({
      kind: "available",
      via: "executable",
      command: "/fake/kimi",
      version: "2.6.0",
    }),
    session: async () => fakeSession,
  };
  const hub = new OarSessionHub({
    runtimeResolver: async () => fakeRuntime as never,
  });
  try {
    const opened = await hub.openSession({
      sessionKey: "acp-config-test",
      runtimeId: "kimi",
      cwd: "/tmp",
      permissionMode: "unrestricted_explicit",
      model: "kimi-k2.5",
      effort: "high",
    });
    assert.equal(opened.model, "kimi-k2.5");
    assert.equal(opened.effort, "high");
    assert.deepEqual(opened.config_options, fakeConfigOptions);
    assert.deepEqual(opened.agent_capabilities, { loadSession: true, sessionCapabilities: { resume: {} } });
  } finally {
    await hub.disposeAll();
  }
});

test("OarSessionHub tracks active turnId, forwards images, and enforces expectedTurnId + requireSteer", async t => {
  const dir = await tempDir(t, "oar-steer-images-");
  const imgPath = path.join(dir, "sample.png");
  await writeFile(imgPath, Buffer.from([0x89, 0x50, 0x4e, 0x47]));

  let releaseTurn!: () => void;
  const turnGate = new Promise<void>((resolve) => {
    releaseTurn = resolve;
  });
  let notifyTurnStarted!: () => void;
  const turnStarted = new Promise<void>((resolve) => {
    notifyTurnStarted = resolve;
  });
  let receivedImages: readonly { path: string; mediaType?: string }[] = [];

  const runtime = scriptedRuntime({
    id: "scripted-steer",
    turn: async (turn) => {
      receivedImages = turn.images;
      notifyTurnStarted();
      await turnGate;
      turn.say(`steered:${turn.steered.join(",")}`);
    },
  });

  const hub = new OarSessionHub({
    runtimeResolver: async () => runtime,
  });
  t.after(() => hub.disposeAll());

  await hub.openSession({
    sessionKey: "sess-steer",
    runtimeId: "scripted-steer",
    cwd: dir,
    permissionMode: "unrestricted_explicit",
  });

  const decodedPrompt = decodeSendPromptParams({
    session_key: "sess-steer",
    input: "inspect image",
    turn_id: "turn-alpha",
    images: [{ path: imgPath, media_type: "image/png" }],
  });
  assert.equal(decodedPrompt.turnId, "turn-alpha");
  assert.deepEqual(decodedPrompt.images, [{ path: imgPath, mediaType: "image/png" }]);

  const turnPromise = hub.sendPrompt(decodedPrompt);
  await turnStarted;

  await assert.rejects(
    () =>
      hub.steerOrQueue({
        sessionKey: "sess-steer",
        input: "stale steer",
        expectedTurnId: "turn-wrong",
        requireSteer: true,
      }),
    (err: unknown) => {
      assert.equal((err as { code?: string }).code, "oar_turn_mismatch");
      return true;
    },
  );

  const steered = await hub.steerOrQueue({
    sessionKey: "sess-steer",
    input: "stay focused",
    expectedTurnId: "turn-alpha",
    requireSteer: true,
  });
  assert.equal(steered.turn_id, "turn-alpha");
  assert.equal((steered.result as { landed: string }).landed, "steered");

  releaseTurn();
  const completed = await turnPromise;
  assert.equal(completed.turn_id, "turn-alpha");
  assert.equal(completed.text, "steered:stay focused");
  assert.deepEqual(receivedImages, [{ path: imgPath, mediaType: "image/png" }]);

  // After turn completion, expectedTurnId must reject because no turn is active.
  await assert.rejects(
    () =>
      hub.steerOrQueue({
        sessionKey: "sess-steer",
        input: "late steer",
        expectedTurnId: "turn-alpha",
        requireSteer: true,
      }),
    (err: unknown) => {
      assert.equal((err as { code?: string }).code, "oar_turn_mismatch");
      return true;
    },
  );
});

test("OarSessionHub reserves explicit sessionKey across concurrent opens, releases on failure, and closes to zero live sessions", async t => {
  const dir = await tempDir(t, "oar-concurrent-open-");
  let createdNative = 0;
  let liveNative = 0;
  let failMode: "none" | "unavailable" | "session_throw" = "none";

  const baseRuntime = scriptedRuntime({
    id: "scripted-concurrent-open",
    turn: async (turn) => {
      turn.say(`ok:${turn.input}`);
    },
  });

  const wrappedRuntime = {
    ...baseRuntime,
    installation: async () => {
      await sleep(30);
      if (failMode === "unavailable") {
        return { kind: "missing" as const };
      }
      return baseRuntime.installation!();
    },
    session: async (installation: Parameters<typeof baseRuntime.session>[0], opts: Parameters<typeof baseRuntime.session>[1]) => {
      await sleep(40);
      if (failMode === "session_throw") {
        throw new Error("simulated native session startup failure");
      }
      const realSession = await baseRuntime.session(installation, opts);
      createdNative += 1;
      liveNative += 1;
      const origDispose = realSession.dispose.bind(realSession);
      return {
        ...realSession,
        dispose: async () => {
          liveNative -= 1;
          await origDispose();
        },
      };
    },
  };

  const hub = new OarSessionHub({
    runtimeResolver: async () => wrappedRuntime as never,
  });
  t.after(() => hub.disposeAll());

  // 1) Two concurrent clients opening the exact same explicit sessionKey:
  // exactly one succeeds, one fails with oar_session_exists, and only one native session is created.
  const [r1, r2] = await Promise.allSettled([
    hub.openSession({
      sessionKey: "shared-explicit-key",
      runtimeId: "scripted-concurrent-open",
      cwd: dir,
      permissionMode: "unrestricted_explicit",
    }),
    hub.openSession({
      sessionKey: "shared-explicit-key",
      runtimeId: "scripted-concurrent-open",
      cwd: dir,
      permissionMode: "unrestricted_explicit",
    }),
  ]);
  const fulfilled = [r1, r2].filter((r) => r.status === "fulfilled");
  const rejected = [r1, r2].filter((r) => r.status === "rejected");
  assert.equal(fulfilled.length, 1);
  assert.equal(rejected.length, 1);
  assert.equal(
    ((rejected[0] as PromiseRejectedResult).reason as { code?: string }).code,
    "oar_session_exists",
  );
  assert.equal(createdNative, 1);
  assert.equal(liveNative, 1);
  assert.equal(hub.activeSessionCount, 1);

  // Closing the single registered key returns both hub and native live session counts to zero.
  const closed = await hub.closeSession("shared-explicit-key");
  assert.equal(closed.closed, true);
  assert.equal(hub.activeSessionCount, 0);
  assert.equal(liveNative, 0);

  // 2) Failed open (unavailable installation) releases the reserved key so retry succeeds.
  failMode = "unavailable";
  await assert.rejects(
    () =>
      hub.openSession({
        sessionKey: "retry-after-fail",
        runtimeId: "scripted-concurrent-open",
        cwd: dir,
        permissionMode: "unrestricted_explicit",
      }),
    (err: unknown) => (err as { code?: string }).code === "oar_runtime_unavailable",
  );
  assert.equal(hub.activeSessionCount, 0);
  assert.equal(liveNative, 0);

  // 3) Failed open (runtime.session throws) also releases the reserved key so retry succeeds.
  failMode = "session_throw";
  await assert.rejects(
    () =>
      hub.openSession({
        sessionKey: "retry-after-fail",
        runtimeId: "scripted-concurrent-open",
        cwd: dir,
        permissionMode: "unrestricted_explicit",
      }),
    /simulated native session startup failure/,
  );
  assert.equal(hub.activeSessionCount, 0);
  assert.equal(liveNative, 0);

  failMode = "none";
  const retried = await hub.openSession({
    sessionKey: "retry-after-fail",
    runtimeId: "scripted-concurrent-open",
    cwd: dir,
    permissionMode: "unrestricted_explicit",
  });
  assert.equal(retried.session_key, "retry-after-fail");
  assert.equal(hub.activeSessionCount, 1);
  assert.equal(liveNative, 1);

  await hub.closeSession("retry-after-fail");
  assert.equal(hub.activeSessionCount, 0);
  assert.equal(liveNative, 0);

  // 4) Two concurrent TCP clients sending oar.open_session with the same explicit session_key.
  const server = createNetServer((sock) => {
    let buf = "";
    sock.setEncoding("utf8");
    sock.on("data", (chunk: string) => {
      buf += chunk;
      const idx = buf.indexOf("\n");
      if (idx < 0) return;
      const line = buf.slice(0, idx);
      buf = buf.slice(idx + 1);
      const req = JSON.parse(line) as { method: string; params: Record<string, unknown> };
      void (async () => {
        try {
          const result =
            req.method === "oar.open_session"
              ? await hub.openSession(decodeOpenSessionParams(req.params))
              : await hub.closeSession(String(req.params.session_key));
          sock.end(`${JSON.stringify({ ok: true, result })}\n`);
        } catch (err) {
          sock.end(`${JSON.stringify({ ok: false, code: (err as { code?: string }).code ?? "error" })}\n`);
        }
      })();
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const addr = server.address();
  assert.ok(addr && typeof addr !== "string");
  t.after(() => new Promise<void>((resolve) => server.close(() => resolve())));

  const rpc = (method: string, params: Record<string, unknown>) =>
    new Promise<{ ok: boolean; code?: string; result?: Record<string, unknown> }>((resolve, reject) => {
      const client = createConnection({ host: "127.0.0.1", port: addr.port }, () => {
        client.write(`${JSON.stringify({ method, params })}\n`);
      });
      let out = "";
      client.setEncoding("utf8");
      client.on("data", (c: string) => {
        out += c;
      });
      client.on("end", () => resolve(JSON.parse(out.trim()) as { ok: boolean; code?: string; result?: Record<string, unknown> }));
      client.on("error", reject);
    });

  const beforeTcp = createdNative;
  const [tcp1, tcp2] = await Promise.all([
    rpc("oar.open_session", {
      session_key: "tcp-concurrent-key",
      runtime_id: "scripted-concurrent-open",
      cwd: dir,
      permission_mode: "unrestricted_explicit",
    }),
    rpc("oar.open_session", {
      session_key: "tcp-concurrent-key",
      runtime_id: "scripted-concurrent-open",
      cwd: dir,
      permission_mode: "unrestricted_explicit",
    }),
  ]);
  const tcpOk = [tcp1, tcp2].filter((r) => r.ok);
  const tcpErr = [tcp1, tcp2].filter((r) => !r.ok);
  assert.equal(tcpOk.length, 1);
  assert.equal(tcpErr.length, 1);
  assert.equal(tcpErr[0]?.code, "oar_session_exists");
  assert.equal(createdNative - beforeTcp, 1);
  assert.equal(liveNative, 1);

  const tcpClosed = await rpc("oar.close_session", { session_key: "tcp-concurrent-key" });
  assert.equal(tcpClosed.ok, true);
  assert.equal(hub.activeSessionCount, 0);
  assert.equal(liveNative, 0);
});

test("buildLoopxSessionOptions fails closed on locked Qwen, Grok, and Kimi runtimes when read_only is requested", async () => {
  const { qwenRuntime } = await import("@botiverse/oar/runtimes/qwen");
  const { grokRuntime } = await import("@botiverse/oar/runtimes/grok");
  const { kimiRuntime } = await import("@botiverse/oar/runtimes/kimi");

  for (const rt of [qwenRuntime, grokRuntime, kimiRuntime]) {
    assert.throws(
      () =>
        buildLoopxSessionOptions(rt, {
          cwd: "/tmp",
          permissionMode: "read_only",
        }),
      (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
      `${rt.id} must fail closed for read_only instead of claiming yolo_overridden`,
    );

    const explicit = buildLoopxSessionOptions(rt, {
      cwd: "/tmp",
      permissionMode: "unrestricted_explicit",
    });
    assert.equal(explicit.securityBoundary.permission_enforced, false);
    assert.equal(explicit.securityBoundary.yolo_overridden, false);
    assert.equal(explicit.securityBoundary.enforcement_mechanism, null);
  }
});

test("runtime_loader covers all 16 OAR built-in runtimes including cursor and pi-durable fail-closed probes", async t => {
  t.after(() => clearPiDurableRuntime());

  assert.equal(OAR_BUILTIN_RUNTIME_IDS.length, 16);
  assert.equal(resolveOarRuntimeId("cursor"), "cursor");
  assert.equal(resolveOarRuntimeId("cursor-cli"), "cursor");
  assert.equal(resolveOarRuntimeId("pi-durable"), "pi-durable");
  assert.equal(resolveOarRuntimeId("pi_durable"), "pi-durable");
  assert.equal(resolveOarRuntimeId("qodercli"), "qoder");

  const catalog = listOarRuntimeCatalog();
  assert.equal(catalog.length, 16);
  const cursorEntry = catalog.find((entry) => entry.runtime_id === "cursor");
  const piDurableEntry = catalog.find((entry) => entry.runtime_id === "pi-durable");
  const kimiEntry = catalog.find((entry) => entry.runtime_id === "kimi");
  assert.ok(cursorEntry);
  assert.equal(cursorEntry.default_binary, null);
  assert.ok(piDurableEntry);
  assert.equal(piDurableEntry.default_binary, null);
  assert.equal(kimiEntry?.default_binary, "kimi");

  // Unregistered pi-durable probes cleanly as unavailable without crashing.
  clearPiDurableRuntime();
  const piDurableProbe = await probeOarRuntime("pi-durable");
  assert.equal(piDurableProbe.probe.runtime_id, "pi-durable");
  assert.equal(piDurableProbe.probe.available, false);
  assert.equal(piDurableProbe.probe.installation_kind, "unsupported");
  assert.match(String(piDurableProbe.probe.unavailable_reason ?? ""), /registerPiDurableRuntime/);

  // Cursor without @cursor/sdk in root node_modules probes cleanly as unavailable.
  const cursorProbe = await probeOarRuntime("cursor");
  assert.equal(cursorProbe.probe.runtime_id, "cursor");
  assert.equal(typeof cursorProbe.probe.available, "boolean");

  await assert.rejects(loadWorkbenchCursorRuntime("file:///foreign_node_modules/@cursor/sdk/dist/esm/index.js"), /Invalid Workbench/);
  // Discovery checks the selected module exists, without importing it or starting an SDK session.
  if (["darwin-arm64", "darwin-x64", "linux-arm64", "linux-x64", "win32-x64"].includes(process.platform + "-" + process.arch)) {
    const custom = await probeOarRuntime("cursor", { clientEnvironment: { LOOPX_OAR_CURSOR_SDK_MODULE: import.meta.url } });
    const missing = await probeOarRuntime("cursor", { clientEnvironment: { LOOPX_OAR_CURSOR_SDK_MODULE: "file:///absent-sdk-entry.mjs" } });
    assert.equal(custom.probe.available, true);
    assert.equal(missing.probe.available, false);
  }

  // Registering a host-owned pi-durable Harness binds cleanly (and fails closed if optional peers are absent).
  const fakeHarness = {
    listSessions: async () => [],
  } as never;
  const bound = await registerPiDurableRuntime(
    { harness: fakeHarness, models: [] as never },
    { factory: () => scriptedRuntime({ id: "pi-durable", turn: (turn) => { turn.say(turn.input); } }) },
  );
  assert.equal(bound.id, "pi-durable");
  clearPiDurableRuntime();
  const afterClear = await loadOarRuntime("pi-durable");
  const afterClearInst = await afterClear.installation?.();
  assert.equal(afterClearInst?.kind, "unsupported");

  // Without optional peer packages installed, default pi-durable import also fails closed as unsupported.
  const withoutPeers = await registerPiDurableRuntime({ harness: fakeHarness, models: [] as never });
  assert.equal(withoutPeers.id, "pi-durable");
  const withoutPeersInst = await withoutPeers.installation?.();
  assert.equal(withoutPeersInst?.kind, "unsupported");
  clearPiDurableRuntime();

  // Hub health reports cross-platform process containment posture.
  const hub = new OarSessionHub();
  const health = hub.health();
  const containment = health.process_containment as Record<string, unknown>;
  assert.equal(containment.platform, process.platform);
  assert.equal(containment.windows_job_object_supported, process.platform === "win32");
  assert.equal(containment.posix_process_group, process.platform !== "win32");
});

test("loopback callbacks never forward their payload or authentication through redirects", async (t) => {
  let redirectedCalls = 0;
  const destination = createServer((_request, response) => {
    redirectedCalls += 1;
    response.end("unexpected");
  });
  await new Promise<void>((resolve) => destination.listen(0, "127.0.0.1", resolve));
  const target = destination.address();
  assert.ok(target && typeof target !== "string");
  const redirector = createServer((_request, response) => {
    response.writeHead(307, { location: `http://127.0.0.1:${target.port}/untrusted` });
    response.end();
  });
  await new Promise<void>((resolve) => redirector.listen(0, "127.0.0.1", resolve));
  t.after(async () => {
    redirector.closeAllConnections();
    destination.closeAllConnections();
    await Promise.all([redirector, destination].map((server) => new Promise<void>((resolve) => server.close(() => resolve()))));
  });
  const source = redirector.address();
  assert.ok(source && typeof source !== "string");
  await assert.rejects(postLoopbackJson(`http://127.0.0.1:${source.port}/callback`, {
    headers: { "x-loopx-callback-token": "fixture-auth" },
    body: { tool: "fixture", arguments: { task: "local-only" } },
  }));
  assert.equal(redirectedCalls, 0);
});
