/**
 * Native in-process Chat HTTP/SSE handlers for `http_gateway.ts`.
 *
 * Serves store-backed routes (`GET /api/chat/sessions`, live SSE
 * `GET /api/chat/sessions/<id>/turns/<tid>/events`) whenever `runtimeRoot` is
 * configured, and opt-in OAR runtime routes (`/oar-status`, `POST /turns`,
 * `POST /steer`, `POST /interrupt`, `DELETE /sessions/<id>`) only when an
 * in-process `TsChatOarRuntime` is attached. Every ineligible or unsupported
 * request is transparently proxied to the upstream Python server.
 */

import { createHash, randomUUID } from "node:crypto";
import { once } from "node:events";
import type http from "node:http";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { resolveOarRuntimeId } from "../oar/runtime_loader.ts";
import { publicActivityEvent } from "./chat_activity.ts";
import { appendEventsBatch, eventsAfter } from "./chat_event_store.ts";
import {
  createIngressReceipt,
  updateIngressReceipt,
} from "./chat_ingress_receipts_store.ts";
import {
  TsChatOarRuntimeError,
  executionLockPath,
  inspectExecutionLockLiveness,
  type OpenSessionOptions,
  type TsChatOarRuntime,
} from "./chat_oar_runtime.ts";
import { appendMessage, listSessions, loadSession } from "./chat_session_store.ts";
import {
  CHAT_EVENT_SCHEMA_VERSION,
  CHAT_JSON_MAX_BYTES,
  TERMINAL_EVENT_BY_TURN_STATE,
  TERMINAL_EVENT_KINDS,
  TERMINAL_TURN_STATES,
  chatStorePaths,
  deliveryPath,
  dirOpaqueId,
  isRecord,
  nodeErrCode,
  utcNowIso,
  withChatLocks,
} from "./chat_store_io.ts";
import { loadTurn, updateTurn } from "./chat_turn_store.ts";

export const CHAT_SESSIONS_PATH = "/api/chat/sessions";
export const CHAT_STORE_NATIVE_ROUTES: readonly string[] = Object.freeze([
  CHAT_SESSIONS_PATH,
  `${CHAT_SESSIONS_PATH}/:session_id/turns/:turn_id/events`,
]);
export const CHAT_OAR_NATIVE_ROUTES: readonly string[] = Object.freeze([
  `${CHAT_SESSIONS_PATH}/:session_id/oar-status`,
  `${CHAT_SESSIONS_PATH}/:session_id/turns`,
  `${CHAT_SESSIONS_PATH}/:session_id/turns/:turn_id/steer`,
  `${CHAT_SESSIONS_PATH}/:session_id/turns/:turn_id/interrupt`,
  `DELETE ${CHAT_SESSIONS_PATH}/:session_id`,
]);

const DEFAULT_SSE_POLL_INTERVAL_MS = 50;
const DEFAULT_SSE_HEARTBEAT_INTERVAL_MS = 15_000;
const MAX_STEER_MESSAGE_CHARS = 12_000;
const CHAT_TURN_ALLOWED_FIELDS = new Set([
  "message",
  "client_turn_id",
  "attachments",
  "uploads",
  "delivery",
  "if_session_updated_at",
  "resume_queued_turn_id",
]);
const CHAT_STEER_ALLOWED_FIELDS = new Set([
  "message",
  "client_ingress_id",
  "attachments",
]);
// Confirmed pre-send steering failures (safe to retry with a fresh ingress id).
// Explicit provider rejections and transport/unknown failures are unresolved.
const STEERING_NOT_DELIVERED_CODES = new Set([
  "attached_session_live_steering_unavailable",
  "live_steering_turn_mismatch",
  "live_steering_requires_active_turn",
  "live_steering_session_not_attached",
  "live_steering_turn_not_started",
  "steer_turn_mismatch",
  "steer_session_unavailable",
]);

export interface NativeSessionGatewayDeps {
  readonly runtimeRoot: string;
  readonly oarRuntime?: TsChatOarRuntime;
  readonly maxJsonBodyBytes: number;
  readonly maxTurnBodyBytes: number;
  readonly ssePollIntervalMs?: number;
  readonly sseHeartbeatIntervalMs?: number;
  readonly syncTurnWaitTimeoutMs?: number | null;
  readonly openSessionDefaults?: (session: JsonObject) => Partial<OpenSessionOptions>;
  readonly activeSseControllers: Set<AbortController>;
  readonly activeSseTasks: Set<Promise<void>>;
  readonly isClosing: () => boolean;
  readonly corsHeaders: (origin: string | null) => Record<string, string>;
  readonly sendJson: (
    res: http.ServerResponse,
    payload: Record<string, unknown>,
    status: number,
    origin: string | null,
  ) => void;
  readonly sendError: (
    res: http.ServerResponse,
    message: string,
    status: number,
    origin: string | null,
    errorCode?: string,
    extra?: Record<string, unknown>,
  ) => void;
  readonly readBoundedBody: (req: http.IncomingMessage, maxBytes: number) => Promise<Buffer>;
  readonly parseStrictJsonObject: (raw: Buffer) => Record<string, unknown>;
  readonly proxy: (req: http.IncomingMessage, res: http.ServerResponse, origin: string | null) => void;
  readonly proxyBuffered: (
    req: http.IncomingMessage,
    res: http.ServerResponse,
    body: Buffer,
    origin: string | null,
  ) => void;
}

function compactText(value: unknown, limit = 600): string {
  return String(value ?? "").trim().replace(/\s+/g, " ").slice(0, limit).trim();
}

function queryText(params: URLSearchParams, key: string, limit: number): string | null {
  const first = params.get(key);
  if (first === null) return null;
  return compactText(first, limit) || null;
}

function parseRawQuery(targetPath: string): URLSearchParams {
  const qIdx = targetPath.indexOf("?");
  if (qIdx < 0) return new URLSearchParams();
  const hIdx = targetPath.indexOf("#", qIdx + 1);
  const raw = hIdx >= 0 ? targetPath.slice(qIdx + 1, hIdx) : targetPath.slice(qIdx + 1);
  return new URLSearchParams(raw);
}

function rawHeaderFirst(rawHeaders: readonly string[], name: string): string | null {
  const target = name.toLowerCase();
  for (let i = 0; i + 1 < rawHeaders.length; i += 2) {
    if (rawHeaders[i].toLowerCase() === target) {
      return rawHeaders[i + 1];
    }
  }
  return null;
}

function splitRawPathSegments(rawPathname: string): string[] {
  const trimmed = rawPathname.replace(/^\/+|\/+$/g, "");
  return trimmed ? trimmed.split("/") : [];
}

function validateOpaqueSegment(value: string, field: string): string | null {
  try {
    return dirOpaqueId(value, field);
  } catch {
    return null;
  }
}

function steeringMessageId(ingressId: string): string {
  return `steer-${createHash("sha256").update(ingressId, "utf8").digest("hex")}`;
}

function validateChatTurnEnvelope(body: Record<string, unknown>): string | null {
  const envelope: Record<string, unknown> = { ...body };
  if (Array.isArray(body.attachments)) {
    envelope.attachments = body.attachments.map((raw) => {
      if (!isRecord(raw)) return raw;
      const filtered: Record<string, unknown> = {};
      for (const [key, value] of Object.entries(raw)) {
        if (key === "data_url" && String(value ?? "").startsWith("data:image/")) continue;
        filtered[key] = value;
      }
      return filtered;
    });
  }
  if (Buffer.byteLength(JSON.stringify(envelope), "utf8") > CHAT_JSON_MAX_BYTES) {
    return "message and attachment metadata exceed the 64KB limit";
  }
  return null;
}

function resolveRuntimeIdForSession(
  session: JsonObject,
  boundRuntimeId: string | undefined,
  defaults: Partial<OpenSessionOptions> | undefined,
): string | null {
  if (typeof session.oar_runtime_id === "string" && session.oar_runtime_id.trim()) {
    return session.oar_runtime_id.trim();
  }
  if (typeof defaults?.runtimeId === "string" && defaults.runtimeId.trim()) {
    return defaults.runtimeId.trim();
  }
  if (boundRuntimeId && boundRuntimeId.trim()) {
    return boundRuntimeId.trim();
  }
  if (typeof session.agent_id === "string" && session.agent_id.trim()) {
    const agentId = session.agent_id.trim();
    if (agentId === "agy-cli") return "antigravity";
    return resolveOarRuntimeId(agentId);
  }
  return null;
}

function resolveCwdForSession(
  session: JsonObject,
  boundWorkDir: string | undefined,
  defaults: Partial<OpenSessionOptions> | undefined,
): string | null {
  if (typeof defaults?.cwd === "string" && defaults.cwd.trim()) {
    return defaults.cwd.trim();
  }
  if (boundWorkDir && boundWorkDir.trim()) {
    return boundWorkDir.trim();
  }
  for (const field of ["cwd", "workspace_path", "managed_workspace_path"]) {
    const candidate = session[field];
    if (typeof candidate === "string" && candidate.trim()) {
      return candidate.trim();
    }
  }
  return null;
}

function resolveEligibleOarOpenOptions(
  sessionId: string,
  session: JsonObject,
  oarRuntime: TsChatOarRuntime,
  openSessionDefaults?: (session: JsonObject) => Partial<OpenSessionOptions>,
): OpenSessionOptions | null {
  if (session.adapter_kind !== "oar_runtime") return null;
  if (session.session_mode !== "managed_runtime") return null;
  if (session.managed_agent_id != null) return null;
  if (session.steward_context != null) return null;
  if (session.project_context != null) return null;
  if (session.channel_id === "manager") return null;
  if (
    typeof session.external_conversation_binding_id === "string" &&
    session.external_conversation_binding_id.trim()
  ) {
    return null;
  }
  if (session.loopx_tools === true) return null;
  if (
    (typeof session.subscription_slot === "string" && session.subscription_slot.trim()) ||
    session.managed_subscription != null
  ) {
    return null;
  }

  const bound = oarRuntime.getBoundSession(sessionId);
  const defaults = openSessionDefaults?.(session);
  const runtimeId = resolveRuntimeIdForSession(session, bound?.runtimeId, defaults);
  const cwd = resolveCwdForSession(session, bound?.workDir, defaults);
  if (!runtimeId || !cwd) return null;

  const sessionPermissionMode =
    session.permission_mode === "read_only" ||
    session.permission_mode === "unrestricted_explicit"
      ? session.permission_mode
      : undefined;
  const sessionResume =
    typeof session.upstream_thread_id === "string" && session.upstream_thread_id.trim()
      ? session.upstream_thread_id.trim()
      : undefined;
  const sessionModel =
    typeof session.agent_model_id === "string" && session.agent_model_id.trim()
      ? session.agent_model_id.trim()
      : undefined;
  const sessionEffort =
    typeof session.agent_reasoning_effort === "string" && session.agent_reasoning_effort.trim()
      ? session.agent_reasoning_effort.trim()
      : undefined;

  return {
    ...(sessionResume ? { resume: sessionResume } : {}),
    ...(sessionModel ? { model: sessionModel } : {}),
    ...(sessionEffort ? { effort: sessionEffort } : {}),
    ...(sessionPermissionMode ? { permissionMode: sessionPermissionMode } : {}),
    ...defaults,
    runtimeId,
    cwd,
  };
}

function isOsError(error: unknown): boolean {
  if (error instanceof EffectRuntimeRequestError && error.code === "chat_os_error") {
    return true;
  }
  const code = nodeErrCode(error);
  return code !== null && code !== "";
}

function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.resolve();
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    timer.unref?.();
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

async function writeSseChunk(
  res: http.ServerResponse,
  chunk: string,
  signal: AbortSignal,
): Promise<boolean> {
  if (signal.aborted || res.destroyed || res.writableEnded) return false;
  const ok = res.write(chunk);
  if (ok) return true;
  const ac = new AbortController();
  const onAbort = () => ac.abort();
  signal.addEventListener("abort", onAbort, { once: true });
  try {
    await once(res, "drain", { signal: ac.signal });
    return !signal.aborted && !res.destroyed && !res.writableEnded;
  } catch {
    return false;
  } finally {
    signal.removeEventListener("abort", onAbort);
  }
}

async function handleListSessions(
  deps: NativeSessionGatewayDeps,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  targetPath: string,
  origin: string | null,
): Promise<void> {
  const query = parseRawQuery(targetPath);
  if (
    query.has("managed_agent_id") ||
    query.has("session_id") ||
    query.has("conversation_binding_id")
  ) {
    deps.proxy(req, res, origin);
    return;
  }
  try {
    const result = await listSessions({
      runtime_root: deps.runtimeRoot,
      goal_id: queryText(query, "goal_id", 160),
      agent_id: queryText(query, "agent_id", 80),
      channel_id: queryText(query, "channel_id", 160),
    });
    const sessions = Array.isArray(result.sessions) ? result.sessions : [];
    deps.sendJson(
      res,
      {
        ok: true,
        schema_version: "loopx_chat_session_list_v1",
        sessions,
      },
      200,
      origin,
    );
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError && error.code === "chat_value_error") {
      deps.sendError(res, error.message, 400, origin);
      return;
    }
    if (isOsError(error)) {
      deps.sendError(res, "Chat sessions are temporarily unavailable.", 503, origin);
      return;
    }
    deps.sendError(
      res,
      error instanceof Error ? error.message : "Failed to list chat sessions.",
      500,
      origin,
    );
  }
}

async function handleTurnEvents(
  deps: NativeSessionGatewayDeps,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  targetPath: string,
  rawSessionId: string,
  rawTurnId: string,
  origin: string | null,
): Promise<void> {
  const sessionId = validateOpaqueSegment(rawSessionId, "session_id");
  if (!sessionId) {
    deps.sendError(res, "session_id must be a compact opaque id", 400, origin);
    return;
  }
  const turnId = validateOpaqueSegment(rawTurnId, "turn_id");
  if (!turnId) {
    deps.sendError(res, "turn_id must be a compact opaque id", 400, origin);
    return;
  }

  const controller = new AbortController();
  deps.activeSseControllers.add(controller);
  const onDisconnect = () => {
    if (!controller.signal.aborted) {
      controller.abort();
    }
  };
  res.once("close", onDisconnect);

  const cleanupController = () => {
    deps.activeSseControllers.delete(controller);
    res.off("close", onDisconnect);
  };

  const paths = chatStorePaths(deps.runtimeRoot);
  let initialTurn: JsonObject | null;
  try {
    if (deps.isClosing() || controller.signal.aborted) {
      if (!res.headersSent && !res.destroyed) {
        res.setHeader("Connection", "close");
        deps.sendError(res, "LoopX Chat gateway is shutting down.", 503, origin, "chat_gateway_closing");
      }
      cleanupController();
      return;
    }
    if (deps.oarRuntime) {
      await deps.oarRuntime.recoverExitedTurn(sessionId, turnId);
    }
    const loaded = await loadTurn({
      runtime_root: deps.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
    });
    initialTurn = isRecord(loaded.turn) ? loaded.turn : null;
    if (!initialTurn) {
      deps.sendError(res, "chat turn was not found", 404, origin);
      cleanupController();
      return;
    }

    if (
      initialTurn.status === "completing" &&
      typeof initialTurn.completion_id === "string" &&
      initialTurn.completion_id.length > 0 &&
      deps.oarRuntime?.getBoundSession(sessionId) === undefined
    ) {
      cleanupController();
      deps.proxy(req, res, origin);
      return;
    }

    if (!deps.oarRuntime) {
      const status = String(initialTurn.status ?? "");
      if (status === "completing") {
        cleanupController();
        deps.proxy(req, res, origin);
        return;
      }
      if (!TERMINAL_TURN_STATES.has(status)) {
        const liveness = await inspectExecutionLockLiveness(
          executionLockPath(paths, sessionId, turnId),
        );
        if (liveness.state === "dead" || liveness.state === "released") {
          cleanupController();
          deps.proxy(req, res, origin);
          return;
        }
      }
    }

    if (initialTurn.origin === "native_loopx" && initialTurn.loopx_execution === true) {
      cleanupController();
      deps.proxy(req, res, origin);
      return;
    }
  } catch (error) {
    cleanupController();
    if (error instanceof EffectRuntimeRequestError && error.code === "chat_value_error") {
      deps.sendError(res, error.message, 400, origin);
      return;
    }
    deps.sendError(res, "Chat turn events are temporarily unavailable.", 503, origin);
    return;
  }

  const query = parseRawQuery(targetPath);
  const afterValues = query.getAll("after").filter((v) => v.length > 0);
  const headerLastEventId = rawHeaderFirst(req.rawHeaders, "last-event-id");
  const lastEventId = headerLastEventId || afterValues[0] || null;
  const recoverValues = query.getAll("recover").filter((v) => v.length > 0);
  const awaitingTerminal =
    Boolean(lastEventId) && recoverValues.length === 1 && recoverValues[0] === "terminal";

  if (String(lastEventId ?? "0") !== "0") {
    const prevReconnects =
      typeof initialTurn.sse_reconnect_count === "number" &&
      Number.isFinite(initialTurn.sse_reconnect_count)
        ? Math.trunc(initialTurn.sse_reconnect_count)
        : 0;
    try {
      await updateTurn({
        runtime_root: deps.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
        changes: { sse_reconnect_count: prevReconnects + 1 },
      });
    } catch {
      // Keep streaming even if reconnect telemetry could not be updated.
    }
  }

  if (deps.isClosing() || controller.signal.aborted || res.destroyed || req.destroyed) {
    if (!res.headersSent && !res.destroyed && deps.isClosing()) {
      res.setHeader("Connection", "close");
      deps.sendError(res, "LoopX Chat gateway is shutting down.", 503, origin, "chat_gateway_closing");
    }
    cleanupController();
    return;
  }

  res.writeHead(200, {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-store",
    Connection: "close",
    "X-Accel-Buffering": "no",
    ...deps.corsHeaders(origin),
  });
  req.socket?.setNoDelay(true);
  res.flushHeaders();

  const pollIntervalMs = deps.ssePollIntervalMs ?? DEFAULT_SSE_POLL_INTERVAL_MS;
  const heartbeatIntervalMs =
    deps.sseHeartbeatIntervalMs ?? DEFAULT_SSE_HEARTBEAT_INTERVAL_MS;
  let cursor = String(lastEventId ?? "0");
  let lastHeartbeatAt = Date.now();
  let turn: JsonObject = initialTurn;
  let recoveredTerminal = Object.hasOwn(
    TERMINAL_EVENT_BY_TURN_STATE,
    String(initialTurn.status ?? ""),
  );

  try {
    while (!controller.signal.aborted && !res.destroyed && !res.writableEnded) {
      const terminalKind = TERMINAL_EVENT_BY_TURN_STATE[String(turn.status ?? "")] ?? null;
      let events = await eventsAfter(paths, sessionId, turnId, cursor, {
        terminalKind,
        awaitingTerminal,
      });
      if (terminalKind && events.length === 0 && !recoveredTerminal) {
        recoveredTerminal = true;
        if (deps.oarRuntime) {
          await deps.oarRuntime.recoverExitedTurn(sessionId, turnId).catch(() => {});
        }
        events = await eventsAfter(paths, sessionId, turnId, cursor, {
          terminalKind,
          awaitingTerminal,
        });
      }
      for (const event of events) {
        if (controller.signal.aborted || res.destroyed || res.writableEnded) return;
        cursor = String(event.event_id);
        const safeEvent = publicActivityEvent(event);
        const kind = String(safeEvent.kind ?? "");
        const frame = `id: ${cursor}\nevent: ${kind}\ndata: ${JSON.stringify(safeEvent)}\n\n`;
        const wrote = await writeSseChunk(res, frame, controller.signal);
        if (!wrote) return;
        if (awaitingTerminal && TERMINAL_EVENT_KINDS.has(kind)) {
          res.end();
          return;
        }
      }
      if (terminalKind && events.length === 0) {
        res.end();
        return;
      }
      const nextLoaded = await loadTurn({
        runtime_root: deps.runtimeRoot,
        session_id: sessionId,
        turn_id: turnId,
      }).catch(() => ({ turn: null }));
      if (!isRecord(nextLoaded.turn)) {
        res.end();
        return;
      }
      turn = nextLoaded.turn;
      if (Date.now() - lastHeartbeatAt >= heartbeatIntervalMs) {
        const heartbeat = JSON.stringify({ kind: "heartbeat", created_at: Date.now() / 1000 });
        const wrote = await writeSseChunk(
          res,
          `event: heartbeat\ndata: ${heartbeat}\n\n`,
          controller.signal,
        );
        if (!wrote) return;
        lastHeartbeatAt = Date.now();
      }
      await abortableSleep(pollIntervalMs, controller.signal);
    }
  } catch {
    if (!res.destroyed) {
      res.destroy();
    }
  } finally {
    cleanupController();
    if (!res.writableEnded && !res.destroyed) {
      res.end();
    }
  }
}

async function handleOarStatus(
  deps: NativeSessionGatewayDeps,
  oarRuntime: TsChatOarRuntime,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  rawSessionId: string,
  origin: string | null,
): Promise<void> {
  const sessionId = validateOpaqueSegment(rawSessionId, "session_id");
  if (!sessionId) {
    deps.proxy(req, res, origin);
    return;
  }
  if (oarRuntime.getBoundSession(sessionId) === undefined) {
    deps.proxy(req, res, origin);
    return;
  }
  try {
    const loaded = await loadSession({
      runtime_root: deps.runtimeRoot,
      session_id: sessionId,
    });
    const session = isRecord(loaded.session) ? loaded.session : null;
    if (!session) {
      deps.sendError(res, "Chat session was not found.", 404, origin);
      return;
    }
    if (session.managed_agent_id != null) {
      deps.proxy(req, res, origin);
      return;
    }
    const observation = await oarRuntime.getSessionOarStatus(sessionId);
    deps.sendJson(res, { ok: true, session_id: sessionId, observation }, 200, origin);
  } catch {
    deps.sendError(res, "Runtime status is unavailable for this conversation.", 503, origin);
  }
}

async function handleSubmitTurn(
  deps: NativeSessionGatewayDeps,
  oarRuntime: TsChatOarRuntime,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  rawSessionId: string,
  origin: string | null,
): Promise<void> {
  const sessionId = validateOpaqueSegment(rawSessionId, "session_id");
  if (!sessionId) {
    deps.sendError(res, "session_id must be a compact opaque id", 400, origin, undefined, {
      turn_replay_safe: true,
      delivery_state: "not_delivered",
    });
    return;
  }

  let session: JsonObject | null;
  try {
    const loaded = await loadSession({
      runtime_root: deps.runtimeRoot,
      session_id: sessionId,
    });
    session = isRecord(loaded.session) ? loaded.session : null;
  } catch {
    deps.proxy(req, res, origin);
    return;
  }

  if (!session || session.status === "closed") {
    deps.sendError(res, "chat session was not found", 404, origin, undefined, {
      session_invalidated: true,
      turn_replay_safe: true,
      delivery_state: "not_delivered",
    });
    return;
  }

  const openOptions = resolveEligibleOarOpenOptions(
    sessionId,
    session,
    oarRuntime,
    deps.openSessionDefaults,
  );
  if (!openOptions) {
    deps.proxy(req, res, origin);
    return;
  }

  let rawBody: Buffer;
  let body: Record<string, unknown>;
  try {
    rawBody = await deps.readBoundedBody(req, deps.maxTurnBodyBytes);
    body = deps.parseStrictJsonObject(rawBody);
  } catch (error) {
    deps.sendError(
      res,
      error instanceof Error ? error.message : "invalid request body",
      400,
      origin,
      undefined,
      { turn_replay_safe: true, delivery_state: "not_delivered" },
    );
    return;
  }

  if (
    Object.hasOwn(body, "uploads") ||
    body.delivery === "queue" ||
    Object.hasOwn(body, "resume_queued_turn_id") ||
    (Array.isArray(body.attachments) && body.attachments.length > 0)
  ) {
    if (oarRuntime.getBoundSession(sessionId) !== undefined) {
      deps.sendError(
        res,
        "this request mode is not supported on an active native TypeScript session",
        409,
        origin,
        "managed_session_conflict",
        { turn_replay_safe: true, delivery_state: "not_delivered" },
      );
      return;
    }
    deps.proxyBuffered(req, res, rawBody, origin);
    return;
  }

  for (const key of Object.keys(body)) {
    if (!CHAT_TURN_ALLOWED_FIELDS.has(key)) {
      deps.sendError(res, "unknown turn field", 400, origin, undefined, {
        turn_replay_safe: true,
        delivery_state: "not_delivered",
      });
      return;
    }
  }
  const envelopeError = validateChatTurnEnvelope(body);
  if (envelopeError) {
    deps.sendError(res, envelopeError, 400, origin, undefined, {
      turn_replay_safe: true,
      delivery_state: "not_delivered",
    });
    return;
  }
  if (body.delivery !== undefined && body.delivery !== null) {
    deps.sendError(res, "delivery must be queue when supplied", 400, origin, undefined, {
      turn_replay_safe: true,
      delivery_state: "not_delivered",
    });
    return;
  }
  if (body.attachments !== undefined && body.attachments !== null && !Array.isArray(body.attachments)) {
    deps.sendError(res, "attachments must be a list", 400, origin, undefined, {
      turn_replay_safe: true,
      delivery_state: "not_delivered",
    });
    return;
  }
  const message = typeof body.message === "string" ? body.message.trim() : "";
  if (!message) {
    deps.sendError(
      res,
      "message is required unless images or uploaded files are attached",
      400,
      origin,
      undefined,
      { turn_replay_safe: true, delivery_state: "not_delivered" },
    );
    return;
  }
  if (Object.hasOwn(body, "if_session_updated_at")) {
    deps.sendError(
      res,
      "a turn precondition requires a direct managed member message",
      400,
      origin,
      undefined,
      { turn_replay_safe: true, delivery_state: "not_delivered" },
    );
    return;
  }

  const clientTurnId = compactText(body.client_turn_id, 160) || randomUUID().replaceAll("-", "");
  const hasExplicitClientTurnId = Boolean(body.client_turn_id);

  try {
    const submitted = await oarRuntime.submitTurn(sessionId, {
      clientTurnId,
      message,
      origin: "web",
      openOptions,
    });
    const turnId = String(submitted.turn.turn_id ?? "");
    if (hasExplicitClientTurnId) {
      // Prevent background completion failures from crashing Node 24 as unhandledRejection.
      void submitted.completion.catch(() => {});
      deps.sendJson(
        res,
        {
          ok: true,
          schema_version: "loopx_chat_turn_accepted_v1",
          session_id: sessionId,
          turn_id: turnId,
          created: submitted.created,
          status: submitted.turn.status,
          events_url: `${CHAT_SESSIONS_PATH}/${sessionId}/turns/${turnId}/events`,
        },
        202,
        origin,
      );
      return;
    }
    const completed = await oarRuntime.waitForTurn(
      sessionId,
      turnId,
      deps.syncTurnWaitTimeoutMs ?? null,
    );
    if (completed.status !== "completed") {
      deps.sendError(
        res,
        String(completed.error ?? "Agent turn failed."),
        424,
        origin,
        typeof completed.error_code === "string" ? completed.error_code : undefined,
        isRecord(completed.gate) ? { gate: completed.gate } : undefined,
      );
      return;
    }
    deps.sendJson(
      res,
      {
        ok: true,
        schema_version: "loopx_chat_turn_v0",
        session_id: sessionId,
        goal_id: session.goal_id,
        response: completed.response,
      },
      200,
      origin,
    );
  } catch (error) {
    if (error instanceof TsChatOarRuntimeError) {
      deps.sendError(
        res,
        error.message,
        424,
        origin,
        error.errorCode,
        error.gate ? { gate: error.gate } : undefined,
      );
      return;
    }
    if (error instanceof EffectRuntimeRequestError) {
      if (error.code === "chat_turn_precondition_failed") {
        deps.sendError(res, error.message, 409, origin, "managed_session_conflict", {
          delivery_state: "not_delivered",
          turn_replay_safe: true,
        });
        return;
      }
      if (error.code === "chat_turn_acceptance_read_error") {
        deps.sendError(
          res,
          "Chat turn acceptance is temporarily unavailable.",
          503,
          origin,
          "chat_turn_acceptance_unavailable",
          { turn_replay_safe: true },
        );
        return;
      }
      if (error.code === "chat_key_error") {
        deps.sendError(res, "chat session was not found", 404, origin, undefined, {
          session_invalidated: true,
        });
        return;
      }
      if (error.code === "chat_runtime_error") {
        if (error.message === "session_queue_full") {
          deps.sendError(
            res,
            "Session queue is full; the message was not accepted.",
            429,
            origin,
            "session_queue_full",
            { delivery_state: "not_delivered", turn_replay_safe: true },
          );
          return;
        }
        deps.sendJson(
          res,
          {
            ok: false,
            error: "another turn is already running for this session",
            active_turn_id: error.message,
          },
          409,
          origin,
        );
        return;
      }
      if (error.code === "chat_turn_replay_conflict") {
        deps.sendError(res, error.message, 409, origin, error.code);
        return;
      }
      if (error.code === "chat_value_error") {
        deps.sendError(res, error.message, 400, origin, undefined, {
          turn_replay_safe: true,
          delivery_state: "not_delivered",
        });
        return;
      }
    }
    deps.sendError(
      res,
      error instanceof Error ? error.message : "Agent turn failed.",
      400,
      origin,
    );
  }
}

async function handleSteerTurn(
  deps: NativeSessionGatewayDeps,
  oarRuntime: TsChatOarRuntime,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  rawSessionId: string,
  rawTurnId: string,
  origin: string | null,
): Promise<void> {
  const sessionId = validateOpaqueSegment(rawSessionId, "session_id");
  const turnId = validateOpaqueSegment(rawTurnId, "turn_id");
  if (!sessionId || !turnId || oarRuntime.getBoundSession(sessionId) === undefined) {
    deps.proxy(req, res, origin);
    return;
  }

  let rawBody: Buffer;
  let body: Record<string, unknown>;
  try {
    rawBody = await deps.readBoundedBody(req, deps.maxJsonBodyBytes);
    body = deps.parseStrictJsonObject(rawBody);
  } catch (error) {
    deps.sendError(
      res,
      error instanceof Error ? error.message : "invalid request body",
      400,
      origin,
    );
    return;
  }

  for (const key of Object.keys(body)) {
    if (!CHAT_STEER_ALLOWED_FIELDS.has(key)) {
      deps.sendError(res, "unknown steering field", 400, origin);
      return;
    }
  }
  const envelopeError = validateChatTurnEnvelope(body);
  if (envelopeError) {
    deps.sendError(res, envelopeError, 400, origin);
    return;
  }
  if (body.attachments !== undefined) {
    if (!Array.isArray(body.attachments)) {
      deps.sendError(res, "steering images require a local image list", 400, origin);
      return;
    }
    if (body.attachments.length > 0) {
      deps.sendError(res, "This endpoint does not allow live image steering", 400, origin);
      return;
    }
  }
  const message = body.message;
  const ingressId = body.client_ingress_id;
  if (
    typeof message !== "string" ||
    !message.trim() ||
    message.length > MAX_STEER_MESSAGE_CHARS
  ) {
    deps.sendError(res, "a message of 1–12000 characters or an image is required", 400, origin);
    return;
  }
  if (typeof ingressId !== "string" || !ingressId.trim()) {
    deps.sendError(res, "client_ingress_id is required", 400, origin);
    return;
  }

  const paths = chatStorePaths(deps.runtimeRoot);
  const messageId = steeringMessageId(ingressId);
  let deliveryLockPath: string;
  try {
    deliveryLockPath = deliveryPath(paths, sessionId, ingressId);
  } catch (error) {
    deps.sendError(
      res,
      error instanceof Error ? error.message : "invalid client_ingress_id",
      400,
      origin,
    );
    return;
  }

  try {
    await withChatLocks(paths, [deliveryLockPath], async () => {
      let createdRes: JsonObject;
      try {
        createdRes = await createIngressReceipt({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          client_ingress_id: ingressId,
          mode: "live_steering",
          message,
          expected_turn_id: turnId,
        });
      } catch (error) {
        if (error instanceof EffectRuntimeRequestError && error.code === "chat_key_error") {
          deps.sendError(res, "chat session was not found", 404, origin);
          return;
        }
        if (
          error instanceof EffectRuntimeRequestError &&
          (error.code === "chat_value_error" ||
            error.code === "chat_turn_replay_conflict" ||
            error.code === "chat_session_conflict")
        ) {
          deps.sendError(res, error.message, 409, origin, error.code, {
            delivery_state: "not_delivered",
          });
          return;
        }
        deps.sendError(
          res,
          error instanceof Error ? error.message : "steering receipt unavailable",
          409,
          origin,
          "live_steering_delivery_unresolved",
          { delivery_state: "unresolved" },
        );
        return;
      }

      const receipt = isRecord(createdRes.receipt) ? createdRes.receipt : {};
      if (createdRes.created !== true) {
        const status = String(receipt.status ?? "");
        const activeTurnId =
          typeof receipt.active_turn_id === "string" ? receipt.active_turn_id : turnId;
        if (status === "delivered" && activeTurnId === turnId) {
          const nativeSteering = isRecord(receipt.native_steering)
            ? receipt.native_steering
            : {};
          deps.sendJson(
            res,
            {
              ok: true,
              schema_version: "loopx_chat_turn_steer_v1",
              status: "delivered",
              session_id: sessionId,
              turn_id: activeTurnId,
              created: false,
              client_ingress_id: ingressId,
              message_id: messageId,
              ...(typeof nativeSteering.landed === "string"
                ? { landed: nativeSteering.landed }
                : {}),
              ...(typeof nativeSteering.delivery_mode === "string"
                ? { delivery_mode: nativeSteering.delivery_mode }
                : {}),
            },
            200,
            origin,
          );
          return;
        }
        if (status === "delivered") {
          deps.sendError(
            res,
            "client_ingress_id already delivered to a different turn",
            409,
            origin,
            "live_steering_turn_mismatch",
            { delivery_state: "not_delivered" },
          );
          return;
        }
        const savedCode =
          typeof receipt.error_code === "string" && receipt.error_code
            ? receipt.error_code
            : "live_steering_delivery_unresolved";
        const notDelivered =
          status === "failed" && STEERING_NOT_DELIVERED_CODES.has(savedCode);
        deps.sendError(
          res,
          notDelivered
            ? "本轮追加指令未送达。请检查当前回合与执行器，条件恢复后可重试原文。"
            : "本轮追加指令未确认接收。请保留草稿并检查当前状态。",
          409,
          origin,
          savedCode,
          { delivery_state: notDelivered ? "not_delivered" : "unresolved" },
        );
        return;
      }

      try {
        const result = await oarRuntime.steerActiveTurn(sessionId, {
          input: message,
          inputId: ingressId,
          expectedTurnId: turnId,
        });
        const nativeSteering: JsonObject = {
          adapter_kind: "oar_runtime",
          session_id: sessionId,
          local_turn_id: result.turn_id,
          client_ingress_id: ingressId,
          origin: "web",
          landed: result.landed,
          delivery_mode: result.delivery_mode,
        };
        await appendMessage({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          role: "user",
          text: message,
          turn_id: result.turn_id,
          origin: "web",
          message_id: messageId,
        });
        const eventPayload: JsonObject = {
          client_ingress_id: ingressId,
          origin: "web",
          landed: result.landed,
          delivery_mode: result.delivery_mode,
          message_id: messageId,
        };
        const existingEvents = await eventsAfter(paths, sessionId, result.turn_id, null);
        const alreadyRecorded = existingEvents.some(
          (ev) =>
            ev.kind === "turn.steered" &&
            isRecord(ev.payload) &&
            ev.payload.client_ingress_id === ingressId &&
            ev.payload.message_id === messageId,
        );
        if (!alreadyRecorded) {
          await appendEventsBatch({
            runtime_root: deps.runtimeRoot,
            session_id: sessionId,
            turn_id: result.turn_id,
            events: [
              {
                schema_version: CHAT_EVENT_SCHEMA_VERSION,
                kind: "turn.steered",
                created_at: utcNowIso(),
                payload: eventPayload,
              },
            ],
          });
        }
        await updateIngressReceipt({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          client_ingress_id: ingressId,
          changes: {
            status: "delivered",
            active_turn_id: result.turn_id,
            error_code: null,
            native_steering: nativeSteering,
          },
        });
        deps.sendJson(
          res,
          {
            ok: true,
            schema_version: "loopx_chat_turn_steer_v1",
            status: "delivered",
            session_id: sessionId,
            turn_id: result.turn_id,
            created: true,
            client_ingress_id: ingressId,
            message_id: messageId,
            landed: result.landed,
            delivery_mode: result.delivery_mode,
          },
          200,
          origin,
        );
      } catch (error) {
        if (error instanceof EffectRuntimeRequestError && error.code === "chat_key_error") {
          await updateIngressReceipt({
            runtime_root: deps.runtimeRoot,
            session_id: sessionId,
            client_ingress_id: ingressId,
            changes: { status: "failed", error_code: "live_steering_session_not_attached" },
          }).catch(() => {});
          deps.sendError(res, "chat session was not found", 404, origin);
          return;
        }
        if (error instanceof TsChatOarRuntimeError) {
          if (error.errorCode === "invalid_request") {
            await updateIngressReceipt({
              runtime_root: deps.runtimeRoot,
              session_id: sessionId,
              client_ingress_id: ingressId,
              changes: { status: "failed", error_code: "live_steering_turn_mismatch" },
            }).catch(() => {});
            deps.sendError(res, error.message, 400, origin);
            return;
          }
          const notDelivered = STEERING_NOT_DELIVERED_CODES.has(error.errorCode);
          await updateIngressReceipt({
            runtime_root: deps.runtimeRoot,
            session_id: sessionId,
            client_ingress_id: ingressId,
            changes: {
              status: notDelivered ? "failed" : "unresolved",
              error_code: error.errorCode,
            },
          }).catch(() => {});
          deps.sendError(res, error.message, 409, origin, error.errorCode, {
            delivery_state: notDelivered ? "not_delivered" : "unresolved",
          });
          return;
        }
        await updateIngressReceipt({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          client_ingress_id: ingressId,
          changes: { status: "unresolved", error_code: "live_steering_delivery_unresolved" },
        }).catch(() => {});
        deps.sendError(
          res,
          error instanceof Error ? error.message : "steering delivery failed",
          409,
          origin,
          "live_steering_delivery_unresolved",
          { delivery_state: "unresolved" },
        );
      }
    });
  } catch (error) {
    deps.sendError(
      res,
      error instanceof Error ? error.message : "steering delivery failed",
      409,
      origin,
      "live_steering_delivery_unresolved",
      { delivery_state: "unresolved" },
    );
  }
}

async function handleInterruptTurn(
  deps: NativeSessionGatewayDeps,
  oarRuntime: TsChatOarRuntime,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  rawSessionId: string,
  rawTurnId: string,
  origin: string | null,
): Promise<void> {
  const sessionId = validateOpaqueSegment(rawSessionId, "session_id");
  const turnId = validateOpaqueSegment(rawTurnId, "turn_id");
  if (
    !sessionId ||
    !turnId ||
    (oarRuntime.getBoundSession(sessionId) === undefined &&
      !oarRuntime.hasInflightTurn(sessionId, turnId))
  ) {
    deps.proxy(req, res, origin);
    return;
  }

  try {
    const turn = await oarRuntime.interruptTurn(sessionId, turnId);
    deps.sendJson(
      res,
      {
        ok: true,
        schema_version: "loopx_chat_turn_interrupt_v1",
        session_id: sessionId,
        turn_id: turnId,
        status: turn.status,
      },
      200,
      origin,
    );
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError && error.code === "chat_key_error") {
      deps.sendError(res, "chat turn was not found", 404, origin);
      return;
    }
    if (error instanceof TsChatOarRuntimeError) {
      deps.sendError(
        res,
        error.message,
        424,
        origin,
        error.errorCode,
        error.gate ? { gate: error.gate } : undefined,
      );
      return;
    }
    deps.sendError(
      res,
      error instanceof Error ? error.message : "interrupt failed",
      500,
      origin,
    );
  }
}

async function handleCloseSession(
  deps: NativeSessionGatewayDeps,
  oarRuntime: TsChatOarRuntime,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  rawSessionId: string,
  origin: string | null,
): Promise<void> {
  const sessionId = validateOpaqueSegment(rawSessionId, "session_id");
  if (!sessionId || oarRuntime.getBoundSession(sessionId) === undefined) {
    deps.proxy(req, res, origin);
    return;
  }

  try {
    const closed = await oarRuntime.closeSession(sessionId);
    if (!closed) {
      deps.sendError(res, "chat session was not found", 404, origin);
      return;
    }
    deps.sendJson(res, { ok: true, session_id: sessionId, closed: true }, 200, origin);
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError && error.code === "chat_runtime_error") {
      if (
        error.message === "chat session already has an active turn" ||
        error.message === "managed_session_turn_active"
      ) {
        deps.sendError(
          res,
          "interrupt the active Agent turn before closing the session",
          409,
          origin,
          "managed_session_turn_active",
        );
        return;
      }
      if (
        error.message === "chat session has pending queued turns" ||
        error.message === "managed_session_queue_pending"
      ) {
        deps.sendError(
          res,
          "complete queued Agent turns before closing the session",
          409,
          origin,
          "managed_session_queue_pending",
        );
        return;
      }
    }
    if (error instanceof EffectRuntimeRequestError && error.code === "chat_value_error") {
      deps.sendError(res, error.message, 400, origin);
      return;
    }
    deps.sendError(
      res,
      error instanceof Error ? error.message : "failed to close chat session",
      500,
      origin,
    );
  }
}

/**
 * Attempt to handle a store-backed or OAR-backed Chat route natively.
 * Returns `true` if the gateway claimed the request (including streaming or
 * proxying after inspecting session/turn state), or `false` to fall through.
 */
export function tryHandleNativeSessionRoute(
  deps: NativeSessionGatewayDeps,
  req: http.IncomingMessage,
  res: http.ServerResponse,
  rawPathname: string,
  targetPath: string,
  origin: string | null,
): boolean {
  const method = req.method;
  if (method === "GET" && rawPathname === CHAT_SESSIONS_PATH) {
    void handleListSessions(deps, req, res, targetPath, origin);
    return true;
  }

  const parts = splitRawPathSegments(rawPathname);
  if (parts.length < 4 || parts[0] !== "api" || parts[1] !== "chat" || parts[2] !== "sessions") {
    return false;
  }

  if (
    method === "GET" &&
    parts.length === 7 &&
    parts[4] === "turns" &&
    parts[6] === "events"
  ) {
    const task = handleTurnEvents(deps, req, res, targetPath, parts[3], parts[5], origin);
    deps.activeSseTasks.add(task);
    void task.catch(() => {}).finally(() => {
      deps.activeSseTasks.delete(task);
    });
    return true;
  }

  const oarRuntime = deps.oarRuntime;
  if (!oarRuntime) return false;

  if (method === "GET" && parts.length === 5 && parts[4] === "oar-status") {
    void handleOarStatus(deps, oarRuntime, req, res, parts[3], origin);
    return true;
  }
  if (method === "POST" && parts.length === 5 && parts[4] === "turns") {
    void handleSubmitTurn(deps, oarRuntime, req, res, parts[3], origin);
    return true;
  }
  if (
    method === "POST" &&
    parts.length === 7 &&
    parts[4] === "turns" &&
    parts[6] === "steer"
  ) {
    void handleSteerTurn(deps, oarRuntime, req, res, parts[3], parts[5], origin);
    return true;
  }
  if (
    method === "POST" &&
    parts.length === 7 &&
    parts[4] === "turns" &&
    parts[6] === "interrupt"
  ) {
    void handleInterruptTurn(deps, oarRuntime, req, res, parts[3], parts[5], origin);
    return true;
  }
  if (method === "DELETE" && parts.length === 4) {
    void handleCloseSession(deps, oarRuntime, req, res, parts[3], origin);
    return true;
  }

  return false;
}
