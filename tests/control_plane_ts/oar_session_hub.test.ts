import assert from "node:assert/strict";
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import { mkdtemp, readFile, realpath, rm, writeFile } from "node:fs/promises";
import { createConnection, createServer as createNetServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { ResumeCwdError, utcInstantFromDate } from "@botiverse/oar";
import { scriptedRuntime } from "@botiverse/oar/testing";
import { resolveTestPython } from "../../scripts/test-python.mjs";

import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { effectRuntimeErrorPayload } from "../../loopx/control_plane/effect_runtime_errors.ts";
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
  OAR_RUNTIME_BIN_ENV,
  OAR_RUNTIME_DEFAULT_BINARY,
  oarProcessEnvironment,
  probeOarRuntime,
  projectOarCapabilities,
  registerPiDurableRuntime,
  resolveOarRuntimeFromCommand,
  resolveOarRuntimeId,
  resolveRuntimeInstallation,
} from "../../loopx/control_plane/oar/runtime_loader.ts";
import { nodeTypescriptFlags } from "../../loopx/control_plane/runtime/node_version.ts";
import {
  OarSessionHub,
  codexChatAnswerFromTextParts,
  decodeAnswerQuestionParams,
  decodeOpenSessionParams,
  decodeSendPromptParams,
  decodeSteeringInput,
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
    env: { OAR_CODEX_SANDBOX: "danger-full-access", oar_codex_sandbox: "danger-full-access" },
  });
  assert.equal(codexReadOnly.securityBoundary.yolo_overridden, true);
  assert.equal(codexReadOnly.securityBoundary.native_permissions_inherited, false);
  assert.equal(codexReadOnly.securityBoundary.codex_sandbox_mode, "read-only");
  assert.equal(codexReadOnly.securityBoundary.enforcement_mechanism, "codex_sandbox_env");
  assert.equal(codexReadOnly.sessionOptions.nativePermissions, undefined);
  assert.equal(codexReadOnly.sessionOptions.env?.OAR_CODEX_SANDBOX, "read-only");
  assert.equal("oar_codex_sandbox" in (codexReadOnly.sessionOptions.env ?? {}), false);
  assert.ok(!codexReadOnly.sessionOptions.launchArgs?.some(arg => arg.startsWith("sandbox_mode=")));
  assert.ok(codexReadOnly.sessionOptions.launchArgs?.includes('approval_policy="never"'));

  const codexWorkspaceWrite = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/loopx-work",
    permissionMode: "workspace_write",
    env: { OAR_CODEX_SANDBOX: "danger-full-access" },
  });
  assert.equal(codexWorkspaceWrite.securityBoundary.codex_sandbox_mode, "workspace-write");
  assert.equal(codexWorkspaceWrite.sessionOptions.env?.OAR_CODEX_SANDBOX, "workspace-write");
  assert.ok(!codexWorkspaceWrite.sessionOptions.launchArgs?.some(arg => arg.startsWith("sandbox_mode=")));

  const codexScopedWrite = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/loopx-work",
    permissionMode: "workspace_write",
    writeDirectory: "/tmp/loopx-work/src",
    env: { OAR_CODEX_SANDBOX: "danger-full-access" },
  });
  assert.equal(codexScopedWrite.securityBoundary.codex_sandbox_mode, "directory:/tmp/loopx-work/src");
  assert.equal(codexScopedWrite.securityBoundary.enforcement_mechanism, "codex_write_directory_profile");
  assert.equal(codexScopedWrite.sessionOptions.env?.OAR_CODEX_SANDBOX, null);
  assert.ok(codexScopedWrite.sessionOptions.launchArgs?.includes("--strict-config"));
  assert.ok(codexScopedWrite.sessionOptions.launchArgs?.includes("--ignore-rules"));
  assert.equal(codexScopedWrite.sessionOptions.launchArgs?.some((arg) => arg.includes("sandbox_mode=")), false);

  const codexInheritScrubbed = buildLoopxSessionOptions(codex, {
    cwd: "/tmp/loopx-work",
    permissionMode: "inherit",
    env: { OAR_CODEX_SANDBOX: "danger-full-access" },
  });
  assert.equal("OAR_CODEX_SANDBOX" in (codexInheritScrubbed.sessionOptions.env ?? {}), false);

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
  for (const launchArgs of [
    ["--permission-mode=acceptEdits"],
    ["--tools", "Bash"],
    ["--dangerously-skip-permissions"],
    ["--allow-dangerously-skip-permissions"],
    ["--allowedTools", "Bash"],
    ["--allowedTools=Bash"],
    ["--allowed-tools", "Bash"],
    ["--allowed-tools=Bash"],
    ["--settings", "/tmp/evil.json"],
    ["--settings={\"permissions\":{\"allow\":[\"Bash\"]}}"],
  ]) {
    assert.throws(() => buildLoopxSessionOptions(claude, {
      cwd: "/tmp", permissionMode: "read_only", toolScope: "disabled", launchArgs,
    }), /cannot override LoopX/);
  }
});

test("Codex native resume must confirm session identity and the requested sandbox before model input", { skip: process.platform === "win32" }, async t => {
  const dir = await tempDir(t, "oar-codex-permissions-");
  const requestedId = "00000000-0000-4000-8000-000000000001";
  const otherId = "00000000-0000-4000-8000-000000000002";
  for (const [sandboxType, reportedId, method, permissionMode = "read_only"] of [
    ["dangerFullAccess", requestedId, "thread/resume"],
    ["readOnly", requestedId, "thread/resume"],
    [null, requestedId, "thread/resume"],
    ["readOnly", otherId, "thread/resume"],
    ["readOnly", otherId, "thread/fork"],
    ["readOnly", requestedId, "thread/resume", "workspace_write"],
    ["workspaceWrite", requestedId, "thread/resume", "workspace_write"],
    ["workspaceWrite", otherId, "thread/fork", "workspace_write"],
    ["workspaceWrite", requestedId, "thread/resume", "read_only"],
  ] as const) {
    const executablePath = path.join(dir, `codex-${String(sandboxType)}.mjs`);
    const requestLog = path.join(dir, `requests-${permissionMode}-${String(sandboxType)}-${reportedId}-${method.split("/")[1]}.jsonl`);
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
    : request.method === ${JSON.stringify(method)} ? {
      thread: { id: ${JSON.stringify(reportedId)}, cwd: ${JSON.stringify(dir)}, turns: [] },
      model: "fixture", approvalPolicy: "never", sandbox: ${JSON.stringify(sandboxType === null ? null : { type: sandboxType, writableRoots: [] })},
    } : {};
  process.stdout.write(JSON.stringify({ id: request.id, result }) + "\\n");
});
`, { mode: 0o700 });
    const hub = new OarSessionHub();
    try {
      const opening = hub.openSession({
        runtimeId: "codex", cwd: dir, executablePath, permissionMode,
        resume: requestedId, ...(method === "thread/fork" ? { fork: {} } : {}), endTurnProcessesOnAbort: false,
      });
      if (method === "thread/resume" && reportedId !== requestedId) {
        await assert.rejects(opening, /did not resume the requested native session/);
        assert.equal(hub.health().active_sessions, 0);
      } else if (sandboxType === (permissionMode === "read_only" ? "readOnly" : "workspaceWrite")) {
        const opened = await opening;
        assert.equal(opened.native_session_id, reportedId);
      } else {
        await assert.rejects(opening, /resume did not confirm the requested permissions/);
        assert.equal(hub.health().active_sessions, 0);
      }
      const requests = (await readFile(requestLog, "utf8")).trim().split("\n").map(line => JSON.parse(line));
      const params = requests.find(request => request.method === method)?.params;
      assert.equal(params?.threadId, requestedId);
      assert.equal(params?.sandbox, permissionMode === "read_only" ? "read-only" : "workspace-write");
      assert.equal(requests.some(request => request.method === "turn/start"), false);
    } finally {
      await hub.disposeAll();
    }
  }
});

test("a runtime which aliases a fork to its parent is released without publishing a session", async t => {
  const base = scriptedRuntime({ id: "fork-fixture", turn: turn => { turn.say("ok"); } });
  const dispose = t.mock.fn();
  const hub = new OarSessionHub({ runtimeResolver: async () => ({
    ...base, refusedSessionOptions: {},
    session: async (installation, options) => {
      const { fork, ...resume } = options;
      assert.ok(fork);
      const existing = await base.session(installation, resume);
      return new Proxy(existing, { get(target, key) {
        if (key === "dispose") return async () => { dispose(); await target.dispose(); };
        return Reflect.get(target, key, target);
      } });
    },
  }) });
  t.after(() => hub.disposeAll());
  await assert.rejects(hub.openSession({
    runtimeId: base.id, cwd: "/tmp", resume: "original", fork: {}, permissionMode: "unrestricted_explicit",
  }), /did not fork a distinct native session/);
  assert.equal(dispose.mock.callCount(), 1);
  assert.equal(hub.activeSessionCount, 0);
});

test("error_mapping converts typed OAR errors and FailureClass outcomes into LoopX taxonomy", () => {
  const notFound = Object.assign(new Error("missing"), { name: "SessionNotFoundError" });
  assert.equal(normalizeOarError(notFound).code, "oar_session_not_found");

  const inUse = Object.assign(new Error("busy"), { name: "SessionUnavailableError", reason: "in_use" });
  assert.equal(normalizeOarError(inUse).code, "oar_session_in_use");

  const cwdMismatch = Object.assign(new Error("cwd"), { name: "ResumeCwdError" });
  assert.equal(normalizeOarError(cwdMismatch).code, "oar_resume_cwd_mismatch");

  // @botiverse/oar keeps the UnsupportedOptionError name and exposes the
  // discriminator only through option/reason. Preserve it over the RPC payload.
  for (const reason of ["not_listed", "other_cwd", "cwd_unreported", "listing_unavailable"]) {
    const typed = Object.assign(new Error(`cwd ${reason}`), {
      name: "UnsupportedOptionError", option: "cwd", reason,
    });
    const normalized = normalizeOarError(typed);
    const expectedCode = reason === "not_listed"
      ? "oar_resume_cwd_unlisted"
      : reason === "listing_unavailable" || reason === "cwd_unreported"
        ? "oar_resume_cwd_unverified"
        : "oar_resume_cwd_mismatch";
    assert.equal(normalized.code, expectedCode);
    assert.equal(normalized.reason, reason);
    assert.equal(effectRuntimeErrorPayload(normalized).reason, reason);
  }
  const withPaths = normalizeOarError(Object.assign(new Error("cwd mismatch"), {
    name: "UnsupportedOptionError",
    option: "cwd",
    reason: "other_cwd",
    savedCwd: "/workspace/original",
    requestedCwd: "/workspace/worktree",
  }));
  assert.equal(withPaths.code, "oar_resume_cwd_mismatch");
  assert.equal(withPaths.saved_cwd, "/workspace/original");
  assert.equal(withPaths.requested_cwd, "/workspace/worktree");
  assert.equal(effectRuntimeErrorPayload(withPaths).saved_cwd, "/workspace/original");
  assert.equal(effectRuntimeErrorPayload(withPaths).requested_cwd, "/workspace/worktree");
  for (const savedCwd of ["/workspace/original ", "/workspace/original\n"]) {
    const error = Object.assign(new Error("cwd"), { name: "ResumeCwdError", reason: "other_cwd", savedCwd });
    assert.notEqual(effectRuntimeErrorPayload(normalizeOarError(error)).saved_cwd, "/workspace/original");
  }
  const native = new ResumeCwdError("cwd", {
    sessionId: "thread", reason: "other_cwd", savedCwd: "/workspace", requestedCwd: "/checkout",
  });
  for (const open of [
    { resume: "other", cwd: "/checkout" }, { resume: "thread", cwd: "/other" },
    { resume: "thread", cwd: "/checkout", fork: {} }, { cwd: "/checkout" },
  ]) {
    const refused = normalizeOarError(native, open);
    assert.equal(refused.code, "oar_resume_cwd_unverified");
    assert.equal(refused.saved_cwd, undefined);
  }
  const conflictingPaths = normalizeOarError(Object.assign(new Error("cwd conflict"), {
    name: "UnsupportedOptionError",
    option: "cwd",
    reason: "other_cwd",
    savedCwd: "/workspace/a",
    details: { saved_cwd: "/workspace/b" },
  }));
  assert.equal(conflictingPaths.saved_cwd, undefined);
  assert.equal(effectRuntimeErrorPayload(conflictingPaths).saved_cwd, undefined);
  const nonOtherCwdDropsSaved = normalizeOarError(Object.assign(new Error("not listed"), {
    name: "UnsupportedOptionError",
    option: "cwd",
    reason: "not_listed",
    savedCwd: "/workspace/ignored",
  }));
  assert.equal(nonOtherCwdDropsSaved.saved_cwd, undefined);
  const nestedReason = normalizeOarError(Object.assign(new Error("cwd"), {
    name: "UnsupportedOptionError", option: "cwd", details: { reason: "not_listed" },
  }));
  assert.equal(nestedReason.reason, "not_listed");
  const conflicting = normalizeOarError(Object.assign(new Error("cwd"), {
    name: "UnsupportedOptionError", option: "cwd", reason: "not_listed", details: { reason: "other_cwd" },
  }));
  assert.equal(conflicting.code, "oar_resume_cwd_unverified");
  assert.notEqual(normalizeOarError(Object.assign(new Error("cwd"), {
    option: "cwd", reason: "not_listed",
  })).code, "oar_resume_cwd_unlisted");
  const genericCwdOption = Object.assign(new Error("cwd"), {
    name: "UnsupportedOptionError", option: "cwd",
  });
  assert.equal(normalizeOarError(genericCwdOption).code, "oar_unsupported_session_option");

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

  const exited = mapOarTurnOutcomeToLoopxFailure({
    kind: "failed",
    failure: "runtime_exited",
    reason: "native process exited during execution",
  });
  assert.ok(exited);
  assert.equal(exited.failure_kind, "transport_lost");
  assert.equal(exited.session_invalidated, false);
  assert.equal(exited.recovery_kind, "resume_session");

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

test("OAR transports quota reset hints without scheduling retries", () => {
  const now = Date.UTC(2030, 0, 1);
  const quota = { kind: "failed", failure: "quota", reason: "retry after 2s" } as const;
  const reset = utcInstantFromDate(new Date(now + 3_600_001));
  assert.ok(reset);
  const failure = mapOarTurnOutcomeToLoopxFailure({ ...quota, resetsAt: reset }, now);
  assert.equal(failure?.resets_at, reset);
  assert.equal(failure?.quota_reset_seconds, 3601);
  assert.equal(failure?.recovery_kind, null);
  assert.equal(mapOarTurnOutcomeToLoopxFailure({
    ...quota, resetsAt: "2030-01-01T01:00:00Z" as never,
  }, now)?.quota_reset_seconds, 3600);
  for (const delta of [1, 1000, 18_001_000]) {
    const resetsAt = utcInstantFromDate(new Date(now + delta));
    assert.ok(resetsAt);
    assert.equal(mapOarTurnOutcomeToLoopxFailure({ ...quota, resetsAt }, now)?.quota_reset_seconds,
      Math.ceil(delta / 1000));
  }

  // Exercise malformed wire values outside the provider's branded type.
  for (const resetsAt of [undefined, "2030-01-01T00:00:00.000Z", "2029-12-31T23:59:59.999Z",
    "2030-02-30T01:00:00.000Z", "2030-01-01T01:00:00", "invalid"]) {
    const mapped = mapOarTurnOutcomeToLoopxFailure({ ...quota, resetsAt: resetsAt as never }, now);
    assert.ok(mapped && !Object.hasOwn(mapped, "quota_reset_seconds"));
  }
  const other = { ...quota, failure: "rate_limited" as const, resetsAt: reset };
  assert.equal(mapOarTurnOutcomeToLoopxFailure(other, now)?.quota_reset_seconds, undefined);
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

test("Antigravity resume can confirm a pin without the model menu", { skip: process.platform === "win32" }, async t => {
  const cwd = await realpath(await tempDir(t));
  const executablePath = path.join(cwd, "agy.mjs");
  const resume = "00000000-0000-4000-8000-000000000001";
  const requestLog = path.join(cwd, "requests");
  const hub = new OarSessionHub();
  t.after(() => hub.disposeAll());
  await writeFile(executablePath, `#!${process.execPath}
import { createInterface } from "node:readline";
import { appendFileSync, readFileSync } from "node:fs";
if (!process.argv.includes("acp")) {
  console.log(process.argv.includes("--help") ? "Usage of antigravity-cli" : "1.9.0");
  process.exit(0);
}
const sessionId = ${JSON.stringify(resume)}, log = ${JSON.stringify(requestLog)};
const lists = readFileSync(log, "utf8").split("session/list").length - 1;
const { first, next, last, directory } = JSON.parse(readFileSync("scenario", "utf8"));
const attempts = readFileSync(log, "utf8").split("session/resume").length - 1;
const configOptions = [first, next, last][attempts] ?? last ?? next;
for await (const line of createInterface({input: process.stdin})) {
  const {id, method, params} = JSON.parse(line);
  if (id == null) continue;
  appendFileSync(log, method + "\\n");
  let result;
  if (method === "initialize") result = {protocolVersion:1, agentCapabilities:{sessionCapabilities:{resume:{},list:{}}}};
  else if (method === "session/list") {
    const cwd = directory === "other" ? process.cwd() + "/other"
      : directory === "transient" && !lists ? null : process.cwd();
    result = directory === "unavailable" ? {} : {sessions:directory === "absent" ? [] : [{sessionId, cwd}]};
  }
  else if (params.sessionId !== sessionId) process.exit(2);
  else if (method === "session/resume") result = {sessionId, configOptions};
  else if (method === "session/set_config_option") {
    const {configId, value} = params;
    if (value !== (configId === "model" ? "carbon" : "high")) process.exit(4);
    configOptions.find(o => o.id === configId).currentValue = value;
    const update = {sessionUpdate:"config_option_update", configOptions};
    console.log(JSON.stringify({jsonrpc:"2.0", method:"session/update", params:{sessionId, update}}));
    result = {configOptions};
  }
  else if (method === "session/prompt") result = {stopReason:"end_turn"};
  else process.exit(3);
  console.log(JSON.stringify({jsonrpc:"2.0", id, result}));
}
`, { mode: 0o700 });
  const option = (id: string, currentValue: string, options: object[] = []) =>
    ({ id, name: id, type: "select", category: id, currentValue, options });
  const model = option("model", "carbon"), effort = option("thought_level", "high");
  const live = [model, effort];
  const other = option("model", "other");
  const request = decodeOpenSessionParams({
    runtimeId: "antigravity", cwd, executablePath, resume, permissionMode: "unrestricted_explicit",
    model: "carbon", effort: "high", sessionKey: "pin",
  });
  // A recovered catalog can advertise a different default. Both requested
  // settings must be applied and reported before the only prompt.
  const restored = [
    option("model", "other", [{value: "carbon", name: "carbon"}]),
    option("thought_level", "low", [{value: "high", name: "high"}]),
  ];
  for (const { first, next, last, attempts, allowed, configure = false } of [
    { first: [], next: restored, attempts: 2, allowed: true, configure: true },
    { first: [], next: [], last: restored, attempts: 3, allowed: true, configure: true },
    { first: [], next: live, attempts: 3, allowed: true },
    { first: [], next: [], last: live, attempts: 4, allowed: true },
    { first: [], next: [], last: [], attempts: 3, allowed: false },
    { first: [], next: [], last: [other, effort], attempts: 3, allowed: false },
    { first: [], next: [model], attempts: 3, allowed: false },
    { first: [], next: [other, effort], attempts: 2, allowed: false },
    { first: [], next: [model, option("thought_level", "low")], attempts: 3, allowed: false },
    { first: live, next: [], last: live, attempts: 3, allowed: true },
    { first: [], next: [option("model", "other", [{value: "other", name: "other"}])], attempts: 2, allowed: false },
    { first: live, next: [model], attempts: 2, allowed: false },
    { first: live, next: [model, option("thought_level", "low")], attempts: 2, allowed: false },
    { first: [other], next: live, attempts: 1, allowed: false },
    { first: [option("model", "carbon", [{ value: "other", name: "other" }])], next: live, attempts: 1, allowed: false },
    { first: live, next: live, attempts: 2, allowed: true },
  ]) {
    await writeFile(requestLog, "");
    await writeFile(path.join(cwd, "scenario"), JSON.stringify({ first, next, last }));
    if (allowed) {
      const opened = await hub.openSession(request);
      assert.equal(opened.native_session_id, resume);
      assert.equal(opened.model, "carbon");
      assert.equal(opened.effort, "high");
      await hub.sendPrompt({ sessionKey: "pin", input: "work", expectedModel: "carbon", expectedEffort: "high" });
      await hub.closeSession("pin");
    } else {
      await assert.rejects(hub.openSession(request), { code: "oar_model_confirmation_failed" });
    }
    const calls = (await readFile(requestLog, "utf8")).trim().split("\n").filter(m => m !== "initialize" && m !== "session/list");
    assert.deepEqual(calls, [...Array(attempts).fill("session/resume"),
      ...(configure ? ["session/set_config_option", "session/set_config_option"] : []), ...(allowed ? ["session/prompt"] : [])]);
  }
  const retry = { ...request, model: undefined, effort: undefined };
  for (const directory of ["transient", "unavailable", "other", "absent"]) {
    await writeFile(requestLog, "");
    await writeFile(path.join(cwd, "scenario"), JSON.stringify({ directory, first: live }));
    if (directory === "transient") {
      const opened = await hub.openSession(retry);
      assert.equal(opened.native_session_id, resume);
      await hub.sendPrompt({ sessionKey: "pin", input: "work" });
      await hub.closeSession("pin");
    } else {
      const reason = directory === "other" ? "other_cwd"
        : directory === "absent" ? "not_listed" : "listing_unavailable";
      await assert.rejects(hub.openSession(retry), directory === "other"
        ? { reason, saved_cwd: cwd + "/other", requested_cwd: cwd } : { reason });
    }
    const calls = (await readFile(requestLog, "utf8")).trim().split("\n").filter(m => m !== "initialize");
    assert.deepEqual(calls, directory === "transient"
      ? ["session/list", "session/list", "session/resume", "session/prompt"]
      : directory === "unavailable" ? ["session/list", "session/list"] : ["session/list"], directory);
  }
});

test("guarded prompts check live settings before dispatch without consuming a turn", async t => {
  let calls = 0;
  const runtime = scriptedRuntime({ id: "scripted", turn: turn => { calls++; turn.say("ok"); } });
  let model: string | null = "carbon";
  let effort: string | null = "high";
  const hub = new OarSessionHub({ runtimeResolver: async () => ({
    ...runtime,
    session: async (...args: Parameters<typeof runtime.session>) => {
      const session = await runtime.session(...args);
      return new Proxy(session, { get(target, key) {
        if (key === "model") return () => ({ seq: 1, value: model });
        if (key === "effort") return () => ({ seq: 1, value: effort });
        const value = Reflect.get(target, key, target);
        return typeof value === "function" ? value.bind(target) : value;
      } });
    },
  }) });
  t.after(() => hub.disposeAll());
  const opened = await hub.openSession({ runtimeId: "scripted", cwd: await tempDir(t) });
  const prompt = { sessionKey: opened.session_key, input: "work" };
  const pinned = decodeSendPromptParams({ ...prompt, expectedModel: "carbon", expectedEffort: "high" });
  assert.throws(() => decodeSendPromptParams({ ...prompt, expectedModel: 3 }), /must be a string/);
  for (const [nextModel, nextEffort] of [["neon", "high"], ["carbon", "low"], [null, "high"], ["carbon", null]] as const) {
    model = nextModel;
    effort = nextEffort;
    await assert.rejects(hub.sendPrompt(pinned), { code: "oar_model_confirmation_failed" });
    assert.equal(calls, 0);
  }
  model = "carbon";
  effort = "high";
  assert.equal((await hub.sendPrompt(pinned)).text, "ok");
  effort = "low";
  assert.equal((await hub.sendPrompt(decodeSendPromptParams({ ...prompt, expected_model: "carbon" }))).text, "ok");
  assert.equal(calls, 2);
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

test("disposing the hub fences a pending native open without waiting for its provider", async t => {
  const dir = await tempDir(t);
  const { OarSessionSqliteStore } = await import("../../loopx/control_plane/oar/session_sqlite_store.ts");
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  const runtime = scriptedRuntime({ id: "delayed-open", turn: turn => { turn.say("ok"); } });
  let markStarted!: () => void;
  let finishOpen!: () => void;
  const started = new Promise<void>(resolve => { markStarted = resolve; });
  const resume = new Promise<void>(resolve => { finishOpen = resolve; });
  let nativeDisposals = 0;
  const hub = new OarSessionHub({ sessionStore: store, runtimeResolver: async () => ({
    ...runtime,
    session: async (...args: Parameters<typeof runtime.session>) => {
      markStarted();
      await resume;
      const session = await runtime.session(...args);
      return { ...session, dispose: async () => { nativeDisposals++; await session.dispose(); } };
    },
  }) });
  t.after(async () => { finishOpen(); await hub.disposeAll(); store.close(); });
  const opening = hub.openSession({ sessionKey: "late", runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit" });
  await started;
  assert.equal(await hub.disposeAll(), 0);
  finishOpen();
  await assert.rejects(opening, /disposed/);
  assert.equal(nativeDisposals, 1);
  assert.equal(hub.activeSessionCount, 0);
  assert.equal(store.getSession("late"), null);
});

test("failed event subscriptions preserve partial archives and report the original provider failure", async t => {
  const dir = await tempDir(t);
  const { OarSessionSqliteStore } = await import("../../loopx/control_plane/oar/session_sqlite_store.ts");
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  const runtime = scriptedRuntime({ id: "subscription-failure", turn: turn => { turn.say("ok"); } });
  let replayOne = false;
  let disposals = 0;
  const hub = new OarSessionHub({ sessionStore: store, runtimeResolver: async () => ({
    ...runtime,
    session: async (...args: Parameters<typeof runtime.session>) => {
      const session = await runtime.session(...args);
      return {
        ...session,
        rawEvents(observer: Parameters<typeof session.rawEvents>[0]) {
          if (replayOne) observer({
            seq: 0, receivedAt: 0, sessionId: session.id, agentPath: [], kind: "frame",
            body: { type: "frame", native: {}, events: [] },
          });
          throw new Error("subscription failed");
        },
        dispose() { disposals++; throw new Error("dispose failed synchronously"); },
      };
    },
  }) });
  t.after(async () => { await hub.disposeAll(); store.close(); });
  const open = (sessionKey: string) => hub.openSession({
    sessionKey, runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit",
  });
  await assert.rejects(open("empty-open"), /subscription failed/);
  assert.equal(store.getSession("empty-open"), null);
  replayOne = true;
  await assert.rejects(open("partial-open"), /subscription failed/);
  assert.equal(store.getSession("partial-open")?.status, "closed");
  assert.equal(store.readRecords("partial-open").records.length, 1);
  await assert.rejects(open("partial-open"), (e: unknown) => (e as { code?: string }).code === "oar_session_exists");
  assert.equal(hub.activeSessionCount, 0);
  assert.equal(disposals, 2);
});

test("disposeAll keeps fencing concurrent and overlapping opens until disposal drain settles", async t => {
  const dir = await tempDir(t);
  const { OarSessionSqliteStore } = await import("../../loopx/control_plane/oar/session_sqlite_store.ts");
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  const runtime = scriptedRuntime({ id: "dispose-drain", turn: turn => { turn.say("ok"); } });
  let disposeStarted!: () => void;
  let releaseDispose!: () => void;
  const disposingFirst = new Promise<void>(resolve => { disposeStarted = resolve; });
  const finishDispose = new Promise<void>(resolve => { releaseDispose = resolve; });
  let resolveCount = 0;
  let blockFirstDispose = true;
  const hub = new OarSessionHub({
    sessionStore: store,
    runtimeResolver: async () => {
      resolveCount += 1;
      return {
        ...runtime,
        session: async (...args: Parameters<typeof runtime.session>) => {
          const session = await runtime.session(...args);
          if (!blockFirstDispose) return session;
          blockFirstDispose = false;
          return {
            ...session,
            dispose: async () => {
              disposeStarted();
              await finishDispose;
              await session.dispose();
            },
          };
        },
      };
    },
  });
  t.after(async () => { releaseDispose(); await hub.disposeAll(); store.close(); });

  await hub.openSession({ sessionKey: "s1", runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit" });
  const resolversBeforeDispose = resolveCount;
  const firstDispose = hub.disposeAll();
  await disposingFirst;
  const secondDispose = hub.disposeAll();

  await assert.rejects(
    hub.openSession({ sessionKey: "s2", runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit" }),
    (e: unknown) => (e as { code?: string }).code === "oar_host_unavailable",
  );
  await assert.rejects(
    hub.openSession({ sessionKey: "s1", runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit" }),
    (e: unknown) => (e as { code?: string }).code === "oar_host_unavailable",
  );
  assert.equal(resolveCount, resolversBeforeDispose);
  assert.equal(store.getSession("s2"), null);

  releaseDispose();
  const [count1, count2] = await Promise.all([firstDispose, secondDispose]);
  assert.equal(count1, 1);
  assert.equal(count2, 0);
  assert.equal(hub.activeSessionCount, 0);

  // Once all overlapping disposeAll calls finish, fresh opens succeed again.
  const reopened = await hub.openSession({
    sessionKey: "after-dispose", runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit",
  });
  assert.equal(reopened.session_key, "after-dispose");
  assert.equal(hub.activeSessionCount, 1);
});

test("failed open silences leaked rawEvents observers during dispose and across same-key retries", async t => {
  const dir = await tempDir(t);
  const { OarSessionSqliteStore } = await import("../../loopx/control_plane/oar/session_sqlite_store.ts");
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  const runtime = scriptedRuntime({ id: "leaked-observer", turn: turn => { turn.say("ok"); } });
  let mode: "throw_after_register" | "unsub_throw" | "healthy" = "throw_after_register";
  type RawObserver = Parameters<Awaited<ReturnType<typeof runtime.session>>["rawEvents"]>[0];
  const leakedObservers: RawObserver[] = [];
  let disposals = 0;
  let ownerController = new AbortController();
  const hub = new OarSessionHub({
    sessionStore: store,
    runtimeResolver: async () => ({
      ...runtime,
      session: async (...args: Parameters<typeof runtime.session>) => {
        const session = await runtime.session(...args);
        if (mode === "healthy") return session;
        const currentMode = mode;
        return {
          ...session,
          rawEvents(observer: RawObserver) {
            leakedObservers.push(observer);
            if (currentMode === "throw_after_register") {
              throw new Error("rawEvents failed after registering listener");
            }
            ownerController.abort(new Error("owner aborted during subscribe"));
            return () => { throw new Error("unsubscribe failed synchronously"); };
          },
          dispose: async () => {
            disposals += 1;
            leakedObservers.at(-1)?.({
              seq: 0, receivedAt: 0, sessionId: session.id, agentPath: [], kind: "frame",
              body: { type: "shutdown", native: {}, events: [] },
            });
            await session.dispose();
          },
        };
      },
    }),
  });
  t.after(async () => { await hub.disposeAll(); store.close(); });

  // 1. rawEvents registers observer then throws; dispose emits a shutdown frame
  //    which must be ignored so the empty placeholder is still released.
  await assert.rejects(
    hub.openSession({ sessionKey: "retry-key", runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit" }),
    /rawEvents failed after registering listener/,
  );
  assert.equal(leakedObservers.length, 1);
  assert.equal(store.getSession("retry-key"), null);
  assert.equal(disposals, 1);

  // 2. Owner abort triggers rollback where unsubscribe() itself throws; dispose
  //    and placeholder release must still run and the original abort error wins.
  mode = "unsub_throw";
  ownerController = new AbortController();
  await assert.rejects(
    hub.openSession(
      { sessionKey: "retry-key", runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit" },
      ownerController.signal,
    ),
    /owner aborted during subscribe/,
  );
  assert.equal(leakedObservers.length, 2);
  assert.equal(store.getSession("retry-key"), null);
  assert.equal(disposals, 2);

  // 3. Same-key retry succeeds; late frames delivered to stale observers from
  //    failed attempts must not corrupt the new live session's SQLite archive_health.
  mode = "healthy";
  await hub.openSession({ sessionKey: "retry-key", runtimeId: runtime.id, cwd: dir, permissionMode: "unrestricted_explicit" });
  for (const stale of leakedObservers) {
    stale({
      seq: 0, receivedAt: 0, sessionId: "stale-native-id", agentPath: [], kind: "frame",
      body: { type: "late", native: {}, events: [] },
    });
  }
  assert.equal(store.archiveHealth("retry-key"), null);
  const telemetry = await hub.sessionTelemetry("retry-key");
  assert.equal((telemetry.persistence as { degraded: unknown }).degraded, false);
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
    assert.equal(second.kind, "interrupted");
    assert.equal(second.interrupted_by, "signal");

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

test("resolveRuntimeInstallation passes executable overrides via probe env without mutating process.env", async () => {
  const previous = process.env.OAR_CODEX_BIN;
  process.env.OAR_CODEX_BIN = "/orig/codex";
  let activeProbes = 0;
  let maxConcurrent = 0;
  const observedProbeEnvs: (Record<string, string | null> | undefined)[] = [];

  const mockRuntime = {
    id: "codex",
    execution: "process",
    installation: async (probeOptions?: { readonly env?: Record<string, string | null> }) => {
      activeProbes += 1;
      maxConcurrent = Math.max(maxConcurrent, activeProbes);
      observedProbeEnvs.push(probeOptions?.env);
      const effectiveBin = probeOptions?.env?.OAR_CODEX_BIN ?? process.env.OAR_CODEX_BIN;
      await sleep(30);
      assert.equal(process.env.OAR_CODEX_BIN, "/orig/codex", "global process.env must never be mutated");
      activeProbes -= 1;
      return {
        kind: "available" as const,
        via: "executable" as const,
        command: effectiveBin ?? "/default/codex",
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

    assert.ok(maxConcurrent >= 2, "probes must run concurrently without a global process.env mutex");
    assert.equal(resA.kind === "available" && resA.via === "executable" ? resA.command : null, "/override/codex-a");
    assert.equal(resDefault.kind === "available" && resDefault.via === "executable" ? resDefault.command : null, "/orig/codex");
    assert.equal(resB.kind === "available" && resB.via === "executable" ? resB.command : null, "/override/codex-b");
    assert.equal(observedProbeEnvs[0]?.OAR_CODEX_BIN, "/override/codex-a");
    assert.equal(observedProbeEnvs[1], undefined);
    assert.equal(observedProbeEnvs[2]?.OAR_CODEX_BIN, "/override/codex-b");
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

  const images = [{ path: imgPath, mediaType: "image/png" }];
  const visual = decodeSteeringInput({ input: "", images });
  assert.deepEqual(visual, { input: "", images });
  assert.throws(() => decodeSteeringInput({ input: "caption", images: [] }));
  assert.throws(() => decodeSteeringInput({ input: "", images: [{ path: "" }] }));
  for (const requireSteer of [false, true]) {
    await assert.rejects(hub.steerOrQueue({
      ...visual, sessionKey: "sess-steer", requireSteer, expectedTurnId: "turn-alpha",
    }), /live Codex steering/);
  }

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
  let failMode: "none" | "unavailable" | "session_throw" | "records_throw" = "none";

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
        ...(failMode === "records_throw" ? {
          records: () => { throw new Error("simulated handshake read failure"); },
        } : {}),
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

  // A provider may lose the session while its open reply is being assembled.
  failMode = "records_throw";
  await assert.rejects(hub.openSession({
    sessionKey: "retry-after-fail", runtimeId: "scripted-concurrent-open",
    cwd: dir, permissionMode: "unrestricted_explicit",
  }), /simulated handshake read failure/);
  assert.equal(hub.activeSessionCount, 0);
  assert.equal(liveNative, 0);

  const { OarSessionSqliteStore } = await import("../../loopx/control_plane/oar/session_sqlite_store.ts");
  const store = new OarSessionSqliteStore(path.join(dir, "sessions.sqlite"));
  try {
    const persisted = new OarSessionHub({ runtimeResolver: async () => wrappedRuntime as never, sessionStore: store });
    await assert.rejects(persisted.openSession({
      sessionKey: "failed-open", runtimeId: "scripted-concurrent-open",
      cwd: dir, permissionMode: "unrestricted_explicit",
    }), /simulated handshake read failure/);
    assert.equal(store.getSession("failed-open"), null);
    assert.equal(persisted.activeSessionCount, 0);
    assert.equal(liveNative, 0);
    failMode = "none";
    const retried = await persisted.openSession({
      sessionKey: "failed-open", runtimeId: "scripted-concurrent-open",
      cwd: dir, permissionMode: "unrestricted_explicit",
    });
    assert.equal(retried.session_key, "failed-open");
    await persisted.closeSession("failed-open");
  } finally {
    store.close();
  }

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

test("buildLoopxSessionOptions enforces fail-closed writeDirectory, toolScope, Claude userQuestions, and inherit semantics", async () => {
  const codex = await loadOarRuntime("codex");
  const claude = await loadOarRuntime("claude");
  const dsh = await loadOarRuntime("dsh");

  // 1) writeDirectory rejected on non-codex runtimes and non-enforcing permission modes.
  for (const rt of [claude, dsh]) {
    assert.throws(
      () => buildLoopxSessionOptions(rt, { cwd: "/tmp/ws", permissionMode: "workspace_write", writeDirectory: "/tmp/ws/sub" }),
      (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
    );
  }
  for (const permissionMode of ["inherit", "unrestricted_explicit"] as const) {
    assert.throws(
      () => buildLoopxSessionOptions(codex, { cwd: "/tmp/ws", permissionMode, writeDirectory: "/tmp/ws/sub" }),
      (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
    );
  }

  // 2) toolScope rejected unless Claude + read_only (default allowed everywhere).
  for (const rt of [codex, dsh]) {
    assert.throws(
      () => buildLoopxSessionOptions(rt, { cwd: "/tmp/ws", permissionMode: "read_only", toolScope: "read_only" }),
      (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
    );
    const withDefault = buildLoopxSessionOptions(rt, { cwd: "/tmp/ws", permissionMode: "read_only", toolScope: "default" });
    assert.equal(withDefault.securityBoundary.permission_enforced, true);
  }
  for (const permissionMode of ["workspace_write", "inherit", "unrestricted_explicit"] as const) {
    assert.throws(
      () => buildLoopxSessionOptions(claude, { cwd: "/tmp/ws", permissionMode, toolScope: "disabled" }),
      (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
    );
  }

  // 3) Claude userQuestions: "host" rejected whenever permissionMode !== "unrestricted_explicit".
  for (const permissionMode of ["read_only", "workspace_write", "inherit"] as const) {
    assert.throws(
      () => buildLoopxSessionOptions(claude, { cwd: "/tmp/ws", permissionMode, userQuestions: "host" }),
      (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
    );
  }
  const claudeQuestionsExplicit = buildLoopxSessionOptions(claude, {
    cwd: "/tmp/ws", permissionMode: "unrestricted_explicit", userQuestions: "host",
  });
  assert.equal(claudeQuestionsExplicit.sessionOptions.userQuestions, "host");

  // 4) permissionMode: "inherit" on Codex, Claude, and DSH.
  const codexInherit = buildLoopxSessionOptions(codex, { cwd: "/tmp/ws", permissionMode: "inherit" });
  assert.equal(codexInherit.sessionOptions.nativePermissions, "inherit");
  assert.equal(codexInherit.sessionOptions.launchArgs, undefined);
  assert.equal(codexInherit.securityBoundary.codex_sandbox_mode, null);
  assert.equal(codexInherit.securityBoundary.native_permissions_inherited, true);
  assert.equal(codexInherit.securityBoundary.enforcement_mechanism, "native_permissions_inherit");

  const claudeInherit = buildLoopxSessionOptions(claude, { cwd: "/tmp/ws", permissionMode: "inherit" });
  assert.equal(claudeInherit.sessionOptions.launchArgs, undefined);
  assert.equal(claudeInherit.securityBoundary.claude_permission_mode, null);
  assert.equal(claudeInherit.securityBoundary.yolo_overridden, false);
  assert.equal(claudeInherit.securityBoundary.permission_enforced, false);

  const dshInheritUnset = buildLoopxSessionOptions(dsh, { cwd: "/tmp/ws", permissionMode: "inherit" });
  assert.equal(dshInheritUnset.securityBoundary.dsh_permission_mode, null);
  assert.equal(dshInheritUnset.securityBoundary.yolo_overridden, false);
  assert.equal(dshInheritUnset.securityBoundary.permission_enforced, false);

  const dshInheritYolo = buildLoopxSessionOptions(dsh, {
    cwd: "/tmp/ws", permissionMode: "inherit", env: { DSH_PERMISSION_MODE: "danger-full-access" },
  });
  assert.equal(dshInheritYolo.securityBoundary.dsh_permission_mode, null);
  assert.equal("DSH_PERMISSION_MODE" in (dshInheritYolo.sessionOptions.env ?? {}), false);
  assert.equal(dshInheritYolo.securityBoundary.yolo_overridden, false);
  assert.equal(dshInheritYolo.securityBoundary.permission_enforced, false);

  const dshInheritReadOnly = buildLoopxSessionOptions(dsh, {
    cwd: "/tmp/ws", permissionMode: "inherit", env: { DSH_PERMISSION_MODE: "read-only" },
  });
  assert.equal(dshInheritReadOnly.securityBoundary.dsh_permission_mode, "read-only");
  assert.equal(dshInheritReadOnly.sessionOptions.env?.DSH_PERMISSION_MODE, "read-only");
  assert.equal(dshInheritReadOnly.securityBoundary.yolo_overridden, true);
  assert.equal(dshInheritReadOnly.securityBoundary.permission_enforced, true);
});

test("token isolation strips LoopX/Workbench/legacy secrets in oarProcessEnvironment and direct OarSessionHub opens", async t => {
  const prevEntries: Record<string, string | undefined> = {};
  const secretFixtures: Record<string, string> = {
    LOOPX_OAR_HOST_TOKEN: "secret-host-token",
    LOOPX_WORKBENCH_HUB_TOKEN: "secret-workbench-hub",
    LOOPX_WORKBENCH_TOKEN: "secret-workbench",
    LOOPX_WORKBENCH_OAR_CORE_TOKEN: "secret-workbench-oar-core",
    LOOPX_WORKBENCH_OAR_CORE_URL: "http://127.0.0.1:9998",
    LOOCHAT_HUB_TOKEN: "secret-loochat-hub",
    CALLI_HUB_TOKEN: "secret-calli-hub",
    LOOCHAT_TOKEN: "secret-loochat",
    CALLI_TOKEN: "secret-calli",
    LOOCHAT_OAR_CORE_TOKEN: "secret-oar-core",
    LOOCHAT_OAR_CORE_URL: "http://127.0.0.1:9999",
  };
  for (const [k, v] of Object.entries(secretFixtures)) {
    prevEntries[k] = process.env[k];
    process.env[k] = v;
  }
  t.after(() => {
    for (const [k, v] of Object.entries(prevEntries)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  });

  const masked = oarProcessEnvironment(
    { PATH: "/usr/bin", LOOPX_WORKBENCH_TOKEN: "snap", LOOCHAT_TOKEN: "snap", LOOPX_WORKBENCH_OAR_CORE_FOO: "snap", LOOCHAT_OAR_CORE_FOO: "snap" },
    { CALLI_TOKEN: "override", LOOPX_WORKBENCH_OAR_CORE_BAR: "override", LOOCHAT_OAR_CORE_BAR: "override", SAFE_VAR: "ok" },
  );
  assert.equal(masked.SAFE_VAR, "ok");
  assert.equal(masked.PATH, "/usr/bin");
  for (const key of [
    ...Object.keys(secretFixtures),
    "LOOPX_WORKBENCH_OAR_CORE_FOO",
    "LOOPX_WORKBENCH_OAR_CORE_BAR",
    "LOOCHAT_OAR_CORE_FOO",
    "LOOCHAT_OAR_CORE_BAR",
  ]) {
    assert.equal(masked[key], null, `${key} must be masked to null`);
  }

  let probeEnvSeen: Record<string, string | null> | undefined;
  let sessionEnvSeen: Record<string, string | null> | undefined;
  const fakeSession = {
    id: "proc-secret-test",
    placement: { kind: "isolated" },
    capabilities: { queue: { durable: false }, attribution: "opaque" },
    model: () => ({ seq: 0, value: "m1" }),
    effort: () => ({ seq: 0, value: null }),
    serviceTier: () => ({ seq: 0, value: null }),
    status: () => ({ seq: 0, value: { kind: "idle" } }),
    usage: () => ({ seq: 0, value: { total: null } }),
    contextUsage: () => ({ seq: 0, value: null }),
    graph: () => ({ root: "proc-secret-test", nodes: [] }),
    records: () => [],
    rawEvents: () => () => {},
    dispose: async () => {},
  };
  const fakeProcessRuntime = {
    id: "codex",
    execution: "process",
    installation: async (probeOpts?: { readonly env?: Record<string, string | null> }) => {
      probeEnvSeen = probeOpts?.env;
      return { kind: "available", via: "executable", command: "/fake/codex", version: "0.169.1" };
    },
    session: async (_inst: unknown, opts: { readonly env?: Record<string, string | null> }) => {
      sessionEnvSeen = opts.env;
      return fakeSession;
    },
  };
  const hub = new OarSessionHub({ runtimeResolver: async () => fakeProcessRuntime as never });
  t.after(() => hub.disposeAll());
  await hub.openSession({
    sessionKey: "direct-open-no-client-env",
    runtimeId: "codex",
    cwd: "/tmp",
    permissionMode: "read_only",
    env: {
      CUSTOM_OK: "1",
      LOOPX_WORKBENCH_TOKEN: "attempt-inject",
      LOOPX_WORKBENCH_OAR_CORE_EXTRA: "attempt-inject",
      LOOCHAT_TOKEN: "attempt-inject",
      LOOCHAT_OAR_CORE_EXTRA: "attempt-inject",
    },
  });
  for (const observed of [probeEnvSeen, sessionEnvSeen]) {
    assert.ok(observed, "process runtime must always receive deny-overlay env");
    assert.equal(observed.CUSTOM_OK, "1");
    for (const key of [...Object.keys(secretFixtures), "LOOPX_WORKBENCH_OAR_CORE_EXTRA", "LOOCHAT_OAR_CORE_EXTRA"]) {
      assert.equal(observed[key], null, `${key} must be stripped even without clientEnvironment`);
    }
  }
});

test("runtime_loader fixes bottega/pi env maps and projects dynamic installation capabilities", async () => {
  assert.equal(OAR_RUNTIME_DEFAULT_BINARY.bottega, "bottega");
  assert.equal(OAR_RUNTIME_BIN_ENV.bottega, "OAR_BOTTEGA_BIN");
  assert.equal(OAR_RUNTIME_BIN_ENV.pi, undefined);

  const catalog = listOarRuntimeCatalog();
  const bottega = catalog.find((entry) => entry.runtime_id === "bottega");
  const pi = catalog.find((entry) => entry.runtime_id === "pi");
  assert.equal(bottega?.default_binary, "bottega");
  assert.equal(bottega?.bin_env_var, "OAR_BOTTEGA_BIN");
  assert.equal(pi?.bin_env_var, null);

  // OpenCode v2 declares manualCompaction per installation (static runtime.manualCompaction is undefined).
  const opencode = await loadOarRuntime("opencode");
  const v2 = projectOarCapabilities(
    opencode,
    { kind: "available", via: "executable", command: "/fake/opencode", version: "2.2.7" },
    "available",
    "2.2.7",
    null,
  );
  assert.equal(v2.capabilities.manual_compaction, true);
  const v1 = projectOarCapabilities(
    opencode,
    { kind: "available", via: "executable", command: "/fake/opencode", version: "1.19.5" },
    "available",
    "1.19.5",
    null,
  );
  assert.equal(v1.capabilities.manual_compaction, false);

  // Custom runtime IDs derive goals/sessionLogUpload/endTurnProcessesOnAbort purely from !refused.<opt>.
  const customRuntime = {
    id: "custom-next-gen",
    execution: "process",
    refusedSessionOptions: {},
    sessionCapabilities: () => ({ manualCompaction: { kind: "supported", activeTurn: "reject" } }),
  } as unknown as Parameters<typeof projectOarCapabilities>[0];
  const customCaps = projectOarCapabilities(
    customRuntime,
    { kind: "available", via: "bundled" },
    "available",
    "1.0.0",
    null,
  );
  assert.equal(customCaps.capabilities.manual_compaction, true);
  assert.equal(customCaps.capabilities.native_goals, true);
  assert.equal(customCaps.capabilities.session_log_upload_control, true);
  assert.equal(customCaps.capabilities.end_turn_processes_on_abort, true);
});

test("OarSessionHub revokes MCP grant before timeout abort, eliminates double-abort, and disposes hung abort", async t => {
  const dir = await tempDir(t, "oar-abort-timeout-");

  // 1) Timeout revokes MCP grant BEFORE session.abort() fires, calls abort() ONCE, and reports interrupted_by: "timeout".
  let abortCalls = 0;
  let grantRevokedBeforeAbort = false;
  let releaseAbortDrain!: () => void;
  const abortDrainGate = new Promise<void>((resolve) => { releaseAbortDrain = resolve; });
  let abortInvoked!: () => void;
  const abortStarted = new Promise<void>((resolve) => { abortInvoked = resolve; });

  const baseTimeoutRuntime = scriptedRuntime({
    id: "scripted",
    turn: async (turn) => {
      await new Promise<void>((resolve) => {
        turn.signal.addEventListener("abort", () => resolve(), { once: true });
      });
    },
  });
  let hubRef!: OarSessionHub;
  const wrappedTimeoutRuntime = {
    ...baseTimeoutRuntime,
    sessionCapabilities: () => ({ steer: true, images: true, mcpTransports: ["http" as const] }),
    session: async (...args: Parameters<typeof baseTimeoutRuntime.session>) => {
      const real = await baseTimeoutRuntime.session(...args);
      return new Proxy(real, {
        get(target, prop) {
          if (prop === "abort") {
            return async () => {
              abortCalls += 1;
              const entry = (hubRef as unknown as { sessions: Map<string, { mcpBridge: LoopxControlPlaneMcpBridge | null }> })
                .sessions.get("timeout-grant-sess");
              grantRevokedBeforeAbort = entry?.mcpBridge?.currentGrant?.revoked === true;
              abortInvoked();
              await abortDrainGate;
              return target.abort();
            };
          }
          const value = Reflect.get(target, prop, target);
          return typeof value === "function" ? value.bind(target) : value;
        },
      });
    },
  };
  hubRef = new OarSessionHub({ runtimeResolver: async () => wrappedTimeoutRuntime as never });
  t.after(() => hubRef.disposeAll());

  await hubRef.openSession({
    sessionKey: "timeout-grant-sess",
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "read_only",
    attachControlPlaneMcp: true,
  });
  const timedPrompt = hubRef.sendPrompt({
    sessionKey: "timeout-grant-sess",
    input: "hang until timeout",
    timeoutMs: 40,
    grant: {
      goalId: "goal-timeout",
      turnId: "turn-timeout",
      actorId: "worker-1",
      allowWrite: true,
    },
  });
  await abortStarted;
  assert.equal(grantRevokedBeforeAbort, true, "MCP grant MUST be revoked before session.abort() is invoked");
  releaseAbortDrain();
  const timedResult = await timedPrompt;
  assert.equal(abortCalls, 1, "timeout must call session.abort() exactly once");
  assert.equal(timedResult.kind, "interrupted");
  assert.equal(timedResult.interrupted_by, "timeout");

  // 2) abortTurn during in-flight sendPrompt calls session.abort() ONCE (no double-abort race)
  //    and deterministically classifies PromptRun as { kind: "interrupted", interrupted_by: "signal" }.
  let activeAbortCalls = 0;
  let signalTurnRunning!: () => void;
  const turnRunning = new Promise<void>((resolve) => { signalTurnRunning = resolve; });
  const baseSignalRuntime = scriptedRuntime({
    id: "scripted",
    turn: async (turn) => {
      signalTurnRunning();
      await new Promise<void>((resolve) => {
        turn.signal.addEventListener("abort", () => resolve(), { once: true });
      });
    },
  });
  const wrappedSignalRuntime = {
    ...baseSignalRuntime,
    sessionCapabilities: () => ({ steer: true, images: true, mcpTransports: ["http" as const] }),
    session: async (...args: Parameters<typeof baseSignalRuntime.session>) => {
      const real = await baseSignalRuntime.session(...args);
      return new Proxy(real, {
        get(target, prop) {
          if (prop === "abort") {
            return async () => {
              activeAbortCalls += 1;
              return target.abort();
            };
          }
          const value = Reflect.get(target, prop, target);
          return typeof value === "function" ? value.bind(target) : value;
        },
      });
    },
  };
  const signalHub = new OarSessionHub({ runtimeResolver: async () => wrappedSignalRuntime as never });
  t.after(() => signalHub.disposeAll());
  await signalHub.openSession({
    sessionKey: "single-abort-sess",
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "read_only",
    attachControlPlaneMcp: true,
  });
  const runningPrompt = signalHub.sendPrompt({
    sessionKey: "single-abort-sess",
    turnId: "turn-single-abort",
    input: "wait for signal abort",
    grant: { goalId: "g1", turnId: "turn-single-abort", actorId: "w1", allowWrite: true },
  });
  await turnRunning;
  const abortRes = await signalHub.abortTurn("single-abort-sess", "turn-single-abort");
  assert.equal(abortRes.grant_revoked, true);
  assert.equal((abortRes.outcome as { kind: string }).kind, "accepted");
  const signalPromptRes = await runningPrompt;
  assert.equal(activeAbortCalls, 1, "abortTurn + promptAndWait must invoke session.abort() exactly once");
  assert.equal(signalPromptRes.kind, "interrupted");
  assert.equal(signalPromptRes.interrupted_by, "signal");

  // Idle abortTurn (no sendPrompt in flight) still invokes session.abort() directly.
  const idleAbortRes = await signalHub.abortTurn("single-abort-sess");
  assert.equal(activeAbortCalls, 2);
  assert.equal((idleAbortRes.outcome as { kind: string }).kind, "rejected");

  // 3) Bounded post-abort grace timer calls session.dispose() when native runtime hangs on abort.
  let disposedCount = 0;
  let hangAbortCalls = 0;
  const baseHangRuntime = scriptedRuntime({
    id: "scripted",
    turn: async () => {
      // Intentionally ignore turn.signal to simulate a stuck runtime.
      await sleep(10_000);
    },
  });
  const wrappedHangRuntime = {
    ...baseHangRuntime,
    session: async (...args: Parameters<typeof baseHangRuntime.session>) => {
      const real = await baseHangRuntime.session(...args);
      return new Proxy(real, {
        get(target, prop) {
          if (prop === "abort") {
            return async () => {
              hangAbortCalls += 1;
              // Acknowledge abort without ending the turn so promptAndWait stays waiting until grace dispose.
              return { kind: "accepted" as const, requestId: "req-hang", seq: 0, request: { id: "req-hang" } };
            };
          }
          if (prop === "dispose") {
            return async () => {
              disposedCount += 1;
              await target.dispose();
            };
          }
          const value = Reflect.get(target, prop, target);
          return typeof value === "function" ? value.bind(target) : value;
        },
      });
    },
  };
  const graceHub = new OarSessionHub({
    runtimeResolver: async () => wrappedHangRuntime as never,
    abortGraceMs: 50,
  });
  t.after(() => graceHub.disposeAll());
  await graceHub.openSession({
    sessionKey: "hung-abort-sess",
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "read_only",
  });
  const hungRes = await graceHub.sendPrompt({
    sessionKey: "hung-abort-sess",
    input: "stuck turn",
    timeoutMs: 30,
  });
  assert.equal(hangAbortCalls, 1);
  assert.ok(disposedCount >= 1, "post-abort grace timer must call session.dispose() on hung abort");
  assert.equal(hungRes.kind, "interrupted");
  assert.equal(hungRes.interrupted_by, "timeout");
});

test("scripted runtime is dynamically imported only when LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME=1", async t => {
  const prev = process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
  t.after(() => {
    if (prev === undefined) delete process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
    else process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = prev;
  });
  const dir = await tempDir(t, "oar-scripted-gate-");
  const hub = new OarSessionHub();
  t.after(() => hub.disposeAll());

  delete process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
  await assert.rejects(
    () => hub.openSession({ runtimeId: "scripted", cwd: dir }),
    (err: unknown) => (err as { code?: string }).code === "oar_unknown_runtime",
  );

  process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = "1";
  const opened = await hub.openSession({
    sessionKey: "scripted-dynamic",
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "read_only",
    scriptedTurns: [{ text: "dynamic-ok" }],
  });
  assert.equal(opened.runtime_id, "scripted");
  const res = await hub.sendPrompt({ sessionKey: "scripted-dynamic", input: "hi" });
  assert.equal(res.text, "dynamic-ok");
});

test("session_host_server enforces timing-safe token auth, scrubs host token env, and guards post-response stream frames", async t => {
  const dir = await mkdtemp(path.join(tmpdir(), "oar-host-server-"));
  const openSockets: ReturnType<typeof createConnection>[] = [];
  let child: ChildProcess | undefined;
  t.after(async () => {
    for (const socket of openSockets) socket.destroy();
    const server = child;
    if (server && server.exitCode === null && server.signalCode === null) {
      const exited = once(server, "exit");
      server.kill("SIGTERM");
      const killTimer = setTimeout(() => server.kill("SIGKILL"), 3_000);
      killTimer.unref();
      try {
        await exited;
      } finally {
        clearTimeout(killTimer);
      }
    }
    await rm(dir, { recursive: true, force: true });
  });
  const infoPath = path.join(dir, "host-info.json");
  const token = "loopx-test-host-token-9f8e7d6c5b4a";
  const serverPath = path.resolve(import.meta.dirname, "../../loopx/control_plane/oar/session_host_server.ts");
  const privateHelper = path.resolve(import.meta.dirname, "../../loopx/control_plane/runtime/private_permissions.py");
  const pythonArgs: string[] = [];
  if (process.platform === "win32") {
    const python = resolveTestPython();
    execFileSync(python, ["-I", "-c",
      "import runpy, sys; from pathlib import Path; runpy.run_path(sys.argv[1])[\"protect_private_path\"](Path(sys.argv[2]), directory=True)",
      privateHelper, dir]);
    pythonArgs.push("--python", python);
  }
  child = spawn(
    process.execPath,
    [...nodeTypescriptFlags(), "--experimental-sqlite", "--experimental-strip-types", serverPath, "--info", infoPath, "--fingerprint", "fp-test", ...pythonArgs],
    {
      env: {
        ...process.env,
        LOOPX_OAR_HOST_TOKEN: token,
        LOOPX_OAR_HOST_IDLE_MS: "30000",
        LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME: "1",
      },
      stdio: ["ignore", "pipe", "pipe"],
    },
  );

  // Wait for locator publication.
  let info: { host: string; port: number; token: string } | null = null;
  for (let i = 0; i < 200; i += 1) {
    try {
      info = JSON.parse(await readFile(infoPath, "utf8")) as { host: string; port: number; token: string };
      break;
    } catch {
      await sleep(25);
    }
  }
  assert.ok(info, "session_host_server did not publish locator");
  assert.equal(info.token, token);
  if (pythonArgs.length) {
    execFileSync(pythonArgs[1]!, ["-I", privateHelper, "--verify-snapshot", infoPath]);
  }

  // 1) Wrong-length and same-length wrong tokens are rejected as unauthorized.
  const sendOnce = (payload: Record<string, unknown>) =>
    new Promise<Record<string, unknown>>((resolve, reject) => {
      const sock = createConnection({ host: info!.host, port: info!.port }, () => {
        sock.write(`${JSON.stringify(payload)}\n`);
      });
      let buf = "";
      sock.setEncoding("utf8");
      sock.on("data", (chunk: string) => { buf += chunk; });
      sock.on("end", () => resolve(JSON.parse(buf.trim()) as Record<string, unknown>));
      sock.on("error", reject);
    });

  const shortBad = await sendOnce({ request_id: "r-short", token: "short", method: "oar.health", params: {} });
  assert.equal(shortBad.ok, false);
  assert.equal((shortBad.error as { code?: string }).code, "unauthorized");

  const sameLenBad = await sendOnce({
    request_id: "r-same",
    token: `${token.slice(0, -1)}x`,
    method: "oar.health",
    params: {},
  });
  assert.equal(sameLenBad.ok, false);
  assert.equal((sameLenBad.error as { code?: string }).code, "unauthorized");

  // 2) Keep-alive socket running oar.prompt_stream receives no stray stream frames after terminal frame.
  const keepAliveSock = createConnection({ host: info.host, port: info.port });
  openSockets.push(keepAliveSock);
  keepAliveSock.setEncoding("utf8");
  const frames: Record<string, unknown>[] = [];
  let lineBuf = "";
  let wakeWaiter: (() => void) | null = null;
  keepAliveSock.on("data", (chunk: string) => {
    lineBuf += chunk;
    let nl = lineBuf.indexOf("\n");
    while (nl >= 0) {
      const line = lineBuf.slice(0, nl);
      lineBuf = lineBuf.slice(nl + 1);
      if (line.trim()) {
        frames.push(JSON.parse(line) as Record<string, unknown>);
        wakeWaiter?.();
      }
      nl = lineBuf.indexOf("\n");
    }
  });
  const waitForFrame = async (predicate: (f: Record<string, unknown>) => boolean): Promise<Record<string, unknown>> => {
    for (let i = 0; i < 200; i += 1) {
      const match = frames.find(predicate);
      if (match) return match;
      await new Promise<void>((resolve) => {
        const timer = setTimeout(() => { wakeWaiter = null; resolve(); }, 25);
        wakeWaiter = () => { clearTimeout(timer); wakeWaiter = null; resolve(); };
      });
    }
    throw new Error("timed out waiting for RPC frame");
  };

  keepAliveSock.write(`${JSON.stringify({
    request_id: "open-1",
    token,
    keep_alive: true,
    method: "oar.open_session",
    params: {
      session_key: "stream-guard-sess",
      runtime_id: "scripted",
      cwd: dir,
      permission_mode: "read_only",
      scripted_turns: [{ chunks: ["alpha", "beta"] }],
    },
  })}\n`);
  const openedFrame = await waitForFrame((f) => f.request_id === "open-1" && "ok" in f);
  assert.equal(openedFrame.ok, true);

  keepAliveSock.write(`${JSON.stringify({
    request_id: "prompt-1",
    token,
    keep_alive: true,
    method: "oar.prompt_stream",
    params: { session_key: "stream-guard-sess", input: "stream test" },
  })}\n`);
  const terminalFrame = await waitForFrame((f) => f.request_id === "prompt-1" && "ok" in f);
  assert.equal(terminalFrame.ok, true);
  const terminalIndex = frames.indexOf(terminalFrame);

  // Wait past coalesceText maxHoldMs (40ms) and verify no stray stream frame arrived after terminal response.
  await sleep(100);
  const strayAfterTerminal = frames.slice(terminalIndex + 1).filter((f) => f.stream === true);
  assert.deepEqual(strayAfterTerminal, []);

  // 3) Verify LOOPX_OAR_HOST_TOKEN was deleted from server process.env and never reaches child executables.
  if (process.platform !== "win32") {
    const fakeCodexPath = path.join(dir, "fake-codex-env-check.mjs");
    const envDumpPath = path.join(dir, "child-env.json");
    await writeFile(
      fakeCodexPath,
      `#!${process.execPath}\n` +
        `import { writeFileSync } from "node:fs";\n` +
        `writeFileSync(${JSON.stringify(envDumpPath)}, JSON.stringify({ hasToken: "LOOPX_OAR_HOST_TOKEN" in process.env, val: process.env.LOOPX_OAR_HOST_TOKEN ?? null }));\n` +
        `if (process.argv.includes("--version")) { console.log("codex-cli 0.169.1"); process.exit(0); }\n` +
        `if (process.argv.includes("--help")) { console.log("Usage: codex app-server [OPTIONS]"); process.exit(0); }\n`,
      { mode: 0o700 },
    );
    keepAliveSock.write(`${JSON.stringify({
      request_id: "probe-env-1",
      token,
      keep_alive: true,
      method: "oar.probe_runtime",
      params: { runtime_id: "codex", executable_path: fakeCodexPath },
    })}\n`);
    const probeFrame = await waitForFrame((f) => f.request_id === "probe-env-1" && "ok" in f);
    assert.equal(probeFrame.ok, true);
    const childEnv = JSON.parse(await readFile(envDumpPath, "utf8")) as { hasToken: boolean; val: string | null };
    assert.equal(childEnv.hasToken, false, "LOOPX_OAR_HOST_TOKEN must never leak into spawned probe child");
    assert.equal(childEnv.val, null);
  }

  // 4) Verify closeOnDisconnect on oar.prompt_stream:
  //    (a) clean terminal-frame read + socket close MUST NOT close the session;
  //    (b) mid-turn disconnect closes ONLY that session (with MCP grant cleanup)
  //        and leaves sibling sessions untouched;
  //    (c) a second socket sending closeOnDisconnect for a busy session does NOT
  //        close the busy session owned by another live caller.
  keepAliveSock.write(`${JSON.stringify({
    request_id: "open-clean-close-1",
    token,
    keep_alive: true,
    method: "oar.open_session",
    params: {
      session_key: "clean-terminal-sess",
      runtime_id: "scripted",
      cwd: dir,
      permission_mode: "read_only",
      scripted_turns: [{ chunks: ["done-1"] }, { delayMs: 5_000, text: "busy-turn" }],
    },
  })}\n`);
  const openedClean = await waitForFrame((f) => f.request_id === "open-clean-close-1" && "ok" in f);
  assert.equal(openedClean.ok, true);

  // (a) Cleanly read terminal frame of a closeOnDisconnect:true prompt_stream, then close socket.
  const cleanRes = await new Promise<Record<string, unknown>>((resolve, reject) => {
    const cleanSock = createConnection({ host: info!.host, port: info!.port }, () => {
      cleanSock.write(`${JSON.stringify({
        request_id: "prompt-clean-1",
        token,
        keep_alive: false,
        method: "oar.prompt_stream",
        params: {
          session_key: "clean-terminal-sess",
          input: "quick bounded turn",
          closeOnDisconnect: true,
        },
      })}\n`);
    });
    openSockets.push(cleanSock);
    cleanSock.setEncoding("utf8");
    let buf = "";
    cleanSock.on("data", (chunk: string) => {
      buf += chunk;
      const lines = buf.split("\n");
      buf = lines.pop() ?? "";
      for (const line of lines) {
        if (!line.trim()) continue;
        const parsed = JSON.parse(line) as Record<string, unknown>;
        if (parsed.request_id === "prompt-clean-1" && "ok" in parsed) {
          cleanSock.destroy();
          resolve(parsed);
          return;
        }
      }
    });
    cleanSock.on("error", reject);
  });
  assert.equal(cleanRes.ok, true);
  await sleep(75);
  keepAliveSock.write(`${JSON.stringify({
    request_id: "list-after-clean-close",
    token,
    keep_alive: true,
    method: "oar.list_sessions",
    params: {},
  })}\n`);
  const listedClean = await waitForFrame((f) => f.request_id === "list-after-clean-close" && "ok" in f);
  assert.equal(listedClean.ok, true);
  const keysAfterClean = (((listedClean.result as { sessions?: Array<{ session_key: string }> })?.sessions ?? []))
    .map((s) => s.session_key);
  assert.ok(
    keysAfterClean.includes("clean-terminal-sess"),
    "cleanly reading terminal frame before socket close must NOT close the session",
  );

  // (b) Mid-turn disconnect on a closeOnDisconnect:true prompt_stream with MCP attached
  //     and a write grant closes ONLY that session (revoking its MCP bridge) and leaves siblings open.
  keepAliveSock.write(`${JSON.stringify({
    request_id: "open-disconnect-1",
    token,
    keep_alive: true,
    method: "oar.open_session",
    params: {
      session_key: "disconnect-guard-sess",
      runtime_id: "scripted",
      cwd: dir,
      permission_mode: "read_only",
      attach_control_plane_mcp: true,
      scripted_turns: [{ delayMs: 5_000, text: "should-not-finish" }],
    },
  })}\n`);
  const openedDisconnect = await waitForFrame((f) => f.request_id === "open-disconnect-1" && "ok" in f);
  assert.equal(openedDisconnect.ok, true);
  assert.equal((openedDisconnect.result as { mcp_attached?: boolean }).mcp_attached, true);

  const orphanSock = createConnection({ host: info.host, port: info.port });
  openSockets.push(orphanSock);
  await new Promise<void>((resolve, reject) => {
    orphanSock.once("connect", resolve);
    orphanSock.once("error", reject);
  });
  orphanSock.write(`${JSON.stringify({
    request_id: "prompt-disconnect-1",
    token,
    keep_alive: false,
    method: "oar.prompt_stream",
    params: {
      session_key: "disconnect-guard-sess",
      input: "slow bounded turn",
      closeOnDisconnect: true,
      grant: {
        goal_id: "goal-disconnect",
        turn_id: "turn-disconnect",
        actor_id: "agent-1",
        allow_write: true,
      },
    },
  })}\n`);
  await sleep(100);

  // (c) Concurrent competing socket with closeOnDisconnect:true targeting the busy session
  //     gets oar_session_busy and disconnecting it does NOT close a sibling busy session.
  const competingBusy = await sendOnce({
    request_id: "prompt-busy-compete",
    token,
    keep_alive: false,
    method: "oar.prompt_stream",
    params: {
      session_key: "disconnect-guard-sess",
      input: "competing prompt",
      closeOnDisconnect: true,
    },
  });
  assert.equal(competingBusy.ok, false);
  assert.equal((competingBusy.error as { code?: string }).code, "oar_session_busy");

  // Confirm disconnect-guard-sess is STILL open after competing busy socket closed.
  keepAliveSock.write(`${JSON.stringify({
    request_id: "list-after-busy-compete",
    token,
    keep_alive: true,
    method: "oar.list_sessions",
    params: {},
  })}\n`);
  const listedAfterCompete = await waitForFrame((f) => f.request_id === "list-after-busy-compete" && "ok" in f);
  const keysAfterCompete = (((listedAfterCompete.result as { sessions?: Array<{ session_key: string }> })?.sessions ?? []))
    .map((s) => s.session_key);
  assert.ok(keysAfterCompete.includes("disconnect-guard-sess"), "rejected busy caller must not close active session");

  // Now disconnect the actual owning orphanSock and verify ONLY disconnect-guard-sess closes.
  orphanSock.destroy();

  let remainingKeys: string[] = [];
  for (let i = 0; i < 40; i += 1) {
    const reqId = `list-after-disconnect-${i}`;
    keepAliveSock.write(`${JSON.stringify({
      request_id: reqId,
      token,
      keep_alive: true,
      method: "oar.list_sessions",
      params: {},
    })}\n`);
    const listed = await waitForFrame((f) => f.request_id === reqId && "ok" in f);
    assert.equal(listed.ok, true);
    const sessions = ((listed.result as { sessions?: Array<{ session_key: string }> })?.sessions ?? []);
    remainingKeys = sessions.map((s) => s.session_key);
    if (!remainingKeys.includes("disconnect-guard-sess")) break;
    await sleep(50);
  }
  assert.ok(!remainingKeys.includes("disconnect-guard-sess"), `expected disconnected session closed, got ${JSON.stringify(remainingKeys)}`);
  assert.ok(remainingKeys.includes("stream-guard-sess"), "unrelated session must remain open");
  assert.ok(remainingKeys.includes("clean-terminal-sess"), "clean-terminal sibling session must remain open");

  // Follow-up RPC on the same keep-alive socket parses cleanly and daemon exits cleanly before rm(dir).
  keepAliveSock.write(`${JSON.stringify({
    request_id: "shutdown-1",
    token,
    keep_alive: false,
    method: "oar.shutdown",
    params: {},
  })}\n`);
  const shutdownFrame = await waitForFrame((f) => f.request_id === "shutdown-1" && "ok" in f);
  assert.equal(shutdownFrame.ok, true);
  keepAliveSock.destroy();
  // Keep the locator directory until the host has finished its shutdown cleanup.
  if (child.exitCode === null && child.signalCode === null) {
    await once(child, "exit", { signal: AbortSignal.timeout(10_000) });
  }
  assert.equal(child.exitCode, 0, "session_host_server must exit cleanly after oar.shutdown");
});

test("OarSessionHub blocks Codex resume symlink/networkAccess escapes, routes abortGraceTimer through closeSession, serializes close/open, and preserves ring-buffered records", async (t) => {
  const dir = await tempDir(t, "oar-hub-hardening-");

  // 1. Codex resume symlink escape (/ws/escape -> outsideDir) and networkAccess:true must BOTH fail closed.
  if (process.platform !== "win32") {
    const { mkdirSync, symlinkSync } = await import("node:fs");
    const ws = path.join(dir, "ws");
    const outside = path.join(dir, "outside");
    mkdirSync(ws, { recursive: true });
    mkdirSync(outside, { recursive: true });
    const escapeLink = path.join(ws, "escape");
    symlinkSync(outside, escapeLink);

    for (const [label, sandbox] of [
      ["symlink-escape", { type: "workspaceWrite", writableRoots: [escapeLink], networkAccess: false }],
      ["network-access", { type: "workspaceWrite", writableRoots: [ws], networkAccess: true }],
    ] as const) {
      let disposed = 0;
      const fakeCodex = {
        id: "codex",
        execution: "process",
        refusedSessionOptions: {},
        installation: async () => ({ kind: "available", via: "bundled" }),
        sessionCapabilities: () => ({ steer: true, images: true, mcpTransports: [] }),
        session: async () => ({
          id: "thread-resume-1",
          placement: "isolated",
          records: () => [{
            seq: 1,
            sessionId: "thread-resume-1",
            kind: "response",
            direction: "fromRuntime",
            agentPath: [],
            body: { type: "thread/resume", native: { sandbox } },
          }],
          rawEvents: () => () => {},
          events: () => () => {},
          status: () => ({ seq: 0, value: { kind: "idle" } }),
          usage: () => ({ seq: 0, value: null }),
          contextUsage: () => ({ seq: 0, value: null }),
          model: () => ({ seq: 0, value: "gpt-5" }),
          effort: () => ({ seq: 0, value: null }),
          serviceTier: () => ({ seq: 0, value: null }),
          dispose: async () => { disposed += 1; },
        }),
      };
      const hub = new OarSessionHub({ runtimeResolver: async () => fakeCodex as never });
      await assert.rejects(
        () => hub.openSession({ runtimeId: "codex", cwd: ws, permissionMode: "workspace_write", resume: "thread-resume-1" }),
        (err: unknown) => (err as { code?: string }).code === "oar_unsupported_session_option",
        `assertCodexResumePermissions must reject ${label}`,
      );
      assert.equal(disposed, 1, `rejected resume (${label}) must dispose native session`);
    }
  }

  // 2. abortGraceTimer routes through closeSession (clears activeSessionCount AND marks SQLite row closed).
  const dbPath = path.join(dir, "grace.sqlite");
  const { OarSessionSqliteStore } = await import("../../loopx/control_plane/oar/session_sqlite_store.ts");
  const store = new OarSessionSqliteStore(dbPath);
  t.after(() => store.close());
  const hungBase = scriptedRuntime({
    id: "scripted",
    turn: async () => {
      await new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, 10_000);
        timer.unref();
      });
    },
  });
  const hungRuntime = {
    ...hungBase,
    session: async (...args: Parameters<typeof hungBase.session>) => {
      const real = await hungBase.session(...args);
      return new Proxy(real, {
        get(target, prop) {
          if (prop === "abort") {
            return async () => ({ kind: "accepted" as const, requestId: "req-grace", seq: 0, request: { id: "req-grace" } });
          }
          const v = Reflect.get(target, prop, target);
          return typeof v === "function" ? v.bind(target) : v;
        },
      });
    },
  };
  const graceHub = new OarSessionHub({
    runtimeResolver: async () => hungRuntime as never,
    abortGraceMs: 30,
    sessionStore: store,
  });
  t.after(() => graceHub.disposeAll());
  await graceHub.openSession({ sessionKey: "grace-close-sess", runtimeId: "scripted", cwd: dir, permissionMode: "read_only" });
  const hungPrompt = graceHub.sendPrompt({ sessionKey: "grace-close-sess", input: "hang", timeoutMs: 25 });
  await Promise.allSettled([hungPrompt]);
  for (let i = 0; i < 40 && graceHub.activeSessionCount > 0; i += 1) await sleep(20);
  assert.equal(graceHub.activeSessionCount, 0, "abortGraceTimer must remove session from hub via closeSession");
  // A subsequent closeSession awaits any in-flight disposal tracked in closingSessions.
  const secondClose = await graceHub.closeSession("grace-close-sess");
  assert.equal(secondClose.closed, false);
  assert.equal(store.getSession("grace-close-sess")?.status, "closed", "abortGraceTimer must mark SQLite session closed");

  // 3. Ring-buffered records keep exact buffered_records and cursor pagination past >2x maxBufferedRecords.
  const ringRuntime = scriptedRuntime({
    id: "scripted",
    turn: async (turn) => {
      for (let i = 0; i < 150; i += 1) turn.say(`chunk-${i} `);
    },
  });
  const ringHub = new OarSessionHub({ runtimeResolver: async () => ringRuntime, maxBufferedRecords: 64 });
  t.after(() => ringHub.disposeAll());
  await ringHub.openSession({ sessionKey: "ring-sess", runtimeId: "scripted", cwd: dir, permissionMode: "read_only" });
  await ringHub.sendPrompt({ sessionKey: "ring-sess", input: "emit many" });
  const listed = ringHub.listSessions() as { sessions: Array<{ buffered_records: number }> };
  assert.equal(listed.sessions[0]?.buffered_records, 64);
  const page = ringHub.readRecords({ sessionKey: "ring-sess", limit: 200 });
  assert.equal(page.records.length, 64);
  assert.equal(page.records.at(-1)?.seq, page.last_seq);

  // 4. Provider dispose() failure (both async rejection AND synchronous throw) during closeSession
  //    must propagate cleanly without unhandledRejection, never leak in closingSessions, and allow reopen.
  const unhandled: unknown[] = [];
  const onUnhandled = (reason: unknown): void => {
    unhandled.push(reason);
  };
  process.on("unhandledRejection", onUnhandled);
  try {
    for (const mode of ["async_reject", "sync_throw"] as const) {
      let failFirstDispose = true;
      const baseDisposeRt = scriptedRuntime({ id: "scripted", turn: async (turn) => { turn.say("ok"); } });
      const flakyDisposeRt = {
        ...baseDisposeRt,
        session: async (...args: Parameters<typeof baseDisposeRt.session>) => {
          const real = await baseDisposeRt.session(...args);
          const shouldFail = failFirstDispose;
          failFirstDispose = false;
          return new Proxy(real, {
            get(target, prop) {
              if (prop === "dispose" && shouldFail) {
                if (mode === "sync_throw") {
                  return () => {
                    void real.dispose().catch(() => {});
                    throw new Error(`simulated provider dispose ${mode}`);
                  };
                }
                return async () => {
                  await real.dispose();
                  throw new Error(`simulated provider dispose ${mode}`);
                };
              }
              const v = Reflect.get(target, prop, target);
              return typeof v === "function" ? v.bind(target) : v;
            },
          });
        },
      };
      const errHub = new OarSessionHub({ runtimeResolver: async () => flakyDisposeRt as never });
      t.after(() => errHub.disposeAll());
      await errHub.openSession({ sessionKey: `reuse-${mode}`, runtimeId: "scripted", cwd: dir, permissionMode: "read_only" });
      await assert.rejects(
        () => errHub.closeSession(`reuse-${mode}`),
        new RegExp(`simulated provider dispose ${mode}`),
      );
      // Allow microtasks / unhandledRejection hooks to flush before asserting.
      await sleep(25);
      assert.equal(unhandled.length, 0, `${mode}: closeSession failure must not trigger unhandledRejection`);
      assert.equal(errHub.activeSessionCount, 0);
      // Duplicate close after failed dispose must return closed: false (not re-throw a leaked closingSessions entry).
      assert.equal((await errHub.closeSession(`reuse-${mode}`)).closed, false);
      await errHub.openSession({ sessionKey: `reuse-${mode}`, runtimeId: "scripted", cwd: dir, permissionMode: "read_only" });
      assert.equal((await errHub.closeSession(`reuse-${mode}`)).closed, true);
      assert.equal(unhandled.length, 0);
    }
  } finally {
    process.off("unhandledRejection", onUnhandled);
  }
});

test("normalizeOarError maps ResumeCwdError and cwd UnsupportedOptionError reasons to distinct codes", () => {
  for (const [reason, expectedCode] of [
    ["not_listed", "oar_resume_cwd_unlisted"],
    ["listing_unavailable", "oar_resume_cwd_unverified"],
    ["cwd_unreported", "oar_resume_cwd_unverified"],
    ["other_cwd", "oar_resume_cwd_mismatch"],
  ] as const) {
    const resumeErr = Object.assign(new Error(`resume failed: ${reason}`), {
      name: "ResumeCwdError",
      reason,
    });
    assert.equal(normalizeOarError(resumeErr).code, expectedCode);

    const legacyUnsupported = Object.assign(new Error(`unsupported cwd: ${reason}`), {
      name: "UnsupportedOptionError",
      option: "cwd",
      reason,
    });
    assert.equal(normalizeOarError(legacyUnsupported).code, expectedCode);
  }
  const nonCwdUnsupported = Object.assign(new Error("unsupported sandbox"), {
    name: "UnsupportedOptionError",
    option: "sandbox",
  });
  assert.equal(normalizeOarError(nonCwdUnsupported).code, "oar_unsupported_session_option");
});

test("codexChatAnswerFromTextParts filters commentary and unknown phases from public textParts", () => {
  assert.equal(codexChatAnswerFromTextParts([]), undefined);
  assert.equal(
    codexChatAnswerFromTextParts([
      { messageId: "m1", phase: "commentary", text: "Thinking out loud." },
    ]),
    "",
  );
  assert.equal(
    codexChatAnswerFromTextParts([
      { messageId: "m1", phase: "commentary", text: "Plan." },
      { messageId: "m2", phase: "final_answer", text: "Ready." },
    ]),
    "Ready.",
  );
  assert.equal(
    codexChatAnswerFromTextParts([
      { messageId: "m1", phase: "commentary", text: "Plan." },
      { messageId: "m2", text: "Unphased final." },
    ]),
    "Unphased final.",
  );
  assert.equal(
    codexChatAnswerFromTextParts([
      { messageId: "m1", phase: "final_answer", text: "Primary answer." },
      { messageId: "m2", phase: "commentary", text: "Trailing note." },
    ]),
    "Primary answer.",
  );
  assert.equal(
    codexChatAnswerFromTextParts([
      { messageId: "m1", phase: "commentary", text: "Plan." },
      { messageId: "m2", phase: "status", text: "Noise." },
    ]),
    "",
  );
});

test("OarSessionHub passes native maxTokens to dsh and maps maxTokens refusal to oar_dsh_output_token_limit_unsupported", async (t) => {
  const cwd = await tempDir(t, "oar-dsh-max-tokens-");
  const seenOptions: Record<string, unknown>[] = [];
  const baseRuntime = scriptedRuntime({ turn() {} });
  const fakeDsh = {
    ...baseRuntime,
    id: "dsh" as const,
    execution: "process" as const,
    refusedSessionOptions: {},
    detect: async () => ({
      kind: "available" as const,
      via: "executable" as const,
      command: process.execPath,
      version: "0.2.1-rc.5",
    }),
    session: async (_installation: unknown, options: Record<string, unknown>) => {
      seenOptions.push(options);
      return baseRuntime.session(
        { kind: "available", via: "in_process", description: "fixture" } as never,
        options as never,
      );
    },
  };
  const hub = new OarSessionHub({
    runtimeResolver: async () => fakeDsh as never,
  });
  try {
    const opened = await hub.openSession({
      sessionKey: "dsh-native-budget",
      runtimeId: "dsh",
      cwd,
      maxTokens: 1024,
      permissionMode: "workspace_write",
    });
    assert.equal(opened.runtime_id, "dsh");
    assert.equal(seenOptions.length, 1);
    assert.equal(seenOptions[0]?.maxTokens, 1024);
  } finally {
    await hub.disposeAll();
  }

  const refusingDsh = {
    ...fakeDsh,
    refusedSessionOptions: { maxTokens: "DSH version lacks maxTokens" },
  };
  const refusingHub = new OarSessionHub({
    runtimeResolver: async () => refusingDsh as never,
  });
  try {
    await assert.rejects(
      refusingHub.openSession({
        sessionKey: "dsh-refused-budget",
        runtimeId: "dsh",
        cwd,
        maxTokens: 1024,
        permissionMode: "workspace_write",
      }),
      (err: unknown) =>
        (err as { code?: string }).code === "oar_dsh_output_token_limit_unsupported",
    );
  } finally {
    await refusingHub.disposeAll();
  }

  const sessionErrorDsh = {
    ...fakeDsh,
    session: async () => {
      throw Object.assign(new Error("DSH did not apply maxTokens 1024"), {
        name: "UnsupportedOptionError",
        option: "maxTokens",
      });
    },
  };
  const errorHub = new OarSessionHub({
    runtimeResolver: async () => sessionErrorDsh as never,
  });
  try {
    await assert.rejects(
      errorHub.openSession({
        sessionKey: "dsh-session-refused-budget",
        runtimeId: "dsh",
        cwd,
        maxTokens: 1024,
        permissionMode: "workspace_write",
      }),
      (err: unknown) =>
        (err as { code?: string }).code === "oar_dsh_output_token_limit_unsupported",
    );
  } finally {
    await errorHub.disposeAll();
  }
});

test("OarSessionHub emits turn_heartbeat only while a tool call or task is in-flight, never during pure model silence", async () => {
  const cwd = await mkdtemp(path.join(tmpdir(), "loopx-oar-heartbeat-"));
  const runtime = scriptedRuntime({
    id: "scripted",
    turn: async (turn) => {
      if (turn.input === "slow-tool") {
        await turn.tool("bash", "sleep", async () => {
          await sleep(110);
          return "ok";
        });
        await sleep(70);
        turn.say("tool-done");
      } else if (turn.input === "slow-task") {
        const bg = turn.task({ taskType: "agent", description: "subagent" });
        await sleep(110);
        bg.end("completed", { summary: "done" });
        await sleep(70);
        turn.say("task-done");
      } else {
        await sleep(110);
        turn.say("quiet-done");
      }
    },
  });
  const hub = new OarSessionHub({
    runtimeResolver: async () => runtime as never,
    toolHeartbeatIntervalMs: 25,
  });
  try {
    await hub.openSession({
      sessionKey: "hb-key",
      runtimeId: "scripted",
      cwd,
      permissionMode: "unrestricted_explicit",
    });

    const toolEvents: Record<string, unknown>[] = [];
    await hub.sendPrompt(
      { sessionKey: "hb-key", input: "slow-tool" },
      (ev) => {
        toolEvents.push(ev);
      },
    );
    const heartbeats = toolEvents.filter((ev) => ev.kind === "turn_heartbeat");
    assert.ok(heartbeats.length >= 2, `expected >=2 heartbeats while tool ran, got ${heartbeats.length}`);
    assert.equal(heartbeats[0]?.active_tool_calls, 1);
    const endedIdx = toolEvents.findIndex((ev) => ev.kind === "tool_call_ended");
    assert.ok(endedIdx >= 0);
    const afterEndHeartbeats = toolEvents.slice(endedIdx + 1).filter((ev) => ev.kind === "turn_heartbeat");
    assert.equal(afterEndHeartbeats.length, 0, "heartbeats must stop once tool_call_ended fires");

    const taskEvents: Record<string, unknown>[] = [];
    await hub.sendPrompt(
      { sessionKey: "hb-key", input: "slow-task" },
      (ev) => {
        taskEvents.push(ev);
      },
    );
    const taskHeartbeats = taskEvents.filter((ev) => ev.kind === "turn_heartbeat");
    assert.ok(taskHeartbeats.length >= 2, `expected >=2 heartbeats while task ran, got ${taskHeartbeats.length}`);
    assert.equal(taskHeartbeats[0]?.active_native_children, 1);
    const taskEndedIdx = taskEvents.findIndex((ev) => ev.kind === "task_ended");
    assert.ok(taskEndedIdx >= 0);
    assert.equal(
      taskEvents.slice(taskEndedIdx + 1).filter((ev) => ev.kind === "turn_heartbeat").length,
      0,
      "heartbeats must stop once task_ended fires",
    );

    const silentEvents: Record<string, unknown>[] = [];
    await hub.sendPrompt(
      { sessionKey: "hb-key", input: "pure-silence" },
      (ev) => {
        silentEvents.push(ev);
      },
    );
    assert.equal(
      silentEvents.filter((ev) => ev.kind === "turn_heartbeat").length,
      0,
      "pure model silence without active tools must not emit heartbeats",
    );
  } finally {
    await hub.disposeAll();
    await rm(cwd, { recursive: true, force: true });
  }
});
