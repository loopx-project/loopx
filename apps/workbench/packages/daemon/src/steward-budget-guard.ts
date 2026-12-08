import type { Store } from './store.js';

export const STEWARD_BUDGET_GUARD_SCHEMA_VERSION = 'steward_budget_guard_v0' as const;

export interface StewardBudgetPolicy {
  /** Maximum uncached input + output billable tokens before halting a single task or thread. */
  maxUncachedTokens: number | null;
  /** Maximum total tokens (input + output + cache) before halting. */
  maxTotalTokens: number | null;
  /** Maximum wall-clock runtime in milliseconds before halting. */
  maxWallClockMs: number | null;
  /** Fraction of any configured limit at which to emit `warn_approaching_limit` (default 0.80). */
  warnRatio: number;
  /**
   * High-watermark context size in tokens above which compaction/folding is recommended.
   * Below this watermark with strong prefix KV cache hit rate, keeping raw history avoids
   * premature-folding Memory Tax (inflated step count and latency).
   */
  contextHighWatermarkTokens: number;
  /** Context window utilization ratio above which compaction is recommended even below token cap. */
  contextHighWatermarkRatio: number;
  /** Minimum cache-read ratio considered a healthy KV-cache prefix regime (default 0.90). */
  kvCachePreserveMinHitRatio: number;
}

export const DEFAULT_STEWARD_BUDGET_POLICY: StewardBudgetPolicy = {
  maxUncachedTokens: 2_000_000,
  maxTotalTokens: 40_000_000,
  maxWallClockMs: 2 * 60 * 60 * 1000, // 2 hours
  warnRatio: 0.8,
  contextHighWatermarkTokens: 160_000,
  contextHighWatermarkRatio: 0.75,
  kvCachePreserveMinHitRatio: 0.9,
};

export type StewardBudgetAction =
  | 'within_budget'
  | 'warn_approaching_limit'
  | 'halt_token_budget'
  | 'halt_wall_clock_budget';

export type StewardContextHygieneAction =
  | 'preserve_kv_cache'
  | 'compact_high_watermark';

export type TelemetryCoverage = 'complete' | 'partial' | 'empty';

export interface StewardUsageRollup {
  turnCount: number;
  measuredTurnCount: number;
  errorTurnCount: number;
  telemetryCoverage: TelemetryCoverage;
  inputTokens: number;
  outputTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
  reasoningTokens: number;
  totalTokens: number;
  /** Non-cached billable work proxy: non-cached input + output + cacheWrite (never inferred from context size). */
  uncachedTokens: number;
  cacheHitRatio: number | null;
  peakContextTokens: number | null;
  contextWindowTokens: number | null;
  contextUtilizationRatio: number | null;
  wallClockMs: number;
}

export interface StewardBudgetDecision {
  schemaVersion: typeof STEWARD_BUDGET_GUARD_SCHEMA_VERSION;
  scope: 'thread' | 'task' | 'plan';
  scopeId: string;
  evaluatedAt: string;
  usage: StewardUsageRollup;
  budgetAction: StewardBudgetAction;
  contextHygieneAction: StewardContextHygieneAction;
  shouldHalt: boolean;
  reasons: string[];
  policy: StewardBudgetPolicy;
}

export interface StewardPlanBudgetDecision extends StewardBudgetDecision {
  scope: 'plan';
  taskCount: number;
  childDecisions: StewardBudgetDecision[];
}

function mergePolicy(overrides?: Partial<StewardBudgetPolicy>): StewardBudgetPolicy {
  const merged: StewardBudgetPolicy = { ...DEFAULT_STEWARD_BUDGET_POLICY, ...overrides };
  if (!Number.isFinite(merged.warnRatio) || merged.warnRatio <= 0 || merged.warnRatio >= 1) {
    merged.warnRatio = DEFAULT_STEWARD_BUDGET_POLICY.warnRatio;
  }
  if (!Number.isFinite(merged.contextHighWatermarkTokens) || merged.contextHighWatermarkTokens <= 0) {
    merged.contextHighWatermarkTokens = DEFAULT_STEWARD_BUDGET_POLICY.contextHighWatermarkTokens;
  }
  if (
    !Number.isFinite(merged.contextHighWatermarkRatio) ||
    merged.contextHighWatermarkRatio <= 0 ||
    merged.contextHighWatermarkRatio > 1
  ) {
    merged.contextHighWatermarkRatio = DEFAULT_STEWARD_BUDGET_POLICY.contextHighWatermarkRatio;
  }
  if (
    !Number.isFinite(merged.kvCachePreserveMinHitRatio) ||
    merged.kvCachePreserveMinHitRatio < 0 ||
    merged.kvCachePreserveMinHitRatio > 1
  ) {
    merged.kvCachePreserveMinHitRatio = DEFAULT_STEWARD_BUDGET_POLICY.kvCachePreserveMinHitRatio;
  }
  return merged;
}

/**
 * Pure deterministic budget & high-watermark context-hygiene evaluator.
 * Separates billable token/wall-clock circuit breaking from KV-cache-preserving context gating.
 */
export function evaluateStewardBudget(input: {
  scope: 'thread' | 'task' | 'plan';
  scopeId: string;
  usage: StewardUsageRollup;
  policy?: Partial<StewardBudgetPolicy>;
  evaluatedAt?: string;
}): StewardBudgetDecision {
  const policy = mergePolicy(input.policy);
  const { usage } = input;
  const reasons: string[] = [];

  // 1. Runaway budget circuit breaker (only trips on real observed measurements, never fabricated).
  let budgetAction: StewardBudgetAction = 'within_budget';
  const hasTokenTelemetry = usage.telemetryCoverage !== 'empty';

  if (hasTokenTelemetry && policy.maxUncachedTokens !== null && usage.uncachedTokens >= policy.maxUncachedTokens) {
    budgetAction = 'halt_token_budget';
    reasons.push(`uncached_tokens=${usage.uncachedTokens} reached limit ${policy.maxUncachedTokens}`);
  } else if (hasTokenTelemetry && policy.maxTotalTokens !== null && usage.totalTokens >= policy.maxTotalTokens) {
    budgetAction = 'halt_token_budget';
    reasons.push(`total_tokens=${usage.totalTokens} reached limit ${policy.maxTotalTokens}`);
  } else if (policy.maxWallClockMs !== null && usage.wallClockMs >= policy.maxWallClockMs) {
    budgetAction = 'halt_wall_clock_budget';
    reasons.push(`wall_clock_ms=${usage.wallClockMs} reached limit ${policy.maxWallClockMs}`);
  } else {
    if (
      hasTokenTelemetry &&
      policy.maxUncachedTokens !== null &&
      usage.uncachedTokens >= policy.maxUncachedTokens * policy.warnRatio
    ) {
      budgetAction = 'warn_approaching_limit';
      reasons.push(`uncached_tokens=${usage.uncachedTokens} >= ${Math.round(policy.warnRatio * 100)}% of ${policy.maxUncachedTokens}`);
    }
    if (
      hasTokenTelemetry &&
      policy.maxTotalTokens !== null &&
      usage.totalTokens >= policy.maxTotalTokens * policy.warnRatio
    ) {
      budgetAction = 'warn_approaching_limit';
      reasons.push(`total_tokens=${usage.totalTokens} >= ${Math.round(policy.warnRatio * 100)}% of ${policy.maxTotalTokens}`);
    }
    if (policy.maxWallClockMs !== null && usage.wallClockMs >= policy.maxWallClockMs * policy.warnRatio) {
      budgetAction = 'warn_approaching_limit';
      reasons.push(`wall_clock_ms=${usage.wallClockMs} >= ${Math.round(policy.warnRatio * 100)}% of ${policy.maxWallClockMs}`);
    }
  }

  // 2. High-watermark context gating: preserve KV prefix cache below watermark to avoid Memory Tax.
  let contextHygieneAction: StewardContextHygieneAction = 'preserve_kv_cache';
  const crossedTokenWatermark =
    usage.peakContextTokens !== null && usage.peakContextTokens >= policy.contextHighWatermarkTokens;
  const crossedRatioWatermark =
    usage.contextUtilizationRatio !== null && usage.contextUtilizationRatio >= policy.contextHighWatermarkRatio;

  if (crossedTokenWatermark || crossedRatioWatermark) {
    contextHygieneAction = 'compact_high_watermark';
    if (crossedTokenWatermark) {
      reasons.push(`peak_context_tokens=${usage.peakContextTokens} >= high_watermark=${policy.contextHighWatermarkTokens}`);
    }
    if (crossedRatioWatermark) {
      reasons.push(
        `context_utilization=${Number(usage.contextUtilizationRatio!.toFixed(3))} >= ${policy.contextHighWatermarkRatio}`,
      );
    }
  } else if (
    usage.cacheHitRatio !== null &&
    usage.cacheHitRatio >= policy.kvCachePreserveMinHitRatio &&
    usage.peakContextTokens !== null
  ) {
    reasons.push(
      `preserve_kv_cache: hit_ratio=${Number(usage.cacheHitRatio.toFixed(4))} with peak_context=${usage.peakContextTokens} < ${policy.contextHighWatermarkTokens}`,
    );
  }

  return {
    schemaVersion: STEWARD_BUDGET_GUARD_SCHEMA_VERSION,
    scope: input.scope,
    scopeId: input.scopeId,
    evaluatedAt: input.evaluatedAt ?? new Date().toISOString(),
    usage,
    budgetAction,
    contextHygieneAction,
    shouldHalt: budgetAction === 'halt_token_budget' || budgetAction === 'halt_wall_clock_budget',
    reasons,
    policy,
  };
}

interface TelemetryTurnRow {
  turn_id: string;
  started_at: string;
  finished_at: string | null;
  status: string;
}

interface ContextPeakRow {
  peak_used: number | null;
  max_size: number | null;
}

interface TaskRow {
  id: string;
  plan_id: string | null;
  thread_id: string | null;
  started_at: string | null;
  settled_at: string | null;
  created_at: string;
}

function computeCacheHitRatio(inputTokens: number, cacheReadTokens: number): number | null {
  const denom = inputTokens + cacheReadTokens;
  if (denom <= 0) return null;
  // Some adapters report `input` inclusive of `cacheRead`; clamp cleanly to [0, 1].
  const ratio = cacheReadTokens <= inputTokens && inputTokens > 0
    ? cacheReadTokens / inputTokens
    : cacheReadTokens / denom;
  return Math.max(0, Math.min(1, ratio));
}

function computeUncachedTokens(
  inputTokens: number,
  outputTokens: number,
  cacheReadTokens: number,
  cacheWriteTokens: number,
): number {
  const uncachedInput = cacheReadTokens <= inputTokens ? inputTokens - cacheReadTokens : inputTokens;
  return Math.max(0, uncachedInput) + Math.max(0, outputTokens) + Math.max(0, cacheWriteTokens);
}

/**
 * Read-only SQLite-backed Steward budget & context-efficiency inspector.
 * Reuses `store.telemetry.tokenSumsByTurn` and `events` (`usage.updated`) without creating duplicate storage.
 */
export class StewardBudgetGuard {
  private readonly now: () => number;

  constructor(
    private readonly store: Store,
    opts: { now?: () => number } = {},
  ) {
    this.now = opts.now ?? (() => Date.now());
  }

  readThreadUsage(threadId: string, wallWindow?: { startedAt?: string | null; settledAt?: string | null }): StewardUsageRollup {
    const turns = this.store.db
      .prepare(`SELECT turn_id, started_at, finished_at, status FROM telemetry_turns WHERE thread_id = ? ORDER BY started_at ASC`)
      .all(threadId) as unknown as TelemetryTurnRow[];

    const tokenMap = this.store.telemetry.tokenSumsByTurn(threadId);
    let inputTokens = 0;
    let outputTokens = 0;
    let cacheReadTokens = 0;
    let cacheWriteTokens = 0;
    let reasoningTokens = 0;
    let totalTokens = 0;
    let measuredTurnCount = 0;

    for (const sums of tokenMap.values()) {
      if (sums.measured > 0) measuredTurnCount++;
      const inp = sums.input ?? 0;
      const out = sums.output ?? 0;
      const cr = sums.cacheRead ?? 0;
      const cw = sums.cacheWrite ?? 0;
      const reas = sums.reasoning ?? 0;
      inputTokens += inp;
      outputTokens += out;
      cacheReadTokens += cr;
      cacheWriteTokens += cw;
      reasoningTokens += reas;
      totalTokens += sums.total ?? inp + out + cr + cw;
    }

    const errorTurnCount = turns.filter((row) => row.status === 'error').length;
    const turnCount = Math.max(turns.length, tokenMap.size);
    const telemetryCoverage: TelemetryCoverage =
      measuredTurnCount === 0 ? 'empty' : measuredTurnCount >= turnCount ? 'complete' : 'partial';

    const ctxRow = this.store.db
      .prepare(
        `SELECT MAX(CAST(json_extract(data, '$.used') AS REAL)) AS peak_used,
                MAX(CAST(json_extract(data, '$.size') AS REAL)) AS max_size
         FROM events
         WHERE thread_id = ? AND type = 'usage.updated'`,
      )
      .get(threadId) as ContextPeakRow | undefined;

    const peakContextTokens =
      typeof ctxRow?.peak_used === 'number' && Number.isFinite(ctxRow.peak_used) && ctxRow.peak_used >= 0
        ? Math.round(ctxRow.peak_used)
        : null;
    const contextWindowTokens =
      typeof ctxRow?.max_size === 'number' && Number.isFinite(ctxRow.max_size) && ctxRow.max_size > 0
        ? Math.round(ctxRow.max_size)
        : null;
    const contextUtilizationRatio =
      peakContextTokens !== null && contextWindowTokens !== null
        ? peakContextTokens / contextWindowTokens
        : null;

    const nowMs = this.now();
    const earliestTurnStart = turns.length > 0 ? Date.parse(turns[0]!.started_at) : NaN;
    const windowStart = wallWindow?.startedAt ? Date.parse(wallWindow.startedAt) : earliestTurnStart;
    let windowEnd = nowMs;
    if (wallWindow?.settledAt) {
      const parsed = Date.parse(wallWindow.settledAt);
      if (Number.isFinite(parsed)) windowEnd = parsed;
    } else if (turns.length > 0 && turns.every((row) => row.finished_at !== null)) {
      const latestFinish = Math.max(...turns.map((row) => Date.parse(row.finished_at!)).filter(Number.isFinite));
      if (Number.isFinite(latestFinish)) windowEnd = latestFinish;
    }
    const wallClockMs = Number.isFinite(windowStart) ? Math.max(0, windowEnd - windowStart) : 0;

    return {
      turnCount,
      measuredTurnCount,
      errorTurnCount,
      telemetryCoverage,
      inputTokens,
      outputTokens,
      cacheReadTokens,
      cacheWriteTokens,
      reasoningTokens,
      totalTokens,
      uncachedTokens: computeUncachedTokens(inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens),
      cacheHitRatio: computeCacheHitRatio(inputTokens, cacheReadTokens),
      peakContextTokens,
      contextWindowTokens,
      contextUtilizationRatio,
      wallClockMs,
    };
  }

  hasThread(threadId: string): boolean {
    return this.store.getThread(threadId) !== null;
  }

  inspectThread(threadId: string, policy?: Partial<StewardBudgetPolicy>): StewardBudgetDecision {
    const usage = this.readThreadUsage(threadId);
    return evaluateStewardBudget({
      scope: 'thread',
      scopeId: threadId,
      usage,
      policy,
      evaluatedAt: new Date(this.now()).toISOString(),
    });
  }

  inspectTask(taskId: string, policy?: Partial<StewardBudgetPolicy>): StewardBudgetDecision | null {
    const hasTable = this.store.db
      .prepare(`SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'steward_tasks'`)
      .get();
    if (!hasTable) return null;
    const row = this.store.db
      .prepare(`SELECT id, plan_id, thread_id, started_at, settled_at, created_at FROM steward_tasks WHERE id = ?`)
      .get(taskId) as TaskRow | undefined;
    if (!row) return null;

    const usage: StewardUsageRollup = row.thread_id
      ? this.readThreadUsage(row.thread_id, {
          startedAt: row.started_at ?? row.created_at,
          settledAt: row.settled_at,
        })
      : {
          turnCount: 0,
          measuredTurnCount: 0,
          errorTurnCount: 0,
          telemetryCoverage: 'empty',
          inputTokens: 0,
          outputTokens: 0,
          cacheReadTokens: 0,
          cacheWriteTokens: 0,
          reasoningTokens: 0,
          totalTokens: 0,
          uncachedTokens: 0,
          cacheHitRatio: null,
          peakContextTokens: null,
          contextWindowTokens: null,
          contextUtilizationRatio: null,
          wallClockMs: row.started_at
            ? Math.max(0, (row.settled_at ? Date.parse(row.settled_at) : this.now()) - Date.parse(row.started_at))
            : 0,
        };

    return evaluateStewardBudget({
      scope: 'task',
      scopeId: taskId,
      usage,
      policy,
      evaluatedAt: new Date(this.now()).toISOString(),
    });
  }

  inspectPlan(planId: string, policy?: Partial<StewardBudgetPolicy>): StewardPlanBudgetDecision | null {
    const hasTable = this.store.db
      .prepare(`SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'steward_tasks'`)
      .get();
    if (!hasTable) return null;
    const rows = this.store.db
      .prepare(`SELECT id, plan_id, thread_id, started_at, settled_at, created_at FROM steward_tasks WHERE plan_id = ? ORDER BY created_at ASC`)
      .all(planId) as unknown as TaskRow[];
    if (rows.length === 0) return null;

    const childDecisions = rows
      .map((row) => this.inspectTask(row.id, policy))
      .filter((d): d is StewardBudgetDecision => d !== null);

    let turnCount = 0;
    let measuredTurnCount = 0;
    let errorTurnCount = 0;
    let inputTokens = 0;
    let outputTokens = 0;
    let cacheReadTokens = 0;
    let cacheWriteTokens = 0;
    let reasoningTokens = 0;
    let totalTokens = 0;
    let peakContextTokens: number | null = null;
    let contextWindowTokens: number | null = null;
    let maxUtilization: number | null = null;

    for (const child of childDecisions) {
      const u = child.usage;
      turnCount += u.turnCount;
      measuredTurnCount += u.measuredTurnCount;
      errorTurnCount += u.errorTurnCount;
      inputTokens += u.inputTokens;
      outputTokens += u.outputTokens;
      cacheReadTokens += u.cacheReadTokens;
      cacheWriteTokens += u.cacheWriteTokens;
      reasoningTokens += u.reasoningTokens;
      totalTokens += u.totalTokens;
      if (u.peakContextTokens !== null) {
        peakContextTokens = peakContextTokens === null ? u.peakContextTokens : Math.max(peakContextTokens, u.peakContextTokens);
      }
      if (u.contextWindowTokens !== null) {
        contextWindowTokens = contextWindowTokens === null ? u.contextWindowTokens : Math.max(contextWindowTokens, u.contextWindowTokens);
      }
      if (u.contextUtilizationRatio !== null) {
        maxUtilization = maxUtilization === null ? u.contextUtilizationRatio : Math.max(maxUtilization, u.contextUtilizationRatio);
      }
    }

    const startTimes = rows
      .map((r) => Date.parse(r.started_at ?? r.created_at))
      .filter(Number.isFinite);
    const allSettled = rows.every((r) => r.settled_at !== null);
    const endTimes = rows
      .map((r) => (r.settled_at ? Date.parse(r.settled_at) : this.now()))
      .filter(Number.isFinite);
    const wallClockMs =
      startTimes.length > 0 && endTimes.length > 0
        ? Math.max(0, (allSettled ? Math.max(...endTimes) : this.now()) - Math.min(...startTimes))
        : 0;

    const telemetryCoverage: TelemetryCoverage =
      measuredTurnCount === 0 ? 'empty' : measuredTurnCount >= turnCount ? 'complete' : 'partial';

    const aggregateUsage: StewardUsageRollup = {
      turnCount,
      measuredTurnCount,
      errorTurnCount,
      telemetryCoverage,
      inputTokens,
      outputTokens,
      cacheReadTokens,
      cacheWriteTokens,
      reasoningTokens,
      totalTokens,
      uncachedTokens: computeUncachedTokens(inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens),
      cacheHitRatio: computeCacheHitRatio(inputTokens, cacheReadTokens),
      peakContextTokens,
      contextWindowTokens,
      contextUtilizationRatio: maxUtilization,
      wallClockMs,
    };

    const decision = evaluateStewardBudget({
      scope: 'plan',
      scopeId: planId,
      usage: aggregateUsage,
      policy,
      evaluatedAt: new Date(this.now()).toISOString(),
    });

    return {
      ...decision,
      scope: 'plan',
      taskCount: childDecisions.length,
      childDecisions,
    };
  }
}
