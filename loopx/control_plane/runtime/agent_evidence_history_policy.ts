/**
 * TypeScript single-authority policy for agent-scoped evidence history
 * (`agent_scoped_evidence_log_v0` & `evidence_log_read_receipt_v0`).
 *
 * Python owns `public_safe_compact_text` redaction/compaction; this module owns
 * read-receipt normalization & chronological projection, rollout-event and
 * run-history filtering, todo-mention matching (reusing `todos/read_codec.ts`),
 * UTC chronology sorting with Python datetime boundary overflow parity,
 * `other_agent_frontier_v0` selection, and O(1) batch ledger assembly.
 */

import { stripPythonWhitespace } from "../coordination/python_whitespace.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  requireStringLiteral,
  type JsonObject,
} from "../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { id as normalizeTodoId, ids as extractTodoIds } from "../todos/read_codec.ts";

export const AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA =
  "agent_evidence_history_policy_request_v0";
export const AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA =
  "agent_evidence_history_policy_result_v0";

export const AGENT_EVIDENCE_LOG_SCHEMA_VERSION = "agent_scoped_evidence_log_v0";
export const READ_RECEIPT_SCHEMA_VERSION = "evidence_log_read_receipt_v0";
export const MAX_PROJECTED_READ_RECEIPTS = 12;

const AGENT_EVIDENCE_HISTORY_OPERATIONS = [
  "read_receipt",
  "project_read_receipts",
  "build_evidence_log",
  "build_evidence_logs_batch",
] as const;

const ROLLOUT_STRING_FIELDS = [
  "status",
  "agent_id",
  "todo_id",
  "classification",
  "delivery_outcome",
  "case_id",
  "run_id",
] as const;

const ROLLOUT_OBJECT_FIELDS = [
  "lane",
  "state_transition",
  "causality",
  "code_refs",
  "handoff",
] as const;

const RUN_STRING_FIELDS = [
  "goal_id",
  "agent_id",
  "agent_lane",
  "classification",
  "delivery_outcome",
  "delivery_batch_scale",
  "progress_scope",
  "health_check",
] as const;

const WINDOW_INT_FIELDS = ["limit", "history_limit", "rollout_limit"] as const;

const PYTHON_DATETIME_MIN_MICROS = parseTodoTimestampMicros("0001-01-01T00:00:00Z")!;
const PYTHON_DATETIME_MAX_MICROS = parseTodoTimestampMicros(
  "9999-12-31T23:59:59.999999Z",
)!;

interface ChronologyKey {
  rank: number;
  micros: bigint;
  raw: string;
}

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function arrayOfObjects(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isPlainObject);
}

function nonEmptyString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function unicodeCompare(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

export function normalizeEventKind(value: unknown): string {
  if (typeof value !== "string") return "";
  return stripPythonWhitespace(value).toLowerCase().replaceAll("-", "_");
}

/** Parse ISO timestamps matching Python's `datetime` UTC representable range. */
export function parseChronologyMicros(value: unknown): bigint | null {
  if (typeof value !== "string") return null;
  const trimmed = stripPythonWhitespace(value);
  if (!trimmed) return null;
  const parsed = parseTodoTimestampMicros(trimmed);
  if (
    parsed === null ||
    parsed < PYTHON_DATETIME_MIN_MICROS ||
    parsed > PYTHON_DATETIME_MAX_MICROS
  ) {
    return null;
  }
  return parsed;
}

function chronologyKeyOf(value: unknown): ChronologyKey {
  const raw = value === null || value === undefined ? "" : String(value);
  const parsed = parseChronologyMicros(value);
  if (parsed === null) {
    return { rank: 0, micros: PYTHON_DATETIME_MIN_MICROS, raw };
  }
  return { rank: 1, micros: parsed, raw };
}

function compareChronologyDesc(
  leftRow: JsonObject,
  rightRow: JsonObject,
): number {
  const left = chronologyKeyOf(leftRow.recorded_at);
  const right = chronologyKeyOf(rightRow.recorded_at);
  if (right.rank !== left.rank) return right.rank - left.rank;
  if (right.micros !== left.micros) return right.micros > left.micros ? 1 : -1;
  const rawCmp = unicodeCompare(right.raw, left.raw);
  if (rawCmp !== 0) return rawCmp;
  return unicodeCompare(
    String(rightRow.source ?? ""),
    String(leftRow.source ?? ""),
  );
}

function isChronologyNewer(candidateTs: unknown, currentTs: unknown): boolean {
  const candidate = chronologyKeyOf(candidateTs);
  const current = chronologyKeyOf(currentTs);
  if (candidate.rank !== current.rank) return candidate.rank > current.rank;
  if (candidate.micros !== current.micros) {
    return candidate.micros > current.micros;
  }
  return unicodeCompare(candidate.raw, current.raw) > 0;
}

export function projectEvidenceLogReadReceipt(event: JsonObject): JsonObject | null {
  if (normalizeEventKind(event.event_kind) !== "evidence_log_read") {
    return null;
  }
  const status = typeof event.status === "string" ? stripPythonWhitespace(event.status) : "";
  if (status !== "completed" && status !== "failed") {
    return null;
  }
  const goalId = nonEmptyString(event.goal_id);
  const agentId = nonEmptyString(event.agent_id);
  const eventId = nonEmptyString(event.event_id);
  const recordedAt = nonEmptyString(event.recorded_at);
  const details = isPlainObject(event.details) ? event.details : {};
  const command = nonEmptyString(details.command);
  if (!goalId || !agentId || !eventId || !recordedAt || !command) {
    return null;
  }
  const readWindow: JsonObject = {
    mode: nonEmptyString(details.mode) ?? "thin",
  };
  for (const key of WINDOW_INT_FIELDS) {
    const val = details[key];
    if (typeof val === "number" && Number.isInteger(val) && val >= 0) {
      readWindow[key] = val;
    }
  }
  const since = nonEmptyString(details.since);
  if (since !== null) {
    readWindow.since = since;
  }
  const eventKinds = nonEmptyString(details.event_kinds);
  if (eventKinds !== null) {
    readWindow.event_kinds = eventKinds.split(",").filter((item) => item.length > 0);
  }
  const receipt: JsonObject = {
    schema_version: READ_RECEIPT_SCHEMA_VERSION,
    event_id: eventId,
    goal_id: goalId,
    agent_id: agentId,
    status,
    recorded_at: recordedAt,
    command,
    read_window: readWindow,
  };
  if (status === "failed") {
    const error = nonEmptyString(details.error);
    if (error !== null) receipt.error = error;
  }
  const requiredReadId = nonEmptyString(details.required_read_id);
  if (requiredReadId !== null) receipt.required_read_id = requiredReadId;
  const todoId = nonEmptyString(event.todo_id);
  if (todoId !== null) receipt.todo_id = todoId;
  return receipt;
}

export function projectEvidenceLogReadReceipts(
  events: JsonObject[],
  limit = MAX_PROJECTED_READ_RECEIPTS,
): JsonObject[] {
  const receipts: JsonObject[] = [];
  for (const event of events) {
    const receipt = projectEvidenceLogReadReceipt(event);
    if (receipt !== null) receipts.push(receipt);
  }
  receipts.sort(compareChronologyDesc);
  return receipts.slice(0, Math.max(0, limit));
}

function safeRolloutEventRow(event: JsonObject): JsonObject {
  const row: JsonObject = {
    source: "rollout_event_log",
    recorded_at: event.recorded_at ?? null,
    event_id: event.event_id ?? null,
    event_kind: event.event_kind ?? null,
  };
  for (const key of ROLLOUT_STRING_FIELDS) {
    const safe = nonEmptyString(event[key]);
    if (safe !== null) row[key] = safe;
  }
  const summary = nonEmptyString(event.summary);
  if (summary !== null) row.summary = summary;
  for (const key of ROLLOUT_OBJECT_FIELDS) {
    if (isPlainObject(event[key])) row[key] = event[key];
  }
  return row;
}

function safeRunHistoryRow(run: JsonObject): JsonObject {
  const row: JsonObject = {
    source: "run_history",
    recorded_at: run.generated_at ?? null,
    run_ref: run.generated_at ?? null,
  };
  for (const key of RUN_STRING_FIELDS) {
    const safe = nonEmptyString(run[key]);
    if (safe !== null) row[key] = safe;
  }
  const action = nonEmptyString(run.recommended_action);
  if (action !== null) row.recommended_action = action;
  return row;
}

function eventMatches(
  event: JsonObject,
  agentId: string,
  todoId: string | null,
  eventKinds: Set<string>,
  sinceMicros: bigint | null,
): boolean {
  const rawAgent = String(event.raw_agent_id ?? event.agent_id ?? "");
  if (rawAgent !== agentId) return false;
  if (todoId !== null) {
    const rawTodo = String(event.raw_todo_id ?? event.todo_id ?? "");
    if (rawTodo !== todoId) return false;
  }
  const normalizedKind = normalizeEventKind(event.event_kind);
  if (eventKinds.size === 0 && normalizedKind === "evidence_log_read") {
    return false;
  }
  if (eventKinds.size > 0 && !eventKinds.has(normalizedKind)) {
    return false;
  }
  if (sinceMicros !== null) {
    const recordedMicros = parseChronologyMicros(event.recorded_at);
    if (recordedMicros === null || recordedMicros < sinceMicros) {
      return false;
    }
  }
  return true;
}

function needleMentionsTodo(needle: unknown, todoId: string): boolean {
  if (normalizeTodoId(needle) === todoId) return true;
  if (Array.isArray(needle)) {
    for (const item of needle) {
      if (needleMentionsTodo(item, todoId)) return true;
    }
    return false;
  }
  return extractTodoIds(needle).includes(todoId);
}

function runMentionsTodo(run: JsonObject, todoId: string): boolean {
  const structured = stripPythonWhitespace(
    String(run.raw_todo_id ?? run.todo_id ?? ""),
  );
  if (structured) return structured === todoId;
  for (const needle of [
    run.raw_classification ?? run.classification,
    run.raw_recommended_action ?? run.recommended_action,
    run.raw_health_check ?? run.health_check,
  ]) {
    if (needleMentionsTodo(needle, todoId)) {
      return true;
    }
  }
  return false;
}

function runMatches(
  run: JsonObject,
  goalId: string,
  agentId: string,
  todoId: string | null,
  sinceMicros: bigint | null,
): boolean {
  const rawGoal = String(run.raw_goal_id ?? run.goal_id ?? "") || goalId;
  if (rawGoal !== goalId) return false;
  const rawAgent = String(run.raw_agent_id ?? run.agent_id ?? "");
  if (rawAgent !== agentId) return false;
  if (todoId !== null && !runMentionsTodo(run, todoId)) return false;
  if (sinceMicros !== null) {
    const recordedMicros = parseChronologyMicros(run.generated_at);
    if (recordedMicros === null || recordedMicros < sinceMicros) {
      return false;
    }
  }
  return true;
}

interface SelectedFrontierWinner {
  index: number;
  agentId: string;
  recordedAt: unknown;
}

function selectOtherAgentFrontierWinners(
  runs: JsonObject[],
  goalId: string,
  agentId: string,
  limit: number,
): SelectedFrontierWinner[] {
  const maxItems = Math.max(0, limit);
  if (maxItems === 0) return [];
  const latestByAgent = new Map<string, SelectedFrontierWinner>();
  for (let index = 0; index < runs.length; index += 1) {
    const run = runs[index];
    const rawGoal = String(run.raw_goal_id ?? run.goal_id ?? "") || goalId;
    if (rawGoal !== goalId) continue;
    const otherAgent = nonEmptyString(run.other_agent_id ?? run.agent_id);
    if (otherAgent === null || otherAgent === agentId) continue;
    const current = latestByAgent.get(otherAgent);
    if (
      current === undefined ||
      isChronologyNewer(run.generated_at, current.recordedAt)
    ) {
      latestByAgent.set(otherAgent, {
        index,
        agentId: otherAgent,
        recordedAt: run.generated_at,
      });
    }
  }
  return Array.from(latestByAgent.values())
    .sort((left, right) =>
      compareChronologyDesc(
        { recorded_at: left.recordedAt as JsonObject["recorded_at"], source: "run_history" },
        { recorded_at: right.recordedAt as JsonObject["recorded_at"], source: "run_history" },
      ),
    )
    .slice(0, maxItems);
}

function projectOtherAgentFrontier(
  runs: JsonObject[],
  goalId: string,
  agentId: string,
  limit: number,
): JsonObject {
  const winners = selectOtherAgentFrontierWinners(runs, goalId, agentId, limit);
  const rows = winners.map((winner) => {
    const row = safeRunHistoryRow(runs[winner.index]);
    row.agent_id = winner.agentId;
    return row;
  });
  return {
    schema_version: "other_agent_frontier_v0",
    policy: "goal_frontier_only",
    item_count: rows.length,
    items: rows,
  };
}

interface MatchedLedgerCandidate {
  source: "rollout_event_log" | "run_history";
  index: number;
  recordedAt: unknown;
  seq: number;
}

export function buildAgentScopedEvidenceLog(rawParams: JsonObject): JsonObject {
  const safeGoalId = nonEmptyString(rawParams.goal_id);
  const safeAgentId = nonEmptyString(rawParams.agent_id);
  if (!safeGoalId) {
    throw new EffectRuntimeRequestError("goal_id is required");
  }
  if (!safeAgentId) {
    throw new EffectRuntimeRequestError("agent_id is required");
  }
  const safeTodoId = nonEmptyString(rawParams.todo_id);
  const rawSince = nonEmptyString(rawParams.since);
  const sinceMicros = rawSince !== null ? parseChronologyMicros(rawSince) : null;
  if (rawSince !== null && sinceMicros === null) {
    throw new EffectRuntimeRequestError(`invalid --since timestamp: ${rawSince}`);
  }
  const rawKinds = Array.isArray(rawParams.event_kinds)
    ? rawParams.event_kinds
    : [];
  const normalizedKinds = new Set<string>();
  for (const kind of rawKinds) {
    const normalized = normalizeEventKind(kind);
    if (normalized) normalizedKinds.add(normalized);
  }
  const rawLimit = rawParams.limit;
  if (typeof rawLimit !== "number" || !Number.isInteger(rawLimit)) {
    throw new EffectRuntimeRequestError("limit must be an integer");
  }
  const maxRows = Math.max(0, rawLimit);
  const selectOnly = rawParams.select_only === true;

  const rolloutEvents = arrayOfObjects(rawParams.rollout_events);
  const historyRuns = arrayOfObjects(rawParams.history_runs);

  const candidates: MatchedLedgerCandidate[] = [];
  let rolloutEventCount = 0;
  let runHistoryRefCount = 0;
  let seq = 0;

  for (let index = 0; index < rolloutEvents.length; index += 1) {
    const event = rolloutEvents[index];
    if (!eventMatches(event, safeAgentId, safeTodoId, normalizedKinds, sinceMicros)) {
      continue;
    }
    rolloutEventCount += 1;
    if (maxRows > 0) {
      candidates.push({
        source: "rollout_event_log",
        index,
        recordedAt: event.recorded_at,
        seq,
      });
      seq += 1;
    }
  }

  for (let index = 0; index < historyRuns.length; index += 1) {
    const run = historyRuns[index];
    if (!runMatches(run, safeGoalId, safeAgentId, safeTodoId, sinceMicros)) {
      continue;
    }
    runHistoryRefCount += 1;
    if (maxRows > 0) {
      candidates.push({
        source: "run_history",
        index,
        recordedAt: run.generated_at,
        seq,
      });
      seq += 1;
    }
  }

  const matchedCount = rolloutEventCount + runHistoryRefCount;
  const selectedCandidates =
    maxRows === 0 || candidates.length === 0
      ? []
      : [...candidates]
          .sort((left, right) => {
            const cmp = compareChronologyDesc(
              { recorded_at: left.recordedAt as JsonObject["recorded_at"], source: left.source },
              { recorded_at: right.recordedAt as JsonObject["recorded_at"], source: right.source },
            );
            return cmp !== 0 ? cmp : left.seq - right.seq;
          })
          .slice(0, maxRows);

  const baseEnvelope: JsonObject = {
    ok: true,
    schema_version: AGENT_EVIDENCE_LOG_SCHEMA_VERSION,
    mode: "thin",
    goal_id: safeGoalId,
    agent_id: safeAgentId,
    todo_id: safeTodoId,
    since: sinceMicros !== null ? rawSince : null,
    event_kinds: Array.from(normalizedKinds).sort(unicodeCompare),
    limit: maxRows,
    matched_count: matchedCount,
    ledger_count: selectedCandidates.length,
    truncated: matchedCount > selectedCandidates.length,
    source_refs: [
      "rollout_event_log.public_safe_view",
      "compact_run_history.public_refs",
    ],
    rollout_event_count: rolloutEventCount,
    run_history_ref_count: runHistoryRefCount,
    boundary: {
      raw_task_text_recorded: false,
      raw_logs_recorded: false,
      raw_trajectory_recorded: false,
      raw_session_transcript_recorded: false,
      credential_values_recorded: false,
      absolute_paths_recorded: false,
      other_agent_event_stream_expanded: false,
    },
  };

  if (selectOnly) {
    const frontierWinners = selectOtherAgentFrontierWinners(
      historyRuns,
      safeGoalId,
      safeAgentId,
      3,
    );
    return {
      ...baseEnvelope,
      selected_ledger: selectedCandidates.map((item) => ({
        source: item.source,
        index: item.index,
      })),
      selected_frontier: frontierWinners.map((winner) => ({
        index: winner.index,
        agent_id: winner.agentId,
      })),
    };
  }

  const ledgerRows = selectedCandidates.map((item) =>
    item.source === "rollout_event_log"
      ? safeRolloutEventRow(rolloutEvents[item.index])
      : safeRunHistoryRow(historyRuns[item.index]),
  );

  return {
    ...baseEnvelope,
    ledger: ledgerRows,
    other_agent_frontier: projectOtherAgentFrontier(
      historyRuns,
      safeGoalId,
      safeAgentId,
      3,
    ),
  };
}

export function buildAgentScopedEvidenceLogsBatch(
  rawParams: JsonObject,
): JsonObject {
  const rawAgentIds = rawParams.agent_ids;
  if (!Array.isArray(rawAgentIds)) {
    throw new EffectRuntimeRequestError("agent_ids must be an array");
  }
  const logsByAgent: JsonObject = {};
  for (const rawAgentId of rawAgentIds) {
    const safeAgentId = nonEmptyString(rawAgentId);
    if (!safeAgentId) {
      throw new EffectRuntimeRequestError("agent_id is required");
    }
    if (Object.prototype.hasOwnProperty.call(logsByAgent, safeAgentId)) {
      continue;
    }
    logsByAgent[safeAgentId] = buildAgentScopedEvidenceLog({
      ...rawParams,
      agent_id: safeAgentId,
    });
  }
  return logsByAgent;
}

export function evaluateAgentEvidenceHistoryPolicy(
  rawRequest: unknown,
): JsonObject {
  const request = requireJsonObject(
    rawRequest,
    "runtime.agent_evidence_history.project params",
  );
  if (
    request.schema_version !== AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      "Agent evidence history policy request schema mismatch",
    );
  }
  const operation = requireStringLiteral(
    request.operation,
    AGENT_EVIDENCE_HISTORY_OPERATIONS,
    "operation",
    "operation must be read_receipt, project_read_receipts, build_evidence_log, or build_evidence_logs_batch",
  );
  if (operation === "read_receipt") {
    const event = requireJsonObject(request.event, "event");
    return {
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA,
      operation,
      receipt: projectEvidenceLogReadReceipt(event),
    };
  }
  if (operation === "project_read_receipts") {
    if (!Array.isArray(request.events)) {
      throw new EffectRuntimeRequestError("events must be an array");
    }
    const rawLimit = request.limit;
    if (typeof rawLimit !== "number" || !Number.isInteger(rawLimit)) {
      throw new EffectRuntimeRequestError("limit must be an integer");
    }
    const events = request.events.map((entry, index) =>
      requireJsonObject(entry, `events[${index}]`),
    );
    return {
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA,
      operation,
      receipts: projectEvidenceLogReadReceipts(events, rawLimit),
    };
  }
  if (operation === "build_evidence_logs_batch") {
    return {
      schema_version: AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA,
      operation,
      logs_by_agent: buildAgentScopedEvidenceLogsBatch(request),
    };
  }
  return {
    schema_version: AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA,
    operation,
    log: buildAgentScopedEvidenceLog(request),
  };
}
