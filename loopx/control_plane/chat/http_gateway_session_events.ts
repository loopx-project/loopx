/**
 * Native SSE event-stream handler for `GET /api/chat/sessions/:id/turns/:tid/events`.
 */

import { once } from "node:events";
import type http from "node:http";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { publicActivityEvent } from "./chat_activity.ts";
import { eventsAfter } from "./chat_event_store.ts";
import {
  executionLockPath,
  inspectExecutionLockLiveness,
} from "./chat_oar_runtime.ts";
import {
  TERMINAL_EVENT_BY_TURN_STATE,
  TERMINAL_EVENT_KINDS,
  TERMINAL_TURN_STATES,
  chatStorePaths,
  isRecord,
} from "./chat_store_io.ts";
import { loadTurn, updateTurn } from "./chat_turn_store.ts";
import {
  abortableSleep,
  parseRawQuery,
  rawHeaderFirst,
  validateOpaqueSegment,
  type NativeSessionGatewayDeps,
} from "./http_gateway_session_common.ts";

const DEFAULT_SSE_POLL_INTERVAL_MS = 50;
const DEFAULT_SSE_HEARTBEAT_INTERVAL_MS = 15_000;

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

export async function handleTurnEvents(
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
  let terminalSent = false;
  let recoveredTerminal = Object.hasOwn(
    TERMINAL_EVENT_BY_TURN_STATE,
    String(initialTurn.status ?? ""),
  );

  try {
    while (!controller.signal.aborted && !res.destroyed && !res.writableEnded) {
      const terminalKind = TERMINAL_EVENT_BY_TURN_STATE[String(turn.status ?? "")] ?? null;
      // failTurn persists status before appending its event. Sample the exact
      // producer before the suffix read since it can finish during that read.
      const draining = terminalKind && !terminalSent && deps.oarRuntime?.hasInflightTurn(sessionId, turnId);
      let events = await eventsAfter(paths, sessionId, turnId, cursor, {
        terminalKind,
        awaitingTerminal,
      });
      if (draining && events.length === 0) {
        recoveredTerminal = false;
      } else if (terminalKind && events.length === 0 && !recoveredTerminal) {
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
        terminalSent ||= TERMINAL_EVENT_KINDS.has(kind);
        if (awaitingTerminal && terminalSent) {
          res.end();
          return;
        }
      }
      if (terminalKind && !draining && events.length === 0) {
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
      if (!terminalSent && Date.now() - lastHeartbeatAt >= heartbeatIntervalMs) {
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
