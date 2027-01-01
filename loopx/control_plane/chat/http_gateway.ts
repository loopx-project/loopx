/**
 * Opt-in Node 24 TypeScript HTTP/SSE Gateway for LoopX Chat.
 *
 * Serves routes whose canonical owner is already 100% TypeScript directly
 * in-process (zero Python hop) and transparently reverse-proxies all remaining
 * routes — including live Server-Sent Events streams — to the loopback Python
 * Chat server upstream without changing default startup or ports.
 */

import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { assertLoopbackHttpUrl } from "../oar/loopback_http.ts";
import { MAX_LOCAL_SNAPSHOT_BYTES } from "../effect_runtime_snapshot.ts";
import {
  UsageContextInputError,
  configure,
  configureContext,
  inspect,
  type Context as UsageContext,
  type Env,
} from "../runtime/usage_statistics.ts";
import type { JsonObject } from "../effect_program.ts";
import type { OpenSessionOptions, TsChatOarRuntime } from "./chat_oar_runtime.ts";
import {
  CHAT_OAR_NATIVE_ROUTES,
  CHAT_STORE_NATIVE_ROUTES,
  tryHandleNativeSessionRoute,
  type NativeSessionGatewayDeps,
} from "./http_gateway_sessions.ts";

export const CHAT_GATEWAY_HEALTH_PATH = "/api/chat/gateway/health";
export const CHAT_USAGE_STATISTICS_PATH = "/api/chat/usage-statistics";

export const NATIVE_CHAT_ROUTES: readonly string[] = Object.freeze([
  CHAT_GATEWAY_HEALTH_PATH,
  CHAT_USAGE_STATISTICS_PATH,
]);

// Matches loopx/chat/attachments.py verbatim.
export const CHAT_IMAGE_MAX_COUNT = 20;
export const CHAT_IMAGE_MAX_TOTAL_MB = 40;
export const CHAT_IMAGE_MAX_TOTAL_BYTES = CHAT_IMAGE_MAX_TOTAL_MB * 1024 * 1024;
export const CHAT_JSON_MAX_BYTES = 64_000;
export const CHAT_TURN_MAX_BODY_BYTES =
  CHAT_JSON_MAX_BYTES +
  Math.floor((CHAT_IMAGE_MAX_TOTAL_BYTES + 2) / 3) * 4 +
  CHAT_IMAGE_MAX_COUNT * ("data:image/jpeg;base64,".length + 4);
// Matches loopx/control_plane/effect_runtime_snapshot.ts and state_recovery_io.py.
export const MAX_CONFIGURATION_BACKUP_BODY_BYTES = MAX_LOCAL_SNAPSHOT_BYTES;
export const MAX_STATE_RECOVERY_ARCHIVE_BYTES = 128 * 1024 * 1024;
const STATE_RECOVERY_ARCHIVE_PATH = "/api/chat/state-recovery/archive";
const CONFIGURATION_BACKUP_COMPARE_PATH = "/api/chat/configuration-backup/compare";
const CONFIGURATION_BACKUP_RESTORE_PATH = "/api/chat/configuration-backup/restore";

const DEFAULT_UPSTREAM_HEALTH_TIMEOUT_MS = 1_500;
const USAGE_STATE_FILENAME = "usage-ping.json";
const GLOBAL_REGISTRY_FILENAME = "registry.global.json";
const PROJECT_REGISTRY_FILENAME = "registry.json";
const PROJECT_GOALS_DIRNAME = "goals";
const ACTIVE_GOAL_STATE_FILENAME = "ACTIVE_GOAL_STATE.md";
const DEFAULT_ROLLOUT_EVENT_LOG_NAME = "rollout-event-log.jsonl";
const ROLLOUT_OBSERVATION_FILES = new Set([
  DEFAULT_ROLLOUT_EVENT_LOG_NAME,
  `${DEFAULT_ROLLOUT_EVENT_LOG_NAME}.lock`,
]);
const WORKBENCH_SIBLING_DIRS = new Set(["workbench", "loochat"]);
const GLOBAL_LOCK_OBSERVATION_FILES = new Set([
  `${GLOBAL_REGISTRY_FILENAME}.lock`,
  `${GLOBAL_REGISTRY_FILENAME}.ts-effect.lock`,
  `${GLOBAL_REGISTRY_FILENAME}.ts-recovery.sqlite`,
  `${GLOBAL_REGISTRY_FILENAME}.ts-recovery.sqlite-journal`,
  `${GLOBAL_REGISTRY_FILENAME}.lock.holder`,
  `${GLOBAL_REGISTRY_FILENAME}.lock.holder.json`,
  `${GLOBAL_REGISTRY_FILENAME}.lock.incidents.jsonl`,
]);

const PYTHON_VERSION_RE = /^3\.\d{1,2}$/;
const LOOPBACK_HOST_AUTHORITY = /^(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?$/i;
const UPSTREAM_LOOPBACK_HOSTS = new Set(["127.0.0.1", "[::1]"]);
const HOP_BY_HOP_HEADERS = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);
// RFC 9110 §7.6.1: end-to-end framing/representation headers must never be
// stripped even when listed inside a Connection header.
const END_TO_END_PROTECTED_HEADERS = new Set([
  "content-length",
  "content-type",
  "host",
  "content-encoding",
  "content-range",
]);

const UTF8_FATAL_DECODER = new TextDecoder("utf-8", { fatal: true });

export interface ChatHttpGatewayOptions {
  readonly upstreamUrl: string | URL;
  readonly usageStatePath?: string;
  readonly version?: string;
  readonly pythonVersion: string;
  readonly installChannel?: string;
  readonly env?: Env;
  readonly maxJsonBodyBytes?: number;
  readonly maxProxyBodyBytes?: number;
  readonly upstreamTimeoutMs?: number;
  readonly upstreamHealthTimeoutMs?: number;
  readonly runtimeRoot?: string;
  readonly oarRuntime?: TsChatOarRuntime;
  readonly ownsOarRuntime?: boolean;
  readonly ssePollIntervalMs?: number;
  readonly sseHeartbeatIntervalMs?: number;
  readonly syncTurnWaitTimeoutMs?: number | null;
  readonly steerStartWaitTimeoutMs?: number;
  readonly openSessionDefaults?: (session: JsonObject) => Partial<OpenSessionOptions>;
}

export interface ChatHttpGateway {
  readonly server: http.Server;
  readonly upstreamUrl: URL;
  readonly nativeRoutes: readonly string[];
  readonly startupRecovery?: Promise<number>;
  close(): Promise<void>;
}

function compactText(value: unknown, limit = 600): string {
  return String(value ?? "").trim().replace(/\s+/g, " ").slice(0, limit).trim();
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** Matches loopx/status_server.py is_loopback_host. */
export function isLoopbackHost(host: string): boolean {
  const hostname = host.trim().toLowerCase();
  return hostname === "127.0.0.1" || hostname === "localhost" || hostname === "::1" || hostname === "[::1]";
}

/** Matches loopx/status_server.py loopback_authority. */
export function loopbackAuthority(value: string): readonly [string, number] | null {
  const match = LOOPBACK_HOST_AUTHORITY.exec(value);
  if (match === null) return null;
  const port = match[2] === undefined ? 80 : Number(match[2]);
  if (!Number.isInteger(port) || port < 1 || port > 65_535) return null;
  return [match[1].toLowerCase(), port];
}

/** Matches loopx/chat/server.py _chat_origin_allowed. */
export function isChatOriginAllowed(origin: string, host: readonly [string, number]): boolean {
  if (!origin.startsWith("http://")) return false;
  const parsed = loopbackAuthority(origin.slice("http://".length));
  return parsed !== null && parsed[0] === host[0] && parsed[1] === host[1];
}

/** Matches loopx/chat/server.py chat_cors_response_headers. */
export function chatCorsResponseHeaders(origin: string | null): Record<string, string> {
  if (origin === null) return {};
  return {
    "Access-Control-Allow-Origin": origin,
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    Vary: "Origin",
  };
}

/**
 * Validate an upstream base URL as an explicit IP-literal loopback origin.
 * Reuses assertLoopbackHttpUrl from loopx/control_plane/oar/loopback_http.ts
 * and further refuses userinfo, path/query/hash, missing ports, and DNS names
 * to eliminate SSRF and DNS-rebinding risk.
 */
export function validateUpstreamUrl(rawUrl: string | URL): URL {
  const rawStr = rawUrl instanceof URL ? rawUrl.href : rawUrl;
  const parsed = assertLoopbackHttpUrl(rawUrl);
  if (!UPSTREAM_LOOPBACK_HOSTS.has(parsed.hostname)) {
    throw new Error("Chat gateway upstream must be an IP-literal loopback URL (127.0.0.1 or [::1])");
  }
  if (parsed.username || parsed.password) {
    throw new Error("Chat gateway upstream must not contain credentials");
  }
  if (parsed.search || parsed.hash || (parsed.pathname !== "" && parsed.pathname !== "/")) {
    throw new Error("Chat gateway upstream must be a bare origin URL without path, query, or fragment");
  }
  // WHATWG URL normalizes explicit :80 on http:// to port === "". Check raw
  // authority so http://127.0.0.1:80 succeeds while omitting the port rejects.
  const rawAuthorityMatch = /^http:\/\/(127\.0\.0\.1|\[::1\]):([0-9]{1,5})\/?$/i.exec(rawStr.trim());
  const port = parsed.port ? Number(parsed.port) : rawAuthorityMatch ? Number(rawAuthorityMatch[2]) : NaN;
  if (!Number.isInteger(port) || port < 1 || port > 65_535) {
    throw new Error("Chat gateway upstream must specify an explicit port between 1 and 65535");
  }
  const normalized = new URL(`http://${parsed.hostname}:${port}`);
  if (!normalized.port) {
    Object.defineProperty(normalized, "port", { value: String(port), configurable: true });
  }
  return normalized;
}

function rawHeaderValues(rawHeaders: readonly string[], name: string): string[] {
  const target = name.toLowerCase();
  const values: string[] = [];
  for (let i = 0; i + 1 < rawHeaders.length; i += 2) {
    if (rawHeaders[i].toLowerCase() === target) {
      values.push(rawHeaders[i + 1]);
    }
  }
  return values;
}

function connectionTokenSet(headers: http.IncomingHttpHeaders): Set<string> {
  const tokens = new Set<string>();
  const connection = headers.connection;
  const values = Array.isArray(connection) ? connection : connection ? [connection] : [];
  for (const value of values) {
    for (const part of value.split(",")) {
      const normalized = part.trim().toLowerCase();
      if (normalized) tokens.add(normalized);
    }
  }
  return tokens;
}

function requireFiniteJsonNumbers(value: unknown): void {
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      throw new ValueValidationError("request body must be strict JSON without non-finite numbers");
    }
    return;
  }
  if (Array.isArray(value)) {
    for (const item of value) requireFiniteJsonNumbers(item);
    return;
  }
  if (isPlainObject(value)) {
    for (const entry of Object.values(value)) requireFiniteJsonNumbers(entry);
  }
}

class ValueValidationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ValueValidationError";
  }
}

/** Matches loopx/status_server.py parse_strict_json_object. */
export function parseStrictJsonObject(raw: Buffer): Record<string, unknown> {
  let text: string;
  try {
    text = UTF8_FATAL_DECODER.decode(raw);
  } catch {
    throw new ValueValidationError("request body must be valid UTF-8 JSON");
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    throw new ValueValidationError("request body must be strict JSON");
  }
  requireFiniteJsonNumbers(parsed);
  if (!isPlainObject(parsed)) {
    throw new ValueValidationError("request body must be a JSON object");
  }
  return parsed;
}

function readPackageVersion(): string {
  try {
    const initPath = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../__init__.py");
    const content = fs.readFileSync(initPath, "utf8");
    const match = /__version__\s*=\s*"([^"]+)"/.exec(content);
    if (match?.[1]) return match[1];
  } catch {
    // Fall back when running outside a source checkout layout.
  }
  return "0.0.0";
}

function detectInstallChannel(): string {
  const location = path.resolve(fileURLToPath(import.meta.url));
  const parts = location.split(path.sep);
  if (parts.includes("site-packages") || parts.includes("dist-packages")) return "pip";
  if (parts.includes("releases")) return "local_release";
  const repoRoot = path.resolve(path.dirname(location), "../../..");
  try {
    return fs.existsSync(path.join(repoRoot, ".git")) ? "source" : "unknown";
  } catch {
    return "unknown";
  }
}

function isRedirectedOrNonDir(target: string): boolean {
  try {
    const stat = fs.lstatSync(target);
    return stat.isSymbolicLink() || !stat.isDirectory();
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw error;
  }
}

function isRouteObservation(entryPath: string, name: string): boolean {
  let stat: fs.Stats;
  try {
    stat = fs.lstatSync(entryPath);
  } catch {
    return false;
  }
  if (stat.isSymbolicLink()) return false;
  if (GLOBAL_LOCK_OBSERVATION_FILES.has(name)) return stat.isFile();
  if (name === "lark-consumers" && stat.isDirectory()) {
    const children = fs.readdirSync(entryPath);
    return children.every((child) => {
      if (!/^[0-9a-f]{32}\.lock$/.test(child)) return false;
      const childStat = fs.lstatSync(path.join(entryPath, child));
      return !childStat.isSymbolicLink() && childStat.isFile();
    });
  }
  if (name === "runtime" && stat.isDirectory()) {
    // Matches loopx/paths.py _is_route_observation for rollout-event-log.jsonl(.lock).
    for (const goalsName of fs.readdirSync(entryPath)) {
      const goalsPath = path.join(entryPath, goalsName);
      if (goalsName !== PROJECT_GOALS_DIRNAME) return false;
      let goalsStat: fs.Stats;
      try {
        goalsStat = fs.lstatSync(goalsPath);
      } catch {
        return false;
      }
      if (goalsStat.isSymbolicLink() || !goalsStat.isDirectory()) return false;
      for (const goalName of fs.readdirSync(goalsPath)) {
        const goalPath = path.join(goalsPath, goalName);
        let goalStat: fs.Stats;
        try {
          goalStat = fs.lstatSync(goalPath);
        } catch {
          return false;
        }
        if (goalStat.isSymbolicLink() || !goalStat.isDirectory()) return false;
        for (const entryName of fs.readdirSync(goalPath)) {
          const filePath = path.join(goalPath, entryName);
          let fileStat: fs.Stats;
          try {
            fileStat = fs.lstatSync(filePath);
          } catch {
            return false;
          }
          if (
            fileStat.isSymbolicLink() ||
            !fileStat.isFile() ||
            !ROLLOUT_OBSERVATION_FILES.has(entryName)
          ) {
            return false;
          }
        }
      }
    }
    return true;
  }
  return false;
}

function expandHome(value: string, home: string): string {
  if (value === "~") return home;
  if (value.startsWith("~/") || (process.platform === "win32" && value.startsWith("~\\"))) {
    return path.join(home, value.slice(2));
  }
  return value;
}

function runtimeRootHasMachineState(root: string, isDefaultRoot: boolean, home: string): boolean {
  let stat: fs.Stats;
  try {
    stat = fs.lstatSync(root);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return false;
    throw error;
  }
  if (!stat.isDirectory()) return false;

  // Matches loopx/paths.py _runtime_root_has_machine_state: separate a $HOME
  // project's declared .loopx/registry.json and goals/<goal>/ACTIVE_GOAL_STATE.md
  // dirs from machine-owned state.
  const projectOwned = new Set<string>();
  const projectRegistry = path.join(root, PROJECT_REGISTRY_FILENAME);
  if (isDefaultRoot) {
    let regStat: fs.Stats | null = null;
    try {
      regStat = fs.lstatSync(projectRegistry);
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
    if (regStat !== null && regStat.isFile() && !regStat.isSymbolicLink()) {
      let registry: unknown;
      try {
        registry = JSON.parse(fs.readFileSync(projectRegistry, "utf8"));
      } catch {
        return true; // Unclassified existing state requires an explicit route.
      }
      if (!isPlainObject(registry) || (registry.goals !== undefined && !Array.isArray(registry.goals))) {
        return true;
      }
      projectOwned.add(PROJECT_REGISTRY_FILENAME);
      projectOwned.add(`${PROJECT_REGISTRY_FILENAME}.lock`);
      projectOwned.add(`${PROJECT_REGISTRY_FILENAME}.lock.incidents.jsonl`);
      if (process.platform === "win32") {
        projectOwned.add(`${PROJECT_REGISTRY_FILENAME}.lock.holder`);
        projectOwned.add(`${PROJECT_REGISTRY_FILENAME}.lock.holder.json`);
      }
      const goalRoot = path.resolve(root, PROJECT_GOALS_DIRNAME);
      const declaredDirs = new Set<string>();
      for (const goal of (registry.goals as unknown[] | undefined) ?? []) {
        if (!isPlainObject(goal) || typeof goal.state_file !== "string") continue;
        const expanded = expandHome(goal.state_file, home);
        const statePath = path.isAbsolute(expanded)
          ? path.resolve(expanded)
          : path.resolve(path.dirname(root), expanded);
        if (
          path.basename(statePath) === ACTIVE_GOAL_STATE_FILENAME &&
          path.dirname(path.dirname(statePath)) === goalRoot
        ) {
          declaredDirs.add(path.dirname(statePath));
        }
      }
      try {
        const goalRootStat = fs.lstatSync(goalRoot);
        if (!goalRootStat.isSymbolicLink() && goalRootStat.isDirectory()) {
          const allDeclared = fs.readdirSync(goalRoot).every((childName) => {
            const childPath = path.resolve(goalRoot, childName);
            const childStat = fs.lstatSync(childPath);
            return declaredDirs.has(childPath) && childStat.isDirectory() && !childStat.isSymbolicLink();
          });
          if (allDeclared) {
            projectOwned.add(PROJECT_GOALS_DIRNAME);
          }
        }
      } catch (error) {
        if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
      }
    }
  }

  for (const name of fs.readdirSync(root)) {
    if (projectOwned.has(name)) continue;
    const child = path.join(root, name);
    if (isRouteObservation(child, name)) continue;
    if (isDefaultRoot && WORKBENCH_SIBLING_DIRS.has(name)) {
      const childStat = fs.lstatSync(child);
      if (!childStat.isSymbolicLink() && childStat.isDirectory()) continue;
    }
    return true;
  }
  return false;
}

/**
 * Resolve the machine-local usage-ping.json state path matching
 * loopx/usage_ping.py + loopx/paths.py select_default_runtime_root().
 */
export function resolveDefaultUsageStatePath(env: Env = process.env): string {
  const home = env.HOME || env.USERPROFILE || os.homedir();
  const defaultRoot = path.join(home, ".loopx");
  const legacyRoot = path.join(home, ".codex", "loopx");
  const currentRegistry = path.join(defaultRoot, GLOBAL_REGISTRY_FILENAME);
  const legacyRegistry = path.join(legacyRoot, GLOBAL_REGISTRY_FILENAME);

  for (const registryPath of [currentRegistry, legacyRegistry]) {
    try {
      const stat = fs.lstatSync(registryPath);
      if (stat.isSymbolicLink() || !stat.isFile()) {
        throw new Error("Default LoopX registry path is invalid");
      }
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "ENOENT") throw error;
    }
  }
  if (isRedirectedOrNonDir(defaultRoot) || isRedirectedOrNonDir(legacyRoot)) {
    throw new Error("Default LoopX runtime root must be an unlinked directory");
  }
  const currentHasState = runtimeRootHasMachineState(defaultRoot, true, home);
  const legacyHasState = runtimeRootHasMachineState(legacyRoot, false, home);
  if (currentHasState && legacyHasState) {
    throw new Error("Both default LoopX runtime roots contain state");
  }
  const selectedRoot = legacyHasState ? legacyRoot : defaultRoot;
  return path.join(selectedRoot, USAGE_STATE_FILENAME);
}

function sendJson(
  res: http.ServerResponse,
  payload: Record<string, unknown>,
  status: number,
  origin: string | null,
): void {
  const body = Buffer.from(JSON.stringify(payload), "utf8");
  const headers: Record<string, string | number> = {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": body.byteLength,
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    ...chatCorsResponseHeaders(origin),
  };
  res.writeHead(status, headers);
  res.end(body);
}

function sendError(
  res: http.ServerResponse,
  message: string,
  status: number,
  origin: string | null,
  errorCode?: string,
  extra?: Record<string, unknown>,
): void {
  const payload: Record<string, unknown> = {
    ok: false,
    error: compactText(message),
    ...(extra ?? {}),
  };
  if (errorCode) {
    payload.error_code = compactText(errorCode, 80);
  }
  sendJson(res, payload, status, origin);
}

async function readBoundedBody(req: http.IncomingMessage, maxBytes: number): Promise<Buffer> {
  const contentLengthHeaders = rawHeaderValues(req.rawHeaders, "content-length");
  if (contentLengthHeaders.length > 1) {
    throw new ValueValidationError("duplicate Content-Length header");
  }
  if (contentLengthHeaders.length === 1) {
    const rawLength = contentLengthHeaders[0].trim();
    if (!/^\d+$/.test(rawLength)) {
      throw new ValueValidationError("invalid Content-Length header");
    }
    const declared = Number(rawLength);
    if (!Number.isSafeInteger(declared) || declared <= 0) {
      throw new ValueValidationError("request body is empty");
    }
    if (declared > maxBytes) {
      throw new ValueValidationError("request body is too large");
    }
  }
  const chunks: Buffer[] = [];
  let total = 0;
  for await (const chunk of req) {
    const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    total += buf.byteLength;
    if (total > maxBytes) {
      throw new ValueValidationError("request body is too large");
    }
    chunks.push(buf);
  }
  if (total === 0) {
    throw new ValueValidationError("request body is empty");
  }
  return Buffer.concat(chunks, total);
}

function probeUpstreamHealth(
  upstreamUrl: URL,
  timeoutMs: number,
): Promise<{ readonly reachable: boolean; readonly status: number | null }> {
  return new Promise((resolve) => {
    const hostname = upstreamUrl.hostname.replace(/^\[|\]$/g, "");
    const port = Number(upstreamUrl.port);
    let settled = false;
    const finish = (reachable: boolean, status: number | null) => {
      if (settled) return;
      settled = true;
      resolve({ reachable, status });
    };
    const req = http.request(
      {
        hostname,
        port,
        method: "GET",
        path: "/healthz",
        headers: { Host: upstreamUrl.host },
        agent: false,
        timeout: timeoutMs,
      },
      (res) => {
        res.resume();
        res.once("end", () => finish(true, res.statusCode ?? null));
        res.once("error", () => finish(false, null));
      },
    );
    req.once("timeout", () => {
      req.destroy();
      finish(false, null);
    });
    req.once("error", () => finish(false, null));
    req.end();
  });
}

/** Normalize a raw origin-form request target; reject backslashes, control bytes, and scheme-relative targets. */
function normalizeProxyTarget(rawUrl: string | undefined): string | null {
  if (!rawUrl || !rawUrl.startsWith("/") || rawUrl.startsWith("//")) return null;
  if (/[\r\n\0\\]/.test(rawUrl)) return null;
  return rawUrl;
}

/** Extract the raw pathname before `?`/`#` without dot-segment collapsing (matches Python urlparse(path).path). */
export function extractRawPathname(targetPath: string): string {
  const qIdx = targetPath.indexOf("?");
  const hIdx = targetPath.indexOf("#");
  let end = targetPath.length;
  if (qIdx >= 0 && qIdx < end) end = qIdx;
  if (hIdx >= 0 && hIdx < end) end = hIdx;
  return targetPath.slice(0, end);
}

/** Per-route proxy body limit matching Python Chat handlers (without dot-segment collapsing). */
export function proxyBodyLimitBytes(
  rawPathname: string,
  method: string | undefined,
  defaultCap: number = CHAT_TURN_MAX_BODY_BYTES,
): number {
  if (method === "POST") {
    if (rawPathname === STATE_RECOVERY_ARCHIVE_PATH) return MAX_STATE_RECOVERY_ARCHIVE_BYTES;
    if (
      rawPathname === CONFIGURATION_BACKUP_COMPARE_PATH ||
      rawPathname === CONFIGURATION_BACKUP_RESTORE_PATH
    ) {
      return MAX_CONFIGURATION_BACKUP_BODY_BYTES;
    }
  }
  return defaultCap;
}

function sendEarlyProxyError(
  req: http.IncomingMessage,
  res: http.ServerResponse,
  message: string,
  status: number,
  origin: string | null,
  errorCode: string,
): void {
  if (!res.headersSent && !res.writableEnded) {
    res.setHeader("Connection", "close");
    sendError(res, message, status, origin, errorCode);
  }
  req.resume();
}

function buildUpstreamHeaders(
  req: http.IncomingMessage,
  hostTuple: readonly [string, number],
): http.OutgoingHttpHeaders {
  const skip = new Set(HOP_BY_HOP_HEADERS);
  for (const token of connectionTokenSet(req.headers)) {
    if (!END_TO_END_PROTECTED_HEADERS.has(token)) skip.add(token);
  }
  skip.add("host");
  skip.add("expect");

  const out: http.OutgoingHttpHeaders = {};
  for (const [key, value] of Object.entries(req.headers)) {
    if (value === undefined) continue;
    if (skip.has(key.toLowerCase())) continue;
    out[key] = value;
  }
  // Forward the already-validated loopback Host authority so Python Chat's
  // Origin === Host check stays 1:1 when browsers hit the gateway port.
  // The TCP connection always targets upstreamUrl, never this header.
  out.host = `${hostTuple[0]}:${hostTuple[1]}`;
  // Node disables automatic chunked encoding for methods like DELETE; if the
  // client sent a chunked body without Content-Length, preserve chunked framing.
  if (req.headers["transfer-encoding"] !== undefined && out["content-length"] === undefined) {
    out["transfer-encoding"] = "chunked";
  }
  return out;
}

function copySafeResponseHeaders(
  upstreamRes: http.IncomingMessage,
  res: http.ServerResponse,
): boolean {
  const skip = new Set(HOP_BY_HOP_HEADERS);
  for (const token of connectionTokenSet(upstreamRes.headers)) {
    if (!END_TO_END_PROTECTED_HEADERS.has(token)) skip.add(token);
  }
  const raw = upstreamRes.rawHeaders;
  const headerMap = new Map<string, string[]>();
  for (let i = 0; i + 1 < raw.length; i += 2) {
    const name = raw[i];
    const lower = name.toLowerCase();
    if (skip.has(lower)) continue;
    const list = headerMap.get(lower);
    if (list) list.push(raw[i + 1]);
    else headerMap.set(lower, [raw[i + 1]]);
    // Keep last casing only for non-repeated headers via setHeader below.
  }
  for (const [lower, values] of headerMap) {
    res.setHeader(lower, values.length === 1 ? values[0] : values);
  }
  const contentType = String(upstreamRes.headers["content-type"] ?? "").toLowerCase();
  return contentType.startsWith("text/event-stream");
}

function proxyRequest(
  req: http.IncomingMessage,
  res: http.ServerResponse,
  options: {
    readonly upstreamUrl: URL;
    readonly hostTuple: readonly [string, number];
    readonly origin: string | null;
    readonly maxProxyBodyBytes: number;
    readonly upstreamTimeoutMs?: number;
  },
): void {
  const targetPath = normalizeProxyTarget(req.url);
  if (targetPath === null) {
    sendEarlyProxyError(req, res, "invalid request target", 400, options.origin, "invalid_request_target");
    return;
  }

  const contentLengthHeaders = rawHeaderValues(req.rawHeaders, "content-length");
  if (contentLengthHeaders.length > 1) {
    sendEarlyProxyError(req, res, "duplicate Content-Length header", 400, options.origin, "invalid_content_length");
    return;
  }
  if (contentLengthHeaders.length === 1) {
    const rawLength = contentLengthHeaders[0].trim();
    if (!/^\d+$/.test(rawLength)) {
      sendEarlyProxyError(req, res, "invalid Content-Length header", 400, options.origin, "invalid_content_length");
      return;
    }
    const declared = Number(rawLength);
    if (!Number.isSafeInteger(declared) || declared > options.maxProxyBodyBytes) {
      sendEarlyProxyError(req, res, "request body is too large", 413, options.origin, "request_too_large");
      return;
    }
  }

  const hostname = options.upstreamUrl.hostname.replace(/^\[|\]$/g, "");
  const port = Number(options.upstreamUrl.port);
  let settled = false;
  let receivedHeaders = false;

  const upstreamReq = http.request({
    hostname,
    port,
    method: req.method,
    path: targetPath,
    headers: buildUpstreamHeaders(req, options.hostTuple),
    agent: false,
  });

  const abortOnClientClose = () => {
    if (!res.writableEnded) {
      upstreamReq.destroy();
    }
  };
  res.once("close", abortOnClientClose);

  const failUpstream = () => {
    if (settled) return;
    settled = true;
    res.off("close", abortOnClientClose);
    if (!receivedHeaders && !res.headersSent && !res.writableEnded) {
      sendEarlyProxyError(
        req,
        res,
        "LoopX Chat upstream server is unavailable.",
        503,
        options.origin,
        "chat_upstream_unavailable",
      );
    } else if (!res.writableEnded) {
      res.destroy();
    }
  };

  if (options.upstreamTimeoutMs !== undefined && options.upstreamTimeoutMs > 0) {
    upstreamReq.setTimeout(options.upstreamTimeoutMs, () => {
      if (!receivedHeaders) {
        upstreamReq.destroy(new Error("upstream_timeout"));
      }
    });
  }

  upstreamReq.once("error", failUpstream);

  upstreamReq.once("response", (upstreamRes) => {
    receivedHeaders = true;
    upstreamReq.setTimeout(0);
    res.statusCode = upstreamRes.statusCode ?? 502;
    if (upstreamRes.statusMessage) {
      res.statusMessage = upstreamRes.statusMessage;
    }
    const isSse = copySafeResponseHeaders(upstreamRes, res);
    if (isSse) {
      if (res.getHeader("x-accel-buffering") === undefined) {
        res.setHeader("X-Accel-Buffering", "no");
      }
      if (res.getHeader("cache-control") === undefined) {
        res.setHeader("Cache-Control", "no-store");
      }
      req.socket?.setNoDelay(true);
      res.flushHeaders();
    }

    const onDrain = () => upstreamRes.resume();
    const cleanup = () => {
      res.off("close", abortOnClientClose);
      res.off("drain", onDrain);
    };

    upstreamRes.on("data", (chunk: Buffer) => {
      if (res.writableEnded || res.destroyed) {
        upstreamReq.destroy();
        return;
      }
      const ok = res.write(chunk);
      if (!ok && !upstreamRes.isPaused()) {
        upstreamRes.pause();
        res.once("drain", onDrain);
      }
    });
    upstreamRes.once("end", () => {
      settled = true;
      cleanup();
      if (!res.writableEnded && !res.destroyed) {
        res.end();
      }
    });
    upstreamRes.once("error", () => {
      cleanup();
      failUpstream();
    });
  });

  let streamedBytes = 0;
  let overflowed = false;
  req.on("data", (chunk: Buffer) => {
    if (overflowed || upstreamReq.destroyed) return;
    streamedBytes += chunk.byteLength;
    if (streamedBytes > options.maxProxyBodyBytes) {
      overflowed = true;
      res.off("close", abortOnClientClose);
      upstreamReq.destroy();
      if (!res.headersSent && !res.writableEnded) {
        res.setHeader("Connection", "close");
        sendError(res, "request body is too large", 413, options.origin, "request_too_large");
      }
      req.resume();
      return;
    }
    const ok = upstreamReq.write(chunk);
    if (!ok && !req.isPaused()) {
      req.pause();
      upstreamReq.once("drain", () => req.resume());
    }
  });
  req.once("end", () => {
    if (!overflowed && !upstreamReq.destroyed) {
      upstreamReq.end();
    }
  });
  req.once("error", () => {
    if (!upstreamReq.destroyed) {
      upstreamReq.destroy();
    }
  });
}

function proxyBufferedRequest(
  req: http.IncomingMessage,
  res: http.ServerResponse,
  body: Buffer,
  options: {
    readonly upstreamUrl: URL;
    readonly hostTuple: readonly [string, number];
    readonly origin: string | null;
    readonly upstreamTimeoutMs?: number;
  },
): void {
  if (res.destroyed || req.destroyed) return;
  const targetPath = normalizeProxyTarget(req.url);
  if (targetPath === null) {
    sendEarlyProxyError(req, res, "invalid request target", 400, options.origin, "invalid_request_target");
    return;
  }

  const headers = buildUpstreamHeaders(req, options.hostTuple);
  delete headers["transfer-encoding"];
  headers["content-length"] = body.byteLength;

  const hostname = options.upstreamUrl.hostname.replace(/^\[|\]$/g, "");
  const port = Number(options.upstreamUrl.port);
  let settled = false;
  let receivedHeaders = false;

  const upstreamReq = http.request({
    hostname,
    port,
    method: req.method,
    path: targetPath,
    headers,
    agent: false,
  });

  const abortOnClientClose = () => {
    if (!res.writableEnded) {
      upstreamReq.destroy();
    }
  };
  res.once("close", abortOnClientClose);

  const failUpstream = () => {
    if (settled) return;
    settled = true;
    res.off("close", abortOnClientClose);
    if (!receivedHeaders && !res.headersSent && !res.writableEnded) {
      sendEarlyProxyError(
        req,
        res,
        "LoopX Chat upstream server is unavailable.",
        503,
        options.origin,
        "chat_upstream_unavailable",
      );
    } else if (!res.writableEnded) {
      res.destroy();
    }
  };

  if (options.upstreamTimeoutMs !== undefined && options.upstreamTimeoutMs > 0) {
    upstreamReq.setTimeout(options.upstreamTimeoutMs, () => {
      if (!receivedHeaders) {
        upstreamReq.destroy(new Error("upstream_timeout"));
      }
    });
  }

  upstreamReq.once("error", failUpstream);
  upstreamReq.once("response", (upstreamRes) => {
    receivedHeaders = true;
    upstreamReq.setTimeout(0);
    res.statusCode = upstreamRes.statusCode ?? 502;
    if (upstreamRes.statusMessage) {
      res.statusMessage = upstreamRes.statusMessage;
    }
    const isSse = copySafeResponseHeaders(upstreamRes, res);
    if (isSse) {
      if (res.getHeader("x-accel-buffering") === undefined) {
        res.setHeader("X-Accel-Buffering", "no");
      }
      if (res.getHeader("cache-control") === undefined) {
        res.setHeader("Cache-Control", "no-store");
      }
      req.socket?.setNoDelay(true);
      res.flushHeaders();
    }

    const onDrain = () => upstreamRes.resume();
    const cleanup = () => {
      res.off("close", abortOnClientClose);
      res.off("drain", onDrain);
    };

    upstreamRes.on("data", (chunk: Buffer) => {
      if (res.writableEnded || res.destroyed) {
        upstreamReq.destroy();
        return;
      }
      const ok = res.write(chunk);
      if (!ok && !upstreamRes.isPaused()) {
        upstreamRes.pause();
        res.once("drain", onDrain);
      }
    });
    upstreamRes.once("end", () => {
      settled = true;
      cleanup();
      if (!res.writableEnded && !res.destroyed) {
        res.end();
      }
    });
    upstreamRes.once("error", () => {
      cleanup();
      failUpstream();
    });
  });

  upstreamReq.end(body);
}

export function createChatHttpGateway(options: ChatHttpGatewayOptions): ChatHttpGateway {
  const upstreamUrl = validateUpstreamUrl(options.upstreamUrl);
  if (typeof options.pythonVersion !== "string" || !PYTHON_VERSION_RE.test(options.pythonVersion)) {
    throw new Error("Chat gateway requires a valid pythonVersion (e.g. 3.12)");
  }
  const env = options.env ?? process.env;
  const maxJsonBodyBytes = options.maxJsonBodyBytes ?? CHAT_JSON_MAX_BYTES;
  const explicitMaxProxyBodyBytes = options.maxProxyBodyBytes;
  const upstreamHealthTimeoutMs = options.upstreamHealthTimeoutMs ?? DEFAULT_UPSTREAM_HEALTH_TIMEOUT_MS;
  const version = options.version ?? readPackageVersion();
  const pythonVersion = options.pythonVersion;
  const channel = options.installChannel ?? detectInstallChannel();
  const oarRuntime = options.oarRuntime;
  const ownsOarRuntime = options.ownsOarRuntime === true;
  const effectiveRuntimeRoot = options.runtimeRoot
    ? path.resolve(options.runtimeRoot)
    : oarRuntime?.runtimeRoot;
  const activeSseControllers = new Set<AbortController>();
  const activeSseTasks = new Set<Promise<void>>();
  let closing = false;
  const startupRecovery = oarRuntime
    ? oarRuntime.recoverDeadExecutionTurns().catch(() => 0)
    : undefined;
  const nativeRoutes: readonly string[] = Object.freeze([
    ...NATIVE_CHAT_ROUTES,
    ...(effectiveRuntimeRoot ? CHAT_STORE_NATIVE_ROUTES : []),
    ...(oarRuntime ? CHAT_OAR_NATIVE_ROUTES : []),
  ]);

  const usageContext = (): UsageContext => ({
    env,
    version,
    python: pythonVersion,
    channel,
  });

  // Machine-local usage-ping.json is deliberately independent of any Goal runtime root.
  const usageStatePath = (): string => options.usageStatePath ?? resolveDefaultUsageStatePath(env);

  const handleUsageGet = async (res: http.ServerResponse, origin: string | null): Promise<void> => {
    try {
      const projection = await inspect(usageStatePath(), usageContext());
      sendJson(res, projection as unknown as Record<string, unknown>, 200, origin);
    } catch {
      sendError(
        res,
        "Usage settings unavailable; use loopx usage-ping status in the terminal.",
        503,
        origin,
        "usage_settings_unavailable",
      );
    }
  };

  const handleUsagePost = async (
    req: http.IncomingMessage,
    res: http.ServerResponse,
    origin: string | null,
  ): Promise<void> => {
    let body: Record<string, unknown>;
    try {
      const raw = await readBoundedBody(req, maxJsonBodyBytes);
      body = parseStrictJsonObject(raw);
    } catch (error) {
      sendError(res, error instanceof Error ? error.message : "invalid request body", 400, origin, "invalid_usage_settings");
      return;
    }

    const keys = Object.keys(body);
    let action: "context" | "acknowledge" | "enable" | "disable";
    if (keys.length === 1 && keys[0] === "context" && typeof body.context === "string") {
      action = "context";
    } else if (keys.length === 1 && keys[0] === "notice" && isPlainObject(body.notice)) {
      action = "acknowledge";
    } else if (keys.length === 1 && keys[0] === "enabled" && typeof body.enabled === "boolean") {
      action = body.enabled ? "enable" : "disable";
    } else {
      sendError(
        res,
        "provide either a boolean enabled or the displayed notice",
        400,
        origin,
        "invalid_usage_settings",
      );
      return;
    }

    try {
      const statePath = usageStatePath();
      const ctx = usageContext();
      const projection =
        action === "context"
          ? await configureContext(statePath, ctx, body.context)
          : action === "acknowledge"
            ? await configure(statePath, ctx, "acknowledge", body.notice)
            : await configure(statePath, ctx, action);
      sendJson(res, projection as unknown as Record<string, unknown>, 200, origin);
    } catch (error) {
      if (error instanceof UsageContextInputError) {
        sendError(
          res,
          "Invalid device deployment context; see the usage-ping reference.",
          400,
          origin,
          "invalid_usage_settings",
        );
        return;
      }
      sendError(
        res,
        "Usage settings unavailable; use loopx usage-ping status in the terminal.",
        503,
        origin,
        "usage_settings_unavailable",
      );
    }
  };

  const server = http.createServer((req, res) => {
    const hosts = rawHeaderValues(req.rawHeaders, "host");
    const origins = rawHeaderValues(req.rawHeaders, "origin");
    const hostTuple = hosts.length === 1 ? loopbackAuthority(hosts[0]) : null;
    if (
      hostTuple === null ||
      origins.length > 1 ||
      (origins.length === 1 && !isChatOriginAllowed(origins[0], hostTuple))
    ) {
      sendError(res, "LoopX Chat requires a loopback Host and an allowed browser origin.", 403, null);
      return;
    }
    const origin = origins.length === 1 ? origins[0] : null;

    if (closing) {
      res.setHeader("Connection", "close");
      sendError(res, "LoopX Chat gateway is shutting down.", 503, origin, "chat_gateway_closing");
      req.resume();
      return;
    }

    if (req.method === "OPTIONS") {
      res.writeHead(204, chatCorsResponseHeaders(origin));
      res.end();
      return;
    }

    const targetPath = normalizeProxyTarget(req.url);
    if (targetPath === null) {
      sendEarlyProxyError(req, res, "invalid request target", 400, origin, "invalid_request_target");
      return;
    }
    const rawPathname = extractRawPathname(targetPath);

    if (rawPathname === CHAT_GATEWAY_HEALTH_PATH && req.method === "GET") {
      void probeUpstreamHealth(upstreamUrl, upstreamHealthTimeoutMs).then((upstream) => {
        sendJson(
          res,
          {
            ok: true,
            schema_version: "loopx_chat_http_gateway_health_v0",
            native_routes: [...nativeRoutes],
            upstream: {
              url: upstreamUrl.origin,
              reachable: upstream.reachable,
              status: upstream.status,
            },
          },
          200,
          origin,
        );
      });
      return;
    }

    if (rawPathname === CHAT_USAGE_STATISTICS_PATH) {
      if (req.method === "GET") {
        void handleUsageGet(res, origin);
        return;
      }
      if (req.method === "POST") {
        void handleUsagePost(req, res, origin);
        return;
      }
      // Match Python ChatRequestHandler 1:1 (PUT and other methods return upstream 501).
    }

    const doProxy = (
      proxyReq: http.IncomingMessage,
      proxyRes: http.ServerResponse,
      proxyOrigin: string | null,
    ) => {
      proxyRequest(proxyReq, proxyRes, {
        upstreamUrl,
        hostTuple,
        origin: proxyOrigin,
        maxProxyBodyBytes:
          explicitMaxProxyBodyBytes ??
          proxyBodyLimitBytes(rawPathname, proxyReq.method, CHAT_TURN_MAX_BODY_BYTES),
        upstreamTimeoutMs: options.upstreamTimeoutMs,
      });
    };

    if (effectiveRuntimeRoot) {
      const deps: NativeSessionGatewayDeps = {
        runtimeRoot: effectiveRuntimeRoot,
        oarRuntime,
        maxJsonBodyBytes,
        maxTurnBodyBytes: explicitMaxProxyBodyBytes ?? CHAT_TURN_MAX_BODY_BYTES,
        ssePollIntervalMs: options.ssePollIntervalMs,
        sseHeartbeatIntervalMs: options.sseHeartbeatIntervalMs,
        syncTurnWaitTimeoutMs: options.syncTurnWaitTimeoutMs,
        steerStartWaitTimeoutMs: options.steerStartWaitTimeoutMs,
        openSessionDefaults: options.openSessionDefaults,
        activeSseControllers,
        activeSseTasks,
        isClosing: () => closing,
        corsHeaders: chatCorsResponseHeaders,
        sendJson,
        sendError,
        readBoundedBody,
        parseStrictJsonObject,
        proxy: doProxy,
        proxyBuffered: (proxyReq, proxyRes, body, proxyOrigin) => {
          proxyBufferedRequest(proxyReq, proxyRes, body, {
            upstreamUrl,
            hostTuple,
            origin: proxyOrigin,
            upstreamTimeoutMs: options.upstreamTimeoutMs,
          });
        },
      };
      if (tryHandleNativeSessionRoute(deps, req, res, rawPathname, targetPath, origin)) {
        return;
      }
    }

    doProxy(req, res, origin);
  });

  const close = async (): Promise<void> => {
    closing = true;
    const serverClosePromise = new Promise<void>((resolve, reject) => {
      server.close((error) => {
        if (error && (error as NodeJS.ErrnoException).code !== "ERR_SERVER_NOT_RUNNING") {
          reject(error);
        } else {
          resolve();
        }
      });
    });
    for (const controller of activeSseControllers) {
      controller.abort();
    }
    activeSseControllers.clear();
    if (activeSseTasks.size > 0) {
      await Promise.allSettled([...activeSseTasks]);
    }
    if (startupRecovery) {
      await startupRecovery;
    }
    if (ownsOarRuntime && oarRuntime) {
      await oarRuntime.close();
    }
    server.closeAllConnections?.();
    await serverClosePromise;
  };

  return {
    server,
    upstreamUrl,
    nativeRoutes,
    ...(startupRecovery ? { startupRecovery } : {}),
    close,
  };
}
