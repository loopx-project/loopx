/**
 * Standalone persistent Node 24 loopback NDJSON/TCP daemon for `OarSessionHub`.
 *
 * Intentionally decoupled from `effect_runtime_server.ts` so long-lived OAR
 * agent sessions survive short-RPC control-plane restarts and idle shutdowns,
 * while living in the same TypeScript codebase and sharing LoopX's in-process
 * authority stores and `serveMcpTools` bridge.
 *
 * Supports both unary NDJSON RPCs and live streaming RPCs (`oar.prompt_stream`),
 * flushing `{"stream":true,"request_id":...,"event":...}\n` frames in real time
 * before the terminal `{"ok":true,"request_id":...,"result":...}\n` frame.
 */
import { encodeOarCollection } from "./session_wire.ts";
import { execFileSync } from "node:child_process";
import { timingSafeEqual } from "node:crypto";
import { writeSync } from "node:fs";
import { realpath } from "node:fs/promises";
import { createServer, type Socket } from "node:net";
import { isAbsolute, resolve } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { effectRuntimeErrorPayload, EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { atomicWriteJson, withFileMutationLock } from "../effect_runtime_io.ts";
import { retireRuntime } from "../effect_runtime_compile_cache.ts";
import { isSupportedOarNodeVersion } from "../runtime/node_version.ts";
import { requireNonEmptyString } from "../runtime_decode.ts";
import {
  OarSessionHub,
  decodeAnswerQuestionParams,
  decodeOarEnvironment,
  decodeOpenSessionParams,
  decodeSendPromptParams,
  decodeSteeringInput,
  type DeliverPromptParams,
  type StreamEventSink,
} from "./session_hub.ts";
import { OarSessionSqliteStore } from "./session_sqlite_store.ts";

export const OAR_HOST_INFO_SCHEMA = "loopx_oar_session_host_info_v0";
const STARTUP_ERROR_SCHEMA = "loopx_oar_session_host_startup_error_v0";
const DEFAULT_IDLE_MS = 10 * 60 * 1_000;
const MAX_REQUEST_BYTES = 8 * 1024 * 1024;
const MAX_INFLIGHT_PER_SOCKET = 64;
const RESERVED_CONTROL_SLOTS = 8;
const CONTROL_METHODS = new Set([
  "oar.abort", "oar.answer_question", "oar.close_session", "oar.shutdown",
  "oar.steer_or_queue", "oar.stop_task", "oar.withdraw",
]);
const MAX_STREAM_BACKPRESSURE_BYTES = 64 * 1024 * 1024;
const SHUTDOWN_DRAIN_TIMEOUT_MS = 5_000;

function parseArg(name: string): string {
  const index = process.argv.indexOf(name);
  if (index < 0 || index + 1 >= process.argv.length) {
    throw new Error(`missing ${name}`);
  }
  return requireNonEmptyString(process.argv[index + 1], name);
}

function failStartup(code: string, message: string): never {
  writeSync(
    2,
    `${JSON.stringify({ schema_version: STARTUP_ERROR_SCHEMA, code, message })}\n`,
  );
  process.exit(2);
}

function parseIdleMs(raw: string | undefined): number {
  if (raw === undefined) return DEFAULT_IDLE_MS;
  if (!/^[0-9]+$/.test(raw)) {
    failStartup("invalid_idle_timeout", "LOOPX_OAR_HOST_IDLE_MS must be a positive integer");
  }
  const parsed = Number(raw);
  if (!Number.isSafeInteger(parsed) || parsed < 1 || parsed > 2 ** 31 - 1) {
    failStartup("invalid_idle_timeout", "LOOPX_OAR_HOST_IDLE_MS out of bounds");
  }
  return parsed;
}

if (!isSupportedOarNodeVersion(process.versions.node)) {
  failStartup(
    "node_unsupported",
    `LoopX OAR Session Host requires Node.js 24.21.0 or newer (observed ${process.versions.node})`,
  );
}

const infoPath = parseArg("--info");
const fingerprint = parseArg("--fingerprint");
// Python owns the native private-IO ACL contract. Never discover an interpreter
// from the daemon PATH (which may differ from the launching Core installation).
const locatorPython = process.platform === "win32" ? parseArg("--python") : undefined;
if (locatorPython !== undefined && !isAbsolute(locatorPython)) {
  failStartup("invalid_python_path", "OAR locator permissions require an absolute Python executable");
}
function prepareLocatorTemporary(temporary: string): void {
  if (locatorPython === undefined) return;
  execFileSync(locatorPython, [
    "-I", resolve(import.meta.dirname, "../runtime/private_permissions.py"),
    "--protect-locator", temporary,
  ], { timeout: 5_000, windowsHide: true, stdio: "ignore" });
}
const token = requireNonEmptyString(process.env.LOOPX_OAR_HOST_TOKEN, "OAR host token");
delete process.env.LOOPX_OAR_HOST_TOKEN;
const tokenBytes = Buffer.from(token, "utf8");

function isValidToken(candidate: unknown): boolean {
  if (typeof candidate !== "string") return false;
  const candidateBytes = Buffer.from(candidate, "utf8");
  if (candidateBytes.length !== tokenBytes.length) return false;
  return timingSafeEqual(candidateBytes, tokenBytes);
}
const idleMs = parseIdleMs(process.env.LOOPX_OAR_HOST_IDLE_MS);
const sessionsDbPath = process.env.LOOPX_OAR_SESSIONS_DB?.trim() || undefined;
const legacyChatSessionsDir = process.env.LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR?.trim() || undefined;

const sessionStore = sessionsDbPath ? new OarSessionSqliteStore(sessionsDbPath) : null;
const hub = new OarSessionHub({ sessionStore, legacyChatSessionsDir });
let shutdownRequested = false;
let pendingRequests = 0;
let idleTimer: ReturnType<typeof setTimeout> | undefined;
let resolveDrain: (() => void) | undefined;
let publicationComplete = false;
let resolvePublication!: () => void;
const publicationReady = new Promise<void>((resolve) => {
  resolvePublication = resolve;
});

const sockets = new Set<Socket>();
const activeSockets = new Set<Socket>();
// A managed Workbench socket may multiplex multiple sessions and owns each
// session's lifetime until explicit close or socket disconnect.
interface SocketWorkbenchOwnership {
  readonly pendingOpens: Set<AbortController>;
  readonly sessions: Map<string, AbortController>;
}
const workbenchOwners = new WeakMap<Socket, SocketWorkbenchOwnership>();
const workbenchSessionSockets = new Map<string, Socket>();

function getOrCreateWorkbenchOwnership(socket: Socket): SocketWorkbenchOwnership {
  let ownership = workbenchOwners.get(socket);
  if (!ownership) {
    ownership = { pendingOpens: new Set(), sessions: new Map() };
    workbenchOwners.set(socket, ownership);
  }
  return ownership;
}

function hasActiveWorkbenchOwnership(socket: Socket): boolean {
  const ownership = workbenchOwners.get(socket);
  return Boolean(ownership && (ownership.pendingOpens.size > 0 || ownership.sessions.size > 0));
}

function cleanupWorkbenchOwnershipIfEmpty(socket: Socket): void {
  const ownership = workbenchOwners.get(socket);
  if (ownership && ownership.pendingOpens.size === 0 && ownership.sessions.size === 0) {
    workbenchOwners.delete(socket);
  }
}

function detachWorkbenchSession(sessionKey: string): void {
  const ownerSocket = workbenchSessionSockets.get(sessionKey);
  if (!ownerSocket) return;
  workbenchSessionSockets.delete(sessionKey);
  const ownership = workbenchOwners.get(ownerSocket);
  if (ownership) {
    ownership.sessions.delete(sessionKey);
    cleanupWorkbenchOwnershipIfEmpty(ownerSocket);
  }
}

function abortWorkbenchOwnership(socket: Socket): void {
  const ownership = workbenchOwners.get(socket);
  if (!ownership) return;
  workbenchOwners.delete(socket);
  for (const controller of ownership.pendingOpens) controller.abort();
  for (const [sessionKey, controller] of ownership.sessions.entries()) {
    if (workbenchSessionSockets.get(sessionKey) === socket) {
      workbenchSessionSockets.delete(sessionKey);
    }
    controller.abort();
  }
  ownership.pendingOpens.clear();
  ownership.sessions.clear();
}

function resetIdleTimer(server: ReturnType<typeof createServer>): void {
  clearTimeout(idleTimer);
  idleTimer = undefined;
  // Never idle-exit while any OAR session or RPC request is active.
  if (
    !publicationComplete ||
    pendingRequests > 0 ||
    hub.activeSessionCount > 0 ||
    shutdownRequested ||
    !server.listening
  ) {
    return;
  }
  idleTimer = setTimeout(() => {
    idleTimer = undefined;
    server.close();
    for (const socket of sockets) socket.destroy();
  }, idleMs);
  idleTimer.unref();
}

async function handleMethod(
  method: string,
  params: JsonObject,
  socket: Socket,
  keepAlive: boolean,
  streamSink?: StreamEventSink,
): Promise<Record<string, unknown>> {
  switch (method) {
    case "oar.health":
      return hub.health();
    case "oar.list_runtimes":
      return hub.listRuntimes();
    case "oar.list_sessions":
      return hub.listSessions();
    case "oar.list_persisted_sessions": {
      const statusRaw = typeof params.status === "string" ? params.status : undefined;
      if (statusRaw !== undefined && statusRaw !== "open" && statusRaw !== "closed" && statusRaw !== "unknown") {
        throw new EffectRuntimeRequestError(
          "status must be 'open', 'closed', or 'unknown'",
          "invalid_request",
        );
      }
      return hub.listPersistedSessions({
        ...(typeof params.limit === "number" ? { limit: params.limit } : {}),
        ...(statusRaw ? { status: statusRaw } : {}),
      });
    }
    case "oar.read_persisted_session": {
      const legacyOffset = params.legacy_offset ?? params.legacyOffset;
      if (legacyOffset !== undefined && (typeof legacyOffset !== "number" || !Number.isSafeInteger(legacyOffset) || legacyOffset < 0)) {
        throw new EffectRuntimeRequestError("legacy_offset must be a nonnegative byte offset", "invalid_request");
      }
      return hub.readPersistedSession(
        requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key"),
        {
          ...(legacyOffset !== undefined ? { legacyOffset } : {}),
          ...(typeof (params.after_seq ?? params.afterSeq) === "number"
            ? { afterSeq: Number(params.after_seq ?? params.afterSeq) }
            : {}),
          ...(typeof params.limit === "number" ? { limit: params.limit } : {}),
          ...(typeof (params.legacy_chat_sessions_dir ?? params.legacyChatSessionsDir) === "string"
            ? {
                legacyChatSessionsDir: String(
                  params.legacy_chat_sessions_dir ?? params.legacyChatSessionsDir,
                ),
              }
            : {}),
        },
      );
    }
    case "oar.probe_runtime":
      return hub.probeRuntime(requireNonEmptyString(params.runtime_id, "runtime_id"), {
        clientEnvironment: decodeOarEnvironment(params.clientEnvironment),
        ...(typeof params.cwd === "string" ? { cwd: params.cwd } : {}),
        ...(params.include_models === true ? { includeModels: true } : {}),
        ...(typeof params.executable_path === "string" ? { executablePath: params.executable_path } : {}),
      });
    case "oar.probe_all_runtimes":
      return hub.probeAllRuntimes({
        clientEnvironment: decodeOarEnvironment(params.clientEnvironment),
        ...(Array.isArray(params.runtime_ids)
          ? { runtimeIds: params.runtime_ids.filter((v): v is string => typeof v === "string") }
          : {}),
        ...(typeof params.cwd === "string" ? { cwd: params.cwd } : {}),
        ...(params.include_models === true ? { includeModels: true } : {}),
      });
    case "oar.open_session": {
      const options = decodeOpenSessionParams(params);
      if (!options.workbenchEnvironment) {
        if (params.cancelOpenOnDisconnect !== true) return hub.openSession(options);
        // A bounded Turn can abandon a slow handshake before it receives a handle.
        // Once acknowledged, ordinary Core sessions remain independently resumable.
        const pending = new AbortController();
        const abandon = () => pending.abort();
        socket.once("end", abandon).once("close", abandon);
        if (socket.destroyed || socket.readableEnded) abandon();
        else socket.resume();
        try {
          return await hub.openSession(options, pending.signal);
        } finally {
          socket.off("end", abandon).off("close", abandon);
        }
      }
      if (!keepAlive) {
        throw new EffectRuntimeRequestError("Workbench requires a keep-alive session owner socket", "invalid_request");
      }
      const ownership = getOrCreateWorkbenchOwnership(socket);
      const owner = new AbortController();
      ownership.pendingOpens.add(owner);
      if (socket.destroyed || socket.readableEnded) owner.abort();
      try {
        const opened = await hub.openSession(options, owner.signal);
        const sessionKey = String(opened.session_key);
        ownership.pendingOpens.delete(owner);
        if (owner.signal.aborted || socket.destroyed || socket.readableEnded) {
          await hub.closeSession(sessionKey).catch(() => {});
          cleanupWorkbenchOwnershipIfEmpty(socket);
          throw new EffectRuntimeRequestError("Workbench session owner socket closed during open", "transport_lost");
        }
        ownership.sessions.set(sessionKey, owner);
        workbenchSessionSockets.set(sessionKey, socket);
        return opened;
      } catch (error) {
        ownership.pendingOpens.delete(owner);
        cleanupWorkbenchOwnershipIfEmpty(socket);
        throw error;
      }
    }
    case "oar.prompt":
      return hub.sendPrompt(decodeSendPromptParams(params));
    case "oar.prompt_stream": {
      const promptParams = decodeSendPromptParams(params);
      const closeOnDisconnect = (params.close_on_disconnect ?? params.closeOnDisconnect) === true;
      if (!closeOnDisconnect) {
        return hub.sendPrompt(promptParams, streamSink);
      }
      if (socket.destroyed || socket.readableEnded) {
        if (!hub.hasActiveTurn(promptParams.sessionKey)) {
          detachWorkbenchSession(promptParams.sessionKey);
          await hub.closeSession(promptParams.sessionKey).catch(() => {});
        }
        throw new EffectRuntimeRequestError("OAR stream client disconnected", "transport_lost");
      }
      let closePromise: Promise<unknown> | null = null;
      const onDisconnect = (): void => {
        if (closePromise !== null) return;
        detachWorkbenchSession(promptParams.sessionKey);
        closePromise = hub.closeSession(promptParams.sessionKey).catch(() => {});
      };
      socket.once("end", onDisconnect).once("close", onDisconnect);
      try {
        return await hub.sendPrompt(promptParams, streamSink);
      } finally {
        socket.off("end", onDisconnect).off("close", onDisconnect);
        if (closePromise !== null) {
          await closePromise;
        }
      }
    }
    case "oar.deliver":
      return hub.deliver({
        sessionKey: requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key"),
        input: requireNonEmptyString(params.input, "input"),
        ...(typeof (params.input_id ?? params.inputId) === "string"
          ? { inputId: String(params.input_id ?? params.inputId) }
          : {}),
        ...(typeof params.when === "string" ? { when: params.when as DeliverPromptParams["when"] } : {}),
        ...(typeof (params.max_wait_ms ?? params.maxWaitMs) === "number"
          ? { maxWaitMs: Number(params.max_wait_ms ?? params.maxWaitMs) }
          : {}),
      });
    case "oar.steer_or_queue":
      return hub.steerOrQueue({
        sessionKey: requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key"),
        ...decodeSteeringInput(params.input),
        ...(typeof (params.input_id ?? params.inputId) === "string"
          ? { inputId: String(params.input_id ?? params.inputId) }
          : {}),
        ...(typeof (params.expected_turn_id ?? params.expectedTurnId) === "string"
          ? { expectedTurnId: String(params.expected_turn_id ?? params.expectedTurnId) }
          : {}),
        ...((params.require_steer ?? params.requireSteer) === true ? { requireSteer: true } : {}),
      });
    case "oar.withdraw":
      return hub.withdraw(
        requireNonEmptyString(params.session_key, "session_key"),
        requireNonEmptyString(params.input_id, "input_id"),
      );
    case "oar.abort": {
      const expectedTurnId = params.expected_turn_id !== undefined ? params.expected_turn_id : params.expectedTurnId;
      return hub.abortTurn(
        requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key"),
        expectedTurnId === undefined ? undefined : requireNonEmptyString(expectedTurnId, "expected_turn_id"),
      );
    }
    case "oar.stop_task":
      return hub.stopTask(
        requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key"),
        requireNonEmptyString(params.task_id ?? params.taskId, "task_id"),
      );
    case "oar.compact":
      return hub.compactSession({
        sessionKey: requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key"),
        ...(typeof (params.timeout_ms ?? params.timeoutMs) === "number"
          ? { timeoutMs: Number(params.timeout_ms ?? params.timeoutMs) }
          : {}),
      });
    case "oar.answer_question":
      return hub.answerQuestion(decodeAnswerQuestionParams(params));
    case "oar.read_records":
      return hub.readRecords({
        sessionKey: requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key"),
        ...(typeof (params.after_seq ?? params.afterSeq) === "number"
          ? { afterSeq: Number(params.after_seq ?? params.afterSeq) }
          : {}),
        ...(typeof params.limit === "number" ? { limit: params.limit } : {}),
        ...((params.include_view ?? params.includeView) === true ? { includeView: true } : {}),
        ...((params.include_conversation ?? params.includeConversation) === true
          ? { includeConversation: true }
          : {}),
        ...((params.include_tasks ?? params.includeTasks) === true ? { includeTasks: true } : {}),
      });
    case "oar.session_telemetry":
      return hub.sessionTelemetry(requireNonEmptyString(params.session_key, "session_key"), params.status_only === true);
    case "oar.sync_goal":
      return hub.syncGoal({
        sessionKey: requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key"),
        objective: requireNonEmptyString(params.objective, "objective"),
        ...(typeof params.status === "string" ? { status: params.status } : {}),
        ...(typeof (params.token_budget ?? params.tokenBudget) === "number"
          ? { tokenBudget: Number(params.token_budget ?? params.tokenBudget) }
          : {}),
      });
    case "oar.close_session": {
      const sessionKey = requireNonEmptyString(params.session_key ?? params.sessionKey, "session_key");
      detachWorkbenchSession(sessionKey);
      return hub.closeSession(sessionKey);
    }
    case "oar.shutdown": {
      shutdownRequested = true;
      const disposed = await hub.disposeAll();
      return {
        schema_version: "loopx_oar_session_host_shutdown_v0",
        status: "shutting_down",
        disposed_sessions: disposed,
      };
    }
    default:
      throw new EffectRuntimeRequestError(`Unknown OAR host method: ${method}`, "unknown_method");
  }
}

function writeSocketFrame(socket: Socket, frame: string): boolean {
  if (socket.destroyed || !socket.writable) return false;
  if (socket.writableLength > MAX_STREAM_BACKPRESSURE_BYTES) {
    socket.destroy();
    return false;
  }
  try {
    socket.write(frame);
    return true;
  } catch {
    socket.destroy();
    return false;
  }
}

const SOCKET_DRAIN_FORCE_CLOSE_MS = 2_000;

function endSocketWithDrainGuard(socket: Socket, frame?: string): void {
  if (socket.destroyed) return;
  const forceTimer = setTimeout(() => {
    if (!socket.destroyed) socket.destroy();
  }, SOCKET_DRAIN_FORCE_CLOSE_MS);
  forceTimer.unref();
  socket.once("close", () => clearTimeout(forceTimer));
  try {
    if (frame !== undefined && socket.writable) {
      socket.end(frame);
    } else {
      socket.end();
    }
  } catch {
    clearTimeout(forceTimer);
    socket.destroy();
  }
}

async function processLine(
  rawLine: string,
  socket: Socket,
  budget: { active: number },
  control: { readonly isClosing: () => boolean; readonly markClosing: () => void },
): Promise<{ frame: string | null; keepAlive: boolean }> {
  let requestId: string | null = null;
  let keepAlive = false;
  if (shutdownRequested || control.isClosing()) {
    return { frame: null, keepAlive: false };
  }
  try {
    const parsed = JSON.parse(rawLine) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new EffectRuntimeRequestError("request must be a JSON object", "invalid_request");
    }
    const req = parsed as Record<string, unknown>;
    requestId = typeof req.request_id === "string" ? req.request_id : null;
    if (!isValidToken(req.token)) {
      control.markClosing();
      return {
        frame: `${JSON.stringify({ ok: false, request_id: requestId, error: { code: "unauthorized", message: "invalid runtime token" } })}\n`,
        keepAlive: false,
      };
    }
    keepAlive = req.keep_alive === true;
    const method = requireNonEmptyString(req.method, "method");
    if (method === "oar.shutdown") {
      keepAlive = false;
    }
    if (!keepAlive) {
      control.markClosing();
    }
    const params = req.params && typeof req.params === "object" && !Array.isArray(req.params)
      ? (req.params as JsonObject)
      : ({} as JsonObject);
    // Keep reading at saturation so an abort behind another prompt can run.
    // Excess work gets a correlated error without entering the hub.
    const limit = MAX_INFLIGHT_PER_SOCKET + (CONTROL_METHODS.has(method) ? RESERVED_CONTROL_SLOTS : 0);
    // Each owner can release its own sessions even during a burst of closes
    // without consuming reserved control slots. handleMethod synchronously
    // detaches the key before awaiting disposal, so a given owned session can
    // bypass this budget only once.
    const sessionKey = params.session_key ?? params.sessionKey;
    const releasingOwnedSession = method === "oar.close_session" && typeof sessionKey === "string" &&
      workbenchSessionSockets.get(sessionKey) === socket;
    if (budget.active >= limit && !releasingOwnedSession) {
      throw new EffectRuntimeRequestError("Too many concurrent OAR requests on this socket", "oar_host_busy");
    }
    if (method === "oar.shutdown") {
      shutdownRequested = true;
    }
    let streamEnded = false;
    const streamSink: StreamEventSink | undefined =
      method === "oar.prompt_stream"
        ? (event: Record<string, unknown>) => {
            if (streamEnded || socket.destroyed || !socket.writable) return;
            writeSocketFrame(
              socket,
              `${JSON.stringify({ stream: true, request_id: requestId, event }, encodeOarCollection)}\n`,
            );
          }
        : undefined;
    let result: Record<string, unknown>;
    if (!releasingOwnedSession) budget.active += 1;
    try {
      result = await handleMethod(method, params, socket, keepAlive, streamSink);
    } finally {
      if (!releasingOwnedSession) budget.active -= 1;
      streamEnded = true;
    }
    return {
      frame: `${JSON.stringify({ ok: true, request_id: requestId, result }, encodeOarCollection)}\n`,
      keepAlive: keepAlive && !shutdownRequested,
    };
  } catch (error) {
    if (!keepAlive) control.markClosing();
    const payload = effectRuntimeErrorPayload(error);
    return {
      frame: `${JSON.stringify({ ok: false, request_id: requestId, error: payload })}\n`,
      keepAlive: keepAlive && !shutdownRequested,
    };
  }
}

async function dispatch(
  server: ReturnType<typeof createServer>,
  socket: Socket,
  line: string,
  budget: { active: number },
  control: { readonly isClosing: () => boolean; readonly markClosing: () => void },
  onDone: (keepAlive: boolean, frame: string | null) => void,
): Promise<void> {
  pendingRequests += 1;
  activeSockets.add(socket);
  clearTimeout(idleTimer);
  idleTimer = undefined;
  let persist = false;
  let frame: string | null = null;
  try {
    await publicationReady;
    const outcome = await processLine(line, socket, budget, control);
    persist = outcome.keepAlive && !shutdownRequested && !socket.destroyed && socket.writable;
    frame = outcome.frame;
  } catch {
    persist = false;
    socket.destroy();
  } finally {
    pendingRequests -= 1;
    if (pendingRequests === 0) {
      resolveDrain?.();
      resolveDrain = undefined;
    }
    onDone(persist, frame);
    if (shutdownRequested) {
      if (server.listening) server.close();
      for (const idleSocket of sockets) {
        if (idleSocket !== socket && !activeSockets.has(idleSocket)) {
          idleSocket.destroy();
        }
      }
    }
    resetIdleTimer(server);
  }
}

const server = createServer((socket) => {
  socket.setNoDelay(true);
  sockets.add(socket);
  resetIdleTimer(server);
  socket.setEncoding("utf8");
  let raw = "";
  let rawBytes = 0;
  let inFlightCount = 0;
  let closedByPeer = false;
  let closingAfterDrain = false;
  const budget = { active: 0 };
  const markClosing = (): void => {
    if (closingAfterDrain) return;
    closingAfterDrain = true;
    socket.removeAllListeners("data");
    raw = "";
    rawBytes = 0;
  };
  const control = {
    isClosing: () => closingAfterDrain,
    markClosing,
  };

  const dispatchLine = (line: string): void => {
    inFlightCount += 1;
    socket.setTimeout(0);
    void dispatch(server, socket, line, budget, control, (keepAlive, frame) => {
      if (!keepAlive || shutdownRequested) {
        markClosing();
      }
      inFlightCount -= 1;
      if (inFlightCount === 0) {
        activeSockets.delete(socket);
      }
      const shouldCloseNow = (closingAfterDrain || closedByPeer || shutdownRequested) && inFlightCount === 0;
      if (frame !== null && !socket.destroyed && socket.writable) {
        if (shouldCloseNow) {
          endSocketWithDrainGuard(socket, frame);
        } else {
          writeSocketFrame(socket, frame);
        }
      } else if (shouldCloseNow && !socket.destroyed) {
        endSocketWithDrainGuard(socket);
      }
      if (closingAfterDrain || closedByPeer || shutdownRequested || socket.destroyed || !socket.writable) {
        return;
      }
      if (inFlightCount === 0) {
        socket.setTimeout(hasActiveWorkbenchOwnership(socket) ? 0 : idleMs);
      }
    });
  };

  const failTooLarge = (): void => {
    markClosing();
    const tooLarge = `${JSON.stringify({ ok: false, request_id: null, error: { code: "request_too_large", message: "request exceeded byte limit" } })}\n`;
    if (inFlightCount === 0) {
      endSocketWithDrainGuard(socket, tooLarge);
    } else {
      writeSocketFrame(socket, tooLarge);
    }
  };

  socket.setTimeout(idleMs);
  socket.on("timeout", () => {
    if (inFlightCount === 0 && !hasActiveWorkbenchOwnership(socket)) socket.destroy();
  });
  socket.on("error", () => socket.destroy());
  socket.on("end", () => {
    closedByPeer = true;
    abortWorkbenchOwnership(socket);
    if (inFlightCount === 0) socket.end();
  });
  socket.on("close", () => {
    abortWorkbenchOwnership(socket);
    sockets.delete(socket);
    activeSockets.delete(socket);
    resetIdleTimer(server);
  });
  socket.on("data", (chunk: string) => {
    if (closingAfterDrain || shutdownRequested) return;
    let offset = 0;
    while (offset < chunk.length && !socket.destroyed && !shutdownRequested && !closingAfterDrain) {
      const nl = chunk.indexOf("\n", offset);
      if (nl < 0) {
        const tail = offset === 0 ? chunk : chunk.slice(offset);
        const tailBytes = Buffer.byteLength(tail, "utf8");
        if (rawBytes + tailBytes > MAX_REQUEST_BYTES) {
          failTooLarge();
          return;
        }
        raw += tail;
        rawBytes += tailBytes;
        break;
      }
      const part = chunk.slice(offset, nl);
      const partBytes = Buffer.byteLength(part, "utf8");
      offset = nl + 1;
      if (rawBytes + partBytes > MAX_REQUEST_BYTES) {
        failTooLarge();
        return;
      }
      const line = raw ? raw + part : part;
      raw = "";
      rawBytes = 0;
      dispatchLine(line);
    }
  });
});

server.on("close", () => {
  clearTimeout(idleTimer);
  idleTimer = undefined;
  void (async () => {
    // Abort active prompts before waiting for their RPC handlers to drain.
    // Destroying a transport alone does not cancel native model/tool execution.
    await hub.disposeAll();
    if (pendingRequests > 0) {
      let drainTimer: ReturnType<typeof setTimeout> | undefined;
      await Promise.race([
        new Promise<void>((resolve) => {
          resolveDrain = resolve;
        }),
        new Promise<void>((resolve) => {
          drainTimer = setTimeout(resolve, SHUTDOWN_DRAIN_TIMEOUT_MS);
          drainTimer.unref();
        }),
      ]);
      clearTimeout(drainTimer);
    }
    // An already-dispatched open may have completed during the drain.
    await hub.disposeAll();
    sessionStore?.close();
    await retireRuntime({ infoPath, token, pid: process.pid, fingerprint });
  })().finally(() => process.exit(0));
});

const handleShutdownSignal = (): void => {
  if (shutdownRequested) return;
  shutdownRequested = true;
  clearTimeout(idleTimer);
  idleTimer = undefined;
  if (server.listening) {
    server.close();
  }
  for (const sock of sockets) {
    sock.destroy();
  }
};
process.once("SIGTERM", handleShutdownSignal);
process.once("SIGINT", handleShutdownSignal);

server.once("error", (error: Error) => {
  const { code } = effectRuntimeErrorPayload(error);
  failStartup(code, `OAR Session Host failed to bind loopback socket (${code})`);
});

server.listen(0, "127.0.0.1", async () => {
  try {
    const address = server.address();
    if (!address || typeof address === "string") throw new Error("invalid address");
    await withFileMutationLock(infoPath, async () => {
      await atomicWriteJson(infoPath, {
        schema_version: OAR_HOST_INFO_SCHEMA,
        fingerprint,
        pid: process.pid,
        host: "127.0.0.1",
        port: address.port,
        token,
        node_version: process.version,
      }, prepareLocatorTemporary);
      await realpath(infoPath);
    });
    publicationComplete = true;
    resolvePublication();
    resetIdleTimer(server);
  } catch (error) {
    const { code } = effectRuntimeErrorPayload(error);
    failStartup(code, `OAR Session Host could not publish locator (${code})`);
  }
});
