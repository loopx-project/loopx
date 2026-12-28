/** Single TypeScript owner for checkpointed decision freshness summary and warning projections. */
import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";

export const DECISION_FRESHNESS_REQUEST_SCHEMA =
  "runtime_decision_freshness_request_v0";
export const DECISION_FRESHNESS_RESULT_SCHEMA =
  "runtime_decision_freshness_result_v0";

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (
    value === null ||
    value === undefined ||
    value === false ||
    value === 0 ||
    value === ""
  ) {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") {
    return Object.keys(value as Record<string, unknown>).length > 0;
  }
  return true;
}

function pyStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

function unicodeCompare(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

const FLOAT64_BUF = new ArrayBuffer(8);
const FLOAT64_VIEW = new DataView(FLOAT64_BUF);

/**
 * Exact CPython `round(value, 2)` on an IEEE-754 float64 (half-to-even on the
 * float's exact binary rational value).
 */
function roundFloat64HalfToEven2(value: number): number {
  if (!Number.isFinite(value) || value <= 0) return 0;
  FLOAT64_VIEW.setFloat64(0, value, false);
  const bits = FLOAT64_VIEW.getBigUint64(0, false);
  const rawExp = Number((bits >> 52n) & 0x7ffn);
  const rawFrac = bits & ((1n << 52n) - 1n);
  const mantissa = rawExp === 0 ? rawFrac : (1n << 52n) | rawFrac;
  const binExp = rawExp === 0 ? -1074 : rawExp - 1023 - 52;

  // Compute exact rational value * 100 = num / den
  let num = mantissa * 100n;
  let den = 1n;
  if (binExp >= 0) {
    num <<= BigInt(binExp);
  } else {
    den <<= BigInt(-binExp);
  }
  let q = num / den;
  const r = num % den;
  const twiceR = r << 1n;
  if (twiceR > den || (twiceR === den && (q & 1n) === 1n)) {
    q += 1n;
  }
  return Number(q) / 100;
}

function roundAgeDays2(diffUs: bigint): number {
  if (diffUs <= 0n) return 0;
  // Match Python `(now - decision_at).total_seconds() / 86400` in IEEE-754 float64
  // before applying exact float64 round-half-to-even to 2 decimal places.
  const days = Number(diffUs) / 1e6 / 86400;
  return roundFloat64HalfToEven2(days);
}

function toBigIntMicros(value: unknown, label: string): bigint {
  if (typeof value === "number" && Number.isInteger(value)) {
    return BigInt(value);
  }
  if (typeof value === "string" && /^-?[0-9]+$/u.test(value)) {
    return BigInt(value);
  }
  throw new EffectRuntimeRequestError(`${label} must be an integer microsecond timestamp`);
}

function requireNonNegativeInt(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 0) {
    throw new EffectRuntimeRequestError(`${label} must be a non-negative integer`);
  }
  return value;
}

export function decisionFreshnessReason(
  staleByAge: unknown,
  newerEventCount: unknown,
): string {
  const stale = isPythonTruthy(staleByAge);
  const newer = isPythonTruthy(newerEventCount);
  if (stale && newer) {
    return "decision older than freshness window and newer sampled events exist; rebase at decision point";
  }
  if (stale) {
    return "decision older than freshness window; rebase at decision point";
  }
  if (newer) {
    return "newer sampled events exist after decision; rebase at decision point";
  }
  return "no newer sampled events inside freshness window";
}

export interface IndexedFreshnessRun {
  goal_id: string;
  generated_at_iso: string;
  generated_at_epoch_us: bigint;
  classification: JsonValue;
  decision_kinds: string[];
  event_class: string;
}

export function buildDecisionFreshnessSummary(options: {
  indexedRuns: readonly IndexedFreshnessRun[];
  sampleRunCount: number;
  nowIso: string;
  nowEpochUs: bigint;
  cutoffEpochUs: bigint;
  blankEventClassCounts: Record<string, number>;
  windowDays: number;
  itemLimit: number;
  proxyNote: string;
}): JsonObject {
  const {
    indexedRuns,
    sampleRunCount,
    nowIso,
    nowEpochUs,
    cutoffEpochUs,
    blankEventClassCounts,
    windowDays,
    itemLimit,
    proxyNote,
  } = options;

  interface FreshnessItem {
    goal_id: string;
    decision_kind: string;
    decision_at: string;
    classification: JsonValue;
    age_days: number;
    stale_by_age: boolean;
    newer_event_count_7d: number;
    newer_event_classes_7d: Record<string, number>;
    freshness_state: string;
    requires_decision_point_rebase: boolean;
    reason: string;
  }

  const items: FreshnessItem[] = [];
  let staleCount = 0;
  let rebaseRequiredCount = 0;
  let freshCount = 0;

  for (const run of indexedRuns) {
    const decisionAt = run.generated_at_epoch_us;
    const goalId = run.goal_id;
    for (const decisionKind of run.decision_kinds) {
      const newerClassCounts: Record<string, number> = {...blankEventClassCounts};
      let newerEventCount = 0;
      for (const other of indexedRuns) {
        if (
          other.goal_id !== goalId ||
          other.generated_at_epoch_us <= decisionAt ||
          other.generated_at_epoch_us < cutoffEpochUs
        ) {
          continue;
        }
        newerEventCount += 1;
        newerClassCounts[other.event_class] =
          (newerClassCounts[other.event_class] ?? 0) + 1;
      }

      const staleByAge = decisionAt < cutoffEpochUs;
      if (staleByAge) staleCount += 1;
      const requiresRebase = staleByAge || newerEventCount > 0;
      if (requiresRebase) {
        rebaseRequiredCount += 1;
      } else {
        freshCount += 1;
      }
      const freshnessState = staleByAge
        ? "stale_rebase_required"
        : newerEventCount > 0
          ? "rebase_required"
          : "fresh";

      const diffUs = nowEpochUs > decisionAt ? nowEpochUs - decisionAt : 0n;
      items.push({
        goal_id: goalId,
        decision_kind: decisionKind,
        decision_at: run.generated_at_iso,
        classification: run.classification,
        age_days: roundAgeDays2(diffUs),
        stale_by_age: staleByAge,
        newer_event_count_7d: newerEventCount,
        newer_event_classes_7d: newerClassCounts,
        freshness_state: freshnessState,
        requires_decision_point_rebase: requiresRebase,
        reason: decisionFreshnessReason(staleByAge, newerEventCount),
      });
    }
  }

  items.sort((a, b) => {
    const rebaseDiff =
      (b.requires_decision_point_rebase ? 1 : 0) -
      (a.requires_decision_point_rebase ? 1 : 0);
    if (rebaseDiff !== 0) return rebaseDiff;
    if (b.age_days !== a.age_days) return b.age_days - a.age_days;
    if (b.newer_event_count_7d !== a.newer_event_count_7d) {
      return b.newer_event_count_7d - a.newer_event_count_7d;
    }
    return unicodeCompare(b.decision_at, a.decision_at);
  });

  return {
    available: true,
    source: "run_history",
    generated_at: nowIso,
    sample_run_count: sampleRunCount,
    window_days: windowDays,
    proxy_note: proxyNote,
    summary: {
      decision_count: items.length,
      stale_count: staleCount,
      rebase_required_count: rebaseRequiredCount,
      fresh_count: freshCount,
    },
    items: items.slice(0, itemLimit) as unknown as JsonValue,
  };
}

export function buildDecisionFreshnessWarning(options: {
  freshness: JsonObject;
  goalId: string;
  itemLimit: number;
  message: string;
}): JsonObject | null {
  const {freshness, goalId, itemLimit, message} = options;
  const rawItems = Array.isArray(freshness.items) ? freshness.items : [];
  const items: JsonObject[] = [];
  for (const rawItem of rawItems) {
    if (!isRecord(rawItem)) continue;
    if (pyStrOrEmpty(rawItem.goal_id) !== goalId) continue;
    if (rawItem.requires_decision_point_rebase !== true) continue;
    items.push({
      goal_id: rawItem.goal_id ?? null,
      decision_kind: rawItem.decision_kind ?? null,
      freshness_state: rawItem.freshness_state ?? null,
      decision_at: rawItem.decision_at ?? null,
      classification: rawItem.classification ?? null,
      age_days: rawItem.age_days ?? null,
      newer_event_count_7d: rawItem.newer_event_count_7d ?? null,
      reason: rawItem.reason ?? null,
    });
  }
  if (items.length === 0) return null;
  const summary = isRecord(freshness.summary) ? freshness.summary : {};
  const source = isPythonTruthy(freshness.source)
    ? freshness.source!
    : "run_history";
  return {
    source,
    window_days: freshness.window_days ?? null,
    message,
    rebase_required_count: items.length,
    global_rebase_required_count: summary.rebase_required_count ?? null,
    global_stale_count: summary.stale_count ?? null,
    items: items.slice(0, itemLimit),
  };
}

export function evaluateDecisionFreshnessPolicy(
  params: JsonObject,
): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== DECISION_FRESHNESS_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `runtime.decision_freshness.project requires schema_version=${DECISION_FRESHNESS_REQUEST_SCHEMA}`,
    );
  }
  const operation = params.operation;
  if (operation === "decision_freshness_reason") {
    return {
      schema_version: DECISION_FRESHNESS_RESULT_SCHEMA,
      reason: decisionFreshnessReason(
        params.stale_by_age,
        params.newer_event_count,
      ),
    };
  }
  if (operation === "build_summary") {
    if (!Array.isArray(params.indexed_runs)) {
      throw new EffectRuntimeRequestError("indexed_runs must be an array");
    }
    if (typeof params.now_iso !== "string") {
      throw new EffectRuntimeRequestError("now_iso must be a string");
    }
    if (typeof params.proxy_note !== "string") {
      throw new EffectRuntimeRequestError("proxy_note must be a string");
    }
    if (typeof params.window_days !== "number" || !Number.isFinite(params.window_days)) {
      throw new EffectRuntimeRequestError("window_days must be a finite number");
    }
    if (!isRecord(params.blank_event_class_counts)) {
      throw new EffectRuntimeRequestError(
        "blank_event_class_counts must be an object",
      );
    }
    const blankCounts: Record<string, number> = {};
    for (const [k, v] of Object.entries(params.blank_event_class_counts)) {
      if (typeof v !== "number" || !Number.isFinite(v)) {
        throw new EffectRuntimeRequestError(
          `blank_event_class_counts.${k} must be a number`,
        );
      }
      blankCounts[k] = v;
    }
    const indexedRuns: IndexedFreshnessRun[] = [];
    for (let i = 0; i < params.indexed_runs.length; i += 1) {
      const entry = params.indexed_runs[i];
      if (!isRecord(entry)) {
        throw new EffectRuntimeRequestError(`indexed_runs[${i}] must be an object`);
      }
      if (typeof entry.goal_id !== "string" || typeof entry.generated_at_iso !== "string") {
        throw new EffectRuntimeRequestError(
          `indexed_runs[${i}] requires string goal_id and generated_at_iso`,
        );
      }
      if (typeof entry.event_class !== "string" || !Array.isArray(entry.decision_kinds)) {
        throw new EffectRuntimeRequestError(
          `indexed_runs[${i}] requires string event_class and array decision_kinds`,
        );
      }
      const kinds: string[] = [];
      for (const kind of entry.decision_kinds) {
        if (typeof kind !== "string") {
          throw new EffectRuntimeRequestError(
            `indexed_runs[${i}].decision_kinds entries must be strings`,
          );
        }
        kinds.push(kind);
      }
      indexedRuns.push({
        goal_id: entry.goal_id,
        generated_at_iso: entry.generated_at_iso,
        generated_at_epoch_us: toBigIntMicros(
          entry.generated_at_epoch_us,
          `indexed_runs[${i}].generated_at_epoch_us`,
        ),
        classification: entry.classification ?? null,
        decision_kinds: kinds,
        event_class: entry.event_class,
      });
    }
    const summary = buildDecisionFreshnessSummary({
      indexedRuns,
      sampleRunCount: requireNonNegativeInt(params.sample_run_count, "sample_run_count"),
      nowIso: params.now_iso,
      nowEpochUs: toBigIntMicros(params.now_epoch_us, "now_epoch_us"),
      cutoffEpochUs: toBigIntMicros(params.cutoff_epoch_us, "cutoff_epoch_us"),
      blankEventClassCounts: blankCounts,
      windowDays: params.window_days,
      itemLimit: requireNonNegativeInt(params.item_limit, "item_limit"),
      proxyNote: params.proxy_note,
    });
    return {
      schema_version: DECISION_FRESHNESS_RESULT_SCHEMA,
      summary,
    };
  }
  if (operation === "build_warning") {
    if (!isRecord(params.freshness)) {
      throw new EffectRuntimeRequestError("freshness must be an object");
    }
    if (typeof params.goal_id !== "string") {
      throw new EffectRuntimeRequestError("goal_id must be a string");
    }
    if (typeof params.message !== "string") {
      throw new EffectRuntimeRequestError("message must be a string");
    }
    const warning = buildDecisionFreshnessWarning({
      freshness: params.freshness,
      goalId: params.goal_id,
      itemLimit: requireNonNegativeInt(params.item_limit, "item_limit"),
      message: params.message,
    });
    return {
      schema_version: DECISION_FRESHNESS_RESULT_SCHEMA,
      warning,
    };
  }
  throw new EffectRuntimeRequestError(
    `runtime.decision_freshness.project unsupported operation: ${String(operation)}`,
  );
}
