import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createConnection } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import test from "node:test";
import { setTimeout as delay } from "node:timers/promises";

const REPO_ROOT = resolve(import.meta.dirname, "../..");
const SERVER_PATH = join(REPO_ROOT, "loopx/control_plane/effect_runtime_server.ts");

interface RuntimeLocator {
  host: string;
  port: number;
  token: string;
}

async function waitForLocator(infoPath: string, timeoutMs = 10_000): Promise<RuntimeLocator> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      return JSON.parse(readFileSync(infoPath, "utf8")) as RuntimeLocator;
    } catch {
      await delay(25);
    }
  }
  throw new Error(`timed out waiting for runtime locator ${infoPath}`);
}

function createLineReader(socket: ReturnType<typeof createConnection>): () => Promise<Record<string, unknown>> {
  let buffered = "";
  const lines: string[] = [];
  const waiters: Array<(line: string) => void> = [];
  socket.setEncoding("utf8");
  socket.on("data", (chunk: string) => {
    buffered += chunk;
    while (true) {
      const nl = buffered.indexOf("\n");
      if (nl < 0) break;
      const line = buffered.slice(0, nl);
      buffered = buffered.slice(nl + 1);
      const waiter = waiters.shift();
      if (waiter) waiter(line);
      else lines.push(line);
    }
  });
  return async () => {
    const line = lines.shift() ?? await new Promise<string>((resolveLine, rejectLine) => {
      const onError = (err: Error): void => { rejectLine(err); };
      const onClose = (): void => { rejectLine(new Error("socket closed before response line")); };
      socket.once("error", onError);
      socket.once("close", onClose);
      waiters.push((value) => {
        socket.removeListener("error", onError);
        socket.removeListener("close", onClose);
        resolveLine(value);
      });
    });
    return JSON.parse(line) as Record<string, unknown>;
  };
}

test("effect_runtime_server serves multiple keep_alive requests on one socket and drains cleanly on shutdown", async () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-keepalive-test-"));
  const infoPath = join(dir, "runtime.json");
  const token = "keepalive-test-token";
  const child = spawn(
    process.execPath,
    ["--no-warnings", "--experimental-strip-types", SERVER_PATH, "--info", infoPath, "--fingerprint", "test-keepalive-fp"],
    {
      env: { ...process.env, LOOPX_EFFECT_RUNTIME_TOKEN: token, LOOPX_EFFECT_RUNTIME_IDLE_MS: "30000" },
      stdio: ["ignore", "ignore", "pipe"],
    },
  );
  const exited = new Promise<number | null>((resolveExit) => {
    child.once("exit", (code) => resolveExit(code));
  });
  try {
    const info = await waitForLocator(infoPath);

    // Persistent connection handles repeated requests without closing.
    const persistent = createConnection({ host: info.host, port: info.port });
    const nextLine = createLineReader(persistent);
    for (let i = 1; i <= 5; i += 1) {
      persistent.write(`${JSON.stringify({
        schema_version: "loopx_effect_runtime_request_v0",
        token,
        request_id: `ka-${i}`,
        method: "runtime.ping",
        params: {},
        keep_alive: true,
      })}\n`);
      const response = await nextLine();
      assert.equal(response.ok, true);
      assert.equal(response.request_id, `ka-${i}`);
    }

    // Legacy one-shot request (no keep_alive) still receives immediate EOF.
    const oneShotClosed = await new Promise<boolean>((resolveClosed, rejectClosed) => {
      const sock = createConnection({ host: info.host, port: info.port });
      let data = "";
      sock.setEncoding("utf8");
      sock.on("data", (chunk: string) => { data += chunk; });
      sock.on("error", rejectClosed);
      sock.on("end", () => {
        const parsed = JSON.parse(data.trim()) as Record<string, unknown>;
        assert.equal(parsed.ok, true);
        assert.equal(parsed.request_id, "oneshot-1");
        resolveClosed(true);
      });
      sock.write(`${JSON.stringify({
        schema_version: "loopx_effect_runtime_request_v0",
        token,
        request_id: "oneshot-1",
        method: "runtime.ping",
        params: {},
      })}\n`);
    });
    assert.equal(oneShotClosed, true);

    // Unauthenticated request with keep_alive: true still closes immediately.
    const badAuthClosed = await new Promise<boolean>((resolveClosed, rejectClosed) => {
      const sock = createConnection({ host: info.host, port: info.port });
      let data = "";
      sock.setEncoding("utf8");
      sock.on("data", (chunk: string) => { data += chunk; });
      sock.on("error", rejectClosed);
      sock.on("end", () => {
        const parsed = JSON.parse(data.trim()) as Record<string, unknown>;
        assert.equal(parsed.ok, false);
        resolveClosed(true);
      });
      sock.write(`${JSON.stringify({
        schema_version: "loopx_effect_runtime_request_v0",
        token: "wrong-token",
        request_id: "bad-auth",
        method: "runtime.ping",
        params: {},
        keep_alive: true,
      })}\n`);
    });
    assert.equal(badAuthClosed, true);

    // Leaving `persistent` idle and open must NOT wedge runtime.shutdown.
    const shutdownReply = await new Promise<Record<string, unknown>>((resolveReply, rejectReply) => {
      const sock = createConnection({ host: info.host, port: info.port });
      let data = "";
      sock.setEncoding("utf8");
      sock.on("data", (chunk: string) => { data += chunk; });
      sock.on("error", rejectReply);
      sock.on("end", () => resolveReply(JSON.parse(data.trim()) as Record<string, unknown>));
      sock.write(`${JSON.stringify({
        schema_version: "loopx_effect_runtime_request_v0",
        token,
        request_id: "stop-1",
        method: "runtime.shutdown",
        params: {},
      })}\n`);
    });
    assert.equal(shutdownReply.ok, true);

    const exitCode = await Promise.race([
      exited,
      delay(5_000).then(() => { throw new Error("server wedged on idle keep-alive socket"); }),
    ]);
    assert.equal(exitCode, 0);
    persistent.destroy();
  } finally {
    if (child.exitCode === null) child.kill("SIGKILL");
    rmSync(dir, { recursive: true, force: true });
  }
});

for (const keepAlive of [false, true]) {
  test(`shutdown drains a buffered response (keep_alive=${keepAlive})`, { timeout: 15_000 }, async () => {
    const dir = mkdtempSync(join(tmpdir(), "loopx-response-drain-test-"));
    const infoPath = join(dir, "runtime.json");
    const token = "response-drain-test-token";
    const child = spawn(process.execPath,
      ["--no-warnings", "--experimental-strip-types", SERVER_PATH, "--info", infoPath, "--fingerprint", "drain-test"],
      {
        env: { ...process.env, LOOPX_EFFECT_RUNTIME_TOKEN: token, LOOPX_EFFECT_RUNTIME_IDLE_MS: "30000" },
        stdio: ["ignore", "ignore", "pipe"],
      });
    const exited = once(child, "exit");
    let slow: ReturnType<typeof createConnection> | undefined;
    let shutdown: ReturnType<typeof createConnection> | undefined;
    try {
      const info = await waitForLocator(infoPath);
      const requestId = "r".repeat(6 * 1024 * 1024);
      // A pooled client can read the whole frame and keep its write side open.
      // Shutdown must retire the server without waiting for that client's FIN.
      slow = createConnection({ host: info.host, port: info.port, allowHalfOpen: keepAlive });
      // No data listener: leave the response queued beyond the TCP send buffer.
      const firstBytes = once(slow, "readable");
      slow.write(`${JSON.stringify({
        schema_version: "loopx_effect_runtime_request_v0", token,
        request_id: requestId, method: "runtime.ping", params: {}, keep_alive: keepAlive,
      })}\n`);
      await firstBytes;

      shutdown = createConnection({ host: info.host, port: info.port });
      const shutdownLine = createLineReader(shutdown);
      shutdown.write(`${JSON.stringify({
        schema_version: "loopx_effect_runtime_request_v0", token,
        request_id: "shutdown", method: "runtime.shutdown", params: {},
      })}\n`);
      assert.equal((await shutdownLine()).ok, true);

      const chunks: Buffer[] = [];
      const ended = once(slow, "end");
      slow.on("data", (chunk: Buffer) => chunks.push(chunk));
      slow.resume();
      await ended;
      const frame = Buffer.concat(chunks).toString("utf8");
      assert.equal(frame.endsWith("\n"), true, "shutdown truncated an accepted response");
      const response = JSON.parse(frame) as Record<string, unknown>;
      assert.equal(response.ok, true);
      assert.equal(response.request_id, requestId);
      assert.equal((await exited)[0], 0);
    } finally {
      slow?.destroy();
      shutdown?.destroy();
      if (child.exitCode === null) child.kill("SIGKILL");
      await exited;
      rmSync(dir, { recursive: true, force: true });
    }
  });
}

test("shutdown bounds delivery to a permanently stalled reader", { timeout: 15_000 }, async () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-stalled-response-test-"));
  const infoPath = join(dir, "runtime.json");
  const token = "stalled-response-test-token";
  const child = spawn(process.execPath,
    ["--no-warnings", "--experimental-strip-types", SERVER_PATH, "--info", infoPath, "--fingerprint", "stalled-test"],
    {
      env: { ...process.env, LOOPX_EFFECT_RUNTIME_TOKEN: token, LOOPX_EFFECT_RUNTIME_IDLE_MS: "500" },
      stdio: ["ignore", "ignore", "pipe"],
    });
  const exited = once(child, "exit");
  let slow: ReturnType<typeof createConnection> | undefined;
  let shutdown: ReturnType<typeof createConnection> | undefined;
  try {
    const info = await waitForLocator(infoPath);
    slow = createConnection({ host: info.host, port: info.port });
    const firstBytes = once(slow, "readable");
    slow.write(`${JSON.stringify({
      schema_version: "loopx_effect_runtime_request_v0", token,
      request_id: "r".repeat(6 * 1024 * 1024), method: "runtime.ping", params: {}, keep_alive: true,
    })}\n`);
    await firstBytes;
    shutdown = createConnection({ host: info.host, port: info.port });
    const shutdownLine = createLineReader(shutdown);
    shutdown.write(`${JSON.stringify({
      schema_version: "loopx_effect_runtime_request_v0", token,
      request_id: "shutdown", method: "runtime.shutdown", params: {},
    })}\n`);
    assert.equal((await shutdownLine()).ok, true);
    const [exitCode] = await Promise.race([
      exited,
      delay(5_000).then(() => { throw new Error("stalled response blocked shutdown"); }),
    ]);
    assert.equal(exitCode, 0);
  } finally {
    slow?.destroy();
    shutdown?.destroy();
    if (child.exitCode === null) child.kill("SIGKILL");
    await exited;
    rmSync(dir, { recursive: true, force: true });
  }
});
