import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, rename, rm, symlink } from "node:fs/promises";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";

import { appendEventsBatch, eventsAfter } from "../../loopx/control_plane/chat/chat_event_store.ts";
import { strictIngressReceipt } from "../../loopx/control_plane/chat/chat_ingress_receipts_store.ts";
import {
  TsChatOarRuntime,
  executionLockPath,
  publicOarStatusOrNone,
  tryAcquireExecutionLock,
} from "../../loopx/control_plane/chat/chat_oar_runtime.ts";
import {
  acceptManagedTurn,
  createSession,
  readMessages,
  releaseActiveTurn,
  updateSession,
} from "../../loopx/control_plane/chat/chat_session_store.ts";
import {
  CHAT_EVENT_SCHEMA_VERSION,
  atomicWriteChatJson,
  chatStorePaths,
  eventPath,
  sessionPath,
} from "../../loopx/control_plane/chat/chat_store_io.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { loadTurn, updateTurn } from "../../loopx/control_plane/chat/chat_turn_store.ts";
import {
  NATIVE_CHAT_ROUTES,
  createChatHttpGateway,
} from "../../loopx/control_plane/chat/http_gateway.ts";
import { OarSessionHub } from "../../loopx/control_plane/oar/session_hub.ts";

interface RecordedUpstreamRequest {
  method: string;
  url: string;
  headers: http.IncomingHttpHeaders;
  body: string;
}

interface HttpResult {
  status: number;
  headers: http.IncomingHttpHeaders;
  body: string;
}

interface SseFrame {
  id?: string;
  event?: string;
  data?: string;
}

function parseSseFrames(raw: string): SseFrame[] {
  const frames: SseFrame[] = [];
  for (const block of raw.split("\n\n")) {
    const trimmed = block.trim();
    if (!trimmed) continue;
    const frame: SseFrame = {};
    for (const line of trimmed.split("\n")) {
      if (line.startsWith("id: ")) frame.id = line.slice(4);
      else if (line.startsWith("event: ")) frame.event = line.slice(7);
      else if (line.startsWith("data: ")) frame.data = line.slice(6);
    }
    frames.push(frame);
  }
  return frames;
}

function httpRequest(
  port: number,
  options: {
    method?: string;
    path?: string;
    headers?: Record<string, string>;
    body?: string | Record<string, unknown>;
  } = {},
): Promise<HttpResult> {
  return new Promise((resolve, reject) => {
    const headers: Record<string, string> = { ...(options.headers ?? {}) };
    let payload: string | undefined;
    if (options.body !== undefined) {
      payload = typeof options.body === "string" ? options.body : JSON.stringify(options.body);
      headers["Content-Type"] ??= "application/json";
      headers["Content-Length"] = String(Buffer.byteLength(payload, "utf8"));
    }
    const req = http.request({
      hostname: "127.0.0.1",
      port,
      method: options.method ?? "GET",
      path: options.path ?? "/",
      headers,
      agent: false,
    });
    req.once("error", reject);
    req.once("response", (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (chunk: Buffer) => chunks.push(chunk));
      res.once("end", () => {
        resolve({
          status: res.statusCode ?? 0,
          headers: res.headers,
          body: Buffer.concat(chunks).toString("utf8"),
        });
      });
      res.once("error", reject);
    });
    if (payload !== undefined) req.write(payload);
    req.end();
  });
}

function openSseStream(
  port: number,
  reqPath: string,
  headers: Record<string, string> = {},
): {
  waitHeaders: Promise<http.IncomingMessage>;
  waitFrames: (predicate: (frames: SseFrame[]) => boolean, timeoutMs?: number) => Promise<SseFrame[]>;
  close: () => void;
} {
  let req: http.ClientRequest | null = null;
  let activeRes: http.IncomingMessage | null = null;
  let buffer = "";
  const frames: SseFrame[] = [];
  const listeners = new Set<() => void>();

  const waitHeaders = new Promise<http.IncomingMessage>((resolve, reject) => {
    req = http.request({
      hostname: "127.0.0.1",
      port,
      method: "GET",
      path: reqPath,
      headers,
      agent: false,
    });
    req.once("error", reject);
    req.once("response", (res) => {
      activeRes = res;
      res.on("data", (chunk: Buffer) => {
        buffer += chunk.toString("utf8");
        while (buffer.includes("\n\n")) {
          const idx = buffer.indexOf("\n\n");
          const block = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          for (const frame of parseSseFrames(`${block}\n\n`)) {
            frames.push(frame);
          }
        }
        for (const notify of listeners) notify();
      });
      res.once("end", () => {
        for (const notify of listeners) notify();
      });
      resolve(res);
    });
    req.end();
  });

  const waitFrames = async (
    predicate: (collected: SseFrame[]) => boolean,
    timeoutMs = 5_000,
  ): Promise<SseFrame[]> => {
    await waitHeaders;
    if (predicate(frames)) return [...frames];
    return await new Promise<SseFrame[]>((resolve, reject) => {
      const timer = setTimeout(() => {
        listeners.delete(check);
        reject(new Error(`timed out waiting for SSE frames; got ${JSON.stringify(frames)}`));
      }, timeoutMs);
      timer.unref?.();
      const check = () => {
        if (predicate(frames)) {
          clearTimeout(timer);
          listeners.delete(check);
          resolve([...frames]);
        }
      };
      listeners.add(check);
    });
  };

  const close = () => {
    activeRes?.destroy();
    req?.destroy();
  };

  return { waitHeaders, waitFrames, close };
}

async function startMockUpstream(): Promise<{
  url: string;
  requests: RecordedUpstreamRequest[];
  close: () => Promise<void>;
}> {
  const requests: RecordedUpstreamRequest[] = [];
  const server = http.createServer((req, res) => {
    if (req.url === "/healthz") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true }));
      return;
    }
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer) => chunks.push(chunk));
    req.once("end", () => {
      const body = Buffer.concat(chunks).toString("utf8");
      requests.push({
        method: req.method ?? "GET",
        url: req.url ?? "/",
        headers: req.headers,
        body,
      });
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(
        JSON.stringify({
          ok: true,
          proxied_by_mock: true,
          method: req.method,
          url: req.url,
          received_body: body ? JSON.parse(body) : null,
        }),
      );
    });
  });
  await new Promise<void>((resolve) => server.listen({ host: "127.0.0.1", port: 0 }, resolve));
  const address = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${address.port}`,
    requests,
    close: () =>
      new Promise<void>((resolve, reject) => {
        server.closeAllConnections?.();
        server.close((err) => (err ? reject(err) : resolve()));
      }),
  };
}

async function withEnvAndTemp<T>(
  fn: (ctx: { root: string; workDir: string }) => Promise<T>,
): Promise<T> {
  const prevAllow = process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
  process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = "1";
  const root = await mkdtemp(path.join(tmpdir(), "loopx-gw-native-"));
  const workDir = path.join(root, "workspace");
  await mkdir(workDir, { recursive: true });
  try {
    return await fn({ root, workDir });
  } finally {
    if (prevAllow === undefined) delete process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME;
    else process.env.LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME = prevAllow;
    await rm(root, { recursive: true, force: true });
  }
}

async function listenGateway(gateway: ReturnType<typeof createChatHttpGateway>): Promise<number> {
  await new Promise<void>((resolve) =>
    gateway.server.listen({ host: "127.0.0.1", port: 0 }, resolve),
  );
  return (gateway.server.address() as AddressInfo).port;
}

test("default-off parity: without runtimeRoot or oarRuntime, only health and usage-statistics are native", async () => {
  const upstream = await startMockUpstream();
  const gateway = createChatHttpGateway({
    upstreamUrl: upstream.url,
    pythonVersion: "3.12",
  });
  try {
    assert.deepEqual(gateway.nativeRoutes, NATIVE_CHAT_ROUTES);
    const port = await listenGateway(gateway);
    const res = await httpRequest(port, { path: "/api/chat/sessions" });
    assert.equal(res.status, 200);
    assert.equal(JSON.parse(res.body).proxied_by_mock, true);
    assert.equal(upstream.requests.length, 1);
  } finally {
    await gateway.close();
    await upstream.close();
  }
});

test("native store-backed GET /api/chat/sessions filters locally and proxies special selectors", async () => {
  await withEnvAndTemp(async ({ root, workDir }) => {
    const upstream = await startMockUpstream();
    const gateway = createChatHttpGateway({
      upstreamUrl: upstream.url,
      pythonVersion: "3.12",
      runtimeRoot: root,
    });
    try {
      const port = await listenGateway(gateway);
      assert.equal(gateway.nativeRoutes.includes("/api/chat/sessions"), true);
      assert.equal(
        gateway.nativeRoutes.includes("/api/chat/sessions/:session_id/turns/:turn_id/events"),
        true,
      );

      await createSession({
        runtime_root: root,
        session_id: "sess-a",
        goal_id: "goal-alpha",
        agent_id: "opencode",
        adapter_kind: "oar_runtime",
        upstream_thread_id: "t-a",
        channel_id: "goal.goal-alpha",
      });
      await createSession({
        runtime_root: root,
        session_id: "sess-b",
        goal_id: "goal-beta",
        agent_id: "pi",
        adapter_kind: "oar_runtime",
        upstream_thread_id: "t-b",
        channel_id: "goal.goal-beta",
      });

      const allRes = await httpRequest(port, { path: "/api/chat/sessions" });
      assert.equal(allRes.status, 200);
      const allJson = JSON.parse(allRes.body) as {
        ok: boolean;
        schema_version: string;
        sessions: JsonObject[];
      };
      assert.equal(allJson.ok, true);
      assert.equal(allJson.schema_version, "loopx_chat_session_list_v1");
      assert.equal(allJson.sessions.length, 2);
      assert.equal(upstream.requests.length, 0);

      const filtered = await httpRequest(port, {
        path: "/api/chat/sessions?goal_id=goal-alpha&agent_id=opencode&channel_id=goal.goal-alpha",
      });
      assert.equal(filtered.status, 200);
      const filteredJson = JSON.parse(filtered.body) as { sessions: JsonObject[] };
      assert.deepEqual(
        filteredJson.sessions.map((s) => s.session_id),
        ["sess-a"],
      );
      assert.equal(upstream.requests.length, 0);

      // Special selectors must proxy to upstream even when empty.
      for (const selector of [
        "/api/chat/sessions?managed_agent_id=",
        "/api/chat/sessions?session_id=sess-a",
        "/api/chat/sessions?conversation_binding_id=bind-1",
      ]) {
        const proxyRes = await httpRequest(port, { path: selector });
        assert.equal(proxyRes.status, 200);
        assert.equal(JSON.parse(proxyRes.body).proxied_by_mock, true);
      }
      assert.equal(upstream.requests.length, 3);

      const healthRes = await httpRequest(port, { path: "/api/chat/gateway/health" });
      assert.equal(healthRes.status, 200);
      const health = JSON.parse(healthRes.body) as { native_routes: string[] };
      assert.equal(health.native_routes.includes("/api/chat/sessions"), true);
    } finally {
      await gateway.close();
      await upstream.close();
    }
  });
});

test("native SSE /events streams, redacts unqualified reasoning, reconnects, replays terminal, heartbeats, and falls back properly", async () => {
  await withEnvAndTemp(async ({ root, workDir }) => {
    const upstream = await startMockUpstream();
    const gateway = createChatHttpGateway({
      upstreamUrl: upstream.url,
      pythonVersion: "3.12",
      runtimeRoot: root,
      ssePollIntervalMs: 15,
      sseHeartbeatIntervalMs: 80,
    });
    try {
      const port = await listenGateway(gateway);
      const session = await createSession({
        runtime_root: root,
        session_id: "sess-sse",
        goal_id: "goal-sse",
        agent_id: "opencode",
        adapter_kind: "oar_runtime",
        upstream_thread_id: "t-sse",
      });
      const sessionId = String((session.session as JsonObject).session_id);

      // Missing turn -> 404 with 0 upstream hits.
      const missingRes = await httpRequest(port, {
        path: `/api/chat/sessions/${sessionId}/turns/missing-turn/events`,
      });
      assert.equal(missingRes.status, 404);
      assert.equal(upstream.requests.length, 0);

      // Invalid opaque id -> 400 with 0 upstream hits.
      const badIdRes = await httpRequest(port, {
        path: `/api/chat/sessions/${sessionId}/turns/%2e%2e/events`,
      });
      assert.equal(badIdRes.status, 400);
      assert.equal(upstream.requests.length, 0);

      // Live active turn streaming + unqualified reasoning redaction + heartbeat.
      const liveAccepted = await acceptManagedTurn({
        runtime_root: root,
        session_id: sessionId,
        client_turn_id: "ct-live",
        message: "stream me",
        origin: "web",
      });
      const liveTurnId = String((liveAccepted.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: sessionId,
        turn_id: liveTurnId,
        changes: { status: "running", started_at: new Date().toISOString() },
      });
      await appendEventsBatch({
        runtime_root: root,
        session_id: sessionId,
        turn_id: liveTurnId,
        events: [
          { schema_version: CHAT_EVENT_SCHEMA_VERSION, kind: "turn.started", created_at: new Date().toISOString(), payload: {} },
          {
            schema_version: CHAT_EVENT_SCHEMA_VERSION,
            kind: "agent.phase",
            created_at: new Date().toISOString(),
            payload: {
              label: "thinking",
              step: { id: "r1", kind: "reasoning", state: "completed", title: "SECRET THOUGHT" },
            },
          },
          { schema_version: CHAT_EVENT_SCHEMA_VERSION, kind: "answer.delta", created_at: new Date().toISOString(), payload: { text: "Hel" } },
        ],
      });

      const stream = openSseStream(port, `/api/chat/sessions/${sessionId}/turns/${liveTurnId}/events`);
      const resHeaders = await stream.waitHeaders;
      assert.equal(resHeaders.statusCode, 200);
      assert.equal(String(resHeaders.headers["content-type"]).startsWith("text/event-stream"), true);
      assert.equal(resHeaders.headers["x-accel-buffering"], "no");
      assert.equal(resHeaders.headers["cache-control"], "no-store");

      const firstFrames = await stream.waitFrames((fs) => fs.some((f) => f.event === "heartbeat"));
      const phaseFrame = firstFrames.find((f) => f.event === "agent.phase");
      assert.ok(phaseFrame?.data);
      const parsedPhase = JSON.parse(phaseFrame.data) as { payload: { step: { title: string } } };
      assert.equal(parsedPhase.payload.step.title, "");

      // Push terminal event while client is connected and verify live delivery.
      await appendEventsBatch({
        runtime_root: root,
        session_id: sessionId,
        turn_id: liveTurnId,
        events: [
          { schema_version: CHAT_EVENT_SCHEMA_VERSION, kind: "answer.delta", created_at: new Date().toISOString(), payload: { text: "lo" } },
          { schema_version: CHAT_EVENT_SCHEMA_VERSION, kind: "answer.final", created_at: new Date().toISOString(), payload: { response: { message: "Hello" } } },
          { schema_version: CHAT_EVENT_SCHEMA_VERSION, kind: "turn.completed", created_at: new Date().toISOString(), payload: {} },
        ],
      });
      await updateTurn({
        runtime_root: root,
        session_id: sessionId,
        turn_id: liveTurnId,
        changes: { status: "completed", completed_at: new Date().toISOString() },
      });

      const allFrames = await stream.waitFrames((fs) => fs.some((f) => f.event === "turn.completed"));
      stream.close();
      assert.deepEqual(
        allFrames.filter((f) => f.event !== "heartbeat").map((f) => f.event),
        ["turn.queued", "turn.started", "agent.phase", "answer.delta", "answer.delta", "answer.final", "turn.completed"],
      );
      assert.equal(upstream.requests.length, 0);

      // Last-Event-ID reconnect increments sse_reconnect_count and skips older events.
      const replayRes = await httpRequest(port, {
        path: `/api/chat/sessions/${sessionId}/turns/${liveTurnId}/events`,
        headers: { "Last-Event-ID": "3" },
      });
      assert.equal(replayRes.status, 200);
      const replayFrames = parseSseFrames(replayRes.body);
      assert.deepEqual(
        replayFrames.map((f) => f.event),
        ["answer.delta", "answer.delta", "answer.final", "turn.completed"],
      );
      const reloadedTurn = (await loadTurn({ runtime_root: root, session_id: sessionId, turn_id: liveTurnId })).turn as JsonObject;
      assert.equal(reloadedTurn.sse_reconnect_count, 1);

      // ?after= + ?recover=terminal replays terminal frame with replay_after.
      const recoverRes = await httpRequest(port, {
        path: `/api/chat/sessions/${sessionId}/turns/${liveTurnId}/events?after=7&recover=terminal`,
      });
      assert.equal(recoverRes.status, 200);
      const recoverFrames = parseSseFrames(recoverRes.body);
      assert.equal(recoverFrames.length, 1);
      assert.equal(recoverFrames[0].event, "turn.completed");
      assert.equal(JSON.parse(recoverFrames[0].data!).replay_after, "7");
      const reloadedTurn2 = (await loadTurn({ runtime_root: root, session_id: sessionId, turn_id: liveTurnId })).turn as JsonObject;
      assert.equal(reloadedTurn2.sse_reconnect_count, 2);
      assert.equal(upstream.requests.length, 0);

      // Release completed live turn before accepting follow-up turns on the same session.
      await releaseActiveTurn({
        runtime_root: root,
        session_id: sessionId,
        turn_id: liveTurnId,
      });

      // native_loopx turn must proxy to upstream.
      const nativeAccepted = await acceptManagedTurn({
        runtime_root: root,
        session_id: sessionId,
        client_turn_id: "ct-native-loopx",
        message: "native loopx",
        origin: "native_loopx",
        loopx_execution: true,
        loopx_request: { kind: "check" },
      });
      const nativeTurnId = String((nativeAccepted.turn as JsonObject).turn_id);
      const nativeProxyRes = await httpRequest(port, {
        path: `/api/chat/sessions/${sessionId}/turns/${nativeTurnId}/events`,
      });
      assert.equal(nativeProxyRes.status, 200);
      assert.equal(JSON.parse(nativeProxyRes.body).proxied_by_mock, true);
      assert.equal(upstream.requests.length, 1);

      await releaseActiveTurn({
        runtime_root: root,
        session_id: sessionId,
        turn_id: nativeTurnId,
      });

      // Non-terminal turn with released lock (and no oarRuntime attached) must proxy to upstream.
      const deadAccepted = await acceptManagedTurn({
        runtime_root: root,
        session_id: sessionId,
        client_turn_id: "ct-released-lock",
        message: "released lock",
        origin: "web",
      });
      const deadTurnId = String((deadAccepted.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: sessionId,
        turn_id: deadTurnId,
        changes: { status: "running", started_at: new Date().toISOString() },
      });
      const lock = await tryAcquireExecutionLock(
        executionLockPath(chatStorePaths(root), sessionId, deadTurnId),
        { paths: chatStorePaths(root) },
      );
      assert.ok(lock);
      await lock.release();
      const releasedProxyRes = await httpRequest(port, {
        path: `/api/chat/sessions/${sessionId}/turns/${deadTurnId}/events`,
      });
      assert.equal(releasedProxyRes.status, 200);
      assert.equal(JSON.parse(releasedProxyRes.body).proxied_by_mock, true);
      assert.equal(upstream.requests.length, 2);
    } finally {
      await gateway.close();
      await upstream.close();
    }
  });
});

test("in-process OAR runtime HTTP/SSE E2E: 202+SSE, 200 sync, oar-status, steer, interrupt, DELETE close, proxy fallback, and clean shutdown", async () => {
  await withEnvAndTemp(async ({ root, workDir }) => {
    const upstream = await startMockUpstream();
    const hub = new OarSessionHub();
    const oarRuntime = new TsChatOarRuntime({
      runtimeRoot: root,
      hub,
      eventFlushIntervalMs: 10,
      metadataCheckpointIntervalMs: 10,
      interruptTimeoutMs: 2_000,
    });
    const scriptedBySession = new Map<string, Record<string, unknown>[]>();
    const gateway = createChatHttpGateway({
      upstreamUrl: upstream.url,
      pythonVersion: "3.12",
      runtimeRoot: root,
      oarRuntime,
      ownsOarRuntime: true,
      ssePollIntervalMs: 15,
      sseHeartbeatIntervalMs: 100,
      openSessionDefaults: (session) => ({
        runtimeId: "scripted",
        displayName: "Scripted",
        cwd: workDir,
        permissionMode: "read_only",
        ...(scriptedBySession.has(String(session.session_id))
          ? { scriptedTurns: scriptedBySession.get(String(session.session_id)) as never }
          : {}),
      }),
    });
    try {
      const port = await listenGateway(gateway);
      assert.equal(gateway.nativeRoutes.includes("/api/chat/sessions/:session_id/turns"), true);
      assert.equal(gateway.nativeRoutes.includes("DELETE /api/chat/sessions/:session_id"), true);

      // Pure eligible OAR session.
      await createSession({
        runtime_root: root,
        session_id: "sess-oar",
        goal_id: "goal-oar",
        agent_id: "opencode",
        adapter_kind: "oar_runtime",
        upstream_thread_id: "placeholder-oar",
      });
      scriptedBySession.set("sess-oar", [
        {
          thought: "Planning reply",
          chunks: ["First ", "answer."],
        },
        {
          text: "Sync answer.",
        },
        {
          delayMs: 5_000,
          text: "Should be interrupted",
        },
      ]);

      // Unbound oar-status proxies to upstream.
      const unboundStatus = await httpRequest(port, {
        path: "/api/chat/sessions/sess-oar/oar-status",
      });
      assert.equal(unboundStatus.status, 200);
      assert.equal(JSON.parse(unboundStatus.body).proxied_by_mock, true);
      assert.equal(upstream.requests.length, 1);

      // 1. Async 202 turn with client_turn_id + live SSE stream consumption.
      const accepted = await httpRequest(port, {
        method: "POST",
        path: "/api/chat/sessions/sess-oar/turns",
        body: { message: "Hello async", client_turn_id: "ct-http-1" },
      });
      assert.equal(accepted.status, 202);
      const acceptedJson = JSON.parse(accepted.body) as {
        ok: boolean;
        schema_version: string;
        turn_id: string;
        events_url: string;
        created: boolean;
      };
      assert.equal(acceptedJson.ok, true);
      assert.equal(acceptedJson.schema_version, "loopx_chat_turn_accepted_v1");
      assert.equal(acceptedJson.created, true);

      const sse = openSseStream(port, acceptedJson.events_url);
      const frames = await sse.waitFrames((fs) => fs.some((f) => f.event === "turn.completed"));
      sse.close();
      assert.equal(frames.some((f) => f.event === "turn.started"), true);
      assert.equal(frames.some((f) => f.event === "answer.final"), true);
      const finalFrame = frames.find((f) => f.event === "answer.final")!;
      assert.equal(JSON.parse(finalFrame.data!).payload.response.message, "First answer.");
      assert.equal(upstream.requests.length, 1);

      // 2. Bound oar-status now handled natively with public projection only (0 additional upstream hits).
      const boundStatus = await httpRequest(port, {
        path: "/api/chat/sessions/sess-oar/oar-status",
      });
      assert.equal(boundStatus.status, 200);
      const statusJson = JSON.parse(boundStatus.body) as {
        ok: boolean;
        session_id: string;
        observation: JsonObject;
      };
      assert.equal(statusJson.ok, true);
      assert.equal(statusJson.session_id, "sess-oar");
      assert.equal(statusJson.observation.kind, "idle");
      assert.equal("session_key" in statusJson.observation, false);
      assert.equal("status" in statusJson.observation, false);
      assert.equal(upstream.requests.length, 1);

      // 3. Synchronous 200 turn without client_turn_id.
      const syncRes = await httpRequest(port, {
        method: "POST",
        path: "/api/chat/sessions/sess-oar/turns",
        body: { message: "Hello sync" },
      });
      assert.equal(syncRes.status, 200);
      const syncJson = JSON.parse(syncRes.body) as {
        ok: boolean;
        schema_version: string;
        goal_id: string;
        response: JsonObject;
      };
      assert.equal(syncJson.ok, true);
      assert.equal(syncJson.schema_version, "loopx_chat_turn_v0");
      assert.equal(syncJson.goal_id, "goal-oar");
      assert.equal(syncJson.response.message, "Sync answer.");
      assert.equal(upstream.requests.length, 1);

      // 4. Active long turn -> steer mismatch (409), valid steer (200), DELETE active conflict (409), interrupt (200).
      const longAccept = await httpRequest(port, {
        method: "POST",
        path: "/api/chat/sessions/sess-oar/turns",
        body: { message: "Long turn", client_turn_id: "ct-http-long" },
      });
      assert.equal(longAccept.status, 202);
      const longTurnId = (JSON.parse(longAccept.body) as { turn_id: string }).turn_id;

      // Wait until the active upstream turn is registered in OarSessionHub.
      let bound = oarRuntime.getBoundSession("sess-oar");
      for (
        let i = 0;
        i < 100 && !(bound?.activeUpstreamTurnId && hub.hasActiveTurn(bound.sessionKey));
        i += 1
      ) {
        await new Promise((r) => setTimeout(r, 10));
        bound = oarRuntime.getBoundSession("sess-oar");
      }
      assert.ok(bound?.activeUpstreamTurnId && hub.hasActiveTurn(bound.sessionKey));

      // Steer mismatch -> 409 not_delivered.
      const mismatchRes = await httpRequest(port, {
        method: "POST",
        path: "/api/chat/sessions/sess-oar/turns/wrong-turn/steer",
        body: { message: "redirect", client_ingress_id: "ing-mismatch" },
      });
      assert.equal(mismatchRes.status, 409);
      assert.equal(JSON.parse(mismatchRes.body).delivery_state, "not_delivered");

      // Valid steer -> 200 with deterministic steer-<sha256> message_id.
      const steerRes = await httpRequest(port, {
        method: "POST",
        path: `/api/chat/sessions/sess-oar/turns/${longTurnId}/steer`,
        body: { message: "pivot now", client_ingress_id: "ing-ok-1" },
      });
      assert.equal(steerRes.status, 200);
      const steerJson = JSON.parse(steerRes.body) as Record<string, unknown>;
      assert.equal(steerJson.schema_version, "loopx_chat_turn_steer_v1");
      assert.equal(steerJson.status, "delivered");
      assert.equal(
        steerJson.message_id,
        `steer-${createHash("sha256").update("ing-ok-1", "utf8").digest("hex")}`,
      );
      assert.equal(steerJson.landed, "steered");
      assert.equal(steerJson.delivery_mode, "mid_turn_steer");

      // DELETE while active turn is running -> 409 managed_session_turn_active, leaving session intact!
      const deleteConflict = await httpRequest(port, {
        method: "DELETE",
        path: "/api/chat/sessions/sess-oar",
      });
      assert.equal(deleteConflict.status, 409);
      assert.equal(JSON.parse(deleteConflict.body).error_code, "managed_session_turn_active");
      assert.ok(oarRuntime.getBoundSession("sess-oar"));

      // Interrupt active turn -> 200 interrupted.
      const intRes = await httpRequest(port, {
        method: "POST",
        path: `/api/chat/sessions/sess-oar/turns/${longTurnId}/interrupt`,
      });
      assert.equal(intRes.status, 200);
      const intJson = JSON.parse(intRes.body) as { schema_version: string; status: string };
      assert.equal(intJson.schema_version, "loopx_chat_turn_interrupt_v1");
      assert.equal(intJson.status, "interrupted");

      // 5. Already TS-bound session sending delivery=queue fails closed with 409 (no Python split-brain).
      const queueRes = await httpRequest(port, {
        method: "POST",
        path: "/api/chat/sessions/sess-oar/turns",
        body: { message: "Queue this", delivery: "queue" },
      });
      assert.equal(queueRes.status, 409);
      assert.equal(JSON.parse(queueRes.body).delivery_state, "not_delivered");
      assert.equal(upstream.requests.length, 1);

      // 6. DELETE idle bound session -> 200 closed: true.
      const deleteOk = await httpRequest(port, {
        method: "DELETE",
        path: "/api/chat/sessions/sess-oar",
      });
      assert.equal(deleteOk.status, 200);
      assert.deepEqual(JSON.parse(deleteOk.body), {
        ok: true,
        session_id: "sess-oar",
        closed: true,
      });

      // 7. Non-OAR (codex) session POST .../turns transparently proxies with body intact.
      await createSession({
        runtime_root: root,
        session_id: "sess-codex",
        goal_id: "goal-codex",
        agent_id: "codex",
        adapter_kind: "codex_app_server",
        upstream_thread_id: "codex-t",
      });
      const codexRes = await httpRequest(port, {
        method: "POST",
        path: "/api/chat/sessions/sess-codex/turns",
        body: { message: "From codex", client_turn_id: "ct-codex" },
      });
      assert.equal(codexRes.status, 200);
      const codexJson = JSON.parse(codexRes.body) as {
        proxied_by_mock: boolean;
        received_body: { message: string; client_turn_id: string };
      };
      assert.equal(codexJson.proxied_by_mock, true);
      assert.deepEqual(codexJson.received_body, {
        message: "From codex",
        client_turn_id: "ct-codex",
      });

      // 8. Open an SSE stream and verify gateway.close() terminates cleanly without hanging.
      const dangling = await acceptManagedTurn({
        runtime_root: root,
        session_id: "sess-codex",
        client_turn_id: "ct-dangling",
        message: "keep open",
        origin: "web",
      });
      const danglingTurnId = String((dangling.turn as JsonObject).turn_id);
      const openStream = openSseStream(
        port,
        `/api/chat/sessions/sess-codex/turns/${danglingTurnId}/events`,
      );
      await openStream.waitHeaders;
      // Cleanly abort inside gateway.close().
      await gateway.close();
      openStream.close();
    } finally {
      await gateway.close().catch(() => {});
      await upstream.close();
    }
  });
});

test("interrupt returns 424 when OAR abort cannot be confirmed", async () => {
  await withEnvAndTemp(async ({ root, workDir }) => {
    const upstream = await startMockUpstream();
    const hub = new OarSessionHub();
    const oarRuntime = new TsChatOarRuntime({
      runtimeRoot: root,
      hub,
      interruptTimeoutMs: 500,
    });
    const gateway = createChatHttpGateway({
      upstreamUrl: upstream.url,
      pythonVersion: "3.12",
      runtimeRoot: root,
      oarRuntime,
      ownsOarRuntime: true,
      openSessionDefaults: () => ({
        runtimeId: "scripted",
        displayName: "Scripted",
        cwd: workDir,
        scriptedTurns: [{ delayMs: 5_000, text: "stuck" }],
      }),
    });
    try {
      const port = await listenGateway(gateway);
      await createSession({
        runtime_root: root,
        session_id: "sess-unconf",
        goal_id: "goal-u",
        agent_id: "opencode",
        adapter_kind: "oar_runtime",
        upstream_thread_id: "t-u",
      });
      const accepted = await httpRequest(port, {
        method: "POST",
        path: "/api/chat/sessions/sess-unconf/turns",
        body: { message: "hang", client_turn_id: "ct-hang" },
      });
      assert.equal(accepted.status, 202);
      const turnId = (JSON.parse(accepted.body) as { turn_id: string }).turn_id;

      let bound = oarRuntime.getBoundSession("sess-unconf");
      for (
        let i = 0;
        i < 100 && !(bound?.activeUpstreamTurnId && hub.hasActiveTurn(bound.sessionKey));
        i += 1
      ) {
        await new Promise((r) => setTimeout(r, 10));
        bound = oarRuntime.getBoundSession("sess-unconf");
      }
      assert.ok(bound?.activeUpstreamTurnId && hub.hasActiveTurn(bound.sessionKey));
      // Force hub.abortTurn to fail as unconfirmed.
      const originalAbort = hub.abortTurn.bind(hub);
      hub.abortTurn = async () => {
        throw new Error("simulated abort failure");
      };
      try {
        const res = await httpRequest(port, {
          method: "POST",
          path: `/api/chat/sessions/sess-unconf/turns/${turnId}/interrupt`,
        });
        assert.equal(res.status, 424);
        assert.equal(JSON.parse(res.body).error_code, "oar_abort_unconfirmed");
      } finally {
        hub.abortTurn = originalAbort;
        await oarRuntime.interruptTurn("sess-unconf", turnId).catch(() => {});
      }
    } finally {
      await gateway.close();
      await upstream.close();
    }
  });
});

test("Round 1 regressions: P0 mid-SSE error, P1 publicOarStatusOrNone, P1 steer durability/idempotency/unresolved/attachments, P1 turns guards & forwarding & sync wait, P1 shutdown", async () => {
  // P1 #1: publicOarStatusOrNone projection unit checks (strips secrets/internals, null when ended).
  const key = "oar-key-1";
  assert.equal(
    publicOarStatusOrNone(
      { session_key: key, exited: true, status: { kind: "idle" } },
      key,
    ),
    null,
  );
  assert.equal(
    publicOarStatusOrNone(
      { session_key: key, status: { kind: "closed" } },
      key,
    ),
    null,
  );
  assert.equal(
    publicOarStatusOrNone(
      { session_key: "other-key", status: { kind: "idle" } },
      key,
    ),
    null,
  );
  assert.deepEqual(
    publicOarStatusOrNone(
      {
        session_key: key,
        exited: false,
        model: "gpt-test",
        effort: "high",
        status: {
          kind: "running",
          phase: { tool: "bash", command: "SECRET_COMMAND" },
          lastTurnOutcome: { kind: "failed", reason: "SECRET_ERROR" },
        },
        context_usage: { percent: 42, raw: "SECRET" },
        persistence: { degraded: true, failed_record_count: 3, detail: "SECRET" },
      },
      key,
    ),
    {
      kind: "running",
      model: "gpt-test",
      effort: "high",
      phase: "tool",
      context_percent: 42,
      persistence_degraded: true,
      failed_record_count: 3,
    },
  );
  assert.deepEqual(
    publicOarStatusOrNone(
      {
        session_key: key,
        exited: false,
        status: {
          kind: "idle",
          lastTurnOutcome: { kind: "failed", reason: "SECRET_ERROR" },
        },
      },
      key,
    ),
    {
      kind: "idle",
      last_outcome: "failed",
    },
  );

  await withEnvAndTemp(async ({ root, workDir }) => {
    const upstream = await startMockUpstream();
    const hub = new OarSessionHub();
    const oarRuntime = new TsChatOarRuntime({
      runtimeRoot: root,
      hub,
      eventFlushIntervalMs: 10,
      metadataCheckpointIntervalMs: 10,
      interruptTimeoutMs: 2_000,
    });
    const capturedOpenParams: Array<Record<string, unknown>> = [];
    const origOpenSession = hub.openSession.bind(hub);
    hub.openSession = async (params) => {
      capturedOpenParams.push(params as unknown as Record<string, unknown>);
      return origOpenSession(params);
    };
    const gateway = createChatHttpGateway({
      upstreamUrl: upstream.url,
      pythonVersion: "3.12",
      runtimeRoot: root,
      oarRuntime,
      ownsOarRuntime: true,
      ssePollIntervalMs: 15,
      sseHeartbeatIntervalMs: 10_000,
      syncTurnWaitTimeoutMs: null,
      openSessionDefaults: () => ({
        runtimeId: "scripted",
        displayName: "Scripted",
        cwd: workDir,
        scriptedTurns: [{ delayMs: 5_000, text: "long" }],
      }),
    });
    try {
      const port = await listenGateway(gateway);
      const paths = chatStorePaths(root);

      // P0 #1: mid-SSE symlink swap causes abnormal termination without crashing gateway.
      await createSession({
        runtime_root: root,
        session_id: "sess-p0",
        goal_id: "goal-p0",
        agent_id: "opencode",
        adapter_kind: "oar_runtime",
        upstream_thread_id: "t-p0",
      });
      const p0Accepted = await acceptManagedTurn({
        runtime_root: root,
        session_id: "sess-p0",
        client_turn_id: "ct-p0",
        message: "mid-stream fail",
        origin: "web",
      });
      const p0TurnId = String((p0Accepted.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: "sess-p0",
        turn_id: p0TurnId,
        changes: { status: "running", started_at: new Date().toISOString() },
      });
      const evPath = eventPath(paths, "sess-p0", p0TurnId);
      const p0Stream = openSseStream(
        port,
        `/api/chat/sessions/sess-p0/turns/${p0TurnId}/events`,
      );
      await p0Stream.waitHeaders;
      await p0Stream.waitFrames((fs) => fs.some((f) => f.event === "turn.queued"));
      // Swap events.jsonl with a symlink so eventsAfter throws mid-loop.
      const backupPath = `${evPath}.bak`;
      await rename(evPath, backupPath);
      await symlink(backupPath, evPath);
      // Wait for abort; gateway must stay healthy!
      await new Promise((r) => setTimeout(r, 100));
      p0Stream.close();
      const healthAfter = await httpRequest(port, { path: "/api/chat/gateway/health" });
      assert.equal(healthAfter.status, 200);

      // Minor #3: completing turn with completion_id on unbound session proxies to upstream.
      await createSession({
        runtime_root: root,
        session_id: "sess-comp-proxy",
        goal_id: "goal-cp",
        agent_id: "opencode",
        adapter_kind: "oar_runtime",
        upstream_thread_id: "t-cp",
      });
      const cpAccepted = await acceptManagedTurn({
        runtime_root: root,
        session_id: "sess-comp-proxy",
        client_turn_id: "ct-cp",
        message: "completing",
        origin: "web",
      });
      const cpTurnId = String((cpAccepted.turn as JsonObject).turn_id);
      await updateTurn({
        runtime_root: root,
        session_id: "sess-comp-proxy",
        turn_id: cpTurnId,
        changes: { status: "completing", completion_id: "comp-123" },
      });
      const cpRes = await httpRequest(port, {
        path: `/api/chat/sessions/sess-comp-proxy/turns/${cpTurnId}/events`,
      });
      assert.equal(cpRes.status, 200);
      assert.equal(JSON.parse(cpRes.body).proxied_by_mock, true);
      assert.equal(upstream.requests.length, 1);

      // P1 #3b: guard fields (external_conversation_binding_id, loopx_tools, subscription_slot) proxy upstream.
      for (const [sid, changes] of [
        ["sess-guard-bind", { external_conversation_binding_id: "ext-1" }],
        ["sess-guard-tools", { loopx_tools: true }],
        ["sess-guard-slot", { subscription_slot: "slot-a" }],
      ] as const) {
        const created = await createSession({
          runtime_root: root,
          session_id: sid,
          goal_id: "goal-g",
          agent_id: "opencode",
          adapter_kind: "oar_runtime",
          upstream_thread_id: "t-g",
        });
        await atomicWriteChatJson(
          sessionPath(paths, sid),
          { ...(created.session as JsonObject), ...changes },
          { paths },
        );
        const gRes = await httpRequest(port, {
          method: "POST",
          path: `/api/chat/sessions/${sid}/turns`,
          body: { message: "guarded", client_turn_id: `ct-${sid}` },
        });
        assert.equal(gRes.status, 200);
        assert.equal(JSON.parse(gRes.body).proxied_by_mock, true);
      }
      assert.equal(upstream.requests.length, 4);

      // P1 #3a + #3c: eligible session with resume/model/effort forwarding & if_session_updated_at rejection.
      await createSession({
        runtime_root: root,
        session_id: "sess-p1",
        goal_id: "goal-p1",
        agent_id: "opencode",
        adapter_kind: "oar_runtime",
        upstream_thread_id: "resume-thread-1",
      });
      await updateSession({
        runtime_root: root,
        session_id: "sess-p1",
        changes: {
          agent_model_id: "model-x",
          agent_reasoning_effort: "high",
        },
      });
      for (const badVal of ["2026-01-01T00:00:00Z", null]) {
        const preRes = await httpRequest(port, {
          method: "POST",
          path: "/api/chat/sessions/sess-p1/turns",
          body: { message: "hi", if_session_updated_at: badVal },
        });
        assert.equal(preRes.status, 400);
        assert.equal(
          JSON.parse(preRes.body).error,
          "a turn precondition requires a direct managed member message",
        );
      }

      const startRes = await httpRequest(port, {
        method: "POST",
        path: "/api/chat/sessions/sess-p1/turns",
        body: { message: "start long", client_turn_id: "ct-p1-1" },
      });
      assert.equal(startRes.status, 202);
      const p1TurnId = (JSON.parse(startRes.body) as { turn_id: string }).turn_id;

      let bound = oarRuntime.getBoundSession("sess-p1");
      for (
        let i = 0;
        i < 100 && !(bound?.activeUpstreamTurnId && hub.hasActiveTurn(bound.sessionKey));
        i += 1
      ) {
        await new Promise((r) => setTimeout(r, 10));
        bound = oarRuntime.getBoundSession("sess-p1");
      }
      assert.ok(bound?.activeUpstreamTurnId && hub.hasActiveTurn(bound.sessionKey));
      assert.equal(capturedOpenParams[0].resume, "resume-thread-1");
      assert.equal(capturedOpenParams[0].model, "model-x");
      assert.equal(capturedOpenParams[0].effort, "high");

      // P1 #2 (attachments on TS-bound session -> 400, 0 extra upstream hits).
      const attachRes = await httpRequest(port, {
        method: "POST",
        path: `/api/chat/sessions/sess-p1/turns/${p1TurnId}/steer`,
        body: {
          message: "with image",
          client_ingress_id: "ing-attach",
          attachments: [{ kind: "image", data_url: "data:image/png;base64,AAAA" }],
        },
      });
      assert.equal(attachRes.status, 400);
      assert.equal(upstream.requests.length, 4);

      // P1 #2 (durable receipt + event + message + idempotent replay without re-calling steerOrQueue).
      const origSteer = hub.steerOrQueue.bind(hub);
      let steerCalls = 0;
      hub.steerOrQueue = async (params) => {
        steerCalls += 1;
        return origSteer(params);
      };
      const okSteer = await httpRequest(port, {
        method: "POST",
        path: `/api/chat/sessions/sess-p1/turns/${p1TurnId}/steer`,
        body: { message: "durable steer", client_ingress_id: "ing-durable-1" },
      });
      assert.equal(okSteer.status, 200);
      const okSteerJson = JSON.parse(okSteer.body) as { created: boolean; message_id: string };
      assert.equal(okSteerJson.created, true);
      assert.equal(steerCalls, 1);

      const receipt = (
        await strictIngressReceipt({
          runtime_root: root,
          session_id: "sess-p1",
          client_ingress_id: "ing-durable-1",
        })
      ).receipt as JsonObject;
      assert.equal(receipt.mode, "live_steering");
      assert.equal(receipt.status, "delivered");
      assert.equal(receipt.active_turn_id, p1TurnId);

      const msgs = ((await readMessages({ runtime_root: root, session_id: "sess-p1" })).messages as JsonObject[]);
      assert.equal(
        msgs.some((m) => m.message_id === okSteerJson.message_id && m.text === "durable steer"),
        true,
      );
      const evs = await eventsAfter(paths, "sess-p1", p1TurnId, null);
      assert.equal(evs.some((e) => e.kind === "turn.steered"), true);

      // Idempotent retry returns created: false without re-calling steerOrQueue.
      const replaySteer = await httpRequest(port, {
        method: "POST",
        path: `/api/chat/sessions/sess-p1/turns/${p1TurnId}/steer`,
        body: { message: "durable steer", client_ingress_id: "ing-durable-1" },
      });
      assert.equal(replaySteer.status, 200);
      assert.equal(JSON.parse(replaySteer.body).created, false);
      assert.equal(steerCalls, 1);

      // Conflicting message with same client_ingress_id returns 409.
      const conflictSteer = await httpRequest(port, {
        method: "POST",
        path: `/api/chat/sessions/sess-p1/turns/${p1TurnId}/steer`,
        body: { message: "different text", client_ingress_id: "ing-durable-1" },
      });
      assert.equal(conflictSteer.status, 409);

      // P1 #2: thrown transport error -> 409 delivery_state: "unresolved".
      hub.steerOrQueue = async () => {
        throw new Error("socket reset");
      };
      const thrownSteer = await httpRequest(port, {
        method: "POST",
        path: `/api/chat/sessions/sess-p1/turns/${p1TurnId}/steer`,
        body: { message: "maybe lost", client_ingress_id: "ing-thrown-1" },
      });
      assert.equal(thrownSteer.status, 409);
      assert.equal(JSON.parse(thrownSteer.body).delivery_state, "unresolved");
      assert.equal(JSON.parse(thrownSteer.body).error_code, "live_steering_delivery_unresolved");

      // P1 #2: explicit landed: "rejected" -> 409 delivery_state: "unresolved".
      hub.steerOrQueue = async (params) => ({
        schema_version: "loopx_oar_steer_result_v0",
        session_key: params.sessionKey,
        turn_id: params.expectedTurnId ?? null,
        result: { landed: "rejected", reason: "busy" },
      });
      const rejectedSteer = await httpRequest(port, {
        method: "POST",
        path: `/api/chat/sessions/sess-p1/turns/${p1TurnId}/steer`,
        body: { message: "provider rejected", client_ingress_id: "ing-rejected-1" },
      });
      assert.equal(rejectedSteer.status, 409);
      assert.equal(JSON.parse(rejectedSteer.body).delivery_state, "unresolved");

      hub.steerOrQueue = origSteer;

      // P1 #4: gateway.close() cleanly shuts down an active SSE stream AND an in-flight pre-header SSE request.
      const sseActive = openSseStream(
        port,
        `/api/chat/sessions/sess-p1/turns/${p1TurnId}/events`,
      );
      await sseActive.waitHeaders;
      // Fire a second SSE request right before close() so it races pre-header checks.
      const preHeaderReq = httpRequest(port, {
        path: `/api/chat/sessions/sess-p1/turns/${p1TurnId}/events`,
      }).catch(() => ({ status: 0, headers: {}, body: "" }));
      await oarRuntime.interruptTurn("sess-p1", p1TurnId);
      await gateway.close();
      sseActive.close();
      const preHeaderRes = await preHeaderReq;
      assert.equal(
        preHeaderRes.status === 0 || preHeaderRes.status === 200 || preHeaderRes.status === 503,
        true,
      );
    } finally {
      await gateway.close().catch(() => {});
      await upstream.close();
    }
  });
});
