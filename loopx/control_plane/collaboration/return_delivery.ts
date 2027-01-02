import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  jsonObject,
  requireBoolean,
  requireJsonObject,
  requireNonEmptyString,
  requireStringLiteral,
} from "../runtime_decode.ts";
import { BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import { createHash, randomUUID } from "node:crypto";
import { access, readdir } from "node:fs/promises";
import { isAbsolute, join, relative, resolve, toNamespacedPath } from "node:path";
import { isDeepStrictEqual } from "node:util";
import { atomicWriteJson, withFileMutationLock } from "../effect_runtime_io.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { decideCollaborationLifecycle } from "./goal_instance_lifecycle.ts";
import { resolveConversationScope } from "./conversation_scope.ts";
import { planCollaborationResult, reportedDelivery, collaborationResultDeliveryReady, returnMessageId, returnTranscriptText } from "./result_publication.ts";
import {confirmedTerminalReturn, observeTerminalReturn, terminalReturnIdentityConflict,
  TERMINAL_RETURN_READBACK_SUFFIX} from "./terminal_return_readback.ts";

import {publicationDigest, readReturnRecord, readReturnWitness, returnWitnessPath, saveReturnWitness, WITNESS_UNAVAILABLE} from "./return_recovery.ts";

export const MANAGER_RETURN_DELIVERY_ATTEMPT_SCHEMA =
  "manager_return_delivery_attempt_v0";

const PROVIDER = /^[a-z][a-z0-9_-]{0,31}$/;
const OPAQUE_REF = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,511}$/;
const DIGEST = ENVELOPED_SHA256_PATTERN;
const ATTEMPT_KEYS = [
  "schema_version",
  "provider",
  "message_ref",
  "intent_digest",
  "provider_receipt",
] as const;

function matchingString(value: unknown, label: string, pattern: RegExp): string {
  const result = requireNonEmptyString(value, label);
  if (!pattern.test(result)) {
    throw new EffectRuntimeRequestError(`${label} is invalid`);
  }
  return result;
}

/**
 * The provider locator for one recorded attempt, when the provider gave one.
 *
 * `null` is the typed state for "the provider accepted the write and reported
 * no message id". Such an attempt is still the durable record that a write
 * happened; what it cannot do is name a readback target. Keeping the key
 * required and the absence explicit is what stops a later retry from treating
 * an unlocatable write as a write that never happened.
 */
function optionalOpaqueRef(value: unknown, label: string): string | null {
  if (value === null) return null;
  return matchingString(value, label, OPAQUE_REF);
}

export function normalizeManagerReturnDeliveryAttempt(value: unknown): JsonObject {
  const attempt = requireJsonObject(value, "attempt");
  const keys = Object.keys(attempt).sort();
  if (keys.length !== ATTEMPT_KEYS.length
    || ATTEMPT_KEYS.some((key) => !keys.includes(key))) {
    throw new EffectRuntimeRequestError(
      "manager return delivery attempt has unsupported or missing fields",
    );
  }
  if (attempt.schema_version !== MANAGER_RETURN_DELIVERY_ATTEMPT_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "manager return delivery attempt schema is invalid",
    );
  }
  return {
    schema_version: MANAGER_RETURN_DELIVERY_ATTEMPT_SCHEMA,
    provider: matchingString(attempt.provider, "attempt.provider", PROVIDER),
    message_ref: optionalOpaqueRef(attempt.message_ref, "attempt.message_ref"),
    intent_digest: matchingString(
      attempt.intent_digest,
      "attempt.intent_digest",
      DIGEST,
    ),
    provider_receipt: matchingString(
      attempt.provider_receipt,
      "attempt.provider_receipt",
      DIGEST,
    ),
  };
}

export function classifyManagerReturnVerification(value: unknown): JsonObject {
  const outcome = requireJsonObject(value, "outcome");
  const performed = requireBoolean(
    outcome.verification_performed,
    "outcome.verification_performed",
  );
  const verified = requireBoolean(
    outcome.reply_verified,
    "outcome.reply_verified",
  );
  if (verified && !performed) {
    throw new EffectRuntimeRequestError(
      "a verified return requires a completed verification read",
    );
  }
  if (verified) {
    return {
      status: "delivered",
      error: null,
      verification: "reconciled_after_restart",
    };
  }
  if (!performed) {
    // A transport outage is not proof that the original route or grant was
    // revoked. Only exact, adapter-declared resolution reasons stop readback.
    const blocker = outcome.blocker;
    if (blocker === "return_authorization_unavailable"
      || blocker === "original_route_unavailable"
      || blocker === "initial_delivery_receipt_unavailable") {
      return { status: "explicit_unverified", error: blocker, verification: null };
    }
    return {
      status: "verification_required",
      error: "provider_verification_unavailable",
      verification: null,
    };
  }
  const blocker = typeof outcome.blocker === "string" ? outcome.blocker : "";
  const error = [
    "provider_delivery_intent_conflict",
    "provider_message_missing",
  ].includes(blocker)
    ? blocker
    : "provider_delivery_mismatch";
  return { status: "explicit_unverified", error, verification: null };
}

export const RETURN_DELIVERY_TRANSACTION = "manager_return_delivery_transaction_v0";
const RESULT_KEY = /^(decision|conclusion|conclusion-[0-9]{8}|decision-[0-9]{8})$/;
const CHECKPOINT_BEFORE_EFFECT = "checkpoint_before_effect_v1";
const TERMINAL = new Set(["delivered", "superseded", "explicit_unverified"]);

interface ReturnCommand {
  request: JsonObject;
  folder: string;
  key: string;
  path: string;
  now: string;
  nowMicros: bigint;
  exact: boolean;
  facts: JsonObject;
  witness?: {path: string; record: JsonObject};
}

function returnAddress(value: unknown): {request_id: string; result_key: string} {
  const row = requireJsonObject(value, "return candidate");
  return {request_id: matchingString(row.request_id, "request_id", BARE_SHA256_PATTERN),
    result_key: matchingString(row.result_key, "result_key", RESULT_KEY)};
}

function returnClockMicros(value: unknown): bigint {
  const instant = typeof value === "string" && value.length <= 64
    ? parseTodoTimestampMicros(value) : null;
  if (instant === null) throw new EffectRuntimeRequestError("invalid return clock");
  return instant;
}

function returnCommand(value: unknown): ReturnCommand {
  const request = requireJsonObject(value, "return delivery transaction");
  if (request.schema_version !== RETURN_DELIVERY_TRANSACTION) {
    throw new EffectRuntimeRequestError("return delivery transaction schema mismatch");
  }
  const root = requireNonEmptyString(request.runtime_root, "runtime_root");
  if (!isAbsolute(root)) throw new EffectRuntimeRequestError("return runtime root must be absolute");
  const {request_id: id, result_key: key} = returnAddress(request);
  const now = requireNonEmptyString(request.now, "now");
  const nowMicros = returnClockMicros(now);
  requireStringLiteral(request.phase, ["prepare", "dispatch", "attempt", "settle"], "return delivery phase");
  const folder = join(root, ".local", "manager-context");
  return { request, folder, key, now, nowMicros,
    path: join(folder, "replies", id, `${key}.delivery.json`),
    exact: requireBoolean(request.exact, "exact"),
    facts: requireJsonObject(request.facts, "return source facts") };
}

function returnResponse(fields: JsonObject = {}): JsonObject {
  return { schema_version: RETURN_DELIVERY_TRANSACTION, action: "skip", processed: 0, ...fields };
}

function unavailableRecord(error: unknown): boolean {
  return error instanceof SyntaxError || error instanceof EffectRuntimeRequestError
    || typeof (error as NodeJS.ErrnoException)?.code === "string";
}

function deliveryProfileMatches(command: ReturnCommand, state: JsonObject): boolean {
  // A legacy transition cannot honor a persisted exact identity or admission.
  return command.exact || (state.goal_ref == null && state.status !== "admitted" && state.admission == null);
}

function pendingDelivery(command: ReturnCommand, state: JsonObject): boolean {
  if (TERMINAL.has(String(state.status)) || !deliveryProfileMatches(command, state)) return false;
  if (!command.exact || state.status !== "admitted") {
    if (state.retry_at && command.nowMicros < returnClockMicros(state.retry_at)) return false;
  }
  const admission = state.admission;
  return !(command.exact && admission && typeof admission === "object"
    && (admission as JsonObject).expires_at
    && command.nowMicros < returnClockMicros((admission as JsonObject).expires_at));
}

function deliveryState(value: unknown): JsonObject {
  const state = requireJsonObject(value, "delivery state");
  if (Object.keys(state).length) requireStringLiteral(state.status,
    [...TERMINAL, "queued", "retry_pending", "verification_required", "admitted"], "delivery status");
  return state;
}

async function scanPredecessorReady(command: ReturnCommand): Promise<boolean> {
  const requestId = String(command.request.request_id);
  const directory = join(command.folder, "replies", requestId);
  let reply: JsonObject | null;
  try {
    reply = await readReturnRecord(join(directory, `${command.key}.json`));
  } catch (error) {
    if (unavailableRecord(error)) return true;
    throw error;
  }
  if (!reply || reply.request_id !== requestId || reply.previous_result_key === undefined) return true;
  try {
    // Validate previous_result_key shape before constructing any filesystem path.
    collaborationResultDeliveryReady({ result: reply, previous_delivery: null });
    const previous = await readReturnRecord(join(directory, `${reply.previous_result_key}.delivery.json`));
    return Boolean(collaborationResultDeliveryReady({ result: reply, previous_delivery: previous }).ready);
  } catch (error) {
    if (unavailableRecord(error)) return true;
    throw error;
  }
}

function admittedPrivateReadback(command: ReturnCommand, state: JsonObject): boolean {
  const admission = state.admission as JsonObject | undefined;
  return command.exact && state.status === "admitted"
    && (admission?.prior_status === "queued" || admission?.prior_status === "retry_pending");
}

function privateReadbackCandidate(command: ReturnCommand, state: JsonObject): boolean {
  return deliveryProfileMatches(command, state) && state.provider_receipt == null
    && state.attempt == null && state.reply_verified !== true
    && (admittedPrivateReadback(command, state)
      || terminalReturnIdentityConflict(state, String(command.request.request_id), command.key));
}

function readbackPath(command: ReturnCommand): string {
  return join(command.folder, "replies", String(command.request.request_id), command.key + TERMINAL_RETURN_READBACK_SUFFIX);
}

async function terminalReadback(command: ReturnCommand): Promise<JsonObject | null> {
  try { return await readReturnRecord(readbackPath(command)); }
  catch (error) { if (!unavailableRecord(error)) throw error; return null; }
}

async function scanPrivateReadback(command: ReturnCommand, state: JsonObject): Promise<boolean> {
  const id = String(command.request.request_id);
  const route = await readReturnRecord(join(command.folder, "roundtrips", id + ".json"));
  if (!route || route.kind === "peer" || resolveConversationScope(route).kind === "external_audience") return false;
  const reply = await readReturnRecord(join(command.folder, "replies", id, command.key + ".json"));
  return reply?.phase === "conclusion"
    && confirmedTerminalReturn(await terminalReadback(command), state, reply, route) === null;
}

async function scanReturns(request: JsonObject): Promise<JsonObject> {
  if (request.schema_version !== RETURN_DELIVERY_TRANSACTION) {
    throw new EffectRuntimeRequestError("return delivery transaction schema mismatch");
  }
  if (!Array.isArray(request.candidates) || request.candidates.length > 128) {
    throw new EffectRuntimeRequestError("return scan requires at most 128 candidates");
  }
  const candidates = [];
  const terminalCandidates = [];
  let unavailable = 0;
  for (const candidate of request.candidates) {
    let address: ReturnType<typeof returnAddress>;
    try { address = returnAddress(candidate); }
    catch (error) {
      if (!(error instanceof EffectRuntimeRequestError)) throw error;
      unavailable += 1;
      continue;
    }
    // A damaged address is local to that item; an invalid transaction envelope
    // still rejects the scan. Candidate fields cannot replace its root or scope.
    const command = returnCommand({...request, ...address, phase: "prepare", facts: {}});
    try {
      const state = deliveryState(await readReturnRecord(command.path, {}));
      const pending = pendingDelivery(command, state);
      if (state.error === WITNESS_UNAVAILABLE && state.retry_at != null) {
        if (command.nowMicros >= returnClockMicros(state.retry_at)) candidates.push(address);
      } else if (!pending && privateReadbackCandidate(command, state)) {
        if (await scanPrivateReadback(command, state)) candidates.push(address);
      } else if (TERMINAL.has(String(state.status))) terminalCandidates.push(address);
      else if (pending && await scanPredecessorReady(command)) candidates.push(address);
    } catch (error) { if (!unavailableRecord(error)) throw error; unavailable += 1; }
  }
  return returnResponse({ candidates, terminal_candidates: terminalCandidates, unavailable_count: unavailable });
}

function shiftedClock(now: string, seconds: number): string {
  // Preserve Python's offset/fraction representation; eligibility compares instants.
  const match = /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d(?::\d\d(?:\.\d+)?)?)?$/.exec(now);
  if (!match) throw new EffectRuntimeRequestError("invalid return clock representation");
  return new Date(Date.parse(`${match[1]}Z`) + seconds * 1000).toISOString().slice(0, 19)
    + (match[2] ?? "") + (match[3] ?? "");
}

function retryState(state: JsonObject, command: ReturnCommand, error: unknown): JsonObject {
  const attempts = Number(state.attempts ?? 0) + 1;
  if (!Number.isSafeInteger(attempts) || attempts < 1) {
    throw new EffectRuntimeRequestError("invalid return retry count");
  }
  const retained = Object.fromEntries(Object.entries(state).filter(([key]) =>
    !["admission", "delivered_at", "message_id", "verification"].includes(key)));
  return { ...retained, status: "retry_pending", attempts, error,
    retry_at: shiftedClock(command.now, Math.min(300, 5 * 2 ** Math.min(attempts, 6))) };
}

function deliveryRevision(state: JsonObject): string {
  return createHash("sha256").update(JSON.stringify(state)).digest("hex");
}

export function returnReconciliationMode(state: JsonObject): "manual" | "automatic_check" | null {
  if (state.status === "explicit_unverified") return "manual";
  // Older admissions can have sent before dispatch checkpoints were recorded.
  if (state.status === "verification_required" ||
      state.status === "retry_pending" && state.attempt != null ||
      state.status === "admitted" && (state.attempt != null || jsonObject(state.admission)?.dispatch_started !== false)) {
    return "automatic_check";
  }
  return null;
}

async function writeDeliveryState(command: ReturnCommand, previous: JsonObject, next: JsonObject): Promise<JsonObject> {
  const state = {...next};
  if (returnReconciliationMode(state)) {
    // A historical open case without a recorded start keeps its unknown age.
    state.unverified_since = returnReconciliationMode(previous)
      ? previous.unverified_since ?? null : command.now;
  } else delete state.unverified_since;
  if (command.witness) {
    const revision = Number(previous.return_witness_revision ?? 0) + 1;
    if (!Number.isSafeInteger(revision)) throw new EffectRuntimeRequestError("return witness revision exhausted");
    state.return_witness_revision = revision;
    await saveReturnWitness(command.witness.path, command.witness.record, state);
  }
  await atomicWriteJson(command.path, state);
  return state;
}

function admitReturnLifetime(command: ReturnCommand, operation: string): void {
  const facts = command.facts;
  const decision = decideCollaborationLifecycle({
    ...requireJsonObject(facts.scope, "return Goal scope"), operation,
    record_goal_ref: requireJsonObject(facts.entry, "request").goal_ref ?? null,
    route_goal_ref: requireJsonObject(facts.route, "return route").goal_ref ?? null,
    initial_delivery: facts.initial_delivery,
  });
  if (decision.kind === "reject" || decision.kind === "omit") {
    throw new EffectRuntimeRequestError("return Goal lifetime admission rejected",
      decision.kind === "reject" && decision.code === "initial_delivery_unproved"
        ? "initial_delivery_receipt_unavailable" : "invalid_request");
  }
}

async function inspectReturnPublication(command: ReturnCommand): Promise<{ reply: JsonObject; inspected: JsonObject }> {
  const directory = join(command.folder, "replies", String(command.request.request_id));
  const reply = requireJsonObject(await readReturnRecord(join(directory, `${command.key}.json`)), "return reply");
  const entry = requireJsonObject(command.facts.entry, "request");
  if (entry.request_id !== command.request.request_id) {
    throw new EffectRuntimeRequestError("return request identity mismatch");
  }
  const entryPath = requireNonEmptyString(command.facts.entry_path, "entry_path");
  if (!isAbsolute(entryPath)) throw new EffectRuntimeRequestError("return entry path must be absolute");
  const address = relative(toNamespacedPath(join(command.folder, "entries")), toNamespacedPath(resolve(entryPath))).split(/[\\/]/);
  if (address.length !== 2 || !BARE_SHA256_PATTERN.test(address[0])
      || address[1] !== `${command.request.request_id}.json`
      || !isDeepStrictEqual(await readReturnRecord(entryPath), entry)) {
    throw new EffectRuntimeRequestError("return request source changed");
  }
  const route = requireJsonObject(command.facts.route, "return route");
  if (!isDeepStrictEqual(await readReturnRecord(join(command.folder, "roundtrips", `${entry.request_id}.json`)), route)
      || ["request_id", "goal_id", "agent_id", "source_id", "goal_ref"].some(key =>
        entry[key] !== undefined && !isDeepStrictEqual(entry[key], route[key]))) {
    throw new EffectRuntimeRequestError("return route identity changed");
  }
  if (command.witness && (reply.return_witness_id !== command.witness.record.id ||
      publicationDigest(reply, route) !== command.witness.record.publication_digest)) {
    throw new EffectRuntimeRequestError("return publication changed after recovery");
  }
  const keys = reply.update_id !== undefined || reply.phase === "decision"
    ? (await readdir(directory)).filter(name => name.endsWith(".json") && RESULT_KEY.test(name.slice(0, -5)))
    : [`${command.key}.json`];
  const results = [];
  for (const name of keys.sort()) {
    const observed = requireJsonObject(await readReturnRecord(join(directory, name)), "return result");
    const text = requireNonEmptyString(observed.text, "return result text");
    if (Buffer.from(text, "utf8").toString("utf8") !== text) {
      throw new EffectRuntimeRequestError("return result text is not valid UTF-8");
    }
    results.push({ key: name.slice(0, -5), value: observed,
      text_chars: Array.from(text).length,
      text_sha256: createHash("sha256").update(text).digest("hex") });
  }
  let legacy: JsonObject | null = null;
  try { legacy = await readReturnRecord(join(command.folder, "decisions", `${entry.request_id}.json`)); }
  catch { /* The shared historical-revision decoder rejects unavailable assessment evidence. */ }
  const inspected = planCollaborationResult({ request: entry, phase: reply.phase, text: reply.text,
    decision: reply.decision, update_id: reply.update_id, attachments: reply.attachments,
    ...reportedDelivery(reply),
    request_revision: reply.request_revision, legacy_assessment: legacy, results });
  if ((reply.result_key ?? reply.phase) !== command.key || entry.request_id !== command.request.request_id) {
    throw new EffectRuntimeRequestError("return reply identity mismatch");
  }
  return { reply, inspected };
}

function savedAttempt(attempt: unknown): JsonObject | null {
  if (attempt == null) return null;
  try { return normalizeManagerReturnDeliveryAttempt(attempt); }
  catch (error) { if (error instanceof EffectRuntimeRequestError) return null; throw error; }
}

function returnPublisher(value: unknown): JsonObject | null {
  if (value == null || typeof value !== "object" || Array.isArray(value)) return null;
  const { app_id, bot_open_id } = value as JsonObject;
  if (typeof app_id !== "string" || !/^cli_[A-Za-z0-9_-]+$/.test(app_id)) return null;
  if (bot_open_id !== undefined && (typeof bot_open_id !== "string" || !/^ou_[A-Za-z0-9_-]+$/.test(bot_open_id))) return null;
  return { app_id, ...(bot_open_id === undefined ? {} : { bot_open_id }) };
}

function attemptLocator(attempt: unknown): string | null {
  return savedAttempt(attempt)?.message_ref as string | null ?? null;
}

function awaitingProviderLocator(state: JsonObject): boolean {
  if (state.attempt != null) return false;
  if (state.status === "admitted") {
    return (state.admission as JsonObject | undefined)?.dispatch_started === true;
  }
  return state.status === "verification_required" && state.error === "provider_locator_unavailable";
}

async function sourceFailure(command: ReturnCommand, state: JsonObject, blocker: unknown = command.facts.error): Promise<JsonObject> {
  if (command.exact) return returnResponse({ source_unavailable: true });
  const decision = classifyManagerReturnVerification({ verification_performed: false,
    reply_verified: false, blocker });
  if (awaitingProviderLocator(state)) {
    await writeDeliveryState(command, state, { status: "explicit_unverified", error: "provider_locator_unavailable" });
    return returnResponse({ processed: 1 });
  }
  if (state.status === "verification_required" && state.attempt != null) {
    if (decision.status === "explicit_unverified" || attemptLocator(state.attempt) === null) {
      await writeDeliveryState(command, state, { ...state, status: "explicit_unverified",
        error: decision.status === "explicit_unverified" ? decision.error : "provider_locator_unavailable" });
    }
  } else await writeDeliveryState(command, state, retryState({ attempts: state.attempts ?? 0 }, command,
    decision.status === "explicit_unverified" ? decision.error : "original_route_or_return_delivery_unavailable"));
  return returnResponse({ processed: 1 });
}

function returnAuthorityBlocker(command: ReturnCommand): string | null {
  // Null is the Host's completed lookup of a missing original record. IO errors
  // arrive separately in facts.error and retain their retryable classification.
  if (command.facts.session === null || command.facts.turn === null) return "original_route_unavailable";
  const session = requireJsonObject(command.facts.session, "source session");
  const turn = requireJsonObject(command.facts.turn, "source turn");
  const route = requireJsonObject(command.facts.route, "source route");
  const target = requireJsonObject(command.facts.entry, "request");
  const allowed = requireJsonObject(command.facts.grant, "return grant");
  if (session.status === "closed" || session.channel_id !== route.channel_id
      || (route.turn_id !== undefined && route.turn_id !== turn.turn_id)) return "original_route_unavailable";
  if (allowed.source_id !== target.source_id || !Array.isArray(allowed.targets)
      || !allowed.targets.some(raw => isDeepStrictEqual(raw, { goal_id: target.goal_id, agent_id: target.agent_id }))) {
    return "return_authorization_unavailable";
  }
  return null;
}

function sourceChatReturnKind(command: ReturnCommand, state: JsonObject, reply: JsonObject): "private" | "native_loopx" | null {
  const session = requireJsonObject(command.facts.session, "source session");
  const scope = resolveConversationScope(session);
  if (scope.private_conversation) return "private";
  const priorStatus = (state.admission as JsonObject | undefined)?.prior_status ?? state.status;
  if (!scope.bound_steward || state.attempt != null || state.provider_receipt != null
      || priorStatus === "verification_required" || state.reply_verified === true
      || Array.isArray(reply.attachments) && reply.attachments.length > 0) return null;
  const turn = requireJsonObject(command.facts.turn, "source turn");
  const route = requireJsonObject(command.facts.route, "source route");
  // The source grant verifies the registered ingress against this Turn's
  // origin and bound owner. Scheduled native work has the original App
  // transcript as its return destination even when the Session is bound to Lark.
  return turn.origin === "native_loopx" && route.kind !== "peer" && session.session_id === route.session_id
    && turn.client_turn_id === route.client_turn_id && !returnAuthorityBlocker(command) ? "native_loopx" : null;
}

async function reconcilePrivateReturn(command: ReturnCommand, state: JsonObject): Promise<JsonObject> {
  if (!privateReadbackCandidate(command, state) || command.facts.error) return returnResponse();
  try {
    const {reply} = await inspectReturnPublication(command);
    const session = requireJsonObject(command.facts.session, "original session");
    const turn = requireJsonObject(command.facts.turn, "original Turn");
    const route = requireJsonObject(command.facts.route, "original route");
    const recoversAdmission = admittedPrivateReadback(command, state);
    const localKind = sourceChatReturnKind(command, state, reply);
    if (reply.phase !== "conclusion" || route.kind === "peer"
        || (recoversAdmission ? localKind !== "private" : !localKind)
        || session.session_id !== route.session_id || turn.client_turn_id !== route.client_turn_id
        || !isDeepStrictEqual(state.goal_ref, reply.goal_ref)
        || state.result_key !== undefined && state.result_key !== command.key
        || returnAuthorityBlocker(command)) return returnResponse();

    admitReturnLifetime(command, "original_return_settle");
    if (confirmedTerminalReturn(await terminalReadback(command), state, reply, route) !== null) return returnResponse();
    const revision = deliveryRevision(state);
    const messageId = returnMessageId(String(command.request.request_id), command.key);
    if (command.request.phase === "prepare") {
      return returnResponse({action: "reconcile_private", revision, token: null, message_id: messageId});
    }

    if (command.request.revision !== revision) throw new EffectRuntimeRequestError("return delivery state changed");
    const message = requireJsonObject(command.request.private_readback, "original return readback");
    const proof = observeTerminalReturn(message, messageId, turn.turn_id, state, reply, route, command.exact);
    if (!proof) return returnResponse();
    if (recoversAdmission) {
      // The original transcript already committed this exact message and Turn.
      // Settling its receipt needs neither another append nor a new admission.
      await writeDeliveryState(command, state, {status: "delivered", delivered_at: proof.delivered_at,
        message_id: messageId, goal_ref: reply.goal_ref,
        ...(reply.result_key === undefined ? {} : {result_key: reply.result_key})});
    } else {
      await atomicWriteJson(readbackPath(command), proof);
    }
    return returnResponse({processed: 1});
  } catch (error) {
    if (!unavailableRecord(error)) throw error;
    return returnResponse();
  }
}

function expiredBeforeDispatch(command: ReturnCommand, admission: JsonObject | null): boolean {
  if (!command.witness || admission?.dispatch_protocol !== CHECKPOINT_BEFORE_EFFECT ||
      admission.dispatch_started !== false || typeof admission.token !== "string" || !/^[a-f0-9]{32}$/.test(admission.token) ||
      !["queued", "retry_pending"].includes(String(admission.prior_status))) return false;
  const start = typeof admission.admitted_at === "string" ? parseTodoTimestampMicros(admission.admitted_at) : null;
  const end = typeof admission.expires_at === "string" ? parseTodoTimestampMicros(admission.expires_at) : null;
  return start !== null && end !== null && start < end && command.nowMicros >= end;
}

async function prepareReturn(command: ReturnCommand, state: JsonObject): Promise<JsonObject> {
  if (command.facts.error) return sourceFailure(command, state);
  let source: Awaited<ReturnType<typeof inspectReturnPublication>>;
  try {
    source = await inspectReturnPublication(command);
    const blocker = returnAuthorityBlocker(command);
    if (blocker) return sourceFailure(command, state, blocker);
    if (requireJsonObject(command.facts.route, "source route").kind === "peer") return returnResponse();
    admitReturnLifetime(command, "original_return_admit");
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError && error.code === "initial_delivery_receipt_unavailable") {
      return sourceFailure(command, state, error.code);
    }
    if (error instanceof EffectRuntimeRequestError || error instanceof SyntaxError
        || (error as NodeJS.ErrnoException).code) return sourceFailure(command, state);
    throw error;
  }
  const { reply, inspected } = source;
  // Decode the persisted predecessor before using it as a filesystem address.
  collaborationResultDeliveryReady({ result: reply, previous_delivery: null });
  const previous = reply.previous_result_key == null ? null
    : await readReturnRecord(join(command.folder, "replies", String(reply.request_id), `${reply.previous_result_key}.delivery.json`));
  if (!collaborationResultDeliveryReady({ result: reply, previous_delivery: previous }).ready) return returnResponse();
  const sourceChatReturn = sourceChatReturnKind(command, state, reply);
  const session = requireJsonObject(command.facts.session, "session");
  const admission = state.admission == null ? null : requireJsonObject(state.admission, "return admission");
  const checkpointed = command.exact && command.witness !== undefined && !sourceChatReturn &&
    session.steward_context == null && !reply.attachments && String(reply.source_id).startsWith("lark:") &&
    String(session.channel_id).startsWith("manager.external.") && command.request.dispatch_protocol === CHECKPOINT_BEFORE_EFFECT;
  if (command.exact && state.status === "admitted" && state.attempt == null && !sourceChatReturn) {
    // Only the previous writer can promise a fence before its first possible external effect.
    if (!expiredBeforeDispatch(command, admission)) {
      await writeDeliveryState(command, state, {status: "explicit_unverified", error: "provider_delivery_unverified", goal_ref: reply.goal_ref});
      return returnResponse();
    }
    if (!checkpointed) return returnResponse({source_unavailable: true});
  }
  const progress = reply.progress_only === true && (state.status ?? "queued") === "queued" && state.attempt == null;
  if (inspected.interim_superseded || progress) {
    await writeDeliveryState(command, state, { status: "superseded",
      ...(progress ? {reason: "progress_recorded", request_id: reply.request_id, result_key: command.key} : {reason: "conclusion_ready"}),
      ...(command.exact ? { goal_ref: reply.goal_ref } : {}) });
    return returnResponse();
  }
  const priorStatus = (command.exact ? admission?.prior_status : null) ?? state.status ?? "queued";
  const fencedSend = checkpointed && state.attempt == null && (priorStatus === "queued" || priorStatus === "retry_pending");
  if (command.exact) {
    const admitted: JsonObject = { ...state, status: "admitted", goal_ref: reply.goal_ref,
      admission: { token: randomUUID().replaceAll("-", ""), ...(fencedSend ? {dispatch_protocol: CHECKPOINT_BEFORE_EFFECT} : {}),
        dispatch_started: false, prior_status: priorStatus, admitted_at: command.now,
        expires_at: shiftedClock(command.now, 60) } };
    delete admitted.retry_at;
    state = await writeDeliveryState(command, state, admitted);
  }
  const verify = priorStatus === "verification_required" || command.exact && state.attempt != null;
  const attempt = verify ? savedAttempt(state.attempt) : null;
  const publisher = attempt?.provider === "lark" ? returnPublisher(state.original_publisher) : null;
  return returnResponse({ action: sourceChatReturn ? "private" : verify ? "verify" : "send",
    ...(fencedSend ? {dispatch_protocol: CHECKPOINT_BEFORE_EFFECT} : {}),
    text: returnTranscriptText(reply, command.exact), message_id: returnMessageId(String(command.request.request_id), command.key),
    ...((priorStatus === "queued" || priorStatus === "retry_pending") && !command.exact && !sourceChatReturn && state.attempt == null
      ? { check_original_dispatch: true } : {}),
    ...(reply.provider_delivery_id !== undefined ? {provider_delivery_id: reply.provider_delivery_id} : {}),
    attempt, ...(publisher ? { original_publisher: publisher } : {}), attachments: reply.attachments ?? [],
    revision: deliveryRevision(state), token: (state.admission as JsonObject | undefined)?.token ?? null });
}

function deliveryOutcome(command: ReturnCommand, state: JsonObject): JsonObject {
  const outcome = requireJsonObject(command.request.outcome, "return provider outcome");
  requireStringLiteral(outcome.kind, ["private", "sent", "conflict", "verify_unavailable", "locator_unavailable",
    "verified", "error", "verification_error", "sender_unavailable"], "return outcome kind");
  if (outcome.kind === "private" || outcome.kind === "sent" && outcome.reply_verified === true) {
    return { status: "delivered", delivered_at: command.now,
      message_id: returnMessageId(String(command.request.request_id), command.key),
      ...(outcome.kind === "sent" ? { provider_receipt: outcome.idempotency_key, reply_verified: true } : {}) };
  }
  if (outcome.kind === "conflict") return { status: "explicit_unverified", error: "manager_return_payload_conflict" };
  if (outcome.kind === "verify_unavailable" || outcome.kind === "locator_unavailable") {
    return { status: "explicit_unverified", error: outcome.kind === "verify_unavailable"
      ? "provider_verifier_unavailable" : "provider_locator_unavailable" };
  }
  if (outcome.kind === "verified") {
    let checked: JsonObject;
    try { checked = classifyManagerReturnVerification(outcome.verification); }
    catch (error) {
      if (!(error instanceof EffectRuntimeRequestError)) throw error;
      return { ...retryState(state, command, "provider_verification_unavailable"),
        status: command.exact ? "retry_pending" : "verification_required" };
    }
    return checked.status === "delivered"
      ? { status: "delivered", delivered_at: command.now,
        message_id: returnMessageId(String(command.request.request_id), command.key),
        provider_receipt: normalizeManagerReturnDeliveryAttempt(state.attempt).provider_receipt,
        reply_verified: true, verification: checked.verification }
      : checked.status === "explicit_unverified" ? { status: checked.status, error: checked.error }
      : { ...retryState(state, command, checked.error), status: command.exact ? "retry_pending" : "verification_required" };
  }
  if (outcome.kind === "sent" && outcome.external_write_performed === true) {
    return { ...(state.attempt == null ? {} : { attempt: state.attempt }),
      status: attemptLocator(state.attempt) === null ? "explicit_unverified" : "verification_required",
      error: attemptLocator(state.attempt) === null ? "provider_locator_unavailable" : "provider_delivery_unverified" };
  }
  // After dispatch, only an observed refusal of the write permits a new send.
  if (awaitingProviderLocator(state) && !(outcome.kind === "sent" && outcome.external_write_performed === false)) {
    return { status: "explicit_unverified", error: "provider_locator_unavailable" };
  }
  const checked = classifyManagerReturnVerification({ verification_performed: false,
    reply_verified: false, blocker: outcome.blocker ?? null });
  if (state.attempt != null && (checked.status === "explicit_unverified" || attemptLocator(state.attempt) === null)) {
    return { status: "explicit_unverified",
      error: checked.status === "explicit_unverified" ? checked.error : "provider_locator_unavailable" };
  }
  if (!command.exact && state.status === "verification_required" && state.attempt != null) {
    if (outcome.kind === "error") return state;
    return { ...retryState(state, command, "provider_verification_unavailable"), status: "verification_required" };
  }
  return retryState(command.exact ? state : { attempts: state.attempts ?? 0 }, command, outcome.kind === "sender_unavailable"
    ? "return_transport_unavailable" : outcome.kind === "verification_error"
      ? "provider_verification_unavailable" : checked.status === "explicit_unverified"
        // A typed failure before any accepted write preserves its cause while
        // remaining retryable. Ordinary exception text never supplies it.
        ? checked.error : "original_route_or_return_delivery_unavailable");
}

async function checkpointExternalDispatch(
  command: ReturnCommand, state: JsonObject, source: Awaited<ReturnType<typeof inspectReturnPublication>>,
): Promise<JsonObject> {
  if (state.attempt != null || source.inspected.interim_superseded
      || requireJsonObject(command.facts.route, "route").kind === "peer"
      || returnAuthorityBlocker(command)
      || sourceChatReturnKind(command, state, source.reply)) {
    throw new EffectRuntimeRequestError("external return dispatch is unavailable");
  }
  const replay = command.request.replay === undefined ? false : requireBoolean(command.request.replay, "return dispatch replay");
  if (command.exact) {
    const admission = requireJsonObject(state.admission, "external return admission");
    if (state.status !== "admitted" || !command.request.token
        || command.nowMicros < returnClockMicros(admission.admitted_at)
        || command.nowMicros >= returnClockMicros(admission.expires_at)) {
      throw new EffectRuntimeRequestError("external return dispatch outside admission window");
    }
    if (replay !== (admission.dispatch_started === true)) {
      throw new EffectRuntimeRequestError("external return dispatch checkpoint mismatch");
    }
    if (!replay) {
      state = await writeDeliveryState(command, state, {...state, admission: {...admission, dispatch_started: true}});
    }
    return returnResponse({revision: deliveryRevision(state), token: admission.token});
  }
  const provider = command.request.dispatch_provider === undefined ? null
    : matchingString(command.request.dispatch_provider, "dispatch_provider", PROVIDER);
  // A legacy transcript without the matching provider marker may already have sent.
  const permission = provider === null ? {} : {dispatch_allowed: command.request.original_dispatch_provider === provider};
  if (replay && awaitingProviderLocator(state)) {
    return returnResponse({revision: deliveryRevision(state), token: null, ...permission});
  }
  const available = state.status == null || state.status === "queued" || state.status === "retry_pending";
  if (replay || !available || !pendingDelivery(command, state)) {
    throw new EffectRuntimeRequestError("external return dispatch is unavailable");
  }
  // A restarted worker must not POST again without a provider locator.
  const started = { status: "verification_required", error: "provider_locator_unavailable", attempts: state.attempts ?? 0 };
  const saved = await writeDeliveryState(command, state, started);
  return returnResponse({ revision: deliveryRevision(saved), token: null, ...permission });
}

async function finishReturn(command: ReturnCommand, state: JsonObject): Promise<JsonObject> {
  if (command.request.revision !== deliveryRevision(state)) throw new EffectRuntimeRequestError("return delivery state changed");
  const source = await inspectReturnPublication(command);
  admitReturnLifetime(command, "original_return_settle");
  if (command.exact) {
    if ((state.admission as JsonObject | undefined)?.token !== command.request.token) {
      throw new EffectRuntimeRequestError("exact return delivery admission changed");
    }
  }
  if (command.request.phase === "dispatch") return checkpointExternalDispatch(command, state, source);
  if (command.request.phase === "attempt") {
    const attempt = normalizeManagerReturnDeliveryAttempt(command.request.attempt);
    if (state.attempt != null && !isDeepStrictEqual(normalizeManagerReturnDeliveryAttempt(state.attempt), attempt)) {
      throw new EffectRuntimeRequestError("manager return delivery attempt conflict");
    }
    const priorPublisher = returnPublisher(state.original_publisher);
    const publisher = command.request.original_publisher === undefined
      ? priorPublisher : returnPublisher(command.request.original_publisher);
    if (command.request.original_publisher !== undefined && (!publisher || attempt.provider !== "lark" || !attempt.message_ref
        || state.attempt != null && !isDeepStrictEqual(priorPublisher, publisher))) {
      throw new EffectRuntimeRequestError("manager return original publisher conflict");
    }
    const checkpoint = { ...(command.exact ? { ...state, attempt }
      : { status: "verification_required", error: "provider_delivery_unverified", attempt }),
      ...(publisher ? { original_publisher: publisher } : {}) };
    const saved = await writeDeliveryState(command, state, checkpoint);
    return returnResponse({ revision: deliveryRevision(saved), token: command.request.token });
  }
  if (command.request.phase !== "settle") throw new EffectRuntimeRequestError("unsupported return delivery phase");
  const outcome = requireJsonObject(command.request.outcome, "return outcome");
  const settled = deliveryOutcome(command, state);
  if (outcome.kind === "private") {
    const local = sourceChatReturnKind(command, state, source.reply);
    if (!local) throw new EffectRuntimeRequestError("external return requires a provider outcome");
    if (local === "native_loopx") {
      const turn = requireJsonObject(command.facts.turn, "original Turn");
      const route = requireJsonObject(command.facts.route, "original route");
      const message = requireJsonObject(outcome.original_message, "original App return");
      const proof = observeTerminalReturn(message, String(settled.message_id), turn.turn_id,
        state, source.reply, route, command.exact);
      if (!proof) throw new EffectRuntimeRequestError("original App return readback does not match");
      settled.delivered_at = proof.delivered_at;
    }
  }
  if (state.attempt != null && (settled.status === "explicit_unverified" || command.witness && settled.status === "delivered")) {
    settled.attempt = state.attempt;
  }
  const publisher = returnPublisher(state.original_publisher);
  if (publisher && savedAttempt(state.attempt)?.provider === "lark") {
    settled.attempt = state.attempt;
    settled.original_publisher = publisher;
  }
  if (command.exact) settled.goal_ref = requireJsonObject(command.facts.entry, "request").goal_ref;
  if (source.reply.result_key !== undefined) settled.result_key = source.reply.result_key;
  if (!isDeepStrictEqual(settled, state)) await writeDeliveryState(command, state, settled);
  return returnResponse({ processed: command.exact || settled.status === "delivered"
    || ["error", "conflict", "sender_unavailable"].includes(String(outcome.kind)) ? 1 : 0,
    observe_verified: command.exact && settled.status === "delivered" && settled.reply_verified === true });
}

async function actOnReturn(command: ReturnCommand, state: JsonObject): Promise<JsonObject> {
  if (command.request.phase === "prepare") {
    try {
      if (!pendingDelivery(command, state)) return reconcilePrivateReturn(command, state);
    } catch (error) { if (!unavailableRecord(error)) throw error; return returnResponse(); }
  }
  if (!deliveryProfileMatches(command, state)) {
    throw new EffectRuntimeRequestError("saved return requires the exact delivery profile");
  }
  if (command.request.phase === "settle" && command.request.private_readback !== undefined) {
    return reconcilePrivateReturn(command, state);
  }
  if (TERMINAL.has(String(state.status))) {
    if (command.request.phase === "dispatch") throw new EffectRuntimeRequestError("external return dispatch already closed");
    return returnResponse();
  }
  return command.request.phase === "prepare" ? prepareReturn(command, state) : finishReturn(command, state);
}

async function holdRecovery(command: ReturnCommand, local: JsonObject, recheck = true): Promise<JsonObject> {
  if (command.request.phase !== "prepare") throw new EffectRuntimeRequestError(WITNESS_UNAVAILABLE);
  if (local.error === WITNESS_UNAVAILABLE && (!recheck ||
      local.retry_at != null && command.nowMicros < returnClockMicros(local.retry_at))) return returnResponse();
  const prior = jsonObject(local.recovery_prior_state) ?? local;
  await atomicWriteJson(command.path, {status: "explicit_unverified", error: WITNESS_UNAVAILABLE,
    ...(prior.goal_ref == null ? {} : {goal_ref: prior.goal_ref}),
    ...(recheck ? {retry_at: shiftedClock(command.now, 300)} : {}),
    unverified_since: prior.unverified_since ?? null, recovery_prior_state: prior});
  return returnResponse();
}

async function recoverAndAct(command: ReturnCommand, local: JsonObject, reply: JsonObject): Promise<JsonObject> {
  if (!deliveryProfileMatches(command, local) || command.exact !== (reply.goal_ref != null)) return returnResponse();
  if (command.facts.error || !command.facts.route) return returnResponse({source_unavailable: true});
  let path: string;
  try {
    path = await returnWitnessPath(command.request);
    await access(path);  // Reading a missing recovery volume must not initialize it.
  } catch (error) {
    if (!unavailableRecord(error)) throw error;
    return holdRecovery(command, local);
  }
  let locked = false;
  return withFileMutationLock(path, async () => {
    locked = true;
    let witness: JsonObject, state: JsonObject;
    try {
      witness = requireJsonObject(await readReturnWitness(path, publicationDigest(reply, requireJsonObject(command.facts.route, "route"))), "return witness");
      if (reply.return_witness_id !== witness.id) return holdRecovery(command, local);
      state = deliveryState(witness.state);
      const prior = jsonObject(local.recovery_prior_state) ?? local;
      const seen = prior.return_witness_revision ?? 0, saved = state.return_witness_revision ?? 0;
      if (typeof seen !== "number" || typeof saved !== "number" || !Number.isSafeInteger(seen) ||
          !Number.isSafeInteger(saved) || seen < 0 || saved < seen || (saved === seen && !isDeepStrictEqual(prior, state))) {
        return holdRecovery(command, local);
      }
    } catch (error) {
      if (unavailableRecord(error)) return holdRecovery(command, local);
      throw error;
    }
    command.witness = {path, record: witness};
    if (!isDeepStrictEqual(state, local)) {
      await inspectReturnPublication(command);
      if (returnAuthorityBlocker(command)) return holdRecovery(command, local);
      admitReturnLifetime(command, "original_return_settle");
      if (state.status === "delivered") {
        const proof = savedAttempt(state.attempt);
        if (!proof?.message_ref || state.reply_verified !== true || state.provider_receipt !== proof.provider_receipt ||
            state.message_id !== returnMessageId(String(command.request.request_id), command.key)) return holdRecovery(command, local);
      }
      if (Object.keys(state).length) await atomicWriteJson(command.path, state);
    }
    return actOnReturn(command, state);
  }).catch(error => {
    if (locked || !unavailableRecord(error)) throw error;
    return holdRecovery(command, local);
  });
}

/** One locked owner for admission, provider-attempt checkpoints and delivery receipts. */
export async function transactManagerReturnDelivery(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "return delivery transaction");
  if (request.phase === "scan") return scanReturns(request);
  const command = returnCommand(value);
  return withFileMutationLock(command.path, async () => {
    let local: JsonObject, reply: JsonObject | null;
    try {
      local = deliveryState(await readReturnRecord(command.path, {}));
      reply = await readReturnRecord(join(command.folder, "replies", String(request.request_id), command.key + ".json"));
    } catch (error) {
      if (request.phase === "prepare" && unavailableRecord(error)) return returnResponse();
      throw error;
    }
    if (!reply || reply.return_witness_id === undefined) {
      const route = jsonObject(command.facts.route);
      const legacyLark = reply && String(reply.source_id).startsWith("lark:") && !reply.attachments &&
        String(route?.channel_id).startsWith("manager.external.");
      if (legacyLark && local.attempt == null && !TERMINAL.has(String(local.status)) &&
          local.status !== "verification_required" && command.exact === (reply?.goal_ref != null)) {
        return holdRecovery(command, local, false);
      }
      return actOnReturn(command, local);
    }
    return recoverAndAct(command, local, reply);
  });
}
