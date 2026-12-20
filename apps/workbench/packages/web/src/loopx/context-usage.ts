import type { Usage, UsageSample } from '../timeline';

/**
 * Core's typed, provider-truthful context reading (`session.context_usage`).
 * Every field is optional: Core keeps an unreported field null instead of
 * inventing a number. The wire keys are snake_case from `loopx.chat.context_usage`.
 */
export interface ContextUsageSnapshot {
  contextTokens: number | null;
  contextWindow: number | null;
  inputTokens: number | null;
  cachedInputTokens: number | null;
  outputTokens: number | null;
  totalTokens: number | null;
}

function count(value: unknown): number | null {
  // Same truthfulness contract as the timeline parser: finite non-negative
  // integers only. Boolean and string values are never token counts.
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || !Number.isInteger(value)) return null;
  return value;
}

/** Parse the `context_usage` object Core projects on a session row. */
export function parseContextUsage(raw: unknown): ContextUsageSnapshot | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const row = raw as Record<string, unknown>;
  const parsed: ContextUsageSnapshot = {
    contextTokens: count(row.context_tokens),
    contextWindow: count(row.context_window),
    inputTokens: count(row.input_tokens),
    cachedInputTokens: count(row.cached_input_tokens),
    outputTokens: count(row.output_tokens),
    totalTokens: count(row.total_tokens),
  };
  // An all-unknown reading is indistinguishable from "nothing reported" on the
  // client; callers hide the ring unless at least one measurement exists.
  return Object.values(parsed).some((value) => value !== null) ? parsed : null;
}

/**
 * Convert Core's reading into the exact `Usage`/`UsageSample` shape Calli's
 * `<UsageMeter>` already renders. `used` is the occupied context and `size` the
 * window; the sample carries the latest request's input/cache/output split.
 */
export function usageMeterData(contextUsage: ContextUsageSnapshot | null | undefined): {
  usage: Usage | null;
  sample: UsageSample | null;
} {
  if (!contextUsage) return { usage: null, sample: null };
  const used = contextUsage.contextTokens;
  const size = contextUsage.contextWindow;
  const usage = used !== null && size !== null && size > 0
    ? { used, size }
    : null;
  const input = contextUsage.inputTokens;
  const cacheRead = contextUsage.cachedInputTokens;
  const output = contextUsage.outputTokens;
  const total = contextUsage.totalTokens;
  // Core's bounded contract carries cache *reads* only. Calli derives the
  // uncached-input tile as `input - cacheRead - cacheWrite`; pass an explicit
  // zero write counter so that tile renders (no separate write metric exists).
  const canDeriveUncached = input !== null && cacheRead !== null;
  const sample: UsageSample | null = input !== null || cacheRead !== null || output !== null || total !== null
    ? {
      scope: 'request',
      ...(input !== null ? { input } : {}),
      ...(cacheRead !== null ? { cacheRead } : {}),
      ...(canDeriveUncached ? { cacheWrite: 0 } : {}),
      ...(output !== null ? { output } : {}),
      ...(total !== null ? { total } : {}),
    }
    : null;
  return { usage, sample };
}
