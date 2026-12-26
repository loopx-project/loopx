/**
 * Normalize provider-reported context/cache usage for the Chat session record.
 *
 * Canonical TypeScript owner matching ``loopx/chat/context_usage.py`` 1:1.
 * Every number here is a truthful projection of a provider report: a field the
 * provider did not report stays ``null``. Missing facts are never replaced with
 * zeroes or estimates.
 */
import type { JsonObject } from "../effect_program.ts";
import { hasIntegralFloatToken, isRecord } from "./chat_store_io.ts";
import type { SourceNumbers } from "../runtime_decode.ts";

export const CONTEXT_USAGE_FIELDS: readonly string[] = [
  "context_tokens",
  "context_window",
  "input_tokens",
  "cached_input_tokens",
  "cache_write_tokens",
  "output_tokens",
  "total_tokens",
];

export const USAGE_SCOPE_REQUEST = "request";
export const USAGE_SCOPE_SESSION = "session";
export const USAGE_SCOPES: readonly string[] = [
  USAGE_SCOPE_REQUEST,
  USAGE_SCOPE_SESSION,
];

const MAX_TOKEN_COUNT = Number.MAX_SAFE_INTEGER;

function firstPresent(mapping: JsonObject, ...keys: string[]): unknown {
  for (const key of keys) {
    const value = mapping[key];
    if (value !== null && value !== undefined) {
      return value;
    }
  }
  return undefined;
}

function usageScope(value: unknown): string | null {
  return typeof value === "string" && USAGE_SCOPES.includes(value) ? value : null;
}

/**
 * Return a non-negative safe integer token count, or ``null`` when unreported.
 *
 * Booleans, NaN/Infinity, fractional numbers, negatives, and integers above
 * ``2**53 - 1`` are rejected.
 */
export function tokenCount(value: unknown): number | null {
  if (typeof value === "boolean" || typeof value !== "number") return null;
  if (!Number.isFinite(value) || !Number.isInteger(value)) return null;
  if (value < 0 || value > MAX_TOKEN_COUNT) return null;
  return value === 0 ? 0 : value;
}

function tokenCountWithSource(
  mapping: JsonObject,
  key: string,
  numbers?: SourceNumbers,
): number | null {
  const value = mapping[key];
  if (typeof value === "boolean" || typeof value !== "number") return null;
  if (!Number.isFinite(value) || !Number.isInteger(value)) return null;
  // Reject non-safe source integers even if JSON rounding made them appear equal to MAX_SAFE_INTEGER.
  const rawToken = numbers?.get(mapping)?.get(key);
  if (rawToken !== undefined && !hasIntegralFloatToken(mapping, key, numbers)) {
    try {
      const parsed = BigInt(rawToken);
      if (parsed < 0n || parsed > BigInt(MAX_TOKEN_COUNT)) return null;
    } catch {
      return null;
    }
  }
  if (value < 0 || value > MAX_TOKEN_COUNT) return null;
  return value === 0 ? 0 : value;
}

/**
 * Build the canonical token object, preserving unreported fields as ``null``.
 */
export function buildContextUsage(
  values: Readonly<Record<string, unknown>>,
  numbers?: SourceNumbers,
): JsonObject {
  const built: JsonObject = {};
  const srcObj = values as JsonObject;
  for (const field of CONTEXT_USAGE_FIELDS) {
    built[field] = numbers
      ? tokenCountWithSource(srcObj, field, numbers)
      : tokenCount(values[field]);
  }
  const scope = usageScope(values.usage_scope);
  if (scope !== null) {
    built.usage_scope = scope;
  }
  return built;
}

/**
 * Validate an already-shaped mapping into canonical form.
 *
 * Returns ``null`` for non-object values. Unknown keys are ignored, missing
 * canonical fields become ``null``, and malformed numbers are dropped.
 */
export function coerceContextUsage(
  value: unknown,
  numbers?: SourceNumbers,
): JsonObject | null {
  if (!isRecord(value)) return null;
  const built: JsonObject = {};
  for (const field of CONTEXT_USAGE_FIELDS) {
    built[field] = numbers
      ? tokenCountWithSource(value, field, numbers)
      : tokenCount(value[field]);
  }
  const scope = usageScope(value.usage_scope);
  if (scope !== null) {
    built.usage_scope = scope;
  }
  return built;
}

/**
 * Whether at least one canonical field carries a real numeric measurement.
 */
export function contextUsageHasData(
  contextUsage: JsonObject | null | undefined,
): boolean {
  if (!isRecord(contextUsage)) return false;
  return CONTEXT_USAGE_FIELDS.some((field) => tokenCount(contextUsage[field]) !== null);
}

/**
 * Validate a stored reading for public JSON projection.
 *
 * Returns ``null`` for non-mappings or all-null readings so legacy/empty
 * sessions stay uncluttered.
 */
export function projectContextUsage(value: unknown): JsonObject | null {
  const normalized = coerceContextUsage(value);
  if (normalized === null || !contextUsageHasData(normalized)) {
    return null;
  }
  return normalized;
}

function oarTokenTotals(usage: unknown): JsonObject {
  if (!isRecord(usage)) return {};
  for (const key of ["total", "tokens"]) {
    const nested = usage[key];
    if (isRecord(nested)) return nested;
  }
  return usage;
}

/**
 * Project one OAR prompt/turn result to canonical session-scoped usage.
 */
export function contextUsageFromOarResult(result: unknown): JsonObject | null {
  if (!isRecord(result)) return null;
  const context = result.context_usage;
  const usage = result.usage;
  if (!isRecord(context) && !isRecord(usage)) {
    return null;
  }
  const ctx = isRecord(context) ? context : {};
  const totals = oarTokenTotals(usage);
  return buildContextUsage({
    usage_scope: USAGE_SCOPE_SESSION,
    context_tokens: firstPresent(ctx, "tokens", "context_tokens"),
    context_window: firstPresent(ctx, "contextWindow", "context_window"),
    input_tokens: firstPresent(totals, "input_tokens", "input"),
    cached_input_tokens: firstPresent(
      totals,
      "cached_input_tokens",
      "cacheRead",
      "cachedInputTokens",
      "cache_read_input_tokens",
      "cacheReadTokens",
    ),
    cache_write_tokens: firstPresent(
      totals,
      "cache_write_tokens",
      "cacheWriteTokens",
      "cacheWrite",
      "cache_write_input_tokens",
      "cache_creation_input_tokens",
    ),
    output_tokens: firstPresent(totals, "output_tokens", "output"),
    total_tokens: firstPresent(totals, "total_tokens", "totalTokens"),
  });
}

/**
 * Project a Codex app-server ``thread/tokenUsage/updated`` payload.
 */
export function contextUsageFromCodexTokenUsage(
  tokenUsage: unknown,
): JsonObject | null {
  if (!isRecord(tokenUsage)) return null;
  const last = isRecord(tokenUsage.last) ? tokenUsage.last : {};
  return buildContextUsage({
    usage_scope: USAGE_SCOPE_REQUEST,
    context_tokens: firstPresent(last, "totalTokens", "total_tokens"),
    context_window: firstPresent(
      tokenUsage,
      "modelContextWindow",
      "model_context_window",
    ),
    input_tokens: firstPresent(last, "inputTokens", "input_tokens"),
    cached_input_tokens: firstPresent(
      last,
      "cachedInputTokens",
      "cached_input_tokens",
    ),
    cache_write_tokens: firstPresent(
      last,
      "cacheWriteTokens",
      "cache_write_tokens",
      "cache_write_input_tokens",
    ),
    output_tokens: firstPresent(last, "outputTokens", "output_tokens"),
    total_tokens: firstPresent(last, "totalTokens", "total_tokens"),
  });
}
