import assert from "node:assert/strict";
import { spawn, type ChildProcess } from "node:child_process";
import { randomBytes, randomUUID } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { createConnection, type Socket } from "node:net";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const REPO_ROOT = fileURLToPath(new URL("../../", import.meta.url));
const SERVER_SCRIPT = path.join(REPO_ROOT, "loopx/control_plane/oar/session_host_server.ts");

function nodeTsFlags(): string[] {
  if (process.platform === "linux" && process.arch === "x64") {
    return ["--liftoff-only", "--no-wasm-tier-up", "--no-wasm-dynamic-tiering"];
  }
  return [];
}

interface HostLocator {
  readonly host: string;
  readonly port: number;
  readonly token: string;
  readonly pid: number;
}

async function startHostServer(dir: string): Promise<{ child: ChildProcess; locator: HostLocator }> {
  const infoPath = path.join(dir, "oar-host.json");
  const token = randomBytes(24).toString("hex");
  const fingerprint = randomBytes(16).toString("hex");
  const child = spawn(
    process.execPath,
    [
      "--no-warnings",
      "--experimental-sqlite",
      "--experimental-strip-types",
      ...nodeTsFlags(),
      SERVER_SCRIPT,
      "--info",
      infoPath,
      "--fingerprint",
      fingerprint,
    ],
    {
      cwd: os.tmpdir(),
      env: {
        ...process.env,
        LOOPX_OAR_HOST_TOKEN: token,
        LOOPX_OAR_HOST_IDLE_MS: "30000",
        LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME: "1",
        LOOPX_OAR_SESSIONS_DB: "",
        LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR: "",
      },
      stdio: ["ignore", "ignore", "pipe"],
    },
  );
  let stderr = "";
  child.stderr?.on("data", (chunk: Buffer) => {
    stderr += chunk.toString("utf8");
  });
  const deadline = Date.now() + 10_000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error(`session_host_server exited early (${child.exitCode}): ${stderr}`);
    }
    if (existsSync(infoPath)) {
      try {
        const parsed = JSON.parse(readFileSync(infoPath, "utf8")) as HostLocator;
        if (parsed.token === token && typeof parsed.port === "number") {
          return { child, locator: parsed };
        }
      } catch {
        // Locator may still be flushing.
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  child.kill("SIGKILL");
  throw new Error(`Timed out waiting for session_host_server locator: ${stderr}`);
}

class MultiplexSocketClient {
  private readonly pending = new Map<
    string,
    {
      resolve: (value: Record<string, unknown>) => void;
      reject: (error: Error) => void;
      onEvent?: (event: Record<string, unknown>) => void;
    }
  >();
  private buffer = "";

  readonly socket: Socket;
  private readonly token: string;

  constructor(socket: Socket, token: string) {
    this.socket = socket;
    this.token = token;
    socket.setNoDelay(true);
    socket.setEncoding("utf8");
    socket.on("data", (chunk: string) => {
      this.buffer += chunk;
      while (true) {
        const nl = this.buffer.indexOf("\n");
        if (nl < 0) break;
        const line = this.buffer.slice(0, nl);
        this.buffer = this.buffer.slice(nl + 1);
        if (!line.trim()) continue;
        const frame = JSON.parse(line) as Record<string, unknown>;
        const id = typeof frame.request_id === "string" ? frame.request_id : "";
        const entry = this.pending.get(id);
        if (!entry) continue;
        if (frame.stream === true) {
          entry.onEvent?.((frame.event ?? {}) as Record<string, unknown>);
          continue;
        }
        this.pending.delete(id);
        if (frame.ok === true) {
          entry.resolve((frame.result ?? {}) as Record<string, unknown>);
        } else {
          const err = (frame.error ?? {}) as Record<string, unknown>;
          const error = new Error(String(err.message ?? "OAR host error")) as Error & { code?: string };
          error.code = String(err.code ?? "oar_host_error");
          entry.reject(error);
        }
      }
    });
    socket.on("close", () => {
      for (const entry of this.pending.values()) {
        entry.reject(new Error("socket closed"));
      }
      this.pending.clear();
    });
  }

  request(
    method: string,
    params: Record<string, unknown> = {},
    options: { keepAlive?: boolean; onEvent?: (event: Record<string, unknown>) => void } = {},
  ): Promise<Record<string, unknown>> {
    const requestId = randomUUID();
    return new Promise((resolve, reject) => {
      this.pending.set(requestId, { resolve, reject, onEvent: options.onEvent });
      const payload = {
        request_id: requestId,
        token: this.token,
        method,
        params,
        keep_alive: options.keepAlive ?? true,
      };
      this.socket.write(`${JSON.stringify(payload)}\n`);
    });
  }

  rawRequest(payload: Record<string, unknown>): Promise<Record<string, unknown>> {
    const requestId = typeof payload.request_id === "string" ? payload.request_id : randomUUID();
    return new Promise((resolve, reject) => {
      this.pending.set(requestId, { resolve, reject });
      this.socket.write(`${JSON.stringify({ request_id: requestId, token: this.token, ...payload })}\n`);
    });
  }

  registerPending(requestId: string): Promise<Record<string, unknown>> {
    return new Promise((resolve, reject) => {
      this.pending.set(requestId, { resolve, reject });
    });
  }

  close(): void {
    this.socket.destroy();
  }
}

async function connectClient(locator: HostLocator): Promise<MultiplexSocketClient> {
  const socket = await new Promise<Socket>((resolve, reject) => {
    const conn = createConnection({ host: locator.host, port: locator.port });
    conn.once("connect", () => resolve(conn));
    conn.once("error", reject);
  });
  return new MultiplexSocketClient(socket, locator.token);
}

test("session_host_server multiplexes prompt_stream, telemetry, and abort on one keep-alive socket without HOL blocking", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-mux-"));
  const { child, locator } = await startHostServer(dir);
  t.after(async () => {
    try {
      const admin = await connectClient(locator);
      await admin.request("oar.shutdown", {}, { keepAlive: false }).catch(() => {});
      admin.close();
    } catch {
      // Host may already have exited.
    }
    if (child.exitCode === null) child.kill("SIGKILL");
    await rm(dir, { recursive: true, force: true });
  });

  const client = await connectClient(locator);
  t.after(() => client.close());

  const opened = await client.request("oar.open_session", {
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "workspace_write",
    scriptedTurns: [{ delayMs: 5_000, text: "never finishes before abort" }],
  });
  const sessionKey = String(opened.session_key);
  const turnId = `mux-turn-${randomUUID().slice(0, 8)}`;

  const streamedEvents: Record<string, unknown>[] = [];
  const promptPromise = client.request(
    "oar.prompt_stream",
    { sessionKey, input: "slow-turn", turn_id: turnId },
    { onEvent: (event) => streamedEvents.push(event) },
  );

  // Wait until the session is running by polling telemetry ON THE EXACT SAME SOCKET.
  let observedRunning = false;
  const deadline = Date.now() + 3_000;
  while (Date.now() < deadline) {
    const telemetry = await client.request("oar.session_telemetry", {
      session_key: sessionKey,
      status_only: true,
    });
    const status = telemetry.status as Record<string, unknown> | undefined;
    if (status?.kind === "running") {
      observedRunning = true;
      break;
    }
    await new Promise((resolve) => setTimeout(resolve, 15));
  }
  assert.equal(observedRunning, true, "telemetry must complete concurrently on the same socket while prompt_stream is active");

  // Abort ON THE EXACT SAME SOCKET while prompt_stream is still running.
  const abortStart = Date.now();
  const abortResult = await client.request("oar.abort", {
    session_key: sessionKey,
    expected_turn_id: turnId,
  });
  assert.equal((abortResult.outcome as Record<string, unknown>).kind, "accepted");
  assert.ok(Date.now() - abortStart < 1_500, "abort must not wait behind prompt_stream");

  const promptResult = await promptPromise;
  assert.equal(promptResult.kind, "interrupted");
  assert.ok(streamedEvents.length >= 1, "stream events should arrive before terminal frame");

  await client.request("oar.close_session", { session_key: sessionKey });
});

test("a saturated Workbench socket can abort and close its owned sessions behind excess work", { timeout: 15_000 }, async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-mux-full-"));
  const { child, locator } = await startHostServer(dir);
  const client = await connectClient(locator);
  t.after(async () => {
    client.close();
    child.kill("SIGKILL");
    await rm(dir, { recursive: true, force: true });
  });

  const sessions = await Promise.all(Array.from({ length: 64 }, () => client.request("oar.open_session", {
    runtimeId: "scripted", cwd: dir, permissionMode: "unrestricted_explicit", workbenchEnvironment: true, env: {},
    scriptedTurns: [{ delayMs: 20_000, text: "slow turn" }],
  })));
  const prompts = sessions.map(({ session_key }) =>
    client.request("oar.prompt_stream", { session_key, input: "wait" }));
  // The remaining prompts settle on teardown. Observe them before closing the socket.
  void Promise.allSettled(prompts);
  await assert.rejects(client.request("oar.health"), { code: "oar_host_busy" });
  const aborted = await client.request("oar.abort", { session_key: sessions[0]!.session_key });
  assert.equal((aborted.outcome as Record<string, unknown>).kind, "accepted");
  assert.equal((await prompts[0]!).kind, "interrupted");
  assert.equal((await client.request("oar.health")).ok, true);

  // One frame burst fills the reserved control slots before the pending native
  // disposals resolve. Every owned handle must still be released.
  client.socket.cork();
  const closing = sessions.map(({ session_key }) => client.request("oar.close_session", { session_key }));
  client.socket.uncork();
  assert.ok((await Promise.all(closing)).every(result => result.closed === true));
  assert.equal((await client.request("oar.list_sessions")).active_sessions, 0);
});

test("session_host_server supports multiple Workbench-owned sessions on one multiplexed socket and disposes only them on disconnect", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-mux-wb-"));
  const { child, locator } = await startHostServer(dir);
  t.after(async () => {
    try {
      const admin = await connectClient(locator);
      await admin.request("oar.shutdown", {}, { keepAlive: false }).catch(() => {});
      admin.close();
    } catch {
      // Host may already have exited.
    }
    if (child.exitCode === null) child.kill("SIGKILL");
    await rm(dir, { recursive: true, force: true });
  });

  const coreClient = await connectClient(locator);
  const wbClient = await connectClient(locator);
  t.after(() => {
    coreClient.close();
    wbClient.close();
  });

  // Open an independent Core session first.
  const coreOpened = await coreClient.request("oar.open_session", {
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "workspace_write",
    scriptedTurns: [{ text: "core-still-alive" }],
  });
  const coreKey = String(coreOpened.session_key);

  // Open TWO Workbench-owned sessions on the SAME keep-alive socket.
  const wb1 = await wbClient.request("oar.open_session", {
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "unrestricted_explicit",
    workbenchEnvironment: true,
    env: {},
    scriptedTurns: [{ delayMs: 80, text: "answer-from-wb-1" }],
  });
  const wb2 = await wbClient.request("oar.open_session", {
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "unrestricted_explicit",
    workbenchEnvironment: true,
    env: {},
    scriptedTurns: [{ delayMs: 40, text: "answer-from-wb-2" }],
  });
  const wbKey1 = String(wb1.session_key);
  const wbKey2 = String(wb2.session_key);
  assert.notEqual(wbKey1, wbKey2);

  // Run concurrent prompt_stream requests for both Workbench sessions on the single socket.
  const events1: Record<string, unknown>[] = [];
  const events2: Record<string, unknown>[] = [];
  const [res1, res2] = await Promise.all([
    wbClient.request(
      "oar.prompt_stream",
      { sessionKey: wbKey1, input: "prompt-1" },
      { onEvent: (event) => events1.push(event) },
    ),
    wbClient.request(
      "oar.prompt_stream",
      { sessionKey: wbKey2, input: "prompt-2" },
      { onEvent: (event) => events2.push(event) },
    ),
  ]);
  assert.equal(res1.text, "answer-from-wb-1");
  assert.equal(res2.text, "answer-from-wb-2");
  assert.ok(events1.some((e) => e.kind === "text_delta" && e.text === "answer-from-wb-1"));
  assert.ok(events2.some((e) => e.kind === "text_delta" && e.text === "answer-from-wb-2"));
  assert.ok(!events1.some((e) => e.text === "answer-from-wb-2"), "stream events must stay isolated per request_id");

  // Explicitly closing wb1 keeps wb2 alive.
  await wbClient.request("oar.close_session", { session_key: wbKey1 });
  const afterClose1 = await coreClient.request("oar.list_sessions");
  assert.equal(afterClose1.active_sessions, 2);

  // Disconnecting the Workbench socket automatically disposes remaining wb2 while preserving coreKey.
  wbClient.close();
  const waitDeadline = Date.now() + 3_000;
  let activeSessions = 2;
  while (Date.now() < waitDeadline) {
    const listed = await coreClient.request("oar.list_sessions");
    activeSessions = Number(listed.active_sessions);
    if (activeSessions === 1) break;
    await new Promise((resolve) => setTimeout(resolve, 25));
  }
  assert.equal(activeSessions, 1, "disconnecting Workbench socket must dispose all Workbench-owned sessions");

  // Core session still runs cleanly on the shared host.
  const corePrompt = await coreClient.request("oar.prompt", {
    sessionKey: coreKey,
    input: "verify-core",
  });
  assert.equal(corePrompt.text, "core-still-alive");
  await coreClient.request("oar.close_session", { session_key: coreKey });
});

test("session_host_server drains concurrent in-flight requests before closing on keep_alive=false", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-mux-drain-"));
  const { child, locator } = await startHostServer(dir);
  t.after(async () => {
    try {
      const admin = await connectClient(locator);
      await admin.request("oar.shutdown", {}, { keepAlive: false }).catch(() => {});
      admin.close();
    } catch {
      // Host may already have exited.
    }
    if (child.exitCode === null) child.kill("SIGKILL");
    await rm(dir, { recursive: true, force: true });
  });

  const client = await connectClient(locator);
  t.after(() => client.close());

  const opened = await client.request("oar.open_session", {
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "workspace_write",
    scriptedTurns: [{ delayMs: 120, text: "drained-ok" }],
  });
  const sessionKey = String(opened.session_key);

  const slowPrompt = client.request("oar.prompt_stream", { sessionKey, input: "wait-for-drain" });
  const nonKeepAliveHealth = client.request("oar.health", {}, { keepAlive: false });

  const [healthResult, promptResult] = await Promise.all([nonKeepAliveHealth, slowPrompt]);
  assert.equal(healthResult.ok, true);
  assert.equal(promptResult.text, "drained-ok");

  // Cleanup via a fresh socket since the previous one closed after draining.
  const cleanup = await connectClient(locator);
  await cleanup.request("oar.close_session", { session_key: sessionKey });
  cleanup.close();
});

test("multiplexed socket invariant matrix preserves oar.abort and live Workbench sessions across prompt saturation, owned closes, and early-failing keep_alive frames", {
  timeout: 30_000,
}, async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-mux-matrix-"));
  const { child, locator } = await startHostServer(dir);
  const client = await connectClient(locator);
  t.after(async () => {
    client.close();
    if (child.exitCode === null) child.kill("SIGKILL");
    await rm(dir, { recursive: true, force: true });
  });

  const matrix = [
    { promptCount: 0, closeCount: 0 },
    { promptCount: 32, closeCount: 8 },
    { promptCount: 64, closeCount: 0 },
    { promptCount: 64, closeCount: 8 },
    { promptCount: 64, closeCount: 16 },
  ] as const;

  const survivorOpened = await client.request("oar.open_session", {
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "unrestricted_explicit",
    workbenchEnvironment: true,
    env: {},
    scriptedTurns: matrix.map((_, idx) => ({ text: `survivor-turn-${idx}` })),
  });
  const survivorKey = String(survivorOpened.session_key);

  for (const [cellIdx, { promptCount, closeCount }] of matrix.entries()) {
    const promptSessions = await Promise.all(
      Array.from({ length: promptCount }, () =>
        client.request("oar.open_session", {
          runtimeId: "scripted",
          cwd: dir,
          permissionMode: "unrestricted_explicit",
          workbenchEnvironment: true,
          env: {},
          scriptedTurns: [{ delayMs: 20_000, text: "slow-matrix-turn" }],
        }),
      ),
    );
    const closeSessions = await Promise.all(
      Array.from({ length: closeCount }, () =>
        client.request("oar.open_session", {
          runtimeId: "scripted",
          cwd: dir,
          permissionMode: "unrestricted_explicit",
          workbenchEnvironment: true,
          env: {},
          scriptedTurns: [{ text: "idle-owned-session" }],
        }),
      ),
    );

    const promptPromises = promptSessions.map(({ session_key }) =>
      client.request("oar.prompt_stream", { session_key, input: "hold-slot" }),
    );
    void Promise.allSettled(promptPromises);

    if (promptCount === 64) {
      // Confirm normal slots are truly saturated before testing control-slot invariants.
      await assert.rejects(client.request("oar.health"), { code: "oar_host_busy" });
    }

    if (promptCount === 64 && closeCount === 0) {
      // Regression: whitespace-padded session_key and duplicate close_session must NEVER bypass
      // budget.active infinitely (only exact owned handle detaches once).
      const paddedTarget = await client.request("oar.open_session", {
        runtimeId: "scripted",
        cwd: dir,
        permissionMode: "unrestricted_explicit",
        workbenchEnvironment: true,
        env: {},
        scriptedTurns: [{ text: "padded-target" }],
      }).catch(() => null);
      assert.equal(paddedTarget, null, "open_session must be rejected while saturated");

      // Burst 20 whitespace-padded closes against live survivorKey: none may match releasingOwnedSession,
      // so requests beyond the 8 reserved control slots must be rejected with oar_host_busy and
      // survivorKey must remain attached.
      client.socket.cork();
      const paddedBurst = Array.from({ length: 20 }, () =>
        client.request("oar.close_session", { session_key: ` ${survivorKey} ` }),
      );
      client.socket.uncork();
      const paddedSettled = await Promise.allSettled(paddedBurst);
      const paddedBusy = paddedSettled.filter(
        (entry) => entry.status === "rejected" && (entry.reason as { code?: string }).code === "oar_host_busy",
      );
      assert.ok(paddedBusy.length >= 1, "whitespace-padded close_session must not bypass reserved control budget");
      const stillAlive = await client.request("oar.session_telemetry", {
        session_key: survivorKey,
        status_only: true,
      }).catch((err: { code?: string }) => err);
      // Telemetry is a normal method so at 64 saturation it gets oar_host_busy; confirm via duplicate exact close below.
      assert.equal((stillAlive as { code?: string }).code, "oar_host_busy");

      // Burst 20 identical exact closes for ONE owned prompt session: only the first call may bypass
      // and detach; duplicates beyond the 8 reserved control slots must fail with oar_host_busy.
      const dupTargetKey = String(promptSessions[0]!.session_key);
      client.socket.cork();
      const dupBurst = Array.from({ length: 20 }, () =>
        client.request("oar.close_session", { session_key: dupTargetKey }),
      );
      client.socket.uncork();
      const dupSettled = await Promise.allSettled(dupBurst);
      const dupClosedTrue = dupSettled.filter(
        (entry) => entry.status === "fulfilled" && entry.value.closed === true,
      );
      const dupBusy = dupSettled.filter(
        (entry) => entry.status === "rejected" && (entry.reason as { code?: string }).code === "oar_host_busy",
      );
      assert.equal(dupClosedTrue.length, 1, "owned session must detach and close exactly once");
      assert.ok(dupBusy.length >= 1, "duplicate close_session after detach must respect reserved control budget");

      // Re-open 1 prompt session to restore full 64-slot saturation for the remainder of cell(64, 0).
      await Promise.allSettled([promptPromises[0]!]);
      const replacement = await client.request("oar.open_session", {
        runtimeId: "scripted",
        cwd: dir,
        permissionMode: "unrestricted_explicit",
        workbenchEnvironment: true,
        env: {},
        scriptedTurns: [{ delayMs: 20_000, text: "slow-matrix-turn-replacement" }],
      });
      promptSessions[0] = replacement;
      promptPromises[0] = client.request("oar.prompt_stream", {
        session_key: replacement.session_key,
        input: "hold-slot",
      });
      void Promise.allSettled([promptPromises[0]!]);
      await assert.rejects(client.request("oar.health"), { code: "oar_host_busy" });
    }

    const abortCount = Math.min(promptCount, 8);
    const malformedPayloads: Array<{ payload: Record<string, unknown>; expectedCode: string }> = [
      { payload: { method: "", params: {}, keep_alive: true }, expectedCode: "invalid_request" },
      { payload: { method: "   ", params: {}, keep_alive: true }, expectedCode: "invalid_request" },
      { payload: { method: 123, params: {}, keep_alive: true }, expectedCode: "invalid_request" },
      { payload: { params: {}, keep_alive: true }, expectedCode: "invalid_request" },
      {
        payload: { method: "oar.no_such_method", params: {}, keep_alive: true },
        expectedCode: promptCount === 64 ? "oar_host_busy" : "unknown_method",
      },
    ];

    client.socket.cork();
    const closePromises = closeSessions.map(({ session_key }) =>
      client.request("oar.close_session", { session_key }),
    );
    const malformedPromises = malformedPayloads.map(({ payload }) => client.rawRequest(payload));
    const abortPromises = promptSessions.slice(0, abortCount).map(({ session_key }) =>
      client.request("oar.abort", { session_key }),
    );
    client.socket.uncork();

    const [closeResults, malformedSettled, abortResults] = await Promise.all([
      Promise.all(closePromises),
      Promise.allSettled(malformedPromises),
      Promise.all(abortPromises),
    ]);

    assert.ok(
      closeResults.every((res) => res.closed === true),
      `cell(${promptCount},${closeCount}): every owned close_session must succeed`,
    );
    for (let i = 0; i < malformedPayloads.length; i += 1) {
      const outcome = malformedSettled[i]!;
      assert.equal(outcome.status, "rejected", `cell(${promptCount},${closeCount}): malformed frame #${i} must reject`);
      assert.equal(
        (outcome.reason as { code?: string }).code,
        malformedPayloads[i]!.expectedCode,
        `cell(${promptCount},${closeCount}): malformed frame #${i} must return correlated error without closing socket`,
      );
    }
    assert.ok(
      abortResults.every((res) => (res.outcome as Record<string, unknown>).kind === "accepted"),
      `cell(${promptCount},${closeCount}): oar.abort must never get oar_host_busy behind owned closes`,
    );
    for (let i = 0; i < abortCount; i += 1) {
      assert.equal((await promptPromises[i]!).kind, "interrupted");
    }

    // Release all prompt sessions for this matrix cell.
    if (promptSessions.length > 0) {
      client.socket.cork();
      const releasePrompts = promptSessions.map(({ session_key }) =>
        client.request("oar.close_session", { session_key }),
      );
      client.socket.uncork();
      assert.ok((await Promise.all(releasePrompts)).every((res) => res.closed === true));
      await Promise.allSettled(promptPromises);
    }

    // Unrelated live Workbench session must survive every cell intact on the same socket.
    const survivorTelemetry = await client.request("oar.session_telemetry", {
      session_key: survivorKey,
      status_only: true,
    });
    assert.equal((survivorTelemetry.status as Record<string, unknown>).kind, "idle");
    const survivorReply = await client.request("oar.prompt_stream", {
      sessionKey: survivorKey,
      input: `ping-${cellIdx}`,
    });
    assert.equal(survivorReply.text, `survivor-turn-${cellIdx}`);
  }

  await client.request("oar.close_session", { session_key: survivorKey });
  assert.equal((await client.request("oar.list_sessions")).active_sessions, 0);
});

function buildExactByteHealthFrame(requestId: string, token: string, targetBytes: number): string {
  const base = JSON.stringify({
    request_id: requestId,
    token,
    method: "oar.health",
    params: { pad: "" },
    keep_alive: true,
  });
  const padLen = targetBytes - Buffer.byteLength(base, "utf8");
  assert.ok(padLen >= 0, `targetBytes ${targetBytes} smaller than base frame ${Buffer.byteLength(base, "utf8")}`);
  const frame = JSON.stringify({
    request_id: requestId,
    token,
    method: "oar.health",
    params: { pad: "x".repeat(padLen) },
    keep_alive: true,
  });
  assert.equal(Buffer.byteLength(frame, "utf8"), targetBytes);
  return frame;
}

test("multiplexed socket framing matrix accepts unaligned multi-line valid near-8MB bursts and still rejects oversized single lines", {
  timeout: 20_000,
}, async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "loopx-oar-mux-frame-"));
  const { child, locator } = await startHostServer(dir);
  const client = await connectClient(locator);
  t.after(async () => {
    client.close();
    if (child.exitCode === null) child.kill("SIGKILL");
    await rm(dir, { recursive: true, force: true });
  });

  const survivorOpened = await client.request("oar.open_session", {
    runtimeId: "scripted",
    cwd: dir,
    permissionMode: "unrestricted_explicit",
    workbenchEnvironment: true,
    env: {},
    scriptedTurns: [{ text: "survivor-after-bursts" }],
  });
  const survivorKey = String(survivorOpened.session_key);
  const MAX_REQUEST_BYTES = 8 * 1024 * 1024;

  // Case 1: Unaligned 8,380,112 B frame + 16,384 B frame sharing final TCP chunk (> 8 MiB combined).
  {
    const id1 = randomUUID();
    const id2 = randomUUID();
    const frame1 = buildExactByteHealthFrame(id1, locator.token, 8_380_112);
    const frame2 = buildExactByteHealthFrame(id2, locator.token, 16_384);
    const p1 = client.registerPending(id1);
    const p2 = client.registerPending(id2);
    client.socket.write(frame1.slice(0, 8_380_000));
    await new Promise((resolve) => setTimeout(resolve, 15));
    client.socket.write(`${frame1.slice(8_380_000)}\n${frame2}\n`);
    const [r1, r2] = await Promise.all([p1, p2]);
    assert.equal(r1.ok, true);
    assert.equal(r2.ok, true);
  }

  // Case 2: Two valid 5 MiB frames (~10 MiB combined > 8 MiB) in one burst.
  {
    const id1 = randomUUID();
    const id2 = randomUUID();
    const frame1 = buildExactByteHealthFrame(id1, locator.token, 5 * 1024 * 1024);
    const frame2 = buildExactByteHealthFrame(id2, locator.token, 5 * 1024 * 1024);
    const p1 = client.registerPending(id1);
    const p2 = client.registerPending(id2);
    client.socket.write(`${frame1}\n${frame2}\n`);
    const [r1, r2] = await Promise.all([p1, p2]);
    assert.equal(r1.ok, true);
    assert.equal(r2.ok, true);
  }

  // Case 3: Valid 8,380,112 B frame + "\n" + unterminated 16 KB prefix of frame 2 in one chunk, then tail + "\n".
  {
    const id1 = randomUUID();
    const id2 = randomUUID();
    const frame1 = buildExactByteHealthFrame(id1, locator.token, 8_380_112);
    const frame2 = buildExactByteHealthFrame(id2, locator.token, 32_768);
    const p1 = client.registerPending(id1);
    const p2 = client.registerPending(id2);
    client.socket.write(`${frame1}\n${frame2.slice(0, 16_384)}`);
    await new Promise((resolve) => setTimeout(resolve, 15));
    client.socket.write(`${frame2.slice(16_384)}\n`);
    const [r1, r2] = await Promise.all([p1, p2]);
    assert.equal(r1.ok, true);
    assert.equal(r2.ok, true);
  }

  // Case 4: Exact MAX_REQUEST_BYTES frame followed by second valid frame.
  {
    const id1 = randomUUID();
    const id2 = randomUUID();
    const frame1 = buildExactByteHealthFrame(id1, locator.token, MAX_REQUEST_BYTES);
    const frame2 = buildExactByteHealthFrame(id2, locator.token, 16_384);
    const p1 = client.registerPending(id1);
    const p2 = client.registerPending(id2);
    client.socket.write(`${frame1}\n${frame2}\n`);
    const [r1, r2] = await Promise.all([p1, p2]);
    assert.equal(r1.ok, true);
    assert.equal(r2.ok, true);
  }

  // Case 5: Oversized single lines (both unterminated and newline-terminated) are still rejected with request_too_large.
  for (const terminated of [false, true]) {
    const oversizedReply = await new Promise<Record<string, unknown>>((resolve, reject) => {
      const sock = createConnection({ host: locator.host, port: locator.port });
      sock.setEncoding("utf8");
      let raw = "";
      sock.on("error", reject);
      sock.on("connect", () => {
        const payload = terminated
          ? `${buildExactByteHealthFrame(randomUUID(), locator.token, MAX_REQUEST_BYTES + 64)}\n`
          : "a".repeat(MAX_REQUEST_BYTES + 64);
        sock.write(payload);
      });
      sock.on("data", (chunk: string) => {
        raw += chunk;
      });
      sock.on("end", () => {
        try {
          resolve(JSON.parse(raw.trim()) as Record<string, unknown>);
        } catch (error) {
          reject(error);
        }
      });
    });
    assert.equal(oversizedReply.ok, false);
    assert.equal((oversizedReply.error as Record<string, unknown>).code, "request_too_large");
  }

  // Live Workbench session on the multiplexed socket survived every burst and peer rejection intact.
  const survivorResult = await client.request("oar.prompt_stream", {
    sessionKey: survivorKey,
    input: "still-alive",
  });
  assert.equal(survivorResult.text, "survivor-after-bursts");
  await client.request("oar.close_session", { session_key: survivorKey });
});

test("session_host_server rejects pipelined frames after unauthorized/keep_alive=false/shutdown and closes half-open peers", async (t) => {
  const dir = await mkdtemp(path.join(os.tmpdir(), "oar-host-pipeline-"));
  const host = await startHostServer(dir);
  t.after(async () => {
    if (host.child.exitCode === null && host.child.signalCode === null) host.child.kill("SIGKILL");
    await rm(dir, { recursive: true, force: true });
  });
  const locator = host.locator;

  // 1. Pipelined request after unauthorized in the SAME TCP chunk must NOT execute.
  const badChunkReplies = await new Promise<Array<Record<string, unknown>>>((resolve, reject) => {
    const sock = createConnection({ host: locator.host, port: locator.port });
    sock.setEncoding("utf8");
    let raw = "";
    sock.on("error", reject);
    sock.on("connect", () => {
      const f1 = JSON.stringify({ request_id: "bad-1", token: "wrong-token", method: "oar.health", params: {}, keep_alive: true });
      const f2 = JSON.stringify({
        request_id: "smuggled-1",
        token: locator.token,
        method: "oar.open_session",
        params: { runtimeId: "scripted", cwd: dir, permissionMode: "read_only", sessionKey: "smuggled-unauth" },
        keep_alive: true,
      });
      sock.write(`${f1}\n${f2}\n`);
    });
    sock.on("data", (chunk: string) => { raw += chunk; });
    sock.on("end", () => {
      const frames = raw.split("\n").filter(Boolean).map((line) => JSON.parse(line) as Record<string, unknown>);
      resolve(frames);
    });
  });
  assert.equal(badChunkReplies.length, 1, "pipelined frame after unauthorized must not run");
  assert.equal(badChunkReplies[0]?.request_id, "bad-1");
  assert.equal((badChunkReplies[0]?.error as Record<string, unknown>)?.code, "unauthorized");

  // 2. Pipelined request after keep_alive=false in the SAME TCP chunk must NOT execute.
  const noKeepAliveReplies = await new Promise<Array<Record<string, unknown>>>((resolve, reject) => {
    const sock = createConnection({ host: locator.host, port: locator.port });
    sock.setEncoding("utf8");
    let raw = "";
    sock.on("error", reject);
    sock.on("connect", () => {
      const f1 = JSON.stringify({ request_id: "oneshot-1", token: locator.token, method: "oar.health", params: {}, keep_alive: false });
      const f2 = JSON.stringify({
        request_id: "smuggled-2",
        token: locator.token,
        method: "oar.open_session",
        params: { runtimeId: "scripted", cwd: dir, permissionMode: "read_only", sessionKey: "smuggled-oneshot" },
        keep_alive: true,
      });
      sock.write(`${f1}\n${f2}\n`);
    });
    sock.on("data", (chunk: string) => { raw += chunk; });
    sock.on("end", () => {
      const frames = raw.split("\n").filter(Boolean).map((line) => JSON.parse(line) as Record<string, unknown>);
      resolve(frames);
    });
  });
  assert.equal(noKeepAliveReplies.length, 1, "pipelined frame after keep_alive=false must not run");
  assert.equal(noKeepAliveReplies[0]?.request_id, "oneshot-1");
  assert.equal(noKeepAliveReplies[0]?.ok, true);

  // Confirm neither smuggled session was opened.
  const client = await connectClient(locator);
  try {
    assert.equal((await client.request("oar.list_sessions")).active_sessions, 0);
  } finally {
    client.close();
  }

  // 3. Saturated socket rejecting oar.shutdown with oar_host_busy must NOT set global shutdownRequested,
  //    so sibling sockets remain healthy and can cleanly shut down the host afterward.
  const satClient = await connectClient(locator);
  try {
    const satSessions = await Promise.all(
      Array.from({ length: 64 }, () =>
        satClient.request("oar.open_session", {
          runtimeId: "scripted",
          cwd: dir,
          permissionMode: "unrestricted_explicit",
          workbenchEnvironment: true,
          env: {},
          scriptedTurns: [{ delayMs: 20_000, text: "sat-turn" }],
        }),
      ),
    );
    const satPrompts = satSessions.map(({ session_key }) =>
      satClient.request("oar.prompt_stream", { session_key, input: "hold" }),
    );
    void Promise.allSettled(satPrompts);
    await assert.rejects(satClient.request("oar.health"), { code: "oar_host_busy" });

    // Fill all 8 reserved control slots + send oar.shutdown in one corked burst.
    satClient.socket.cork();
    const controlFillers = Array.from({ length: 8 }, (_, idx) =>
      satClient.request("oar.close_session", { session_key: `non-owned-filler-${idx}` }),
    );
    const busyShutdownCheck = assert.rejects(
      satClient.rawRequest({ method: "oar.shutdown", params: {}, keep_alive: false }),
      { code: "oar_host_busy" },
    );
    satClient.socket.uncork();
    await Promise.all([Promise.allSettled(controlFillers), busyShutdownCheck]);
  } finally {
    satClient.close();
  }

  // Host must STILL be alive and serving fresh sockets (shutdownRequested stayed false on busy rejection).
  const probeClient = await connectClient(locator);
  try {
    assert.equal((await probeClient.request("oar.health")).ok, true, "rejected oar.shutdown must not brick host");
  } finally {
    probeClient.close();
  }

  // 4. Half-open peer sending oar.shutdown WITHOUT closing its own write half must NOT hang host shutdown.
  const halfOpen = createConnection({ host: locator.host, port: locator.port });
  halfOpen.setEncoding("utf8");
  t.after(() => halfOpen.destroy());
  await new Promise<void>((resolve, reject) => {
    let raw = "";
    halfOpen.once("error", reject);
    halfOpen.once("connect", () => {
      halfOpen.write(
        `${JSON.stringify({ request_id: "sd-1", token: locator.token, method: "oar.shutdown", params: {}, keep_alive: false })}\n` +
        `${JSON.stringify({ request_id: "smuggled-sd", token: locator.token, method: "oar.health", params: {}, keep_alive: false })}\n`,
      );
    });
    halfOpen.on("data", (chunk: string) => {
      raw += chunk;
      if (raw.includes("\n")) resolve();
    });
  });
  // Intentionally do NOT call halfOpen.end() — the server's drain force-close guard must still let the process exit!
  if (host.child.exitCode === null && host.child.signalCode === null) {
    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("session_host_server hung on half-open shutdown peer")), 8_000);
      host.child.once("exit", () => {
        clearTimeout(timer);
        resolve();
      });
    });
  }
  assert.equal(host.child.exitCode, 0);
});
