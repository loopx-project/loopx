import { resolveConversationScope } from "../collaboration/conversation_scope.ts";
import {
  CHAT_SESSION_MODE_ATTACHED,
  TERMINAL_TURN_STATES,
  isValidTurnRecord,
  appendEventsUnderLock,
  appendMessageUnderLock,
  applySourceNumberTokens,
  assertContainedNonSymlink,
  atomicWriteChatJson,
  chatStorePaths,
  collectOutputNumberTokens,
  copySourceNumbersForTree,
  decodeChatJournalLines,
  eventPath,
  hasIntegralFloatToken,
  isRecord,
  jsonDeepEqualWithNumbers,
  loadSessionParsed,
  loadTurnFromPath,
  messagesPath,
  nativeResultPath,
  nodeErrCode,
  opaqueId,
  openRegularNoFollow,
  parseHeldLocks,
  propagateObjectNumberTokens,
  readChatJsonStrictParsed,
  readJsonlParsed,
  resolveAttachedCompletionReplay,
  sessionPath,
  throwChatKeyError,
  throwChatValueError,
  turnPath,
  utcNowIso,
  STREAM_WRITE_LOCK_MS,
  withChatLocks,
  type ChatStorePaths,
} from "./chat_store_io.ts";
import { requireNonEmptyString, type SourceNumbers } from "../runtime_decode.ts";
import type { JsonObject } from "../effect_program.ts";
import { planCompletedResponseEventsUnlocked } from "./chat_event_store.ts";

const ALLOWED_TURN_UPDATE_FIELDS = new Set([
  "status",
  "upstream_turn_id",
  "response",
  "error_code",
  "error",
  "started_at",
  "first_event_at",
  "completed_at",
  "last_activity_at",
  "delta_count",
  "sse_reconnect_count",
  "expires_at",
  "host_claim_id",
  "completion_id",
  "loopx_execution",
  "loopx_request",
  "collaboration_answer",
  "native_context_preparation",
  "execution_dispatch",
]);

const NATIVE_CONTEXT_FLAGS = new Set([
  "native_checkpoint_requested",
  "working_checkpoint_available",
  "manager_context_migration",
  "provider_context_migration",
  "project_context_migration",
  "manager_profile_changed",
  "settings_changed",
  "executor_reallocated",
  "isolated_answer_review",
]);

const NATIVE_CONTEXT_FIELDS = new Set([
  ...NATIVE_CONTEXT_FLAGS,
  "schema_version",
  "planned_method",
  "source_thread_id",
  "history_message_count",
  "manager_context_version",
  "required_manager_context_version",
]);

const PLANNED_METHODS = new Set(["thread/start", "thread/resume", "thread/fork"]);

const TAIL_READ_BYTES = 512 * 1024;
const MAX_NATIVE_TURN_COUNT_BYTES = 16 * 1024 * 1024;

// Fail closed (return null) on unreadable, symlinked, corrupt, or oversized journals
// so callers never fabricate an exact total from a partial read.
async function countNativeSessionTurns(
  paths: ChatStorePaths,
  sessionId: string,
  activeTurnId: string | null,
): Promise<number | null> {
  const mPath = messagesPath(paths, sessionId);
  const turnIds = new Set<string>();
  try {
    await assertContainedNonSymlink(paths, mPath);
    let handle;
    try {
      handle = await openRegularNoFollow(mPath);
    } catch (error) {
      if (nodeErrCode(error) !== "ENOENT") return null;
      handle = null;
    }
    if (handle !== null) {
      let buf: Buffer;
      try {
        const info = await handle.stat();
        if (info.size > MAX_NATIVE_TURN_COUNT_BYTES) return null;
        buf = await handle.readFile();
      } finally {
        await handle.close();
      }
      const { rows } = decodeChatJournalLines(buf, true);
      for (const row of rows) {
        if (
          row.role === "user" &&
          row.origin === "native_loopx" &&
          (row.session_id === undefined || row.session_id === null || row.session_id === sessionId) &&
          typeof row.turn_id === "string" &&
          row.turn_id.trim()
        ) {
          turnIds.add(row.turn_id);
        }
      }
    }
    if (activeTurnId && !turnIds.has(activeTurnId)) {
      const activePath = turnPath(paths, sessionId, activeTurnId);
      await assertContainedNonSymlink(paths, activePath);
      const activeTurn = (await loadTurnFromPath(activePath, paths))?.value;
      if (
        activeTurn &&
        activeTurn.session_id === sessionId &&
        activeTurn.turn_id === activeTurnId &&
        (activeTurn.origin === "native_loopx" ||
          (isRecord(activeTurn.loopx_request) && activeTurn.loopx_request.operation === "native_turn"))
      ) {
        turnIds.add(activeTurnId);
      }
    }
    return turnIds.size;
  } catch {
    return null;
  }
}

function scheduledTaskCompletionRequest(turn: JsonObject): JsonObject | null {
  const request = turn.loopx_request;
  const response = turn.response;
  if (
    turn.status !== "completing" ||
    !isRecord(request) ||
    request.work_kind !== "scheduled_task" ||
    !isRecord(response)
  ) {
    return null;
  }
  const native = response.native_loopx;
  return isRecord(native) && native.status === "committed" ? request : null;
}

function localGoalReplyRoute(session: JsonObject, turn: JsonObject): boolean {
  let scopeKind = "";
  try {
    const resolved = resolveConversationScope(session);
    if (typeof resolved.kind === "string") scopeKind = resolved.kind;
  } catch {
    return false;
  }
  return (
    scopeKind === "owner_goal" &&
    session.agent_id === "codex" &&
    session.session_mode === "managed_runtime" &&
    turn.origin === "web" &&
    (session.project_context === null || session.project_context === undefined) &&
    (session.steward_context === null || session.steward_context === undefined)
  );
}

export async function loadTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const tPath = turnPath(paths, sessionId, turnId);
  await assertContainedNonSymlink(paths, tPath);
  const parsed = await loadTurnFromPath(tPath, paths);
  if (!parsed) return { turn: null };
  const out: JsonObject = { turn: parsed.value };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
  };
}

// Read immutable terminal facts for one bounded transcript page. Keep the
// receipt inputs used by historyTurnResult, never the host request or raw logs.
function historyExecution(native: JsonObject): JsonObject {
  const fields = (value: unknown, ...keys: string[]) => isRecord(value)
    ? Object.fromEntries(keys.filter(k => Object.hasOwn(value, k)).map(k => [k, value[k]])) : {};
  const settlement = fields(native.settlement_result, "ok", "failure", "receipts");
  if (Array.isArray(settlement.receipts)) {
    settlement.receipts = settlement.receipts.map(row => fields(row, "step_kind", "effect_id", "status"));
  }
  return {
    ...fields(native, "schema_version", "ok", "status", "result_kind", "dry_run", "replayed",
      "resume_turn_key", "turn_instance_id", "phase", "elapsed_ms", "quota_slot_spend_count", "tokens_used"),
    ...(Object.hasOwn(native, "host_failure") ? { host_failure: true } : {}),
    receipt: fields(native.receipt, "schema_version", "ok", "status", "result_kind", "lineage",
      "turn_key", "completed_phases", "settlement_effect_id", "closeout_kind", "commit_eligibility"),
    settlement_result: settlement,
    effects: fields(native.effects, "state_written", "quota_spent", "host_invoked"),
    validation: fields(native.validation, "ok", "summary", "node_label"),
    scheduler: fields(native.scheduler, "completed"),
    todo_completion: fields(native.todo_completion, "todo_id", "continuation", "successor_todo_ids"),
    route: fields(native.route, "selected_todo_id"),
    usage: fields(native.usage, "total_tokens"),
    token_usage: fields(native.token_usage, "total_tokens"),
    host_evidence: fields(native.host_evidence, "validation_evidence", "work_evidence"),
    ...(Array.isArray(native.artifacts)
      ? { artifacts: native.artifacts.map(item => fields(item, "label", "href")) } : {}),
  };
}

export async function historyTurns(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const ids = params.turn_ids;
  if (!Array.isArray(ids) || ids.length > 200) throwChatValueError("expected a bounded history page");
  const feedback = params.feedback === true;
  if (feedback && (params.collaboration === true || ids.length > 16)) {
    throwChatValueError("expected a bounded feedback page");
  }
  if (params.collaboration === true || feedback) {
    // Both private readers require positional misses and exact receipt number tokens.
    const turns: (JsonObject | null)[] = [];
    const numbers: SourceNumbers = new WeakMap();
    for (let i = 0; i < ids.length; i += 4) {
      turns.push(...await Promise.all(ids.slice(i, i + 4).map(async id => {
        const tid = requireNonEmptyString(id, "turn_id");
        const path = turnPath(paths, sessionId, tid);
        const parsed = await loadTurnFromPath(path, paths);
        if (!parsed) return null;
        const turn = parsed.value;
        if (turn.session_id !== sessionId) {
          if (feedback) return null;
          throwChatValueError("collaboration Turn identity changed");
        }
        // A replaced Turn within this Session cannot supply a receipt for this slot.
        if (turn.turn_id !== tid) return null;
        if (feedback) {
          if (turn.origin !== "native_loopx" || turn.loopx_execution !== true || !isRecord(turn.response)) return null;
          const row = {
            session_id: sessionId, turn_id: tid, status: turn.status, origin: turn.origin,
            loopx_execution: true, _automatic_continuation: turn._automatic_continuation,
            loopx_request: turn.loopx_request,
            response: { message: turn.response.message, native_loopx: turn.response.native_loopx },
          };
          copySourceNumbersForTree(row, parsed.numbers, numbers);
          return row;
        }
        let response: JsonObject | null = null;
        if (isRecord(turn.response)) {
          response = {};
          for (const key of ["context_handoff_receipt", "context_handoff_receipts"]) {
            if (Object.hasOwn(turn.response, key)) response[key] = turn.response[key];
          }
        }
        const row = { turn_id: tid, status: turn.status, origin: turn.origin,
          client_turn_id: turn.client_turn_id, response };
        copySourceNumbersForTree(row, parsed.numbers, numbers);
        return row;
      })));
    }
    return { turns, source_number_tokens: collectOutputNumberTokens({ turns }, numbers) };
  }
  const activeTurnId =
    typeof params.active_turn_id === "string" && params.active_turn_id.trim()
      ? params.active_turn_id.trim()
      : null;
  const turns: JsonObject[] = [];
  for (const id of new Set(ids)) {
    const turnId = requireNonEmptyString(id, "turn_id");
    const turn = (await loadTurnFromPath(turnPath(paths, sessionId, turnId), paths))?.value;
    if (!isValidTurnRecord(turn, { sessionId, turnId, validStatuses: TERMINAL_TURN_STATES })
        || turn.origin !== "native_loopx" || turn.loopx_execution !== true) continue;
    const native = isRecord(turn.response) && turn.response.native_loopx;
    if (turn.status === "completed" && !isRecord(native)) continue;
    turns.push({
      session_id: sessionId, turn_id: turnId, status: turn.status, origin: turn.origin,
      updated_at: turn.completed_at ?? turn.updated_at ?? turn.created_at,
      ...(isRecord(native) ? { response: { native_loopx: historyExecution(native) } } : {}),
    });
  }
  const nativeTurnTotal = await countNativeSessionTurns(paths, sessionId, activeTurnId);
  return nativeTurnTotal === null ? { turns } : { turns, native_turn_total: nativeTurnTotal };
}

export async function previousReplyTurns(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const beforeTurnId =
    typeof params.before_turn_id === "string" ? params.before_turn_id : null;
  const errorsOnly = params.errors_only === true;
  const limit =
    typeof params.limit === "number" && Number.isSafeInteger(params.limit) && params.limit > 0
      ? params.limit
      : null;
  const terminalRole = errorsOnly ? "error" : "agent";
  const mPath = messagesPath(paths, sessionId);

  let handle;
  try {
    await assertContainedNonSymlink(paths, mPath);
    handle = await openRegularNoFollow(mPath);
  } catch {
    return { turns: [] };
  }
  let slice: Buffer;
  try {
    const { size } = await handle.stat();
    // One byte of lookbehind distinguishes a complete first row from a cut record.
    const offset = Math.max(0, size - TAIL_READ_BYTES - 1);
    const data = Buffer.alloc(size - offset);
    const { bytesRead } = await handle.read(data, 0, data.length, offset);
    // A short read can end on an older newline and masquerade as the latest reply.
    if (bytesRead !== data.length || data.at(-1) !== 0x0a) return { turns: [] };
    const start = size > TAIL_READ_BYTES ? data.indexOf(0x0a) + 1 : 0;
    slice = data.subarray(start, -1);
  } catch {
    return { turns: [] };
  } finally {
    await handle.close();
  }
  let rows: JsonObject[];
  try {
    rows = decodeChatJournalLines(slice, true).rows;
  } catch {
    return { turns: [] };
  }
  let end = rows.length;
  if (beforeTurnId !== null) {
    const idx = rows.findIndex((row) => row.turn_id === beforeTurnId);
    if (idx <= 0 || rows[idx].role !== "user") return { turns: [] };
    end = idx;
  }
  const turns: JsonObject[] = [];
  const turnNumbers: SourceNumbers = new WeakMap();
  while (end > 0 && rows[end - 1].role === terminalRole) {
    const tid = rows[end - 1].turn_id;
    if (typeof tid !== "string" || !tid) break;
    let path: string;
    try {
      path = turnPath(paths, sessionId, tid);
    } catch {
      // An invalid journal locator ends the adjacent window.
      break;
    }
    const turnParsed = await loadTurnFromPath(path, paths);
    const turn = turnParsed?.value;
    if (!turn || turn.turn_id !== tid || turn.session_id !== sessionId) break;
    copySourceNumbersForTree(turn, turnParsed.numbers, turnNumbers);
    turns.push(turn);
    if (limit !== null && turns.length >= limit) break;
    end -= 1;
    while (end > 0 && rows[end - 1].turn_id === tid && rows[end - 1].role === terminalRole) {
      end -= 1;
    }
    if (end <= 0 || rows[end - 1].turn_id !== tid || rows[end - 1].role !== "user") break;
    end -= 1;
  }
  const out: JsonObject = { turns };
  return {
    ...out,
    source_number_tokens: collectOutputNumberTokens(out, turnNumbers),
  };
}

export async function retainNativeResult(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const result = isRecord(params.result) ? params.result : {};
  const completedTurn = isRecord(params.completed_turn) ? params.completed_turn : null;
  const retainNumbers = applySourceNumberTokens(
    { result, completed_turn: completedTurn },
    params.source_number_tokens,
  );
  const tPath = turnPath(paths, sessionId, turnId);
  const rPath = nativeResultPath(paths, sessionId, turnId);
  const heldLocks = parseHeldLocks(params.held_locks);

  await withChatLocks(
    paths,
    [tPath],
    async () => {
      const turnParsed = await loadTurnFromPath(tPath, paths);
      const turn = turnParsed?.value ?? null;
      if (completedTurn !== null) {
        if (
          !turn ||
          !jsonDeepEqualWithNumbers(turn, turnParsed?.numbers, completedTurn, retainNumbers) ||
          turn.status !== "completed"
        ) {
          throwChatValueError("the original completed Turn changed");
        }
      } else if (!turn || turn.status !== "running") {
        return;
      }
      if (!result.upstream_turn_id || result.upstream_turn_id !== turn.upstream_turn_id) {
        throwChatValueError("native result belongs to another invocation");
      }
      const existingParsed = await readChatJsonStrictParsed(
        rPath,
        "the original native result is immutable",
        paths,
      );
      if (existingParsed !== null) {
        if (!jsonDeepEqualWithNumbers(existingParsed.value, existingParsed.numbers, result, retainNumbers)) {
          throwChatValueError("the original native result is immutable");
        }
        return;
      }
      await atomicWriteChatJson(rPath, result, { numbers: retainNumbers, paths });
    },
    { heldLocks },
  );
  return { ok: true };
}

export async function updateTurn(params: JsonObject, timeoutMs = STREAM_WRITE_LOCK_MS, initialStart = false): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const expectedStatuses = Array.isArray(params.expected_statuses)
    ? new Set(params.expected_statuses.map(String))
    : null;
  const changes: JsonObject = isRecord(params.changes) ? { ...params.changes } : {};
  const changeNumbers = applySourceNumberTokens(changes, params.source_number_tokens);
  const tPath = turnPath(paths, sessionId, turnId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(
    paths,
    [tPath],
    async () => {
      const parsed = await loadTurnFromPath(tPath, paths);
      if (!parsed) {
        throwChatKeyError("chat turn was not found");
      }
      const payload = parsed.value;
      const unknown = Object.keys(changes).filter((k) => !ALLOWED_TURN_UPDATE_FIELDS.has(k));
      if (unknown.length > 0) {
        const sorted = [...unknown].sort().map((k) => `'${k}'`).join(", ");
        throwChatValueError(`unsupported chat turn fields: [${sorted}]`);
      }
      if (
        expectedStatuses !== null &&
        (typeof payload.status !== "string" || !expectedStatuses.has(payload.status))
      ) {
        return { turn: null };
      }
      // A delayed initial checkpoint must not replace a later upstream Turn,
      // rewind live progress or redirect an interrupt to the wrong target.
      if (initialStart && (payload.status === "running" || payload.upstream_turn_id != null || payload.response != null)) {
        if (payload.upstream_turn_id !== changes.upstream_turn_id) throwChatValueError("Turn start binding changed");
        return { turn: null };
      }
      if (Object.hasOwn(changes, "execution_dispatch")) {
        const previous = payload.execution_dispatch;
        const dispatch = changes.execution_dispatch;
        if (
          dispatch === "pending" &&
          (previous === null || previous === undefined) &&
          payload.status === "queued" &&
          changes.status === "starting"
        ) {
          if (
            payload.origin !== "lark" ||
            !String(payload.client_turn_id ?? "").startsWith("external-")
          ) {
            delete changes.execution_dispatch;
          }
        } else if (
          dispatch !== "committed" ||
          (previous !== "pending" && previous !== "committed") ||
          (payload.status !== "starting" && payload.status !== "running") ||
          Object.hasOwn(changes, "status")
        ) {
          throwChatValueError("invalid chat execution dispatch transition");
        }
      }
      if (Object.hasOwn(changes, "native_context_preparation")) {
        const obs = changes.native_context_preparation;
        const validKeys =
          isRecord(obs) &&
          Object.keys(obs).length === NATIVE_CONTEXT_FIELDS.size &&
          Object.keys(obs).every((k) => NATIVE_CONTEXT_FIELDS.has(k));
        const validFlags =
          validKeys &&
          [...NATIVE_CONTEXT_FLAGS].every((k) => typeof obs[k] === "boolean");
        const validCounts =
          validKeys &&
          typeof obs.history_message_count === "number" &&
          Number.isSafeInteger(obs.history_message_count) &&
          !hasIntegralFloatToken(obs, "history_message_count", changeNumbers) &&
          obs.history_message_count >= 0 &&
          typeof obs.required_manager_context_version === "number" &&
          Number.isSafeInteger(obs.required_manager_context_version) &&
          !hasIntegralFloatToken(obs, "required_manager_context_version", changeNumbers) &&
          obs.required_manager_context_version >= 0 &&
          (obs.manager_context_version === null ||
            obs.manager_context_version === undefined ||
            (typeof obs.manager_context_version === "number" &&
              Number.isSafeInteger(obs.manager_context_version) &&
              !hasIntegralFloatToken(obs, "manager_context_version", changeNumbers)));
        if (
          payload.status !== "queued" ||
          payload.upstream_turn_id ||
          !validKeys ||
          !validFlags ||
          !validCounts ||
          obs.schema_version !== "codex_native_context_preparation_v0" ||
          typeof obs.planned_method !== "string" ||
          !PLANNED_METHODS.has(obs.planned_method) ||
          typeof obs.source_thread_id !== "string" ||
          !obs.source_thread_id ||
          (Object.hasOwn(payload, "native_context_preparation") &&
            !jsonDeepEqualWithNumbers(
              payload.native_context_preparation,
              parsed.numbers,
              obs,
              changeNumbers,
            ))
        ) {
          throwChatValueError(
            "native context preparation is an immutable queued-Turn observation",
          );
        }
      }
      if (Object.hasOwn(changes, "collaboration_answer")) {
        const answer = changes.collaboration_answer;
        if (
          payload.origin !== "peer" ||
          !isRecord(payload.collaboration_request) ||
          !isRecord(answer) ||
          (Object.hasOwn(payload, "collaboration_answer") &&
            !jsonDeepEqualWithNumbers(
              payload.collaboration_answer,
              parsed.numbers,
              answer,
              changeNumbers,
            ))
        ) {
          throwChatValueError(
            "original peer model output is immutable and belongs only to its admitted Turn",
          );
        }
      }
      Object.assign(payload, changes);
      copySourceNumbersForTree(changes, changeNumbers, parsed.numbers);
      await atomicWriteChatJson(tPath, payload, {
        preserveMode: true,
        numbers: parsed.numbers,
        paths,
      });
      const out: JsonObject = { turn: payload };
      return {
        ...out,
        source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
      };
    },
    { heldLocks, timeoutMs },
  );
}

export async function beginTurnInterrupt(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const expectedStatuses = new Set(
    Array.isArray(params.expected_statuses) ? params.expected_statuses.map(String) : [],
  );
  const tPath = turnPath(paths, sessionId, turnId);
  const ePath = eventPath(paths, sessionId, turnId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(
    paths,
    [tPath, ePath],
    async () => {
      const parsed = await loadTurnFromPath(tPath, paths);
      if (!parsed) {
        throwChatKeyError("chat turn was not found");
      }
      const payload = parsed.value;
      if (typeof payload.status !== "string" || !expectedStatuses.has(payload.status)) {
        return { turn: null };
      }
      await appendEventsUnderLock(ePath, [{ kind: "turn.interrupt_requested", payload: {} }], undefined, paths);
      payload.status = "interrupting";
      await atomicWriteChatJson(tPath, payload, {
        preserveMode: true,
        numbers: parsed.numbers,
        paths,
      });
      const out: JsonObject = { turn: payload };
      return {
        ...out,
        dropped_event_key: [sessionId, turnId],
        source_number_tokens: collectOutputNumberTokens(out, parsed.numbers),
      };
    },
    { heldLocks },
  );
}

async function releaseActiveTurnUnlocked(
  paths: ChatStorePaths,
  sPath: string,
  turnId: string,
  lastActivityAt: string,
  lastErrorCode: string | null,
): Promise<boolean> {
  const sessionParsed = await loadSessionParsed(sPath, paths);
  if (!sessionParsed) {
    throwChatKeyError("chat session was not found");
  }
  const session = sessionParsed.value;
  if (session.active_turn_id !== turnId) return false;
  session.status = "ready";
  session.active_turn_id = null;
  session.updated_at = utcNowIso();
  session.last_activity_at = lastActivityAt;
  session.last_error_code = lastErrorCode;
  await atomicWriteChatJson(sPath, session, {
    preserveMode: true,
    numbers: sessionParsed.numbers,
    paths,
  });
  return true;
}

export async function finalizeManagedTurnCompletion(
  params: JsonObject,
): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const verifiedScheduledNative = isRecord(params.verified_scheduled_native)
    ? params.verified_scheduled_native
    : null;
  const verifiedNumbers = applySourceNumberTokens(
    { verified_scheduled_native: verifiedScheduledNative },
    params.source_number_tokens,
  );
  const sPath = sessionPath(paths, sessionId);
  const tPath = turnPath(paths, sessionId, turnId);
  const mPath = messagesPath(paths, sessionId);
  const ePath = eventPath(paths, sessionId, turnId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(
    paths,
    [sPath, tPath, mPath, ePath],
    async () => {
      const turnParsed = await loadTurnFromPath(tPath, paths);
      if (!turnParsed) {
        throwChatKeyError("chat turn was not found");
      }
      const turn = turnParsed.value;
      if (turn.status === "completed") {
        const out: JsonObject = { turn, finalized_now: false };
        return {
          ...out,
          source_number_tokens: collectOutputNumberTokens(out, turnParsed.numbers),
        };
      }
      if (turn.status !== "completing") {
        return { turn: null, finalized_now: false };
      }
      const response = turn.response;
      if (!isRecord(response)) {
        throwChatValueError("completing chat turn requires a response");
      }
      const scheduledRequest = scheduledTaskCompletionRequest(turn);
      if (scheduledRequest !== null) {
        const native = response.native_loopx;
        if (
          verifiedScheduledNative === null ||
          !jsonDeepEqualWithNumbers(native, turnParsed.numbers, verifiedScheduledNative, verifiedNumbers)
        ) {
          return { turn: null, finalized_now: false };
        }
        const { rows: events, numbers: eventNumbers } = await readJsonlParsed(ePath, { raiseOnError: false, paths });
        const results = events
          .filter((e) => e.kind === "native_loopx.result")
          .map((e) => e.payload);
        if (
          results.length !== 1 ||
          !jsonDeepEqualWithNumbers(results[0], eventNumbers, native, turnParsed.numbers)
        ) {
          return { turn: null, finalized_now: false };
        }
      }
      const completedAt = String(turn.completed_at || utcNowIso());
      let attachments = Array.isArray(response.attachments)
        ? (response.attachments as JsonObject[])
        : null;
      if (attachments && attachments.length > 0) {
        const sessionParsed = await loadSessionParsed(sPath, paths);
        const session = sessionParsed?.value ?? {};
        if (!localGoalReplyRoute(session, turn)) {
          attachments = null;
        }
      }
      const responseMessage = typeof response.message === "string"
        ? response.message
        : response.message
          ? String(response.message)
          : "";
      if (responseMessage || (attachments && attachments.length > 0)) {
        await appendMessageUnderLock(
          paths,
          sessionId,
          {
            role: "agent",
            text: responseMessage,
            turnId,
            attachments,
            messageId: `managed.${turnId}.completed`,
            goalDraft: isRecord(response.goal_draft) ? response.goal_draft : null,
            gitChanges:
              isRecord(response.git_changes) && Object.keys(response.git_changes).length > 0
                ? response.git_changes
                : null,
          },
          turnParsed.numbers,
        );
      }
      await planCompletedResponseEventsUnlocked(
        ePath,
        response,
        null,
        true,
        turnParsed.numbers,
        paths,
      );
      await releaseActiveTurnUnlocked(paths, sPath, turnId, completedAt, null);
      turn.status = "completed";
      await atomicWriteChatJson(tPath, turn, {
        preserveMode: true,
        numbers: turnParsed.numbers,
        paths,
      });
      const out: JsonObject = { turn, finalized_now: true };
      return {
        ...out,
        dropped_event_key: [sessionId, turnId],
        source_number_tokens: collectOutputNumberTokens(out, turnParsed.numbers),
      };
    },
    { heldLocks },
  );
}

async function finalizeAttachedTurnCompletionUnlocked(
  paths: ChatStorePaths,
  sessionId: string,
  turnId: string,
): Promise<{ value: JsonObject; numbers: WeakMap<object, Map<string, string>> } | null> {
  const sPath = sessionPath(paths, sessionId);
  const tPath = turnPath(paths, sessionId, turnId);
  const mPath = messagesPath(paths, sessionId);
  const ePath = eventPath(paths, sessionId, turnId);

  const turnParsed = await loadTurnFromPath(tPath, paths);
  if (!turnParsed) {
    throwChatKeyError("attached Agent turn was not found");
  }
  const turn = turnParsed.value;
  if (turn.status !== "completing" && turn.status !== "completed") {
    return null;
  }
  const response = turn.response;
  if (!isRecord(response)) {
    throwChatValueError("completing attached Agent turn requires a response");
  }
  const completionId = opaqueId(turn.completion_id, "completion_id");
  const completedAt = String(turn.completed_at || utcNowIso());
  const { rows: msgs } = await readJsonlParsed(mPath, { raiseOnError: false, paths });
  const responseMessage = typeof response.message === "string"
    ? response.message
    : response.message
      ? String(response.message)
      : "";
  const messageId = resolveAttachedCompletionReplay(
    msgs,
    turnId,
    completionId,
    responseMessage,
  );
  if (messageId) {
    await appendMessageUnderLock(
      paths,
      sessionId,
      {
        role: "agent",
        text: responseMessage,
        turnId,
        origin: "attached_host",
        messageId,
        goalDraft: isRecord(response.goal_draft) ? response.goal_draft : null,
      },
      turnParsed.numbers,
    );
  }
  await planCompletedResponseEventsUnlocked(
    ePath,
    response,
    { delivery_mode: CHAT_SESSION_MODE_ATTACHED, completion_id: completionId },
    true,
    turnParsed.numbers,
    paths,
  );
  await releaseActiveTurnUnlocked(paths, sPath, turnId, completedAt, null);
  if (turn.status === "completing") {
    turn.status = "completed";
    await atomicWriteChatJson(tPath, turn, {
      preserveMode: true,
      numbers: turnParsed.numbers,
      paths,
    });
  }
  return turnParsed;
}

export async function finalizeAttachedTurnCompletion(
  params: JsonObject,
): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const sPath = sessionPath(paths, sessionId);
  const tPath = turnPath(paths, sessionId, turnId);
  const mPath = messagesPath(paths, sessionId);
  const ePath = eventPath(paths, sessionId, turnId);
  const heldLocks = parseHeldLocks(params.held_locks);

  return await withChatLocks(
    paths,
    [sPath, tPath, mPath, ePath],
    async () => {
      const finalized = await finalizeAttachedTurnCompletionUnlocked(
        paths,
        sessionId,
        turnId,
      );
      if (!finalized) return { turn: null };
      const out: JsonObject = { turn: finalized.value };
      return {
        ...out,
        dropped_event_key: [sessionId, turnId],
        source_number_tokens: collectOutputNumberTokens(out, finalized.numbers),
      };
    },
    { heldLocks },
  );
}

export async function completeAttachedTurn(params: JsonObject): Promise<JsonObject> {
  const paths = chatStorePaths(requireNonEmptyString(params.runtime_root, "runtime_root"));
  const sessionId = requireNonEmptyString(params.session_id, "session_id");
  const turnId = requireNonEmptyString(params.turn_id, "turn_id");
  const normalizedClaimId = opaqueId(params.claim_id, "claim_id");
  const normalizedCompletionId = opaqueId(params.completion_id, "completion_id");
  const response = isRecord(params.response) ? { ...params.response } : {};
  const agentMessage = String(params.agent_message ?? "");
  const responseNumbers = applySourceNumberTokens(response, params.source_number_tokens);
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
      if (!sessionParsed || !turnParsed) {
        throwChatKeyError("attached Agent turn was not found");
      }
      const session = sessionParsed.value;
      const turn = turnParsed.value;
      const created = turn.status === "running";
      if (turn.status === "completing" || turn.status === "completed") {
        if (turn.completion_id !== normalizedCompletionId) {
          throwChatValueError("the Turn was already completed by another receipt");
        }
      } else if (created) {
        if (session.active_turn_id !== turnId) {
          throwChatValueError("the Turn is not the active claimed attached-host Turn");
        }
        if (turn.host_claim_id !== normalizedClaimId) {
          throwChatValueError("claim_id does not own the active attached-host Turn");
        }
        const completedAt = utcNowIso();
        turn.status = "completing";
        const mergedResponse: JsonObject = {
          ...response,
          message: response.message ? String(response.message) : agentMessage,
        };
        propagateObjectNumberTokens(response, mergedResponse, responseNumbers);
        turn.response = mergedResponse;
        turn.completion_id = normalizedCompletionId;
        turn.completed_at = completedAt;
        turn.last_activity_at = completedAt;
        turn.error_code = null;
        turn.error = null;
        copySourceNumbersForTree(turn.response, responseNumbers, turnParsed.numbers);
        await atomicWriteChatJson(tPath, turn, {
          preserveMode: true,
          numbers: turnParsed.numbers,
          paths,
        });
      } else {
        throwChatValueError("the Turn is not the active claimed attached-host Turn");
      }
      const finalized = await finalizeAttachedTurnCompletionUnlocked(
        paths,
        sessionId,
        turnId,
      );
      if (!finalized) {
        throwChatValueError("the attached Agent turn could not be finalized");
      }
      const out: JsonObject = { turn: finalized.value, created };
      return {
        ...out,
        dropped_event_key: [sessionId, turnId],
        source_number_tokens: collectOutputNumberTokens(out, finalized.numbers),
      };
    },
    { heldLocks },
  );
}
