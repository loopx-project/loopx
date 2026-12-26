import { createHash, randomUUID } from "node:crypto";
import { join } from "node:path";
import type { JsonObject } from "../effect_program.ts";
import type { SourceNumbers } from "../runtime_decode.ts";
import {
  planQueuedChatClaim,
} from "../turn_driver/chat_queue_steering.ts";
import {
  CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA,
  CHAT_TURN_ACCEPTANCE_REQUEST_SCHEMA,
  planChatTurnAcceptance,
} from "../turn_driver/chat_turn_acceptance.ts";
import {
  expireTurnIfDueUnlocked,
  listOrderedQueuedTurnCandidatesUnlocked,
  quarantineCorruptQueuedMutationUnlocked,
  recoverOrphanedQueuedMutationUnlocked,
  recoverQueuedTurnInputUnlocked,
  failUnrecoverableQueuedTurnUnlocked,
} from "./chat_ingress_queue_store.ts";
import {
  CHAT_TURN_SCHEMA_VERSION,
  QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
  TERMINAL_TURN_STATES,
  appendEventsUnderLock,
  appendMessageUnderLock,
  applySourceNumberTokens,
  assertContainedNonSymlink,
  atomicWriteChatJson,
  chatStorePaths,
  collectOutputNumberTokens,
  copySourceNumbersForTree,
  dirOpaqueId,
  eventPath,
  isRecord,
  listDirSafe,
  loadSessionFromPath,
  loadSessionParsed,
  loadTurnFromPath,
  messagesPath,
  opaqueId,
  parseHeldLocks,
  readChatJsonParsed,
  readJsonlParsed,
  readStrictTurnState,
  sessionDir,
  sessionPath,
  throwChatAcceptanceReadError,
  throwChatKeyError,
  throwChatRuntimeError,
  throwChatTurnPreconditionFailedError,
  throwChatTurnReplayConflictError,
  throwChatValueError,
  turnPath,
  utcNowIso,
  withChatLocks,
} from "./chat_store_io.ts";
import { dropHistoryCacheForSession, readPagedHistoryMessagesUnlocked } from "./chat_session_history.ts";

function compareUnicodeCodePoints(a: string, b: string): number {
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    const ca = a.codePointAt(i)!;
    const cb = b.codePointAt(j)!;
    if (ca !== cb) return ca < cb ? -1 : 1;
    i += ca > 0xffff ? 2 : 1;
    j += cb > 0xffff ? 2 : 1;
  }
  return a.length - b.length;
}

function formatPythonJsonFloat(n: number): string {
  if (!Number.isFinite(n)) throwChatValueError("non-finite JSON number");
  if (Object.is(n, -0)) return "-0.0";
  if (n === 0) return "0.0";
  const sign = n < 0 ? "-" : "";
  const [mantissa, expPart] = Math.abs(n).toExponential().split("e");
  const e = Number(expPart);
  const digits = mantissa.replace(".", "");
  if (e < -4 || e >= 16) {
    const expSign = e < 0 ? "-" : "+";
    return `${sign}${mantissa}e${expSign}${String(Math.abs(e)).padStart(2, "0")}`;
  }
  if (e >= digits.length - 1) {
    return `${sign}${digits}${"0".repeat(e - (digits.length - 1))}.0`;
  }
  if (e >= 0) {
    return `${sign}${digits.slice(0, e + 1)}.${digits.slice(e + 1)}`;
  }
  return `${sign}0.${"0".repeat(-e - 1)}${digits}`;
}

export function canonicalJsonWithNumbers(value: unknown, numbers?: SourceNumbers): string {
  if (value === null || value === undefined) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throwChatValueError("non-finite JSON number");
    if (Object.is(value, -0) || !Number.isInteger(value)) {
      return formatPythonJsonFloat(value);
    }
    return JSON.stringify(value);
  }
  if (typeof value === "string") return JSON.stringify(value);
  if (Array.isArray(value)) {
    const map = numbers?.get(value);
    const parts = value.map((item, idx) => {
      const tok = map?.get(String(idx));
      return tok !== undefined ? tok : canonicalJsonWithNumbers(item, numbers);
    });
    return `[${parts.join(",")}]`;
  }
  if (typeof value === "object") {
    const rec = value as JsonObject;
    const map = numbers?.get(rec);
    const keys = Object.keys(rec)
      .filter((k) => rec[k] !== undefined)
      .sort(compareUnicodeCodePoints);
    const parts = keys.map((k) => {
      const tok = map?.get(k);
      return `${JSON.stringify(k)}:${tok !== undefined ? tok : canonicalJsonWithNumbers(rec[k], numbers)}`;
    });
    return `{${parts.join(",")}}`;
  }
  throwChatValueError("unsupported JSON value");
}

function sha256Digest(raw: string): string {
  return `sha256:${createHash("sha256").update(raw, "utf8").digest("hex")}`;
}

function textDigest(value: unknown): string {
  if (typeof value !== "string") return "invalid";
  return sha256Digest(value);
}

function jsonDigest(value: unknown, numbers?: SourceNumbers): string {
  if (value === null || value === undefined) return sha256Digest("null");
  try {
    return sha256Digest(canonicalJsonWithNumbers(value, numbers));
  } catch {
    return "invalid";
  }
}

function attachmentDigest(
  attachments: unknown,
  uploads: unknown,
  numbers?: SourceNumbers,
): string {
  const hasUploads = Array.isArray(uploads) && uploads.length > 0;
  const normalizedAttachments =
    Array.isArray(attachments) && attachments.length > 0 ? attachments : null;
  if (!hasUploads) {
    return jsonDigest(normalizedAttachments, numbers);
  }
  const wrapper: JsonObject = {
    attachments: normalizedAttachments,
    uploads,
  };
  return jsonDigest(wrapper, numbers);
}

export async function preparedManagedTurnRequest(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = dirOpaqueId(params.session_id, "session_id");
  const turnToken =
    params.turn_id !== null && params.turn_id !== undefined
      ? opaqueId(params.turn_id, "turn_id")
      : null;
  const includeAcceptedQueued = params.include_accepted_queued === true;
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);
  return await withChatLocks(paths, [sPath], async () => {
    const session = await loadSessionFromPath(sPath, paths);
    const activeId = session?.active_turn_id ?? null;
    const turnsDir = join(sessionDir(paths, sessionId), "turns");
    await assertContainedNonSymlink(paths, turnsDir);
    const names = await listDirSafe(turnsDir);
    const prepared: { value: JsonObject; numbers: SourceNumbers }[] = [];
    for (const name of names) {
      if (!name.endsWith(".json") || name.endsWith(".events.json")) continue;
      const parsed = await readChatJsonParsed(join(turnsDir, name), paths);
      const payload = parsed.value;
      if (payload.schema_version !== CHAT_TURN_SCHEMA_VERSION) continue;
      const hasPrepared =
        Object.hasOwn(payload, "_acceptance") ||
        (includeAcceptedQueued &&
          payload.turn_id === activeId &&
          payload.status === "queued");
      if (!hasPrepared) continue;
      const matched =
        turnToken !== null
          ? payload.turn_id === turnToken
          : typeof payload.status === "string" && !TERMINAL_TURN_STATES.has(payload.status);
      if (matched) prepared.push(parsed);
    }
    if (prepared.length === 0) return { request: null };
    if (prepared.length !== 1) {
      throwChatValueError("chat turn acceptance state is inconsistent");
    }
    const turn = prepared[0].value;
    const numbers: SourceNumbers = new WeakMap();
    copySourceNumbersForTree(turn, prepared[0].numbers, numbers);
    const acceptance = turn._acceptance;
    let attachments: unknown;
    let displayMessage: unknown;
    if (acceptance === null || acceptance === undefined) {
      const history = await readPagedHistoryMessagesUnlocked(paths, sessionId, false);
      const matchingMsgs = history.rows.filter(
        (m) => m.turn_id === turn.turn_id && m.role === "user",
      );
      if (matchingMsgs.length !== 1) {
        throwChatValueError("chat turn acceptance state is inconsistent");
      }
      copySourceNumbersForTree(matchingMsgs[0], history.numbers, numbers);
      attachments = matchingMsgs[0].attachments ?? null;
      displayMessage = matchingMsgs[0].text;
    } else {
      if (
        !isRecord(acceptance) ||
        acceptance.schema_version !== CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA ||
        acceptance.phase !== "prepared"
      ) {
        throwChatValueError("chat turn acceptance state is inconsistent");
      }
      attachments = acceptance.attachments ?? null;
      displayMessage = acceptance.display_message;
    }
    if (typeof turn.message !== "string" || typeof displayMessage !== "string") {
      throwChatValueError("chat turn acceptance state is inconsistent");
    }
    if (
      attachments !== null &&
      attachments !== undefined &&
      (!Array.isArray(attachments) || attachments.some((item) => !isRecord(item)))
    ) {
      throwChatValueError("chat turn acceptance state is inconsistent");
    }
    const loopxExecution = Object.hasOwn(turn, "loopx_execution")
      ? turn.loopx_execution
      : false;
    const loopxRequest = Object.hasOwn(turn, "loopx_request")
      ? turn.loopx_request
      : null;
    if (
      typeof loopxExecution !== "boolean" ||
      (loopxRequest !== null && !isRecord(loopxRequest))
    ) {
      throwChatValueError("chat turn acceptance state is inconsistent");
    }
    const out: JsonObject = {
      request: {
        client_turn_id: opaqueId(turn.client_turn_id, "client_turn_id"),
        message: turn.message,
        attachments: attachments ?? null,
        origin: opaqueId(turn.origin, "origin"),
        display_message: displayMessage,
        loopx_execution: loopxExecution,
        loopx_request: loopxRequest,
      },
    };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, numbers),
    };
  }, { heldLocks });
}

function buildAcceptanceFacts(input: {
  sessionId: string;
  clientTurnId: string;
  message: string;
  displayMessage: string;
  attachments: JsonObject[] | null;
  uploads: JsonObject[] | null;
  origin: string;
  loopxExecution: boolean;
  loopxRequest: JsonObject | null;
  inputNumbers: SourceNumbers;
  candidateTurnId: string;
  candidateMessageId: string;
  acceptedAt: string;
  session: JsonObject | null;
  activeTurn: JsonObject | null;
  matchingTurn: JsonObject | null;
  matchingNumbers: SourceNumbers | undefined;
  turns: JsonObject[];
  messages: JsonObject[];
  messageNumbers: SourceNumbers;
  queuedEvents: JsonObject[];
  eventNumbers: SourceNumbers;
  queuedResume: JsonObject | null;
}): JsonObject {
  const turnFacts = (turn: JsonObject | null, nums?: SourceNumbers): JsonObject | null => {
    if (!turn) return null;
    const rawAcc = turn._acceptance;
    let acceptance: JsonObject | null = null;
    if (rawAcc !== null && rawAcc !== undefined) {
      acceptance = !isRecord(rawAcc)
        ? { schema_version: null }
        : {
            schema_version: rawAcc.schema_version ?? null,
            phase: rawAcc.phase ?? null,
            request_sha256: rawAcc.request_sha256 ?? null,
            message_id: rawAcc.message_id ?? null,
            display_message_sha256: textDigest(rawAcc.display_message),
            attachments_sha256: attachmentDigest(rawAcc.attachments, turn.uploads, nums),
          };
    }
    return {
      turn_id: turn.turn_id ?? null,
      client_turn_id: turn.client_turn_id ?? null,
      status: turn.status ?? null,
      execution_message_sha256: textDigest(turn.message),
      origin: turn.origin ?? null,
      loopx_execution: Boolean(turn.loopx_execution ?? false),
      loopx_request_sha256: jsonDigest(turn.loopx_request ?? null, nums),
      acceptance,
    };
  };
  const matchTid = input.matchingTurn ? String(input.matchingTurn.turn_id ?? "") : null;
  let transcriptCount = 0;
  let firstMsg: JsonObject | null = null;
  if (matchTid !== null) {
    for (const msg of input.messages) {
      if (msg.role === "user" && msg.turn_id === matchTid) {
        transcriptCount += 1;
        if (transcriptCount === 1) firstMsg = msg;
      }
    }
  }
  const transcript: JsonObject =
    transcriptCount === 1 && firstMsg
      ? {
          count: 1,
          message_id: firstMsg.message_id ?? null,
          display_message_sha256: textDigest(firstMsg.text),
          attachments_sha256: attachmentDigest(
            firstMsg.attachments,
            firstMsg.uploads,
            input.messageNumbers,
          ),
          origin: firstMsg.origin ?? null,
        }
      : { count: transcriptCount };

  let queuedEvCount = 0;
  let firstEv: JsonObject | null = null;
  for (const ev of input.queuedEvents) {
    if (ev.kind === "turn.queued") {
      queuedEvCount += 1;
      if (queuedEvCount === 1) firstEv = ev;
    }
  }
  const queuedEvent: JsonObject =
    queuedEvCount === 1 && firstEv
      ? { count: 1, payload_sha256: jsonDigest(firstEv.payload ?? null, input.eventNumbers) }
      : { count: queuedEvCount };

  let preparedCount = 0;
  let firstPrep: JsonObject | null = null;
  for (const t of input.turns) {
    if (
      Object.hasOwn(t, "_acceptance") &&
      (typeof t.status !== "string" || !TERMINAL_TURN_STATES.has(t.status))
    ) {
      preparedCount += 1;
      if (preparedCount === 1) firstPrep = t;
    }
  }
  const preparedTurn: JsonObject =
    preparedCount === 1 && firstPrep
      ? {
          count: 1,
          turn_id: firstPrep.turn_id ?? null,
          client_turn_id: firstPrep.client_turn_id ?? null,
        }
      : { count: preparedCount };

  return {
    schema_version: CHAT_TURN_ACCEPTANCE_REQUEST_SCHEMA,
    ...(input.queuedResume !== null ? { queued_resume: input.queuedResume } : {}),
    request: {
      session_id: input.sessionId,
      client_turn_id: input.clientTurnId,
      execution_message_sha256: textDigest(input.message),
      display_message_sha256: textDigest(input.displayMessage),
      attachments_sha256: attachmentDigest(
        input.attachments,
        input.uploads,
        input.inputNumbers,
      ),
      origin: input.origin,
      loopx_execution: input.loopxExecution,
      loopx_request_sha256: jsonDigest(input.loopxRequest, input.inputNumbers),
    },
    candidate: {
      turn_id: input.candidateTurnId,
      message_id: input.candidateMessageId,
      accepted_at: input.acceptedAt,
    },
    session: input.session
      ? {
          status: input.session.status ?? null,
          active_turn_id: input.session.active_turn_id ?? null,
        }
      : null,
    active_turn: input.activeTurn
      ? {
          turn_id: input.activeTurn.turn_id ?? null,
          status: input.activeTurn.status ?? null,
        }
      : null,
    matching_turn: turnFacts(input.matchingTurn, input.matchingNumbers),
    transcript,
    queued_event: queuedEvent,
    prepared_turn: preparedTurn,
  };
}

export async function acceptManagedTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = dirOpaqueId(params.session_id, "session_id");
  const clientId = opaqueId(params.client_turn_id, "client_turn_id");
  const origin = opaqueId(params.origin ?? "web", "origin");
  const executionMessage = String(params.message ?? "");
  const visibleMessage =
    params.display_message === null || params.display_message === undefined
      ? executionMessage
      : String(params.display_message);
  const inputNumbers = applySourceNumberTokens(params, params.source_number_tokens);
  const rawAttachments = Array.isArray(params.attachments)
    ? (params.attachments as JsonObject[])
    : null;
  const normalizedAttachments =
    rawAttachments && rawAttachments.length > 0 ? rawAttachments : null;
  const rawUploads = Array.isArray(params.uploads) ? (params.uploads as JsonObject[]) : null;
  const normalizedUploads = rawUploads && rawUploads.length > 0 ? rawUploads : null;
  const loopxExecution = params.loopx_execution === true;
  const loopxRequest = isRecord(params.loopx_request) ? params.loopx_request : null;
  const automaticContinuation =
    typeof params.automatic_continuation === "boolean"
      ? params.automatic_continuation
      : null;
  const managedWakeId =
    typeof params.managed_wake_id === "string" && params.managed_wake_id
      ? params.managed_wake_id
      : null;
  const expectedUpdatedAt =
    typeof params.expected_updated_at === "string" ? params.expected_updated_at : null;
  const resumeQueuedTurnId =
    typeof params.resume_queued_turn_id === "string"
      ? params.resume_queued_turn_id
      : null;
  const candidateTurnId = randomUUID().replaceAll("-", "");
  const candidateMessageId = randomUUID().replaceAll("-", "");
  const acceptedAt = utcNowIso();
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(paths, [paths.runtimeActivationPath, sPath], async () => {
    const turnsDir = join(sessionDir(paths, sessionId), "turns");
    await assertContainedNonSymlink(paths, turnsDir);
    const names = await listDirSafe(turnsDir);
    const hintTurnId =
      typeof params.hint_turn_id === "string" && params.hint_turn_id
        ? params.hint_turn_id
        : null;
    const turns: JsonObject[] = [];
    let existing: JsonObject | null = null;
    let existingNumbers: SourceNumbers | undefined;
    if (hintTurnId !== null && resumeQueuedTurnId === null) {
      const hintPath = turnPath(paths, sessionId, hintTurnId);
      try {
        const hintParsed = await readStrictTurnState(hintPath, sessionId, hintTurnId, paths);
        const h = hintParsed.value;
        if (
          h.schema_version === CHAT_TURN_SCHEMA_VERSION &&
          h.session_id === sessionId &&
          h.turn_id === hintTurnId &&
          h.client_turn_id === clientId &&
          typeof h.status === "string" &&
          TERMINAL_TURN_STATES.has(h.status) &&
          !Object.hasOwn(h, "_acceptance")
        ) {
          existing = h;
          existingNumbers = hintParsed.numbers;
          turns.push(h);
        }
      } catch {
        // Fall through to strict directory scan when hint is stale or unreadable.
      }
    }
    if (existing === null) {
      for (const name of names) {
      if (!name.endsWith(".json") || name.endsWith(".events.json")) continue;
      const stem = name.slice(0, -".json".length);
      const tFile = join(turnsDir, name);
      let parsed;
      try {
        parsed = await readStrictTurnState(tFile, sessionId, stem, paths);
      } catch {
        throwChatAcceptanceReadError(
          "Existing Chat Turn state could not be verified; retry the same client_turn_id.",
        );
      }
      const turn = parsed.value;
      if (existing === null && turn.client_turn_id === clientId) {
        if (
          turn.schema_version !== CHAT_TURN_SCHEMA_VERSION ||
          turn.session_id !== sessionId ||
          turn.turn_id !== stem ||
          turn.client_turn_id !== clientId
        ) {
          throwChatAcceptanceReadError(
            "Matched Chat Turn is unavailable; retry the same client_turn_id.",
          );
        }
        existing = turn;
        existingNumbers = parsed.numbers;
        if (
          typeof turn.status === "string" &&
          TERMINAL_TURN_STATES.has(turn.status) &&
          !Object.hasOwn(turn, "_acceptance")
        ) {
          turns.push(turn);
          break;
        }
      }
        turns.push(turn);
      }
    }
    const sessionParsed = await loadSessionParsed(sPath, paths);
    const session = sessionParsed?.value ?? null;
    const activeTurnId =
      session && typeof session.active_turn_id === "string" ? session.active_turn_id : "";
    const activeParsed = activeTurnId
      ? await loadTurnFromPath(turnPath(paths, sessionId, activeTurnId), paths)
      : null;
    const existingTurnId =
      existing && typeof existing.turn_id === "string" ? existing.turn_id : null;
    const msgResult = await readPagedHistoryMessagesUnlocked(
      paths,
      sessionId,
      resumeQueuedTurnId !== null,
    );
    let evResult: { rows: JsonObject[]; numbers: SourceNumbers } = {
      rows: [],
      numbers: new WeakMap<object, Map<string, string>>(),
    };
    if (existingTurnId !== null) {
      const ePath = eventPath(paths, sessionId, existingTurnId);
      await assertContainedNonSymlink(paths, ePath);
      evResult = await readJsonlParsed(ePath, {
        strict: resumeQueuedTurnId !== null,
        raiseOnError: resumeQueuedTurnId !== null,
        paths,
      });
    }

    let queuedResume: JsonObject | null = null;
    if (resumeQueuedTurnId !== null) {
      if (
        !session ||
        !expectedUpdatedAt ||
        session.updated_at !== expectedUpdatedAt
      ) {
        throwChatTurnPreconditionFailedError("chat session changed before recovery");
      }
      const turn = existing ?? {};
      queuedResume = {
        turn_id: resumeQueuedTurnId,
        session_mode: session.session_mode ?? null,
        adapter_kind: session.adapter_kind ?? null,
        managed_member: Boolean(session.managed_agent_id),
        last_error_code: session.last_error_code ?? null,
        continue_goal: session.continue_goal ?? null,
        queued_count: turns.filter((t) => t.status === "queued").length,
        client_count: turns.filter((t) => t.client_turn_id === clientId).length,
        event_count: evResult.rows.length,
        message_count: msgResult.rows.filter((m) => m.turn_id === turn.turn_id).length,
        has_files: Boolean(turn.attachments || turn.uploads),
        execution: {
          started_at: turn.started_at != null,
          first_event_at: turn.first_event_at != null,
          completed_at: turn.completed_at != null,
          upstream_turn_id: turn.upstream_turn_id != null,
          response: turn.response != null,
          error_code: turn.error_code != null,
          error: turn.error != null,
        },
        delta_count: turn.delta_count ?? null,
      };
    }

    const facts = buildAcceptanceFacts({
      sessionId,
      clientTurnId: clientId,
      message: executionMessage,
      displayMessage: visibleMessage,
      attachments: normalizedAttachments,
      uploads: normalizedUploads,
      origin,
      loopxExecution,
      loopxRequest,
      inputNumbers,
      candidateTurnId,
      candidateMessageId,
      acceptedAt,
      session,
      activeTurn: activeParsed?.value ?? null,
      matchingTurn: existing,
      matchingNumbers: existingNumbers,
      turns,
      messages: msgResult.rows,
      messageNumbers: msgResult.numbers,
      queuedEvents: evResult.rows,
      eventNumbers: evResult.numbers,
      queuedResume,
    });
    const plan = planChatTurnAcceptance(facts);
    if (plan.kind === "rejected") {
      if (plan.code === "session_not_found" || plan.code === "session_closed") {
        throwChatKeyError("chat session was not found");
      }
      if (plan.code === "request_conflict") {
        throwChatTurnReplayConflictError("client_turn_id already belongs to a different request");
      }
      if (plan.code === "active_turn_conflict") {
        throwChatRuntimeError(plan.active_turn_id || "chat session already has an active turn");
      }
      if (plan.code === "original_request_unavailable") {
        throwChatValueError("client_turn_id original request is unavailable");
      }
      throwChatTurnReplayConflictError("chat turn acceptance state is inconsistent");
    }

    const dispatchRequired = plan.dispatch.kind === "required";
    const dispatchReason =
      plan.dispatch.kind === "not_required" ? plan.dispatch.reason : null;
    if (resumeQueuedTurnId !== null) {
      if (
        plan.resumed_turn_id !== resumeQueuedTurnId ||
        plan.turn_id !== resumeQueuedTurnId ||
        plan.disposition !== "replayed" ||
        !dispatchRequired
      ) {
        throwChatTurnPreconditionFailedError("the original queued Turn could not be verified");
      }
    } else if (
      expectedUpdatedAt !== null &&
      dispatchRequired &&
      (!session ||
        session.updated_at !== expectedUpdatedAt ||
        turns.some((t) => t.status === "queued"))
    ) {
      throwChatTurnPreconditionFailedError("chat session changed before launch");
    }

    let turnPayload: JsonObject;
    let turnNumbers: SourceNumbers;
    const droppedKeys: [string, string][] = [];
    if (plan.writes.prepare_turn) {
      if (plan.turn_id !== candidateTurnId) {
        throwChatValueError("chat turn acceptance selected an invalid candidate");
      }
      turnPayload = {
        schema_version: CHAT_TURN_SCHEMA_VERSION,
        turn_id: candidateTurnId,
        session_id: sessionId,
        client_turn_id: clientId,
        status: "queued",
        message: executionMessage,
        origin,
        ...(normalizedUploads ? { uploads: normalizedUploads } : {}),
        upstream_turn_id: null,
        response: null,
        error_code: null,
        error: null,
        created_at: acceptedAt,
        started_at: null,
        first_event_at: null,
        completed_at: null,
        last_activity_at: acceptedAt,
        delta_count: 0,
        sse_reconnect_count: 0,
        ...(loopxExecution ? { loopx_execution: true, loopx_request: loopxRequest } : {}),
        ...(loopxExecution && managedWakeId ? { _managed_wake_id: managedWakeId } : {}),
        ...(loopxExecution && automaticContinuation !== null
          ? { _automatic_continuation: automaticContinuation }
          : {}),
        _acceptance: {
          schema_version: CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA,
          phase: "prepared",
          request_sha256: plan.request_sha256,
          message_id: plan.message_id,
          display_message: visibleMessage,
          attachments: normalizedAttachments,
        },
      };
      turnNumbers = inputNumbers;
      await atomicWriteChatJson(turnPath(paths, sessionId, candidateTurnId), turnPayload, {
        numbers: turnNumbers,
        paths,
      });
    } else {
      if (!existing || plan.turn_id !== existingTurnId) {
        throwChatValueError("chat turn acceptance selected an invalid replay");
      }
      turnPayload = existing;
      turnNumbers = existingNumbers ?? new WeakMap();
    }

    if (plan.writes.activate_session) {
      if (!session || !sessionParsed) {
        throwChatKeyError("chat session was not found");
      }
      session.status = "busy";
      session.active_turn_id = plan.turn_id;
      session.last_activity_at = acceptedAt;
      session.updated_at = utcNowIso();
      await atomicWriteChatJson(sPath, session, {
        preserveMode: true,
        numbers: sessionParsed.numbers,
        paths,
      });
    }
    if (plan.writes.append_message) {
      const mPath = messagesPath(paths, sessionId);
      await withChatLocks(paths, [mPath], () =>
        appendMessageUnderLock(
          paths,
          sessionId,
          {
            role: "user",
            text: visibleMessage,
            turnId: plan.turn_id,
            attachments: normalizedAttachments,
            uploads: normalizedUploads,
            origin,
            messageId: plan.message_id,
          },
          inputNumbers,
        ),
      );
      dropHistoryCacheForSession(paths, sessionId);
    }
    if (plan.writes.append_queued_event) {
      const ePath = eventPath(paths, sessionId, plan.turn_id);
      await withChatLocks(paths, [ePath], () =>
        appendEventsUnderLock(ePath, [{ kind: "turn.queued", payload: {} }], undefined, paths),
      );
      droppedKeys.push([sessionId, plan.turn_id]);
    }
    const targetTurnPath = turnPath(paths, sessionId, plan.turn_id);
    if (plan.writes.settle_turn) {
      const settled = await withChatLocks(paths, [targetTurnPath], async () => {
        const cur = await loadTurnFromPath(targetTurnPath, paths);
        if (!cur) throwChatValueError("chat turn acceptance state is inconsistent");
        delete cur.value._acceptance;
        await atomicWriteChatJson(targetTurnPath, cur.value, {
          preserveMode: true,
          numbers: cur.numbers,
          paths,
        });
        return cur;
      });
      turnPayload = settled.value;
      turnNumbers = settled.numbers;
    } else {
      const reread = await loadTurnFromPath(targetTurnPath, paths);
      if (reread) {
        turnPayload = reread.value;
        turnNumbers = reread.numbers;
      }
    }
    const out: JsonObject = {
      turn: turnPayload,
      created: plan.created,
      dispatch_required: dispatchRequired,
      dispatch_reason: dispatchReason,
      turn_path: targetTurnPath,
      dropped_keys: droppedKeys,
    };
    return {
      ...out,
      source_number_tokens: collectOutputNumberTokens(out, turnNumbers),
    };
  }, { heldLocks });
}

export async function claimNextQueuedTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(String(params.runtime_root));
  const sessionId = dirOpaqueId(params.session_id, "session_id");
  const hostClaimId =
    typeof params.host_claim_id === "string" && params.host_claim_id
      ? params.host_claim_id
      : null;
  const admittedGoalInstanceId =
    typeof params.admitted_goal_instance_id === "string" && params.admitted_goal_instance_id
      ? params.admitted_goal_instance_id
      : null;
  const onlyTurnId =
    typeof params.turn_id === "string" && params.turn_id ? params.turn_id : null;
  const precheckActive = params.precheck_active === true;
  const sPath = sessionPath(paths, sessionId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(paths, [sPath], async () => {
    const sessionParsed = await loadSessionParsed(sPath, paths);
    if (!sessionParsed) throwChatKeyError("chat session was not found");
    const session = sessionParsed.value;
    if (session.status === "closed") return { turn: null, status: "closed" };
    const activeTurnId = String(session.active_turn_id ?? "");
    if (activeTurnId) {
      const activeParsed = await loadTurnFromPath(
        turnPath(paths, sessionId, activeTurnId),
        paths,
      );
      const active = activeParsed?.value;
      if (
        active &&
        hostClaimId &&
        active.host_claim_id === hostClaimId &&
        (active.status === "starting" || active.status === "running")
      ) {
        if (
          admittedGoalInstanceId !== null &&
          (active.goal_instance_id !== admittedGoalInstanceId ||
            active.admitted_goal_instance_id !== admittedGoalInstanceId)
        ) {
          throwChatValueError("active Turn Goal instance admission is invalid");
        }
        const out: JsonObject = { turn: active, status: "active_replay" };
        return {
          ...out,
          source_number_tokens: collectOutputNumberTokens(out, activeParsed.numbers),
        };
      }
      return { turn: null, status: "active_busy" };
    }
    if (precheckActive) {
      return { turn: null, status: "idle" };
    }
    const droppedKeys: [string, string][] = [];
    const queued = await listOrderedQueuedTurnCandidatesUnlocked(paths, sessionId, {
      includeReserved: true,
      allowInvalidMutation: true,
    });
    const candidates =
      onlyTurnId !== null
        ? queued.rows.filter((t) => String(t.turn_id ?? "") === onlyTurnId)
        : queued.rows;
    for (const turn of candidates) {
      const turnId = String(turn.turn_id);
      const tPath = turnPath(paths, sessionId, turnId);
      const mPath = messagesPath(paths, sessionId);
      const ePath = eventPath(paths, sessionId, turnId);
      // Share the Session->Turn->messages->events lock order with
      // mutateQueuedInput so any observed _queue_mutation is provably orphaned
      // by a crash (live mutations hold all four locks end to end) and can be
      // finalized (or quarantined if corrupt) before scanning subsequent turns.
      const attempt = await withChatLocks(
        paths,
        [tPath, mPath, ePath],
        async (): Promise<
          | { outcome: "skip" }
          | { outcome: "quarantine"; alreadyQuarantined: true }
          | { outcome: "quarantine"; alreadyQuarantined: false; error: string }
          | { outcome: "claimed"; parsed: { value: JsonObject; numbers: SourceNumbers } }
        > => {
          let curParsed = await loadTurnFromPath(tPath, paths);
          let cur = curParsed?.value ?? null;
          let claimPlan = planQueuedChatClaim({
            active_turn_id: activeTurnId || null,
            turn:
              cur !== null
                ? {
                    turn_id: cur.turn_id,
                    status: cur.status,
                    goal_instance_id: cur.goal_instance_id ?? null,
                    mutation: cur._queue_mutation ?? null,
                    reservation: cur._queue_steering ?? null,
                  }
                : null,
            admitted_goal_instance_id: admittedGoalInstanceId,
          });
          let recoveredMutation = false;
          if (claimPlan.action === "quarantine_mutation" && cur !== null && curParsed !== null) {
            await quarantineCorruptQueuedMutationUnlocked(
              paths,
              tPath,
              ePath,
              curParsed,
              claimPlan.error_code,
              claimPlan.error,
            );
            dropHistoryCacheForSession(paths, sessionId);
            droppedKeys.push([sessionId, turnId]);
            return { outcome: "quarantine", alreadyQuarantined: true };
          }
          if (claimPlan.action === "recover_mutation" && cur !== null && curParsed !== null) {
            const recovered = await recoverOrphanedQueuedMutationUnlocked(
              paths,
              sessionId,
              turnId,
              sPath,
              tPath,
              mPath,
              ePath,
              sessionParsed,
              curParsed,
              claimPlan.receipt,
            );
            dropHistoryCacheForSession(paths, sessionId);
            droppedKeys.push([sessionId, turnId]);
            if (recovered.outcome === "quarantined") {
              return { outcome: "quarantine", alreadyQuarantined: true };
            }
            recoveredMutation = true;
            cur = recovered.turn;
            curParsed = { value: recovered.turn, numbers: recovered.numbers };
            if (
              cur.status === "queued" &&
              (await expireTurnIfDueUnlocked(paths, tPath, ePath, cur, curParsed.numbers, Date.now()))
            ) {
              return { outcome: "skip" };
            }
            claimPlan = planQueuedChatClaim({
              active_turn_id: activeTurnId || null,
              turn: {
                turn_id: cur.turn_id,
                status: cur.status,
                goal_instance_id: cur.goal_instance_id ?? null,
                mutation: cur._queue_mutation ?? null,
                reservation: cur._queue_steering ?? null,
              },
              admitted_goal_instance_id: admittedGoalInstanceId,
            });
          }
          if (
            cur !== null &&
            curParsed !== null &&
            cur.status === "queued" &&
            claimPlan.action !== "skip" &&
            (await expireTurnIfDueUnlocked(paths, tPath, ePath, cur, curParsed.numbers, Date.now()))
          ) {
            if (!recoveredMutation) {
              droppedKeys.push([sessionId, turnId]);
            }
            return { outcome: "skip" };
          }
          switch (claimPlan.action) {
            case "skip":
              return { outcome: "skip" };
            case "recover_mutation":
            case "quarantine_mutation":
              throwChatRuntimeError("queue_mutation_recovery_conflict");
            case "reject":
              throwChatValueError("queued Turn Goal instance does not match its Session");
            case "claim":
              break;
            default: {
              const _exhaustive: never = claimPlan;
              throwChatValueError(`chat queue claim returned an unsupported action: ${String(_exhaustive)}`);
            }
          }
          if (cur === null || curParsed === null) {
            return { outcome: "skip" };
          }
          try {
            await recoverQueuedTurnInputUnlocked(paths, sessionId, cur, curParsed.numbers);
          } catch (error) {
            if (
              typeof error === "object" &&
              error !== null &&
              "code" in error &&
              (error as { code?: unknown }).code === "chat_attachment_recovery_error"
            ) {
              return {
                outcome: "quarantine",
                alreadyQuarantined: false,
                error: error instanceof Error ? error.message : "queued Turn attachments invalid",
              };
            }
            throw error;
          }
          dropHistoryCacheForSession(paths, sessionId);
          if (hostClaimId) {
            const nowText = utcNowIso();
            cur.status = "running";
            cur.host_claim_id = opaqueId(hostClaimId, "host_claim_id");
            if (admittedGoalInstanceId !== null) {
              cur.admitted_goal_instance_id = opaqueId(
                admittedGoalInstanceId,
                "admitted_goal_instance_id",
              );
            }
            cur.started_at = cur.started_at || nowText;
            cur.last_activity_at = nowText;
            await atomicWriteChatJson(tPath, cur, {
              preserveMode: true,
              numbers: curParsed.numbers,
              paths,
            });
            await appendEventsUnderLock(
              ePath,
              [{ kind: "turn.claimed_by_attached_host", payload: { host_claim_id: hostClaimId } }],
              undefined,
              paths,
            );
            if (!recoveredMutation) {
              droppedKeys.push([sessionId, turnId]);
            }
          }
          return { outcome: "claimed", parsed: curParsed };
        },
      );
      if (attempt.outcome === "skip") {
        continue;
      }
      if (attempt.outcome === "quarantine") {
        if (!attempt.alreadyQuarantined) {
          await failUnrecoverableQueuedTurnUnlocked(
            paths,
            sessionId,
            turnId,
            QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
            attempt.error,
          );
          droppedKeys.push([sessionId, turnId]);
        }
        if (onlyTurnId !== null) {
          return { turn: null, status: "quarantined", dropped_keys: droppedKeys };
        }
        continue;
      }
      const claimedTurn = attempt.parsed.value;
      const claimedNumbers = attempt.parsed.numbers;
      const now = utcNowIso();
      session.status = "busy";
      session.active_turn_id = turnId;
      session.last_activity_at = now;
      session.updated_at = now;
      await atomicWriteChatJson(sPath, session, {
        preserveMode: true,
        numbers: sessionParsed.numbers,
        paths,
      });
      const out: JsonObject = { turn: claimedTurn, dropped_keys: droppedKeys };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, claimedNumbers),
      };
    }
    return {
      turn: null,
      ...(onlyTurnId !== null ? { status: "skipped" } : {}),
      dropped_keys: droppedKeys,
    };
  }, { heldLocks });
}
