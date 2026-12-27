import { SAFE_LARK_PROFILE_RE } from "./profile.ts";
import { createHash } from "node:crypto";

export const LARK_EVENT_ID_PATTERN = /^[A-Za-z0-9._:-]{1,200}$/;
export const LARK_MESSAGE_ID_PATTERN = /^om_[A-Za-z0-9_-]{1,120}$/;
export const LARK_CHAT_ID_PATTERN = /^oc_[A-Za-z0-9_-]{1,120}$/;
export const LARK_OPEN_ID_PATTERN = /^ou_[A-Za-z0-9_-]{1,120}$/;
export const LARK_UNION_ID_PATTERN = /^on_[A-Za-z0-9_-]{1,120}$/;
export const LARK_APP_ID_RE = /^cli_[A-Za-z0-9_-]{1,120}$/;
export const LARK_APP_ID_PATTERN = LARK_APP_ID_RE;
export { SAFE_LARK_PROFILE_RE };
export const SAFE_LARK_PROFILE_PATTERN = SAFE_LARK_PROFILE_RE;

export function isValidLarkAppId(value: unknown): value is string {
  return typeof value === "string" && LARK_APP_ID_RE.test(value.trim());
}

export function assertValidLarkAppId(value: unknown, context = "bot_app_id"): string {
  const normalized = typeof value === "string" ? value.trim() : "";
  if (!LARK_APP_ID_RE.test(normalized)) {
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
  if (!SAFE_LARK_PROFILE_RE.test(normalized)) {
    throw new Error(`${context} must be an explicit safe lark-cli profile name`);
  }
  return normalized;
}

// Persisted identities use UTC whole seconds or exactly six fractional digits.
// Dropping trailing zeroes changes the source digest of a pending request.
export function formatLarkUtc(date: Date, subMillis = 0): string {
  const seconds = date.toISOString().slice(0, 19);
  const micros = date.getUTCMilliseconds() * 1000 + subMillis;
  return micros ? `${seconds}.${String(micros).padStart(6, "0")}Z` : `${seconds}Z`;
}

function sortDeep(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortDeep);
  if (value !== null && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(value as Record<string, unknown>).sort()) {
      out[key] = sortDeep((value as Record<string, unknown>)[key]);
    }
    return out;
  }
  return value;
}

export function canonicalJsonStringify(value: unknown): string {
  return JSON.stringify(sortDeep(value));
}

export function canonicalSha256Prefixed(value: unknown): string {
  return `sha256:${createHash("sha256").update(canonicalJsonStringify(value), "utf-8").digest("hex")}`;
}
