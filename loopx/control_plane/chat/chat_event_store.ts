import { closeSync, readSync } from "node:fs";
import { lstat } from "node:fs/promises";
import { join } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { requireNonEmptyString } from "../runtime_decode.ts";
import {
  MAX_COMPACTED_STEP_OUTCOMES,
  REPLAY_ONLY_EVENT_KINDS,
  TERMINAL_EVENT_KINDS,
  TERMINAL_TURN_STATES,
  appendEventsUnderLock,
  appendJsonlRows,
  applySourceNumberTokens,
  assertContainedNonSymlink,
  atomicWriteChatJson,
  chatStorePaths,
  collectOutputNumberTokens,
  eventPath,
  fileRevisionToJson,
  formatFileRevision,
  isRecord,
  jsonDeepEqualWithNumbers,
  listDirEntriesSafe,
  maintenancePath,
  openRegularNoFollow,
  openRegularNoFollowSync,
  parseHeldLocks,
  parseInstantMs,
  readChatJsonParsed,
  readEventRevision,
  readJsonlParsed,
  replaceJsonlRows,
  throwChatValueError,
  turnPath,
  STREAM_WRITE_LOCK_MS,
  withChatLocks,
  type ChatStorePaths,
  type FileRevision,
} from "./chat_store_io.ts";

const STEP_KINDS = new Set(["reasoning", "command", "tool", "search", "file_change"]);
const STEP_STATES = new Set(["completed", "failed"]);
const STEP_ID_RE = /^[A-Za-z0-9._:-]{1,120}$/;

const SECRET_ID_PATTERNS: readonly RegExp[] = [
  /\bauthorization\s*:\s*(?:bearer\s+|basic\s+)?[^\s'";&|]+/i,
  /\b(?:sk|ghp|gho|ghs|github_pat|xox[abp])[-_][A-Za-z0-9_-]{12,}/i,
  /\bgh[pousr]_[a-z0-9]{16,}\b/i,
  /\bgithub_pat_[a-z0-9_]{20,}/i,
  /\b(?:akia|asia)[a-z0-9]{16}\b/i,
  /\bxox[baprs]-[a-z0-9-]{10,}/i,
  /\baiza[a-z0-9_-]{20,}/i,
  /\b(?:sk|rk)_(?:live|test)_[a-z0-9]{12,}/i,
  /\bsk-(?:proj|svcacct|admin)-[a-z0-9_-]{20,}/i,
  /\bsk-ant-[a-z0-9_-]{20,}/i,
  /\bnpm_[a-z0-9]{20,}/i,
  /\bpypi-[a-z0-9_-]{20,}/i,
  /\beyj[a-z0-9_-]{10,}\.[a-z0-9_-]{10,}\.[a-z0-9_-]{10,}\b/i,
];

function isSecretLikeStepId(itemId: string): boolean {
  return SECRET_ID_PATTERNS.some((pattern) => pattern.test(itemId));
}

export function terminalStepOutcome(step: unknown): JsonObject | null {
  if (!isRecord(step)) return null;
  const kind = step.kind;
  const state = step.state;
  const itemId = step.id;
  if (
    typeof kind !== "string" ||
    !STEP_KINDS.has(kind) ||
    typeof state !== "string" ||
    !STEP_STATES.has(state) ||
    typeof itemId !== "string" ||
    !STEP_ID_RE.test(itemId) ||
    isSecretLikeStepId(itemId)
  ) {
    return null;
  }
  const outcome: JsonObject = { id: itemId, kind, state };
  const code = step.exit_code;
  if (
    typeof code === "number" &&
    Number.isInteger(code) &&
    code >= -(2 ** 31) &&
    code < 2 ** 31
  ) {
    outcome.exit_code = code;
  }
  return outcome;
}

export function preserveNativePreparation(turn: JsonObject): boolean {
  if (turn.delta_count) return false;
  const request = turn.loopx_request;
  if (
    turn.status === "failed" &&
    turn.origin === "native_loopx" &&
    (turn.response === null || turn.response === undefined) &&
    !turn.upstream_turn_id &&
    isRecord(request) &&
    request.work_kind === "monitor"
  ) {
    return true;
  }
  const response = turn.response;
  const native = isRecord(response) ? response.native_loopx : null;
  if (!isRecord(native) || native.ok !== false) return false;
  return !turn.upstream_turn_id || native.error_code === "input_too_large";
}

export function compactedEventRows(
  rows: readonly JsonObject[],
  replayOnly: ReadonlySet<string> = REPLAY_ONLY_EVENT_KINDS,
  terminal: ReadonlySet<string> = TERMINAL_EVENT_KINDS,
): JsonObject[] {
  const outcomes = new Map<string, JsonObject>();
  const retained: JsonObject[] = [];
  for (const row of rows) {
    const kind = row.kind;
    if (kind === "agent.phase" && isRecord(row.payload)) {
      const step = terminalStepOutcome(row.payload.step);
      if (step !== null) {
        const sid = String(step.id);
        outcomes.delete(sid);
        outcomes.set(sid, step);
        if (outcomes.size > MAX_COMPACTED_STEP_OUTCOMES) {
          const oldest = outcomes.keys().next().value;
          if (oldest !== undefined) outcomes.delete(oldest);
        }
      }
    }
    if (typeof kind === "string" && replayOnly.has(kind)) {
      continue;
    }
    if (typeof kind === "string" && terminal.has(kind) && outcomes.size > 0) {
      retained.push({ ...row, step_outcomes: [...outcomes.values()] });
    } else {
      retained.push(row);
    }
  }
  return retained;
}

function jsonStringEnd(text: string, quoteIndex: number): number {
  let index = quoteIndex + 1;
  while (index < text.length) {
    const ch = text[index];
    if (ch === "\\") {
      index += 2;
    } else if (ch === '"') {
      return index + 1;
    } else {
      index += 1;
    }
  }
  return -1;
}

export function peekTurnStatusSync(path: string, maxBytes = 1024): string | null {
  let fd: number;
  try {
    fd = openRegularNoFollowSync(path);
  } catch {
    return null;
  }
  let buf: Buffer;
  try {
    buf = Buffer.alloc(maxBytes);
    const bytesRead = readSync(fd, buf, 0, maxBytes, 0);
    buf = buf.subarray(0, bytesRead);
  } catch {
    return null;
  } finally {
    try {
      closeSync(fd);
    } catch {
      // ignore close errors
    }
  }
  const text = buf.toString("utf8");
  let index = 0;
  while (index < text.length && " \t\r\n".includes(text[index])) index += 1;
  if (index >= text.length || text[index] !== "{") return null;
  index += 1;
  while (index < text.length) {
    while (index < text.length && " \t\r\n".includes(text[index])) index += 1;
    if (index >= text.length || text[index] !== '"') return null;
    const keyEnd = jsonStringEnd(text, index);
    if (keyEnd < 0) return null;
    let key: unknown;
    try {
      key = JSON.parse(text.slice(index, keyEnd));
    } catch {
      return null;
    }
    index = keyEnd;
    while (index < text.length && " \t\r\n".includes(text[index])) index += 1;
    if (index >= text.length || text[index] !== ":") return null;
    index += 1;
    while (index < text.length && " \t\r\n".includes(text[index])) index += 1;
    if (index >= text.length) return null;
    const ch = text[index];
    if (ch === '"') {
      const valEnd = jsonStringEnd(text, index);
      if (valEnd < 0) return null;
      let value: unknown;
      try {
        value = JSON.parse(text.slice(index, valEnd));
      } catch {
        return null;
      }
      index = valEnd;
      if (key === "status" && typeof value === "string") {
        while (index < text.length && " \t\r\n".includes(text[index])) index += 1;
        return index < text.length && (text[index] === "," || text[index] === "}")
          ? value
          : null;
      }
    } else if (text.startsWith("null", index) || text.startsWith("true", index)) {
      index += 4;
    } else if (text.startsWith("false", index)) {
      index += 5;
    } else if ("-0123456789".includes(ch)) {
      while (index < text.length && "-+0123456789.eE".includes(text[index])) index += 1;
      if (index >= text.length) return null;
    } else {
      return null;
    }
    while (index < text.length && " \t\r\n".includes(text[index])) index += 1;
    if (index < text.length && text[index] === ",") {
      index += 1;
    } else {
      return null;
    }
  }
  return null;
}

async function turnAlreadyCompactedForRevision(
  turnPathStr: string,
  turnSize: number,
  revision: FileRevision | null,
): Promise<boolean> {
  const revText = formatFileRevision(revision);
  const suffix = Buffer.from(`,"event_compaction_revision":[${revText}]}`, "ascii");
  if (turnSize < suffix.length + 2) return false;
  const readLen = Math.min(turnSize, Math.max(128, suffix.length + 16));
  const start = Math.max(0, turnSize - readLen);
  let handle;
  try {
    handle = await openRegularNoFollow(turnPathStr);
    try {
      const buf = Buffer.alloc(readLen);
      const { bytesRead } = await handle.read(buf, 0, readLen, start);
      const tail = buf.subarray(0, bytesRead).toString("utf8").trimEnd();
      return tail.endsWith(suffix.toString("ascii"));
    } finally {
      await handle.close();
    }
  } catch {
    return false;
  }
}

export async function planCompletedResponseEventsUnlocked(
  targetEventPath: string,
  response: JsonObject,
  terminalMetadata: JsonObject | null,
  idempotent: boolean,
  numbers: WeakMap<object, Map<string, string>> | undefined,
  paths: ChatStorePaths,
): Promise<JsonObject[]> {
  const events: { kind: string; payload: JsonObject }[] = [];
  if (Array.isArray(response.proposals)) {
    for (const proposal of response.proposals) {
      events.push({ kind: "proposal.ready", payload: { proposal } });
    }
  }
  if (response.gate) {
    events.push({ kind: "gate.ready", payload: { gate: response.gate } });
  }
  events.push({
    kind: "turn.completed",
    payload: { ...(terminalMetadata ?? {}), response },
  });
  let toWrite = events;
  if (idempotent) {
    const kinds = new Set(events.map((e) => e.kind));
    const { rows, numbers: existingNumbers } = await readJsonlParsed(targetEventPath, {
      raiseOnError: false,
      paths,
    });
    const existing = rows.filter(
      (row) => typeof row.kind === "string" && kinds.has(row.kind),
    );
    for (let i = 0; i < existing.length; i += 1) {
      if (
        i >= events.length ||
        String(existing[i].kind ?? "") !== events[i].kind ||
        !jsonDeepEqualWithNumbers(
          existing[i].payload,
          existingNumbers,
          events[i].payload,
          numbers,
        )
      ) {
        throwChatValueError("chat completion event history conflicts with response");
      }
    }
    toWrite = events.slice(existing.length);
  }
  return await appendEventsUnderLock(targetEventPath, toWrite, numbers, paths);
}

export async function appendCompletedResponseEvents(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const response = isRecord(params.response) ? params.response : {};
  const terminalMetadata = isRecord(params.terminal_metadata) ? params.terminal_metadata : null;
  const idempotent = params.idempotent === true;
  const numbers = applySourceNumberTokens(response, params.source_number_tokens);
  const evPath = eventPath(paths, sessionId, turnId);
  const appended = await withChatLocks(paths, [evPath], () =>
    planCompletedResponseEventsUnlocked(
      evPath,
      response,
      terminalMetadata,
      idempotent,
      numbers,
      paths,
    ),
  );
  return { appended_count: appended.length };
}

function revisionsEqual(
  left: unknown,
  leftNumbers: WeakMap<object, Map<string, string>>,
  right: FileRevision | null,
): boolean {
  if (!Array.isArray(left)) return false;
  if (!right) return left.length === 0;
  if (left.length !== 3) return false;
  const tokens = leftNumbers.get(left);
  return [0, 1, 2].every((idx) => {
    const raw = tokens?.get(String(idx)) ?? (typeof left[idx] === "number" ? String(left[idx]) : "");
    return raw === right[idx].toString();
  });
}

export async function compactCompletedEvents(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const olderThanHours =
    typeof params.older_than_hours === "number" && Number.isFinite(params.older_than_hours)
      ? Math.max(0, params.older_than_hours)
      : 24.0;
  const preserveSkip = params.preserve_native_preparation !== false;
  const cutoffMs = Date.now() - olderThanHours * 3_600_000;
  const sessions = await listDirEntriesSafe(paths.sessionsRoot);
  let compacted = 0;
  const droppedKeys: [string, string][] = [];

  // Checkpoint only between turns. Cursor values are comparisons, never paths.
  const { page_size: size, after } = params;
  if (size !== undefined && (typeof size !== "number" || !Number.isSafeInteger(size) || size < 1 || size > 256)) {
    throwChatValueError("invalid compaction page size");
  }
  if (after !== undefined && (size === undefined || !Array.isArray(after) || after.length !== 2 ||
      !after.every(part => typeof part === "string"))) {
    throwChatValueError("invalid compaction cursor");
  }
  const [startSession, startName] = Array.isArray(after) ? after : ["", ""];
  let cursor: [string, string] | undefined;
  const started = performance.now();
  let scanned = 0;
  let bytes = 0;
  const full = () => typeof size === "number" && cursor !== undefined &&
    (scanned >= size || droppedKeys.length >= 8 || bytes >= 4 * 1024 * 1024 || performance.now() - started >= 500);
  const page = () => ({ compacted, dropped_keys: droppedKeys, next_after: cursor });
  const byName = (a: { name: string }, b: { name: string }) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0;

  for (const sessionEntry of sessions.sort(byName)) {
    if (!sessionEntry.isDirectory() || sessionEntry.isSymbolicLink()) continue;
    const sessionId = sessionEntry.name;
    if (sessionId < startSession) continue;
    if (sessionId !== startSession) {
      if (full()) return page();
      cursor = [sessionId, ""];
      scanned++;
    }
    const turnsDir = join(paths.sessionsRoot, sessionId, "turns");
    try {
      await assertContainedNonSymlink(paths, turnsDir);
    } catch {
      continue;
    }
    const entries = await listDirEntriesSafe(turnsDir);
    for (const entry of entries.sort(byName)) {
      if (!entry.isFile() || !entry.name.endsWith(".json")) continue;
      if (sessionId === startSession && entry.name <= startName) continue;
      if (full()) return page();
      cursor = [sessionId, entry.name];
      scanned++;
      const item = { turnId: entry.name.slice(0, -5), path: join(turnsDir, entry.name) };
      const info = await lstat(item.path).catch(() => null);
      if (!info?.isFile()) continue;
      const revHint = await readEventRevision(join(turnsDir, item.turnId + ".events.jsonl"));
      if (await turnAlreadyCompactedForRevision(item.path, info.size, revHint)) {
        continue;
      }
      bytes += info.size;
      let turnParsed;
      try {
        turnParsed = await readChatJsonParsed(item.path, paths);
      } catch {
        continue;
      }
      const turn = turnParsed.value;
      if (typeof turn.status !== "string" || !TERMINAL_TURN_STATES.has(turn.status)) {
        continue;
      }
      const completedMs = parseInstantMs(turn.completed_at);
      if (completedMs === null || completedMs > cutoffMs) continue;
      if (preserveSkip && preserveNativePreparation(turn)) continue;

      let mPath: string;
      let tPath: string;
      let ePath: string;
      try {
        mPath = maintenancePath(paths, sessionId);
        tPath = turnPath(paths, sessionId, item.turnId);
        ePath = eventPath(paths, sessionId, item.turnId);
      } catch {
        continue;
      }
      await withChatLocks(paths, [mPath, tPath, ePath], async () => {
        const freshTurnParsed = await readChatJsonParsed(tPath, paths);
        const freshTurn = freshTurnParsed.value;
        if (
          typeof freshTurn.status !== "string" ||
          !TERMINAL_TURN_STATES.has(freshTurn.status)
        ) {
          return;
        }
        const freshCompletedMs = parseInstantMs(freshTurn.completed_at);
        if (freshCompletedMs === null || freshCompletedMs > cutoffMs) return;
        if (preserveSkip && preserveNativePreparation(freshTurn)) return;
        let revision = await readEventRevision(ePath);
        if (revisionsEqual(freshTurn.event_compaction_revision, freshTurnParsed.numbers, revision)) return;
        bytes += Number(revision?.[1] ?? 0);
        const { rows, numbers } = await readJsonlParsed(ePath, { raiseOnError: false, paths });
        const retained = compactedEventRows(rows);
        if (retained.length !== rows.length) {
          await replaceJsonlRows(ePath, retained, numbers, paths);
          compacted += 1;
        }
        revision = await readEventRevision(ePath);
        droppedKeys.push([sessionId, item.turnId]);
        // Keep event_compaction_revision as the last key for the fast tail check.
        delete freshTurn.event_compaction_revision;
        fileRevisionToJson(revision, freshTurnParsed.numbers, freshTurn, "event_compaction_revision");
        await atomicWriteChatJson(tPath, freshTurn, {
          preserveMode: true,
          numbers: freshTurnParsed.numbers,
          paths,
        });
      });
    }
  }
  return { compacted, dropped_keys: droppedKeys };
}

export async function listCompletingTurns(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessions = await listDirEntriesSafe(paths.sessionsRoot);
  const completing: { session_id: string; turn_id: string }[] = [];
  for (const sessionEntry of sessions) {
    if (!sessionEntry.isDirectory() || sessionEntry.isSymbolicLink()) continue;
    const turnsDir = join(paths.sessionsRoot, sessionEntry.name, "turns");
    try {
      await assertContainedNonSymlink(paths, turnsDir);
    } catch {
      continue;
    }
    const entries = await listDirEntriesSafe(turnsDir);
    for (const entry of entries) {
      if (!entry.name.endsWith(".json") || entry.name.endsWith(".events.jsonl")) continue;
      const fullPath = join(turnsDir, entry.name);
      const peeked = peekTurnStatusSync(fullPath);
      if (peeked !== null && peeked !== "completing") continue;
      const parsed = await readChatJsonParsed(fullPath, paths);
      const turn = parsed.value;
      if (
        turn.schema_version === "loopx_chat_turn_state_v1" &&
        turn.status === "completing" &&
        typeof turn.session_id === "string" &&
        typeof turn.turn_id === "string"
      ) {
        completing.push({ session_id: turn.session_id, turn_id: turn.turn_id });
      }
    }
  }
  return { completing };
}

export async function appendEventsBatch(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const rawEvents = Array.isArray(params.events) ? params.events : [];
  const evPath = eventPath(paths, sessionId, turnId);
  const numbers = applySourceNumberTokens(
    { events: rawEvents },
    params.source_number_tokens,
  );
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(
    paths,
    [evPath],
    async () => {
      const { rows } = await readJsonlParsed(evPath, { raiseOnError: false, paths });
      const durableByAppendId = new Map<string, JsonObject>();
      for (const row of rows) {
        if (typeof row._append_id === "string") {
          durableByAppendId.set(row._append_id, row);
        }
      }
      let sequence = rows.length > 0 ? Number(rows[rows.length - 1].sequence ?? 0) : 0;
      if (!Number.isSafeInteger(sequence) || sequence < 0) sequence = 0;
      // Compaction drops replay-only events that preceded an already-durable
      // event in the same ordered batch. Never resurrect those on retry.
      let lastDurableIndex = -1;
      for (let i = 0; i < rawEvents.length; i += 1) {
        const candidate = rawEvents[i];
        if (!isRecord(candidate)) continue;
        const cid = typeof candidate._append_id === "string" && candidate._append_id
          ? candidate._append_id
          : null;
        if (cid && durableByAppendId.has(cid)) lastDurableIndex = i;
      }
      const toAppend: JsonObject[] = [];
      const committed: JsonObject[] = [];
      for (let i = 0; i < rawEvents.length; i += 1) {
        const item = rawEvents[i];
        if (!isRecord(item) || typeof item.kind !== "string") continue;
        const appendId = typeof item._append_id === "string" && item._append_id ? item._append_id : null;
        const existing = appendId ? durableByAppendId.get(appendId) : undefined;
        if (existing) {
          committed.push(existing);
          continue;
        }
        if (i < lastDurableIndex && REPLAY_ONLY_EVENT_KINDS.has(item.kind)) {
          continue;
        }
        sequence += 1;
        const row: JsonObject = {
          schema_version: typeof item.schema_version === "string" ? item.schema_version : "loopx_chat_event_v1",
          kind: item.kind,
          created_at: typeof item.created_at === "string" ? item.created_at : new Date().toISOString(),
          payload: isRecord(item.payload) ? item.payload : {},
          event_id: String(sequence),
          sequence,
          ...(appendId ? { _append_id: appendId } : {}),
        };
        toAppend.push(row);
        committed.push(row);
        if (appendId) durableByAppendId.set(appendId, row);
      }
      if (toAppend.length > 0) {
        await appendJsonlRows(evPath, toAppend, numbers, paths);
      }
      const revision = await readEventRevision(evPath);
      return {
        events: committed,
        appended_count: toAppend.length,
        revision: revision ? [Number(revision[0]), Number(revision[1]), Number(revision[2])] : null,
        has_terminal: committed.some(
          (r) => typeof r.kind === "string" && TERMINAL_EVENT_KINDS.has(r.kind),
        ),
      };
    },
    // Only buffered progress has an owner that can retain a busy batch.
    { heldLocks, timeoutMs: params.defer_if_busy === true ? 0 : STREAM_WRITE_LOCK_MS },
  );
}

export async function compactRowsHandler(params: JsonObject): Promise<JsonObject> {
  const rows = Array.isArray(params.rows)
    ? (params.rows.filter((r): r is JsonObject => isRecord(r)))
    : [];
  const replayOnly = Array.isArray(params.replay_only)
    ? new Set(params.replay_only.map(String))
    : REPLAY_ONLY_EVENT_KINDS;
  const terminal = Array.isArray(params.terminal)
    ? new Set(params.terminal.map(String))
    : TERMINAL_EVENT_KINDS;
  return { rows: compactedEventRows(rows, replayOnly, terminal) };
}

function stripAppendId(row: JsonObject): JsonObject {
  if (!Object.hasOwn(row, "_append_id")) return row;
  const copy: JsonObject = { ...row };
  delete copy._append_id;
  return copy;
}

function rowSequenceBigInt(row: JsonObject, numbers?: WeakMap<object, Map<string, string>>): bigint {
  const token = numbers?.get(row)?.get("sequence");
  if (token !== undefined && /^[+-]?\d+$/.test(token)) {
    return BigInt(token);
  }
  const seq = Number(row.sequence ?? 0);
  return Number.isFinite(seq) ? BigInt(Math.trunc(seq)) : 0n;
}

function parseAfterSequence(afterEventId: string | number | null | undefined): bigint {
  if (afterEventId === null || afterEventId === undefined) return 0n;
  if (typeof afterEventId === "number") {
    return Number.isFinite(afterEventId) ? BigInt(Math.trunc(afterEventId)) : 0n;
  }
  const text = String(afterEventId).trim();
  if (!/^[+-]?\d+$/.test(text)) return 0n;
  try {
    return BigInt(text);
  } catch {
    return 0n;
  }
}

/**
 * Read the event suffix strictly after ``afterEventId``.
 *
 * Matches ``loopx/chat/event_cache.py:events_after`` 1:1, including compacted
 * terminal replay recovery when ``awaitingTerminal`` is true or the cursor is
 * beyond the last compacted sequence.
 */
export async function eventsAfter(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
  afterEventId: string | number | null | undefined,
  options: {
    terminalKind?: string | null;
    awaitingTerminal?: boolean;
    heldLocks?: readonly unknown[];
  } = {},
): Promise<JsonObject[]> {
  const { events } = await eventsAfterWithNumbers(
    paths,
    sessionId,
    turnId,
    afterEventId,
    options,
  );
  return events;
}

async function eventsAfterWithNumbers(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
  afterEventId: string | number | null | undefined,
  options: {
    terminalKind?: string | null;
    awaitingTerminal?: boolean;
    heldLocks?: readonly unknown[];
  } = {},
): Promise<{ events: JsonObject[]; numbers: WeakMap<object, Map<string, string>> }> {
  const evPath = eventPath(paths, sessionId, turnId);
  await assertContainedNonSymlink(paths, evPath);
  const after = parseAfterSequence(afterEventId);
  const terminalKind =
    typeof options.terminalKind === "string" ? options.terminalKind : null;
  const awaitingTerminal = options.awaitingTerminal === true;
  const heldLocks = parseHeldLocks(options.heldLocks);

  const { rows, numbers } = await withChatLocks(
    paths,
    [evPath],
    async () =>
      await readJsonlParsed(evPath, {
        raiseOnError: false,
        paths,
      }),
    { heldLocks },
  );

  // bisect_right on sequence (arbitrary-precision BigInt)
  let lo = 0;
  let hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (rowSequenceBigInt(rows[mid]!, numbers) <= after) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  const start = lo;

  let recovered: JsonObject | null = null;
  if (
    rows.length > 0 &&
    after > 0n &&
    terminalKind !== null &&
    TERMINAL_EVENT_KINDS.has(terminalKind) &&
    (awaitingTerminal || after > rowSequenceBigInt(rows[rows.length - 1]!, numbers))
  ) {
    let idx = -1;
    for (let i = rows.length - 1; i >= 0; i -= 1) {
      const kind = rows[i]!.kind;
      if (typeof kind === "string" && TERMINAL_EVENT_KINDS.has(kind)) {
        idx = i;
        break;
      }
    }
    if (idx >= 0 && idx < start) {
      const end = rows[idx]!;
      const endSeq = rowSequenceBigInt(end, numbers);
      if (
        end.kind === terminalKind &&
        end.event_id === endSeq.toString() &&
        isRecord(end.payload)
      ) {
        const copy = { ...end, replay_after: String(afterEventId) };
        const endTokens = numbers.get(end);
        if (endTokens) numbers.set(copy, new Map(endTokens));
        recovered = copy;
      }
    }
  }

  const result = recovered !== null ? [recovered] : rows.slice(start);
  const events = result.map((row) => {
    const stripped = stripAppendId(row);
    if (stripped !== row) {
      const rowTokens = numbers.get(row);
      if (rowTokens) numbers.set(stripped, new Map(rowTokens));
    }
    return stripped;
  });
  return { events, numbers };
}

/**
 * Read complete strict recovery evidence for one Turn's event journal.
 *
 * Matches ``loopx/chat/event_cache.py:recovery_events`` 1:1.
 */
export async function recoveryEvents(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
  compactionRevision?: readonly (bigint | number)[] | null,
): Promise<JsonObject[]> {
  const evPath = eventPath(paths, sessionId, turnId);
  try {
    await assertContainedNonSymlink(paths, evPath);
    return await withChatLocks(paths, [evPath], async () => {
      const rev = await readEventRevision(evPath);
      if (!rev) return [];
      if (compactionRevision !== null && compactionRevision !== undefined) {
        if (
          !Array.isArray(compactionRevision) ||
          compactionRevision.length !== 3 ||
          [0, 1, 2].some((i) => BigInt(compactionRevision[i]!) !== rev[i])
        ) {
          return [];
        }
      }
      const { rows } = await readJsonlParsed(evPath, {
        raiseOnError: true,
        strict: true,
        paths,
      });
      return rows;
    });
  } catch {
    return [];
  }
}

export async function eventsAfterHandler(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const turnId = String(params.turn_id);
  const afterEventId =
    params.after_event_id === null || params.after_event_id === undefined
      ? null
      : typeof params.after_event_id === "number" || typeof params.after_event_id === "string"
        ? params.after_event_id
        : String(params.after_event_id);
  const { events, numbers } = await eventsAfterWithNumbers(
    paths,
    sessionId,
    turnId,
    afterEventId,
    {
      terminalKind: typeof params.terminal_kind === "string" ? params.terminal_kind : null,
      awaitingTerminal: params.awaiting_terminal === true,
      heldLocks: Array.isArray(params.held_locks) ? params.held_locks : undefined,
    },
  );
  const out: JsonObject = { events };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, numbers),
  };
}
