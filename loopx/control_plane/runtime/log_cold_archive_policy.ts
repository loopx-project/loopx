/**
 * Single TypeScript owner for LoopX runtime JSONL cold-archival and
 * active-window truncation (`runs/index.jsonl` and `rollout-event-log.jsonl`).
 *
 * Python callers hold the existing cross-runtime exclusive writer lock
 * (`exclusive_run_index_lock` / `exclusive_cross_runtime_file_lock`) before
 * invoking `executeRuntimeLogColdArchive`. This module owns:
 * - fail-closed file safety (exclusive regular file, no symlink/hardlink),
 * - strict UTF-8 / JSON / trailing-newline validation (zero silent drops),
 * - active-window retention policy, semantic anchor preservation, and
 *   atomic equivalence-group closure,
 * - crash-safe write ordering (immutable segment -> manifest -> active log),
 * - post-write SHA-256 and byte-size readback verification.
 */

import { createHash, randomBytes } from "node:crypto";
import { constants as fsConstants, type Stats } from "node:fs";
import {
  lstat,
  mkdir,
  open,
  readFile,
  rename,
  unlink,
  type FileHandle,
} from "node:fs/promises";
import { basename, dirname, join } from "node:path";

import { stripPythonWhitespace } from "../coordination/python_whitespace.ts";
import type { JsonObject, JsonValue } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { ROLLOUT_EVENT_SCHEMA_VERSION } from "../rollout_receipt_log.ts";
import {
  jsonObject,
  requireBoolean,
  requireInteger,
  requireJsonObject,
  requireNonEmptyString,
  requireStringLiteral,
} from "../runtime_decode.ts";
import {
  isProgressDeliveryOutcome,
  MATERIAL_DELIVERY_OUTCOMES,
} from "../work_items/delivery_outcome.ts";
import { DEFAULT_AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK } from "./run_context_retention_policy.ts";

export const LOG_COLD_ARCHIVE_REQUEST_SCHEMA =
  "runtime_log_cold_archive_request_v0";
export const LOG_COLD_ARCHIVE_RESULT_SCHEMA =
  "runtime_log_cold_archive_result_v0";
export const LOG_COLD_ARCHIVE_MANIFEST_SCHEMA = "log_cold_archive_manifest_v0";
export const LOG_COLD_ARCHIVE_SOURCE_KINDS = [
  "run_index",
  "rollout_event_log",
] as const;
export type LogColdArchiveSourceKind =
  (typeof LOG_COLD_ARCHIVE_SOURCE_KINDS)[number];

const STATUS_NEUTRAL_CLASSIFICATIONS: ReadonlySet<string> = new Set([
  "quota_slot_spent",
  "quota_slot_voided",
  "quota_monitor_poll",
  "promotion_readiness",
  "promotion_readiness_pass",
  "promotion_readiness_blocked",
]);

const REPLAN_NEUTRAL_CLASSIFICATIONS: ReadonlySet<string> = new Set([
  "quota_slot_spent",
  "quota_slot_voided",
  "delivery_completion_spend_accounted_v0",
  "replan_noop",
  "repair_noop",
  "side_effect_free_turn_archived",
]);

const MATERIAL_OUTCOME_SET: ReadonlySet<string> = new Set(
  MATERIAL_DELIVERY_OUTCOMES,
);

const OUTCOME_VISION_CHECKPOINT_TRIGGER_KINDS: ReadonlySet<string> = new Set([
  "autonomous_replan_recorded",
  "material_delivery_outcome",
]);

const STRICT_UTF8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
const NOFOLLOW_FLAG = fsConstants.O_NOFOLLOW ?? 0;
const BARE_SHA256_RE = /^[0-9a-f]{64}$/;
const SAFE_SEGMENT_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,199}\.jsonl$/;

export interface ParsedLogLine {
  readonly lineNumber: number;
  readonly rawBytes: Buffer;
  readonly record: JsonObject;
}

export interface RetainedGroupIds {
  readonly turn_instance_ids: readonly string[];
  readonly replan_obligation_ids: readonly string[];
  readonly run_ids: readonly string[];
}

export interface LogPartitionOutcome {
  readonly retainedIndexes: readonly number[];
  readonly archivedIndexes: readonly number[];
  readonly reasonCounts: Readonly<Record<string, number>>;
  readonly retainedGroupIds: RetainedGroupIds;
}

export interface ArchiveSegmentEntry {
  readonly segment_file: string;
  readonly sha256: string;
  readonly byte_size: number;
  readonly record_count: number;
  readonly min_timestamp: string | null;
  readonly max_timestamp: string | null;
  readonly archived_at: string;
}

function cleanText(value: unknown): string {
  if (typeof value !== "string") return "";
  return stripPythonWhitespace(value);
}

function parseIsoMs(value: unknown): number | null {
  const text = cleanText(value);
  if (!text) return null;
  const parsed = Date.parse(text);
  return Number.isFinite(parsed) ? parsed : null;
}

function requireIsoTimestamp(value: unknown, label: string): {
  iso: string;
  ms: number;
} {
  const iso = requireNonEmptyString(value, label);
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) {
    throw new EffectRuntimeRequestError(
      `${label} must be a valid ISO timestamp`,
      "invalid_timestamp",
    );
  }
  return { iso, ms };
}

function optionalStringSet(value: unknown, label: string): ReadonlySet<string> {
  if (value === undefined || value === null) return new Set();
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an array of strings`);
  }
  const result = new Set<string>();
  for (const item of value) {
    if (typeof item !== "string") {
      throw new EffectRuntimeRequestError(
        `${label} entries must be strings`,
      );
    }
    const trimmed = cleanText(item);
    if (trimmed) result.add(trimmed);
  }
  return result;
}

function runAgentId(run: JsonObject): string {
  const direct = cleanText(run.agent_id);
  if (direct) return direct;
  const checkpoint = jsonObject(run.vision_checkpoint);
  if (checkpoint !== null) {
    const id = cleanText(checkpoint.agent_id);
    if (id) return id;
  }
  const vision = jsonObject(run.agent_vision);
  if (vision !== null) {
    const id = cleanText(vision.agent_id);
    if (id) return id;
  }
  const monitorTarget = jsonObject(run.monitor_target);
  if (monitorTarget !== null) {
    const id = cleanText(monitorTarget.agent_id);
    if (id) return id;
  }
  const monitorEvent = jsonObject(run.monitor_event);
  if (monitorEvent !== null) {
    const nested = jsonObject(monitorEvent.monitor_target);
    if (nested !== null) {
      const id = cleanText(nested.agent_id);
      if (id) return id;
    }
  }
  return "";
}

function runHasRecommendationDecision(run: JsonObject): boolean {
  const resolution = jsonObject(run.recommended_action_resolution);
  if (resolution === null) return false;
  if (resolution.recommended_action_source === "explicit_arg") return true;
  return Boolean(cleanText(resolution.step_revision));
}

function runHasOutcomeVisionCheckpoint(run: JsonObject): boolean {
  const checkpoint = jsonObject(run.vision_checkpoint);
  if (checkpoint === null) return false;
  const triggers = Array.isArray(checkpoint.triggers) ? checkpoint.triggers : [];
  for (const raw of triggers) {
    const trigger = jsonObject(raw);
    if (
      trigger !== null &&
      OUTCOME_VISION_CHECKPOINT_TRIGGER_KINDS.has(cleanText(trigger.kind))
    ) {
      return true;
    }
  }
  return false;
}

function runHasAcceptedAutonomousReplanAck(run: JsonObject): boolean {
  const ack = jsonObject(run.autonomous_replan_ack);
  if (ack === null || ack.recorded !== true) return false;
  const delta = jsonObject(ack.semantic_delta);
  return delta !== null && delta.accepted === true;
}

function runIsEvidenceDelivery(run: JsonObject): boolean {
  if (!isProgressDeliveryOutcome(run.delivery_outcome)) return false;
  const observation = jsonObject(run.progress_observation);
  if (observation === null) return false;
  const todoId = cleanText(run.todo_id);
  const evidenceIds = observation.evidence_ids;
  return Boolean(
    observation.schema_version === "typed_progress_observation_v0" &&
      observation.result_class === "advanced" &&
      todoId &&
      observation.work_item_id === todoId &&
      Array.isArray(evidenceIds) &&
      evidenceIds.length > 0 &&
      evidenceIds.every((ref) => cleanText(ref).length > 0),
  );
}

function runGroupKeys(run: JsonObject): {
  keys: string[];
  turnInstanceId: string;
  replanObligationId: string;
  runId: string;
} {
  const keys: string[] = [];
  const generatedAt = typeof run.generated_at === "string" ? run.generated_at : "";
  const jsonPath = typeof run.json_path === "string" ? run.json_path : "";
  const markdownPath = typeof run.markdown_path === "string" ? run.markdown_path : "";
  if (generatedAt || jsonPath || markdownPath) {
    keys.push(`id:${generatedAt}\u0000${jsonPath}\u0000${markdownPath}`);
  }
  const settlement = jsonObject(run.settlement_identity);
  const turnInstanceId =
    cleanText(run.turn_instance_id) ||
    (settlement ? cleanText(settlement.turn_instance_id) : "");
  if (turnInstanceId) keys.push(`turn:${turnInstanceId}`);

  const ack = jsonObject(run.autonomous_replan_ack);
  const delta = ack ? jsonObject(ack.semantic_delta) : null;
  const replanObligationId =
    cleanText(run.replan_obligation_id) ||
    (settlement ? cleanText(settlement.replan_obligation_id) : "") ||
    (delta ? cleanText(delta.obligation_id) : "");
  if (replanObligationId) keys.push(`replan:${replanObligationId}`);

  const runId = cleanText(run.run_id);
  if (runId) keys.push(`run:${runId}`);

  return { keys, turnInstanceId, replanObligationId, runId };
}

function rolloutGroupKeys(event: JsonObject): {
  keys: string[];
  turnInstanceId: string;
  replanObligationId: string;
  runId: string;
} {
  const keys: string[] = [];
  const eventId = cleanText(event.event_id);
  if (eventId) keys.push(`event:${eventId}`);

  const causality = jsonObject(event.causality);
  const details = jsonObject(event.details);

  const turnInstanceId =
    cleanText(event.turn_instance_id) ||
    (causality ? cleanText(causality.turn_instance_id) : "") ||
    (details ? cleanText(details.turn_instance_id) : "");
  if (turnInstanceId) keys.push(`turn:${turnInstanceId}`);

  const replanObligationId =
    cleanText(event.replan_obligation_id) ||
    (causality
      ? cleanText(causality.replan_obligation_id) ||
        cleanText(causality.decision_id)
      : "") ||
    (details ? cleanText(details.replan_obligation_id) : "");
  if (replanObligationId) keys.push(`replan:${replanObligationId}`);

  const runId =
    cleanText(event.run_id) || (causality ? cleanText(causality.run_id) : "");
  if (runId) keys.push(`run:${runId}`);

  return { keys, turnInstanceId, replanObligationId, runId };
}

function applyAtomicGroupClosure(
  count: number,
  initialRetained: Set<number>,
  rowKeys: readonly (readonly string[])[],
  recordReason: (index: number, reason: string) => void,
): void {
  const keyToRows = new Map<string, number[]>();
  for (let i = 0; i < count; i += 1) {
    for (const key of rowKeys[i]) {
      let bucket = keyToRows.get(key);
      if (bucket === undefined) {
        bucket = [];
        keyToRows.set(key, bucket);
      }
      bucket.push(i);
    }
  }
  const queue = [...initialRetained];
  const visitedKeys = new Set<string>();
  while (queue.length > 0) {
    const index = queue.pop()!;
    for (const key of rowKeys[index]) {
      if (visitedKeys.has(key)) continue;
      visitedKeys.add(key);
      const members = keyToRows.get(key);
      if (!members) continue;
      for (const peer of members) {
        if (!initialRetained.has(peer)) {
          initialRetained.add(peer);
          recordReason(peer, "group_closure");
          queue.push(peer);
        }
      }
    }
  }
}

export function partitionRunIndexRows(
  rows: readonly JsonObject[],
  options: {
    readonly retainAfterMs: number;
    readonly retainMinRecords: number;
    readonly activeTodoIds: ReadonlySet<string>;
  },
): LogPartitionOutcome {
  const retained = new Set<number>();
  const primaryReasons = new Map<number, string>();
  const mark = (index: number, reason: string): void => {
    retained.add(index);
    if (!primaryReasons.has(index)) {
      primaryReasons.set(index, reason);
    }
  };

  const count = rows.length;
  const tailStart = Math.max(0, count - options.retainMinRecords);

  // Forward pass: time window, unparseable timestamps, recent tail, active todos.
  for (let i = 0; i < count; i += 1) {
    const row = rows[i];
    const ts = parseIsoMs(row.generated_at);
    if (ts === null) {
      mark(i, "undated_row");
    } else if (ts >= options.retainAfterMs) {
      mark(i, "active_window");
    }
    if (i >= tailStart) {
      mark(i, "min_tail");
    }
    const todoId = cleanText(row.todo_id);
    if (todoId && options.activeTodoIds.has(todoId)) {
      mark(i, "active_todo");
    }
  }

  // Chronological newest-first order (matching history.py: stable sort + reverse).
  const newestFirst = rows.map((row, index) => ({
    index,
    ts: parseIsoMs(row.generated_at) ?? Number.NEGATIVE_INFINITY,
  }));
  newestFirst.sort((a, b) => {
    if (a.ts !== b.ts) return b.ts - a.ts;
    return b.index - a.index;
  });

  let sawStatusRun = false;
  let sawHumanReward = false;
  let sawOperatorGate = false;

  const sawAgentSlot = new Set<string>();
  const periodicCountByAgent = new Map<string, number>();
  const sawAgentTodo = new Set<string>();
  const sawMonitorTarget = new Set<string>();

  for (const { index } of newestFirst) {
    const row = rows[index];
    const classification = cleanText(row.classification);
    const progressScope = cleanText(row.progress_scope);

    if (
      !sawStatusRun &&
      !STATUS_NEUTRAL_CLASSIFICATIONS.has(classification) &&
      progressScope !== "agent_lane"
    ) {
      sawStatusRun = true;
      mark(index, "semantic_anchor");
    }
    if (!sawHumanReward && jsonObject(row.human_reward) !== null) {
      sawHumanReward = true;
      mark(index, "semantic_anchor");
    }
    if (!sawOperatorGate && jsonObject(row.operator_gate) !== null) {
      sawOperatorGate = true;
      mark(index, "semantic_anchor");
    }

    const agentId = runAgentId(row);
    if (!agentId) continue;

    const markSlot = (slot: string): void => {
      const slotKey = `${agentId}\u0000${slot}`;
      if (!sawAgentSlot.has(slotKey)) {
        sawAgentSlot.add(slotKey);
        mark(index, "semantic_anchor");
      }
    };

    if (runHasRecommendationDecision(row)) markSlot("lane_step");
    if (jsonObject(row.vision_checkpoint) !== null) markSlot("vision_checkpoint");
    if (jsonObject(row.agent_vision) !== null) markSlot("agent_vision");
    if (runHasOutcomeVisionCheckpoint(row)) markSlot("outcome_checkpoint");
    if (runHasAcceptedAutonomousReplanAck(row)) markSlot("replan_ack");
    if (jsonObject(row.replan_ack_feedback) !== null) markSlot("replan_feedback");
    if (
      typeof row.delivery_outcome === "string" &&
      MATERIAL_OUTCOME_SET.has(row.delivery_outcome)
    ) {
      markSlot("material_milestone");
    }
    if (runIsEvidenceDelivery(row)) markSlot("evidence_delivery");

    if (!REPLAN_NEUTRAL_CLASSIFICATIONS.has(classification)) {
      const seenCount = periodicCountByAgent.get(agentId) ?? 0;
      if (seenCount < DEFAULT_AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK) {
        periodicCountByAgent.set(agentId, seenCount + 1);
        mark(index, "replan_lookback");
      }
    }

    const todoId = cleanText(row.todo_id);
    if (
      todoId &&
      !classification.startsWith("quota_slot_") &&
      !classification.startsWith("quota_scheduler_")
    ) {
      const todoKey = `${agentId}\u0000${todoId}`;
      if (!sawAgentTodo.has(todoKey)) {
        sawAgentTodo.add(todoKey);
        // Retain newest non-quota row per (agent, todo) so blocked_retry
        // presence or superseding progress is preserved identically.
        if ("blocked_retry" in row) {
          mark(index, "blocked_retry_anchor");
        }
      }
    }

    if (classification === "quota_monitor_poll") {
      const monitorTarget = jsonObject(row.monitor_target);
      const targetKey =
        cleanText(row.target_key) ||
        (monitorTarget ? cleanText(monitorTarget.target_id) : "") ||
        todoId ||
        "*";
      const monitorKey = `${agentId}\u0000${targetKey}`;
      if (!sawMonitorTarget.has(monitorKey)) {
        sawMonitorTarget.add(monitorKey);
        mark(index, "monitor_poll_anchor");
      }
    }
  }

  // Ensure no retained older row carrying `blocked_retry` can resurrect after
  // archival if a newer non-quota row for the same (agent, todo) superseded it.
  const newestNonQuotaByAgentTodo = new Map<string, number>();
  for (const { index } of newestFirst) {
    const row = rows[index];
    const agentId = runAgentId(row);
    const todoId = cleanText(row.todo_id);
    const classification = cleanText(row.classification);
    if (
      !agentId ||
      !todoId ||
      classification.startsWith("quota_slot_") ||
      classification.startsWith("quota_scheduler_")
    ) {
      continue;
    }
    const key = `${agentId}\u0000${todoId}`;
    const newestIdx = newestNonQuotaByAgentTodo.get(key);
    if (newestIdx === undefined) {
      newestNonQuotaByAgentTodo.set(key, index);
    } else if (retained.has(index) && "blocked_retry" in row) {
      mark(newestIdx, "blocked_retry_superseder");
    }
  }

  // Atomic equivalence-group closure.
  const extracted = rows.map(runGroupKeys);
  applyAtomicGroupClosure(
    count,
    retained,
    extracted.map((item) => item.keys),
    mark,
  );

  const retainedIndexes: number[] = [];
  const archivedIndexes: number[] = [];
  const turnInstanceIds = new Set<string>();
  const replanObligationIds = new Set<string>();
  const runIds = new Set<string>();

  for (let i = 0; i < count; i += 1) {
    if (retained.has(i)) {
      retainedIndexes.push(i);
      const group = extracted[i];
      if (group.turnInstanceId) turnInstanceIds.add(group.turnInstanceId);
      if (group.replanObligationId) {
        replanObligationIds.add(group.replanObligationId);
      }
      if (group.runId) runIds.add(group.runId);
    } else {
      archivedIndexes.push(i);
    }
  }

  const reasonCounts: Record<string, number> = {};
  for (const reason of primaryReasons.values()) {
    reasonCounts[reason] = (reasonCounts[reason] ?? 0) + 1;
  }

  return {
    retainedIndexes,
    archivedIndexes,
    reasonCounts,
    retainedGroupIds: {
      turn_instance_ids: [...turnInstanceIds].sort(),
      replan_obligation_ids: [...replanObligationIds].sort(),
      run_ids: [...runIds].sort(),
    },
  };
}

export function partitionRolloutEventRows(
  rows: readonly JsonObject[],
  options: {
    readonly retainAfterMs: number;
    readonly retainMinRecords: number;
    readonly activeTodoIds: ReadonlySet<string>;
    readonly requiredTurnInstanceIds: ReadonlySet<string>;
    readonly requiredReplanObligationIds: ReadonlySet<string>;
    readonly requiredRunIds: ReadonlySet<string>;
  },
): LogPartitionOutcome {
  const retained = new Set<number>();
  const primaryReasons = new Map<number, string>();
  const mark = (index: number, reason: string): void => {
    retained.add(index);
    if (!primaryReasons.has(index)) {
      primaryReasons.set(index, reason);
    }
  };

  const count = rows.length;
  const tailStart = Math.max(0, count - options.retainMinRecords);
  const extracted = rows.map(rolloutGroupKeys);

  for (let i = 0; i < count; i += 1) {
    const row = rows[i];
    const ts = parseIsoMs(row.recorded_at);
    if (ts === null) {
      mark(i, "undated_row");
    } else if (ts >= options.retainAfterMs) {
      mark(i, "active_window");
    }
    if (i >= tailStart) {
      mark(i, "min_tail");
    }
    const todoId = cleanText(row.todo_id);
    if (todoId && options.activeTodoIds.has(todoId)) {
      mark(i, "active_todo");
    }
    const group = extracted[i];
    if (
      (group.turnInstanceId &&
        options.requiredTurnInstanceIds.has(group.turnInstanceId)) ||
      (group.replanObligationId &&
        options.requiredReplanObligationIds.has(group.replanObligationId)) ||
      (group.runId && options.requiredRunIds.has(group.runId))
    ) {
      mark(i, "cross_log_reference");
    }
  }

  // Retain newest event per event_kind and per (event_kind, agent_id).
  const sawKind = new Set<string>();
  const sawKindAgent = new Set<string>();
  for (let i = count - 1; i >= 0; i -= 1) {
    const row = rows[i];
    const kind = cleanText(row.event_kind);
    if (!kind) continue;
    if (!sawKind.has(kind)) {
      sawKind.add(kind);
      mark(i, "latest_kind_anchor");
    }
    const agentId = cleanText(row.agent_id);
    if (agentId) {
      const ka = `${kind}\u0000${agentId}`;
      if (!sawKindAgent.has(ka)) {
        sawKindAgent.add(ka);
        mark(i, "latest_kind_anchor");
      }
    }
  }

  applyAtomicGroupClosure(
    count,
    retained,
    extracted.map((item) => item.keys),
    mark,
  );

  const retainedIndexes: number[] = [];
  const archivedIndexes: number[] = [];
  const turnInstanceIds = new Set<string>();
  const replanObligationIds = new Set<string>();
  const runIds = new Set<string>();

  for (let i = 0; i < count; i += 1) {
    if (retained.has(i)) {
      retainedIndexes.push(i);
      const group = extracted[i];
      if (group.turnInstanceId) turnInstanceIds.add(group.turnInstanceId);
      if (group.replanObligationId) {
        replanObligationIds.add(group.replanObligationId);
      }
      if (group.runId) runIds.add(group.runId);
    } else {
      archivedIndexes.push(i);
    }
  }

  const reasonCounts: Record<string, number> = {};
  for (const reason of primaryReasons.values()) {
    reasonCounts[reason] = (reasonCounts[reason] ?? 0) + 1;
  }

  return {
    retainedIndexes,
    archivedIndexes,
    reasonCounts,
    retainedGroupIds: {
      turn_instance_ids: [...turnInstanceIds].sort(),
      replan_obligation_ids: [...replanObligationIds].sort(),
      run_ids: [...runIds].sort(),
    },
  };
}

function sha256Hex(bytes: Buffer): string {
  return createHash("sha256").update(bytes).digest("hex");
}

function assertExclusiveRegularStat(info: Stats, label: string): void {
  if (info.isSymbolicLink()) {
    throw new EffectRuntimeRequestError(
      `${label} must not be a symlink`,
      "unsafe_archive_target",
    );
  }
  if (!info.isFile()) {
    throw new EffectRuntimeRequestError(
      `${label} must be a regular file`,
      "unsafe_archive_target",
    );
  }
  if (info.nlink !== 1) {
    throw new EffectRuntimeRequestError(
      `${label} must be an exclusive regular file (nlink=1)`,
      "unsafe_archive_target",
    );
  }
}

async function readExclusiveRegularFile(
  filePath: string,
  label: string,
): Promise<{ bytes: Buffer; stat: Stats } | null> {
  let preStat: Stats;
  try {
    preStat = await lstat(filePath);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      return null;
    }
    throw error;
  }
  assertExclusiveRegularStat(preStat, label);

  let handle: FileHandle;
  try {
    handle = await open(filePath, fsConstants.O_RDONLY | NOFOLLOW_FLAG);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ELOOP") {
      throw new EffectRuntimeRequestError(
        `${label} must not be a symlink`,
        "unsafe_archive_target",
      );
    }
    throw error;
  }
  try {
    const opened = await handle.stat();
    if (
      !opened.isFile() ||
      opened.nlink !== 1 ||
      opened.dev !== preStat.dev ||
      opened.ino !== preStat.ino
    ) {
      throw new EffectRuntimeRequestError(
        `${label} changed identity during open`,
        "unsafe_archive_target",
      );
    }
    const bytes = await handle.readFile();
    return { bytes, stat: opened };
  } finally {
    await handle.close();
  }
}

async function ensureSafeArchiveDirectory(
  archiveDir: string,
  createIfMissing: boolean,
): Promise<boolean> {
  try {
    const info = await lstat(archiveDir);
    if (info.isSymbolicLink() || !info.isDirectory()) {
      throw new EffectRuntimeRequestError(
        "archive directory must be a real directory, not a symlink",
        "unsafe_archive_target",
      );
    }
    return true;
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "ENOENT") {
      throw error;
    }
    if (!createIfMissing) return false;
    await mkdir(archiveDir, { recursive: true, mode: 0o700 });
    const created = await lstat(archiveDir);
    if (created.isSymbolicLink() || !created.isDirectory()) {
      throw new EffectRuntimeRequestError(
        "archive directory must be a real directory, not a symlink",
        "unsafe_archive_target",
      );
    }
    return true;
  }
}

async function fsyncDirectory(dirPath: string): Promise<void> {
  if (process.platform === "win32") return;
  const dirFlag = fsConstants.O_DIRECTORY ?? 0;
  let handle: FileHandle | undefined;
  try {
    handle = await open(dirPath, fsConstants.O_RDONLY | dirFlag);
    await handle.sync();
  } finally {
    if (handle !== undefined) await handle.close();
  }
}

async function writeExclusiveFileAtomic(
  destPath: string,
  payload: Buffer,
  options: {
    readonly expectedExistingStat?: Stats | null;
    readonly mustNotExist?: boolean;
  } = {},
): Promise<void> {
  const dir = dirname(destPath);
  const base = basename(destPath);

  if (options.mustNotExist) {
    const handle = await open(
      destPath,
      fsConstants.O_CREAT |
        fsConstants.O_EXCL |
        fsConstants.O_WRONLY |
        NOFOLLOW_FLAG,
      0o600,
    );
    try {
      await handle.writeFile(payload);
      await handle.sync();
    } finally {
      await handle.close();
    }
    await fsyncDirectory(dir);
    return;
  }

  const tmpName = `.${base}.${process.pid}.${randomBytes(6).toString("hex")}.tmp`;
  const tmpPath = join(dir, tmpName);
  const handle = await open(
    tmpPath,
    fsConstants.O_CREAT |
      fsConstants.O_EXCL |
      fsConstants.O_WRONLY |
      NOFOLLOW_FLAG,
    0o600,
  );
  try {
    await handle.writeFile(payload);
    await handle.sync();
  } catch (error) {
    await handle.close().catch(() => undefined);
    await unlink(tmpPath).catch(() => undefined);
    throw error;
  }
  await handle.close();

  try {
    if (options.expectedExistingStat) {
      const current = await lstat(destPath);
      assertExclusiveRegularStat(current, "active log target");
      if (
        current.dev !== options.expectedExistingStat.dev ||
        current.ino !== options.expectedExistingStat.ino
      ) {
        throw new EffectRuntimeRequestError(
          "active log target changed identity before atomic replacement",
          "unsafe_archive_target",
        );
      }
    }
    await rename(tmpPath, destPath);
    await fsyncDirectory(dir);
  } catch (error) {
    await unlink(tmpPath).catch(() => undefined);
    throw error;
  }
}

function parseStrictJsonlLines(
  bytes: Buffer,
  sourceKind: LogColdArchiveSourceKind,
): ParsedLogLine[] {
  if (bytes.length === 0) return [];
  if (bytes[bytes.length - 1] !== 0x0a) {
    throw new EffectRuntimeRequestError(
      `active ${sourceKind} ends with an unterminated line; refusing cold archival`,
      "unterminated_active_log_line",
    );
  }

  const lines: ParsedLogLine[] = [];
  let offset = 0;
  let lineNumber = 0;
  while (offset < bytes.length) {
    const nl = bytes.indexOf(0x0a, offset);
    if (nl < 0) {
      throw new EffectRuntimeRequestError(
        `active ${sourceKind} ends with an unterminated line; refusing cold archival`,
        "unterminated_active_log_line",
      );
    }
    lineNumber += 1;
    const rawLine = bytes.subarray(offset, nl);
    offset = nl + 1;

    let decoded: string;
    try {
      decoded = STRICT_UTF8.decode(rawLine);
    } catch {
      throw new EffectRuntimeRequestError(
        `active ${sourceKind} line ${lineNumber} contains invalid UTF-8; refusing cold archival`,
        "corrupt_active_log",
      );
    }
    if (!decoded.trim()) continue;

    let parsed: unknown;
    try {
      parsed = JSON.parse(decoded);
    } catch {
      throw new EffectRuntimeRequestError(
        `active ${sourceKind} line ${lineNumber} is not valid JSON; refusing cold archival`,
        "corrupt_active_log",
      );
    }
    const record = jsonObject(parsed);
    if (record === null) {
      throw new EffectRuntimeRequestError(
        `active ${sourceKind} line ${lineNumber} must be a JSON object`,
        "corrupt_active_log",
      );
    }
    if (
      sourceKind === "rollout_event_log" &&
      record.schema_version !== ROLLOUT_EVENT_SCHEMA_VERSION
    ) {
      throw new EffectRuntimeRequestError(
        `active ${sourceKind} line ${lineNumber} has unsupported schema_version`,
        "corrupt_active_log",
      );
    }
    lines.push({ lineNumber, rawBytes: rawLine, record });
  }
  return lines;
}

function validateManifestEntry(raw: unknown, index: number): ArchiveSegmentEntry {
  const entry = requireJsonObject(raw, `manifest.segments[${index}]`);
  const segmentFile = requireNonEmptyString(
    entry.segment_file,
    `manifest.segments[${index}].segment_file`,
  );
  if (!SAFE_SEGMENT_NAME_RE.test(segmentFile)) {
    throw new EffectRuntimeRequestError(
      `manifest.segments[${index}].segment_file is invalid`,
      "corrupt_archive_manifest",
    );
  }
  const sha256 = requireNonEmptyString(
    entry.sha256,
    `manifest.segments[${index}].sha256`,
  );
  if (!BARE_SHA256_RE.test(sha256)) {
    throw new EffectRuntimeRequestError(
      `manifest.segments[${index}].sha256 is invalid`,
      "corrupt_archive_manifest",
    );
  }
  const byteSize = requireInteger(
    entry.byte_size,
    `manifest.segments[${index}].byte_size`,
  );
  if (byteSize < 1) {
    throw new EffectRuntimeRequestError(
      `manifest.segments[${index}].byte_size must be positive`,
      "corrupt_archive_manifest",
    );
  }
  const recordCount = requireInteger(
    entry.record_count,
    `manifest.segments[${index}].record_count`,
  );
  if (recordCount < 1) {
    throw new EffectRuntimeRequestError(
      `manifest.segments[${index}].record_count must be positive`,
      "corrupt_archive_manifest",
    );
  }
  const archivedAt = requireNonEmptyString(
    entry.archived_at,
    `manifest.segments[${index}].archived_at`,
  );
  const minTs =
    entry.min_timestamp === null || entry.min_timestamp === undefined
      ? null
      : requireNonEmptyString(
          entry.min_timestamp,
          `manifest.segments[${index}].min_timestamp`,
        );
  const maxTs =
    entry.max_timestamp === null || entry.max_timestamp === undefined
      ? null
      : requireNonEmptyString(
          entry.max_timestamp,
          `manifest.segments[${index}].max_timestamp`,
        );
  return {
    segment_file: segmentFile,
    sha256,
    byte_size: byteSize,
    record_count: recordCount,
    min_timestamp: minTs,
    max_timestamp: maxTs,
    archived_at: archivedAt,
  };
}

async function readExistingManifestSegments(
  manifestPath: string,
  expectedSourceKind: LogColdArchiveSourceKind,
): Promise<ArchiveSegmentEntry[]> {
  const loaded = await readExclusiveRegularFile(
    manifestPath,
    "archive manifest",
  );
  if (loaded === null) return [];
  let parsed: unknown;
  try {
    parsed = JSON.parse(STRICT_UTF8.decode(loaded.bytes));
  } catch {
    throw new EffectRuntimeRequestError(
      "archive manifest is not valid UTF-8 JSON",
      "corrupt_archive_manifest",
    );
  }
  const obj = jsonObject(parsed);
  if (obj === null) {
    throw new EffectRuntimeRequestError(
      "archive manifest must be a JSON object",
      "corrupt_archive_manifest",
    );
  }
  if (obj.schema_version !== LOG_COLD_ARCHIVE_MANIFEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "archive manifest has unsupported schema_version",
      "corrupt_archive_manifest",
    );
  }
  if (obj.source_kind !== expectedSourceKind) {
    throw new EffectRuntimeRequestError(
      "archive manifest source_kind does not match target log",
      "corrupt_archive_manifest",
    );
  }
  if (!Array.isArray(obj.segments)) {
    throw new EffectRuntimeRequestError(
      "archive manifest segments must be an array",
      "corrupt_archive_manifest",
    );
  }
  return obj.segments.map((item, index) => validateManifestEntry(item, index));
}

function concatJsonlLines(lines: readonly ParsedLogLine[]): Buffer {
  if (lines.length === 0) return Buffer.alloc(0);
  const chunks: Buffer[] = [];
  const nl = Buffer.from([0x0a]);
  for (const line of lines) {
    chunks.push(line.rawBytes, nl);
  }
  return Buffer.concat(chunks);
}

function timestampBounds(
  lines: readonly ParsedLogLine[],
  field: "generated_at" | "recorded_at",
): { min: string | null; max: string | null } {
  let minMs = Number.POSITIVE_INFINITY;
  let maxMs = Number.NEGATIVE_INFINITY;
  let minIso: string | null = null;
  let maxIso: string | null = null;
  for (const line of lines) {
    const raw = cleanText(line.record[field]);
    const ms = parseIsoMs(raw);
    if (ms === null) continue;
    if (ms < minMs) {
      minMs = ms;
      minIso = raw;
    }
    if (ms > maxMs) {
      maxMs = ms;
      maxIso = raw;
    }
  }
  return { min: minIso, max: maxIso };
}

function compactStampUtc(iso: string): string {
  const date = new Date(Date.parse(iso));
  const pad = (n: number): string => String(n).padStart(2, "0");
  return (
    `${date.getUTCFullYear()}${pad(date.getUTCMonth() + 1)}${pad(date.getUTCDate())}` +
    `T${pad(date.getUTCHours())}${pad(date.getUTCMinutes())}${pad(date.getUTCSeconds())}Z`
  );
}

export async function executeRuntimeLogColdArchive(
  params: JsonObject,
): Promise<JsonObject> {
  const request = requireJsonObject(params, "runtime.log_cold_archive.execute");
  if (request.schema_version !== LOG_COLD_ARCHIVE_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `unsupported schema_version for runtime.log_cold_archive.execute`,
      "invalid_schema",
    );
  }
  const sourceKind = requireStringLiteral(
    request.source_kind,
    LOG_COLD_ARCHIVE_SOURCE_KINDS,
    "source_kind",
  );
  const targetPath = requireNonEmptyString(request.target_path, "target_path");
  const archiveDir = requireNonEmptyString(request.archive_dir, "archive_dir");
  const retainAfter = requireIsoTimestamp(
    request.retain_after_iso,
    "retain_after_iso",
  );
  const nowStamp =
    request.now_iso === undefined || request.now_iso === null
      ? { iso: new Date().toISOString(), ms: Date.now() }
      : requireIsoTimestamp(request.now_iso, "now_iso");
  const retainMinRecords = requireInteger(
    request.retain_min_records,
    "retain_min_records",
  );
  if (retainMinRecords < 0) {
    throw new EffectRuntimeRequestError(
      "retain_min_records must be non-negative",
      "invalid_retain_min_records",
    );
  }
  const execute = requireBoolean(request.execute, "execute");
  const activeTodoIds = optionalStringSet(
    request.active_todo_ids,
    "active_todo_ids",
  );
  const requiredTurnInstanceIds = optionalStringSet(
    request.required_turn_instance_ids,
    "required_turn_instance_ids",
  );
  const requiredReplanObligationIds = optionalStringSet(
    request.required_replan_obligation_ids,
    "required_replan_obligation_ids",
  );
  const requiredRunIds = optionalStringSet(
    request.required_run_ids,
    "required_run_ids",
  );

  // Always validate archive_dir & existing manifest fail-closed, even on dry-run.
  const archiveDirExists = await ensureSafeArchiveDirectory(archiveDir, false);
  const manifestPath = join(archiveDir, "manifest.json");
  const existingSegments = archiveDirExists
    ? await readExistingManifestSegments(manifestPath, sourceKind)
    : [];

  const loaded = await readExclusiveRegularFile(
    targetPath,
    `active ${sourceKind}`,
  );
  if (loaded === null) {
    return {
      schema_version: LOG_COLD_ARCHIVE_RESULT_SCHEMA,
      source_kind: sourceKind,
      source_exists: false,
      dry_run: !execute,
      executed: false,
      archived: false,
      verified_readback: false,
      total_record_count: 0,
      archived_record_count: 0,
      retained_record_count: 0,
      before_bytes: 0,
      after_bytes: 0,
      archived_bytes: 0,
      retain_after_iso: retainAfter.iso,
      retain_min_records: retainMinRecords,
      existing_segment_count: existingSegments.length,
      segment: null,
      retention_reasons: {},
      retained_group_ids: {
        turn_instance_ids: [],
        replan_obligation_ids: [],
        run_ids: [],
      },
    };
  }

  const parsedLines = parseStrictJsonlLines(loaded.bytes, sourceKind);
  const records = parsedLines.map((item) => item.record);
  const partition =
    sourceKind === "run_index"
      ? partitionRunIndexRows(records, {
          retainAfterMs: retainAfter.ms,
          retainMinRecords,
          activeTodoIds,
        })
      : partitionRolloutEventRows(records, {
          retainAfterMs: retainAfter.ms,
          retainMinRecords,
          activeTodoIds,
          requiredTurnInstanceIds,
          requiredReplanObligationIds,
          requiredRunIds,
        });

  const archivedLines = partition.archivedIndexes.map((i) => parsedLines[i]);
  const retainedLines = partition.retainedIndexes.map((i) => parsedLines[i]);
  const archivedBytes = concatJsonlLines(archivedLines);
  const retainedBytes = concatJsonlLines(retainedLines);

  const tsField = sourceKind === "run_index" ? "generated_at" : "recorded_at";
  const bounds = timestampBounds(archivedLines, tsField);
  const archiveSha256 =
    archivedLines.length > 0 ? sha256Hex(archivedBytes) : null;

  let writtenSegment: ArchiveSegmentEntry | null = null;
  let verifiedReadback = false;

  if (execute && archivedLines.length > 0 && archiveSha256 !== null) {
    await ensureSafeArchiveDirectory(archiveDir, true);
    const prefix = sourceKind === "run_index" ? "index" : "rollout";
    const stamp = compactStampUtc(nowStamp.iso);
    let segmentFile = `${prefix}-${stamp}-${archiveSha256.slice(0, 12)}.jsonl`;
    let segmentPath = join(archiveDir, segmentFile);

    // Crash-safe write ordering:
    // 1. Write immutable archive segment (never clobber an existing different file).
    let needWriteSegment = true;
    const existingSegmentFile = await readExclusiveRegularFile(
      segmentPath,
      "cold archive segment",
    );
    if (existingSegmentFile !== null) {
      if (sha256Hex(existingSegmentFile.bytes) === archiveSha256) {
        needWriteSegment = false;
      } else {
        segmentFile = `${prefix}-${stamp}-${archiveSha256.slice(0, 12)}-${randomBytes(3).toString("hex")}.jsonl`;
        segmentPath = join(archiveDir, segmentFile);
      }
    }
    if (needWriteSegment) {
      await writeExclusiveFileAtomic(segmentPath, archivedBytes, {
        mustNotExist: true,
      });
    }

    const segmentEntry: ArchiveSegmentEntry = {
      segment_file: segmentFile,
      sha256: archiveSha256,
      byte_size: archivedBytes.length,
      record_count: archivedLines.length,
      min_timestamp: bounds.min,
      max_timestamp: bounds.max,
      archived_at: nowStamp.iso,
    };

    // 2. Atomically update manifest.json BEFORE truncating the active log.
    const nextSegments = existingSegments.some(
      (item) =>
        item.segment_file === segmentEntry.segment_file &&
        item.sha256 === segmentEntry.sha256,
    )
      ? existingSegments
      : [...existingSegments, segmentEntry];
    const manifestPayload: JsonObject = {
      schema_version: LOG_COLD_ARCHIVE_MANIFEST_SCHEMA,
      source_kind: sourceKind,
      updated_at: nowStamp.iso,
      segments: nextSegments.map(
        (entry): JsonObject => ({
          segment_file: entry.segment_file,
          sha256: entry.sha256,
          byte_size: entry.byte_size,
          record_count: entry.record_count,
          min_timestamp: entry.min_timestamp,
          max_timestamp: entry.max_timestamp,
          archived_at: entry.archived_at,
        }),
      ),
    };
    const manifestBytes = Buffer.from(
      `${JSON.stringify(manifestPayload, null, 2)}\n`,
      "utf-8",
    );
    await writeExclusiveFileAtomic(manifestPath, manifestBytes);

    // 3. Atomically replace the active log with the bounded retained set.
    await writeExclusiveFileAtomic(targetPath, retainedBytes, {
      expectedExistingStat: loaded.stat,
    });

    // 4. Verified readback of written segment digest + active log byte size.
    const segmentReadback = await readFile(segmentPath);
    if (
      segmentReadback.length !== archivedBytes.length ||
      sha256Hex(segmentReadback) !== archiveSha256
    ) {
      throw new EffectRuntimeRequestError(
        "cold archive segment readback digest mismatch",
        "archive_readback_failed",
      );
    }
    const activeReadback = await lstat(targetPath);
    assertExclusiveRegularStat(activeReadback, `active ${sourceKind}`);
    if (activeReadback.size !== retainedBytes.length) {
      throw new EffectRuntimeRequestError(
        "active log readback byte size mismatch after truncation",
        "archive_readback_failed",
      );
    }
    writtenSegment = segmentEntry;
    verifiedReadback = true;
  }

  return {
    schema_version: LOG_COLD_ARCHIVE_RESULT_SCHEMA,
    source_kind: sourceKind,
    source_exists: true,
    dry_run: !execute,
    executed: execute && archivedLines.length > 0,
    archived: writtenSegment !== null,
    verified_readback: verifiedReadback,
    total_record_count: parsedLines.length,
    archived_record_count: archivedLines.length,
    retained_record_count: retainedLines.length,
    before_bytes: loaded.bytes.length,
    after_bytes:
      execute && archivedLines.length > 0
        ? retainedBytes.length
        : loaded.bytes.length,
    projected_after_bytes: retainedBytes.length,
    archived_bytes: archivedBytes.length,
    retain_after_iso: retainAfter.iso,
    retain_min_records: retainMinRecords,
    existing_segment_count: existingSegments.length,
    total_segment_count:
      writtenSegment !== null
        ? existingSegments.length +
          (existingSegments.some(
            (item) =>
              item.segment_file === writtenSegment.segment_file &&
              item.sha256 === writtenSegment.sha256,
          )
            ? 0
            : 1)
        : existingSegments.length,
    segment:
      writtenSegment !== null
        ? {
            segment_file: writtenSegment.segment_file,
            sha256: writtenSegment.sha256,
            byte_size: writtenSegment.byte_size,
            record_count: writtenSegment.record_count,
            min_timestamp: writtenSegment.min_timestamp,
            max_timestamp: writtenSegment.max_timestamp,
            archived_at: writtenSegment.archived_at,
          }
        : archivedLines.length > 0
          ? {
              segment_file: null,
              sha256: archiveSha256,
              byte_size: archivedBytes.length,
              record_count: archivedLines.length,
              min_timestamp: bounds.min,
              max_timestamp: bounds.max,
              archived_at: null,
            }
          : null,
    retention_reasons: partition.reasonCounts as unknown as JsonValue,
    retained_group_ids: {
      turn_instance_ids: [...partition.retainedGroupIds.turn_instance_ids],
      replan_obligation_ids: [
        ...partition.retainedGroupIds.replan_obligation_ids,
      ],
      run_ids: [...partition.retainedGroupIds.run_ids],
    },
  };
}
