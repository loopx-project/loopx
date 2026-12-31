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

import { randomUUID } from "node:crypto";
import { stat } from "node:fs/promises";
import type http from "node:http";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { resolveOarRuntimeId } from "../oar/runtime_loader.ts";
import {
  TsChatOarRuntimeError,
  type OpenSessionOptions,
  type TsChatOarRuntime,
} from "./chat_oar_runtime.ts";
import { listSessions, loadSession } from "./chat_session_store.ts";
import { isRecord } from "./chat_store_io.ts";
import {
  CHAT_SESSIONS_PATH,
  compactText,
  isOsError,
  parseRawQuery,
  queryText,
  splitRawPathSegments,
  validateChatTurnEnvelope,
  validateOpaqueSegment,
  type NativeSessionGatewayDeps,
} from "./http_gateway_session_common.ts";
import { handleTurnEvents } from "./http_gateway_session_events.ts";
import { handleSteerTurn } from "./http_gateway_session_steering.ts";

export { CHAT_SESSIONS_PATH, type NativeSessionGatewayDeps } from "./http_gateway_session_common.ts";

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

const CHAT_TURN_ALLOWED_FIELDS = new Set([
  "message",
  "client_turn_id",
  "attachments",
  "uploads",
  "delivery",
  "if_session_updated_at",
  "resume_queued_turn_id",
]);

function handleNativeRouteFailure(
  deps: NativeSessionGatewayDeps,
  res: http.ServerResponse,
  origin: string | null,
  error: unknown,
): void {
  if (!res.headersSent && !res.writableEnded && !res.destroyed) {
    const message =
      error instanceof Error && error.message
        ? error.message
        : "Internal chat gateway error.";
    try {
      deps.sendError(res, message, 500, origin, "chat_gateway_internal_error");
      return;
    } catch {
      // Fall through to socket destruction if writing the error response fails.
    }
  }
  if (!res.destroyed) {
    res.destroy();
  }
}

function runNativeHandler(
  deps: NativeSessionGatewayDeps,
  res: http.ServerResponse,
  origin: string | null,
  fn: () => Promise<void>,
): Promise<void> {
  let task: Promise<void>;
  try {
    task = fn();
  } catch (error) {
    handleNativeRouteFailure(deps, res, origin, error);
    return Promise.resolve();
  }
  return task.catch((error) => {
    handleNativeRouteFailure(deps, res, origin, error);
  });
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
  const bound = oarRuntime.getBoundSession(sessionId);
  if (bound === undefined) {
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
    const openOptions = resolveEligibleOarOpenOptions(
      sessionId,
      session,
      oarRuntime,
      deps.openSessionDefaults,
    );
    if (
      !openOptions ||
      typeof session.goal_id !== "string" ||
      !session.goal_id.trim()
    ) {
      deps.proxy(req, res, origin);
      return;
    }
    const cwdInfo = await stat(bound.workDir || openOptions.cwd);
    if (!cwdInfo.isDirectory()) {
      deps.sendError(res, "Runtime status is unavailable for this conversation.", 503, origin);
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
        deps.sendError(res, error.message, 400, origin, error.code);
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
    void runNativeHandler(deps, res, origin, () =>
      handleListSessions(deps, req, res, targetPath, origin),
    );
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
    const task = runNativeHandler(deps, res, origin, () =>
      handleTurnEvents(deps, req, res, targetPath, parts[3], parts[5], origin),
    );
    deps.activeSseTasks.add(task);
    void task.finally(() => {
      deps.activeSseTasks.delete(task);
    });
    return true;
  }

  const oarRuntime = deps.oarRuntime;
  if (!oarRuntime) return false;

  if (method === "GET" && parts.length === 5 && parts[4] === "oar-status") {
    void runNativeHandler(deps, res, origin, () =>
      handleOarStatus(deps, oarRuntime, req, res, parts[3], origin),
    );
    return true;
  }
  if (method === "POST" && parts.length === 5 && parts[4] === "turns") {
    void runNativeHandler(deps, res, origin, () =>
      handleSubmitTurn(deps, oarRuntime, req, res, parts[3], origin),
    );
    return true;
  }
  if (
    method === "POST" &&
    parts.length === 7 &&
    parts[4] === "turns" &&
    parts[6] === "steer"
  ) {
    void runNativeHandler(deps, res, origin, () =>
      handleSteerTurn(deps, oarRuntime, req, res, parts[3], parts[5], origin),
    );
    return true;
  }
  if (
    method === "POST" &&
    parts.length === 7 &&
    parts[4] === "turns" &&
    parts[6] === "interrupt"
  ) {
    void runNativeHandler(deps, res, origin, () =>
      handleInterruptTurn(deps, oarRuntime, req, res, parts[3], parts[5], origin),
    );
    return true;
  }
  if (method === "DELETE" && parts.length === 4) {
    void runNativeHandler(deps, res, origin, () =>
      handleCloseSession(deps, oarRuntime, req, res, parts[3], origin),
    );
    return true;
  }

  return false;
}
