import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";

const turnInstanceIdRegex = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const validSignals = new Set(["noul", "choice"]);
const triggerKind = "external_progress_review_drift";
const triggerSchemaVersion = "external_progress_review_trigger_v0";
const frontierPrefix = "progress_review:";
const pendingReason = "pending_evaluation";
const terminalFailureStatuses = new Set(["failed", "abstained", "stale"]);

type RunKey = readonly [string, string, string];
type VerdictKind = "drift" | "condition_not_met" | "unevaluated";
type Verdict = readonly [VerdictKind, string | null];

interface IndexedReceiptEntry {
  readonly index: number;
  readonly receipt: JsonObject;
}

interface PreparedRunEntry {
  readonly generated_at: string;
  readonly agent_id: string;
  readonly todo_id: string;
  readonly classification: string;
  readonly turn_instance_id: JsonValue | undefined;
  readonly settlement_identity: JsonValue | undefined;
  readonly ack_recorded: boolean;
  readonly progress_observation: JsonObject | null;
}

interface IndexResult {
  readonly byTurn: Map<string, IndexedReceiptEntry | null>;
  readonly byKey: Map<string, {readonly key: RunKey; entry: IndexedReceiptEntry | null}>;
}

function isPlainRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pyTruthStr(value: unknown): string {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return "";
  }
  if (Array.isArray(value) && value.length === 0) {
    return "";
  }
  if (isPlainRecord(value) && Object.keys(value).length === 0) {
    return "";
  }
  if (value === true) {
    return "True";
  }
  return String(value);
}

function pyTruthTrim(value: unknown): string {
  return pyTruthStr(value).trim();
}

function pyRawStr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (value === true) {
    return "True";
  }
  if (value === false) {
    return "False";
  }
  return String(value);
}

function isNonBoolFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isNonBoolInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value);
}

function parseThreshold(value: unknown, fallback = 2): number {
  if (value === null || value === undefined || typeof value === "boolean") {
    return Math.max(2, fallback);
  }
  if (typeof value === "number") {
    return Number.isInteger(value) ? Math.max(2, value) : Math.max(2, fallback);
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (/^[+-]?\d+$/.test(trimmed)) {
      const parsed = Number.parseInt(trimmed, 10);
      if (Number.isSafeInteger(parsed)) {
        return Math.max(2, parsed);
      }
    }
  }
  return Math.max(2, fallback);
}

function normalizeOptionalTurnId(value: unknown): string | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const normalized = typeof value === "string" ? value.trim() : pyRawStr(value).trim();
  return turnInstanceIdRegex.test(normalized) ? normalized : null;
}

function reviewTurn(row: JsonObject): readonly [string | null, boolean] {
  const settlement = row.settlement_identity;
  const settled = isPlainRecord(settlement) ? settlement.turn_instance_id : null;
  const claims: unknown[] = [];
  if (row.turn_instance_id !== null && row.turn_instance_id !== undefined) {
    claims.push(row.turn_instance_id);
  }
  if (settled !== null && settled !== undefined) {
    claims.push(settled);
  }
  const valid = claims.map((item) => normalizeOptionalTurnId(item));
  const nonNull = valid.filter((item): item is string => item !== null);
  const invalid = nonNull.length !== valid.length || new Set(nonNull).size > 1;
  return [invalid ? null : (nonNull[0] ?? null), invalid];
}

function runKey(row: JsonObject): RunKey {
  return [
    pyTruthTrim(row.generated_at),
    pyTruthTrim(row.agent_id),
    pyTruthTrim(row.todo_id),
  ];
}

function fallbackMapKey(key: RunKey): string {
  return JSON.stringify(key);
}

function receiptRecency(receipt: JsonObject): readonly [number, number] {
  const recorded = receipt.recorded_at;
  const sequence = receipt.sequence;
  return [
    isNonBoolFiniteNumber(recorded) ? recorded : 0.0,
    isNonBoolInt(sequence) ? sequence : 0,
  ];
}

function isRecencyOlder(prev: JsonObject, next: JsonObject): boolean {
  const [prevRecorded, prevSeq] = receiptRecency(prev);
  const [nextRecorded, nextSeq] = receiptRecency(next);
  if (prevRecorded !== nextRecorded) {
    return prevRecorded < nextRecorded;
  }
  return prevSeq < nextSeq;
}

function identityConflict(run: JsonObject, receipt: JsonObject): boolean {
  const receiptRun = receipt.run;
  if (!isPlainRecord(receiptRun) || !pyTruthTrim(run.agent_id)) {
    return true;
  }
  for (const field of ["agent_id", "todo_id"] as const) {
    const mine = pyTruthTrim(run[field]);
    const theirs = pyTruthTrim(receiptRun[field]);
    if (mine !== theirs) {
      return true;
    }
  }
  return false;
}

function singleAgentId(runs: readonly JsonObject[]): string | null {
  const ids = new Set<string>();
  for (const run of runs) {
    const raw = run.agent_id;
    if (raw) {
      const trimmed = pyTruthTrim(raw);
      if (trimmed) {
        ids.add(trimmed);
      }
    }
  }
  if (ids.size !== 1) {
    return null;
  }
  return ids.values().next().value ?? null;
}

export function indexProgressReviewReceipts(rawReceipts: unknown): IndexResult {
  if (!Array.isArray(rawReceipts)) {
    throw new EffectRuntimeRequestError("receipts must be a JSON array", "invalid_request");
  }
  const byTurn = new Map<string, IndexedReceiptEntry | null>();
  const byKey = new Map<string, {readonly key: RunKey; entry: IndexedReceiptEntry | null}>();
  for (let idx = 0; idx < rawReceipts.length; idx += 1) {
    const receipt = rawReceipts[idx];
    if (!isPlainRecord(receipt)) {
      continue;
    }
    const run = receipt.run;
    if (!isPlainRecord(run)) {
      continue;
    }
    const sequence = receipt.sequence;
    if (!isNonBoolInt(sequence)) {
      continue;
    }
    const [turn, invalid] = reviewTurn(run);
    if (invalid) {
      continue;
    }
    const entry: IndexedReceiptEntry = {index: idx, receipt};
    if (turn) {
      if (!byTurn.has(turn)) {
        byTurn.set(turn, entry);
        continue;
      }
      const previous = byTurn.get(turn) ?? null;
      if (previous === null || identityConflict(run, previous.receipt)) {
        byTurn.set(turn, null);
      } else if (isRecencyOlder(previous.receipt, receipt)) {
        byTurn.set(turn, entry);
      }
      continue;
    }
    const key = runKey(run);
    if (!key[0]) {
      continue;
    }
    const mapKey = fallbackMapKey(key);
    const existingRecord = byKey.get(mapKey);
    if (existingRecord !== undefined) {
      const existing = existingRecord.entry;
      if (
        existing === null
        || pyRawStr(existing.receipt.evidence_id) !== pyRawStr(receipt.evidence_id)
      ) {
        existingRecord.entry = null;
      } else if (isRecencyOlder(existing.receipt, receipt)) {
        existingRecord.entry = entry;
      }
    } else {
      byKey.set(mapKey, {key, entry});
    }
  }
  return {byTurn, byKey};
}

function classifyVerdict(
  run: JsonObject,
  receipt: JsonObject | null,
  options: {readonly ambiguous: boolean; readonly signal: string; readonly pinned: string},
): Verdict {
  if (receipt === null) {
    return ["unevaluated", options.ambiguous ? "unattributed" : "missing"];
  }
  if (identityConflict(run, receipt)) {
    return ["unevaluated", "identity_conflict"];
  }
  const status = pyTruthStr(receipt.status);
  if (status !== "completed") {
    if (status === "not_evaluated" && receipt.reason === pendingReason) {
      return ["unevaluated", "pending"];
    }
    if (terminalFailureStatuses.has(status)) {
      return ["unevaluated", status];
    }
    return ["unevaluated", "not_evaluated"];
  }
  if (pyTruthStr(receipt.contract_revision) !== options.pinned) {
    return ["unevaluated", "other_revision"];
  }
  const driftSignal = receipt.drift_signal;
  const value = isPlainRecord(driftSignal) ? driftSignal[options.signal] : null;
  if (value === true) {
    return ["drift", null];
  }
  if (value === false) {
    return ["condition_not_met", null];
  }
  return ["unevaluated", "undecided"];
}

function normalizeRuns(rawRuns: unknown): PreparedRunEntry[] {
  if (!Array.isArray(rawRuns)) {
    throw new EffectRuntimeRequestError("runs must be a JSON array", "invalid_request");
  }
  const runs: PreparedRunEntry[] = [];
  for (const item of rawRuns) {
    if (!isPlainRecord(item)) {
      continue;
    }
    const obs = item.progress_observation;
    runs.push({
      generated_at: pyTruthTrim(item.generated_at),
      agent_id: pyTruthTrim(item.agent_id),
      todo_id: pyTruthTrim(item.todo_id),
      classification: pyTruthTrim(item.classification),
      turn_instance_id: item.turn_instance_id,
      settlement_identity: item.settlement_identity,
      ack_recorded: item.ack_recorded === true,
      progress_observation: isPlainRecord(obs) ? obs : null,
    });
  }
  return runs;
}

export function evaluateExternalProgressReviewTrigger(params: {
  readonly runs: unknown;
  readonly receipts: unknown;
  readonly agentId: string | null;
  readonly threshold: unknown;
  readonly signal: string;
  readonly contractRevision: string | null;
  readonly neutralClassifications?: unknown;
}): JsonObject | null {
  if (!validSignals.has(params.signal)) {
    return null;
  }
  const pinned = pyTruthTrim(params.contractRevision);
  if (!pinned) {
    return null;
  }
  const required = parseThreshold(params.threshold, 2);
  const neutral = new Set<string>();
  if (Array.isArray(params.neutralClassifications)) {
    for (const item of params.neutralClassifications) {
      neutral.add(pyRawStr(item));
    }
  }
  const runs = normalizeRuns(params.runs);
  const runRecords: JsonObject[] = runs.map((row) => ({
    generated_at: row.generated_at,
    agent_id: row.agent_id,
    todo_id: row.todo_id,
    classification: row.classification,
    turn_instance_id: row.turn_instance_id ?? null,
    settlement_identity: row.settlement_identity ?? null,
    ack_recorded: row.ack_recorded,
    progress_observation: row.progress_observation,
  }));
  const normalizedAgentId = pyTruthTrim(params.agentId) || singleAgentId(runRecords);
  if (!normalizedAgentId) {
    return null;
  }

  const lane: PreparedRunEntry[] = [];
  for (let i = 0; i < runs.length; i += 1) {
    const entry = runs[i];
    const row = runRecords[i];
    const owner = entry.agent_id;
    if (owner && owner !== normalizedAgentId) {
      continue;
    }
    const [, invalid] = reviewTurn(row);
    if (owner === normalizedAgentId && !invalid && entry.ack_recorded) {
      break;
    }
    if (neutral.has(entry.classification)) {
      continue;
    }
    lane.push(entry);
  }

  const laneAsRecords = lane as unknown as JsonObject[];
  const fallbackCounts = new Map<string, number>();
  const runTurnOwners = new Map<string, Set<string>>();
  for (let i = 0; i < lane.length; i += 1) {
    const row = laneAsRecords[i];
    const [turn, invalid] = reviewTurn(row);
    const key = runKey(row);
    if (turn === null && !invalid) {
      const mapKey = fallbackMapKey(key);
      fallbackCounts.set(mapKey, (fallbackCounts.get(mapKey) ?? 0) + 1);
    }
    if (turn) {
      let owners = runTurnOwners.get(turn);
      if (!owners) {
        owners = new Set<string>();
        runTurnOwners.set(turn, owners);
      }
      owners.add(JSON.stringify([key[1], key[2]]));
    }
  }

  const {byTurn, byKey} = indexProgressReviewReceipts(params.receipts);
  const segment: Array<{
    readonly verdict: VerdictKind;
    readonly run: PreparedRunEntry;
    readonly receipt: JsonObject | null;
    readonly reason: string | null;
  }> = [];
  const windowRuns: PreparedRunEntry[] = [];
  const seenTurns = new Set<string>();
  const seenEvidence = new Set<string>();
  let consecutive = 0;
  let longest = 0;

  for (let i = 0; i < lane.length; i += 1) {
    const entry = lane[i];
    const row = laneAsRecords[i];
    const attributable = entry.agent_id === normalizedAgentId;
    const [turn, invalid] = reviewTurn(row);
    let matchedReceipt: JsonObject | null = null;
    let ambiguous = false;

    if (invalid) {
      matchedReceipt = null;
      ambiguous = true;
    } else if (turn) {
      if (seenTurns.has(turn)) {
        if (attributable) {
          windowRuns.push(entry);
        }
        continue;
      }
      seenTurns.add(turn);
      const indexed = byTurn.get(turn);
      matchedReceipt = indexed ? indexed.receipt : null;
      ambiguous =
        (byTurn.has(turn) && indexed === null)
        || (runTurnOwners.get(turn)?.size ?? 0) > 1;
      if (ambiguous) {
        matchedReceipt = null;
      }
    } else {
      const mapKey = fallbackMapKey(runKey(row));
      const existing = byKey.get(mapKey);
      const indexed = existing?.entry;
      matchedReceipt = indexed ? indexed.receipt : null;
      ambiguous =
        (existing !== undefined && indexed === null)
        || (fallbackCounts.get(mapKey) ?? 0) > 1;
      if (ambiguous) {
        matchedReceipt = null;
      }
    }

    const [verdict, reason] = classifyVerdict(row, matchedReceipt, {
      ambiguous,
      signal: params.signal,
      pinned,
    });
    if (verdict === "condition_not_met") {
      break;
    }
    if (verdict === "drift") {
      if (matchedReceipt === null) {
        continue;
      }
      const evidenceId = pyTruthStr(matchedReceipt.evidence_id);
      if (seenEvidence.has(evidenceId)) {
        windowRuns.push(entry);
        continue;
      }
      seenEvidence.add(evidenceId);
      consecutive += 1;
      longest = Math.max(longest, consecutive);
    } else if (longest >= required) {
      break;
    } else {
      consecutive = 0;
    }
    segment.push({verdict, run: entry, receipt: matchedReceipt, reason});
    if (attributable) {
      windowRuns.push(entry);
    }
  }

  if (longest < required) {
    return null;
  }

  const driftRows = segment.filter((item) => item.verdict === "drift");
  const latest = driftRows[0];
  const latestReceipt = latest.receipt;
  if (!latestReceipt) {
    return null;
  }
  const oldestRun = driftRows[driftRows.length - 1].run;

  const window: JsonObject[] = [];
  const windowFingerprints = new Set<string>();
  let baselineRun: PreparedRunEntry | null = null;
  for (const run of windowRuns) {
    const observation = run.progress_observation;
    if (!observation) {
      continue;
    }
    const fingerprint = pyRawStr(observation.fingerprint);
    if (!observation.fingerprint || windowFingerprints.has(fingerprint)) {
      continue;
    }
    if (baselineRun === null) {
      baselineRun = run;
    }
    windowFingerprints.add(fingerprint);
    window.push(observation);
  }
  if (baselineRun === null || window.length === 0) {
    return null;
  }

  const baseline = window[0];
  const byReason: Record<string, number> = {};
  let newerThanLatestDrift = 0;
  for (const item of segment) {
    if (item.verdict === "drift") {
      break;
    }
    newerThanLatestDrift += 1;
  }
  for (const item of segment) {
    if (item.verdict === "unevaluated" && item.reason) {
      byReason[item.reason] = (byReason[item.reason] ?? 0) + 1;
    }
  }

  const driftRecords = driftRows.map((item) => item.run as unknown as JsonObject);
  const resolvedAgentId = normalizedAgentId || singleAgentId(driftRecords);
  const totalUnevaluated = Object.values(byReason).reduce((acc, count) => acc + count, 0);

  return {
    kind: triggerKind,
    schema_version: triggerSchemaVersion,
    section: "run_history",
    signal: params.signal,
    run_count: driftRows.length,
    threshold: required,
    consecutive_drift: longest,
    unevaluated_transitions: {
      total: totalUnevaluated,
      newer_than_latest_drift: newerThanLatestDrift,
      by_reason: byReason,
    },
    agent_id: resolvedAgentId,
    contract_revision: pinned,
    evidence_ids: driftRows
      .filter((item) => item.receipt !== null)
      .map((item) => pyRawStr(item.receipt?.evidence_id)),
    receipt_ids: driftRows
      .filter((item) => item.receipt !== null)
      .map((item) => pyRawStr(item.receipt?.receipt_id)),
    latest_generated_at: latest.run.generated_at,
    oldest_counted_generated_at: oldestRun.generated_at,
    latest_judgments: (latestReceipt.judgments ?? null) as JsonValue,
    progress_baseline: baseline,
    progress_fingerprint: (baseline.fingerprint ?? null) as JsonValue,
    baseline_generated_at: baselineRun.generated_at,
    progress_window: window,
    frontier_identity: `${frontierPrefix}${pyRawStr(latestReceipt.evidence_id)}`,
    model_authority: "none",
    effect: "required_obligation_under_goal_policy",
  };
}

export function evaluateExternalProgressReviewPolicy(params: unknown): JsonObject {
  const input = requireJsonObject(params, "external progress review policy request");
  const action = input.action;
  if (action === "index_receipts") {
    const {byTurn, byKey} = indexProgressReviewReceipts(input.receipts);
    const byTurnIndices: Record<string, number | null> = {};
    for (const [turn, entry] of byTurn.entries()) {
      byTurnIndices[turn] = entry ? entry.index : null;
    }
    const byKeyEntries: JsonObject[] = [];
    for (const {key, entry} of byKey.values()) {
      byKeyEntries.push({
        key: [...key],
        index: entry ? entry.index : null,
      });
    }
    return {
      by_turn_indices: byTurnIndices,
      by_key_entries: byKeyEntries,
    };
  }
  if (action === "evaluate_trigger") {
    if (isPlainRecord(input.policy)) {
      if (input.policy.mode !== "assist") {
        return {trigger: null};
      }
      const trigger = evaluateExternalProgressReviewTrigger({
        runs: input.runs,
        receipts: input.receipts ?? [],
        agentId: typeof input.agent_id === "string" ? input.agent_id : null,
        threshold: input.policy.drift_threshold,
        signal: pyTruthStr(input.policy.signal) || "noul",
        contractRevision: input.policy.contract_revision
          ? pyRawStr(input.policy.contract_revision)
          : null,
        neutralClassifications: input.neutral_classifications,
      });
      return {trigger};
    }
    const trigger = evaluateExternalProgressReviewTrigger({
      runs: input.runs,
      receipts: input.receipts,
      agentId: typeof input.agent_id === "string" ? input.agent_id : null,
      threshold: input.threshold,
      signal: pyRawStr(input.signal),
      contractRevision:
        input.contract_revision === null || input.contract_revision === undefined
          ? null
          : pyRawStr(input.contract_revision),
      neutralClassifications: input.neutral_classifications,
    });
    return {trigger};
  }
  throw new EffectRuntimeRequestError(
    `unsupported external progress review action: ${String(action)}`,
    "invalid_request",
  );
}
