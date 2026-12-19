import { createHash } from "node:crypto";

export const LARK_EVENT_ID_PATTERN = /^[A-Za-z0-9._:-]{1,240}$/;
export const LARK_MESSAGE_ID_PATTERN = /^om_[A-Za-z0-9_-]+$/;
export const LARK_CHAT_ID_PATTERN = /^oc_[A-Za-z0-9_-]+$/;
export const LARK_OPEN_ID_PATTERN = /^ou_[A-Za-z0-9_-]+$/;
export const LARK_UNION_ID_PATTERN = /^on_[A-Za-z0-9_-]+$/;
export const LARK_APP_ID_PATTERN = /^cli_[A-Za-z0-9_-]+$/;
export const SAFE_LARK_PROFILE_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
export const SAFE_EXTERNAL_TOKEN_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,199}$/;
export const PROVIDER_RECEIPT_DIGEST_PATTERN = /^sha256:[0-9a-f]{16,64}$/;

export function assertValidLarkAppId(value: unknown, context = "bot_app_id"): string {
  const normalized = typeof value === "string" ? value.trim() : "";
  if (!LARK_APP_ID_PATTERN.test(normalized)) {
    throw new Error(`${context} must be a valid Lark cli_* application id`);
  }
  return normalized;
}

export function assertValidLarkMessageId(value: unknown, context = "message_id"): string {
  const normalized = typeof value === "string" ? value.trim() : "";
  if (!LARK_MESSAGE_ID_PATTERN.test(normalized)) {
    throw new Error(`${context} must be a valid Lark om_* message id`);
  }
  return normalized;
}

export function assertValidLarkChatId(value: unknown, context = "chat_id"): string {
  const normalized = typeof value === "string" ? value.trim() : "";
  if (!LARK_CHAT_ID_PATTERN.test(normalized)) {
    throw new Error(`${context} must be a valid Lark oc_* chat id`);
  }
  return normalized;
}

export function assertValidLarkOpenId(value: unknown, context = "open_id"): string {
  const normalized = typeof value === "string" ? value.trim() : "";
  if (!LARK_OPEN_ID_PATTERN.test(normalized)) {
    throw new Error(`${context} must be a valid Lark ou_* open id`);
  }
  return normalized;
}

export function assertValidLarkProfile(value: unknown, context = "profile"): string {
  const normalized = typeof value === "string" ? value.trim() : "";
  if (!SAFE_LARK_PROFILE_PATTERN.test(normalized)) {
    throw new Error(`${context} must be an explicit safe lark-cli profile name`);
  }
  return normalized;
}

export function externalEventRef(eventId: string): string {
  const normalized = String(eventId ?? "").trim();
  if (!SAFE_EXTERNAL_TOKEN_PATTERN.test(normalized)) {
    throw new Error("event_id must be an opaque public-safe token");
  }
  const digest = createHash("sha256").update(normalized, "utf-8").digest("hex").slice(0, 24);
  return `sha256:${digest}`;
}

export function canonicalJsonStringify(value: unknown): string {
  if (value === null || typeof value !== "object") {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJsonStringify(item)).join(",")}]`;
  }
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record).sort();
  const entries = keys
    .filter((key) => record[key] !== undefined)
    .map((key) => `${JSON.stringify(key)}:${canonicalJsonStringify(record[key])}`);
  return `{${entries.join(",")}}`;
}

export function canonicalSha256Prefixed(value: unknown): string {
  const encoded = canonicalJsonStringify(value);
  const digest = createHash("sha256").update(encoded, "utf-8").digest("hex");
  return `sha256:${digest}`;
}
