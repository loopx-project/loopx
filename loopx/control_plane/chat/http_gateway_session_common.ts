/**
 * Shared request helpers and gateway dependency contract for native Chat
 * HTTP/SSE route handlers.
 */

import type http from "node:http";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import type { OpenSessionOptions, TsChatOarRuntime } from "./chat_oar_runtime.ts";
import {
  CHAT_JSON_MAX_BYTES,
  dirOpaqueId,
  isRecord,
  nodeErrCode,
} from "./chat_store_io.ts";

export const CHAT_SESSIONS_PATH = "/api/chat/sessions";

export interface NativeSessionGatewayDeps {
  readonly runtimeRoot: string;
  readonly oarRuntime?: TsChatOarRuntime;
  readonly maxJsonBodyBytes: number;
  readonly maxTurnBodyBytes: number;
  readonly ssePollIntervalMs?: number;
  readonly sseHeartbeatIntervalMs?: number;
  readonly syncTurnWaitTimeoutMs?: number | null;
  readonly steerStartWaitTimeoutMs?: number;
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

export function compactText(value: unknown, limit = 600): string {
  return String(value ?? "").trim().replace(/\s+/g, " ").slice(0, limit).trim();
}

export function queryText(params: URLSearchParams, key: string, limit: number): string | null {
  const first = params.get(key);
  if (first === null) return null;
  return compactText(first, limit) || null;
}

export function parseRawQuery(targetPath: string): URLSearchParams {
  const qIdx = targetPath.indexOf("?");
  if (qIdx < 0) return new URLSearchParams();
  const hIdx = targetPath.indexOf("#", qIdx + 1);
  const raw = hIdx >= 0 ? targetPath.slice(qIdx + 1, hIdx) : targetPath.slice(qIdx + 1);
  return new URLSearchParams(raw);
}

export function rawHeaderFirst(rawHeaders: readonly string[], name: string): string | null {
  const target = name.toLowerCase();
  for (let i = 0; i + 1 < rawHeaders.length; i += 2) {
    if (rawHeaders[i].toLowerCase() === target) {
      return rawHeaders[i + 1];
    }
  }
  return null;
}

export function splitRawPathSegments(rawPathname: string): string[] {
  const trimmed = rawPathname.replace(/^\/+|\/+$/g, "");
  return trimmed ? trimmed.split("/") : [];
}

export function validateOpaqueSegment(value: string, field: string): string | null {
  try {
    return dirOpaqueId(value, field);
  } catch {
    return null;
  }
}

export function validateChatTurnEnvelope(body: Record<string, unknown>): string | null {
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

export function isOsError(error: unknown): boolean {
  if (error instanceof EffectRuntimeRequestError && error.code === "chat_os_error") {
    return true;
  }
  const code = nodeErrCode(error);
  return code !== null && code !== "";
}

export function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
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
