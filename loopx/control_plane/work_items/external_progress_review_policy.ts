import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";

export const EXTERNAL_PROGRESS_REVIEW_TRIGGER_KIND = "external_progress_review_drift";
export const EXTERNAL_PROGRESS_REVIEW_TRIGGER_SCHEMA_VERSION = "external_progress_review_trigger_v0";
export const EXTERNAL_PROGRESS_REVIEW_FRONTIER_PREFIX = "progress_review:";

const TURN_INSTANCE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/u;

type RunKey = [string, string, string];
type Verdict = [string, string | null];

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") return false;
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (Array.isArray(value)) return value.length > 0;
  if (isPlainObject(value)) return Object.keys(value).length > 0;
  return true;
}

function pythonStrOrEmpty(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function pythonStr(value: unknown): string {
  if (value === null || value === undefined) return "None";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  if (typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function normalizeOptionalTurnId(value: unknown): string | null {
  if (value === null || value === undefined || value === "") return null;
  const text = (typeof value === "string" ? value : pythonStr(value)).trim();
  return TURN_INSTANCE_ID_PATTERN.test(text) ? text : null;
}

function receiptRecency(receipt: JsonObject): [number, number] {
  const recorded = receipt.recorded_at;
  const rec = typeof recorded === "number" && Number.isFinite(recorded) ? recorded : 0;
  const rawSeq = receipt.sequence;
  const seq = typeof rawSeq === "number" && Number.isFinite(rawSeq) ? Math.trunc(rawSeq) : 0;
  return [rec, seq];
}

function isRecencyLess(a: [number, number], b: [number, number]): boolean {
  return a[0] < b[0] || (a[0] === b[0] && a[1] < b[1]);
}

function runKey(run: JsonObject): RunKey {
  return [
    pythonStrOrEmpty(run.generated_at).trim(),
    pythonStrOrEmpty(run.agent_id).trim(),
    pythonStrOrEmpty(run.todo_id).trim(),
  ];
}

function runKeyId(key: RunKey): string {
  return JSON.stringify(key);
}

function reviewTurn(run: JsonObject): [string | null, boolean] {
  const settlement = run.settlement_identity;
  const settled = isPlainObject(settlement) ? settlement.turn_instance_id : undefined;
  const claims: unknown[] = [];
  if (run.turn_instance_id !== null && run.turn_instance_id !== undefined) {
    claims.push(run.turn_instance_id);
  }
  if (settled !== null && settled !== undefined) {
    claims.push(settled);
  }
  const valid = claims.map((value) => normalizeOptionalTurnId(value));
  const distinct = new Set<string>(valid.filter((v): v is string => v !== null));
  const invalid = valid.some((value) => value === null) || distinct.size > 1;
  return [invalid ? null : (valid[0] ?? null), invalid];
}

function identityConflict(run: JsonObject, receipt: JsonObject): boolean {
  const receiptRun = receipt.run;
  if (!isPlainObject(receiptRun) || !pythonStrOrEmpty(run.agent_id).trim()) {
    return true;
  }
  for (const field of ["agent_id", "todo_id"] as const) {
    const mine = pythonStrOrEmpty(run[field]).trim();
    const theirs = pythonStrOrEmpty(receiptRun[field]).trim();
    if (mine !== theirs) return true;
  }
  return false;
}

export interface IndexedReceipts {
  byTurn: Map<string, JsonObject | null>;
  byKey: Map<string, {key: RunKey; receipt: JsonObject | null}>;
}

export function indexProgressReviewReceipts(receipts: readonly unknown[]): IndexedReceipts {
  const byTurn = new Map<string, JsonObject | null>();
  const byKey = new Map<string, {key: RunKey; receipt: JsonObject | null}>();

  for (const rawReceipt of receipts) {
    if (!isPlainObject(rawReceipt)) continue;
    const run = rawReceipt.run;
    if (!isPlainObject(run)) continue;
    const sequence = rawReceipt.sequence;
    if (typeof sequence !== "number" || !Number.isInteger(sequence)) continue;
    const [turn, invalid] = reviewTurn(run);
    if (invalid) continue;

    if (turn) {
      if (!byTurn.has(turn)) {
        byTurn.set(turn, rawReceipt);
        continue;
      }
      const previous = byTurn.get(turn) ?? null;
      if (previous === null || identityConflict(run, previous)) {
        byTurn.set(turn, null);
      } else if (isRecencyLess(receiptRecency(previous), receiptRecency(rawReceipt))) {
        byTurn.set(turn, rawReceipt);
      }
      continue;
    }

    const key = runKey(run);
    if (!key[0]) continue;
    const keyStr = runKeyId(key);
    if (byKey.has(keyStr)) {
      const existing = byKey.get(keyStr)!.receipt;
      if (existing === null || pythonStr(existing.evidence_id) !== pythonStr(rawReceipt.evidence_id)) {
        byKey.set(keyStr, {key, receipt: null});
      } else if (isRecencyLess(receiptRecency(existing), receiptRecency(rawReceipt))) {
        byKey.set(keyStr, {key, receipt: rawReceipt});
      }
    } else {
      byKey.set(keyStr, {key, receipt: rawReceipt});
    }
  }

  return {byTurn, byKey};
}

function singleAgentId(runs: readonly JsonObject[]): string | null {
  const agentIds = new Set<string>();
  for (const run of runs) {
    if (isPythonTruthy(run.agent_id)) {
      const text = pythonStrOrEmpty(run.agent_id).trim();
      if (text) agentIds.add(text);
    }
  }
  return agentIds.size === 1 ? [...agentIds][0]! : null;
}

function classifyVerdict(
  run: JsonObject,
  receipt: JsonObject | null,
  ambiguous: boolean,
  signal: string,
  pinned: string,
  pendingReason: string,
): Verdict {
  if (receipt === null) {
    return ["unevaluated", ambiguous ? "unattributed" : "missing"];
  }
  if (identityConflict(run, receipt)) {
    return ["unevaluated", "identity_conflict"];
  }
  const status = pythonStrOrEmpty(receipt.status);
  if (status !== "completed") {
    if (status === "not_evaluated" && receipt.reason === pendingReason) {
      return ["unevaluated", "pending"];
    }
    if (status === "failed" || status === "abstained" || status === "stale") {
      return ["unevaluated", status];
    }
    return ["unevaluated", "not_evaluated"];
  }
  if (pythonStrOrEmpty(receipt.contract_revision) !== pinned) {
    return ["unevaluated", "other_revision"];
  }
  const driftSignal = receipt.drift_signal;
  const value = isPlainObject(driftSignal) ? driftSignal[signal] : undefined;
  if (value === true) return ["drift", null];
  if (value === false) return ["condition_not_met", null];
  return ["unevaluated", "undecided"];
}

export interface ExternalProgressReviewTriggerInput {
  newest_first_runs: readonly unknown[];
  receipts: readonly unknown[];
  agent_id: string | null;
  threshold: number;
  signal: string;
  contract_revision: string | null;
  ack_recorded_flags: readonly boolean[];
  progress_observations: readonly (JsonObject | null)[];
  neutral_classifications: readonly string[];
  allowed_signals: readonly string[];
  pending_reason: string;
}

export function externalProgressReviewTrigger(
  input: ExternalProgressReviewTriggerInput,
): JsonObject | null {
  if (!input.allowed_signals.includes(input.signal)) return null;
  const neutral = new Set<string>(input.neutral_classifications);
  const pinned = pythonStrOrEmpty(input.contract_revision).trim();
  if (!pinned) return null;
  const required = Math.max(2, Math.trunc(input.threshold));

  const runs: Array<{run: JsonObject; index: number}> = [];
  for (let i = 0; i < input.newest_first_runs.length; i += 1) {
    const raw = input.newest_first_runs[i];
    if (isPlainObject(raw)) {
      runs.push({run: raw, index: i});
    }
  }
  const normalizedAgentId = pythonStrOrEmpty(input.agent_id).trim() || singleAgentId(runs.map((r) => r.run));
  if (!normalizedAgentId) return null;

  const lane: Array<{run: JsonObject; index: number}> = [];
  for (const entry of runs) {
    const owner = pythonStrOrEmpty(entry.run.agent_id).trim();
    if (owner && owner !== normalizedAgentId) continue;
    const [, invalid] = reviewTurn(entry.run);
    if (owner === normalizedAgentId && !invalid && input.ack_recorded_flags[entry.index] === true) {
      break;
    }
    if (neutral.has(pythonStrOrEmpty(entry.run.classification).trim())) {
      continue;
    }
    lane.push(entry);
  }

  const fallbackCounts = new Map<string, number>();
  const runTurnOwners = new Map<string, Set<string>>();
  for (const {run} of lane) {
    const [turn, invalid] = reviewTurn(run);
    if (turn === null && !invalid) {
      const k = runKeyId(runKey(run));
      fallbackCounts.set(k, (fallbackCounts.get(k) ?? 0) + 1);
    }
    if (turn) {
      let owners = runTurnOwners.get(turn);
      if (!owners) {
        owners = new Set<string>();
        runTurnOwners.set(turn, owners);
      }
      const key = runKey(run);
      owners.add(JSON.stringify([key[1], key[2]]));
    }
  }

  const {byTurn, byKey} = indexProgressReviewReceipts(input.receipts);
  const segment: Array<{verdict: string; run: JsonObject; receipt: JsonObject | null; reason: string | null}> = [];
  const windowRuns: Array<{run: JsonObject; index: number}> = [];
  const seenTurns = new Set<string>();
  const seenEvidence = new Set<string>();
  let consecutive = 0;
  let longest = 0;

  for (const entry of lane) {
    const {run} = entry;
    const attributable = pythonStrOrEmpty(run.agent_id).trim() === normalizedAgentId;
    const [turn, invalid] = reviewTurn(run);
    let receipt: JsonObject | null = null;
    let ambiguous = false;

    if (invalid) {
      receipt = null;
      ambiguous = true;
    } else if (turn) {
      if (seenTurns.has(turn)) {
        if (attributable) windowRuns.push(entry);
        continue;
      }
      seenTurns.add(turn);
      receipt = byTurn.get(turn) ?? null;
      ambiguous = (byTurn.has(turn) && receipt === null) || (runTurnOwners.get(turn)?.size ?? 0) > 1;
      if (ambiguous) receipt = null;
    } else {
      const k = runKeyId(runKey(run));
      const found = byKey.get(k);
      receipt = found ? found.receipt : null;
      ambiguous = (found !== undefined && receipt === null) || (fallbackCounts.get(k) ?? 0) > 1;
      if (ambiguous) receipt = null;
    }

    const [verdict, reason] = classifyVerdict(
      run,
      receipt,
      ambiguous,
      input.signal,
      pinned,
      input.pending_reason,
    );
    if (verdict === "condition_not_met") break;
    if (verdict === "drift") {
      const evidenceId = pythonStrOrEmpty(receipt!.evidence_id);
      if (seenEvidence.has(evidenceId)) {
        windowRuns.push(entry);
        continue;
      }
      seenEvidence.add(evidenceId);
      consecutive += 1;
      if (consecutive > longest) longest = consecutive;
    } else if (longest >= required) {
      break;
    } else {
      consecutive = 0;
    }
    segment.push({verdict, run, receipt, reason});
    if (attributable) windowRuns.push(entry);
  }

  if (longest < required) return null;

  const driftRows = segment.filter((item) => item.verdict === "drift");
  const latestEntry = driftRows[0]!;
  const oldestEntry = driftRows[driftRows.length - 1]!;
  const latestRun = latestEntry.run;
  const latestReceipt = latestEntry.receipt!;
  const oldestRun = oldestEntry.run;

  const window: JsonObject[] = [];
  const windowFingerprints = new Set<string>();
  let baselineRun: JsonObject | null = null;
  for (const entry of windowRuns) {
    const observation = input.progress_observations[entry.index] ?? null;
    if (!isPlainObject(observation)) continue;
    const fp = pythonStr(observation.fingerprint);
    if (windowFingerprints.has(fp)) continue;
    if (baselineRun === null) baselineRun = entry.run;
    windowFingerprints.add(fp);
    window.push(observation);
  }
  if (baselineRun === null || window.length === 0) return null;
  const baseline = window[0]!;

  const byReason: Record<string, number> = {};
  let newerThanLatestDrift = 0;
  for (const item of segment) {
    if (item.verdict === "drift") break;
    newerThanLatestDrift += 1;
  }
  let totalUnevaluated = 0;
  for (const item of segment) {
    if (item.verdict === "unevaluated" && item.reason) {
      byReason[item.reason] = (byReason[item.reason] ?? 0) + 1;
      totalUnevaluated += 1;
    }
  }

  return {
    kind: EXTERNAL_PROGRESS_REVIEW_TRIGGER_KIND,
    schema_version: EXTERNAL_PROGRESS_REVIEW_TRIGGER_SCHEMA_VERSION,
    section: "run_history",
    signal: input.signal,
    run_count: driftRows.length,
    threshold: required,
    consecutive_drift: longest,
    unevaluated_transitions: {
      total: totalUnevaluated,
      newer_than_latest_drift: newerThanLatestDrift,
      by_reason: byReason,
    },
    agent_id: normalizedAgentId || singleAgentId(driftRows.map((item) => item.run)),
    contract_revision: pinned,
    evidence_ids: driftRows
      .filter((item) => item.receipt !== null)
      .map((item) => pythonStr(item.receipt!.evidence_id)),
    receipt_ids: driftRows
      .filter((item) => item.receipt !== null)
      .map((item) => pythonStr(item.receipt!.receipt_id)),
    latest_generated_at: pythonStrOrEmpty(latestRun.generated_at),
    oldest_counted_generated_at: pythonStrOrEmpty(oldestRun.generated_at),
    latest_judgments: latestReceipt.judgments ?? null,
    progress_baseline: baseline,
    progress_fingerprint: baseline.fingerprint ?? null,
    baseline_generated_at: pythonStrOrEmpty(baselineRun.generated_at),
    progress_window: window,
    frontier_identity: EXTERNAL_PROGRESS_REVIEW_FRONTIER_PREFIX + pythonStr(latestReceipt.evidence_id),
    model_authority: "none",
    effect: "required_obligation_under_goal_policy",
  };
}

export function evaluateExternalProgressReview(value: unknown): JsonObject {
  const request = requireJsonObject(value, "external progress review request");
  const operation = typeof request.operation === "string" ? request.operation : "";
  switch (operation) {
    case "index_receipts": {
      const receipts = Array.isArray(request.receipts) ? request.receipts : [];
      const {byTurn, byKey} = indexProgressReviewReceipts(receipts);
      const byTurnObj: Record<string, JsonValue> = {};
      for (const [k, v] of byTurn.entries()) byTurnObj[k] = v;
      const byKeyEntries = [...byKey.values()].map(({key, receipt}) => ({
        key,
        receipt,
      }));
      return {by_turn: byTurnObj, by_key_entries: byKeyEntries};
    }
    case "trigger": {
      const trigger = externalProgressReviewTrigger({
        newest_first_runs: Array.isArray(request.newest_first_runs) ? request.newest_first_runs : [],
        receipts: Array.isArray(request.receipts) ? request.receipts : [],
        agent_id: typeof request.agent_id === "string" ? request.agent_id : null,
        threshold: typeof request.threshold === "number" ? request.threshold : 2,
        signal: typeof request.signal === "string" ? request.signal : "",
        contract_revision: typeof request.contract_revision === "string" ? request.contract_revision : null,
        ack_recorded_flags: Array.isArray(request.ack_recorded_flags)
          ? request.ack_recorded_flags.map((v) => v === true)
          : [],
        progress_observations: Array.isArray(request.progress_observations)
          ? request.progress_observations.map((v) => (isPlainObject(v) ? v : null))
          : [],
        neutral_classifications: Array.isArray(request.neutral_classifications)
          ? request.neutral_classifications.map((v) => pythonStr(v))
          : [],
        allowed_signals: Array.isArray(request.allowed_signals)
          ? request.allowed_signals.map((v) => pythonStr(v))
          : [],
        pending_reason: typeof request.pending_reason === "string" ? request.pending_reason : "",
      });
      return {trigger};
    }
    default:
      throw new EffectRuntimeRequestError(`unsupported work_item.external_progress_review.evaluate operation: ${operation}`);
  }
}
