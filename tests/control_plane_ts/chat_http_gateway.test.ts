import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import {
  CHAT_GATEWAY_HEALTH_PATH,
  CHAT_TURN_MAX_BODY_BYTES,
  CHAT_USAGE_STATISTICS_PATH,
  MAX_CONFIGURATION_BACKUP_BODY_BYTES,
  MAX_STATE_RECOVERY_ARCHIVE_BYTES,
  NATIVE_CHAT_ROUTES,
  chatCorsResponseHeaders,
  createChatHttpGateway,
  extractRawPathname,
  isChatOriginAllowed,
  isLoopbackHost,
  loopbackAuthority,
  parseStrictJsonObject,
  proxyBodyLimitBytes,
  resolveDefaultUsageStatePath,
  validateUpstreamUrl,
} from "../../loopx/control_plane/chat/http_gateway.ts";
import { NOTICE_VERSION } from "../../loopx/control_plane/runtime/usage_statistics.ts";

const GATEWAY_SERVER_SCRIPT = path.resolve(
  path.dirname(new URL(import.meta.url).pathname),
  "../../loopx/control_plane/chat/http_gateway_server.ts",
);

interface RawResponse {
  status: number;
  headers: http.IncomingHttpHeaders;
  body: string;
}

function rawRequest(
  port: number,
  options: {
    method?: string;
    path?: string;
    headers?: Record<string, string | string[]>;
    body?: string | Buffer;
    omitHost?: boolean;
    rawHeaderLines?: Array<[string, string]>;
  } = {},
): Promise<RawResponse> {
  return new Promise((resolve, reject) => {
    const reqHeaders: Record<string, string | string[]> = { ...(options.headers ?? {}) };
    if (options.omitHost) {
      delete reqHeaders.Host;
      delete reqHeaders.host;
    }
    const req = http.request({
      hostname: "127.0.0.1",
      port,
      method: options.method ?? "GET",
      path: options.path ?? "/",
      headers: options.rawHeaderLines ? undefined : reqHeaders,
      setHost: !options.omitHost && !options.rawHeaderLines,
      agent: false,
    });
    if (options.rawHeaderLines) {
      for (const [k, v] of options.rawHeaderLines) {
        req.setHeader(k, v);
      }
    }
    req.on("error", reject);
    req.on("response", (res) => {
      const chunks: Buffer[] = [];
      res.on("data", (chunk: Buffer) => chunks.push(chunk));
      res.on("end", () => {
        resolve({
          status: res.statusCode ?? 0,
          headers: res.headers,
          body: Buffer.concat(chunks).toString("utf8"),
        });
      });
      res.on("error", reject);
    });
    if (options.body !== undefined) {
      const hasLength = Object.keys(reqHeaders).some((k) => k.toLowerCase() === "content-length");
      const hasTe = Object.keys(reqHeaders).some((k) => k.toLowerCase() === "transfer-encoding");
      if (!hasLength && !hasTe && !options.rawHeaderLines) {
        req.setHeader("Content-Length", Buffer.byteLength(options.body));
      }
      req.write(options.body);
    }
    req.end();
  });
}

function rawTcpRequest(port: number, payload: string): Promise<RawResponse> {
  return import("node:net").then(
    (net) =>
      new Promise<RawResponse>((resolve, reject) => {
        const socket = net.createConnection({ host: "127.0.0.1", port }, () => {
          socket.write(payload);
        });
        const chunks: Buffer[] = [];
        socket.on("data", (c: Buffer) => chunks.push(c));
        socket.on("error", reject);
        socket.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8");
          const sep = text.indexOf("\r\n\r\n");
          const head = sep >= 0 ? text.slice(0, sep) : text;
          const body = sep >= 0 ? text.slice(sep + 4) : "";
          const lines = head.split("\r\n");
          const statusMatch = /^HTTP\/\d\.\d\s+(\d+)/.exec(lines[0] ?? "");
          const headers: http.IncomingHttpHeaders = {};
          for (const line of lines.slice(1)) {
            const idx = line.indexOf(":");
            if (idx > 0) {
              headers[line.slice(0, idx).trim().toLowerCase()] = line.slice(idx + 1).trim();
            }
          }
          resolve({ status: Number(statusMatch?.[1] ?? 0), headers, body });
        });
      }),
  );
}

async function startUpstream(handler: http.RequestListener): Promise<{
  server: http.Server;
  url: string;
  port: number;
  close: () => Promise<void>;
}> {
  const server = http.createServer(handler);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", () => resolve()));
  const { port } = server.address() as AddressInfo;
  return {
    server,
    port,
    url: `http://127.0.0.1:${port}`,
    close: () =>
      new Promise<void>((resolve, reject) => {
        server.closeAllConnections?.();
        server.close((err) => (err ? reject(err) : resolve()));
      }),
  };
}

async function startGateway(
  upstreamUrl: string,
  extra: Partial<Parameters<typeof createChatHttpGateway>[0]> = {},
): Promise<{
  port: number;
  gateway: ReturnType<typeof createChatHttpGateway>;
  close: () => Promise<void>;
}> {
  const gateway = createChatHttpGateway({ upstreamUrl, pythonVersion: "3.12", ...extra });
  await new Promise<void>((resolve) => gateway.server.listen(0, "127.0.0.1", () => resolve()));
  const { port } = gateway.server.address() as AddressInfo;
  return { port, gateway, close: () => gateway.close() };
}

test("loopback and upstream URL validation rejects SSRF and non-loopback targets", () => {
  assert.equal(isLoopbackHost("127.0.0.1"), true);
  assert.equal(isLoopbackHost("localhost"), true);
  assert.equal(isLoopbackHost("::1"), true);
  assert.equal(isLoopbackHost("[::1]"), true);
  assert.equal(isLoopbackHost("0.0.0.0"), false);
  assert.equal(isLoopbackHost("evil.example"), false);

  assert.deepEqual(loopbackAuthority("127.0.0.1:18980"), ["127.0.0.1", 18980]);
  assert.deepEqual(loopbackAuthority("localhost"), ["localhost", 80]);
  assert.deepEqual(loopbackAuthority("[::1]:8080"), ["[::1]", 8080]);
  assert.equal(loopbackAuthority("127.0.0.1:0"), null);
  assert.equal(loopbackAuthority("127.0.0.1:99999"), null);
  assert.equal(loopbackAuthority("localhost.evil.example:80"), null);

  assert.equal(isChatOriginAllowed("http://127.0.0.1:18980", ["127.0.0.1", 18980]), true);
  assert.equal(isChatOriginAllowed("https://127.0.0.1:18980", ["127.0.0.1", 18980]), false);
  assert.equal(isChatOriginAllowed("http://localhost:18980", ["127.0.0.1", 18980]), false);
  assert.equal(isChatOriginAllowed("http://127.0.0.1:18981", ["127.0.0.1", 18980]), false);
  assert.equal(isChatOriginAllowed("http://127.0.0.1:18980/extra", ["127.0.0.1", 18980]), false);

  assert.deepEqual(chatCorsResponseHeaders(null), {});
  assert.deepEqual(chatCorsResponseHeaders("http://127.0.0.1:18980"), {
    "Access-Control-Allow-Origin": "http://127.0.0.1:18980",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    Vary: "Origin",
  });

  assert.equal(validateUpstreamUrl("http://127.0.0.1:18980").origin, "http://127.0.0.1:18980");
  assert.equal(validateUpstreamUrl("http://[::1]:18980").origin, "http://[::1]:18980");
  assert.equal(validateUpstreamUrl("http://127.0.0.1:80").port, "80");
  assert.equal(validateUpstreamUrl("http://[::1]:80").port, "80");
  assert.throws(() => createChatHttpGateway({ upstreamUrl: "http://127.0.0.1:18980", pythonVersion: "" }), /pythonVersion/);
  assert.throws(() => createChatHttpGateway({ upstreamUrl: "http://127.0.0.1:18980", pythonVersion: "2.7" }), /pythonVersion/);

  for (const bad of [
    "http://evil.example:80",
    "https://127.0.0.1:18980",
    "http://0.0.0.0:18980",
    "http://169.254.169.254:80",
    "http://user:pass@127.0.0.1:18980",
    "http://127.0.0.1@evil.example:80",
    "http://localhost:18980",
    "http://127.0.0.1:18980/api",
    "http://127.0.0.1:18980?a=1",
    "http://127.0.0.1:18980#frag",
    "http://127.0.0.1",
    "http://127.0.0.1:0",
  ]) {
    assert.throws(() => validateUpstreamUrl(bad), Error, `expected reject for ${bad}`);
  }

  assert.throws(() => parseStrictJsonObject(Buffer.from('{"x":1e309}')), /non-finite/);
  assert.throws(() => parseStrictJsonObject(Buffer.from("[]")), /JSON object/);
  assert.throws(() => parseStrictJsonObject(Buffer.from([0xff, 0xfe])), /UTF-8/);
});

test("CORS preflight, origin allowlist, and raw ambiguous Host/Origin rejection match Python Chat", async (t) => {
  const upstream = await startUpstream((_req, res) => {
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
  });
  const gw = await startGateway(upstream.url);
  t.after(async () => {
    await gw.close();
    await upstream.close();
  });

  const sameOrigin = `http://127.0.0.1:${gw.port}`;
  const preflight = await rawRequest(gw.port, {
    method: "OPTIONS",
    path: "/api/chat/capabilities",
    headers: { Origin: sameOrigin },
  });
  assert.equal(preflight.status, 204);
  assert.equal(preflight.headers["access-control-allow-origin"], sameOrigin);
  assert.equal(preflight.headers["access-control-allow-methods"], "GET, POST, DELETE, OPTIONS");
  assert.equal(preflight.headers["access-control-allow-headers"], "Content-Type");
  assert.equal(preflight.headers.vary, "Origin");

  for (const deniedOrigin of [
    `http://127.0.0.1:${gw.port + 1}`,
    `http://localhost:${gw.port}`,
    `https://127.0.0.1:${gw.port}`,
    "https://evil.example",
    "tauri://localhost",
    "http://tauri.localhost",
    `http://127.0.0.1:${gw.port}/unexpected`,
  ]) {
    const res = await rawRequest(gw.port, {
      method: "GET",
      path: CHAT_GATEWAY_HEALTH_PATH,
      headers: { Origin: deniedOrigin },
    });
    assert.equal(res.status, 403, `origin ${deniedOrigin} should be rejected`);
    assert.equal(res.headers["access-control-allow-origin"], undefined);
  }

  // Forwarded loopback Host matching Origin is accepted (1:1 with test_chat_server_cors.py).
  const forwardedPort = gw.port < 65_535 ? gw.port + 1 : gw.port - 1;
  const forwardedOrigin = `http://localhost:${forwardedPort}`;
  const forwarded = await rawRequest(gw.port, {
    method: "GET",
    path: CHAT_GATEWAY_HEALTH_PATH,
    headers: { Host: `localhost:${forwardedPort}`, Origin: forwardedOrigin },
  });
  assert.equal(forwarded.status, 200);
  assert.equal(forwarded.headers["access-control-allow-origin"], forwardedOrigin);

  // Missing Host, duplicate Host, duplicate Origin rejected via raw TCP.
  const missingHost = await rawTcpRequest(
    gw.port,
    "GET /api/chat/gateway/health HTTP/1.1\r\nConnection: close\r\n\r\n",
  );
  // Node's HTTP/1.1 parser rejects missing Host with 400 before dispatch (Python returns 403).
  assert.ok(missingHost.status === 400 || missingHost.status === 403, `expected 400 or 403, got ${missingHost.status}`);
  assert.equal(missingHost.headers["access-control-allow-origin"], undefined);

  const dupHost = await rawTcpRequest(
    gw.port,
    `GET /api/chat/gateway/health HTTP/1.1\r\nHost: 127.0.0.1:${gw.port}\r\nHost: 127.0.0.1:${gw.port}\r\nConnection: close\r\n\r\n`,
  );
  // Node's HTTP/1.1 parser rejects duplicate Host with 400 before dispatch (Python returns 403).
  assert.ok(dupHost.status === 400 || dupHost.status === 403, `expected 400 or 403, got ${dupHost.status}`);
  assert.equal(dupHost.headers["access-control-allow-origin"], undefined);

  const dupOrigin = await rawTcpRequest(
    gw.port,
    `GET /api/chat/gateway/health HTTP/1.1\r\nHost: 127.0.0.1:${gw.port}\r\nOrigin: ${sameOrigin}\r\nOrigin: http://127.0.0.1:49152\r\nConnection: close\r\n\r\n`,
  );
  assert.equal(dupOrigin.status, 403);
});

test("native gateway health reports upstream reachability and native routes", async (t) => {
  const upstream = await startUpstream((req, res) => {
    if (req.url === "/healthz") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end('{"ok":true}');
      return;
    }
    res.writeHead(404);
    res.end();
  });
  const gw = await startGateway(upstream.url);
  t.after(async () => {
    await gw.close();
  });

  const up = await rawRequest(gw.port, { path: CHAT_GATEWAY_HEALTH_PATH });
  assert.equal(up.status, 200);
  const upJson = JSON.parse(up.body);
  assert.equal(upJson.ok, true);
  assert.equal(upJson.schema_version, "loopx_chat_http_gateway_health_v0");
  assert.deepEqual(upJson.native_routes, [...NATIVE_CHAT_ROUTES]);
  assert.deepEqual(upJson.upstream, { url: upstream.url, reachable: true, status: 200 });

  await upstream.close();
  const down = await rawRequest(gw.port, { path: CHAT_GATEWAY_HEALTH_PATH });
  assert.equal(down.status, 200);
  const downJson = JSON.parse(down.body);
  assert.equal(downJson.upstream.reachable, false);
  assert.equal(downJson.upstream.status, null);
});

test("native TS /api/chat/usage-statistics serves GET/POST in-process and proxies PUT", async (t) => {
  const runtimeRoot = await mkdtemp(path.join(tmpdir(), "loopx-gw-usage-"));
  const upstreamHits: string[] = [];
  const upstream = await startUpstream((req, res) => {
    upstreamHits.push(`${req.method} ${req.url}`);
    if (req.method === "PUT" && req.url === CHAT_USAGE_STATISTICS_PATH) {
      res.writeHead(501, { "Content-Type": "text/html" });
      res.end("Unsupported method ('PUT')");
      return;
    }
    res.writeHead(404);
    res.end();
  });
  const gw = await startGateway(upstream.url, {
    usageStatePath: path.join(runtimeRoot, "usage-ping.json"),
    version: "2.4.5",
    pythonVersion: "3.12",
    installChannel: "source",
    env: {
      LOOPX_USAGE_PING: "1",
      LOOPX_USAGE_PING_ENDPOINT: "http://127.0.0.1:8787/v1/ping",
    },
  });
  t.after(async () => {
    await gw.close();
    await upstream.close();
    await rm(runtimeRoot, { recursive: true, force: true });
  });

  // Initial GET (in-process, zero upstream hit)
  const initialRes = await rawRequest(gw.port, { path: CHAT_USAGE_STATISTICS_PATH });
  assert.equal(initialRes.status, 200);
  const initial = JSON.parse(initialRes.body);
  assert.equal(initial.consent, "default");
  assert.equal(initial.notice.version, NOTICE_VERSION);
  assert.equal(initial.automatic_notice_required, true);
  assert.deepEqual(upstreamHits, []);

  // Acknowledge notice
  const ackRes = await rawRequest(gw.port, {
    method: "POST",
    path: CHAT_USAGE_STATISTICS_PATH,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ notice: initial.notice }),
  });
  assert.equal(ackRes.status, 200);
  assert.equal(JSON.parse(ackRes.body).sending, true);

  // Stale notice -> 503 usage_settings_unavailable
  const staleRes = await rawRequest(gw.port, {
    method: "POST",
    path: CHAT_USAGE_STATISTICS_PATH,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ notice: { ...initial.notice, version: 0 } }),
  });
  assert.equal(staleRes.status, 503);
  assert.equal(JSON.parse(staleRes.body).error_code, "usage_settings_unavailable");

  // Enable / disable
  const enableRes = await rawRequest(gw.port, {
    method: "POST",
    path: CHAT_USAGE_STATISTICS_PATH,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: true }),
  });
  assert.equal(enableRes.status, 200);
  assert.equal(JSON.parse(enableRes.body).consent, "enabled");

  // Valid & invalid context
  const ctxOk = await rawRequest(gw.port, {
    method: "POST",
    path: CHAT_USAGE_STATISTICS_PATH,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ context: "maintainer" }),
  });
  assert.equal(ctxOk.status, 200);
  assert.equal(JSON.parse(ctxOk.body).effective_context, "maintainer");

  const ctxBad = await rawRequest(gw.port, {
    method: "POST",
    path: CHAT_USAGE_STATISTICS_PATH,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ context: "not-a-valid-context" }),
  });
  assert.equal(ctxBad.status, 400);
  assert.equal(JSON.parse(ctxBad.body).error_code, "invalid_usage_settings");

  // Invalid payloads -> 400 invalid_usage_settings
  for (const badBody of ["", "{bad", '{"enabled":"yes"}', '{"extra":1,"enabled":true}', '{"x":1e309}', "[]"]) {
    const res = await rawRequest(gw.port, {
      method: "POST",
      path: CHAT_USAGE_STATISTICS_PATH,
      headers: { "Content-Type": "application/json" },
      body: badBody,
    });
    assert.equal(res.status, 400, `body ${badBody} must return 400`);
    assert.equal(JSON.parse(res.body).error_code, "invalid_usage_settings");
  }

  // PUT falls through to upstream (1:1 parity with Python 501)
  const putRes = await rawRequest(gw.port, { method: "PUT", path: CHAT_USAGE_STATISTICS_PATH });
  assert.equal(putRes.status, 501);
  assert.deepEqual(upstreamHits, [`PUT ${CHAT_USAGE_STATISTICS_PATH}`]);

  // Corrupt state file -> 503 usage_settings_unavailable
  await writeFile(path.join(runtimeRoot, "usage-ping.json"), "corrupt-json", "utf8");
  const corruptRes = await rawRequest(gw.port, { path: CHAT_USAGE_STATISTICS_PATH });
  assert.equal(corruptRes.status, 503);
  assert.equal(JSON.parse(corruptRes.body).error_code, "usage_settings_unavailable");
});

test("reverse proxy preserves methods, query, bodies, status, strips hop-by-hop headers, and returns 503 when upstream down", async (t) => {
  const upstream = await startUpstream((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (c: Buffer) => chunks.push(c));
    req.on("end", () => {
      if (req.url?.startsWith("/api/echo")) {
        res.writeHead(201, {
          "Content-Type": "application/json",
          Connection: "x-hop-res",
          "X-Hop-Res": "drop-me",
          "X-Keep-Res": "keep-me",
        });
        res.end(
          JSON.stringify({
            method: req.method,
            url: req.url,
            host: req.headers.host,
            hop_req: req.headers["x-hop-req"] ?? null,
            keep_req: req.headers["x-keep-req"] ?? null,
            body: Buffer.concat(chunks).toString("utf8"),
          }),
        );
        return;
      }
      res.writeHead(418, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: false, error: "teapot", error_code: "teapot_error" }));
    });
  });
  const gw = await startGateway(upstream.url, { maxProxyBodyBytes: 64 });
  t.after(async () => {
    await gw.close();
    await upstream.close().catch(() => undefined);
  });

  for (const method of ["POST", "PATCH", "DELETE"]) {
    const payload = JSON.stringify({ op: method });
    const res = await rawRequest(gw.port, {
      method,
      path: "/api/echo?foo=1&bar=two",
      headers: {
        "Content-Type": "application/json",
        Connection: "keep-alive, x-hop-req",
        "X-Hop-Req": "secret-hop",
        "X-Keep-Req": "ok",
      },
      body: payload,
    });
    assert.equal(res.status, 201);
    assert.equal(res.headers["x-hop-res"], undefined);
    assert.equal(res.headers["x-keep-res"], "keep-me");
    const parsed = JSON.parse(res.body);
    assert.equal(parsed.method, method);
    assert.equal(parsed.url, "/api/echo?foo=1&bar=two");
    assert.equal(parsed.hop_req, null);
    assert.equal(parsed.keep_req, "ok");
    assert.equal(parsed.body, payload);
    assert.equal(parsed.host, `127.0.0.1:${gw.port}`);
  }

  // Chunked DELETE body (no Content-Length) must also preserve chunked framing.
  const chunkedDelete = await rawRequest(gw.port, {
    method: "DELETE",
    path: "/api/echo?chunked=1",
    headers: {
      "Content-Type": "application/json",
      "Transfer-Encoding": "chunked",
    },
    body: '{"op":"DELETE-chunked"}',
  });
  assert.equal(chunkedDelete.status, 201);
  assert.equal(JSON.parse(chunkedDelete.body).body, '{"op":"DELETE-chunked"}');

  // 4xx passthrough
  const teapot = await rawRequest(gw.port, { path: "/api/teapot" });
  assert.equal(teapot.status, 418);
  assert.equal(JSON.parse(teapot.body).error_code, "teapot_error");

  // Oversized body rejected cleanly with 413 and Connection: close
  const tooBig = await rawRequest(gw.port, {
    method: "POST",
    path: "/api/echo",
    headers: { "Content-Type": "application/json" },
    body: "x".repeat(128),
  });
  assert.equal(tooBig.status, 413);
  assert.equal(tooBig.headers.connection, "close");
  assert.equal(JSON.parse(tooBig.body).error_code, "request_too_large");

  // Upstream unreachable -> 503 chat_upstream_unavailable with CORS echoed and Connection: close
  await upstream.close();
  const origin = `http://127.0.0.1:${gw.port}`;
  const down = await rawRequest(gw.port, { path: "/api/echo", headers: { Origin: origin } });
  assert.equal(down.status, 503);
  assert.equal(down.headers.connection, "close");
  assert.equal(down.headers["access-control-allow-origin"], origin);
  assert.equal(JSON.parse(down.body).error_code, "chat_upstream_unavailable");
});

test("per-route proxy caps, raw path matching, backslash rejection, and Connection end-to-end header protection", async (t) => {
  assert.equal(proxyBodyLimitBytes("/api/chat/state-recovery/archive", "POST"), MAX_STATE_RECOVERY_ARCHIVE_BYTES);
  assert.equal(MAX_STATE_RECOVERY_ARCHIVE_BYTES, 128 * 1024 * 1024);
  assert.equal(proxyBodyLimitBytes("/api/chat/configuration-backup/compare", "POST"), MAX_CONFIGURATION_BACKUP_BODY_BYTES);
  assert.equal(proxyBodyLimitBytes("/api/chat/configuration-backup/restore", "POST"), MAX_CONFIGURATION_BACKUP_BODY_BYTES);
  assert.equal(MAX_CONFIGURATION_BACKUP_BODY_BYTES, 64 * 1024 * 1024);
  assert.equal(proxyBodyLimitBytes("/api/chat/state-recovery/archive", "GET"), CHAT_TURN_MAX_BODY_BYTES);
  assert.equal(proxyBodyLimitBytes("/api/chat/foo/../state-recovery/archive", "POST"), CHAT_TURN_MAX_BODY_BYTES);
  assert.equal(extractRawPathname("/api/chat/foo/../usage-statistics?a=1#b"), "/api/chat/foo/../usage-statistics");

  const seen: Array<{ url: string | undefined; contentLength: string | undefined; contentType: string | undefined; hop: string | undefined }> = [];
  const upstream = await startUpstream((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (c: Buffer) => chunks.push(c));
    req.on("end", () => {
      seen.push({
        url: req.url,
        contentLength: req.headers["content-length"],
        contentType: req.headers["content-type"],
        hop: req.headers["x-hop-req"] as string | undefined,
      });
      if (req.url === "/api/e2e-headers") {
        const body = JSON.stringify({ ok: true });
        res.writeHead(200, {
          "Content-Type": "application/json",
          "Content-Length": String(Buffer.byteLength(body)),
          Connection: "content-length, content-type, x-hop-res",
          "X-Hop-Res": "strip-me",
        });
        res.end(body);
        return;
      }
      res.writeHead(404, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: false, error: "not found" }));
    });
  });
  const gw = await startGateway(upstream.url);
  t.after(async () => {
    await gw.close();
    await upstream.close().catch(() => undefined);
  });

  // Dot-segment path MUST NOT match native /api/chat/usage-statistics; must proxy to upstream (404).
  const dotSeg = await rawRequest(gw.port, {
    method: "POST",
    path: "/api/chat/foo/../usage-statistics",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: true }),
  });
  assert.equal(dotSeg.status, 404);
  assert.equal(seen[0]?.url, "/api/chat/foo/../usage-statistics");

  // Backslash in request target rejected with 400 invalid_request_target.
  const backslash = await rawTcpRequest(
    gw.port,
    `GET /api/chat\\usage-statistics HTTP/1.1\r\nHost: 127.0.0.1:${gw.port}\r\nConnection: close\r\n\r\n`,
  );
  assert.equal(backslash.status, 400);
  assert.equal(JSON.parse(backslash.body).error_code, "invalid_request_target");

  // Connection naming content-length/content-type MUST NOT strip them on request or response.
  const reqBody = JSON.stringify({ ping: 1 });
  const e2e = await rawRequest(gw.port, {
    method: "POST",
    path: "/api/e2e-headers",
    headers: {
      "Content-Type": "application/json",
      "Content-Length": String(Buffer.byteLength(reqBody)),
      Connection: "content-length, content-type, x-hop-req",
      "X-Hop-Req": "strip-me",
    },
    body: reqBody,
  });
  assert.equal(e2e.status, 200);
  assert.equal(seen[1]?.contentLength, String(Buffer.byteLength(reqBody)));
  assert.equal(seen[1]?.contentType, "application/json");
  assert.equal(seen[1]?.hop, undefined);
  assert.equal(e2e.headers["content-type"], "application/json");
  assert.equal(e2e.headers["content-length"], String(Buffer.byteLength(JSON.stringify({ ok: true }))));
  assert.equal(e2e.headers["x-hop-res"], undefined);
});

test("resolveDefaultUsageStatePath matches loopx/paths.py rollout and HOME project exclusions", async (t) => {
  const { mkdir } = await import("node:fs/promises");
  const home = await mkdtemp(path.join(tmpdir(), "loopx-gw-paths-"));
  t.after(() => rm(home, { recursive: true, force: true }));
  const defaultRoot = path.join(home, ".loopx");
  const legacyRoot = path.join(home, ".codex", "loopx");
  await mkdir(path.join(defaultRoot, "runtime", "goals", "g1"), { recursive: true });
  await writeFile(path.join(defaultRoot, "runtime", "goals", "g1", "rollout-event-log.jsonl"), "{}\n", "utf8");
  await writeFile(path.join(defaultRoot, "runtime", "goals", "g1", "rollout-event-log.jsonl.lock"), "", "utf8");
  await mkdir(path.join(defaultRoot, "goals", "g-home"), { recursive: true });
  await writeFile(path.join(defaultRoot, "goals", "g-home", "ACTIVE_GOAL_STATE.md"), "# g-home\n", "utf8");
  await writeFile(
    path.join(defaultRoot, "registry.json"),
    JSON.stringify({ goals: [{ id: "g-home", state_file: ".loopx/goals/g-home/ACTIVE_GOAL_STATE.md" }] }),
    "utf8",
  );
  await writeFile(path.join(defaultRoot, "registry.json.lock"), "", "utf8");
  await mkdir(legacyRoot, { recursive: true });
  await writeFile(path.join(legacyRoot, "usage-ping.json"), "{}", "utf8");

  // Both rollout observations and HOME project's own declared files are excluded,
  // so legacy root wins cleanly instead of throwing a dual-state conflict!
  assert.equal(resolveDefaultUsageStatePath({ HOME: home }), path.join(legacyRoot, "usage-ping.json"));

  // Adding an undeclared file under runtime/goals/g1 MUST trigger dual-state conflict.
  await writeFile(path.join(defaultRoot, "runtime", "goals", "g1", "unexpected.txt"), "x", "utf8");
  assert.throws(() => resolveDefaultUsageStatePath({ HOME: home }), /Both default LoopX runtime roots/);
});

test("SSE reverse proxy flushes chunks incrementally and aborts upstream on client disconnect", async (t) => {
  let releaseSecondChunk: (() => void) | null = null;
  let upstreamClosedResolve: (() => void) | null = null;
  const upstreamClosed = new Promise<void>((resolve) => {
    upstreamClosedResolve = resolve;
  });

  const upstream = await startUpstream((req, res) => {
    if (req.url === "/api/sse-incremental") {
      res.writeHead(200, {
        "Content-Type": "text/event-stream; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Accel-Buffering": "no",
      });
      res.write('id: 1\nevent: delta\ndata: {"n":1}\n\n');
      releaseSecondChunk = () => {
        res.write('id: 2\nevent: turn.completed\ndata: {"n":2}\n\n');
        res.end();
      };
      return;
    }
    if (req.url === "/api/sse-disconnect") {
      res.writeHead(200, { "Content-Type": "text/event-stream; charset=utf-8" });
      res.write("event: open\ndata: {}\n\n");
      req.once("close", () => upstreamClosedResolve?.());
      res.once("close", () => upstreamClosedResolve?.());
      return;
    }
    res.writeHead(404);
    res.end();
  });
  const gw = await startGateway(upstream.url);
  t.after(async () => {
    await gw.close();
    await upstream.close();
  });

  // 1. Verify chunk 1 arrives BEFORE chunk 2 is sent by upstream!
  await new Promise<void>((resolve, reject) => {
    const req = http.get(`http://127.0.0.1:${gw.port}/api/sse-incremental`, (res) => {
      assert.equal(res.statusCode, 200);
      assert.equal(res.headers["x-accel-buffering"], "no");
      assert.match(String(res.headers["content-type"]), /^text\/event-stream/);
      let collected = "";
      let released = false;
      res.on("data", (chunk: Buffer) => {
        collected += chunk.toString("utf8");
        if (!released && collected.includes('data: {"n":1}')) {
          released = true;
          assert.equal(collected.includes('data: {"n":2}'), false);
          releaseSecondChunk?.();
        }
      });
      res.on("end", () => {
        assert.equal(released, true);
        assert.equal(collected.includes('data: {"n":2}'), true);
        resolve();
      });
      res.on("error", reject);
    });
    req.on("error", reject);
  });

  // 2. Verify client disconnect aborts upstream SSE handler cleanly.
  await new Promise<void>((resolve, reject) => {
    let destroyed = false;
    const req = http.get(`http://127.0.0.1:${gw.port}/api/sse-disconnect`, (res) => {
      res.once("data", () => {
        destroyed = true;
        req.destroy();
        resolve();
      });
      res.on("error", (err) => {
        if (destroyed) resolve();
        else reject(err);
      });
    });
    req.on("error", (err) => {
      if (destroyed) resolve();
      else reject(err);
    });
  });
  await Promise.race([
    upstreamClosed,
    new Promise<never>((_, reject) =>
      setTimeout(() => reject(new Error("upstream SSE was not aborted on client disconnect")), 3_000),
    ),
  ]);
});

test("CLI daemon refuses non-loopback --host and non-loopback --upstream", async () => {
  const runCli = (args: string[]) =>
    new Promise<{ code: number | null; stderr: string }>((resolve) => {
      const child = spawn(process.execPath, ["--experimental-strip-types", GATEWAY_SERVER_SCRIPT, ...args], {
        stdio: ["ignore", "pipe", "pipe"],
      });
      let stderr = "";
      child.stderr.on("data", (c: Buffer) => {
        stderr += c.toString("utf8");
      });
      child.on("exit", (code) => resolve({ code, stderr }));
    });

  const badHost = await runCli([
    "--host", "0.0.0.0", "--port", "0", "--upstream", "http://127.0.0.1:18980", "--python-version", "3.12",
  ]);
  assert.notEqual(badHost.code, 0);
  assert.match(badHost.stderr, /loopback --host/);

  const badUpstream = await runCli([
    "--host", "127.0.0.1", "--port", "0", "--upstream", "http://evil.example:80", "--python-version", "3.12",
  ]);
  assert.notEqual(badUpstream.code, 0);
  assert.match(badUpstream.stderr, /loopback/);

  const missingPy = await runCli([
    "--host", "127.0.0.1", "--port", "0", "--upstream", "http://127.0.0.1:18980",
  ]);
  assert.notEqual(missingPy.code, 0);
  assert.match(missingPy.stderr, /--python-version/);
});
