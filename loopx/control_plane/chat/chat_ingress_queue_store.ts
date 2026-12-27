import { randomUUID } from "node:crypto";
import { join } from "node:path";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  planQueuedChatClaim,
  planQueuedChatInputRecovery,
  planQueuedChatMutation,
  planQueuedChatReorder,
  selectQueuedChatTurns,
} from "../turn_driver/chat_queue_steering.ts";
import { dropHistoryCacheForSession } from "./chat_session_history.ts";
import {
  CHAT_ERROR_CODES,
  CHAT_SESSION_MODE_MANAGED,
  CHAT_TURN_SCHEMA_VERSION,
  MESSAGE_PAYLOAD_FIELDS,
  QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
  QUEUED_TURN_MUTATION_INVALID_CODE,
  QUEUED_TURN_MUTATION_INVALID_ERROR,
  appendEventsUnderLock,
  appendMessageUnderLock,
  applySourceNumberTokens,
  assertContainedNonSymlink,
  atomicWriteChatJson,
  canonicalJsonWithNumbers,
  chatStorePaths,
  collectOutputNumberTokens,
  compareChronology,
  copySourceNumbersForTree,
  dirOpaqueId,
  eventPath,
  isRecord,
  jsonDeepEqualWithNumbers,
  listDirSafe,
  loadSessionFromPath,
  loadSessionParsed,
  loadTurnFromPath,
  messagesPath,
  opaqueId,
  openRegularNoFollow,
  parseHeldLocks,
  parseInstantMs,
  propagateObjectNumberTokens,
  readChatJsonParsed,
  readJsonlParsed,
  readStrictTurnState,
  replaceJsonlRows,
  requireMatchingReplay,
  sessionDir,
  sessionPath,
  sha256Digest,
  throwChatAcceptanceReadError,
  throwChatAttachmentRecoveryError,
  throwChatKeyError,
  throwChatMessageConflictError,
  throwChatOsError,
  throwChatRuntimeError,
  throwChatValueError,
  turnPath,
  utcNowIso,
  validateRecoverableAttachments,
  validateTurnEnvelope,
  withChatLocks,
  type ChatStorePaths,
} from "./chat_store_io.ts";
import { requireNonEmptyString, type SourceNumbers } from "../runtime_decode.ts";

function isOwnerInstruction(turn: JsonObject): boolean {
  const request = turn.loopx_request;
  return (
    isRecord(request) &&
    request.operation === "native_turn" &&
    request.work_kind === "owner_instruction"
  );
}

function queuedTurnBase(turn: JsonObject): JsonObject {
  return {
    turn_id: turn.turn_id,
    status: turn.status,
    origin: turn.origin ?? null,
    loopx_execution: Object.hasOwn(turn, "loopx_execution") ? turn.loopx_execution : false,
    is_owner_instruction: isOwnerInstruction(turn),
    has_acceptance: Object.hasOwn(turn, "_acceptance"),
    has_collaboration_request: turn.collaboration_request !== null && turn.collaboration_request !== undefined,
    has_external_agent_target: turn.external_agent_target !== null && turn.external_agent_target !== undefined,
    reservation: turn._queue_steering ?? null,
    mutation: turn._queue_mutation ?? null,
  };
}

function sessionProjection(session: JsonObject | null): JsonObject | null {
  if (session === null) return null;
  return {
    status: session.status ?? null,
    active_turn_id: session.active_turn_id ?? null,
  };
}

function selectQueuedTurnsInProcess(
  turns: readonly JsonObject[],
  activeTurnId: string | null,
  options: { includeReserved?: boolean; capacityAt?: string | null; sessionStatus?: string | null } = {},
): { turnIds: Set<string>; inputMutationAllowedIds: Set<string> } {
  const result = selectQueuedChatTurns({
    active_turn_id: activeTurnId,
    include_reserved: options.includeReserved === true,
    capacity_at: options.capacityAt ?? null,
    session_status: options.sessionStatus ?? null,
    turns: turns.map((t) => ({ ...queuedTurnBase(t), expires_at: t.expires_at ?? null })),
  });
  const rawIds = result.turn_ids;
  if (!Array.isArray(rawIds) || !rawIds.every((id): id is string => typeof id === "string" && id.length > 0)) {
    throwChatValueError("chat queue selection result has invalid turn_ids");
  }
  const turnIds = new Set(rawIds);
  if (turnIds.size !== rawIds.length) {
    throwChatValueError("chat queue selection result has duplicate turn_ids");
  }
  const rawAllowed = result.input_mutation_allowed_ids;
  if (
    !Array.isArray(rawAllowed) ||
    !rawAllowed.every((id): id is string => typeof id === "string" && id.length > 0)
  ) {
    throwChatValueError("chat queue selection result has invalid input_mutation_allowed_ids");
  }
  const inputMutationAllowedIds = new Set(rawAllowed);
  if (
    inputMutationAllowedIds.size !== rawAllowed.length ||
    rawAllowed.some((id) => !turnIds.has(id))
  ) {
    throwChatValueError("chat queue selection result has invalid input_mutation_allowed_ids");
  }
  return { turnIds, inputMutationAllowedIds };
}

async function listQueuedTurnRows(
  paths: ChatStorePaths,
  sessionId: string,
  activeTurnId: string,
  strict: boolean,
): Promise<{ rows: JsonObject[]; numbers: SourceNumbers }> {
  const turnsDir = join(sessionDir(paths, sessionId), "turns");
  await assertContainedNonSymlink(paths, turnsDir);
  const names = await listDirSafe(turnsDir);
  const rows: JsonObject[] = [];
  const numbers: SourceNumbers = new WeakMap();
  for (const name of names) {
    if (!name.endsWith(".json") || name.endsWith(".events.json")) continue;
    const stem = name.slice(0, -".json".length);
    const fullPath = join(turnsDir, name);
    let payload: JsonObject;
    if (strict) {
      const parsed = await readStrictTurnState(fullPath, sessionId, stem, paths);
      payload = parsed.value;
      copySourceNumbersForTree(payload, parsed.numbers, numbers);
    } else {
      const parsed = await readChatJsonParsed(fullPath, paths);
      payload = parsed.value;
      copySourceNumbersForTree(payload, parsed.numbers, numbers);
    }
    if (
      payload.schema_version === CHAT_TURN_SCHEMA_VERSION &&
      payload.status === "queued" &&
      String(payload.turn_id ?? "") !== activeTurnId
    ) {
      rows.push(payload);
    }
  }
  return { rows, numbers };
}

function queueOrderRank(session: JsonObject): Map<string, number> {
  const rank = new Map<string, number>();
  const rawOrder = session.queue_order;
  if (!Array.isArray(rawOrder)) return rank;
  for (let idx = 0; idx < rawOrder.length; idx += 1) {
    const tid = rawOrder[idx];
    if (typeof tid === "string" && !rank.has(tid)) {
      rank.set(tid, idx);
    }
  }
  return rank;
}

function validateReorderRequest(raw: unknown): string[] {
  if (!isRecord(raw)) {
    throwChatValueError("turn_ids is required");
  }
  const keys = Object.keys(raw);
  if (keys.length !== 1 || keys[0] !== "turn_ids") {
    throwChatValueError("turn_ids is required");
  }
  const rawIds = raw.turn_ids;
  if (!Array.isArray(rawIds) || rawIds.length === 0) {
    throwChatValueError("turn_ids must be a non-empty list");
  }
  const seen = new Set<string>();
  const turnIds: string[] = [];
  for (const item of rawIds) {
    if (
      typeof item !== "string" ||
      !item.trim() ||
      item !== item.trim() ||
      item.length > 160 ||
      seen.has(item)
    ) {
      throwChatValueError("turn_ids must contain unique non-empty strings");
    }
    seen.add(item);
    turnIds.push(item);
  }
  return turnIds;
}

function sortQueuedTurnRows(session: JsonObject, rows: readonly JsonObject[]): JsonObject[] {
  const orderRank = queueOrderRank(session);
  return [...rows].sort((a, b) => {
    const ta = String(a.turn_id ?? "");
    const tb = String(b.turn_id ?? "");
    const ra = orderRank.get(ta);
    const rb = orderRank.get(tb);
    const ga = ra !== undefined ? 0 : 1;
    const gb = rb !== undefined ? 0 : 1;
    if (ga !== gb) return ga - gb;
    if (ra !== undefined && rb !== undefined && ra !== rb) return ra - rb;
    const cmp = compareChronology(a.created_at, b.created_at);
    if (cmp !== 0) return cmp;
    return ta < tb ? -1 : ta > tb ? 1 : 0;
  });
}

function isPendingSteeringTurn(turn: JsonObject): boolean {
  return isRecord(turn._queue_steering) && turn._queue_steering.status === "pending";
}

export async function listOrderedQueuedTurnCandidatesUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  options: {
    strict?: boolean;
    includeReserved?: boolean;
    capacityAt?: string | null;
    allowInvalidMutation?: boolean;
  } = {},
): Promise<{ rows: JsonObject[]; inputMutationAllowedIds: string[]; numbers: SourceNumbers }> {
  const session = await loadSessionFromPath(sessionPath(paths, sessionId), paths);
  if (session === null) {
    throwChatKeyError("chat session was not found");
  }
  const activeTurnId = String(session.active_turn_id ?? "");
  const sessionStatus = typeof session.status === "string" ? session.status : null;
  const { rows, numbers } = await listQueuedTurnRows(
    paths,
    sessionId,
    activeTurnId,
    options.strict === true,
  );
  if (
    rows.length === 0 &&
    !options.strict &&
    !options.includeReserved &&
    (options.capacityAt === null || options.capacityAt === undefined)
  ) {
    return { rows: [], inputMutationAllowedIds: [], numbers };
  }
  let filtered: JsonObject[];
  let allowedIds: Set<string>;
  if (options.allowInvalidMutation === true && options.strict !== true) {
    const nonMutation = rows.filter(
      (row) => row._queue_mutation === null || row._queue_mutation === undefined,
    );
    const selection =
      nonMutation.length > 0
        ? selectQueuedTurnsInProcess(nonMutation, activeTurnId, {
            includeReserved: options.includeReserved,
            capacityAt: options.capacityAt,
            sessionStatus,
          })
        : { turnIds: new Set<string>(), inputMutationAllowedIds: new Set<string>() };
    filtered = rows.filter(
      (row) =>
        (row._queue_mutation !== null && row._queue_mutation !== undefined) ||
        (typeof row.turn_id === "string" && selection.turnIds.has(row.turn_id)),
    );
    allowedIds = selection.inputMutationAllowedIds;
  } else {
    const selection = selectQueuedTurnsInProcess(rows, activeTurnId, {
      includeReserved: options.includeReserved,
      capacityAt: options.capacityAt,
      sessionStatus,
    });
    filtered = rows.filter(
      (row) => typeof row.turn_id === "string" && selection.turnIds.has(row.turn_id),
    );
    allowedIds = selection.inputMutationAllowedIds;
  }
  const ordered = sortQueuedTurnRows(session, filtered);
  return {
    rows: ordered,
    inputMutationAllowedIds: ordered
      .map((row) => row.turn_id)
      .filter((id): id is string => typeof id === "string" && allowedIds.has(id)),
    numbers,
  };
}

export async function queuedTurnsUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  options: { strict?: boolean; includeReserved?: boolean; capacityAt?: string | null } = {},
): Promise<{ rows: JsonObject[]; inputMutationAllowedIds: string[]; numbers: SourceNumbers }> {
  return await listOrderedQueuedTurnCandidatesUnlocked(paths, sessionId, options);
}

export async function queuedTurns(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const strict = params.strict === true;
  const includeRecovery = !strict && params.include_recovery === true;
  const { rows, inputMutationAllowedIds, numbers } = includeRecovery
    ? await listOrderedQueuedTurnCandidatesUnlocked(paths, sessionId, {
        strict: false,
        includeReserved: true,
        allowInvalidMutation: true,
        capacityAt: typeof params.capacity_at === "string" ? params.capacity_at : null,
      }).then((res) => {
        const filteredRows = res.rows.filter((row) => !isPendingSteeringTurn(row));
        const returnedIds = new Set(
          filteredRows
            .map((row) => row.turn_id)
            .filter((id): id is string => typeof id === "string"),
        );
        return {
          rows: filteredRows,
          inputMutationAllowedIds: res.inputMutationAllowedIds.filter((id) => returnedIds.has(id)),
          numbers: res.numbers,
        };
      })
    : await queuedTurnsUnlocked(paths, sessionId, {
        strict,
        includeReserved: params.include_reserved === true,
        capacityAt: typeof params.capacity_at === "string" ? params.capacity_at : null,
      });
  const out: JsonObject = {
    turns: rows,
    input_mutation_allowed_ids: inputMutationAllowedIds,
  };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, numbers),
  };
}

async function hasTurnFailedEventUnlocked(
  paths: ChatStorePaths,
  targetEventPath: string,
  errorCode: string,
  message: string,
): Promise<boolean> {
  const { rows } = await readJsonlParsed(targetEventPath, { raiseOnError: false, paths });
  return rows.some(
    (event) =>
      event.kind === "turn.failed" &&
      isRecord(event.payload) &&
      event.payload.error_code === errorCode &&
      event.payload.message === message,
  );
}

async function ensureTurnFailedEventUnlocked(
  paths: ChatStorePaths,
  targetEventPath: string,
  errorCode: string,
  message: string,
): Promise<void> {
  if (!(await hasTurnFailedEventUnlocked(paths, targetEventPath, errorCode, message))) {
    await appendEventsUnderLock(
      targetEventPath,
      [{ kind: "turn.failed", payload: { error_code: errorCode, message } }],
      undefined,
      paths,
    );
  }
}

async function readFirstEventLineIsQueued(targetEventPath: string): Promise<boolean> {
  let handle;
  try {
    handle = await openRegularNoFollow(targetEventPath);
  } catch {
    return false;
  }
  try {
    const chunk = Buffer.alloc(16_384);
    const { bytesRead } = await handle.read(chunk, 0, chunk.length, 0);
    if (bytesRead === 0) return false;
    const text = chunk.subarray(0, bytesRead).toString("utf8");
    const nl = text.indexOf("\n");
    const first = (nl >= 0 ? text.slice(0, nl) : text).trim();
    if (!first) return false;
    const parsed: unknown = JSON.parse(first);
    return isRecord(parsed) && parsed.kind === "turn.queued";
  } catch {
    return false;
  } finally {
    await handle.close();
  }
}

function normalizedMessageReplayField(row: JsonObject, field: string): unknown {
  const raw = Object.hasOwn(row, field) ? row[field] : null;
  if (field === "attachments" || field === "uploads") {
    return raw === null || raw === undefined ? [] : raw;
  }
  if (field === "git_changes") {
    return raw === null || raw === undefined || (isRecord(raw) && Object.keys(raw).length === 0)
      ? null
      : raw;
  }
  return raw;
}

export async function recoverQueuedTurnInputUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  turn: JsonObject,
  numbers?: SourceNumbers,
  options: { appendMessage?: boolean } = {},
): Promise<void> {
  const appendMessage = options.appendMessage !== false;
  const hasAcceptance = Object.hasOwn(turn, "_acceptance");
  if (hasAcceptance) {
    throwChatValueError("managed Turn acceptance must finish before queue dispatch");
  }
  const turnId = String(turn.turn_id);
  const ePath = eventPath(paths, sessionId, turnId);
  let hasQueuedEvent = await readFirstEventLineIsQueued(ePath);
  if (!hasQueuedEvent) {
    const { rows: events } = await readJsonlParsed(ePath, {
      raiseOnError: true,
      strict: true,
      paths,
    });
    hasQueuedEvent = events.some((row) => row.kind === "turn.queued");
  }
  if (hasQueuedEvent && !appendMessage) {
    return;
  }

  let inputs: JsonObject[] = [];
  let msgNumbers: SourceNumbers | undefined;
  if (appendMessage) {
    const mPath = messagesPath(paths, sessionId);
    const parsed = await readJsonlParsed(mPath, {
      raiseOnError: true,
      strict: true,
      paths,
    });
    inputs = parsed.rows.filter((row) => row.turn_id === turnId && row.role === "user");
    msgNumbers = parsed.numbers;
  }

  const expectedAttachments = turn.attachments ?? null;
  let validatedAttachments: JsonObject[] | null = null;
  let attachmentsValid = true;
  try {
    validatedAttachments = validateRecoverableAttachments(expectedAttachments);
  } catch {
    attachmentsValid = false;
  }
  const storedUploads =
    Array.isArray(turn.uploads) && turn.uploads.length > 0
      ? (turn.uploads as JsonObject[])
      : null;
  const expected: JsonObject = {
    role: "user",
    turn_id: turnId,
    text: String(turn.message ?? ""),
    origin: typeof turn.origin === "string" && turn.origin ? turn.origin : null,
    attachments: expectedAttachments,
    ...(Object.hasOwn(turn, "uploads") ? { uploads: turn.uploads } : {}),
  };
  const expectedFieldDigests: JsonObject = {};
  for (const field of MESSAGE_PAYLOAD_FIELDS) {
    expectedFieldDigests[field] = sha256Digest(
      canonicalJsonWithNumbers(normalizedMessageReplayField(expected, field), numbers),
    );
  }
  const userInputs = inputs.map((row) => {
    const fieldDigests: JsonObject = {};
    for (const field of MESSAGE_PAYLOAD_FIELDS) {
      const expVal = normalizedMessageReplayField(expected, field);
      const exVal = normalizedMessageReplayField(row, field);
      fieldDigests[field] = jsonDeepEqualWithNumbers(exVal, msgNumbers, expVal, numbers)
        ? expectedFieldDigests[field]
        : sha256Digest(canonicalJsonWithNumbers(exVal, msgNumbers));
    }
    return {
      message_id: row.message_id ?? null,
      field_digests: fieldDigests,
    };
  });
  const plan = planQueuedChatInputRecovery({
    turn: {
      turn_id: turnId,
      has_acceptance: hasAcceptance,
      attachments_valid: attachmentsValid,
      has_uploads_nonempty: storedUploads !== null,
      input_revision: turn.input_revision ?? null,
      expected_field_digests: expectedFieldDigests,
    },
    has_queued_event: hasQueuedEvent,
    append_message: appendMessage,
    user_inputs: userInputs,
  });
  let shouldAppendEvent = false;
  switch (plan.action) {
    case "reject":
      throwChatValueError(plan.error);
    case "quarantine_attachments":
      throwChatAttachmentRecoveryError();
    case "message_conflict":
      throwChatMessageConflictError(plan.message_id, plan.field);
    case "append_and_publish":
      await appendMessageUnderLock(
        paths,
        sessionId,
        {
          messageId: plan.message_id,
          role: "user",
          turnId,
          text: String(expected.text),
          origin: typeof expected.origin === "string" ? expected.origin : null,
          attachments: validatedAttachments,
          uploads: plan.include_uploads ? storedUploads : null,
          queueInputRevision: plan.queue_input_revision,
        },
        numbers,
      );
      shouldAppendEvent = plan.append_event;
      break;
    case "append_event":
      shouldAppendEvent = true;
      break;
    case "noop":
      shouldAppendEvent = plan.append_event === true;
      break;
    default: {
      const _exhaustive: never = plan;
      throwChatValueError(
        `queued Turn input recovery returned an unsupported action: ${String(_exhaustive)}`,
      );
    }
  }
  if (shouldAppendEvent) {
    await appendEventsUnderLock(
      ePath,
      [{ kind: "turn.queued", payload: { delivery_mode: "session_queue" } }],
      undefined,
      paths,
    );
  }
}

export async function recoverQueuedTurnInput(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turn = isRecord(params.turn) ? params.turn : {};
  const turnId = String(turn.turn_id ?? "");
  const appendMessage = params.append_message !== false;
  const numbers = applySourceNumberTokens(turn, params.source_number_tokens);
  const mPath = messagesPath(paths, sessionId);
  const ePath = eventPath(paths, sessionId, turnId);
  const lockPaths = appendMessage ? [mPath, ePath] : [ePath];
  await withChatLocks(paths, lockPaths, () =>
    recoverQueuedTurnInputUnlocked(paths, sessionId, turn, numbers, { appendMessage }),
  );
  return { ok: true };
}

async function applyQueuedInputMessagePatchUnlocked(
  paths: ChatStorePaths,
  mPath: string,
  turnId: string,
  turn: JsonObject,
  receipt: JsonObject,
  messagePatch: JsonObject,
  turnNumbers?: SourceNumbers,
  patchNumbers?: SourceNumbers,
): Promise<void> {
  const { rows, numbers: msgNumbers } = await readJsonlParsed(mPath, {
    raiseOnError: true,
    strict: true,
    paths,
  });
  const matches = rows.filter((r) => r.turn_id === turnId && r.role === "user");
  if (matches.length === 0) return;
  if (matches.length !== 1) {
    throwChatOsError("Original queued input is unavailable");
  }
  const row = matches[0];
  const currentRev = row.queue_input_revision ?? 0;
  if (currentRev !== receipt.input_revision) {
    if (
      row.text !== turn.message ||
      !jsonDeepEqualWithNumbers(
        row.attachments ?? null,
        msgNumbers,
        turn.attachments ?? null,
        turnNumbers,
      )
    ) {
      throwChatOsError("Original queued input changed");
    }
    if (Object.hasOwn(messagePatch, "text")) {
      const priorHistory = Array.isArray(row.queue_edit_history)
        ? [...row.queue_edit_history]
        : [];
      row.queue_edit_history = [
        ...priorHistory,
        {
          text: row.text,
          input_revision: turn.input_revision ?? 0,
          operation_id: receipt.operation_id,
        },
      ];
    }
    Object.assign(row, messagePatch);
    if (patchNumbers) {
      copySourceNumbersForTree(messagePatch, patchNumbers, msgNumbers);
    }
    await replaceJsonlRows(mPath, rows, msgNumbers, paths);
  } else {
    for (const [key, value] of Object.entries(messagePatch)) {
      if (!jsonDeepEqualWithNumbers(row[key], msgNumbers, value, patchNumbers)) {
        throwChatOsError("Queued input revision conflicts with its receipt");
      }
    }
  }
}

async function applyQueuedInputMutationUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
  sPath: string,
  tPath: string,
  mPath: string,
  ePath: string,
  sessionParsed: { value: JsonObject; numbers: SourceNumbers },
  turnParsed: { value: JsonObject; numbers: SourceNumbers },
  plan: JsonObject,
  receipt: JsonObject,
  patchNumbers?: SourceNumbers,
): Promise<JsonObject> {
  const session = sessionParsed.value;
  let turn = turnParsed.value;
  if (turn._queue_mutation === null || turn._queue_mutation === undefined) {
    try {
      await recoverQueuedTurnInputUnlocked(paths, sessionId, turn, turnParsed.numbers, {
        appendMessage: false,
      });
    } catch (error) {
      if (
        !(
          error instanceof Error &&
          "code" in error &&
          (error as { code?: unknown }).code === "chat_attachment_recovery_error" &&
          receipt.action === "cancel"
        )
      ) {
        throw error;
      }
    }
  }
  // Receipt precedes all other writes so crashes stay reserved to this identity.
  const prevTurn = turn;
  turn = {
    ...turn,
    _queue_mutation: receipt,
    _queue_original_message: Object.hasOwn(turn, "_queue_original_message")
      ? turn._queue_original_message
      : turn.message,
  };
  propagateObjectNumberTokens(prevTurn, turn, turnParsed.numbers);
  await atomicWriteChatJson(tPath, turn, {
    preserveMode: true,
    numbers: turnParsed.numbers,
    paths,
  });
  const messagePatch = isRecord(plan.message_patch) ? plan.message_patch : {};
  await applyQueuedInputMessagePatchUnlocked(
    paths,
    mPath,
    turnId,
    turn,
    receipt,
    messagePatch,
    turnParsed.numbers,
    patchNumbers,
  );
  const event = isRecord(plan.event) ? plan.event : {};
  const eventKind = String(event.kind ?? "");
  const eventPayload = isRecord(event.payload) ? event.payload : {};
  const { rows: existingEvents, numbers: existingEventNumbers } = await readJsonlParsed(
    ePath,
    { raiseOnError: false, paths },
  );
  const hasEvent = existingEvents.some(
    (e) =>
      e.kind === eventKind &&
      jsonDeepEqualWithNumbers(e.payload, existingEventNumbers, eventPayload, patchNumbers),
  );
  if (!hasEvent) {
    await appendEventsUnderLock(
      ePath,
      [{ kind: eventKind, payload: eventPayload }],
      undefined,
      paths,
    );
  }
  session.updated_at = utcNowIso();
  await atomicWriteChatJson(sPath, session, {
    preserveMode: true,
    numbers: sessionParsed.numbers,
    paths,
  });
  const turnPatch = isRecord(plan.turn_patch) ? plan.turn_patch : {};
  Object.assign(turn, turnPatch);
  const priorOps = Array.isArray(turn._queue_operations)
    ? [...turn._queue_operations]
    : [];
  turn._queue_operations = [...priorOps, receipt];
  delete turn._queue_mutation;
  if (receipt.action === "cancel") {
    turn.completed_at = utcNowIso();
  }
  await atomicWriteChatJson(tPath, turn, {
    preserveMode: true,
    numbers: turnParsed.numbers,
    paths,
  });
  return turn;
}

export type OrphanedMutationRecoveryResult =
  | { outcome: "recovered"; turn: JsonObject; numbers: SourceNumbers }
  | { outcome: "quarantined"; turn: JsonObject; numbers: SourceNumbers; errorCode: string };

export async function quarantineCorruptQueuedMutationUnlocked(
  paths: ChatStorePaths,
  tPath: string,
  ePath: string,
  turnParsed: { value: JsonObject; numbers: SourceNumbers },
  errorCode: string,
  errorText: string,
): Promise<{ turn: JsonObject; numbers: SourceNumbers }> {
  const cur = turnParsed.value;
  const completed = utcNowIso();
  cur.status = "failed";
  cur.error_code = errorCode;
  cur.error = errorText;
  cur.completed_at = completed;
  cur.last_activity_at = completed;
  delete cur._queue_mutation;
  await atomicWriteChatJson(tPath, cur, {
    preserveMode: true,
    numbers: turnParsed.numbers,
    paths,
  });
  await ensureTurnFailedEventUnlocked(paths, ePath, errorCode, errorText);
  return { turn: cur, numbers: turnParsed.numbers };
}

export async function expireTurnIfDueUnlocked(
  paths: ChatStorePaths,
  tPath: string,
  ePath: string,
  current: JsonObject,
  numbers: SourceNumbers,
  nowMs: number,
): Promise<boolean> {
  const expiresMs = parseInstantMs(current.expires_at);
  if (expiresMs === null || expiresMs > nowMs) {
    return false;
  }
  const completed = utcNowIso();
  current.status = "timed_out";
  current.error_code = "session_queue_expired";
  current.error = "Queued Agent ingress expired before dispatch.";
  current.completed_at = completed;
  current.last_activity_at = completed;
  await atomicWriteChatJson(tPath, current, {
    preserveMode: true,
    numbers,
    paths,
  });
  await appendEventsUnderLock(
    ePath,
    [{ kind: "turn.failed", payload: { error_code: "session_queue_expired" } }],
    undefined,
    paths,
  );
  return true;
}

/**
 * Idempotently finalize (or quarantine if corrupt/inconsistent) a persisted
 * ``_queue_mutation`` receipt while the caller holds the canonical
 * Session->Turn->messages->events lock chain. Live ``mutateQueuedInput`` holds
 * those same four locks end to end, so any receipt observed here was orphaned
 * by an interrupted writer/crash.
 */
export async function recoverOrphanedQueuedMutationUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
  sPath: string,
  tPath: string,
  mPath: string,
  ePath: string,
  sessionParsed: { value: JsonObject; numbers: SourceNumbers },
  turnParsed: { value: JsonObject; numbers: SourceNumbers },
  receipt: JsonObject,
): Promise<OrphanedMutationRecoveryResult> {
  const request: JsonObject = {
    operation_id: receipt.operation_id,
    expected_revision: receipt.expected_revision,
    action: receipt.action,
    ...(receipt.action === "edit" ? { message: receipt.message } : {}),
  };
  propagateObjectNumberTokens(receipt, request, turnParsed.numbers);
  const turn = turnParsed.value;
  const turnInput: JsonObject = {
    ...queuedTurnBase(turn),
    input_revision: turn.input_revision ?? 0,
    operations: turn._queue_operations ?? [],
  };
  let plan: JsonObject;
  try {
    plan = planQueuedChatMutation({
      session: sessionProjection(sessionParsed.value),
      turn: turnInput,
      request,
    });
  } catch {
    const quarantined = await quarantineCorruptQueuedMutationUnlocked(
      paths,
      tPath,
      ePath,
      turnParsed,
      QUEUED_TURN_MUTATION_INVALID_CODE,
      QUEUED_TURN_MUTATION_INVALID_ERROR,
    );
    return {
      outcome: "quarantined",
      turn: quarantined.turn,
      numbers: quarantined.numbers,
      errorCode: QUEUED_TURN_MUTATION_INVALID_CODE,
    };
  }
  if (plan.action === "reject") {
    const errorCode = String(plan.error_code);
    if (errorCode === "session_closed" || errorCode === "queue_steering_in_progress") {
      throwChatRuntimeError(errorCode);
    }
    const quarantined = await quarantineCorruptQueuedMutationUnlocked(
      paths,
      tPath,
      ePath,
      turnParsed,
      errorCode,
      QUEUED_TURN_MUTATION_INVALID_ERROR,
    );
    return {
      outcome: "quarantined",
      turn: quarantined.turn,
      numbers: quarantined.numbers,
      errorCode,
    };
  }
  if (plan.action !== "apply") {
    const quarantined = await quarantineCorruptQueuedMutationUnlocked(
      paths,
      tPath,
      ePath,
      turnParsed,
      "queue_mutation_recovery_conflict",
      QUEUED_TURN_MUTATION_INVALID_ERROR,
    );
    return {
      outcome: "quarantined",
      turn: quarantined.turn,
      numbers: quarantined.numbers,
      errorCode: "queue_mutation_recovery_conflict",
    };
  }
  const appliedReceipt = isRecord(plan.receipt) ? plan.receipt : receipt;
  const updatedTurn = await applyQueuedInputMutationUnlocked(
    paths,
    sessionId,
    turnId,
    sPath,
    tPath,
    mPath,
    ePath,
    sessionParsed,
    turnParsed,
    plan,
    appliedReceipt,
    turnParsed.numbers,
  );
  return { outcome: "recovered", turn: updatedTurn, numbers: turnParsed.numbers };
}

export async function mutateQueuedInput(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const request = isRecord(params.request) ? params.request : {};
  const requestNumbers = applySourceNumberTokens(request, params.source_number_tokens);
  const sPath = sessionPath(paths, sessionId);
  const tPath = turnPath(paths, sessionId, turnId);
  const mPath = messagesPath(paths, sessionId);
  const ePath = eventPath(paths, sessionId, turnId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(
    paths,
    [sPath, tPath, mPath, ePath],
    async () => {
      const sessionParsed = await loadSessionParsed(sPath, paths);
      const turnParsed = await loadTurnFromPath(tPath, paths);
      if (sessionParsed === null || turnParsed === null) {
        throwChatKeyError("chat turn was not found");
      }
      const session = sessionParsed.value;
      const turn = turnParsed.value;
      const turnInput: JsonObject = {
        ...queuedTurnBase(turn),
        input_revision: turn.input_revision ?? 0,
        operations: turn._queue_operations ?? [],
      };
      const plan = planQueuedChatMutation({
        session: sessionProjection(session),
        turn: turnInput,
        request,
      });
      if (plan.action === "reject") {
        throwChatRuntimeError(String(plan.error_code));
      }
      const receipt = isRecord(plan.receipt) ? plan.receipt : {};
      if (plan.action === "apply") {
        await applyQueuedInputMutationUnlocked(
          paths,
          sessionId,
          turnId,
          sPath,
          tPath,
          mPath,
          ePath,
          sessionParsed,
          turnParsed,
          plan,
          receipt,
          requestNumbers,
        );
      }
      return {
        result: {
          session_id: sessionId,
          queued_turn_id: turnId,
          operation_id: receipt.operation_id,
          action: receipt.action,
          input_revision: receipt.input_revision,
          status: "applied",
        },
        dropped_event_key: [sessionId, turnId],
      };
    },
    { heldLocks },
  );
}

export async function reorderQueuedTurns(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const validatedIds = validateReorderRequest(params.request);
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(
    paths,
    [sPath],
    async () => {
      const sessionParsed = await loadSessionParsed(sPath, paths);
      if (sessionParsed === null) {
        throwChatKeyError("chat session was not found");
      }
      const session = sessionParsed.value;
      const { rows } = await queuedTurnsUnlocked(paths, sessionId, {
        strict: true,
        includeReserved: true,
      });
      const plan = planQueuedChatReorder({
        session: sessionProjection(session),
        turns: rows.map((turn) => queuedTurnBase(turn)),
        request: { turn_ids: validatedIds },
      });
      if (plan.action === "reject") {
        throwChatRuntimeError(String(plan.error_code));
      }
      const nextOrder = Array.isArray(plan.turn_ids)
        ? plan.turn_ids.map((tid) => String(tid))
        : [];
      session.queue_order = nextOrder;
      session.updated_at = utcNowIso();
      await atomicWriteChatJson(sPath, session, {
        preserveMode: true,
        numbers: sessionParsed.numbers,
        paths,
      });
      return { result: { session_id: sessionId, turn_ids: nextOrder } };
    },
    { heldLocks },
  );
}

export async function writeQueueSteering(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const rawTurn = isRecord(params.turn) ? params.turn : {};
  const turn: JsonObject = { ...rawTurn };
  const plan = isRecord(params.plan) ? params.plan : {};
  const rawTurnNumbers = applySourceNumberTokens(rawTurn, params.source_number_tokens);
  propagateObjectNumberTokens(rawTurn, turn, rawTurnNumbers);
  const action = String(plan.action ?? "");
  if (action !== "dispatch" && action !== "complete" && action !== "release") {
    const out: JsonObject = { turn };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, rawTurnNumbers),
    };
  }
  const reservation = isRecord(plan.reservation) ? { ...plan.reservation } : {};
  const turnId = String(turn.turn_id ?? "");
  const sPath = sessionPath(paths, sessionId);
  const tPath = turnPath(paths, sessionId, turnId);
  const ePath = eventPath(paths, sessionId, turnId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(
    paths,
    [sPath, tPath, ePath],
    async () => {
      const updatedTurn: JsonObject = { ...turn, _queue_steering: reservation };
      propagateObjectNumberTokens(turn, updatedTurn, rawTurnNumbers);
      if (action === "complete") {
        const response: JsonObject = {
          schema_version: "loopx_chat_agent_response_v0",
          message: "",
          proposals: [],
          protected_action: null,
          gate: null,
        };
        updatedTurn.status = "completed";
        updatedTurn.completed_at = updatedTurn.completed_at || utcNowIso();
        updatedTurn.response = response;
      }
      await atomicWriteChatJson(tPath, updatedTurn, {
        preserveMode: true,
        numbers: rawTurnNumbers,
        paths,
      });
      if (action === "complete") {
        const payload: JsonObject = {
          steered_into_turn_id: reservation.target_turn_id,
          response: updatedTurn.response,
        };
        const { rows: existingEvents, numbers: existingEventNumbers } = await readJsonlParsed(
          ePath,
          { raiseOnError: false, paths },
        );
        const hasEvent = existingEvents.some(
          (e) =>
            e.kind === "turn.completed" &&
            jsonDeepEqualWithNumbers(e.payload, existingEventNumbers, payload, rawTurnNumbers),
        );
        if (!hasEvent) {
          await appendEventsUnderLock(
            ePath,
            [{ kind: "turn.completed", payload }],
            undefined,
            paths,
          );
        }
      }
      const out: JsonObject = { turn: updatedTurn };
      return {
        ...out,
        dropped_event_key: action === "complete" ? [sessionId, turnId] : null,
        source_number_tokens: collectOutputNumberTokens(out, rawTurnNumbers),
      };
    },
    { heldLocks },
  );
}

export async function completeRecoveredTerminalization(
  params: JsonObject,
): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const session = isRecord(params.session) ? params.session : null;
  const turn = isRecord(params.turn) ? params.turn : null;
  const recoveryMessages = isRecord(params.recovery_messages) ? params.recovery_messages : {};
  const heldLocks = parseHeldLocks(params.held_locks);

  if (session === null || turn === null || turn.status !== "failed") {
    return { ok: true };
  }
  const code = String(turn.error_code ?? "");
  const message =
    typeof recoveryMessages[code] === "string" ? (recoveryMessages[code] as string) : null;
  if (message === null) {
    return { ok: true };
  }
  const sPath = sessionPath(paths, sessionId);
  const tPath = turnPath(paths, sessionId, turnId);
  const mPath = messagesPath(paths, sessionId);
  const ePath = eventPath(paths, sessionId, turnId);

  if (code === QUEUED_TURN_ATTACHMENTS_INVALID_CODE) {
    if (turn.error !== message) return { ok: true };
    if (await hasTurnFailedEventUnlocked(paths, ePath, code, message)) return { ok: true };
    await withChatLocks(
      paths,
      [tPath, ePath],
      async () => {
        const currentParsed = await loadTurnFromPath(tPath, paths);
        const current = currentParsed?.value;
        if (
          !current ||
          current.status !== "failed" ||
          current.error_code !== code ||
          current.error !== message
        ) {
          return;
        }
        await ensureTurnFailedEventUnlocked(paths, ePath, code, message);
      },
      { heldLocks },
    );
    return { ok: true, dropped_event_key: [sessionId, turnId] };
  }

  if (session.session_mode !== CHAT_SESSION_MODE_MANAGED) return { ok: true };
  if (code !== "server_restarted" && turn.error !== message) return { ok: true };

  await withChatLocks(
    paths,
    [sPath, mPath, ePath],
    async () => {
      await ensureTurnFailedEventUnlocked(paths, ePath, code, message);
      const { rows: msgRows } = await readJsonlParsed(mPath, { raiseOnError: false, paths });
      const hasErrorMsg = msgRows.some(
        (item) => item.turn_id === turnId && item.role === "error" && item.text === message,
      );
      if (!hasErrorMsg) {
        await appendMessageUnderLock(paths, sessionId, {
          role: "error",
          text: message,
          turnId,
        });
      }
      if (session.active_turn_id === turnId) {
        const freshSessionParsed = await loadSessionParsed(sPath, paths);
        const freshSession = freshSessionParsed?.value;
        if (freshSession && freshSession.active_turn_id === turnId) {
          freshSession.status = "ready";
          freshSession.active_turn_id = null;
          freshSession.updated_at = utcNowIso();
          freshSession.last_activity_at = String(turn.completed_at ?? utcNowIso());
          freshSession.last_error_code = code;
          await atomicWriteChatJson(sPath, freshSession, {
            preserveMode: true,
            numbers: freshSessionParsed.numbers,
            paths,
          });
        }
      }
    },
    { heldLocks },
  );
  return { ok: true, dropped_event_key: [sessionId, turnId] };
}

export async function createQueuedTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = dirOpaqueId(requireNonEmptyString(params.session_id, "session_id"), "session_id");
  const clientId = opaqueId(params.client_turn_id, "client_turn_id");
  const message = String(params.message ?? "");
  const originId = opaqueId(params.origin ?? "external", "origin");
  const goalInstanceToken =
    params.goal_instance_id === null || params.goal_instance_id === undefined
      ? null
      : opaqueId(params.goal_instance_id, "goal_instance_id");
  const ttlSeconds =
    typeof params.ttl_seconds === "number" && Number.isFinite(params.ttl_seconds)
      ? Math.max(1, Math.trunc(params.ttl_seconds))
      : null;
  const maxPending =
    typeof params.max_pending === "number" && Number.isSafeInteger(params.max_pending)
      ? params.max_pending
      : 20;
  const normalizedAttachments = Array.isArray(params.attachments)
    ? (params.attachments as JsonObject[])
    : [];
  const attachmentsPayload = normalizedAttachments.length > 0 ? normalizedAttachments : null;
  const normalizedUploads = Array.isArray(params.uploads)
    ? (params.uploads as JsonObject[])
    : null;
  const externalAgentTarget = isRecord(params.external_agent_target)
    ? params.external_agent_target
    : null;
  const collaborationRequest = isRecord(params.collaboration_request)
    ? params.collaboration_request
    : null;
  const managedInstruction = isRecord(params.managed_instruction)
    ? params.managed_instruction
    : null;
  const requireValidatedSession = params.require_validated_session === true;
  const validatedSession = isRecord(params.validated_session)
    ? params.validated_session
    : null;
  const inputNumbers = applySourceNumberTokens(
    {
      attachments: normalizedAttachments,
      uploads: normalizedUploads,
      external_agent_target: externalAgentTarget,
      collaboration_request: collaborationRequest,
      managed_instruction: managedInstruction,
      validated_session: validatedSession,
    },
    params.source_number_tokens,
  );

  if (attachmentsPayload) {
    validateTurnEnvelope({ message, attachments: attachmentsPayload });
  }

  const sPath = sessionPath(paths, sessionId);
  await assertContainedNonSymlink(paths, sPath);
  return await withChatLocks(
    paths,
    [paths.runtimeActivationPath, sPath],
    async () => {
      const turnsDir = join(sessionDir(paths, sessionId), "turns");
      await assertContainedNonSymlink(paths, turnsDir);
      const names = await listDirSafe(turnsDir);
      let existingParsed: { value: JsonObject; numbers: SourceNumbers } | null = null;
      const queuedCandidates: JsonObject[] = [];
      for (const name of names) {
        if (!name.endsWith(".json") || name.endsWith(".events.json")) continue;
        const stem = name.slice(0, -".json".length);
        const fullPath = join(turnsDir, name);
        let parsed: { value: JsonObject; numbers: SourceNumbers };
        try {
          parsed = await readStrictTurnState(fullPath, sessionId, stem, paths);
        } catch {
          throwChatAcceptanceReadError(
            "Existing Chat Turn state could not be verified; retry the same client_turn_id.",
          );
        }
        const row = parsed.value;
        if (row.client_turn_id === clientId) {
          existingParsed = parsed;
          break;
        }
        if (row.status === "queued") {
          queuedCandidates.push(row);
        }
      }

      if (existingParsed !== null) {
        const existing = existingParsed.value;
        const existingLoopxRequest = isRecord(existing.loopx_request)
          ? existing.loopx_request
          : null;
        if (
          managedInstruction !== null ||
          existingLoopxRequest?.work_kind === "owner_instruction"
        ) {
          if (
            !jsonDeepEqualWithNumbers(
              existingLoopxRequest,
              existingParsed.numbers,
              managedInstruction,
              inputNumbers,
            )
          ) {
            throwChatValueError("managed instruction identity changed");
          }
        }
        const replayCheck: JsonObject = {
          message,
          attachments: attachmentsPayload,
          uploads: normalizedUploads,
          origin: originId,
          external_agent_target: externalAgentTarget,
          ...(collaborationRequest !== null
            ? { collaboration_request: collaborationRequest }
            : {}),
        };
        const existingForReplay: JsonObject = {
          ...existing,
          message: Object.hasOwn(existing, "_queue_original_message")
            ? existing._queue_original_message
            : existing.message,
        };
        propagateObjectNumberTokens(existing, existingForReplay, existingParsed.numbers);
        requireMatchingReplay(
          existingForReplay,
          "client_turn_id",
          replayCheck,
          existingParsed.numbers,
          inputNumbers,
        );
        if (!Object.hasOwn(existing, "_acceptance")) {
          const ePath = eventPath(paths, sessionId, String(existing.turn_id));
          await withChatLocks(paths, [ePath], () =>
            recoverQueuedTurnInputUnlocked(paths, sessionId, existing, existingParsed.numbers, {
              appendMessage: false,
            }),
          );
        }
        const out: JsonObject = { turn: existing, created: false };
        return {
          ...out,
          source_number_tokens: collectOutputNumberTokens(out, existingParsed.numbers),
        };
      }

      const sessionParsed = await loadSessionParsed(sPath, paths);
      if (sessionParsed === null || sessionParsed.value.status === "closed") {
        throwChatKeyError("chat session was not found");
      }
      const session = sessionParsed.value;
      if (
        requireValidatedSession &&
        (validatedSession === null ||
          !jsonDeepEqualWithNumbers(
            validatedSession,
            inputNumbers,
            session,
            sessionParsed.numbers,
          ))
      ) {
        const out: JsonObject = { retry_validate_session: true, session };
        return {
          ...out,
          source_number_tokens: collectOutputNumberTokens(out, sessionParsed.numbers),
        };
      }

      const nowMs = Date.now();
      const nowIso = new Date(nowMs).toISOString();
      const activeTurnId = String(session.active_turn_id ?? "");
      const filteredCandidates = queuedCandidates.filter(
        (row) => String(row.turn_id ?? "") !== activeTurnId,
      );
      let queuedCount = 0;
      if (filteredCandidates.length > 0) {
        const mutationReserved = filteredCandidates.filter(
          (row) => row._queue_mutation !== null && row._queue_mutation !== undefined,
        );
        const nonMutation = filteredCandidates.filter(
          (row) => row._queue_mutation === null || row._queue_mutation === undefined,
        );
        queuedCount = mutationReserved.length;
        if (nonMutation.length > 0) {
          const { turnIds } = selectQueuedTurnsInProcess(nonMutation, activeTurnId, {
            includeReserved: true,
            capacityAt: nowIso,
            sessionStatus: typeof session.status === "string" ? session.status : null,
          });
          queuedCount += nonMutation.filter(
            (row) => typeof row.turn_id === "string" && turnIds.has(row.turn_id),
          ).length;
        }
      }
      if (queuedCount >= maxPending) {
        throwChatRuntimeError("session_queue_full");
      }

      const turnId = randomUUID().replaceAll("-", "");
      const expiresAt =
        ttlSeconds !== null ? new Date(nowMs + ttlSeconds * 1000).toISOString() : null;
      const payload: JsonObject = {
        schema_version: CHAT_TURN_SCHEMA_VERSION,
        turn_id: turnId,
        session_id: sessionId,
        ...(goalInstanceToken !== null ? { goal_instance_id: goalInstanceToken } : {}),
        client_turn_id: clientId,
        status: "queued",
        ...(externalAgentTarget !== null
          ? { external_agent_target: externalAgentTarget }
          : {}),
        ...(collaborationRequest !== null
          ? { collaboration_request: collaborationRequest }
          : {}),
        message,
        ...(normalizedAttachments.length > 0 ? { attachments: normalizedAttachments } : {}),
        ...(normalizedUploads !== null && normalizedUploads.length > 0
          ? { uploads: normalizedUploads }
          : {}),
        origin: originId,
        upstream_turn_id: null,
        response: null,
        error_code: null,
        error: null,
        created_at: nowIso,
        expires_at: expiresAt,
        started_at: null,
        first_event_at: null,
        completed_at: null,
        last_activity_at: nowIso,
        delta_count: 0,
        sse_reconnect_count: 0,
        ...(managedInstruction !== null
          ? { loopx_execution: true, loopx_request: managedInstruction }
          : {}),
      };
      const tPath = turnPath(paths, sessionId, turnId);
      const ePath = eventPath(paths, sessionId, turnId);
      await atomicWriteChatJson(tPath, payload, { numbers: inputNumbers, paths });
      session.last_activity_at = nowIso;
      session.updated_at = utcNowIso();
      await atomicWriteChatJson(sPath, session, {
        preserveMode: true,
        numbers: sessionParsed.numbers,
        paths,
      });
      // Defer appending the user message to messages.jsonl until the queued
      // Turn is claimed for execution (or steered into the active Turn), keeping
      // transcript order aligned with execution order.
      await withChatLocks(paths, [ePath], () =>
        appendEventsUnderLock(
          ePath,
          [{ kind: "turn.queued", payload: { delivery_mode: "session_queue" } }],
          undefined,
          paths,
        ),
      );
      const out: JsonObject = { turn: payload, created: true };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, inputNumbers),
      };
    },
  );
}

export async function settleExpiredQueuedTurnsUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  nowMs: number,
  options: {
    recoverMutations?: boolean;
    requireIdle?: boolean;
    sessionParsed?: { value: JsonObject; numbers: SourceNumbers };
  } = {},
): Promise<{ turns: JsonObject[]; numbers: SourceNumbers; droppedKeys: [string, string][] }> {
  const liveTurns: JsonObject[] = [];
  const liveNumbers: SourceNumbers = new WeakMap();
  const droppedKeys: [string, string][] = [];

  if (options.recoverMutations === true) {
    const sPath = sessionPath(paths, sessionId);
    const sessionParsed = options.sessionParsed ?? (await loadSessionParsed(sPath, paths));
    if (!sessionParsed || sessionParsed.value.status === "closed") {
      return { turns: liveTurns, numbers: liveNumbers, droppedKeys };
    }
    const { rows: candidates } = await listOrderedQueuedTurnCandidatesUnlocked(paths, sessionId, {
      includeReserved: true,
      allowInvalidMutation: true,
    });
    for (const turn of candidates) {
      if (isPendingSteeringTurn(turn)) continue;
      const turnId = String(turn.turn_id);
      const tPath = turnPath(paths, sessionId, turnId);
      const mPath = messagesPath(paths, sessionId);
      const ePath = eventPath(paths, sessionId, turnId);
      await withChatLocks(paths, [tPath, mPath, ePath], async () => {
        let parsed = await loadTurnFromPath(tPath, paths);
        let current = parsed?.value ?? null;
        if (!current || !parsed || current.status !== "queued") return;
        const claimPlan = planQueuedChatClaim({
          active_turn_id: String(sessionParsed.value.active_turn_id ?? "") || null,
          turn: {
            turn_id: current.turn_id,
            status: current.status,
            goal_instance_id: current.goal_instance_id ?? null,
            mutation: current._queue_mutation ?? null,
            reservation: current._queue_steering ?? null,
          },
        });
        if (claimPlan.action === "skip") return;
        if (claimPlan.action === "quarantine_mutation") {
          await quarantineCorruptQueuedMutationUnlocked(
            paths,
            tPath,
            ePath,
            parsed,
            claimPlan.error_code,
            claimPlan.error,
          );
          dropHistoryCacheForSession(paths, sessionId);
          droppedKeys.push([sessionId, turnId]);
          return;
        }
        if (claimPlan.action === "recover_mutation") {
          const recovered = await recoverOrphanedQueuedMutationUnlocked(
            paths,
            sessionId,
            turnId,
            sPath,
            tPath,
            mPath,
            ePath,
            sessionParsed,
            parsed,
            claimPlan.receipt,
          );
          dropHistoryCacheForSession(paths, sessionId);
          droppedKeys.push([sessionId, turnId]);
          if (recovered.outcome === "quarantined" || recovered.turn.status !== "queued") {
            return;
          }
          current = recovered.turn;
          parsed = { value: recovered.turn, numbers: recovered.numbers };
        }
        if (await expireTurnIfDueUnlocked(paths, tPath, ePath, current, parsed.numbers, nowMs)) {
          droppedKeys.push([sessionId, turnId]);
          return;
        }
        copySourceNumbersForTree(current, parsed.numbers, liveNumbers);
        liveTurns.push(current);
      });
    }
    return { turns: liveTurns, numbers: liveNumbers, droppedKeys };
  }

  const { rows: candidates } = await queuedTurnsUnlocked(paths, sessionId,
    options.requireIdle ? { strict: true, includeReserved: true } : {}).catch((error: unknown) => {
      // Preserve the original admission conflict for unreadable Turn records.
      // Errors writing expiry receipts below remain storage failures.
      if (options.requireIdle && error instanceof EffectRuntimeRequestError &&
          (error.code === CHAT_ERROR_CODES.os || error.code === CHAT_ERROR_CODES.value)) {
        throwChatRuntimeError("managed_session_changed");
      }
      throw error;
    });
  // Handoff holds the session lock. Use the same strict snapshot for admission
  // and expiry. A reserved input still blocks even past its ordinary expiry.
  if (options.requireIdle && selectQueuedTurnsInProcess(candidates, null, {
    includeReserved: true, capacityAt: new Date(nowMs).toISOString(),
  }).turnIds.size) {
    throwChatRuntimeError("managed_session_changed");
  }
  for (const turn of candidates) {
    const turnId = String(turn.turn_id);
    const tPath = turnPath(paths, sessionId, turnId);
    const ePath = eventPath(paths, sessionId, turnId);
    await withChatLocks(paths, [tPath, ePath], async () => {
      const parsed = await loadTurnFromPath(tPath, paths);
      const current = parsed?.value;
      if (!current || current.status !== "queued") return;
      if (await expireTurnIfDueUnlocked(paths, tPath, ePath, current, parsed.numbers, nowMs)) {
        droppedKeys.push([sessionId, turnId]);
        return;
      }
      copySourceNumbersForTree(current, parsed.numbers, liveNumbers);
      liveTurns.push(current);
    });
  }
  return { turns: liveTurns, numbers: liveNumbers, droppedKeys };
}

export async function settleExpiredQueuedTurns(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const nowMs = parseInstantMs(params.now) ?? Date.now();
  const recoverMutations = params.recover_mutations === true;
  const heldLocks = parseHeldLocks(params.held_locks);
  const settled = recoverMutations
    ? await withChatLocks(
        paths,
        [sessionPath(paths, sessionId)],
        () => settleExpiredQueuedTurnsUnlocked(paths, sessionId, nowMs, { recoverMutations: true }),
        { heldLocks },
      )
    : await settleExpiredQueuedTurnsUnlocked(paths, sessionId, nowMs);
  const out: JsonObject = { turns: settled.turns };
  return {
    ...out,
    dropped_keys: settled.droppedKeys,
    source_number_tokens: collectOutputNumberTokens(out, settled.numbers),
  };
}

export async function failUnrecoverableQueuedTurnUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
  errorCode: string,
  errorText: string,
): Promise<{ turn: JsonObject | null; numbers: SourceNumbers }> {
  const tPath = turnPath(paths, sessionId, turnId);
  const ePath = eventPath(paths, sessionId, turnId);
  return await withChatLocks(paths, [tPath, ePath], async () => {
    const parsed = await loadTurnFromPath(tPath, paths);
    const current = parsed?.value;
    if (!current || current.status !== "queued") {
      return { turn: null, numbers: new WeakMap() };
    }
    const completed = utcNowIso();
    current.status = "failed";
    current.error_code = errorCode;
    current.error = errorText;
    current.completed_at = completed;
    current.last_activity_at = completed;
    await atomicWriteChatJson(tPath, current, {
      preserveMode: true,
      numbers: parsed.numbers,
      paths,
    });
    await ensureTurnFailedEventUnlocked(paths, ePath, errorCode, errorText);
    return { turn: current, numbers: parsed.numbers };
  });
}

export async function failUnrecoverableQueuedTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = String(params.session_id);
  const turnId = String(params.turn_id);
  const errorCode = String(params.error_code ?? "");
  const errorText = String(params.error ?? "");
  const { turn: current, numbers } = await failUnrecoverableQueuedTurnUnlocked(
    paths,
    sessionId,
    turnId,
    errorCode,
    errorText,
  );
  if (!current) {
    return { turn: null };
  }
  const out: JsonObject = { turn: current };
  return {
    ...out,
    dropped_event_key: [sessionId, turnId],
    source_number_tokens: collectOutputNumberTokens(out, numbers),
  };
}

export function attachmentRecoveryErrorCode(): string {
  return QUEUED_TURN_ATTACHMENTS_INVALID_CODE;
}
