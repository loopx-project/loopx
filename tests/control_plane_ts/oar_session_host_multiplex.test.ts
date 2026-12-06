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
