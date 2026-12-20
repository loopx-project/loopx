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
  /** Cache *creation/write* tokens; null when the provider never reports them. */
  cacheWriteTokens: number | null;
  outputTokens: number | null;
  totalTokens: number | null;
  /** Whether the token split is one request or a session-cumulative total. */
  usageScope: 'request' | 'session' | null;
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
    cacheWriteTokens: count(row.cache_write_tokens),
    outputTokens: count(row.output_tokens),
    totalTokens: count(row.total_tokens),
    usageScope: row.usage_scope === 'session' ? 'session'
      : row.usage_scope === 'request' ? 'request' : null,
  };
  // An all-unknown reading is indistinguishable from "nothing reported" on the
  // client; callers hide the ring unless at least one measurement exists. Scope
  // alone is not a measurement, so only the token fields participate.
  const hasMeasurement = [
    parsed.contextTokens, parsed.contextWindow, parsed.inputTokens,
    parsed.cachedInputTokens, parsed.cacheWriteTokens, parsed.outputTokens,
    parsed.totalTokens,
  ].some((value) => value !== null);
  return hasMeasurement ? parsed : null;
}

/** A disjoint positive component of the request/session token split. */
export interface UsagePart {
  key: 'cacheRead' | 'cacheWrite' | 'uncached' | 'input' | 'output';
  value: number;
}

/**
 * Build the positive, disjoint breakdown tiles for a usage sample.
 *
 * OAR's gross `input` already includes `cacheRead` and `cacheWrite`, so the
 * uncached remainder is `input - cacheRead - cacheWrite` whenever the write
 * counter was reported (an explicit zero is a real report). When only the read
 * counter exists (Codex's protocol has no cache-write field), the remainder is
 * `input - cacheRead`; no `cacheWrite: 0` is fabricated. When the read counter is
 * missing entirely, the raw input is kept as a plain Input tile so Output can
 * never become a lone 100% share.
 */
export function usageSampleParts(
  sample: Pick<UsageSample, 'input' | 'cacheRead' | 'cacheWrite' | 'output'>,
): UsagePart[] {
  const parts: UsagePart[] = [];
  const { input, cacheRead, cacheWrite, output } = sample;
  if (cacheRead != null && cacheRead > 0) parts.push({ key: 'cacheRead', value: cacheRead });
  if (cacheWrite != null && cacheWrite > 0) parts.push({ key: 'cacheWrite', value: cacheWrite });
  if (input != null && input > 0) {
    if (cacheRead != null) {
      // A reported write counter (including 0) is exact; absent write means the
      // protocol does not split it (Codex), so subtract only the known read.
      const uncached = cacheWrite != null ? input - cacheRead - cacheWrite : input - cacheRead;
      if (uncached > 0) parts.push({ key: 'uncached', value: uncached });
    } else if (cacheWrite == null || cacheWrite <= 0) {
      // cacheRead is unknown: a positive cacheWrite tile is already a strict
      // subset of gross input (input includes cacheWrite). Pushing gross input
      // here would double-count it, and input - cacheWrite may still contain an
      // unknowable cacheRead slice, so only use plain input when neither cache
      // split produced a tile.
      parts.push({ key: 'input', value: input });
    }
  }
  if (output != null && output > 0) parts.push({ key: 'output', value: output });
  return parts;
}

/**
 * Convert Core's reading into the exact `Usage`/`UsageSample` shape Calli's
 * `<UsageMeter>` already renders. `used` is the occupied context and `size` the
 * window; the sample carries the latest request's (or OAR session total's)
 * input/cache/output split.
 *
 * A sample is returned only when the breakdown has at least two positive parts:
 * a lone number would render a meaningless 100% tile (and an empty panel behind
 * the `?` ring). Callers hide the meter when both `usage` and `sample` are null.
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
  const cacheWrite = contextUsage.cacheWriteTokens;
  const output = contextUsage.outputTokens;
  const total = contextUsage.totalTokens;
  const sample: UsageSample = {
    scope: contextUsage.usageScope === 'session' ? 'session' : 'request',
    ...(input !== null ? { input } : {}),
    ...(cacheRead !== null ? { cacheRead } : {}),
    // Never fabricate a zero write counter: omit it until Core reports one.
    ...(cacheWrite !== null ? { cacheWrite } : {}),
    ...(output !== null ? { output } : {}),
    ...(total !== null ? { total } : {}),
  };
  const parts = usageSampleParts(sample);
  return { usage, sample: parts.length >= 2 ? sample : null };
}
