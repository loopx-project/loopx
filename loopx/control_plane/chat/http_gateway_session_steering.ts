/**
 * Native live-steering route handler (`POST /api/chat/sessions/:id/turns/:tid/steer`)
 * and durable ingress-receipt reconciliation helpers.
 */

import { createHash } from "node:crypto";
import type http from "node:http";

import type { JsonObject } from "../effect_program.ts";
import {
  EffectRuntimeConflictError,
  EffectRuntimeRequestError,
} from "../effect_runtime_errors.ts";
import { planChatSteeringReadback } from "../turn_driver/chat_queue_steering.ts";
import { appendEventsBatch, eventsAfter } from "./chat_event_store.ts";
import {
  createIngressReceipt,
  strictIngressReceipt,
  updateIngressReceipt,
} from "./chat_ingress_receipts_store.ts";
import {
  TsChatOarRuntimeError,
  type TsChatOarRuntime,
} from "./chat_oar_runtime.ts";
import { appendMessage, loadSession } from "./chat_session_store.ts";
import {
  CHAT_EVENT_SCHEMA_VERSION,
  chatStorePaths,
  deliveryPath,
  isRecord,
  utcNowIso,
  withChatLocks,
} from "./chat_store_io.ts";
import { loadTurn } from "./chat_turn_store.ts";
import {
  abortableSleep,
  validateChatTurnEnvelope,
  validateOpaqueSegment,
  type NativeSessionGatewayDeps,
} from "./http_gateway_session_common.ts";

const DEFAULT_STEER_START_WAIT_TIMEOUT_MS = 5_000;
const STEER_START_POLL_INTERVAL_MS = 20;
const MAX_STEER_MESSAGE_CHARS = 12_000;
const STEERABLE_TURN_STATUSES = new Set(["queued", "starting", "running"]);
const SESSION_IDENTITY_FIELDS = [
  "session_mode",
  "agent_id",
  "adapter_kind",
  "upstream_thread_id",
  "channel_id",
  "goal_id",
  "steward_context",
  "project_context",
  "manager_authorization_scope_id",
] as const;
const CHAT_STEER_ALLOWED_FIELDS = new Set([
  "message",
  "client_ingress_id",
  "attachments",
]);
// Matches Python `loopx/chat/runtime.py` STEERING_NOT_DELIVERED_CODES exactly:
// confirmed pre-send failures safe to retry with a fresh ingress id.
const STEERING_NOT_DELIVERED_CODES = new Set([
  "attached_session_live_steering_unavailable",
  "live_steering_turn_mismatch",
  "live_steering_requires_active_turn",
  "live_steering_session_not_attached",
  "live_steering_turn_not_started",
]);

function steeringMessageId(ingressId: string): string {
  return `steer-${createHash("sha256").update(ingressId, "utf8").digest("hex")}`;
}

function pyJsonString(value: string): string {
  return JSON.stringify(value).replace(/[\u007f-\uffff]/g, (ch) => {
    const hex = ch.charCodeAt(0).toString(16).padStart(4, "0");
    return `\\u${hex}`;
  });
}

// Matches Python `queued_admission._steering_client_message_id` byte-for-byte.
function steeringClientMessageId(sessionId: string, clientIngressId: string): string {
  const payload = `[${pyJsonString(sessionId)}, ${pyJsonString(clientIngressId)}]`;
  return `loopx-steer-${createHash("sha256").update(payload, "utf8").digest("hex")}`;
}

function mapLocalPreSendSteeringCode(code: string): string | null {
  if (code === "steer_turn_mismatch") return "live_steering_turn_mismatch";
  if (code === "steer_session_unavailable") return "live_steering_session_not_attached";
  return STEERING_NOT_DELIVERED_CODES.has(code) ? code : null;
}

function jsonValueEqual(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (a === null || b === null || typeof a !== "object" || typeof b !== "object") {
    return false;
  }
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((v, idx) => jsonValueEqual(v, b[idx]));
  }
  const ra = a as Record<string, unknown>;
  const rb = b as Record<string, unknown>;
  const ka = Object.keys(ra);
  const kb = Object.keys(rb);
  if (ka.length !== kb.length) return false;
  return ka.every((k) => Object.hasOwn(rb, k) && jsonValueEqual(ra[k], rb[k]));
}

function sessionIdentityMatches(a: JsonObject, b: JsonObject): boolean {
  return SESSION_IDENTITY_FIELDS.every((key) => jsonValueEqual(a[key] ?? null, b[key] ?? null));
}

async function recordSteeringDelivery(
  deps: NativeSessionGatewayDeps,
  paths: ReturnType<typeof chatStorePaths>,
  options: {
    readonly sessionId: string;
    readonly turnId: string;
    readonly ingressId: string;
    readonly message: string;
    readonly messageId: string;
    readonly landed: string | null;
    readonly deliveryMode: string | null;
    readonly nativeSteering: JsonObject;
  },
): Promise<void> {
  const { sessionId, turnId, ingressId, message, messageId, landed, deliveryMode } = options;
  await appendMessage({
    runtime_root: deps.runtimeRoot,
    session_id: sessionId,
    role: "user",
    text: message,
    turn_id: turnId,
    origin: "web",
    message_id: messageId,
  });
  const eventPayload: JsonObject = {
    client_ingress_id: ingressId,
    origin: "web",
    ...(landed !== null ? { landed } : {}),
    ...(deliveryMode !== null ? { delivery_mode: deliveryMode } : {}),
    message_id: messageId,
  };
  const existingEvents = await eventsAfter(paths, sessionId, turnId, null);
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
      turn_id: turnId,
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
      active_turn_id: turnId,
      error_code: null,
      native_steering: options.nativeSteering,
    },
  });
}

async function reconcileSteeringDelivery(
  deps: NativeSessionGatewayDeps,
  oarRuntime: TsChatOarRuntime,
  paths: ReturnType<typeof chatStorePaths>,
  sessionId: string,
  ingressId: string,
  messageId: string,
  receipt: JsonObject,
): Promise<{ turnId: string; landed: string | null; deliveryMode: string | null } | null> {
  const capture = isRecord(receipt.native_steering) ? receipt.native_steering : null;
  if (!capture || typeof capture.local_turn_id !== "string" || !capture.local_turn_id) {
    return null;
  }
  const localTurnId = capture.local_turn_id;
  const loadedSession = await loadSession({
    runtime_root: deps.runtimeRoot,
    session_id: sessionId,
  });
  const session = isRecord(loadedSession.session) ? loadedSession.session : null;
  if (!session || session.status === "closed") return null;
  const loadedTurn = await loadTurn({
    runtime_root: deps.runtimeRoot,
    session_id: sessionId,
    turn_id: localTurnId,
  });
  const turn = isRecord(loadedTurn.turn) ? loadedTurn.turn : null;
  if (!turn) return null;

  const bound = oarRuntime.getBoundSession(sessionId);
  const sessionThreadId =
    typeof session.upstream_thread_id === "string" ? session.upstream_thread_id : "";
  const adapterThreadId =
    bound && !bound.unhealthy && bound.nativeSessionId
      ? bound.nativeSessionId
      : sessionThreadId;
  const facts: JsonObject = {
    receipt,
    session_id: sessionId,
    session_adapter_kind: session.adapter_kind ?? null,
    expected_client_message_id: steeringClientMessageId(sessionId, ingressId),
    session_thread_id: sessionThreadId,
    adapter_thread_id: adapterThreadId,
    turn: {
      turn_id: turn.turn_id ?? null,
      upstream_turn_id: turn.upstream_turn_id ?? null,
    },
  };
  let decision: JsonObject;
  try {
    decision = planChatSteeringReadback(facts);
  } catch {
    return null;
  }
  if (decision.action !== "confirmed") return null;

  const freshLoaded = await loadSession({
    runtime_root: deps.runtimeRoot,
    session_id: sessionId,
  });
  const fresh = isRecord(freshLoaded.session) ? freshLoaded.session : null;
  if (!fresh || fresh.status === "closed" || !sessionIdentityMatches(fresh, session)) {
    return null;
  }

  const landed = typeof decision.landed === "string" ? decision.landed : null;
  const deliveryMode =
    typeof decision.delivery_mode === "string" ? decision.delivery_mode : null;
  const message = typeof receipt.message === "string" ? receipt.message : "";
  const settledNative: JsonObject = {
    ...capture,
    ...(landed !== null ? { landed } : {}),
    ...(deliveryMode !== null ? { delivery_mode: deliveryMode } : {}),
  };
  await recordSteeringDelivery(deps, paths, {
    sessionId,
    turnId: String(turn.turn_id),
    ingressId,
    message,
    messageId,
    landed,
    deliveryMode,
    nativeSteering: settledNative,
  });
  return { turnId: String(turn.turn_id), landed, deliveryMode };
}

function steeringTargetReady(
  session: JsonObject,
  turn: JsonObject,
  turnId: string,
  bound: ReturnType<TsChatOarRuntime["getBoundSession"]>,
): { ready: boolean; upstreamTurnId: string } {
  const upstreamTurnId =
    typeof turn.upstream_turn_id === "string" ? turn.upstream_turn_id.trim() : "";
  const sessionThreadId =
    typeof session.upstream_thread_id === "string" ? session.upstream_thread_id.trim() : "";
  const threadMatches =
    !bound?.nativeSessionId || sessionThreadId === bound.nativeSessionId;
  const ready = Boolean(
    bound &&
      !bound.unhealthy &&
      bound.unconfirmedTurnId === null &&
      bound.activeTurnId === turnId &&
      bound.activeUpstreamTurnId &&
      upstreamTurnId &&
      upstreamTurnId === bound.activeUpstreamTurnId &&
      threadMatches,
  );
  return { ready, upstreamTurnId };
}

async function waitForSteeringStart(
  deps: NativeSessionGatewayDeps,
  oarRuntime: TsChatOarRuntime,
  sessionId: string,
  turnId: string,
  ingressId: string,
  deadlineMs: number,
  signal: AbortSignal,
  options: { readonly stopOnExistingReceipt: boolean },
): Promise<"ready" | "stopped" | "timed_out" | "disconnected"> {
  while (true) {
    if (signal.aborted || deps.isClosing()) {
      return "disconnected";
    }
    if (options.stopOnExistingReceipt) {
      let existing: JsonObject;
      try {
        existing = await strictIngressReceipt({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          client_ingress_id: ingressId,
        });
      } catch {
        // Fail closed into the locked createIngressReceipt path so unreadable/corrupt
        // receipts surface as 409 unresolved instead of timing out as not_delivered.
        return "stopped";
      }
      if (isRecord(existing.receipt)) {
        return "stopped";
      }
    }
    const loadedSession = await loadSession({
      runtime_root: deps.runtimeRoot,
      session_id: sessionId,
    }).catch(() => ({ session: null }));
    const session = isRecord(loadedSession.session) ? loadedSession.session : null;
    if (
      !session ||
      session.status === "closed" ||
      session.session_mode !== "managed_runtime" ||
      session.active_turn_id !== turnId
    ) {
      return "stopped";
    }
    const loadedTurn = await loadTurn({
      runtime_root: deps.runtimeRoot,
      session_id: sessionId,
      turn_id: turnId,
    }).catch(() => ({ turn: null }));
    const turn = isRecord(loadedTurn.turn) ? loadedTurn.turn : null;
    if (!turn || !STEERABLE_TURN_STATUSES.has(String(turn.status ?? ""))) {
      return "stopped";
    }
    const bound = oarRuntime.getBoundSession(sessionId);
    if (bound && bound.unconfirmedTurnId !== null) {
      return "stopped";
    }
    const { ready } = steeringTargetReady(session, turn, turnId, bound);
    if (ready) {
      return "ready";
    }
    if (!oarRuntime.hasInflightTurn(sessionId, turnId)) {
      return "stopped";
    }
    const remaining = deadlineMs - Date.now();
    if (remaining <= 0) {
      return "timed_out";
    }
    await abortableSleep(Math.min(STEER_START_POLL_INTERVAL_MS, remaining), signal);
  }
}

async function handleExistingSteeringReceipt(
  deps: NativeSessionGatewayDeps,
  oarRuntime: TsChatOarRuntime,
  paths: ReturnType<typeof chatStorePaths>,
  res: http.ServerResponse,
  origin: string | null,
  sessionId: string,
  turnId: string,
  ingressId: string,
  messageId: string,
  receipt: JsonObject,
): Promise<void> {
  const status = String(receipt.status ?? "");
  const activeTurnId =
    typeof receipt.active_turn_id === "string" ? receipt.active_turn_id : "";
  if (status === "delivered" && activeTurnId === turnId) {
    const loadedTurn = await loadTurn({
      runtime_root: deps.runtimeRoot,
      session_id: sessionId,
      turn_id: activeTurnId,
    });
    if (!isRecord(loadedTurn.turn)) {
      deps.sendError(
        res,
        "本轮追加指令未确认接收。请保留草稿并检查当前状态。",
        409,
        origin,
        "live_steering_turn_missing",
        { delivery_state: "unresolved" },
      );
      return;
    }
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
      : "";
  if (status === "failed" && savedCode && STEERING_NOT_DELIVERED_CODES.has(savedCode)) {
    deps.sendError(
      res,
      "本轮追加指令未送达。请检查当前回合与执行器，条件恢复后可重试原文。",
      409,
      origin,
      savedCode,
      { delivery_state: "not_delivered" },
    );
    return;
  }
  const reconciled = await reconcileSteeringDelivery(
    deps,
    oarRuntime,
    paths,
    sessionId,
    ingressId,
    messageId,
    receipt,
  );
  if (reconciled !== null) {
    if (reconciled.turnId !== turnId) {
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
    deps.sendJson(
      res,
      {
        ok: true,
        schema_version: "loopx_chat_turn_steer_v1",
        status: "delivered",
        session_id: sessionId,
        turn_id: reconciled.turnId,
        created: false,
        client_ingress_id: ingressId,
        message_id: messageId,
        ...(reconciled.landed !== null ? { landed: reconciled.landed } : {}),
        ...(reconciled.deliveryMode !== null
          ? { delivery_mode: reconciled.deliveryMode }
          : {}),
      },
      200,
      origin,
    );
    return;
  }
  deps.sendError(
    res,
    "本轮追加指令未确认接收。请保留草稿并检查当前状态。",
    409,
    origin,
    savedCode || "live_steering_delivery_unresolved",
    { delivery_state: "unresolved" },
  );
}

async function handleSteerDeliveryError(
  deps: NativeSessionGatewayDeps,
  res: http.ServerResponse,
  origin: string | null,
  sessionId: string,
  ingressId: string,
  providerConfirmed: boolean,
  failNotDelivered: (errorCode: string) => Promise<void>,
  error: unknown,
): Promise<void> {
  if (providerConfirmed) {
    // Do not overwrite pending receipt once provider confirmed delivery.
    deps.sendError(
      res,
      "本轮追加指令未确认接收。请保留草稿并检查当前状态。",
      409,
      origin,
      "live_steering_delivery_unresolved",
      { delivery_state: "unresolved" },
    );
    return;
  }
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
    if (error.errorCode === "steer_rejected") {
      await updateIngressReceipt({
        runtime_root: deps.runtimeRoot,
        session_id: sessionId,
        client_ingress_id: ingressId,
        changes: { status: "failed", error_code: "live_steering_rejected" },
      }).catch(() => {});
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
    if (error.errorCode === "oar_abort_unconfirmed") {
      await updateIngressReceipt({
        runtime_root: deps.runtimeRoot,
        session_id: sessionId,
        client_ingress_id: ingressId,
        changes: { status: "unresolved", error_code: error.errorCode },
      }).catch(() => {});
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
    const localCode = mapLocalPreSendSteeringCode(error.errorCode);
    if (localCode !== null) {
      await failNotDelivered(localCode);
      return;
    }
    await updateIngressReceipt({
      runtime_root: deps.runtimeRoot,
      session_id: sessionId,
      client_ingress_id: ingressId,
      changes: {
        status: "unresolved",
        error_code: error.errorCode,
      },
    }).catch(() => {});
    deps.sendError(res, error.message, 409, origin, error.errorCode, {
      delivery_state: "unresolved",
      ...(error.gate ? { gate: error.gate } : {}),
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

export async function handleSteerTurn(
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

  const abortController = new AbortController();
  const onDisconnect = () => {
    if (!res.writableEnded && !abortController.signal.aborted) {
      abortController.abort();
    }
  };
  res.once("close", onDisconnect);

  const waitTimeoutMs = Math.max(
    0,
    deps.steerStartWaitTimeoutMs ?? DEFAULT_STEER_START_WAIT_TIMEOUT_MS,
  );
  const deadlineMs = Date.now() + waitTimeoutMs;

  try {
    // Bounded wait before ingress admission / delivery lock (mirrors Python
    // `wait_for_web_steering_start`) so early steers right after 202 wait for
    // session binding, upstream_thread_id, and upstream_turn_id readiness.
    const preWait = await waitForSteeringStart(
      deps,
      oarRuntime,
      sessionId,
      turnId,
      ingressId,
      deadlineMs,
      abortController.signal,
      { stopOnExistingReceipt: true },
    );
    if (preWait === "disconnected") {
      if (!res.headersSent && !res.destroyed) {
        if (deps.isClosing()) {
          res.setHeader("Connection", "close");
          deps.sendError(res, "LoopX Chat gateway is shutting down.", 503, origin, "chat_gateway_closing");
        } else {
          deps.sendError(
            res,
            "本轮追加指令未送达。请检查当前回合与执行器，条件恢复后可重试原文。",
            409,
            origin,
            "live_steering_turn_not_started",
            { delivery_state: "not_delivered" },
          );
        }
      }
      return;
    }
    if (preWait === "timed_out") {
      deps.sendError(
        res,
        "本轮追加指令未送达。请检查当前回合与执行器，条件恢复后可重试原文。",
        409,
        origin,
        "live_steering_turn_not_started",
        { delivery_state: "not_delivered" },
      );
      return;
    }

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
          (error.code === "chat_value_error" || error.code === "chat_turn_replay_conflict")
        ) {
          deps.sendError(res, error.message, 400, origin, error.code, {
            delivery_state: "not_delivered",
          });
          return;
        }
        if (
          error instanceof EffectRuntimeConflictError &&
          error.code === "chat_session_conflict"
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
        await handleExistingSteeringReceipt(
          deps,
          oarRuntime,
          paths,
          res,
          origin,
          sessionId,
          turnId,
          ingressId,
          messageId,
          receipt,
        );
        return;
      }

      const failNotDelivered = async (errorCode: string): Promise<void> => {
        await updateIngressReceipt({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          client_ingress_id: ingressId,
          changes: { status: "failed", error_code: errorCode },
        }).catch(() => {});
        deps.sendError(
          res,
          "本轮追加指令未送达。请检查当前回合与执行器，条件恢复后可重试原文。",
          409,
          origin,
          errorCode,
          { delivery_state: "not_delivered" },
        );
      };

      let providerConfirmed = false;
      try {
        // Re-check session/turn/binding and run bounded wait inside the lock.
        const loadedInitial = await loadSession({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
        });
        const initialSession = isRecord(loadedInitial.session) ? loadedInitial.session : null;
        if (!initialSession || initialSession.status === "closed") {
          await updateIngressReceipt({
            runtime_root: deps.runtimeRoot,
            session_id: sessionId,
            client_ingress_id: ingressId,
            changes: { status: "failed", error_code: "live_steering_session_not_attached" },
          }).catch(() => {});
          deps.sendError(res, "chat session was not found", 404, origin);
          return;
        }
        const initialActiveTurnId =
          typeof initialSession.active_turn_id === "string"
            ? initialSession.active_turn_id
            : "";
        if (!initialActiveTurnId) {
          await failNotDelivered("live_steering_requires_active_turn");
          return;
        }
        if (initialActiveTurnId !== turnId) {
          await failNotDelivered("live_steering_turn_mismatch");
          return;
        }

        const inLockWait = await waitForSteeringStart(
          deps,
          oarRuntime,
          sessionId,
          turnId,
          ingressId,
          deadlineMs,
          abortController.signal,
          { stopOnExistingReceipt: false },
        );
        if (inLockWait === "disconnected" || inLockWait === "timed_out") {
          await failNotDelivered("live_steering_turn_not_started");
          return;
        }

        const freshSessionRes = await loadSession({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
        });
        const session = isRecord(freshSessionRes.session) ? freshSessionRes.session : null;
        if (!session || session.status === "closed") {
          await updateIngressReceipt({
            runtime_root: deps.runtimeRoot,
            session_id: sessionId,
            client_ingress_id: ingressId,
            changes: { status: "failed", error_code: "live_steering_session_not_attached" },
          }).catch(() => {});
          deps.sendError(res, "chat session was not found", 404, origin);
          return;
        }
        const activeTurnId =
          typeof session.active_turn_id === "string" ? session.active_turn_id : "";
        if (!activeTurnId) {
          await failNotDelivered("live_steering_requires_active_turn");
          return;
        }
        if (activeTurnId !== turnId) {
          await failNotDelivered("live_steering_turn_mismatch");
          return;
        }
        const freshTurnRes = await loadTurn({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          turn_id: activeTurnId,
        });
        const turn = isRecord(freshTurnRes.turn) ? freshTurnRes.turn : null;
        if (!turn || !STEERABLE_TURN_STATUSES.has(String(turn.status ?? ""))) {
          await failNotDelivered("live_steering_turn_mismatch");
          return;
        }
        const bound = oarRuntime.getBoundSession(sessionId);
        if (bound && bound.unconfirmedTurnId !== null) {
          await updateIngressReceipt({
            runtime_root: deps.runtimeRoot,
            session_id: sessionId,
            client_ingress_id: ingressId,
            changes: { status: "unresolved", error_code: "oar_abort_unconfirmed" },
          }).catch(() => {});
          deps.sendError(
            res,
            "Previous cancellation remains unconfirmed; steering blocked.",
            424,
            origin,
            "oar_abort_unconfirmed",
            {
              gate: {
                kind: "host_tool_gate",
                summary: "Previous cancellation remains unconfirmed; steering blocked.",
                next_action: "Inspect or interrupt the active turn before steering.",
              },
            },
          );
          return;
        }
        if (!bound || bound.unhealthy) {
          await failNotDelivered("live_steering_session_not_attached");
          return;
        }
        const { ready, upstreamTurnId } = steeringTargetReady(session, turn, activeTurnId, bound);
        if (!ready) {
          if (bound.activeTurnId !== activeTurnId) {
            await failNotDelivered("live_steering_turn_mismatch");
          } else {
            await failNotDelivered("live_steering_turn_not_started");
          }
          return;
        }

        // Persist Python-compatible native_steering identity before provider IO.
        const clientMessageId = steeringClientMessageId(sessionId, ingressId);
        const threadId =
          (typeof session.upstream_thread_id === "string" &&
            session.upstream_thread_id.trim()) ||
          bound.nativeSessionId;
        const nativeSteering: JsonObject = {
          local_turn_id: activeTurnId,
          thread_id: threadId,
          turn_id: upstreamTurnId,
          client_message_id: clientMessageId,
          queued_turn_id: null,
          origin: "web",
          adapter_kind: "oar_runtime",
          session_id: sessionId,
          client_ingress_id: ingressId,
        };
        await updateIngressReceipt({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          client_ingress_id: ingressId,
          changes: { native_steering: nativeSteering },
        });

        const result = await oarRuntime.steerActiveTurn(sessionId, {
          input: message,
          inputId: clientMessageId,
          expectedTurnId: activeTurnId,
        });
        providerConfirmed = true;

        // Immediately persist provider confirmation (leaving status="pending",
        // error_code=null) so replay can reconcile via planChatSteeringReadback
        // if transcript/event/final-receipt persistence fails afterwards.
        const settledNativeSteering: JsonObject = {
          ...nativeSteering,
          landed: result.landed,
          delivery_mode: result.delivery_mode,
        };
        await updateIngressReceipt({
          runtime_root: deps.runtimeRoot,
          session_id: sessionId,
          client_ingress_id: ingressId,
          changes: { native_steering: settledNativeSteering },
        });
        await recordSteeringDelivery(deps, paths, {
          sessionId,
          turnId: result.turn_id,
          ingressId,
          message,
          messageId,
          landed: result.landed,
          deliveryMode: result.delivery_mode,
          nativeSteering: settledNativeSteering,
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
        await handleSteerDeliveryError(
          deps,
          res,
          origin,
          sessionId,
          ingressId,
          providerConfirmed,
          failNotDelivered,
          error,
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
  } finally {
    res.off("close", onDisconnect);
  }
}
