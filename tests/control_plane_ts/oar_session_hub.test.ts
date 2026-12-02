import assert from "node:assert/strict";
import { createServer } from "node:http";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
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
  listOarRuntimeCatalog,
  loadOarRuntime,
  resolveOarRuntimeFromCommand,
  resolveOarRuntimeId,
} from "../../loopx/control_plane/oar/runtime_loader.ts";
import { OarSessionHub } from "../../loopx/control_plane/oar/session_hub.ts";
import { buildLoopxSessionOptions } from "../../loopx/control_plane/oar/session_policy.ts";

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
